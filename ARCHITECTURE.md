# Airtap — Architectural Constitution

> Visual Blueprint: [docs/architecture.html](docs/architecture.html)
> Canonical Schemas: [DATA_STRUCTURES.md](DATA_STRUCTURES.md)

This document is the binding engineering contract for Airtap. Every module must uphold these 5 architectural laws.

---

## The 5 Laws of Sub-Second Computer Use

### Law 1 — Reflex Before Planning (`Gemini Decision 2`, ~150ms, $0 output)
Never wake up a generative planner for something a single prefill decision pass can resolve.
- Every incoming user intent passes through `DecisionGate` (`model="gemini-decision-2"`, `api_version="v1beta"`, `POST /v1beta/decisions`).
- Uses the official Dec 2026 schema (`criteria` maps/arrays, `noul`/`choice`/`score`, `usage.total_input_tokens`) and asymmetric safety scoring (`probabilities["2"] >= 0.25 → risk=2`).
- In **one prefill pass** (zero output tokens, `$0.10 / 1M input`, `$0.00 output`), we evaluate 4 structured questions simultaneously:
  1. `lane` (`choice`): `["instant_1click", "shell_cdp", "macro_plan", "clarify_user"]`
  2. `instant_target` (`choice`): compact AX-Tree element IDs `["#1", ..., "#N", "none"]`
  3. `risk` (`score` `0..2`): `0 = safe read/nav`, `1 = local edit`, `2 = send/delete/pay/auth`
  4. `needs_vision` (`noul`): whether the AX-Tree lacks visual targets (Canvas, Figma, images)
- **Fast-Path Rule:** If `lane == "instant_1click"` AND `lane_confidence >= 0.85` AND `instant_target != "none"` AND `instant_target_confidence >= 0.90` AND `risk < 2`, bypass the Planner completely and execute via the persistent Swift daemon!

### Law 2 — One Call, Many Steps (Speculative Macro Batching)
When multi-step work is required, the Planner emits **4–8 atomic actions in a single JSON call** — never one click per LLM round-trip.
- Each `MacroStep` carries:
  - Deterministic target (`ax_id`, `hotkey`, `app`, `url`, `shell`, or fallback `xy`)
  - Optional `risk` override (`0 | 1 | 2`)
  - Optional cheap local `expect` assertion (`front_app`, `ax_changed`, `contains_text`, `url_contains`)
- The **Local Speculative Executor** runs steps back-to-back with 40–80ms pacing and verifies each `expect` locally in `< 10ms` (zero LLM cost).
- Only when an `expect` fails (UI drift / unexpected popup) or the macro finishes do we invoke a **150ms Decision 2 Checkpoint** (`goal_done`, `blocked_by_modal`, `needs_replan`).

### Law 3 — Aggressive Byte-Identical Prompt Caching
On **OpenCode DeepSeek V4.1 Flash Ultra Fast**, cached input is **$0.024 / 1M** vs **$1.20 / 1M** uncached (**50x cheaper**!). On Gemini Flash-Lite it is **10x cheaper** (`$0.025` vs `$0.25`).
- The prompt is strictly split into two immutable zones:
  1. **Zone A — Frozen Prefix (~88–92% of tokens, MUST be byte-identical across turns):**
     - System role & behavioral constraints
     - Canonical Action DSL schema (keys alphabetically sorted)
     - Few-shot macro examples
     - Static safety contract
     - Sorted per-app notes & OS shortcut table
     - **FORBIDDEN in Zone A:** timestamps, UUIDs, turn counters, active window names, screen resolutions, or dynamic AX-Tree snapshots.
  2. **Zone B — Thin Dynamic Delta (~8–12% of tokens, appended last):**
     - User goal transcript
     - Optional Phone `TouchPoint(x_norm, y_norm, element_under_finger)`
     - Compact AX-Tree (`<= 40` interactive nodes, stripped of noise)
     - Optional 720p WebP diff screenshot (ONLY when `needs_vision == true` or touch-point crop needed)
- Every planner call computes `sha256(frozen_prefix)` and verifies prefix stability in telemetry & unit tests.

