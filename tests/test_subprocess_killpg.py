"""Regression tests for process-group (killpg) orphan cleanup in cli_providers and executor."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from airtap.engine.cli_providers import CliCall, CliProviderError, _run_once
from airtap.models import MacroStep
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector


def _is_pid_alive(pid: int) -> bool:
    """Whether the test's own process still runs (a zombie counts as gone).

    Where /proc exists (Linux) it is the only source: on a CI runner `os.kill(pid, 0)` once reported a pid alive
    for 5 s while /proc had no entry for it (PR #90, 2026-12-18). A pid owned by another user (PermissionError)
    is not the test's process any more, so the test's process is gone."""
    if Path("/proc/self").exists():
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except (FileNotFoundError, ProcessLookupError):
            return False
        rparen = stat.rfind(")")
        return not (rparen != -1 and stat[rparen + 2 : rparen + 3] in ("Z", "X"))
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _proc_state(pid: int) -> str:
    """Name, State and PPid lines of /proc/<pid>/status, for a failure message (Linux only)."""
    status = Path(f"/proc/{pid}/status")
    try:
        lines = status.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return "no /proc entry"
    return "; ".join(line for line in lines if line.split(":")[0] in ("Name", "State", "PPid"))


async def _wait_for_pids(pid_file: Path, count: int, timeout_s: float) -> list[int]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pid_file.exists():
            parts = pid_file.read_text(encoding="utf-8").split()
            if len(parts) >= count:
                return [int(part) for part in parts[:count]]
        await asyncio.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {count} PID(s) in {pid_file}")


async def _wait_until_gone(pid: int, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and _is_pid_alive(pid):
        await asyncio.sleep(0.02)


def _cleanup_pids(pids: list[int]) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


async def test_cli_providers_run_once_timeout_kills_grandchild(tmp_path: Path) -> None:
    pid_file = tmp_path / "gc.pid"
    script = (
        "import subprocess, sys, time; "
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(gc.pid)); "
        "time.sleep(30)"
    )
    call = CliCall(argv=(sys.executable, "-c", script), stdin_text="")
    pids: list[int] = []
    try:
        with pytest.raises(CliProviderError, match="timed out"):
            await _run_once(call, tmp_path, 0.8)
        pids = await _wait_for_pids(pid_file, 1, 1.0)
        gc_pid = pids[0]
        await _wait_until_gone(gc_pid, 1.0)
        assert not _is_pid_alive(gc_pid)
    finally:
        _cleanup_pids(pids)


async def test_cli_providers_run_once_cancel_kills_child_and_grandchild(tmp_path: Path) -> None:
    pid_file = tmp_path / "pids.txt"
    script = (
        "import os, subprocess, sys, time; "
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(f'{{os.getpid()}} {{gc.pid}}'); "
        "time.sleep(30)"
    )
    call = CliCall(argv=(sys.executable, "-c", script), stdin_text="")
    task = asyncio.create_task(_run_once(call, tmp_path, 30.0))
    pids: list[int] = []
    try:
        pids = await _wait_for_pids(pid_file, 2, 5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for pid in pids:
            # 1 s was too short once on a loaded Linux runner (PR #89, 2026-12-18); the state says why if it recurs.
            await _wait_until_gone(pid, 5.0)
            assert not _is_pid_alive(pid), f"pid {pid} of {pids} still alive: {_proc_state(pid)}"
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        _cleanup_pids(pids)


async def test_executor_kill_process_group_kills_background_child_after_leader_exits(tmp_path: Path) -> None:
    pid_file = tmp_path / "bg.pid"
    executor = SpeculativeExecutor(AXInspector(demo_mode=False), dry_run=False)
    proc = await asyncio.create_subprocess_shell(
        f"sleep 30 & echo $! > {pid_file}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    pids: list[int] = []
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and proc.returncode is None:
            await asyncio.sleep(0.02)
        assert proc.returncode == 0
        pids = await _wait_for_pids(pid_file, 1, 2.0)
        gc_pid = pids[0]
        assert _is_pid_alive(gc_pid)
        await executor._kill_process_group(proc)
        await _wait_until_gone(gc_pid, 1.0)
        assert not _is_pid_alive(gc_pid)
    finally:
        _cleanup_pids(pids)


async def test_executor_shell_step_cancel_kills_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "shell_pids.txt"
    executor = SpeculativeExecutor(AXInspector(demo_mode=False), dry_run=False)
    step = MacroStep(op="shell", command=f"sleep 30 & echo $$ $! > {pid_file}; wait")
    task = asyncio.create_task(executor._run_single_step(step, None, asyncio.Event(), run_dry=False))
    pids: list[int] = []
    try:
        pids = await _wait_for_pids(pid_file, 2, 5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for pid in pids:
            # 1 s was too short once on a loaded Linux runner (PR #89, 2026-12-18); the state says why if it recurs.
            await _wait_until_gone(pid, 5.0)
            assert not _is_pid_alive(pid), f"pid {pid} of {pids} still alive: {_proc_state(pid)}"
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        _cleanup_pids(pids)
