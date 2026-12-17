# Airtap — Personal AI OS Vision

> Constitutional Laws: [ARCHITECTURE.md](ARCHITECTURE.md)
> Execution Order & Measured Baselines: [PLAN.md](PLAN.md)
> Engineering Rules & Commands: [AGENTS.md](AGENTS.md)
> Architectural Decisions: [0001](docs/decisions/0001-voice-push-to-talk-transcribe.md) · [0002](docs/decisions/0002-h264-live-view.md) · [0003](docs/decisions/0003-sqlite-task-queue-and-permissions.md) · [0004](docs/decisions/0004-vault-keychain-isolation.md) · [0005](docs/decisions/0005-browser-workspace-human-handoff.md) · [0006](docs/decisions/0006-memory-skills-and-multi-agent.md) · [0007](docs/decisions/0007-liquid-glass-personal-os-ui.md)

## Executive Vision

Airtap starts from a proven foundation: an open-source, any-model (BYOM), **real-time phone cockpit** for controlling a Mac via a Python orchestration server, a native Swift Accessibility/HID daemon (`airtap-mac`), a click-through Swift HUD (`airtap-hud`), and low-latency H.264/JPEG live streaming over Tailscale.

**Airtap — Personal AI OS** is a **modular evolution, not a rewrite**. Rather than replacing the live cockpit or turning Airtap into a heavy web dashboard, we layer persistent local infrastructure underneath the same calm phone interface so the Mac becomes an always-ready personal operating agent:

- **Instant by default:** deterministic local execution beats screen-read + LLM loops whenever possible.
- **Persistent and crash-safe:** tasks, schedules, and approvals survive restarts and sleep/wake cycles.
- **Private and code-safe:** raw credentials never enter an LLM prompt, log, or screenshot; safety gates live in deterministic code, never in prompts.
- **Human-in-the-loop by design:** high-risk steps pause for phone approval, and bot/2FA challenges hand off cleanly to the user's iPhone instead of attempting evasion.
- **Model-agnostic (BYOM):** every specialized role routes to the best-measured local or cloud model, while `airtap demo` continues to run with zero API keys.

---

## Constitutional Invariants (Non-Negotiable)

Every Personal AI OS module must preserve the existing engineering guarantees in [ARCHITECTURE.md](ARCHITECTURE.md) and [AGENTS.md](AGENTS.md):

1. **Measure, don't describe.** Published baselines come from real-Mac and real-iPhone runs (`evals/runs/`). All unmeasured latency figures in this document are explicitly marked as **engineering targets**, never claimed as achieved benchmarks.
2. **Safety is code, not prompt.** Every input-posting, shell, browser-submit, or secret-filling operation passes a single deterministic permission and risk gate. `risk >= 2` pauses for two-way approval on the phone with TOCTOU re-verification; timeout defaults to **DENY**; `STOP` or double-`Esc` halts immediately (`os.killpg`).
3. **Byte-identical frozen prompt prefix.** Zone A (system role, DSL schema, static safety contract, sorted OS notes) stays byte-identical across turns (`sha256(frozen_prefix)` verified in tests). Dynamic memory, task state, AX-Tree deltas, and screenshots belong strictly in Zone B.
4. **Secure-field redaction.** No screenshot leaves the Mac while a secure text field is active on screen, and no Vault secret is ever emitted into LLM context, telemetry, or logs.
5. **Zero-key demo & Linux-safe CI.** `airtap demo` must work end-to-end with zero API keys. Python unit and integration tests must remain Linux-safe for GitHub Actions (`ci` job); macOS-specific bridges (`Keychain`, `EventKit`, `ScreenCaptureKit`) are gated on `platform.system()` behind clean interfaces.

---

## The 8 Pillars of Airtap — Personal AI OS

