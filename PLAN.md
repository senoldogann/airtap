# Airtap Plan

Rules for how we work are in [AGENTS.md](AGENTS.md); the market as of the last check is in
[docs/landscape.md](docs/landscape.md). This file holds goals, the order of work and the exit
criterion of each step. A step is done when its number is measured on the owner's Mac and phone,
not when code exists. Work that moves no number below is not started.

## Position

Open-source, any-model, **real-time** phone cockpit for a computer-use agent: watch the live
screen, point by touch, talk, approve risky steps, from anywhere. Claude Dispatch was retired on
2026-12-11 and OpenAI Remote is an asynchronous task inbox; Skydive and Freefall need you at the desk;
the Gemini app's Mac control needs the same Wi-Fi. Freefall's phone pairing (three open PRs,
2026-12-17) is text-only, LAN-only and off by default: the live screen, touch, voice,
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

## Steps

### A. Trust it away from home (now)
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

### B. Speed tail (targets: speech end → first action p50 < 1.0 s, p95 < 2.0 s)
5. **Speech end → first action in the eval:** recorded audio through transcription into the
   action eval, so the headline number is real. Exit: number published with raw runs.
6. **Instant commands without a model** (open app, scroll, back, again, close tab; Turkish and
   English). Exit: those tasks reach first action in < 150 ms.
7. **Act on the first plan line while the model writes.** Exit: action eval first action p50
   −250 ms or more; otherwise drop it.
8. **Cut the p95 tail:** find the slow runs (smart lane, reflex errors, retries) and cap them.
   Exit: action eval p95 < 2.0 s.

### C. Phone cockpit nobody else has
9. **Approve from the lock screen** with the step's screenshot (notification / Live Activity).
   *(Durum: yanıt yolu var, push yok — kilitli iPhone'a istek APNs olmadan ulaşmıyor.)*
   Exit: risky step approved from a locked phone in < 5 s.
10. **Point and speak in one gesture** ("delete this" while touching). Exit: 5 touch+voice eval
    tasks pass from the phone.
11. **Short spoken result** on the phone (on-device TTS, not on the action path). Exit: adds 0 ms
    to first action.

### D. Proof and install
12. Benchmarks page rendered from committed raw runs; demo video with an ms counter
    (`AIRTAP_CURSOR_CAPTURE=1`).
13. Signed and notarized Mac app, TestFlight, one-line installer with checksum.
    Exit: a new user pairs and completes 5 tasks from the phone in < 3 min, measured.

### E. Knows you, finishes long tasks (owner's call, 2026-12-18)
14. **Profile.** The owner writes about themselves from the phone (`~/.airtap/profile.md`, never in
    git); the planner sees it, fills forms from it and asks instead of inventing a missing fact.
    Exit: eval tasks that need a profile fact pass, with 0 invented facts, and the suite stays at its baseline.
15. **Long tasks with one approval.** A multi-page form ("apply to the Cloudflare startup program
    for me") runs with no turn limit (done 2026-12-18), keeps its progress, asks for missing facts on the phone and
    continues with the answer (done 2026-12-18, `ask` → `needs_input`), and
    shows the whole submission for approval before Submit. The owner signs in; the agent never types
    a password. Exit: that application reaches its approval screen from one spoken goal.
16. **Fast control loop demo** (later): a local 60 Hz loop (screen → track → steering) under a slow
    model that sets strategy, for one single-player browser racing game. Exit: a lap completed.

## Not now

Windows/Linux clients, more model providers, MCP server, skills: none moves a number above.
The Freefall-via-MCP engine spike is dropped: its MCP has no approve tool and its default mode
plans from screenshots, while our engine already has measured real-Mac numbers.
