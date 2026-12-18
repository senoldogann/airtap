"""A question from the agent waits for the owner on the phone, and the answer continues the task (Safari's engine,
demo server).

On 2026-12-18 the agent asked the owner which startups to apply to and the run ended as "Tamamlandı": nothing said
the task was waiting, and the owner's next message started a new task without the old one.
"""

from __future__ import annotations

import os

import pytest
from test_profile_webkit import server as server  # reuse the isolated, real demo server

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")


def test_a_question_waits_for_the_owner_and_the_answer_continues_the_task(server: tuple[str, object]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        context = browser.new_context(**p.devices["iPhone 15 Pro"])
        context.add_init_script("localStorage.setItem('airtap_control_v1', 'ai')")
        page = context.new_page()
        page.goto(server[0])
        page.wait_for_selector(".stage canvas:not(.hidden)", timeout=20000)
        panel = page.get_by_role("region", name="Ajan")
        composer = page.get_by_label("Ajana yaz")
        send = page.get_by_role("button", name="Gönder", exact=True)

        composer.fill("Benim için startup'lara başvur")
        send.click()

        # The demo planner asks for a fact the profile lacks.
        expect(panel.locator(".activity-reply")).to_have_text("Hangi e-posta adresiyle başvurayım?", timeout=10000)
        expect(panel.get_by_role("status")).to_contain_text("Yanıtını bekliyor")
        expect(panel.locator(".activity-dot.is-asking")).to_be_visible()
        expect(composer).to_have_attribute("placeholder", "Yanıtını yaz…")

        composer.fill("iş adresim")
        send.click()

        expect(panel.locator(".activity-reply")).to_have_text("Yanıtınla başvuruya devam ediyorum.", timeout=10000)
        expect(panel.get_by_role("status")).not_to_contain_text("Yanıtını bekliyor")
        expect(composer).to_have_attribute("placeholder", "Komut yaz")
        browser.close()
