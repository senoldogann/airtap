"""Direct control: a finger on the phone's live view drives the Mac's own mouse, with no model in between.

The phone sends a press, drag moves and a release as separate events, so a tap clicks, a long press
really holds, press-move-release drags, and a second quick tap carries click state 2 (a double click).
Events reach the daemon in the order they were sent; a backlog of drag moves or scrolls is merged so
a slow link never replays a finger's path late.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel, Field

from airtap.os.native_bridge import NativeDaemonClient

logger = logging.getLogger("airtap.server")


class DirectPointer(BaseModel):
    """One finger edge on the live view, in the shared screen's normalized space.

    "move" moves the pointer with no button held (trackpad mode hovering, e.g. to reveal the Dock).
    """

    phase: Literal["press", "drag", "release", "move"]
    x_norm: float = Field(ge=0.0, le=1.0)
    y_norm: float = Field(ge=0.0, le=1.0)
    button: Literal["left", "right"]
    click_state: int = Field(ge=1, le=3)


class DirectScroll(BaseModel):
    """A finger swipe on the live view: where it is, and how far it moved as a share of the view.

    The content follows the finger, as on a touch screen: a finger moving down (dy_norm > 0) shows
    what is above.
    """

    x_norm: float = Field(ge=0.0, le=1.0)
    y_norm: float = Field(ge=0.0, le=1.0)
    dx_norm: float = Field(ge=-1.0, le=1.0)
    dy_norm: float = Field(ge=-1.0, le=1.0)


class DirectText(BaseModel):
    """Characters typed on the phone's live keyboard, sent as they are typed."""

    text: str = Field(min_length=1, max_length=2000)


class DirectKeys(BaseModel):
    """One key or one combination, in the daemon's key names (e.g. ["delete"], ["cmd", "c"]).

    Up to all four modifiers and a key: the phone's sticky ⌃⌥⇧⌘ can all be armed at once.
    """

    keys: list[str] = Field(min_length=1, max_length=5)


DirectEvent = DirectPointer | DirectScroll | DirectText | DirectKeys


def to_screen_point(x_norm: float, y_norm: float, screen_size: tuple[int, int]) -> tuple[float, float]:
    """Normalized live-view point to global screen points (the stream shows the whole main display)."""
    return (x_norm * screen_size[0], y_norm * screen_size[1])


def to_norm_point(x: float, y: float, screen_size: tuple[int, int]) -> tuple[float, float]:
    """Global screen points to the live view's normalized space, clamped to the view."""
    return (min(1.0, max(0.0, x / screen_size[0])), min(1.0, max(0.0, y / screen_size[1])))


def scroll_pixels(ev: DirectScroll, screen_size: tuple[int, int]) -> tuple[int, int]:
    """A swipe's share of the view in Mac screen points, so the content moves as far as the finger did."""
    return (round(ev.dx_norm * screen_size[0]), round(ev.dy_norm * screen_size[1]))


def merge_backlog(events: list[DirectEvent]) -> list[DirectEvent]:
    """Drop drag or hover moves that a later move replaces, sum back-to-back scrolls and join
    back-to-back typed text into one typing call.

    Presses, releases and keys are never dropped or reordered.
    """
    merged: list[DirectEvent] = []
    for ev in events:
        last = merged[-1] if merged else None
        if isinstance(ev, DirectPointer) and ev.phase in ("drag", "move") and isinstance(last, DirectPointer) and last.phase == ev.phase:
            merged[-1] = ev
        elif isinstance(ev, DirectScroll) and isinstance(last, DirectScroll):
            merged[-1] = DirectScroll(
                x_norm=ev.x_norm,
                y_norm=ev.y_norm,
                dx_norm=max(-1.0, min(1.0, last.dx_norm + ev.dx_norm)),
                dy_norm=max(-1.0, min(1.0, last.dy_norm + ev.dy_norm)),
            )
        elif isinstance(ev, DirectText) and isinstance(last, DirectText) and len(last.text) + len(ev.text) <= 2000:
            merged[-1] = DirectText(text=last.text + ev.text)
        else:
            merged.append(ev)
    return merged


class DirectInputError(RuntimeError):
    """The daemon refused or failed one direct input event."""


