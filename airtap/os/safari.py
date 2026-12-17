"""Adapter: read Safari's front document URL through Apple Events."""

from __future__ import annotations

import asyncio

SAFARI_BUNDLE_ID = "com.apple.Safari"
_FRONT_URL_SCRIPT = 'tell application "Safari" to if (count of documents) > 0 then get URL of front document'


class SafariUrlError(RuntimeError):
    """osascript could not read Safari's URL (Automation permission missing, Safari busy or not running)."""


async def safari_front_url(timeout_s: float) -> str:
    """The URL of Safari's front document ("" when no document is open).

    Safari's address bar shows only the host in compact mode, so the AX tree could not tell whether a
    click navigated: a nav click that opened a menu passed as "went to the Mac page" (action eval, 2026-12-17)."""
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", _FRONT_URL_SCRIPT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise SafariUrlError(f"osascript did not answer within {timeout_s} s") from exc
    if proc.returncode != 0:
        raise SafariUrlError(f"osascript exit {proc.returncode}: {err.decode('utf-8', errors='replace').strip()}")
    return out.decode("utf-8", errors="replace").strip()
