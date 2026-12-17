"""Positive/negative phrase table and demo timing tests for PLAN.md B.6 instant commands."""

from __future__ import annotations

import math
import time
from pathlib import Path

import pytest

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator, _try_local_instant_plan
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import ApprovalRequest, DesktopSnapshot, MacroPlan, MacroStep, TouchPoint
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture


def _make_snap() -> DesktopSnapshot:
    return DesktopSnapshot(front_app="Safari", bundle_id="com.apple.Safari", window_title="Start Page", screen_w=1440, screen_h=900)


def _snap_of(front_app: str, bundle_id: str) -> DesktopSnapshot:
    return DesktopSnapshot(front_app=front_app, bundle_id=bundle_id, window_title="", screen_w=1440, screen_h=900)


def _percentile_ms(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


POSITIVE_CASES: list[tuple[str, str, list[str] | None, str | None, int]] = [
    ("geri", "hotkey", ["cmd", "["], None, 0),
    ("Geri!", "hotkey", ["cmd", "["], None, 0),
    ("geri git", "hotkey", ["cmd", "["], None, 0),
    ("geri dön", "hotkey", ["cmd", "["], None, 0),
    ("önceki sayfa", "hotkey", ["cmd", "["], None, 0),
    ("back", "hotkey", ["cmd", "["], None, 0),
    ("go back", "hotkey", ["cmd", "["], None, 0),
    ("Go back, please.", "hotkey", ["cmd", "["], None, 0),
    ("please go back!", "hotkey", ["cmd", "["], None, 0),
    ("İleri", "hotkey", ["cmd", "]"], None, 0),
    ("go forward", "hotkey", ["cmd", "]"], None, 0),
    ("sekmeyi kapat", "hotkey", ["cmd", "w"], None, 0),
    ("bu sekmeyi kapat lütfen.", "hotkey", ["cmd", "w"], None, 0),
    ("sekme kapat", "hotkey", ["cmd", "w"], None, 0),
    ("close tab", "hotkey", ["cmd", "w"], None, 0),
    ("close this tab please!", "hotkey", ["cmd", "w"], None, 0),
    ("close the tab", "hotkey", ["cmd", "w"], None, 0),
    ("close current tab", "hotkey", ["cmd", "w"], None, 0),
    ("refresh", "hotkey", ["cmd", "r"], None, 0),
    ("lütfen aşağı kaydır.", "scroll", None, None, -7),
    ("sayfayı aşağı kaydır", "scroll", None, None, -7),
    ("aşağı in", "scroll", None, None, -7),
    ("please scroll down", "scroll", None, None, -7),
    ("yukarı kaydır lütfen", "scroll", None, None, 7),
    ("sayfayı yukarı kaydır", "scroll", None, None, 7),
    ("yukarı çık", "scroll", None, None, 7),
    ("scroll up!", "scroll", None, None, 7),
    ("Safari'yi aç", "focus_app", None, "Safari", 0),
    ("Safari'ye geç", "focus_app", None, "Safari", 0),
    ("Chrome'a geç lütfen.", "focus_app", None, "Google Chrome", 0),
    ("Slack'e geç", "focus_app", None, "Slack", 0),
    ("Notlar'a geç", "focus_app", None, "Notes", 0),
    ("Notlar uygulamasını aç", "focus_app", None, "Notes", 0),
    ("switch to Chrome", "focus_app", None, "Google Chrome", 0),
    ("open Slack, please.", "focus_app", None, "Slack", 0),
    ("Ayarlar'ı aç", "focus_app", None, "System Settings", 0),
]

NEGATIVE_CASES: list[str] = [
    "dosyayı aç",
    "pencereyi aç",
    "README.md aç",
    "open main.py",
    "open my bank account",
    "start recording",
    "toplantıyı başlat",
    "Figma'yı aç",
    "Karanlık moda geç",
    "Safari'yi aç ve github.com yaz",
    "open Chrome and search news",
    "tekrar",
    "again",
    "",
    "   ",
]


@pytest.mark.parametrize(("phrase", "expected_op", "expected_keys", "expected_app", "expected_dy"), POSITIVE_CASES)
def test_instant_positive_phrases(
    phrase: str,
    expected_op: str,
    expected_keys: list[str] | None,
    expected_app: str | None,
    expected_dy: int,
) -> None:
    plan = _try_local_instant_plan(phrase, _make_snap(), None, None)
    assert plan is not None, f"Expected fast path for {phrase!r}"
    assert plan.lane == "instant_1click"
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.op == expected_op
    assert step.keys == expected_keys
    assert step.app == expected_app
    assert step.dy == expected_dy


@pytest.mark.parametrize("phrase", NEGATIVE_CASES)
def test_instant_negative_phrases_return_none(phrase: str) -> None:
    plan = _try_local_instant_plan(phrase, _make_snap(), None, None)
    assert plan is None, f"Expected None for {phrase!r}, got {plan}"


@pytest.mark.parametrize(
    ("phrase", "front_app", "bundle_id"),
    [
        ("geri", "Visual Studio Code", "com.microsoft.VSCode"),
        ("go back", "Xcode", "com.apple.dt.Xcode"),
        ("ileri", "Notes", "com.apple.Notes"),
        ("yenile", "Mail", "com.apple.mail"),
        ("refresh", "Xcode", "com.apple.dt.Xcode"),
        ("yenile", "Finder", "com.apple.finder"),
    ],
)
def test_browser_keys_go_to_the_planner_outside_a_browser(phrase: str, front_app: str, bundle_id: str) -> None:
    """⌘[ outdents in editors, ⌘R replies in Mail and runs in Xcode: never sent blind outside a browser."""
    assert _try_local_instant_plan(phrase, _snap_of(front_app, bundle_id), None, None) is None


def test_back_stays_instant_in_finder() -> None:
    plan = _try_local_instant_plan("geri", _snap_of("Finder", "com.apple.finder"), None, None)
    assert plan is not None
    assert plan.steps[0].keys == ["cmd", "["]


@pytest.mark.parametrize("repeat_phrase", ["tekrar", "tekrar!", "tekrarla lütfen", "bir daha", "again", "Again, please.", "repeat"])
def test_repeat_replays_last_instant_plan_with_fresh_ids(repeat_phrase: str) -> None:
    previous = _try_local_instant_plan("aşağı kaydır", _make_snap(), None, None)
    assert previous is not None
    replayed = _try_local_instant_plan(repeat_phrase, _make_snap(), None, previous)
    assert replayed is not None
    assert replayed.model == "local-repeat-0ms"
    assert replayed.plan_id != previous.plan_id
    assert len(replayed.steps) == 1
    assert replayed.steps[0].op == "scroll"
    assert replayed.steps[0].dy == -7
    assert replayed.steps[0].id != previous.steps[0].id


async def test_orchestrator_repeat_and_negative_fallback_in_demo_mode(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(demo_mode=True)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=True, step_pacing_ms=0)
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))

    async def approve(_req: ApprovalRequest) -> bool:
        return True

    async def run_and_collect_models(goal: str) -> list[str]:
        models: list[str] = []

        async def emit(event_type: str, payload: dict[str, object]) -> None:
            if event_type == "telemetry":
                model = payload.get("model")
                if isinstance(model, str):
                    models.append(model)

        await orch.handle_goal(goal=goal, touch=None, emit=emit, request_approval=approve)
        return models

    # Before any instant plan exists, "again" falls through to the planner.
    assert "demo" in await run_and_collect_models("again")

    # Instant command bypasses planner and primes _last_instant_plan.
    assert await run_and_collect_models("Safari'ye geç lütfen.") == ["local-shortcut-0ms"]

    # "tekrar" and "again" now replay via local-repeat-0ms without invoking planner.
    assert await run_and_collect_models("tekrar") == ["local-repeat-0ms"]
    assert await run_and_collect_models("again!") == ["local-repeat-0ms"]

    # Negative phrase must go to planner.
    assert "demo" in await run_and_collect_models("README.md aç")


