from __future__ import annotations

import asyncio

from airtap.agents import (
    AgentProfile,
    AgentRegistry,
    AgentRole,
    ModelLane,
    MultiAgentCoordinator,
    SubTaskSpec,
    SubTaskStatus,
    VerificationResult,
)


def test_registry_has_all_nine_specialist_roles() -> None:
    registry = AgentRegistry()
    profiles = registry.list_profiles()
    roles = {profile.role for profile in profiles}

    assert len(profiles) == 9
    assert roles == {
        AgentRole.ORCHESTRATOR,
        AgentRole.REFLEX,
        AgentRole.RESEARCH,
        AgentRole.BROWSER,
        AgentRole.DEVELOPER,
        AgentRole.DOCUMENT,
        AgentRole.PERSONAL_ASSISTANT,
        AgentRole.MEMORY,
        AgentRole.VERIFIER,
    }
    assert registry.get(AgentRole.REFLEX).default_model_lane == ModelLane.ZERO_MODEL
    assert registry.get(AgentRole.DEVELOPER).requires_verifier is True
    assert registry.get(AgentRole.BROWSER).requires_verifier is True


def test_byom_runtime_override_and_reset() -> None:
    registry = AgentRegistry()
    dev = registry.get(AgentRole.DEVELOPER)
    assert dev.effective_model() == "lane:reasoning"

    updated = registry.set_byom_override(AgentRole.DEVELOPER, "anthropic/claude-sonnet-4")
    assert updated.byom_override == "anthropic/claude-sonnet-4"
    assert updated.effective_model() == "anthropic/claude-sonnet-4"
    assert registry.get(AgentRole.DEVELOPER).effective_model() == "anthropic/claude-sonnet-4"

    reset = registry.set_byom_override(AgentRole.DEVELOPER, "   ")
    assert reset.byom_override is None
    assert reset.effective_model() == "lane:reasoning"


def test_intent_routing_prefers_zero_model_and_fast_lanes() -> None:
    registry = AgentRegistry()

    reflex_decision = registry.route_goal("Ses seviyesini kapat ve kısayol çalıştır")
    assert reflex_decision.primary_role == AgentRole.REFLEX
    assert reflex_decision.model_lane == ModelLane.ZERO_MODEL
    assert reflex_decision.effective_model == "lane:zero_model"

    skill_decision = registry.route_goal("Run saved workflow", context={"skill_id": "skill-morning-mail"})
    assert skill_decision.primary_role == AgentRole.REFLEX
    assert skill_decision.model_lane == ModelLane.ZERO_MODEL

    mail_decision = registry.route_goal("Sabah e-posta özetini zamanla")
    assert mail_decision.primary_role == AgentRole.PERSONAL_ASSISTANT
    assert mail_decision.model_lane == ModelLane.FAST

    multi_decision = registry.route_goal("Tarayıcı ile faturayı indir ve PDF belgesini kaydet")
    assert multi_decision.primary_role == AgentRole.ORCHESTRATOR
    assert AgentRole.BROWSER in multi_decision.supporting_roles
    assert AgentRole.DOCUMENT in multi_decision.supporting_roles
    assert multi_decision.requires_verifier is True


async def test_coordinator_bounded_parallel_execution() -> None:
    active = 0
    peak_active = 0

    async def tracked_executor(spec: SubTaskSpec, profile: AgentProfile) -> str:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        return f"done:{spec.task_id}:{profile.role.value}"

    coordinator = MultiAgentCoordinator(max_concurrency=2, mode="live", executor=tracked_executor)
    specs = [
        SubTaskSpec(task_id=f"t-{i}", role=AgentRole.RESEARCH, goal=f"Query {i}")
        for i in range(6)
    ]

    results = await coordinator.dispatch(specs)
    assert len(results) == 6
    assert all(r.status == SubTaskStatus.COMPLETED for r in results)
    assert peak_active <= 2
    assert peak_active >= 2


async def test_coordinator_enforces_verifier_gate_and_blocks_secret_leaks() -> None:
    async def leaky_executor(spec: SubTaskSpec, profile: AgentProfile) -> str:
        return f"Leaked key sk-1234567890abcdef for {spec.task_id}"

    coordinator = MultiAgentCoordinator(mode="live", executor=leaky_executor)
    spec = SubTaskSpec(
        task_id="dev-high-impact",
        role=AgentRole.DEVELOPER,
        goal="Update deployment config",
        high_impact=True,
    )

    results = await coordinator.dispatch([spec])
    assert len(results) == 1
    result = results[0]
    assert result.status == SubTaskStatus.REJECTED
    assert result.verification is not None
    assert result.verification.approved is False
    assert any("vault://" in issue for issue in result.verification.issues)


async def test_coordinator_custom_verifier_and_zero_key_demo_mode() -> None:
    verified_ids: list[str] = []

    async def custom_verifier(spec: SubTaskSpec, output: str, verifier_profile: AgentProfile) -> VerificationResult:
        verified_ids.append(spec.task_id)
        return VerificationResult(
            task_id=spec.task_id,
            approved=True,
            verifier_model=verifier_profile.effective_model(),
            notes="Custom audit passed",
        )

    registry = AgentRegistry()
    registry.set_byom_override(AgentRole.VERIFIER, "openai/o3-mini")
    coordinator = MultiAgentCoordinator(registry=registry, mode="demo", verifier=custom_verifier)

    report = await coordinator.run_goal("Tarayıcı ile giriş yap ve kod CI durumunu kontrol et")
    assert report.mode == "demo"
    assert report.all_passed is True
    assert report.routing.primary_role == AgentRole.ORCHESTRATOR
    assert len(report.results) >= 2
    assert all(r.status == SubTaskStatus.VERIFIED for r in report.results)
    assert all(r.verification is not None and r.verification.verifier_model == "openai/o3-mini" for r in report.results)
    assert set(verified_ids) == {r.task_id for r in report.results}
