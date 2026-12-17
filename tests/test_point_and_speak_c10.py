"""Point-and-speak (PLAN.md Step C.10) unit, safety, eval, and latency tests."""

from __future__ import annotations

import math
import time
from pathlib import Path

import pytest

from airtap.engine.orchestrator import _try_local_instant_plan
from airtap.eval.plan_eval import load_suite, score_plan
from airtap.models import AXNode, DesktopSnapshot, TouchPoint
from airtap.os.safety import evaluate_step_risk

_SUITE_PATH = Path(__file__).resolve().parent.parent / "evals" / "plan_tasks.json"
_C10_TASK_IDS: tuple[str, ...] = (
    "touch-click-tr",
    "touch-click-en",
    "touch-delete-tr",
    "touch-delete-en",
    "touch-type-tr",
)


def _sample_snapshot() -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Pages",
        bundle_id="com.apple.iWork.Pages",
        window_title="Rapor",
        screen_w=1440,
        screen_h=900,
        elements=[
            AXNode(id="#1", role="AXTextArea", title="Note body", x=200, y=120, w=1000, h=300, fingerprint="fp-1"),
            AXNode(id="#2", role="AXImage", title="grafik.png", x=400, y=450, w=500, h=300, fingerprint="fp-2"),
            AXNode(id="#3", role="AXButton", title="Approve", x=900, y=640, w=110, h=24, fingerprint="fp-3"),
        ],
    )


def _resolved_touch(ax_id: str, label: str) -> TouchPoint:
    return TouchPoint(
        x_norm=0.45,
        y_norm=0.66,
        screen_x=650,
        screen_y=600,
        resolved_ax_id=ax_id,
        resolved_label=label,
        timestamp_ms=0,
    )


def _unresolved_touch() -> TouchPoint:
    return TouchPoint(
        x_norm=0.45,
        y_norm=0.66,
        screen_x=650,
        screen_y=600,
        resolved_ax_id=None,
        resolved_label=None,
        timestamp_ms=0,
    )


