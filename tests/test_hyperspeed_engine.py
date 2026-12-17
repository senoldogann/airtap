"""Unit tests for Airtap HyperSpeed Engine (local router, workflow cache, dispatcher)."""

from __future__ import annotations

from pathlib import Path

import pytest

from airtap.hyperspeed import (
    TIER_TARGET_SPECS,
    ExecutionTier,
    HyperSpeedDispatcher,
    LocalCommandRouter,
    VerifiedWorkflowCache,
    route_local,
    strip_turkish_app_suffix,
)
from airtap.models import ExpectAssertion, MacroPlan, MacroStep

# ---------------------------------------------------------------------------
# 1. LocalCommandRouter — Turkish & English Routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("goal", "expected_op", "expected_app"),
    [
        ("Safari'yi aç", "focus_app", "Safari"),
        ("Safari’yi aç", "focus_app", "Safari"),
        ("open Slack", "focus_app", "Slack"),
        ("Chrome aç", "focus_app", "Google Chrome"),
        ("Finder'ı aç", "focus_app", "Finder"),
        ("Terminal aç", "focus_app", "Terminal"),
        ("Slack'e geç", "focus_app", "Slack"),
        ("Visual Studio Code'u aç", "focus_app", "Visual Studio Code"),
        ("launch Spotify", "launch_app", "Spotify"),
        ("Terminal'i başlat", "launch_app", "Terminal"),
        ("Notlar'ı aç", "focus_app", "Notes"),
    ],
)
def test_local_router_open_and_focus_apps(goal: str, expected_op: str, expected_app: str) -> None:
    match = route_local(goal)
    assert match is not None
    assert match.tier == "native_swift"
    assert match.confidence == 1.0
    assert match.latency_ms < 10.0
    assert isinstance(match.plan, MacroPlan)
    assert len(match.plan.steps) == 1
    step = match.plan.steps[0]
    assert step.op == expected_op
    assert step.app == expected_app
    assert step.risk == 0
    assert step.expect is not None
    assert step.expect.front_app == expected_app


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Safari'yi", "Safari"),
        ("Finder'ı", "Finder"),
        ("Chrome'u", "Google Chrome"),
        ("Müzik'ü", "Music"),
        ("Slack'i", "Slack"),
        ("Safariyi", "Safari"),
        ("Notları", "Notes"),
        ("vscode", "Visual Studio Code"),
    ],
)
def test_turkish_suffix_normalization(raw: str, expected: str) -> None:
    assert strip_turkish_app_suffix(raw) == expected


@pytest.mark.parametrize(
    ("goal", "expected_op", "expected_dy", "expected_keys"),
    [
        ("aşağı kaydır", "scroll", -420, None),
        ("scroll down", "scroll", -420, None),
        ("yukarı kaydır", "scroll", 420, None),
        ("scroll up", "scroll", 420, None),
        ("en üste çık", "hotkey", 0, ["cmd", "up"]),
        ("en alta in", "hotkey", 0, ["cmd", "down"]),
    ],
)
def test_local_router_scroll_commands(
    goal: str,
    expected_op: str,
    expected_dy: int,
    expected_keys: list[str] | None,
) -> None:
    match = route_local(goal)
    assert match is not None
    assert match.tier == "native_swift"
    step = match.plan.steps[0]
    assert step.op == expected_op
    assert step.dy == expected_dy
    assert step.keys == expected_keys
    assert step.risk == 0


@pytest.mark.parametrize(
    ("goal", "expected_keys"),
    [
        ("geri git", ["cmd", "["]),
        ("go back", ["cmd", "["]),
        ("ileri git", ["cmd", "]"]),
        ("go forward", ["cmd", "]"]),
        ("sekmeyi kapat", ["cmd", "w"]),
        ("close tab", ["cmd", "w"]),
        ("yeni sekme", ["cmd", "t"]),
        ("new tab", ["cmd", "t"]),
        ("sayfayı yenile", ["cmd", "r"]),
        ("refresh", ["cmd", "r"]),
        ("yenile", ["cmd", "r"]),
    ],
)
def test_local_router_browser_navigation(goal: str, expected_keys: list[str]) -> None:
    match = route_local(goal)
    assert match is not None
    assert match.tier == "native_swift"
    step = match.plan.steps[0]
    assert step.op == "hotkey"
    assert step.keys == expected_keys
    assert step.risk == 0


