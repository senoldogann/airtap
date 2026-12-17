# Airtap — Canonical Data Structures & Wire Protocols

All backend modules (`airtap/models.py`) and frontend clients (`mobile` & `desktop`) adhere strictly to these schemas.

---

## 1. Perception & Spatial Models

### `TouchPoint` (Phone → Desktop)
Normalized `[0.0, 1.0]` coordinates from the phone's live viewport so resolution & Retina scaling stay exact.
```json
{
  "x_norm": 0.421,
  "y_norm": 0.684,
  "bbox_norm": [0.38, 0.65, 0.49, 0.72],
  "screen_x": 606,
  "screen_y": 615,
  "resolved_ax_id": "#12",
  "resolved_label": "Comment",
  "timestamp_ms": 1797460000123
}
```

### `AXNode` (Compact Accessibility Element)
Strictly compact to minimize input tokens and keep Decision 2 & Planner sub-second.
```json
{
  "id": "#12",
  "role": "AXButton",
  "title": "Comment",
  "value": null,
  "x": 606,
  "y": 615,
  "w": 96,
  "h": 32,
  "enabled": true
}
```

### `DesktopSnapshot`
```json
{
  "front_app": "Google Chrome",
  "window_title": "Pull Request #42 · GitHub",
  "screen_w": 1440,
  "screen_h": 900,
  "ax_hash": "a9f3c21b",
  "elements": ["... up to 40 AXNode items ..."],
  "frame_webp_b64": null,
  "captured_ms": 14
}
```

---

## 2. Hybrid AI Engine Models

### `ReflexDecision` (Output of `gemini-decision-2` Phase 1)
```json
{
  "lane": "instant_1click | shell_cdp | macro_plan | clarify_user",
  "lane_confidence": 0.96,
  "instant_target": "#12 | none",
  "instant_target_confidence": 0.94,
  "risk": 0,
  "needs_vision": false,
  "latency_ms": 146,
  "provider": "gemini-decision-2",
  "input_tokens": 312,
  "output_tokens": 0
}
```

### `CheckpointDecision` (Output of `gemini-decision-2` Phase 5)
```json
{
  "goal_done": true,
  "goal_done_confidence": 0.98,
  "blocked_by_modal": false,
  "needs_replan": false,
  "latency_ms": 138
}
```

### `ExpectAssertion` (0ms Local Step Verification)
```json
{
  "front_app": "Google Chrome",
  "ax_changed": true,
  "contains_text": "LGTM",
  "wait_ms": 1500
}
```

### `MacroStep` & `MacroPlan` (Output of Cached Planner — 1 Call → N Steps)
```json
{
  "plan_id": "pln_8f2a1c",
  "goal": "Open GitHub PR #42 and draft LGTM comment",
  "summary": "Chrome'u açıp PR #42 yorum kutusuna LGTM yazacağım, göndermeden önce onayını alacağım.",
  "steps": [
    {"id": "s1", "op": "focus_app", "app": "Google Chrome", "risk": 0, "expect": {"front_app": "Google Chrome"}},
    {"id": "s2", "op": "hotkey", "keys": ["cmd", "l"], "risk": 0},
    {"id": "s3", "op": "type", "text": "https://github.com/org/repo/pull/42", "enter": true, "risk": 0, "expect": {"wait_ms": 1800}},
    {"id": "s4", "op": "click_ax", "ax_id": "#12", "risk": 0, "expect": {"ax_changed": true}},
    {"id": "s5", "op": "type", "text": "LGTM!", "risk": 1},
    {"id": "s6", "op": "click_ax", "ax_id": "#15", "label": "Comment", "risk": 2}
  ],
  "cache_prefix_sha256": "e3b0c442...",
  "cache_hit_tokens": 1840,
  "prompt_tokens": 2050,
  "completion_tokens": 118,
  "latency_ms": 284,
  "model": "opencode:deepseek-v4.1-flash-ultra-fast"
}
```

### Supported `MacroStep.op` Primitives
| `op` | Fields | Description |
|---|---|---|
| `focus_app` | `app` | Activates/launches an application |
| `open_url` | `url` | Opens URL directly via OS (0 clicks!) |
| `click_ax` | `ax_id`, `label?` | Clicks center of Accessibility node `#id` |
| `click_xy` | `x`, `y` | Fallback visual/touch coordinate click |
| `type` | `text`, `enter?` | Types text into focused field |
| `hotkey` | `keys: list[str]` | Presses shortcut (e.g. `["cmd", "l"]`) |
| `key` | `name` | Presses single key (`Return`, `Escape`, `Tab`) |
| `scroll` | `dx`, `dy`, `x?`, `y?` | Smooth scroll at coordinate |
| `wait_ui` | `wait_ms`, `contains_text?` | Waits for UI settle |
| `shell` | `command` | Runs safe/approved terminal command (fast bypass) |
| `say` | `text` | Speaks/shows short status reply to user |

---

## 3. Prompt Cache Partition Contract

