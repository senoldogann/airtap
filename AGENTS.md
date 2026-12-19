# Airtap

Phone (native iOS app or PWA) drives the Mac through a Python agent server, a Swift
input/AX daemon and a Swift HUD.

Goals and phase order: [PLAN.md](PLAN.md). Market and model facts with dates: [docs/landscape.md](docs/landscape.md).

## Working loop (every task)

1. **Orient.** Read PLAN.md and name the phase the task serves. Work outside the current phase
   needs a reason stated to the user.
2. **Freshness.** Training data has a cutoff, so memory is never a source for anything that
   changes. Before answering or coding, search primary sources (vendor docs, release notes,
   official repos, the live API) when the task touches:
   - model names, IDs, prices, limits, or API shapes;
   - SDK, library, or OS versions and features;
   - competitors and the market;
   - security advisories.
   Verify model IDs against the provider's live model list. Write what you found, with date and
   link, into docs/landscape.md or the relevant doc, and say in the reply what was checked and what
   was not. Re-check docs/landscape.md when it is older than 14 days and the task depends on it.
3. **Define done first.** Before changing code, state the acceptance check: a test, a benchmark
   number, or an observable result.
4. **Measure, don't describe.** Latency-sensitive changes report numbers before and after (p50/p95,
   same tasks, same machine). No "faster" or "better" without a number.
5. **Hard-to-reverse decisions** (protocol, data schema, engine choice, public API): run an
   experiment if one can settle it; otherwise get an independent reviewer, then write a decision
   record in `docs/decisions/` with the outcome, dissent, and rationale.
6. **Report honestly.** Say what changed, what was measured, what was not verified, and correct any
   earlier statement that turned out wrong.

## Engineering rules

- Safety is code, not prompt: every input-posting op passes one gate; risk ≥ 2 (send, delete,
  pay, credentials, destructive shell) pauses for approval on the phone; STOP or Esc twice halts.
- Never put timestamps, IDs, window names, or touch coordinates into the planner's frozen prompt
  prefix (byte-identical cache).
- No screenshot leaves the Mac while a secure text field is on screen.
- The wire protocol changes only together with its schema and the tests of every client.
- `airtap demo` keeps working with zero API keys.
- Every bug fix ships with the test that would have caught it; every eval-suite regression blocks
  the merge.

## Commands

- Setup: `uv sync --all-extras && make hooks` (the pre-push hook runs local CI)
- Validate before calling any task done: `make check` (about 20 s; ruff, basedpyright, screen-free pytest, frontend
  type check, plus UI build and WebKit e2e when `frontend/` changed). It never touches the Mac's screen, so it is safe
  while the phone is in use; it prints `Validation passed` or the failing gate's output.
  `scripts/stop-check.sh` runs it as a Claude Code Stop hook (wire it in your own `.claude/settings.local.json`).
- Local CI, same gates as GitHub: `make ci` (ruff, basedpyright, pytest, Swift builds, iOS build if
  `ios/` changed, gitleaks). `AIRTAP_CI_IOS=1 make ci` forces the iOS build.
- Test: `.venv/bin/pytest -q` (the real image-model test runs only with `GEMINI_API_KEY` set)
- Phone e2e in Safari's engine (headless WebKit, demo server, never the real screen):
  `.venv/bin/playwright install webkit` once, then `AIRTAP_E2E=1 .venv/bin/pytest tests/test_direct_mode_webkit.py`.
  Run it after any change to the phone's gestures, keyboard or direct-control messages.
- Planning eval (speed + plan correctness, raw runs in `evals/runs/`): `.venv/bin/airtap eval-plan -n 3 --spec <spec> ...`;
  see evals/README.md. Planner changes report its numbers before and after.
- Planner specs: `gemini:`, `opencode:` (Zen paid), `opencode-go:` (`OPENCODE_GO_API_KEY`), and the
  subscription CLIs `claude-cli:<model>`, `agy:<model>`, `opencode-free:<model>`
  (`airtap/engine/cli_providers.py`: unmodified signed-in CLIs, never their tokens).