### Law 4 — Live Voice & Live Touch (Zero-Lag Multimodal Interface)
- **Phone → Desktop Live Stream:** Screen frames stream continuously via binary WebSocket (adaptive 720p WebP/JPEG diff frames at 10–30fps, zero external media server needed for v0.1, WebRTC-upgradeable).
- **Phone Touch-to-Point:** Tapping or drawing on the live desktop preview maps normalized `(x_norm, y_norm)` to exact logical desktop coordinates, immediately resolves the underlying AX-Tree node, and attaches it to the voice/text intent.
- **Voice Pipeline:**
  - Primary: **Gemini Live API** (`gemini-4-live` / `gemini-live-1`, Google AI Studio free tier available) streaming bidirectional PCM audio + calling `dispatch_goal(goal)` while the user speaks.
  - Fallback: Browser-native Push-to-Talk speech recognition + instant text bar so voice/control works identically in Demo mode or offline.

### Law 5 — Code-Enforced Safety Gate & Instant Interrupt
- **Hard-coded Risk Floor:** Even if a model marks an action `risk: 0`, deterministic local rules escalate to `risk: 2` whenever target labels/commands match destructive/external patterns (`send`, `pay`, `buy`, `checkout`, `delete`, `rm -rf`, `sudo`, `password`, `transfer`, `publish`, `submit`, `gönder`, `sil`, `öde`).
- **Two-Way Confirmation:** `risk >= 2` suspends execution immediately, pushes an `ApprovalRequest` to both Phone and Desktop HUD, and re-verifies the target post-approval (TOCTOU guard). Timeout defaults to **DENY**.
- **Emergency Kill Switch:** Pressing `STOP` on the phone (WS fast-lane + `POST /api/stop`), double-`Esc` via system-wide `CGEventTap`, or abort triggers immediate cancellation including `os.killpg` process-group termination for child processes.

---

## Empty continuation recovery

An empty planner response is not a completion receipt, even with `done: true`. The planner
requests one schema repair using the same snapshot, goal and prior-turn history. The repaired
plan goes through the ordinary loop and approval checks. It can supply a next action, explicitly
finish, or ask for missing input. If it is empty again, the phone gets a failure instead of a
success and no previous action is replayed. A plan with no steps from another caller is also
not run. This does not verify claims in nonempty plans.

## App activation evidence (macOS)

`focus_app` and `launch_app` distinguish an accepted open request from a foreground observation.
The Mac helper's `launch_wait` response means it observed a matching [frontmost app](https://developer.apple.com/documentation/appkit/nsworkspace/frontmostapplication). An `open_a`
response, an unanswered helper request, or `open -a` without the helper cannot verify activation. In
those cases the step reports the missing evidence, the run stops as `failed` without claiming the app
was never opened, and neither the executor nor the planner retries it. A confirmed observation does
not prove that all of the app's windows or controls are ready. Dry-run steps still report simulated
success and do not call the helper or open an app. This does not change approvals or the wire format.

---

## Provider Matrix (BYOM)

| Role | Primary Default | Cost / Speed | Fallback / BYOM |
|---|---|---|---|
| **Reflex & Checkpoint** | `gemini-decision-2` (`v1beta/decisions`) | `$0.10/1M in, $0 out`, ~150ms | Local heuristic + Planner fallback / `demo` |
| **Macro Planner** | `opencode:deepseek-v4.1-flash-ultra-fast` (`https://opencode.ai/inference/openai/v1`) | `$1.20 in / $0.024 cache / $4.80 out`, 500–1000 tok/s | `gemini:gemini-3.1-flash-lite` (`$0.25/$0.025/$1.50`), `deepseek:deepseek-chat`, `openrouter:*`, `ollama:*`, `demo` |
| **Live Voice** | `gemini-4-live` (Google AI Studio Free Tier) | Free tier (data-sharing) / Paid | Browser Web Speech API / Local Whisper |
| **Zero-Key Mode** | `demo` scripted engine | `$0`, instant | Always available via `airtap demo` |