async def _measure_first_step_ms(orch: AgentOrchestrator, phrase: str) -> float:
    async def approve(_req: ApprovalRequest) -> bool:
        return True

    first_step_ms: float | None = None
    t0 = time.perf_counter()

    async def record_emit(event_type: str, _payload: dict[str, object]) -> None:
        nonlocal first_step_ms
        if event_type == "step_update" and first_step_ms is None:
            first_step_ms = (time.perf_counter() - t0) * 1000.0

    await orch.handle_goal(goal=phrase, touch=None, emit=record_emit, request_approval=approve)
    assert first_step_ms is not None
    return first_step_ms


async def test_instant_commands_reach_first_executor_step_under_150ms(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(demo_mode=True)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=True, step_pacing_ms=0)
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))

    await _measure_first_step_ms(orch, "aşağı kaydır")

    for phrase in ("geri", "go back, please.", "bu sekmeyi kapat", "Safari'ye geç", "tekrar", "again"):
        samples = [await _measure_first_step_ms(orch, phrase) for _ in range(50)]
        assert _percentile_ms(samples, 95) < 150.0, f"{phrase!r} p95 exceeded 150 ms: {_percentile_ms(samples, 95):.2f} ms"
        assert isinstance(orch._last_instant_plan, MacroPlan)
        assert all(isinstance(step, MacroStep) for step in orch._last_instant_plan.steps)


async def test_repeat_never_replays_across_a_planner_run_or_a_phone_tap(tmp_path: Path) -> None:
    """A repeat after a planned command or a phone tap must not replay an older scroll or the stale tap."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    inspector = AXInspector(demo_mode=True)
    orch = AgentOrchestrator(
        cfg,
        ScreenCapture(demo_mode=True),
        inspector,
        DecisionGate(demo_mode=True),
        MacroPlanner(cfg),
        SpeculativeExecutor(inspector, dry_run=True, step_pacing_ms=0),
        RoutineCache(tmp_path / "r.json"),
    )

    async def approve(_req: ApprovalRequest) -> bool:
        return True

    async def models_for(goal: str, touch: TouchPoint | None) -> list[str]:
        models: list[str] = []

        async def emit(event_type: str, payload: dict[str, object]) -> None:
            model = payload.get("model")
            if event_type == "telemetry" and isinstance(model, str):
                models.append(model)

        await orch.handle_goal(goal=goal, touch=touch, emit=emit, request_approval=approve)
        return models

    assert await models_for("aşağı kaydır", None) == ["local-shortcut-0ms"]
    assert "demo" in await models_for("README.md aç", None)
    assert "local-repeat-0ms" not in await models_for("tekrar", None)

    assert await models_for("", TouchPoint(x_norm=0.5, y_norm=0.5, screen_x=700, screen_y=450)) == ["local-touch-fastpath"]
    assert "local-repeat-0ms" not in await models_for("tekrar", None)
