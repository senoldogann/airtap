"""The daemon ends cleanly when the server closes its stdout. Audit #30, 2026-12-17.

With SIGPIPE ignored, `FileHandle.write(_:)` raised an Objective-C exception on the closed pipe and the daemon
died with SIGABRT (a crash report each time the server went away). Only a `ping` is sent: nothing is
captured and no input is posted."""

from __future__ import annotations

import platform
import subprocess
import time

import pytest

from airtap.os.native_bridge import NATIVE_BIN, has_native_binary


@pytest.mark.skipif(platform.system() != "Darwin" or not has_native_binary(), reason="needs the macOS airtap-mac daemon")
def test_daemon_exits_cleanly_when_its_reader_is_gone() -> None:
    proc = subprocess.Popen([str(NATIVE_BIN), "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdout.close()
    time.sleep(0.3)
    proc.stdin.write(b'{"id":1,"op":"ping"}\n')
    proc.stdin.flush()
    code = proc.wait(timeout=5)
    proc.stdin.close()
    proc.stderr.close()
    assert code == 1, f"exit {code} (-6 is SIGABRT): rebuild with `make native`"
