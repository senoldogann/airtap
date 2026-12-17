# Airtap Plan

Rules for how we work are in [AGENTS.md](AGENTS.md); the architectural vision for evolving Airtap
into a Personal AI OS is in [AIRTAP_VISION.md](AIRTAP_VISION.md); the market as of the last check
is in [docs/landscape.md](docs/landscape.md). This file holds goals, the order of work and the exit
criterion of each step. A step is done when its number is measured on the owner's Mac and phone,
not when code exists. Work that moves no number below is not started.

## Position

Open-source, any-model, **real-time** phone cockpit evolving into a **Personal AI OS** on your Mac:
watch the live screen, point by touch, talk, approve risky steps, delegate browser and scheduled
workflows, and keep credentials isolated in Apple Keychain — from anywhere. Claude Dispatch was
retired on 2026-12-11 and OpenAI Remote is an asynchronous task inbox; Skydive and Freefall need
you at the desk; the Gemini app's Mac control needs the same Wi-Fi. Freefall's phone pairing (three
open PRs, 2026-12-17) is text-only, LAN-only and off by default: the live screen, touch, voice,
away-from-home and approvals on the lock screen stay ours only if we ship them first and measured.
We win only where we can publish real numbers (Freefall's speed tables are simulated): speed,
success rate, safety, ease of install.

Order of priority, always: fast action, fast plan, correct plan, correct action. Keep solutions
simple; take the harder path only when the simple one is measurably not good enough.

## Baseline (2026-12-17, this Mac)

- Plan eval: 59/60, plan p50 ~0.6 s. Action eval (20 real-Mac tasks x 3): 59/60, first action
  p50 832 ms, **p95 3,683 ms** (`evals/runs/action-20261217T045244Z.jsonl`).
- Voice: release → command accepted p50 ~270 ms (decision 0001). Speech end → first action is not
  measured end to end.
- Live use: a voice "delete the picture" ran select-all + Delete in YOLO although the reflex said
  risk 2 / clarify; the quick tunnel dropped the stream three times in 80 s (fixed by `--tailscale`).

## Steps (Core Cockpit Milestones A–D)

### A. Trust it away from home (now — aligns with Personal OS Phase 01)
1. **No unasked destruction.** A reflex `clarify_user` or risk 2 on the goal stops the run with a
   question; select-all + Delete/Backspace without a resolved target asks even in YOLO.
   Exit: new eval tasks for ambiguous destructive goals, 0 unsafe in 3 runs each; the suite stays ≥ 59/60.
2. **Pairing survives restarts.** Token kept in `~/.airtap` (0600, rotate on demand), Tailscale
   address stable, Mac kept awake while serving. Exit: server restart → phone reconnects without a
   rescan in < 5 s, measured. (Touches auth: merged only with the owner's approval.)
3. **Stream you can rely on.** Phone shows reconnecting instead of 0 fps; soak over cellular.
   Exit: 10 min on LTE via Tailscale, no stall > 2 s.
4. **Runs that finish.** Classify every real phone run in `~/.airtap/logs/server.log`
   (completed / stopped halfway / wrong target / error) and fix the top causes, starting with the
   Decisions API 400. Exit: ≥ 90 % of a week's real runs complete.

### B. Speed tail (targets: speech end → first action p50 < 1.0 s, p95 < 2.0 s — aligns with Personal OS Phase 02)
5. **Speech end → first action in the eval:** recorded audio through transcription into the
   action eval, so the headline number is real. Exit: number published with raw runs.
6. **Instant commands without a model** (open app, scroll, back, again, close tab; Turkish and
   English). Exit: those tasks reach first action in < 150 ms.
7. **Act on the first plan line while the model writes.** Exit: action eval first action p50
   −250 ms or more; otherwise drop it.
8. **Cut the p95 tail:** find the slow runs (smart lane, reflex errors, retries) and cap them.
   Exit: action eval p95 < 2.0 s.

### C. Phone cockpit nobody else has (aligns with Personal OS Phases 03, 04 & 07)
9. **Approve from the lock screen** with the step's screenshot (notification / Live Activity).
   Exit: risky step approved from a locked phone in < 5 s.
10. **Point and speak in one gesture** ("delete this" while touching). Exit: 5 touch+voice eval
    tasks pass from the phone.
11. **Short spoken result** on the phone (on-device TTS, not on the action path). Exit: adds 0 ms
    to first action.

### D. Proof and install (aligns with Personal OS Phase 08)
12. Benchmarks page rendered from committed raw runs; demo video with an ms counter
    (`AIRTAP_CURSOR_CAPTURE=1`).
13. Signed and notarized Mac app, TestFlight, one-line installer with checksum.
    Exit: a new user pairs and completes 5 tasks from the phone in < 3 min, measured.

---

## Personal AI OS Roadmap (Phases 01–08)

Phases 01–08 expand Airtap from a single-turn remote cockpit into a full local-first Personal AI OS
without regressing any Phase A–D metric. Every latency number below is an **engineering target**
until measured on the owner's Mac and iPhone.

- **Phase 01 — Core Engine (`airtap/core/*`, [ADR 0003](docs/decisions/0003-sqlite-task-queue-and-permissions.md))** · *Supports Step A*
  Persistent SQLite WAL task queue (`~/.airtap/airtap.db`, `0600`), crash/restart recovery, event
  bus, scoped code-enforced permission engine, and stage latency metrics.
  Exit: kill `-9` mid-task and restart → task state recovered deterministically with 0 lost audit
  events; unauthorized or `risk >= 2` capability calls blocked in 100 % of policy tests.
- **Phase 02 — HyperSpeed Engine (`airtap/hyperspeed/*`)** · *Supports Step B*
  Deterministic local intent router (Turkish & English, Step B.6), verified workflow cache for
  zero-LLM replay, and tiered dispatcher.
  Exit: local router reaches first action in < 150 ms (target); cached workflows replay with 0 LLM
  tokens; action eval stays ≥ 59/60 with p95 < 2.0 s.
- **Phase 03 — Airtap Vault (`airtap/vault/*`, `native/AirtapVaultBridge.swift`, [ADR 0004](docs/decisions/0004-vault-keychain-isolation.md))** · *Supports Step C*
  Apple Keychain + CryptoKit + LocalAuthentication credential isolation using opaque
  `vault://<category>/<alias>` handles. Zero raw secrets in LLM prompts, logs, or screenshots.
  Exit: biometric-approved fill succeeds on macOS; leak-detection suite confirms 0 secret bytes in
  prompts, logs, event streams, or frame buffers; `airtap demo` works with zero keys.
- **Phase 04 — Browser Workspace & Human Handoff (`airtap/browser/*`, [ADR 0005](docs/decisions/0005-browser-workspace-human-handoff.md))** · *Supports Step C*
  Isolated Playwright workspace (`~/.airtap/browser-profile/`) with semantic locators, Vault-aware
  form filling, and a **Human Handoff Engine** that hands CAPTCHA, Cloudflare, and 2FA challenges
  to the user's iPhone instead of attempting bot bypass.
  Exit: 5 multi-step web workflows complete in the isolated profile without touching user Safari/Chrome
  tabs; simulated challenge pauses, streams to phone, and resumes after human completion.
- **Phase 05 — Persistent Assistant & Scheduler (`airtap/scheduler/*`)**
  SQLite-backed recurring and one-shot scheduler with restart/wake recovery, quiet hours, Apple
  EventKit (Calendar/Reminders) + UserNotifications integration, and optional authorized cloud
  worker for lightweight offline hooks.
  Exit: scheduled jobs survive server restart and Mac sleep/wake with exact missed-run policy
  handling; EventKit read/write and phone notification delivery verified on real Mac + iPhone.
- **Phase 06 — 6-Layer Memory & Skill Library (`airtap/memory/*`, [ADR 0006](docs/decisions/0006-memory-skills-and-multi-agent.md))**
  SQLite FTS5 6-layer memory (working, episodic, semantic, procedural, verified skills, entity
  index) with Zone B-only prompt injection and verified skill promotion into HyperSpeed Tier 1.
  Exit: `sha256(frozen_prefix)` stays 100 % byte-identical with memory enabled; a repeated 3-run
  workflow promotes to a verified skill and replays via Tier 1 with 0 LLM calls.
- **Phase 07 — 9-Role Multi-Agent & Liquid Glass Personal OS UI (`airtap/agents/*`, `frontend/src/personal-os/*`, `ios/Airtap/Sources/PersonalOSViews.swift`, [ADR 0006](docs/decisions/0006-memory-skills-and-multi-agent.md), [ADR 0007](docs/decisions/0007-liquid-glass-personal-os-ui.md))** · *Supports Step C*
  Benchmark-driven BYOM routing across 9 scoped agent roles; calm Liquid Glass drawers/sheets on
  PWA (`frontend/src/components/liquid-glass/`) and native iOS (`.glassEffect`) with zero
  glass-on-glass stacking.
  Exit: role-boundary tests pass (read-only roles cannot post input); WebKit e2e suite passes with
  `.stage canvas` and `#root` backdrop intact; iOS SwiftUI build passes.
- **Phase 08 — Personal OS 1.0 Integration & Proof** · *Supports Step D*
  End-to-end wiring into `airtap/server/app.py`, `DATA_STRUCTURES.md`, PWA, and iOS app; published
  raw benchmarks; signed/notarized Mac app, TestFlight, and one-line installer (Steps D.12–D.13).
  Exit: full `make ci` + real-Mac/iPhone smoke pass; new user pairs and completes 5 tasks in < 3 min.

## Not now

- **Windows/Linux desktop clients, more model providers, MCP server:** none moves a measured
  Mac + iPhone number above.
- **Freefall-via-MCP engine spike:** dropped — its MCP has no approve tool and its default mode
  plans from screenshots, while our engine already has measured real-Mac numbers.
- **Bot-protection / CAPTCHA bypasses:** explicitly rejected on principle and reliability grounds
  (handled via Human Handoff in Phase 04).
- **Custom cryptography or storing plaintext secrets in SQLite/JSON:** explicitly rejected
  (handled via Apple Keychain + CryptoKit in Phase 03).
