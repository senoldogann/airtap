"""Whether macOS secure keyboard entry is on: a password field has focus somewhere.

It also catches fields the AX tree does not show (the system's password dialog, an app with no AX
tree), so no planner frame leaves the Mac while one is focused."""

from __future__ import annotations

import ctypes
import functools
import platform
from collections.abc import Callable

_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"


@functools.cache
def _is_secure_event_input_enabled() -> Callable[[], bool]:
    fn = ctypes.CDLL(_CARBON).IsSecureEventInputEnabled
    fn.restype = ctypes.c_bool
    fn.argtypes = []
    return fn


def secure_input_enabled() -> bool:
    """True while any app has secure keyboard entry on (about 0.07 µs a call). Off a Mac there is no screen to guard."""
    if platform.system() != "Darwin":
        return False
    return _is_secure_event_input_enabled()()
