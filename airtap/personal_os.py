"""Unified Personal AI OS 1.0 runtime facade for Airtap.

Dynamically discovers and connects the Personal OS subsystems
(core, hyperspeed, vault, browser, scheduler, memory, and agents) via
``importlib.import_module`` so that:

- Once Wave 1 PRs (#34-#39) are merged into ``main``, ``PersonalOSRuntime``
  automatically activates the live SQLite task store, HyperSpeed dispatcher,
  VaultBroker, BrowserWorkspace + HumanHandoffEngine, SchedulerRunner,
  SQLiteMemoryStore, and MultiAgentCoordinator.
- Standalone on ``main`` (or in zero-key ``demo_mode=True``), the module
  imports cleanly with zero optional dependencies and serves realistic,
  secret-free Personal OS snapshot data matching ``frontend/src/personal-os/types.ts``.
"""

from __future__ import annotations

import contextlib
import importlib
import re
import time
from types import ModuleType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SUBSYSTEM_MODULES: dict[str, str] = {
    "core": "airtap.core",
    "hyperspeed": "airtap.hyperspeed",
    "vault": "airtap.vault",
    "browser": "airtap.browser",
    "scheduler": "airtap.scheduler",
    "memory": "airtap.memory",
    "agents": "airtap.agents",
}

FORBIDDEN_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "secret",
        "raw_secret",
        "raw_value",
        "password",
        "passwd",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "private_key",
        "cvv",
        "card_number",
        "pin",
        "otp",
        "passphrase",
    }
)

_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[po]_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[bp]-[0-9A-Za-z-]{16,}\b"),
)

REDACTED_VALUE = "[REDACTED]"


def _now_ms() -> int:
    return int(time.time() * 1000)


def redact_secret_text(value: str) -> str:
    """Scrub known credential/token patterns from free-form strings."""
    cleaned = value
    for pattern in _SECRET_VALUE_PATTERNS:
        cleaned = pattern.sub(REDACTED_VALUE, cleaned)
    return cleaned


def sanitize_payload(data: Any) -> Any:
    """Recursively remove forbidden secret keys and scrub token patterns."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, val in data.items():
            key_str = str(key)
            if key_str.lower() in FORBIDDEN_SECRET_KEYS:
                continue
            sanitized[key_str] = sanitize_payload(val)
        return sanitized
    if isinstance(data, (list, tuple)):
        return [sanitize_payload(item) for item in data]
    if isinstance(data, str):
        return redact_secret_text(data)
    return data


class ScheduledJobItem(BaseModel):
    """Snapshot schema matching frontend/src/personal-os/types.ts ScheduledJobItem."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    title: str
    cadence_label: str = Field(alias="cadenceLabel")
    next_run_label: str = Field(alias="nextRunLabel")
    last_run_label: str | None = Field(default=None, alias="lastRunLabel")
    enabled: bool = True
    status: Literal["active", "paused", "running", "error"] = "active"
    agent_role: str = Field(alias="agentRole")


class VaultRefItem(BaseModel):
    """Opaque vault reference schema matching frontend/src/personal-os/types.ts VaultRefItem."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    ref_uri: str = Field(alias="refUri", pattern=r"^vault://[a-zA-Z0-9._-]+/[a-zA-Z0-9._/-]+$")
    label: str
    category: Literal["login", "api_key", "payment_ref", "identity"]
    allowed_domains: list[str] = Field(default_factory=list, alias="allowedDomains")
    requires_touch_id: bool = Field(default=True, alias="requiresTouchId")
    last_used_label: str | None = Field(default=None, alias="lastUsedLabel")


class HandoffRequestItem(BaseModel):
    """Human Handoff schema matching frontend/src/personal-os/types.ts HandoffRequestItem."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    domain: str
    reason: Literal["cloudflare", "recaptcha", "two_factor", "manual_login"]
    title: str
    instructions: str
    remain_s: int | None = Field(default=None, alias="remainS")


