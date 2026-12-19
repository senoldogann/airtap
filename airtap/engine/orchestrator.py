"""End-to-End Sub-Second Agent Orchestrator (Phases 0 -> 5, Hardened)."""

from __future__ import annotations

import ast
import asyncio
import difflib
import itertools
import logging
import re
import time
from collections.abc import Awaitable, Callable
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal

from airtap.config import AirtapConfig, estimate_cost_usd
from airtap.engine.ask import PendingQuestion, continued_goal
from airtap.engine.decision import DecisionGate
from airtap.engine.planner import MacroPlanner, PlannerError, RoutineCache
from airtap.models import (
    ApprovalRequest,
    AXNode,
    DesktopSnapshot,
    MacroPlan,
    MacroStep,
    ReflexDecision,
    RiskLevel,
    SavedRoutine,
    TouchPoint,
    short_id,
)
from airtap.os.executor import AppActivationUnverified, ExecutionResult, SpeculativeExecutor
from airtap.os.native_bridge import _ocr_dicts_to_nodes
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.os.safety import evaluate_step_risk
from airtap.os.secure_input import secure_input_enabled

if TYPE_CHECKING:
    from airtap.os.native_bridge import NativeDaemonClient

logger = logging.getLogger("airtap.orchestrator")

EventEmitter = Callable[[str, dict[str, Any]], Awaitable[None]]
ApprovalHandler = Callable[[ApprovalRequest], Awaitable[bool]]

_APP_LAUNCH_ALIASES: dict[str, str] = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "finder": "Finder",
    "notes": "Notes",
    "notlar": "Notes",
    "spotify": "Spotify",
    "slack": "Slack",
    "messages": "Messages",
    "mesajlar": "Messages",
    "music": "Music",
    "müzik": "Music",
    "calendar": "Calendar",
    "takvim": "Calendar",
    "mail": "Mail",
    "cursor": "Cursor",
    "code": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "discord": "Discord",
    "notion": "Notion",
    "freeform": "Freeform",
    "preview": "Preview",
    "önizleme": "Preview",
    "pages": "Pages",
    "keynote": "Keynote",
    "terminal": "Terminal",
    "system settings": "System Settings",
    "ayarlar": "System Settings",
    "calculator": "Calculator",
    "hesap makinesi": "Calculator",
    "photos": "Photos",
    "fotoğraflar": "Photos",
    "reminders": "Reminders",
    "anımsatıcılar": "Reminders",
    "maps": "Maps",
    "harita": "Maps",
}
# Well-known sites for tab-reusing open & host-matched close (idea from github.com/kenveroworks/benson, MIT).
_SITE_ALIASES: dict[str, tuple[str, str]] = {
    "youtube": ("YouTube", "https://www.youtube.com"),
    "github": ("GitHub", "https://github.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "google": ("Google", "https://www.google.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "claude": ("Claude", "https://claude.ai"),
    "gemini": ("Gemini", "https://gemini.google.com"),
    "twitter": ("X", "https://x.com"),
    "x": ("X", "https://x.com"),
    "reddit": ("Reddit", "https://www.reddit.com"),
    "linkedin": ("LinkedIn", "https://www.linkedin.com"),
    "netflix": ("Netflix", "https://www.netflix.com"),
    "wikipedia": ("Wikipedia", "https://www.wikipedia.org"),
    "amazon": ("Amazon", "https://www.amazon.com"),
}
_VISUAL_OR_DISCOVERY_RE = re.compile(
    r"(?:çiz|ciz|draw|boya|paint|sketch|tasarla|design|program\s+bul|uygulama\s+bul|"
    r"find\s+(?:a|an)\s+\w*\s*app|freeform|canvas|tuval|çiçek|cicek|flower|"
    r"şekil|sekil|diagram|diyagram|resim|ekranda\s+ne|ekranı\s+özet|ekrani\s+ozet|screenshot)",
    re.I,
)
_OPEN_APP_RE = re.compile(
    r"^(?:"
    r"(?:open|switch\s+to|focus|launch)\s+([a-z0-9 ]+)"
    r"|([a-zçğıöşü0-9 ]+?)(?:\s+uygulamasını|\s+uygulamasini)?(?:['’]?(?:ni|nı|nu|nü|yi|yı|yu|yü|i|ı|u|ü))?\s+(?:aç|ac)"
    r"|([a-zçğıöşü0-9 ]+?)(?:['’]?(?:ye|ya|e|a))?\s+(?:geç|gec)"
    r")$",
    re.I,
)
_CLOSE_SITE_RE = re.compile(
    r"^(?:"
    r"close\s+(?:the\s+)?([a-z0-9 ]+?)(?:\s+tab)?"
    r"|([a-zçğıöşü0-9 ]+?)(?:['’]?(?:yi|yı|yu|yü|i|ı|u|ü))?(?:\s+sekmesini)?\s+kapat"
    r")$",
    re.I,
)
_CLICK_LABEL_RE = re.compile(
    r"^(?:"
    r"(?:click|tap|press)\s+(?:on\s+)?(?:the\s+)?(.+?)(?:\s+(?:button|link|tab))?"
    r"|(.+?)(?:\s+(?:butonuna|düğmesine|dugmesine|linkine|sekmesine)|['’]?(?:ye|ya|e|a))?\s+(?:tıkla|tikla|bas)"
    r")$",
    re.I,
)
_GENERIC_CLICK_TARGETS: frozenset[str] = frozenset({"buna", "bunu", "buraya", "şuna", "suna", "oraya", "this", "here", "that", "it"})
_LABEL_PUNCT_RE = re.compile(r"[^\w\sçğıöşü]", re.I)
_DIRECT_CLICK_GOAL_RE = re.compile(
    r"^(?:"
    r"(?:click|tap)(?:\s+(?:this|here|that|it))?"
    r"|press\s+(?:this|here)"
    r"|(?:buraya|buna|bunu|şuna|suna|şunu|sunu)\s+(?:tıkla|tikla|bas)"
    r"|tıkla|tikla|bas|seç|sec"
    r")$",
    re.I,
)
_MULTI_STEP_CONJUNCTION_RE = re.compile(r"\b(ve|sonra|yaz|ara|and|then|type|search|with)\b", re.I)
_DIRECT_URL_RE = re.compile(r"^(https?://\S+?)(?:\s+(?:aç|ac|open))?$", re.I)
_TRAILING_PUNCT_RE = re.compile(r"[.!?…,:;]+$")
_POLITE_PREFIX_RE = re.compile(r"^(?:lütfen|lutfen|please)[\s,]+", re.I)
_POLITE_SUFFIX_RE = re.compile(r"[\s,]+(?:lütfen|lutfen|please)$", re.I)
_REPEAT_PHRASES: frozenset[str] = frozenset({"tekrar", "tekrarla", "bir daha", "again", "repeat", "do it again"})
_DEICTIC_CLICK_PHRASES: frozenset[str] = frozenset(
    {
        "bunu tıkla",
        "bunu tikla",
        "buna tıkla",
        "buna tikla",
        "buraya tıkla",
        "buraya tikla",
        "bunu aç",
        "bunu ac",
        "click this",
        "tap this",
        "open this",
        "press this",
    }
)
_DEICTIC_DELETE_PHRASES: frozenset[str] = frozenset(
    {
        "bunu sil",
        "bunu kaldır",
        "bunu kaldir",
        "sil bunu",
        "delete this",
        "remove this",
    }
)
_DEICTIC_TYPE_TR_RE = re.compile(r"^(?:buraya|buna)\s+(.+?)\s+yaz$", re.I)
_DEICTIC_TYPE_EN_RE = re.compile(r"^(?:type|write)\s+(.+?)\s+here$", re.I)

_INSTANT_HOTKEYS: dict[str, tuple[str, list[str] | None, str | None, int]] = {
    "yeni sekme": ("Yeni sekme açılıyor.", ["cmd", "t"], None, 0),
    "yeni sekme aç": ("Yeni sekme açılıyor.", ["cmd", "t"], None, 0),
    "new tab": ("Opening new tab.", ["cmd", "t"], None, 0),
    "sekmeyi kapat": ("Sekme kapatılıyor.", ["cmd", "w"], None, 0),
    "bu sekmeyi kapat": ("Sekme kapatılıyor.", ["cmd", "w"], None, 0),
    "sekme kapat": ("Sekme kapatılıyor.", ["cmd", "w"], None, 0),
    "close tab": ("Closing tab.", ["cmd", "w"], None, 0),
    "close this tab": ("Closing tab.", ["cmd", "w"], None, 0),
    "close the tab": ("Closing tab.", ["cmd", "w"], None, 0),
    "close current tab": ("Closing tab.", ["cmd", "w"], None, 0),
    "yenile": ("Sayfa yenileniyor.", ["cmd", "r"], None, 0),
    "sayfayı yenile": ("Sayfa yenileniyor.", ["cmd", "r"], None, 0),
    "reload": ("Reloading page.", ["cmd", "r"], None, 0),
    "refresh": ("Reloading page.", ["cmd", "r"], None, 0),
    "geri": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "geri git": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "geri dön": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "geri don": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "önceki sayfa": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "onceki sayfa": ("Önceki sayfaya dönülüyor.", ["cmd", "["], None, 0),
    "back": ("Going back.", ["cmd", "["], None, 0),
    "go back": ("Going back.", ["cmd", "["], None, 0),
    "previous page": ("Going back.", ["cmd", "["], None, 0),
    "ileri": ("Sonraki sayfaya geçiliyor.", ["cmd", "]"], None, 0),
    "ileri git": ("Sonraki sayfaya geçiliyor.", ["cmd", "]"], None, 0),
    "forward": ("Going forward.", ["cmd", "]"], None, 0),
    "go forward": ("Going forward.", ["cmd", "]"], None, 0),
    "tam ekran": ("Tam ekran değiştiriliyor.", ["ctrl", "cmd", "f"], None, 0),
    "tam ekran yap": ("Tam ekran değiştiriliyor.", ["ctrl", "cmd", "f"], None, 0),
    "oynat": ("Oynat / duraklat.", None, "Space", 0),
    "duraklat": ("Oynat / duraklat.", None, "Space", 0),
    "play": ("Play / pause.", None, "Space", 0),
    "pause": ("Play / pause.", None, "Space", 0),
    "aşağı kaydır": ("Aşağı kaydırılıyor.", None, None, -7),
    "sayfayı aşağı kaydır": ("Aşağı kaydırılıyor.", None, None, -7),
    "aşağı in": ("Aşağı kaydırılıyor.", None, None, -7),
    "scroll down": ("Scrolling down.", None, None, -7),
    "yukarı kaydır": ("Yukarı kaydırılıyor.", None, None, 7),
    "sayfayı yukarı kaydır": ("Yukarı kaydırılıyor.", None, None, 7),
    "yukarı çık": ("Yukarı kaydırılıyor.", None, None, 7),
    "scroll up": ("Scrolling up.", None, None, 7),
}


def _normalize_instant_goal(goal: str) -> tuple[str, str]:
    """Strip whitespace, trailing punctuation, and leading/trailing politeness markers."""
    cleaned = re.sub(r"\s+", " ", goal.strip())
    cleaned = _TRAILING_PUNCT_RE.sub("", cleaned).strip()
    cleaned = _POLITE_PREFIX_RE.sub("", cleaned).strip()
    cleaned = _POLITE_SUFFIX_RE.sub("", cleaned).strip()
    cleaned = _TRAILING_PUNCT_RE.sub("", cleaned).strip()
    low = cleaned.replace("İ", "i").lower()
    return cleaned, low


_PIVOT_RE = re.compile(
    r"^(.+?)(?:[,;]\s*|\s+)(?:dur\s+hayır|dur\s+yok|hayır\s+bekle|yok\s+boşver|boşver|hayır|yok|"
    r"no\s+wait|wait\s+no|actually|never\s+mind|i\s+mean)\b[\s,:-]+(.+)$",
    re.I,
)
# "hayır" / "yok" / "actually" are also ordinary words inside a goal ("Mesaja hayır yaz ve gönder",
# "Notlar'a yaz: hayır bugün yok"), so the words before them must be a whole command on their own:
# a Turkish clause ending in its verb, or an English one starting with it. Text to type never pivots.
_PIVOT_HEAD_TR_RE = re.compile(
    r"\b(?:aç|ac|kapat|git|geç|gec|başlat|baslat|oynat|göster|goster|bul|ara)$",
    re.I,
)
_PIVOT_HEAD_EN_RE = re.compile(r"^(?:open|close|go|launch|start|play|switch|show|find|search|quit)\b", re.I)
# An opening quote (a Turkish suffix apostrophe as in "Safari'yi" is not one): quoted text is typed, never parsed.
_PIVOT_QUOTE_RE = re.compile(r"[\"“”‘]|(?:^|\s)'")
_PIVOT_TAIL_RE = re.compile(r"[\s,]+(?:instead|yerine)$", re.I)

_MATH_PREFIX_RE = re.compile(
    r"^(?:what\s+is|what's|whats|how\s+much\s+is|calculate|compute|solve|hesapla)\s+",
    re.I,
)
_MATH_SUFFIX_RE = re.compile(r"\s+(?:kaç\s+eder|kac\s+eder|kaç\s+yapar|kac\s+yapar|kaçtır|kactir|kaç|kac)$", re.I)
_TR_PERCENT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:['’]?(?:ın|in|un|ün|nın|nin|nun|nün))?\s+yüzde\s+(\d+(?:[.,]\d+)?)(?:['’]?(?:si|sı|su|sü|i|ı|u|ü))?",
    re.I,
)
_EN_PERCENT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|percent)\s+of\s+(\d+(?:[.,]\d+)?)", re.I)
_MATH_WORD_OPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:multiplied\s+by|times|çarpı|carpi|kere)\b", re.I), " * "),
    (re.compile(r"\b(?:divided\s+by|over|bölü|bolu)\b", re.I), " / "),
    (re.compile(r"\b(?:plus|artı|arti)\b", re.I), " + "),
    (re.compile(r"\b(?:minus|eksi)\b", re.I), " - "),
)
_MATH_X_OP_RE = re.compile(r"(?<=\d)\s*[x×·]\s*(?=\d)", re.I)
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d{1,2}\b)")
_DATE_LIKE_RE = re.compile(
    r"^(?:"
    r"\d{4}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])"
    r"|(?:0?[1-9]|[12]\d|3[01])[-/](?:0?[1-9]|1[0-2])[-/]\d{4}"
    r"|(?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])[-/]\d{4}"
    r"|(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])"
    r")$"
)
_PHONE_LIKE_RE = re.compile(
    r"^(?:"
    r"(?:\+\d{1,3}[\s-]?)?\(\d{3}\)[\s-]?\d{3}[\s-]?\d{4}"
    r"|(?:\+\d{1,3}-)?\d{3}-\d{3}-\d{4}"
    r")$"
)
_MAX_MATH_BITS = 1024


