"""Make every way of stopping the server run its cleanup.

uvicorn shuts down gracefully on SIGINT and SIGTERM, then raises the signal again under the
handler that was installed before it started. Under the default SIGTERM handler that kills the
process before `finally` blocks run, and SIGHUP (closing the Terminal) kills it with no graceful
shutdown at all. Both left the `tailscale serve` entry behind (2026-12-17).
"""

from __future__ import annotations

import signal
from types import FrameType


def exit_on_sigterm(signum: int, frame: FrameType | None) -> None:
    """Turn SIGTERM into SystemExit, so the caller's `finally` cleanup runs."""
    raise SystemExit(128 + signum)


def sighup_as_sigterm(signum: int, frame: FrameType | None) -> None:
    """Shut down on SIGHUP the way uvicorn does on SIGTERM."""
    signal.raise_signal(signal.SIGTERM)


def install_exit_signals() -> None:
    """Install both handlers; call from the main thread before `uvicorn.run`."""
    signal.signal(signal.SIGTERM, exit_on_sigterm)
    signal.signal(signal.SIGHUP, sighup_as_sigterm)
