"""Stable accessibility element fingerprints (pure)."""

from __future__ import annotations

import hashlib


def make_ax_fingerprint(role: str, title: str, x: int, y: int, screen_w: int, screen_h: int) -> str:
    """Stable element fingerprint resilient to BFS renumbering."""
    rx = int((x / max(1, screen_w)) * 20)
    ry = int((y / max(1, screen_h)) * 20)
    raw = f"{role}|{title.strip().lower()[:48]}|{rx}:{ry}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
