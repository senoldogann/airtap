"""Restart macOS's screen-capture service (`replayd`) when it stops serving new captures.

After a capture process stops while a new one starts, ScreenCaptureKit can fail every new capture with
"application connection interrupted" and then deliver no frame at all, although the Screen Recording grant is
intact. On 2026-12-18 that left the phone's live view black twice, each time right after a reconnect
(06:53 and 07:58, server.log). Killing `replayd` cures it: launchd starts a fresh one at once. The owner is
often away from the Mac, so the server does it itself rather than wait for someone at the keyboard.
"""

from __future__ import annotations

import platform
import subprocess

MIN_HEAL_INTERVAL_S = 60.0
SILENT_RUNS_BEFORE_HEAL = 2


class CaptureServiceError(RuntimeError):
    """`replayd` could not be restarted."""


def should_restart_capture_service(silent_runs: int, since_last_restart_s: float) -> bool:
    """Whether to restart `replayd`: captures ended twice without a frame, and not within a minute of the last time; pure."""
    return silent_runs >= SILENT_RUNS_BEFORE_HEAL and since_last_restart_s >= MIN_HEAL_INTERVAL_S


def restart_capture_service() -> None:
    """Kill `replayd` so launchd starts a fresh one; raises CaptureServiceError with pkill's output on failure."""
    if platform.system() != "Darwin":
        raise CaptureServiceError("replayd exists only on macOS")
    res = subprocess.run(["pkill", "-9", "-x", "replayd"], capture_output=True, text=True, timeout=5, check=False)
    if res.returncode != 0:
        raise CaptureServiceError(f"pkill -9 -x replayd exited {res.returncode}: {res.stderr.strip() or res.stdout.strip()}")
