"""The phone shows what the agent says and does, on the main screen, in Safari's engine against the demo server.

On 2026-12-18 the agent asked the owner which startups to apply to, but the phone showed the question
only inside the settings sheet's step list, cut short: the owner never saw it.
"""

from __future__ import annotations

import os

import pytest
from test_profile_webkit import server as server  # reuse the isolated, real demo server

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")


def test_the_agents_answer_and_steps_show_under_the_live_view(server: tuple[str, object]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        context = browser.new_context(**p.devices["iPhone 15 Pro"])
        context.add_init_script("localStorage.setItem('airtap_control_v1', 'ai')")
        page = context.new_page()
        page.goto(server[0])
        page.wait_for_selector(".stage canvas:not(.hidden)", timeout=20000)
        panel = page.get_by_role("region", name="Ajan")
        expect(panel).to_contain_text("mikrofonu basılı tutup söyle")

        page.get_by_label("Ajana yaz").fill("Safari'yi aç")
        page.get_by_role("button", name="Gönder", exact=True).click()

        # The demo planner answers "Safari açılıyor." and focuses Safari in one step.
        expect(panel.locator(".activity-reply")).to_have_text("Safari açılıyor.", timeout=10000)
        expect(panel.locator(".activity-step")).to_have_count(1)
        expect(panel.locator(".activity-step")).to_contain_text("Safari")
        expect(panel.get_by_role("status")).to_contain_text("Tamamlandı")
        browser.close()


def test_the_typing_target_button_looks_the_same_whichever_way_text_goes(server: tuple[str, object]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        context = browser.new_context(**p.devices["iPhone 15 Pro"])
        context.add_init_script("localStorage.setItem('airtap_control_v1', 'direct'); localStorage.setItem('airtap_type_target_v1', 'mac')")
        page = context.new_page()
        page.goto(server[0])
        page.wait_for_selector(".stage canvas:not(.hidden)", timeout=20000)
        look = "(b) => { const s = getComputedStyle(b); return [s.backgroundColor, s.color, s.opacity, b.getBoundingClientRect().width] }"
        to_agent = page.locator(".type-target")
        mac_look = to_agent.evaluate(look)
        to_agent.click()
        expect(page.locator(".type-target")).to_have_attribute("data-target", "agent")
        assert page.locator(".type-target").evaluate(look) == mac_look
        browser.close()
