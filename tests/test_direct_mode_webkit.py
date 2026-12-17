"""End to end in Safari's engine: what the phone's direct mode sends for taps, drags, swipes and keys.

Runs headless WebKit (iPhone emulation) against a dry-run demo server and records the control
socket frames the page sends; nothing reaches the real screen. It needs the WebKit build:
`.venv/bin/playwright install webkit`, then `AIRTAP_E2E=1 .venv/bin/pytest tests/test_direct_mode_webkit.py`.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_TOKEN = "e2e-direct-token"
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
def server_url() -> Iterator[str]:
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-c", _SERVER, str(port), _TOKEN])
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


def _summary(frames: list[dict[str, dict[str, object]]], start: int) -> list[str]:
    out: list[str] = []
    for m in frames[start:]:
        t, pl = m["type"], m["payload"]
        if t == "pointer_direct":
            out.append(f"{pl['phase']}:{pl['button']}:{pl['click_state']}")
        elif t == "scroll_direct":
            out.append("scroll+" if float(str(pl["dy_norm"])) > 0 else "scroll-")
        elif t == "text_direct":
            out.append(f"text:{pl['text']}")
        elif t == "keys_direct":
            out.append("keys:" + "+".join(str(k) for k in pl["keys"]))  # type: ignore[union-attr]  # payload is JSON
    return out


def test_direct_mode_sends_clicks_drags_scrolls_and_live_keys(server_url: str) -> None:
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: frames.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_direct_v1', '1')")
        page.goto(server_url)
        page.wait_for_selector("canvas:not(.hidden)", timeout=20000)
        box = page.locator("canvas").bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

        i = len(frames)
        page.touchscreen.tap(cx, cy)
        page.wait_for_timeout(120)
        page.touchscreen.tap(cx + 3, cy + 2)
        page.wait_for_timeout(200)
        assert _summary(frames, i) == ["press:left:1", "release:left:1", "press:left:2", "release:left:2"]

        page.wait_for_timeout(500)
        i = len(frames)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.wait_for_timeout(500)
        page.mouse.move(cx + 40, cy + 30, steps=5)
        page.mouse.up()
        page.wait_for_timeout(200)
        drag = _summary(frames, i)
        assert drag[0] == "press:left:1" and drag[-1] == "release:left:1" and "drag:left:1" in drag

        i = len(frames)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx, cy + 60, steps=6)
        page.mouse.up()
        page.wait_for_timeout(200)
        swipe = _summary(frames, i)
        assert swipe and set(swipe) == {"scroll+"}

        i = len(frames)
        page.get_by_label("Mac klavyesi").tap()
        page.keyboard.type("Hey ş")
        page.keyboard.press("Backspace")
        page.keyboard.press("Enter")
        page.get_by_role("button", name="⌘C").tap()
        page.wait_for_timeout(200)
        assert _summary(frames, i) == [
            "text:H",
            "text:e",
            "text:y",
            "text: ",
            "text:ş",
            "keys:delete",
            "keys:return",
            "keys:cmd+c",
        ]
        browser.close()


def test_trackpad_mode_moves_the_pointer_then_clicks_and_drags_where_it_is(server_url: str) -> None:
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: frames.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'trackpad')")
        page.goto(server_url)
        page.wait_for_selector("canvas:not(.hidden)", timeout=20000)
        page.wait_for_timeout(300)
        assert any(m["type"] == "pointer_where" for m in frames), "trackpad mode must ask where the Mac's pointer is"
        box = page.locator("canvas").bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

        # A slow finger move to the right moves the pointer right of the middle, no button held.
        i = len(frames)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + 60, cy, steps=20)
        page.mouse.up()
        page.wait_for_timeout(200)
        moves = [m["payload"] for m in frames[i:] if m["type"] == "pointer_direct"]
        assert moves and all(m["phase"] == "move" for m in moves)
        last_x = float(str(moves[-1]["x_norm"]))
        assert last_x > 0.5

        # A tap clicks where the pointer is, not where the finger is.
        i = len(frames)
        page.touchscreen.tap(box["x"] + 10, box["y"] + 10)
        page.wait_for_timeout(200)
        clicks = [m["payload"] for m in frames[i:] if m["type"] == "pointer_direct"]
        assert [c["phase"] for c in clicks] == ["press", "release"]
        assert float(str(clicks[0]["x_norm"])) == last_x

        # Hold, then move: press, drag, release.
        page.wait_for_timeout(500)
        i = len(frames)
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.wait_for_timeout(500)
        page.mouse.move(cx, cy + 40, steps=5)
        page.mouse.up()
        page.wait_for_timeout(200)
        phases = [m["payload"]["phase"] for m in frames[i:] if m["type"] == "pointer_direct"]
        assert phases[0] == "press" and phases[-1] == "release" and "drag" in phases
        browser.close()
