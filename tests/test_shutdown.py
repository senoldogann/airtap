"""A stopped server must run its cleanup, whichever signal stopped it."""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

_CHILD = """
import sys
import uvicorn
from airtap.server.shutdown import install_exit_signals

async def app(scope, receive, send):
    return None

port, marker = int(sys.argv[1]), sys.argv[2]
install_exit_signals()
try:
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
finally:
    open(marker, "w").write("cleaned")
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def _wait_listening(port: int, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"server on port {port} did not start within {timeout_s}s")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_cleanup_runs_after_sigterm_and_sighup(sig: signal.Signals, tmp_path: Path) -> None:
    port = _free_port()
    marker = tmp_path / "marker"
    child = subprocess.Popen([sys.executable, "-c", _CHILD, str(port), str(marker)])
    try:
        _wait_listening(port, 10.0)
        child.send_signal(sig)
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
    assert marker.read_text() == "cleaned"
