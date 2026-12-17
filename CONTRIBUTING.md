# Contributing

## Setup

```bash
uv sync --all-extras
make hooks        # pre-push hook runs local CI
make native hud
```

## Before you open a PR

Run `make ci`. It runs the same gates as GitHub Actions: ruff (lint and format), basedpyright
(0 errors), pytest, the Swift daemon and HUD builds, an unsigned iOS simulator build when `ios/`
changed, and gitleaks.

## Rules

- Branch from `main` (`feat/…`, `fix/…`, `chore/…`), one change per PR, Conventional Commit titles.
- `main` is protected: PRs only, linear history (squash merge), the `ci` check must pass.
- Every bug fix ships with the test that would have caught it.
- The wire protocol changes only together with its schema and the tests of every client.
- `airtap demo` keeps working with zero API keys.
- Never commit API keys, `.env` files, or `ios/Airtap/Config/Local.xcconfig`.

Engineering rules and the working loop: [AGENTS.md](AGENTS.md). Roadmap: [PLAN.md](PLAN.md).
