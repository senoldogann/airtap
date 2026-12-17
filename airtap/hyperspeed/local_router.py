"""Deterministic, model-free local command router (Turkish & English).

Dispatches common single-intent desktop and browser commands in under 10 ms
without invoking an LLM. Ambiguous, multi-clause, or destructive goals return
``None`` so they always pass through the Reflex / Safety Gate.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Literal

from airtap.models import ExpectAssertion, MacroPlan, MacroStep

# ---------------------------------------------------------------------------
# Safety & Multi-Clause Guards
# ---------------------------------------------------------------------------

_DESTRUCTIVE_PATTERN = re.compile(
    r"(?<!\w)(?:"
    r"sil\w*|delete\w*|remove\w*|kaldır\w*|kaldir\w*|"
    r"gönder\w*|gonder\w*|send\w*|"
    r"öde\w*|ode\w*|pay\w*|satın\s+al\w*|satin\s+al\w*|buy\w*|purchase\w*|transfer\w*|havale\w*|"
    r"format\w*|sıfırla\w*|sifirla\w*|reset\w*|çöp\w*|trash\w*|"
    r"onayla\w*|confirm\w*|yayınla\w*|yayinla\w*|publish\w*|imzala\w*|sign\w*|"
    r"sudo|chmod|rm"
    r")(?!\w)",
    re.IGNORECASE,
)

_PROTECTED_CLOSE_TARGETS = re.compile(
    r"(?<!\w)(?:airtap|terminal|iterm2?|shell|mac|bilgisayar\w*|sistem\w*|system)(?!\w)",
    re.IGNORECASE,
)

_CLOSE_VERB_PATTERN = re.compile(
    r"(?<!\w)(?:kapat\w*|close\w*|quit\w*|exit\w*|kill\w*|sonlandır\w*|sonlandir\w*)(?!\w)",
    re.IGNORECASE,
)

_MULTI_CLAUSE_PATTERN = re.compile(
    r"(?<!\w)(?:ve|sonra|ardından|ardindan|önce|once|and|then|after|afterwards)(?!\w)|[;\n]|->",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# App Name Normalization (Turkish suffixes + common macOS aliases)
# ---------------------------------------------------------------------------

# Strips Turkish accusative / dative suffixes with apostrophe:
# Safari'yi, Finder'ı, Chrome'u, Slack'e, Notes'a, Terminal'i, etc.
_TR_APOSTROPHE_SUFFIX = re.compile(
    r"['’](?:y?[iıuü]|y?[ae]|d[ae]n|t[ae]n)$",
    re.IGNORECASE,
)

# Common app aliases (lowercase normalized key -> canonical macOS app name).
_APP_ALIASES: dict[str, str] = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "slack": "Slack",
    "finder": "Finder",
    "terminal": "Terminal",
    "iterm": "iTerm",
    "iterm2": "iTerm",
    "notes": "Notes",
    "notlar": "Notes",
    "spotify": "Spotify",
    "mail": "Mail",
    "messages": "Messages",
    "mesajlar": "Messages",
    "calendar": "Calendar",
    "takvim": "Calendar",
    "settings": "System Settings",
    "system settings": "System Settings",
    "ayarlar": "System Settings",
    "sistem ayarları": "System Settings",
    "sistem ayarlari": "System Settings",
    "arc": "Arc",
    "firefox": "Firefox",
    "cursor": "Cursor",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "xcode": "Xcode",
    "figma": "Figma",
    "notion": "Notion",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "discord": "Discord",
    "zoom": "zoom.us",
    "music": "Music",
    "müzik": "Music",
    "muzik": "Music",
    "photos": "Photos",
    "fotoğraflar": "Photos",
    "fotograflar": "Photos",
    "preview": "Preview",
    "önizleme": "Preview",
    "onizleme": "Preview",
    "calculator": "Calculator",
    "hesap makinesi": "Calculator",
    "activity monitor": "Activity Monitor",
}

# Unapostrophized Turkish accusative suffixes allowed ONLY when stripping reveals a known alias.
_TR_BARE_SUFFIXES: tuple[str, ...] = ("yi", "yı", "yu", "yü", "i", "ı", "u", "ü", "ya", "ye", "a", "e")

# ---------------------------------------------------------------------------
# Command Patterns
# ---------------------------------------------------------------------------

_URL_TOKEN = r"(?:https?://[^\s]+|(?:www\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z]{2,})(?:/[^\s]*)?)"

_EN_OPEN_URL_RE = re.compile(
    rf"^(?:open|go\s+to|visit|browse(?:\s+to)?|navigate\s+to)\s+(?P<url>{_URL_TOKEN})$",
    re.IGNORECASE,
)
_TR_OPEN_URL_RE = re.compile(
    rf"^(?P<url>{_URL_TOKEN})(?:['’](?:y?[iıuü]|y?[ae]))?\s+(?:aç|ac|git)$",
    re.IGNORECASE,
)
_BARE_HTTP_URL_RE = re.compile(r"^(?P<url>https?://[^\s]+)$", re.IGNORECASE)

_EN_LAUNCH_APP_RE = re.compile(r"^(?:launch|start)\s+(?P<app>.+?)$", re.IGNORECASE)
_EN_FOCUS_APP_RE = re.compile(r"^(?:open|focus|switch\s+to|show)\s+(?P<app>.+?)$", re.IGNORECASE)
_TR_LAUNCH_APP_RE = re.compile(r"^(?P<app>.+?)\s+(?:başlat|baslat)$", re.IGNORECASE)
_TR_FOCUS_APP_RE = re.compile(r"^(?P<app>.+?)\s+(?:aç|ac|geç|gec|odaklan|göster|goster)$", re.IGNORECASE)

# Exact normalized phrases -> (rule_name, summary, list[MacroStep])
_EXACT_COMMANDS: dict[str, tuple[str, str, list[MacroStep]]] = {
    # Scroll down / up / left / right
    "aşağı kaydır": ("scroll_down", "Scroll down", [MacroStep(op="scroll", dx=0, dy=-420, risk=0)]),
    "asagi kaydir": ("scroll_down", "Scroll down", [MacroStep(op="scroll", dx=0, dy=-420, risk=0)]),
    "scroll down": ("scroll_down", "Scroll down", [MacroStep(op="scroll", dx=0, dy=-420, risk=0)]),
    "page down": ("scroll_down", "Scroll down", [MacroStep(op="scroll", dx=0, dy=-420, risk=0)]),
    "yukarı kaydır": ("scroll_up", "Scroll up", [MacroStep(op="scroll", dx=0, dy=420, risk=0)]),
    "yukari kaydir": ("scroll_up", "Scroll up", [MacroStep(op="scroll", dx=0, dy=420, risk=0)]),
    "scroll up": ("scroll_up", "Scroll up", [MacroStep(op="scroll", dx=0, dy=420, risk=0)]),
    "page up": ("scroll_up", "Scroll up", [MacroStep(op="scroll", dx=0, dy=420, risk=0)]),
    "sağa kaydır": ("scroll_right", "Scroll right", [MacroStep(op="scroll", dx=320, dy=0, risk=0)]),
    "saga kaydir": ("scroll_right", "Scroll right", [MacroStep(op="scroll", dx=320, dy=0, risk=0)]),
    "scroll right": ("scroll_right", "Scroll right", [MacroStep(op="scroll", dx=320, dy=0, risk=0)]),
    "sola kaydır": ("scroll_left", "Scroll left", [MacroStep(op="scroll", dx=-320, dy=0, risk=0)]),
    "sola kaydir": ("scroll_left", "Scroll left", [MacroStep(op="scroll", dx=-320, dy=0, risk=0)]),
    "scroll left": ("scroll_left", "Scroll left", [MacroStep(op="scroll", dx=-320, dy=0, risk=0)]),
    # Jump to top / bottom
    "en üste çık": ("scroll_top", "Jump to top", [MacroStep(op="hotkey", keys=["cmd", "up"], risk=0)]),
    "en uste cik": ("scroll_top", "Jump to top", [MacroStep(op="hotkey", keys=["cmd", "up"], risk=0)]),
    "en başa çık": ("scroll_top", "Jump to top", [MacroStep(op="hotkey", keys=["cmd", "up"], risk=0)]),
    "scroll to top": ("scroll_top", "Jump to top", [MacroStep(op="hotkey", keys=["cmd", "up"], risk=0)]),
    "go to top": ("scroll_top", "Jump to top", [MacroStep(op="hotkey", keys=["cmd", "up"], risk=0)]),
    "en alta in": ("scroll_bottom", "Jump to bottom", [MacroStep(op="hotkey", keys=["cmd", "down"], risk=0)]),
    "en sona in": ("scroll_bottom", "Jump to bottom", [MacroStep(op="hotkey", keys=["cmd", "down"], risk=0)]),
    "scroll to bottom": ("scroll_bottom", "Jump to bottom", [MacroStep(op="hotkey", keys=["cmd", "down"], risk=0)]),
    "go to bottom": ("scroll_bottom", "Jump to bottom", [MacroStep(op="hotkey", keys=["cmd", "down"], risk=0)]),
    # Browser / app navigation
    "geri git": ("nav_back", "Navigate back", [MacroStep(op="hotkey", keys=["cmd", "["], risk=0)]),
    "go back": ("nav_back", "Navigate back", [MacroStep(op="hotkey", keys=["cmd", "["], risk=0)]),
    "ileri git": ("nav_forward", "Navigate forward", [MacroStep(op="hotkey", keys=["cmd", "]"], risk=0)]),
    "go forward": ("nav_forward", "Navigate forward", [MacroStep(op="hotkey", keys=["cmd", "]"], risk=0)]),
    "sekmeyi kapat": ("close_tab", "Close current tab", [MacroStep(op="hotkey", keys=["cmd", "w"], risk=0)]),
    "close tab": ("close_tab", "Close current tab", [MacroStep(op="hotkey", keys=["cmd", "w"], risk=0)]),
    "yeni sekme": ("new_tab", "Open new tab", [MacroStep(op="hotkey", keys=["cmd", "t"], risk=0)]),
    "yeni sekme aç": ("new_tab", "Open new tab", [MacroStep(op="hotkey", keys=["cmd", "t"], risk=0)]),
    "yeni sekme ac": ("new_tab", "Open new tab", [MacroStep(op="hotkey", keys=["cmd", "t"], risk=0)]),
    "new tab": ("new_tab", "Open new tab", [MacroStep(op="hotkey", keys=["cmd", "t"], risk=0)]),
    "open new tab": ("new_tab", "Open new tab", [MacroStep(op="hotkey", keys=["cmd", "t"], risk=0)]),
    "sayfayı yenile": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "sayfayi yenile": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "yenile": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "refresh": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "refresh page": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "reload": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "reload page": ("refresh_page", "Refresh page", [MacroStep(op="hotkey", keys=["cmd", "r"], risk=0)]),
    "sonraki sekme": ("next_tab", "Switch to next tab", [MacroStep(op="hotkey", keys=["ctrl", "tab"], risk=0)]),
    "next tab": ("next_tab", "Switch to next tab", [MacroStep(op="hotkey", keys=["ctrl", "tab"], risk=0)]),
    "önceki sekme": ("prev_tab", "Switch to previous tab", [MacroStep(op="hotkey", keys=["ctrl", "shift", "tab"], risk=0)]),
    "onceki sekme": ("prev_tab", "Switch to previous tab", [MacroStep(op="hotkey", keys=["ctrl", "shift", "tab"], risk=0)]),
    "previous tab": ("prev_tab", "Switch to previous tab", [MacroStep(op="hotkey", keys=["ctrl", "shift", "tab"], risk=0)]),
}

# Words that should NOT be treated as standalone app names in open/focus rules.
_NON_APP_TARGETS: frozenset[str] = frozenset(
    {
        "tab",
        "new tab",
        "sekme",
        "yeni sekme",
        "window",
        "new window",
        "pencere",
        "yeni pencere",
        "file",
        "dosya",
        "folder",
        "klasör",
        "klasor",
        "link",
        "page",
        "sayfa",
        "it",
        "this",
        "that",
        "bunu",
        "şunu",
        "sunu",
    }
)


@dataclass(frozen=True)
class LocalRouteMatch:
    """Result of a deterministic local command match."""

    tier: Literal["native_swift"]
    plan: MacroPlan
    confidence: float
    matched_rule: str
    latency_ms: float


def normalize_text(text: str) -> str:
    """Normalize whitespace, trailing punctuation, and Turkish dotted-I casing."""
    cleaned = text.replace("İ", "i").lower().replace("\u0307", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.rstrip(".!?")


def is_destructive_or_unsafe(goal: str) -> bool:
    """Return True if ``goal`` contains destructive, financial, messaging, or protected-close intent."""
    normalized = normalize_text(goal)
    if not normalized:
        return False
    if _DESTRUCTIVE_PATTERN.search(normalized):
        return True
    return bool(_CLOSE_VERB_PATTERN.search(normalized) and _PROTECTED_CLOSE_TARGETS.search(normalized))


def is_multi_clause(goal: str) -> bool:
    """Return True if ``goal`` chains multiple clauses or steps."""
    return _MULTI_CLAUSE_PATTERN.search(normalize_text(goal)) is not None


def strip_turkish_app_suffix(raw_app: str) -> str:
    """Strip Turkish accusative/dative suffixes and resolve canonical macOS app names."""
    cleaned = re.sub(r"\s+", " ", raw_app).strip().strip("\"'")
    if not cleaned:
        return ""

    # 1. Strip apostrophe-separated Turkish suffixes (e.g. Safari'yi, Finder'ı, Slack'e).
    stripped = _TR_APOSTROPHE_SUFFIX.sub("", cleaned).strip()
    key = normalize_text(stripped)
    if key in _APP_ALIASES:
        return _APP_ALIASES[key]

    # 2. If no apostrophe was used (e.g. "Safariyi"), check if stripping a bare suffix reveals a known alias.
    if stripped == cleaned:
        for suffix in _TR_BARE_SUFFIXES:
            if key.endswith(suffix) and len(key) > len(suffix) + 1:
                candidate = key[: -len(suffix)]
                if candidate in _APP_ALIASES:
                    return _APP_ALIASES[candidate]

    # 3. Preserve original capitalization if user provided mixed/upper case; otherwise title-case.
    if any(ch.isupper() for ch in stripped):
        return stripped
    return stripped.title()


def _normalize_url(raw_url: str) -> tuple[str, str]:
    """Normalize a domain or URL to an https:// URL and extract its host for expect assertions."""
    cleaned = raw_url.strip().rstrip(".,!?;:")
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        url = f"https://{cleaned}"
    else:
        url = cleaned
    host_part = re.sub(r"^https?://", "", url, flags=re.IGNORECASE).split("/", 1)[0]
    host = host_part.split(":", 1)[0].lower()
    return url, host


