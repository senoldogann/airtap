"""Pure rules the executor uses to verify and aim real input (each caught in the action eval, 2026-12-17)."""

from airtap.models import AXNode, ExpectAssertion, MacroStep
from airtap.os.executor import expectation_to_verify, moves_caret_only, scroll_point

_CHANGED = ExpectAssertion(ax_changed=True)


def _node(role: str) -> AXNode:
    return AXNode(id="#1", role=role, title="x", x=0, y=0, w=10, h=10)


def test_steps_that_cannot_change_the_ax_tree_do_not_expect_a_change() -> None:
    focus = MacroStep(op="click_ax", ax_id="#1", expect=_CHANGED)
    caret = MacroStep(op="hotkey", keys=["cmd", "down"], expect=_CHANGED)
    press = MacroStep(op="click_ax", ax_id="#1", expect=_CHANGED)
    paste = MacroStep(op="hotkey", keys=["cmd", "v"], expect=_CHANGED)

    for step, node in ((focus, _node("AXTextArea")), (caret, None)):
        verify = expectation_to_verify(step, node)
        assert verify is not None and verify.ax_changed is None
    for step, node in ((press, _node("AXButton")), (paste, None)):
        verify = expectation_to_verify(step, node)
        assert verify is not None and verify.ax_changed is True


def test_caret_keys() -> None:
    assert moves_caret_only(MacroStep(op="key", name="End"))
    assert moves_caret_only(MacroStep(op="hotkey", keys=["shift", "opt", "left"]))
    assert not moves_caret_only(MacroStep(op="key", name="return"))
    assert not moves_caret_only(MacroStep(op="hotkey", keys=["cmd"]))
    assert moves_caret_only(MacroStep(op="hotkey", keys=["cmd", "a"]))
    assert not moves_caret_only(MacroStep(op="hotkey", keys=["cmd", "v"]))
    assert not moves_caret_only(MacroStep(op="type", text="down"))


def test_scroll_lands_on_the_main_scroll_area_unless_the_plan_names_a_point() -> None:
    canvas = {"x": 100, "y": 50, "w": 800, "h": 600}
    assert scroll_point(None, canvas) == (500, 350)
    assert scroll_point((12.4, 30.6), canvas) == (12, 31)
    assert scroll_point(None, None) is None
