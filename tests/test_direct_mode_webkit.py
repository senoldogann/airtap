"""End to end in Safari's engine: what the phone's direct mode sends for taps, drags, swipes and keys,
and how its live view negotiates and decodes the H.264 stream (decision 0002).

Runs headless WebKit (iPhone emulation) against a dry-run demo server and records the control
socket frames the page sends; nothing reaches the real screen. It needs the WebKit build:
`.venv/bin/playwright install webkit`, then `AIRTAP_E2E=1 .venv/bin/pytest tests/test_direct_mode_webkit.py`.
"""

from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_TOKEN = "e2e-direct-token"
# The live view's canvas: every glass control draws on a canvas of its own. The agent cursor's canvas lies
# beside the stage, so the live view stays the stage's only canvas.
STREAM = ".stage canvas"
STREAM_READY = ".stage canvas:not(.hidden)"
AGENT_CURSOR = "canvas.agent-cursor"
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
        page.wait_for_selector(STREAM_READY, timeout=20000)
        box = page.locator(STREAM).bounding_box()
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
        page.wait_for_timeout(1500)  # a flicked swipe keeps scrolling for about a second

        i = len(frames)
        page.get_by_label("Mac klavyesi").tap()
        page.keyboard.type("Hey ş")
        page.keyboard.press("Backspace")
        page.keyboard.press("Enter")
        page.get_by_role("button", name="⌘C").tap()
        page.wait_for_timeout(200)
        # On a slow runner the flick above can still be scrolling; only the keys' order is asserted here.
        assert [kind for kind in _summary(frames, i) if kind != "scroll+"] == [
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
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(300)
        assert any(m["type"] == "pointer_where" for m in frames), "trackpad mode must ask where the Mac's pointer is"
        # The phone's pointer is drawn as glass on the shared cursor canvas, beside the stage.
        assert page.locator(AGENT_CURSOR).count() == 1
        assert page.locator(".stage canvas").count() == 1
        box = page.locator(STREAM).bounding_box()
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


_FIXTURE = Path(__file__).parent / "fixtures" / "h264_testsrc.bin"


def _fixture_messages() -> list[bytes]:
    """The fixture's packets as websocket messages: `[u8 kind][Annex B]` (length prefix dropped)."""
    data = _FIXTURE.read_bytes()
    out: list[bytes] = []
    i = 0
    while i < len(data):
        (n,) = struct.unpack(">I", data[i : i + 4])
        out.append(data[i + 4 : i + 4 + n])
        i += 4 + n
    return out


def test_phone_decodes_the_h264_stream_and_acks_every_frame(server_url: str) -> None:
    """A mocked `/ws/stream?codec=h264` plays 12 synthetic frames; the page must decode and ack all of them."""
    from playwright.sync_api import WebSocketRoute, sync_playwright

    messages = _fixture_messages()
    acks: list[str] = []

    def serve(ws: WebSocketRoute) -> None:
        ws.on_message(lambda m: acks.append(m) if isinstance(m, str) and m == "ack" else None)
        for msg in messages:
            ws.send(msg)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.route_web_socket(re.compile(r".*/ws/stream\?.*codec=h264.*"), serve)
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        deadline = time.monotonic() + 10.0
        while len(acks) < len(messages) and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(acks) == len(messages)
        # Sized by the display size, not the 16-px-padded coded size (260 rows, not 272).
        size = page.evaluate("(() => { const c = document.querySelector('.stage canvas'); return [c.width, c.height] })()")
        assert size == [400, 260]
        # testsrc2 is colourful: a decoded frame is not a black canvas.
        rgb = page.evaluate(
            "(() => { const c = document.querySelector('.stage canvas');"
            " return Array.from(c.getContext('2d').getImageData(100, 100, 1, 1).data.slice(0, 3)) })()"
        )
        assert sum(rgb) > 60
        browser.close()


def test_phone_marks_retained_picture_after_stream_disconnect(server_url: str) -> None:
    """A retained frame stays visible but is marked stale until the new stream draws a frame."""
    from playwright.sync_api import WebSocketRoute, sync_playwright

    messages = _fixture_messages()
    sockets: list[WebSocketRoute] = []

    def serve(ws: WebSocketRoute) -> None:
        sockets.append(ws)
        if len(sockets) == 1:
            for msg in messages:
                ws.send(msg)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.route_web_socket(re.compile(r".*/ws/stream\?.*codec=h264.*"), serve)
        page.goto(server_url)
        page.wait_for_selector('[data-stream-status="live"]', timeout=20000)
        page.wait_for_selector(STREAM_READY)
        sockets[0].close(code=1011)
        page.locator('.stage [role="status"]').wait_for()
        assert page.locator('.stage [role="status"]').inner_text() == "Yeniden bağlanılıyor · Son görüntü"
        assert page.locator(STREAM_READY).is_visible()
        deadline = time.monotonic() + 10.0
        while len(sockets) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(sockets) == 2
        # An open socket alone does not make the retained image live again.
        assert page.locator(".stage").get_attribute("data-stream-status") == "connecting"
        for msg in messages:
            sockets[1].send(msg)
        page.wait_for_selector('[data-stream-status="live"]')
        assert not page.locator('.stage [role="status"]').is_visible()
        browser.close()


def test_stream_status_jpeg_disconnect_and_recovery(server_url: str) -> None:
    """Exercise connection status without relying on the runner's H.264 decoder."""
    from io import BytesIO

    from PIL import Image
    from playwright.sync_api import WebSocketRoute, sync_playwright

    image = BytesIO()
    Image.new("RGB", (32, 24), "blue").save(image, format="JPEG")
    jpeg = image.getvalue()
    sockets: list[WebSocketRoute] = []
    acks: list[list[str]] = []

    def serve(ws: WebSocketRoute) -> None:
        if "codec=h264" in ws.url:
            ws.close(code=4415)
            return
        sockets.append(ws)
        received: list[str] = []
        acks.append(received)
        ws.on_message(lambda msg: received.append(msg) if isinstance(msg, str) and msg == "ack" else None)
        if len(sockets) == 1:
            ws.send(jpeg)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script("""
            const decode = window.createImageBitmap.bind(window);
            window.createImageBitmap = (...args) => {
              if (!window.__holdAirtapDecode) return decode(...args);
              window.__holdAirtapDecode = false;
              return new Promise(resolve => {
                window.__releaseAirtapDecode = () => resolve(decode(...args));
              });
            };
        """)
        page.route_web_socket(re.compile(r".*/ws/stream\?.*"), serve)
        page.goto(server_url)
        page.wait_for_selector('[data-stream-status="live"]', timeout=20000)
        page.wait_for_selector(STREAM_READY)
        # Suspend decoding a second frame from the old connection across its disconnect.
        page.evaluate("window.__holdAirtapDecode = true")
        sockets[0].send(jpeg)
        page.wait_for_function("typeof window.__releaseAirtapDecode === 'function'")
        sockets[0].close(code=1011)
        warning = page.locator('.stage [role="status"]')
        warning.wait_for()
        assert warning.inner_text() == "Yeniden bağlanılıyor · Son görüntü"
        assert page.locator(STREAM_READY).is_visible()

        deadline = time.monotonic() + 10.0
        while len(sockets) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(sockets) == 2
        assert page.locator(".stage").get_attribute("data-stream-status") == "connecting"
        sockets[1].send(jpeg)
        page.evaluate("window.__releaseAirtapDecode()")
        page.wait_for_selector('[data-stream-status="live"]')
        assert not warning.is_visible()
        deadline = time.monotonic() + 5.0
        while not acks[1] and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        # Only the new connection's own frame is acknowledged.
        assert acks[1] == ["ack"]
        browser.close()


def test_stream_status_jpeg_disconnect_and_recovery_4408_backoff(server_url: str) -> None:
    """After CLOSE_BEHIND (4408), only the first reconnect is immediate; subsequent failures back off from 600 ms."""
    from playwright.sync_api import sync_playwright

    init_script = """
        const events = [];
        window.__streamReconnectEvents = events;
        let attempt = 0;
        const NativeWebSocket = window.WebSocket;

        function FakeStreamSocket(url) {
          attempt += 1;
          const idx = attempt;
          const rec = { attempt: idx, url, createdAt: performance.now(), closedAt: null, opened: false };
          events.push(rec);

          this.url = url;
          this.binaryType = 'blob';
          this.readyState = NativeWebSocket.CONNECTING;
          this.onopen = null;
          this.onmessage = null;
          this.onclose = null;
          this.onerror = null;
          this.send = () => {};
          this.close = () => {
            this.readyState = NativeWebSocket.CLOSED;
          };

          if (idx === 1) {
            setTimeout(() => {
              if (this.readyState === NativeWebSocket.CLOSED) return;
              this.readyState = NativeWebSocket.OPEN;
              rec.opened = true;
              if (this.onopen) this.onopen(new Event('open'));
              setTimeout(() => {
                if (this.readyState === NativeWebSocket.CLOSED) return;
                this.readyState = NativeWebSocket.CLOSED;
                rec.closedAt = performance.now();
                if (this.onclose) this.onclose(new CloseEvent('close', { code: 4408 }));
              }, 20);
            }, 20);
          } else if (idx === 2 || idx === 3) {
            setTimeout(() => {
              if (this.readyState === NativeWebSocket.CLOSED) return;
              this.readyState = NativeWebSocket.CLOSED;
              rec.closedAt = performance.now();
              if (this.onclose) this.onclose(new CloseEvent('close', { code: 1006 }));
            }, 10);
          } else {
            setTimeout(() => {
              if (this.readyState === NativeWebSocket.CLOSED) return;
              this.readyState = NativeWebSocket.OPEN;
              rec.opened = true;
              if (this.onopen) this.onopen(new Event('open'));
            }, 10);
          }
        }

        function WrappedWebSocket(url, protocols) {
          const urlStr = String(url);
          if (!urlStr.includes('/ws/stream')) {
            return protocols === undefined ? new NativeWebSocket(url) : new NativeWebSocket(url, protocols);
          }
          return new FakeStreamSocket(urlStr);
        }
        WrappedWebSocket.CONNECTING = NativeWebSocket.CONNECTING;
        WrappedWebSocket.OPEN = NativeWebSocket.OPEN;
        WrappedWebSocket.CLOSING = NativeWebSocket.CLOSING;
        WrappedWebSocket.CLOSED = NativeWebSocket.CLOSED;
        WrappedWebSocket.prototype = NativeWebSocket.prototype;
        window.WebSocket = WrappedWebSocket;
    """

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(init_script)
        page.goto(server_url)
        page.wait_for_function("Array.isArray(window.__streamReconnectEvents) && window.__streamReconnectEvents.length >= 4", timeout=10000)
        events: list[dict[str, float | int | bool | str | None]] = page.evaluate("window.__streamReconnectEvents")
        assert len(events) >= 4
        assert events[0]["opened"] is True
        assert events[1]["opened"] is False
        assert events[2]["opened"] is False

        first_close = events[0]["closedAt"]
        second_open = events[1]["createdAt"]
        second_close = events[1]["closedAt"]
        third_open = events[2]["createdAt"]
        third_close = events[2]["closedAt"]
        fourth_open = events[3]["createdAt"]
        assert isinstance(first_close, int | float)
        assert isinstance(second_open, int | float)
        assert isinstance(second_close, int | float)
        assert isinstance(third_open, int | float)
        assert isinstance(third_close, int | float)
        assert isinstance(fourth_open, int | float)

        first_delay_ms = second_open - first_close
        second_delay_ms = third_open - second_close
        third_delay_ms = fourth_open - third_close

        assert first_delay_ms < 300, f"expected immediate reconnect after 4408, got {first_delay_ms:.1f} ms"
        assert second_delay_ms >= 500, f"expected >= 500 ms backoff floor after 4408->1006, got {second_delay_ms:.1f} ms"
        assert third_delay_ms >= 750, f"expected exponential backoff (~900 ms) after second 1006, got {third_delay_ms:.1f} ms"
        browser.close()


def test_demo_server_refuses_h264_and_the_phone_streams_jpeg(server_url: str) -> None:
    """The demo shows a rendered screen and refuses video (4415): the page reconnects without a codec."""
    from playwright.sync_api import WebSocket, sync_playwright

    stream_urls: list[str] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/stream" in ws.url:
            stream_urls.append(ws.url)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        assert "codec=h264" in stream_urls[0]
        assert all("codec=" not in u for u in stream_urls[1:]) and len(stream_urls) >= 2
        browser.close()


def test_home_screen_app_without_a_token_pairs_from_a_pasted_link(server_url: str) -> None:
    """A Home Screen app has storage of its own: with no token it asks for the link, then streams."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.goto(server_url.split("?", 1)[0])
        page.wait_for_selector(".pair-form", timeout=20000)
        page.fill(".pair-input", "not a link")
        page.click(".pair-submit")
        page.wait_for_selector(".pair-form >> text=Bu link bir bağlantı linki değil.")
        page.fill(".pair-input", server_url)
        page.click(".pair-submit")
        page.wait_for_selector(STREAM_READY, timeout=20000)
        assert page.locator(".pair-form").count() == 0
        assert "token=" not in page.url
        browser.close()


_EDGES_JS = """(edge) => {
    const s = document.querySelector('.stage')
    s.scrollLeft = edge
    s.scrollTop = edge
    const c = document.querySelector('.stage canvas').getBoundingClientRect()
    const v = s.getBoundingClientRect()
    return { left: c.left - v.left, top: c.top - v.top, right: c.right - v.right, bottom: c.bottom - v.bottom }
}"""


def test_zoomed_view_reaches_every_edge_and_keeps_the_tapped_point_when_the_keyboard_opens(server_url: str) -> None:
    """Zoomed in, scrolling reaches all four edges of the Mac's screen; tapping an input at its foot and
    then opening the keyboard (the view loses 200 px) keeps that point inside the view."""
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: frames.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        device = p.devices["iPhone 15 Pro"]
        page = browser.new_context(**device).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'direct')")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(500)
        page.get_by_label("Yakınlaştır").click()
        page.wait_for_timeout(300)

        start = page.evaluate(_EDGES_JS, 0)
        end = page.evaluate(_EDGES_JS, 1_000_000)
        assert start["left"] >= -1 and start["top"] >= -1, start  # left and top edges reachable
        assert end["right"] <= 1 and end["bottom"] <= 1, end  # right and bottom edges reachable

        box = page.locator(".stage").bounding_box()
        assert box is not None
        # 24 px up: clear of the horizontal scrollbar headless WebKit draws (iOS overlays its own).
        page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] - 24)
        page.wait_for_timeout(200)
        press = [m["payload"] for m in frames if m["type"] == "pointer_direct" and m["payload"]["phase"] == "press"][-1]

        # iOS shrinks only the visual viewport for its keyboard; a shorter portrait viewport is the
        # closest headless WebKit gets (taller than wide, so the page keeps its portrait layout).
        viewport = device["viewport"]
        page.set_viewport_size({"width": viewport["width"], "height": viewport["height"] - 200})
        page.wait_for_timeout(500)
        where = page.evaluate(
            """([x, y]) => {
                const c = document.querySelector('.stage canvas').getBoundingClientRect()
                const s = document.querySelector('.stage').getBoundingClientRect()
                return { px: c.left + x * c.width, py: c.top + y * c.height,
                         left: s.left, top: s.top, right: s.right, bottom: s.bottom }
            }""",
            [press["x_norm"], press["y_norm"]],
        )
        assert where["top"] <= where["py"] <= where["bottom"], where
        assert where["left"] <= where["px"] <= where["right"], where
        browser.close()


def test_rotating_the_phone_keeps_the_last_h264_picture(server_url: str) -> None:
    """Rotation remounts the canvas; a still screen sends no new frame, so the picture must carry over."""
    from playwright.sync_api import WebSocketRoute, sync_playwright

    messages = _fixture_messages()
    acks: list[str] = []

    def serve(ws: WebSocketRoute) -> None:
        ws.on_message(lambda m: acks.append(m) if isinstance(m, str) and m == "ack" else None)
        for msg in messages:
            ws.send(msg)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.route_web_socket(re.compile(r".*/ws/stream\?.*codec=h264.*"), serve)
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        deadline = time.monotonic() + 10.0
        while len(acks) < len(messages) and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        page.set_viewport_size({"width": 659, "height": 393})
        page.wait_for_timeout(400)
        state = page.evaluate(
            "(() => { const c = document.querySelector('.stage canvas');"
            " return [c.width, c.height, ...Array.from(c.getContext('2d').getImageData(100, 100, 1, 1).data.slice(0, 3))] })()"
        )
        assert state[:2] == [400, 260]
        assert sum(state[2:]) > 60
        browser.close()


_PINCH_JS = """async ([x0, y0, gap0, x1, y1, gap1]) => {
    // Two synthetic fingers on the live view: down `gap0` apart around (x0, y0), then moved in 8 steps
    // to `gap1` apart around (x1, y1), then lifted.
    const el = document.querySelector('.direct-surface')
    const fire = (type, id, x, y) => el.dispatchEvent(new PointerEvent(type, {
        pointerId: id, pointerType: 'touch', isPrimary: id === 11, clientX: x, clientY: y, bubbles: true, cancelable: true }))
    const frame = () => new Promise((r) => requestAnimationFrame(() => r()))
    fire('pointerdown', 11, x0 - gap0 / 2, y0)
    fire('pointerdown', 12, x0 + gap0 / 2, y0)
    for (let i = 1; i <= 8; i++) {
        const k = i / 8, x = x0 + (x1 - x0) * k, y = y0 + (y1 - y0) * k, gap = gap0 + (gap1 - gap0) * k
        fire('pointermove', 11, x - gap / 2, y)
        fire('pointermove', 12, x + gap / 2, y)
        await frame()
    }
    fire('pointerup', 11, x1 - gap1 / 2, y1)
    fire('pointerup', 12, x1 + gap1 / 2, y1)
    await frame()
}"""

_CANVAS_POINT_JS = """([clientX, clientY]) => {
    const c = document.querySelector('.stage canvas').getBoundingClientRect()
    return { u: (clientX - c.left) / c.width, v: (clientY - c.top) / c.height, width: c.width }
}"""


def test_pinch_zooms_about_the_fingers_up_to_ten_times_and_the_button_zooms_into_the_last_tap(server_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'direct')")
        # Synthetic pointers are not active pointers, so capturing them throws NotFoundError; real touches can.
        page.add_init_script("Element.prototype.setPointerCapture = function () {}")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(500)

        # The button zooms into the spot last tapped and puts it in the middle of the view.
        c = page.locator(STREAM).bounding_box()
        assert c is not None
        page.touchscreen.tap(c["x"] + c["width"] * 0.65, c["y"] + c["height"] * 0.5)
        page.wait_for_timeout(500)  # past the double-tap window
        page.get_by_label("Yakınlaştır").click()
        page.wait_for_timeout(300)
        s = page.locator(".stage").bounding_box()
        assert s is not None
        mid = page.evaluate(_CANVAS_POINT_JS, [s["x"] + s["width"] / 2, s["y"] + s["height"] / 2])
        assert abs(mid["u"] - 0.65) < 0.01, mid

        # A pinch keeps the screen point that was under the fingers under them, while they also move.
        x0, y0 = s["x"] + s["width"] * 0.4, s["y"] + s["height"] * 0.5
        before = page.evaluate(_CANVAS_POINT_JS, [x0, y0])
        x1, y1 = x0 + 30, y0 + 10
        page.evaluate(_PINCH_JS, [x0, y0, 80, x1, y1, 160])
        page.wait_for_timeout(200)
        after = page.evaluate(_CANVAS_POINT_JS, [x1, y1])
        assert after["width"] > before["width"] * 1.8, (before, after)
        assert abs(after["u"] - before["u"]) < 0.005 and abs(after["v"] - before["v"]) < 0.01, (before, after)

        # It goes up to 10x the phone's width, no further.
        for _ in range(4):
            page.evaluate(_PINCH_JS, [x0, y0, 40, x0, y0, 240])
        width = page.evaluate("document.querySelector('.stage canvas').getBoundingClientRect().width")
        vw = page.evaluate("window.innerWidth")
        assert abs(width - 10 * vw) < 2, (width, vw)
        browser.close()


def test_portrait_zoom_fills_the_height_unstretched_and_follows_the_trackpad_pointer(server_url: str) -> None:
    """In portrait the zoom button makes the Mac's screen as tall as the room between the bars, at its own
    aspect ratio, scrolling sideways only; a trackpad pointer moved toward the edge scrolls the view after it."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'trackpad')")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(500)
        page.get_by_label("Yakınlaştır").click()
        page.wait_for_timeout(400)
        fit = page.evaluate(
            """() => {
                const c = document.querySelector('.stage canvas')
                const s = document.querySelector('.stage')
                const r = c.getBoundingClientRect()
                return { cw: r.width, ch: r.height, fw: c.width, fh: c.height,
                         room: s.clientHeight, sw: s.scrollWidth, cw2: s.clientWidth, sh: s.scrollHeight }
            }"""
        )
        assert fit["room"] - 3 <= fit["ch"] <= fit["room"], fit  # as tall as the room, never taller
        assert abs(fit["cw"] / fit["ch"] - fit["fw"] / fit["fh"]) < 0.01, fit  # not stretched
        assert fit["sh"] <= fit["room"] + 1, fit  # no vertical scrolling
        assert fit["sw"] > fit["cw2"] * 2, fit  # it scrolls sideways

        # The pointer starts in the middle (the demo has no real pointer); moved right past the band, the view follows.
        before = page.evaluate("document.querySelector('.stage').scrollLeft")
        box = page.locator(".stage").bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + 150, cy, steps=30)
        page.mouse.up()
        page.wait_for_timeout(900)
        after = page.evaluate(
            """() => {
                const s = document.querySelector('.stage')
                return { left: s.scrollLeft, view: s.getBoundingClientRect().toJSON() }
            }"""
        )
        assert after["left"] > before + 20, (before, after)
        browser.close()


