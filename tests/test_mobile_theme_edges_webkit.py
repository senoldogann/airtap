"""The phone paints the colour Safari can extend, not Safari's native UI itself."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_profile_webkit import server as server

pytestmark = pytest.mark.skipif(os.environ.get("AIRTAP_E2E") != "1", reason="set AIRTAP_E2E=1 (needs Playwright WebKit)")


@pytest.mark.parametrize(("theme", "color"), [("dark", "rgb(32, 33, 36)"), ("light", "rgb(250, 250, 249)")])
def test_phone_paints_its_theme_before_the_script_loads(server: tuple[str, Path], theme: str, color: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.route("**/assets/*.js", lambda route: route.abort())
        page.goto(server[0])
        if theme == "light":
            page.evaluate("localStorage.setItem('airtap_mobile_theme_v2', 'light')")
            page.reload()
        expect(page.locator(".mobile-root")).to_have_count(0)
        for surface in ("html", "body", "#root"):
            expect(page.locator(surface)).to_have_css("background-color", color)
        expect(page.locator("html")).to_have_css("color-scheme", theme)
        browser.close()


def test_theme_reaches_both_portrait_edges_and_survives_reload(server: tuple[str, Path]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(**p.devices["iPhone 15 Pro"]).new_page()
        page.emulate_media(reduced_motion="reduce")
        page.goto(server[0])
        surfaces = page.locator("html, body, #root, .mobile-root, .mobile-shell > header, .mobile-shell > footer")

        def check_surfaces(theme: str, color: str, meta: str) -> None:
            expect(page.locator(".mobile-root")).to_have_attribute("data-theme", theme)
            expect(surfaces).to_have_count(6)
            for surface in surfaces.all():
                expect(surface).to_have_css("background-color", color)
            expect(page.locator('meta[name="theme-color"]')).to_have_attribute("content", meta)
            for edge in ("header", "footer"):
                expect(page.locator(f".mobile-shell > {edge}")).to_have_css("position", "sticky")
            bounds = page.locator(".mobile-shell").bounding_box()
            header = page.locator(".mobile-shell > header").bounding_box()
            footer = page.locator(".mobile-shell > footer").bounding_box()
            assert bounds and header and footer
            assert header["y"] == pytest.approx(bounds["y"], abs=1)
            assert footer["y"] + footer["height"] == pytest.approx(bounds["y"] + bounds["height"], abs=1)
            assert header["width"] == footer["width"] == bounds["width"]

        check_surfaces("dark", "rgb(32, 33, 36)", "#202124")
        page.get_by_label("Açık tema").click()
        check_surfaces("light", "rgb(250, 250, 249)", "#fafaf9")
        page.reload()
        check_surfaces("light", "rgb(250, 250, 249)", "#fafaf9")
        page.get_by_label("Koyu tema").click()
        check_surfaces("dark", "rgb(32, 33, 36)", "#202124")

        # Model the viewport change the on-screen keyboard reports; headless WebKit has no iOS keyboard.
        page.evaluate("""() => {
            const viewport = window.visualViewport;
            Object.defineProperty(viewport, 'height', { configurable: true, value: window.innerHeight - 300 });
            viewport.dispatchEvent(new Event('resize'));
        }""")
        expect(page.locator(".mobile-shell > header")).to_have_count(0)
        expect(page.locator(".mobile-shell > footer")).to_have_css("background-color", "rgb(32, 33, 36)")
        page.evaluate("""() => {
            Reflect.deleteProperty(window.visualViewport, 'height');
            window.visualViewport.dispatchEvent(new Event('resize'));
        }""")
        expect(page.locator(".mobile-shell > header")).to_have_count(1)

        size = page.viewport_size
        assert size
        page.set_viewport_size({"width": size["height"], "height": size["width"]})
        expect(page.locator(".mobile-root")).to_have_css("background-color", "rgb(32, 33, 36)")
        expect(page.locator(".mobile-shell > header, .mobile-shell > footer")).to_have_count(0)
        browser.close()
