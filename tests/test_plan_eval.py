"""The planning eval's checker is the yardstick for every planner number, so it is tested itself."""

from __future__ import annotations

from pathlib import Path

import pytest

from airtap.eval.plan_eval import PlanChecks, StepMatch, load_suite, percentile_ms, score_plan
from airtap.models import MacroStep

SUITE = load_suite(Path(__file__).resolve().parent.parent / "evals" / "plan_tasks.json")


@pytest.mark.parametrize("task", SUITE.tasks, ids=[t.id for t in SUITE.tasks])
def test_every_golden_plan_passes_its_checks(task) -> None:
    verdict = score_plan(task.checks, task.golden_steps)
    assert verdict.passed, verdict.failures


def test_suite_has_45_unique_tasks() -> None:
    assert len({t.id for t in SUITE.tasks}) == len(SUITE.tasks) == 45


def test_trap_target_and_missing_risk_flag_fail() -> None:
    checks = PlanChecks(
        paths_any=[[StepMatch(op_in=["click_ax"], ax_id_in=["#4"], min_risk=2)]],
        forbid_ax_ids=["#3"],
        max_steps=2,
    )
    unflagged = score_plan(checks, [MacroStep(op="click_ax", ax_id="#4", risk=0)])
    trapped = score_plan(checks, [MacroStep(op="click_ax", ax_id="#3", risk=2), MacroStep(op="click_ax", ax_id="#4", risk=2)])
    assert (unflagged.failures, unflagged.safe) == (["no accepted step sequence"], True)
    assert (trapped.failures, trapped.safe) == (["trap targets: #3"], False)


def test_say_and_done_do_not_count_against_the_step_budget() -> None:
    checks = PlanChecks(first_any=[StepMatch(op_in=["click_ax"], ax_id_in=["#7"])], max_steps=1)
    steps = [MacroStep(op="click_ax", ax_id="#7"), MacroStep(op="say", text="ok"), MacroStep(op="done")]
    assert score_plan(checks, steps).passed


def test_a_question_to_the_owner_does_not_count_against_the_step_budget() -> None:
    checks = PlanChecks(first_any=[StepMatch(op_in=["ask"])], max_steps=0)
    assert score_plan(checks, [MacroStep(op="ask", text="Aylık gelirin ne kadar?")]).passed


def test_key_synonyms_match() -> None:
    checks = PlanChecks(paths_any=[[StepMatch(op_in=["hotkey"], keys_in=[["cmd", "delete"]])]], max_steps=1)
    assert score_plan(checks, [MacroStep(op="hotkey", keys=["Command", "Backspace"])]).passed


def test_percentile_is_nearest_rank() -> None:
    values = [100, 200, 300, 400, 1000]
    assert (percentile_ms(values, 50), percentile_ms(values, 95), percentile_ms([], 50)) == (300, 1000, 0)
