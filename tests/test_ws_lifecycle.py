"""Websocket bookkeeping and the receive loop survive slow daemons, lost clients and cancellation.

Audit findings #27 / #28, 2026-12-17."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.os.native_bridge import NativeScreenStream
from airtap.server.app import AirtapRuntime, create_app
from airtap.server.direct_input import DirectInput


class _SlowPointer:
    """A daemon busy with an agent step: the pointer answer comes late."""

    async def pointer_norm(self) -> tuple[float, float]:
        await asyncio.sleep(0.4)
        return 0.25, 0.75

    def release_open_press(self) -> bool:
        return False

    def drop_queued_typing(self) -> int:
        return 0

    async def close(self) -> None:
        return None


def _runtime(tmp_path: Path) -> tuple[AirtapConfig, AirtapRuntime]:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    return cfg, AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")


def test_a_slow_pointer_answer_does_not_hold_up_the_control_loop(tmp_path: Path) -> None:
    cfg, runtime = _runtime(tmp_path)
    runtime.direct_input = cast(DirectInput, _SlowPointer())
    with TestClient(create_app(runtime)) as client, client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:
        ws.send_text(json.dumps({"type": "pointer_where", "payload": {}}))
        ws.send_text(json.dumps({"type": "ping", "payload": {}}))
        seen: list[str] = []
        while "pointer_at" not in seen:
            kind = str(json.loads(ws.receive_text())["type"])
            if kind in ("pong", "pointer_at"):
                seen.append(kind)
        # The ping (a STOP alike) is answered while the pointer question is still waiting on the daemon.
        assert seen == ["pong", "pointer_at"]


def test_a_control_client_lost_during_hello_is_not_left_registered(tmp_path: Path) -> None:
    cfg, runtime = _runtime(tmp_path)

    def broken_hello() -> dict[str, object]:
        raise RuntimeError("client went away during hello")

    with TestClient(create_app(runtime)) as client:
        runtime.hello_payload = broken_hello  # type: ignore[method-assign]  # fail the first send
        with pytest.raises(RuntimeError), client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:
            ws.receive_text()
        assert runtime.control_clients == set()


def test_a_stream_client_lost_before_its_first_frame_is_not_left_registered(tmp_path: Path) -> None:
    cfg, runtime = _runtime(tmp_path)

    def broken_frame() -> bytes | None:
        raise RuntimeError("client went away before the first frame")

    with TestClient(create_app(runtime)) as client:
        runtime.screen.get_latest_frame_raw = broken_frame  # type: ignore[method-assign]  # fail the first send
        with pytest.raises(RuntimeError), client.websocket_connect(f"/ws/stream?token={cfg.pair_token}") as ws:
            ws.receive_bytes()
        assert runtime.stream_clients == set()


async def test_cancelling_the_stream_reader_is_not_mistaken_for_a_stream_end() -> None:
    class _Proc:
        stdout = asyncio.StreamReader()  # a capture process that has not written a frame yet

    stream = NativeScreenStream(fps=12, max_width=1280, quality=65)
    stream._proc = cast(asyncio.subprocess.Process, _Proc())
    task = asyncio.create_task(stream.read_frame())
    await asyncio.sleep(0)
    task.cancel()
    # Returning None here made the stream loop restart capture instead of stopping.
    with pytest.raises(asyncio.CancelledError):
        await task