- Lint/format: `.venv/bin/ruff check airtap tests`, `.venv/bin/ruff format airtap tests`
- Type check: `.venv/bin/basedpyright` (0 errors required). pyobjc has no stubs: only files that call
  Quartz/AppKit disable `reportAttributeAccessIssue`, with a reason comment.
- iOS signing: copy `ios/Airtap/Config/Local.xcconfig.example` to `Local.xcconfig` (git-ignored) and
  set your Team ID and bundle id.
- Native daemon: `make native` → `airtap/bin/airtap-mac`
- HUD + agent cursor overlay: `make hud` → `airtap/bin/airtap-hud`
- iOS app: `cd ios/Airtap && xcodegen generate`, then
  `xcodebuild -project ios/Airtap/Airtap.xcodeproj -scheme Airtap -destination 'id=<udid>' -configuration Debug -derivedDataPath ios/Airtap/build build`
  and `xcrun devicectl device install app --device <udid> ios/Airtap/build/Build/Products/Debug-iphoneos/Airtap.app`
- Run: `.venv/bin/airtap start --yolo --tailscale --hud` (a restart issues a new pairing token: rescan the QR).
  `--tailscale` adds a `tailscale serve` entry on port+1 (`https://<mac>.<tailnet>.ts.net:8943`, tailnet only,
  valid certificate, so Safari gives the PWA the microphone), binds the server to localhost and removes the
  entry on exit; it needs MagicDNS + HTTPS on in the tailnet. Other `tailscale serve` entries on this Mac
  belong to other projects: never touch them. `--tunnel` uses a cloudflared quick tunnel, whose single edge
  connection resets every so often and drops the stream (three resets in 80 s on 2026-12-17), so it is only
  for a phone without Tailscale.
- Server log (events, planner routes, reflex errors with the API body): `~/.airtap/logs/server.log`
- The phone switches the planner at runtime (`set_planner`, `airtap/engine/planner_choices.py`); a CLI
  choice is offered only when its binary is on PATH.

## Gotchas

- Planner routing lives in `airtap/engine/routing.py`: `gemini-3.5-flash-lite` @minimal for
  simple goals, `gemini-4-hydrogen` @low for goals that need reasoning or an earlier step's result,
  drift/loop recovery, turn ≥3 and schema repair. Quoted text, file names and field lists do not make
  a goal complex. hydrogen and 3.8-flash reject `minimal` thinking (HTTP 400); their default thinking
  takes 7-10 s. `AIRTAP_SMART_MODEL=<gemini model>` swaps the smart lane for an eval.
- Reflex and planner run in parallel (`orchestrator.handle_goal`); the planner call is cancelled
  on fast-path / clarify. Never make the planner wait for the reflex.
- `canvas_bounds` is set for almost every window (largest scroll/web area); do not use it as a
  vision trigger. A frame adds ~300 ms of planner latency.
- The agent cursor is display-only: the executor emits `AgentCursorEvent`s through a non-blocking
  sink, the server broadcasts `agent_cursor` in order before any other event, the HUD draws it in a
  click-through panel excluded from screen capture (`AIRTAP_CURSOR_CAPTURE=1` to record demos), and
  the iOS app and phone page draw it separately. The orange pointer and short ring indicate the
  intended target, not a confirmed effect. The phone's
  canvas (`components/AgentCursorOverlay.tsx`, WebGL2) also draws the lighter orange trackpad pointer, lies beside
  `.stage`, and carries `data-glass-skip`. Settled cursors don't render every frame. Verify the motion
  rules with `node --test frontend/tests/agentCursor.test.mjs`.
- After coordinate clicks/drags/draws/scrolls the daemon puts the user's real pointer back
  (`pointer_get` / `pointer_move`), unless the user moved it meanwhile. Right clicks are not restored.
  A scroll without a point lands in the middle of `canvas_bounds`, never under the user's pointer.
- Real-input ordering: a direct AXPress runs at once, HID events later, so the executor waits
  `HID_SETTLE_S` before an AXPress and `MENU_SETTLE_S` before keys after opening a menu. Text inputs
  get a real click (never AXPress or `AXFocused`: pages swap inputs); the daemon types line breaks as
  Return presses.
