"""H.264 live view (decision 0002): packet format, backpressure, codec negotiation, and the real encoder."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import platform
import time
from pathlib import Path

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.os.native_bridge import H264Packet, H264PacketKind, NativeH264Stream, has_native_binary, parse_h264_packet
from airtap.server.app import AirtapRuntime, create_app
from airtap.server.h264_stream import (
    CLOSE_BEHIND,
    CLOSE_STREAM_ENDED,
    CLOSE_UNSUPPORTED,
    MAX_LAG_S,
    MIN_BITRATE,
    START_GRACE_S,
    H264Client,
    SentFrame,
    bitrate_after_run,
    summarize_stream,
    ws_message,
)

KEY = H264Packet(H264PacketKind.KEY, b"\x00\x00\x00\x01\x67sps")
DELTA = H264Packet(H264PacketKind.DELTA, b"\x00\x00\x00\x01\x41p")
JPEG = H264Packet(H264PacketKind.CACHE_JPEG, b"\xff\xd8jpeg")


class _ScriptedSource:
    """Plays a fixed packet list, then ends (or waits forever when `then_wait`)."""

    def __init__(self, packets: list[H264Packet], then_wait: bool) -> None:
        self._packets = list(packets)
        self._then_wait = then_wait
        self.stopped = False

    async def start(self) -> None:
        return None

    async def read_packet(self) -> H264Packet | None:
        if self._packets:
            await asyncio.sleep(0)
            return self._packets.pop(0)
        if self._then_wait:
            await asyncio.Event().wait()
        return None

    async def stop(self) -> None:
        self.stopped = True


class _PhoneWS:
    """Records what the server sends; `incoming` feeds what the phone says."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.incoming: asyncio.Queue[str | None] = asyncio.Queue()

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)

    async def send_text(self, data: str) -> None:
        self.sent.append(data.encode())

    async def receive_text(self) -> str:
        msg = await self.incoming.get()
        if msg is None:
            raise WebSocketDisconnect(code=1000)
        return msg


class _AckingPhoneWS(_PhoneWS):
    """Acks every frame once it arrives, as the phone does after decoding it."""

    async def send_bytes(self, data: bytes) -> None:
        await super().send_bytes(data)
        self.incoming.put_nowait("ack")


def test_packet_kinds_parse_and_unknown_kind_fails() -> None:
    assert parse_h264_packet(b"\x01abc") == H264Packet(H264PacketKind.KEY, b"abc")
    assert parse_h264_packet(b"\x02") == H264Packet(H264PacketKind.CACHE_JPEG, b"")
    with pytest.raises(ValueError):
        parse_h264_packet(b"\x07abc")
    with pytest.raises(ValueError):
        parse_h264_packet(b"")
    assert ws_message(KEY) == b"\x01" + KEY.payload
    with pytest.raises(ValueError):
        ws_message(JPEG)


class _PacedSource(_ScriptedSource):
    """Plays its packets at 30 fps, as the encoder does while the screen moves."""

    async def read_packet(self) -> H264Packet | None:
        await asyncio.sleep(1 / 30)
        return await super().read_packet()


async def test_client_that_never_acks_is_closed_once_its_oldest_frame_is_too_old() -> None:
    ws = _PhoneWS()
    cached: list[bytes] = []
    source = _PacedSource([KEY, JPEG] + [DELTA] * 20, then_wait=True)
    code = await H264Client(ws, source, 0.05, 0.05, cached.append).run()  # type: ignore[arg-type]  # duck-typed websocket fake
    assert code == CLOSE_BEHIND
    assert 1 <= len(ws.sent) < 5  # 0.05 s of grace at 30 fps, far fewer than the 21 frames
    assert ws.sent[0][0] == H264PacketKind.KEY
    assert cached == [JPEG.payload]  # the cache JPEG feeds the planner, never the phone
    assert source.stopped


async def test_acking_client_gets_every_frame_until_the_stream_ends() -> None:
    ws = _AckingPhoneWS()
    source = _ScriptedSource([KEY] + [DELTA] * 20, then_wait=False)
    code = await H264Client(ws, source, 0.05, 0.05, lambda _jpeg: None).run()  # type: ignore[arg-type]  # duck-typed websocket fake
    assert code == CLOSE_STREAM_ENDED
    assert len(ws.sent) == 21


async def test_every_stream_logs_a_summary_that_compares_frame_caps(caplog: pytest.LogCaptureFixture) -> None:
    ws = _AckingPhoneWS()
    source = _ScriptedSource([KEY] + [DELTA] * 9, then_wait=False)
    with caplog.at_level(logging.INFO, logger="airtap.server"):
        await H264Client(ws, source, 0.05, 0.05, lambda _jpeg: None).run()  # type: ignore[arg-type]  # duck-typed websocket fake
    (record,) = [r for r in caplog.records if r.getMessage() == "H.264 stream summary"]
    assert (record.__dict__["sent"], record.__dict__["keyframes"], record.__dict__["close_code"]) == (10, 1, CLOSE_STREAM_ENDED)


