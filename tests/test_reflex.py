"""Pure rules around the Decision 2 reflex (caught in the action eval, 2026-12-17)."""

from airtap.engine.decision import instant_target_criteria
from airtap.models import AXNode, DesktopSnapshot


def test_a_window_without_elements_asks_no_one_click_target_question() -> None:
    button = AXNode(id="#1", role="AXButton", title="OK", x=0, y=0, w=10, h=10)

    empty = instant_target_criteria(DesktopSnapshot(elements=[]))
    one = instant_target_criteria(DesktopSnapshot(elements=[button]))

    assert empty is None
    assert one is not None and set(one) == {"#1", "none"}
