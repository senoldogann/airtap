"""Code-enforced Safety Gate (Law 5 — Hardened).

Safety is enforced deterministically in Python on the REAL resolved OS target,
never trusting the LLM's self-reported label, app name, or risk level.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from airtap.models import AXNode, MacroStep, RiskLevel
from airtap.os.browser import PAGE_URL_TOKEN

# Destructive, external-communication, financial, or credential-touching patterns (EN + TR)
CRITICAL_LABEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(send|submit|publish|post|tweet|reply|comment|share|invite|merge|deploy)\b", re.I),
    re.compile(r"\b(delete|remove|trash|erase|wipe|purge|destroy|reset|revoke|cancel|terminate|uninstall)\b", re.I),
    re.compile(r"\b(pay|buy|purchase|checkout|order|confirm payment|transfer|wire|charge|subscribe|withdraw)\b", re.I),
    re.compile(r"\b(password|passkey|2fa|otp|secret|api key|token|credit card|cvv|keychain)\b", re.I),
    re.compile(r"\b(approve|allow|always allow|trust|authorize|accept|install|sign in)\b", re.I),
    re.compile(r"\b(rm|curl|chmod|kill)\b", re.I),
    re.compile(r"\b(gönder|yayınla|paylaş|sil|kaldır|sıfırla|öde|satın al|ödeme|havale|şifre|onayla|kabul et|izin ver)\b", re.I),
)

TERMINAL_OR_CODE_APPS: frozenset[str] = frozenset(
    {
        "terminal",
        "iterm",
        "iterm2",
        "warp",
        "alacritty",
        "kitty",
        "ghostty",
        "wezterm",
        "hyper",
        "visual studio code",
        "code",
        "code - insiders",
        "cursor",
        "windsurf",
        "zed",
        "xcode",
        "intellij idea",
        "pycharm",
        "webstorm",
        "goland",
        "clion",
        "jetbrains",
    }
)

TERMINAL_OR_CODE_BUNDLE_PREFIXES: tuple[str, ...] = (
    "com.apple.terminal",
    "com.googlecode.iterm2",
    "dev.warp.",
    "com.mitchellh.ghostty",
    "org.alacritty",
    "net.kovidgoyal.kitty",
    "dev.zed.",
    "com.microsoft.vscode",
    "com.todesktop.230313mzl4w4u92",  # Cursor
    "com.exafunction.windsurf",
    "com.jetbrains.",
    "com.apple.dt.xcode",
)

DANGEROUS_HOTKEYS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"cmd", "q"}),
        frozenset({"cmd", "shift", "delete"}),
        frozenset({"cmd", "shift", "backspace"}),
        frozenset({"cmd", "alt", "esc"}),
        frozenset({"cmd", "alt", "escape"}),
        frozenset({"cmd", "opt", "esc"}),
        frozenset({"cmd", "opt", "escape"}),
        frozenset({"cmd", "option", "esc"}),
        frozenset({"cmd", "ctrl", "q"}),
        frozenset({"cmd", "return"}),
        frozenset({"cmd", "enter"}),
    }
)

_MUTATING_OPS: frozenset[str] = frozenset({"click_ax", "click_xy", "double_click", "right_click", "type", "key", "hotkey", "shell"})
ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})
# Roles whose click only moves keyboard focus.
EDITABLE_ROLES: frozenset[str] = frozenset({"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSecureTextField"})
# Roles whose click toggles a state the user can toggle back.
_TOGGLE_ROLES: frozenset[str] = frozenset({"AXCheckBox", "AXRadioButton"})


def is_safe_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme.lower() in ALLOWED_URL_SCHEMES and bool(parsed.netloc)
    except Exception:
        return False


def _is_terminal_or_ide(app_name: str, bundle_id: str = "") -> bool:
    alow = app_name.strip().lower()
    if alow in TERMINAL_OR_CODE_APPS or any(t in alow for t in ("terminal", "iterm", "jetbrains", "intellij", "pycharm")):
        return True
    blow = bundle_id.strip().lower()
    return any(blow.startswith(p) for p in TERMINAL_OR_CODE_BUNDLE_PREFIXES)


def _normalize_hotkey_set(keys: list[str] | None) -> frozenset[str]:
    aliases = {"command": "cmd", "meta": "cmd", "control": "ctrl", "option": "opt"}
    return frozenset(aliases.get(k.strip().lower(), k.strip().lower()) for k in (keys or []) if k.strip())


def inherits_goal_risk(step: MacroStep, resolved_node: AXNode | None) -> bool:
    """Whether a step takes on the reflex's goal-level risk.

    A goal flagged high-risk ("fill the form and send it") must pause before the step that commits it,
    not before every keystroke: typing without a newline or Enter, focusing a text field and toggling a
    checkbox are undone as easily as they are done. Every web-form step paused in the action eval
    (2026-12-17). The committing step still pauses: it is a click, key, hotkey or shell step that does
    not match these cases, and keyword, secure-field and terminal rules still apply to every step."""
    if step.op not in _MUTATING_OPS:
        return False
    if step.op == "type":
        text = step.text or ""
        return bool(step.enter) or "\n" in text or "\r" in text
    if step.op == "click_ax" and resolved_node is not None:
        return resolved_node.role not in (EDITABLE_ROLES - {"AXSecureTextField"}) | _TOGGLE_ROLES
    return True


def keyword_check_applies(step: MacroStep) -> bool:
    """Whether sensitive keywords ("pay", "delete", "send") in a step can make it risky.

    Keywords mark the control a step acts on. A `say` that repeats the goal, or text typed into a field
    without submitting it, acts on nothing: "Faturayı öde" (pay the bill) as a to-do item paused the
    typing and the spoken reply for approval (action eval, 2026-12-17). Typed text that is submitted
    (Enter or a line break) is still checked."""
    if step.op == "type":
        text = step.text or ""
        return bool(step.enter) or "\n" in text or "\r" in text
    return step.op in _MUTATING_OPS or step.op == "open_url"


_DELETE_KEYS: frozenset[str] = frozenset({"delete", "backspace"})
_SELECT_ALL: frozenset[str] = frozenset({"cmd", "a"})
_FINDER_TRASH_HOTKEYS: frozenset[frozenset[str]] = frozenset({frozenset({"cmd", "delete"}), frozenset({"cmd", "backspace"})})
_FINDER_BUNDLE = "com.apple.finder"


@dataclass(frozen=True)
class HostProcesses:
    """The processes Airtap runs in: its own pid and its ancestors, by pid and by lower-case name."""

    pids: frozenset[int]
    names: frozenset[str]


# Always protected, whatever started the server: the server, its interpreter, the tunnel and the keep-awake.
AIRTAP_PROCESS_NAMES: frozenset[str] = frozenset({"airtap", "airtap-mac", "airtap-hud", "python", "uvicorn", "tailscale", "caffeinate"})
_STOP_WORDS = re.compile(r"\b(kill|killall|pkill|quit|terminate)\b", re.I)
_WORDS = re.compile(r"[A-Za-z0-9_.-]+")
_QUIT_HOTKEYS: frozenset[frozenset[str]] = frozenset({frozenset({"cmd", "q"}), frozenset({"cmd", "w"})})


def stops_host(step: MacroStep, front_app: str, host: HostProcesses) -> str | None:
    """Why this step would stop Airtap itself, or None.

    "Bilgisayardaki gereksiz terminali kapat" (close the unneeded terminal) ran `quit app "Terminal"`
    in YOLO and quit the Terminal the server ran in: the phone lost the Mac (live use, 2026-12-17)."""
    protected = host.names | AIRTAP_PROCESS_NAMES
    if step.op == "shell":
        command = step.command or ""
        if not _STOP_WORDS.search(command):
            return None
        lowered = command.lower()
        words = _WORDS.findall(lowered)
        hits = sorted(n for n in protected if n in lowered) + sorted(w for w in words if w.isdigit() and int(w) in host.pids)
        return f"Stops what Airtap runs in ({', '.join(hits)}): the phone would lose this Mac" if hits else None
    if step.op == "hotkey" and _normalize_hotkey_set(step.keys) in _QUIT_HOTKEYS and front_app.strip().lower() in host.names:
        return f"Closes {front_app}, which Airtap runs in: the phone would lose this Mac"
    return None


def yolo_guard(step: MacroStep, previous: MacroStep | None, bundle_id: str) -> str | None:
    """Why this step asks even in YOLO mode, or None.

    YOLO skips approvals for what the user asked for. These steps destroy more than a spoken request
    can name: "Ekrandaki resmi siler misin?" (delete the picture on screen) was planned as select-all +
    Delete and wiped the front document in YOLO although the reflex rated the goal risk 2 / clarify
    (live use, 2026-12-17)."""
    previous_select_all = previous is not None and previous.op == "hotkey" and _normalize_hotkey_set(previous.keys) == _SELECT_ALL
    if step.op == "key" and (step.name or "").strip().lower() in _DELETE_KEYS and previous_select_all:
        return "Select-all followed by Delete erases everything in the front window"
    if step.op == "hotkey" and _normalize_hotkey_set(step.keys) in _FINDER_TRASH_HOTKEYS and bundle_id.strip().lower() == _FINDER_BUNDLE:
        return "Moves the selected Finder items to the Trash"
    return None


def evaluate_step_risk(
    step: MacroStep,
    *,
    reflex_risk: RiskLevel = 0,
    resolved_node: AXNode | None = None,
    front_app: str = "",
    bundle_id: str = "",
    unresolved_click: bool = False,
    in_canvas: bool = False,
) -> tuple[RiskLevel, str]:
    """Return deterministic effective risk (0..2) and human-readable reason."""
    inherited = int(reflex_risk) if inherits_goal_risk(step, resolved_node) else 0
    risk: int = max(int(step.risk), inherited)
    reasons: list[str] = []

    if step.op == "shell":
        risk = 2
        reasons.append(f"Shell execution always requires approval: {(step.command or '')[:70]}")

    # A "{page_url}…" template is filled from the tab's own http(s) address; the executor checks the result.
    if step.op == "open_url" and not (step.url and (is_safe_url(step.url) or step.url.startswith(PAGE_URL_TOKEN))):
        risk = 2
        reasons.append(f"Blocked non-http(s) URL scheme: {step.url}")

    if unresolved_click and not in_canvas and step.op in ("click_ax", "click_xy"):
        risk = 2
        reasons.append(f"UNRESOLVED @({step.x},{step.y}) target requires confirmation")

    # Check UNION of actual OS frontmost app/bundle AND step.app (prevents step.app spoofing)
    is_term = _is_terminal_or_ide(front_app, bundle_id) or (bool(step.app) and _is_terminal_or_ide(step.app or ""))
    has_newline = bool(step.text and ("\n" in step.text or "\r" in step.text))
    if is_term and (
        (step.op == "type" and (step.enter or has_newline))
        or (step.op == "key" and (step.name or "").strip().lower() in ("return", "enter"))
        or (step.op == "hotkey" and bool(_normalize_hotkey_set(step.keys) & {"return", "enter"}))
    ):
        risk = 2
        reasons.append(f"Command submission inside {front_app or step.app} requires approval")

    if step.op == "hotkey":
        hk = _normalize_hotkey_set(step.keys)
        if hk in DANGEROUS_HOTKEYS:
            risk = 2
            reasons.append(f"Sensitive shortcut {'+'.join(sorted(hk))} requires approval")

    if resolved_node is not None and resolved_node.role == "AXSecureTextField":
        risk = 2
        reasons.append("Interacting with password/secure field requires approval")

    # Inspect BOTH real OS target AND planner fields (never trust planner label alone!)
    inspect_parts = [
        resolved_node.title if resolved_node else "",
        resolved_node.value or "" if resolved_node else "",
        step.label or "",
        step.text or "",
        step.command or "",
        step.url or "",
    ]
    inspect_text = " ".join(p for p in inspect_parts if p)
    if inspect_text and keyword_check_applies(step):
        for pat in CRITICAL_LABEL_PATTERNS:
            m = pat.search(inspect_text)
            if m:
                risk = 2
                target_desc = f' on real UI "{resolved_node.title}"' if (resolved_node and resolved_node.title) else ""
                reasons.append(f"Sensitive keyword '{m.group(0)}'{target_desc}")
                break

    if step.risk >= 2 and not reasons:
        reasons.append("Planner flagged step as high-risk")
    elif inherited >= 2 and not reasons:
        reasons.append("Decision 2 flagged request as high-risk")

    final_risk: RiskLevel = 2 if risk >= 2 else (1 if risk == 1 else 0)
    return final_risk, ("; ".join(reasons) if reasons else "Safe navigation / local action")
