# Airtap Plan

Rules for how we work are in [AGENTS.md](AGENTS.md); the market as of the last check is in
[docs/landscape.md](docs/landscape.md). This file holds goals, the order of work and the exit
criterion of each phase. A phase is done when its numbers are measured, not when code exists.

## Position

Open-source, any-model, **real-time** phone cockpit for a computer-use agent: watch the live
screen, point by touch, talk, approve risky steps, from anywhere. Claude Dispatch and OpenAI Remote
are asynchronous task inboxes; Skydive and Freefall need you at the desk. We win only where we can
publish numbers: speed, success rate, safety, ease of install.

Order of priority, always: fast action, fast plan, correct plan, correct action, each proven by
`airtap eval-plan` / `airtap eval-action` numbers before a new feature. Keep solutions simple; take
the harder path only when the simple one is measurably not good enough.

## Phases

### 0. Foundations (now)
- Git repository, GitHub, CI on every PR: pytest, `make native`, `make hud`, iOS build, protocol tests.
- Tooling enforced by config: ruff, basedpyright strict for new code, SwiftLint or `-warnings-as-errors`.
- Wire protocol (`/ws/control`, `/ws/stream`, `agent_cursor`) written as versioned JSON Schema and
  checked against server, HUD and iOS in tests.
- Offline benchmark with a scripted fake model (deterministic) and a live benchmark with real
  models; raw runs committed.
- Eval suite: 20 fixed tasks (fixture app + Safari/Chrome/Notes/Finder), success rate and p50/p95.

Exit: CI green; baseline numbers for speed and success rate committed.

### 1. Engine decision (experiment, not opinion)
- Spike: drive Freefall through its MCP server from our phone layer.
- Run the same 20 tasks on our engine and on Freefall-via-MCP.
- Write the decision record in `docs/decisions/` after an independent review.

Exit: decision record with both result tables. Unsolved blocker to check first: phone approvals
(Freefall sends `confirm.request` only to its Mac app).

### 2. Speed and reliability core
- Run planner output line by line while the model is still writing (first action before the plan ends).
- Continuous frames instead of a screenshot per turn; safety assessed per line, in parallel.
- Evaluate Gemini built-in computer use against our planner on the eval suite.
- Targets: end of speech → first action p50 < 1.0 s, p95 < 2.0 s; eval success ≥ 80 %.

Exit: targets met on the eval suite, published with raw runs.

### 3. Phone product
- Approvals on the lock screen (push notifications, Live Activity), with the step's screenshot.
- Away from home: tunnel/Tailscale pairing that survives restarts (no rescan after every restart).
- Touch-to-point and voice in one gesture; agent cursor over the stream.
- Siri / App Intents entry point on iOS 27 ("ask Airtap to …").
- More than one machine (Mac first; Windows/Linux through the chosen engine).

Exit: a new user pairs and completes 5 eval tasks from the phone in under 3 minutes, measured.

### 4. Trust and distribution
- Signed and notarized macOS app, TestFlight then App Store for iOS, one-line installer with checksum.
- "What leaves your computer" and a threat model; security review before each release.
- Demo videos (recorded with `AIRTAP_CURSOR_CAPTURE=1`), docs site, benchmarks page.

Exit: a first-time install needs no Gatekeeper workaround.

### 5. Community
- CONTRIBUTING, good first issues, release notes per version.
- MCP server so other agents can borrow the phone for live view and approvals.
