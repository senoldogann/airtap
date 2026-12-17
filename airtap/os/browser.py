"""Adapter: read and set the front browser tab's URL through Apple Events (Safari, Google Chrome)."""

from __future__ import annotations

import asyncio
from urllib.parse import SplitResult, parse_qsl, urlencode, urlsplit, urlunsplit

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


def normalize_host(url_or_host: str) -> str:
    """Extract a normalized lowercase host without leading 'www.' or port."""
    raw = url_or_host.strip().lower()
    if not raw:
        return ""
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _split_url(raw_url: str) -> SplitResult:
    stripped = raw_url.strip()
    return urlsplit(stripped if "://" in stripped else f"https://{stripped}")


def host_matches(tab_url: str, target_host_or_url: str) -> bool:
    """True when tab_url's normalized host exactly equals target_host_or_url's host (no subdomain match)."""
    tab_host = normalize_host(tab_url)
    wanted = normalize_host(target_host_or_url)
    if not tab_host or not wanted:
        return False
    return tab_host == wanted


def tab_matches_for_reuse(tab_url: str, target_url: str) -> bool:
    """True when an open tab may be focused instead of opening target_url in a new tab.

    Requires exact normalized host equality. Reuse is allowed when target_url is a homepage
    (empty or "/" path with no query or fragment) or when both URLs have the same normalized
    path (trailing slash stripped) and query string.
    """
    if not host_matches(tab_url, target_url):
        return False
    target_parts = _split_url(target_url)
    if target_parts.path in ("", "/") and not target_parts.query and not target_parts.fragment:
        return True
    tab_parts = _split_url(tab_url)
    return tab_parts.path.rstrip("/") == target_parts.path.rstrip("/") and tab_parts.query == target_parts.query


# Tab listing & host-matched focus/close (idea from github.com/kenveroworks/benson, MIT).
# Host matching happens in Python via host_matches() so lookalike hosts and query strings never false-match.
_LIST_TABS_SCRIPT: dict[str, str] = {
    SAFARI_BUNDLE_ID: (
        'tell application "Safari"\n'
        '  set out to ""\n'
        "  repeat with wi from 1 to count of windows\n"
        "    set w to window wi\n"
        "    repeat with ti from 1 to count of tabs of w\n"
        "      set u to URL of tab ti of w\n"
        "      if u is not missing value then\n"
        '        set out to out & wi & "\\t" & ti & "\\t" & u & "\\n"\n'
        "      end if\n"
        "    end repeat\n"
        "  end repeat\n"
        "  return out\n"
        "end tell"
    ),
    CHROME_BUNDLE_ID: (
        'tell application "Google Chrome"\n'
        '  set out to ""\n'
        "  repeat with wi from 1 to count of windows\n"
        "    set w to window wi\n"
        "    repeat with ti from 1 to count of tabs of w\n"
        "      set u to URL of tab ti of w\n"
        "      if u is not missing value then\n"
        '        set out to out & wi & "\\t" & ti & "\\t" & u & "\\n"\n'
        "      end if\n"
        "    end repeat\n"
        "  end repeat\n"
        "  return out\n"
        "end tell"
    ),
}

_ACTIVATE_TAB_SCRIPT: dict[str, str] = {
    SAFARI_BUNDLE_ID: (
        "on run argv\n"
        "set wi to (item 1 of argv) as integer\n"
        "set ti to (item 2 of argv) as integer\n"
        'tell application "Safari"\n'
        "  set w to window wi\n"
        "  set current tab of w to tab ti of w\n"
        "  set index of w to 1\n"
        "  activate\n"
        "end tell\n"
        "end run"
    ),
    CHROME_BUNDLE_ID: (
        "on run argv\n"
        "set wi to (item 1 of argv) as integer\n"
        "set ti to (item 2 of argv) as integer\n"
        'tell application "Google Chrome"\n'
        "  set w to window wi\n"
        "  set active tab index of w to ti\n"
        "  set index of w to 1\n"
        "  activate\n"
        "end tell\n"
        "end run"
    ),
}

