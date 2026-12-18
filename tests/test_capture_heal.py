"""The server restarts macOS's capture service when H.264 captures keep ending without a frame: the phone's
live view went black twice on 2026-12-18 until replayd was killed by hand."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import WebSocket

from airtap.config import AirtapConfig
from airtap.os.capture_service import should_restart_capture_service
from airtap.server import app as app_module
from airtap.server.app import AirtapRuntime
from airtap.server.h264_stream import CLOSE_BEHIND, CLOSE_STREAM_ENDED, StreamSummary, capture_was_silent


def test_only_a_capture_that_ended_without_a_frame_counts_as_silent() -> None:
    assert capture_was_silent(CLOSE_STREAM_ENDED, 0)
    assert not capture_was_silent(CLOSE_STREAM_ENDED, 12)  # it streamed, then the process ended
    assert not capture_was_silent(None, 0)  # the phone left before the first frame
    assert not capture_was_silent(CLOSE_BEHIND, 0)


def test_the_service_restarts_after_two_silent_captures_at_most_once_a_minute() -> None:
    assert not should_restart_capture_service(1, 3600.0)
    assert should_restart_capture_service(2, 60.0)
    assert not should_restart_capture_service(5, 59.0)


def _summary(sent: int) -> StreamSummary:
    return StreamSummary(
        run_s=3.2,
        sent=sent,
        acked=sent,
        keyframes=0,
        mbit_per_s=0.0,
        peak_mbit_per_s=0.0,
        busiest_second_fps=0,
        ack_p50_ms=0.0,
        ack_p95_ms=0.0,
    )


class _Client:
    """Stands in for H264Client: ends at once with the next scripted (close code, frames sent)."""

    script: list[tuple[int | None, int]] = []

    def __init__(self, ws: Any, source: Any, max_lag_s: float, start_grace_s: float, on_cache_jpeg: Any) -> None:
        self.summary: StreamSummary | None = None

    async def run(self) -> int | None:
        code, sent = _Client.script.pop(0)
        self.summary = _summary(sent)
        return code


class _NoSource:
    def __init__(self, fps: int, max_width: int, bitrate: int) -> None:
        self.bitrate = bitrate


class _Phone:
    async def close(self, code: int) -> None:
        return None


async def _serve(runtime: AirtapRuntime, script: list[tuple[int | None, int]]) -> None:
    _Client.script = list(script)
    for _ in script:
        await runtime.serve_h264(cast(WebSocket, _Phone()))


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AirtapRuntime:
    monkeypatch.setattr(app_module, "H264Client", _Client)
    monkeypatch.setattr(app_module, "NativeH264Stream", _NoSource)
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    return AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")


async def test_two_silent_captures_restart_the_service_once(runtime: AirtapRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    restarts: list[str] = []
    monkeypatch.setattr(app_module, "restart_capture_service", lambda: restarts.append("replayd"))
    # The 07:57 pattern: a silent capture, the phone leaving early (not counted), another silent capture.
    await _serve(runtime, [(CLOSE_STREAM_ENDED, 0), (None, 0), (CLOSE_STREAM_ENDED, 0)])
    assert restarts == ["replayd"]
    await _serve(runtime, [(CLOSE_STREAM_ENDED, 0), (CLOSE_STREAM_ENDED, 0)])  # within the minute: no second kill
    assert restarts == ["replayd"]


async def test_a_capture_that_streams_resets_the_count(runtime: AirtapRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    restarts: list[str] = []
    monkeypatch.setattr(app_module, "restart_capture_service", lambda: restarts.append("replayd"))
    await _serve(runtime, [(CLOSE_STREAM_ENDED, 0), (CLOSE_BEHIND, 900), (CLOSE_STREAM_ENDED, 0)])
    assert restarts == []
    await asyncio.sleep(0)
