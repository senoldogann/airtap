"""Long runs: no turn limit (the owner's choice, 2026-12-18), and the anti-loop guard ties a repeated action to the
screen it was planned on, so `#5` clicked again on a new page is progress, not a loop."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator, loop_key
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, DesktopSnapshot, MacroPlan, MacroStep, ReflexDecision
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture


class _Daemon:
    async def press_at(self, x: float, y: float, expected_title: str, expected_role: str) -> dict[str, Any]:
        return {"ok": True}

    async def pointer_get(self) -> dict[str, Any]:
        return {"ok": True, "x": 5.0, "y": 5.0}

    async def pointer_move(self, x: float, y: float) -> dict[str, Any]:
        return {"ok": True}

    async def screenshot(self, max_width: int = 1024, quality: int = 64) -> dict[str, Any]:
        return {"ok": True, "b64": "ZmFrZQ==", "mime": "image/jpeg"}

    async def list_apps(self) -> dict[str, Any]:
        return {"ok": True, "installed": ["Google Chrome"], "running": ["Google Chrome"]}


def _orchestrator(tmp_path: Path, plans: list[MacroPlan], screens: list[str]) -> tuple[AgentOrchestrator, list[int]]:
    """An orchestrator whose planner returns ``plans`` in order and whose screen changes as ``screens`` says."""
    cfg = AirtapConfig.load(dry_run=False, demo_mode=False)
    cfg.data_dir = tmp_path
    cfg.demo_mode = False
    daemon = _Daemon()
    inspector = AXInspector(demo_mode=False)
    shown = iter(screens)

    async def snapshot(*_args: Any, **_kwargs: Any) -> DesktopSnapshot:
        return DesktopSnapshot(
            front_app="Google Chrome",
            window_title="Form",
            screen_w=1000,
            screen_h=800,
            ax_hash=next(shown, screens[-1]),
            elements=[AXNode(id=f"#{i}", role="AXLink", title=f"Link {i}", x=10 * i, y=40, w=8, h=8) for i in range(8)],
        )

    inspector.snapshot_async = snapshot  # type: ignore[method-assign]  # no real AX in tests
    decider = DecisionGate(demo_mode=True)

    async def reflex(_goal: str, _snap: DesktopSnapshot, _touch: object = None) -> ReflexDecision:
        return ReflexDecision(lane="macro_plan", lane_confidence=0.95, risk=0, needs_vision=False)

    decider.reflex = reflex  # type: ignore[method-assign]
    planner = MacroPlanner(cfg)
    turns: list[int] = []
    queue = iter(plans)

    async def next_plan(**_kwargs: Any) -> MacroPlan:
        turns.append(len(turns))
        return next(queue)

    planner.plan = next_plan  # type: ignore[method-assign]
    executor = SpeculativeExecutor(inspector, dry_run=False, yolo_mode=False, step_pacing_ms=0, daemon=daemon)  # type: ignore[arg-type]
    orch = AgentOrchestrator(
        cfg,
        ScreenCapture(demo_mode=True),
        inspector,
        decider,
        planner,
        executor,
        RoutineCache(tmp_path / "r.json"),
        daemon=daemon,  # type: ignore[arg-type]
    )
    return orch, turns


def _next_page(link: str) -> MacroPlan:
    return MacroPlan(
        goal="Formu doldur",
        summary="Sonraki sayfa.",
        done=False,
        steps=[MacroStep(op="click_ax", ax_id=link, risk=0), MacroStep(op="observe", reason="bak")],
    )


def _done() -> MacroPlan:
    return MacroPlan(goal="Formu doldur", summary="Bitti.", done=True, steps=[MacroStep(op="done", reason="Gönderildi")])


async def _run(orch: AgentOrchestrator) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def deny(_req: object) -> bool:
        return False

    res = await orch.handle_goal(goal="Formu doldur", emit=emit, request_approval=deny)
    return res, events


async def test_a_long_run_goes_past_ten_turns_until_the_planner_is_done(tmp_path: Path) -> None:
    """Fifteen pages of "Next" (the same `#3` on every page) and then done: the old 10-turn cap cut it short."""
    plans = [_next_page("#3") for _ in range(15)] + [_done()]
    orch, turns = _orchestrator(tmp_path, plans, [f"page-{i}" for i in range(40)])
    res, _events = await _run(orch)
    assert len(turns) == 16
    assert res["status"] == "completed"


async def test_the_same_action_on_the_same_screen_is_still_a_loop(tmp_path: Path) -> None:
    plans = [_next_page("#3") for _ in range(5)]
    orch, turns = _orchestrator(tmp_path, plans, ["stuck"])
    res, events = await _run(orch)
    assert res["status"] == "failed"
    assert [p["error"] for kind, p in events if kind == "run_finished"] == ["Aynı adım tekrarlandı; görev tamamlanmadı"]
    assert len(turns) == 3  # the first plan, its repeat, and the corrected (still repeated) retry


def test_opening_the_same_app_again_is_a_loop_on_any_screen() -> None:
    plan = MacroPlan(goal="g", summary="s", steps=[MacroStep(op="launch_app", app="Freeform", risk=0)])
    a = loop_key("launch_app:freeform:", plan, DesktopSnapshot(ax_hash="one"))
    b = loop_key("launch_app:freeform:", plan, DesktopSnapshot(ax_hash="two"))
    assert a == b == "launch_app:freeform:"
