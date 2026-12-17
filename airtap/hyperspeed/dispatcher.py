"""Tiered HyperSpeed dispatcher selecting the fastest safe execution path.

Always prefers deterministic local execution (native Swift router, verified
workflow cache, Accessibility API, Browser DOM) before escalating to LLM
Reflex or Complex Reasoning lanes.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from enum import StrEnum

from airtap.hyperspeed.local_router import (
    LocalCommandRouter,
    LocalRouteMatch,
    is_destructive_or_unsafe,
    is_multi_clause,
    normalize_text,
)
from airtap.hyperspeed.workflow_cache import VerifiedWorkflowCache, WorkflowMatch
from airtap.models import MacroPlan


class ExecutionTier(StrEnum):
    """Ordered execution tiers from fastest deterministic local to complex LLM reasoning."""

    NATIVE_SWIFT = "native_swift"
    LEARNED_WORKFLOW = "learned_workflow"
    ACCESSIBILITY_API = "accessibility_api"
    BROWSER_DOM = "browser_dom"
    LLM_REFLEX = "llm_reflex"
    COMPLEX_REASONING = "complex_reasoning"


@dataclass(frozen=True)
class TierTargetSpec:
    """Documented engineering latency target (NOT a measured production claim)."""

    tier: ExecutionTier
    target_min_ms: int
    target_max_ms: int
    description: str
    is_engineering_target: bool = True


# Documented engineering target ranges (not measured production benchmarks).
TIER_TARGET_SPECS: dict[ExecutionTier, TierTargetSpec] = {
    ExecutionTier.NATIVE_SWIFT: TierTargetSpec(
        tier=ExecutionTier.NATIVE_SWIFT,
        target_min_ms=1,
        target_max_ms=10,
        description="Engineering target (< 10 ms): deterministic local router to native Swift daemon.",
    ),
    ExecutionTier.LEARNED_WORKFLOW: TierTargetSpec(
        tier=ExecutionTier.LEARNED_WORKFLOW,
        target_min_ms=5,
        target_max_ms=50,
        description="Engineering target (< 50 ms): SQLite verified workflow cache replay.",
    ),
    ExecutionTier.ACCESSIBILITY_API: TierTargetSpec(
        tier=ExecutionTier.ACCESSIBILITY_API,
        target_min_ms=50,
        target_max_ms=150,
        description="Engineering target (50-150 ms): direct macOS Accessibility API dispatch.",
    ),
    ExecutionTier.BROWSER_DOM: TierTargetSpec(
        tier=ExecutionTier.BROWSER_DOM,
        target_min_ms=100,
        target_max_ms=300,
        description="Engineering target (100-300 ms): Playwright/CDP semantic DOM action.",
    ),
    ExecutionTier.LLM_REFLEX: TierTargetSpec(
        tier=ExecutionTier.LLM_REFLEX,
        target_min_ms=700,
        target_max_ms=1200,
        description="Engineering target (700-1200 ms): fast single-shot LLM reflex lane.",
    ),
    ExecutionTier.COMPLEX_REASONING: TierTargetSpec(
        tier=ExecutionTier.COMPLEX_REASONING,
        target_min_ms=2000,
        target_max_ms=4000,
        description="Engineering target (2000-4000 ms): smart multi-step reasoning LLM lane.",
    ),
}

_COMPLEX_REASONING_PATTERN = re.compile(
    r"(?<!\w)(?:"
    r"karşılaştır\w*|karsilastir\w*|araştır\w*|arastir\w*|analiz\w*|özetle\w*|ozetle\w*|"
    r"rapor\w*|planla\w*|düzelt\w*|duzelt\w*|hata\s+ayıkla\w*|kod\s+yaz\w*|"
    r"compar\w*|research\w*|analy\w*|summari\w*|report\w*|spreadsheet\w*|debug\w*|refactor\w*|"
    r"write\s+code|step\s+by\s+step"
    r")(?!\w)",
    re.IGNORECASE,
)

_LONG_GOAL_CHARS = 160


def _needs_complex_reasoning(goal: str) -> bool:
    normalized = normalize_text(goal)
    return len(normalized) >= _LONG_GOAL_CHARS or is_multi_clause(goal) or _COMPLEX_REASONING_PATTERN.search(normalized) is not None


@dataclass(frozen=True)
class DispatchDecision:
    """Routing decision returned by ``HyperSpeedDispatcher.select_route``."""

    tier: ExecutionTier
    goal: str
    reason: str
    target_range_ms: tuple[int, int]
    dispatch_latency_ms: float
    local_match: LocalRouteMatch | None = None
    workflow_match: WorkflowMatch | None = None
    plan: MacroPlan | None = None
    requires_llm: bool = False
    requires_safety_gate: bool = False


class HyperSpeedDispatcher:
    """Selects the fastest safe execution tier before escalating to LLM lanes."""

    def __init__(
        self,
        router: LocalCommandRouter | None = None,
        workflow_cache: VerifiedWorkflowCache | None = None,
    ) -> None:
        self.router = router or LocalCommandRouter()
        self.workflow_cache = workflow_cache

    def _decision(
        self,
        *,
        tier: ExecutionTier,
        goal: str,
        reason: str,
        start_ns: int,
        local_match: LocalRouteMatch | None = None,
        workflow_match: WorkflowMatch | None = None,
        plan: MacroPlan | None = None,
        requires_llm: bool = False,
        requires_safety_gate: bool = False,
    ) -> DispatchDecision:
        spec = TIER_TARGET_SPECS[tier]
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        return DispatchDecision(
            tier=tier,
            goal=goal,
            reason=reason,
            target_range_ms=(spec.target_min_ms, spec.target_max_ms),
            dispatch_latency_ms=elapsed_ms,
            local_match=local_match,
            workflow_match=workflow_match,
            plan=plan,
            requires_llm=requires_llm,
            requires_safety_gate=requires_safety_gate,
        )

    def select_route(
        self,
        goal: str,
        app_context: str = "",
        has_dom_target: bool = False,
        has_ax_target: bool = False,
    ) -> DispatchDecision:
        """Choose the fastest safe deterministic tier, or escalate to LLM Reflex / Complex Reasoning."""
        start_ns = time.perf_counter_ns()
        cleaned = goal.strip()

        # 0. Destructive / high-risk goals never bypass Reflex + Safety Gate.
        if is_destructive_or_unsafe(cleaned):
            tier = ExecutionTier.COMPLEX_REASONING if _needs_complex_reasoning(cleaned) else ExecutionTier.LLM_REFLEX
            return self._decision(
                tier=tier,
                goal=cleaned,
                reason="safety_gate_escalation",
                start_ns=start_ns,
                requires_llm=True,
                requires_safety_gate=True,
            )

        # 1. Tier 1: Deterministic local command router (< 10 ms target).
        local_match = self.router.route(cleaned)
        if local_match is not None:
            return self._decision(
                tier=ExecutionTier.NATIVE_SWIFT,
                goal=cleaned,
                reason=f"local_router:{local_match.matched_rule}",
                start_ns=start_ns,
                local_match=local_match,
                plan=local_match.plan,
                requires_llm=False,
            )

        # 2. Tier 2: Verified SQLite workflow cache (< 50 ms target).
        if self.workflow_cache is not None:
            wf_match = self.workflow_cache.match(cleaned, app_context=app_context)
            if wf_match is not None:
                return self._decision(
                    tier=ExecutionTier.LEARNED_WORKFLOW,
                    goal=cleaned,
                    reason=f"workflow_cache:{wf_match.workflow_id}",
                    start_ns=start_ns,
                    workflow_match=wf_match,
                    plan=wf_match.plan,
                    requires_llm=False,
                )

        # 3. Complex / multi-step goals escalate directly to Complex Reasoning.
        if _needs_complex_reasoning(cleaned):
            return self._decision(
                tier=ExecutionTier.COMPLEX_REASONING,
                goal=cleaned,
                reason="complex_or_multistep_goal",
                start_ns=start_ns,
                requires_llm=True,
            )

        # 4. Tier 3: Accessibility API direct dispatch when an AX target is available.
        if has_ax_target:
            return self._decision(
                tier=ExecutionTier.ACCESSIBILITY_API,
                goal=cleaned,
                reason="ax_target_available",
                start_ns=start_ns,
                requires_llm=False,
            )

        # 5. Tier 4: Browser DOM semantic dispatch when a DOM target is available.
        if has_dom_target:
            return self._decision(
                tier=ExecutionTier.BROWSER_DOM,
                goal=cleaned,
                reason="dom_target_available",
                start_ns=start_ns,
                requires_llm=False,
            )

        # 6. Tier 5: Default single-shot LLM Reflex lane.
        return self._decision(
            tier=ExecutionTier.LLM_REFLEX,
            goal=cleaned,
            reason="default_reflex_lane",
            start_ns=start_ns,
            requires_llm=True,
        )
