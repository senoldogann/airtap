"""Trusted local VaultBroker and platform-safe backends for Airtap Vault.

Core invariant: raw secret values are NEVER returned to the LLM or callers of
``VaultBroker.resolve_for_trusted_sink``. Secrets are resolved on demand inside
the broker after policy + domain + biometric/user approval checks, passed directly
to a trusted local sink callback (e.g. Playwright input fill or local HTTP header),
immediately discarded, and registered for session log redaction.
"""

from __future__ import annotations

import json
import platform
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from airtap.vault.models import VaultAuditEntry, VaultRef, VaultResolveResult, now_ms
from airtap.vault.permissions import VaultPolicyEngine, normalize_domain

REDACTED_TOKEN = "[REDACTED:VAULT]"


@runtime_checkable
class VaultBackend(Protocol):
    """Storage backend protocol for Airtap Vault."""

    def list_refs(self) -> list[VaultRef]:
        """Return metadata-only references for all stored secrets."""
        ...

    def store_secret(self, vault_ref: VaultRef, secret_value: str) -> VaultRef:
        """Store or update a secret under ``vault_ref`` and return stored metadata."""
        ...

    def resolve_secret(self, ref: str, *, require_biometric: bool = True, reason: str = "") -> str:
        """Resolve raw secret value for ``ref`` or raise ``KeyError``."""
        ...

    def delete_secret(self, ref: str) -> bool:
        """Delete the secret for ``ref``. Returns True if it existed."""
        ...


class InMemoryVaultBackend:
    """In-memory mock backend for Linux, CI, tests, and ``airtap demo``."""

    def __init__(self) -> None:
        self._refs: dict[str, VaultRef] = {}
        self._secrets: dict[str, str] = {}

    def list_refs(self) -> list[VaultRef]:
        return [self._refs[key].model_copy(deep=True) for key in sorted(self._refs)]

    def store_secret(self, vault_ref: VaultRef, secret_value: str) -> VaultRef:
        stored = vault_ref.model_copy(deep=True, update={"updated_ms": now_ms()})
        self._refs[stored.ref] = stored
        self._secrets[stored.ref] = secret_value
        return stored.model_copy(deep=True)

    def resolve_secret(self, ref: str, *, require_biometric: bool = True, reason: str = "") -> str:
        _ = (require_biometric, reason)
        if ref not in self._secrets:
            raise KeyError(f"Unknown vault ref: {ref}")
        return self._secrets[ref]

    def delete_secret(self, ref: str) -> bool:
        existed = ref in self._refs or ref in self._secrets
        self._refs.pop(ref, None)
        self._secrets.pop(ref, None)
        return existed