def extract_mid_sentence_pivot(goal: str) -> str:
    """Return the corrected tail when the user changes their mind mid-sentence.

    Examples: "Hesap Makinesi'ni aç, hayır Notlar'ı aç" -> "Notlar'ı aç";
    "open Chess, no wait, open Notes instead" -> "open Notes".
    Standalone "hayır" / "no" without a preceding clause is left unchanged.
    """
    text = re.sub(r"\s+", " ", goal.strip())
    match = _PIVOT_RE.match(text)
    if match is None:
        return goal
    head = match.group(1).strip()
    if _PIVOT_QUOTE_RE.search(text):
        return goal
    if not (_PIVOT_HEAD_TR_RE.search(head) or _PIVOT_HEAD_EN_RE.match(head)):
        return goal
    revised = _PIVOT_TAIL_RE.sub("", match.group(2).strip()).strip()
    return revised if revised else goal


def _eval_math_ast(node: ast.AST) -> tuple[Fraction, int]:
    """Safely evaluate a numeric AST using exact Fractions; returns (value, operator_count)."""
    if isinstance(node, ast.Expression):
        return _eval_math_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool):
        return Fraction(str(node.value)), 0
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd | ast.USub):
        val, ops = _eval_math_ast(node.operand)
        return (-val if isinstance(node.op, ast.USub) else val), ops
    if isinstance(node, ast.BinOp):
        left, l_ops = _eval_math_ast(node.left)
        right, r_ops = _eval_math_ast(node.right)
        ops = l_ops + r_ops + 1
        val: Fraction
        if isinstance(node.op, ast.Add):
            val = left + right
        elif isinstance(node.op, ast.Sub):
            val = left - right
        elif isinstance(node.op, ast.Mult):
            val = left * right
        elif isinstance(node.op, ast.Div):
            if right == 0:
                raise ZeroDivisionError("division by zero")
            val = left / right
        elif isinstance(node.op, ast.Pow):
            if right.denominator != 1 or abs(right.numerator) > 200:
                raise ValueError("unsupported exponent")
            exp = right.numerator
            abs_exp = abs(exp)
            if abs_exp > 1:
                if left.numerator not in (-1, 0, 1) and (left.numerator.bit_length() - 1) * abs_exp > _MAX_MATH_BITS:
                    raise ValueError("math result too large")
                if left.denominator > 1 and (left.denominator.bit_length() - 1) * abs_exp > _MAX_MATH_BITS:
                    raise ValueError("math result too large")
            val = left**exp
        else:
            raise ValueError("unsupported math AST node")
        if val.numerator.bit_length() > _MAX_MATH_BITS or val.denominator.bit_length() > _MAX_MATH_BITS:
            raise ValueError("math result too large")
        return val, ops
    raise ValueError("unsupported math AST node")


def _format_fraction(val: Fraction) -> str:
    if val.denominator == 1:
        return str(val.numerator)
    dec = f"{float(val):.8f}".rstrip("0").rstrip(".")
    return dec


def evaluate_local_math(goal: str) -> str | None:
    """Evaluate an unambiguous arithmetic query locally in < 1 ms using exact rationals.

    Returns None for non-math goals, bare numbers with no operator, multi-step commands,
    date/phone strings, out-of-bounds values, or anything with leftover words.
    """
    cleaned, _low = _normalize_instant_goal(goal)
    if not cleaned or len(cleaned) > 120:
        return None
    if _DATE_LIKE_RE.match(cleaned) or _PHONE_LIKE_RE.match(cleaned):
        return None
    expr = _MATH_PREFIX_RE.sub("", cleaned).strip()
    expr = _MATH_SUFFIX_RE.sub("", expr).strip()
    expr = expr.rstrip("?=").strip()
    expr = _TR_PERCENT_RE.sub(lambda m: f"({m.group(1)} * {m.group(2)} / 100)", expr)
    expr = _EN_PERCENT_RE.sub(lambda m: f"({m.group(1)} / 100 * {m.group(2)})", expr)
    expr = _DECIMAL_COMMA_RE.sub(".", expr)
    expr = expr.replace("÷", " / ").replace("−", " - ").replace("–", " - ").replace("^", " ** ")
    expr = _MATH_X_OP_RE.sub(" * ", expr)
    for pat, repl in _MATH_WORD_OPS:
        expr = pat.sub(repl, expr)
    if not re.fullmatch(r"[\d.\s+\-*/()]+", expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
        value, op_count = _eval_math_ast(tree)
        if op_count < 1:
            return None
        return _format_fraction(value)
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError):
        return None


# After open_url / launch_app the next turn waits for the screen to settle, not a fixed 1.0 s: YouTube's results
# were still loading after it, and a whole planner turn went to "wait 1.5 s, look again" (real use, 2026-12-17).
SETTLE_POLL_S = 0.25
SETTLE_MAX_S = 4.0