### Pillar 1 — Core Engine: Persistent Task Queue, Event Bus & Permissions
- **Modules:** `airtap/core/{models.py, store.py, events.py, permissions.py, metrics.py}`
- **Decision Record:** [ADR 0003](docs/decisions/0003-sqlite-task-queue-and-permissions.md)
- **Architecture:**
  - Single local SQLite database at `~/.airtap/airtap.db` in WAL mode with `0600` file permissions.
  - Typed task state machine (`queued → running → waiting_approval | waiting_handoff → completed | failed | cancelled`) with crash/restart recovery: on server boot, interrupted `running` tasks transition cleanly to `interrupted` or `queued` according to idempotency policy rather than silently vanishing.
  - Append-only event stream (`events.py`) feeding both the phone/desktop WebSocket clients and audit logs.
  - Code-enforced scoped permission engine (`permissions.py`) evaluating capability scopes (app control, shell, browser, vault, calendar/notifications, network) alongside the hard-coded `risk >= 2` floor.
  - Structured latency and cost metrics (`metrics.py`) recording p50/p95 stage timings and token/cache accounting per task.

### Pillar 2 — HyperSpeed Engine (Tiered Deterministic-First Execution)
- **Modules:** `airtap/hyperspeed/{local_router.py, workflow_cache.py, dispatcher.py}`
- **Architecture:**
  - Airtap's priority order is fixed: **fast action, fast plan, correct plan, correct action**.
  - Instead of sending every intent to a generative model, `dispatcher.py` resolves work through four ordered tiers:

| Tier | Execution Path | Cost | Status / Target |
|---|---|---|---|
| **Tier 0 — Local Router** | Deterministic Turkish & English intent parser (`local_router.py`) → native Swift daemon (`open app`, `scroll`, `back`, `close tab`, `repeat`, media/window hotkeys) | `$0` | **Engineering target:** `< 150 ms` first action (matches PLAN.md Step B.6) |
| **Tier 1 — Workflow Cache** | Parameterized, verified multi-step skills (`workflow_cache.py`) replayed via AX-Tree / Browser DOM with local `< 10 ms` `expect` checks | `$0` | **Engineering target:** `< 300 ms` first action, `< 50 ms` per deterministic step |
| **Tier 2 — Reflex + Speculative Macro** | Parallel `Gemini Decision 2` reflex + cached-prefix macro planner (`4–8` atomic steps per call) | Low (90% cached prefix) | **Measured baseline (2026-12-17):** `832 ms` p50 / `3,683 ms` p95 → **Engineering target:** `< 1.0 s` p50, `< 2.0 s` p95 |
| **Tier 3 — Vision / Deep Reasoning** | Smart-lane planner + 720p WebP diff crop only when AX/DOM cannot resolve visual targets or recovery is needed | Higher | **Engineering target:** bounded retry budget; never blocks Tiers 0–2 |

> *Note: Only Tier 2's 2026-12-17 numbers are measured baselines (`evals/runs/action-20261217T045244Z.jsonl`). All other numbers in the table above are **engineering targets** to be validated against real-Mac evals before release.*

