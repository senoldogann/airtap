"""Local performance telemetry tracker distinguishing measured latencies from engineering targets."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from pydantic import BaseModel

from airtap.core.models import LatencySample, PerformanceTier, now_ms

PERFORMANCE_TIERS: tuple[PerformanceTier, ...] = (
    "native_swift",
    "learned_workflow",
    "accessibility_api",
    "browser_dom",
    "llm_reflex",
    "complex_reasoning",
)

# Engineering latency budgets (targets only — never reported as measured results).
ENGINEERING_TARGET_P95_MS: dict[PerformanceTier, float] = {
    "native_swift": 50.0,
    "learned_workflow": 100.0,
    "accessibility_api": 150.0,
    "browser_dom": 250.0,
    "llm_reflex": 600.0,
    "complex_reasoning": 2500.0,
}


def compute_percentile(values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolation percentile (0..100) without external dependencies."""
    if not values:
        raise ValueError("values must be non-empty")
    if not (0.0 <= pct <= 100.0):
        raise ValueError("pct must be between 0 and 100")

    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])

    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    fraction = rank - low
    return float(ordered[low] + (ordered[high] - ordered[low]) * fraction)


class TierMetricsSummary(BaseModel):
    """Per-tier summary explicitly separating measured metrics from engineering targets."""

    tier: PerformanceTier
    count: int
    p50_ms: float | None
    p95_ms: float | None
    success_rate: float | None
    engineering_target_p95_ms: float
    meets_target: bool | None
    is_measured: bool


class PerformanceTracker:
    """Records local operation latencies per execution tier and computes measured percentiles."""

    def __init__(
        self,
        *,
        max_samples_per_tier: int = 1000,
        targets_p95_ms: dict[PerformanceTier, float] | None = None,
    ) -> None:
        if max_samples_per_tier <= 0:
            raise ValueError("max_samples_per_tier must be > 0")
        self._lock = threading.RLock()
        self._targets: dict[PerformanceTier, float] = dict(ENGINEERING_TARGET_P95_MS)
        if targets_p95_ms is not None:
            self._targets.update(targets_p95_ms)
        self._samples: dict[PerformanceTier, deque[LatencySample]] = {
            tier: deque(maxlen=max_samples_per_tier) for tier in PERFORMANCE_TIERS
        }

    def record(
        self,
        tier: PerformanceTier,
        operation: str,
        latency_ms: float,
        *,
        success: bool = True,
        ts_ms: int | None = None,
    ) -> LatencySample:
        """Record a measured operation latency sample for the specified tier."""
        sample = LatencySample(
            tier=tier,
            operation=operation,
            latency_ms=latency_ms,
            success=success,
            ts_ms=ts_ms if ts_ms is not None else now_ms(),
        )
        return self.record_sample(sample)

    def record_sample(self, sample: LatencySample) -> LatencySample:
        """Record a pre-constructed LatencySample."""
        with self._lock:
            self._samples[sample.tier].append(sample)
        return sample

    @contextmanager
    def measure(self, tier: PerformanceTier, operation: str) -> Iterator[None]:
        """Context manager that measures elapsed wall-clock time and records the sample."""
        start = time.perf_counter()
        success = True
        try:
            yield
        except Exception:
            success = False
            raise
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.record(tier, operation, elapsed_ms, success=success)

    def tier_summary(self, tier: PerformanceTier) -> TierMetricsSummary:
        """Compute measured p50/p95/success_rate alongside the separate engineering target."""
        with self._lock:
            items = list(self._samples[tier])
            target = self._targets[tier]

        count = len(items)
        if count == 0:
            return TierMetricsSummary(
                tier=tier,
                count=0,
                p50_ms=None,
                p95_ms=None,
                success_rate=None,
                engineering_target_p95_ms=target,
                meets_target=None,
                is_measured=False,
            )

        latencies = [s.latency_ms for s in items]
        p50 = round(compute_percentile(latencies, 50.0), 3)
        p95 = round(compute_percentile(latencies, 95.0), 3)
        successes = sum(1 for s in items if s.success)
        success_rate = round(successes / count, 4)

        return TierMetricsSummary(
            tier=tier,
            count=count,
            p50_ms=p50,
            p95_ms=p95,
            success_rate=success_rate,
            engineering_target_p95_ms=target,
            meets_target=p95 <= target,
            is_measured=True,
        )

    def snapshot(self) -> dict[PerformanceTier, TierMetricsSummary]:
        """Return measured summaries and engineering targets for all tiers."""
        return {tier: self.tier_summary(tier) for tier in PERFORMANCE_TIERS}

    def samples(self, tier: PerformanceTier | None = None) -> list[LatencySample]:
        """Return recorded samples, optionally scoped to a single tier."""
        with self._lock:
            if tier is not None:
                return list(self._samples[tier])
            out: list[LatencySample] = []
            for t in PERFORMANCE_TIERS:
                out.extend(self._samples[t])
            return out

    def reset(self, tier: PerformanceTier | None = None) -> None:
        """Clear recorded samples for one tier or all tiers."""
        with self._lock:
            if tier is not None:
                self._samples[tier].clear()
            else:
                for buf in self._samples.values():
                    buf.clear()
