"""Tests for Airtap Vault zero-leakage secret isolation, domain policies, and audit hygiene."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from airtap.vault import (
    REDACTED_TOKEN,
    InMemoryVaultBackend,
    MacKeychainVaultBackend,
    VaultAccessPolicy,
    VaultBroker,
    VaultCategory,
    VaultPolicyEngine,
    VaultRef,
    domain_matches,
    normalize_domain,
    parse_vault_ref,
)


def test_vault_ref_validation_and_parsing() -> None:
    ref = VaultRef.build(
        "passwords",
        "github",
        label="GitHub Personal",
        allowed_domains=["https://GitHub.com/login", "*.github.com"],
        require_biometric=True,
    )
    assert ref.ref == "vault://passwords/github"
    assert ref.allowed_domains == ["github.com", "*.github.com"]
    assert parse_vault_ref(ref.ref) == ("passwords", "github")

    with pytest.raises(ValidationError):
        VaultRef(ref="vault://payments/github", category="passwords", alias="github", label="Bad")

    with pytest.raises(ValidationError):
        VaultRef(ref="vault://passwords/bad/alias", category="passwords", alias="bad/alias", label="Bad")

    with pytest.raises(ValueError):
        parse_vault_ref("https://passwords/github")


def test_llm_safe_listing_never_leaks_secret_values() -> None:
    broker = VaultBroker(backend=InMemoryVaultBackend())
    secret_pw = "ghp_SuperSecretPassword_987654321"
    secret_card = "4242-9999-8888-7777"

    broker.store_secret(
        VaultRef.build("passwords", "github", label="GitHub", allowed_domains=["github.com"]),
        secret_pw,
    )
    broker.store_secret(
        VaultRef.build("payments", "personal_card", label="Personal Card", allowed_domains=["checkout.stripe.com"]),
        secret_card,
    )

    refs = broker.list_llm_safe_refs()
    assert [r.ref for r in refs] == ["vault://passwords/github", "vault://payments/personal_card"]

    serialized = json.dumps([r.model_dump() for r in refs])
    assert secret_pw not in serialized
    assert secret_card not in serialized
    assert secret_pw not in repr(refs)
    assert secret_card not in repr(refs)


def test_strict_domain_matching_blocks_phishing_and_lookalikes() -> None:
    assert normalize_domain("https://GitHub.com:443/login?next=/") == "github.com"
    assert normalize_domain("user:pass@github.com") == ""

    assert domain_matches("https://github.com/login", ["github.com"])
    assert domain_matches("api.github.com", ["*.github.com"])
    assert not domain_matches("github.com.evil.com", ["github.com", "*.github.com"])
    assert not domain_matches("evil-github.com", ["github.com", "*.github.com"])
    assert not domain_matches("notgithub.com", ["github.com"])
    assert not domain_matches("github.com", ["*.github.com"])

    broker = VaultBroker()
    secret_pw = "ultra-secret-gh-token-42"
    broker.store_secret(
        VaultRef.build("passwords", "github", allowed_domains=["github.com"]),
        secret_pw,
    )

    captured: list[str] = []
    res = broker.resolve_for_trusted_sink(
        ref="vault://passwords/github",
        target_domain="https://github.com.phishing-site.tld/login",
        user_approved=True,
        biometric_verified=True,
        sink_fn=captured.append,
    )
    assert not res.ok
    assert res.reason.startswith("domain_mismatch:")
    assert captured == []


def test_high_sensitivity_categories_require_approval_and_biometric_even_if_policy_weakened() -> None:
    # Attempt to weaken policy for passwords and payments — hard security floor must override.
    weak_policies: dict[VaultCategory, VaultAccessPolicy] = {
        "passwords": VaultAccessPolicy(category="passwords", require_approval=False, require_biometric=False),
        "payments": VaultAccessPolicy(category="payments", require_approval=False, require_biometric=False),
        "api_keys": VaultAccessPolicy(category="api_keys", require_approval=False, require_biometric=False),
        "passkeys": VaultAccessPolicy(category="passkeys", require_approval=False, require_biometric=False),
    }
    engine = VaultPolicyEngine(policies=weak_policies)
    broker = VaultBroker(policy_engine=engine)

    broker.store_secret(
        VaultRef.build("passwords", "github", allowed_domains=["github.com"], require_biometric=False),
        "pw-secret-1",
    )
    broker.store_secret(
        VaultRef.build("payments", "personal_card", allowed_domains=["checkout.stripe.com"], require_biometric=False),
        "card-secret-2",
    )

    captured: list[str] = []
    # Missing user approval -> blocked
    r1 = broker.resolve_for_trusted_sink(
        "vault://passwords/github",
        "github.com",
        user_approved=False,
        biometric_verified=True,
        sink_fn=captured.append,
    )
    assert not r1.ok
    assert r1.reason == "user_approval_required"

    # Missing biometric verification -> blocked
    r2 = broker.resolve_for_trusted_sink(
        "vault://payments/personal_card",
        "checkout.stripe.com",
        user_approved=True,
        biometric_verified=False,
        sink_fn=captured.append,
    )
    assert not r2.ok
    assert r2.reason == "biometric_verification_required"
    assert captured == []

    # High-sensitivity ref without allowed_domains -> fail-closed
    broker.store_secret(VaultRef.build("api_keys", "unscoped", allowed_domains=[]), "sk-unscoped-999")
    r3 = broker.resolve_for_trusted_sink(
        "vault://api_keys/unscoped",
        "api.openai.com",
        user_approved=True,
        biometric_verified=True,
        sink_fn=captured.append,
    )
    assert not r3.ok
    assert r3.reason == "no_allowed_domains_configured"
    assert captured == []


def test_trusted_sink_receives_secret_while_return_and_audit_remain_opaque() -> None:
    broker = VaultBroker()
    secret_pw = "MyTopSecret!Pass#2026"
    broker.store_secret(
        VaultRef.build("passwords", "github", label="GitHub", allowed_domains=["github.com"]),
        secret_pw,
    )

    sink_received: list[str] = []

    def trusted_playwright_fill(value: str) -> str:
        sink_received.append(value)
        return f"filled:{value}"

    result = broker.resolve_for_trusted_sink(
        ref="vault://passwords/github",
        target_domain="https://github.com/login",
        user_approved=True,
        biometric_verified=True,
        sink_fn=trusted_playwright_fill,
    )

    assert result.ok is True
    assert sink_received == [secret_pw]
    assert secret_pw not in result.model_dump_json()
    assert secret_pw not in repr(result)

    # Audit log must record operations but NEVER contain the secret value.
    audit_json = json.dumps([e.model_dump() for e in broker.audit_log])
    assert secret_pw not in audit_json
    assert any(e.action == "resolve" and e.approved and e.domain == "github.com" for e in broker.audit_log)


def test_sink_exception_does_not_leak_secret_and_session_limit_enforced() -> None:
    engine = VaultPolicyEngine(
        policies={"passwords": VaultAccessPolicy(category="passwords", max_uses_per_session=1)},
    )
    broker = VaultBroker(policy_engine=engine)
    secret_pw = "DoNotLeakOnCrash_XYZ"
    broker.store_secret(
        VaultRef.build("passwords", "github", allowed_domains=["github.com"]),
        secret_pw,
    )

    def crashing_sink(value: str) -> None:
        raise RuntimeError(f"failed typing {value}")

    res_err = broker.resolve_for_trusted_sink(
        "vault://passwords/github",
        "github.com",
        user_approved=True,
        biometric_verified=True,
        sink_fn=crashing_sink,
    )
    assert not res_err.ok
    assert res_err.reason == "sink_error"
    assert secret_pw not in res_err.model_dump_json()
    assert secret_pw not in json.dumps([e.model_dump() for e in broker.audit_log])

    # First successful use consumes the single session slot.
    res_ok = broker.resolve_for_trusted_sink(
        "vault://passwords/github",
        "github.com",
        user_approved=True,
        biometric_verified=True,
        sink_fn=lambda _: None,
    )
    assert res_ok.ok

    # Second use exceeds max_uses_per_session.
    res_cap = broker.resolve_for_trusted_sink(
        "vault://passwords/github",
        "github.com",
        user_approved=True,
        biometric_verified=True,
        sink_fn=lambda _: None,
    )
    assert not res_cap.ok
    assert res_cap.reason == "session_use_limit_exceeded"


def test_redact_text_scrubs_session_resolved_secrets() -> None:
    broker = VaultBroker()
    secret_a = "sk-live-secret-alpha-12345"
    secret_b = "sk-live-secret-alpha-12345-extended"
    broker.store_secret(VaultRef.build("api_keys", "svc_a", allowed_domains=["api.example.com"]), secret_a)
    broker.store_secret(VaultRef.build("api_keys", "svc_b", allowed_domains=["api.example.com"]), secret_b)

    broker.resolve_for_trusted_sink("vault://api_keys/svc_a", "api.example.com", True, True, lambda _: None)
    broker.resolve_for_trusted_sink("vault://api_keys/svc_b", "api.example.com", True, True, lambda _: None)

    telemetry = f"Authorization: Bearer {secret_b} fallback={secret_a}"
    cleaned = broker.redact_text(telemetry)
    assert secret_a not in cleaned
    assert secret_b not in cleaned
    assert cleaned == f"Authorization: Bearer {REDACTED_TOKEN} fallback={REDACTED_TOKEN}"

    broker.clear_session_secrets()
    assert broker.redact_text(telemetry) == telemetry


def test_delete_secret_and_non_high_sensitivity_address() -> None:
    broker = VaultBroker()
    addr_ref = VaultRef.build("addresses", "home", allowed_domains=["shop.example.com"], require_biometric=False)
    broker.store_secret(addr_ref, "123 Market St, San Francisco, CA")

    filled: list[str] = []
    res = broker.resolve_for_trusted_sink(
        "vault://addresses/home",
        "shop.example.com",
        user_approved=False,
        biometric_verified=False,
        sink_fn=filled.append,
    )
    assert res.ok
    assert filled == ["123 Market St, San Francisco, CA"]

    assert broker.delete_secret("vault://addresses/home") is True
    assert broker.delete_secret("vault://addresses/home") is False
    assert broker.list_llm_safe_refs() == []


def test_mac_keychain_backend_linux_safety_and_mocked_darwin_ipc() -> None:
    backend = MacKeychainVaultBackend(bridge_path="/tmp/fake-bridge")

    with (
        patch("airtap.vault.broker.platform.system", return_value="Linux"),
        pytest.raises(RuntimeError, match="only supported on macOS"),
    ):
        backend.list_refs()

    def fake_run(cmd: list[str], *, input: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
        req = json.loads(input)
        op = req["op"]
        if op == "store":
            out = {"ok": True, "ref": req["ref"]}
        elif op == "list_refs":
            out = {
                "ok": True,
                "refs": [
                    {
                        "ref": "vault://passwords/github",
                        "category": "passwords",
                        "alias": "github",
                        "label": "GitHub",
                        "allowed_domains": ["github.com"],
                        "require_biometric": True,
                        "updated_ms": 1700000000000,
                    }
                ],
            }
        elif op == "resolve":
            out = {"ok": True, "value": "keychain-secret-val"}
        elif op == "delete":
            out = {"ok": True, "deleted": True}
        else:
            out = {"ok": False, "error": "unsupported"}
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=json.dumps(out), stderr="")

    with (
        patch("airtap.vault.broker.platform.system", return_value="Darwin"),
        patch("airtap.vault.broker.subprocess.run", side_effect=fake_run),
    ):
        stored = backend.store_secret(
            VaultRef.build("passwords", "github", label="GitHub", allowed_domains=["github.com"]),
            "keychain-secret-val",
        )
        assert stored.ref == "vault://passwords/github"
        listed = backend.list_refs()
        assert len(listed) == 1
        assert listed[0].ref == "vault://passwords/github"
        assert backend.resolve_secret("vault://passwords/github") == "keychain-secret-val"
        assert backend.delete_secret("vault://passwords/github") is True