- A plan of clicks and keys that ends in `done` is done only once a fresh AX snapshot differs from the one before its
  first click or key (`needs_effect_check`); its trailing `say` steps are held until then. Otherwise it drifts with
  `NO_EFFECT` and is replanned. ⌘Q quits the front app through AppKit (`airtap/os/apps.py`), never as keys: Chrome
  ignores a tapped ⌘Q ("Hold ⌘Q to quit").
- An input op that reached the daemon and timed out may have run: its reply carries `outcome_unknown`, and the
  executor reports the step failed instead of posting the same click, keys or text another way. Planner frames
  are also withheld while `secure_input_enabled()` (macOS secure keyboard entry) is on, which catches password
  fields the AX tree does not show.
- Direct control (phone "Doğrudan" mode, `airtap/server/direct_input.py`) bypasses the planner: the
  phone sends `pointer_direct` press / drag / release and `scroll_direct`, the server feeds them to the
  daemon in order through one queue (a drag backlog keeps only the last move) and never restores the
  pointer. A cancelled touch must still send the release, or the Mac's button stays held.
  Trackpad mode sends `pointer_where` once (the server answers `pointer_at`), then moves its own
  cursor on the phone and sends absolute points; hover moves are `pointer_direct` phase `move`.
  Both modes: three-finger swipes send ⌃↑ / ⌃↓ / ⌃← / ⌃→ as `keys_direct`, a flicked scroll keeps
  going on the phone (`lib/motion.ts`), and the key bar's sticky ⌃⌥⇧⌘ prefix the next key or typed
  character (`lib/modifiers.ts`). E2E tests drive multi-touch with synthetic PointerEvents and stub
  `setPointerCapture`, which throws for pointers the browser did not create.
- The phone uses a charcoal or near-white surface, not a wallpaper image. The theme button sweeps the
  previous surface away below the live stage; reduced motion swaps directly. Microphone feedback uses
  measured PCM intensity or a brief mark on a browser partial transcript, not simulated audio.
- In portrait the phone shows the agent's activity under the live view (`components/ActivityPanel.tsx`): the run's
  status, its last `assistant_say` (a question to the owner included) and that run's steps (`lib/activity.ts`).
  Nothing the agent says may live only in the settings sheet or in speech.
- The planner makes open choices itself (which sites, listings, wording) and asks only for what only the owner can
  give (a personal fact in neither profile nor goal, which item to delete, a sign-in) with an `ask` step, always the
  plan's last (`airtap/engine/ask.py`). The run then ends as `needs_input` ("Yanıtını bekliyor"), and the owner's next
  goal is its answer: it reaches the planner as `OWNER_ANSWER` with the task's earlier turns, skipping the reflex and
  local fast paths. On a login wall, use the visible methods and the owner's instructions, not an assumption that
  no account exists. Showing a Google or registration button grants no permission to link an identity or register.
  Identity selection, credentials and consent stay with the owner. STOP drops the waiting task. A question in a `say` step would end the run as completed.
- The phone's controls are liquid glass (`frontend/src/components/liquid-glass`, WebGL2): clear glass pictures
  the page from the body down and leaves out fixed boxes' own backgrounds, so the phone's backdrop is painted
  on `#root`. Each glass draws on its own canvas: e2e tests find the live view as `.stage canvas`, its only canvas. Many small
  controls share one glass (the key strip), never one each.
- ScreenCaptureKit can start refusing every new `airtap-mac` capture ("user declined TCCs") while the TCC
  grant is intact and no prompt is on screen. On 2026-12-17 it followed a daemon rebuild and bursts of capture
  tests; the running server's phone stream went black each time. `kill -9 $(pgrep -x replayd)` cures it
  (launchd restarts it; `launchctl kickstart` is blocked by SIP); the server does it itself after two H.264 captures end without a
  frame (`airtap/os/capture_service.py`). Avoid capture tests and rebuilds on the Mac while the phone is in use.
