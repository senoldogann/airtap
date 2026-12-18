"""The server keeps the Mac from idle-sleeping while it runs: a sleeping Mac drops the phone. Audit finding, 2026-12-18."""

from __future__ import annotations

import platform

from airtap.cli import keep_awake_argv, keep_mac_awake


def test_caffeinate_holds_idle_sleep_only_while_the_server_lives() -> None:
    assert keep_awake_argv(4242) == ("caffeinate", "-i", "-w", "4242")


def test_keep_awake_runs_on_a_mac_and_does_nothing_elsewhere() -> None:
    proc = keep_mac_awake()
    if platform.system() != "Darwin":
        assert proc is None
        return
    assert proc is not None
    try:
        assert proc.poll() is None  # caffeinate is running and holds the assertion
    finally:
        proc.terminate()
        proc.wait(timeout=5)
