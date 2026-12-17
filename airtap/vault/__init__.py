"""Airtap Vault — zero-leakage secret isolation and trusted-sink broker."""

from __future__ import annotations

from airtap.vault.broker import (
    REDACTED_TOKEN,
    InMemoryVaultBackend,
    MacKeychainVaultBackend,
    VaultBackend,
    VaultBroker,
)
from airtap.vault.models import (
    HIGH_SENSITIVITY_CATEGORIES,
    VALID_CATEGORIES,
    VaultAccessPolicy,
    VaultAuditEntry,
    VaultCategory,
    VaultPolicyDecision,
    VaultRef,
    VaultResolveResult,
    parse_vault_ref,
)
from airtap.vault.permissions import (
    VaultPolicyEngine,
    default_vault_policies,
    domain_matches,
    normalize_domain,
)

__all__ = [
    "HIGH_SENSITIVITY_CATEGORIES",
    "InMemoryVaultBackend",
    "MacKeychainVaultBackend",
    "REDACTED_TOKEN",
    "VALID_CATEGORIES",
    "VaultAccessPolicy",
    "VaultAuditEntry",
    "VaultBackend",
    "VaultBroker",
    "VaultCategory",
    "VaultPolicyDecision",
    "VaultPolicyEngine",
    "VaultRef",
    "VaultResolveResult",
    "default_vault_policies",
    "domain_matches",
    "normalize_domain",
    "parse_vault_ref",
]
