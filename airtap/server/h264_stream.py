"""H.264 live view for one WebCodecs client (decision 0002).

`/ws/stream?codec=h264` gets its own `airtap-mac stream-h264` process. Each websocket message is
`[u8 kind][Annex B access unit]`, kind 1 for a keyframe (SPS and PPS first) and 0 for a delta frame;
the first one is always a keyframe. The client sends `ack` after each decoded frame and `ping` as a
heartbeat (answered with `pong`). A client more than `unacked_limit` frames behind is closed with
`CLOSE_BEHIND`; it reconnects and its new process starts on a keyframe, so no frame is ever skipped
inside a group of pictures. The process's JPEG packets refresh the planner's frame cache and never
reach the client.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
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
"""A stream that ran this long without falling behind earns its bitrate back, one doubling at a time."""


def bitrate_after_run(current: int, ceiling: int, close_code: int | None, run_s: float) -> int:
    """The bitrate for the client's next stream, from how its last one ended.

    A phone on a slow link (cellular, the Mac's home upload) owes more than a second of frames during
    motion and is closed with `CLOSE_BEHIND`; at the same bitrate it falls behind again on reconnect
    (real use away from home, 2026-12-17). Halving after each such close and doubling back after a
    clean minute keeps the picture live on the link it has."""
    if close_code == CLOSE_BEHIND:
        return max(MIN_BITRATE, current // 2)
    if run_s >= CLEAN_RUN_S:
        return min(ceiling, current * 2)
    return current


def unacked_limit(fps: int) -> int:
    """How many decoded-but-unacknowledged frames a client may owe: about one second of video."""
    return max(8, fps)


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
        limit: int,
        on_cache_jpeg: Callable[[bytes], None],
    ) -> None:
        self._ws = ws
        self._source = source
        self._limit = limit
        self._on_cache_jpeg = on_cache_jpeg
        self._unacked = 0

    async def run(self) -> int | None:
        """Serve until the client leaves (None) or must be closed (the close code to send)."""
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
            if self._unacked >= self._limit:
                logger.warning("H.264 client fell behind", extra={"unacked": self._unacked, "limit": self._limit})
                return CLOSE_BEHIND
            self._unacked += 1
            try:
                await asyncio.wait_for(self._ws.send_bytes(ws_message(packet)), timeout=SEND_TIMEOUT_S)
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
                elif msg == "ack":
                    self._unacked = max(0, self._unacked - 1)
        except WebSocketDisconnect:
            return
