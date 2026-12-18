"""The owner's profile: cleaning, refusing secrets, the stored file, and the phone's get/set round trip."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.engine.profile import PROFILE_MAX_CHARS, ProfileError, ProfileStore, clean_profile
from airtap.server.app import AirtapRuntime, create_app

# Shaped like a provider key so the redactor masks it; made up, never a real credential.
_FAKE_KEY = "sk-" + "a1B2" * 10


def test_clean_profile_normalises_line_endings_and_refuses_long_or_secret_text() -> None:
    assert clean_profile("  Ada Lovelace\r\nFounder, Example Labs\r\n\n") == "Ada Lovelace\nFounder, Example Labs"
    with pytest.raises(ProfileError, match="limit"):
        clean_profile("x" * (PROFILE_MAX_CHARS + 1))
    with pytest.raises(ProfileError, match="secret"):
        clean_profile(f"My key: {_FAKE_KEY}")


def test_store_keeps_the_profile_readable_by_the_owner_only(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "profile.md")
    assert store.load() == ""
    assert store.save("Ada\n") == "Ada"
    assert store.load() == "Ada"
    assert stat.S_IMODE((tmp_path / "profile.md").stat().st_mode) == 0o600


def _envelope(ws_text: str) -> tuple[str, dict[str, object]]:
    env = json.loads(ws_text)
    return str(env["type"]), env["payload"]


def test_phone_reads_and_writes_the_profile_and_the_planner_sees_it(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    with TestClient(create_app(runtime)) as client, client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:

        def reply(message: dict[str, object]) -> tuple[str, dict[str, object]]:
            ws.send_text(json.dumps(message))
            while True:
                kind, payload = _envelope(ws.receive_text())
                if kind in ("profile", "profile_error"):
                    return kind, payload

        assert reply({"type": "profile_get", "payload": {}}) == ("profile", {"text": "", "max_chars": PROFILE_MAX_CHARS})
        assert reply({"type": "profile_set", "payload": {"text": "Ada, founder of Example Labs "}})[1]["text"] == (
            "Ada, founder of Example Labs"
        )
        kind, payload = reply({"type": "profile_set", "payload": {"text": f"key {_FAKE_KEY}"}})
        assert kind == "profile_error" and "secret" in str(payload["message"])
    # The refused text was never stored; the accepted one reaches the planner and survives a restart.
    assert runtime.planner.user_profile == "Ada, founder of Example Labs"
    assert AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942").planner.user_profile == "Ada, founder of Example Labs"
