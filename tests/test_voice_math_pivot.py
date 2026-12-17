"""Tests for 0 ms local math, mid-sentence voice pivot, PTT snapshot pre-warm, and voice approval/cancel."""

from __future__ import annotations

from pathlib import Path

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import (
    AgentOrchestrator,
    _try_local_instant_plan,
    evaluate_local_math,
    extract_mid_sentence_pivot,
)
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import ApprovalRequest, AXNode, DesktopSnapshot
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.server.app import is_voice_cancel_phrase


def _snap() -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Safari",
        bundle_id="com.apple.Safari",
        window_title="Test",
        screen_w=1710,
        screen_h=1112,
        ax_hash="h1",
        elements=[AXNode(id="#1", role="AXButton", title="OK", x=10, y=10, w=50, h=30)],
    )


def test_evaluate_local_math_positive_tr_and_en() -> None:
    assert evaluate_local_math("509 * 100") == "50900"
    assert evaluate_local_math("what is 12.5 percent of 840?") == "105"
    assert evaluate_local_math("12.5% of 840") == "105"
    assert evaluate_local_math("840'ın yüzde 12.5'i kaç") == "105"
    assert evaluate_local_math("840'ın yüzde 12,5'i kaç eder?") == "105"
    assert evaluate_local_math("15 çarpı 8") == "120"
    assert evaluate_local_math("144 bölü 12") == "12"
    assert evaluate_local_math("25 artı 37 kaçtır") == "62"
    assert evaluate_local_math("0.1 + 0.2") == "0.3"
    assert evaluate_local_math("2^10") == "1024"


def test_evaluate_local_math_negative_boundaries() -> None:
    assert evaluate_local_math("5") is None
    assert evaluate_local_math("Safari'yi aç") is None
    assert evaluate_local_math("10 / 0") is None
    assert evaluate_local_math("2 ** 500") is None
    assert evaluate_local_math("509 * 100 yaz ve gönder") is None
    assert evaluate_local_math("open page 2 of 5") is None


def test_evaluate_local_math_rejects_dates_and_phones() -> None:
    for non_math in (
        "2026-12-17",
        "17-12-2026",
        "01/15/2026",
        "15/01/2026",
        "12/25",
        "555-123-4567",
        "(555) 123-4567",
        "+1-555-123-4567",
    ):
        assert evaluate_local_math(non_math) is None


def test_evaluate_local_math_bounds_nested_powers() -> None:
    assert evaluate_local_math("(10**200)**2 / 3") is None
    assert evaluate_local_math("((2**200)**200)") is None
    assert evaluate_local_math("(10**200) * (10**200)") is None


def test_local_math_hits_zero_ms_instant_plan() -> None:
    plan = _try_local_instant_plan("840'ın yüzde 12.5'i kaç?", _snap(), None, None)
    assert plan is not None
    assert plan.model == "local-math-0ms"
    assert plan.done is True
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "say"
    assert plan.steps[0].text == "105"


def test_extract_mid_sentence_pivot_tr_and_en() -> None:
    assert extract_mid_sentence_pivot("Hesap Makinesi'ni aç, hayır Notlar'ı aç") == "Notlar'ı aç"
    assert extract_mid_sentence_pivot("Safari'yi aç yok boşver Spotify'ı aç") == "Spotify'ı aç"
    assert extract_mid_sentence_pivot("open Chess, no wait, open Notes instead") == "open Notes"
    assert extract_mid_sentence_pivot("open Safari, I mean Chrome") == "Chrome"
    # "hayır" / "yok" inside a goal is content, not a change of mind: the goal is kept whole.
    for kept in (
        "Mesaja hayır yaz ve gönder",
        "Notlar'a yaz: hayır bugün yok",
        "Ankete hayır cevabı ver",
        "Ahmet'e 'hayır, gelemiyorum' yaz",
        "Notlara sorun yok yaz",
        "the answer is actually 42, type it",
    ):
        assert extract_mid_sentence_pivot(kept) == kept
    # Standalone "hayır" / "no" must NOT be stripped.
    assert extract_mid_sentence_pivot("hayır") == "hayır"
    assert extract_mid_sentence_pivot("no") == "no"

    pivoted_plan = _try_local_instant_plan("open Chess, no wait, open Notes instead", _snap(), None, None)
    assert pivoted_plan is not None
    assert pivoted_plan.model == "local-shortcut-0ms"
    assert pivoted_plan.steps[0].app == "Notes"


def test_is_voice_cancel_phrase() -> None:
    for p in ("dur", "Dur!", "iptal", "iptal et", "vazgeç", "stop", "cancel", "never mind", "hold on"):
        assert is_voice_cancel_phrase(p) is True
    for p in ("evet", "onayla", "yes", "Safari'yi aç", "hayır Notlar'ı aç"):
        assert is_voice_cancel_phrase(p) is False


async def test_prewarm_snapshot_is_reused_by_handle_goal(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True, planner_spec="demo")
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(api_key=None, demo_mode=True)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=True)
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))

    snap_calls = 0

    async def counting_snapshot(_size: tuple[int, int], *, daemon: object = None, allow_ocr: bool = False) -> DesktopSnapshot:
        nonlocal snap_calls
        snap_calls += 1
        return _snap()

    inspector.snapshot_async = counting_snapshot  # type: ignore[method-assign]

    await orch.prewarm_snapshot()
    assert snap_calls == 1

    events: list[tuple[str, dict[str, object]]] = []

    async def emit(kind: str, payload: dict[str, object]) -> None:
        events.append((kind, payload))

    async def approve(_req: ApprovalRequest) -> bool:
        return True

    res = await orch.handle_goal(goal="509 * 100", emit=emit, request_approval=approve)
    assert res["status"] == "dry_run_done"
    # handle_goal reused the prewarmed snapshot instead of taking a second one.
    assert snap_calls == 1
    step_events = [p for kind, p in events if kind == "step_update" and p.get("status") == "done"]
    assert step_events and "50900" in str(step_events[0].get("detail"))