def test_summary_counts_the_busiest_second_and_ack_percentiles() -> None:
    frames = [
        SentFrame(10.1, 130_000, True),  # the opening keyframe: counted in bytes, never in the peak
        SentFrame(10.2, 20_000, False),
        SentFrame(10.9, 20_000, False),
        SentFrame(11.5, 40_000, False),
        SentFrame(11.6, 40_000, False),
    ]
    summary = summarize_stream(2.0, frames, [40.0, 10.0, 30.0, 20.0])
    assert summary.busiest_second_fps == 3
    assert (summary.sent, summary.acked, summary.keyframes) == (5, 4, 1)
    assert summary.mbit_per_s == 1.0
    assert summary.peak_mbit_per_s == 0.64  # second 11: 80 kB of delta frames
    assert (summary.ack_p50_ms, summary.ack_p95_ms) == (30.0, 40.0)
    assert summarize_stream(0.0, [], []).busiest_second_fps == 0


class _LatePhoneWS(_PhoneWS):
    """A phone that acks nothing for a while (a slow first keyframe), then catches up and acks each frame."""

    def __init__(self) -> None:
        super().__init__()
        self.acking = False

    def catch_up(self) -> None:
        self.acking = True
        for _ in self.sent:
            self.incoming.put_nowait("ack")

    async def send_bytes(self, data: bytes) -> None:
        await super().send_bytes(data)
        if self.acking:
            self.incoming.put_nowait("ack")


async def test_a_slow_start_is_not_a_client_that_fell_behind() -> None:
    """One second without acks at 30 fps used to close the stream at 24 frames (server.log, 2026-12-17)."""
    ws = _LatePhoneWS()
    source = _PacedSource([KEY] + [DELTA] * 45, then_wait=False)
    run = asyncio.create_task(H264Client(ws, source, MAX_LAG_S, START_GRACE_S, lambda _jpeg: None).run())  # type: ignore[arg-type]  # duck-typed websocket fake
    await asyncio.sleep(1.2)
    ws.catch_up()
    assert await run == CLOSE_STREAM_ENDED
    assert len(ws.sent) == 46


async def test_client_leaving_stops_the_encoder() -> None:
    ws = _PhoneWS()
    ws.incoming.put_nowait("ping")
    ws.incoming.put_nowait(None)
    source = _ScriptedSource([KEY], then_wait=True)
    code = await H264Client(ws, source, 0.05, 0.05, lambda _jpeg: None).run()  # type: ignore[arg-type]  # duck-typed websocket fake
    assert code is None
    assert b"pong" in ws.sent
    assert source.stopped


def test_bitrate_halves_each_time_a_client_falls_behind_and_stops_at_the_floor() -> None:
    """A phone on a slow link fell behind again on every reconnect at the same 5 Mbit/s (2026-12-17)."""
    rates = [5_000_000]
    for _ in range(4):
        rates.append(bitrate_after_run(rates[-1], 5_000_000, CLOSE_BEHIND, 3.0, 0.0))
    assert rates == [5_000_000, 2_500_000, 1_250_000, MIN_BITRATE, MIN_BITRATE]


def test_bitrate_comes_back_after_a_clean_minute_up_to_the_configured_cap() -> None:
    assert bitrate_after_run(1_250_000, 5_000_000, None, 61.0, 1_100_000) == 2_500_000
    assert bitrate_after_run(2_500_000, 5_000_000, CLOSE_STREAM_ENDED, 120.0, 2_400_000) == 5_000_000
    assert bitrate_after_run(5_000_000, 5_000_000, None, 600.0, 5_000_000) == 5_000_000
    assert bitrate_after_run(1_250_000, 5_000_000, None, 20.0, 1_250_000) == 1_250_000


def test_a_clean_minute_that_never_pressed_its_cap_keeps_the_bitrate() -> None:
    # 2026-12-18: 110 s clean at 1.25 Mbit/s, doubled with nothing to gain, fell behind within seconds.
    assert bitrate_after_run(1_250_000, 5_000_000, None, 109.5, 300_000) == 1_250_000