def screen_settled(before_hash: str, previous_hash: str, current_hash: str) -> bool:
    """The screen left the state the plan started from and held still for one poll. No AX hash at all
    (no daemon) cannot settle any further, so it counts as settled."""
    if not current_hash:
        return True
    return current_hash != before_hash and current_hash == previous_hash


def _resolve_touch_target(touch: TouchPoint, snap: DesktopSnapshot) -> tuple[str, str, str | None] | None:
    """Return (ax_id, label, fingerprint) when touch resolved to a concrete AX node id."""
    ax_id = touch.resolved_ax_id
    if not ax_id:
        return None
    node = next((e for e in snap.elements if e.id == ax_id), None)
    label = (node.title if node else touch.resolved_label) or ax_id
    fp = node.fingerprint if node else None
    return ax_id, label, fp


def _strip_outer_quotes(text: str) -> str:
    stripped = text.strip()
    if len(stripped) >= 2 and (
        (stripped[0] == stripped[-1] and stripped[0] in ("'", '"'))
        or (stripped[0] == "“" and stripped[-1] == "”")
        or (stripped[0] == "‘" and stripped[-1] == "’")
    ):
        return stripped[1:-1].strip()
    return stripped


def _extract_deictic_type_text(cleaned: str) -> str | None:
    match = _DEICTIC_TYPE_TR_RE.match(cleaned) or _DEICTIC_TYPE_EN_RE.match(cleaned)
    if match is None:
        return None
    text = _strip_outer_quotes(match.group(1))
    return text if text else None


def _try_deictic_touch_plan(
    goal: str,
    cleaned: str,
    low: str,
    snap: DesktopSnapshot,
    touch: TouchPoint,
) -> MacroPlan | None:
    """Point-and-speak fast-path when a concrete touch AX target is resolved.

    Returns None whenever touch.resolved_ax_id is missing or the phrasing is not an
    exact single-step deictic click/open, delete, or type-here command.
    """
    target = _resolve_touch_target(touch, snap)
    if target is None:
        return None
    ax_id, label, fp = target

    if low in _DEICTIC_CLICK_PHRASES and not _CLICK_CONJUNCTION_RE.search(cleaned):
        return MacroPlan(
            goal=goal,
            summary=f'"{label}" üzerine anında tıklanıyor.',
            lane="instant_1click",
            steps=[MacroStep(op="click_ax", ax_id=ax_id, ax_fingerprint=fp, label=label, risk=0)],
            latency_ms=0,
            model="local-touch-fastpath",
            cost_usd=0.0,
        )

    if low in _DEICTIC_DELETE_PHRASES and not _CLICK_CONJUNCTION_RE.search(cleaned):
        return MacroPlan(
            goal=goal,
            summary=f'"{label}" siliniyor (onay gerektirir).',
            lane="instant_1click",
            steps=[
                MacroStep(op="click_ax", ax_id=ax_id, ax_fingerprint=fp, label=label, risk=0),
                MacroStep(op="key", name="BackSpace", label=f'"{label}" sil', risk=2),
            ],
            latency_ms=0,
            model="local-touch-delete",
            cost_usd=0.0,
        )

    type_text = _extract_deictic_type_text(cleaned)
    if type_text is not None:
        return MacroPlan(
            goal=goal,
            summary=f'"{label}" alanına yazılıyor.',
            lane="instant_1click",
            steps=[
                MacroStep(op="click_ax", ax_id=ax_id, ax_fingerprint=fp, label=label, risk=0),
                MacroStep(op="type", text=type_text, label=type_text, risk=1),
            ],
            latency_ms=0,
            model="local-touch-type",
            cost_usd=0.0,
        )

    return None


_TR_OBJECT_SUFFIX_RE = re.compile(r"(?:\s+uygulamas[ıi]n[ıi])?(?:['’](?:y?[iıuü]|n[iıuü]))?$")
_TR_BARE_SUFFIX_RE = re.compile(r"(?:y|n)?[iıuü]$")
_OPEN_PREFIX_RE = re.compile(r"^(?:açık|acık|açik|acik)\s+")
_QUIT_EN_RE = re.compile(r"^(?:quit|close)\s+(?:the\s+)?(.+?)(?:\s+app)?$", re.I)
_APP_MATCH_CUTOFF = 0.8


def _app_name_candidates(raw: str) -> list[str]:
    """The spoken name as said, then without a Turkish object suffix ("chrome'u", "safariyi", "notları")."""
    name = raw.strip().replace("İ", "i").lower()
    with_apostrophe_removed = _TR_OBJECT_SUFFIX_RE.sub("", name).strip()
    bare_removed = _TR_BARE_SUFFIX_RE.sub("", with_apostrophe_removed).strip()
    return [c for c in dict.fromkeys((name, with_apostrophe_removed, bare_removed)) if len(c) >= 3]


def resolve_app_name(raw: str, running_apps: list[str], installed_apps: list[str]) -> str | None:
    """The app a spoken name means: an alias, a running or an installed app, exact first, then the closest
    alias or running app (installed names are many, so they only match exactly).

    Speech and phone keyboards garble names ("Cgçhrome", "googke chrome", "cheome"); each used to fall
    through to the cloud planner (2.7-7 s) instead of the instant lane (live use, 2026-12-17)."""
    choices: dict[str, str] = {**_APP_LAUNCH_ALIASES, **{app.lower(): app for app in running_apps}}
    installed = {app.lower(): app for app in installed_apps if not app.startswith(".")}
    candidates = _app_name_candidates(raw)
    for candidate in candidates:
        if candidate in choices:
            return choices[candidate]
        if candidate in installed:
            return installed[candidate]
    running = {app.lower(): app for app in running_apps}
    for candidate in candidates:
        # "t3 code" is the running "T3 Code (Nightly)": a name said without its edition (live use, 2026-12-18)
        prefixed = [app for key, app in running.items() if key.startswith(candidate + " ")]
        if len(prefixed) == 1:
            return prefixed[0]
    for candidate in candidates:
        close = difflib.get_close_matches(candidate, list(choices), n=1, cutoff=_APP_MATCH_CUTOFF)
        if close:
            return choices[close[0]]
    return None


def _quit_target(cleaned: str) -> str | None:
    """The spoken app name of "<app> kapat" / "quit <app>", or None. The verb tolerates one typo ("lapat")."""
    english = _QUIT_EN_RE.match(cleaned)
    if english:
        return english.group(1)
    low = _OPEN_PREFIX_RE.sub("", cleaned.replace("İ", "i").lower())
    head, _, verb = low.rpartition(" ")
    if not head or difflib.SequenceMatcher(None, verb, "kapat").ratio() < _APP_MATCH_CUTOFF:
        return None
    return head


WindowAction = Literal["minimize", "front", "hide"]
_WINDOW_VERBS: tuple[tuple[str, WindowAction], ...] = (
    ("simge durumuna kucult", "minimize"),
    ("asagi al", "minimize"),
    ("kucult", "minimize"),
    ("yukari al", "front"),
    ("one al", "front"),
    ("one getir", "front"),
    ("gizle", "hide"),
)
_WINDOW_WORD_RE = re.compile(r"\s*\bpence\w*$")
_WINDOW_EN_RE = re.compile(
    r"^(?:(?P<verb>minimize|hide)\s+(?:the\s+)?(?P<app>.+?)(?:\s+window)?|bring\s+(?:the\s+)?(?P<front>.+?)\s+to\s+(?:the\s+)?front)$",
    re.I,
)
_TR_FOLD = str.maketrans("şğıüöçâ", "sgiuoca")
_THIS_WINDOW = {"", "bu", "bunu"}


def _window_command(cleaned: str) -> tuple[WindowAction, str] | None:
    """The action and spoken app of "<app> penceresini aşağı al / küçült / öne getir / gizle", "minimize <app>"
    or "bring <app> to front"; the app is "" for this window. Verbs tolerate a typo ("aşşağı al")."""
    english = _WINDOW_EN_RE.match(cleaned)
    if english:
        if english.group("front"):
            return "front", english.group("front")
        verb = english.group("verb").lower()
        return ("minimize" if verb == "minimize" else "hide"), english.group("app")
    words = cleaned.replace("İ", "i").lower().split()
    for phrase, action in _WINDOW_VERBS:
        n = len(phrase.split())
        if len(words) < n:
            continue
        said = " ".join(words[-n:]).translate(_TR_FOLD)
        if difflib.SequenceMatcher(None, said, phrase).ratio() >= _APP_MATCH_CUTOFF:
            head = _WINDOW_WORD_RE.sub("", " ".join(words[:-n])).strip()
            return action, head
    return None


def _window_plan(goal: str, action: WindowAction, app: str | None) -> MacroPlan:
    """⌘M / ⌘H / bring to front for ``app`` (``None``: the front window), with no planner call."""
    keys = {"minimize": ["cmd", "m"], "hide": ["cmd", "h"], "front": []}[action]
    verb = {"minimize": "küçültülüyor", "hide": "gizleniyor", "front": "öne getiriliyor"}[action]
    steps = [MacroStep(op="focus_app", app=app, label=app, risk=0)] if app else []
    if keys:
        steps.append(MacroStep(op="hotkey", keys=keys, app=app, label=f"{app or 'pencere'} {verb}", risk=0))
    return MacroPlan(
        goal=goal,
        summary=f"{app or 'Pencere'} {verb}.",
        lane="instant_1click",
        steps=steps,
        latency_ms=0,
        model="local-shortcut-0ms",
        cost_usd=0.0,
    )


