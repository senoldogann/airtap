# 0007: Liquid Glass Personal OS UI — calm cockpit, shared WebGL2 engine, and native iOS .glassEffect

Status: proposed (2026-12-17) — Target: Personal AI OS Phase 07 (`frontend/src/personal-os/*`,
`ios/Airtap/Sources/PersonalOSViews.swift`). Becomes accepted once PWA WebKit e2e tests, iOS
SwiftUI builds, and visual verification confirm zero regressions to the live cockpit.

## Decision

All Personal AI OS surfaces — Task Queue, Vault Approvals, Browser Human Handoff, Schedules,
Memory/Skills Inspector, and Multi-Agent Role Routing — are built as **minimal, progressive
Liquid Glass drawers and bottom sheets** on top of Airtap's existing design system, never as a
dense multi-pane admin dashboard.

### Design Constitution (Non-Negotiable Rules)

1. **The live screen stays the hero.** On both phone PWA and native iOS, the live Mac viewport
   remains full-bleed and immediately controllable via touch and voice. Personal OS panels slide
   in on demand and dismiss cleanly in one gesture.
2. **Reuse existing Liquid Glass primitives:**
   - **Web PWA (`frontend/src/personal-os/*`):** Built strictly on `frontend/src/components/liquid-glass/`
     (the WebGL2 Liquid Glass system derived from `liquidglass.onemorethink.dev`). Never introduce
     a second blur/glass library or ad-hoc CSS backdrop hacks that fight the WebGL2 pipeline.
   - **Native iOS (`ios/Airtap/Sources/PersonalOSViews.swift`):** Built strictly on Apple's native
     SwiftUI `.glassEffect` modifiers wrapped in `ios/Airtap/Sources/GlassModifiers.swift`.
3. **No glass-on-glass stacking.** A glass bottom sheet or drawer must not render nested glass
   cards or glass pills on top of another glass surface. Inside a glass container, use crisp
   typography, subtle hairline dividers, and solid/tinted semantic accents (approval green, risk
   amber, stop red).
4. **Single shared WebGL2 engine & grouped surfaces (PWA):**
   - Many small controls (e.g., task filter tabs, key strip, quick action pills) share **one**
     glass surface rather than instantiating one WebGL2 canvas per button.
   - Keep the phone's backdrop painted on `#root` so clear glass accurately refracts the page from
     `body` down while excluding fixed boxes' own backgrounds (`AGENTS.md`).
5. **Preserve `.stage canvas` and e2e contracts:**
   - Because each glass surface draws on its own `<canvas>`, the live Mac stream canvas MUST
     remain uniquely selectable as `.stage canvas` so `tests/test_direct_mode_webkit.py` and touch
     coordinate mapping continue to work without breakage.
   - Direct-control touch gestures, three-finger swipes, and sticky modifier keys must never be
     intercepted by hidden Personal OS overlays when drawers are closed.

### Personal OS Surface Map

| Surface | Presentation | Primary User Actions |
|---|---|---|
| **Task Queue & Activity** | Dismissible bottom sheet (compact status pill on top bar when a background job runs) | View active/queued/interrupted tasks, inspect live step feed, cancel or resume interrupted runs |
| **Vault Approval Card** | High-priority modal sheet (also lock-screen notification in Step C.9) | Inspect `vault://` alias, target app/domain, and risk level; approve with Face ID / tap or deny |
| **Browser Human Handoff** | Focused live-viewport banner + direct-touch mode | Solve CAPTCHA / Cloudflare / 2FA directly on the live stream, tap **Resume** or **Cancel** |
| **Schedules & Routines** | Calm list inside Personal OS drawer | Toggle recurring jobs, inspect next run & missed-run policy, trigger "Run now" |
| **Memory & Skills** | Searchable FTS5 list inside Personal OS drawer | Inspect, edit, or delete semantic facts; view verified Tier 1 skills and pin/demote workflows |
| **Agent Roles & BYOM** | Compact section inside existing Settings sheet | Choose model spec per role (`gemini:`, `opencode:`, `claude-cli:`, `ollama:`, `demo`) |

### Zero-key demo parity

- Every Personal OS drawer and sheet renders realistic, interactive state in `airtap demo` mode
  (sample tasks, mock Vault approval prompt, simulated Human Handoff banner, sample schedules and
  skills) so UI changes can be reviewed and tested in headless WebKit without API keys or a live Mac.

## Why

- Adding 6 new Personal AI OS subsystems (Core queue, HyperSpeed, Vault, Browser Handoff,
  Scheduler, Memory/Multi-Agent) creates a strong temptation to bolt on a cluttered sidebar/dashboard
  that destroys Airtap's phone-first ergonomics and tanks mobile WebGL2 frame rates.
- Enforcing the Liquid Glass constitution at the ADR level guarantees that Agent 7 (UI) and
  Agent 8 (integration) preserve the exact WebGL2 architecture (`#root` backdrop, `.stage canvas`,
  shared glass surfaces) and iOS `.glassEffect` craft that differentiate Airtap on a phone.

## Engineering targets & not measured yet

- **Engineering targets:**
  - Opening/closing any Personal OS sheet adds `0` dropped H.264/JPEG stream frames and keeps
    mobile Safari / iOS animations at `60 fps`;
  - `100 %` pass rate on `AIRTAP_E2E=1 .venv/bin/pytest tests/test_direct_mode_webkit.py`;
  - `0` regressions on `AIRTAP_CI_IOS=1 make ci` SwiftUI build.
- **Not measured yet:**
  - GPU/battery impact on a real iPhone when a Liquid Glass sheet is open over an active 30 fps
    H.264 WebCodecs stream.
  - Readability and contrast of approval/handoff banners over bright vs. dark macOS wallpapers.

## Alternatives considered & dissent

- **Separate web admin portal (`/admin`) for Scheduler, Memory, and Vault:** Rejected. Splits the
  user experience across two apps and breaks the "control everything from your phone cockpit"
  premise.
- **Pure CSS `backdrop-filter: blur()` for Personal OS drawers while keeping WebGL2 for cockpit
  controls:** Rejected on PWA. Mixing two different glass rendering models creates visible visual
  seams and inconsistent refraction on iOS Safari.
- **Dissent (kept):** Restricting Personal OS views to bottom sheets makes editing long memory
  entries or complex cron expressions slightly tighter on small phone screens. Mitigated by
  supporting full-height detents on iOS/PWA sheets and keeping `DesktopApp.tsx` clean for optional
  wider-screen inspection.

## What is given up

- No always-visible multi-column dashboard on mobile; users tap a compact glass pill or swipe up
  to inspect background tasks, schedules, or memory.
- Strict no-glass-on-glass and shared-surface rules limit decorative nested cards in favor of
  clarity and GPU headroom.
