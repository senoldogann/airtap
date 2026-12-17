# 0005: Isolated Playwright browser workspace and Human Handoff Engine (no bot bypass)

Status: proposed (2026-12-17) — Target: Personal AI OS Phase 04 (`airtap/browser/*`). Becomes
accepted once isolated browser workflows and phone-driven challenge handoffs pass real-Mac +
iPhone verification.

## Decision

Airtap executes web workflows inside a dedicated, isolated Playwright browser workspace using
semantic DOM locators, and resolves CAPTCHAs, Cloudflare challenges, and 2FA/login gates through a
**Human Handoff Engine** routed to the user's iPhone — never by attempting to bypass bot protection.

### Isolated browser workspace (`airtap/browser/workspace.py`)

- **Dedicated persistent profile:** `~/.airtap/browser-profile/` (mode `0700`), launched via
  Playwright's persistent browser context. It never reads, mutates, or hijacks the user's personal
  Safari or Chrome profiles, cookies, or active tabs.
- **Semantic-first locators & auto-waiting:**
  - Actions target elements via Playwright's accessibility/semantic locators (`get_by_role`,
    `get_by_label`, `get_by_placeholder`, `get_by_text`, `get_by_test_id`) rather than brittle CSS
    paths or raw screen coordinates.
  - Relies on Playwright's built-in actionability checks and auto-waiting instead of arbitrary
    `sleep()` calls.
  - Compact DOM/AX summaries (interactive roles, accessible names, form labels, URL) feed the
    Browser Specialist in Zone B, keeping token counts low and avoiding screenshots unless needed.
- **Vault-aware form filling (`airtap/browser/forms.py`):**
  - Maps form fields semantically (label/autocomplete/name) to `vault://<category>/<alias>` handles.
  - Verifies the current page origin against the Vault item's `bound_domains` before requesting
    approval and filling.
  - Form submission (`submit`, `checkout`, `pay`, `send`) passes through `permissions.py` with
    `scope="browser.submit"` and the hard-coded `risk = 2` floor.

### Human Handoff Engine (`airtap/browser/handoff.py`)

**Explicit No-Bypass Policy:** Airtap **does not** ship stealth/fingerprint-spoofing plugins,
CAPTCHA-solving services, or automated bot-evasion tricks. Attempting to defeat anti-bot systems
is brittle, violates site terms, and risks locking the user's real accounts.

Instead, when `handoff.py` detects a human-only gate — including:
- Cloudflare Turnstile / interstitial "Verify you are human" pages;
- reCAPTCHA / hCaptcha / Arkose / image-puzzle challenges;
- 2FA / OTP / WebAuthn / passkey / SMS verification prompts;
- Unexpected SSO or account-recovery screens;

the engine executes a deterministic handoff lifecycle:
1. **Pause cleanly:** Automation halts before any retry loop; the task transitions to
   `waiting_handoff` in SQLite (`airtap/core/store.py`) with a `HandoffReason` and snapshot URL.
2. **Notify & stream to phone:** Airtap pushes a high-priority handoff alert to the iPhone/PWA
   and focuses the isolated browser viewport in the live stream (direct-touch mode enabled).
3. **Human completes the gate:** The user taps the checkbox, solves the puzzle, or approves the
   passkey/2FA prompt directly from their phone (or Mac) in a few seconds.
4. **Verified resume:** Once the user taps **Resume** (or the expected post-challenge URL/DOM
   condition is observed), the task returns to `running` and continues from the paused step without
   restarting the whole workflow.
5. **Safe timeout:** If the user declines or does not respond before the handoff TTL expires, the
   task transitions to `paused` or `cancelled` cleanly — never retrying in a loop.

### Demo mode & Linux CI

- In `airtap demo` and Linux CI (`tests/test_browser_workspace.py`), browser workspace tests run
  against local HTML fixtures (`http://127.0.0.1`) with headless Playwright or deterministic mock
  adapters — zero external network calls and zero API keys required.

## Why

- Driving the user's personal browser via macOS HID clicks steals their cursor, disrupts open tabs,
  and breaks whenever a page scrolls or resizes.
- Semantic Playwright locators + auto-waiting are dramatically more reliable and cheaper than
  vision-based coordinate clicking for structured web tasks (forms, dashboards, bookings, research).
- Airtap already owns the hardest piece of Human Handoff: a real-time, low-latency phone cockpit
  with direct touch (`airtap/server/direct_input.py`) and H.264/JPEG live streaming (ADR 0002).
  Handing a CAPTCHA or 2FA prompt to the phone turns an agent-killing blocker into a 3-second tap.

## Engineering targets & not measured yet

- **Engineering target:**
  - Semantic DOM action execution `< 80 ms` per step once page is settled;
  - Challenge detection → phone handoff alert `< 500 ms`;
  - Human solve → automated workflow resume `< 1.0 s`.
- **Not measured yet:**
  - End-to-end handoff latency over LTE + Tailscale on the owner's iPhone.
  - Reliable detection precision/recall across real-world Cloudflare, reCAPTCHA, and SSO pages
    without false-positive pauses on normal login forms.
  - Memory footprint of keeping a warm Playwright browser context alongside ScreenCaptureKit H.264
    streaming on a 16 GB Mac.

## Alternatives considered & dissent

- **Controlling the user's live Safari/Chrome via AppleScript / CDP remote debugging:** Rejected as
  the default. Collides with the user's active session, exposes all personal cookies to every web
  task, and Chrome's remote debugging flags weaken browser isolation. (macOS AX/HID control of the
  user's foreground browser remains available when the user explicitly asks to act on an open tab.)
- **Third-party CAPTCHA solver APIs or stealth browser forks:** Rejected permanently. Creates legal
  and account-ban risk, leaks page/session data to third parties, and fails arms-race maintenance.
- **Dissent (kept):** An isolated profile means the user must sign in once per site inside
  Airtap's browser workspace rather than inheriting existing Safari logins. Accepted as a feature,
  not a bug: explicit opt-in per site limits blast radius and pairs naturally with Airtap Vault.

## What is given up

- Sites cannot be accessed using cookies from the user's personal Safari/Chrome profile without
  signing in once inside `~/.airtap/browser-profile/`.
- Fully unattended execution stops whenever a site presents a CAPTCHA or 2FA challenge until the
  user completes the handoff on their phone.
- Keeping a Chromium/WebKit Playwright binary installed adds disk footprint (~200–400 MB) and RAM
  usage while active (mitigated by lazy launch and idle shutdown).
