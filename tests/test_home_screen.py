"""The Home Screen web app opens connected: iOS gives it storage of its own, without Safari's token."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.server.app import AirtapRuntime, create_app

MOBILE_TEMPLATE = Path(__file__).resolve().parents[1] / "frontend" / "mobile.html"


def test_phone_page_links_the_manifest_with_its_token() -> None:
    """The served page fills `__AIRTAP_TOKEN__` with the token only when it is valid (`_serve_ui`)."""
    assert '<link rel="manifest" href="/manifest.webmanifest?token=__AIRTAP_TOKEN__" />' in MOBILE_TEMPLATE.read_text()


def test_manifest_start_url_carries_only_a_valid_token(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    cfg.pair_token = "home-screen-token"
    app = create_app(AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942"))
    with TestClient(app) as client:
        assert client.get("/manifest.webmanifest?token=home-screen-token").json()["start_url"] == "/m?token=home-screen-token"
        assert client.get("/manifest.webmanifest?token=forged").json()["start_url"] == "/m"
        assert client.get("/manifest.webmanifest").json()["start_url"] == "/m"


def test_served_page_never_echoes_the_request_token(tmp_path: Path) -> None:
    """Only the server's own token reaches the HTML; markup in a forged token is dropped (CodeQL py/reflective-xss)."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    cfg.pair_token = "home-screen-token"
    app = create_app(AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942"))
    forged = "<script>alert(1)</script>"
    with TestClient(app) as client:
        assert "home-screen-token" in client.get("/m?token=home-screen-token").text
        for path in ("/m", "/desktop"):
            page = client.get(path, params={"token": forged}).text
            assert forged not in page and "home-screen-token" not in page


def test_home_screen_strip_colour_matches_the_backdrop_bottom(tmp_path: Path) -> None:
    """iOS 26 draws the strip under a Home Screen app itself, in a colour taken from the page when the app
    starts (WebKit bug 301994): the first paint, theme-color and the manifest all carry the backdrop's bottom
    colour, never the old #0b0b0d that showed as a black strip."""
    bottom = "#aa9d91"
    page = MOBILE_TEMPLATE.read_text()
    assert f'<meta name="theme-color" content="{bottom}" />' in page
    assert f"html, body {{ background: {bottom}; }}" in page
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    app = create_app(AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942"))
    with TestClient(app) as client:
        manifest = client.get("/manifest.webmanifest").json()
    assert manifest["theme_color"] == bottom
    assert manifest["background_color"] == bottom
