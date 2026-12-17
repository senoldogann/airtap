"""Persistent SQLite-backed scheduler store, async runner, and calendar/reminder bridge."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

from airtap.scheduler.cron import next_run_after, validate_cron

DEFAULT_DB_PATH = Path.home() / ".airtap" / "airtap.db"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _resolve_timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {timezone_name!r}") from exc


def compute_next_run_ms(cron_expr: str, timezone_name: str = "UTC", *, after_ms: int | None = None) -> int:
    """Compute the next scheduled UTC epoch millisecond timestamp for ``cron_expr``."""
    tz = _resolve_timezone(timezone_name)
    base_ms = _now_ms() if after_ms is None else after_ms
    base_dt = datetime.fromtimestamp(base_ms / 1000.0, tz=UTC).astimezone(tz)
    next_dt = next_run_after(cron_expr, base_dt)
    return int(next_dt.astimezone(UTC).timestamp() * 1000)


class ScheduledJob(BaseModel):
    """Persistent scheduled job definition and execution state."""

    job_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    title: str
    goal: str
    cron_expr: str
    timezone: str = "UTC"
    enabled: bool = True
    require_online_mac: bool = True
    cloud_worker_eligible: bool = False
    next_run_ms: int | None = None
    last_run_ms: int | None = None
    last_status: str | None = None
    run_count: int = Field(default=0, ge=0)

    @field_validator("cron_expr")
    @classmethod
    def _check_cron_expr(cls, value: str) -> str:
        validate_cron(value)
        return value.strip()

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        _resolve_timezone(value)
        return value


class JobRunRecord(BaseModel):
    """Single historical execution record for a ScheduledJob."""

    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    job_id: str
    started_ms: int
    finished_ms: int | None = None
    status: str = "running"
    summary: str = ""
    error: str | None = None


class CalendarReminderBridge(ABC):
    """Abstract interface for macOS EventKit / UserNotifications integration."""

    @abstractmethod
    async def sync_job_reminder(self, job: ScheduledJob) -> str | None:
        """Create or update a native calendar/reminder entry for a scheduled job."""

    @abstractmethod
    async def remove_job_reminder(self, job_id: str) -> None:
        """Remove any native calendar/reminder entry associated with ``job_id``."""

    @abstractmethod
    async def notify_job_result(self, job: ScheduledJob, status: str, summary: str) -> None:
        """Deliver a user notification summarizing a completed job run."""


class NoopCalendarReminderBridge(CalendarReminderBridge):
    """Linux-safe no-op implementation of CalendarReminderBridge."""

    async def sync_job_reminder(self, job: ScheduledJob) -> str | None:
        return None

    async def remove_job_reminder(self, job_id: str) -> None:
        return None

    async def notify_job_result(self, job: ScheduledJob, status: str, summary: str) -> None:
        return None


class RecordingCalendarReminderBridge(CalendarReminderBridge):
    """In-memory mock bridge useful for tests and headless verification."""

    def __init__(self) -> None:
        self.synced_jobs: dict[str, ScheduledJob] = {}
        self.removed_job_ids: list[str] = []
        self.notifications: list[dict[str, Any]] = []

    async def sync_job_reminder(self, job: ScheduledJob) -> str | None:
        self.synced_jobs[job.job_id] = job
        return f"reminder:{job.job_id}"

    async def remove_job_reminder(self, job_id: str) -> None:
        self.synced_jobs.pop(job_id, None)
        self.removed_job_ids.append(job_id)

    async def notify_job_result(self, job: ScheduledJob, status: str, summary: str) -> None:
        self.notifications.append(
            {
                "job_id": job.job_id,
                "title": job.title,
                "status": status,
                "summary": summary,
            }
        )


def _prepare_db_path(db_path: str | Path) -> str:
    path_str = str(db_path)
    if path_str == ":memory:":
        return path_str
    path = Path(path_str).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    return str(path)


def _enforce_file_mode(db_path: str) -> None:
    if db_path == ":memory:":
        return
    with contextlib.suppress(OSError):
        os.chmod(db_path, 0o600)


class SQLiteSchedulerStore:
    """SQLite WAL store for persistent scheduled jobs, run history, and crash recovery."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved = _prepare_db_path(DEFAULT_DB_PATH if db_path is None else db_path)
        self.db_path = resolved
        self._conn = sqlite3.connect(resolved, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._init_schema()
        _enforce_file_mode(resolved)

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_jobs (
                    job_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    cron_expr TEXT NOT NULL,
                    timezone TEXT NOT NULL DEFAULT 'UTC',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    require_online_mac INTEGER NOT NULL DEFAULT 1,
                    cloud_worker_eligible INTEGER NOT NULL DEFAULT 0,
                    next_run_ms INTEGER,
                    last_run_ms INTEGER,
                    last_status TEXT,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    created_ms INTEGER NOT NULL,
                    updated_ms INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_scheduled_jobs_due
                ON scheduled_jobs (enabled, next_run_ms)
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_job_runs (
                    run_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    started_ms INTEGER NOT NULL,
                    finished_ms INTEGER,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    error TEXT,
                    FOREIGN KEY (job_id) REFERENCES scheduled_jobs(job_id) ON DELETE CASCADE
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_scheduled_job_runs_job
                ON scheduled_job_runs (job_id, started_ms DESC)
                """
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SQLiteSchedulerStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> ScheduledJob:
        return ScheduledJob(
            job_id=str(row["job_id"]),
            title=str(row["title"]),
            goal=str(row["goal"]),
            cron_expr=str(row["cron_expr"]),
            timezone=str(row["timezone"]),
            enabled=bool(row["enabled"]),
            require_online_mac=bool(row["require_online_mac"]),
            cloud_worker_eligible=bool(row["cloud_worker_eligible"]),
            next_run_ms=None if row["next_run_ms"] is None else int(row["next_run_ms"]),
            last_run_ms=None if row["last_run_ms"] is None else int(row["last_run_ms"]),
            last_status=None if row["last_status"] is None else str(row["last_status"]),
            run_count=int(row["run_count"]),
        )

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> JobRunRecord:
        return JobRunRecord(
            run_id=str(row["run_id"]),
            job_id=str(row["job_id"]),
            started_ms=int(row["started_ms"]),
            finished_ms=None if row["finished_ms"] is None else int(row["finished_ms"]),
            status=str(row["status"]),
            summary=str(row["summary"]),
            error=None if row["error"] is None else str(row["error"]),
        )

    def upsert_job(self, job: ScheduledJob, *, now_ms: int | None = None) -> ScheduledJob:
        """Insert or update a scheduled job, computing ``next_run_ms`` when enabled and unset."""
        ts = _now_ms() if now_ms is None else now_ms
        next_run_ms = job.next_run_ms
        if job.enabled and next_run_ms is None:
            next_run_ms = compute_next_run_ms(job.cron_expr, job.timezone, after_ms=ts)
        updated = job.model_copy(update={"next_run_ms": next_run_ms})

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO scheduled_jobs (
                    job_id, title, goal, cron_expr, timezone, enabled,
                    require_online_mac, cloud_worker_eligible,
                    next_run_ms, last_run_ms, last_status, run_count,
                    created_ms, updated_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    title = excluded.title,
                    goal = excluded.goal,
                    cron_expr = excluded.cron_expr,
                    timezone = excluded.timezone,
                    enabled = excluded.enabled,
                    require_online_mac = excluded.require_online_mac,
                    cloud_worker_eligible = excluded.cloud_worker_eligible,
                    next_run_ms = excluded.next_run_ms,
                    last_run_ms = excluded.last_run_ms,
                    last_status = excluded.last_status,
                    run_count = excluded.run_count,
                    updated_ms = excluded.updated_ms
                """,
                (
                    updated.job_id,
                    updated.title,
                    updated.goal,
                    updated.cron_expr,
                    updated.timezone,
                    int(updated.enabled),
                    int(updated.require_online_mac),
                    int(updated.cloud_worker_eligible),
                    updated.next_run_ms,
                    updated.last_run_ms,
                    updated.last_status,
                    updated.run_count,
                    ts,
                    ts,
                ),
            )
        return updated

    def get_job(self, job_id: str) -> ScheduledJob | None:
        row = self._conn.execute("SELECT * FROM scheduled_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return None if row is None else self._row_to_job(row)

    def list_jobs(self, *, enabled_only: bool = False) -> list[ScheduledJob]:
        if enabled_only:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_jobs WHERE enabled = 1 ORDER BY COALESCE(next_run_ms, 0) ASC, job_id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_jobs ORDER BY COALESCE(next_run_ms, 0) ASC, job_id ASC"
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def delete_job(self, job_id: str) -> bool:
        with self._conn:
            cursor = self._conn.execute("DELETE FROM scheduled_jobs WHERE job_id = ?", (job_id,))
        return cursor.rowcount > 0

    def set_enabled(self, job_id: str, enabled: bool, *, now_ms: int | None = None) -> ScheduledJob | None:
        job = self.get_job(job_id)
        if job is None:
            return None
        ts = _now_ms() if now_ms is None else now_ms
        next_run_ms = job.next_run_ms
        if enabled and next_run_ms is None:
            next_run_ms = compute_next_run_ms(job.cron_expr, job.timezone, after_ms=ts)
        updated = job.model_copy(update={"enabled": enabled, "next_run_ms": next_run_ms})
        return self.upsert_job(updated, now_ms=ts)

    def get_due_jobs(self, now_ms: int | None = None) -> list[ScheduledJob]:
        """Return enabled jobs whose ``next_run_ms <= now_ms``, ordered oldest-due first."""
        ts = _now_ms() if now_ms is None else now_ms
        rows = self._conn.execute(
            """
            SELECT * FROM scheduled_jobs
            WHERE enabled = 1 AND next_run_ms IS NOT NULL AND next_run_ms <= ?
            ORDER BY next_run_ms ASC, job_id ASC
            """,
            (ts,),
        ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def record_run_start(self, job_id: str, *, started_ms: int | None = None) -> JobRunRecord:
        ts = _now_ms() if started_ms is None else started_ms
        record = JobRunRecord(job_id=job_id, started_ms=ts, status="running")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO scheduled_job_runs (run_id, job_id, started_ms, finished_ms, status, summary, error)
                VALUES (?, ?, ?, NULL, ?, '', NULL)
                """,
                (record.run_id, record.job_id, record.started_ms, record.status),
            )
        return record

    def record_run_finish(
        self,
        run_id: str,
        *,
        status: str,
        finished_ms: int | None = None,
        summary: str = "",
        error: str | None = None,
        next_run_ms: int | None = None,
    ) -> ScheduledJob | None:
        """Finalize a run record and advance the parent job's status, run_count, and next_run_ms."""
        ts = _now_ms() if finished_ms is None else finished_ms
        row = self._conn.execute("SELECT job_id FROM scheduled_job_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        job_id = str(row["job_id"])

        with self._conn:
            self._conn.execute(
                """
                UPDATE scheduled_job_runs
                SET finished_ms = ?, status = ?, summary = ?, error = ?
                WHERE run_id = ?
                """,
                (ts, status, summary, error, run_id),
            )
            self._conn.execute(
                """
                UPDATE scheduled_jobs
                SET last_run_ms = ?,
                    last_status = ?,
                    run_count = run_count + 1,
                    next_run_ms = COALESCE(?, next_run_ms),
                    updated_ms = ?
                WHERE job_id = ?
                """,
                (ts, status, next_run_ms, ts, job_id),
            )
        return self.get_job(job_id)

    def list_runs(self, job_id: str | None = None, *, limit: int = 50) -> list[JobRunRecord]:
        if job_id is None:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_job_runs ORDER BY started_ms DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_job_runs WHERE job_id = ? ORDER BY started_ms DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def recover_interrupted_runs(self, *, now_ms: int | None = None) -> int:
        """Mark any leftover 'running' executions from a previous crash as 'interrupted'."""
        ts = _now_ms() if now_ms is None else now_ms
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE scheduled_job_runs
                SET status = 'interrupted',
                    finished_ms = ?,
                    error = COALESCE(error, 'Process restarted while job was running')
                WHERE status = 'running'
                """,
                (ts,),
            )
        return cursor.rowcount


DispatchGoalCallback = Callable[[ScheduledJob], Awaitable[str | None]]


class SchedulerRunner:
    """Async scheduler loop that checks due jobs, dispatches them, and updates persistence."""

    def __init__(
        self,
        store: SQLiteSchedulerStore,
        dispatch_goal: DispatchGoalCallback,
        *,
        poll_interval_s: float = 1.0,
        bridge: CalendarReminderBridge | None = None,
        mac_online: Callable[[], bool] | None = None,
    ) -> None:
        self.store = store
        self.dispatch_goal = dispatch_goal
        self.poll_interval_s = poll_interval_s
        self.bridge: CalendarReminderBridge = NoopCalendarReminderBridge() if bridge is None else bridge
        self._mac_online = (lambda: True) if mac_online is None else mac_online
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def register_job(self, job: ScheduledJob, *, now_ms: int | None = None) -> ScheduledJob:
        """Persist a job and synchronize it with the CalendarReminderBridge."""
        saved = self.store.upsert_job(job, now_ms=now_ms)
        await self.bridge.sync_job_reminder(saved)
        return saved

    async def unregister_job(self, job_id: str) -> bool:
        """Delete a job from persistence and remove its native reminder."""
        deleted = self.store.delete_job(job_id)
        if deleted:
            await self.bridge.remove_job_reminder(job_id)
        return deleted

    async def tick(self, *, now_ms: int | None = None) -> list[JobRunRecord]:
        """Evaluate and dispatch all due jobs once."""
        ts = _now_ms() if now_ms is None else now_ms
        due_jobs = self.store.get_due_jobs(ts)
        completed_runs: list[JobRunRecord] = []

        for job in due_jobs:
            if job.require_online_mac and not self._mac_online() and not job.cloud_worker_eligible:
                continue

            run = self.store.record_run_start(job.job_id, started_ms=ts)
            status = "succeeded"
            summary = ""
            error: str | None = None

            try:
                result = await self.dispatch_goal(job)
                summary = "" if result is None else str(result)
            except Exception as exc:
                status = "failed"
                error = str(exc)
                summary = f"Job failed: {exc}"

            finished_ms = ts if now_ms is not None else _now_ms()
            next_run_ms = compute_next_run_ms(job.cron_expr, job.timezone, after_ms=finished_ms)
            updated_job = self.store.record_run_finish(
                run.run_id,
                status=status,
                finished_ms=finished_ms,
                summary=summary,
                error=error,
                next_run_ms=next_run_ms,
            )
            finished_record = JobRunRecord(
                run_id=run.run_id,
                job_id=job.job_id,
                started_ms=run.started_ms,
                finished_ms=finished_ms,
                status=status,
                summary=summary,
                error=error,
            )
            completed_runs.append(finished_record)

            if updated_job is not None:
                await self.bridge.notify_job_result(updated_job, status, summary)

        return completed_runs

    async def _run_loop(self) -> None:
        self.store.recover_interrupted_runs()
        while not self._stop_event.is_set():
            await self.tick()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_s)

    async def start(self) -> None:
        """Start the background scheduler polling task."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="airtap-scheduler-runner")

    async def stop(self) -> None:
        """Stop the background scheduler polling task cleanly."""
        self._stop_event.set()
        if self._task is not None:
            await self._task
            self._task = None
