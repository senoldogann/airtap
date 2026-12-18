# Airtap

**Your Mac, in your pocket.** Watch your Mac live on your phone, then drive it by voice or touch.

<p align="center">
  <a href="docs/media/airtap-demo.mp4"><img src="docs/media/airtap-demo.gif" width="320" alt="Saying 'open a canvas and draw me a Porsche' on the phone; the agent's cursor draws it on the Mac" /></a>
  &nbsp;&nbsp;
  <img src="docs/media/phone-live-view.jpg" width="250" alt="The phone page: the Mac's live screen, the agent cursor, a key strip and the voice button" />
</p>
<p align="center"><sub>Left: the demo video (the drawing is sped up; click for the MP4). Right: the phone page on an iPhone.</sub></p>

- **Live screen** in the phone's browser (Safari PWA) or the native iOS app, as H.264 in the display's real pixels.
- **Push-to-talk voice**: hold the mic (or focus it and hold Space), speak, then release to send. Escape cancels a keyboard recording. The phone shows when capture starts and any microphone error; a partial transcript never replaces the held button.
- **Fast planning**: Gemini 3.5 Flash-Lite for simple goals and Gemini 4 Hydrogen for harder ones, or a CLI you are
  already signed in to (Codex, Claude, Antigravity, OpenCode). On the Codex route `gpt-6.1-terra` plans in about
  1.1 s (p50 over a 39-task eval, [evals/](evals/README.md)).
- **Its own cursor**: the agent's pointer flies, clicks and draws on an overlay while your real pointer stays put.
- **Drawing**: "draw an orchid" makes the model write line art as SVG from what it knows (or a Gemini image model
  draws it), and the mouse redraws it stroke by stroke.
- **Direct control**: tap, drag, a trackpad mode, three-finger swipes and a key strip with ⌃⌥⇧⌘.
- **Safety in code**: risky actions (send, delete, pay, credentials, destructive shell) wait for approval on the
  phone; STOP or Esc twice halts. No screenshot leaves the Mac while a password field is on screen.

On the phone, AirTap extends the active light or dark surface to the viewport edges.
The Safari toolbar is still drawn and tinted by Safari, not by AirTap. See
[WebKit's Safari 26 edge-colour explanation](https://bugs.webkit.org/show_bug.cgi?id=301756#c2)
(checked 2026-12-18); older Safari builds can use the matching `theme-color` hint.
The app keeps the existing safe-area padding around the controls.

## Quick Start

Requires macOS, Xcode, and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-extras          # Python env + dependencies
make native hud               # Swift input/AX daemon and HUD with the agent cursor

# Try immediately with zero API keys (live screen + phone link + scripted demo)
.venv/bin/airtap demo

# Check permissions, API keys & model readiness
.venv/bin/airtap doctor

# Live mode over Tailscale HTTPS (the phone's microphone needs HTTPS)
export GEMINI_API_KEY=...     # or: --planner codex-cli:gpt-6.1-terra with a signed-in Codex CLI
.venv/bin/airtap start --live --tailscale --hud
```

Native iOS app: copy `ios/Airtap/Config/Local.xcconfig.example` to `Local.xcconfig`, set your Team ID,
then `make ios` (simulator) or see [AGENTS.md](AGENTS.md) for a device build.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately: [SECURITY.md](SECURITY.md).

See [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_STRUCTURES.md](DATA_STRUCTURES.md), and [PLAN.md](PLAN.md) for the full technical design.
