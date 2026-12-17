"""PLAN.md B.8 tests: cutting the p95 tail (< 2.0 s) without weakening safety."""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import (
    AgentOrchestrator,
    _await_reflex_bounded,
    _try_local_instant_plan,
    should_replan_with_vision,
)
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot, ExpectAssertion, MacroPlan, MacroStep, ReflexDecision
from airtap.os.executor import SpeculativeExecutor, should_retry_axpress_as_click
from airtap.os.perception import AXInspector, ScreenCapture, make_ax_fingerprint


def _rich_snapshot(count: int) -> DesktopSnapshot:
    elements = [
        AXNode(
            id=f"#{i + 1}",
            role="AXButton",
            title=f"Button {i + 1}",
            x=100 + i * 20,
            y=200,
            w=80,
            h=30,
            fingerprint=make_ax_fingerprint("AXButton", f"Button {i + 1}", 100 + i * 20, 200, 1710, 1112),
        )
        for i in range(count)
    ]
    return DesktopSnapshot(
        front_app="Google Chrome",
        bundle_id="com.google.Chrome",
        window_title="Test",
        screen_w=1710,
        screen_h=1112,
        ax_hash="h1",
        elements=elements,
    )


def test_should_replan_with_vision_skips_rich_ax_trees() -> None:
    needs = ReflexDecision(
        lane="macro_plan",
        lane_confidence=0.9,
        instant_target="none",
        instant_target_confidence=0.0,
        risk=0,
        needs_vision=True,
        latency_ms=200,
        provider="gemini-decision-2",
    )
    no_need = needs.model_copy(update={"needs_vision": False})

    assert should_replan_with_vision(needs, 0) is True
    assert should_replan_with_vision(needs, 7) is True
    assert should_replan_with_vision(needs, 8) is False
    assert should_replan_with_vision(needs, 42) is False
    assert should_replan_with_vision(no_need, 2) is False


def test_open_calculator_possessive_suffix_hits_instant_shortcut() -> None:
    snap = _rich_snapshot(3)
    for phrase in ("Hesap Makinesi'ni aç", "Hesap Makinesini aç", "Sistem Ayarları'nı aç"):
        plan = _try_local_instant_plan(phrase, snap, None, None)
        if phrase.startswith("Hesap"):
            assert plan is not None
            assert plan.model == "local-shortcut-0ms"
            assert plan.steps[0].op == "focus_app"
            assert plan.steps[0].app == "Calculator"
        else:
            # "Sistem Ayarları" is not in _APP_LAUNCH_ALIASES ("ayarlar" is), so it safely returns None.
            assert plan is None


def test_should_retry_axpress_as_click_gates_risk_and_noop() -> None:
    node = AXNode(id="#3", role="AXButton", title="Keep subscription", x=300, y=400, w=120, h=40)
    safe_step = MacroStep(op="click_ax", ax_id="#3", label="Keep subscription", risk=0, expect=ExpectAssertion(ax_changed=True))
    risky_step = MacroStep(op="click_ax", ax_id="#3", label="Delete", risk=2, expect=ExpectAssertion(ax_changed=True))

    assert should_retry_axpress_as_click(safe_step, 0, 'AXPress(bg) #3 "Keep subscription"', "AX hash unchanged", node) is True
    assert should_retry_axpress_as_click(safe_step, 1, 'AXPress(bg) #3 "Keep subscription"', "AX hash unchanged", node) is True
    # Risk-2 steps must NEVER be retried automatically.
    assert should_retry_axpress_as_click(risky_step, 2, 'AXPress(bg) #3 "Delete"', "AX hash unchanged", node) is False
    # Already-injected HID clicks must not be double-clicked.
    assert should_retry_axpress_as_click(safe_step, 0, 'Click @(360,420) #3 "Keep subscription"', "AX hash unchanged", node) is False
    # Non-noop drift (e.g. wrong front app) must not retry.
    assert should_retry_axpress_as_click(safe_step, 0, 'AXPress(bg) #3 "Keep subscription"', "front_app mismatch", node) is False
    assert should_retry_axpress_as_click(safe_step, 0, 'AXPress(bg) #3 "Keep subscription"', "AX hash unchanged", None) is False