class MacKeychainVaultBackend:
    """macOS Keychain + CryptoKit + LocalAuthentication backend via ``AirtapVaultBridge``.

    Invokes the compiled Swift helper subprocess ONLY when ``platform.system() == 'Darwin'``.
    On non-macOS hosts, calling any operation raises ``RuntimeError`` without spawning a process.
    """

    def __init__(self, bridge_path: str | Path | None = None, *, timeout_s: float = 30.0) -> None:
        self._bridge_path = Path(bridge_path) if bridge_path is not None else Path("native/AirtapVaultBridge")
        self._timeout_s = timeout_s

    def _invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        if platform.system() != "Darwin":
            raise RuntimeError("MacKeychainVaultBackend is only supported on macOS (Darwin)")
        completed = subprocess.run(
            [str(self._bridge_path)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=self._timeout_s,
            check=False,
        )
        raw_out = completed.stdout.strip()
        if not raw_out:
            err = completed.stderr.strip() or f"exit_code={completed.returncode}"
            raise RuntimeError(f"AirtapVaultBridge returned empty output: {err}")
        response = json.loads(raw_out)
        if not isinstance(response, dict):
            raise RuntimeError("AirtapVaultBridge returned non-object JSON")
        if not response.get("ok"):
            err_msg = str(response.get("error") or "unknown_bridge_error")
            if err_msg == "not_found":
                raise KeyError(str(payload.get("ref") or ""))
            raise RuntimeError(f"AirtapVaultBridge error: {err_msg}")
        return response

    def list_refs(self) -> list[VaultRef]:
        response = self._invoke({"op": "list_refs"})
        raw_refs = response.get("refs") or []
        return [VaultRef.model_validate(item) for item in raw_refs]

    def store_secret(self, vault_ref: VaultRef, secret_value: str) -> VaultRef:
        stored = vault_ref.model_copy(deep=True, update={"updated_ms": now_ms()})
        self._invoke(
            {
                "op": "store",
                "ref": stored.ref,
                "category": stored.category,
                "alias": stored.alias,
                "label": stored.label,
                "allowed_domains": stored.allowed_domains,
                "require_biometric": stored.require_biometric,
                "updated_ms": stored.updated_ms,
                "value": secret_value,
            }
        )
        return stored

    def resolve_secret(self, ref: str, *, require_biometric: bool = True, reason: str = "") -> str:
        response = self._invoke(
            {
                "op": "resolve",
                "ref": ref,
                "require_biometric": require_biometric,
                "reason": reason or f"Authorize Airtap Vault access for {ref}",
            }
        )
        value = response.get("value")
        if not isinstance(value, str):
            raise RuntimeError("AirtapVaultBridge did not return a string secret value")
        return value

    def delete_secret(self, ref: str) -> bool:
        response = self._invoke({"op": "delete", "ref": ref})
        return bool(response.get("deleted", False))

    def seal_document(self, ref: str, plaintext_b64: str) -> str:
        """Encrypt a base64-encoded document using Apple CryptoKit AES-GCM in the Swift bridge."""
        response = self._invoke({"op": "seal_document", "ref": ref, "plaintext_b64": plaintext_b64})
        sealed = response.get("sealed_b64")
        if not isinstance(sealed, str):
            raise RuntimeError("AirtapVaultBridge did not return sealed_b64")
        return sealed

    def open_document(self, ref: str, sealed_b64: str, *, require_biometric: bool = True, reason: str = "") -> str:
        """Decrypt a sealed document via Apple CryptoKit AES-GCM after optional biometric auth."""
        response = self._invoke(
            {
                "op": "open_document",
                "ref": ref,
                "sealed_b64": sealed_b64,
                "require_biometric": require_biometric,
                "reason": reason or f"Authorize Airtap Vault document access for {ref}",
            }
        )
        plaintext = response.get("plaintext_b64")
        if not isinstance(plaintext, str):
            raise RuntimeError("AirtapVaultBridge did not return plaintext_b64")
        return plaintext


class VaultBroker:
    """Trusted local broker enforcing zero-leakage secret isolation."""

    def __init__(
        self,
        backend: VaultBackend | None = None,
        policy_engine: VaultPolicyEngine | None = None,
    ) -> None:
        self._backend: VaultBackend = backend if backend is not None else InMemoryVaultBackend()
        self._policy: VaultPolicyEngine = policy_engine if policy_engine is not None else VaultPolicyEngine()
        self._audit_log: list[VaultAuditEntry] = []
        self._session_secrets: set[str] = set()

    @property
    def policy_engine(self) -> VaultPolicyEngine:
        return self._policy

    @property
    def audit_log(self) -> list[VaultAuditEntry]:
        """Return a copy of audit entries. Audit entries NEVER contain secret values."""
        return [entry.model_copy(deep=True) for entry in self._audit_log]

    def _record_audit(self, *, ref: str, domain: str, action: str, approved: bool, reason: str) -> VaultAuditEntry:
        entry = VaultAuditEntry(
            ref=ref,
            domain=domain,
            action=action,
            approved=approved,
            reason=self.redact_text(reason),
        )
        self._audit_log.append(entry)
        return entry

    def _find_ref(self, ref: str) -> VaultRef | None:
        for item in self._backend.list_refs():
            if item.ref == ref:
                return item
        return None

    def list_llm_safe_refs(self) -> list[VaultRef]:
        """Return metadata-only ``VaultRef`` objects safe to include in LLM context."""
        refs = self._backend.list_refs()
        self._record_audit(ref="vault://*", domain="local", action="list", approved=True, reason=f"count={len(refs)}")
        return refs

    def store_secret(self, vault_ref: VaultRef, secret_value: str) -> VaultRef:
        """Store a secret in the backend and return metadata-only ``VaultRef``."""
        stored = self._backend.store_secret(vault_ref, secret_value)
        self._record_audit(ref=stored.ref, domain="local", action="store", approved=True, reason="stored")
        return stored

    def delete_secret(self, ref: str) -> bool:
        """Delete a secret by reference and record an audit entry."""
        deleted = self._backend.delete_secret(ref)
        self._record_audit(
            ref=ref,
            domain="local",
            action="delete",
            approved=deleted,
            reason="deleted" if deleted else "not_found",
        )
        return deleted

    def resolve_for_trusted_sink(
        self,
        ref: str,
        target_domain: str,
        user_approved: bool,
        biometric_verified: bool,
        sink_fn: Callable[[str], Any],
    ) -> VaultResolveResult:
        """Resolve ``ref`` and pass the raw secret directly to ``sink_fn``, never returning it.

        Returns an opaque ``VaultResolveResult`` indicating only whether injection succeeded.
        """
        normalized_domain = normalize_domain(target_domain)
        vault_ref = self._find_ref(ref)
        if vault_ref is None:
            entry = self._record_audit(
                ref=ref,
                domain=normalized_domain or target_domain,
                action="resolve",
                approved=False,
                reason="ref_not_found",
            )
            return VaultResolveResult(
                ok=False,
                ref=ref,
                domain=normalized_domain,
                reason="ref_not_found",
                audit_ts_ms=entry.ts_ms,
            )

        decision = self._policy.evaluate(
            vault_ref,
            target_domain,
            user_approved=user_approved,
            biometric_verified=biometric_verified,
        )
        if not decision.allowed:
            entry = self._record_audit(
                ref=ref,
                domain=normalized_domain or target_domain,
                action="resolve",
                approved=False,
                reason=decision.reason,
            )
            return VaultResolveResult(
                ok=False,
                ref=ref,
                domain=normalized_domain,
                reason=decision.reason,
                audit_ts_ms=entry.ts_ms,
            )

        secret_value: str | None = None
        try:
            secret_value = self._backend.resolve_secret(
                ref,
                require_biometric=decision.require_biometric,
                reason=f"Fill {vault_ref.label or ref} on {normalized_domain}",
            )
            if secret_value:
                self._session_secrets.add(secret_value)
            sink_fn(secret_value)
        except KeyError:
            entry = self._record_audit(
                ref=ref,
                domain=normalized_domain,
                action="resolve",
                approved=False,
                reason="ref_not_found",
            )
            return VaultResolveResult(
                ok=False,
                ref=ref,
                domain=normalized_domain,
                reason="ref_not_found",
                audit_ts_ms=entry.ts_ms,
            )
        except Exception:
            entry = self._record_audit(
                ref=ref,
                domain=normalized_domain,
                action="resolve",
                approved=False,
                reason="sink_error",
            )
            return VaultResolveResult(
                ok=False,
                ref=ref,
                domain=normalized_domain,
                reason="sink_error",
                audit_ts_ms=entry.ts_ms,
            )
        finally:
            secret_value = None

        self._policy.record_use(ref)
        entry = self._record_audit(
            ref=ref,
            domain=normalized_domain,
            action="resolve",
            approved=True,
            reason="injected_to_trusted_sink",
        )
        return VaultResolveResult(
            ok=True,
            ref=ref,
            domain=normalized_domain,
            reason="injected_to_trusted_sink",
            audit_ts_ms=entry.ts_ms,
        )

    def redact_text(self, text: str) -> str:
        """Strip any known session-resolved secret values from logs or telemetry."""
        if not text or not self._session_secrets:
            return text
        redacted = text
        for secret in sorted(self._session_secrets, key=len, reverse=True):
            if secret and secret in redacted:
                redacted = redacted.replace(secret, REDACTED_TOKEN)
        return redacted

    def clear_session_secrets(self) -> None:
        """Clear tracked session secrets and reset per-session usage counters."""
        self._session_secrets.clear()
        self._policy.reset_session()
