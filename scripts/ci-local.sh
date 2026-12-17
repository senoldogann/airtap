#!/usr/bin/env bash
# Local CI: the same gates as .github/workflows/ci.yml, run on this Mac before every push.
#
# Usage: scripts/ci-local.sh            # Python + Swift + secrets; iOS only if ios/ changed vs origin/main
#        AIRTAP_CI_IOS=1 scripts/ci-local.sh   # always build the iOS app
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

step() { printf '\n==> %s\n' "$1"; }

step "ruff lint"
.venv/bin/ruff check airtap tests

step "ruff format"
.venv/bin/ruff format --check airtap tests

step "basedpyright"
.venv/bin/basedpyright

step "pytest"
.venv/bin/pytest -q

step "swift: daemon"
make native

step "swift: HUD"
make hud

ios_changed() {
  if ! git rev-parse --verify --quiet origin/main >/dev/null; then
    return 0
  fi
  ! git diff --quiet origin/main...HEAD -- ios/ || ! git diff --quiet HEAD -- ios/
}

if [[ "${AIRTAP_CI_IOS:-0}" == "1" ]] || ios_changed; then
  step "iOS simulator build (unsigned)"
  make ios
else
  step "iOS build skipped (ios/ unchanged vs origin/main)"
fi

step "gitleaks (tracked files)"
gitleaks git --no-banner --redact .

printf '\nlocal CI passed\n'
