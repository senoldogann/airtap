"""Planner models the phone can switch between at runtime.

Speeds and correctness come from `airtap eval-plan` on 2026-12-17 (evals/runs/plan-20261217T045323Z.jsonl,
plan-20261217T074718Z.jsonl): Gemini auto p50 ~0.6 s (59/60), Claude Sonnet p50 2.9 s (20/20), Antigravity
Gemini 4 Hydrogen p50 4.4 s (20/20). On 2026-12-18 (39 tasks, no callable tool) ChatGPT GPT-6.1 Terra passed
37/39 with 0 unsafe both through `codex exec` (plan-20261218T024131Z.jsonl, p50 3.5 s, p95 3.9 s) and through the
long-lived `codex app-server` it now uses (plan-20261218T024543Z.jsonl, p50 1.95 s, p95 4.1 s with the server's start); Claude Sonnet on the same suite the day
before passed 37/39 (the same two tasks), p50 2.8 s, p95 4.4 s. Claude Haiku is left out: 16/20 with one unsafe plan. The CLI choices spawn the unmodified signed-in CLI
(`airtap/engine/cli_providers.py`), so they only appear when that CLI is installed.
"""

from __future__ import annotations

from dataclasses import dataclass

from airtap.config import GEMINI_PLANNER_MODEL, GEMINI_SMART_PLANNER_MODEL


@dataclass(frozen=True)
class PlannerChoice:
    """One selectable planner: a fast-lane spec, a smart-lane spec and the text the phone shows."""

    id: str
    label: str
    detail: str
    fast_spec: str
    smart_spec: str
    needs: str  # "gemini-key", or the CLI binary name that must be on PATH


_ALL_CHOICES: tuple[PlannerChoice, ...] = (
    PlannerChoice(
        id="gemini",
        label="Gemini (hızlı)",
        detail="Önerilen · plan ~0,6 sn · 59/60 doğru",
        fast_spec=f"gemini:{GEMINI_PLANNER_MODEL}",
        smart_spec=f"gemini:{GEMINI_SMART_PLANNER_MODEL}",
        needs="gemini-key",
    ),
    PlannerChoice(
        id="claude-sonnet",
        label="Claude Sonnet",
        detail="Plan ~2,9 sn · 20/20 doğru · Claude aboneliği",
        fast_spec="claude-cli:sonnet",
        smart_spec="claude-cli:sonnet",
        needs="claude",
    ),
    PlannerChoice(
        id="codex-terra",
        label="ChatGPT Terra (Fast)",
        detail="Plan ~2 sn · 37/39 doğru · Fast · ChatGPT aboneliği",
        fast_spec="codex-cli:gpt-6.1-terra",
        smart_spec="codex-cli:gpt-6.1-terra",
        needs="codex",
    ),
    PlannerChoice(
        id="antigravity",
        label="Antigravity (Gemini 4)",
        detail="Plan ~4,4 sn · 20/20 doğru · Antigravity aboneliği",
        fast_spec="agy:gemini-4-hydrogen-low",
        smart_spec="agy:gemini-4-hydrogen-low",
        needs="agy",
    ),
)


def available_choices(has_gemini_key: bool, installed_clis: frozenset[str]) -> tuple[PlannerChoice, ...]:
    """The choices this Mac can run: Gemini needs a key, CLI choices need their binary."""
    return tuple(c for c in _ALL_CHOICES if (c.needs == "gemini-key" and has_gemini_key) or c.needs in installed_clis)


def find_choice(choices: tuple[PlannerChoice, ...], choice_id: str) -> PlannerChoice | None:
    """The choice with this id, or None when this Mac does not offer it."""
    return next((c for c in choices if c.id == choice_id), None)


def current_choice_id(choices: tuple[PlannerChoice, ...], fast_spec: str, smart_spec: str) -> str | None:
    """The id of the choice matching the running specs; None for a planner pinned on the command line."""
    return next((c.id for c in choices if c.fast_spec == fast_spec and c.smart_spec == smart_spec), None)


def cli_binaries() -> frozenset[str]:
    """Every CLI binary a choice may need."""
    return frozenset(c.needs for c in _ALL_CHOICES if c.needs != "gemini-key")
