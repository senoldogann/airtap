# 0006: 6-layer SQLite FTS5 memory, verified skill promotion, and 9-role BYOM multi-agent routing

Status: proposed (2026-12-17) — Target: Personal AI OS Phases 06 & 07 (`airtap/memory/*`,
`airtap/agents/*`). Becomes accepted once FTS5 recall, Zone A prefix-invariance tests, skill
promotion into HyperSpeed Tier 1, and role-boundary tests pass in `make ci` and real-Mac evals.

## Decision

Airtap adds a local **6-layer SQLite FTS5 memory & skill system** and a **9-role BYOM multi-agent
architecture** that strictly preserve Airtap's byte-identical prompt cache (Law 3) and code-enforced
safety boundaries (Law 5).

### 6-layer Memory & Verified Skill Library (`airtap/memory/*`)

All persistent memory lives in `~/.airtap/airtap.db` with SQLite `FTS5` virtual tables (BM25 ranking,
zero external vector database daemon required for v1):

| Layer | Name | Retention & Purpose |
|---|---|---|
| **1** | **Working Context** | Ephemeral per-task scratchpad: active goal, recent turns, current app/touch focus. Cleared on task end. |
| **2** | **Episodic History** | Append-only summaries of completed/failed tasks, timings, and user corrections (supports `PLAN.md` Step A.4). |
| **3** | **Semantic Facts & Preferences** | User-confirmed preferences, defaults, language (TR/EN), and standing rules; inspectable and deletable from the phone UI. |
| **4** | **Procedural Notes** | Learned app quirks, reliable AX/DOM locator patterns, and domain playbooks. |
| **5** | **Verified Skill Library** | Parameterized, deterministic macro/browser recipes with explicit `expect` assertions and input schemas. |
| **6** | **Entity & Workspace Index** | Lightweight aliases linking people, projects, repos, URLs, and file paths (never raw secrets or Vault values). |

#### Verified skill promotion into HyperSpeed Tier 1
- A multi-step workflow becomes a **candidate skill** after completing cleanly with local `expect`
  verification.
- After passing repeated verified runs (default: `>= 3` successful executions with `0` safety
  overrides and stable `expect` outcomes, or explicit user pinning from the phone UI), the
  **Memory & Skill Curator** promotes it to `status = "verified"` and registers it in
  `airtap/hyperspeed/workflow_cache.py`.
- Subsequent matching requests execute at **HyperSpeed Tier 1** (`0` LLM tokens) while still passing
  through `permissions.py` for any `risk >= 2` step.
- If a promoted skill fails an `expect` assertion in live use, it is automatically demoted back to
  `candidate` and falls through to Tier 2 planning rather than looping blindly.

#### Strict Zone A / Zone B prompt-cache invariance
- Memory retrieval results are **forbidden** in Zone A (`frozen_prefix`).
- Top-K FTS5 hits (capped by a strict token budget) are serialized into **Zone B** (thin dynamic
  delta) right alongside the user goal and compact AX/DOM state.
- Unit tests verify `sha256(frozen_prefix)` remains byte-identical whether memory has 0 entries or
  10,000 entries.

### 9-Role BYOM Multi-Agent Architecture (`airtap/agents/*`)

Rather than one monolithic agent with unrestricted tools, Airtap routes work across **9 specialized
roles**, each with an explicit capability allowlist enforced by `airtap/core/permissions.py`:

1. **Router / Reflex** — fast triage, tier selection, initial risk score (`os.read` only).
2. **Planner** — emits speculative `4–8` step DSL macros (plan-only; zero direct side effects).
3. **Executor** — runs macOS AX/HID steps + local `expect` checks (`os.input` via Safety Gate).
4. **Browser Specialist** — isolated Playwright semantic automation, form mapping, handoff
   detection (`browser.read`, `browser.submit`, `vault.fill` via Safety Gate).
5. **Researcher** — reads web pages/local docs and produces structured citations (`browser.read`,
   `os.read` only).
6. **Coder / Shell Specialist** — scoped CLI, git, build/test, and code inspection (`shell.read`,
   `shell.write` via Safety Gate).
7. **Scheduler / Watchdog** — recurring/one-shot runs, EventKit, quiet-hours alerts
   (`calendar.read`, `calendar.write`, `notify.send`).
8. **Memory & Skill Curator** — post-task distillation, FTS5 updates, skill verification and
   promotion (`memory.write` only; cannot access Vault plaintext or post input).
9. **Safety & Verification Auditor** — hard-coded risk floor, TOCTOU target re-check, post-action
   audit, and kill-switch authority.

#### Benchmark-driven BYOM routing
- Each role maps to a configurable model spec (`gemini:`, `opencode:`, `opencode-go:`,
  `claude-cli:`, `agy:`, `ollama:`, or `demo`), defaulting to the fastest measured provider that
  meets the role's eval bar (`airtap/engine/routing.py`).
- Users can override any role's model from the phone settings sheet or config; `airtap demo` runs
  all 9 roles through deterministic local stubs with zero API keys.
- Coordination stays **hub-and-spoke** through the Core Engine task queue — agents never spawn
  unbounded peer-to-peer chat loops.

## Why

- Without structured memory, Airtap forgets recurring preferences, app quirks, and repeated
  workflows on every session, paying full LLM latency and cost for identical tasks.
- SQLite FTS5 is built into Python's `sqlite3`, runs in `< 5 ms` locally, requires zero embedding
  API calls or background vector servers, and is 100 % inspectable/editable by the user.
- Separating the system into 9 small, permission-scoped roles prevents a prompt injection in a web
  page read by the **Researcher** from directly invoking shell commands or Vault fills, and lets
  cheap/fast models handle triage while stronger models handle complex planning or coding.

## Engineering targets & not measured yet

- **Engineering targets:**
  - FTS5 memory retrieval `< 10 ms` p95 for up to 50,000 entries;
  - Promoted Tier 1 skill first action `< 300 ms` with `0` LLM tokens;
  - `0 %` degradation in Zone A prompt-cache hit rate (`sha256(frozen_prefix)` invariant).
- **Not measured yet:**
  - Recall quality of pure BM25/FTS5 vs. hybrid local embeddings on Turkish + English personal
    memory queries (if FTS5 recall proves insufficient on real evals, optional local embeddings can
    be added later without changing the 6-layer schema).
  - Multi-agent handoff overhead on end-to-end p50/p95 action latency.

## Alternatives considered & dissent

- **External vector DB (Chroma, Qdrant, pgvector) from day one:** Rejected. Adds heavy runtime
  dependencies, RAM overhead, and embedding-model lock-in before simple FTS5 is measured.
- **Unrestricted autonomous agent swarms (free-form multi-agent chat):** Rejected. Unpredictable
  latency, runaway token cost, and impossible to audit against Airtap's code-enforced safety gate.
- **Dissent (kept):** Nine named roles could feel over-engineered if each role required a separate
  LLM round-trip. Mitigated by making deterministic roles (**Executor**, **Scheduler**, **Safety
  Auditor**) pure code with `0` LLM calls, and keeping single-turn simple goals on the existing
  fast path (Tier 0 / Tier 1 / parallel Reflex+Planner).

## What is given up

- Pure FTS5 keyword/stemming search can miss purely conceptual synonyms compared to dense vector
  embeddings (especially across mixed Turkish/English phrasing) until a hybrid layer is justified
  by eval numbers.
- Strict hub-and-spoke role boundaries mean an agent cannot opportunistically grab an unauthorized
  tool mid-turn without routing through the Core Engine and Safety Gate.
