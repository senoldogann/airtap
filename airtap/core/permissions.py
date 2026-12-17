"""Code-enforced PermissionEngine with hard safety floors for Personal AI OS."""

from __future__ import annotations

import re
from collections.abc import Iterable
from fnmatch import fnmatchcase

from airtap.core.models import (
    PermissionAction,
    PermissionDecision,
    PermissionRule,
    PermissionScope,
    RiskLevel,
)

# Catastrophic system/disk destruction or credential exfiltration patterns -> HARD DENY.
_HARD_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bmkfs(\.[a-z0-9_+-]+)?\b", re.I), "Filesystem formatting (mkfs) is blocked"),
    (re.compile(r"\bdd\s+if=", re.I), "Raw block-device write (dd if=) is blocked"),
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(/(\s|$)|/\*|~/?(\s|$)|\$HOME/?(\s|$))", re.I), "Root/home recursive wipe is blocked"),
    (re.compile(r"\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+(/(\s|$)|/\*|~/?(\s|$)|\$HOME/?(\s|$))", re.I), "Root/home recursive wipe is blocked"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "Fork bomb pattern is blocked"),
    (
        re.compile(
            r"\b(curl|wget|nc|ncat|scp|rsync|sftp)\b[^\n]*"
            r"(id_rsa|id_ed25519|\.ssh|\.aws/credentials|\.env\b|keychain|/etc/shadow|api[_-]?key|secret|token|password)",
            re.I,
        ),
        "Potential credential exfiltration command is blocked",
    ),
    (
        re.compile(
            r"(cat|head|tail|base64)\s+[^\n]*(id_rsa|id_ed25519|\.ssh|\.aws/credentials|/etc/shadow)"
            r"[^\n]*\|\s*(curl|wget|nc|ncat)",
            re.I,
        ),
        "Piped credential exfiltration is blocked",
    ),
)

# Destructive or privileged shell/file operations -> ALWAYS escalate to risk=2 + explicit approval.
_DESTRUCTIVE_ESCALATION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\b", re.I), "Recursive forced deletion (rm -rf) requires explicit approval"),
    (re.compile(r"\brm\s+-[a-z]*f[a-z]*r[a-z]*\b", re.I), "Recursive forced deletion (rm -fr) requires explicit approval"),
    (
        re.compile(r"\brm\s+.*--recursive.*--force\b|\brm\s+.*--force.*--recursive\b", re.I),
        "Recursive forced deletion requires explicit approval",
    ),
    (re.compile(r"\bsudo\b", re.I), "Privileged execution (sudo) requires explicit approval"),
    (re.compile(r"\bchmod\s+(-R\s+)?777\b", re.I), "World-writable permission change (chmod 777) requires explicit approval"),
    (re.compile(r"\b(curl|wget)\b[^\n]*\|\s*(sh|bash|zsh)\b", re.I), "Piping remote script into shell requires explicit approval"),
)

_ACTION_PRECEDENCE: dict[PermissionAction, int] = {
    "allow": 1,
    "ask": 2,
    "deny": 3,
}

_GLOB_META = frozenset({"*", "?", "["})


def _pattern_matches(pattern: str, target: str) -> bool:
    pat = pattern.strip().lower()
    tgt = target.strip().lower()
    if pat == "*":
        return True
    if any(ch in pat for ch in _GLOB_META):
        return fnmatchcase(tgt, pat)
    return pat in tgt