async def test_await_reflex_bounded_caps_slow_reflex_without_blocking_plan() -> None:
    decider = DecisionGate(api_key=None, demo_mode=True)
    snap = _rich_snapshot(10)

    async def slow_reflex() -> ReflexDecision:
        await asyncio.sleep(2.0)
        return ReflexDecision(
            lane="macro_plan",
            lane_confidence=0.9,
            instant_target="none",
            instant_target_confidence=0.0,
            risk=0,
            needs_vision=True,
            latency_ms=2000,
            provider="gemini-decision-2",
        )

    async def fast_plan() -> MacroPlan:
        await asyncio.sleep(0.02)
        return MacroPlan(goal="Open apple.com", summary="Opening", steps=[MacroStep(op="open_url", url="https://apple.com", risk=0)])

    t0 = time.perf_counter()
    reflex_task = asyncio.create_task(slow_reflex())
    plan_task = asyncio.create_task(fast_plan())
    res = await _await_reflex_bounded(reflex_task, plan_task, decider, "Delete all files", snap, None, 0.05)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    await plan_task

    assert elapsed_ms < 400
    assert res.provider == "reflex-timeout-fallback"
    assert res.is_fast_path is False
    # Conservative fallback still preserves _HIGH_RISK_RE escalation for destructive goals.
    assert res.risk == 2


async def test_await_reflex_bounded_keeps_fast_reflex_result() -> None:
    decider = DecisionGate(api_key=None, demo_mode=True)
    snap = _rich_snapshot(10)

    async def fast_reflex() -> ReflexDecision:
        await asyncio.sleep(0.01)
        return ReflexDecision(
            lane="instant_1click",
            lane_confidence=0.98,
            instant_target="#1",
            instant_target_confidence=0.97,
            risk=0,
            needs_vision=False,
            latency_ms=10,
            provider="gemini-decision-2",
        )

    async def slower_plan() -> MacroPlan:
        await asyncio.sleep(0.20)
        return MacroPlan(goal="Click Button 1", summary="Clicking", steps=[MacroStep(op="click_ax", ax_id="#1", risk=0)])

    reflex_task = asyncio.create_task(fast_reflex())
    plan_task = asyncio.create_task(slower_plan())
    res = await _await_reflex_bounded(reflex_task, plan_task, decider, "Click Button 1", snap, None, 0.05)
    plan_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await plan_task

    assert res.provider == "gemini-decision-2"
    assert res.is_fast_path is True
    assert res.instant_target == "#1"


async def test_orchestrator_keeps_inflight_text_plan_on_rich_ax_tree(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True, planner_spec="demo")
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(api_key=None, demo_mode=True)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=True)
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))

    rich = _rich_snapshot(10)
    plan_calls: list[bool] = []

    async def fake_snapshot(_size: tuple[int, int], *, daemon: object = None, allow_ocr: bool = False) -> DesktopSnapshot:
        return rich

    async def fake_reflex(_goal: str, _snap: DesktopSnapshot, _touch: object = None) -> ReflexDecision:
        return ReflexDecision(
            lane="macro_plan",
            lane_confidence=0.85,
            instant_target="none",
            instant_target_confidence=0.0,
            risk=0,
            needs_vision=True,
            latency_ms=15,
            provider="gemini-decision-2",
        )

    async def fake_plan(
        *,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: object = None,
        needs_vision: bool = False,
        drift_context: str | None = None,
        turn_note: str | None = None,
        turn_history: list[str] | None = None,
    ) -> MacroPlan:
        plan_calls.append(needs_vision)
        return MacroPlan(
            goal=goal,
            summary="Opening apple.com",
            steps=[MacroStep(op="open_url", url="https://apple.com", risk=0)],
            done=True,
            latency_ms=20,
            model="gemini:gemini-3.5-flash-lite",
        )

    inspector.snapshot_async = fake_snapshot  # type: ignore[method-assign]
    decider.reflex = fake_reflex  # type: ignore[method-assign]
    planner.plan = fake_plan  # type: ignore[method-assign]

    events: list[tuple[str, dict[str, object]]] = []

    async def emit(kind: str, payload: dict[str, object]) -> None:
        events.append((kind, payload))

    async def approve(_req: ApprovalRequest) -> bool:
        return True

    res = await orch.handle_goal(goal="apple.com sitesine git", emit=emit, request_approval=approve)

    assert res["status"] == "dry_run_done"
    # Planner was called ONCE with needs_vision=False and NOT discarded for a vision re-plan.
    assert plan_calls == [False]
