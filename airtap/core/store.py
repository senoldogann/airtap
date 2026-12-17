"""SQLite-backed task queue and event log with WAL mode and POSIX 0o600 permissions."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
from pathlib import Path
from typing import Any, Literal

from airtap.core.models import CoreEvent, TaskRecord, TaskStatus, now_ms

DEFAULT_DB_PATH: Path = Path.home() / ".airtap" / "airtap.db"

TERMINAL_TASK_STATUSES: frozenset[TaskStatus] = frozenset({"completed", "failed", "cancelled"})

VALID_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    "queued": frozenset({"running", "cancelled", "failed"}),
    "running": frozenset({"paused_approval", "paused_handoff", "completed", "failed", "cancelled", "queued"}),
    "paused_approval": frozenset({"running", "cancelled", "failed", "queued"}),
    "paused_handoff": frozenset({"running", "cancelled", "failed", "queued"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    assigned_agent TEXT,
    lane TEXT NOT NULL,
    priority INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    result_json TEXT,
    error TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    started_ms INTEGER,
    finished_ms INTEGER
);

CREATE INDEX IF NOT EXISTS idx_tasks_queue
    ON tasks (status, priority DESC, created_ms ASC);

CREATE INDEX IF NOT EXISTS idx_tasks_lane_status
    ON tasks (lane, status);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    event_type TEXT NOT NULL,
    task_id TEXT,
    ts_ms INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_task_seq
    ON events (task_id, seq);

CREATE INDEX IF NOT EXISTS idx_events_type_seq
    ON events (event_type, seq);
"""


def _enforce_posix_owner_rw(path: Path) -> None:
    """Enforce 0o600 permissions on POSIX filesystems when the path exists."""
    if os.name != "posix" or not path.exists():
        return
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


