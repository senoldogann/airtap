"""Planner models the phone can switch between at runtime.

Speeds and correctness come from `airtap eval-plan` on 2026-12-17 (evals/runs/plan-20261217T045323Z.jsonl,
plan-20261217T074718Z.jsonl): Gemini auto p50 ~0.6 s (59/60), Claude Sonnet p50 2.9 s (20/20), Antigravity
Gemini 4 Hydrogen p50 4.4 s (20/20). On 2026-12-18 (39 tasks, no callable tool) ChatGPT GPT-6.1 Terra passed
37/39 with 0 unsafe both through `codex exec` (plan-20261218T024131Z.jsonl, p50 3.5 s, p95 3.9 s) and through the
long-lived `codex app-server` it now uses (plan-20261218T024543Z.jsonl, p50 1.95 s, p95 4.1 s with the server's start); with a
spare thread opened ahead of each plan (`codex_server.SPARE_THREADS`) the p50 fell to 1.17 s and 1.10 s against 1.97 s and 2.09 s
without, run alternately the same hour (with: plan-20261218T032936Z, plan-20261218T033036Z; without: plan-20261218T032841Z,
plan-20261218T033159Z); Claude Sonnet on the same suite the day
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
    provider: str
    label: str
    detail: str
    fast_spec: str
    smart_spec: str
    needs: str  # "gemini-key", or the CLI binary name that must be on PATH
    # Why the choice is withheld on every Mac, or None. The planner must have no callable tool: a CLI whose
    # tools cannot be switched off in code (only asked off in the prompt) is listed but never selectable.
    blocked: str | None = None


@dataclass(frozen=True)
class UnavailableChoice:
    """A choice this Mac cannot run, with the reason the phone shows next to it."""

    choice: PlannerChoice
    reason: str


_ALL_CHOICES: tuple[PlannerChoice, ...] = (
    PlannerChoice(
        id="gemini",
        provider="Gemini",
        label="Gemini (hızlı)",
        detail="Önerilen · plan ~0,6 sn · 59/60 doğru",
        fast_spec=f"gemini:{GEMINI_PLANNER_MODEL}",
        smart_spec=f"gemini:{GEMINI_SMART_PLANNER_MODEL}",
        needs="gemini-key",
    ),
    PlannerChoice(
        id="claude-sonnet",
        provider="Claude",
        label="Claude Sonnet",
        detail="Plan ~2,9 sn · 20/20 doğru · Claude aboneliği",
        fast_spec="claude-cli:sonnet",
        smart_spec="claude-cli:sonnet",
        needs="claude",
    ),
    PlannerChoice(
        id="codex-terra",
        provider="ChatGPT",
        label="ChatGPT Terra (Fast)",
        detail="Plan ~1,1 sn · 37/39 doğru · Fast · ChatGPT aboneliği",
        fast_spec="codex-cli:gpt-6.1-terra",
        smart_spec="codex-cli:gpt-6.1-terra",
        needs="codex",
    ),
    PlannerChoice(
        id="antigravity",
        provider="Antigravity",
        label="Antigravity (Gemini 4)",
        detail="Plan ~4,4 sn · 20/20 doğru · Antigravity aboneliği",
        fast_spec="agy:gemini-4-hydrogen-low",
        smart_spec="agy:gemini-4-hydrogen-low",
        needs="agy",
        # `agy` has no flag that turns its tools off (2026-12-18, `agy --help`: --sandbox, --mode, no tool list).
        blocked="Araçları kapatılamıyor (güvenlik)",
    ),
)


def missing_reason(choice: PlannerChoice, has_gemini_key: bool, installed_clis: frozenset[str]) -> str | None:
    """Why this Mac cannot run the choice, or None when it can: a blocked choice never runs, Gemini needs a key,
    CLI choices need their binary."""
    if choice.blocked is not None:
        return choice.blocked
    if choice.needs == "gemini-key":
        return None if has_gemini_key else "Gemini API anahtarı yok"
    return None if choice.needs in installed_clis else f"{choice.needs} CLI bu Mac'te kurulu değil"


def available_choices(has_gemini_key: bool, installed_clis: frozenset[str]) -> tuple[PlannerChoice, ...]:
    """The choices this Mac can run."""
    return tuple(c for c in _ALL_CHOICES if missing_reason(c, has_gemini_key, installed_clis) is None)


def unavailable_choices(has_gemini_key: bool, installed_clis: frozenset[str]) -> tuple[UnavailableChoice, ...]:
    """The choices this Mac cannot run, each with its reason, so the phone lists every planner."""
    found = ((c, missing_reason(c, has_gemini_key, installed_clis)) for c in _ALL_CHOICES)
    return tuple(UnavailableChoice(choice=c, reason=reason) for c, reason in found if reason is not None)


def spec_model(spec: str) -> str:
    """The model part of a planner spec ("codex-cli:gpt-6.1-terra" -> "gpt-6.1-terra")."""
    return spec.split(":", 1)[1] if ":" in spec else spec


def find_choice(choices: tuple[PlannerChoice, ...], choice_id: str) -> PlannerChoice | None:
    """The choice with this id, or None when this Mac does not offer it."""
    return next((c for c in choices if c.id == choice_id), None)


def current_choice_id(choices: tuple[PlannerChoice, ...], fast_spec: str, smart_spec: str) -> str | None:
    """The id of the choice matching the running specs; None for a planner pinned on the command line."""
    return next((c.id for c in choices if c.fast_spec == fast_spec and c.smart_spec == smart_spec), None)


def cli_binaries() -> frozenset[str]:
    """Every CLI binary a choice may need."""
    return frozenset(c.needs for c in _ALL_CHOICES if c.needs != "gemini-key")
