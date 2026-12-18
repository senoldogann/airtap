"""Drive the built phone UI in WebKit. Only the OS recognizer is synthetic; no microphone, key or Mac is used."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_profile_webkit import server as server  # reuse the isolated, real demo server

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_RECOGNIZER = """
window.recCalls = [];
window.SpeechRecognition = class {
    constructor() { window.rec = this; }
    start() { window.recCalls.push('start'); queueMicrotask(() => this.onstart?.()); }
    stop() { window.recCalls.push('stop'); queueMicrotask(() => this.onend?.()); }
    abort() { window.recCalls.push('abort'); queueMicrotask(() => this.onend?.()); }
    partial() {
        const result = [{ transcript: 'hello there' }];
        result.isFinal = false;
        this.onresult({ resultIndex: 0, results: [result] });
    }
}
"""


def test_partial_voice_keeps_its_pressed_button_until_release(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server[0])
        page.locator(".stage canvas:not(.hidden)").wait_for()
        mic = page.locator(".mic-button")
        mic.evaluate("(b) => window.originalMic = b")
        mic.hover()
        page.mouse.down()
        page.wait_for_function("window.recCalls.includes('start')")
        page.evaluate("window.rec.partial()")
        # No early send, no loss of the element with pointer capture.
        expect(mic).to_have_count(1, timeout=3000)
        assert mic.evaluate("(button) => button === window.originalMic")
        expect(page.get_by_role("button", name="Gönder", exact=True)).to_have_count(0)
        expect(mic.locator(".voice-meter[data-transcript]")).to_be_visible()
        page.emulate_media(reduced_motion="reduce")
        assert mic.locator(".voice-meter").evaluate("(e) => getComputedStyle(e).animationName") == "none"
        page.mouse.up()
        page.wait_for_function("window.recCalls.includes('stop')")
        assert page.evaluate("window.recCalls") == ["start", "stop"]
        expect(mic.locator(".voice-meter")).to_have_count(0)
        browser.close()


def test_keyboard_can_hold_release_and_cancel_voice(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server[0])
        page.locator(".stage canvas:not(.hidden)").wait_for()
        mic = page.locator(".mic-button")
        mic.focus()
        page.keyboard.down("Space")
        expect(page.locator(".voice-feedback")).to_contain_text("Dinleniyor", timeout=3000)
        page.keyboard.up("Space")
        page.wait_for_function("window.recCalls.includes('stop')")
        page.keyboard.down("Enter")
        expect(page.locator(".voice-feedback")).to_contain_text("Dinleniyor")
        page.keyboard.press("Escape")
        page.keyboard.up("Enter")
        page.wait_for_function("window.recCalls.includes('abort')")
        expect(page.locator(".voice-feedback")).to_be_empty()
        assert page.evaluate("window.recCalls") == ["start", "stop", "start", "abort"]
        browser.close()


def test_losing_pointer_capture_discards_instead_of_sending(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server[0])
        page.locator(".stage canvas:not(.hidden)").wait_for()
        mic = page.locator(".mic-button")
        mic.evaluate("(b) => b.addEventListener('pointerdown', e => window.pressedId = e.pointerId)")
        mic.hover()
        page.mouse.down()
        expect(page.locator(".voice-feedback")).to_contain_text("Dinleniyor")
        box = mic.bounding_box()
        assert box
        # The spec processes pending pointer capture on the next pointer event.
        mic.evaluate("(b) => b.addEventListener('gotpointercapture', () => window.captureAcquired = true)")
        page.mouse.move(box["x"] + 2, box["y"] + 2)
        page.wait_for_function("window.captureAcquired")
        mic.evaluate("(b) => b.releasePointerCapture(window.pressedId)")
        page.mouse.move(box["x"] - 10, box["y"] - 5)
        page.mouse.up()
        page.wait_for_function("window.recCalls.includes('abort')")
        assert page.evaluate("window.recCalls") == ["start", "abort"]
        browser.close()


def test_theme_sweep_changes_the_shell_not_the_live_screen(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        requests: list[str] = []
        page.on("request", lambda r: requests.append(r.url))
        page.goto(server[0])
        canvas = page.locator(".stage canvas:not(.hidden)")
        canvas.wait_for()
        canvas.evaluate("(c) => window.originalCanvas = c")
        sweep = page.locator(".theme-sweep")
        expect(sweep).to_have_count(0)
        # Observe both sweeps at birth, including on slower renderers. No timed screenshot assertions.
        page.evaluate("""() => {
            window.sweeps = [];
            new MutationObserver(records => records.forEach(r => [...r.addedNodes].forEach(n => {
                if (n.matches?.('.theme-sweep')) window.sweeps.push([n.dataset.to, getComputedStyle(n).pointerEvents]);
            }))).observe(document.body, { childList: true, subtree: true });
        }""")
        page.get_by_label("Açık tema").click()
        expect(page.locator(".mobile-root")).to_have_attribute("data-theme", "light")
        page.get_by_label("Koyu tema").click()
        expect(page.locator(".mobile-root")).to_have_attribute("data-theme", "dark")
        assert page.evaluate("window.sweeps") == [["light", "none"], ["dark", "none"]]
        expect(sweep).to_have_count(0)
        page.emulate_media(reduced_motion="reduce")
        page.get_by_label("Açık tema").click()
        expect(page.locator(".mobile-root")).to_have_attribute("data-theme", "light")
        assert page.evaluate("window.sweeps.length") == 2
        assert canvas.evaluate("(c) => c === window.originalCanvas")
        assert page.locator("html").evaluate("(e) => getComputedStyle(e).colorScheme") == "light"
        assert page.locator('meta[name="theme-color"]').get_attribute("content") == "#fafaf9"
        page.reload()
        expect(page.locator(".mobile-root")).to_have_attribute("data-theme", "light")
        expect(sweep).to_have_count(0)
        assert not any("/backdrop-waves.jpg" in url for url in requests)
        browser.close()