_SWIPE_JS = """async ([fingers, x0, y0, dx, dy, steps, stepMs]) => {
    // `fingers` synthetic touches 40 px apart, moved together by (dx, dy) in `steps` steps, then lifted.
    const el = document.querySelector('.direct-surface')
    const fire = (type, id, x, y) => el.dispatchEvent(new PointerEvent(type, {
        pointerId: id, pointerType: 'touch', isPrimary: id === 21, clientX: x, clientY: y, bubbles: true, cancelable: true }))
    const wait = (ms) => new Promise((r) => setTimeout(r, ms))
    for (let f = 0; f < fingers; f++) fire('pointerdown', 21 + f, x0 + f * 40, y0)
    for (let i = 1; i <= steps; i++) {
        await wait(stepMs)
        for (let f = 0; f < fingers; f++) fire('pointermove', 21 + f, x0 + f * 40 + dx * i / steps, y0 + dy * i / steps)
    }
    for (let f = 0; f < fingers; f++) fire('pointerup', 21 + f, x0 + f * 40 + dx, y0 + dy)
    return performance.now()
}"""


def test_sticky_modifiers_three_finger_swipes_and_flung_scrolls(server_url: str) -> None:
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []
    sent_at: list[float] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:

            def record(payload: str | bytes) -> None:
                if isinstance(payload, str):
                    frames.append(json.loads(payload))
                    sent_at.append(time.monotonic())

            ws.on("framesent", record)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'direct')")
        page.add_init_script("Element.prototype.setPointerCapture = function () {}")  # synthetic pointers
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(500)
        mods = page.locator(".key-mod")  # ⌃ ⌥ ⇧ ⌘

        # ⌘ once: the next typed letter is ⌘T, the one after is plain text.
        i = len(frames)
        mods.nth(3).tap()
        page.get_by_label("Mac klavyesi").tap()
        page.keyboard.type("ta")
        page.wait_for_timeout(200)
        assert _summary(frames, i) == ["keys:cmd+t", "text:a"]

        # ⌥ double-tapped locks: every key gets it until ⌥ is tapped again.
        i = len(frames)
        mods.nth(1).tap()
        mods.nth(1).tap()
        page.get_by_role("button", name="←").tap()
        page.get_by_role("button", name="←").tap()
        mods.nth(1).tap()
        page.get_by_role("button", name="←").tap()
        page.wait_for_timeout(200)
        assert _summary(frames, i) == ["keys:alt+left", "keys:alt+left", "keys:left"]

        box = page.locator(STREAM).bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] / 2 - 40, box["y"] + box["height"] / 2

        # Three fingers up = Mission Control, left = the next Space.
        i = len(frames)
        page.evaluate(_SWIPE_JS, [3, cx, cy, 0, -90, 6, 16])
        page.evaluate(_SWIPE_JS, [3, cx, cy, -90, 0, 6, 16])
        page.wait_for_timeout(200)
        assert _summary(frames, i) == ["keys:ctrl+up", "keys:ctrl+right"]

        # A flick keeps scrolling after the finger lifts; a slow drag stops with it.
        def scrolls_after_release(dy: int, step_ms: int) -> int:
            page.wait_for_timeout(300)
            start = len(frames)
            page.evaluate(_SWIPE_JS, [1, cx, cy, 0, dy, 6, step_ms])
            lifted = time.monotonic()
            page.wait_for_timeout(600)
            return len(
                [t for t, m in zip(sent_at[start:], frames[start:], strict=True) if m["type"] == "scroll_direct" and t > lifted + 0.05]
            )

        fast = scrolls_after_release(-150, 12)
        assert fast >= 5
        assert scrolls_after_release(-60, 60) == 0
        browser.close()


