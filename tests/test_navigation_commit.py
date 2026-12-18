"""An unconfirmed result must not replay a navigation action that may already have committed."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_unfinished_run import _orchestrator

from airtap.models import ExpectAssertion, MacroPlan, MacroStep
from airtap.os.native_bridge import OUTCOME_UNKNOWN


@pytest.mark.parametrize("case", ["wrong-destination", "reply-lost", "stop"])
async def test_unverified_approved_action_is_not_replayed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    plan = MacroPlan(
        goal="Formu doldur",
        summary="Continuing the form",
        done=True,
        steps=[
            MacroStep(op="click_ax", ax_id="#3", risk=2, expect=ExpectAssertion(ax_changed=True, url_contains="receipt")),
            MacroStep(op="say", text="Receipt opened"),
            MacroStep(op="done", reason="Receipt opened"),
        ],
    )
    orch, turns = _orchestrator(tmp_path, [plan, plan], ["same-screen"])
    clicked = AsyncMock(return_value={"ok": False, OUTCOME_UNKNOWN: True} if case == "reply-lost" else {"ok": True})
    monkeypatch.setattr(orch.daemon, "press_at", clicked)
    monkeypatch.setattr(orch.executor, "_approval_screenshot", AsyncMock(return_value=(None, "image/jpeg")))

    if case == "stop":
        snapshot_async = orch.inspector.snapshot_async

        async def snapshot(*args: Any, **kwargs: Any) -> Any:
            if clicked.await_count:
                orch.abort()
            return await snapshot_async(*args, **kwargs)

        monkeypatch.setattr(orch.inspector, "snapshot_async", snapshot)

    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    approval = AsyncMock(return_value=True)
    result = await orch.handle_goal(goal=plan.goal, emit=emit, request_approval=approval)
    assert clicked.await_count == approval.await_count == len(turns) == 1
    status = "aborted" if case == "stop" else "failed"
    assert result["status"] == status
    terminal = [payload for kind, payload in events if kind == "run_finished"]
    assert len(terminal) == 1 and terminal[0]["status"] == status
    if case != "stop":
        assert "not verify" in terminal[0]["error"]
    assert "Receipt opened" not in [payload.get("text") for kind, payload in events if kind == "assistant_say"]


async def test_stop_during_failed_approved_replan_step_is_not_reported_as_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    initial = MacroPlan(
        goal="Formu doldur",
        summary="Open the local form",
        done=False,
        steps=[MacroStep(op="click_ax", ax_id="#2", risk=0, expect=ExpectAssertion(contains_text="form loaded", wait_ms=120))],
    )
    replan = MacroPlan(
        goal=initial.goal,
        summary="Submit the local form",
        done=True,
        steps=[
            MacroStep(op="click_ax", ax_id="#3", risk=2, expect=ExpectAssertion(url_contains="receipt", wait_ms=120)),
            MacroStep(op="say", text="Receipt opened"),
            MacroStep(op="done"),
        ],
    )
    orch, turns = _orchestrator(tmp_path, [initial, replan], ["same-screen"])
    clicked = AsyncMock(side_effect=[{"ok": True}, {"ok": False, OUTCOME_UNKNOWN: True}])
    monkeypatch.setattr(orch.daemon, "press_at", clicked)
    monkeypatch.setattr(orch.executor, "_approval_screenshot", AsyncMock(return_value=(None, "image/jpeg")))
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))
        if kind == "step_update" and payload.get("status") == "failed" and payload.get("plan_id") == replan.plan_id:
            orch.abort()

    approval = AsyncMock(return_value=True)
    result = await orch.handle_goal(goal=initial.goal, emit=emit, request_approval=approval)
    assert [payload["lane"] for kind, payload in events if kind == "plan_started"] == ["macro_plan", "replan"]
    assert len(turns) == clicked.await_count == 2  # one benign action, one possibly committed action
    assert approval.await_count == 1
    assert [payload["status"] for kind, payload in events if kind == "run_finished"] == ["aborted"]
    assert result["status"] == "aborted"
    assert "Receipt opened" not in [payload.get("text") for kind, payload in events if kind == "assistant_say"]
