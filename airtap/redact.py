"""Mask secrets in screen text before it leaves the Mac.

Every element title, value and window title the planner, the reflex or the phone sees passes
through `redact_secrets`. The token shapes follow the privacy redactor of Benson
(https://github.com/kenveroworks/benson, Sources/Jarvis/Security/PrivacyRedactor.swift, MIT).
"""

import re

REDACTED = "[REDACTED_SECRET]"

_SECRET_PATTERNS: tuple[str, ...] = (
    r"(?s:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$))",
    r"(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis|amqp|https?)://[^:\s/@]+:[^@\s/]+@",
    r"sk-(?:ant-|proj-|live-|test-|or-v1-)?[A-Za-z0-9_\-]{16,}",
    r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",
    r"whsec_[A-Za-z0-9]{16,}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{22,}",
    r"glpat-[A-Za-z0-9_\-]{20,}",
    r"hf_[A-Za-z0-9]{20,}",
    r"npm_[A-Za-z0-9]{20,}",
    r"pypi-[A-Za-z0-9_\-]{20,}",
    r"AIza[0-9A-Za-z\-_]{20,}",
    r"vck_[A-Za-z0-9_\-]{20,}",
    r"AWS_SECRET_ACCESS_KEY\s*[:=]\s*['\"]?[A-Za-z0-9/+=]{32,}['\"]?",
    r"(?:AKIA|ASIA)[0-9A-Z]{16}",
    r"xox[baprs]-[0-9A-Za-z\-]{12,}",
    r"gsk_[A-Za-z0-9]{20,}",
    r"xai-[A-Za-z0-9]{20,}",
    r"(?:Bearer|Basic)\s+[A-Za-z0-9\-_.+/=]{16,}",
    r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
)

SECRET_RE = re.compile("(?:" + "|".join(_SECRET_PATTERNS) + ")")
_CARD_CANDIDATE_RE = re.compile(r"\b\d(?:[ \-]?\d){12,18}\b")


def passes_luhn(digits: str) -> bool:
    """Whether a digit string carries a valid Luhn check digit, as every payment card number does."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = int(char)
        if index % 2 == 1:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"[ \-]", "", match.group(0))
    return REDACTED if passes_luhn(digits) else match.group(0)


def redact_secrets(text: str) -> str:
    """The text with every API key, token, private key, credentialed URL and card number replaced."""
    masked = SECRET_RE.sub(REDACTED, text)
    return _CARD_CANDIDATE_RE.sub(_mask_card, masked)
