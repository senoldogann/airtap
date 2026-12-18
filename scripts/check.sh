#!/usr/bin/env bash
# One-command validation that never touches the Mac's screen, input or capture: safe while the phone
# drives the Mac. Prints one line per gate, the failing gate's output, and exits non-zero on the first
# failure.
#
# Gates: ruff lint and format, basedpyright, the screen-free pytest suite, the frontend type check.
# When frontend/ differs from main (or has uncommitted changes) it also builds the UI and runs the
# phone e2e tests in headless WebKit. The build writes airtap/ui/dist, which the running server serves.
#
# Usage: scripts/check.sh   (or: make check)
# Full local CI, including Swift builds and capture tests: scripts/ci-local.sh (not while the phone is in use).
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

log_dir="$(mktemp -d)"
trap 'rm -rf "$log_dir"' EXIT

gate() {
  local name="$1"
  shift
  local log="$log_dir/gate.log"
  local started=$SECONDS
  if "$@" >"$log" 2>&1; then
    printf 'ok    %-28s %3ds\n' "$name" $((SECONDS - started))
    return 0
  fi
  printf 'FAIL  %-28s %3ds\n' "$name" $((SECONDS - started))
  printf -- '--- %s: %s\n' "$name" "$*"
  tail -n 80 "$log"
  printf -- '--- check failed at gate: %s\n' "$name"
  exit 1
}

# Tests that drive the real daemon (capture, input) are left out; CI runs them on Linux.
screen_free_pytest() {
  .venv/bin/pytest -q -p no:cacheprovider \
    --ignore tests/test_h264_stream.py \
    --ignore tests/test_direct_input.py \
    --ignore tests/test_action_verify.py
}

h264_without_capture() {
  .venv/bin/pytest -q -p no:cacheprovider tests/test_h264_stream.py \
    -k "not real_encoder and not interrupted_before and not survives_another and not drops_a_frame"
}

frontend_changed() {
  if ! git rev-parse --verify --quiet main >/dev/null; then
    return 0
  fi
  ! git diff --quiet main...HEAD -- frontend/ ||
    ! git diff --quiet HEAD -- frontend/ ||
    [[ -n "$(git ls-files --others --exclude-standard -- frontend/src)" ]]
}

webkit_e2e() {
  AIRTAP_E2E=1 .venv/bin/pytest -q -p no:cacheprovider \
    tests/test_direct_mode_webkit.py tests/test_profile_webkit.py tests/test_planner_picker_webkit.py \
    tests/test_mobile_controls_webkit.py tests/test_voice_capture_webkit.py \
    tests/test_activity_webkit.py tests/test_mobile_theme_edges_webkit.py tests/test_ask_webkit.py
}

gate "ruff lint" .venv/bin/ruff check airtap tests
gate "ruff format" .venv/bin/ruff format --check airtap tests
gate "basedpyright" .venv/bin/basedpyright
gate "pytest (screen-free)" screen_free_pytest
gate "pytest (h264, no capture)" h264_without_capture
gate "frontend typecheck" pnpm -s -C frontend exec tsc -b --noEmit

if frontend_changed; then
  gate "frontend unit tests" node --test frontend/tests/*.test.mjs
  gate "frontend build" pnpm -s -C frontend build
  gate "phone e2e (WebKit)" webkit_e2e
else
  printf 'skip  %-28s (frontend/ unchanged vs main)\n' "frontend build + e2e"
fi

printf 'Validation passed\n'