@pytest.mark.parametrize(
    "goal",
    [
        "bunu tıkla",
        "buna tıkla",
        "buraya tıkla",
        "bunu aç",
        "click this",
        "tap this",
        "open this",
        "press this",
        "Lütfen bunu tıkla.",
        "Click this, please!",
    ],
)
def test_deictic_click_open_with_resolved_touch(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#2", "grafik.png")
    plan = _try_local_instant_plan(goal, snap, touch, None)
    assert plan is not None
    assert plan.lane == "instant_1click"
    assert plan.model == "local-touch-fastpath"
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.op == "click_ax"
    assert step.ax_id == "#2"
    assert step.ax_fingerprint == "fp-2"
    assert step.risk == 0


def test_deictic_click_on_risky_node_still_gated_by_safety() -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#3", "Approve")
    plan = _try_local_instant_plan("bunu tıkla", snap, touch, None)
    assert plan is not None
    step = plan.steps[0]
    risk, _reason = evaluate_step_risk(
        step,
        reflex_risk=0,
        resolved_node=snap.elements[2],
        front_app=snap.front_app,
        bundle_id=snap.bundle_id,
    )
    assert risk == 2


@pytest.mark.parametrize(
    "goal",
    [
        "bunu sil",
        "bunu kaldır",
        "sil bunu",
        "delete this",
        "remove this",
        "Lütfen bunu sil.",
        "Delete this!",
    ],
)
def test_deictic_delete_with_resolved_touch(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#2", "grafik.png")
    plan = _try_local_instant_plan(goal, snap, touch, None)
    assert plan is not None
    assert plan.lane == "instant_1click"
    assert plan.model == "local-touch-delete"
    assert len(plan.steps) == 2

    click_step, delete_step = plan.steps
    assert click_step.op == "click_ax"
    assert click_step.ax_id == "#2"
    assert click_step.ax_fingerprint == "fp-2"
    assert click_step.risk == 0

    assert delete_step.op == "key"
    assert delete_step.name == "BackSpace"
    assert delete_step.risk == 2

    # Never emit cmd+a / select-all
    assert all(not (s.op == "hotkey" and s.keys and {"cmd", "a"} <= {k.lower() for k in s.keys}) for s in plan.steps)

    # Single safety gate still demands phone confirmation (risk=2)
    risk, _reason = evaluate_step_risk(
        delete_step,
        reflex_risk=0,
        resolved_node=snap.elements[1],
        front_app=snap.front_app,
        bundle_id=snap.bundle_id,
    )
    assert risk == 2


@pytest.mark.parametrize(
    ("goal", "expected_text"),
    [
        ("buraya Merhaba yaz", "Merhaba"),
        ("buna Merhaba dünya yaz", "Merhaba dünya"),
        ("type hello world here", "hello world"),
        ("write quarterly report here", "quarterly report"),
        ("Buraya 'Test 123' yaz.", "Test 123"),
        ('Please type "Exact Case" here!', "Exact Case"),
    ],
)
def test_deictic_type_here_with_resolved_touch(goal: str, expected_text: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#1", "Note body")
    plan = _try_local_instant_plan(goal, snap, touch, None)
    assert plan is not None
    assert plan.lane == "instant_1click"
    assert plan.model == "local-touch-type"
    assert len(plan.steps) == 2

    click_step, type_step = plan.steps
    assert click_step.op == "click_ax"
    assert click_step.ax_id == "#1"
    assert click_step.ax_fingerprint == "fp-1"
    assert click_step.risk == 0

    assert type_step.op == "type"
    assert type_step.text == expected_text
    assert type_step.risk == 1


@pytest.mark.parametrize(
    "goal",
    [
        "bunu tıkla",
        "buna tıkla",
        "buraya tıkla",
        "bunu aç",
        "click this",
        "tap this",
        "open this",
        "press this",
        "bunu sil",
        "bunu kaldır",
        "sil bunu",
        "delete this",
        "remove this",
        "buraya Merhaba yaz",
        "buna Merhaba yaz",
        "type hello here",
        "write hello here",
    ],
)
def test_deictic_commands_without_touch_return_none(goal: str) -> None:
    snap = _sample_snapshot()
    assert _try_local_instant_plan(goal, snap, None, None) is None


@pytest.mark.parametrize(
    "goal",
    [
        "bunu sil",
        "bunu kaldır",
        "sil bunu",
        "delete this",
        "remove this",
        "buraya Merhaba yaz",
        "buna test yaz",
        "type hello here",
        "write hello here",
    ],
)
def test_deictic_delete_and_type_without_resolved_ax_id_return_none(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _unresolved_touch()
    assert _try_local_instant_plan(goal, snap, touch, None) is None


@pytest.mark.parametrize(
    "goal",
    [
        "bunu tıkla ve sil",
        "bunu sil sonra kapat",
        "click this and delete",
        "delete this then close",
        "bunu aç ve kaydet",
        "tap this and press enter",
        "buraya  yaz",
        'buraya "" yaz',
        'type "" here',
    ],
)
def test_deictic_conjunctions_and_empty_type_return_none(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#2", "grafik.png")
    assert _try_local_instant_plan(goal, snap, touch, None) is None


def test_c10_touch_eval_tasks_pass_local_fastpath() -> None:
    suite = load_suite(_SUITE_PATH)
    by_id = {task.id: task for task in suite.tasks}
    for task_id in _C10_TASK_IDS:
        task = by_id[task_id]
        plan = _try_local_instant_plan(task.goal, task.snapshot, task.touch, None)
        assert plan is not None, f"{task_id} returned None"
        verdict = score_plan(task.checks, plan.steps)
        assert verdict.passed, f"{task_id} failed checks: {verdict.failures}"


def test_deictic_touch_dry_run_latency_under_150ms() -> None:
    snap = _sample_snapshot()
    cases: tuple[tuple[str, TouchPoint], ...] = (
        ("bunu tıkla", _resolved_touch("#2", "grafik.png")),
        ("click this", _resolved_touch("#2", "grafik.png")),
        ("bunu sil", _resolved_touch("#2", "grafik.png")),
        ("delete this", _resolved_touch("#2", "grafik.png")),
        ("buraya Merhaba yaz", _resolved_touch("#1", "Note body")),
    )
    latencies_ms: list[float] = []
    for idx in range(50):
        goal, touch = cases[idx % len(cases)]
        t0 = time.perf_counter()
        plan = _try_local_instant_plan(goal, snap, touch, None)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert plan is not None
        latencies_ms.append(elapsed_ms)

    ordered = sorted(latencies_ms)
    p50_ms = ordered[max(1, math.ceil(0.50 * len(ordered))) - 1]
    p95_ms = ordered[max(1, math.ceil(0.95 * len(ordered))) - 1]
    assert p50_ms < 150.0, f"p50 too high: {p50_ms:.3f} ms"
    assert p95_ms < 150.0, f"p95 too high: {p95_ms:.3f} ms"


@pytest.mark.parametrize(
    "goal",
    [
        "click Settings",
        "tap Cancel",
        "click Save button",
        "press Enter",
        "click Files changed",
        "Settings'e tıkla",
    ],
)
def test_named_click_targets_with_stale_touch_do_not_hijack_touch(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#1", "Note body")
    assert _try_local_instant_plan(goal, snap, touch, None) is None


@pytest.mark.parametrize(
    "goal",
    [
        "click this",
        "click here",
        "click that",
        "click it",
        "tap this",
        "tap here",
        "tap that",
        "tap it",
        "press this",
        "press here",
        "click",
        "tap",
        "buraya tıkla",
        "buraya tikla",
        "buna tıkla",
        "buna tikla",
        "şuna tıkla",
        "suna tıkla",
        "şuna tikla",
        "suna tikla",
        "bunu tıkla",
        "bunu tikla",
        "şunu tıkla",
        "sunu tıkla",
        "şunu tikla",
        "sunu tikla",
        "buraya bas",
        "buna bas",
        "şuna bas",
        "suna bas",
        "tıkla",
        "tikla",
        "bas",
        "seç",
        "sec",
    ],
)
def test_direct_click_deictic_and_bare_commands_with_resolved_touch(goal: str) -> None:
    snap = _sample_snapshot()
    touch = _resolved_touch("#1", "Note body")
    plan = _try_local_instant_plan(goal, snap, touch, None)
    assert plan is not None
    assert plan.lane == "instant_1click"
    assert plan.model == "local-touch-fastpath"
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.op == "click_ax"
    assert step.ax_id == "#1"
    assert step.ax_fingerprint == "fp-1"
    assert step.risk == 0