def test_mac_control_keeps_the_mic_and_can_write_to_the_assistant(server_url: str) -> None:
    """In direct mode the composer types on the Mac; its toggle sends the text to the assistant instead,
    and hold-to-talk is there in both."""
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: frames.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'direct')")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        assert page.get_by_label("Basılı tut ve konuş").is_visible()

        page.get_by_label(re.compile("ajana yazmak için dokun")).tap()
        assert page.get_by_label("Basılı tut ve konuş").is_visible()
        # The composer takes focus on the next tick: typing before that lost the first letter on CI ("afari'yi aç").
        page.wait_for_function("document.activeElement instanceof HTMLInputElement")
        i = len(frames)
        page.keyboard.type("Safari'yi aç")
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        commands = [m["payload"] for m in frames[i:] if m["type"] == "command"]
        assert [c["goal"] for c in commands] == ["Safari'yi aç"]
        assert not [m for m in frames[i:] if m["type"] in ("text_direct", "keys_direct")]

        page.get_by_label(re.compile("Mac’e yazmak için dokun")).tap()
        i = len(frames)
        page.get_by_label("Mac klavyesi").tap()
        page.keyboard.type("x")
        page.wait_for_timeout(200)
        assert _summary(frames, i) == ["text:x"]
        browser.close()