def _try_window_plan(goal: str, cleaned: str, snap: DesktopSnapshot) -> MacroPlan | None:
    """Window commands by app name, typos included; an app that must be running and is not is only reported."""
    command = _window_command(cleaned)
    if command is None:
        return None
    action, raw_app = command
    if raw_app in _THIS_WINDOW:
        return _window_plan(goal, action, None) if action != "front" else None
    installed = snap.installed_apps if action == "front" else []
    app = resolve_app_name(raw_app, snap.running_apps, installed)
    if app is None:
        return None
    if action != "front" and snap.running_apps and app.lower() not in {a.lower() for a in snap.running_apps}:
        return MacroPlan(
            goal=goal,
            summary=f"{app} açık değil.",
            lane="instant_1click",
            steps=[MacroStep(op="say", text=f"{app} açık değil.", risk=0), MacroStep(op="done", risk=0)],
            latency_ms=0,
            model="local-shortcut-0ms",
            cost_usd=0.0,
        )
    return _window_plan(goal, action, app)


def _quit_app_plan(goal: str, app: str, running_apps: list[str]) -> MacroPlan:
    """Quit a running app with ⌘Q after bringing it to the front; an app that is not running is only reported."""
    if running_apps and app.lower() not in {a.lower() for a in running_apps}:
        return MacroPlan(
            goal=goal,
            summary=f"{app} zaten kapalı.",
            lane="instant_1click",
            steps=[MacroStep(op="say", text=f"{app} zaten kapalı.", risk=0), MacroStep(op="done", risk=0)],
            latency_ms=0,
            model="local-shortcut-0ms",
            cost_usd=0.0,
        )
    return MacroPlan(
        goal=goal,
        summary=f"{app} kapatılıyor.",
        lane="instant_1click",
        steps=[
            MacroStep(op="focus_app", app=app, label=app, risk=0),
            MacroStep(op="hotkey", keys=["cmd", "q"], app=app, label=f"{app} kapat", risk=0),
        ],
        latency_ms=0,
        model="local-shortcut-0ms",
        cost_usd=0.0,
    )


def _try_local_instant_plan(
    goal: str,
    snap: DesktopSnapshot,
    touch: TouchPoint | None,
    last_instant_plan: MacroPlan | None,
) -> MacroPlan | None:
    """Zero-cloud (~20ms) fast-path for unambiguous touch clicks & safe single-shot commands.

    Note: SpeculativeExecutor STILL runs evaluate_step_risk() against the real AX node,
    so clicking any Risk-2 button (Delete/Send/Approve) still pauses for phone confirmation.
    """
    effective_goal = extract_mid_sentence_pivot(goal) if touch is None else goal
    cleaned, low = _normalize_instant_goal(effective_goal)

    # 1a. Point-and-speak deictic touch+voice commands when a concrete AX node is resolved
    if touch is not None:
        deictic_plan = _try_deictic_touch_plan(goal, cleaned, low, snap, touch)
        if deictic_plan is not None:
            return deictic_plan

    # 1b. Explicit Phone Touch-to-Click ("Tıkla" button or deictic/bare click)
    if touch is not None and (not cleaned or (_DIRECT_CLICK_GOAL_RE.match(low) and not _MULTI_STEP_CONJUNCTION_RE.search(cleaned))):
        if touch.resolved_ax_id:
            node = next((e for e in snap.elements if e.id == touch.resolved_ax_id), None)
            label = (node.title if node else touch.resolved_label) or touch.resolved_ax_id
            fp = node.fingerprint if node else None
            return MacroPlan(
                goal=goal,
                summary=f'"{label}" üzerine anında tıklanıyor.',
                lane="instant_1click",
                steps=[MacroStep(op="click_ax", ax_id=touch.resolved_ax_id, ax_fingerprint=fp, label=label, risk=0)],
                latency_ms=0,
                model="local-touch-fastpath",
                cost_usd=0.0,
            )
        return MacroPlan(
            goal=goal,
            summary=f"({touch.screen_x}, {touch.screen_y}) noktasına tıklanıyor.",
            lane="instant_1click",
            steps=[MacroStep(op="click_xy", x=touch.screen_x, y=touch.screen_y, label=touch.resolved_label, risk=0)],
            latency_ms=0,
            model="local-touch-fastpath",
            cost_usd=0.0,
        )

    if touch is not None or not cleaned:
        return None

    # 2. Repeat the last instant plan ("tekrar" / "again")
    if low in _REPEAT_PHRASES:
        if last_instant_plan is None or not last_instant_plan.steps:
            return None
        repeated_steps = [step.model_copy(update={"id": short_id("s")}) for step in last_instant_plan.steps]
        return MacroPlan(
            goal=goal,
            summary=f"Tekrarlanıyor: {last_instant_plan.summary}" if last_instant_plan.summary else "Son komut tekrarlanıyor.",
            lane="instant_1click",
            steps=repeated_steps,
            latency_ms=0,
            model="local-repeat-0ms",
            cost_usd=0.0,
        )

    # 3. Safe single-shot hotkeys / media / scroll
    hk = _INSTANT_HOTKEYS.get(low)
    if hk is not None:
        summary, keys, key_name, dy = hk
        if keys:
            step = MacroStep(op="hotkey", keys=keys, label="+".join(keys), risk=0)
        elif key_name:
            step = MacroStep(op="key", name=key_name, label=key_name, risk=0)
        else:
            step = MacroStep(op="scroll", dx=0, dy=dy, label="scroll", risk=0)
        return MacroPlan(
            goal=goal,
            summary=summary,
            lane="instant_1click",
            steps=[step],
            latency_ms=0,
            model="local-shortcut-0ms",
            cost_usd=0.0,
        )

    # 4. Direct safe http(s) URL open
    m_url = _DIRECT_URL_RE.match(cleaned)
    if m_url:
        url = m_url.group(1)
        return MacroPlan(
            goal=goal,
            summary=f"{url} açılıyor.",
            lane="instant_1click",
            steps=[MacroStep(op="open_url", url=url, label=url, risk=0)],
            latency_ms=0,
            model="local-shortcut-0ms",
            cost_usd=0.0,
        )

    # 5. Safe known macOS app focus or site open ("Safari'yi aç", "YouTube'u aç", "open GitHub")
    m_app = _OPEN_APP_RE.match(cleaned)
    if m_app and not _MULTI_STEP_CONJUNCTION_RE.search(cleaned):
        raw_app = (m_app.group(1) or m_app.group(2) or m_app.group(3) or "").strip().replace("İ", "i").lower()
        canonical = resolve_app_name(raw_app, snap.running_apps, snap.installed_apps) if raw_app not in _SITE_ALIASES else None
        if canonical:
            return MacroPlan(
                goal=goal,
                summary=f"{canonical} açılıyor.",
                lane="instant_1click",
                steps=[MacroStep(op="focus_app", app=canonical, label=canonical, risk=0)],
                latency_ms=0,
                model="local-shortcut-0ms",
                cost_usd=0.0,
            )
        site = _SITE_ALIASES.get(raw_app)
        if site is not None:
            site_name, site_url = site
            return MacroPlan(
                goal=goal,
                summary=f"{site_name} açılıyor.",
                lane="instant_1click",
                steps=[MacroStep(op="open_url", url=site_url, label=site_name, risk=0)],
                latency_ms=0,
                model="local-shortcut-0ms",
                cost_usd=0.0,
            )

    # 6. Close a known site tab by name ("YouTube'u kapat", "close YouTube")
    m_close = _CLOSE_SITE_RE.match(cleaned)
    if m_close and not _MULTI_STEP_CONJUNCTION_RE.search(cleaned):
        raw_site = (m_close.group(1) or m_close.group(2) or "").strip().replace("İ", "i").lower()
        site = _SITE_ALIASES.get(raw_site)
        if site is not None:
            site_name, site_url = site
            return MacroPlan(
                goal=goal,
                summary=f"{site_name} sekmesi kapatılıyor.",
                lane="instant_1click",
                steps=[MacroStep(op="hotkey", keys=["cmd", "w"], url=site_url, label=f"{site_name} sekmesini kapat", risk=0)],
                latency_ms=0,
                model="local-shortcut-0ms",
                cost_usd=0.0,
            )

    # 6b. Quit an app by name ("Chrome'u kapat", "quit Slack"), typos included; a site name closed its tab above
    quit_name = _quit_target(cleaned) if not _MULTI_STEP_CONJUNCTION_RE.search(cleaned) else None
    if quit_name is not None:
        quit_app = resolve_app_name(quit_name, snap.running_apps, [])
        if quit_app is not None:
            return _quit_app_plan(goal, quit_app, snap.running_apps)

    # 6c. Minimize / hide / bring a window to front by app name ("T3 code penceresini aşağı al", "minimize Slack")
    if not _MULTI_STEP_CONJUNCTION_RE.search(cleaned):
        window_plan = _try_window_plan(goal, cleaned, snap)
        if window_plan is not None:
            return window_plan

    # 7. Click visible AX element by label ("Search'e tıkla", "click Files changed"), never for risk-2 labels
    click_target = _extract_click_label(cleaned)
    if click_target is not None:
        matched_node = _match_label_node(click_target, snap.elements)
        if matched_node is not None:
            return _build_safe_click_plan(goal, matched_node, snap, "local-ax-fastpath")

    # 8. Exact 0 ms local arithmetic ("509 * 100", "840'ın yüzde 12.5'i kaç", "what is 12.5% of 840")
    math_ans = evaluate_local_math(effective_goal)
    if math_ans is not None:
        return MacroPlan(
            goal=goal,
            summary=math_ans,
            lane="instant_1click",
            steps=[MacroStep(op="say", text=math_ans, label=math_ans, risk=0)],
            done=True,
            latency_ms=0,
            model="local-math-0ms",
            cost_usd=0.0,
        )

    return None


def _normalize_label(text: str) -> str:
    lowered = text.strip().replace("İ", "i").lower()
    stripped = _LABEL_PUNCT_RE.sub(" ", lowered)
    return re.sub(r"\s+", " ", stripped).strip()


_CLICK_CONJUNCTION_RE = re.compile(r"\b(ve|sonra|and|then)\b", re.I)


def _extract_click_label(cleaned: str) -> str | None:
    if not cleaned or _CLICK_CONJUNCTION_RE.search(cleaned):
        return None
    m = _CLICK_LABEL_RE.match(cleaned)
    if m is None:
        return None
    raw = (m.group(1) or m.group(2) or "").strip().strip("'\"“”‘’").strip()
    norm = _normalize_label(raw)
    if not norm or norm in _GENERIC_CLICK_TARGETS:
        return None
    return raw


