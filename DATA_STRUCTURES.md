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
- `profile_get`: `{}`. The server answers the sender with `profile`.
- `profile_set`: `{"text": str}`. Stores the owner's profile (`~/.airtap/profile.md`, 0600), which
  leads every planner prompt as `USER_PROFILE`. The sender gets `profile` with the stored text, or
  `profile_error` when it is longer than `max_chars` or holds a secret (`airtap/engine/profile.py`).
- `voice_start`: `{}`. Mic button pressed: opens one push-to-talk utterance owned by this
  connection. A second connection pressing while one is recording gets `voice_state` error.
- `audio_chunk`: `{"pcm_b64": "str", "sample_rate": 16000}`. 16 kHz 16-bit mono PCM, ~40 ms per
  chunk, in order, between `voice_start` and `audio_end`; chunks outside an open utterance are
  ignored. Nothing inside an utterance is dropped; recording stops at 60 s.
- `audio_end`: `{}`. Button released: the utterance is transcribed (`gemini-3.5-transcribe-live`)
  and its final text runs as a `command` with `source: voice`. Holds under 250 ms run nothing.
  See docs/decisions/0001-voice-push-to-talk-transcribe.md.

### Server → Client Events
- `hello`: `{"hostname", "pairing_url", "screen_w", "screen_h", "esc_armed", "pending_approvals", "dry_run", "allow_live_mode", "planner_model", "smart_planner_model", "planner_choice", "planner_choices", "planner_unavailable", "decider_model", "live_voice_available", "demo_mode"}`.
  `planner_choices`: `[{"id", "provider", "label", "detail", "model"}]`, the planners this Mac can run
  (`airtap/engine/planner_choices.py`); `planner_unavailable`: the same items plus `"reason"`, the
  planners it cannot run (no Gemini key, CLI not installed), for display only; `planner_choice` is
  the running one's id, or null for a planner pinned with `--planner`.
- `planner_changed`: `{"planner_choice", "planner_model", "smart_planner_model"}`, after `set_planner`.
- `profile`: `{"text": str, "max_chars": int}`, after `profile_get` or a stored `profile_set`.
- `profile_error`: `{"message": str}`, when `profile_set` was refused; nothing was stored.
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
- Server pushes GPU `ScreenCaptureKit` JPEG (or WebP fallback) frame bytes with `dirtyRects` diff-skipping and per-client `ack` backpressure (3 credits per client; the PWA keeps only the latest pending JPEG and retires superseded inputs with their replacement).