def _region_change(before: bytes, after: bytes) -> float:
    """Mean absolute difference per channel (0-255) between two screenshots of one region."""
    import io

    from PIL import Image, ImageChops

    a = Image.open(io.BytesIO(before)).convert("RGB")
    b = Image.open(io.BytesIO(after)).convert("RGB")
    histogram = ImageChops.difference(a, b).histogram()
    total = sum(i % 256 * n for i, n in enumerate(histogram))
    return total / (a.width * a.height * 3)


def test_agent_cursor_draws_over_the_live_view_and_leaves_after_the_run(server_url: str) -> None:
    """An `agent_cursor` click draws the glass cursor at its point; after the run ends its canvas goes away.

    No canvas exists before the first event or after the cursor fades: an idle phone runs no WebGL and no
    animation frame for it."""
    from playwright.sync_api import FloatRect, WebSocketRoute, sync_playwright

    routes: list[WebSocketRoute] = []

    def control(ws: WebSocketRoute) -> None:
        ws.connect_to_server()
        routes.append(ws)

    def push(message_type: str, payload: dict[str, object]) -> None:
        routes[-1].send(json.dumps({"type": message_type, "ts_ms": 0, "payload": payload}))

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.route_web_socket(re.compile(r".*/ws/control.*"), control)
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(300)
        assert page.locator(AGENT_CURSOR).count() == 0
        box = page.locator(STREAM).bounding_box()
        assert box is not None and routes
        # The click lands at a quarter across, 40 % down the Mac's screen.
        tip_x, tip_y = box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.4
        region = FloatRect(x=tip_x - 4, y=tip_y - 4, width=24, height=32)
        elsewhere = FloatRect(x=box["x"] + box["width"] * 0.75, y=box["y"] + box["height"] * 0.7, width=24, height=32)
        before, before_elsewhere = page.screenshot(clip=region), page.screenshot(clip=elsewhere)

        push("run_accepted", {})
        event = {"kind": "click", "x": 427.5, "y": 444.8, "path": [], "duration_ms": 0, "label": "", "seq": 1}
        push("agent_cursor", {**event, "screen_w": 1710, "screen_h": 1112})
        page.wait_for_selector(AGENT_CURSOR, timeout=2000)
        assert page.locator(".stage canvas").count() == 1, "the live view stays the stage's only canvas"
        assert page.locator(AGENT_CURSOR).get_attribute("data-glass-skip") == "", "glass must never picture it"
        page.wait_for_timeout(1000)
        assert _region_change(before, page.screenshot(clip=region)) > 25, "the arrow must be drawn at the click"
        assert _region_change(before_elsewhere, page.screenshot(clip=elsewhere)) < 2, "nothing drawn far from it"

        push("run_finished", {"status": "completed", "total_ms": 900})
        page.wait_for_selector(AGENT_CURSOR, state="detached", timeout=4000)
        browser.close()


