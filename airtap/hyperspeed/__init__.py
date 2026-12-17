"""Airtap HyperSpeed Engine: deterministic local routing, verified workflow cache, and tiered dispatch."""

from airtap.hyperspeed.dispatcher import (
    TIER_TARGET_SPECS,
    DispatchDecision,
    ExecutionTier,
    HyperSpeedDispatcher,
    TierTargetSpec,
)
from airtap.hyperspeed.local_router import (
    LocalCommandRouter,
    LocalRouteMatch,
    is_destructive_or_unsafe,
    is_multi_clause,
    normalize_text,
    route_local,
    strip_turkish_app_suffix,
)
from airtap.hyperspeed.workflow_cache import (
    VerifiedWorkflowCache,
    WorkflowMatch,
    WorkflowRecord,
)

__all__ = [
    "TIER_TARGET_SPECS",
    "DispatchDecision",
    "ExecutionTier",
    "HyperSpeedDispatcher",
    "LocalCommandRouter",
    "LocalRouteMatch",
    "TierTargetSpec",
    "VerifiedWorkflowCache",
    "WorkflowMatch",
    "WorkflowRecord",
    "is_destructive_or_unsafe",
    "is_multi_clause",
    "normalize_text",
    "route_local",
    "strip_turkish_app_suffix",
]
