"""End to end in Safari's engine: the settings sheet lists every planner by provider and switches it.

Headless WebKit (iPhone emulation) against a dry-run demo server whose PATH holds only a stand-in
`claude` binary and which has no Gemini key: Claude Sonnet is runnable, Gemini, ChatGPT and Antigravity
are listed with the reason they are not. The demo planner never runs a CLI, so the stand-in is never called.
Needs `.venv/bin/playwright install webkit`, then `AIRTAP_E2E=1 .venv/bin/pytest tests/test_planner_picker_webkit.py`.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_TOKEN = "e2e-planner-token"
_SERVER = """
import sys
import uvicorn
from airtap.config import AirtapConfig
from airtap.server.app import AirtapRuntime, create_app

port, token = int(sys.argv[1]), sys.argv[2]
cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
cfg.pair_token = token
uvicorn.run(create_app(AirtapRuntime(cfg, public_base_url=f"http://127.0.0.1:{port}")), host="127.0.0.1", port=port, log_level="warning")
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@pytest.fixture
def server_url(tmp_path: Path) -> Iterator[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in = bin_dir / "claude"
    stand_in.write_text("#!/bin/sh\nexit 1\n")
    stand_in.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin", "GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-c", _SERVER, str(port), _TOKEN], env=env)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError(f"demo server did not listen on {port}")
    try:
        yield f"http://127.0.0.1:{port}/m?token={_TOKEN}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_settings_list_every_provider_and_switch_the_planner(server_url: str) -> None:
    from playwright.sync_api import WebSocket, expect, sync_playwright

    sent: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: sent.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.goto(server_url)
        page.get_by_label("Ayarlar").first.tap()
        picker = page.get_by_test_id("planner-picker")
        providers = picker.get_by_role("tab")
        expect(providers).to_have_text(["Claude", "Gemini", "ChatGPT", "Antigravity"])

        # The Mac lists runnable planners first, so the sheet opens on Claude; no planner is running from the list yet.
        sonnet = picker.get_by_role("radio", name="Claude Sonnet")
        expect(sonnet).to_be_enabled()
        expect(sonnet).to_have_attribute("aria-checked", "false")
        sonnet.tap()
        expect(sonnet).to_have_attribute("aria-checked", "true", timeout=5000)
        assert {"type": "set_planner", "payload": {"choice": "claude-sonnet"}} in [
            {"type": m["type"], "payload": m["payload"]} for m in sent
        ]
        expect(picker).to_contain_text("Hızlı plan")
        expect(picker.locator("dd").first).to_have_text("sonnet")

        providers.filter(has_text="ChatGPT").tap()
        terra = picker.get_by_role("radio", name="ChatGPT Terra (Fast)")
        expect(terra).to_be_disabled()
        expect(terra).to_contain_text("codex CLI bu Mac'te kurulu değil")
        expect(terra).to_contain_text("gpt-6.1-terra")

        providers.filter(has_text="Gemini").tap()
        expect(picker.get_by_role("radio")).to_contain_text(["Gemini API anahtarı yok"])
        browser.close()
