"""Pure planner routing: pick the fast or the smart model lane for one planning call.

Latency measured against the real Gemini API with the production system prompt
(~4.3k tokens, Dec 2026):

* fast lane  ``gemini-3.5-flash-lite`` @minimal: 0.7-0.9 s per plan
* smart lane ``gemini-4-hydrogen`` @low:         2.1 s p50, 3.2 s p95 per plan

Most goals ("open Spotify", "type hello", "click Send", "fill in name, e-mail and
send") are single-shot and go to the fast lane. The smart lane is reserved for calls
where a wrong plan costs more than 1.5 s: goals that need reasoning or depend on an
earlier step's result, recovery after drift or a detected loop, the third and later
turn of one goal, and schema repair.

A list of fields or steps is not reasoning: the planning eval (2026-12-17) routed
"create a note and type 'milk, bread, eggs'" and "move rapor_eski.pdf to the trash"
to the smart lane (commas in the quoted text, "rapor" in the file name) for +1.5 s,
while the fast lane passed both 3 of 3.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

ThinkingLevel = Literal["minimal", "low"]
RouteReason = Literal[
    "simple",
    "follow_up",
    "complex_goal",
    "drift_recovery",
    "deep_turn",
    "schema_repair",
]

# Multi-step / reasoning markers (Turkish + English). Stems match as word prefixes so
# Turkish suffixes still hit ("karşılaştırıp", "araştırır"); whole words must stand alone
# ("önceki sekme" is not a sequence, "önce X sonra Y" is).
_STEM_MARKERS: tuple[str, ...] = (
    "sonra",
    "ardından",
    "ardindan",
    "hepsin",
    "tümün",
    "karşılaştır",
    "karsilastir",
    "araştır",
    "arastir",
    "analiz",
    "özetle",
    "ozetle",
    "rapor",
    "planla",
    "düzelt",
    "duzelt",
    "hata ayıkla",
    "kod yaz",
    "compar",
    "research",
    "analy",
    "summari",
    "report",
    "spreadsheet",
    "debug",
    "refactor",
    "write code",
    "step by step",
)
_WORD_MARKERS: tuple[str, ...] = ("önce", "her bir", "then", "after that", "afterwards")
_COMPLEX_PATTERN = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(m) for m in _STEM_MARKERS) + r"|(?:" + "|".join(re.escape(m) for m in _WORD_MARKERS) + r")(?!\w))",
    re.IGNORECASE,
)
# Text the user dictates or names ('...', "...", file names) is data, not instructions to reason about.
# A quote opens and closes at a word edge, so Turkish suffix apostrophes ("Spotify'ı", "Safari'yi") are kept.
_QUOTED = re.compile(r"(?<!\w)'[^']+'(?!\w)|\"[^\"]*\"|‘[^’]*’|“[^”]*”")
_FILE_NAME = re.compile(r"\S+\.[A-Za-z0-9]{1,5}\b|\S*_\S*")
_LONG_GOAL_CHARS = 160
_DEEP_TURN_COUNT = 2


@dataclass(frozen=True)
class PlannerRoute:
    """The model spec and thinking level one planning call should use."""

    spec: str
    thinking_level: ThinkingLevel
    reason: RouteReason


@dataclass(frozen=True)
class RouteInput:
    """Everything the router looks at. Built by the planner per call."""

    goal: str
    fast_spec: str
    smart_spec: str
    has_drift_context: bool
    prior_turns: int
    is_schema_repair: bool


def instruction_text(goal: str) -> str:
    """The goal without the quoted text and file names it carries as data."""
    return _FILE_NAME.sub(" ", _QUOTED.sub(" ", goal)).strip()


def is_complex_goal(goal: str) -> bool:
    """True when the goal needs reasoning or depends on an earlier step's result."""
    text = instruction_text(goal)
    return len(text) >= _LONG_GOAL_CHARS or _COMPLEX_PATTERN.search(text) is not None


# Models that answer HTTP 400 to thinkingLevel=MINIMAL (measured: gemini-3.8-flash 2026-12-16,
# gemini-4-hydrogen 2026-12-17).
_NO_MINIMAL_THINKING: frozenset[str] = frozenset({"gemini-3.8-flash", "gemini-4-hydrogen"})


def supported_thinking(spec: str, wanted: ThinkingLevel) -> ThinkingLevel:
    """``wanted``, raised to LOW for a model that rejects MINIMAL. The lane decides how hard to think;
    the model decides the floor, so a pinned planner never gets a level it refuses."""
    model = spec.partition(":")[2]
    if wanted == "minimal" and model in _NO_MINIMAL_THINKING:
        return "low"
    return wanted


def _smart(inp: RouteInput, reason: RouteReason) -> PlannerRoute:
    # The smart models reject MINIMAL thinking and their default thinking costs 7-10 s; LOW is the
    # measured sweet spot. When no separate smart model is configured, the same spec
    # simply thinks a little harder.
    return PlannerRoute(spec=inp.smart_spec, thinking_level="low", reason=reason)


def choose_planner_route(inp: RouteInput) -> PlannerRoute:
    """Pick the lane for one planning call. Pure: same input, same route."""
    if inp.is_schema_repair:
        return _smart(inp, "schema_repair")
    if inp.has_drift_context:
        return _smart(inp, "drift_recovery")
    if inp.prior_turns >= _DEEP_TURN_COUNT:
        return _smart(inp, "deep_turn")
    # A planned next turn sees the earlier step's result on screen, so "then" in the goal no longer needs
    # reasoning: "search X, then click Y" spent 2.7-3.9 s on its second turn (action eval, 2026-12-17).
    if inp.prior_turns == 1:
        return PlannerRoute(spec=inp.fast_spec, thinking_level="low", reason="follow_up")
    if is_complex_goal(inp.goal):
        return _smart(inp, "complex_goal")
    return PlannerRoute(spec=inp.fast_spec, thinking_level=supported_thinking(inp.fast_spec, "minimal"), reason="simple")
