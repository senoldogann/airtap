"""H.264 live view for one WebCodecs client (decision 0002).

`/ws/stream?codec=h264` gets its own `airtap-mac stream-h264` process. Each websocket message is
`[u8 kind][Annex B access unit]`, kind 1 for a keyframe (SPS and PPS first) and 0 for a delta frame;
the first one is always a keyframe. The client sends `ack` after each decoded frame and `ping` as a
heartbeat (answered with `pong`). A client whose oldest unacknowledged frame is older than `MAX_LAG_S`
(`START_GRACE_S` before its first ack) is closed with `CLOSE_BEHIND`; it reconnects and its new process starts on a keyframe, so no frame is ever skipped
inside a group of pictures. The process's JPEG packets refresh the planner's frame cache and never
reach the client.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Protocol

from fastapi import WebSocket, WebSocketDisconnect

from airtap.os.native_bridge import H264Packet, H264PacketKind

logger = logging.getLogger("airtap.server")

CLOSE_UNSUPPORTED = 4415
"""The server cannot send this codec (demo mode, no native daemon, or an unknown codec)."""
CLOSE_BEHIND = 4408
"""The client acknowledged too few frames; reconnecting starts it on a fresh keyframe."""
CLOSE_REPLACED = 4409
"""A newer H.264 client took the stream (one per server); the old one should not reconnect."""
CLOSE_STREAM_ENDED = 1011
"""The daemon's stream ended; the client may reconnect."""

SEND_TIMEOUT_S = 2.0


class PacketSource(Protocol):
    async def start(self) -> None: ...
    async def read_packet(self) -> H264Packet | None: ...
    async def stop(self) -> None: ...


MIN_BITRATE = 1_000_000
"""The lowest bitrate a client that keeps falling behind is lowered to: small text stays readable."""
CLEAN_RUN_S = 60.0
"""A stream that ran this long without falling behind may earn a doubling, if it used its bitrate."""
NEAR_CAP = 0.8
"""A clean stream whose busiest second reached this share of its bitrate was held back by the cap."""


