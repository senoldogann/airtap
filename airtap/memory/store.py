"""6-Layer Personal OS memory and verified skill library backed by SQLite WAL + FTS5."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, Field

DEFAULT_DB_PATH = Path.home() / ".airtap" / "airtap.db"

MemoryLayer = Literal["semantic", "episodic", "procedural", "working", "preference", "skill"]

ALL_MEMORY_LAYERS: tuple[MemoryLayer, ...] = (
    "semantic",
    "episodic",
    "procedural",
    "working",
    "preference",
    "skill",
)

APPROVAL_REQUIRED_LAYERS: frozenset[MemoryLayer] = frozenset({"semantic", "preference"})

_FTS_TOKEN_RE = re.compile(r"[0-9A-Za-z_]+")


def _now_ms() -> int:
    return int(time.time() * 1000)


class MemoryPermissionError(PermissionError):
    """Raised when storing a protected memory layer without explicit user approval."""


class MemoryEntry(BaseModel):
    """Single entry in one of Airtap's 6 memory layers."""

    entry_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    layer: MemoryLayer
    key: str
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    user_approved: bool = False
    source_task_id: str | None = None
    created_ms: int = Field(default_factory=_now_ms)
    updated_ms: int = Field(default_factory=_now_ms)


class SkillDefinition(BaseModel):
    """Reusable, parameterized workflow skill replayable by HyperSpeed."""

    skill_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    description: str
    trigger_phrases: list[str] = Field(default_factory=list)
    app_context: str = ""
    steps_json: str = "[]"
    parameters: list[str] = Field(default_factory=list)
    verified: bool = False
    run_count: int = Field(default=0, ge=0)
    avg_latency_ms: float = Field(default=0.0, ge=0.0)
    updated_ms: int = Field(default_factory=_now_ms)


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


def _build_fts_query(query: str) -> str | None:
    """Convert raw user search text into a safe FTS5 MATCH expression."""
    tokens = _FTS_TOKEN_RE.findall(query)
    if not tokens:
        return None
    return " OR ".join(f'"{token}"*' for token in tokens)


