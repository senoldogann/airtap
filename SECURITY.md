# Security Policy

Airtap lets a phone drive a Mac: it posts keyboard and mouse input and streams the screen. Bugs in
pairing, the input gate, or the stream are security bugs.

## Reporting a vulnerability

Report privately through GitHub: **Security → Report a vulnerability** on this repository
(private vulnerability reporting). Do not open a public issue.

Include what an attacker can do, the steps to reproduce, and the affected commit. You will get an
answer within 7 days.

## In scope

- Pairing token handling, the `/ws/control` and `/ws/stream` websockets, the tunnel mode
- The safety gate: actions with risk ≥ 2 must pause for approval on the phone; STOP must halt
- Screenshots leaving the Mac while a secure text field is on screen
- The native daemon (`native/airtap-mac.swift`) and HUD (`macos/AirtapHUD.swift`)

## Supported versions

Only the latest commit on `main` is supported.