def _build_plan(goal: str, summary: str, steps: list[MacroStep], latency_ms: float) -> MacroPlan:
    return MacroPlan(
        goal=goal,
        summary=summary,
        lane="instant_1click",
        steps=[step.model_copy(deep=True) for step in steps],
        model="local_router",
        latency_ms=max(0, int(round(latency_ms))),
    )


class LocalCommandRouter:
    """Model-free deterministic command router supporting Turkish and English."""

    def route(self, goal: str) -> LocalRouteMatch | None:
        """Attempt to match ``goal`` deterministically. Returns ``None`` if unsafe or unmatched."""
        start_ns = time.perf_counter_ns()
        raw_goal = goal.strip()
        if not raw_goal:
            return None

        # Safety & multi-clause guard: never fast-route destructive or chained goals.
        if is_destructive_or_unsafe(raw_goal) or is_multi_clause(raw_goal):
            return None

        normalized = normalize_text(raw_goal)

        # 1. Exact scroll / browser / navigation commands.
        exact = _EXACT_COMMANDS.get(normalized)
        if exact is not None:
            rule_name, summary, template_steps = exact
            latency_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            plan = _build_plan(raw_goal, summary, template_steps, latency_ms)
            return LocalRouteMatch(
                tier="native_swift",
                plan=plan,
                confidence=1.0,
                matched_rule=rule_name,
                latency_ms=latency_ms,
            )

        # 2. Direct URL opening (checked before app-open so "github.com aç" opens URL, not app).
        url_match = (
            _EN_OPEN_URL_RE.match(raw_goal.rstrip(".!?"))
            or _TR_OPEN_URL_RE.match(raw_goal.rstrip(".!?"))
            or _BARE_HTTP_URL_RE.match(raw_goal.rstrip(".!?"))
        )
        if url_match is not None:
            url, host = _normalize_url(url_match.group("url"))
            step = MacroStep(
                op="open_url",
                url=url,
                risk=0,
                expect=ExpectAssertion(url_contains=host) if host else None,
            )
            latency_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            plan = _build_plan(raw_goal, f"Open URL {url}", [step], latency_ms)
            return LocalRouteMatch(
                tier="native_swift",
                plan=plan,
                confidence=1.0,
                matched_rule="open_url",
                latency_ms=latency_ms,
            )

        # 3. Open / focus / launch macOS applications (TR & EN).
        trimmed = raw_goal.rstrip(".!?")
        app_op: Literal["focus_app", "launch_app"] | None = None
        raw_app = ""

        if m := _EN_LAUNCH_APP_RE.match(trimmed):
            app_op = "launch_app"
            raw_app = m.group("app")
        elif m := _TR_LAUNCH_APP_RE.match(trimmed):
            app_op = "launch_app"
            raw_app = m.group("app")
        elif m := _EN_FOCUS_APP_RE.match(trimmed):
            app_op = "focus_app"
            raw_app = m.group("app")
        elif m := _TR_FOCUS_APP_RE.match(trimmed):
            app_op = "focus_app"
            raw_app = m.group("app")

        if app_op is not None:
            app_name = strip_turkish_app_suffix(raw_app)
            if not app_name or normalize_text(app_name) in _NON_APP_TARGETS:
                return None
            # Reject overly long phrases (likely freeform tasks, not an app name).
            if len(app_name.split()) > 4:
                return None
            step = MacroStep(
                op=app_op,
                app=app_name,
                risk=0,
                expect=ExpectAssertion(front_app=app_name),
            )
            latency_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            plan = _build_plan(raw_goal, f"{app_op}: {app_name}", [step], latency_ms)
            return LocalRouteMatch(
                tier="native_swift",
                plan=plan,
                confidence=1.0,
                matched_rule=app_op,
                latency_ms=latency_ms,
            )

        return None


_DEFAULT_ROUTER = LocalCommandRouter()


def route_local(goal: str) -> LocalRouteMatch | None:
    """Convenience wrapper using the default ``LocalCommandRouter``."""
    return _DEFAULT_ROUTER.route(goal)