class SQLiteMemoryStore:
    """SQLite WAL + FTS5 store for Airtap's 6 memory layers and skill library."""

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
                CREATE TABLE IF NOT EXISTS memory_entries (
                    entry_id TEXT PRIMARY KEY,
                    layer TEXT NOT NULL,
                    key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    user_approved INTEGER NOT NULL DEFAULT 0,
                    source_task_id TEXT,
                    created_ms INTEGER NOT NULL,
                    updated_ms INTEGER NOT NULL,
                    UNIQUE(layer, key)
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_memory_entries_layer_updated
                ON memory_entries (layer, updated_ms DESC)
                """
            )
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_entries_fts USING fts5(
                    entry_id UNINDEXED,
                    layer UNINDEXED,
                    key,
                    title,
                    content,
                    tags,
                    tokenize='unicode61'
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS skill_definitions (
                    skill_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    trigger_phrases_json TEXT NOT NULL DEFAULT '[]',
                    app_context TEXT NOT NULL DEFAULT '',
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    parameters_json TEXT NOT NULL DEFAULT '[]',
                    verified INTEGER NOT NULL DEFAULT 0,
                    run_count INTEGER NOT NULL DEFAULT 0,
                    avg_latency_ms REAL NOT NULL DEFAULT 0.0,
                    updated_ms INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_skill_definitions_verified
                ON skill_definitions (verified, updated_ms DESC)
                """
            )
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS skill_definitions_fts USING fts5(
                    skill_id UNINDEXED,
                    name,
                    description,
                    trigger_phrases,
                    app_context,
                    tokenize='unicode61'
                )
                """
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SQLiteMemoryStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> MemoryEntry:
        layer = cast(MemoryLayer, str(row["layer"]))
        return MemoryEntry(
            entry_id=str(row["entry_id"]),
            layer=layer,
            key=str(row["key"]),
            title=str(row["title"]),
            content=str(row["content"]),
            tags=list(json.loads(str(row["tags_json"]))),
            confidence=float(row["confidence"]),
            user_approved=bool(row["user_approved"]),
            source_task_id=None if row["source_task_id"] is None else str(row["source_task_id"]),
            created_ms=int(row["created_ms"]),
            updated_ms=int(row["updated_ms"]),
        )

    @staticmethod
    def _row_to_skill(row: sqlite3.Row) -> SkillDefinition:
        return SkillDefinition(
            skill_id=str(row["skill_id"]),
            name=str(row["name"]),
            description=str(row["description"]),
            trigger_phrases=list(json.loads(str(row["trigger_phrases_json"]))),
            app_context=str(row["app_context"]),
            steps_json=str(row["steps_json"]),
            parameters=list(json.loads(str(row["parameters_json"]))),
            verified=bool(row["verified"]),
            run_count=int(row["run_count"]),
            avg_latency_ms=float(row["avg_latency_ms"]),
            updated_ms=int(row["updated_ms"]),
        )

    def put_entry(self, entry: MemoryEntry) -> MemoryEntry:
        """Persist a memory entry across any of the 6 layers with permission gating."""
        if entry.layer in APPROVAL_REQUIRED_LAYERS and not entry.user_approved:
            raise MemoryPermissionError(
                f"Layer {entry.layer!r} requires user_approved=True before storing key {entry.key!r}"
            )

        tags_json = json.dumps(entry.tags)
        tags_text = " ".join(entry.tags)

        with self._conn:
            existing = self._conn.execute(
                "SELECT entry_id, created_ms FROM memory_entries WHERE layer = ? AND key = ?",
                (entry.layer, entry.key),
            ).fetchone()

            if existing is not None:
                resolved_id = str(existing["entry_id"])
                created_ms = int(existing["created_ms"])
                stored = entry.model_copy(update={"entry_id": resolved_id, "created_ms": created_ms})
                self._conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (resolved_id,))
                self._conn.execute(
                    """
                    UPDATE memory_entries
                    SET title = ?, content = ?, tags_json = ?, confidence = ?,
                        user_approved = ?, source_task_id = ?, updated_ms = ?
                    WHERE entry_id = ?
                    """,
                    (
                        stored.title,
                        stored.content,
                        tags_json,
                        stored.confidence,
                        int(stored.user_approved),
                        stored.source_task_id,
                        stored.updated_ms,
                        stored.entry_id,
                    ),
                )
            else:
                stored = entry
                self._conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (stored.entry_id,))
                self._conn.execute(
                    """
                    INSERT INTO memory_entries (
                        entry_id, layer, key, title, content, tags_json,
                        confidence, user_approved, source_task_id, created_ms, updated_ms
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(entry_id) DO UPDATE SET
                        layer = excluded.layer,
                        key = excluded.key,
                        title = excluded.title,
                        content = excluded.content,
                        tags_json = excluded.tags_json,
                        confidence = excluded.confidence,
                        user_approved = excluded.user_approved,
                        source_task_id = excluded.source_task_id,
                        updated_ms = excluded.updated_ms
                    """,
                    (
                        stored.entry_id,
                        stored.layer,
                        stored.key,
                        stored.title,
                        stored.content,
                        tags_json,
                        stored.confidence,
                        int(stored.user_approved),
                        stored.source_task_id,
                        stored.created_ms,
                        stored.updated_ms,
                    ),
                )

            self._conn.execute(
                """
                INSERT INTO memory_entries_fts (entry_id, layer, key, title, content, tags)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (stored.entry_id, stored.layer, stored.key, stored.title, stored.content, tags_text),
            )
        return stored

    def get_entry(self, entry_id: str) -> MemoryEntry | None:
        row = self._conn.execute("SELECT * FROM memory_entries WHERE entry_id = ?", (entry_id,)).fetchone()
        return None if row is None else self._row_to_entry(row)

    def get_by_key(self, layer: MemoryLayer, key: str) -> MemoryEntry | None:
        row = self._conn.execute(
            "SELECT * FROM memory_entries WHERE layer = ? AND key = ?",
            (layer, key),
        ).fetchone()
        return None if row is None else self._row_to_entry(row)

    def list_entries(
        self,
        *,
        layer: MemoryLayer | None = None,
        approved_only: bool = False,
        limit: int = 100,
    ) -> list[MemoryEntry]:
        clauses: list[str] = []
        params: list[object] = []
        if layer is not None:
            clauses.append("layer = ?")
            params.append(layer)
        if approved_only:
            clauses.append("user_approved = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM memory_entries {where} ORDER BY updated_ms DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_entry(row) for row in rows]

    def delete_entry(self, entry_id: str) -> bool:
        with self._conn:
            self._conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (entry_id,))
            cursor = self._conn.execute("DELETE FROM memory_entries WHERE entry_id = ?", (entry_id,))
        return cursor.rowcount > 0

    def search_entries(
        self,
        query: str,
        *,
        layer: MemoryLayer | None = None,
        limit: int = 20,
    ) -> list[MemoryEntry]:
        """Full-text FTS5 search over memory entries with optional layer filtering."""
        fts_query = _build_fts_query(query)
        if fts_query is None:
            return []
        if layer is None:
            rows = self._conn.execute(
                """
                SELECT m.*
                FROM memory_entries_fts f
                JOIN memory_entries m ON m.entry_id = f.entry_id
                WHERE memory_entries_fts MATCH ?
                ORDER BY bm25(memory_entries_fts), m.updated_ms DESC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT m.*
                FROM memory_entries_fts f
                JOIN memory_entries m ON m.entry_id = f.entry_id
                WHERE memory_entries_fts MATCH ? AND m.layer = ?
                ORDER BY bm25(memory_entries_fts), m.updated_ms DESC
                LIMIT ?
                """,
                (fts_query, layer, limit),
            ).fetchall()
        return [self._row_to_entry(row) for row in rows]

    def cleanup_working_memory(self, ttl_ms: int, *, now_ms: int | None = None) -> int:
        """Delete working-memory entries older than ``ttl_ms`` and prune them from FTS5."""
        if ttl_ms < 0:
            raise ValueError("ttl_ms must be non-negative")
        ts = _now_ms() if now_ms is None else now_ms
        cutoff = ts - ttl_ms
        with self._conn:
            stale_rows = self._conn.execute(
                "SELECT entry_id FROM memory_entries WHERE layer = 'working' AND updated_ms < ?",
                (cutoff,),
            ).fetchall()
            stale_ids = [str(row["entry_id"]) for row in stale_rows]
            for entry_id in stale_ids:
                self._conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (entry_id,))
                self._conn.execute("DELETE FROM memory_entries WHERE entry_id = ?", (entry_id,))
        return len(stale_ids)

    def put_skill(self, skill: SkillDefinition) -> SkillDefinition:
        """Insert or update a SkillDefinition and refresh its FTS5 index."""
        triggers_json = json.dumps(skill.trigger_phrases)
        params_json = json.dumps(skill.parameters)
        triggers_text = " ".join(skill.trigger_phrases)

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO skill_definitions (
                    skill_id, name, description, trigger_phrases_json,
                    app_context, steps_json, parameters_json,
                    verified, run_count, avg_latency_ms, updated_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    trigger_phrases_json = excluded.trigger_phrases_json,
                    app_context = excluded.app_context,
                    steps_json = excluded.steps_json,
                    parameters_json = excluded.parameters_json,
                    verified = excluded.verified,
                    run_count = excluded.run_count,
                    avg_latency_ms = excluded.avg_latency_ms,
                    updated_ms = excluded.updated_ms
                """,
                (
                    skill.skill_id,
                    skill.name,
                    skill.description,
                    triggers_json,
                    skill.app_context,
                    skill.steps_json,
                    params_json,
                    int(skill.verified),
                    skill.run_count,
                    skill.avg_latency_ms,
                    skill.updated_ms,
                ),
            )
            self._conn.execute("DELETE FROM skill_definitions_fts WHERE skill_id = ?", (skill.skill_id,))
            self._conn.execute(
                """
                INSERT INTO skill_definitions_fts (skill_id, name, description, trigger_phrases, app_context)
                VALUES (?, ?, ?, ?, ?)
                """,
                (skill.skill_id, skill.name, skill.description, triggers_text, skill.app_context),
            )
        return skill

    def get_skill(self, skill_id: str) -> SkillDefinition | None:
        row = self._conn.execute("SELECT * FROM skill_definitions WHERE skill_id = ?", (skill_id,)).fetchone()
        return None if row is None else self._row_to_skill(row)

    def list_skills(
        self,
        *,
        verified_only: bool = False,
        app_context: str | None = None,
        limit: int = 100,
    ) -> list[SkillDefinition]:
        clauses: list[str] = []
        params: list[object] = []
        if verified_only:
            clauses.append("verified = 1")
        if app_context is not None:
            clauses.append("app_context = ?")
            params.append(app_context)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM skill_definitions {where} ORDER BY updated_ms DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_skill(row) for row in rows]

    def delete_skill(self, skill_id: str) -> bool:
        with self._conn:
            self._conn.execute("DELETE FROM skill_definitions_fts WHERE skill_id = ?", (skill_id,))
            cursor = self._conn.execute("DELETE FROM skill_definitions WHERE skill_id = ?", (skill_id,))
        return cursor.rowcount > 0

    def search_skills(
        self,
        query: str,
        *,
        verified_only: bool = False,
        limit: int = 20,
    ) -> list[SkillDefinition]:
        """Full-text FTS5 search over learned skills."""
        fts_query = _build_fts_query(query)
        if fts_query is None:
            return []
        if verified_only:
            rows = self._conn.execute(
                """
                SELECT s.*
                FROM skill_definitions_fts f
                JOIN skill_definitions s ON s.skill_id = f.skill_id
                WHERE skill_definitions_fts MATCH ? AND s.verified = 1
                ORDER BY bm25(skill_definitions_fts), s.run_count DESC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT s.*
                FROM skill_definitions_fts f
                JOIN skill_definitions s ON s.skill_id = f.skill_id
                WHERE skill_definitions_fts MATCH ?
                ORDER BY bm25(skill_definitions_fts), s.run_count DESC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        return [self._row_to_skill(row) for row in rows]

    def record_skill_run(
        self,
        skill_id: str,
        latency_ms: float,
        *,
        now_ms: int | None = None,
    ) -> SkillDefinition | None:
        """Update ``run_count`` and rolling ``avg_latency_ms`` for a replayed skill."""
        skill = self.get_skill(skill_id)
        if skill is None:
            return None
        new_count = skill.run_count + 1
        new_avg = ((skill.avg_latency_ms * skill.run_count) + latency_ms) / new_count
        ts = _now_ms() if now_ms is None else now_ms
        updated = skill.model_copy(
            update={"run_count": new_count, "avg_latency_ms": new_avg, "updated_ms": ts}
        )
        return self.put_skill(updated)

    def search_all(
        self,
        query: str,
        *,
        layer: MemoryLayer | None = None,
        verified_skills_only: bool = False,
        limit: int = 20,
    ) -> tuple[list[MemoryEntry], list[SkillDefinition]]:
        """Run unified FTS5 search across both memory entries and skill definitions."""
        entries = self.search_entries(query, layer=layer, limit=limit)
        skills = self.search_skills(query, verified_only=verified_skills_only, limit=limit)
        return entries, skills