def _match_label_node(target: str, elements: list[AXNode]) -> AXNode | None:
    """Exact or unique normalized label match against enabled non-secure nodes."""
    wanted = _normalize_label(target)
    if not wanted:
        return None
    candidates = [el for el in elements if el.enabled and el.role != "AXSecureTextField" and el.title.strip()]
    exact = [el for el in candidates if _normalize_label(el.title) == wanted]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    prefix = [el for el in candidates if _normalize_label(el.title).startswith(f"{wanted} ")]
    if len(prefix) == 1:
        return prefix[0]
    return None


def _secure_field_named_or_under(target: str, point: AXNode | None, elements: list[AXNode]) -> bool:
    """Whether a secure text field is the click's target: named like it, or under the OCR text's centre.

    `_match_label_node` leaves secure fields out, so a "PIN" field fell through to OCR, whose "PIN" text
    came back as a risk-0 OCRText node and was clicked without approval (audit, 2026-12-17)."""
    wanted = _normalize_label(target)
    for el in elements:
        if el.role != "AXSecureTextField":
            continue
        if wanted and _normalize_label(el.title) == wanted:
            return True
        if point is not None and el.x <= point.cx <= el.x + el.w and el.y <= point.cy <= el.y + el.h:
            return True
    return False


def _build_safe_click_plan(goal: str, node: AXNode, snap: DesktopSnapshot, model_name: str) -> MacroPlan | None:
    """Build a local click_ax plan only when the single safety gate rates it below risk 2."""
    step = MacroStep(op="click_ax", ax_id=node.id, ax_fingerprint=node.fingerprint, label=node.title, risk=0)
    risk, _reason = evaluate_step_risk(
        step,
        reflex_risk=0,
        resolved_node=node,
        front_app=snap.front_app,
        bundle_id=snap.bundle_id,
    )
    if risk >= 2:
        return None
    return MacroPlan(
        goal=goal,
        summary=f'"{node.title}" üzerine anında tıklanıyor.',
        lane="instant_1click",
        steps=[step],
        latency_ms=0,
        model=model_name,
        cost_usd=0.0,
    )


_RICH_AX_ELEMENT_FLOOR = 8
_REFLEX_POST_PLAN_GRACE_S = 0.20
_PREWARM_TTL_S = 1.5


def should_replan_with_vision(reflex: ReflexDecision, element_count: int) -> bool:
    """Only discard an in-flight text-only plan for vision when the AX tree is sparse.

    On rich AX trees (>= 8 elements), reflex.needs_vision false-positives accounted for 15 of 21
    action-eval runs >= 2.0 s; if a text-only plan actually drifts, _checkpoint_and_replan
    already enables vision on recovery.
    """
    return reflex.needs_vision and element_count < _RICH_AX_ELEMENT_FLOOR


async def _discard_plan_task(task: asyncio.Task[MacroPlan]) -> None:
    """Cancel a speculative planner call whose result is no longer wanted.

    A planner error on a discarded plan is logged, not raised: nothing consumes that plan.
    """
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        if not task.cancelled():
            raise
    except PlannerError as exc:
        logger.warning("discarded speculative plan failed", extra={"error": str(exc)})


_SCREEN_FREE_OPS = frozenset({"launch_app", "focus_app", "open_url", "list_apps"})


def loop_key(signature: str, plan: MacroPlan, snap: DesktopSnapshot) -> str:
    """What the anti-loop guard compares: the plan's action signature, tied to the screen it was planned on; pure.

    `#5` or a coordinate names a different control on every page, so clicking it again on a new screen is progress
    in a long task, and only the same action on the same screen (same `ax_hash`) is a loop. Opening an app or a
    URL means the same thing on any screen and is compared as is. An empty signature (only looks) stays empty."""
    if not signature:
        return ""
    if all(s.op in _SCREEN_FREE_OPS for s in plan.steps if s.op not in ("observe", "say", "ask", "wait_ui")):
        return signature
    return f"{snap.ax_hash}|{signature}"


def _has_secure_field(snap: DesktopSnapshot) -> bool:
    return any(el.role == "AXSecureTextField" for el in snap.elements)


async def _await_reflex_bounded(
    reflex_task: asyncio.Task[ReflexDecision],
    plan_task: asyncio.Task[MacroPlan],
    decider: DecisionGate,
    goal: str,
    snap: DesktopSnapshot,
    touch: TouchPoint | None,
    grace_s: float,
) -> ReflexDecision:
    """Await reflex without letting a stalled reflex block a finished plan.

    If reflex finishes first (the common ~190 ms case), fast-path cancellation works as usual.
    If plan_task finishes first, reflex gets at most ``grace_s`` before being cancelled and
    replaced by a conservative fallback (safety.py still gates every step in SpeculativeExecutor).
    A cancelled wait (STOP) cancels the reflex call as well, so it never outlives the run.
    """
    try:
        return await _reflex_or_fallback(reflex_task, plan_task, decider, goal, snap, touch, grace_s)
    except asyncio.CancelledError:
        await _discard_reflex_task(reflex_task)
        raise


async def _discard_reflex_task(task: asyncio.Task[ReflexDecision]) -> None:
    """Cancel a reflex call whose run was stopped; its error is logged, since nothing reads its answer."""
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        if not task.cancelled():
            raise
    except PlannerError as exc:
        logger.warning("discarded reflex failed", extra={"error": str(exc)})


async def _reflex_or_fallback(
    reflex_task: asyncio.Task[ReflexDecision],
    plan_task: asyncio.Task[MacroPlan],
    decider: DecisionGate,
    goal: str,
    snap: DesktopSnapshot,
    touch: TouchPoint | None,
    grace_s: float,
) -> ReflexDecision:
    first_done = asyncio.Event()

    def _mark_done(_done: object) -> None:
        first_done.set()

    reflex_task.add_done_callback(_mark_done)
    plan_task.add_done_callback(_mark_done)
    await first_done.wait()
    if reflex_task.done():
        return await reflex_task
    try:
        return await asyncio.wait_for(asyncio.shield(reflex_task), timeout=grace_s)
    except TimeoutError:
        pass
    reflex_task.cancel()
    try:
        await reflex_task
    except asyncio.CancelledError:
        if not reflex_task.cancelled():
            raise
    except Exception as exc:
        logger.warning("cancelled slow reflex raised (%s); using conservative fallback", exc)
    logger.warning("reflex exceeded post-plan grace (%.2fs); proceeding with conservative fallback", grace_s)
    return decider.conservative_fallback(goal, snap, touch)


