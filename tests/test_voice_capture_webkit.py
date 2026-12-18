"""Built phone + dry-run demo WebSocket. A fake recognizer supplies only synthetic text."""

from __future__ import annotations

import os

import pytest

from tests.test_direct_mode_webkit import server_url as server_url  # reuse the isolated, screen-free demo

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")

_RECOGNIZER = """
window.voiceCommands = [];
window.voiceStarts = 0;
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function(data) {
    if (typeof data === "string" && JSON.parse(data).type === "profile_get") window.lastControl = this;
    if (typeof data === "string" && JSON.parse(data).type === "command") {
        window.voiceCommands.push(JSON.parse(data).payload.goal);
        return; // never execute the fixture goal
    }
    return send.call(this, data);
};
window.SpeechRecognition = window.webkitSpeechRecognition = class {
    start() { window.rec = this; ++window.voiceStarts; this.onstart(); }
    stop() { this.onend?.(); }
    abort() { this.onend?.(); }
    final(text) { this.onresult({resultIndex:0, results:[{0:{transcript:text}, isFinal:true}]}); }
};
"""


def test_browser_final_waits_for_release_and_is_not_dispatched_twice(server_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        page = browser.new_context(**pw.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server_url)
        page.wait_for_selector(".stage canvas:not(.hidden)")
        mic = page.locator("button.mic-button")
        mic.hover()
        page.mouse.down()
        page.wait_for_function("window.voiceStarts === 1")
        page.evaluate("window.rec.final('Synthetic test phrase')")
        assert page.evaluate("window.voiceCommands") == [], "a final transcript is not permission to send before release"
        page.mouse.up()
        page.wait_for_function("window.voiceCommands.length === 1")
        page.evaluate("window.rec.final('Late duplicate')")
        assert page.evaluate("window.voiceCommands") == ["Synthetic test phrase"]
        browser.close()


def test_browser_permission_denial_is_actionable_without_retrying(server_url: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        page = browser.new_context(**pw.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server_url)
        page.wait_for_selector(".stage canvas:not(.hidden)")
        page.locator("button.mic-button").hover()
        page.mouse.down()
        page.wait_for_function("window.voiceStarts === 1")
        page.evaluate("window.rec.onerror({error:'not-allowed'}); window.rec.onend?.()")
        expect(page.get_by_text("Mikrofon izni verilmedi.", exact=False).first).to_be_visible(timeout=3000)
        page.mouse.up()
        assert page.evaluate("[window.voiceStarts, window.voiceCommands.length]") == [1, 0]
        browser.close()


# No microphone is opened: both permission completion and captured samples are owned by this fixture.
_PCM = """
window.voiceFrames = []; window.requests = []; window.stoppedTracks = [];
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function(data) {
    if (typeof data === "string") {
        const frame = JSON.parse(data);
        if (frame.type === "profile_get") window.ownerSocket = this;
        if (["voice_start", "audio_chunk", "audio_end"].includes(frame.type)) {
            window.voiceFrames.push(frame); return;
        }
    }
    return send.call(this, data);
};
Object.defineProperty(navigator, "mediaDevices", {value: {getUserMedia() {
    return new Promise(resolve => {
        const id = window.requests.length;
        const track = {stop:()=>window.stoppedTracks[id]=true, addEventListener() {}};
        window.requests.push(() => resolve({getTracks:()=>[track], getAudioTracks:()=>[track]}));
    });
}}});
window.AudioContext = class {
    state = "running"; sampleRate = 48000; currentTime = 0; destination = {};
    resume() { return Promise.resolve(); } close() { return Promise.resolve(); }
    audioWorklet = {addModule: () => Promise.resolve()};
    createMediaStreamSource() { return {connect() {}}; }
    createGain() {return {gain:{value:0}, connect() {}};}
    createBuffer() {return {};}
    createBufferSource() {return {connect() {}, start() {}};}
};
window.AudioWorkletNode = class {
    connect() {} disconnect() {}
    port = { onmessage: null, postMessage: value => {
        if (value !== 'flush') throw Error('unexpected port message');
        this.port.onmessage({data: {pcm:new Int16Array([3,5]).buffer, rms:0.1}});
        this.port.onmessage({data: {flushed:true}});
    }};
};
"""


def test_late_permission_cannot_steal_a_new_press_and_tail_precedes_end(server_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        page = browser.new_context(**pw.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_PCM)
        page.goto(server_url)
        page.wait_for_selector(".stage canvas:not(.hidden)")
        page.wait_for_function("window.ownerSocket?.readyState === WebSocket.OPEN")
        page.evaluate("""window.ownerSocket.dispatchEvent(new MessageEvent('message', {
            data:JSON.stringify({type:'hello', payload:{live_voice_available:true}})}))""")
        mic = page.locator("button.mic-button")
        mic.hover()
        page.mouse.down()
        page.wait_for_function("window.requests.length === 1")
        page.mouse.up()
        page.mouse.down()
        page.wait_for_function("window.requests.length === 2")
        page.evaluate("window.requests[0]()")
        page.wait_for_function("window.stoppedTracks[0] || window.voiceFrames.length")
        assert page.evaluate("window.voiceFrames") == [], "permission for a released hold opened a phantom utterance"
        assert page.evaluate("!!window.stoppedTracks[0]")
        page.evaluate("window.requests[1]()")
        page.wait_for_function("window.voiceFrames.length === 1")
        page.mouse.up()
        page.wait_for_function("window.voiceFrames.at(-1)?.type === 'audio_end'")
        assert page.evaluate("window.voiceFrames.map(f=>f.type)") == ["voice_start", "audio_chunk", "audio_end"]
        assert page.evaluate("window.voiceFrames[1].payload") == {"pcm_b64": "AwAFAA==", "sample_rate": 16000}
        assert page.evaluate("!!window.stoppedTracks[1]")
        browser.close()


def test_old_browser_result_cannot_send_on_the_reconnected_socket(server_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        page = browser.new_context(**pw.devices["iPhone 15 Pro"]).new_page()
        page.add_init_script(_RECOGNIZER)
        page.goto(server_url)
        page.wait_for_selector(".stage canvas:not(.hidden)")
        page.locator("button.mic-button").hover()
        page.mouse.down()
        page.wait_for_function("window.voiceStarts === 1")
        page.evaluate("window.original = window.lastControl; window.original.close()")
        page.wait_for_function("window.lastControl !== window.original && window.lastControl?.readyState === WebSocket.OPEN")
        page.evaluate("window.rec.final('stale result')")
        page.mouse.up()
        assert page.evaluate("window.voiceCommands") == [], "an old press crossed into a different connection"
        browser.close()
