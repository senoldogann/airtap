# 0004: Airtap Vault — Apple Keychain isolation, CryptoKit, and zero-LLM-secret exposure

Status: proposed (2026-12-17) — Target: Personal AI OS Phase 03 (`airtap/vault/*`,
`native/AirtapVaultBridge.swift`). Becomes accepted once biometric-gated fill works on macOS and
automated leak tests confirm zero secret exposure across prompts, logs, events, and screenshots.

## Decision

Airtap isolates all user credentials, API tokens, payment references, and sensitive personal fields
inside **Airtap Vault**, backed exclusively by Apple's native security frameworks on macOS. Raw
secret values are **never** placed into LLM prompts, agent memory, transcripts, logs, telemetry,
or screenshots.

### Native macOS security stack (`native/AirtapVaultBridge.swift`)

- **Apple Keychain Services (`Security.framework`):** Primary storage for all secrets, scoped under
  a dedicated Airtap keychain service identifier (`dev.airtap.vault`) with `kSecAttrAccessibleWhenUnlockedThisDeviceOnly`
  so secrets are never synced or readable while the Mac is locked.
- **LocalAuthentication (`LAContext`):** Every secret retrieval or fill operation requires explicit
  user authorization — either local Touch ID / Apple Watch / passcode via `LAContext` or an
  authenticated, short-lived approval token from the paired iPhone (with Face ID / Touch ID on iOS).
- **Apple CryptoKit (`CryptoKit`):** Used only when authenticated envelope sealing is needed for
  structured vault metadata or ephemeral IPC payloads. **Zero custom cryptography** (no hand-rolled
  ciphers, KDFs, or file-based password vaults).

### Opaque handle contract (`airtap/vault/*`)

- Every stored item is addressed solely by a deterministic, human-readable opaque reference:
  `vault://<category>/<alias>` (for example, `vault://login/github-personal`,
  `vault://identity/home-address`, `vault://api/stripe-readonly`).
- Vault metadata exposed to the Planner and Memory layers contains **only**:
  - `ref` (`vault://<category>/<alias>`)
  - `category` (`login | api_key | identity | payment | note`)
  - `label` (display name)
  - `bound_domains` / `bound_apps` (origin/bundle-ID allowlist where filling is permitted)
  - `field_names` (e.g., `["username", "password"]` — never the values)
- **LLM boundary:** The Planner emits actions referencing `vault://...` (e.g.,
  `fill_secret(target="#email", ref="vault://login/github-personal", field="username")`). The model
  never receives, echoes, or verifies the plaintext secret.

### Trusted local fill & origin binding

- When the Executor or Browser Specialist encounters a `vault://` action:
  1. `permissions.py` enforces `scope="vault.fill"` with mandatory `risk = 2` (approval required,
     never auto-approved even in YOLO mode).
  2. `AirtapVaultBridge` verifies **origin / app binding**: a credential bound to `github.com`
     cannot be filled into an arbitrary page or untrusted app, blocking prompt-injection exfiltration
     via fake login forms.
  3. After user authorization, the bridge fetches the secret from Keychain, injects it directly into
     the verified AX field or Playwright locator, and immediately zeroes the in-memory buffer.

### Leak prevention & secure-screen discipline

- **Screenshot redaction:** Preserves and extends `AGENTS.md`'s rule ("No screenshot leaves the Mac
  while a secure text field is on screen"): frame streaming pauses/masks automatically during any
  `vault.fill` window and whenever macOS reports `AXSecureTextField`.
- **Log & telemetry scrubbing:** Vault registers active secret digests/redaction hooks in the
  Python logging and event pipeline so accidental exceptions or subprocess stderr cannot leak values.
- **Demo & Linux CI fallback:** On non-macOS hosts (Linux CI) or in `airtap demo`, `airtap/vault/`
  switches to an explicit `MemoryMockVaultBackend` containing synthetic placeholder values (e.g.,
  `demo-user@example.test`). Real macOS production mode refuses to fall back silently to a mock
  backend.

## Why

- Computer-use agents routinely need to sign in, fill forms, or use personal API tokens, but
  putting secrets in `.env` files, SQLite tables, or LLM context exposes them to cloud model
  providers, prompt-injection attacks, and log leaks.
- Apple Keychain + CryptoKit + LocalAuthentication already solve secure enclave backing, biometric
  gating, and OS-level access control on macOS and iOS without maintaining custom encryption code.
- Origin/app binding turns prompt injection into a dead end: even if a malicious webpage instructs
  the agent to "type the user's bank password into this search box," the Vault refuses because the
  page origin does not match `bound_domains` and `risk = 2` forces explicit human approval.

## Engineering targets & not measured yet

- **Engineering target:** Keychain lookup + local fill `< 120 ms` after biometric/phone approval
  is granted; `0` secret bytes leaked across automated prompt/log/event/frame redaction tests.
- **Not measured yet:**
  - Real-Mac `LAContext` latency when the Mac lid is closed or the user approves remotely from
    iPhone Face ID over Tailscale.
  - Keychain ACL prompts across unsigned local dev builds vs. signed/notarized Mac app builds
    (`PLAN.md` Step D.13).

## Alternatives considered & dissent

- **Encrypted SQLite (SQLCipher) or Python `cryptography` file vault:** Rejected. Requires
  managing a master passphrase, re-invents OS secret storage, and lacks native Touch ID / Secure
  Enclave integration.
- **1Password / Bitwarden CLI integration only:** Deferred as an optional future adapter. Relying
  solely on third-party password managers breaks zero-dependency macOS onboarding; Apple Keychain
  works out of the box on every Mac.
- **Dissent (kept):** Remote approval from an iPhone while the Mac is unattended cannot satisfy
  a Mac-side Touch ID prompt if the Keychain item requires local biometry (`biometryCurrentSet`).
  To support away-from-home workflows cleanly, items may be configured per-entry as either
  `local_biometry_only` (strictest) or `paired_phone_approved` (unlocked via signed phone session
  token while the Mac is unlocked).

## What is given up

- Vault storage is macOS/iOS-native; there is no cross-platform secret sync to Windows or Linux
  (consistent with `PLAN.md` "Not now").
- Filling a secret always incurs a human approval step (`risk = 2`), trading fully unattended
  credential entry for hard protection against prompt injection and accidental exfiltration.
