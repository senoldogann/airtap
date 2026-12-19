"""A valid-looking provider response with no steps must not complete a partially finished run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_unfinished_run import _orchestrator, _run

from airtap.engine.planner import MacroPlanner
from airtap.models import MacroPlan

_FIRST = {
    "summary": "Opening the next page",
    "done": False,
    "steps": [
        {"op": "click_ax", "ax_id": "#3", "risk": 0},
        {"op": "observe", "reason": "Look at the second page"},
    ],
}
_EMPTY = {"summary": "Nothing to do", "done": True, "steps": []}
_NEXT = {
    "summary": "Continuing from the second page",
    "done": True,
    "steps": [
        {"op": "click_ax", "ax_id": "#4", "risk": 0},
        {"op": "done", "reason": "Second page reached"},
    ],
}


async def _run_with_stub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, responses: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]], list[str], list[str]]:
    orch, _ = _orchestrator(tmp_path, [], [f"page-{n}" for n in range(20)])
    # Keep the actual planner validation, executor, approval callback and run loop. Stub only the provider,
    # AX snapshot and harmless click fixture; no model, browser, or actual input is used.
    monkeypatch.setattr(orch.planner, "plan", MacroPlanner.plan.__get__(orch.planner))
    monkeypatch.setattr(orch.config, "planner_spec", "gemini:test")
    replies = iter(responses)
    prompts: list[str] = []
    clicked: list[str] = []

    async def invoke(*, user_text: str, **_kwargs: Any) -> tuple[dict[str, Any], int, int, int]:
        prompts.append(user_text)
        return next(replies), 0, 0, 0

    async def press(_x: float, _y: float, expected_title: str, expected_role: str) -> dict[str, Any]:
        assert expected_role == "AXLink"
        clicked.append(expected_title)
        return {"ok": True}

    monkeypatch.setattr(orch.planner, "_invoke_provider", invoke)
    assert orch.daemon is not None
    monkeypatch.setattr(orch.daemon, "press_at", press)
    result, events = await _run(orch)
    return result, events, prompts, clicked


@pytest.mark.parametrize("repair_has_steps", [True, False], ids=["continue-current-task", "stop-without-false-success"])
async def test_empty_follow_up_is_repaired_once_before_finishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repair_has_steps: bool
) -> None:
    result, events, prompts, clicked = await _run_with_stub(
        tmp_path, monkeypatch, [_FIRST, _EMPTY, _NEXT if repair_has_steps else {**_EMPTY, "done": False}]
    )
    terminal = [payload for kind, payload in events if kind == "run_finished"]
    assert len(terminal) == 1
    assert len(prompts) == 3, f"empty follow-up needs one repair, got {len(prompts)} provider calls and {result['status']}"
    assert prompts[2].startswith(prompts[1]), "repair keeps the current snapshot, goal and prior steps"
    assert "SCHEMA_REPAIR_REQUIRED" in prompts[2]
    assert clicked == (["Link 3", "Link 4"] if repair_has_steps else ["Link 3"]), "do not replay the prior action"
    assert result["status"] == terminal[0]["status"] == ("completed" if repair_has_steps else "failed")
    if not repair_has_steps:
        assert "at least one step" in terminal[0]["error"]


@pytest.mark.parametrize("ask", [False, True], ids=["observed-done", "asking-for-missing-input"])
async def test_nonempty_terminal_continuation_does_not_spend_a_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ask: bool) -> None:
    question = "Hangi alanı doldurmamı istersin?"
    terminal_plan = {
        "summary": "",
        "done": True,
        "steps": [{"op": "say", "text": question}] if ask else [{"op": "done", "reason": "The requested page is visible"}],
    }
    result, events, prompts, clicked = await _run_with_stub(tmp_path, monkeypatch, [_FIRST, terminal_plan])
    assert len(prompts) == 2 and clicked == ["Link 3"]
    assert result["status"] == "completed"  # preserve the current terminal contract for an explicit clarification
    if ask:
        assert [p["text"] for kind, p in events if kind == "assistant_say"].count(question) == 1


async def test_empty_preset_plan_is_never_an_execution_receipt(tmp_path: Path) -> None:
    orch, turns = _orchestrator(tmp_path, [MacroPlan(goal="Formu doldur", done=True)], ["unchanged"])
    result, events = await _run(orch)
    assert turns == [0] and result["status"] == "failed"
    terminal = [payload for kind, payload in events if kind == "run_finished"]
    assert len(terminal) == 1
    assert "görev tamamlanmadı" in terminal[0]["error"]
    assert not [kind for kind, _ in events if kind == "plan_started"]
