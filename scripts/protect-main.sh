#!/usr/bin/env bash
# Owner-only: creates the "protect-main" ruleset on the default branch.
# PRs only (0 approvals, solo maintainer), the `ci` check from GitHub Actions must pass,
# linear history, open review threads must be resolved, no force push, no deletion, no bypass.
#
# Usage: scripts/protect-main.sh [owner/repo]   (default: senoldogann/airtap)
set -euo pipefail

repo="${1:-senoldogann/airtap}"

gh api -X POST "repos/${repo}/rulesets" --input - --jq '{id, name, enforcement, rules: [.rules[].type]}' <<'JSON'
{
  "name": "protect-main",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [],
  "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "required_linear_history"},
    {
      "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true,
        "allowed_merge_methods": ["squash"]
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "do_not_enforce_on_create": false,
        "required_status_checks": [{"context": "ci", "integration_id": 15368}]
      }
    }
  ]
}
JSON
