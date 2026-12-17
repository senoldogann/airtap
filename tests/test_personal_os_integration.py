"""Integration tests for airtap.personal_os (Personal OS 1.0 runtime facade)."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from airtap.personal_os import (
    FORBIDDEN_SECRET_KEYS,
    REDACTED_VALUE,
    SUBSYSTEM_MODULES,
    PersonalOSRuntime,
    redact_secret_text,
    sanitize_payload,
)


def _walk_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k).lower())
            keys.update(_walk_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_walk_keys(item))
    return keys


def test_runtime_initializes_cleanly_in_demo_mode() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)
    assert runtime.demo_mode is True

    availability = runtime.available_subsystems()
    assert set(availability.keys()) == set(SUBSYSTEM_MODULES.keys())
    assert all(isinstance(v, bool) for v in availability.values())


def test_build_snapshot_matches_frontend_schema_and_contains_no_secrets() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)
    snapshot = runtime.build_snapshot()

    for key in ("subsystems", "scheduled_jobs", "vault_refs", "pending_handoffs", "memory_skills", "agents"):
        assert key in snapshot

    assert len(snapshot["scheduled_jobs"]) >= 1
    first_job = snapshot["scheduled_jobs"][0]
    for field in ("id", "title", "cadenceLabel", "nextRunLabel", "enabled", "status", "agentRole"):
        assert field in first_job

    assert len(snapshot["vault_refs"]) >= 1
    for ref in snapshot["vault_refs"]:
        assert ref["refUri"].startswith("vault://")
        assert ref["category"] in {"login", "api_key", "payment_ref", "identity"}
        assert isinstance(ref["allowedDomains"], list)
        assert isinstance(ref["requiresTouchId"], bool)

    assert len(snapshot["pending_handoffs"]) >= 1
    first_handoff = snapshot["pending_handoffs"][0]
    assert first_handoff["reason"] in {"cloudflare", "recaptcha", "two_factor", "manual_login"}
    for field in ("id", "domain", "reason", "title", "instructions"):
        assert field in first_handoff

    assert len(snapshot["memory_skills"]) >= 1
    first_mem = snapshot["memory_skills"][0]
    assert first_mem["layer"] in {"episodic", "semantic", "skill"}
    for field in ("id", "title", "summary", "layer", "verified", "tags", "updatedLabel"):
        assert field in first_mem

    assert len(snapshot["agents"]) >= 1
    first_agent = snapshot["agents"][0]
    assert first_agent["lane"] in {"zero_model", "fast", "reasoning", "vision"}
    for field in ("role", "displayName", "responsibility", "lane", "effectiveModel", "requiresVerifier", "activeTasks"):
        assert field in first_agent

    all_keys = _walk_keys(snapshot)
    assert all_keys.isdisjoint(FORBIDDEN_SECRET_KEYS)


def test_secret_sanitization_strips_keys_and_redacts_tokens() -> None:
    dirty = {
        "refUri": "vault://api_keys/openai",
        "secret": "sk-1234567890abcdef123456",
        "password": "super-secret-password",
        "note": "leaked token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 inside text",
        "nested": [{"api_key": "AIzaSyDummyKeyValue1234567890", "safe": "ok"}],
    }
    cleaned = sanitize_payload(dirty)
    assert "secret" not in cleaned
    assert "password" not in cleaned
    assert "api_key" not in cleaned["nested"][0]
    assert cleaned["nested"][0]["safe"] == "ok"
    assert "ghp_" not in cleaned["note"]
    assert REDACTED_VALUE in cleaned["note"]
    assert redact_secret_text("key sk-1234567890abcdef") == f"key {REDACTED_VALUE}"


@pytest.mark.asyncio
async def test_ws_event_personal_os_snapshot() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)
    resp = await runtime.handle_ws_event("personal_os_snapshot", {})
    assert resp["ok"] is True
    assert resp["type"] == "personal_os_snapshot"
    assert "scheduled_jobs" in resp["payload"]
    assert "vault_refs" in resp["payload"]


@pytest.mark.asyncio
async def test_ws_event_schedule_toggle() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)
    job_id = runtime.build_snapshot()["scheduled_jobs"][0]["id"]

    off_resp = await runtime.handle_ws_event("schedule_toggle", {"job_id": job_id, "enabled": False})
    assert off_resp["ok"] is True
    assert off_resp["payload"]["enabled"] is False
    assert off_resp["payload"]["status"] == "paused"

    on_resp = await runtime.handle_ws_event("schedule_toggle", {"id": job_id, "enabled": True})
    assert on_resp["ok"] is True
    assert on_resp["payload"]["enabled"] is True
    assert on_resp["payload"]["status"] == "active"

    missing_resp = await runtime.handle_ws_event("schedule_toggle", {"job_id": "nonexistent", "enabled": True})
    assert missing_resp["ok"] is False


@pytest.mark.asyncio
async def test_ws_event_handoff_complete_and_cancel() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)
    handoffs = runtime.build_snapshot()["pending_handoffs"]
    assert len(handoffs) >= 2

    first_id = handoffs[0]["id"]
    second_id = handoffs[1]["id"]

    complete_resp = await runtime.handle_ws_event("handoff_complete", {"handoff_id": first_id})
    assert complete_resp["ok"] is True
    assert complete_resp["payload"]["status"] == "completed"
    remaining_ids = [h["id"] for h in runtime.build_snapshot()["pending_handoffs"]]
    assert first_id not in remaining_ids

    cancel_resp = await runtime.handle_ws_event("handoff_cancel", {"id": second_id})
    assert cancel_resp["ok"] is True
    assert cancel_resp["payload"]["status"] == "cancelled"
    assert second_id not in [h["id"] for h in runtime.build_snapshot()["pending_handoffs"]]

    unknown_resp = await runtime.handle_ws_event("handoff_complete", {"handoff_id": "does_not_exist"})
    assert unknown_resp["ok"] is False


@pytest.mark.asyncio
async def test_ws_event_vault_approve_enforces_opaque_uri_and_zero_secrets() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)

    ok_resp = await runtime.handle_ws_event(
        "vault_approve",
        {
            "approval_id": "vapp_1",
            "refUri": "vault://passwords/github-personal",
            "targetDomain": "github.com",
            "approved": True,
            "secret": "raw-secret-must-never-echo",
        },
    )
    assert ok_resp["ok"] is True
    assert ok_resp["payload"]["approved"] is True
    assert ok_resp["payload"]["raw_secret_exposed"] is False
    assert _walk_keys(ok_resp).isdisjoint(FORBIDDEN_SECRET_KEYS)

    bad_uri_resp = await runtime.handle_ws_event(
        "vault_approve",
        {"approval_id": "vapp_2", "refUri": "https://evil.example/secret", "approved": True},
    )
    assert bad_uri_resp["ok"] is False


@pytest.mark.asyncio
async def test_ws_event_memory_search_and_unknown_event() -> None:
    runtime = PersonalOSRuntime(demo_mode=True)

    search_resp = await runtime.handle_ws_event("memory_search", {"query": "Liquid Glass"})
    assert search_resp["ok"] is True
    assert len(search_resp["payload"]["results"]) >= 1
    assert any("Liquid Glass" in item["title"] for item in search_resp["payload"]["results"])

    layer_resp = await runtime.handle_ws_event("memory_search", {"query": "", "layer": "skill"})
    assert layer_resp["ok"] is True
    assert all(item["layer"] == "skill" for item in layer_resp["payload"]["results"])

    empty_resp = await runtime.handle_ws_event("memory_search", {"query": "zzzz-no-match-9999"})
    assert empty_resp["ok"] is True
    assert empty_resp["payload"]["results"] == []

    unknown_resp = await runtime.handle_ws_event("unsupported_event_xyz", {"foo": "bar"})
    assert unknown_resp["ok"] is False
    assert unknown_resp["type"] == "error"
    assert unknown_resp["payload"]["event_type"] == "unsupported_event_xyz"


def test_dynamic_subsystem_discovery_activates_live_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_agents_mod = SimpleNamespace(
        AgentRegistry=lambda: SimpleNamespace(
            list_profiles=lambda: [
                SimpleNamespace(
                    role="orchestrator",
                    display_name="Live Orchestrator",
                    responsibility="Live test",
                    lane="reasoning",
                    effective_model="live:gemini",
                    byom_override=None,
                    requires_verifier=True,
                )
            ]
        ),
        MultiAgentCoordinator=lambda registry, demo_mode=False: SimpleNamespace(registry=registry, demo_mode=demo_mode),
    )

    real_import = importlib.import_module

    def _fake_import(name: str, package: str | None = None) -> Any:
        if name == "airtap.agents":
            return fake_agents_mod
        if name in SUBSYSTEM_MODULES.values():
            raise ModuleNotFoundError(name)
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import)

    runtime = PersonalOSRuntime(demo_mode=False)
    availability = runtime.available_subsystems()
    assert availability["agents"] is True
    assert availability["core"] is False
    assert runtime.agent_coordinator is not None

    snapshot = runtime.build_snapshot()
    assert snapshot["demo_mode"] is False
    assert len(snapshot["agents"]) == 1
    assert snapshot["agents"][0]["displayName"] == "Live Orchestrator"
