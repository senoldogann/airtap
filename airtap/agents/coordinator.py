from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from airtap.agents.registry import AgentProfile, AgentRegistry, AgentRole, RoutingDecision


class SubTaskStatus(StrEnum):
    """Lifecycle states of a delegated subtask."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    VERIFIED = "verified"
    REJECTED = "rejected"
    FAILED = "failed"


class SubTaskSpec(BaseModel):
    """Specification for a single unit of specialist agent work."""

    task_id: str
    role: AgentRole
    goal: str
    high_impact: bool = False
    context: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, gt=0.0)


class VerificationResult(BaseModel):
    """Audit outcome produced by the Verifier agent for high-impact outputs."""

    task_id: str
    approved: bool
    verifier_model: str
    issues: list[str] = Field(default_factory=list)
    notes: str = ""


class SubTaskResult(BaseModel):
    """Execution outcome of a delegated subtask."""

    task_id: str
    role: AgentRole
    status: SubTaskStatus
    model_used: str
    output: str
    duration_ms: int = Field(default=0, ge=0)
    verification: VerificationResult | None = None
    error: str | None = None


class CoordinatorReport(BaseModel):
    """Aggregate report returned by MultiAgentCoordinator.run_goal."""

    goal: str
    mode: Literal["demo", "live"]
    routing: RoutingDecision
    results: list[SubTaskResult]
    all_passed: bool


SubTaskExecutor = Callable[[SubTaskSpec, AgentProfile], Awaitable[str]]
VerifierHook = Callable[[SubTaskSpec, str, AgentProfile], Awaitable[VerificationResult]]

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class MultiAgentCoordinator:
    """Bounded-concurrency multi-agent coordinator with Verifier gate and zero-key demo mode."""

    def __init__(
        self,
        registry: AgentRegistry | None = None,
        *,
        max_concurrency: int = 4,
        mode: Literal["demo", "live"] = "demo",
        executor: SubTaskExecutor | None = None,
        verifier: VerifierHook | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self.registry = registry or AgentRegistry()
        self.max_concurrency = max_concurrency
        self.mode: Literal["demo", "live"] = mode
        self._executor = executor
        self._verifier = verifier
        self._global_semaphore = asyncio.Semaphore(max_concurrency)
        self._role_semaphores: dict[AgentRole, asyncio.Semaphore] = {
            profile.role: asyncio.Semaphore(profile.max_parallel) for profile in self.registry.list_profiles()
        }

    def decompose_goal(self, goal: str, context: dict[str, Any] | None = None) -> tuple[RoutingDecision, list[SubTaskSpec]]:
        """Route a goal and decompose it into independent SubTaskSpecs."""
        ctx = dict(context or {})
        decision = self.registry.route_goal(goal, ctx)
        high_impact = bool(ctx.get("high_impact", False))

        if decision.primary_role == AgentRole.ORCHESTRATOR and decision.supporting_roles:
            specs = [
                SubTaskSpec(
                    task_id=f"subtask-{idx + 1}-{role.value}",
                    role=role,
                    goal=goal,
                    high_impact=high_impact or self.registry.get(role).requires_verifier,
                    context=ctx,
                )
                for idx, role in enumerate(decision.supporting_roles)
            ]
            return decision, specs

        spec = SubTaskSpec(
            task_id=f"subtask-1-{decision.primary_role.value}",
            role=decision.primary_role,
            goal=goal,
            high_impact=high_impact or decision.requires_verifier,
            context=ctx,
        )
        return decision, [spec]

    async def verify_output(self, spec: SubTaskSpec, output: str) -> VerificationResult:
        """Run the Verifier agent gate on a high-impact subtask output."""
        verifier_profile = self.registry.get(AgentRole.VERIFIER)
        if self._verifier is not None:
            return await self._verifier(spec, output, verifier_profile)

        issues: list[str] = []
        if not output.strip():
            issues.append("Output is empty.")
        for pattern in _SECRET_PATTERNS:
            if pattern.search(output):
                issues.append("Detected raw secret pattern; use opaque vault:// references instead.")
                break

        approved = len(issues) == 0
        notes = "Verified by deterministic policy and secret-leakage gate." if approved else "; ".join(issues)
        return VerificationResult(
            task_id=spec.task_id,
            approved=approved,
            verifier_model=verifier_profile.effective_model(),
            issues=issues,
            notes=notes,
        )

    async def _default_demo_execute(self, spec: SubTaskSpec, profile: AgentProfile) -> str:
        await asyncio.sleep(0)
        return f"[demo:{profile.role.value}@{profile.effective_model()}] Completed: {spec.goal}"

    async def _run_one(self, spec: SubTaskSpec) -> SubTaskResult:
        profile = self.registry.get(spec.role)
        role_semaphore = self._role_semaphores.setdefault(profile.role, asyncio.Semaphore(profile.max_parallel))
        started = time.perf_counter()

        async with self._global_semaphore, role_semaphore:
            try:
                if self._executor is not None:
                    coro = self._executor(spec, profile)
                elif self.mode == "demo":
                    coro = self._default_demo_execute(spec, profile)
                else:
                    raise RuntimeError("Live mode requires a configured SubTaskExecutor.")

                output = await asyncio.wait_for(coro, timeout=spec.timeout_s)
            except Exception as exc:  # noqa: BLE001
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return SubTaskResult(
                    task_id=spec.task_id,
                    role=spec.role,
                    status=SubTaskStatus.FAILED,
                    model_used=profile.effective_model(),
                    output="",
                    duration_ms=elapsed_ms,
                    error=str(exc),
                )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        needs_verification = spec.high_impact or profile.requires_verifier
        if needs_verification:
            verification = await self.verify_output(spec, output)
            status = SubTaskStatus.VERIFIED if verification.approved else SubTaskStatus.REJECTED
            return SubTaskResult(
                task_id=spec.task_id,
                role=spec.role,
                status=status,
                model_used=profile.effective_model(),
                output=output,
                duration_ms=elapsed_ms,
                verification=verification,
                error=None if verification.approved else "; ".join(verification.issues),
            )

        return SubTaskResult(
            task_id=spec.task_id,
            role=spec.role,
            status=SubTaskStatus.COMPLETED,
            model_used=profile.effective_model(),
            output=output,
            duration_ms=elapsed_ms,
        )

    async def dispatch(self, specs: Sequence[SubTaskSpec]) -> list[SubTaskResult]:
        """Execute independent subtasks concurrently under global and per-role semaphore bounds."""
        if not specs:
            return []
        return list(await asyncio.gather(*(self._run_one(spec) for spec in specs)))

    async def run_goal(self, goal: str, context: dict[str, Any] | None = None) -> CoordinatorReport:
        """Route, decompose, dispatch, and verify a goal end-to-end."""
        routing, specs = self.decompose_goal(goal, context)
        results = await self.dispatch(specs)
        all_passed = bool(results) and all(r.status in {SubTaskStatus.COMPLETED, SubTaskStatus.VERIFIED} for r in results)
        return CoordinatorReport(
            goal=goal,
            mode=self.mode,
            routing=routing,
            results=results,
            all_passed=all_passed,
        )
