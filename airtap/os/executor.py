"""Hardened Local Speculative Executor with daemon RPC, strict fingerprints, TOCTOU guard, and process-group STOP."""

# pyright: reportAttributeAccessIssue=false, reportMissingImports=false
# Reason: pyobjc (Quartz, ApplicationServices, AppKit) ships no type stubs, so every
# attribute of those modules is unknown to the checker, and it is macOS-only, so the Linux CI
# gate checks this file without it installed. Only this file's lazy imports use them.

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import signal
import subprocess
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote_plus

from airtap.engine.imagegen import (
    GeminiImageClient,
    ImageGenerationError,
    line_art_prompt,
    normalize_aspect,
    output_path,
    picture_prompt,
)
from airtap.engine.linetrace import (
    LineTraceError,
    TracedDrawing,
    TraceSettings,
    catmull_rom,
    fit_into_box,
    stroke_length,
    trace_line_art,
)
from airtap.engine.planner import PlannerError
from airtap.engine.svg_lineart import SVG_LINE_ART_SYSTEM_PROMPT, LineArtError, line_art_request, svg_line_art
from airtap.models import (
    AgentCursorEvent,
    AgentCursorKind,
    ApprovalRequest,
    AXNode,
    DesktopSnapshot,
    ExpectAssertion,
    MacroPlan,
    MacroStep,
    RiskLevel,
)
from airtap.os.apps import AppQuitError, quit_app
from airtap.os.browser import (
    CHROME_BUNDLE_ID,
    PAGE_URL_TOKEN,
    SAFARI_BUNDLE_ID,
    BrowserUrlError,
    close_tab_by_host,
    fill_page_url,
    focus_reusable_tab,
    front_url,
    is_scriptable_browser,
    normalize_host,
    set_front_url,
)
from airtap.os.host import host_processes
from airtap.os.native_bridge import outcome_unknown
from airtap.os.perception import AXInspector, _redact_value
from airtap.os.safety import EDITABLE_ROLES, PASSIVE_OPS, evaluate_step_risk, is_safe_url, stops_host, yolo_guard

if TYPE_CHECKING:
    from airtap.os.native_bridge import NativeDaemonClient

logger = logging.getLogger("airtap.executor")

StepCallback = Callable[[MacroStep, str, str, int], Awaitable[None]]
ApprovalCallback = Callable[[ApprovalRequest], Awaitable[bool]]
# Display-only and fire-and-forget: the sink must never block the action it describes.
CursorSink = Callable[[AgentCursorEvent], None]
# (system prompt, user text) -> the planner model's free-text answer; raises PlannerError.
LineArtWriter = Callable[[str, str], Awaitable[str]]


def _has_secure_text_field(snap: DesktopSnapshot) -> bool:
    return any(el.role == "AXSecureTextField" for el in snap.elements)


_JPEG = "image/jpeg"


@dataclass
class ExecutionResult:
    completed_steps: int
    total_steps: int
    drifted: bool = False
    drift_reason: str = ""
    aborted: bool = False
    denied_by_user: bool = False
    total_ms: int = 0
    done_requested: bool = False
    done_reason: str = ""
    step_logs: list[str] = field(default_factory=list)


class ActionOutcomeUnverified(RuntimeError):
    """The action may have taken effect; finish without replaying it."""


class AppActivationUnverified(ActionOutcomeUnverified):
    """The app activation has no foreground evidence; end the run instead of replaying it."""


NAVIGATION_UNVERIFIED = "Airtap did not verify the destination after the action. It was not repeated."


# Tracing settings for generated line art (tuned on 1376x768 Gemini output: ~300 strokes).
_SKETCH_TRACE = TraceSettings(
    work_width=900,
    ink_threshold=150,
    smooth_radius=3,
    simplify_px=0.9,
    min_stroke_px=6.0,
    join_gap_px=2.5,
    max_strokes=420,
)
# Browsers deliver one pointermove per display frame, so the pen must move slowly
# enough that every frame lands close to the true path (~15pt per 60Hz frame).
_SKETCH_PT_PER_MS = 0.9
_SKETCH_MS_PER_VERTEX = 9
_SKETCH_FRONT_CHECK_EVERY = 25
_SKETCH_STROKE_GAP_S = 0.018
# Keep generated strokes off Excalidraw/jspaint toolbars, hints and zoom controls.
_SKETCH_MARGIN = {"left": 0.06, "right": 0.06, "top": 0.20, "bottom": 0.12}
GENERATED_IMAGE_DIR = Path.home() / "Pictures" / "Airtap"
_CURSOR_PATH_MAX_POINTS = 48
# The user's pointer is put back only if it is still where our last event left it.
_POINTER_RESTORE_TOLERANCE_PT = 3.0


def cursor_path(points: list[list[float]], max_points: int) -> list[list[float]]:
    """Downsample a pointer route for display, keeping both endpoints."""
    if len(points) <= max_points:
        picked = points
    else:
        stride = (len(points) - 1) / (max_points - 1)
        picked = [points[round(i * stride)] for i in range(max_points)]
    return [[round(p[0], 1), round(p[1], 1)] for p in picked]


# Ops that post events through the HID tap: the target app handles them from its event queue, later.
_HID_OPS: frozenset[str] = frozenset({"click_xy", "double_click", "right_click", "drag", "draw_path", "type", "hotkey", "key", "scroll"})
# How long an app needs to drain posted HID events before a direct AXPress may act (an AXPress runs at
# once and overtook a checkbox click in the action eval: the form was sent unchecked, 2026-12-17).
HID_SETTLE_S = 0.12


# Keys that only move the caret or the selection. Modifiers are ignored: cmd+down, shift+end, opt+left.
_CARET_KEYS: frozenset[str] = frozenset({"up", "down", "left", "right", "home", "end", "pageup", "pagedown", "page_up", "page_down", "tab"})
_MODIFIER_KEYS: frozenset[str] = frozenset({"cmd", "command", "ctrl", "control", "opt", "option", "alt", "shift", "fn"})
# Roles whose AXPress opens a menu the app shows a moment later.
_MENU_ROLES: frozenset[str] = frozenset({"AXPopUpButton", "AXMenuButton"})
# How long a menu needs to open after an AXPress before keys reach it (the action eval sent Down + Return
# 17 ms after pressing a <select>; Safari dropped them and the country stayed unchanged, 2026-12-17).
MENU_SETTLE_S = 0.35
# A menu closes and its pop-up shows the new value later than 250 ms: the eval reported false drift on
# the Return that picked a country, then spent ~3 s on a checkpoint and a replan (2026-12-17).
MENU_VERIFY_WINDOW_S = 3.0
MENU_VERIFY_MS = 900


# Shortcuts that select or copy: the AX tree stays as it was (cmd+a reported false drift, and the empty
# replan after it ended the run before cmd+c, action eval 2026-12-17).
_SELECT_COPY_HOTKEYS: frozenset[frozenset[str]] = frozenset({frozenset({"cmd", "a"}), frozenset({"cmd", "c"})})


def moves_caret_only(step: MacroStep) -> bool:
    """Whether a key or hotkey step only moves the caret, selects or copies."""
    if step.op == "key":
        keys = [step.name or ""]
    elif step.op == "hotkey":
        keys = list(step.keys or [])
    else:
        return False
    named = [k.strip().lower() for k in keys if k.strip()]
    if frozenset("cmd" if k == "command" else k for k in named) in _SELECT_COPY_HOTKEYS:
        return True
    plain = [k for k in named if k not in _MODIFIER_KEYS]
    return bool(plain) and all(k in _CARET_KEYS for k in plain)


# Steps whose effect a fresh AX snapshot shows: a click or a key either changes the screen or did nothing.
_EFFECT_OPS: frozenset[str] = frozenset({"click_ax", "click_xy", "double_click", "right_click", "hotkey", "key"})
# Steps a plan may also hold and still be checked: they only bring the target app forward.
_SETUP_OPS: frozenset[str] = frozenset({"focus_app", "launch_app"})
NO_EFFECT = "NO_EFFECT: the clicks and keys changed nothing on screen, so the goal is not done; look and try another way"
EFFECT_WAIT_S = 1.0


def needs_effect_check(plan: MacroPlan) -> bool:
    """Whether the plan's done must wait for a visible effect; pure.

    The planner writes "Chrome kapatıldı" and done in the same plan as the ⌘Q, before anything ran, so a key that did
    nothing still ended as success (2026-12-18, three times). Only plans of clicks and keys are checked: their
    effect shows in the AX tree, while typed field values, shell commands and copies may not."""
    if not any(s.op == "done" for s in plan.steps):
        return False
    actions = [s for s in plan.steps if s.op not in PASSIVE_OPS]
    effects = [s for s in actions if s.op in _EFFECT_OPS]
    if not effects or any(s.op not in _EFFECT_OPS | _SETUP_OPS for s in actions):
        return False
    return not any(s.op in ("hotkey", "key") and moves_caret_only(s) for s in effects)


