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
from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot, MacroPlan, MacroStep
from airtap.os.browser import find_tab_by_host, host_matches, normalize_host, parse_tab_listing
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture


def _make_snap() -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Google Chrome",
        window_title="PR #42",
        screen_w=1440,
        screen_h=900,
        elements=[
            AXNode(id="#1", role="AXSearchField", title="Search", x=100, y=50, w=240, h=30),
            AXNode(id="#2", role="AXButton", title="Files changed", x=360, y=120, w=120, h=28),
            AXNode(id="#3", role="AXButton", title="Approve", x=500, y=450, w=110, h=32),
            AXNode(id="#4", role="AXButton", title="Comment", x=640, y=450, w=110, h=32),
            AXNode(id="#5", role="AXButton", title="Delete Branch", x=780, y=450, w=130, h=32),
            AXNode(id="#6", role="AXButton", title="Gönder", x=940, y=450, w=100, h=32),
            AXNode(id="#7", role="AXButton", title="Öde", x=1060, y=450, w=90, h=32),
            AXNode(id="#8", role="AXSecureTextField", title="Password", x=100, y=200, w=240, h=30),
            AXNode(id="#9", role="AXButton", title="Duplicate", x=100, y=300, w=80, h=28),
            AXNode(id="#10", role="AXButton", title="Duplicate", x=200, y=300, w=80, h=28),
        ],
    )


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
    "dosyayı kapat",
    "close README.md",
    "close unknownsite",
    "YouTube'u aç ve ara",
    "buna tıkla",
    "click here",
    "click Approve",
    "Approve'a tıkla",
    "click Comment",
    "click Delete Branch",
    "Gönder'e tıkla",
    "Öde'ye tıkla",
    "click Password",
    "click Duplicate",
    "click Nonexistent",
    "",
    "   ",
]

CLICK_LABEL_POSITIVE_CASES: list[tuple[str, str]] = [
    ("click Search", "#1"),
    ("click the Search button", "#1"),
    ("Search'e tıkla", "#1"),
    ("Files changed'e tıkla", "#2"),
    ("Click Files changed, please.", "#2"),
    ("tap Files changed", "#2"),
]

SITE_OPEN_CASES: list[tuple[str, str]] = [
    ("YouTube'u aç", "https://www.youtube.com"),
    ("open YouTube", "https://www.youtube.com"),
    ("GitHub'ı aç lütfen.", "https://github.com"),
    ("open GitHub", "https://github.com"),
    ("Gmail'e geç", "https://mail.google.com"),
]

