"""Pure rules the executor uses to verify and aim real input (each caught in the action eval, 2026-12-17)."""

import re
from pathlib import Path

from airtap.models import AXNode, ExpectAssertion, MacroStep
from airtap.os.executor import (
    _CARET_KEYS,  # pyright: ignore[reportPrivateUsage] -- the test checks the private keymaps agree
    _MAC_KEYCODES,  # pyright: ignore[reportPrivateUsage] -- same
    AX_UNCHANGED,
    FRONT_CONFIRMED_PREFIX,
    expectation_to_verify,
    keep_committed_step,
    moves_caret_only,
    scroll_point,
    url_text_contains,
    with_confirmed_front_app,
)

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


def test_a_launch_the_daemon_confirmed_passes_under_the_localized_name() -> None:
    expect = ExpectAssertion(front_app="Calculator")

    confirmed = with_confirmed_front_app(expect, f"{FRONT_CONFIRMED_PREFIX}Hesap Makinesi")
    unconfirmed = with_confirmed_front_app(expect, "Launched/Focused Calculator")

    assert confirmed is not None and confirmed.front_app == "Hesap Makinesi"
    assert unconfirmed == expect


def test_every_caret_key_has_a_keycode_in_the_executor_and_the_daemon() -> None:
    """cmd+End failed in all 3 runs of textedit-type: neither keymap knew "end" (action eval, 2026-12-17)."""
    swift = (Path(__file__).parents[1] / "native" / "airtap-mac.swift").read_text(encoding="utf-8")
    special = swift.split("specialKeys: [String: CGKeyCode] = [", 1)[1].split("]", 1)[0]
    daemon_keys = set(re.findall(r'"([a-z_0-9]+)":', special))

    assert set(_MAC_KEYCODES) >= _CARET_KEYS
    assert daemon_keys >= _CARET_KEYS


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


def test_url_expectations_ignore_encoding_case_and_turkish_letters() -> None:
    # A DuckDuckGo search for "İstanbul hava durumu" failed 'Istanbul' and re-planned (action eval, 2026-12-17).
    assert url_text_contains("https://duckduckgo.com/?q=%C4%B0stanbul+hava+durumu", "Istanbul")
    assert url_text_contains("https://duckduckgo.com/?q=%C4%B0stanbul+hava+durumu", "istanbul hava")
    assert url_text_contains("https://tr.wikipedia.org/wiki/Mimar_Sinan", "Mimar Sinan")
    assert url_text_contains("https://tr.wikipedia.org/wiki/S%C3%BCleymaniye_Camii", "Süleymaniye")
    assert not url_text_contains("https://www.apple.com/tr/", "apple.com/tr/mac")


def test_an_approved_commit_without_visible_change_is_not_repeated() -> None:
    # The re-plan pressed "Gönder" a second time after the page showed no change (action eval, 2026-12-17).
    assert keep_committed_step(2, AX_UNCHANGED)
    assert not keep_committed_step(0, AX_UNCHANGED)
    assert not keep_committed_step(2, "Expected URL containing 'mac'")