_CLOSE_INDEXED_TAB_SCRIPT: dict[str, str] = {
    SAFARI_BUNDLE_ID: (
        "on run argv\n"
        "set wi to (item 1 of argv) as integer\n"
        "set ti to (item 2 of argv) as integer\n"
        'tell application "Safari"\n'
        "  close tab ti of window wi\n"
        "end tell\n"
        "end run"
    ),
    CHROME_BUNDLE_ID: (
        "on run argv\n"
        "set wi to (item 1 of argv) as integer\n"
        "set ti to (item 2 of argv) as integer\n"
        'tell application "Google Chrome"\n'
        "  close tab ti of window wi\n"
        "end tell\n"
        "end run"
    ),
}


def parse_tab_listing(raw: str) -> list[tuple[int, int, str]]:
    """Parse ``window_idx\\ttab_idx\\turl`` lines emitted by _LIST_TABS_SCRIPT."""
    tabs: list[tuple[int, int, str]] = []
    for line in raw.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        if parts[0].isdigit() and parts[1].isdigit():
            tabs.append((int(parts[0]), int(parts[1]), parts[2].strip()))
    return tabs


def find_tab_by_host(tabs: list[tuple[int, int, str]], host: str) -> tuple[int, int, str] | None:
    """Return the first ``(window_idx, tab_idx, url)`` whose host strictly matches ``host``."""
    for entry in tabs:
        if host_matches(entry[2], host):
            return entry
    return None


def find_reusable_tab(tabs: list[tuple[int, int, str]], target_url: str) -> tuple[int, int, str] | None:
    """Return the first ``(window_idx, tab_idx, url)`` eligible for reuse by ``target_url``."""
    for entry in tabs:
        if tab_matches_for_reuse(entry[2], target_url):
            return entry
    return None


async def focus_tab_by_host(bundle_id: str, host: str, timeout_s: float) -> bool:
    """Activate an existing tab in Safari or Chrome whose host strictly matches ``host``."""
    list_script = _LIST_TABS_SCRIPT.get(bundle_id)
    act_script = _ACTIVATE_TAB_SCRIPT.get(bundle_id)
    if list_script is None or act_script is None or not normalize_host(host):
        return False
    raw = await _osascript(list_script, [], timeout_s)
    match = find_tab_by_host(parse_tab_listing(raw), host)
    if match is None:
        return False
    await _osascript(act_script, [str(match[0]), str(match[1])], timeout_s)
    return True


async def focus_reusable_tab(bundle_id: str, target_url: str, timeout_s: float) -> bool:
    """Activate an existing tab in Safari or Chrome eligible for reuse by ``target_url``."""
    list_script = _LIST_TABS_SCRIPT.get(bundle_id)
    act_script = _ACTIVATE_TAB_SCRIPT.get(bundle_id)
    if list_script is None or act_script is None or not normalize_host(target_url):
        return False
    raw = await _osascript(list_script, [], timeout_s)
    match = find_reusable_tab(parse_tab_listing(raw), target_url)
    if match is None:
        return False
    await _osascript(act_script, [str(match[0]), str(match[1])], timeout_s)
    return True


async def close_tab_by_host(bundle_id: str, host: str, timeout_s: float) -> bool:
    """Close the first open tab in Safari or Chrome whose host strictly matches ``host``."""
    list_script = _LIST_TABS_SCRIPT.get(bundle_id)
    close_script = _CLOSE_INDEXED_TAB_SCRIPT.get(bundle_id)
    if list_script is None or close_script is None or not normalize_host(host):
        return False
    raw = await _osascript(list_script, [], timeout_s)
    match = find_tab_by_host(parse_tab_listing(raw), host)
    if match is None:
        return False
    await _osascript(close_script, [str(match[0]), str(match[1])], timeout_s)
    return True