def test_demo_server_refuses_h264_and_keeps_jpeg(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    app = create_app(AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942"))
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/stream?token={cfg.pair_token}&codec=h264") as ws:
            msg = ws.receive()
            assert msg["type"] == "websocket.close"
            assert msg["code"] == CLOSE_UNSUPPORTED
        with client.websocket_connect(f"/ws/stream?token={cfg.pair_token}&codec=vp9") as ws:
            assert ws.receive()["code"] == CLOSE_UNSUPPORTED
        with client.websocket_connect(f"/ws/stream?token={cfg.pair_token}&codec=jpeg") as ws:
            assert ws.receive_bytes()[:2] in (b"\xff\xd8", b"RI")  # JPEG or WebP


def _nal_types(annex_b: bytes) -> list[int]:
    types: list[int] = []
    i = 0
    while i + 4 < len(annex_b):
        if annex_b[i : i + 4] == b"\x00\x00\x00\x01":
            types.append(annex_b[i + 4] & 0x1F)
            i += 4
        else:
            i += 1
    return types


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS daemon")
async def test_real_encoder_starts_on_a_keyframe_and_feeds_the_cache() -> None:
    """Reads the real screen (read-only) through `airtap-mac stream-h264`; needs Screen Recording rights."""
    stream = NativeH264Stream(fps=30, max_width=1280, bitrate=4_000_000)
    await stream.start()
    try:
        first_video: H264Packet | None = None
        got_jpeg = False
        async with asyncio.timeout(5):
            while first_video is None or not got_jpeg:
                packet = await stream.read_packet()
                assert packet is not None, "stream-h264 ended early (Screen Recording permission?)"
                if packet.kind is H264PacketKind.CACHE_JPEG:
                    assert packet.payload[:2] == b"\xff\xd8"
                    got_jpeg = True
                elif first_video is None:
                    first_video = packet
        assert first_video.kind is H264PacketKind.KEY
        assert _nal_types(first_video.payload)[:3] == [7, 8, 5]  # SPS, PPS, IDR slice
    finally:
        await stream.stop()


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS daemon")
async def test_h264_interrupted_before_its_first_frame_never_hangs() -> None:
    """Another capture exiting while this one starts stops it before its first frame; on a still screen the
    restarted capture can stay silent. The daemon must then end (the phone reconnects), never hang."""
    binary = str(Path(__file__).resolve().parents[1] / "airtap" / "bin" / "airtap-mac")
    other = await asyncio.create_subprocess_exec(
        binary, "stream", "24", "1280", "72", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    await asyncio.sleep(1.0)
    stream = NativeH264Stream(fps=24, max_width=1280, bitrate=4_000_000)
    await stream.start()
    # The other capture may already have ended: starting this one can stop it too.
    with contextlib.suppress(ProcessLookupError):
        other.terminate()
    await other.wait()
    first: list[H264Packet] = []

    async def read_first() -> None:
        packet = await stream.read_packet()
        if packet is not None:
            first.append(packet)

    try:
        # Either the screen arrives or the process ends: 3 s deadline plus margin, never silence.
        await asyncio.wait_for(read_first(), timeout=6.0)
    finally:
        await stream.stop()


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS daemon")
async def test_h264_survives_another_capture_process_exiting() -> None:
    """Another airtap-mac capture exiting stops this one's ScreenCaptureKit stream ("application
    connection interrupted"); the daemon restarts its capture and the same encoder carries on."""
    stream = NativeH264Stream(fps=24, max_width=1280, bitrate=4_000_000)
    await stream.start()
    arrivals: list[float] = []

    async def read_video() -> None:
        while (packet := await stream.read_packet()) is not None:
            if packet.kind is not H264PacketKind.CACHE_JPEG:
                arrivals.append(time.monotonic())

    reader = asyncio.create_task(read_video())
    try:
        await asyncio.sleep(1.0)
        assert arrivals, "stream-h264 sent nothing"
        other = await asyncio.create_subprocess_exec(
            str(Path(__file__).resolve().parents[1] / "airtap" / "bin" / "airtap-mac"),
            "stream",
            "24",
            "1280",
            "72",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.sleep(1.5)
        other.terminate()
        await other.wait()
        exited = time.monotonic()
        await asyncio.sleep(3.0)
        assert not reader.done(), "stream-h264 ended when the other capture exited"
        # A restarted capture delivers a fresh frame plus the still-screen refinements (7 at least).
        assert len([t for t in arrivals if t > exited + 0.5]) >= 5
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader
        await stream.stop()


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS daemon")
async def test_h264_keeps_streaming_when_the_encoder_drops_a_frame() -> None:
    """At a low bitrate VideoToolbox drops frames it cannot fit (status noErr, no output). The daemon used to exit on
    that, so after the server lowered the bitrate every reconnect died at once (2026-12-17: the phone looped on 1011).
    Reads the real screen (read-only)."""
    stream = NativeH264Stream(fps=24, max_width=1710, bitrate=300_000)
    await stream.start()
    try:
        packets = 0
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3):
                while True:
                    packet = await stream.read_packet()
                    assert packet is not None, f"stream-h264 exited after {packets} packets"
                    packets += 1
        assert packets >= 1
    finally:
        await stream.stop()