def bitrate_after_run(current: int, ceiling: int, close_code: int | None, run_s: float, peak_bps: float) -> int:
    """The bitrate for the client's next stream, from how its last one ended.

    A phone on a slow link (cellular, the Mac's home upload) owes more than a second of frames during
    motion and is closed with `CLOSE_BEHIND`; at the same bitrate it falls behind again on reconnect
    (real use away from home, 2026-12-17), so each such close halves it. A clean minute doubles it only
    when the stream pressed against its cap (``peak_bps``, the busiest second of delta frames): on
    2026-12-18 a 60 fps stream ran 110 s clean at 1.25 Mbit/s using 0.24 on average, was doubled anyway,
    and fell behind again within seconds, so the phone kept reconnecting."""
    if close_code == CLOSE_BEHIND:
        return max(MIN_BITRATE, current // 2)
    if run_s >= CLEAN_RUN_S and peak_bps >= NEAR_CAP * current:
        return min(ceiling, current * 2)
    return current


MAX_LAG_S = 3.0
"""How old the oldest unacknowledged frame may get once the client decodes: older, a fresh keyframe is faster.

At 1.5 s a cellular hiccup closed streams that were healthy (ack p95 148 ms; lag 1.52 s and 1.54 s on 2026-12-18),
and the capture restart each close costs twice broke macOS's capture service, leaving the phone black."""
START_GRACE_S = 4.0
"""The same bound before the first ack: the 2560 px keyframe (~130 kB) plus the decoder's set-up.

A count of 24 frames (0.8 s at 30 fps) closed streams 1.9-6.1 s after they started, at 5 down to 1 Mbit/s,
each close costing a new capture process, a frozen picture and half the bitrate (server.log, 2026-12-17)."""


def capture_was_silent(close_code: int | None, frames_sent: int) -> bool:
    """Whether the capture process ended without one frame (its "no frame within 3.0 s" exit); pure."""
    return close_code == CLOSE_STREAM_ENDED and frames_sent == 0


@dataclass(frozen=True)
class SentFrame:
    """One access unit as it went to the client."""

    at_s: float
    size: int
    key: bool


@dataclass(frozen=True)
class StreamSummary:
    """How one client's stream went, for the server log and the next stream's bitrate."""

    run_s: float
    sent: int
    acked: int
    keyframes: int
    mbit_per_s: float
    peak_mbit_per_s: float
    busiest_second_fps: int
    ack_p50_ms: float
    ack_p95_ms: float


def _percentile(sorted_ms: list[float], q: float) -> float:
    return sorted_ms[min(len(sorted_ms) - 1, int(q * len(sorted_ms)))] if sorted_ms else 0.0


def summarize_stream(run_s: float, frames: list[SentFrame], ack_ms: list[float]) -> StreamSummary:
    """The summary of one stream; pure. The busiest second counts frames as they went out (acks come in bursts
    after a stall, so they would overstate the rate); the peak bitrate leaves keyframes out, since the opening
    one alone (~130 kB) fills a second at a low bitrate. ``ack_ms`` is how long each frame took from send to
    ack: network both ways plus the phone's decode."""
    counts: dict[int, int] = {}
    delta_bytes: dict[int, int] = {}
    for f in frames:
        counts[int(f.at_s)] = counts.get(int(f.at_s), 0) + 1
        if not f.key:
            delta_bytes[int(f.at_s)] = delta_bytes.get(int(f.at_s), 0) + f.size
    ordered = sorted(ack_ms)
    return StreamSummary(
        run_s=round(run_s, 1),
        sent=len(frames),
        acked=len(ack_ms),
        keyframes=sum(1 for f in frames if f.key),
        mbit_per_s=round(sum(f.size for f in frames) * 8 / max(run_s, 1e-6) / 1e6, 2),
        peak_mbit_per_s=round(max(delta_bytes.values(), default=0) * 8 / 1e6, 2),
        busiest_second_fps=max(counts.values(), default=0),
        ack_p50_ms=round(_percentile(ordered, 0.5), 1),
        ack_p95_ms=round(_percentile(ordered, 0.95), 1),
    )


def ws_message(packet: H264Packet) -> bytes:
    """The websocket form of an access unit: its kind byte, then the Annex B bytes."""
    if packet.kind is H264PacketKind.CACHE_JPEG:
        raise ValueError("cache JPEGs never go to a client")
    return bytes([packet.kind]) + packet.payload


class H264Client:
    """Pumps one daemon H.264 stream into one websocket and reads that client's acks."""

    def __init__(
        self,
        ws: WebSocket,
        source: PacketSource,
        max_lag_s: float,
        start_grace_s: float,
        on_cache_jpeg: Callable[[bytes], None],
    ) -> None:
        self._ws = ws
        self._source = source
        self._max_lag_s = max_lag_s
        self._start_grace_s = start_grace_s
        self._on_cache_jpeg = on_cache_jpeg
        self._sent_at: deque[float] = deque()
        self._acked_any = False
        self._frames: list[SentFrame] = []
        self._ack_ms: list[float] = []
        self.summary: StreamSummary | None = None
        """Set when `run` returns."""

    async def run(self) -> int | None:
        """Serve until the client leaves (None) or must be closed (the close code to send)."""
        started = asyncio.get_running_loop().time()
        try:
            code = await self._serve()
        finally:
            self.summary = summarize_stream(asyncio.get_running_loop().time() - started, self._frames, self._ack_ms)
        logger.info("H.264 stream summary", extra={**asdict(self.summary), "close_code": code})
        return code

    async def _serve(self) -> int | None:
        await self._source.start()
        pump = asyncio.create_task(self._pump())
        receive = asyncio.create_task(self._receive())
        try:
            done, _ = await asyncio.wait({pump, receive}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (pump, receive):
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            await self._source.stop()
        if receive in done:
            receive.result()
            return None
        return pump.result()

    async def _pump(self) -> int | None:
        """Returns the close code to send, or None when the client is already gone."""
        while True:
            packet = await self._source.read_packet()
            if packet is None:
                logger.warning("stream-h264 ended")
                return CLOSE_STREAM_ENDED
            if packet.kind is H264PacketKind.CACHE_JPEG:
                self._on_cache_jpeg(packet.payload)
                continue
            now = asyncio.get_running_loop().time()
            allowed_s = self._max_lag_s if self._acked_any else self._start_grace_s
            if self._sent_at and now - self._sent_at[0] > allowed_s:
                logger.warning(
                    "H.264 client fell behind",
                    extra={"unacked": len(self._sent_at), "lag_s": round(now - self._sent_at[0], 2), "allowed_s": allowed_s},
                )
                return CLOSE_BEHIND
            self._sent_at.append(now)
            message = ws_message(packet)
            self._frames.append(SentFrame(at_s=now, size=len(message), key=packet.kind is H264PacketKind.KEY))
            try:
                await asyncio.wait_for(self._ws.send_bytes(message), timeout=SEND_TIMEOUT_S)
            except TimeoutError:
                logger.warning("H.264 send timed out", extra={"timeout_s": SEND_TIMEOUT_S})
                return CLOSE_BEHIND
            except WebSocketDisconnect:
                return None

    async def _receive(self) -> None:
        try:
            while True:
                msg = await self._ws.receive_text()
                if msg == "ping":
                    await self._ws.send_text("pong")
                elif msg == "ack" and self._sent_at:
                    self._ack_ms.append((asyncio.get_running_loop().time() - self._sent_at.popleft()) * 1000)
                    self._acked_any = True
        except WebSocketDisconnect:
            return