def test_resting_glass_pointer_redraws_when_the_keyboard_resizes_the_page(server_url: str) -> None:
    """The resting trackpad pointer keeps its last frame; a resize (the keyboard opening) must draw it again at the
    new size, or the browser stretches the old frame (seen on the owner's iPhone, 2026-12-17)."""
    from playwright.sync_api import sync_playwright

    backing = (
        "(() => { const c = document.querySelector('canvas.agent-cursor'); return [c.width / c.clientWidth, c.height / c.clientHeight] })()"
    )
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'trackpad')")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_selector(AGENT_CURSOR, timeout=5000)
        page.wait_for_timeout(500)
        sx, sy = page.evaluate(backing)
        assert abs(sx - sy) < 0.02, "a fresh frame is drawn at the canvas's own size"
        page.set_viewport_size({"width": 393, "height": 420})
        page.wait_for_timeout(500)
        sx, sy = page.evaluate(backing)
        assert abs(sx - sy) < 0.02, f"after the resize the frame is stretched: {sx:.2f} x {sy:.2f}"
        browser.close()


_CANCELLED_TOUCH_JS = """([x, y]) => {
    // The system takes a touch (a swipe from the edge): down, then cancel, never up.
    const el = document.querySelector('.direct-surface')
    const fire = (type) => el.dispatchEvent(new PointerEvent(type, {
        pointerId: 21, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y, bubbles: true, cancelable: true }))
    fire('pointerdown')
    fire('pointercancel')
}"""