- The phone PWA's live view is H.264 (`/ws/stream?codec=h264`, decision 0002) in the display's real pixels up to
  `stream_h264_max_width` (2560; the phone's portrait zoom fits the height, about 2.4x): one `stream-h264`
  daemon process per client. Decode every access unit in order; during a burst only the latest decoded picture needs to be
  painted at the next refresh (run `node --test frontend/tests/*.test.mjs`). A frame VideoToolbox itself drops in
  real time is skipped, never fatal. A client whose oldest unacknowledged frame is older than 3 s
  (4 s before its first ack) is closed (4408) and reconnects on a keyframe at half the bitrate (floor 1 Mbit/s). It runs at
  `stream_h264_fps` (60), starts at 1.25 Mbit/s, and a clean minute doubles the bitrate (up to 5) only if its busiest second
  reached 80 % of it. Each stream logs `H.264 stream summary` (fps, peak Mbit/s, send-to-ack p50/p95): read it in
  server.log before and after any stream change. The process's kind-2 JPEGs keep the planner's
  frame cache fresh. The demo refuses it (4415) and the page streams JPEG; the iOS app and desktop page
  stay on JPEG.
- Refused websockets are accepted, then closed (4401/4403): a close before the handshake reaches the
  browser as 1006 and the page retries forever. A Home Screen web app on iOS has storage of its own, so
  the manifest's `start_url` carries the valid token and a page with no token asks for the pasted link.
- The daemon walks only what is inside the focused window (off-window subtrees are skipped) and keeps
  up to 150 visible controls; every prompt shows a goal-ranked 40 of them (`airtap/engine/ui_select.py`).
  The window's visible text comes back as `texts` (top to bottom) and reaches the planner as `PAGE_TEXT`
  (1800 chars): a planner without a frame reads search results from it. Chromium browsers expose a page
  only with `AXEnhancedUserInterface` on (they reject `AXManualAccessibility`), and a results page sits
  20+ levels deep: before both fixes Chrome showed the planner its toolbar and bookmarks only.
- `ax_hash` covers listed elements plus a digest of visible static text (`content_hash`), so
  `ax_changed` sees page-text changes; focus clicks and caret keys never expect a change.
- Voice is push-to-talk (`airtap/engine/transcribe.py`, decision 0001): the Live transcription model
  ends a turn with `generationComplete`, never `turnComplete`; it needs `languageCodes` (without
  them Turkish is misheard) and closes idle sessions after ~60 s, which the transcriber survives by
  replaying the utterance on a fresh session. Nothing is spoken back and no frame goes to Gemini.
- The owner's profile (`~/.airtap/profile.md`, 0600, edited from the phone's settings, `airtap/engine/profile.py`) leads every
  planner prompt as `USER_PROFILE`, after the frozen prefix; a secret in it is refused, never stored. Eval tasks can
  carry a `profile`. Tests that start a server must set `data_dir` to a temp dir, or they read the real profile.
- Secrets in screen text (API keys, tokens, private keys, credentialed URLs, Luhn-valid card numbers) are masked by
  `AXNode` / `DesktopSnapshot` validators (`airtap/redact.py`), so every snapshot is masked however it was built; a
  field changed by assignment after construction is not re-checked. Screenshots are not masked.
- Browsers ignore input posted to a background process (`postToPid`); injected events must go to
  the HID tap.
- Shell edits through heredoc/sed can be blocked by the local guard hook; write scripts to a file
  and run them instead.
- The `main` ruleset is owner-only: the owner runs `scripts/protect-main.sh`; agents never write
  rulesets. CI's required check is the job named `ci` (GitHub Actions app id 15368): renaming the
  job breaks merging.
- GitHub CI stays off macOS runners: the account's macOS slots are shared with other projects
  (Dot, Max). The required `ci` job runs on Linux; Swift and iOS builds run in local CI and in the
  manual `swift` job. Keep the Python suite Linux-safe: gate only OS calls on `platform.system()`,
  never an injected daemon. Never add a self-hosted runner: fork PRs would run on the Mac that holds
  Screen Recording and Accessibility rights.