SITE_CLOSE_CASES: list[tuple[str, str]] = [
    ("YouTube'u kapat", "https://www.youtube.com"),
    ("close YouTube", "https://www.youtube.com"),
    ("close the YouTube tab please.", "https://www.youtube.com"),
    ("GitHub sekmesini kapat", "https://github.com"),
    ("close GitHub", "https://github.com"),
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


@pytest.mark.parametrize(("phrase", "expected_ax_id"), CLICK_LABEL_POSITIVE_CASES)
def test_click_label_matches_safe_ax_node(phrase: str, expected_ax_id: str) -> None:
    plan = _try_local_instant_plan(phrase, _make_snap(), None, None)
    assert plan is not None, f"Expected AX fast path for {phrase!r}"
    assert plan.model == "local-ax-fastpath"
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "click_ax"
    assert plan.steps[0].ax_id == expected_ax_id
    assert plan.steps[0].risk == 0


@pytest.mark.parametrize(("phrase", "expected_url"), SITE_OPEN_CASES)
def test_site_open_by_name_emits_open_url(phrase: str, expected_url: str) -> None:
    plan = _try_local_instant_plan(phrase, _make_snap(), None, None)
    assert plan is not None, f"Expected site open fast path for {phrase!r}"
    assert plan.steps[0].op == "open_url"
    assert plan.steps[0].url == expected_url


@pytest.mark.parametrize(("phrase", "expected_url"), SITE_CLOSE_CASES)
def test_site_close_by_name_emits_host_scoped_close(phrase: str, expected_url: str) -> None:
    plan = _try_local_instant_plan(phrase, _make_snap(), None, None)
    assert plan is not None, f"Expected site close fast path for {phrase!r}"
    assert plan.steps[0].op == "hotkey"
    assert plan.steps[0].keys == ["cmd", "w"]
    assert plan.steps[0].url == expected_url


def test_host_matches_and_tab_listing_reject_lookalikes() -> None:
    assert normalize_host("https://www.youtube.com/watch?v=123") == "youtube.com"
    assert host_matches("https://www.youtube.com/watch?v=123", "youtube.com") is True
    assert host_matches("https://m.youtube.com/feed", "youtube.com") is False
    assert host_matches("https://youtube.com.evil.com/watch", "youtube.com") is False
    assert host_matches("https://evil-youtube.com/", "youtube.com") is False
    assert host_matches("https://evil.com/?next=https://youtube.com", "youtube.com") is False

    raw = (
        "1\t1\thttps://evil.com/?u=https://youtube.com\n"
        "1\t2\thttps://m.youtube.com/watch?v=abc\n"
        "1\t3\thttps://www.youtube.com/watch?v=abc\n"
    )
    tabs = parse_tab_listing(raw)
    match = find_tab_by_host(tabs, "https://www.youtube.com")
    assert match == (1, 3, "https://www.youtube.com/watch?v=abc")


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


class _FakeOcrDaemon:
    def __init__(self, elements: list[dict[str, object]]) -> None:
        self._elements = elements
        self.levels_called: list[str] = []

    async def ocr(self, level: str) -> dict[str, object]:
        self.levels_called.append(level)
        return {"ok": True, "elements": self._elements}


async def test_daemon_fast_ocr_fallback_and_risk2_exclusion(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(demo_mode=True)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=True, step_pacing_ms=0)
    fake_daemon = _FakeOcrDaemon(
        [
            {"id": "#ocr1", "title": "Settings", "x": 40, "y": 80, "w": 90, "h": 24},
            {"id": "#ocr2", "title": "Delete Account", "x": 40, "y": 120, "w": 120, "h": 24},
        ]
    )
    orch = AgentOrchestrator(
        cfg,
        screen,
        inspector,
        decider,
        planner,
        executor,
        RoutineCache(tmp_path / "r.json"),
        fake_daemon,  # type: ignore[arg-type]
    )

    snap = _make_snap()
    safe_plan = await orch._try_daemon_ocr_click("click Settings", snap)
    assert safe_plan is not None
    assert safe_plan.model == "local-ocr-fastpath"
    assert safe_plan.steps[0].ax_id == "#ocr1"
    assert fake_daemon.levels_called == ["fast"]

    # Risk-2 OCR label must never be fast-pathed.
    risky_plan = await orch._try_daemon_ocr_click("click Delete Account", _make_snap())
    assert risky_plan is None

    # Risk-2 AX label already present in snapshot must NOT invoke OCR at all.
    calls_before = len(fake_daemon.levels_called)
    ax_risky = await orch._try_daemon_ocr_click("click Approve", _make_snap())
    assert ax_risky is None
    assert len(fake_daemon.levels_called) == calls_before


async def test_daemon_fast_ocr_never_clicks_a_secure_text_field(tmp_path: Path) -> None:
    """A secure field is left out of the AX label match, so OCR must not click it in its place."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    fake_daemon = _FakeOcrDaemon(
        [
            {"id": "#ocr1", "title": "Password", "x": 110, "y": 205, "w": 80, "h": 20},
            {"id": "#ocr2", "title": "Enter PIN", "x": 150, "y": 205, "w": 80, "h": 20},
        ]
    )
    orch = AgentOrchestrator(
        cfg,
        ScreenCapture(demo_mode=True),
        AXInspector(demo_mode=True),
        DecisionGate(demo_mode=True),
        MacroPlanner(cfg),
        SpeculativeExecutor(AXInspector(demo_mode=True), dry_run=True, step_pacing_ms=0),
        RoutineCache(tmp_path / "r.json"),
        fake_daemon,  # type: ignore[arg-type]
    )

    # Named like the secure field: OCR is not even asked.
    assert await orch._try_daemon_ocr_click("click Password", _make_snap()) is None
    assert fake_daemon.levels_called == []
    # OCR text drawn inside the secure field (its placeholder) is not clicked either.
    assert await orch._try_daemon_ocr_click("click Enter PIN", _make_snap()) is None
    assert fake_daemon.levels_called == ["fast"]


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

    assert "demo" in await run_and_collect_models("again")
    assert await run_and_collect_models("Safari'ye geç lütfen.") == ["local-shortcut-0ms"]
    assert await run_and_collect_models("tekrar") == ["local-repeat-0ms"]
    assert await run_and_collect_models("again!") == ["local-repeat-0ms"]
    assert await run_and_collect_models("YouTube'u kapat") == ["local-shortcut-0ms"]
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

    for phrase in ("geri", "go back, please.", "bu sekmeyi kapat", "Safari'ye geç", "YouTube'u aç", "close YouTube", "tekrar", "again"):
        samples = [await _measure_first_step_ms(orch, phrase) for _ in range(50)]
        assert _percentile_ms(samples, 95) < 150.0, f"{phrase!r} p95 exceeded 150 ms: {_percentile_ms(samples, 95):.2f} ms"
        assert isinstance(orch._last_instant_plan, MacroPlan)
        assert all(isinstance(step, MacroStep) for step in orch._last_instant_plan.steps)


def _apps_snap(running: list[str]) -> DesktopSnapshot:
    return DesktopSnapshot(front_app="Finder", window_title="", screen_w=1440, screen_h=900, elements=[], running_apps=running)


@pytest.mark.parametrize(
    ("phrase", "app"),
    [
        ("Chrome kapat", "Google Chrome"),
        ("Cgçhrome kapat", "Google Chrome"),  # live use, 2026-12-17: each of these took the planner 2.7-7 s
        ("Google cheome kapat", "Google Chrome"),
        ("Açık googke chrome lapat", "Google Chrome"),
        ("Safari'yi kapat", "Safari"),
        ("quit chrome", "Google Chrome"),
    ],
)
def test_quitting_an_app_by_a_garbled_name_is_instant(phrase: str, app: str) -> None:
    plan = _try_local_instant_plan(phrase, _apps_snap(["Finder", "Google Chrome", "Safari"]), None, None)
    assert plan is not None and plan.lane == "instant_1click", phrase
    assert [(s.op, s.app, s.keys) for s in plan.steps] == [("focus_app", app, None), ("hotkey", app, ["cmd", "q"])]


def test_quitting_an_app_that_is_not_running_only_says_so() -> None:
    plan = _try_local_instant_plan("Slack kapat", _apps_snap(["Finder"]), None, None)
    assert plan is not None
    assert [s.op for s in plan.steps] == ["say", "done"]


@pytest.mark.parametrize("phrase", ["bunu kapat", "pencereyi kapat", "ekranı kapat", "Chrome kapat ve Safari aç"])
def test_close_phrases_without_a_known_app_go_to_the_planner(phrase: str) -> None:
    assert _try_local_instant_plan(phrase, _apps_snap(["Finder", "Google Chrome"]), None, None) is None


_WINDOW_APPS = ["Finder", "T3 Code (Nightly)", "Google Chrome", "Slack"]


@pytest.mark.parametrize(
    ("phrase", "app", "keys"),
    [
        # live use, 2026-12-18: these two took the planner 4.3 s and 3.4 s
        ("T3 code penceresini aşşağı al", "T3 Code (Nightly)", ["cmd", "m"]),
        ("T3 code pencersini yukarı al", "T3 Code (Nightly)", None),
        ("Chrome'u küçült", "Google Chrome", ["cmd", "m"]),
        ("slack penceresini öne getir", "Slack", None),
        ("Slack'i gizle", "Slack", ["cmd", "h"]),
        ("minimize chrome", "Google Chrome", ["cmd", "m"]),
        ("bring slack to front", "Slack", None),
    ],
)
def test_window_commands_by_app_name_are_instant(phrase: str, app: str, keys: list[str] | None) -> None:
    plan = _try_local_instant_plan(phrase, _apps_snap(_WINDOW_APPS), None, None)
    assert plan is not None and plan.lane == "instant_1click", phrase
    expected = [("focus_app", app, None)] + ([("hotkey", app, keys)] if keys else [])
    assert [(s.op, s.app, s.keys) for s in plan.steps] == expected


def test_minimizing_this_window_needs_no_app_name() -> None:
    plan = _try_local_instant_plan("bu pencereyi küçült", _apps_snap(_WINDOW_APPS), None, None)
    assert plan is not None and [(s.op, s.keys) for s in plan.steps] == [("hotkey", ["cmd", "m"])]


def test_minimizing_an_app_that_is_not_running_only_says_so() -> None:
    snap = _apps_snap(["Finder"]).model_copy(update={"installed_apps": ["Notes"]})
    plan = _try_local_instant_plan("Notes penceresini küçült", snap, None, None)
    assert plan is not None and [s.op for s in plan.steps] == ["say", "done"]


@pytest.mark.parametrize("phrase", ["dosyayı küçült", "fotoğrafı küçült ve kaydet", "pencereyi yukarı al"])
def test_window_phrases_without_a_known_app_go_to_the_planner(phrase: str) -> None:
    assert _try_local_instant_plan(phrase, _apps_snap(_WINDOW_APPS), None, None) is None


@pytest.mark.parametrize(("phrase", "app"), [("Safari aç", "Safari"), ("cheome aç", "Google Chrome")])
def test_opening_an_app_tolerates_its_name_ending_and_a_typo(phrase: str, app: str) -> None:
    # "Safari aç" used to be read as "safar" + the suffix "i" and went to the planner.
    plan = _try_local_instant_plan(phrase, _apps_snap(["Finder"]), None, None)
    assert plan is not None and [(s.op, s.app) for s in plan.steps] == [("focus_app", app)]


class _AppsDaemon:
    def __init__(self) -> None:
        self.running = ["Finder", "Google Chrome"]

    async def list_apps(self) -> dict[str, object]:
        return {"ok": True, "installed": ["Safari"], "running": [{"name": n} for n in self.running]}


async def test_the_planner_sees_an_app_quit_at_once(tmp_path: Path) -> None:
    """A 60 s cache kept showing a quit Chrome: the planner then spent 66 s quitting it again (2026-12-17)."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=False)
    cfg.data_dir = tmp_path
    cfg.demo_mode = False  # load() turns demo on without a planner key
    daemon = _AppsDaemon()
    orch = AgentOrchestrator(
        cfg,
        ScreenCapture(demo_mode=True),
        AXInspector(demo_mode=True),
        DecisionGate(demo_mode=True),
        MacroPlanner(cfg),
        SpeculativeExecutor(AXInspector(demo_mode=True), dry_run=True, step_pacing_ms=0),
        RoutineCache(tmp_path / "r.json"),
        daemon,  # type: ignore[arg-type]
    )
    first = _apps_snap([])
    await orch._attach_installed_apps(first)
    assert "Google Chrome" in first.running_apps
    daemon.running = ["Finder"]
    second = _apps_snap([])
    await orch._attach_installed_apps(second)
    assert second.running_apps == ["Finder"]


@pytest.mark.parametrize(("phrase", "app"), [("Blender'ı aç", "Blender"), ("Antigravity'yi aç", "Antigravity"), ("ollamayı aç", "Ollama")])
def test_opening_an_installed_app_by_its_exact_name_is_instant(phrase: str, app: str) -> None:
    snap = _apps_snap(["Finder"])
    snap.installed_apps = ["Blender", "Antigravity", "Ollama", ".OmniAgent.stage"]
    plan = _try_local_instant_plan(phrase, snap, None, None)
    assert plan is not None and [(s.op, s.app) for s in plan.steps] == [("focus_app", app)]


def test_an_installed_app_is_never_guessed_from_a_near_name() -> None:
    snap = _apps_snap(["Finder"])
    snap.installed_apps = ["Defter"]
    assert _try_local_instant_plan("Not defterini aç", snap, None, None) is None
