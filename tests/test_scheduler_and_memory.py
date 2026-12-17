"""Tests for Airtap persistent scheduler, 6-layer memory store, and SkillLearner."""

from __future__ import annotations

import asyncio
import json
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from airtap.memory import (
    ALL_MEMORY_LAYERS,
    ExecutionTrace,
    MemoryEntry,
    MemoryPermissionError,
    SkillDefinition,
    SkillLearner,
    SQLiteMemoryStore,
)
from airtap.scheduler import (
    CronExpressionError,
    NoopCalendarReminderBridge,
    RecordingCalendarReminderBridge,
    ScheduledJob,
    SchedulerRunner,
    SQLiteSchedulerStore,
    compute_next_run_ms,
    next_run_after,
    validate_cron,
)

# ---------------------------------------------------------------------------
# Cron parser & next_run_after tests
# ---------------------------------------------------------------------------


def test_cron_daily_8am() -> None:
    validate_cron("0 8 * * *")
    # Before 08:00 -> same day 08:00
    assert next_run_after("0 8 * * *", datetime(2026, 5, 10, 7, 30, tzinfo=UTC)) == datetime(
        2026, 5, 10, 8, 0, tzinfo=UTC
    )
    # Exactly at 08:00 -> strictly after, so next day 08:00
    assert next_run_after("0 8 * * *", datetime(2026, 5, 10, 8, 0, tzinfo=UTC)) == datetime(
        2026, 5, 11, 8, 0, tzinfo=UTC
    )


def test_cron_weekdays_mon_fri() -> None:
    validate_cron("0 9 * * MON-FRI")
    # 2026-05-08 is Friday; after 09:00 must jump over Sat/Sun to Monday 2026-05-11 09:00
    friday_after = datetime(2026, 5, 8, 9, 15, tzinfo=UTC)
    assert next_run_after("0 9 * * MON-FRI", friday_after) == datetime(2026, 5, 11, 9, 0, tzinfo=UTC)
    # Monday before 09:00 -> same Monday 09:00
    monday_before = datetime(2026, 5, 11, 8, 59, tzinfo=UTC)
    assert next_run_after("0 9 * * MON-FRI", monday_before) == datetime(2026, 5, 11, 9, 0, tzinfo=UTC)


def test_cron_friday_evening() -> None:
    validate_cron("0 18 * * FRI")
    # 2026-05-08 is Friday
    assert next_run_after("0 18 * * FRI", datetime(2026, 5, 4, 12, 0, tzinfo=UTC)) == datetime(
        2026, 5, 8, 18, 0, tzinfo=UTC
    )
    # After Friday 18:00 -> next Friday 2026-05-15 18:00
    assert next_run_after("0 18 * * FRI", datetime(2026, 5, 8, 18, 0, tzinfo=UTC)) == datetime(
        2026, 5, 15, 18, 0, tzinfo=UTC
    )


def test_cron_first_of_month_and_year_rollover() -> None:
    validate_cron("0 9 1 * *")
    assert next_run_after("0 9 1 * *", datetime(2026, 5, 1, 9, 1, tzinfo=UTC)) == datetime(
        2026, 6, 1, 9, 0, tzinfo=UTC
    )
    # Year rollover Dec -> Jan
    assert next_run_after("0 9 1 * *", datetime(2026, 12, 15, 10, 0, tzinfo=UTC)) == datetime(
        2027, 1, 1, 9, 0, tzinfo=UTC
    )


def test_cron_steps_lists_ranges_and_sun_range() -> None:
    assert next_run_after("*/15 9-17 * * *", datetime(2026, 5, 10, 9, 16, tzinfo=UTC)) == datetime(
        2026, 5, 10, 9, 30, tzinfo=UTC
    )
    assert next_run_after("0,30 10 * * FRI-SUN", datetime(2026, 5, 9, 10, 0, tzinfo=UTC)) == datetime(
        2026, 5, 9, 10, 30, tzinfo=UTC
    )
    # Leap day
    assert next_run_after("0 0 29 2 *", datetime(2026, 3, 1, 0, 0, tzinfo=UTC)) == datetime(
        2028, 2, 29, 0, 0, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "bad_expr",
    [
        "",
        "* * *",
        "* * * * * *",
        "60 8 * * *",
        "0 24 * * *",
        "0 8 0 * *",
        "0 8 32 * *",
        "0 8 * 13 *",
        "0 8 * * FUNDAY",
        "*/0 * * * *",
        "10-5 * * * *",
        "0 0 31 2 *",
    ],
)
def test_cron_invalid_expressions(bad_expr: str) -> None:
    with pytest.raises(CronExpressionError):
        validate_cron(bad_expr)


# ---------------------------------------------------------------------------
# SQLiteSchedulerStore persistence & restart recovery tests
# ---------------------------------------------------------------------------


