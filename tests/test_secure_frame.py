"""No planner frame leaves the Mac while a password field is focused, even one the AX tree does not show
(the system's password dialog), or one that appears while the frame is taken. Audit finding, 2026-12-18."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from airtap.config import AirtapConfig
from airtap.engine import orchestrator as orchestrator_module
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, DesktopSnapshot
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.os.secure_input import secure_input_enabled


class _ShotDaemon:
    def __init__(self) -> None:
        self.shots = 0

    async def screenshot(self, max_width: int, quality: int) -> dict[str, object]:
        self.shots += 1
        return {"ok": True, "b64": "AAAA", "mime": "image/jpeg"}


def _orchestrator(tmp_path: Path, daemon: _ShotDaemon, inspector: AXInspector) -> AgentOrchestrator:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=False)
    cfg.data_dir = tmp_path
    cfg.demo_mode = False  # load() turns demo on without a planner key
    cfg.planner_spec = "gemini:gemini-3.5-flash-lite"
    cfg.smart_planner_spec = "gemini:gemini-4-hydrogen"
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


def _snap(roles: list[str]) -> DesktopSnapshot:
    elements = [AXNode(id=f"#{i}", role=role, title=f"E{i}", x=10 * i, y=10, w=8, h=8) for i, role in enumerate(roles)]
    return DesktopSnapshot(front_app="Safari", window_title="", screen_w=1440, screen_h=900, elements=elements)


def test_secure_input_is_read_without_error() -> None:
    assert isinstance(secure_input_enabled(), bool)


async def test_no_frame_while_secure_input_is_on_with_an_empty_ax_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator_module, "secure_input_enabled", lambda: True)
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, daemon, AXInspector(demo_mode=True))
    snap = _snap([])  # the system password dialog shows no AX elements
    await orch._attach_planner_frame(snap)
    assert daemon.shots == 0
    assert snap.frame_webp_b64 is None


async def test_a_frame_taken_as_secure_input_turned_on_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    states = iter([False, True])  # off before the capture, on after it
    monkeypatch.setattr(orchestrator_module, "secure_input_enabled", lambda: next(states))
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, daemon, AXInspector(demo_mode=True))
    snap = _snap(["AXButton"])
    await orch._attach_planner_frame(snap)
    assert daemon.shots == 1
    assert snap.frame_webp_b64 is None


async def test_a_password_field_in_the_fresher_ocr_snapshot_keeps_the_frame_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator_module, "secure_input_enabled", lambda: False)
    inspector = AXInspector(demo_mode=True)

    async def fresh_snapshot(*_args: Any, **_kwargs: Any) -> DesktopSnapshot:
        return _snap(["AXButton", "AXSecureTextField"])

    inspector.snapshot_async = fresh_snapshot  # type: ignore[method-assign]  # the user clicked a password field meanwhile
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, daemon, inspector)
    planned = await orch._planner_snapshot(_snap(["AXButton"]), True)
    assert any(el.role == "AXSecureTextField" for el in planned.elements)
    assert planned.frame_webp_b64 is None


async def test_a_sparse_screen_without_a_password_field_still_gets_its_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator_module, "secure_input_enabled", lambda: False)
    daemon = _ShotDaemon()
    orch = _orchestrator(tmp_path, daemon, AXInspector(demo_mode=True))
    snap = _snap([])
    await orch._attach_planner_frame(snap)
    assert daemon.shots == 1
    assert snap.frame_webp_b64 == "AAAA"
