"""SQLite-backed cache of verified, parameterized deterministic workflows.

Dynamic workflows stored here are strictly kept OUT of ``prompt_cache.py``
Zone A so frozen prompt prefixes remain 100% cache-stable. Workflows that fail
consecutively are automatically demoted (``verified=False``) so stale UI
automations safely fall back to the LLM Planner.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from airtap.hyperspeed.local_router import normalize_text
from airtap.models import MacroPlan, MacroStep, now_ms

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS verified_workflows (
    workflow_id TEXT PRIMARY KEY,
    trigger_patterns TEXT NOT NULL,
    app_context TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL,
    param_schema TEXT NOT NULL DEFAULT '{}',
    verified INTEGER NOT NULL DEFAULT 0,
    hit_count INTEGER NOT NULL DEFAULT 0,
    avg_latency_ms REAL NOT NULL DEFAULT 0.0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    updated_ms INTEGER NOT NULL
)
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_verified_workflows_lookup
ON verified_workflows (verified, app_context)
"""


@dataclass(frozen=True)
class WorkflowRecord:
    """Persistent representation of a cached deterministic workflow."""

    workflow_id: str
    trigger_patterns: list[str]
    app_context: str
    steps_json: str
    param_schema: dict[str, Any]
    verified: bool
    hit_count: int
    avg_latency_ms: float
    failure_count: int
    consecutive_failures: int
    updated_ms: int


@dataclass(frozen=True)
class WorkflowMatch:
    """Matched verified workflow with substituted parameters and executable MacroPlan."""

    workflow_id: str
    plan: MacroPlan
    params: dict[str, str]
    matched_pattern: str
    app_context: str
    confidence: float
    latency_ms: float


def _compile_template_pattern(pattern: str) -> tuple[re.Pattern[str], list[str]] | None:
    """Compile a template like ``fatura indir {ay}`` into an anchored regex and param list."""
    normalized = normalize_text(pattern)
    placeholders = _PLACEHOLDER_RE.findall(normalized)
    if not placeholders:
        return None

    parts: list[str] = []
    last_idx = 0
    seen: set[str] = set()
    for match in _PLACEHOLDER_RE.finditer(normalized):
        literal = normalized[last_idx : match.start()]
        parts.append(re.escape(literal))
        name = match.group(1)
        if name in seen:
            parts.append(rf"(?P={name})")
        else:
            seen.add(name)
            parts.append(rf"(?P<{name}>.+?)")
        last_idx = match.end()
    parts.append(re.escape(normalized[last_idx:]))
    compiled = re.compile("^" + "".join(parts) + "$", re.IGNORECASE)
    return compiled, list(dict.fromkeys(placeholders))


def _substitute_placeholders(value: Any, params: dict[str, str]) -> Any:
    """Recursively substitute ``{param}`` placeholders in step JSON structures."""
    if isinstance(value, str):
        return _PLACEHOLDER_RE.sub(lambda m: params.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_substitute_placeholders(item, params) for item in value]
    if isinstance(value, dict):
        return {k: _substitute_placeholders(v, params) for k, v in value.items()}
    return value


