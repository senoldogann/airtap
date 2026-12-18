"""An accepted launch request is not confirmation that its app reached the foreground."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_unfinished_run import _orchestrator, _run

from airtap.models import MacroPlan, MacroStep
from airtap.os import executor as executor_module


@pytest.mark.parametrize(
    ("reply", "confirmed"),
    [
        ({"ok": True, "method": "launch_wait", "app": "Hesap Makinesi"}, True),
        ({"ok": True, "method": "open_a", "app": "Calculator"}, False),
        ({"ok": False, "outcome_unknown": True, "error": "timed out"}, False),
    ],
    ids=["foreground-observed", "request-only", "daemon-timeout"],
)
async def test_app_activation_stops_without_a_foreground_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any], confirmed: bool
) -> None:
    plan = MacroPlan(
        goal="Open Calculator",
        summary="Opening Calculator",
        done=True,
        steps=[
            MacroStep(op="launch_app", app="Calculator", risk=0),
            MacroStep(op="say", text="Calculator is in front"),
            MacroStep(op="done", reason="Calculator is in front"),
        ],
    )
    orch, turns = _orchestrator(tmp_path, [plan], ["same-screen"])
    launches: list[str] = []

    async def launch_app(app: str) -> dict[str, Any]:
        launches.append(app)
        return reply

    monkeypatch.setattr(orch.daemon, "launch_app", launch_app, raising=False)
    result, events = await _run(orch)
    assert launches == ["Calculator"] and len(turns) == 1
    assert result["status"] == ("completed" if confirmed else "failed")
    terminal = [payload for kind, payload in events if kind == "run_finished"]
    assert len(terminal) == 1 and terminal[0]["status"] == result["status"]
    said = [payload["text"] for kind, payload in events if kind == "assistant_say"]
    if confirmed:
        assert "Calculator is in front" in said and "error" not in terminal[0]
    else:
        assert "Calculator is in front" not in said
        assert "did not verify" in terminal[0]["error"]
        assert [p["status"] for k, p in events if k == "step_update"] == ["running", "failed"]


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
async def test_no_native_daemon_does_not_invent_an_activation_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str) -> None:
    plan = MacroPlan(
        goal="Open Calculator",
        summary="Opening Calculator",
        done=True,
        steps=[MacroStep(op="focus_app", app="Calculator", risk=0)],
    )
    orch, turns = _orchestrator(tmp_path, [plan], ["same-screen"])
    monkeypatch.setattr(orch.executor, "daemon", None)
    monkeypatch.setattr(executor_module.platform, "system", lambda: system)
    launches: list[list[str]] = []

    def accept(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        launches.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(executor_module.subprocess, "run", accept)
    result, events = await _run(orch)
    assert launches == ([["open", "-a", "Calculator"]] if system == "Darwin" else [])
    assert len(turns) == 1 and result["status"] == "failed"
    terminal = [payload for kind, payload in events if kind == "run_finished"]
    assert len(terminal) == 1 and "did not verify" in terminal[0]["error"]
