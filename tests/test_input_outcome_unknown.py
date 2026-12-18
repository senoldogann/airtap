"""An input op the daemon received but never answered may have run: the executor reports it and never
posts the same click, keys or text a second time another way. Audit finding, 2026-12-18."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from airtap.models import MacroStep
from airtap.os.executor import SpeculativeExecutor
from airtap.os.native_bridge import NativeDaemonClient, outcome_unknown
from airtap.os.perception import AXInspector


class _SilentDaemon(NativeDaemonClient):
    """Every request reaches the daemon (which may act on it) and no reply comes back in time."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    async def _send_rpc(self, op: str, timeout_s: float = 2.5, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(op)
        raise TimeoutError(f"airtap-mac '{op}' timed out after {timeout_s}s")

    async def _kill_proc(self) -> None:
        return None


def _executor(daemon: _SilentDaemon, injected: list[str]) -> SpeculativeExecutor:
    executor = SpeculativeExecutor(AXInspector(demo_mode=False), dry_run=False, step_pacing_ms=0, daemon=daemon)
    executor._inject_click = lambda x, y: injected.append("click")  # type: ignore[method-assign]  # record, never post
    executor._inject_key = lambda key, mods=None: injected.append("key") or True  # type: ignore[method-assign]
    executor._inject_text_interruptible = lambda text, enter, abort: injected.append("text") or True  # type: ignore[method-assign]
    return executor


async def test_an_unanswered_input_op_is_sent_once_and_marked_unknown() -> None:
    daemon = _SilentDaemon()
    res = await daemon.call("mouse_click", x=1.0, y=2.0, button="left", clicks=1)
    assert daemon.sent == ["mouse_click"]
    assert res["ok"] is False and outcome_unknown(res)


async def test_an_unanswered_read_is_retried_and_not_marked_unknown() -> None:
    daemon = _SilentDaemon()
    res = await daemon.call("front_app")
    assert daemon.sent == ["front_app", "front_app"]
    assert res["ok"] is False and not outcome_unknown(res)


@pytest.mark.parametrize(
    "step",
    [
        MacroStep(op="click_xy", x=640, y=300, space="screen_pt"),
        MacroStep(op="type", text="hello"),
        MacroStep(op="hotkey", keys=["cmd", "return"]),
        MacroStep(op="key", name="Return"),
    ],
    ids=["click", "type", "hotkey", "key"],
)
async def test_the_executor_never_repeats_an_input_whose_outcome_is_unknown(step: MacroStep) -> None:
    injected: list[str] = []
    ok, detail = await _executor(_SilentDaemon(), injected)._run_single_step(step, None, asyncio.Event(), run_dry=False)
    assert injected == []
    assert ok is False
    assert "no answer" in detail