def test_scheduler_store_persistence_permissions_and_restart_recovery(tmp_path: Path) -> None:
    db_file = tmp_path / "airtap.db"
    t0_ms = int(datetime(2026, 5, 10, 7, 50, tzinfo=UTC).timestamp() * 1000)

    store1 = SQLiteSchedulerStore(db_file)
    try:
        mode = stat.S_IMODE(db_file.stat().st_mode)
        assert mode == 0o600

        job = ScheduledJob(
            job_id="morning-brief",
            title="Morning Brief",
            goal="Summarize overnight emails and calendar",
            cron_expr="0 8 * * *",
            timezone="UTC",
        )
        saved = store1.upsert_job(job, now_ms=t0_ms)
        expected_due_ms = int(datetime(2026, 5, 10, 8, 0, tzinfo=UTC).timestamp() * 1000)
        assert saved.next_run_ms == expected_due_ms
        assert store1.get_due_jobs(t0_ms) == []

        # Simulate a crash mid-run
        in_flight = store1.record_run_start("morning-brief", started_ms=t0_ms)
        assert in_flight.status == "running"
    finally:
        store1.close()

    # Reopen after simulated restart past due time
    t_after_restart_ms = int(datetime(2026, 5, 10, 8, 5, tzinfo=UTC).timestamp() * 1000)
    with SQLiteSchedulerStore(db_file) as store2:
        recovered = store2.recover_interrupted_runs(now_ms=t_after_restart_ms)
        assert recovered == 1

        runs = store2.list_runs("morning-brief")
        assert len(runs) == 1
        assert runs[0].status == "interrupted"

        due = store2.get_due_jobs(t_after_restart_ms)
        assert len(due) == 1
        assert due[0].job_id == "morning-brief"


# ---------------------------------------------------------------------------
# Async SchedulerRunner dispatch & CalendarReminderBridge tests
# ---------------------------------------------------------------------------


def test_scheduler_runner_dispatch_updates_state_and_bridge(tmp_path: Path) -> None:
    async def _scenario() -> None:
        db_file = tmp_path / "runner.db"
        dispatched: list[str] = []

        async def _dispatch(job: ScheduledJob) -> str:
            dispatched.append(job.job_id)
            if job.job_id == "failing-job":
                raise RuntimeError("simulated transient failure")
            return f"completed:{job.title}"

        bridge = RecordingCalendarReminderBridge()
        t_setup = int(datetime(2026, 5, 10, 7, 50, tzinfo=UTC).timestamp() * 1000)
        t_due = int(datetime(2026, 5, 10, 8, 1, tzinfo=UTC).timestamp() * 1000)

        with SQLiteSchedulerStore(db_file) as store:
            runner = SchedulerRunner(store, _dispatch, poll_interval_s=0.05, bridge=bridge)

            ok_job = await runner.register_job(
                ScheduledJob(
                    job_id="daily-digest",
                    title="Daily Digest",
                    goal="Prepare daily digest",
                    cron_expr="0 8 * * *",
                    timezone="UTC",
                ),
                now_ms=t_setup,
            )
            fail_job = await runner.register_job(
                ScheduledJob(
                    job_id="failing-job",
                    title="Failing Job",
                    goal="Trigger failure",
                    cron_expr="0 8 * * *",
                    timezone="UTC",
                ),
                now_ms=t_setup,
            )
            assert ok_job.job_id in bridge.synced_jobs
            assert fail_job.job_id in bridge.synced_jobs

            runs = await runner.tick(now_ms=t_due)
            assert len(runs) == 2
            assert set(dispatched) == {"daily-digest", "failing-job"}

            updated_ok = store.get_job("daily-digest")
            assert updated_ok is not None
            assert updated_ok.run_count == 1
            assert updated_ok.last_status == "succeeded"
            assert updated_ok.last_run_ms == t_due
            assert updated_ok.next_run_ms == compute_next_run_ms("0 8 * * *", "UTC", after_ms=t_due)

            updated_fail = store.get_job("failing-job")
            assert updated_fail is not None
            assert updated_fail.run_count == 1
            assert updated_fail.last_status == "failed"
            assert updated_fail.next_run_ms is not None
            assert updated_fail.next_run_ms > t_due

            assert len(bridge.notifications) == 2
            assert await runner.unregister_job("failing-job") is True
            assert "failing-job" in bridge.removed_job_ids

    asyncio.run(_scenario())


