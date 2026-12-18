# pyobjc has no type stubs: AppKit attribute access is unchecked in this file only.
# pyright: reportAttributeAccessIssue=false, reportMissingImports=false, reportUnknownMemberType=false, reportUnknownVariableType=false
"""Quit a running app the way its Quit menu item does.

A tapped ⌘Q does not quit Chrome: its default "Warn before quitting" shows "Hold ⌘Q to quit" and waits. On
2026-12-18 the agent pressed ⌘Q, said "Chrome kapatıldı", and Chrome kept running. NSRunningApplication's
terminate asks the app to quit as its menu item does, with no hold, and the process ending proves it.
"""

from __future__ import annotations

import os
import platform
import time


class AppQuitError(RuntimeError):
    """The app could not be asked to quit."""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def quit_app(bundle_id: str, timeout_s: float) -> bool:
    """Ask every process of ``bundle_id`` to quit; True once all have ended within ``timeout_s``.

    False means it is still running: an unsaved document or a dialog may be asking the owner something."""
    if platform.system() != "Darwin":
        raise AppQuitError("quitting an app needs macOS")
    from AppKit import NSRunningApplication

    apps = list(NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id))
    pids = [int(a.processIdentifier()) for a in apps]
    for app in apps:
        app.terminate()
    deadline = time.monotonic() + timeout_s
    while any(_alive(pid) for pid in pids):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True