@pytest.mark.parametrize(
    ("goal", "expected_url", "expected_host"),
    [
        ("github.com aç", "https://github.com", "github.com"),
        ("open https://docs.python.org/3/", "https://docs.python.org/3/", "docs.python.org"),
        ("open example.com", "https://example.com", "example.com"),
        ("https://airtap.dev aç", "https://airtap.dev", "airtap.dev"),
    ],
)
def test_local_router_direct_url_opening(goal: str, expected_url: str, expected_host: str) -> None:
    match = route_local(goal)
    assert match is not None
    assert match.matched_rule == "open_url"
    step = match.plan.steps[0]
    assert step.op == "open_url"
    assert step.url == expected_url
    assert step.expect is not None
    assert step.expect.url_contains == expected_host


# ---------------------------------------------------------------------------
# 2. LocalCommandRouter — Safety Guard & Multi-Clause Non-Routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "unsafe_goal",
    [
        "dosyayı sil",
        "delete old backups",
        "mail gönder",
        "send email to team",
        "faturayı öde",
        "pay invoice",
        "Airtap'ı kapat",
        "Terminal'i kapat",
        "close Terminal",
        "quit Airtap",
        "Safari'yi aç ve github.com'a git",
        "Chrome aç sonra aşağı kaydır",
        "open Slack then scroll down",
        "open Finder and delete temp",
    ],
)
def test_local_router_blocks_destructive_and_multiclause_goals(unsafe_goal: str) -> None:
    router = LocalCommandRouter()
    assert router.route(unsafe_goal) is None


# ---------------------------------------------------------------------------
# 3. VerifiedWorkflowCache — Registration, Matching, Substitution, Demotion
# ---------------------------------------------------------------------------


def test_workflow_cache_exact_and_parameterized_match(tmp_path: Path) -> None:
    db_file = tmp_path / "workflows.db"
    with VerifiedWorkflowCache(db_path=db_file) as cache:
        record = cache.register_workflow(
            workflow_id="wf_invoice_download",
            trigger_patterns=["fatura indir {ay}", "download invoice {ay}"],
            app_context="Google Chrome",
            steps=[
                MacroStep(op="open_url", url="https://billing.example.com/invoices/{ay}", risk=0),
                MacroStep(
                    op="type",
                    text="Fatura {ay}",
                    enter=True,
                    risk=0,
                    expect=ExpectAssertion(contains_text="{ay}"),
                ),
            ],
            param_schema={"ay": {"type": "string"}},
            verified=True,
        )
        assert record.verified is True
        assert record.hit_count == 0

        # Parameterized match with Turkish input
        match = cache.match("fatura indir Ocak", app_context="Google Chrome")
        assert match is not None
        assert match.workflow_id == "wf_invoice_download"
        assert match.params == {"ay": "ocak"}
        assert match.confidence == 0.95
        assert len(match.plan.steps) == 2
        assert match.plan.steps[0].url == "https://billing.example.com/invoices/ocak"
        assert match.plan.steps[1].text == "Fatura ocak"
        assert match.plan.steps[1].expect is not None
        assert match.plan.steps[1].expect.contains_text == "ocak"

        # Wrong app_context should not match app-scoped workflow
        assert cache.match("fatura indir Ocak", app_context="Slack") is None

    # Re-open SQLite DB to verify persistence
    with VerifiedWorkflowCache(db_path=db_file) as reopened:
        persisted = reopened.get_workflow("wf_invoice_download")
        assert persisted is not None
        assert persisted.verified is True


def test_workflow_cache_unverified_ignored_and_exact_beats_template() -> None:
    with VerifiedWorkflowCache(":memory:") as cache:
        cache.register_workflow(
            workflow_id="wf_unverified",
            trigger_patterns=["daily standup"],
            steps=[MacroStep(op="focus_app", app="Slack", risk=0)],
            verified=False,
        )
        assert cache.match("daily standup") is None

        cache.register_workflow(
            workflow_id="wf_template",
            trigger_patterns=["open board {name}"],
            steps=[MacroStep(op="open_url", url="https://boards.example.com/{name}", risk=0)],
            verified=True,
        )
        cache.register_workflow(
            workflow_id="wf_exact",
            trigger_patterns=["open board sprint"],
            steps=[MacroStep(op="open_url", url="https://boards.example.com/sprint-pinned", risk=0)],
            verified=True,
        )
        match = cache.match("open board sprint")
        assert match is not None
        assert match.workflow_id == "wf_exact"
        assert match.confidence == 1.0