def test_scheduler_runner_mac_offline_and_background_loop(tmp_path: Path) -> None:
    async def _scenario() -> None:
        db_file = tmp_path / "offline.db"
        dispatched: list[str] = []

        async def _dispatch(job: ScheduledJob) -> str:
            dispatched.append(job.job_id)
            return "ok"

        t_past = int(datetime(2026, 5, 10, 7, 0, tzinfo=UTC).timestamp() * 1000)
        t_now = int(datetime(2026, 5, 10, 8, 5, tzinfo=UTC).timestamp() * 1000)

        with SQLiteSchedulerStore(db_file) as store:
            store.upsert_job(
                ScheduledJob(
                    job_id="mac-only",
                    title="Mac Only",
                    goal="Run on Mac",
                    cron_expr="0 8 * * *",
                    require_online_mac=True,
                    cloud_worker_eligible=False,
                    next_run_ms=t_past,
                ),
                now_ms=t_past,
            )
            store.upsert_job(
                ScheduledJob(
                    job_id="cloud-ok",
                    title="Cloud Eligible",
                    goal="Run in cloud worker",
                    cron_expr="0 8 * * *",
                    require_online_mac=True,
                    cloud_worker_eligible=True,
                    next_run_ms=t_past,
                ),
                now_ms=t_past,
            )

            runner = SchedulerRunner(
                store,
                _dispatch,
                poll_interval_s=0.02,
                bridge=NoopCalendarReminderBridge(),
                mac_online=lambda: False,
            )
            runs = await runner.tick(now_ms=t_now)
            assert [r.job_id for r in runs] == ["cloud-ok"]
            assert dispatched == ["cloud-ok"]

            # Verify start/stop lifecycle runs cleanly without dangling tasks
            await runner.start()
            await asyncio.sleep(0.05)
            await runner.stop()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 6-Layer SQLiteMemoryStore + FTS5 + TTL + permission gating tests
# ---------------------------------------------------------------------------


def test_memory_store_all_six_layers_permission_gating_and_fts5(tmp_path: Path) -> None:
    db_file = tmp_path / "memory.db"
    with SQLiteMemoryStore(db_file) as store:
        # Permission gating: semantic and preference require user_approved=True
        for protected_layer in ("semantic", "preference"):
            with pytest.raises(MemoryPermissionError):
                store.put_entry(
                    MemoryEntry(
                        layer=protected_layer,
                        key=f"unapproved-{protected_layer}",
                        title="Unapproved",
                        content="Should be rejected",
                        user_approved=False,
                    )
                )

        # Store one entry in each of the 6 layers
        entries = [
            MemoryEntry(
                layer="semantic",
                key="company-payroll-portal",
                title="Payroll Portal URL",
                content="Monthly invoices are submitted via Gusto payroll portal.",
                tags=["finance", "payroll"],
                user_approved=True,
            ),
            MemoryEntry(
                layer="episodic",
                key="task-2026-05-01",
                title="May Invoice Submission",
                content="Submitted invoice_may.pdf in Safari without errors.",
                tags=["invoice", "safari"],
                source_task_id="task-101",
            ),
            MemoryEntry(
                layer="procedural",
                key="safari-export-pdf",
                title="Safari Export PDF",
                content="Press Cmd+P then choose Save as PDF in the print sheet.",
                tags=["safari", "pdf"],
            ),
            MemoryEntry(
                layer="working",
                key="active-draft",
                title="Current Draft Context",
                content="Drafting Q2 board update deck for executive review.",
                tags=["q2", "board"],
            ),
            MemoryEntry(
                layer="preference",
                key="concise-summaries",
                title="Summary Style Preference",
                content="Prefer bullet-point summaries with bold action items.",
                tags=["style", "summaries"],
                user_approved=True,
            ),
            MemoryEntry(
                layer="skill",
                key="skill-monthly-invoice",
                title="Monthly Invoice Skill",
                content="Deterministic replay skill for uploading monthly invoices.",
                tags=["invoice", "hyperspeed"],
            ),
        ]
        for entry in entries:
            store.put_entry(entry)

        # Verify all 6 layers are stored and filterable
        stored_layers = {e.layer for e in store.list_entries()}
        assert stored_layers == set(ALL_MEMORY_LAYERS)

        # FTS5 search across all layers
        invoice_hits = store.search_entries("invoice")
        assert len(invoice_hits) >= 2
        assert any(e.key == "company-payroll-portal" for e in invoice_hits)

        # FTS5 search filtered by layer
        procedural_hits = store.search_entries("Safari PDF", layer="procedural")
        assert [e.key for e in procedural_hits] == ["safari-export-pdf"]

        # Punctuation / special characters in search query must not trigger FTS5 syntax errors
        safe_hits = store.search_entries('payroll: "Gusto" - (test*)')
        assert any(e.key == "company-payroll-portal" for e in safe_hits)


