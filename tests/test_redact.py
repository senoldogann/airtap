"""Secrets on screen never reach a prompt: the masking every snapshot passes through."""

import pytest

from airtap.models import AXNode, DesktopSnapshot
from airtap.redact import REDACTED, passes_luhn, redact_secrets

# Built at run time so the secret scanner never sees a token-shaped literal in the repo.
_BODY = "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"
_SECRETS: tuple[str, ...] = (
    "sk-" + "ant-" + _BODY,
    "sk-" + "proj-" + _BODY,
    "gh" + "p_" + _BODY,
    "github" + "_pat_" + _BODY,
    "AI" + "za" + _BODY,
    "xo" + "xb-" + "1234567890-" + _BODY,
    "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "ey" + "J" + _BODY[:12] + "." + _BODY[:14] + "." + _BODY[:16],
    "Bear" + "er " + _BODY,
    "postgres://admin:" + _BODY[:10] + "@db.internal",
    "-----BEGIN " + "PRIVATE KEY-----\n" + _BODY + "\n-----END " + "PRIVATE KEY-----",
)


@pytest.mark.parametrize("secret", _SECRETS)
def test_secret_is_masked_inside_surrounding_text(secret: str) -> None:
    masked = redact_secrets(f"export TOKEN={secret} # local")
    assert secret not in masked
    assert REDACTED in masked
    assert masked.startswith("export TOKEN=")


@pytest.mark.parametrize(
    "text",
    [
        "Sign in to GitHub",
        "Order 2026121712345 shipped",
        "+90 532 123 45 67",
        "skip-navigation-link-for-accessibility",
        "Bearer token docs",
    ],
)
def test_ordinary_text_is_unchanged(text: str) -> None:
    assert redact_secrets(text) == text


def test_card_numbers_are_masked_only_when_luhn_valid() -> None:
    assert passes_luhn("4111111111111111")
    assert not passes_luhn("4111111111111112")
    assert redact_secrets("Card 4111 1111 1111 1111 exp") == f"Card {REDACTED} exp"
    assert redact_secrets("Ref 4111 1111 1111 1112") == "Ref 4111 1111 1111 1112"


def test_snapshot_from_daemon_json_never_carries_a_secret_into_the_prompt() -> None:
    """The daemon sends raw titles and values; the planner prompt is built from the parsed snapshot."""
    secret = _SECRETS[0]
    node = AXNode.model_validate(
        {"id": "#1", "role": "AXStaticText", "title": f"key {secret}", "value": secret, "x": 0, "y": 0, "w": 10, "h": 10}
    )
    snap = DesktopSnapshot(window_title=f".env - {secret}", elements=[node])
    prompt_text = snap.compact_ax_text() + "\n" + node.compact_line()
    assert secret not in prompt_text
    assert secret not in snap.model_dump_json()
