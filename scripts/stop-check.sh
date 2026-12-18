#!/usr/bin/env bash
# Claude Code Stop hook: runs scripts/check.sh before an agent may end its turn.
#
# The check runs once per tree state (HEAD plus the uncommitted diff and new files of the code paths);
# a state that already passed is skipped in milliseconds. On failure the hook exits 2 and the check's
# output goes to the agent, which keeps working to fix it. After three failures in one session without
# a pass in between, it lets the turn end and says the check still fails, so the agent cannot loop forever.
set -euo pipefail

session="$(jq -r '.session_id // "no-session"' | tr -cd 'A-Za-z0-9_-')"

cd "$(git rev-parse --show-toplevel)"

state_dir="$(git rev-parse --git-dir)/airtap-check"
mkdir -p "$state_dir"

code_paths=(airtap tests frontend/src frontend/package.json scripts Makefile pyproject.toml uv.lock native macos)

tree_state() {
  {
    git rev-parse HEAD
    git diff HEAD -- "${code_paths[@]}"
    git ls-files --others --exclude-standard -- "${code_paths[@]}" | while IFS= read -r f; do
      printf '%s\n' "$f"
      shasum "$f"
    done
  } | shasum | cut -d' ' -f1
}

state="$(tree_state)"

if [[ -f "$state_dir/passed" && "$(cat "$state_dir/passed")" == "$state" ]]; then
  exit 0
fi

attempts_file="$state_dir/attempts-$session"
attempts=0
if [[ -f "$attempts_file" ]]; then
  attempts="$(cat "$attempts_file")"
fi

if out="$(scripts/check.sh 2>&1)"; then
  printf '%s' "$state" >"$state_dir/passed"
  rm -f "$state_dir"/attempts-*
  printf '{"systemMessage": "Validation passed (scripts/check.sh)"}\n'
  exit 0
fi

attempts=$((attempts + 1))
printf '%s' "$attempts" >"$attempts_file"

if ((attempts >= 3)); then
  rm -f "$attempts_file"
  printf '{"systemMessage": "Validation still FAILS after 3 attempts; run scripts/check.sh"}\n'
  exit 0
fi

{
  printf 'scripts/check.sh failed (attempt %s of 3). Fix the cause, then end the turn again.\n' "$attempts"
  printf '%s\n' "$out"
} >&2
exit 2
