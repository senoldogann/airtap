"""A run that uses up its turns without the planner saying done is reported unfinished, never "Tamamlandı".

On 2026-12-18 "Bana uygun startup lara başvur" ran 10 turns across Microsoft pages without applying anywhere,
and the phone said "Tamamlandı"."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, DesktopSnapshot, MacroPlan, MacroStep, ReflexDecision
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture


class _Daemon:
    async def mouse_click(self, x: float, y: float, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        return {"ok": True}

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


async def test_a_run_that_runs_out_of_turns_is_reported_unfinished(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=False, demo_mode=False)
    cfg.data_dir = tmp_path
    cfg.demo_mode = False
    daemon = _Daemon()
    inspector = AXInspector(demo_mode=False)

    async def snapshot(*_args: Any, **_kwargs: Any) -> DesktopSnapshot:
        return DesktopSnapshot(
            front_app="Google Chrome",
            window_title="Microsoft for Startups",
            screen_w=1000,
            screen_h=800,
            elements=[AXNode(id=f"#{i}", role="AXLink", title=f"Link {i}", x=10 * i, y=40, w=8, h=8) for i in range(12)],
        )

    inspector.snapshot_async = snapshot  # type: ignore[method-assign]  # no real AX in tests
    decider = DecisionGate(demo_mode=True)

    async def reflex(_goal: str, _snap: DesktopSnapshot, _touch: object = None) -> ReflexDecision:
        return ReflexDecision(lane="macro_plan", lane_confidence=0.95, risk=0, needs_vision=False)

    decider.reflex = reflex  # type: ignore[method-assign]
    planner = MacroPlanner(cfg)
    turns: list[int] = []

    async def never_done(**_kwargs: Any) -> MacroPlan:
        turns.append(len(turns))
        link = f"#{len(turns)}"  # a different link each turn, so the loop guard never fires
        return MacroPlan(
            goal="Bana uygun startup lara başvur",
            summary="Başvuru düğmesini arıyorum.",
            done=False,
            steps=[MacroStep(op="click_ax", ax_id=link, risk=0), MacroStep(op="observe", reason="bak")],
        )

    planner.plan = never_done  # type: ignore[method-assign]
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
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def deny(_req: object) -> bool:
        return False

    res = await orch.handle_goal(goal="Bana uygun startup lara başvur", emit=emit, request_approval=deny)

    assert len(turns) == 10
    assert res["status"] == "failed"
    finished = [p for kind, p in events if kind == "run_finished"]
    assert finished[-1]["status"] == "failed"
    assert "tamamlanmadı" in str(finished[-1]["error"])
    assert any("tamamlanmadı" in str(p.get("text")) for kind, p in events if kind == "assistant_say")