def is_quit_hotkey(keys: list[str]) -> bool:
    """⌘Q, however the planner spelled the modifier; pure."""
    named = sorted("cmd" if k.strip().lower() == "command" else k.strip().lower() for k in keys)
    return named == ["cmd", "q"]


def screen_moved(before: DesktopSnapshot, after: DesktopSnapshot) -> bool:
    """Whether anything the AX snapshot sees changed: the app in front, its window, or the window's contents; pure."""
    return (before.front_app, before.window_title, before.ax_hash) != (after.front_app, after.window_title, after.ax_hash)


def expectation_to_verify(step: MacroStep, node: AXNode | None) -> ExpectAssertion | None:
    """The step's expectation minus ``ax_changed`` when the step cannot change the AX tree.

    Focusing a text field or moving the caret leaves the AX tree and its hash unchanged, so that expectation
    reported false UI drift: a checkpoint plus a replan (~2.7 s), and once an empty replan that ended the
    run before the text was typed (action eval, 2026-12-17)."""
    exp = step.expect
    if exp is None or not exp.ax_changed:
        return exp
    focus_click = step.op == "click_ax" and node is not None and node.role in EDITABLE_ROLES
    if not focus_click and not moves_caret_only(step):
        return exp
    return exp.model_copy(update={"ax_changed": None})


def _expectation_mismatch(exp: ExpectAssertion, before: DesktopSnapshot, latest: DesktopSnapshot) -> str:
    if exp.front_app and exp.front_app.lower() not in latest.front_app.lower():
        return f"Expected front_app '{exp.front_app}', got '{latest.front_app}'"
    if exp.ax_changed and latest.ax_hash == before.ax_hash:
        return AX_UNCHANGED
    if exp.contains_text:
        haystack = f"{latest.window_title} " + " ".join(f"{e.title} {e.value or ''}" for e in latest.elements)
        if exp.contains_text.lower() not in haystack.lower():
            return f"Expected text '{exp.contains_text}' not visible"
    return ""


def _url_key(text: str) -> str:
    decoded = unquote_plus(text).replace("_", " ")
    return "".join(c for c in unicodedata.normalize("NFKD", decoded) if not unicodedata.combining(c)).casefold()


def url_text_contains(haystack: str, needle: str) -> bool:
    """Whether ``needle`` is in ``haystack``, ignoring percent-encoding, +/_ for spaces, case and accents.

    "İstanbul hava durumu" arrives as q=%C4%B0stanbul+hava+durumu, so an expectation of 'Istanbul' failed
    a search that worked and cost a 2-6 s re-plan (action eval, 2026-12-17)."""
    return _url_key(needle) in _url_key(haystack)


AX_UNCHANGED = "Expected UI state to change, AX hash unchanged"


def keep_committed_step(eff_risk: int, drift_reason: str) -> bool:
    """Whether an approved send/submit/delete step stands although the screen did not visibly change.

    Treating it as drift made the re-plan press "Gönder" a second time: a double submit, and 3 s more
    (action eval, 2026-12-17). Many pages commit without visible feedback, so the step is reported as
    pressed without a visible change instead of being repeated."""
    return eff_risk >= 2 and drift_reason == AX_UNCHANGED


FRONT_CONFIRMED_PREFIX = "Front app is now "


def with_confirmed_front_app(exp: ExpectAssertion | None, detail: str) -> ExpectAssertion | None:
    """The expectation checked against the app name the daemon saw come to the front.

    The planner names apps in English ("Calculator") while the front app reports its localized name
    ("Hesap Makinesi"), so a launch the daemon had confirmed failed as UI drift and cost a smart re-plan
    of ~5 s (action eval, 2026-12-17)."""
    if exp is None or not exp.front_app or not detail.startswith(FRONT_CONFIRMED_PREFIX):
        return exp
    return exp.model_copy(update={"front_app": detail.removeprefix(FRONT_CONFIRMED_PREFIX)})


def scroll_point(step_point: tuple[float, float] | None, canvas: dict[str, int] | None) -> tuple[int, int] | None:
    """Where a scroll lands: the planner's point, else the middle of the window's main scroll area.

    A scroll wheel event goes to the window under its location; without one it used the user's pointer, which
    sat over another app, and the page never moved (action eval, 2026-12-17)."""
    if step_point is not None:
        return int(round(step_point[0])), int(round(step_point[1]))
    if canvas is not None:
        return canvas["x"] + canvas["w"] // 2, canvas["y"] + canvas["h"] // 2
    return None


def posted_hid_input(op: str, detail: str) -> bool:
    """Whether a finished step went through the HID tap (as opposed to a direct AXPress)."""
    return op in _HID_OPS or (op == "click_ax" and not detail.startswith("AXPress"))


def should_retry_axpress_as_click(
    step: MacroStep,
    eff_risk: RiskLevel,
    detail: str,
    drift_reason: str,
    resolved_node: AXNode | None,
) -> bool:
    """True when a safe background AXPress produced no AX change (suspected no-op) and merits one local HID click.

    Web buttons frequently return kAXErrorSuccess to AXPress without firing DOM click handlers; retrying once
    at the resolved node's coordinates locally (~40 ms) avoids a 2.4-2.9 s smart-lane replan. Risk-2 steps
    are never retried automatically.
    """
    return (
        step.op == "click_ax"
        and eff_risk < 2
        and detail.startswith("AXPress(bg)")
        and resolved_node is not None
        and "AX hash unchanged" in drift_reason
    )


def should_restore_pointer(now: tuple[float, float], left_at: tuple[float, float], tolerance: float) -> bool:
    """True when the pointer has not moved since our action left it at ``left_at``."""
    return abs(now[0] - left_at[0]) <= tolerance and abs(now[1] - left_at[1]) <= tolerance


def resolve_space(step: MacroStep) -> str:
    """Effective coordinate space: an explicit ``space`` wins; otherwise 0..1 coords mean screen_norm."""
    if "space" in step.model_fields_set:
        return step.space
    values = [v for v in (step.x, step.y, step.x2, step.y2) if v is not None]
    values += [c for p in (step.points or []) for c in p[:2]]
    if values and all(0.0 <= float(v) <= 1.0 for v in values):
        return "screen_norm"
    return "screen_pt"


def sketch_stroke_duration_ms(points: list[list[float]]) -> int:
    """Pen time for one stroke in screen points: slow enough for 60Hz pointer sampling."""
    length = stroke_length([(p[0], p[1]) for p in points])
    return int(max(50, _SKETCH_MS_PER_VERTEX * len(points), length / _SKETCH_PT_PER_MS))


def sketch_target_box(snap: DesktopSnapshot) -> tuple[float, float, float, float]:
    """Drawing box (x, y, w, h) in screen points inside the canvas, minus UI margins."""
    cb = snap.canvas_bounds or {"x": 0, "y": 0, "w": snap.screen_w, "h": snap.screen_h}
    x = cb["x"] + cb["w"] * _SKETCH_MARGIN["left"]
    y = cb["y"] + cb["h"] * _SKETCH_MARGIN["top"]
    w = cb["w"] * (1.0 - _SKETCH_MARGIN["left"] - _SKETCH_MARGIN["right"])
    h = cb["h"] * (1.0 - _SKETCH_MARGIN["top"] - _SKETCH_MARGIN["bottom"])
    return x, y, w, h


_MAC_KEYCODES: dict[str, int] = {
    "return": 36,
    "enter": 36,
    "tab": 48,
    "space": 49,
    "delete": 51,
    "backspace": 51,
    "escape": 53,
    "esc": 53,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pagedown": 121,
    "page_up": 116,
    "page_down": 121,
    "forwarddelete": 117,
    "a": 0,
    "b": 11,
    "c": 8,
    "d": 2,
    "e": 14,
    "f": 3,
    "g": 5,
    "h": 4,
    "i": 34,
    "j": 38,
    "k": 40,
    "l": 37,
    "m": 46,
    "n": 45,
    "o": 31,
    "p": 35,
    "q": 12,
    "r": 15,
    "s": 1,
    "t": 17,
    "u": 32,
    "v": 9,
    "w": 13,
    "x": 7,
    "y": 16,
    "z": 6,
    "0": 29,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "5": 23,
    "6": 22,
    "7": 26,
    "8": 28,
    "9": 25,
    "-": 27,
    "=": 24,
    "[": 33,
    "]": 30,
    ";": 41,
    "'": 39,
    ",": 43,
    ".": 47,
    "/": 44,
    "\\": 42,
    "`": 50,
    "f1": 122,
    "f2": 120,
    "f3": 99,
    "f4": 118,
    "f5": 96,
    "f6": 97,
    "f7": 98,
    "f8": 100,
    "f9": 101,
    "f10": 109,
    "f11": 103,
    "f12": 111,
}