class AgentOrchestrator:
    """Runs the 5-phase architecture with daemon perception, per-goal abort, and zero silent drops."""

    def __init__(
        self,
        config: AirtapConfig,
        screen: ScreenCapture,
        inspector: AXInspector,
        decider: DecisionGate,
        planner: MacroPlanner,
        executor: SpeculativeExecutor,
        routine_cache: RoutineCache | None = None,
        daemon: NativeDaemonClient | None = None,
    ):
        self.config = config
        self.screen = screen
        self.inspector = inspector
        self.decider = decider
        self.planner = planner
        self.executor = executor
        self.routine_cache = routine_cache or RoutineCache(config.data_dir / "routines.json")
        self.daemon = daemon
        self._current_abort: asyncio.Event | None = None
        self._active_lock = asyncio.Lock()
        self._last_instant_plan: MacroPlan | None = None
        # The task the last run paused on with a question; the owner's next goal answers it.
        self._pending_question: PendingQuestion | None = None
        self._prewarmed: tuple[float, DesktopSnapshot] | None = None

    async def prewarm_snapshot(self) -> None:
        """Capture an AX snapshot + app list while the user is holding push-to-talk."""
        try:
            snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=False)
            await self._attach_installed_apps(snap)
            self._prewarmed = (time.monotonic(), snap)
        except Exception as exc:
            logger.debug("prewarm_snapshot skipped: %s", exc)

    def _consume_prewarmed_snapshot(self) -> DesktopSnapshot | None:
        item = self._prewarmed
        self._prewarmed = None
        if item is not None and (time.monotonic() - item[0]) <= _PREWARM_TTL_S:
            return item[1]
        return None

    def abort(self) -> None:
        self._pending_question = None
        if self._current_abort is not None:
            self._current_abort.set()
        self.executor.terminate_active_process()

    async def _snapshot_when_settled(self, before_hash: str, abort_ev: asyncio.Event) -> DesktopSnapshot:
        """The first snapshot after an open that differs from ``before_hash`` and holds for one poll."""
        deadline = time.perf_counter() + SETTLE_MAX_S
        previous = ""
        while True:
            snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=False)
            if screen_settled(before_hash, previous, snap.ax_hash) or time.perf_counter() >= deadline or abort_ev.is_set():
                return snap
            previous = snap.ax_hash
            await asyncio.sleep(SETTLE_POLL_S)

    async def _attach_installed_apps(self, snap: DesktopSnapshot) -> None:
        if self.config.demo_mode or self.daemon is None:
            return
        # Read fresh every time (0.3 ms p50): a list kept for 60 s still showed Chrome after it quit, and the
        # planner spent 8 turns and 66 s "closing" it again with ever harsher shell commands (2026-12-17).
        res = await self.daemon.list_apps()
        if not res.get("ok"):
            logger.warning("list_apps failed", extra={"response": res})
            return
        snap.installed_apps = [str(a) for a in (res.get("installed") or []) if isinstance(a, str)]
        running: list[str] = []
        for r in res.get("running") or []:
            if isinstance(r, str):
                running.append(r)
            elif isinstance(r, dict) and r.get("name"):
                running.append(str(r["name"]))
        snap.running_apps = running

    async def _planner_snapshot(self, snap: DesktopSnapshot, want_vision: bool) -> DesktopSnapshot:
        """What the planner sees: OCR text when the AX tree is nearly empty, plus the frame.

        Runs while the reflex is in flight, so ``snap`` (which the reflex reads) is never
        modified; the frame capture and the OCR pass run concurrently.
        """
        if not want_vision:
            return snap
        if not self.planner.reads_images():
            return snap if len(snap.elements) >= 5 else await self._ocr_snapshot(snap)
        framed = snap.model_copy()
        frame_task: asyncio.Task[None] | None = (
            None if framed.frame_webp_b64 else asyncio.create_task(self._attach_visual_frame(framed, fresh=True))
        )
        if len(snap.elements) >= 5:
            if frame_task is not None:
                await frame_task
            return framed
        ocr_snap = await self._ocr_snapshot(snap)
        if frame_task is not None:
            await frame_task
        if not _has_secure_field(ocr_snap):  # a password field the fresher snapshot shows keeps the frame home
            ocr_snap.frame_webp_b64, ocr_snap.frame_mime = framed.frame_webp_b64, framed.frame_mime
        return ocr_snap

    async def _ocr_snapshot(self, snap: DesktopSnapshot) -> DesktopSnapshot:
        """A fresh snapshot with OCR text, keeping ``snap``'s app lists."""
        ocr_snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=True)
        ocr_snap.installed_apps = snap.installed_apps
        ocr_snap.running_apps = snap.running_apps
        return ocr_snap

    async def _attach_planner_frame(self, snap: DesktopSnapshot) -> None:
        """A fresh frame for the next planned turn, only when the planner is sent one."""
        if self.planner.reads_images():
            await self._attach_visual_frame(snap, fresh=True, bypass_cache=True)

    async def _attach_visual_frame(
        self,
        snap: DesktopSnapshot,
        *,
        fresh: bool = False,
        bypass_cache: bool = False,
    ) -> None:
        # Privacy: NEVER send screenshots while a password/secure field is in the snapshot or has focus
        if _has_secure_field(snap) or secure_input_enabled():
            snap.frame_webp_b64 = None
            return
        await self._capture_visual_frame(snap, fresh=fresh, bypass_cache=bypass_cache)
        if secure_input_enabled():  # a password field took focus during the capture
            snap.frame_webp_b64 = None

    async def _capture_visual_frame(self, snap: DesktopSnapshot, *, fresh: bool, bypass_cache: bool) -> None:
        if not bypass_cache:
            max_age = 0.45 if fresh else 1.5
            cached = self.screen.get_cached_frame_b64(max_age_s=max_age)
            if cached is not None:
                snap.frame_webp_b64, snap.frame_mime = cached
                return
        if self.config.demo_mode:
            return
        if self.daemon is not None:
            try:
                shot = await self.daemon.screenshot(max_width=1024, quality=64)
                img_b64 = shot.get("b64") or shot.get("jpeg_b64")
                if shot.get("ok") and img_b64:
                    snap.frame_webp_b64 = str(img_b64)
                    snap.frame_mime = str(shot.get("mime") or "image/jpeg")
                    return
            except Exception as exc:
                logger.debug("daemon.screenshot failed, falling back to ScreenCapture: %s", exc)
        snap.frame_webp_b64, snap.frame_mime = await asyncio.to_thread(self.screen.capture_image_b64)

    async def _checkpoint_and_replan(
        self,
        *,
        goal: str,
        before_snap: DesktopSnapshot,
        plan: MacroPlan,
        exec_res: ExecutionResult,
        reflex_risk: RiskLevel,
        abort_ev: asyncio.Event,
        touch: TouchPoint | None,
        run_dry: bool,
        emit: EventEmitter,
        request_approval: ApprovalHandler,
    ) -> tuple[str, bool, float]:
        if exec_res.aborted:
            return "aborted", False, 0.0
        if exec_res.denied_by_user:
            return "denied", False, 0.0
        if run_dry and not exec_res.drifted:
            return "dry_run_done", False, 0.0
        # Fast-path & clean single-step deterministic actions finish immediately without a redundant cloud checkpoint
        if not exec_res.drifted and (
            plan.lane == "instant_1click"
            or (len(plan.steps) == 1 and plan.steps[0].op in ("focus_app", "open_url", "hotkey", "key", "scroll", "say"))
        ):
            return "completed", False, 0.0

        extra_cost = 0.0
        after_snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=False)
        await self._attach_visual_frame(after_snap)

        if exec_res.drifted:
            # A drift is replanned whatever the checkpoint answers; asking it first only added its latency.
            blocked_by_modal = False
            needs_replan = True
            goal_done_confident = False
        else:
            summary_msg = f"Completed {exec_res.completed_steps}/{exec_res.total_steps} steps"
            chk = await self.decider.checkpoint(goal, before_snap, after_snap, summary_msg)
            chk_cost = estimate_cost_usd(chk.provider, chk.input_tokens, 0, 0)
            extra_cost += chk_cost
            await emit(
                "telemetry",
                {"phase": "checkpoint", "latency_ms": chk.latency_ms, "cache_hit_pct": 0.0, "model": chk.provider, "cost_usd": chk_cost},
            )
            if chk.blocked_by_modal:
                await emit("assistant_say", {"text": "Beklenmeyen bir pencere/diyalog belirdi, kontrol ediyorum.", "audio_b64": None})
            blocked_by_modal = chk.blocked_by_modal
            needs_replan = chk.needs_replan or chk.blocked_by_modal
            goal_done_confident = chk.goal_done and chk.goal_done_confidence >= 0.90 and chk.provider == self.config.decider_model

        if needs_replan and not abort_ev.is_set():
            if len(after_snap.elements) < 5:
                after_snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=True)
                if self.planner.reads_images():
                    await self._attach_visual_frame(after_snap)

            replan = await self.planner.plan(
                goal=goal,
                snapshot=after_snap,
                needs_vision=True,
                drift_context=exec_res.drift_reason or ("Blocking modal detected" if blocked_by_modal else "Incomplete goal"),
            )
            extra_cost += replan.cost_usd
            await emit(
                "telemetry",
                {
                    "phase": "replan",
                    "latency_ms": replan.latency_ms,
                    "cache_hit_pct": replan.cache_hit_pct,
                    "model": replan.model,
                    "cost_usd": replan.cost_usd,
                    "prefix_sha": replan.cache_prefix_sha256[:8],
                },
            )

            await emit(
                "plan_started",
                {
                    "plan_id": replan.plan_id,
                    "goal": replan.goal,
                    "summary": replan.summary,
                    "lane": "replan",
                    "steps": [
                        {"id": s.id, "op": s.op, "label": s.label or s.app or s.url or s.text or s.op, "risk": s.risk} for s in replan.steps
                    ],
                },
            )

            async def on_replan_step(step: MacroStep, status: str, detail: str, duration_ms: int) -> None:
                await emit(
                    "step_update",
                    {"plan_id": replan.plan_id, "step_id": step.id, "status": status, "detail": detail, "duration_ms": duration_ms},
                )

            exec_res2 = await self.executor.execute_plan(
                replan,
                after_snap,
                reflex_risk=reflex_risk,
                abort_event=abort_ev,
                on_step=on_replan_step,
                on_approval=request_approval,
            )
            if exec_res2.aborted:
                return "aborted", False, extra_cost
            if exec_res2.denied_by_user:
                return "denied", False, extra_cost
            if exec_res2.drifted:
                return "failed", False, extra_cost
            return ("dry_run_done" if run_dry else "completed"), False, extra_cost

        if exec_res.drifted:
            return "failed", False, extra_cost

        saved = False
        if goal_done_confident and not run_dry and not self.config.demo_mode and len(plan.steps) >= 2 and not touch:
            saved = self.routine_cache.store(goal, before_snap.front_app, plan.steps)

        return ("dry_run_done" if run_dry else "completed"), saved, extra_cost

    async def _try_daemon_ocr_click(self, goal: str, snap: DesktopSnapshot) -> MacroPlan | None:
        """Daemon fast-OCR fallback for 'click X' / 'X'e tıkla' when AX snapshot misses (never for risk-2)."""
        if self.daemon is None:
            return None
        cleaned, _low = _normalize_instant_goal(goal)
        target = _extract_click_label(cleaned)
        if target is None:
            return None
        # If AX already matched a node (e.g. rejected as risk 2), do not bypass via OCR.
        if _match_label_node(target, snap.elements) is not None or _secure_field_named_or_under(target, None, snap.elements):
            return None
        res = await self.daemon.ocr(level="fast")
        if not res.get("ok"):
            return None
        raw_elements = res.get("elements")
        if not isinstance(raw_elements, list) or not raw_elements:
            return None
        ocr_nodes = _ocr_dicts_to_nodes(raw_elements, snap.screen_w, snap.screen_h)
        matched = _match_label_node(target, ocr_nodes)
        if matched is None or _secure_field_named_or_under(target, matched, snap.elements):
            return None
        plan = _build_safe_click_plan(goal, matched, snap, "local-ocr-fastpath")
        if plan is not None:
            snap.elements.append(matched)
        return plan

    def _take_pending_question(self, goal: str) -> tuple[PendingQuestion | None, str]:
        """The task the last run paused on (now cleared) and the goal of this run: the owner's answer added to it."""
        pending = self._pending_question
        self._pending_question = None
        if pending is None:
            return None, goal
        return pending, continued_goal(pending.goal, pending.question, goal)

    async def _local_plans(
        self, goal: str, snap: DesktopSnapshot, touch: TouchPoint | None
    ) -> tuple[MacroPlan | None, SavedRoutine | None]:
        """A plan that needs no model: a local fast path or a saved $0 routine."""
        # 0a. Zero-cloud (~20ms) local fast-path for direct touch clicks & safe single-shot shortcuts
        local_fast = _try_local_instant_plan(goal, snap, touch, self._last_instant_plan)
        if local_fast is None and touch is None and self.daemon is not None and not self.config.demo_mode:
            local_fast = await self._try_daemon_ocr_click(goal, snap)
        # 0b. Self-Compiled $0 Routine Cache lookup (live non-touch only)
        cached_routine = (
            None
            if (local_fast is not None or touch or self.config.demo_mode or self.executor.dry_run or self.inspector.demo_mode)
            else self.routine_cache.lookup(goal, snap.front_app)
        )
        return local_fast, cached_routine

    async def _plan_answer(
        self,
        goal: str,
        snap: DesktopSnapshot,
        touch: TouchPoint | None,
        pending: PendingQuestion,
        emit: EventEmitter,
    ) -> tuple[MacroPlan, DesktopSnapshot]:
        """The paused task's next plan, with the owner's answer in ``goal`` and the task's earlier turns.

        It goes straight to the planner: the reflex and the local fast paths would read "3000 dolar" as a goal of its
        own."""
        framed = await self._planner_snapshot(snap, True)
        plan = await self.planner.plan(goal=goal, snapshot=framed, touch=touch, needs_vision=True, turn_history=list(pending.turn_history))
        await emit(
            "telemetry",
            {
                "phase": "plan",
                "latency_ms": plan.latency_ms,
                "cache_hit_pct": plan.cache_hit_pct,
                "model": plan.model,
                "cost_usd": plan.cost_usd,
                "prefix_sha": plan.cache_prefix_sha256[:8],
            },
        )
        return plan, framed

    async def handle_goal(
        self,
        *,
        goal: str,
        touch: TouchPoint | None = None,
        emit: EventEmitter,
        request_approval: ApprovalHandler,
    ) -> dict[str, Any]:
        async with self._active_lock:
            abort_ev = asyncio.Event()
            self._current_abort = abort_ev
            t0 = time.perf_counter()
            total_cost = 0.0
            run_dry = self.executor.dry_run or self.inspector.demo_mode
            plan_id = ""

            try:
                if touch is None:
                    goal = extract_mid_sentence_pivot(goal)
                await emit("run_accepted", {"goal": goal})
                pending, goal = self._take_pending_question(goal)

                # Fast ~15-30ms snapshot (reuses PTT pre-warmed snapshot when fresh, non-visual, and non-touch)
                is_visual_goal = bool(_VISUAL_OR_DISCOVERY_RE.search(goal))
                prewarmed = self._consume_prewarmed_snapshot() if (not is_visual_goal and touch is None) else None
                if prewarmed is not None:
                    snap = prewarmed
                else:
                    snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=False)
                    await self._attach_installed_apps(snap)
                # Up front, only the reflex needs a frame (it attaches one below 3 AX elements);
                # vision planning captures its frame while the reflex is already in flight.
                if is_visual_goal or len(snap.elements) < 3:
                    await self._attach_visual_frame(snap, fresh=is_visual_goal)

                if touch is not None:
                    fresh_touch = self.inspector.resolve_touch(touch.x_norm, touch.y_norm, snap, touch.bbox_norm)
                    if touch.resolved_label and fresh_touch.resolved_label and touch.resolved_label != fresh_touch.resolved_label:
                        await emit(
                            "assistant_say",
                            {"text": f"Hedef değişti: {touch.resolved_label} → {fresh_touch.resolved_label}", "audio_b64": None},
                        )
                    touch = fresh_touch

                local_fast, cached_routine = (None, None) if pending is not None else await self._local_plans(goal, snap, touch)
                if local_fast is not None:
                    self._last_instant_plan = local_fast
                    plan = local_fast
                    reflex_risk: RiskLevel = 0
                    await emit(
                        "telemetry",
                        {"phase": "reflex", "latency_ms": 1, "cache_hit_pct": 100.0, "model": plan.model, "cost_usd": 0.0},
                    )
                elif cached_routine is not None:
                    plan = MacroPlan(
                        goal=goal,
                        summary=f"Kayıtlı rutin ($0 · {cached_routine.hits}. kullanım)",
                        lane="macro_plan",
                        steps=cached_routine.steps,
                        model="routine-cache-$0",
                        latency_ms=1,
                        cost_usd=0.0,
                    )
                    reflex_risk = 0
                    await emit(
                        "telemetry",
                        {"phase": "cache", "latency_ms": 1, "cache_hit_pct": 100.0, "model": "routine-cache-$0", "cost_usd": 0.0},
                    )
                elif pending is not None:
                    plan, snap = await self._plan_answer(goal, snap, touch, pending, emit)
                    reflex_risk = 0
                    total_cost += plan.cost_usd
                else:
                    # 1. Reflex gate and planner run in PARALLEL. The planner starts speculatively
                    # with the vision choice made from the snapshot alone; the reflex (~200ms) can
                    # still cancel it (fast-path / clarify / abort) or force a vision re-plan.
                    # canvas_bounds is not a vision signal: the daemon reports the largest scroll/web
                    # area, which nearly every window has. A frame costs ~300ms of planner latency.
                    speculative_vision = is_visual_goal or len(snap.elements) < _RICH_AX_ELEMENT_FLOOR
                    reflex_snap = snap
                    reflex_task: asyncio.Task[ReflexDecision] = asyncio.create_task(self.decider.reflex(goal, reflex_snap, touch))
                    try:
                        plan_snap = await self._planner_snapshot(snap, speculative_vision)
                        plan_task: asyncio.Task[MacroPlan] = asyncio.create_task(
                            self.planner.plan(goal=goal, snapshot=plan_snap, touch=touch, needs_vision=speculative_vision)
                        )
                    except BaseException:
                        reflex_task.cancel()
                        raise
                    try:
                        reflex = await _await_reflex_bounded(
                            reflex_task,
                            plan_task,
                            self.decider,
                            goal,
                            reflex_snap,
                            touch,
                            _REFLEX_POST_PLAN_GRACE_S,
                        )
                    except BaseException:
                        await _discard_plan_task(plan_task)
                        raise
                    reflex_risk = reflex.risk
                    d2_cost = estimate_cost_usd(reflex.provider, reflex.input_tokens, 0, 0)
                    total_cost += d2_cost
                    await emit(
                        "telemetry",
                        {
                            "phase": "reflex",
                            "latency_ms": reflex.latency_ms,
                            "cache_hit_pct": 0.0,
                            "model": reflex.provider,
                            "cost_usd": d2_cost,
                            "lane": reflex.lane,
                            "risk": reflex.risk,
                        },
                    )

                    if abort_ev.is_set():
                        await _discard_plan_task(plan_task)
                        await emit(
                            "run_finished",
                            {
                                "plan_id": "",
                                "status": "aborted",
                                "total_ms": int((time.perf_counter() - t0) * 1000),
                                "total_cost_usd": round(total_cost, 6),
                                "saved_routine": False,
                            },
                        )
                        return {"status": "aborted"}

                    # "clarify_user" is not an exit: the reflex called "type this at the end of the
                    # document" unclear and ended the run unplanned (action eval, 2026-12-17). The planner is
                    # already running and asks the user itself with `say` when a goal really is unclear.
                    if reflex.is_fast_path and not is_visual_goal:
                        await _discard_plan_task(plan_task)
                        # The reflex chose an id from the snapshot it was shown.
                        target_node = next((e for e in reflex_snap.elements if e.id == reflex.instant_target), None)
                        label = target_node.title if target_node else reflex.instant_target
                        fp = target_node.fingerprint if target_node else None
                        plan = MacroPlan(
                            goal=goal,
                            summary=f'Fast-Path: "{label}" üzerine anında tıklanıyor.',
                            lane="instant_1click",
                            steps=[
                                MacroStep(
                                    op="click_ax",
                                    ax_id=reflex.instant_target,
                                    ax_fingerprint=fp,
                                    label=label,
                                    risk=reflex.risk,
                                )
                            ],
                            latency_ms=0,
                            model=f"{reflex.provider} (fast-path)",
                            cost_usd=0.0,
                        )
                    else:
                        snap = plan_snap
                        if not speculative_vision and self.planner.reads_images() and should_replan_with_vision(reflex, len(snap.elements)):
                            # The reflex saw something the snapshot heuristic missed: re-plan with the frame.
                            await _discard_plan_task(plan_task)
                            if not snap.frame_webp_b64:
                                await self._attach_visual_frame(snap, fresh=True)
                            plan_task = asyncio.create_task(self.planner.plan(goal=goal, snapshot=snap, touch=touch, needs_vision=True))
                        plan = await plan_task
                        plan.lane = reflex.lane if reflex.lane != "clarify_user" else "macro_plan"
                        total_cost += plan.cost_usd
                        await emit(
                            "telemetry",
                            {
                                "phase": "plan",
                                "latency_ms": plan.latency_ms,
                                "cache_hit_pct": plan.cache_hit_pct,
                                "model": plan.model,
                                "cost_usd": plan.cost_usd,
                                "prefix_sha": plan.cache_prefix_sha256[:8],
                            },
                        )

                # Multi-turn Observe -> Act -> Verify loop with no turn limit (the owner's choice, 2026-12-18): it ends on
                # done, STOP / Esc x2, a denied approval, or the anti-loop guard, never on a count.
                turn_history: list[str] = list(pending.turn_history) if pending is not None else []
                seen_turn_sigs: set[str] = set()
                launched_targets: set[str] = set()
                current_plan = plan
                current_snap = snap
                first_snap = snap
                final_status = "completed"
                # Why a run that ended without the plan's done is not reported as completed (the phone shows it).
                unfinished: str | None = None
                saved_routine = False
                ran_multi_turn = pending is not None

                def _plan_signature(p: MacroPlan) -> str:
                    def _step_sig(s: MacroStep) -> str:
                        target = (
                            s.app or s.url or "+".join(s.keys or []) or s.ax_id or s.name or s.prompt or s.text or s.command or ""
                        ).lower()[:60]
                        coords = [s.x, s.y, s.x2, s.y2] + [c for pt in (s.points or []) for c in pt[:2]]
                        geo = ",".join(f"{c:.2f}" for c in coords if c is not None)
                        return f"{s.op}:{target}:{hash(geo) if geo else ''}"

                    return "|".join(_step_sig(s) for s in p.steps if s.op not in ("observe", "say", "ask", "wait_ui"))

                for turn in itertools.count():
                    # Neither a cached plan nor another caller may turn an absent action into success.
                    if not current_plan.steps:
                        final_status = "failed"
                        unfinished = "Planlayıcı sonraki adımı üretemedi; görev tamamlanmadı"
                        break
                    sig = loop_key(_plan_signature(current_plan), current_plan, current_snap)
                    if sig:
                        seen_turn_sigs.add(sig)
                    for s in current_plan.steps:
                        if s.op in ("launch_app", "focus_app") and s.app:
                            launched_targets.add(s.app.strip().lower())
                        elif s.op == "open_url" and s.url:
                            launched_targets.add(s.url.strip().lower())

                    plan_id = current_plan.plan_id
                    await emit(
                        "plan_started",
                        {
                            "plan_id": current_plan.plan_id,
                            "goal": current_plan.goal,
                            "summary": current_plan.summary,
                            "lane": current_plan.lane,
                            "steps": [
                                {"id": s.id, "op": s.op, "label": s.label or s.app or s.url or s.text or s.op, "risk": s.risk}
                                for s in current_plan.steps
                            ],
                        },
                    )
                    if current_plan.summary:
                        await emit("assistant_say", {"text": current_plan.summary, "audio_b64": None})

                    active_pid = current_plan.plan_id

                    async def on_step(step: MacroStep, status: str, detail: str, duration_ms: int, _pid: str = active_pid) -> None:
                        if step.op in ("say", "ask") and status == "done" and step.text:
                            await emit("assistant_say", {"text": step.text, "audio_b64": None})
                        await emit(
                            "step_update",
                            {
                                "plan_id": _pid,
                                "step_id": step.id,
                                "status": status,
                                "detail": detail,
                                "duration_ms": duration_ms,
                            },
                        )

                    exec_res = await self.executor.execute_plan(
                        current_plan,
                        current_snap,
                        reflex_risk=reflex_risk,
                        abort_event=abort_ev,
                        on_step=on_step,
                        on_approval=request_approval,
                    )

                    if exec_res.step_logs:
                        turn_history.append(f"Turn {turn + 1} ({current_plan.summary[:80]}): " + "; ".join(exec_res.step_logs[-10:]))
                    else:
                        turn_history.append(
                            f"Turn {turn + 1}: completed {exec_res.completed_steps}/{exec_res.total_steps}"
                            + (f" (drift: {exec_res.drift_reason})" if exec_res.drifted else "")
                        )

                    if exec_res.aborted or abort_ev.is_set():
                        final_status = "aborted"
                        break
                    if exec_res.denied_by_user:
                        final_status = "denied"
                        break
                    if exec_res.asked:
                        self._pending_question = PendingQuestion(goal=goal, question=exec_res.asked, turn_history=tuple(turn_history))
                        final_status = "needs_input"
                        break
                    if run_dry and not exec_res.drifted:
                        final_status = "dry_run_done"
                        break
                    if (exec_res.done_requested or current_plan.done) and not exec_res.drifted:
                        final_status = "completed"
                        break

                    has_observe_or_discovery = any(s.op in ("observe", "list_apps", "launch_app", "open_url") for s in current_plan.steps)
                    should_continue = (
                        not self.config.demo_mode
                        and not run_dry
                        and (
                            (
                                has_observe_or_discovery
                                and (is_visual_goal or any(s.op in ("observe", "list_apps", "launch_app") for s in current_plan.steps))
                            )
                            or ran_multi_turn
                            or (is_visual_goal and not any(s.op == "say" for s in current_plan.steps))
                        )
                    )

                    if not should_continue:
                        final_status, saved_routine, chk_cost = await self._checkpoint_and_replan(
                            goal=goal,
                            before_snap=first_snap,
                            plan=current_plan,
                            exec_res=exec_res,
                            reflex_risk=reflex_risk,
                            abort_ev=abort_ev,
                            touch=touch,
                            run_dry=run_dry,
                            emit=emit,
                            request_approval=request_approval,
                        )
                        total_cost += chk_cost
                        break

                    # Next visual observe -> act turn: wait for page/app render & bypass stale stream cache!
                    ran_multi_turn = True
                    opened_something = any(s.op in ("open_url", "launch_app") for s in current_plan.steps)
                    if opened_something:
                        next_snap = await self._snapshot_when_settled(current_snap.ax_hash, abort_ev)
                    else:
                        await asyncio.sleep(0.20)
                        next_snap = await self.inspector.snapshot_async(self.screen.screen_size, daemon=self.daemon, allow_ocr=False)
                    if abort_ev.is_set():
                        final_status = "aborted"
                        break

                    await self._attach_installed_apps(next_snap)
                    await self._attach_planner_frame(next_snap)
                    current_snap = next_snap

                    drift_hint = exec_res.drift_reason if exec_res.drifted else None
                    # What is already open is guidance for the next turn, not a failure: sent as drift it routed
                    # every planned look-then-act turn to the smart lane, 2.7-3.9 s each (action eval, 2026-12-17).
                    guard_note = (
                        (
                            f"ALREADY_OPENED={sorted(launched_targets)}. "
                            "DO NOT call launch_app, focus_app, open_url, or cmd+n again for already-opened apps/URLs; "
                            "act directly on the current visible canvas/window and finish with done=true."
                        )
                        if launched_targets
                        else None
                    )

                    next_plan = await self.planner.plan(
                        goal=goal,
                        snapshot=current_snap,
                        needs_vision=True,
                        drift_context=drift_hint,
                        turn_note=guard_note,
                        turn_history=turn_history,
                    )
                    next_sig = loop_key(_plan_signature(next_plan), next_plan, current_snap)
                    if next_sig and next_sig in seen_turn_sigs:
                        # Hard anti-loop breaker: model repeated exact same action -> ask once more with strict correction
                        logger.warning("Anti-loop guard caught repeated plan signature '%s'; forcing new action", next_sig)
                        next_plan = await self.planner.plan(
                            goal=goal,
                            snapshot=current_snap,
                            needs_vision=True,
                            drift_context=(
                                f"LOOP_DETECTED: You just repeated '{next_sig}'. "
                                "STOP reopening the app or creating new windows! "
                                "Either act directly on the visible canvas/window now (for drawings: key '7' then one sketch_image step), "
                                "or try a genuinely different approach, or return done=true."
                            ),
                            turn_history=turn_history,
                        )
                        if loop_key(_plan_signature(next_plan), next_plan, current_snap) in seen_turn_sigs:
                            await emit(
                                "assistant_say",
                                {"text": "Aynı adım tekrarlandığı için döngüyü durdurdum.", "audio_b64": None},
                            )
                            final_status = "failed"
                            unfinished = "Aynı adım tekrarlandı; görev tamamlanmadı"
                            break

                    current_plan = next_plan
                    current_plan.lane = f"turn_{turn + 2}"
                    total_cost += current_plan.cost_usd
                    await emit(
                        "telemetry",
                        {
                            "phase": "plan",
                            "latency_ms": current_plan.latency_ms,
                            "cache_hit_pct": current_plan.cache_hit_pct,
                            "model": current_plan.model,
                            "cost_usd": current_plan.cost_usd,
                            "prefix_sha": current_plan.cache_prefix_sha256[:8],
                        },
                    )

                total_ms = int((time.perf_counter() - t0) * 1000)
                if unfinished is not None:
                    await emit("assistant_say", {"text": unfinished + ".", "audio_b64": None})
                await emit(
                    "run_finished",
                    {
                        "plan_id": plan_id,
                        "status": final_status,
                        "total_ms": total_ms,
                        "total_cost_usd": round(total_cost, 6),
                        "saved_routine": saved_routine,
                        **({"error": unfinished} if unfinished is not None else {}),
                    },
                )
                return {
                    "status": final_status,
                    "plan_id": plan_id,
                    "total_ms": total_ms,
                    "total_cost_usd": round(total_cost, 6),
                }

            except AppActivationUnverified as exc:
                err_msg = str(exc)
                logger.warning("App activation not verified: %s", err_msg)
                await emit("assistant_say", {"text": err_msg, "audio_b64": None})
                await emit(
                    "run_finished",
                    {
                        "plan_id": plan_id,
                        "status": "failed",
                        "error": err_msg,
                        "total_ms": int((time.perf_counter() - t0) * 1000),
                        "total_cost_usd": round(total_cost, 6),
                        "saved_routine": False,
                    },
                )
                return {"status": "failed", "error": err_msg}

            except PlannerError as exc:
                err_msg = f"Planlayıcı hatası ({self.config.planner_spec}): {exc}"
                logger.error(err_msg)
                await emit("assistant_say", {"text": err_msg, "audio_b64": None})
                await emit(
                    "run_finished",
                    {
                        "plan_id": plan_id,
                        "status": "failed",
                        "error": err_msg,
                        "total_ms": int((time.perf_counter() - t0) * 1000),
                        "total_cost_usd": round(total_cost, 6),
                        "saved_routine": False,
                    },
                )
                return {"status": "failed", "error": err_msg}

            except Exception as exc:
                err_msg = f"Beklenmeyen hata ({exc.__class__.__name__}): {exc}"
                logger.exception("Unhandled orchestrator error")
                await emit("assistant_say", {"text": err_msg, "audio_b64": None})
                await emit(
                    "run_finished",
                    {
                        "plan_id": plan_id,
                        "status": "failed",
                        "error": err_msg,
                        "total_ms": int((time.perf_counter() - t0) * 1000),
                        "total_cost_usd": round(total_cost, 6),
                        "saved_routine": False,
                    },
                )
                return {"status": "failed", "error": err_msg}
            finally:
                if self._current_abort is abort_ev:
                    self._current_abort = None
