# 0003: SQLite WAL task queue, crash recovery, and code-enforced scoped permissions

Status: proposed (2026-12-17) — Target: Personal AI OS Phase 01 (`airtap/core/*`). Becomes
accepted once crash-recovery and policy-gate tests pass in `make ci` and on the owner's Mac.

## Decision

Airtap's Personal AI OS runtime persists all tasks, state transitions, audit events, and capability
grants in a single local SQLite database at `~/.airtap/airtap.db`, paired with a deterministic,
code-enforced permission engine.

### Storage layout (`airtap/core/store.py`)

- **Path & permissions:** `~/.airtap/airtap.db` created inside `~/.airtap/` (`0700`), with database
  file permissions locked to `0600` (matching the pairing token discipline in `PLAN.md` Step A.2).
- **SQLite pragmas:**
  - `journal_mode = WAL` (concurrent readers for UI/metrics without blocking task writers);
  - `synchronous = NORMAL` (crash-safe in WAL mode without per-event `fsync` stalls);
  - `foreign_keys = ON`;
  - `busy_timeout = 5000`.
- **Tables (owned by Core, extended cleanly by later phases):**
  - `tasks`: `id`, `title`, `goal`, `source` (`phone_voice | phone_touch | desktop | schedule | agent`),
    `status` (`queued | running | waiting_approval | waiting_handoff | paused | completed | failed | cancelled | interrupted`),
    `role`, `tier`, `idempotent`, `created_at`, `updated_at`, `started_at`, `finished_at`, `result_json`, `error`.
  - `task_events`: append-only log (`seq`, `task_id`, `event_type`, `payload_json`, `ts`) powering
    both phone/desktop live feeds and post-mortem run classification (`PLAN.md` Step A.4).
  - `permission_grants`: scoped, revocable capability grants (`id`, `scope`, `resource_pattern`,
    `max_risk`, `expires_at`, `granted_by`, `created_at`).
  - `task_metrics`: per-task stage timings (`reflex_ms`, `plan_ms`, `first_action_ms`, `total_ms`),
    token/cache counters (`cached_input_tokens`, `uncached_input_tokens`, `output_tokens`), and
    estimated USD cost.

### Crash & restart recovery

- Every task transition is written inside a single SQLite transaction before emitting the
  corresponding event on `airtap/core/events.py`.
- On server startup, `store.recover_interrupted_tasks()` scans for any row left in `running`,
  `waiting_approval`, or `waiting_handoff`:
  - Tasks marked `idempotent = 1` (e.g., read-only research or scheduled status checks) are
    re-queued with an `interrupted_requeued` audit event.
  - Non-idempotent tasks (any task that may have posted OS input, sent a message, or modified
    files) transition to `interrupted` and surface a one-tap "Review / Resume" prompt on the phone.
    Airtap **never** blindly replays a non-idempotent task after a crash.

### Code-enforced scoped permission engine (`airtap/core/permissions.py`)

Safety remains **code, not prompt** (Law 5 of [ARCHITECTURE.md](../../ARCHITECTURE.md)):

- Every side-effecting tool call declares a structured `CapabilityRequest(scope, action, target, risk_hint)`:
  - Scopes: `os.read`, `os.input`, `shell.read`, `shell.write`, `browser.read`, `browser.submit`,
    `vault.fill`, `calendar.read`, `calendar.write`, `notify.send`, `memory.write`, `network.egress`.
- Deterministic local rules compute `effective_risk = max(risk_hint, hardcoded_risk_floor(action, target))`.
  Destructive, external, financial, or credential patterns (`send`, `pay`, `buy`, `checkout`,
  `delete`, `rm -rf`, `sudo`, `password`, `transfer`, `publish`, `submit`, `gönder`, `sil`, `öde`,
  plus unresolved `select-all + Delete/Backspace`) always force `effective_risk = 2`, even in YOLO mode.
- Decision outcomes:
  - `ALLOW`: scope is granted and `effective_risk < 2`.
  - `REQUIRE_APPROVAL`: `effective_risk >= 2` or scope requires per-action consent → pauses task in
    `waiting_approval`, pushes `ApprovalRequest` to phone + HUD, enforces TOCTOU target re-check
    post-approval, and defaults to **DENY** on timeout.
  - `DENY`: scope is forbidden for the calling agent role (e.g., a read-only Researcher cannot call
    `os.input` or `vault.fill`).

### Demo mode & Linux CI

- `airtap demo` uses an isolated in-memory (`:memory:`) or temporary SQLite database so demo runs
  never pollute `~/.airtap/airtap.db` and require zero API keys.
- All `airtap/core/*` modules use Python's stdlib `sqlite3` with zero macOS-only dependencies so
  `tests/test_core_engine.py` runs natively in the Linux GitHub Actions `ci` job.

## Why

- Today, Airtap tasks live only in process memory; a server restart or Mac reboot drops in-flight
  runs and loses structured failure telemetry (`PLAN.md` Step A.4 relies on scraping `server.log`).
- Upcoming phases (HyperSpeed workflow cache, Vault approvals, Browser Handoff, Scheduler,
  6-Layer Memory) all need durable local state and one unified permission gate rather than ad-hoc
  JSON files and scattered `if risk >= 2` checks.
- SQLite in WAL mode ships in Python's standard library, requires zero background daemons, keeps
  all user data in one inspectable local file, and handles Airtap's single-user concurrency with
  sub-millisecond local reads/writes.

## Engineering targets & not measured yet

- **Engineering target:** SQLite WAL state transition + event append `< 2 ms` p95 on Apple Silicon
  SSD (adds negligible overhead to the `< 1.0 s` first-action budget).
- **Not measured yet:**
  - Actual WAL write latency under concurrent H.264 streaming + high-frequency `agent_cursor` events
    (note: ephemeral `agent_cursor` frames stay purely in memory on the non-blocking WebSocket sink
    and are **never** written to SQLite).
  - Real-Mac `kill -9` crash recovery latency and phone reconnection UX.

## Alternatives considered & dissent

- **Redis / Postgres / external queue (Celery, Temporal):** Rejected. Violates Airtap's local-first,
  one-line-install philosophy (`PLAN.md` Step D.13) and adds background service failure modes.
- **JSON / JSONL files per task:** Rejected. Concurrent updates from scheduler, UI approvals, and
  executor risk partial writes and make querying metrics or FTS5 memory slow and brittle.
- **Dissent (kept):** Putting tasks, schedules, and memory in one SQLite file (`airtap.db`) means a
  buggy migration could affect multiple subsystems. Mitigated by forward-only versioned schema
  migrations with automatic pre-migration backup (`airtap.db.bak`) and strict table prefixes.

## What is given up

- Multi-machine shared queue out of the box (single-Mac local writer only; optional cloud worker
  in Phase 05 syncs via scoped API rather than shared DB).
- High-frequency ephemeral telemetry (cursor coordinates, raw video frames) cannot be stored in
  SQLite and must remain on the in-memory WebSocket bus.
