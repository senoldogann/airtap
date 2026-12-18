"""A planner that is sent no image never costs a screenshot (which also interrupts the phone's H.264 capture)."""

from __future__ import annotations

from pathlib import Path

import pytest

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, DesktopSnapshot
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture


class _ShotDaemon:
    def __init__(self) -> None:
        self.shots = 0

    async def screenshot(self, max_width: int, quality: int) -> dict[str, object]:
        self.shots += 1
        return {"ok": True, "b64": "AAAA", "mime": "image/jpeg"}


def _orchestrator(tmp_path: Path, planner_spec: str, smart_spec: str, daemon: _ShotDaemon) -> AgentOrchestrator:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=False)
    cfg.data_dir = tmp_path
    cfg.demo_mode = False  # load() turns demo on without a planner key
    cfg.planner_spec = planner_spec
    cfg.smart_planner_spec = smart_spec
    inspector = AXInspector(demo_mode=True)
    return AgentOrchestrator(
        cfg,
        ScreenCapture(demo_mode=True),
        inspector,
        DecisionGate(demo_mode=True),
        MacroPlanner(cfg),
        SpeculativeExecutor(inspector, dry_run=True, step_pacing_ms=0),
        RoutineCache(tmp_path / "r.json"),
        daemon,  # type: ignore[arg-type]  # only screenshot() is called
    )


def _snap(element_count: int) -> DesktopSnapshot:
    elements = [AXNode(id=f"#{i}", role="AXButton", title=f"B{i}", x=10 * i, y=10, w=8, h=8) for i in range(element_count)]
    return DesktopSnapshot(front_app="Safari", window_title="", screen_w=1440, screen_h=900, elements=elements)


@pytest.mark.parametrize(
    ("planner_spec", "smart_spec", "shots"),
    [
        ("claude-cli:sonnet", "claude-cli:sonnet", 0),
        ("agy:gemini-3.8-flash", "agy:gemini-4-hydrogen-low", 0),
        ("gemini:gemini-3.5-flash-lite", "gemini:gemini-4-hydrogen", 1),
        ("claude-cli:sonnet", "gemini:gemini-4-hydrogen", 1),
    ],
)
async def test_a_planned_next_turn_takes_a_frame_only_for_a_planner_that_sees_it(
    tmp_path: Path, planner_spec: str, smart_spec: str, shots: int
) -> None:
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, planner_spec, smart_spec, daemon)
    snap = _snap(10)
    await orch._attach_planner_frame(snap)
    assert daemon.shots == shots
    assert (snap.frame_webp_b64 is not None) == (shots == 1)


async def test_the_first_turn_of_a_cli_planner_skips_the_vision_frame(tmp_path: Path) -> None:
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, "claude-cli:sonnet", "claude-cli:sonnet", daemon)
    snap = _snap(10)
    planned = await orch._planner_snapshot(snap, True)
    assert daemon.shots == 0
    assert planned.frame_webp_b64 is None