def test_assistant_mode_pinch_drops_the_first_finger_target_and_a_cancelled_touch_is_no_tap(server_url: str) -> None:
    """Audit #33: the first finger of a pinch previewed its point as the next command's target, and a touch
    the system cancelled counted as a tap."""
    from playwright.sync_api import WebSocket, sync_playwright

    frames: list[dict[str, dict[str, object]]] = []

    def on_ws(ws: WebSocket) -> None:
        if "/ws/control" in ws.url:
            ws.on("framesent", lambda payload: frames.append(json.loads(payload)) if isinstance(payload, str) else None)

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.on("websocket", on_ws)
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'ai')")
        page.add_init_script("Element.prototype.setPointerCapture = function () {}")
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(300)
        s = page.locator(".stage").bounding_box()
        assert s is not None
        x0, y0 = s["x"] + s["width"] * 0.5, s["y"] + s["height"] * 0.5

        i = len(frames)
        page.evaluate(_PINCH_JS, [x0, y0, 80, x0, y0, 160])
        page.wait_for_timeout(200)
        kinds = [str(f["type"]) for f in frames[i:]]
        assert "touch_preview" in kinds and kinds[-1] == "touch_clear", kinds

        # Now zoomed: a cancelled touch must not pick a target the way a tap does.
        page.wait_for_timeout(400)
        i = len(frames)
        page.evaluate(_CANCELLED_TOUCH_JS, [x0, y0])
        page.wait_for_timeout(200)
        assert [f["type"] for f in frames[i:] if f["type"] == "touch_preview"] == []
        browser.close()


