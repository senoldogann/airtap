"""Pydantic v2 models for Airtap Vault metadata, policies, and audit entries.

Security invariant: none of these models ever store or serialize raw secret values.
LLMs and telemetry layers only ever handle opaque ``vault://<category>/<alias>`` references.
"""

from __future__ import annotations

import re
import time
from typing import Literal, cast, get_args
from urllib.parse import urlparse

from pydantic import BaseModel, Field, model_validator

VaultCategory = Literal["passwords", "identity", "api_keys", "addresses", "documents", "payments", "passkeys"]

VALID_CATEGORIES: frozenset[str] = frozenset(get_args(VaultCategory))
HIGH_SENSITIVITY_CATEGORIES: frozenset[VaultCategory] = frozenset({"payments", "passwords", "api_keys", "passkeys"})

_ALIAS_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_VAULT_PREFIX = "vault://"


def now_ms() -> int:
    return int(time.time() * 1000)


def normalize_domain_pattern(raw: str) -> str:
    """Normalize a domain or wildcard domain pattern (e.g. ``*.github.com``) to lowercase."""
    candidate = raw.strip().lower()
    if not candidate:
        raise ValueError("Domain pattern must not be empty")
    if candidate.startswith("*."):
        host = candidate[2:].rstrip(".")
        if not host or "/" in host or "*" in host or ":" in host or " " in host:
            raise ValueError(f"Invalid wildcard domain pattern: {raw!r}")
        return f"*.{host}"
    if "://" in candidate:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower().rstrip(".")
    else:
        parsed = urlparse(f"https://{candidate}")
        host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "*" in host or " " in host:
        raise ValueError(f"Invalid domain pattern: {raw!r}")
    return host


def parse_vault_ref(ref: str) -> tuple[VaultCategory, str]:
    """Parse ``vault://<category>/<alias>`` into ``(category, alias)``."""
    if not ref.startswith(_VAULT_PREFIX):
        raise ValueError(f"Vault ref must start with {_VAULT_PREFIX!r}: {ref!r}")
    remainder = ref[len(_VAULT_PREFIX) :]
    parts = remainder.split("/")
    if len(parts) != 2:
        raise ValueError(f"Vault ref must have format 'vault://<category>/<alias>': {ref!r}")
    category_raw, alias = parts
    if category_raw not in VALID_CATEGORIES:
        raise ValueError(f"Unknown vault category {category_raw!r} in ref {ref!r}")
    if not _ALIAS_RE.match(alias):
        raise ValueError(f"Invalid vault alias {alias!r} in ref {ref!r}")
    return cast(VaultCategory, category_raw), alias


class VaultRef(BaseModel):
    """LLM-safe opaque reference to a secret stored in the Airtap Vault."""

    ref: str
    category: VaultCategory
    alias: str
    label: str = ""
    allowed_domains: list[str] = Field(default_factory=list)
    require_biometric: bool = True
    updated_ms: int = Field(default_factory=now_ms)

    @model_validator(mode="after")
    def _validate_ref_and_domains(self) -> VaultRef:
        if not _ALIAS_RE.match(self.alias):
            raise ValueError(f"Invalid vault alias: {self.alias!r}")
        expected = f"vault://{self.category}/{self.alias}"
        if self.ref != expected:
            raise ValueError(f"VaultRef.ref must equal {expected!r}, got {self.ref!r}")
        self.allowed_domains = [normalize_domain_pattern(d) for d in self.allowed_domains]
        return self

    @classmethod
    def build(
        cls,
        category: VaultCategory,
        alias: str,
        *,
        label: str = "",
        allowed_domains: list[str] | None = None,
        require_biometric: bool = True,
    ) -> VaultRef:
        """Construct a validated ``VaultRef`` from category and alias."""
        return cls(
            ref=f"vault://{category}/{alias}",
            category=category,
            alias=alias,
            label=label or alias,
            allowed_domains=list(allowed_domains or []),
            require_biometric=require_biometric,
        )


class VaultAccessPolicy(BaseModel):
    """Access control policy governing a vault category."""

    category: VaultCategory
    allowed_domains: list[str] = Field(default_factory=list)
    require_approval: bool = True
    require_biometric: bool = True
    max_uses_per_session: int = Field(default=5, ge=1)

    @model_validator(mode="after")
    def _normalize_domains(self) -> VaultAccessPolicy:
        self.allowed_domains = [normalize_domain_pattern(d) for d in self.allowed_domains]
        return self


class VaultPolicyDecision(BaseModel):
    """Result of evaluating a vault access request against ``VaultPolicyEngine``."""

    allowed: bool
    reason: str
    require_approval: bool = True
    require_biometric: bool = True


class VaultAuditEntry(BaseModel):
    """Immutable audit record for vault operations. NEVER stores secret values."""

    ts_ms: int = Field(default_factory=now_ms)
    ref: str
    domain: str
    action: str
    approved: bool
    reason: str = ""


class VaultResolveResult(BaseModel):
    """Opaque status returned after trusted-sink resolution. NEVER contains secret data."""

    ok: bool
    ref: str
    domain: str
    reason: str = ""
    audit_ts_ms: int = Field(default_factory=now_ms)