def test_workflow_cache_outcome_metrics_and_auto_demotion() -> None:
    with VerifiedWorkflowCache(":memory:", max_consecutive_failures=2) as cache:
        cache.register_workflow(
            workflow_id="wf_flaky",
            trigger_patterns=["export report"],
            steps=[MacroStep(op="hotkey", keys=["cmd", "e"], risk=0)],
            verified=True,
        )

        # Two successful runs update hit_count and rolling avg_latency_ms
        r1 = cache.record_outcome("wf_flaky", success=True, latency_ms=20.0)
        assert r1 is not None
        assert r1.hit_count == 1
        assert r1.avg_latency_ms == 20.0

        r2 = cache.record_outcome("wf_flaky", success=True, latency_ms=40.0)
        assert r2 is not None
        assert r2.hit_count == 2
        assert r2.avg_latency_ms == 30.0

        # First failure keeps workflow verified (consecutive_failures == 1 < 2)
        f1 = cache.record_outcome("wf_flaky", success=False, latency_ms=50.0)
        assert f1 is not None
        assert f1.failure_count == 1
        assert f1.consecutive_failures == 1
        assert f1.verified is True
        assert cache.match("export report") is not None

        # A success resets consecutive_failures back to 0
        ok = cache.record_outcome("wf_flaky", success=True, latency_ms=30.0)
        assert ok is not None
        assert ok.consecutive_failures == 0

        # Two consecutive failures auto-demote the workflow so it falls back to Planner
        cache.record_outcome("wf_flaky", success=False, latency_ms=45.0)
        f2 = cache.record_outcome("wf_flaky", success=False, latency_ms=60.0)
        assert f2 is not None
        assert f2.consecutive_failures == 2
        assert f2.verified is False
        assert cache.match("export report") is None


# ---------------------------------------------------------------------------
# 4. HyperSpeedDispatcher — Tiered Selection & Escalation
# ---------------------------------------------------------------------------


def test_dispatcher_selects_fastest_safe_tier() -> None:
    with VerifiedWorkflowCache(":memory:") as cache:
        cache.register_workflow(
            workflow_id="wf_sync_inbox",
            trigger_patterns=["inbox senkronize et"],
            app_context="Mail",
            steps=[MacroStep(op="hotkey", keys=["cmd", "shift", "n"], risk=0)],
            verified=True,
        )
        dispatcher = HyperSpeedDispatcher(workflow_cache=cache)

        # Tier 1: Native Swift local router
        d1 = dispatcher.select_route("Safari'yi aç")
        assert d1.tier == ExecutionTier.NATIVE_SWIFT
        assert d1.requires_llm is False
        assert d1.plan is not None
        assert d1.local_match is not None

        # Tier 2: Learned verified workflow cache
        d2 = dispatcher.select_route("inbox senkronize et", app_context="Mail")
        assert d2.tier == ExecutionTier.LEARNED_WORKFLOW
        assert d2.requires_llm is False
        assert d2.plan is not None
        assert d2.workflow_match is not None

        # Tier 3: Accessibility API when AX target is known
        d3 = dispatcher.select_route("click Export button", has_ax_target=True, has_dom_target=True)
        assert d3.tier == ExecutionTier.ACCESSIBILITY_API
        assert d3.requires_llm is False

        # Tier 4: Browser DOM when DOM target is known
        d4 = dispatcher.select_route("click Checkout", has_dom_target=True)
        assert d4.tier == ExecutionTier.BROWSER_DOM
        assert d4.requires_llm is False

        # Tier 5: Default LLM Reflex
        d5 = dispatcher.select_route("click the blue icon near top right")
        assert d5.tier == ExecutionTier.LLM_REFLEX
        assert d5.requires_llm is True
        assert d5.requires_safety_gate is False

        # Tier 6: Complex Reasoning for multi-step / analytical goals
        d6 = dispatcher.select_route("son 3 faturayı karşılaştır ve özetle", has_ax_target=True)
        assert d6.tier == ExecutionTier.COMPLEX_REASONING
        assert d6.requires_llm is True

        # Safety escalation for destructive goals (never fast-routed)
        d_safe = dispatcher.select_route("faturayı öde", has_ax_target=True, has_dom_target=True)
        assert d_safe.tier == ExecutionTier.LLM_REFLEX
        assert d_safe.requires_llm is True
        assert d_safe.requires_safety_gate is True


def test_tier_target_specs_marked_as_engineering_targets() -> None:
    for tier in ExecutionTier:
        spec = TIER_TARGET_SPECS[tier]
        assert spec.is_engineering_target is True
        assert spec.target_min_ms < spec.target_max_ms
        assert "Engineering target" in spec.description


def test_workflow_cache_rejects_empty_patterns_or_steps() -> None:
    with VerifiedWorkflowCache(":memory:") as cache:
        with pytest.raises(ValueError, match="trigger_patterns"):
            cache.register_workflow([], [MacroStep(op="scroll", dy=-100)])
        with pytest.raises(ValueError, match="steps"):
            cache.register_workflow(["scroll"], [])
