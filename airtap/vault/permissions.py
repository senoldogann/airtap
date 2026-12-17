"""Policy and strict domain-matching engine for Airtap Vault secret isolation."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlparse

from airtap.vault.models import (
    HIGH_SENSITIVITY_CATEGORIES,
    VaultAccessPolicy,
    VaultCategory,
    VaultPolicyDecision,
    VaultRef,
    normalize_domain_pattern,
)


def normalize_domain(target: str) -> str:
    """Extract and normalize a lowercase hostname from a domain or URL.

    Rejects embedded credentials (``user@host``), wildcards, whitespace, or empty hosts.
    """
    raw = target.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    if "://" in raw:
        parsed = urlparse(raw)
    else:
        parsed = urlparse(f"https://{raw}")
    if parsed.username or parsed.password:
        return ""
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "*" in host:
        return ""
    return host


def domain_matches(target_domain: str, allowed_patterns: list[str]) -> bool:
    """Return True iff ``target_domain`` strictly matches at least one allowed pattern.

    - Exact pattern ``github.com`` matches only ``github.com`` (never ``github.com.evil.com`` or ``evil-github.com``).
    - Wildcard pattern ``*.github.com`` matches ``api.github.com`` and ``a.b.github.com``,
      never ``github.com.evil.com`` or ``evilgithub.com``.
    """
    host = normalize_domain(target_domain)
    if not host or not allowed_patterns:
        return False
    for raw_pattern in allowed_patterns:
        try:
            pattern = normalize_domain_pattern(raw_pattern)
        except ValueError:
            continue
        if pattern.startswith("*."):
            suffix = pattern[1:]  # ".example.com"
            if host.endswith(suffix) and len(host) > len(suffix):
                return True
        elif host == pattern:
            return True
    return False


def default_vault_policies() -> dict[VaultCategory, VaultAccessPolicy]:
    """Return conservative default policies for every vault category."""
    return {
        "payments": VaultAccessPolicy(
            category="payments",
            require_approval=True,
            require_biometric=True,
            max_uses_per_session=2,
        ),
        "passwords": VaultAccessPolicy(
            category="passwords",
            require_approval=True,
            require_biometric=True,
            max_uses_per_session=5,
        ),
        "api_keys": VaultAccessPolicy(
            category="api_keys",
            require_approval=True,
            require_biometric=True,
            max_uses_per_session=10,
        ),
        "passkeys": VaultAccessPolicy(
            category="passkeys",
            require_approval=True,
            require_biometric=True,
            max_uses_per_session=5,
        ),
        "identity": VaultAccessPolicy(
            category="identity",
            require_approval=True,
            require_biometric=False,
            max_uses_per_session=10,
        ),
        "addresses": VaultAccessPolicy(
            category="addresses",
            require_approval=False,
            require_biometric=False,
            max_uses_per_session=20,
        ),
        "documents": VaultAccessPolicy(
            category="documents",
            require_approval=True,
            require_biometric=True,
            max_uses_per_session=5,
        ),
    }


class VaultPolicyEngine:
    """Enforces approval, biometric, domain-scoping, and session-rate policies.

    Hard security floor: ``payments``, ``passwords``, ``api_keys``, and ``passkeys``
    ALWAYS require both explicit user approval and biometric verification, regardless
    of custom policy overrides.
    """

    def __init__(self, policies: Mapping[VaultCategory, VaultAccessPolicy] | None = None) -> None:
        self._policies: dict[VaultCategory, VaultAccessPolicy] = default_vault_policies()
        if policies:
            for category, policy in policies.items():
                self._policies[category] = policy
        self._session_uses: dict[str, int] = {}

    def get_policy(self, category: VaultCategory) -> VaultAccessPolicy:
        """Return the effective policy for ``category`` with hard security floors applied."""
        base = self._policies[category]
        if category in HIGH_SENSITIVITY_CATEGORIES:
            return base.model_copy(update={"require_approval": True, "require_biometric": True})
        return base.model_copy()

    def set_policy(self, policy: VaultAccessPolicy) -> None:
        """Register or override a category policy (high-sensitivity floors still apply)."""
        self._policies[policy.category] = policy

    def session_use_count(self, ref: str) -> int:
        return self._session_uses.get(ref, 0)

    def record_use(self, ref: str) -> int:
        count = self._session_uses.get(ref, 0) + 1
        self._session_uses[ref] = count
        return count

    def reset_session(self) -> None:
        self._session_uses.clear()

    def evaluate(
        self,
        vault_ref: VaultRef,
        target_domain: str,
        *,
        user_approved: bool,
        biometric_verified: bool,
        session_uses: int | None = None,
    ) -> VaultPolicyDecision:
        """Evaluate whether ``vault_ref`` may be injected into ``target_domain``."""
        policy = self.get_policy(vault_ref.category)
        need_approval = policy.require_approval or (vault_ref.category in HIGH_SENSITIVITY_CATEGORIES)
        need_biometric = policy.require_biometric or vault_ref.require_biometric or (vault_ref.category in HIGH_SENSITIVITY_CATEGORIES)

        normalized_target = normalize_domain(target_domain)
        if not normalized_target:
            return VaultPolicyDecision(
                allowed=False,
                reason="invalid_target_domain",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        # Enforce strict domain scoping.
        ref_domains = vault_ref.allowed_domains
        policy_domains = policy.allowed_domains

        if not ref_domains and not policy_domains and vault_ref.category in HIGH_SENSITIVITY_CATEGORIES:
            return VaultPolicyDecision(
                allowed=False,
                reason="no_allowed_domains_configured",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        if ref_domains and not domain_matches(normalized_target, ref_domains):
            return VaultPolicyDecision(
                allowed=False,
                reason=f"domain_mismatch:{normalized_target}",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        if policy_domains and not domain_matches(normalized_target, policy_domains):
            return VaultPolicyDecision(
                allowed=False,
                reason=f"policy_domain_mismatch:{normalized_target}",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        # Enforce explicit user approval and biometric verification.
        if need_approval and not user_approved:
            return VaultPolicyDecision(
                allowed=False,
                reason="user_approval_required",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        if need_biometric and not biometric_verified:
            return VaultPolicyDecision(
                allowed=False,
                reason="biometric_verification_required",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        # Enforce per-session usage cap.
        uses = self._session_uses.get(vault_ref.ref, 0) if session_uses is None else session_uses
        if uses >= policy.max_uses_per_session:
            return VaultPolicyDecision(
                allowed=False,
                reason="session_use_limit_exceeded",
                require_approval=need_approval,
                require_biometric=need_biometric,
            )

        return VaultPolicyDecision(
            allowed=True,
            reason="approved",
            require_approval=need_approval,
            require_biometric=need_biometric,
        )
