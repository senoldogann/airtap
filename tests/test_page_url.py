"""open_url "{page_url}…" and the settle wait after an open (YouTube runs from the phone, 2026-12-17)."""

from __future__ import annotations

import pytest

from airtap.engine.orchestrator import screen_settled
from airtap.models import MacroStep
from airtap.os.browser import fill_page_url
from airtap.os.safety import evaluate_step_risk


def test_page_url_template_sets_the_video_time_on_the_real_address() -> None:
    watch = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1"
    assert fill_page_url("{page_url}&t=1560s", watch) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1&t=1560s"
    # A video already at a time moves; the step's parameter wins, the page's other ones stay.
    assert (
        fill_page_url("{page_url}&t=1560s", "https://www.youtube.com/watch?t=300s&v=dQw4w9WgXcQ")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1560s"
    )
    # "&" on a page without a query still makes a query.
    assert fill_page_url("{page_url}&t=90s", "https://youtu.be/dQw4w9WgXcQ") == "https://youtu.be/dQw4w9WgXcQ?t=90s"
    assert fill_page_url("{page_url}#comments", "https://example.com/a") == "https://example.com/a#comments"
    with pytest.raises(ValueError):
        fill_page_url("https://x.test/?u={page_url}", "https://example.com")


def test_page_url_template_is_not_treated_as_a_bad_url_by_the_gate() -> None:
    step = MacroStep(op="open_url", url="{page_url}&t=1560s")
    risk, reason = evaluate_step_risk(step, front_app="Safari", bundle_id="com.apple.Safari")
    assert risk == 0, reason
    bad, _ = evaluate_step_risk(MacroStep(op="open_url", url="file:///etc/passwd"), front_app="Safari", bundle_id="com.apple.Safari")
    assert bad == 2


def test_screen_settles_only_after_it_changed_and_held_still() -> None:
    assert not screen_settled("old", "", "old")  # nothing loaded yet
    assert not screen_settled("old", "old", "old")  # still the page the plan started from
    assert not screen_settled("old", "loading", "results")  # still changing
    assert screen_settled("old", "results", "results")
    assert screen_settled("old", "", "")  # no AX hash at all: waiting cannot tell more
