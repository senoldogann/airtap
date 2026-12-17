"""Adapter: find the processes this server runs in (its own pid and every ancestor)."""

from __future__ import annotations

import subprocess
from pathlib import PurePosixPath

from airtap.os.safety import HostProcesses


class HostLookupError(RuntimeError):
    """`ps` could not describe a process in this server's ancestry."""


def _parent_and_name(pid: int) -> tuple[int, str]:
    out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False)
    line = out.stdout.strip()
    if out.returncode != 0 or not line:
        raise HostLookupError(f"ps found no process {pid} (exit {out.returncode}): {out.stderr.strip()}")
    ppid, _, comm = line.partition(" ")
    return int(ppid), PurePosixPath(comm.strip()).name.lower()


def host_processes(pid: int) -> HostProcesses:
    """``pid`` and its ancestors up to launchd, with their executable names (e.g. "terminal" for Terminal.app)."""
    pids: set[int] = set()
    names: set[str] = set()
    current = pid
    while current > 1 and current not in pids:
        parent, name = _parent_and_name(current)
        pids.add(current)
        names.add(name)
        current = parent
    return HostProcesses(pids=frozenset(pids), names=frozenset(names))