### Pillar 3 — Airtap Vault (Keychain, CryptoKit & Zero-LLM-Secret Exposure)
- **Modules:** `airtap/vault/*`, `native/AirtapVaultBridge.swift`
- **Decision Record:** [ADR 0004](docs/decisions/0004-vault-keychain-isolation.md)
- **Architecture:**
  - Built exclusively on Apple platform primitives: **Apple Keychain** (item storage), **CryptoKit** (authenticated sealing when envelope encryption is required), and **LocalAuthentication** (Touch ID / Face ID / device passcode). **Zero custom cryptography.**
  - **Opaque handle contract:** The planner, memory store, and transcripts only ever see symbolic references such as `vault://login/github-personal` or `vault://card/work-amex-last4`.
  - **Trusted local fill:** When an approved action targets a verified field (native AX text field or Playwright browser locator matching the credential's bound origin/app), `AirtapVaultBridge` retrieves the secret under user authorization and injects it locally.
  - **Leak prevention:** Secret values are registered in a process-local redaction filter so they cannot appear in logs, error tracebacks, event payloads, or memory summaries; screenshot streaming automatically masks/pauses during secure input.
  - **Demo / Linux fallback:** Ephemeral in-memory mock vault for `airtap demo` and Linux CI tests (clearly marked non-persistent, never used for real secrets on macOS).

### Pillar 4 — Browser Workspace & Human Handoff Engine
- **Modules:** `airtap/browser/{workspace.py, handoff.py, forms.py}`
- **Decision Record:** [ADR 0005](docs/decisions/0005-browser-workspace-human-handoff.md)
- **Architecture:**
  - Dedicated, isolated Playwright browser profile at `~/.airtap/browser-profile/` so agent browsing never collides with or hijacks the user's personal Safari/Chrome tabs.
  - **Semantic-first automation:** Prefers Playwright semantic locators (`get_by_role`, `get_by_label`, `get_by_placeholder`, `get_by_text`) and native auto-waiting over coordinate guessing, with structured form-filling helpers (`forms.py`) integrated with Vault opaque handles.
  - **Human Handoff Engine (Explicit No-Bypass Policy):** Airtap **never** attempts to bypass, spoof, or defeat CAPTCHAs, Cloudflare Turnstile/managed challenges, bot-detection walls, or 2FA/WebAuthn prompts. When `handoff.py` detects a challenge or login gate:
    1. Automation pauses cleanly and transitions the task to `waiting_handoff`.
    2. The phone receives a high-priority handoff alert with the live browser viewport.
    3. The user completes the challenge directly via phone touch/keyboard or Face ID / passkey.
    4. Once the challenge clears (verified by URL/DOM condition or user tap "Resume"), the agent continues the workflow without restarting from scratch.

### Pillar 5 — Persistent Assistant & Scheduler
- **Modules:** `airtap/scheduler/*`
- **Architecture:**
  - SQLite-backed recurring (`cron` / interval) and one-shot schedules stored inside `~/.airtap/airtap.db`, sharing the Core Engine's task queue and permission boundaries.
  - **Restart & sleep recovery:** Explicit missed-run policies (`skip`, `run_once`, `catch_up`), quiet-hours suppression, and automatic rehydration when `airtap start` boots or the Mac wakes.
  - **Native Apple integration:** EventKit bridge for reading/creating Calendar events and Reminders, and `UNUserNotificationCenter` / push notifications for actionable phone alerts.
  - **Optional authorized cloud worker:** For lightweight, non-UI webhook/API checks when the Mac is powered off or offline, users may optionally opt in to a stateless cloud relay using scoped tokens (off by default; core Personal AI OS runs 100% local-first on the Mac).

### Pillar 6 — 6-Layer Memory & Verified Skill Library
- **Modules:** `airtap/memory/*`
- **Decision Record:** [ADR 0006](docs/decisions/0006-memory-skills-and-multi-agent.md)
- **Architecture:**
  - Local SQLite + FTS5 memory store with full user inspectability, editability, and deletion from the phone UI.
  - **6 explicit layers:**
    1. **Working Context:** active task state, recent turns, current touch/app focus (ephemeral).
    2. **Episodic History:** compact summaries of completed/failed tasks, outcomes, and user corrections.
    3. **Semantic Facts & Preferences:** user-confirmed facts, defaults, communication style, and app preferences.
    4. **Procedural Notes:** learned app quirks, reliable locator patterns, and domain workflows.
    5. **Verified Skill Library:** parameterized deterministic step sequences that have succeeded repeatedly and passed local `expect` verification; promoted into HyperSpeed's `workflow_cache.py` for Tier 1 execution.
    6. **Entity & Workspace Index:** lightweight links between people, projects, URLs, files, and aliases (never storing raw secrets).
  - **Cache-safe injection:** Retrieved memory snippets are formatted concisely into **Zone B** (dynamic delta), preserving Zone A's byte-identical prompt cache.

### Pillar 7 — 9-Role BYOM Multi-Agent Architecture
- **Modules:** `airtap/agents/*`
- **Decision Record:** [ADR 0006](docs/decisions/0006-memory-skills-and-multi-agent.md)
- **Architecture:**
  - Complex tasks are decomposed across **9 focused roles**, each with strict tool boundaries, scoped permissions, and benchmark-driven **Bring Your Own Model (BYOM)** routing (`gemini:`, `opencode:`, `opencode-go:`, `claude-cli:`, `agy:`, `ollama:`, `demo`):

| # | Role | Primary Responsibility | Permission Scope |
|---|---|---|---|
| 1 | **Router / Reflex** | Fast intent triage, tier selection, initial risk score | Read-only (AX summary, intent) |
| 2 | **Planner** | Speculative macro synthesis (`4–8` steps per call) | Plan-only (emits DSL, executes nothing) |
| 3 | **Executor** | Deterministic macOS AX/HID step execution & `expect` checks | Input-posting via Safety Gate |
| 4 | **Browser Specialist** | Isolated Playwright semantic automation, forms, handoff detection | Browser profile only |
| 5 | **Researcher** | Multi-page reading, synthesis, structured extraction | Read-only browser / web / local docs |
| 6 | **Coder / Shell Specialist** | Sandboxed CLI, git, build/test, file inspection | Scoped shell + workspace paths |
| 7 | **Scheduler / Watchdog** | Cron/one-shot orchestration, EventKit, quiet-hours alerts | Scheduler + Calendar/Notifications |
| 8 | **Memory & Skill Curator** | Post-task distillation, FTS5 indexing, skill verification & promotion | Memory DB (no secrets) |
| 9 | **Safety & Verification Auditor** | Code-enforced risk floor, TOCTOU check, post-action audit | Veto / pause / kill switch |

### Pillar 8 — Liquid Glass Design Constitution
- **Modules:** `frontend/src/personal-os/*`, `ios/Airtap/Sources/PersonalOSViews.swift`
- **Decision Record:** [ADR 0007](docs/decisions/0007-liquid-glass-personal-os-ui.md)
- **Architecture:**
  - Preserves Airtap's signature minimal phone cockpit — the live Mac screen remains the hero surface.
  - **Web PWA:** Built strictly on the existing WebGL2 Liquid Glass components (`frontend/src/components/liquid-glass/`, derived from `liquidglass.onemorethink.dev`). Uses one shared WebGL2 backdrop engine, keeps the backdrop painted on `#root`, groups small controls into shared glass surfaces, avoids glass-on-glass stacking, and preserves `.stage canvas` for WebKit e2e tests.
  - **Native iOS:** Built strictly on native SwiftUI `.glassEffect` modifiers in `ios/Airtap/Sources/GlassModifiers.swift`.
  - **Progressive disclosure:** Tasks, Vault approvals, Browser Handoff, Schedules, and Memory live in calm, dismissible bottom sheets and compact drawers — never a cluttered multi-pane admin dashboard.

---

## 8-Phase Rollout Roadmap

Each phase ships as an independently testable, Linux-CI-safe PR and graduates only when its exit criteria are verified on the owner's Mac and iPhone:

| Phase | Name | Primary Modules | Exit Gate (Summary) |
|---|---|---|---|
| **01** | **Core Engine** | `airtap/core/*` | SQLite WAL `0600` store survives kill/restart recovery; scoped permission gate blocks unauthorized/risk-2 ops in unit & real-Mac tests. |
| **02** | **HyperSpeed Engine** | `airtap/hyperspeed/*` | Local router hits `< 150 ms` first action (TR/EN); workflow cache replays verified skills with zero LLM calls; no eval regression (`>= 59/60`). |
| **03** | **Airtap Vault** | `airtap/vault/*`, `native/AirtapVaultBridge.swift` | Keychain + LocalAuthentication fill works on macOS; automated leak tests prove 0 raw secrets in prompts, logs, events, or screenshots. |
| **04** | **Browser Workspace & Handoff** | `airtap/browser/*` | Isolated Playwright profile completes semantic form tasks; CAPTCHA/2FA triggers phone handoff and resumes cleanly after human solve. |
| **05** | **Persistent Assistant & Scheduler** | `airtap/scheduler/*` | Recurring & one-shot jobs survive server restart & Mac wake; EventKit reminders/events and phone notifications fire on schedule. |
| **06** | **6-Layer Memory & Skill Library** | `airtap/memory/*` | FTS5 recall improves repeat task accuracy without breaking Zone A `sha256` prefix invariance; verified skills auto-promote to Tier 1. |
| **07** | **9-Role Multi-Agent & Liquid Glass UI** | `airtap/agents/*`, `frontend/src/personal-os/*`, `ios/Airtap/Sources/PersonalOSViews.swift` | Multi-agent routing passes role-boundary tests; PWA & iOS sheets pass Liquid Glass rules and WebKit e2e suite (`.stage canvas` intact). |
| **08** | **Personal OS 1.0 Integration & Proof** | `airtap/server/app.py`, `DATA_STRUCTURES.md`, app entrypoints | Full end-to-end phone cockpit wiring, `airtap demo` zero-key parity, published raw benchmarks, signed/notarized Mac app + TestFlight. |

See [PLAN.md](PLAN.md) for how Phases 01–08 align with the active real-Mac reliability and latency milestones (Phases A–D).
