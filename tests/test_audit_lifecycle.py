"""Lifecycle defects from the 2026-12-18 audit: a replaced H.264 stream, a switch to dry run mid-run, a double-Esc
watcher that gave up, and a reflex call that outlived STOP. Each test fails on the code before the fix."""

from __future__ import annotations

import asyncio
import stat
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import WebSocket

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import _await_reflex_bounded
from airtap.models import MacroPlan, MacroStep, ReflexDecision
from airtap.os import native_bridge
from airtap.os.native_bridge import GlobalEscWatcher, esc_restart_delay
from airtap.server import app as app_module
from airtap.server.app import AirtapRuntime
from airtap.server.h264_stream import CLOSE_BEHIND, StreamSummary


def _runtime(tmp_path: Path) -> AirtapRuntime:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    return AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")


class _PhoneSocket:
    async def close(self, code: int) -> None:
        return None


class _ScriptedClient:
    """Stands in for H264Client: each stream ends when its test says so, with the code it is given."""

    ends: dict[int, asyncio.Future[int | None]] = {}

    def __init__(self, ws: Any, source: Any, max_lag_s: float, start_grace_s: float, on_cache_jpeg: Any) -> None:
        self.summary: StreamSummary | None = None
        self._end: asyncio.Future[int | None] = asyncio.get_running_loop().create_future()
        _ScriptedClient.ends[id(ws)] = self._end

    async def run(self) -> int | None:
        return await self._end


class _NoSource:
    def __init__(self, fps: int, max_width: int, bitrate: int) -> None:
        self.bitrate = bitrate


async def test_a_replaced_stream_leaves_the_new_streams_bitrate_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "H264Client", _ScriptedClient)
    monkeypatch.setattr(app_module, "NativeH264Stream", _NoSource)
    runtime = _runtime(tmp_path)
    start = runtime._h264_bitrate
    old_phone, new_phone = _PhoneSocket(), _PhoneSocket()
    old = asyncio.create_task(runtime.serve_h264(cast(WebSocket, old_phone)))
    await asyncio.sleep(0)
    new = asyncio.create_task(runtime.serve_h264(cast(WebSocket, new_phone)))  # replaces the old stream
    await asyncio.sleep(0)

    _ScriptedClient.ends[id(new_phone)].set_result(CLOSE_BEHIND)  # the new phone's link falls behind: halve
    assert await new == CLOSE_BEHIND
    halved = runtime._h264_bitrate
    assert halved < start
    _ScriptedClient.ends[id(old_phone)].set_result(None)  # the replaced stream winds down last
    assert await old is None
    assert runtime._h264_bitrate == halved


async def test_switching_a_live_run_to_dry_run_stops_it(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    runtime.executor.dry_run = False  # as with `airtap start --live`; the demo inspector is never posted to here
    running = asyncio.create_task(asyncio.Event().wait())
    runtime._active_tasks.add(running)
    runtime.set_run_mode(True, False)
    await asyncio.sleep(0)
    assert running.cancelled()
    assert runtime.executor.dry_run is True


async def test_switching_dry_run_to_dry_run_leaves_the_run_alone(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    running = asyncio.create_task(asyncio.Event().wait())
    runtime._active_tasks.add(running)
    runtime.set_run_mode(True, False)
    await asyncio.sleep(0)
    assert not running.done()
    running.cancel()


def test_the_esc_watcher_backs_off_up_to_a_minute_and_never_gives_up() -> None:
    assert [esc_restart_delay(n) for n in (1, 2, 3, 4, 5, 6, 7, 20)] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]


async def test_the_esc_watcher_keeps_restarting_and_reports_each_armed_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    launches = tmp_path / "launches"
    script = tmp_path / "airtap-mac"
    script.write_text(f'#!/bin/sh\necho x >> "{launches}"\necho \'{{"event":"ready"}}\'\nexit 1\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(native_bridge, "NATIVE_BIN", script)
    monkeypatch.setattr(native_bridge, "has_native_binary", lambda: True)
    monkeypatch.setattr(native_bridge, "esc_restart_delay", lambda failures: 0.01)
    armed: list[bool] = []
    watcher = GlobalEscWatcher(on_kill=lambda: None, on_armed=armed.append)
    await watcher.start()
    for _ in range(200):
        if launches.exists() and len(launches.read_text().splitlines()) >= 6:
            break
        await asyncio.sleep(0.02)
    await watcher.stop()
    assert len(launches.read_text().splitlines()) >= 6  # the old loop stopped for good after 4
    assert armed[:4] == [True, False, True, False]


async def test_a_stopped_run_cancels_its_reflex_call() -> None:
    reflex_task: asyncio.Task[ReflexDecision] = asyncio.create_task(_never_answers())
    plan_task: asyncio.Task[MacroPlan] = asyncio.create_task(_plan_in(0.0))
    waiting = asyncio.create_task(
        _await_reflex_bounded(reflex_task, plan_task, DecisionGate(demo_mode=True), "Open apple.com", _empty(), None, 30.0)
    )
    await asyncio.sleep(0.05)  # the plan is done; the reflex has 30 s of grace left
    waiting.cancel()  # STOP
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert reflex_task.cancelled()


async def test_a_run_stopped_before_either_answer_cancels_its_reflex_call() -> None:
    reflex_task: asyncio.Task[ReflexDecision] = asyncio.create_task(_never_answers())
    plan_task: asyncio.Task[MacroPlan] = asyncio.create_task(_plan_in(30.0))
    waiting = asyncio.create_task(
        _await_reflex_bounded(reflex_task, plan_task, DecisionGate(demo_mode=True), "Open apple.com", _empty(), None, 30.0)
    )
    await asyncio.sleep(0.02)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert reflex_task.cancelled()
    plan_task.cancel()


async def _never_answers() -> ReflexDecision:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


async def _plan_in(seconds: float) -> MacroPlan:
    await asyncio.sleep(seconds)
    return MacroPlan(goal="Open apple.com", summary="Opening", steps=[MacroStep(op="open_url", url="https://apple.com", risk=0)])


def _empty() -> Any:
    from airtap.models import DesktopSnapshot

    return DesktopSnapshot(front_app="Safari", window_title="", screen_w=1440, screen_h=900, elements=[])
