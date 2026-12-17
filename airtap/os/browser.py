"""Adapter: read and set the front browser tab's URL through Apple Events (Safari, Google Chrome)."""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SAFARI_BUNDLE_ID = "com.apple.Safari"
CHROME_BUNDLE_ID = "com.google.Chrome"
PAGE_URL_TOKEN = "{page_url}"

_GET_SCRIPT: dict[str, str] = {
    SAFARI_BUNDLE_ID: 'tell application "Safari" to if (count of documents) > 0 then get URL of front document',
    CHROME_BUNDLE_ID: 'tell application "Google Chrome" to if (count of windows) > 0 then get URL of active tab of front window',
}
# The URL travels as an argument, never inside the script text.
_SET_SCRIPT: dict[str, str] = {
    SAFARI_BUNDLE_ID: 'on run argv\ntell application "Safari" to set URL of front document to item 1 of argv\nend run',
    CHROME_BUNDLE_ID: 'on run argv\ntell application "Google Chrome" to set URL of active tab of front window to item 1 of argv\nend run',
}


class BrowserUrlError(RuntimeError):
    """osascript could not read or set the tab's URL (not a scriptable browser, Automation permission
    missing, no window, or the browser did not answer)."""


def is_scriptable_browser(bundle_id: str) -> bool:
    return bundle_id in _GET_SCRIPT


def fill_page_url(template: str, page_url: str) -> str:
    """An open_url template that starts with ``{page_url}``, filled with the tab's current address.

    What follows the token is either query parameters ("&t=1560s", which win over the page's own, so a
    video already at t=300s moves) or a plain suffix. The planner could not know the address itself:
    prompt values are cut at 28 characters and Safari shows only the host, and it typed an invented
    YouTube id instead (real use, 2026-12-17)."""
    if not template.startswith(PAGE_URL_TOKEN):
        raise ValueError(f"{PAGE_URL_TOKEN} must open the URL: {template!r}")
    suffix = template[len(PAGE_URL_TOKEN) :]
    if not suffix.startswith(("&", "?")):
        return page_url + suffix
    extra = parse_qsl(suffix[1:], keep_blank_values=True)
    replaced = {key for key, _ in extra}
    parts = urlsplit(page_url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in replaced]
    return urlunsplit(parts._replace(query=urlencode(kept + extra)))


async def _osascript(script: str, args: list[str], timeout_s: float) -> str:
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", script, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise BrowserUrlError(f"osascript did not answer within {timeout_s} s") from exc
    if proc.returncode != 0:
        raise BrowserUrlError(f"osascript exit {proc.returncode}: {err.decode('utf-8', errors='replace').strip()}")
    return out.decode("utf-8", errors="replace").strip()


async def front_url(bundle_id: str, timeout_s: float) -> str:
    """The front tab's URL ("" when the browser has no window).

    Safari's address bar shows only the host in compact mode, so the AX tree could not tell whether a
    click navigated: a nav click that opened a menu passed as "went to the Mac page" (action eval, 2026-12-17)."""
    script = _GET_SCRIPT.get(bundle_id)
    if script is None:
        raise BrowserUrlError(f"{bundle_id or 'the front app'} is not Safari or Google Chrome")
    return await _osascript(script, [], timeout_s)


async def set_front_url(bundle_id: str, url: str, timeout_s: float) -> None:
    """Navigate the front tab itself, so the page it replaces (a playing video) does not keep running in another tab."""
    script = _SET_SCRIPT.get(bundle_id)
    if script is None:
        raise BrowserUrlError(f"{bundle_id or 'the front app'} is not Safari or Google Chrome")
    await _osascript(script, [url], timeout_s)
