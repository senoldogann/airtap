"""The phone's settings sheet writes the owner's profile, in Safari's engine against a demo server.

Needs `.venv/bin/playwright install webkit`, then `AIRTAP_E2E=1 .venv/bin/pytest tests/test_profile_webkit.py`.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_TOKEN = "e2e-profile-token"
# The demo server keeps its data in the test's own directory, never in ~/.airtap.
_SERVER = """
import sys
from pathlib import Path
import uvicorn
from airtap.config import AirtapConfig
from airtap.server.app import AirtapRuntime, create_app

port, token, data_dir = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
cfg.pair_token = token
cfg.data_dir = data_dir
uvicorn.run(create_app(AirtapRuntime(cfg, public_base_url=f"http://127.0.0.1:{port}")), host="127.0.0.1", port=port, log_level="warning")
"""
# Shaped like a provider key so the redactor masks it; made up, never a real credential.
_FAKE_KEY = "sk-" + "a1B2" * 10


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-c", _SERVER, str(port), _TOKEN, str(tmp_path)])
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
        yield f"http://127.0.0.1:{port}/m?token={_TOKEN}", tmp_path / "profile.md"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_owner_writes_a_profile_that_is_stored_and_a_secret_is_refused(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    url, profile_file = server
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.goto(url)
        page.get_by_label("Ayarlar").first.tap()
        editor = page.get_by_test_id("profile-editor")
        box = editor.get_by_label("Hakkımda")
        status = editor.get_by_test_id("profile-status")
        expect(box).to_be_enabled(timeout=5000)
        expect(status).to_contain_text("Kaydedildi")

        box.fill("Ada Lovelace, founder of Example Labs  ")
        expect(status).to_contain_text("Kaydedilmedi")
        editor.get_by_role("button", name="Kaydet").tap()
        expect(status).to_contain_text("Kaydedildi", timeout=5000)
        expect(box).to_have_value("Ada Lovelace, founder of Example Labs")

        box.fill(f"key {_FAKE_KEY}")
        editor.get_by_role("button", name="Kaydet").tap()
        expect(status).to_contain_text("secret", timeout=5000)
        browser.close()
    assert profile_file.read_text(encoding="utf-8") == "Ada Lovelace, founder of Example Labs"


# The control socket opens 1.5 s late, as on a phone that reconnects: the settings sheet is open by then.
_LATE_CONTROL_SOCKET = """
(() => {
  const Real = window.WebSocket
  class Late extends EventTarget {
    constructor(url, protocols) {
      super()
      this.url = String(url)
      this.binaryType = 'blob'
      this.onopen = this.onmessage = this.onclose = this.onerror = null
      this._ws = null
      setTimeout(() => {
        const ws = new Real(url, protocols)
        ws.binaryType = this.binaryType
        this._ws = ws
        for (const name of ['open', 'message', 'close', 'error']) ws.addEventListener(name, (e) => this['on' + name]?.(e))
      }, 1500)
    }
    get readyState() { return this._ws ? this._ws.readyState : 0 }
    send(data) { this._ws.send(data) }
    close(code, reason) { this._ws?.close(code, reason) }
  }
  window.WebSocket = function (url, protocols) {
    return String(url).includes('/ws/control') ? new Late(url, protocols) : new Real(url, protocols)
  }
  Object.assign(window.WebSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 })
})()
"""


def test_the_profile_loads_when_the_sheet_opened_before_the_socket(server: tuple[str, Path]) -> None:
    """The phone said "Yükleniyor…" forever: the sheet asked for the profile once, before the socket was open."""
    from playwright.sync_api import expect, sync_playwright

    url, profile_file = server
    with sync_playwright() as p:
        browser = p.webkit.launch()
        context = browser.new_context(**p.devices["iPhone 15 Pro"])
        context.add_init_script(_LATE_CONTROL_SOCKET)
        page = context.new_page()
        page.goto(url)
        page.get_by_label("Ayarlar").first.tap()
        editor = page.get_by_test_id("profile-editor")
        box = editor.get_by_label("Hakkımda")
        expect(editor.get_by_test_id("profile-status")).to_contain_text("Yükleniyor")
        expect(box).to_be_enabled(timeout=5000)

        box.scroll_into_view_if_needed()
        box.tap()  # a real tap, as the owner does: the keyboard then types into the box
        page.keyboard.type("Grace Hopper")
        editor.get_by_role("button", name="Kaydet").tap()
        expect(editor.get_by_test_id("profile-status")).to_contain_text("Kaydedildi", timeout=5000)
        browser.close()
    assert profile_file.read_text(encoding="utf-8") == "Grace Hopper"
