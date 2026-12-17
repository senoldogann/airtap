"""SkillLearner: extract parameterized candidate skills from verified traces and promote them."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from airtap.memory.store import MemoryEntry, SkillDefinition, SQLiteMemoryStore

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_MONTH_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)(?:\s+\d{4})?\b",
    re.IGNORECASE,
)
_FILENAME_RE = re.compile(
    r"(?:[\w./-]*[\w-])\.(?:pdf|csv|xlsx|xls|docx|doc|pptx|txt|md|json|yaml|yml|png|jpg|jpeg|zip|tar\.gz)\b",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("url", _URL_RE),
    ("email", _EMAIL_RE),
    ("date", _ISO_DATE_RE),
    ("filename", _FILENAME_RE),
    ("month", _MONTH_RE),
)


def _now_ms() -> int:
    return int(time.time() * 1000)


class ExecutionTrace(BaseModel):
    """Completed multi-step execution trace eligible for skill extraction."""

    goal: str
    app_context: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float = Field(default=0.0, ge=0.0)
    source_task_id: str | None = None
    verified: bool = True


class _Parameterizer:
    """Consistently replaces dynamic literals with named ``{{placeholder}}`` tokens."""

    def __init__(self) -> None:
        self._literal_to_param: dict[str, str] = {}
        self._kind_counts: dict[str, int] = {}
        self.parameters: list[str] = []

    def _register(self, kind: str, literal: str) -> str:
        existing = self._literal_to_param.get(literal)
        if existing is not None:
            return existing
        count = self._kind_counts.get(kind, 0) + 1
        self._kind_counts[kind] = count
        param_name = kind if count == 1 else f"{kind}_{count}"
        self._literal_to_param[literal] = param_name
        self.parameters.append(param_name)
        return param_name

    def parameterize_str(self, text: str) -> str:
        result = text
        for kind, pattern in _PATTERNS:

            def _replace(match: re.Match[str], *, _kind: str = kind) -> str:
                matched = match.group(0)
                param_name = self._register(_kind, matched)
                return "{{" + param_name + "}}"

            result = pattern.sub(_replace, result)
        return result

    def parameterize_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.parameterize_str(value)
        if isinstance(value, list):
            return [self.parameterize_value(item) for item in value]
        if isinstance(value, dict):
            return {str(k): self.parameterize_value(v) for k, v in value.items()}
        return value


class SkillLearner:
    """Extracts parameterized candidate skills from verified traces and promotes approved skills."""

    def __init__(self, store: SQLiteMemoryStore | None = None) -> None:
        self.store = store

    def extract_candidate(
        self,
        *,
        goal: str,
        app_context: str,
        steps: Sequence[Mapping[str, Any]],
        latency_ms: float,
        name: str | None = None,
        trigger_phrases: Sequence[str] | None = None,
    ) -> SkillDefinition:
        """Build an unverified candidate ``SkillDefinition`` from a completed execution trace."""
        if not goal.strip():
            raise ValueError("goal must be non-empty")
        if not steps:
            raise ValueError("steps must contain at least one execution step")

        parameterizer = _Parameterizer()
        param_goal = parameterizer.parameterize_str(goal.strip())
        param_steps = [parameterizer.parameterize_value(dict(step)) for step in steps]

        skill_name = name.strip() if name and name.strip() else param_goal[:80]
        triggers = [param_goal]
        if trigger_phrases:
            for phrase in trigger_phrases:
                normalized = parameterizer.parameterize_str(phrase.strip())
                if normalized and normalized not in triggers:
                    triggers.append(normalized)

        description = f"Learned workflow for '{param_goal}'"
        if app_context.strip():
            description = f"{description} in {app_context.strip()}"

        return SkillDefinition(
            name=skill_name,
            description=description,
            trigger_phrases=triggers,
            app_context=app_context.strip(),
            steps_json=json.dumps(param_steps, sort_keys=True),
            parameters=list(parameterizer.parameters),
            verified=False,
            run_count=0,
            avg_latency_ms=float(latency_ms),
            updated_ms=_now_ms(),
        )

    def extract_from_trace(self, trace: ExecutionTrace, *, name: str | None = None) -> SkillDefinition:
        """Extract a candidate skill from a structured ``ExecutionTrace``."""
        if not trace.verified:
            raise ValueError("Cannot extract a skill from an unverified execution trace")
        return self.extract_candidate(
            goal=trace.goal,
            app_context=trace.app_context,
            steps=trace.steps,
            latency_ms=trace.latency_ms,
            name=name,
        )

    def promote_skill(
        self,
        candidate: SkillDefinition,
        *,
        store: SQLiteMemoryStore | None = None,
        user_approved: bool = False,
        verifier_confirmed: bool = False,
        source_task_id: str | None = None,
    ) -> SkillDefinition:
        """Promote a candidate skill into the verified skill library after approval/confirmation."""
        if not (user_approved or verifier_confirmed):
            raise PermissionError(
                "Skill promotion requires user_approved=True or verifier_confirmed=True"
            )

        target_store = self.store if store is None else store
        if target_store is None:
            raise ValueError("A SQLiteMemoryStore must be provided to promote a skill")

        now_ms = _now_ms()
        promoted = candidate.model_copy(update={"verified": True, "updated_ms": now_ms})
        saved = target_store.put_skill(promoted)

        target_store.put_entry(
            MemoryEntry(
                layer="skill",
                key=f"skill:{saved.skill_id}",
                title=saved.name,
                content=f"{saved.description}. Triggers: {', '.join(saved.trigger_phrases)}",
                tags=[tag for tag in [saved.app_context, *saved.parameters] if tag],
                confidence=1.0,
                user_approved=user_approved,
                source_task_id=source_task_id,
                created_ms=now_ms,
                updated_ms=now_ms,
            )
        )
        return saved

    @staticmethod
    def render_steps(skill: SkillDefinition, params: Mapping[str, str]) -> list[dict[str, Any]]:
        """Render a skill's parameterized ``steps_json`` with concrete runtime parameter values."""
        missing = [param for param in skill.parameters if param not in params]
        if missing:
            raise ValueError(f"Missing required skill parameters: {', '.join(missing)}")

        raw_steps: list[dict[str, Any]] = json.loads(skill.steps_json)

        def _render_value(value: Any) -> Any:
            if isinstance(value, str):
                return _PLACEHOLDER_RE.sub(
                    lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0),
                    value,
                )
            if isinstance(value, list):
                return [_render_value(item) for item in value]
            if isinstance(value, dict):
                return {str(k): _render_value(v) for k, v in value.items()}
            return value

        return [_render_value(step) for step in raw_steps]
