"""Choose which UI elements a model sees: the ones the goal names first, then the rest in screen order.

A real page has far more visible controls than a prompt should carry (161 visible links on one
Wikipedia article, 2026-12-17). The snapshot keeps every visible element so the executor can resolve
any of them; each prompt shows ``limit`` of them, so the one the user asked for is never cut.
"""

from __future__ import annotations

import re

from airtap.engine.account_routes import visible_account_routes
from airtap.engine.dictation import fold
from airtap.models import AXNode, DesktopSnapshot

# Elements one prompt shows (planner, reflex, checkpoint): the budget the prompts were tuned with.
PROMPT_ELEMENTS = 40
# Turkish adds suffixes to names ("Tenzing Norgay bağlantısına", "Safari'yi"): match on a word stem.
_STEM_CHARS = 5
_MIN_WORD = 3
_WORD = re.compile(r"\w+", re.UNICODE)


def _stems(text: str) -> set[str]:
    return {w[:_STEM_CHARS] for w in _WORD.findall(fold(text).lower()) if len(w) >= _MIN_WORD}


def relevance(element: AXNode, goal_stems: set[str]) -> int:
    """How many of the goal's word stems the element's title or value shares."""
    return len(goal_stems & _stems(f"{element.title} {element.value or ''}"))


def elements_for_prompt(elements: list[AXNode], goal: str, limit: int) -> list[AXNode]:
    """At most ``limit`` elements: those sharing words with the goal (most shared first), then screen order."""
    if len(elements) <= limit:
        return elements
    goal_stems = _stems(goal)
    scored = [(relevance(el, goal_stems), idx, el) for idx, el in enumerate(elements)]
    named = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))
    picked = {idx for _, idx, _ in named[:limit]}
    # Ordinary task wording ("prepare my application") rarely names the sign-in form it encounters.
    # After owner-named controls, retain the available entry methods, not an arbitrary extra toolbar row.
    if len(picked) < limit:
        for idx in visible_account_routes(elements):
            picked.add(idx)
            if len(picked) == limit:
                break
    for _, idx, _ in scored:
        if len(picked) >= limit:
            break
        picked.add(idx)
    return [el for idx, el in enumerate(elements) if idx in picked]


def prompt_view(snapshot: DesktopSnapshot, goal: str, limit: int) -> DesktopSnapshot:
    """The snapshot as a model should see it for ``goal``."""
    return snapshot.model_copy(update={"elements": elements_for_prompt(snapshot.elements, goal, limit)})
