"""Keep text the user dictated exactly as written when a planner drops its diacritics.

The fast planner sometimes types "Ali Yilmaz" for a goal that says "Ali Yılmaz" (1 of 3 web-form runs
in the action eval, 2026-12-17; the prompt rule alone did not stop it). Folding maps every letter to
one letter, so a folded match gives the exact span of the original goal to type instead.
"""

from __future__ import annotations

import unicodedata

from airtap.models import MacroStep

_TURKISH_FOLD = str.maketrans("ıİşŞğĞüÜöÖçÇ", "iIsSgGuUoOcC")


def _fold_char(ch: str) -> str:
    turkish = ch.translate(_TURKISH_FOLD)
    if turkish != ch:
        return turkish
    base = unicodedata.normalize("NFD", ch)[0]
    return base if base.isascii() and base.isalpha() else ch


def fold(text: str) -> str:
    """``text`` with diacritics removed, one character for one character."""
    return "".join(_fold_char(ch) for ch in text)


def restore_dictated_text(text: str, goal: str) -> str:
    """The goal's own spelling of ``text`` when they differ only in diacritics, else ``text``."""
    if not text or text in goal:
        return text
    start = fold(goal).find(fold(text))
    if start < 0:
        return text
    return goal[start : start + len(text)]


def restore_dictation(steps: list[MacroStep], goal: str) -> list[MacroStep]:
    """``steps`` with every typed text spelled as the goal spells it."""
    return [
        step.model_copy(update={"text": restore_dictated_text(step.text, goal)}) if step.op == "type" and step.text else step
        for step in steps
    ]
