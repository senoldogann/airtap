"""Pure planner routing: pick the fast or the smart model lane for one planning call.

Latency measured against the real Gemini API with the production system prompt
(~4.3k tokens, Dec 2026):

* fast lane  ``gemini-3.5-flash-lite`` @minimal: 0.7-0.9 s per plan
* smart lane ``gemini-3.8-flash`` @low:          2.0-2.5 s per plan

Most goals ("open Spotify", "type hello", "click Send") are single-shot and go to
the fast lane. The smart lane is reserved for calls where a wrong plan costs more
than 1.5 s: long multi-step goals, recovery after drift or a detected loop, the
third and later turn of one goal, and schema repair.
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
_CLAUSE_SPLIT = re.compile(r"[,;.]|\bve\b|\band\b", re.IGNORECASE)
_LONG_GOAL_CHARS = 160
_MANY_CLAUSES = 4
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


def is_complex_goal(goal: str) -> bool:
    """True when the goal reads like several dependent steps or needs reasoning."""
    text = goal.strip()
    if len(text) >= _LONG_GOAL_CHARS:
        return True
    if _COMPLEX_PATTERN.search(text):
        return True
    clauses = [c for c in _CLAUSE_SPLIT.split(text) if c.strip()]
    return len(clauses) >= _MANY_CLAUSES


def _smart(inp: RouteInput, reason: RouteReason) -> PlannerRoute:
    # 3.8-flash rejects MINIMAL thinking and its default thinking costs 7-10 s; LOW is the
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
    if is_complex_goal(inp.goal):
        return _smart(inp, "complex_goal")
    if inp.prior_turns == 1:
        return PlannerRoute(spec=inp.fast_spec, thinking_level="low", reason="follow_up")
    return PlannerRoute(spec=inp.fast_spec, thinking_level="minimal", reason="simple")
