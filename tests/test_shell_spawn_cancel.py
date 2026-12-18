"""A STOP that lands while a shell step is still being started kills it anyway.

The shell runs before `create_subprocess_shell` returns; a cancel in that window orphaned it and its children
(seen as a flaky `test_executor_shell_step_cancel_kills_process_group` on Linux CI, 2026-12-17)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time
from pathlib import Path

import pytest

from airtap.models import MacroStep
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    if not stat.exists():
        return True  # macOS: no /proc, and os.kill above found the process
    try:
        text = stat.read_text(encoding="utf-8")
    except (ProcessLookupError, FileNotFoundError):
        return False  # reaped between the check and the read (Linux CI, 2026-12-18)
    return text[text.rfind(")") + 2] != "Z"


async def test_a_cancel_during_the_shell_start_still_kills_its_process_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = tmp_path / "pids.txt"
    real_spawn = asyncio.create_subprocess_shell
    started = asyncio.Event()

    async def slow_spawn(cmd: str, stdout: int, stderr: int, start_new_session: bool) -> asyncio.subprocess.Process:
        proc = await real_spawn(cmd, stdout=stdout, stderr=stderr, start_new_session=start_new_session)
        started.set()
        await asyncio.sleep(1.0)  # widen the window between "running" and "returned"
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_shell", slow_spawn)
    executor = SpeculativeExecutor(AXInspector(demo_mode=False), dry_run=False)
    step = MacroStep(op="shell", command=f"sleep 30 & echo $$ $! > {pid_file}; wait")
    task = asyncio.create_task(executor._run_single_step(step, None, asyncio.Event(), run_dry=False))
    pids: list[int] = []
    try:
        await started.wait()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and len(pids) < 2:
            if pid_file.exists():
                pids = [int(p) for p in pid_file.read_text(encoding="utf-8").split()]
            await asyncio.sleep(0.02)
        assert len(pids) == 2
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and any(_alive(pid) for pid in pids):
            await asyncio.sleep(0.02)
        assert [pid for pid in pids if _alive(pid)] == []
    finally:
        for pid in pids:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
