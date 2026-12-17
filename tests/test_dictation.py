"""Dictated text keeps the goal's spelling (pure)."""

from airtap.engine.dictation import fold, restore_dictated_text


def test_dropped_diacritics_are_restored_from_the_goal() -> None:
    goal = "Formu doldur: ad Ali Yılmaz, e-posta ali@example.com"
    assert restore_dictated_text("Ali Yilmaz", goal) == "Ali Yılmaz"
    assert restore_dictated_text("Harika is", "Yorum kutusuna 'Harika iş' yaz") == "Harika iş"
    assert restore_dictated_text("Café", "write cafe") == "Café"
    assert restore_dictated_text("ali@example.com", goal) == "ali@example.com"


def test_text_not_in_the_goal_is_left_alone() -> None:
    assert restore_dictated_text("Merhaba", "Bir selam yaz") == "Merhaba"
    assert fold("ığüşöç İ é") == "igusoc I e"