```json
{
  "prefix_sha256": "deterministic-hex-digest",
  "frozen_system_prompt": "Canonical system instructions + sorted Action DSL + few-shot examples + sorted app notes",
  "dynamic_user_message": "Goal + TouchPoint + Compact AX-Tree + Optional Delta"
}
```
- **Invariant:** `prefix_sha256` MUST remain identical across consecutive turns in a session unless the user explicitly edits per-app notes.

---

## 4. Safety, Approval & WebSocket Wire Protocol

All messages over `/ws/control` use a typed envelope:
```json
{
  "type": "event_name",
  "ts_ms": 1797460000123,
  "payload": {}
}
```

### Client → Server Events
- `command`: `{"goal": "str", "touch": TouchPoint | null, "source": "voice | text | touch"}`
- `touch_preview`: `{"x_norm": float, "y_norm": float, "bbox_norm": [...] | null}` (resolves AX element under finger!)
- `touch_clear`: `{}` (clears pinned touch target on server)
- `approval_response`: `{"approval_id": "str", "approved": bool}`
- `stop`: `{"reason": "user_stop"}` (also available via `POST /api/stop?token=...`)
- `set_mode`: `{"dry_run": bool, "fps": int}`
- `set_planner`: `{"choice": str}`, one of the ids in `hello.planner_choices`. Every following
  planning call uses that model; the server answers with `planner_changed` to all clients, or
  `assistant_say` to the sender when this Mac does not offer the id.
- `voice_start`: `{}`. Mic button pressed: opens one push-to-talk utterance owned by this
  connection. A second connection pressing while one is recording gets `voice_state` error.
- `audio_chunk`: `{"pcm_b64": "str", "sample_rate": 16000}`. 16 kHz 16-bit mono PCM, ~40 ms per
  chunk, in order, between `voice_start` and `audio_end`; chunks outside an open utterance are
  ignored. Nothing inside an utterance is dropped; recording stops at 60 s.
- `audio_end`: `{}`. Button released: the utterance is transcribed (`gemini-3.5-transcribe-live`)
  and its final text runs as a `command` with `source: voice`. Holds under 250 ms run nothing.
  See docs/decisions/0001-voice-push-to-talk-transcribe.md.

### Server → Client Events
- `hello`: `{"hostname", "pairing_url", "screen_w", "screen_h", "esc_armed", "pending_approvals", "dry_run", "allow_live_mode", "planner_model", "smart_planner_model", "planner_choice", "planner_choices", "decider_model", "live_voice_available", "demo_mode"}`.
  `planner_choices`: `[{"id", "label", "detail"}]`, the planners this Mac can run
  (`airtap/engine/planner_choices.py`); `planner_choice` is the running one's id, or null for a
  planner pinned with `--planner`.
- `planner_changed`: `{"planner_choice", "planner_model", "smart_planner_model"}`, after `set_planner`.
- `run_accepted`: `{"goal": str}` (instant acknowledgment before snapshot/reflex)
- `touch_resolved`: `{"x_norm", "y_norm", "ax_id", "label", "role"}`
- `telemetry`: `{"phase": "reflex|plan|replan|exec|checkpoint|cache|live", "latency_ms": int, "cache_hit_pct": float, "model": str, "cost_usd": float}`
- `plan_started`: `{"plan_id", "goal", "summary", "lane", "steps": [...]}`
- `step_update`: `{"plan_id", "step_id", "status": "running|done|paused|skipped|failed|aborted", "detail": str, "duration_ms": int}`
- `approval_required`: `{"approval_id", "plan_id", "step_id", "title", "detail", "risk": 2, "op": str, "timeout_s": 45}`
- `assistant_say`: `{"text": str, "audio_b64": str | null}` (`audio_b64` is always null today:
  voice replies are not spoken)
- `assistant_interrupted`: `{}` (flushes the mobile playback queue; not sent today)
- `user_heard`: `{"text": str, "final": bool}`. `final: false` is a caption while the user is still
  talking; `final: true` is the transcript that is about to run.
- `voice_state`: `{"state": "error", "detail": str}`, sent to the talking phone when nothing runs:
  no speech heard, another phone is talking, transcription failed or timed out (3 s after
  release), or voice is unavailable (no `GEMINI_API_KEY`, demo mode).
- `run_finished`: `{"plan_id", "status": "completed|aborted|denied|failed|needs_clarification|dry_run_done", "total_ms": int, "total_cost_usd": float, "saved_routine": bool, "error?": str}`

### Binary Screen Stream (`/ws/stream`)
- Server pushes GPU `ScreenCaptureKit` JPEG (or WebP fallback) frame bytes with `dirtyRects` diff-skipping and per-client `ack` backpressure (max 2 frames in-flight, latest-wins canvas decode on mobile).

---

## 5. Personal AI OS Wire Protocol

Personal OS 1.0 extends `/ws/control` with typed events routed through `airtap/personal_os.py` (`PersonalOSRuntime`).
All payloads strictly match the Liquid Glass PWA TypeScript contracts in `frontend/src/personal-os/types.ts` and the native iOS views in `ios/Airtap/Sources/PersonalOSViews.swift`.

