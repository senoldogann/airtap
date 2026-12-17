"""Regression tests for demo planner safety enforcement and Gemini Flash-Lite pricing."""

from __future__ import annotations

from airtap.config import GEMINI_PLANNER_MODEL, MODEL_PRICING, AirtapConfig, estimate_cost_usd


def test_planner_demo_forces_demo_mode_and_disables_live_and_yolo() -> None:
    cfg = AirtapConfig.load(dry_run=False, yolo_mode=True, demo_mode=False, planner_spec="demo")

    assert cfg.demo_mode is True
    assert cfg.dry_run is True
    assert cfg.allow_live_mode is False
    assert cfg.yolo_mode is False
    assert cfg.planner_spec == "demo"
    assert cfg.smart_planner_spec == "demo"
    assert cfg.decider_model == "heuristic"


def test_demo_mode_flag_overrides_planner_live_and_yolo() -> None:
    cfg = AirtapConfig.load(
        dry_run=False,
        yolo_mode=True,
        demo_mode=True,
        planner_spec=f"gemini:{GEMINI_PLANNER_MODEL}",
    )

    assert cfg.demo_mode is True
    assert cfg.dry_run is True
    assert cfg.allow_live_mode is False
    assert cfg.yolo_mode is False
    assert cfg.planner_spec == "demo"
    assert cfg.smart_planner_spec == "demo"
    assert cfg.decider_model == "heuristic"


def test_gemini_planner_model_in_pricing_and_uses_verified_rates() -> None:
    assert GEMINI_PLANNER_MODEL in MODEL_PRICING
    rates = MODEL_PRICING[GEMINI_PLANNER_MODEL]
    assert rates == {"input": 0.30, "cached_input": 0.03, "output": 2.50}

    cost = estimate_cost_usd(
        f"gemini:{GEMINI_PLANNER_MODEL}",
        prompt_tokens=1_000_000,
        cached_tokens=200_000,
        completion_tokens=100_000,
    )
    expected = round(((800_000 * 0.30) + (200_000 * 0.03) + (100_000 * 2.50)) / 1_000_000.0, 6)
    fallback_cost = round(((800_000 * 0.50) + (200_000 * 0.05) + (100_000 * 2.00)) / 1_000_000.0, 6)

    assert cost == expected
    assert cost != fallback_cost