class PermissionEngine:
    """Deterministic permission evaluator with code-level non-overridable safety invariants."""

    def __init__(self, rules: Iterable[PermissionRule] | None = None) -> None:
        self._rules: dict[str, PermissionRule] = {}
        if rules is not None:
            for rule in rules:
                self.add_rule(rule)

    def add_rule(self, rule: PermissionRule) -> None:
        """Add or replace a permission rule by rule_id."""
        self._rules[rule.rule_id] = rule.model_copy(deep=True)

    def remove_rule(self, rule_id: str) -> bool:
        """Remove a permission rule by rule_id. Returns True if removed."""
        return self._rules.pop(rule_id, None) is not None

    def list_rules(self, scope: PermissionScope | None = None) -> list[PermissionRule]:
        """List configured rules, optionally filtered by scope."""
        rules = list(self._rules.values())
        if scope is not None:
            rules = [r for r in rules if r.scope == scope]
        return [r.model_copy(deep=True) for r in rules]

    def _match_rule(self, scope: PermissionScope, target: str) -> PermissionRule | None:
        best: PermissionRule | None = None
        for rule in self._rules.values():
            if not rule.enabled or rule.scope != scope:
                continue
            if not _pattern_matches(rule.pattern, target):
                continue
            if best is None or _ACTION_PRECEDENCE[rule.action] > _ACTION_PRECEDENCE[best.action]:
                best = rule
        return best

    def evaluate(
        self,
        scope: PermissionScope,
        target: str,
        risk_hint: RiskLevel = 0,
    ) -> PermissionDecision:
        """Deterministically evaluate whether an action is allowed, requires approval, or is denied.

        Code-level safety invariants (cannot be bypassed by any 'allow' rule):
        - ``payments`` and ``vault`` secret fill ALWAYS require explicit approval (risk=2, biometric).
        - Destructive shell/file patterns (``rm -rf``, ``sudo``, ``mkfs``, ``dd if=``, credential exfil)
          ALWAYS escalate to risk=2 (``ask`` or ``deny``).
        """
        matched = self._match_rule(scope, target)
        matched_id = matched.rule_id if matched is not None else None

        # 1. Explicit deny rule always wins immediately.
        if matched is not None and matched.action == "deny":
            return PermissionDecision(
                allowed=False,
                requires_approval=False,
                require_biometric=False,
                risk=2,
                reason=matched.description or f"Denied by rule {matched.rule_id}",
                matched_rule_id=matched_id,
            )

        # 2. Hard-deny invariants for catastrophic shell/file commands and credential exfiltration.
        if scope in ("shell", "files"):
            for pattern, reason in _HARD_DENY_PATTERNS:
                if pattern.search(target):
                    return PermissionDecision(
                        allowed=False,
                        requires_approval=False,
                        require_biometric=False,
                        risk=2,
                        reason=reason,
                        matched_rule_id=matched_id,
                    )

        # 3. Hard approval floor for payments and vault secret fill (cannot be bypassed by allow rules).
        if scope == "payments":
            return PermissionDecision(
                allowed=False,
                requires_approval=True,
                require_biometric=True,
                risk=2,
                reason="Payments always require explicit user approval and biometric verification",
                matched_rule_id=matched_id,
            )

        if scope == "vault":
            return PermissionDecision(
                allowed=False,
                requires_approval=True,
                require_biometric=True,
                risk=2,
                reason="Vault secret access/fill always requires explicit user approval and biometric verification",
                matched_rule_id=matched_id,
            )

        # 4. Destructive shell/file escalation floor (cannot be bypassed by allow rules).
        if scope in ("shell", "files"):
            for pattern, reason in _DESTRUCTIVE_ESCALATION_PATTERNS:
                if pattern.search(target):
                    return PermissionDecision(
                        allowed=False,
                        requires_approval=True,
                        require_biometric=bool(matched.require_biometric) if matched is not None else False,
                        risk=2,
                        reason=reason,
                        matched_rule_id=matched_id,
                    )

        # 5. Caller-supplied high-risk hint escalates to explicit approval.
        if risk_hint >= 2:
            return PermissionDecision(
                allowed=False,
                requires_approval=True,
                require_biometric=bool(matched.require_biometric) if matched is not None else False,
                risk=2,
                reason="High-risk action (risk_hint=2) requires explicit user approval",
                matched_rule_id=matched_id,
            )

        # 6. Apply matched user rule if present.
        if matched is not None:
            if matched.action == "allow":
                return PermissionDecision(
                    allowed=True,
                    requires_approval=False,
                    require_biometric=matched.require_biometric,
                    risk=risk_hint,
                    reason=matched.description or f"Allowed by rule {matched.rule_id}",
                    matched_rule_id=matched_id,
                )
            ask_risk: RiskLevel = 1 if risk_hint == 0 else risk_hint
            return PermissionDecision(
                allowed=False,
                requires_approval=True,
                require_biometric=matched.require_biometric,
                risk=ask_risk,
                reason=matched.description or f"Approval required by rule {matched.rule_id}",
                matched_rule_id=matched_id,
            )

        # 7. Default fail-closed behavior when no rule matches.
        default_risk: RiskLevel = 1 if risk_hint == 0 else risk_hint
        return PermissionDecision(
            allowed=False,
            requires_approval=True,
            require_biometric=False,
            risk=default_risk,
            reason=f"No matching allow rule for scope '{scope}'; explicit approval required",
            matched_rule_id=None,
        )
