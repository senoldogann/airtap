"""Direct control never leaves the Mac's mouse button held: a press whose release is lost (socket dropped,
STOP, a switch to dry run, shutdown) is released by the server. Audit finding, 2026-12-17."""

from __future__ import annotations

import asyncio
from typing import cast

from airtap.os.native_bridge import _IDEMPOTENT_OPS, NativeDaemonClient
from airtap.server.direct_input import DirectInput, DirectInputError, DirectKeys, DirectPointer, DirectText


class _RecordingDaemon:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def mouse_press(self, x: float, y: float, button: str, click_state: int) -> dict[str, bool]:
        self.calls.append("press")
        return {"ok": True}

    async def mouse_release(self, x: float, y: float, button: str, click_state: int) -> dict[str, bool]:
        self.calls.append("release")
        return {"ok": True}

    async def mouse_drag_to(self, x: float, y: float, button: str) -> dict[str, bool]:
        self.calls.append("drag")
        return {"ok": True}


def _direct(daemon: _RecordingDaemon) -> DirectInput:
    async def on_error(exc: DirectInputError) -> None:
        raise exc

    return DirectInput(cast(NativeDaemonClient, daemon), lambda: (1710, 1112), on_error)


def _press() -> DirectPointer:
    return DirectPointer(phase="press", x_norm=0.4, y_norm=0.5, button="left", click_state=1)


async def test_a_press_without_release_is_released_when_the_phone_is_gone() -> None:
    daemon = _RecordingDaemon()
    direct = _direct(daemon)
    direct.submit(_press())
    direct.submit(DirectPointer(phase="drag", x_norm=0.5, y_norm=0.5, button="left", click_state=1))
    assert direct.release_open_press() is True
    await asyncio.sleep(0.01)
    assert daemon.calls == ["press", "drag", "release"]
    assert direct.release_open_press() is False  # nothing left to let go of
    await direct.close()
    assert daemon.calls == ["press", "drag", "release"]


async def test_shutdown_releases_a_button_the_mac_still_holds() -> None:
    daemon = _RecordingDaemon()
    direct = _direct(daemon)
    direct.submit(_press())
    await asyncio.sleep(0.01)
    await direct.close()
    assert daemon.calls == ["press", "release"]


def test_a_lost_release_is_retried_by_the_daemon_client() -> None:
    assert "mouse_release" in _IDEMPOTENT_OPS


class _FailingReleaseDaemon(_RecordingDaemon):
    """The first button-up does not get through (the daemon was restarting)."""

    async def mouse_release(self, x: float, y: float, button: str, click_state: int) -> dict[str, bool]:
        self.calls.append("release")
        return {"ok": self.calls.count("release") > 1}


async def test_a_release_that_failed_is_sent_again_by_stop() -> None:
    daemon = _FailingReleaseDaemon()
    errors: list[DirectInputError] = []

    async def on_error(exc: DirectInputError) -> None:
        errors.append(exc)

    direct = DirectInput(cast(NativeDaemonClient, daemon), lambda: (1710, 1112), on_error)
    direct.submit(_press())
    direct.submit(DirectPointer(phase="release", x_norm=0.4, y_norm=0.5, button="left", click_state=1))
    await asyncio.sleep(0.01)
    assert daemon.calls == ["press", "release"] and len(errors) == 1  # the Mac still holds the button
    assert direct.release_open_press() is True  # what STOP or a dropped socket does
    await asyncio.sleep(0.01)
    assert daemon.calls == ["press", "release", "release"]
    assert direct.release_open_press() is False


async def test_stop_drops_queued_typing_but_keeps_the_release() -> None:
    """STOP must not let text or keys queued behind a slow daemon still reach the Mac; a release still goes."""
    daemon = _RecordingDaemon()
    direct = _direct(daemon)
    direct._pending.extend(  # queued behind a busy daemon, not sent yet
        [
            DirectText(text="rm -rf ~"),
            DirectKeys(keys=["return"]),
            DirectPointer(phase="release", x_norm=0.4, y_norm=0.5, button="left", click_state=1),
        ]
    )
    assert direct.drop_queued_typing() == 2
    assert [type(ev).__name__ for ev in direct._pending] == ["DirectPointer"]
