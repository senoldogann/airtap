from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AgentRole(StrEnum):
    """The 9 specialist agent roles in Airtap Personal OS."""

    ORCHESTRATOR = "orchestrator"
    REFLEX = "reflex"
    RESEARCH = "research"
    BROWSER = "browser"
    DEVELOPER = "developer"
    DOCUMENT = "document"
    PERSONAL_ASSISTANT = "personal_assistant"
    MEMORY = "memory"
    VERIFIER = "verifier"


class ModelLane(StrEnum):
    """Execution cost/latency lanes preserving BYOM and zero-model local execution."""

    ZERO_MODEL = "zero_model"
    FAST = "fast"
    REASONING = "reasoning"
    VISION = "vision"


class AgentProfile(BaseModel):
    """Configuration profile for a specialist agent role."""

    role: AgentRole
    display_name: str
    responsibility: str
    default_model_lane: ModelLane
    byom_override: str | None = None
    allowed_scopes: list[str] = Field(default_factory=list)
    max_parallel: int = Field(default=1, ge=1, le=16)
    requires_verifier: bool = False

    def effective_model(self) -> str:
        """Return the active BYOM override if configured, otherwise the default lane identifier."""
        if self.byom_override:
            return self.byom_override
        return f"lane:{self.default_model_lane.value}"


class RoutingDecision(BaseModel):
    """Result of routing a user goal to one or more specialist agents."""

    primary_role: AgentRole
    supporting_roles: list[AgentRole] = Field(default_factory=list)
    effective_model: str
    model_lane: ModelLane
    requires_verifier: bool
    reason: str


def _default_profiles() -> dict[AgentRole, AgentProfile]:
    profiles = [
        AgentProfile(
            role=AgentRole.ORCHESTRATOR,
            display_name="Orkestratör",
            responsibility="Decompose multi-step goals, coordinate specialist agents, and synthesize final results.",
            default_model_lane=ModelLane.REASONING,
            allowed_scopes=["plan", "delegate", "synthesize"],
            max_parallel=1,
            requires_verifier=False,
        ),
        AgentProfile(
            role=AgentRole.REFLEX,
            display_name="Refleks",
            responsibility="Execute deterministic local shortcuts, Accessibility actions, and verified skill replays with zero LLM cost.",
            default_model_lane=ModelLane.ZERO_MODEL,
            allowed_scopes=["local_shortcut", "skill_replay", "os_control"],
            max_parallel=4,
            requires_verifier=False,
        ),
        AgentProfile(
            role=AgentRole.RESEARCH,
            display_name="Araştırmacı",
            responsibility="Gather public information, compare sources, and produce concise grounded briefs.",
            default_model_lane=ModelLane.FAST,
            allowed_scopes=["web_search", "read_url", "summarize"],
            max_parallel=4,
            requires_verifier=False,
        ),
        AgentProfile(
            role=AgentRole.BROWSER,
            display_name="Tarayıcı",
            responsibility="Drive isolated Playwright browser workspaces using semantic locators and Human Handoff for CAPTCHA/2FA.",
            default_model_lane=ModelLane.VISION,
            allowed_scopes=["browser_dom", "browser_navigate", "human_handoff"],
            max_parallel=2,
            requires_verifier=True,
        ),
        AgentProfile(
            role=AgentRole.DEVELOPER,
            display_name="Geliştirici",
            responsibility="Inspect codebases, implement changes, run linters/tests, and prepare pull requests.",
            default_model_lane=ModelLane.REASONING,
            allowed_scopes=["code_read", "code_edit", "git", "tests", "shell"],
            max_parallel=2,
            requires_verifier=True,
        ),
        AgentProfile(
            role=AgentRole.DOCUMENT,
            display_name="Belge Uzmanı",
            responsibility="Parse, summarize, and generate documents, PDFs, invoices, and structured tables.",
            default_model_lane=ModelLane.FAST,
            allowed_scopes=["doc_read", "doc_write", "pdf", "spreadsheet"],
            max_parallel=3,
            requires_verifier=False,
        ),
        AgentProfile(
            role=AgentRole.PERSONAL_ASSISTANT,
            display_name="Kişisel Asistan",
            responsibility="Manage recurring schedules, email triage, calendar reminders, and daily briefings.",
            default_model_lane=ModelLane.FAST,
            allowed_scopes=["email", "calendar", "reminders", "schedule"],
            max_parallel=3,
            requires_verifier=True,
        ),
        AgentProfile(
            role=AgentRole.MEMORY,
            display_name="Hafıza",
            responsibility="Query structured personal memory layers, recall preferences, and surface verified local skills.",
            default_model_lane=ModelLane.FAST,
            allowed_scopes=["memory_read", "memory_write", "skill_lookup"],
            max_parallel=4,
            requires_verifier=False,
        ),
        AgentProfile(
            role=AgentRole.VERIFIER,
            display_name="Doğrulayıcı",
            responsibility="Audit high-impact outputs for policy compliance, secret leakage, and factual completeness.",
            default_model_lane=ModelLane.REASONING,
            allowed_scopes=["audit", "policy_check", "secret_scan", "output_verify"],
            max_parallel=2,
            requires_verifier=False,
        ),
    ]
    return {profile.role: profile for profile in profiles}