class DirectInput:
    """Adapter: an ordered queue from the control socket to the native daemon."""

    def __init__(
        self,
        daemon: NativeDaemonClient,
        screen_size: Callable[[], tuple[int, int]],
        on_error: Callable[[DirectInputError], Awaitable[None]],
    ) -> None:
        self._daemon = daemon
        self._screen_size = screen_size
        self._on_error = on_error
        self._pending: deque[DirectEvent] = deque()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        # A press submitted with no release after it yet: what `release_open_press` lets go of.
        self._open_press: DirectPointer | None = None
        # A press the daemon performed with no release after it: the button the Mac holds down now.
        self._held: DirectPointer | None = None

    def submit(self, event: DirectEvent) -> None:
        if isinstance(event, DirectPointer) and event.phase == "press":
            self._open_press = event
        elif isinstance(event, DirectPointer) and event.phase == "release":
            self._open_press = None
        self._pending.append(event)
        self._wake.set()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    def release_open_press(self) -> bool:
        """Queue the release of a press the phone never released; whether there was one.

        The phone's release can be lost (the socket dropped, the run was stopped, the mode switched to
        dry run, which refuses direct input): the Mac then keeps the button down and every later
        pointer move drags."""
        press = self._open_press
        if press is None:
            return False
        self.submit(press.model_copy(update={"phase": "release"}))
        return True

    def drop_queued_typing(self) -> int:
        """Forget typed text and keys not sent yet (STOP); pointer events stay, so a queued release still lets go.

        Returns how many were dropped."""
        kept: deque[DirectEvent] = deque(ev for ev in self._pending if not isinstance(ev, DirectText | DirectKeys))
        dropped = len(self._pending) - len(kept)
        self._pending = kept
        return dropped

    async def close(self) -> None:
        """Stop sending; a button the Mac still holds is released first-hand."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        held = self._held
        if held is not None:
            try:
                await self._send(held.model_copy(update={"phase": "release"}))
            except DirectInputError as exc:
                logger.warning("held button not released at shutdown", extra={"reason": str(exc)})

    async def pointer_norm(self) -> tuple[float, float]:
        """Where the Mac's pointer is now, in the live view's normalized space (trackpad mode starts here)."""
        res = await self._daemon.pointer_get()
        x, y = res.get("x"), res.get("y")
        if not res.get("ok") or not isinstance(x, int | float) or not isinstance(y, int | float):
            raise DirectInputError(f"pointer position: {res.get('reason') or res.get('error') or res}")
        return to_norm_point(float(x), float(y), self._screen_size())

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            batch = merge_backlog(list(self._pending))
            self._pending.clear()
            for ev in batch:
                try:
                    await self._send(ev)
                except DirectInputError as exc:
                    logger.warning("direct input failed", extra={"event": ev.model_dump(), "reason": str(exc)})
                    await self._on_error(exc)

    async def _send(self, ev: DirectEvent) -> None:
        if isinstance(ev, DirectText):
            res = await self._daemon.type_fast(ev.text, False)
            if not res.get("ok"):
                raise DirectInputError(f"typing {len(ev.text)} chars: {res.get('reason') or res.get('error') or res}")
            return
        if isinstance(ev, DirectKeys):
            res = await self._daemon.hotkey(ev.keys)
            if not res.get("ok"):
                raise DirectInputError(f"keys {'+'.join(ev.keys)}: {res.get('reason') or res.get('error') or res}")
            return
        size = self._screen_size()
        x, y = to_screen_point(ev.x_norm, ev.y_norm, size)
        if isinstance(ev, DirectScroll):
            dx, dy = scroll_pixels(ev, size)
            if dx == 0 and dy == 0:
                return
            res = await self._daemon.scroll_px(x, y, dx, dy)
        elif ev.phase == "press":
            t0 = time.perf_counter()
            res = await self._daemon.mouse_press(x, y, ev.button, ev.click_state)
            log_button_edge(ev, x, y, bool(res.get("ok")), t0)
            if res.get("ok"):
                self._held = ev
        elif ev.phase == "release":
            t0 = time.perf_counter()
            res = await self._daemon.mouse_release(x, y, ev.button, ev.click_state)
            log_button_edge(ev, x, y, bool(res.get("ok")), t0)
            if res.get("ok"):
                self._held = None
            elif self._open_press is None:
                # The Mac may still hold the button: STOP, a dropped socket or shutdown releases it again.
                self._open_press = self._held
        elif ev.phase == "move":
            res = await self._daemon.pointer_move(x, y)
        else:
            res = await self._daemon.mouse_drag_to(x, y, ev.button)
        if not res.get("ok"):
            kind = "scroll" if isinstance(ev, DirectScroll) else ev.phase
            raise DirectInputError(f"{kind} at ({int(x)},{int(y)}): {res.get('reason') or res.get('error') or res}")


def log_button_edge(ev: DirectPointer, x: float, y: float, ok: bool, started: float) -> None:
    """One press or release in the server log, in screen points: what a click that "did nothing" really sent.

    Moves and drag steps are not logged (dozens a second)."""
    logger.info(
        "direct button",
        extra={
            "phase": ev.phase,
            "button": ev.button,
            "click_state": ev.click_state,
            "x": round(x),
            "y": round(y),
            "ok": ok,
            "daemon_ms": round((time.perf_counter() - started) * 1000, 1),
        },
    )
