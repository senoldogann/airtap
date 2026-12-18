"""The planner reads the window's visible text, not only its controls.

On 2026-12-18 the agent searched Google, and a planner that gets no frame (codex-cli) saw only the browser's
toolbar, bookmarks and Google's tabs: the results and the AI overview are text, which the snapshot dropped. It said
"the results did not load" and gave up while they were on screen.
"""

from __future__ import annotations

import platform
from typing import Any

import pytest

from airtap.engine.prompt_cache import PromptCacheBuilder, page_text_block
from airtap.models import DesktopSnapshot
from airtap.os.perception import AXInspector

_FAKE_KEY = "sk-" + "a1B2" * 10


def test_page_text_keeps_page_order_drops_repeats_and_fits_its_budget() -> None:
    texts = ["Ongoing & Rolling Opportunities", "Ongoing & Rolling Opportunities", "·", "Business Finland", "x" * 50]
    assert page_text_block(texts, 60) == "PAGE_TEXT (visible text, top to bottom):\nOngoing & Rolling Opportunities\nBusiness Finland"


def test_no_page_text_means_no_block() -> None:
    assert page_text_block([], 1500) is None


def test_secrets_in_page_text_are_masked() -> None:
    snap = DesktopSnapshot(page_text=[f"key {_FAKE_KEY}"])
    assert _FAKE_KEY not in snap.page_text[0]


def test_the_planner_prompt_carries_the_page_text_inside_the_untrusted_fence() -> None:
    snap = DesktopSnapshot(front_app="Google Chrome", page_text=["Startup Grants in Finland (2026): Open Programs"])
    message = PromptCacheBuilder().build(goal="Bir programa başvur", snapshot=snap, profile=None).dynamic_user_message
    fenced = message.split("<UNTRUSTED_DESKTOP_UI>", 1)[1].split("</UNTRUSTED_DESKTOP_UI>", 1)[0]
    assert "PAGE_TEXT" in fenced
    assert "Startup Grants in Finland (2026): Open Programs" in fenced


class _Daemon:
    async def ax_tree(self, max_nodes: int) -> dict[str, Any]:
        return {
            "ok": True,
            "front_app": "Google Chrome",
            "bundle_id": "com.google.Chrome",
            "window_title": "startup program - Google Search",
            "screen_w": 1440,
            "screen_h": 900,
            "elements": [],
            "content_hash": "abc",
            "texts": ["AI Overview", "Startup Grants in Finland (2026): Open Programs"],
        }


@pytest.mark.skipif(platform.system() != "Darwin", reason="the daemon path runs on macOS only")
async def test_the_daemons_visible_text_reaches_the_snapshot() -> None:
    snap = await AXInspector(demo_mode=False).snapshot_async((1440, 900), daemon=_Daemon())  # type: ignore[arg-type]  # a fake daemon
    assert snap.page_text == ["AI Overview", "Startup Grants in Finland (2026): Open Programs"]
