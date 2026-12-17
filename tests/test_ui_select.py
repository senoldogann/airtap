"""Goal-ranked element selection for prompts (pure)."""

from airtap.engine.ui_select import elements_for_prompt
from airtap.models import AXNode


def _link(i: int, title: str) -> AXNode:
    return AXNode(id=f"#{i}", role="AXLink", title=title, x=0, y=i, w=10, h=10)


def test_the_element_the_goal_names_is_kept_and_order_is_preserved() -> None:
    page = [_link(i, f"Section {i}") for i in range(1, 100)] + [_link(100, "Tenzing Norgay")]
    picked = elements_for_prompt(page, "Bu sayfadaki Tenzing Norgay bağlantısına tıkla", 40)
    assert len(picked) == 40
    assert picked[-1].title == "Tenzing Norgay"
    assert [p.id for p in picked[:3]] == ["#1", "#2", "#3"]


def test_turkish_suffixes_and_diacritics_still_match() -> None:
    page = [_link(i, f"Item {i}") for i in range(1, 60)] + [_link(60, "Güvenlik Ayarları")]
    picked = elements_for_prompt(page, "guvenlik ayarlarını aç", 10)
    assert "#60" in {p.id for p in picked}


def test_small_snapshots_pass_through() -> None:
    page = [_link(1, "A"), _link(2, "B")]
    assert elements_for_prompt(page, "anything", 40) == page
