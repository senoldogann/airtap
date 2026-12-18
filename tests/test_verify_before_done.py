"""A plan of clicks and keys is done only once the screen shows it, and ⌘Q quits the app as its Quit menu does.

On 2026-12-18 "Chrome'u kapat" ran three times: ⌘Q (Chrome only showed "Hold ⌘Q to quit"), five ⌘W in one
millisecond, then ⇧⌘W. Each plan said "kapatıldı" and done before anything ran, and Chrome kept running."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from airtap.models import DesktopSnapshot, MacroPlan, MacroStep
from airtap.os import executor as executor_module
from airtap.os.executor import NO_EFFECT, SpeculativeExecutor, is_quit_hotkey, needs_effect_check, screen_moved
from airtap.os.perception import AXInspector


def _plan(*steps: MacroStep) -> MacroPlan:
    return MacroPlan(goal="Chrome sekmelerini kapat", summary="Kapatıyorum.", done=True, steps=list(steps))


_CLOSE = MacroStep(op="hotkey", keys=["cmd", "w"], risk=0)
_SAY = MacroStep(op="say", text="Chrome sekmeleri kapatıldı.")
_DONE = MacroStep(op="done", reason="Kapatıldı")


def test_only_click_and_key_plans_that_end_in_done_are_checked() -> None:
    assert needs_effect_check(_plan(MacroStep(op="focus_app", app="Google Chrome"), _CLOSE, _CLOSE, _SAY, _DONE))
    assert not needs_effect_check(_plan(_CLOSE, _SAY))  # no done: the next turn looks anyway
    assert not needs_effect_check(_plan(MacroStep(op="type", text="merhaba"), _DONE))  # a typed value may not show
    assert not needs_effect_check(_plan(MacroStep(op="hotkey", keys=["cmd", "c"]), _DONE))  # a copy shows nothing
    assert not needs_effect_check(_plan(MacroStep(op="key", name="down"), _DONE))  # caret only


def test_quit_hotkey_and_screen_moved() -> None:
    assert is_quit_hotkey(["command", "q"]) and is_quit_hotkey(["q", "cmd"])
    assert not is_quit_hotkey(["cmd", "shift", "q"])
    same = DesktopSnapshot(front_app="Google Chrome", window_title="Yeni Sekme", ax_hash="a")
    assert not screen_moved(same, same.model_copy())
    assert screen_moved(same, same.model_copy(update={"ax_hash": "b"}))
    assert screen_moved(same, same.model_copy(update={"front_app": "Finder"}))


class _Daemon:
    def __init__(self) -> None:
        self.hotkeys: list[list[str]] = []

    async def hotkey(self, keys: list[str]) -> dict[str, Any]:
        self.hotkeys.append(keys)
        return {"ok": True}

    async def front_app(self) -> dict[str, Any]:
        return {"ok": True, "front_app": "Google Chrome", "bundle_id": "com.google.Chrome"}


def _executor(daemon: _Daemon, hashes: list[str]) -> SpeculativeExecutor:
    inspector = AXInspector(demo_mode=False)
    shown = iter(hashes)

    async def snapshot(*_args: Any, **_kwargs: Any) -> DesktopSnapshot:
        return DesktopSnapshot(
            front_app="Google Chrome", window_title="Sekmeler", screen_w=1000, screen_h=800, ax_hash=next(shown, hashes[-1])
        )

    inspector.snapshot_async = snapshot  # type: ignore[method-assign]  # no real AX in tests
    return SpeculativeExecutor(inspector, dry_run=False, yolo_mode=True, step_pacing_ms=0, daemon=daemon)  # type: ignore[arg-type]


async def _execute(executor: SpeculativeExecutor, plan: MacroPlan) -> tuple[Any, list[tuple[str, str]]]:
    seen: list[tuple[str, str]] = []

    async def on_step(step: MacroStep, status: str, detail: str, _ms: int) -> None:
        seen.append((step.op, status))

    start = DesktopSnapshot(front_app="Google Chrome", window_title="Sekmeler", screen_w=1000, screen_h=800, ax_hash="tabs")
    res = await executor.execute_plan(plan, start, abort_event=asyncio.Event(), on_step=on_step)
    return res, seen


async def test_keys_that_changed_nothing_are_not_done_and_say_nothing() -> None:
    daemon = _Daemon()
    res, seen = await _execute(_executor(daemon, ["tabs"]), _plan(_CLOSE, _SAY, _DONE))
    assert daemon.hotkeys == [["cmd", "w"]]
    assert res.drifted and res.drift_reason == NO_EFFECT and not res.done_requested
    assert ("say", "done") not in seen and ("say", "skipped") in seen
    assert ("done", "failed") in seen


async def test_keys_that_changed_the_screen_are_done_and_then_said() -> None:
    res, seen = await _execute(_executor(_Daemon(), ["tabs", "tabs", "fewer-tabs"]), _plan(_CLOSE, _SAY, _DONE))
    assert res.done_requested and not res.drifted
    assert seen[-2:] == [("say", "done"), ("done", "done")]


async def test_cmd_q_quits_the_front_app_through_appkit(monkeypatch: pytest.MonkeyPatch) -> None:
    quits: list[str] = []

    def quit_app(bundle_id: str, timeout_s: float) -> bool:
        quits.append(bundle_id)
        return True

    monkeypatch.setattr(executor_module, "quit_app", quit_app)
    monkeypatch.setattr(executor_module.platform, "system", lambda: "Darwin")
    daemon = _Daemon()
    executor = _executor(daemon, ["x"])
    ok, detail = await executor._run_single_step(MacroStep(op="hotkey", keys=["cmd", "q"], risk=0), None, asyncio.Event(), run_dry=False)
    assert quits == ["com.google.Chrome"] and daemon.hotkeys == []
    assert ok and detail == "Quit Google Chrome"


async def test_an_app_that_does_not_quit_fails_the_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor_module, "quit_app", lambda bundle_id, timeout_s: False)
    monkeypatch.setattr(executor_module.platform, "system", lambda: "Darwin")
    ok, detail = await _executor(_Daemon(), ["x"])._run_single_step(
        MacroStep(op="hotkey", keys=["cmd", "q"], risk=0), None, asyncio.Event(), run_dry=False
    )
    assert not ok and "still running" in detail