def _derive_workflow_id(trigger_patterns: list[str], app_context: str) -> str:
    payload = json.dumps(
        {"patterns": [normalize_text(p) for p in trigger_patterns], "app_context": app_context.strip().lower()},
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"wf_{digest}"


class VerifiedWorkflowCache:
    """SQLite-backed store of user/verifier-approved deterministic workflows."""

    def __init__(self, db_path: str | Path = ":memory:", max_consecutive_failures: int = 2) -> None:
        if max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures must be >= 1")
        self.db_path = str(db_path)
        self.max_consecutive_failures = max_consecutive_failures
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(_CREATE_TABLE_SQL)
            self._conn.execute(_CREATE_INDEX_SQL)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> VerifiedWorkflowCache:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def _row_to_record(self, row: sqlite3.Row) -> WorkflowRecord:
        return WorkflowRecord(
            workflow_id=str(row["workflow_id"]),
            trigger_patterns=list(json.loads(str(row["trigger_patterns"]))),
            app_context=str(row["app_context"]),
            steps_json=str(row["steps_json"]),
            param_schema=dict(json.loads(str(row["param_schema"]))),
            verified=bool(row["verified"]),
            hit_count=int(row["hit_count"]),
            avg_latency_ms=float(row["avg_latency_ms"]),
            failure_count=int(row["failure_count"]),
            consecutive_failures=int(row["consecutive_failures"]),
            updated_ms=int(row["updated_ms"]),
        )

    def register_workflow(
        self,
        trigger_patterns: list[str],
        steps: list[MacroStep] | list[dict[str, Any]],
        *,
        workflow_id: str | None = None,
        app_context: str = "",
        param_schema: dict[str, Any] | None = None,
        verified: bool = True,
    ) -> WorkflowRecord:
        """Register or update a workflow in SQLite."""
        cleaned_patterns = [p.strip() for p in trigger_patterns if p.strip()]
        if not cleaned_patterns:
            raise ValueError("trigger_patterns must contain at least one non-empty pattern")
        if not steps:
            raise ValueError("steps must contain at least one MacroStep")

        serialized_steps: list[dict[str, Any]] = []
        for step in steps:
            if isinstance(step, MacroStep):
                serialized_steps.append(step.model_dump(mode="json"))
            else:
                validated = MacroStep.model_validate(step)
                serialized_steps.append(validated.model_dump(mode="json"))

        wf_id = workflow_id or _derive_workflow_id(cleaned_patterns, app_context)
        steps_json = json.dumps(serialized_steps, ensure_ascii=False)
        schema_json = json.dumps(param_schema or {}, ensure_ascii=False)
        patterns_json = json.dumps(cleaned_patterns, ensure_ascii=False)
        ts = now_ms()

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO verified_workflows (
                    workflow_id, trigger_patterns, app_context, steps_json,
                    param_schema, verified, hit_count, avg_latency_ms,
                    failure_count, consecutive_failures, updated_ms
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0.0, 0, 0, ?)
                ON CONFLICT(workflow_id) DO UPDATE SET
                    trigger_patterns = excluded.trigger_patterns,
                    app_context = excluded.app_context,
                    steps_json = excluded.steps_json,
                    param_schema = excluded.param_schema,
                    verified = excluded.verified,
                    consecutive_failures = 0,
                    updated_ms = excluded.updated_ms
                """,
                (wf_id, patterns_json, app_context.strip(), steps_json, schema_json, int(verified), ts),
            )

        record = self.get_workflow(wf_id)
        if record is None:
            raise RuntimeError(f"Failed to read back workflow {wf_id}")
        return record

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        cur = self._conn.execute(
            "SELECT * FROM verified_workflows WHERE workflow_id = ?",
            (workflow_id,),
        )
        row = cur.fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_workflows(self, *, verified_only: bool = False) -> list[WorkflowRecord]:
        if verified_only:
            cur = self._conn.execute("SELECT * FROM verified_workflows WHERE verified = 1 ORDER BY updated_ms DESC")
        else:
            cur = self._conn.execute("SELECT * FROM verified_workflows ORDER BY updated_ms DESC")
        return [self._row_to_record(row) for row in cur.fetchall()]

    def invalidate_workflow(self, workflow_id: str) -> bool:
        """Mark a workflow as unverified so it no longer fast-matches."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE verified_workflows SET verified = 0, updated_ms = ? WHERE workflow_id = ?",
                (now_ms(), workflow_id),
            )
        return cur.rowcount > 0

    def match(self, goal: str, app_context: str = "") -> WorkflowMatch | None:
        """Find the best verified workflow matching ``goal`` and ``app_context``.

        Matching priority:
        1. App-context-specific workflows before global (``app_context == ''``) workflows.
        2. Exact normalized trigger match (confidence 1.0) before parameterized template match (confidence 0.95).
        """
        start_ns = time.perf_counter_ns()
        normalized_goal = normalize_text(goal)
        if not normalized_goal:
            return None

        target_app = app_context.strip().lower()
        cur = self._conn.execute(
            """
            SELECT * FROM verified_workflows
            WHERE verified = 1
              AND (LOWER(app_context) = ? OR app_context = '')
            ORDER BY
                CASE WHEN LOWER(app_context) = ? AND app_context != '' THEN 0 ELSE 1 END,
                hit_count DESC,
                updated_ms DESC
            """,
            (target_app, target_app),
        )
        candidates = [self._row_to_record(row) for row in cur.fetchall()]
        if not candidates:
            return None

        # Pass 1: Exact normalized match.
        for record in candidates:
            for pattern in record.trigger_patterns:
                if _PLACEHOLDER_RE.search(pattern):
                    continue
                if normalize_text(pattern) == normalized_goal:
                    return self._materialize_match(
                        record=record,
                        goal=goal,
                        params={},
                        matched_pattern=pattern,
                        confidence=1.0,
                        start_ns=start_ns,
                    )

        # Pass 2: Parameterized template match (e.g. "fatura indir {ay}").
        for record in candidates:
            for pattern in record.trigger_patterns:
                compiled_info = _compile_template_pattern(pattern)
                if compiled_info is None:
                    continue
                regex, param_names = compiled_info
                m = regex.match(normalized_goal)
                if m is None:
                    continue
                extracted = {name: m.group(name).strip() for name in param_names}
                if any(not val for val in extracted.values()):
                    continue
                # Ensure all keys declared in param_schema are satisfied.
                if record.param_schema and not set(record.param_schema.keys()).issubset(extracted.keys()):
                    continue
                return self._materialize_match(
                    record=record,
                    goal=goal,
                    params=extracted,
                    matched_pattern=pattern,
                    confidence=0.95,
                    start_ns=start_ns,
                )

        return None

    def _materialize_match(
        self,
        *,
        record: WorkflowRecord,
        goal: str,
        params: dict[str, str],
        matched_pattern: str,
        confidence: float,
        start_ns: int,
    ) -> WorkflowMatch:
        raw_steps = json.loads(record.steps_json)
        rendered_dicts = _substitute_placeholders(raw_steps, params)
        rendered_steps = [MacroStep.model_validate(item) for item in rendered_dicts]
        latency_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        plan = MacroPlan(
            goal=goal,
            summary=f"Verified workflow {record.workflow_id}",
            lane="macro_plan",
            steps=rendered_steps,
            model=f"workflow_cache:{record.workflow_id}",
            latency_ms=max(0, int(round(latency_ms))),
        )
        return WorkflowMatch(
            workflow_id=record.workflow_id,
            plan=plan,
            params=params,
            matched_pattern=matched_pattern,
            app_context=record.app_context,
            confidence=confidence,
            latency_ms=latency_ms,
        )

    def record_outcome(self, workflow_id: str, success: bool, latency_ms: float) -> WorkflowRecord | None:
        """Record execution outcome and auto-demote workflows on consecutive failures."""
        record = self.get_workflow(workflow_id)
        if record is None:
            return None

        ts = now_ms()
        if success:
            new_hits = record.hit_count + 1
            new_avg = ((record.avg_latency_ms * record.hit_count) + max(0.0, latency_ms)) / new_hits
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE verified_workflows
                    SET hit_count = ?,
                        avg_latency_ms = ?,
                        consecutive_failures = 0,
                        updated_ms = ?
                    WHERE workflow_id = ?
                    """,
                    (new_hits, round(new_avg, 3), ts, workflow_id),
                )
        else:
            new_failures = record.failure_count + 1
            new_consecutive = record.consecutive_failures + 1
            new_verified = 0 if new_consecutive >= self.max_consecutive_failures else int(record.verified)
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE verified_workflows
                    SET failure_count = ?,
                        consecutive_failures = ?,
                        verified = ?,
                        updated_ms = ?
                    WHERE workflow_id = ?
                    """,
                    (new_failures, new_consecutive, new_verified, ts, workflow_id),
                )

        return self.get_workflow(workflow_id)
