"""Public account entry controls stay visible across the bounded planner snapshot."""

from airtap.engine.prompt_cache import PromptCacheBuilder
from airtap.engine.ui_select import elements_for_prompt
from airtap.models import AXNode, DesktopSnapshot


def _node(num: int, title: str, role: str = "AXButton", *, enabled: bool = True, source: str = "ax") -> AXNode:
    return AXNode(id=f"#{num}", title=title, role=role, x=10, y=10 + num, w=30, h=10, enabled=enabled, source=source)


def _screen() -> list[AXNode]:
    return [
        *[_node(i, f"Bookmark {i}", "AXLink") for i in range(40)],
        _node(40, "Email or username", "AXTextField"),
        _node(41, "Continue with Google"),
        _node(42, "Sign up with email"),
        _node(43, "Create an account"),
    ]


def test_registration_routes_are_visible_without_inventing_a_target_or_growing_the_prompt() -> None:
    nodes = _screen()
    visible = elements_for_prompt(nodes, "Prepare my application", 40)
    assert len(visible) == 40
    assert [n.id for n in visible[-3:]] == ["#41", "#42", "#43"]
    message = (
        PromptCacheBuilder()
        .build(goal="Prepare my application", snapshot=DesktopSnapshot(elements=nodes), profile=None)
        .dynamic_user_message
    )
    outside, inside = message.split("<UNTRUSTED_DESKTOP_UI>")
    assert '#41 AXButton "Continue with Google"' in inside.split("</UNTRUSTED_DESKTOP_UI>")[0]
    assert "Continue with Google" not in outside


def test_controls_do_not_displace_a_target_named_by_the_owner() -> None:
    visible = elements_for_prompt(_screen() + [_node(44, "Midsummer grants", "AXLink")], "Read Midsummer grants", 1)
    assert [n.id for n in visible] == ["#44"]


def test_no_account_form_no_special_ranking() -> None:
    nodes = _screen()
    assert [n.id for n in elements_for_prompt(nodes[:40] + nodes[41:], "Prepare my application", 3)] == ["#0", "#1", "#2"]


def test_only_enabled_exact_ax_controls_count_each_route_once() -> None:
    nodes = _screen()[:41] + [
        _node(41, "Continue with Google", enabled=False),
        _node(42, "Continue with Google", "AXStaticText"),
        _node(43, "Continue with Google and buy now"),
        _node(44, "Continue with Google", source="ocr"),
        _node(45, "Google ile devam et"),
        _node(46, "Continue with Google"),
        _node(47, "E-posta ile kaydol"),
    ]
    assert [n.id for n in elements_for_prompt(nodes, "Başvurumu hazırla", 3)] == ["#0", "#45", "#47"]
