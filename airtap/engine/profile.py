"""The owner's profile: what they wrote about themselves, so the planner can fill forms and personalise.

The text is the owner's own and trusted (unlike screen text). It lives in ``~/.airtap/profile.md`` (0600), never
in git, and reaches the planner's model with every goal: the phone says so where it is edited. A secret pasted
into it is refused rather than stored, so it never reaches a model.
"""

from __future__ import annotations

import os
from pathlib import Path

from airtap.redact import redact_secrets

PROFILE_MAX_CHARS = 4000
"""About 1k tokens: on the Terra route the first token's time did not depend on prompt size (6.6k-36k tokens)."""


class ProfileError(ValueError):
    """The profile text cannot be saved as given."""


def clean_profile(text: str) -> str:
    """The text as it is stored: line endings normalised, outer blank space removed; pure.

    Raises ProfileError when it is too long or holds a secret (API key, token, private key, card number)."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) > PROFILE_MAX_CHARS:
        raise ProfileError(f"profile is {len(cleaned)} characters; the limit is {PROFILE_MAX_CHARS}")
    if redact_secrets(cleaned) != cleaned:
        raise ProfileError("profile holds a secret (key, token or card number): remove it, the planner's model reads this text")
    return cleaned


def profile_block(profile: str) -> str | None:
    """The prompt block for a non-empty profile; pure."""
    return f"USER_PROFILE (written by the user about themselves):\n{profile}" if profile else None


class ProfileStore:
    """Reads and writes the profile file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> str:
        """The stored profile, or "" when the owner has not written one."""
        if not self.path.exists():
            return ""
        return clean_profile(self.path.read_text(encoding="utf-8"))

    def save(self, text: str) -> str:
        """Store ``text`` (cleaned) readable by the owner only, and return what was stored."""
        cleaned = clean_profile(text)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(cleaned)
        tmp.replace(self.path)
        return cleaned
