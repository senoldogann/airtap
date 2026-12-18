"""A question to the owner pauses the run as `needs_input`, and the owner's next message continues the same task."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from airtap.engine.ask import continued_goal, steps_through_ask
from airtap.models import MacroPlan, MacroStep
from tests.test_unfinished_run import _orchestrator

_GOAL = "Bu formdaki aylık gelir alanını benim bilgilerimle doldur"
_QUESTION = "Profilinde aylık gelir yok: aylık gelirin ne kadar?"


def test_the_continued_goal_carries_the_task_the_question_and_the_answer() -> None:
    assert continued_goal(_GOAL, _QUESTION, "3000 dolar") == (
        "Bu formdaki aylık gelir alanını benim bilgilerimle doldur\n"
        'OWNER_ANSWER (to your question "Profilinde aylık gelir yok: aylık gelirin ne kadar?"): 3000 dolar'
    )


def test_the_eval_task_uses_the_goal_the_server_builds() -> None:
    suite = json.loads(Path("evals/plan_tasks.json").read_text(encoding="utf-8"))
    task = next(t for t in suite["tasks"] if t["id"] == "continues-with-answer")
    assert task["goal"] == continued_goal(_GOAL, _QUESTION, "3000 dolar")


def test_nothing_runs_after_a_question() -> None:
    steps = [
        MacroStep(op="click_ax", ax_id="#2"),
        MacroStep(op="ask", text="Hangi gün?"),
        MacroStep(op="click_ax", ax_id="#4"),
        MacroStep(op="done"),
    ]
    assert [s.op for s in steps_through_ask(steps)] == ["click_ax", "ask"]
    assert len(steps) == 4


def test_a_plan_without_a_question_is_kept_whole() -> None:
    steps = [MacroStep(op="click_ax", ax_id="#2"), MacroStep(op="done")]
    assert steps_through_ask(steps) == steps


def _plan(steps: list[MacroStep]) -> MacroPlan:
    return MacroPlan(goal=_GOAL, summary="Gelir alanı.", done=False, steps=steps)


async def test_a_question_pauses_the_run_and_the_answer_continues_the_same_task(tmp_path: Path) -> None:
    plans = [
        _plan([MacroStep(op="click_ax", ax_id="#3", risk=0), MacroStep(op="ask", text=_QUESTION), MacroStep(op="done")]),
        _plan([MacroStep(op="done", reason="Dolduruldu")]),
        _plan([MacroStep(op="done", reason="Kontrol edildi")]),
    ]
    orch, _turns = _orchestrator(tmp_path, plans, [f"page-{i}" for i in range(40)])
    asked: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> MacroPlan:
        asked.append(kwargs)
        return plans[len(asked) - 1]

    orch.planner.plan = record  # type: ignore[method-assign]  # records what each run asks the planner
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def deny(_req: object) -> bool:
        return False

    first = await orch.handle_goal(goal=_GOAL, emit=emit, request_approval=deny)
    finished = [p for k, p in events if k == "run_finished"]
    assert first["status"] == "needs_input"
    assert finished[-1]["status"] == "needs_input"
    assert ("assistant_say", {"text": _QUESTION, "audio_b64": None}) in events
    # The done planned after the question never ran.
    assert not any(k == "step_update" and p["step_id"] == plans[0].steps[2].id for k, p in events)

    second = await orch.handle_goal(goal="3000 dolar", emit=emit, request_approval=deny)
    assert second["status"] == "completed"
    assert asked[1]["goal"] == continued_goal(_GOAL, _QUESTION, "3000 dolar")
    assert any(_QUESTION in line for line in asked[1]["turn_history"])

    third = await orch.handle_goal(goal="Sayfadaki formu kontrol et", emit=emit, request_approval=deny)
    assert third["status"] == "completed"
    assert asked[2]["goal"] == "Sayfadaki formu kontrol et"