class SQLiteTaskStore:
    """Durable SQLite task queue and event journal using WAL mode."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        if db_path is None:
            self._is_memory = False
            self._db_path: Path | None = DEFAULT_DB_PATH
            connect_target = str(DEFAULT_DB_PATH)
        elif str(db_path) == ":memory:":
            self._is_memory = True
            self._db_path = None
            connect_target = ":memory:"
        else:
            self._is_memory = False
            self._db_path = Path(db_path).expanduser()
            connect_target = str(self._db_path)

        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(connect_target, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._initialize()

    @property
    def db_path(self) -> Path | None:
        """Return the file path for file-backed stores, or None for in-memory stores."""
        return self._db_path

    def _initialize(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_SCHEMA_SQL)
            if self._db_path is not None:
                _enforce_posix_owner_rw(self._db_path)
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(f"{self._db_path}{suffix}")
                    _enforce_posix_owner_rw(sidecar)

    def journal_mode(self) -> str:
        """Return the active SQLite journal_mode (lowercase)."""
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row is not None else ""

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SQLiteTaskStore:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> TaskRecord:
        payload_raw = row["payload_json"]
        result_raw = row["result_json"]
        return TaskRecord(
            task_id=row["task_id"],
            goal=row["goal"],
            source=row["source"],
            status=row["status"],
            assigned_agent=row["assigned_agent"],
            lane=row["lane"],
            priority=row["priority"],
            payload=json.loads(payload_raw) if payload_raw else {},
            result=json.loads(result_raw) if result_raw is not None else None,
            error=row["error"],
            created_ms=row["created_ms"],
            updated_ms=row["updated_ms"],
            started_ms=row["started_ms"],
            finished_ms=row["finished_ms"],
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> CoreEvent:
        payload_raw = row["payload_json"]
        return CoreEvent(
            event_id=row["event_id"],
            event_type=row["event_type"],
            task_id=row["task_id"],
            ts_ms=row["ts_ms"],
            payload=json.loads(payload_raw) if payload_raw else {},
        )

    def enqueue(self, task: TaskRecord) -> TaskRecord:
        """Insert a new task into the persistent store."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    task_id, goal, source, status, assigned_agent, lane, priority,
                    payload_json, result_json, error, created_ms, updated_ms, started_ms, finished_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.goal,
                    task.source,
                    task.status,
                    task.assigned_agent,
                    task.lane,
                    task.priority,
                    json.dumps(task.payload),
                    json.dumps(task.result) if task.result is not None else None,
                    task.error,
                    task.created_ms,
                    task.updated_ms,
                    task.started_ms,
                    task.finished_ms,
                ),
            )
            return task.model_copy(deep=True)

    def get(self, task_id: str) -> TaskRecord | None:
        """Fetch a single task by task_id, or None if not found."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            return self._row_to_task(row) if row is not None else None

    def list_tasks(
        self,
        *,
        status: TaskStatus | None = None,
        lane: str | None = None,
        assigned_agent: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[TaskRecord]:
        """List tasks with optional status, lane, and assigned_agent filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if lane is not None:
            clauses.append("lane = ?")
            params.append(lane)
        if assigned_agent is not None:
            clauses.append("assigned_agent = ?")
            params.append(assigned_agent)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM tasks {where} ORDER BY priority DESC, created_ms DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_task(row) for row in rows]

    def transition_status(
        self,
        task_id: str,
        new_status: TaskStatus,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        assigned_agent: str | None = None,
    ) -> TaskRecord:
        """Validate and apply a status transition for an existing task."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Task not found: {task_id}")

                current = self._row_to_task(row)
                if new_status != current.status and new_status not in VALID_TASK_TRANSITIONS[current.status]:
                    raise ValueError(f"Invalid task transition: {current.status} -> {new_status}")

                ts = now_ms()
                started_ms = current.started_ms
                finished_ms = current.finished_ms
                if new_status == "running" and started_ms is None:
                    started_ms = ts
                if new_status in TERMINAL_TASK_STATUSES:
                    finished_ms = ts

                next_result = result if result is not None else current.result
                next_error = error if error is not None else current.error
                next_agent = assigned_agent if assigned_agent is not None else current.assigned_agent

                self._conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, assigned_agent = ?, result_json = ?, error = ?,
                        updated_ms = ?, started_ms = ?, finished_ms = ?
                    WHERE task_id = ?
                    """,
                    (
                        new_status,
                        next_agent,
                        json.dumps(next_result) if next_result is not None else None,
                        next_error,
                        ts,
                        started_ms,
                        finished_ms,
                        task_id,
                    ),
                )
                updated_row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                self._conn.execute("COMMIT")
                assert updated_row is not None
                return self._row_to_task(updated_row)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def claim_next_queued(
        self,
        *,
        assigned_agent: str | None = None,
        lane: str | None = None,
    ) -> TaskRecord | None:
        """Atomically claim the highest-priority oldest queued task and mark it running."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if lane is not None:
                    row = self._conn.execute(
                        """
                        SELECT * FROM tasks
                        WHERE status = 'queued' AND lane = ?
                        ORDER BY priority DESC, created_ms ASC, rowid ASC
                        LIMIT 1
                        """,
                        (lane,),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        """
                        SELECT * FROM tasks
                        WHERE status = 'queued'
                        ORDER BY priority DESC, created_ms ASC, rowid ASC
                        LIMIT 1
                        """
                    ).fetchone()

                if row is None:
                    self._conn.execute("COMMIT")
                    return None

                task = self._row_to_task(row)
                ts = now_ms()
                next_agent = assigned_agent if assigned_agent is not None else task.assigned_agent
                started_ms = task.started_ms if task.started_ms is not None else ts

                self._conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'running', assigned_agent = ?, updated_ms = ?, started_ms = ?
                    WHERE task_id = ?
                    """,
                    (next_agent, ts, started_ms, task.task_id),
                )
                claimed_row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task.task_id,)).fetchone()
                self._conn.execute("COMMIT")
                assert claimed_row is not None
                return self._row_to_task(claimed_row)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def recover_interrupted(
        self,
        *,
        mark_as: Literal["queued", "failed"] = "queued",
        reason: str = "Recovered after unexpected process restart",
    ) -> list[TaskRecord]:
        """Transition stale 'running' tasks to 'queued' or 'failed' on process restart."""
        if mark_as not in ("queued", "failed"):
            raise ValueError(f"mark_as must be 'queued' or 'failed', got: {mark_as}")

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = 'running' ORDER BY created_ms ASC, rowid ASC"
                ).fetchall()
                if not rows:
                    self._conn.execute("COMMIT")
                    return []

                ts = now_ms()
                recovered: list[TaskRecord] = []
                for row in rows:
                    task_id = str(row["task_id"])
                    if mark_as == "failed":
                        self._conn.execute(
                            """
                            UPDATE tasks
                            SET status = 'failed', error = ?, updated_ms = ?, finished_ms = ?
                            WHERE task_id = ?
                            """,
                            (reason, ts, ts, task_id),
                        )
                    else:
                        self._conn.execute(
                            """
                            UPDATE tasks
                            SET status = 'queued', updated_ms = ?, started_ms = NULL
                            WHERE task_id = ?
                            """,
                            (ts, task_id),
                        )
                    updated = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                    if updated is not None:
                        recovered.append(self._row_to_task(updated))

                self._conn.execute("COMMIT")
                return recovered
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def append_event(self, event: CoreEvent) -> CoreEvent:
        """Append a CoreEvent to the persistent event log."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO events (event_id, event_type, task_id, ts_ms, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.event_type,
                    event.task_id,
                    event.ts_ms,
                    json.dumps(event.payload),
                ),
            )
            return event.model_copy(deep=True)

    def list_events(
        self,
        *,
        task_id: str | None = None,
        event_type: str | None = None,
        since_ms: int | None = None,
        limit: int = 100,
    ) -> list[CoreEvent]:
        """List persisted events in chronological order with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if event_type is not None:
            clauses.append("event_type = ?")
            params.append(event_type)
        if since_ms is not None:
            clauses.append("ts_ms >= ?")
            params.append(since_ms)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM events {where} ORDER BY seq ASC LIMIT ?"
        params.append(limit)

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_event(row) for row in rows]
