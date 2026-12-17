"""Security regression tests for RoutineCache allowlist and _load() validation."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from airtap.engine.planner import RoutineCache, _steps_cacheable
from airtap.models import MacroStep, SavedRoutine


@pytest.mark.parametrize(
    "step",
    [
        MacroStep(op="double_click", x=100, y=100, risk=0),
        MacroStep(op="right_click", x=100, y=100, risk=0),
        MacroStep(op="drag", x=10, y=10, x2=50, y2=50, risk=0),
        MacroStep(op="draw_path", points=[[10.0, 10.0], [20.0, 20.0]], risk=0),
        MacroStep(op="sketch_image", prompt="draw a cat", risk=0),
        MacroStep(op="generate_image", prompt="generate a cat", risk=0),
        MacroStep(op="shell", command="ls -la", risk=0),
        MacroStep(op="type", text="hello", risk=0),
        MacroStep(op="open_url", url="https://example.com", risk=0),
        MacroStep(op="click_xy", x=10, y=10, risk=0),
        MacroStep(op="hotkey", keys=["cmd", "c"], risk=0),
    ],
)
def test_store_rejects_disallowed_ops(tmp_path: Path, step: MacroStep) -> None:
    cache_path = tmp_path / "routines.json"
    cache = RoutineCache(cache_path)

    assert _steps_cacheable([step]) is False
    assert cache.store("run action", "Finder", [step]) is False
    assert cache.lookup("run action", "Finder") is None
    assert not cache_path.exists()


@pytest.mark.parametrize(
    "step",
    [
        MacroStep(op="focus_app", app="Google Chrome", risk=2),
        MacroStep(op="click_ax", ax_id="#1", ax_fingerprint="fp_1", risk=2),
    ],
)
def test_store_rejects_any_step_that_needs_approval(tmp_path: Path, step: MacroStep) -> None:
    cache_path = tmp_path / "routines.json"
    cache = RoutineCache(cache_path)
    safe_step = MacroStep(op="focus_app", app="Google Chrome", risk=0)

    assert _steps_cacheable([step]) is False
    assert _steps_cacheable([safe_step, step]) is False
    assert cache.store("risky routine", "Google Chrome", [safe_step, step]) is False
    assert cache.lookup("risky routine", "Google Chrome") is None


def test_store_rejects_empty_and_unfingerprinted_click_ax(tmp_path: Path) -> None:
    cache = RoutineCache(tmp_path / "routines.json")

    assert _steps_cacheable([]) is False
    assert cache.store("empty", "Finder", []) is False

    unfingerprinted = MacroStep(op="click_ax", ax_id="#3", risk=0)
    assert _steps_cacheable([unfingerprinted]) is False
    assert cache.store("click button", "Finder", [unfingerprinted]) is False


def test_store_accepts_allowed_risk_zero_ops_and_reloads(tmp_path: Path) -> None:
    cache_path = tmp_path / "routines.json"
    cache = RoutineCache(cache_path)
    steps = [
        MacroStep(op="focus_app", app="Google Chrome", risk=0),
        MacroStep(op="click_ax", ax_id="#1", ax_fingerprint="fp_search", risk=0),
        MacroStep(op="scroll", dy=-4, risk=0),
        MacroStep(op="wait_ui", wait_ms=150, risk=0),
        MacroStep(op="say", text="Ready", risk=0),
    ]

    assert _steps_cacheable(steps) is True
    assert cache.store("open search", "Google Chrome", steps) is True

    reloaded = RoutineCache(cache_path)
    found = reloaded.lookup("open search", "Google Chrome")
    assert found is not None
    assert [s.op for s in found.steps] == ["focus_app", "click_ax", "scroll", "wait_ui", "say"]


def test_load_filters_poisoned_and_corrupt_entries_without_wiping_valid(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache_path = tmp_path / "routines.json"
    valid_routine = SavedRoutine(
        goal_key="google chrome::open settings",
        goal_original="open settings",
        app_context="Google Chrome",
        steps=[MacroStep(op="click_ax", ax_id="#2", ax_fingerprint="fp_settings", risk=0)],
    )
    poisoned_shell = SavedRoutine(
        goal_key="terminal::run cleanup",
        goal_original="run cleanup",
        app_context="Terminal",
        steps=[MacroStep(op="shell", command="rm -rf /tmp/x", risk=2)],
    )
    poisoned_risk2 = SavedRoutine(
        goal_key="google chrome::submit form",
        goal_original="submit form",
        app_context="Google Chrome",
        steps=[MacroStep(op="click_ax", ax_id="#4", ax_fingerprint="fp_submit", risk=2)],
    )
    poisoned_disallowed_op = SavedRoutine(
        goal_key="finder::double click item",
        goal_original="double click item",
        app_context="Finder",
        steps=[MacroStep(op="double_click", x=200, y=300, risk=0)],
    )
    payload = {
        poisoned_shell.goal_key: poisoned_shell.model_dump(),
        poisoned_risk2.goal_key: poisoned_risk2.model_dump(),
        poisoned_disallowed_op.goal_key: poisoned_disallowed_op.model_dump(),
        "corrupt::entry": {"goal_key": "corrupt::entry", "steps": "not-a-list"},
        valid_routine.goal_key: valid_routine.model_dump(),
    }
    cache_path.write_text(json.dumps(payload), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="airtap.planner"):
        cache = RoutineCache(cache_path)

    assert cache.lookup("run cleanup", "Terminal") is None
    assert cache.lookup("submit form", "Google Chrome") is None
    assert cache.lookup("double click item", "Finder") is None

    loaded_valid = cache.lookup("open settings", "Google Chrome")
    assert loaded_valid is not None
    assert len(loaded_valid.steps) == 1
    assert loaded_valid.steps[0].op == "click_ax"
    assert loaded_valid.steps[0].ax_fingerprint == "fp_settings"
    assert any("Skipping corrupt routine cache entry" in rec.message for rec in caplog.records)
    assert any("Skipping disallowed routine cache entry" in rec.message for rec in caplog.records)


def test_load_handles_invalid_json_and_non_object_root(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert RoutineCache(bad_json).lookup("anything", "Finder") is None

    list_root = tmp_path / "list.json"
    list_root.write_text("[]", encoding="utf-8")
    assert RoutineCache(list_root).lookup("anything", "Finder") is None


def test_a_typical_plan_ending_in_done_is_still_cached(tmp_path: Path) -> None:
    """The allowlist must keep the cache useful: planners end most plans with `done`."""
    cache_path = tmp_path / "routines.json"
    steps = [
        MacroStep(op="launch_app", app="Notes", risk=0),
        MacroStep(op="click_ax", ax_id="#4", ax_fingerprint="fp_new_note", risk=1),
        MacroStep(op="key", name="return", risk=0),
        MacroStep(op="done", risk=0),
    ]
    assert RoutineCache(cache_path).store("new note", "Notes", steps) is True
    found = RoutineCache(cache_path).lookup("new note", "Notes")
    assert found is not None
    assert [s.op for s in found.steps] == ["launch_app", "click_ax", "key", "done"]