### Security Invariants on the Wire
- **Zero raw secrets**: No WebSocket event, snapshot, or error payload may ever contain raw secret values, passwords, API keys, or card numbers. Credentials are represented exclusively as opaque `vault://<category>/<alias>` URIs (`VaultRefItem`).
- **Hard approval floor**: Vault secret fills and payment actions always require explicit user confirmation (`vault_approval_required` → `vault_approve` via Slide-to-Confirm + Touch ID / Face ID).
- **No bot-protection bypass**: CAPTCHA, Cloudflare, and 2FA challenges pause automation and emit `handoff_required` to the user's iPhone.

### Client → Server Events (`/ws/control`)
- `personal_os_snapshot`: `{}` — requests the full Personal OS state snapshot (`subsystems`, `scheduled_jobs`, `vault_refs`, `pending_handoffs`, `memory_skills`, `agents`).
- `schedule_toggle`: `{"job_id": str, "enabled": bool}` — enables or pauses a persistent scheduled job in `SQLiteSchedulerStore` (or demo state).
- `handoff_complete`: `{"handoff_id": str}` — signals that the user completed the Cloudflare, reCAPTCHA, 2FA, or manual login challenge and resumes `HumanHandoffEngine`.
- `handoff_cancel`: `{"handoff_id": str}` — cancels the paused browser handoff and aborts the waiting step safely.
- `vault_approve`: `{"approval_id": str, "refUri": "vault://...", "targetDomain": str, "approved": bool, "biometricVerified": bool}` — submits an explicit user approval or denial for a domain-scoped trusted-sink vault fill.
- `memory_search`: `{"query": str, "layer?": "episodic|semantic|skill", "limit?": int}` — searches the 6-layer SQLite FTS5 memory store and verified skill library.

### Server → Client Events (`/ws/control`)
- `personal_os_snapshot`: `{"demo_mode": bool, "ts_ms": int, "subsystems": {"core": bool, "hyperspeed": bool, "vault": bool, "browser": bool, "scheduler": bool, "memory": bool, "agents": bool}, "scheduled_jobs": ScheduledJobItem[], "vault_refs": VaultRefItem[], "pending_handoffs": HandoffRequestItem[], "memory_skills": MemorySkillItem[], "agents": AgentStatusItem[]}`
- `handoff_required`: `{"id": str, "domain": str, "reason": "cloudflare|recaptcha|two_factor|manual_login", "title": str, "instructions": str, "remainS?": int}` — opens the Liquid Glass `HandoffSheet` / iOS `HandoffBannerView` when `ChallengeDetector` pauses execution.
- `vault_approval_required`: `{"id": str, "refUri": "vault://...", "label": str, "targetDomain": str, "scope": str}` — prompts Slide-to-Confirm + biometric approval before `VaultBroker.resolve_for_trusted_sink(...)` fills a trusted form field.
- `task_update`: `{"task_id": str, "status": "queued|running|waiting_handoff|waiting_approval|completed|failed|cancelled", "lane": str, "tier?": str, "detail?": str, "updated_ms": int}` — streams persistent task lifecycle updates from `airtap/core` (`SQLiteTaskStore` + `AsyncEventBus`).
- `agent_status`: `{"role": str, "displayName": str, "responsibility": str, "lane": "zero_model|fast|reasoning|vision", "effectiveModel": str, "byomOverride": str | null, "requiresVerifier": bool, "activeTasks": int}` — publishes real-time multi-agent coordinator status and BYOM model assignments.

### Wave 1 → Wave 2 Merge Order
All Wave 1 branches touch 100% disjoint files and can be merged cleanly into `main` in the following architectural dependency order before Wave 2 integration:
1. **PR #33** (`docs/airtap-personal-os-vision`) — Vision, roadmap, and ADRs 0003–0007
2. **PR #34** (`feat/airtap-core-engine`) — SQLite task store, event bus, permission engine, and metrics
3. **PR #35** (`feat/hyperspeed-engine`) — TR/EN local router, verified workflow cache, and tiered dispatcher
4. **PR #38** (`feat/airtap-vault`) — Zero-leakage VaultBroker, domain policies, and Swift Keychain bridge
5. **PR #37** (`feat/browser-workspace-handoff`) — Isolated BrowserWorkspace, HumanHandoffEngine, and vault-aware forms
6. **PR #39** (`feat/scheduler-memory-skills`) — Persistent SQLite scheduler and 6-layer memory/skill library
7. **PR #36** (`feat/multi-agent-and-liquid-glass-ui`) — 9-role BYOM coordinator and Liquid Glass Personal OS UI (PWA + iOS)
8. **Wave 2 Integration PR** (`feat/personal-os-v1-integration`) — Unified `PersonalOSRuntime` facade (`airtap/personal_os.py`), wire protocol docs (`DATA_STRUCTURES.md` Section 5), and integration tests