def test_working_memory_ttl_cleanup(tmp_path: Path) -> None:
    db_file = tmp_path / "ttl.db"
    now_ms = 1_700_000_000_000
    ttl_ms = 60_000

    with SQLiteMemoryStore(db_file) as store:
        store.put_entry(
            MemoryEntry(
                layer="working",
                key="stale-working",
                title="Stale Scratch",
                content="Old temporary working state",
                created_ms=now_ms - 120_000,
                updated_ms=now_ms - 120_000,
            )
        )
        store.put_entry(
            MemoryEntry(
                layer="working",
                key="fresh-working",
                title="Fresh Scratch",
                content="Recent working state",
                created_ms=now_ms - 10_000,
                updated_ms=now_ms - 10_000,
            )
        )
        store.put_entry(
            MemoryEntry(
                layer="episodic",
                key="old-episodic",
                title="Old Episodic",
                content="Episodic memory must not be purged by working TTL",
                created_ms=now_ms - 500_000,
                updated_ms=now_ms - 500_000,
            )
        )

        removed = store.cleanup_working_memory(ttl_ms=ttl_ms, now_ms=now_ms)
        assert removed == 1
        assert store.get_by_key("working", "stale-working") is None
        assert store.get_by_key("working", "fresh-working") is not None
        assert store.get_by_key("episodic", "old-episodic") is not None
        assert store.search_entries("temporary") == []


# ---------------------------------------------------------------------------
# SkillLearner extraction, promotion, FTS5 search, and replay rendering tests
# ---------------------------------------------------------------------------


def test_skill_learner_extraction_promotion_and_replay(tmp_path: Path) -> None:
    db_file = tmp_path / "skills.db"
    with SQLiteMemoryStore(db_file) as store:
        learner = SkillLearner(store)
        trace = ExecutionTrace(
            goal="Upload invoice_2026.pdf for March 2026 on 2026-03-31 to https://billing.example.com/upload",
            app_context="Google Chrome",
            steps=[
                {"action": "navigate", "url": "https://billing.example.com/upload"},
                {"action": "fill", "selector": "#period", "value": "March 2026"},
                {"action": "fill", "selector": "#date", "value": "2026-03-31"},
                {"action": "upload_file", "selector": "input[type=file]", "path": "invoice_2026.pdf"},
            ],
            latency_ms=420.0,
            source_task_id="task-77",
            verified=True,
        )

        candidate = learner.extract_from_trace(trace, name="Upload Monthly Invoice")
        assert candidate.verified is False
        assert set(candidate.parameters) == {"url", "filename", "month", "date"}
        assert "{{url}}" in candidate.steps_json
        assert "{{filename}}" in candidate.steps_json
        assert "{{month}}" in candidate.steps_json
        assert "{{date}}" in candidate.steps_json

        # Cannot promote without user approval or verifier confirmation
        with pytest.raises(PermissionError):
            learner.promote_skill(candidate)

        # Promote with user approval
        promoted = learner.promote_skill(candidate, user_approved=True, source_task_id="task-77")
        assert promoted.verified is True

        # Discoverable via FTS5 skill search and unified search
        skill_hits = store.search_skills("Monthly Invoice Chrome", verified_only=True)
        assert [s.skill_id for s in skill_hits] == [promoted.skill_id]

        entries, skills = store.search_all("Monthly Invoice", verified_skills_only=True)
        assert any(e.layer == "skill" for e in entries)
        assert any(s.skill_id == promoted.skill_id for s in skills)

        # Record skill replay telemetry
        after_run = store.record_skill_run(promoted.skill_id, latency_ms=200.0)
        assert after_run is not None
        assert after_run.run_count == 1
        assert after_run.avg_latency_ms == 200.0

        # Deterministic HyperSpeed replay rendering
        rendered = learner.render_steps(
            promoted,
            {
                "url": "https://billing.example.com/upload",
                "month": "April 2026",
                "date": "2026-04-30",
                "filename": "invoice_apr.pdf",
            },
        )
        assert rendered[1]["value"] == "April 2026"
        assert rendered[2]["value"] == "2026-04-30"
        assert rendered[3]["path"] == "invoice_apr.pdf"

        # Missing required parameter raises ValueError
        with pytest.raises(ValueError):
            learner.render_steps(promoted, {"url": "https://billing.example.com/upload"})


def test_skill_definition_unverified_filtered_out(tmp_path: Path) -> None:
    db_file = tmp_path / "unverified.db"
    with SQLiteMemoryStore(db_file) as store:
        draft = SkillDefinition(
            name="Draft Export",
            description="Unverified candidate skill",
            trigger_phrases=["export report"],
            app_context="Finder",
            steps_json=json.dumps([{"action": "click", "target": "Export"}]),
            verified=False,
        )
        store.put_skill(draft)
        assert len(store.search_skills("export", verified_only=False)) == 1
        assert store.search_skills("export", verified_only=True) == []
