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
