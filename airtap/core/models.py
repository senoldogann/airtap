"""Canonical Pydantic v2 data models for Airtap Core & Permissions Engine."""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


def now_ms() -> int:
    """Return current Unix epoch timestamp in milliseconds."""
    return int(time.time() * 1000)


def short_id(prefix: str) -> str:
    """Return a short prefixed unique identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


RiskLevel = Literal[0, 1, 2]

TaskStatus = Literal[
    "queued",
    "running",
    "paused_approval",
    "paused_handoff",
    "completed",
    "failed",
    "cancelled",
]

PermissionScope = Literal[
    "screen",
    "browser",
    "vault",
    "files",
    "shell",
    "payments",
    "calendar",
    "notifications",
]

PermissionAction = Literal["allow", "ask", "deny"]

PerformanceTier = Literal[
    "native_swift",
    "learned_workflow",
    "accessibility_api",
    "browser_dom",
    "llm_reflex",
    "complex_reasoning",
]


class TaskRecord(BaseModel):
    """Persistent unit of work managed by the Airtap Personal AI OS task queue."""

    task_id: str = Field(default_factory=lambda: short_id("tsk"))
    goal: str
    source: str = "user"
    status: TaskStatus = "queued"
    assigned_agent: str | None = None
    lane: str = "default"
    priority: int = 0
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str | None = None
    created_ms: int = Field(default_factory=now_ms)
    updated_ms: int = Field(default_factory=now_ms)
    started_ms: int | None = None
    finished_ms: int | None = None


class PermissionRule(BaseModel):
    """User-configurable permission rule evaluated by PermissionEngine."""

    rule_id: str = Field(default_factory=lambda: short_id("rule"))
    scope: PermissionScope
    pattern: str = "*"
    action: PermissionAction = "ask"
    require_biometric: bool = False
    description: str = ""
    enabled: bool = True


class PermissionDecision(BaseModel):
    """Deterministic authorization decision returned by PermissionEngine.evaluate."""

    allowed: bool
    requires_approval: bool
    require_biometric: bool = False
    risk: RiskLevel = 0
    reason: str = ""
    matched_rule_id: str | None = None


class CoreEvent(BaseModel):
    """Structured event published on AsyncEventBus and optionally persisted to SQLite."""

    event_id: str = Field(default_factory=lambda: short_id("evt"))
    event_type: str
    task_id: str | None = None
    ts_ms: int = Field(default_factory=now_ms)
    payload: dict[str, Any] = Field(default_factory=dict)


class LatencySample(BaseModel):
    """Single measured operation latency sample for PerformanceTracker."""

    tier: PerformanceTier
    operation: str
    latency_ms: float = Field(ge=0.0)
    success: bool = True
    ts_ms: int = Field(default_factory=now_ms)
