"""The phone switches the planner model at runtime (`set_planner`)."""

from __future__ import annotations

from pathlib import Path

from airtap.config import AirtapConfig
from airtap.engine.planner_choices import available_choices, unavailable_choices
from airtap.server.app import AirtapRuntime
from tests.test_transcribe import Phone


def runtime_with_choices(tmp_path: Path) -> AirtapRuntime:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    runtime.planner_choices = available_choices(True, frozenset({"claude"}))
    runtime.planner_unavailable = unavailable_choices(True, frozenset({"claude"}))
    return runtime


async def test_set_planner_switches_both_lanes_for_the_planner_and_tells_every_phone(tmp_path: Path) -> None:
    runtime = runtime_with_choices(tmp_path)
    phone, other = Phone(), Phone()
    runtime.control_clients.update({phone.ws, other.ws})

    await runtime.set_planner(phone.ws, "claude-sonnet")

    assert (runtime.planner.config.planner_spec, runtime.planner.config.effective_smart_planner_spec) == (
        "claude-cli:sonnet",
        "claude-cli:sonnet",
    )
    changed = {"planner_choice": "claude-sonnet", "planner_model": "claude-cli:sonnet", "smart_planner_model": "claude-cli:sonnet"}
    assert ("planner_changed", changed) in other.events
    assert runtime.hello_payload()["planner_choice"] == "claude-sonnet"


async def test_set_planner_refuses_a_model_this_mac_does_not_offer(tmp_path: Path) -> None:
    runtime = runtime_with_choices(tmp_path)
    phone = Phone()
    runtime.control_clients.add(phone.ws)
    before = runtime.config.planner_spec

    await runtime.set_planner(phone.ws, "antigravity")

    assert runtime.config.planner_spec == before
    assert phone.details("assistant_say") == ["Bu Mac'te 'antigravity' modeli kullanılamıyor."]


def test_hello_lists_every_planner_by_provider_with_the_reason_a_missing_one_cannot_run(tmp_path: Path) -> None:
    hello = runtime_with_choices(tmp_path).hello_payload()

    assert [(c["id"], c["provider"], c["model"]) for c in hello["planner_choices"]] == [
        ("gemini", "Gemini", "gemini-3.5-flash-lite"),
        ("claude-sonnet", "Claude", "sonnet"),
    ]
    assert [(u["id"], u["provider"], u["model"], u["reason"]) for u in hello["planner_unavailable"]] == [
        ("codex-terra", "ChatGPT", "gpt-6.1-terra", "codex CLI bu Mac'te kurulu değil"),
        ("antigravity", "Antigravity", "gemini-4-hydrogen-low", "Araçları kapatılamıyor (güvenlik)"),
    ]


def test_without_a_gemini_key_gemini_is_listed_as_unavailable() -> None:
    assert [(u.choice.id, u.reason) for u in unavailable_choices(False, frozenset({"claude", "codex", "agy"}))] == [
        ("gemini", "Gemini API anahtarı yok"),
        ("antigravity", "Araçları kapatılamıyor (güvenlik)"),
    ]


def test_antigravity_is_never_offered_even_when_agy_is_installed() -> None:
    """The planner must have no callable tool, and `agy` cannot switch its tools off. Audit finding, 2026-12-18."""
    assert "antigravity" not in [c.id for c in available_choices(True, frozenset({"claude", "codex", "agy"}))]