_ROLE_KEYWORDS: tuple[tuple[AgentRole, tuple[str, ...]], ...] = (
    (
        AgentRole.REFLEX,
        (
            "shortcut",
            "kısayol",
            "replay",
            "tekrarla",
            "volume",
            "ses",
            "brightness",
            "parlaklık",
            "open app",
            "uygulamayı aç",
            "mute",
            "sessize al",
            "screenshot",
            "ekran görüntüsü",
        ),
    ),
    (
        AgentRole.BROWSER,
        (
            "browser",
            "tarayıcı",
            "cloudflare",
            "captcha",
            "recaptcha",
            "2fa",
            "handoff",
            "playwright",
            "login",
            "giriş yap",
            "web form",
            "website",
            "siteye git",
        ),
    ),
    (
        AgentRole.DEVELOPER,
        (
            "code",
            "kod",
            "pytest",
            "refactor",
            "git",
            "commit",
            "pull request",
            "ci ",
            "build",
            "bug",
            "hata ayıkla",
            "typescript",
            "python",
            "swift",
        ),
    ),
    (
        AgentRole.DOCUMENT,
        (
            "pdf",
            "invoice",
            "fatura",
            "document",
            "belge",
            "spreadsheet",
            "excel",
            "docx",
            "report",
            "rapor",
            "table",
            "tablo",
        ),
    ),
    (
        AgentRole.PERSONAL_ASSISTANT,
        (
            "email",
            "e-posta",
            "mail",
            "calendar",
            "takvim",
            "schedule",
            "zamanla",
            "reminder",
            "hatırlat",
            "morning",
            "sabah",
            "briefing",
        ),
    ),
    (
        AgentRole.MEMORY,
        (
            "memory",
            "hafıza",
            "remember",
            "hatırla",
            "skill",
            "beceri",
            "preference",
            "tercih",
            "recall",
        ),
    ),
    (
        AgentRole.RESEARCH,
        (
            "research",
            "araştır",
            "compare",
            "karşılaştır",
            "summarize",
            "özetle",
            "benchmark",
            "news",
            "haber",
            "find info",
        ),
    ),
    (
        AgentRole.VERIFIER,
        (
            "verify",
            "doğrula",
            "audit",
            "denetle",
            "policy check",
            "secret scan",
            "güvenlik kontrolü",
        ),
    ),
)


class AgentRegistry:
    """Registry of Airtap's 9 specialist agents with BYOM overrides and intent routing."""

    def __init__(self, profiles: list[AgentProfile] | None = None) -> None:
        self._profiles: dict[AgentRole, AgentProfile] = _default_profiles()
        if profiles:
            for profile in profiles:
                self._profiles[profile.role] = profile

    def get(self, role: AgentRole | str) -> AgentProfile:
        resolved = AgentRole(role)
        return self._profiles[resolved]

    def list_profiles(self) -> list[AgentProfile]:
        return [self._profiles[role] for role in AgentRole]

    def set_byom_override(self, role: AgentRole | str, model_id: str | None) -> AgentProfile:
        """Set or clear a runtime Bring-Your-Own-Model override for a specific role."""
        resolved = AgentRole(role)
        cleaned = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
        updated = self._profiles[resolved].model_copy(update={"byom_override": cleaned})
        self._profiles[resolved] = updated
        return updated

    def route_goal(self, goal: str, context: dict[str, Any] | None = None) -> RoutingDecision:
        """Route a goal to the cheapest capable specialist agent, escalating to orchestrator only when needed."""
        ctx = context or {}
        normalized = goal.strip().lower()

        if ctx.get("skill_id") or ctx.get("local_replay"):
            profile = self.get(AgentRole.REFLEX)
            return RoutingDecision(
                primary_role=profile.role,
                supporting_roles=[],
                effective_model=profile.effective_model(),
                model_lane=profile.default_model_lane,
                requires_verifier=profile.requires_verifier,
                reason="Matched deterministic local skill/replay context; routed to zero-model Reflex agent.",
            )

        matched_roles: list[AgentRole] = []
        for role, keywords in _ROLE_KEYWORDS:
            if any(kw in normalized for kw in keywords):
                matched_roles.append(role)

        if bool(ctx.get("multi_step")) or len(matched_roles) >= 2:
            orchestrator = self.get(AgentRole.ORCHESTRATOR)
            supporting = matched_roles if matched_roles else [AgentRole.RESEARCH, AgentRole.PERSONAL_ASSISTANT]
            requires_verifier = any(self.get(r).requires_verifier for r in supporting) or bool(ctx.get("high_impact"))
            return RoutingDecision(
                primary_role=orchestrator.role,
                supporting_roles=supporting,
                effective_model=orchestrator.effective_model(),
                model_lane=orchestrator.default_model_lane,
                requires_verifier=requires_verifier,
                reason=f"Multi-domain goal matched {[r.value for r in supporting]}; routed via Orchestrator.",
            )

        if len(matched_roles) == 1:
            profile = self.get(matched_roles[0])
            requires_verifier = profile.requires_verifier or bool(ctx.get("high_impact"))
            return RoutingDecision(
                primary_role=profile.role,
                supporting_roles=[],
                effective_model=profile.effective_model(),
                model_lane=profile.default_model_lane,
                requires_verifier=requires_verifier,
                reason=f"Single-domain goal routed directly to {profile.role.value} ({profile.default_model_lane.value}).",
            )

        # Default simple/general requests to fast Personal Assistant rather than an expensive reasoning model.
        fallback = self.get(AgentRole.PERSONAL_ASSISTANT)
        return RoutingDecision(
            primary_role=fallback.role,
            supporting_roles=[],
            effective_model=fallback.effective_model(),
            model_lane=fallback.default_model_lane,
            requires_verifier=bool(ctx.get("high_impact")),
            reason="General single-step goal routed to fast Personal Assistant lane.",
        )