class MemorySkillItem(BaseModel):
    """Memory/skill schema matching frontend/src/personal-os/types.ts MemorySkillItem."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    title: str
    summary: str
    layer: Literal["episodic", "semantic", "skill"]
    verified: bool = False
    replay_speed_ms: int | None = Field(default=None, alias="replaySpeedMs")
    tags: list[str] = Field(default_factory=list)
    updated_label: str = Field(alias="updatedLabel")


class AgentStatusItem(BaseModel):
    """Agent status schema matching frontend/src/personal-os/types.ts AgentStatusItem."""

    model_config = ConfigDict(populate_by_name=True)

    role: str
    display_name: str = Field(alias="displayName")
    responsibility: str
    lane: Literal["zero_model", "fast", "reasoning", "vision"]
    effective_model: str = Field(alias="effectiveModel")
    byom_override: str | None = Field(default=None, alias="byomOverride")
    requires_verifier: bool = Field(default=False, alias="requiresVerifier")
    active_tasks: int = Field(default=0, alias="activeTasks")


def _default_demo_jobs() -> list[ScheduledJobItem]:
    return [
        ScheduledJobItem(
            id="job_morning_brief",
            title="Sabah Takvim ve Mail Özeti",
            cadenceLabel="Hafta içi 08:30",
            nextRunLabel="Yarın 08:30",
            lastRunLabel="Bugün 08:30",
            enabled=True,
            status="active",
            agentRole="personal_assistant",
        ),
        ScheduledJobItem(
            id="job_github_triage",
            title="GitHub PR ve CI Kontrolü",
            cadenceLabel="Her 2 saatte bir",
            nextRunLabel="18:00",
            lastRunLabel="16:00",
            enabled=True,
            status="active",
            agentRole="developer",
        ),
        ScheduledJobItem(
            id="job_invoice_archive",
            title="Aylık Fatura Arşivleme",
            cadenceLabel="Her ayın 1'i 10:00",
            nextRunLabel="1 Ocak 10:00",
            lastRunLabel="1 Aralık 10:00",
            enabled=False,
            status="paused",
            agentRole="document",
        ),
    ]


def _default_demo_vault_refs() -> list[VaultRefItem]:
    return [
        VaultRefItem(
            id="vref_github",
            refUri="vault://passwords/github-personal",
            label="GitHub Personal Account",
            category="login",
            allowedDomains=["github.com"],
            requiresTouchId=True,
            lastUsedLabel="Bugün 15:40",
        ),
        VaultRefItem(
            id="vref_gemini_key",
            refUri="vault://api_keys/gemini-byom",
            label="Gemini BYOM API Key",
            category="api_key",
            allowedDomains=["generativelanguage.googleapis.com"],
            requiresTouchId=True,
            lastUsedLabel="Bugün 16:05",
        ),
        VaultRefItem(
            id="vref_card_corp",
            refUri="vault://payments/corporate-card-ref",
            label="Corporate Card (Touch ID Only)",
            category="payment_ref",
            allowedDomains=["billing.stripe.com"],
            requiresTouchId=True,
            lastUsedLabel=None,
        ),
    ]


def _default_demo_handoffs() -> list[HandoffRequestItem]:
    return [
        HandoffRequestItem(
            id="hoff_demo_01",
            domain="dash.cloudflare.com",
            reason="cloudflare",
            title="Cloudflare doğrulaması gerekiyor",
            instructions="Tarayıcıdaki güvenlik kutusunu onayladıktan sonra aşağıdan devam ettirin.",
            remainS=240,
        ),
        HandoffRequestItem(
            id="hoff_demo_02",
            domain="github.com",
            reason="two_factor",
            title="2FA kodu bekleniyor",
            instructions="Authenticator uygulamasındaki 6 haneli kodu girin, ardından devam ettirin.",
            remainS=180,
        ),
    ]


def _default_demo_memory_skills() -> list[MemorySkillItem]:
    return [
        MemorySkillItem(
            id="skill_open_pr_check",
            title="GitHub PR CI Kontrolü",
            summary="Açık PR'ların GitHub Actions durumunu tek adımda doğrular.",
            layer="skill",
            verified=True,
            replaySpeedMs=18,
            tags=["github", "ci", "developer"],
            updatedLabel="Bugün",
        ),
        MemorySkillItem(
            id="mem_liquid_glass_rule",
            title="Liquid Glass Tasarım Kuralı",
            summary="Glass-on-glass yığma yapılmaz; tek WebGL2 motoru ve sakin TR arayüz korunur.",
            layer="semantic",
            verified=True,
            replaySpeedMs=None,
            tags=["design", "liquid-glass", "ui"],
            updatedLabel="Dün",
        ),
        MemorySkillItem(
            id="mem_last_deploy",
            title="Wave 1 Modül Entegrasyonu",
            summary="Core, HyperSpeed, Vault, Browser, Scheduler, Memory ve Agents paketleri hazırlandı.",
            layer="episodic",
            verified=False,
            replaySpeedMs=None,
            tags=["personal-os", "wave-1"],
            updatedLabel="Bugün",
        ),
    ]


def _default_demo_agents() -> list[AgentStatusItem]:
    return [
        AgentStatusItem(
            role="orchestrator",
            displayName="Orchestrator",
            responsibility="Görev planlama ve uzman ajan koordinasyonu",
            lane="reasoning",
            effectiveModel="demo:orchestrator",
            byomOverride=None,
            requiresVerifier=True,
            activeTasks=0,
        ),
        AgentStatusItem(
            role="reflex",
            displayName="Reflex / HyperSpeed",
            responsibility="Deterministik yerel yönlendirme ve hızlı eylemler",
            lane="zero_model",
            effectiveModel="local:hyperspeed",
            byomOverride=None,
            requiresVerifier=False,
            activeTasks=0,
        ),
        AgentStatusItem(
            role="browser",
            displayName="Browser Agent",
            responsibility="İzole Playwright çalışma alanı ve Human Handoff",
            lane="fast",
            effectiveModel="demo:browser-fast",
            byomOverride=None,
            requiresVerifier=True,
            activeTasks=0,
        ),
        AgentStatusItem(
            role="developer",
            displayName="Developer Agent",
            responsibility="Kod inceleme, test doğrulama ve PR takibi",
            lane="reasoning",
            effectiveModel="demo:developer",
            byomOverride=None,
            requiresVerifier=True,
            activeTasks=0,
        ),
        AgentStatusItem(
            role="verifier",
            displayName="Verifier Gate",
            responsibility="Yüksek riskli çıktılarda doğrulama ve gizli veri taraması",
            lane="fast",
            effectiveModel="demo:verifier",
            byomOverride=None,
            requiresVerifier=False,
            activeTasks=0,
        ),
    ]


def _safe_import(module_name: str) -> ModuleType | None:
    try:
        return importlib.import_module(module_name)
    except (ImportError, ModuleNotFoundError):
        return None


class PersonalOSRuntime:
    """Unified Personal OS 1.0 facade bridging live subsystems and zero-key demo mode."""

    def __init__(self, *, demo_mode: bool | None = None, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        self._modules: dict[str, ModuleType | None] = {name: _safe_import(mod_path) for name, mod_path in SUBSYSTEM_MODULES.items()}
        self._available: dict[str, bool] = {name: mod is not None for name, mod in self._modules.items()}

        any_live = any(self._available.values())
        self.demo_mode: bool = (not any_live) if demo_mode is None else demo_mode

        # Live subsystem handles (populated when Wave 1 packages are present)
        self.task_store: Any = None
        self.event_bus: Any = None
        self.permission_engine: Any = None
        self.performance_tracker: Any = None
        self.hyperspeed_dispatcher: Any = None
        self.vault_broker: Any = None
        self.handoff_engine: Any = None
        self.browser_workspace: Any = None
        self.scheduler_store: Any = None
        self.scheduler_runner: Any = None
        self.memory_store: Any = None
        self.agent_registry: Any = None
        self.agent_coordinator: Any = None

        # Demo / fallback state (secret-free)
        self._demo_jobs: list[ScheduledJobItem] = _default_demo_jobs() if self.demo_mode else []
        self._demo_vault_refs: list[VaultRefItem] = _default_demo_vault_refs() if self.demo_mode else []
        self._demo_handoffs: list[HandoffRequestItem] = _default_demo_handoffs() if self.demo_mode else []
        self._demo_memory_skills: list[MemorySkillItem] = _default_demo_memory_skills() if self.demo_mode else []
        self._demo_agents: list[AgentStatusItem] = _default_demo_agents() if self.demo_mode else []
        self._vault_approvals: dict[str, dict[str, Any]] = {}

        if any_live:
            self._activate_live_subsystems()

    def _activate_live_subsystems(self) -> None:
        core_mod = self._modules.get("core")
        if core_mod is not None:
            try:
                self.task_store = core_mod.SQLiteTaskStore(self._db_path)
                self.event_bus = core_mod.AsyncEventBus()
                self.permission_engine = core_mod.PermissionEngine()
                self.performance_tracker = core_mod.PerformanceTracker()
            except Exception:
                self.task_store = None

        hs_mod = self._modules.get("hyperspeed")
        if hs_mod is not None:
            try:
                self.hyperspeed_dispatcher = hs_mod.HyperSpeedDispatcher()
            except Exception:
                self.hyperspeed_dispatcher = None

        vault_mod = self._modules.get("vault")
        if vault_mod is not None:
            try:
                backend = vault_mod.InMemoryVaultBackend()
                policy_engine = vault_mod.VaultPolicyEngine()
                self.vault_broker = vault_mod.VaultBroker(backend=backend, policy_engine=policy_engine)
            except Exception:
                self.vault_broker = None

        browser_mod = self._modules.get("browser")
        if browser_mod is not None:
            try:
                self.handoff_engine = browser_mod.HumanHandoffEngine()
                driver = browser_mod.MockBrowserDriver()
                self.browser_workspace = browser_mod.BrowserWorkspace(driver=driver, handoff_engine=self.handoff_engine)
            except Exception:
                self.handoff_engine = None
                self.browser_workspace = None

        sched_mod = self._modules.get("scheduler")
        if sched_mod is not None:
            try:
                self.scheduler_store = sched_mod.SQLiteSchedulerStore(self._db_path)
                self.scheduler_runner = sched_mod.SchedulerRunner(store=self.scheduler_store)
            except Exception:
                self.scheduler_store = None
                self.scheduler_runner = None

        mem_mod = self._modules.get("memory")
        if mem_mod is not None:
            try:
                self.memory_store = mem_mod.SQLiteMemoryStore(self._db_path)
            except Exception:
                self.memory_store = None

        agents_mod = self._modules.get("agents")
        if agents_mod is not None:
            try:
                self.agent_registry = agents_mod.AgentRegistry()
                self.agent_coordinator = agents_mod.MultiAgentCoordinator(registry=self.agent_registry, demo_mode=self.demo_mode)
            except Exception:
                self.agent_registry = None
                self.agent_coordinator = None

    def available_subsystems(self) -> dict[str, bool]:
        """Return availability map for all Personal OS subsystems."""
        return dict(self._available)

    def _collect_scheduled_jobs(self) -> list[dict[str, Any]]:
        if self.scheduler_store is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                raw_jobs = self.scheduler_store.list_jobs()
                items: list[dict[str, Any]] = []
                for job in raw_jobs:
                    enabled = bool(getattr(job, "enabled", True))
                    item = ScheduledJobItem(
                        id=str(getattr(job, "id", "")),
                        title=str(getattr(job, "name", getattr(job, "title", "Scheduled Job"))),
                        cadenceLabel=str(getattr(job, "cron", getattr(job, "cron_expr", "* * * * *"))),
                        nextRunLabel=str(getattr(job, "next_run_ms", "Pending")),
                        lastRunLabel=str(getattr(job, "last_run_ms", "")) or None,
                        enabled=enabled,
                        status="active" if enabled else "paused",
                        agentRole=str(getattr(job, "agent_role", "personal_assistant")),
                    )
                    items.append(item.model_dump(by_alias=True, exclude_none=True))
                return items
        return [job.model_dump(by_alias=True, exclude_none=True) for job in self._demo_jobs]

    def _collect_vault_refs(self) -> list[dict[str, Any]]:
        if self.vault_broker is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                raw_refs = self.vault_broker.list_llm_safe_refs()
                items: list[dict[str, Any]] = []
                category_map: dict[str, Literal["login", "api_key", "payment_ref", "identity"]] = {
                    "passwords": "login",
                    "passkeys": "login",
                    "api_keys": "api_key",
                    "payments": "payment_ref",
                    "identity": "identity",
                    "login": "login",
                    "api_key": "api_key",
                    "payment_ref": "payment_ref",
                }
                for ref in raw_refs:
                    ref_uri = str(getattr(ref, "uri", getattr(ref, "ref_uri", "vault://identity/unknown")))
                    raw_cat = str(getattr(ref, "category", "identity"))
                    mapped_cat = category_map.get(raw_cat, "identity")
                    item = VaultRefItem(
                        id=str(getattr(ref, "alias", ref_uri)),
                        refUri=ref_uri,
                        label=str(getattr(ref, "label", getattr(ref, "alias", ref_uri))),
                        category=mapped_cat,
                        allowedDomains=list(getattr(ref, "allowed_domains", [])),
                        requiresTouchId=bool(getattr(ref, "requires_biometric", True)),
                        lastUsedLabel=None,
                    )
                    items.append(item.model_dump(by_alias=True, exclude_none=True))
                return items
        return [ref.model_dump(by_alias=True, exclude_none=True) for ref in self._demo_vault_refs]

    def _collect_pending_handoffs(self) -> list[dict[str, Any]]:
        if self.handoff_engine is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                pending = self.handoff_engine.list_pending()
                items: list[dict[str, Any]] = []
                reason_map: dict[str, Literal["cloudflare", "recaptcha", "two_factor", "manual_login"]] = {
                    "cloudflare": "cloudflare",
                    "recaptcha": "recaptcha",
                    "hcaptcha": "recaptcha",
                    "two_factor": "two_factor",
                    "2fa": "two_factor",
                    "otp": "two_factor",
                    "manual_login": "manual_login",
                    "login_wall": "manual_login",
                }
                for req in pending:
                    raw_reason = str(getattr(req, "reason", "manual_login")).lower()
                    item = HandoffRequestItem(
                        id=str(getattr(req, "id", getattr(req, "handoff_id", ""))),
                        domain=str(getattr(req, "domain", "unknown")),
                        reason=reason_map.get(raw_reason, "manual_login"),
                        title=str(getattr(req, "title", "Doğrulama gerekiyor")),
                        instructions=str(getattr(req, "instructions", "")),
                        remainS=getattr(req, "timeout_s", None),
                    )
                    items.append(item.model_dump(by_alias=True, exclude_none=True))
                return items
        return [item.model_dump(by_alias=True, exclude_none=True) for item in self._demo_handoffs]

    def _collect_memory_skills(self) -> list[dict[str, Any]]:
        if self.memory_store is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                entries = self.memory_store.search("", limit=30)
                items: list[dict[str, Any]] = []
                layer_map: dict[str, Literal["episodic", "semantic", "skill"]] = {
                    "episodic": "episodic",
                    "semantic": "semantic",
                    "skill": "skill",
                    "procedural": "skill",
                    "preference": "semantic",
                    "working": "episodic",
                }
                for entry in entries:
                    raw_layer = str(getattr(entry, "layer", "semantic")).lower()
                    item = MemorySkillItem(
                        id=str(getattr(entry, "id", "")),
                        title=str(getattr(entry, "title", getattr(entry, "key", "Memory Entry"))),
                        summary=str(getattr(entry, "content", getattr(entry, "summary", ""))),
                        layer=layer_map.get(raw_layer, "semantic"),
                        verified=bool(getattr(entry, "verified", False)),
                        replaySpeedMs=getattr(entry, "avg_latency_ms", None),
                        tags=list(getattr(entry, "tags", [])),
                        updatedLabel="Live",
                    )
                    items.append(item.model_dump(by_alias=True, exclude_none=True))
                return items
        return [item.model_dump(by_alias=True, exclude_none=True) for item in self._demo_memory_skills]

    def _collect_agents(self) -> list[dict[str, Any]]:
        if self.agent_registry is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                profiles = self.agent_registry.list_profiles()
                items: list[dict[str, Any]] = []
                lane_map: dict[str, Literal["zero_model", "fast", "reasoning", "vision"]] = {
                    "zero_model": "zero_model",
                    "fast": "fast",
                    "reasoning": "reasoning",
                    "vision": "vision",
                }
                for prof in profiles:
                    raw_lane = str(getattr(prof, "lane", "fast")).lower()
                    role_val = getattr(prof, "role", "orchestrator")
                    role_str = str(getattr(role_val, "value", role_val))
                    item = AgentStatusItem(
                        role=role_str,
                        displayName=str(getattr(prof, "display_name", role_str.title())),
                        responsibility=str(getattr(prof, "responsibility", "")),
                        lane=lane_map.get(raw_lane, "fast"),
                        effectiveModel=str(getattr(prof, "effective_model", "byom")),
                        byomOverride=getattr(prof, "byom_override", None),
                        requiresVerifier=bool(getattr(prof, "requires_verifier", False)),
                        activeTasks=0,
                    )
                    items.append(item.model_dump(by_alias=True))
                return items
        return [agent.model_dump(by_alias=True) for agent in self._demo_agents]

    def build_snapshot(self) -> dict[str, Any]:
        """Build a secret-free Personal OS snapshot matching frontend types."""
        snapshot: dict[str, Any] = {
            "demo_mode": self.demo_mode,
            "ts_ms": _now_ms(),
            "subsystems": self.available_subsystems(),
            "scheduled_jobs": self._collect_scheduled_jobs(),
            "vault_refs": self._collect_vault_refs(),
            "pending_handoffs": self._collect_pending_handoffs(),
            "memory_skills": self._collect_memory_skills(),
            "agents": self._collect_agents(),
        }
        return sanitize_payload(snapshot)

    async def handle_ws_event(self, event_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Handle Personal OS `/ws/control` client events and return a secret-free response."""
        body: dict[str, Any] = sanitize_payload(payload or {})
        ts_ms = _now_ms()

        if event_type == "personal_os_snapshot":
            return sanitize_payload({"type": "personal_os_snapshot", "ok": True, "ts_ms": ts_ms, "payload": self.build_snapshot()})

        if event_type == "schedule_toggle":
            return sanitize_payload(self._handle_schedule_toggle(body, ts_ms))

        if event_type == "handoff_complete":
            return sanitize_payload(self._handle_handoff_resolution(body, ts_ms, completed=True))

        if event_type == "handoff_cancel":
            return sanitize_payload(self._handle_handoff_resolution(body, ts_ms, completed=False))

        if event_type == "vault_approve":
            return sanitize_payload(self._handle_vault_approve(body, ts_ms))

        if event_type == "memory_search":
            return sanitize_payload(self._handle_memory_search(body, ts_ms))

        return sanitize_payload(
            {
                "type": "error",
                "ok": False,
                "ts_ms": ts_ms,
                "error": f"Unknown Personal OS event: {event_type}",
                "payload": {"event_type": event_type},
            }
        )

    def _handle_schedule_toggle(self, body: dict[str, Any], ts_ms: int) -> dict[str, Any]:
        job_id = str(body.get("job_id") or body.get("id") or "").strip()
        if not job_id or "enabled" not in body:
            return {
                "type": "schedule_toggle",
                "ok": False,
                "ts_ms": ts_ms,
                "error": "Missing required fields: job_id/id and enabled",
                "payload": {"id": job_id},
            }

        enabled = bool(body["enabled"])
        new_status: Literal["active", "paused"] = "active" if enabled else "paused"

        if self.scheduler_store is not None and not self.demo_mode:
            try:
                if hasattr(self.scheduler_store, "set_enabled"):
                    self.scheduler_store.set_enabled(job_id, enabled)
                return {
                    "type": "schedule_toggle",
                    "ok": True,
                    "ts_ms": ts_ms,
                    "payload": {"id": job_id, "enabled": enabled, "status": new_status},
                }
            except Exception as exc:
                return {"type": "schedule_toggle", "ok": False, "ts_ms": ts_ms, "error": str(exc), "payload": {"id": job_id}}

        for idx, job in enumerate(self._demo_jobs):
            if job.id == job_id:
                updated = job.model_copy(update={"enabled": enabled, "status": new_status})
                self._demo_jobs[idx] = updated
                return {
                    "type": "schedule_toggle",
                    "ok": True,
                    "ts_ms": ts_ms,
                    "payload": {
                        "id": job_id,
                        "enabled": enabled,
                        "status": new_status,
                        "job": updated.model_dump(by_alias=True, exclude_none=True),
                    },
                }

        return {
            "type": "schedule_toggle",
            "ok": False,
            "ts_ms": ts_ms,
            "error": f"Scheduled job not found: {job_id}",
            "payload": {"id": job_id},
        }

    def _handle_handoff_resolution(self, body: dict[str, Any], ts_ms: int, *, completed: bool) -> dict[str, Any]:
        event_name = "handoff_complete" if completed else "handoff_cancel"
        handoff_id = str(body.get("handoff_id") or body.get("id") or "").strip()
        if not handoff_id:
            return {
                "type": event_name,
                "ok": False,
                "ts_ms": ts_ms,
                "error": "Missing required field: handoff_id/id",
                "payload": {},
            }

        status_label = "completed" if completed else "cancelled"

        if self.handoff_engine is not None and not self.demo_mode:
            try:
                if completed:
                    self.handoff_engine.complete_handoff(handoff_id)
                else:
                    self.handoff_engine.cancel_handoff(handoff_id)
                return {
                    "type": event_name,
                    "ok": True,
                    "ts_ms": ts_ms,
                    "payload": {
                        "id": handoff_id,
                        "status": status_label,
                        "pending_handoffs": self._collect_pending_handoffs(),
                    },
                }
            except Exception as exc:
                return {"type": event_name, "ok": False, "ts_ms": ts_ms, "error": str(exc), "payload": {"id": handoff_id}}

        remaining = [item for item in self._demo_handoffs if item.id != handoff_id]
        if len(remaining) == len(self._demo_handoffs):
            return {
                "type": event_name,
                "ok": False,
                "ts_ms": ts_ms,
                "error": f"Pending handoff not found: {handoff_id}",
                "payload": {"id": handoff_id},
            }

        self._demo_handoffs = remaining
        return {
            "type": event_name,
            "ok": True,
            "ts_ms": ts_ms,
            "payload": {
                "id": handoff_id,
                "status": status_label,
                "pending_handoffs": self._collect_pending_handoffs(),
            },
        }

    def _handle_vault_approve(self, body: dict[str, Any], ts_ms: int) -> dict[str, Any]:
        approval_id = str(body.get("approval_id") or body.get("id") or "").strip()
        ref_uri = str(body.get("ref_uri") or body.get("refUri") or "").strip()
        target_domain = str(body.get("target_domain") or body.get("targetDomain") or "").strip()
        approved = bool(body.get("approved", True))
        biometric_verified = bool(body.get("biometric_verified", body.get("biometricVerified", approved)))

        if not approval_id:
            return {
                "type": "vault_approve",
                "ok": False,
                "ts_ms": ts_ms,
                "error": "Missing required field: approval_id/id",
                "payload": {},
            }

        if ref_uri and not ref_uri.startswith("vault://"):
            return {
                "type": "vault_approve",
                "ok": False,
                "ts_ms": ts_ms,
                "error": "Vault reference must be an opaque vault:// URI",
                "payload": {"approval_id": approval_id},
            }

        decision = {
            "approval_id": approval_id,
            "approved": approved,
            "biometric_verified": biometric_verified,
            "refUri": ref_uri or None,
            "targetDomain": target_domain or None,
            "raw_secret_exposed": False,
            "decided_at_ms": ts_ms,
        }
        self._vault_approvals[approval_id] = decision
        return {"type": "vault_approve", "ok": True, "ts_ms": ts_ms, "payload": decision}

    def _handle_memory_search(self, body: dict[str, Any], ts_ms: int) -> dict[str, Any]:
        query = str(body.get("query") or "").strip()
        layer_filter = str(body.get("layer") or "").strip().lower() or None
        raw_limit = body.get("limit", 20)
        limit = max(1, min(int(raw_limit), 100)) if isinstance(raw_limit, int) else 20

        if self.memory_store is not None and not self.demo_mode:
            with contextlib.suppress(Exception):
                entries = self.memory_store.search(query, layer=layer_filter, limit=limit)
                results = [
                    {
                        "id": str(getattr(entry, "id", "")),
                        "title": str(getattr(entry, "title", getattr(entry, "key", "Memory Entry"))),
                        "summary": str(getattr(entry, "content", getattr(entry, "summary", ""))),
                        "layer": str(getattr(entry, "layer", "semantic")),
                        "verified": bool(getattr(entry, "verified", False)),
                        "tags": list(getattr(entry, "tags", [])),
                        "updatedLabel": "Live",
                    }
                    for entry in entries[:limit]
                ]
                return {"type": "memory_search", "ok": True, "ts_ms": ts_ms, "payload": {"query": query, "results": results}}

        q_lower = query.lower()
        matches: list[dict[str, Any]] = []
        for item in self._demo_memory_skills:
            if layer_filter and item.layer != layer_filter:
                continue
            haystack = " ".join([item.title, item.summary, " ".join(item.tags), item.layer]).lower()
            if not q_lower or q_lower in haystack:
                matches.append(item.model_dump(by_alias=True, exclude_none=True))
            if len(matches) >= limit:
                break

        return {
            "type": "memory_search",
            "ok": True,
            "ts_ms": ts_ms,
            "payload": {"query": query, "layer": layer_filter, "results": matches},
        }


__all__ = [
    "AgentStatusItem",
    "FORBIDDEN_SECRET_KEYS",
    "HandoffRequestItem",
    "MemorySkillItem",
    "PersonalOSRuntime",
    "REDACTED_VALUE",
    "SUBSYSTEM_MODULES",
    "ScheduledJobItem",
    "VaultRefItem",
    "redact_secret_text",
    "sanitize_payload",
]
