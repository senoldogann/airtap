# Airtap

**Control your computer from your phone by voice & touch — with live screen streaming.**

Sub-second hybrid desktop agent powered by:
- **Gemini Decision 2** (`~150ms`, `$0` output tokens) — single-prefill Reflex Gate, Safety Gate, and Checkpoint Verifier
- **Gemini 3.5 Flash-Lite** (~0.6 s) for simple goals, routed to **Gemini 3.8 Flash** for complex goals and recovery — Byte-Identical Prompt-Cached Macro Planner (1 call → 4–8 steps), running in parallel with the reflex
- **Own agent cursor** — the agent's pointer flies, clicks and draws on a click-through overlay (and over the phone stream) while your real pointer stays where you left it
- **Push-to-talk voice** — hold the mic, release to run: the Live transcription model (`gemini-3.5-transcribe-live`, Turkish + English) turns speech into the goal ~270 ms after release
- **Zero App Store** — scan a QR code from your iPhone or Android browser to watch your Mac live, tap/point on screen, talk, and approve critical actions

## Quick Start

Requires macOS, Xcode, and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-extras          # Python env + dependencies
make native hud               # Swift input/AX daemon and HUD with the agent cursor

# Try immediately with zero API keys (live screen + phone QR + scripted demo)
.venv/bin/airtap demo

# Check permissions, API keys & model readiness
.venv/bin/airtap doctor

# Live mode with HTTPS tunnel (enables iOS Safari microphone over Wi-Fi/5G)
export GEMINI_API_KEY=...
.venv/bin/airtap start --live --tunnel --hud
```

Native iOS app: copy `ios/Airtap/Config/Local.xcconfig.example` to `Local.xcconfig`, set your Team ID,
then `make ios` (simulator) or see [AGENTS.md](AGENTS.md) for a device build.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately: [SECURITY.md](SECURITY.md).

See [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_STRUCTURES.md](DATA_STRUCTURES.md), and [PLAN.md](PLAN.md) for the full technical design.