_CLICK_OPS: frozenset[str] = frozenset({"click_ax", "click_xy", "double_click", "right_click"})


def _one_match(matches: list[AXNode], ax_id: str | None) -> AXNode | None:
    """The single candidate, or the one carrying ax_id among several; None when it stays ambiguous."""
    if len(matches) == 1:
        return matches[0]
    return next((e for e in matches if ax_id is not None and e.id == ax_id), None)


class SpeculativeExecutor:
    """Executes multi-step MacroPlans locally with daemon RPC, strict safety checks, and process-group STOP."""

    def __init__(
        self,
        inspector: AXInspector,
        *,
        dry_run: bool = True,
        yolo_mode: bool = False,
        step_pacing_ms: int = 15,
        daemon: NativeDaemonClient | None = None,
        image_client: GeminiImageClient | None = None,
        cursor_sink: CursorSink | None = None,
        line_art_writer: LineArtWriter | None = None,
    ):
        self.inspector = inspector
        self.cursor_sink = cursor_sink
        self._cursor_seq = 0
        self.image_client = image_client
        # Without an image model, sketch_image asks the planner's own model for SVG line art (no tool, no image).
        self.line_art_writer = line_art_writer
        # Belt-and-braces: demo inspector can NEVER run live OS injection or YOLO
        self.dry_run = dry_run or inspector.demo_mode
        self.yolo_mode = yolo_mode and (not self.dry_run) and (not inspector.demo_mode)
        self.step_pacing_ms = step_pacing_ms
        self.daemon = daemon
        self._last_hid_input_t = 0.0
        self._menu_opened_t = 0.0
        self._active_proc: asyncio.subprocess.Process | None = None
        self.host = host_processes(os.getpid())

    def terminate_active_process(self) -> None:
        proc = self._active_proc
        if proc is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)

    def _inject_click(self, x: int, y: int) -> None:
        if platform.system() != "Darwin":
            return
        import Quartz

        pt = (float(x), float(y))
        for ev_type in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            ev = Quartz.CGEventCreateMouseEvent(None, ev_type, pt, Quartz.kCGMouseButtonLeft)
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, 1)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.004)

    def _inject_key(self, key_name: str, modifiers: list[str] | None = None) -> bool:
        if platform.system() != "Darwin":
            return True
        import Quartz

        code = _MAC_KEYCODES.get(key_name.lower())
        if code is None:
            return False
        flags = 0
        for mod in modifiers or []:
            m = mod.lower()
            if m in ("cmd", "command", "meta"):
                flags |= Quartz.kCGEventFlagMaskCommand
            elif m in ("ctrl", "control"):
                flags |= Quartz.kCGEventFlagMaskControl
            elif m in ("alt", "opt", "option"):
                flags |= Quartz.kCGEventFlagMaskAlternate
            elif m == "shift":
                flags |= Quartz.kCGEventFlagMaskShift

        down = Quartz.CGEventCreateKeyboardEvent(None, code, True)
        up = Quartz.CGEventCreateKeyboardEvent(None, code, False)
        if flags:
            Quartz.CGEventSetFlags(down, flags)
            Quartz.CGEventSetFlags(up, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        time.sleep(0.004)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        return True

    def _inject_text_interruptible(self, text: str, enter: bool, abort_event: asyncio.Event) -> bool:
        if platform.system() != "Darwin":
            return True
        import Quartz

        for ch in text:
            if abort_event.is_set():
                return False
            utf16_len = len(ch.encode("utf-16-le")) // 2
            down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(down, utf16_len, ch)
            Quartz.CGEventKeyboardSetUnicodeString(up, utf16_len, ch)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            time.sleep(0.003)
        if enter and not abort_event.is_set():
            self._inject_key("return")
        return not abort_event.is_set()

    def _inject_scroll(self, dx: int, dy: int, at: tuple[int, int] | None) -> None:
        if platform.system() != "Darwin":
            return
        import Quartz

        ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx))
        if at is not None:
            point = (float(at[0]), float(at[1]))
            move = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, point, Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
            Quartz.CGEventSetLocation(ev, point)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def _map_xy(self, x: float, y: float, space: str, snap: DesktopSnapshot) -> tuple[float, float]:
        """Map screen_pt, screen_norm (0..1), or canvas_norm (0..1) into macOS logical screen points."""
        if space == "canvas_norm" and snap.canvas_bounds:
            cb = snap.canvas_bounds
            cx = max(0.0, min(1.0, float(x)))
            cy = max(0.0, min(1.0, float(y)))
            return (cb["x"] + cx * cb["w"], cb["y"] + cy * cb["h"])
        # No CANVAS_BOUNDS was shown to the model (e.g. full-screen canvas): it reasoned
        # about the whole screenshot, so canvas_norm means screen_norm here.
        if space in ("screen_norm", "canvas_norm"):
            return (max(0.0, min(1.0, float(x))) * snap.screen_w, max(0.0, min(1.0, float(y))) * snap.screen_h)
        return (float(x), float(y))

    def _is_point_in_canvas(self, x: float, y: float, snap: DesktopSnapshot) -> bool:
        cb = snap.canvas_bounds
        if not cb:
            return False
        return cb["x"] <= x <= (cb["x"] + cb["w"]) and cb["y"] <= y <= (cb["y"] + cb["h"])

    def _resolve_target_node(self, step: MacroStep, snap: DesktopSnapshot) -> AXNode | None:
        """Resolve real OS target strictly: fingerprint MUST match when present (no stale ax_id fallback).

        A fingerprint is role, title and a 20x20 screen grid cell, so two equal controls close together (two
        "Delete" rows) share one. Several matches resolve only through the step's ax_id; otherwise the step
        fails rather than clicking whichever came first."""
        if step.op == "click_ax":
            if step.ax_fingerprint:
                return _one_match([e for e in snap.elements if e.fingerprint == step.ax_fingerprint], step.ax_id)
            if step.ax_id:
                by_id = next((e for e in snap.elements if e.id == step.ax_id), None)
                if by_id is not None:
                    return by_id
            if step.label:
                lbl = step.label.strip().lower()
                return _one_match([e for e in snap.elements if e.title.strip().lower() == lbl], None)
            return None

        if step.op in ("click_xy", "double_click", "right_click") and step.x is not None and step.y is not None:
            sx, sy = self._map_xy(step.x, step.y, resolve_space(step), snap)
            return self.inspector.element_at(int(round(sx)), int(round(sy)), snap)

        return None

    async def _spawn_shell(self, cmd: str) -> asyncio.subprocess.Process:
        """Start a shell in its own process group, and kill it if a STOP cancels the start.

        The shell already runs before `create_subprocess_shell` returns; a cancel in that window left it and
        its children running with no handle to kill them."""
        spawn = asyncio.ensure_future(
            asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        )
        try:
            return await asyncio.shield(spawn)
        except asyncio.CancelledError:
            await self._kill_process_group(await spawn)
            raise

    async def _kill_process_group(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=1.0)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                proc.kill()
        await proc.wait()

    def _show_cursor(
        self,
        kind: AgentCursorKind,
        point: tuple[float, float] | None,
        path: list[list[float]],
        duration_ms: int,
        label: str,
        snap: DesktopSnapshot,
    ) -> None:
        """Tell the HUD / phone where the agent's own cursor is going (dry-run included)."""
        if self.cursor_sink is None:
            return
        self._cursor_seq += 1
        self.cursor_sink(
            AgentCursorEvent(
                kind=kind,
                x=round(point[0], 1) if point else None,
                y=round(point[1], 1) if point else None,
                path=cursor_path(path, _CURSOR_PATH_MAX_POINTS),
                duration_ms=duration_ms,
                label=label[:40],
                screen_w=snap.screen_w,
                screen_h=snap.screen_h,
                seq=self._cursor_seq,
            )
        )

    async def _pointer_position(self) -> tuple[float, float] | None:
        """The user's real pointer before we inject, or None when it cannot be read."""
        if self.daemon is None:
            return None
        res = await self.daemon.pointer_get()
        if not res.get("ok"):
            logger.warning("pointer_get failed; pointer will not be restored", extra={"response": res})
            return None
        return float(res["x"]), float(res["y"])

    async def _restore_pointer(self, saved: tuple[float, float] | None, left_at: tuple[float, float]) -> None:
        """Put the user's pointer back where it was, unless they moved it meanwhile."""
        if saved is None or self.daemon is None:
            return
        res = await self.daemon.pointer_get()
        if not res.get("ok"):
            logger.warning("pointer_get failed after action", extra={"response": res})
            return
        if not should_restore_pointer((float(res["x"]), float(res["y"])), left_at, _POINTER_RESTORE_TOLERANCE_PT):
            return
        moved = await self.daemon.pointer_move(saved[0], saved[1])
        if not moved.get("ok"):
            logger.warning("pointer_move failed", extra={"response": moved, "x": saved[0], "y": saved[1]})

    async def _run_single_step(
        self,
        step: MacroStep,
        resolved_node: AXNode | None,
        abort_event: asyncio.Event,
        *,
        run_dry: bool,
        snap: DesktopSnapshot | None = None,
    ) -> tuple[bool, str]:
        op = step.op
        prefix = "[DRY-RUN] " if run_dry else ""
        use_daemon = (not run_dry) and (self.daemon is not None) and (not self.inspector.demo_mode)
        cur_snap = snap or DesktopSnapshot()
        if not run_dry and op in ("key", "hotkey", "type"):
            await self._settle_after_menu()

        if op in ("focus_app", "launch_app"):
            app = step.app or ""  # MacroStep validation guarantees a name for app ops
            self._show_cursor("status", None, [], 0, step.label or app, cur_snap)
            if run_dry:
                return True, f"{prefix}Focused {app}"
            if use_daemon and self.daemon is not None:
                res = await self.daemon.launch_app(app)
                if res.get("ok") and res.get("method") == "launch_wait":
                    return True, f"{FRONT_CONFIRMED_PREFIX}{res.get('app', app)}"
                if res.get("ok"):
                    raise AppActivationUnverified(f"macOS accepted the request for '{app}' but did not verify it came to the front")
                if outcome_unknown(res):
                    raise AppActivationUnverified(
                        f"The Mac helper did not verify the activation of '{app}': {res.get('error') or 'no reply'}"
                    )
                return False, f"App '{app}' failed: {res.get('reason') or res.get('error') or 'not found'}"
            if platform.system() != "Darwin":
                raise AppActivationUnverified(f"Airtap did not verify '{app}': actual app activation requires macOS")
            try:
                proc_res = await asyncio.to_thread(subprocess.run, ["open", "-a", app], check=False, timeout=3)
            except subprocess.TimeoutExpired as exc:
                raise AppActivationUnverified(f"macOS did not verify the activation of '{app}': open timed out") from exc
            if proc_res.returncode != 0:
                return False, f"App '{app}' not found"
            raise AppActivationUnverified(f"macOS accepted the request for '{app}' but did not verify it without the Mac helper")

        if op == "list_apps":
            if not run_dry and use_daemon and self.daemon is not None:
                res = await self.daemon.list_apps()
                if res.get("ok"):
                    installed = res.get("installed", [])
                    running = [r.get("name", "") for r in res.get("running", []) if isinstance(r, dict)]
                    return True, f"Running: {', '.join(running[:15])} | Installed: {', '.join(installed[:45])}"
            return True, f"{prefix}Apps: Freeform, Notes, Preview, Safari, Google Chrome, Finder"

        if op == "open_url" and (step.url or "").strip().startswith(PAGE_URL_TOKEN):
            return await self._open_from_page_url((step.url or "").strip(), cur_snap.bundle_id, run_dry, prefix)

        if op == "open_url":
            url = (step.url or "").strip()
            if not is_safe_url(url):
                return False, f"Blocked unsafe URL scheme: {url}"
            self._show_cursor("status", None, [], 0, step.label or url, cur_snap)
            if not run_dry and platform.system() == "Darwin":
                reused = await self._focus_open_tab_by_host(url, cur_snap.bundle_id)
                if reused:
                    return True, f"Reused open tab for {normalize_host(url)}"
            if use_daemon and self.daemon is not None:
                res = await self.daemon.open_url(url)
                if res.get("ok"):
                    return True, f"Opened {url}"
            if not run_dry and platform.system() == "Darwin":
                try:
                    await asyncio.to_thread(subprocess.run, ["open", url], check=False, timeout=3)
                except subprocess.TimeoutExpired:
                    return False, f"open_url '{url}' timed out"
            return True, f"{prefix}Opened {url}"

        if op == "click_ax":
            if resolved_node is not None:
                node_pt = (float(resolved_node.cx), float(resolved_node.cy))
                self._show_cursor("click", node_pt, [], 0, resolved_node.title or step.label or "", cur_snap)
                if not run_dry:
                    pressed_bg = False
                    # Text inputs get a real click, as a person would: AXPress hit an ancestor of a
                    # <textarea>, and AXFocused focused Wikipedia's search box after the page had swapped
                    # it for a new one, so the typed text went nowhere (action eval, 2026-12-17).
                    direct = resolved_node.role not in ("OCRText", *EDITABLE_ROLES)
                    if use_daemon and self.daemon is not None and direct:
                        await self._settle_after_hid()
                        res = await self.daemon.press_at(
                            resolved_node.cx,
                            resolved_node.cy,
                            expected_title=resolved_node.title,
                            expected_role=resolved_node.role,
                        )
                        if outcome_unknown(res):
                            return False, f"AXPress {resolved_node.id} got no answer; not clicked again: {res.get('error')}"
                        pressed_bg = bool(res.get("ok"))
                        if pressed_bg and resolved_node.role in _MENU_ROLES:
                            self._menu_opened_t = time.perf_counter()
                    if not pressed_bg:
                        saved = await self._pointer_position() if use_daemon else None
                        await asyncio.to_thread(self._inject_click, resolved_node.cx, resolved_node.cy)
                        await self._restore_pointer(saved, node_pt)
                    mode_tag = "AXPress(bg)" if pressed_bg else f"Click @({resolved_node.cx},{resolved_node.cy})"
                    return True, f'{mode_tag} {resolved_node.id} "{resolved_node.title}"'
                return True, f'{prefix}Clicked {resolved_node.id} "{resolved_node.title}" @({resolved_node.cx},{resolved_node.cy})'
            if step.x is not None and step.y is not None:
                fallback_pt = (float(step.x), float(step.y))
                self._show_cursor("click", fallback_pt, [], 0, step.label or "", cur_snap)
                if not run_dry:
                    saved = await self._pointer_position() if use_daemon else None
                    await asyncio.to_thread(self._inject_click, int(round(step.x)), int(round(step.y)))
                    await self._restore_pointer(saved, fallback_pt)
                return True, f"{prefix}Clicked fallback @({step.x},{step.y})"
            return False, f"AX target {step.ax_id or step.ax_fingerprint} not found in current UI"

        if op in ("click_xy", "double_click", "right_click"):
            if step.x is None or step.y is None:
                return False, f"{op} missing coordinates"
            sx, sy = self._map_xy(step.x, step.y, resolve_space(step), cur_snap)
            xi, yi = int(round(sx)), int(round(sy))
            clicks = 2 if op == "double_click" else 1
            btn = "right" if op == "right_click" else step.button
            cursor_kind: AgentCursorKind = "click" if op == "click_xy" else op
            self._show_cursor(cursor_kind, (sx, sy), [], 0, step.label or "", cur_snap)
            if not run_dry:
                if use_daemon and self.daemon is not None:
                    # A context menu stays under the pointer: only left clicks give it back.
                    saved = await self._pointer_position() if op != "right_click" else None
                    res = await self.daemon.mouse_click(xi, yi, button=btn, clicks=clicks)
                    if res.get("ok"):
                        await self._restore_pointer(saved, (float(xi), float(yi)))
                        return True, f"{op} @({xi},{yi})"
                    if outcome_unknown(res):
                        return False, f"{op} @({xi},{yi}) got no answer; not clicked again: {res.get('error')}"
                    if op != "click_xy":
                        return False, f"{op} failed: {res.get('reason', 'daemon error')}"
                elif op != "click_xy":
                    return False, f"{op} needs the native airtap-mac daemon"
                await asyncio.to_thread(self._inject_click, xi, yi)
            return True, f"{prefix}{op} @({xi},{yi})"

        if op == "drag":
            if step.x is None or step.y is None or step.x2 is None or step.y2 is None:
                return False, "drag missing x, y, x2, y2"
            x1, y1 = self._map_xy(step.x, step.y, resolve_space(step), cur_snap)
            x2, y2 = self._map_xy(step.x2, step.y2, resolve_space(step), cur_snap)
            self._show_cursor("drag", (x1, y1), [[x1, y1], [x2, y2]], step.duration_ms, step.label or "", cur_snap)
            if not run_dry:
                if not use_daemon or self.daemon is None:
                    return False, "drag needs the native airtap-mac daemon"
                saved = await self._pointer_position()
                res = await self.daemon.drag(x1, y1, x2, y2, duration_ms=step.duration_ms, button=step.button)
                if not res.get("ok"):
                    return False, f"drag failed: {res.get('reason', 'error')}"
                await self._restore_pointer(saved, (x2, y2))
            return True, f"{prefix}Dragged ({int(x1)},{int(y1)})→({int(x2)},{int(y2)})"

        if op == "draw_path":
            pts = step.points or []
            if len(pts) < 2:
                return False, "draw_path requires at least 2 [x, y] points"
            mapped = [
                [round(mx, 1), round(my, 1)]
                for p in pts
                if len(p) >= 2
                for mx, my in [self._map_xy(p[0], p[1], resolve_space(step), cur_snap)]
            ]
            if len(mapped) < 2:
                return False, "draw_path had invalid points"
            curve = [[round(cx, 1), round(cy, 1)] for cx, cy in catmull_rom([(p[0], p[1]) for p in mapped], 4.0)]
            duration = max(step.duration_ms, sketch_stroke_duration_ms(mapped))
            start_pt = (curve[0][0], curve[0][1])
            self._show_cursor("draw", start_pt, curve, duration, step.label or "", cur_snap)
            if not run_dry:
                if not use_daemon or self.daemon is None:
                    return False, "draw_path needs the native airtap-mac daemon"
                saved = await self._pointer_position()
                res = await self.daemon.draw_path(curve, duration_ms=duration, button=step.button)
                if not res.get("ok"):
                    return False, f"draw_path failed: {res.get('reason', 'error')}"
                await self._restore_pointer(saved, (curve[-1][0], curve[-1][1]))
            return True, f"{prefix}Drew path ({len(mapped)} pts · {step.label or 'stroke'})"

        if op == "sketch_image":
            return await self._sketch_image(step, cur_snap, abort_event, run_dry=run_dry, use_daemon=use_daemon)

        if op == "generate_image":
            return await self._generate_image(step, run_dry=run_dry)

        if op == "observe":
            return True, f"{prefix}Observed fresh screen"

        if op == "done":
            return True, step.reason or step.text or "Tamamlandı."

        if op == "type":
            txt = step.text or ""
            self._show_cursor("type", None, [], 0, step.label or txt[:28], cur_snap)
            if not run_dry:
                if use_daemon and self.daemon is not None and len(txt) <= 400:
                    res = await self.daemon.type_fast(txt, enter=step.enter)
                    if res.get("ok"):
                        return True, f'Typed "{txt[:42]}"' + (" + Enter" if step.enter else "")
                    if outcome_unknown(res):
                        return False, f"Typing got no answer; not typed again: {res.get('error')}"
                ok = await asyncio.to_thread(self._inject_text_interruptible, txt, step.enter, abort_event)
                if not ok:
                    return False, "Typing interrupted by STOP"
            return True, f'{prefix}Typed "{txt[:42]}"' + (" + Enter" if step.enter else "")

        if op == "hotkey":
            keys = step.keys or []
            if not keys:
                return False, "Empty hotkey"
            self._show_cursor("key", None, [], 0, step.label or "+".join(keys), cur_snap)
            if keys == ["cmd", "w"] and step.url:
                target_host = normalize_host(step.url)
                if not target_host:
                    return False, f"Invalid site host in {step.url!r}"
                if run_dry:
                    return True, f"{prefix}Closed tab for {target_host}"
                if platform.system() == "Darwin":
                    closed = await self._close_open_tab_by_host(target_host, cur_snap.bundle_id)
                    if closed:
                        return True, f"Closed tab for {target_host}"
                    return False, f"No open tab matching {target_host}"
                return True, f"{prefix}Closed tab for {target_host}"
            if not run_dry and use_daemon and self.daemon is not None and is_quit_hotkey(keys) and platform.system() == "Darwin":
                return await self._quit_front_app()
            if not run_dry:
                if use_daemon and self.daemon is not None:
                    res = await self.daemon.hotkey(keys)
                    if res.get("ok"):
                        return True, f"Hotkey {'+'.join(keys)}"
                    if outcome_unknown(res):
                        return False, f"Hotkey {'+'.join(keys)} got no answer; not pressed again: {res.get('error')}"
                ok = await asyncio.to_thread(self._inject_key, keys[-1], keys[:-1])
                if not ok:
                    return False, f"Unsupported keycode in hotkey: {keys[-1]}"
            return True, f"{prefix}Hotkey {'+'.join(keys)}"

        if op == "key":
            k = step.name or "Return"
            self._show_cursor("key", None, [], 0, step.label or k, cur_snap)
            if not run_dry:
                if use_daemon and self.daemon is not None:
                    res = await self.daemon.hotkey([k])
                    if res.get("ok"):
                        return True, f"Key {k}"
                    if outcome_unknown(res):
                        return False, f"Key {k} got no answer; not pressed again: {res.get('error')}"
                ok = await asyncio.to_thread(self._inject_key, k, None)
                if not ok:
                    return False, f"Unsupported keycode: {k}"
            return True, f"{prefix}Key {k}"

        if op == "scroll":
            step_pt = self._map_xy(step.x, step.y, resolve_space(step), cur_snap) if step.x is not None and step.y is not None else None
            target = scroll_point(step_pt, cur_snap.canvas_bounds)
            scroll_pt = (float(target[0]), float(target[1])) if target is not None else None
            self._show_cursor("scroll", scroll_pt, [], 0, step.label or "", cur_snap)
            if not run_dry:
                saved = await self._pointer_position() if use_daemon and scroll_pt is not None else None
                await asyncio.to_thread(self._inject_scroll, step.dx, step.dy, target)
                if scroll_pt is not None:
                    await asyncio.sleep(HID_SETTLE_S)
                    await self._restore_pointer(saved, scroll_pt)
            return True, f"{prefix}Scrolled ({step.dx},{step.dy})"

        if op == "wait_ui":
            await self._interruptible_sleep(min(step.wait_ms, 3000) / 1000.0, abort_event)
            return True, f"{prefix}Waited {step.wait_ms}ms"

        if op == "shell":
            cmd = step.command or ""
            if run_dry:
                return True, f"{prefix}Would run shell: {cmd}"
            proc = await self._spawn_shell(cmd)
            self._active_proc = proc
            comm_task = asyncio.create_task(proc.communicate())
            abort_task = asyncio.create_task(abort_event.wait())
            try:
                done, _pending = await asyncio.wait(
                    {comm_task, abort_task},
                    timeout=15.0,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                abort_task.cancel()
                if abort_event.is_set() or comm_task not in done:
                    comm_task.cancel()
                    await self._kill_process_group(proc)
                    with contextlib.suppress(asyncio.CancelledError):
                        await comm_task
                    return False, "Shell command stopped or timed out"
                out, err = comm_task.result()
                combined = ((out or b"").decode("utf-8", errors="ignore") + "\n" + (err or b"").decode("utf-8", errors="ignore")).strip()
                snippet = combined[:1200]
                return True, f"Shell exit={proc.returncode}: {snippet or 'ok'}"
            except asyncio.CancelledError:
                comm_task.cancel()
                await self._kill_process_group(proc)
                with contextlib.suppress(asyncio.CancelledError):
                    await comm_task
                raise
            finally:
                if not abort_task.done():
                    abort_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await abort_task
                self._active_proc = None

        if op == "say":
            return True, step.text or ""

        return False, f"Unsupported op: {op}"

    async def _sketch_image(
        self,
        step: MacroStep,
        snap: DesktopSnapshot,
        abort_event: asyncio.Event,
        *,
        run_dry: bool,
        use_daemon: bool,
    ) -> tuple[bool, str]:
        """Get line art for ``step.prompt`` (an image model's picture traced, or the planner model's SVG), then
        re-draw it stroke by stroke."""
        subject = (step.prompt or step.text or step.label or "").strip()
        if not subject:
            return False, "sketch_image requires a 'prompt' describing what to draw"
        if run_dry:
            return True, f"[DRY-RUN] Would sketch '{subject[:60]}'"
        if self.image_client is None and self.line_art_writer is None:
            return False, "sketch_image needs GEMINI_API_KEY or a CLI planner (no line art source)"
        if not use_daemon or self.daemon is None:
            return False, "sketch_image needs the native airtap-mac daemon for mouse drawing"
        source = await self._line_art(subject, step.aspect)
        if isinstance(source, str):
            return False, source
        drawing, art_ms, reference = source
        if abort_event.is_set():
            return False, "Sketch stopped by user"
        # Generation takes seconds: re-read the screen so the box matches the window as it is
        # now, and refuse to draw if a different app came to the front meanwhile.
        fresh = await self.inspector.snapshot_async((snap.screen_w, snap.screen_h), daemon=self.daemon, allow_ocr=False)
        # App names differ between AX and NSWorkspace ("Google Chrome" vs "Chrome"): compare bundle ids.
        if snap.bundle_id and fresh.bundle_id and fresh.bundle_id != snap.bundle_id:
            return False, f"Front app changed from '{snap.front_app}' to '{fresh.front_app}' before drawing; not drawing"
        target_bundle = fresh.bundle_id
        strokes = fit_into_box(drawing, *sketch_target_box(fresh))
        saved = await self._pointer_position()
        try:
            return await self._draw_sketch_strokes(strokes, subject, art_ms, str(reference), target_bundle, fresh, abort_event)
        finally:
            last = next((st[-1] for st in reversed(strokes) if len(st) >= 2), None)
            if last is not None:
                await self._restore_pointer(saved, (last[0], last[1]))

    async def _line_art(self, subject: str, aspect: str | None) -> tuple[TracedDrawing, int, Path] | str:
        """The drawing, how long getting it took, and the saved reference; or why there is none."""
        await asyncio.to_thread(GENERATED_IMAGE_DIR.mkdir, parents=True, exist_ok=True)
        if self.image_client is not None:
            try:
                image = await self.image_client.generate(line_art_prompt(subject), normalize_aspect(aspect))
                drawing = await asyncio.to_thread(trace_line_art, image.data, _SKETCH_TRACE)
            except (ImageGenerationError, LineTraceError) as exc:
                return f"sketch_image failed: {exc}"
            reference = output_path(GENERATED_IMAGE_DIR, f"{subject}-lineart", image.mime)
            await asyncio.to_thread(reference.write_bytes, image.data)
            return drawing, image.latency_ms, reference
        assert self.line_art_writer is not None
        t0 = time.perf_counter()
        try:
            art = svg_line_art(await self.line_art_writer(SVG_LINE_ART_SYSTEM_PROMPT, line_art_request(subject)))
        except (LineArtError, PlannerError) as exc:
            return f"sketch_image failed: {exc}"
        reference = output_path(GENERATED_IMAGE_DIR, f"{subject}-lineart", "image/svg+xml").with_suffix(".svg")
        await asyncio.to_thread(reference.write_text, art.svg, encoding="utf-8")
        return art.drawing, int((time.perf_counter() - t0) * 1000), reference

    async def _draw_sketch_strokes(
        self,
        strokes: list[list[list[float]]],
        subject: str,
        image_latency_ms: int,
        reference: str,
        target_bundle: str,
        fresh: DesktopSnapshot,
        abort_event: asyncio.Event,
    ) -> tuple[bool, str]:
        """Draw traced strokes one by one, stopping on STOP or when another app takes the front."""
        assert self.daemon is not None
        drawn = 0
        t0 = time.perf_counter()
        for index, stroke in enumerate(strokes):
            if abort_event.is_set():
                return False, f"Sketch stopped by user after {drawn}/{len(strokes)} strokes"
            if len(stroke) < 2:
                continue
            if index % _SKETCH_FRONT_CHECK_EVERY == 0 and index > 0:
                front = await self.daemon.front_app()
                if front.get("ok") and target_bundle and front.get("bundle_id") != target_bundle:
                    return False, (
                        f"Stopped sketch after {drawn}/{len(strokes)} strokes: "
                        f"'{front.get('front_app')}' replaced '{fresh.front_app}' in front"
                    )
            stroke_ms = sketch_stroke_duration_ms(stroke)
            self._show_cursor("draw", (stroke[0][0], stroke[0][1]), stroke, stroke_ms, subject, fresh)
            res = await self.daemon.draw_path(stroke, duration_ms=stroke_ms, button="left")
            if not res.get("ok"):
                return False, f"sketch_image stroke {drawn + 1}/{len(strokes)} failed: {res.get('reason', 'error')}"
            drawn += 1
            await self._interruptible_sleep(_SKETCH_STROKE_GAP_S, abort_event)
        return True, (
            f"Sketched '{subject[:50]}' with {drawn} strokes "
            f"(line art {image_latency_ms}ms, drawing {int((time.perf_counter() - t0) * 1000)}ms, reference {reference})"
        )

    async def _generate_image(self, step: MacroStep, *, run_dry: bool) -> tuple[bool, str]:
        """Generate a finished realistic picture, save it under ~/Pictures/Airtap and open it."""
        subject = (step.prompt or step.text or step.label or "").strip()
        if not subject:
            return False, "generate_image requires a 'prompt'"
        if run_dry:
            return True, f"[DRY-RUN] Would generate image '{subject[:60]}'"
        if self.image_client is None:
            return False, "generate_image needs GEMINI_API_KEY (image model unavailable)"
        try:
            image = await self.image_client.generate(picture_prompt(subject), normalize_aspect(step.aspect))
        except ImageGenerationError as exc:
            return False, f"generate_image failed: {exc}"
        path = output_path(GENERATED_IMAGE_DIR, subject, image.mime)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, image.data)
        if platform.system() == "Darwin":
            proc = await asyncio.to_thread(subprocess.run, ["open", str(path)], check=False, timeout=5)
            if proc.returncode != 0:
                return False, f"Image saved to {path} but 'open' exited {proc.returncode}"
        return True, f"Generated image saved to {path} ({image.latency_ms}ms) and opened"

    async def _interruptible_sleep(self, seconds: float, abort_event: asyncio.Event) -> None:
        if seconds <= 0:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(abort_event.wait(), timeout=seconds)

    async def _settle_after_menu(self) -> None:
        """Let a menu opened by an AXPress appear before keys are posted to it."""
        wait = MENU_SETTLE_S - (time.perf_counter() - self._menu_opened_t)
        if wait > 0:
            await asyncio.sleep(wait)

    async def _open_from_page_url(self, template: str, bundle_id: str, run_dry: bool, prefix: str) -> tuple[bool, str]:
        """open_url "{page_url}…": fill in the front tab's address and navigate that same tab."""
        if not is_scriptable_browser(bundle_id):
            return False, f"{PAGE_URL_TOKEN} needs Safari or Google Chrome in front, not {bundle_id or 'unknown'}"
        if run_dry:
            return True, f"{prefix}Would open {template} in the current tab"
        try:
            target = fill_page_url(template, await front_url(bundle_id, 2.0))
            if not is_safe_url(target):
                return False, f"Blocked unsafe URL scheme: {target}"
            await set_front_url(bundle_id, target, 3.0)
        except BrowserUrlError as exc:
            return False, f"Cannot open {template} in the current tab: {exc}"
        return True, f"Opened {target} in the current tab"

    def _browser_search_order(self, front_bundle_id: str) -> list[str]:
        browsers = [SAFARI_BUNDLE_ID, CHROME_BUNDLE_ID]
        if front_bundle_id in browsers:
            browsers.remove(front_bundle_id)
            browsers.insert(0, front_bundle_id)
        return browsers

    async def _focus_open_tab_by_host(self, url: str, front_bundle_id: str) -> bool:
        for bundle_id in self._browser_search_order(front_bundle_id):
            try:
                if await focus_reusable_tab(bundle_id, url, 1.5):
                    return True
            except BrowserUrlError as exc:
                logger.debug("focus_reusable_tab skipped for %s: %s", bundle_id, exc)
        return False

    async def _quit_front_app(self) -> tuple[bool, str]:
        """⌘Q as the Quit menu item does it, for the app in front now; fails while that app is still running."""
        assert self.daemon is not None
        fa = await self.daemon.front_app()
        bundle_id = str(fa.get("bundle_id") or "")
        name = str(fa.get("front_app") or bundle_id)
        if not fa.get("ok") or not bundle_id:
            return False, f"Quit: no front app ({fa.get('reason') or fa.get('error') or fa})"
        try:
            ended = await asyncio.to_thread(quit_app, bundle_id, 3.0)
        except AppQuitError as exc:
            return False, f"Quit {name}: {exc}"
        if not ended:
            return False, f"{name} is still running 3 s after Quit (a dialog or an unsaved document may be asking)"
        return True, f"Quit {name}"

    async def _screen_shows_effect(self, before: DesktopSnapshot, abort_event: asyncio.Event) -> bool:
        """Whether the screen moved from ``before`` within EFFECT_WAIT_S (fresh AX snapshots, ~0.15 s apart)."""
        deadline = time.perf_counter() + EFFECT_WAIT_S
        while True:
            now = await self.inspector.snapshot_async((before.screen_w, before.screen_h), daemon=self.daemon, allow_ocr=False)
            if screen_moved(before, now):
                return True
            if abort_event.is_set() or time.perf_counter() >= deadline:
                return False
            await asyncio.sleep(0.15)

    async def _close_open_tab_by_host(self, target_host: str, front_bundle_id: str) -> bool:
        for bundle_id in self._browser_search_order(front_bundle_id):
            try:
                if await close_tab_by_host(bundle_id, target_host, 1.5):
                    return True
            except BrowserUrlError as exc:
                logger.debug("close_tab_by_host skipped for %s: %s", bundle_id, exc)
        return False

    async def _settle_after_hid(self) -> None:
        """Let the front app drain HID events posted just before, so a direct AXPress can't overtake them."""
        wait = HID_SETTLE_S - (time.perf_counter() - self._last_hid_input_t)
        if wait > 0:
            await asyncio.sleep(wait)

    async def _verify_expect(
        self,
        step: MacroStep,
        before: DesktopSnapshot,
        abort_event: asyncio.Event,
        *,
        run_dry: bool,
    ) -> tuple[bool, str, DesktopSnapshot]:
        exp = step.expect
        if exp is None or run_dry:
            return True, "", before

        has_condition = any([exp.front_app, exp.ax_changed, exp.contains_text, exp.url_contains])
        if not has_condition and exp.wait_ms:
            await self._interruptible_sleep(min(exp.wait_ms, 5000) / 1000.0, abort_event)
            latest = await self.inspector.snapshot_async((before.screen_w, before.screen_h), daemon=self.daemon, allow_ocr=False)
            return True, "", latest

        wait_ms = max(exp.wait_ms or 250, 120)
        if time.perf_counter() - self._menu_opened_t < MENU_VERIFY_WINDOW_S:
            wait_ms = max(wait_ms, MENU_VERIFY_MS)
        deadline = time.perf_counter() + (wait_ms / 1000.0)
        latest = before
        next_url_check = 0.0
        url_failure = "Active browser URL not verified"

        while not abort_event.is_set():
            latest = await self.inspector.snapshot_async((before.screen_w, before.screen_h), daemon=self.daemon, allow_ocr=False)
            reason = _expectation_mismatch(exp, before, latest)
            if not reason and exp.url_contains:
                # The first CDP page can be a background tab. Only Safari already uses
                # a foreground-tab reader here; do not broaden Apple Events permissions.
                if latest.bundle_id != SAFARI_BUNDLE_ID:
                    reason = "Active browser URL not verified: no foreground address reader for this browser"
                else:
                    reason = url_failure
                    now = time.perf_counter()
                    if next_url_check == 0.0 or next_url_check <= now < deadline:
                        next_url_check = now + min(0.25, wait_ms / 2000)
                        try:
                            url = await front_url(SAFARI_BUNDLE_ID, 1.0)
                        except BrowserUrlError:
                            if abort_event.is_set():
                                break
                            return False, "Active browser URL not verified: Safari's address could not be read", latest
                        if url and url_text_contains(url, exp.url_contains):
                            # The URL and AX observations are not atomic. A changed app or
                            # visible title invalidates this address; sample again within the wait.
                            observed_title = latest.window_title
                            latest = await self.inspector.snapshot_async(
                                (before.screen_w, before.screen_h), daemon=self.daemon, allow_ocr=False
                            )
                            if latest.bundle_id != SAFARI_BUNDLE_ID or latest.window_title != observed_title:
                                url_failure = reason = "Active browser URL not verified: Safari's foreground view changed during the read"
                            else:
                                reason = _expectation_mismatch(exp, before, latest)
                        else:
                            url_failure = reason = "Expected active browser URL did not match"

            if abort_event.is_set():
                break
            if not reason:
                return True, "", latest
            if time.perf_counter() >= deadline:
                return False, reason, latest
            await self._interruptible_sleep(0.06, abort_event)

        return False, "Aborted during expect wait", latest

    async def _approval_screenshot(self, snap: DesktopSnapshot) -> tuple[str | None, str]:
        """The screen as it is at the approval, for the phone; none while a secure text field is on screen.

        The step's ``snap`` can be several steps old (it is refreshed only before a click) and its
        planner frame shows the screen before the plan ran, so neither decides: fresh AX snapshots taken
        just before and just after the capture do, and a secure field in either drops the picture. The
        approval itself never waits on the picture: a failed capture is logged and the request goes out
        without one. An empty AX snapshot proves nothing (the walk failed or the app exposes nothing), so it
        drops the picture too.
        """
        if self.daemon is None:
            return None, _JPEG
        size = (snap.screen_w, snap.screen_h)
        before = await self.inspector.snapshot_async(size, daemon=self.daemon, allow_ocr=False)
        if not before.elements or _has_secure_text_field(before):
            return None, _JPEG
        try:
            shot = await self.daemon.screenshot(max_width=640, quality=55)
        except (TimeoutError, RuntimeError, EOFError, OSError) as exc:
            logger.warning("Approval screenshot capture failed", extra={"error": repr(exc)})
            return None, _JPEG
        raw_b64 = shot.get("b64") or shot.get("jpeg_b64")
        if not shot.get("ok") or not isinstance(raw_b64, str) or not raw_b64:
            logger.warning("Approval screenshot capture failed", extra={"error": str(shot.get("error"))})
            return None, _JPEG
        after = await self.inspector.snapshot_async(size, daemon=self.daemon, allow_ocr=False)
        if not after.elements or _has_secure_text_field(after):
            return None, _JPEG
        raw_mime = shot.get("mime")
        return raw_b64, raw_mime if isinstance(raw_mime, str) and raw_mime else _JPEG

    async def execute_plan(
        self,
        plan: MacroPlan,
        initial_snapshot: DesktopSnapshot,
        *,
        reflex_risk: RiskLevel = 0,
        abort_event: asyncio.Event,
        on_step: StepCallback | None = None,
        on_approval: ApprovalCallback | None = None,
    ) -> ExecutionResult:
        t0 = time.perf_counter()
        run_dry = self.dry_run or self.inspector.demo_mode  # Freeze mode per run!
        snap = initial_snapshot
        completed = 0
        step_logs: list[str] = []
        # Whether a step since `snap` was taken may have changed the screen: a click then resolves its target
        # on a fresh snapshot, or the safety gate would read the old screen's control at that point.
        screen_changed = False
        # The last step that did something (passive steps skipped): what a select-all + Delete check looks back at.
        last_active: MacroStep | None = None
        # A plan of clicks and keys ending in done must change the screen first (see needs_effect_check). Its results
        # ("Chrome kapatıldı") are said only once the change shows.
        check_effect = not run_dry and needs_effect_check(plan)
        last_action_idx = max((i for i, s in enumerate(plan.steps) if s.op not in PASSIVE_OPS), default=-1)
        effect_baseline: DesktopSnapshot | None = None
        held_says: list[MacroStep] = []

        for idx, step in enumerate(plan.steps):
            if check_effect and step.op == "say" and idx > last_action_idx:
                held_says.append(step)
                continue
            if check_effect and effect_baseline is None and step.op in _EFFECT_OPS:
                effect_baseline = await self.inspector.snapshot_async((snap.screen_w, snap.screen_h), daemon=self.daemon, allow_ocr=False)
            if abort_event.is_set():
                if on_step:
                    await on_step(step, "aborted", "Stopped by user", 0)
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    aborted=True,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    step_logs=step_logs,
                )

            if not run_dry and screen_changed and step.op in _CLICK_OPS:
                snap = await self.inspector.snapshot_async((snap.screen_w, snap.screen_h), daemon=self.daemon, allow_ocr=False)
                screen_changed = False

            live_front_app = snap.front_app
            live_bundle_id = snap.bundle_id
            if not run_dry and self.daemon is not None and not self.inspector.demo_mode and step.op in ("type", "key", "hotkey", "shell"):
                fa = await self.daemon.front_app()
                if fa.get("ok"):
                    live_front_app = str(fa.get("front_app") or live_front_app)
                    live_bundle_id = str(fa.get("bundle_id") or live_bundle_id)

            resolved_node = self._resolve_target_node(step, snap)
            in_canvas = False
            if step.op in ("drag", "draw_path", "sketch_image"):
                in_canvas = True
            elif step.op in ("click_xy", "double_click", "right_click") and step.x is not None and step.y is not None:
                mx, my = self._map_xy(step.x, step.y, resolve_space(step), snap)
                in_canvas = self._is_point_in_canvas(mx, my, snap)
            unresolved_click = (not run_dry) and step.op in _CLICK_OPS and (resolved_node is None)

            eff_risk, risk_reason = evaluate_step_risk(
                step,
                reflex_risk=reflex_risk,
                resolved_node=resolved_node,
                front_app=live_front_app,
                bundle_id=live_bundle_id,
                unresolved_click=unresolved_click,
                in_canvas=in_canvas,
            )
            guard_reason = stops_host(step, live_front_app, self.host) or yolo_guard(step, last_active, live_bundle_id)
            if guard_reason is not None:
                eff_risk, risk_reason = 2, guard_reason
            yolo_skips = self.yolo_mode and not run_dry and not self.inspector.demo_mode
            if eff_risk >= 2 and (guard_reason is not None or not yolo_skips):
                real_title = (
                    resolved_node.title
                    if resolved_node
                    else (f"UNRESOLVED @({step.x},{step.y})" if unresolved_click else (step.label or f"{step.op} action"))
                )
                safe_text = _redact_value(resolved_node.role if resolved_node else "", step.text)
                snippet = step.command or safe_text or real_title
                if on_step:
                    await on_step(step, "paused", f"Approval required: {risk_reason}", 0)
                shot_b64, shot_mime = (None, _JPEG) if run_dry else await self._approval_screenshot(snap)
                req = ApprovalRequest(
                    plan_id=plan.plan_id,
                    step_id=step.id,
                    title=real_title,
                    detail=f"{risk_reason} ({str(snippet)[:80]})",
                    risk=2,
                    op=step.op,
                    screenshot_b64=shot_b64,
                    screenshot_mime=shot_mime,
                )
                approved = False
                if on_approval is not None:
                    approved = await on_approval(req)
                if abort_event.is_set():
                    return ExecutionResult(
                        completed_steps=completed,
                        total_steps=len(plan.steps),
                        aborted=True,
                        total_ms=int((time.perf_counter() - t0) * 1000),
                        step_logs=step_logs,
                    )
                if not approved:
                    if on_step:
                        await on_step(step, "aborted", "Denied at safety gate", 0)
                    return ExecutionResult(
                        completed_steps=completed,
                        total_steps=len(plan.steps),
                        denied_by_user=True,
                        total_ms=int((time.perf_counter() - t0) * 1000),
                        step_logs=step_logs,
                    )

                # TOCTOU re-verification after approval in live mode
                if not run_dry and resolved_node is not None and step.op in _CLICK_OPS:
                    post_snap = await self.inspector.snapshot_async((snap.screen_w, snap.screen_h), daemon=self.daemon, allow_ocr=False)
                    rechecked = self._resolve_target_node(step, post_snap)
                    # The approved control is the same only in the same app, with the same title and role: an
                    # "OK" of another window passed when only one of fingerprint and title had to match.
                    if (
                        rechecked is None
                        or post_snap.bundle_id != snap.bundle_id
                        or rechecked.title != resolved_node.title
                        or rechecked.role != resolved_node.role
                    ):
                        if on_step:
                            await on_step(step, "failed", "Target changed during approval", 0)
                        return ExecutionResult(
                            completed_steps=completed,
                            total_steps=len(plan.steps),
                            drifted=True,
                            drift_reason="Target changed during approval",
                            total_ms=int((time.perf_counter() - t0) * 1000),
                            step_logs=step_logs,
                        )
                    snap = post_snap
                    resolved_node = rechecked

            step_t0 = time.perf_counter()
            verify_without_replay = eff_risk >= 2 and not run_dry and bool(step.expect and step.expect.url_contains)
            if on_step:
                await on_step(step, "running", (resolved_node.title if resolved_node else step.label) or step.op, 0)

            try:
                step_ok, detail = await self._run_single_step(step, resolved_node, abort_event, run_dry=run_dry, snap=snap)
            except AppActivationUnverified as exc:
                if not abort_event.is_set():
                    if on_step:
                        await on_step(step, "failed", str(exc), int((time.perf_counter() - step_t0) * 1000))
                    raise
                step_ok, detail = False, str(exc)
            if step.op not in PASSIVE_OPS:
                screen_changed = True
                last_active = step
            if step_ok and not run_dry and posted_hid_input(step.op, detail):
                self._last_hid_input_t = time.perf_counter()
            step_logs.append(f"{step.op}: {'OK' if step_ok else 'FAIL'} -> {detail}")
            if abort_event.is_set():
                if on_step:
                    await on_step(step, "aborted", "Stopped by user", int((time.perf_counter() - step_t0) * 1000))
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    aborted=True,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    step_logs=step_logs,
                )

            if not step_ok:
                dur = int((time.perf_counter() - step_t0) * 1000)
                if on_step:
                    await on_step(step, "failed", detail, dur)
                if verify_without_replay and not abort_event.is_set():
                    raise ActionOutcomeUnverified(NAVIGATION_UNVERIFIED)
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    drifted=True,
                    drift_reason=detail,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    step_logs=step_logs,
                )

            if step.op == "done":
                if effect_baseline is not None and not await self._screen_shows_effect(effect_baseline, abort_event):
                    if on_step:
                        for said in held_says:
                            await on_step(said, "skipped", "Not said: the screen did not change", 0)
                        await on_step(step, "failed", f"UI drift: {NO_EFFECT}", int((time.perf_counter() - step_t0) * 1000))
                    return ExecutionResult(
                        completed_steps=completed,
                        total_steps=len(plan.steps),
                        drifted=True,
                        drift_reason=NO_EFFECT,
                        total_ms=int((time.perf_counter() - t0) * 1000),
                        step_logs=[*step_logs, "done refused: nothing changed on screen"],
                    )
                completed += 1 + len(held_says)
                if on_step:
                    for said in held_says:
                        await on_step(said, "done", said.text or "", 0)
                    await on_step(step, "done", detail, int((time.perf_counter() - step_t0) * 1000))
                    for trailing in plan.steps[idx + 1 :]:
                        if trailing.op == "say" and trailing.text:
                            await on_step(trailing, "done", trailing.text, 0)
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    done_requested=True,
                    done_reason=detail,
                    step_logs=step_logs,
                )

            verify_expect = with_confirmed_front_app(expectation_to_verify(step, resolved_node), detail)
            verify_step = step.model_copy(update={"expect": verify_expect})
            ok, drift_reason, snap = await self._verify_expect(verify_step, snap, abort_event, run_dry=run_dry)
            dur = int((time.perf_counter() - step_t0) * 1000)

            if not ok and not verify_without_replay and keep_committed_step(eff_risk, drift_reason):
                ok, detail = True, f"{detail} (no visible change to confirm)"

            if (
                not ok
                and not run_dry
                and not abort_event.is_set()
                and should_retry_axpress_as_click(step, eff_risk, detail, drift_reason, resolved_node)
                and resolved_node is not None
            ):
                node_pt = (float(resolved_node.cx), float(resolved_node.cy))
                saved = await self._pointer_position() if self.daemon is not None else None
                await asyncio.to_thread(self._inject_click, resolved_node.cx, resolved_node.cy)
                await self._restore_pointer(saved, node_pt)
                detail = f'Click fallback @({resolved_node.cx},{resolved_node.cy}) {resolved_node.id} "{resolved_node.title}"'
                ok, drift_reason, snap = await self._verify_expect(verify_step, snap, abort_event, run_dry=run_dry)
                dur = int((time.perf_counter() - step_t0) * 1000)

            if not ok and verify_without_replay and not abort_event.is_set():
                if on_step:
                    await on_step(step, "failed", NAVIGATION_UNVERIFIED, dur)
                if not abort_event.is_set():
                    raise ActionOutcomeUnverified(NAVIGATION_UNVERIFIED)

            if abort_event.is_set():
                if on_step:
                    await on_step(step, "aborted", "Stopped by user", dur)
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    aborted=True,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    step_logs=step_logs,
                )

            if not ok:
                if on_step:
                    await on_step(step, "failed", f"UI drift: {drift_reason}", dur)
                return ExecutionResult(
                    completed_steps=completed,
                    total_steps=len(plan.steps),
                    drifted=True,
                    drift_reason=drift_reason,
                    total_ms=int((time.perf_counter() - t0) * 1000),
                    step_logs=step_logs,
                )

            completed += 1
            if on_step:
                await on_step(step, "done", detail, dur)

            if idx < len(plan.steps) - 1:
                await self._interruptible_sleep(self.step_pacing_ms / 1000.0, abort_event)

        return ExecutionResult(
            completed_steps=completed,
            total_steps=len(plan.steps),
            total_ms=int((time.perf_counter() - t0) * 1000),
            step_logs=step_logs,
        )