def test_landscape_keyboard_keeps_the_key_strip_out_of_the_composer_glass_and_fits_the_shell(server_url: str) -> None:
    """Audit #33: in landscape the key strip (a glass of its own) was drawn inside the composer's glass, and
    the layout kept the full screen height while the soft keyboard shrank the shell."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script("localStorage.setItem('airtap_control_v1', 'direct')")
        page.set_viewport_size({"width": 852, "height": 393})
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.get_by_label("Klavye").click()
        page.wait_for_selector(".key-strip", timeout=2000)
        assert page.locator("[data-glass-host] [data-glass-host]").count() == 0, "glass inside glass"

        # What the keyboard does to the shell (useAirtap writes the visual viewport's height into --vvh).
        height = page.evaluate(
            """() => {
                const shell = document.querySelector('.mobile-shell')
                shell.style.setProperty('--vvh', '220px')
                return shell.firstElementChild.getBoundingClientRect().height
            }"""
        )
        assert abs(height - 220) < 1, height
        browser.close()


def test_agent_cursor_without_webgl_leaves_the_page_working(server_url: str) -> None:
    """Audit #33: the agent cursor threw when WebGL2 was unavailable, which unmounted the whole page."""
    from playwright.sync_api import WebSocketRoute, sync_playwright

    routes: list[WebSocketRoute] = []

    def control(ws: WebSocketRoute) -> None:
        ws.connect_to_server()
        routes.append(ws)

    def push(message_type: str, payload: dict[str, object]) -> None:
        routes[-1].send(json.dumps({"type": message_type, "ts_ms": 0, "payload": payload}))

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(
            """{
                const getContext = HTMLCanvasElement.prototype.getContext
                HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
                    if (kind === 'webgl2' && this.classList.contains('agent-cursor')) return null
                    return getContext.call(this, kind, ...rest)
                }
            }"""
        )
        page.route_web_socket(re.compile(r".*/ws/control.*"), control)
        page.goto(server_url)
        page.wait_for_selector(STREAM_READY, timeout=20000)
        page.wait_for_timeout(300)
        assert routes
        push("run_accepted", {})
        event = {"kind": "click", "x": 427.5, "y": 444.8, "path": [], "duration_ms": 0, "label": "", "seq": 1}
        push("agent_cursor", {**event, "screen_w": 1710, "screen_h": 1112})
        page.wait_for_timeout(800)
        assert page.locator(STREAM).count() == 1, "the page must survive a cursor that cannot draw"
        assert page.locator(AGENT_CURSOR).count() == 0
        browser.close()
