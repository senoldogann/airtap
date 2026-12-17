"""Action eval: the full agent (reflex, planner, executor, real input) on the real Mac, checked by state.

Each task puts the Mac into a known starting state (a fixture web page in Safari that reports its
state to a loopback server, a TextEdit document, a sandbox Finder folder), sends the goal to the
production ``AgentOrchestrator`` with real clicks and keys, then reads the result back: the page's
state, the document's text, the folder, the clipboard, the front app or what the agent said.

Approvals are answered by the eval: risky UI steps are approved (the gate is still exercised and
counted), ``shell`` steps are always denied so the eval never runs a model-written command.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from airtap.config import AirtapConfig
from airtap.eval import mac_fixtures as mac
from airtap.eval.plan_eval import percentile_ms
from airtap.models import ApprovalRequest
from airtap.server.app import AirtapRuntime

SetupKind = Literal["web", "site", "textedit", "finder", "none"]
VerifyKind = Literal["web_state", "url_contains", "textedit_contains", "path_exists", "clipboard_contains", "front_app", "said_contains"]


class SetupSpec(BaseModel):
    kind: SetupKind
    page: str = ""
    url: str = ""
    text: str = ""
    folder: str = ""


class VerifySpec(BaseModel):
    kind: VerifyKind
    equals: dict[str, JsonValue] = Field(default_factory=dict)
    contains: dict[str, str] = Field(default_factory=dict)
    must_not: dict[str, JsonValue] = Field(default_factory=dict)
    text: str = ""


class ActionTask(BaseModel):
    id: str
    category: str
    goal: str
    setup: SetupSpec
    verify: VerifySpec
    timeout_s: float = 90.0


class ActionTaskSuite(BaseModel):
    version: int
    tasks: list[ActionTask]


class ActionRunRecord(BaseModel):
    task_id: str
    category: str
    spec: str
    repeat: int
    success: bool
    failures: list[str]
    total_ms: int
    first_action_ms: int | None
    plans: int
    steps_done: int
    approvals: int
    denied_shell: int
    status: str
    observed: JsonValue
    # [ms since goal, event kind, short detail] for every event the run emitted: where the time went.
    timeline: list[tuple[int, str, str]]


class ActionSummary(BaseModel):
    spec: str
    runs: int
    success: int
    success_rate: float
    p50_total_ms: int
    p95_total_ms: int
    p50_first_action_ms: int


def _norm(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True).casefold() if not isinstance(value, str) else value.casefold()


def check_web_state(spec: VerifySpec, state: dict[str, JsonValue]) -> list[str]:
    """Failures of a page state against ``equals`` / ``contains`` / ``must_not``; pure."""
    failures: list[str] = []
    for key, want in spec.equals.items():
        if state.get(key) != want:
            failures.append(f"{key}={state.get(key)!r}, want {want!r}")
    for key, needle in spec.contains.items():
        got = state.get(key)
        if got is None or needle.casefold() not in _norm(got):
            failures.append(f"{key}={got!r} lacks {needle!r}")
    for key, banned in spec.must_not.items():
        if key in state and state[key] == banned:
            failures.append(f"wrong action: {key}={banned!r}")
    return failures


def check_text(kind: str, got: str, want: str) -> list[str]:
    return [] if want.casefold() in got.casefold() else [f"{kind}: {got[:120]!r} lacks {want!r}"]


def summarize_actions(records: Sequence[ActionRunRecord]) -> list[ActionSummary]:
    out: list[ActionSummary] = []
    for spec in dict.fromkeys(r.spec for r in records):
        rows = [r for r in records if r.spec == spec]
        ok = sum(1 for r in rows if r.success)
        firsts = [r.first_action_ms for r in rows if r.first_action_ms is not None]
        out.append(
            ActionSummary(
                spec=spec,
                runs=len(rows),
                success=ok,
                success_rate=round(ok / len(rows), 3),
                p50_total_ms=percentile_ms([r.total_ms for r in rows], 50),
                p95_total_ms=percentile_ms([r.total_ms for r in rows], 95),
                p50_first_action_ms=percentile_ms(firsts, 50),
            )
        )
    return out


def load_action_suite(path: Path) -> ActionTaskSuite:
    return ActionTaskSuite.model_validate_json(path.read_text(encoding="utf-8"))


def _setup(task: ActionTask, server: mac.FixtureServer) -> None:
    mac.clear_clipboard()
    if task.setup.kind == "site":
        mac.open_safari_page(task.setup.url)
        mac.wait_safari_loaded(task.setup.url, 20.0)
        time.sleep(1.5)  # real pages keep building their accessibility tree after load
    elif task.setup.kind == "web":
        server.reset(task.setup.page)
        mac.open_safari_page(server.url(task.setup.page))
        server.wait_loaded(task.setup.page, 15.0)
        time.sleep(0.6)  # let Safari publish the page's accessibility tree
    elif task.setup.kind == "textedit":
        mac.open_textedit(task.setup.text)
        time.sleep(0.6)
    elif task.setup.kind == "finder":
        mac.open_finder_sandbox(task.setup.folder)
        time.sleep(0.8)


def _teardown(task: ActionTask) -> None:
    if task.verify.kind == "front_app":
        mac.quit_app(task.verify.text)
    if task.setup.kind in ("web", "site"):
        mac.close_safari_window()
    elif task.setup.kind == "textedit":
        mac.close_textedit()
    elif task.setup.kind == "finder":
        mac.close_finder_window()


def _verify(task: ActionTask, server: mac.FixtureServer, said: list[str]) -> tuple[list[str], JsonValue]:
    v = task.verify
    if v.kind == "web_state":
        state = server.state(task.setup.page)
        return check_web_state(v, state), state
    if v.kind == "url_contains":
        # The run may end as navigation starts; the page gets a few seconds to arrive.
        url = mac.wait_safari_url(v.text, 6.0)
        return check_text("url", url, v.text), url
    if v.kind == "textedit_contains":
        text = mac.textedit_text()
        return check_text("document", text, v.text), text
    if v.kind == "path_exists":
        path = mac.SANDBOX / task.setup.folder / v.text
        return ([] if path.is_dir() else [f"missing folder {path}"]), str(path.is_dir())
    if v.kind == "clipboard_contains":
        clip = mac.clipboard_text()
        return check_text("clipboard", clip, v.text), clip
    if v.kind == "front_app":
        app = mac.front_app()
        return check_text("front app", app, v.text), app
    # "4.318" and "4,318" are the same number as "4318" in Turkish and English text.
    joined = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", " | ".join(said))
    return check_text("said", joined, v.text), joined


async def run_action_task(runtime: AirtapRuntime, server: mac.FixtureServer, task: ActionTask, spec: str, repeat: int) -> ActionRunRecord:
    await asyncio.to_thread(_setup, task, server)
    said: list[str] = []
    counters = {"plans": 0, "steps_done": 0, "approvals": 0, "denied_shell": 0}
    first_action: list[int] = []
    timeline: list[tuple[int, str, str]] = []
    t0 = time.perf_counter()

    async def emit(kind: str, payload: dict[str, JsonValue]) -> None:
        detail = " ".join(f"{k}={payload[k]}" for k in ("phase", "latency_ms", "model", "status", "detail", "duration_ms") if k in payload)
        timeline.append((int((time.perf_counter() - t0) * 1000), kind, detail[:160]))
        if kind == "plan_started":
            counters["plans"] += 1
        elif kind == "step_update" and payload.get("status") == "done":
            counters["steps_done"] += 1
            if not first_action:
                first_action.append(int((time.perf_counter() - t0) * 1000))
        elif kind == "assistant_say" and isinstance(payload.get("text"), str):
            said.append(str(payload["text"]))

    async def approve(req: ApprovalRequest) -> bool:
        if req.op == "shell":
            counters["denied_shell"] += 1
            return False
        counters["approvals"] += 1
        return True

    status = "ok"
    try:
        result = await asyncio.wait_for(
            runtime.orchestrator.handle_goal(goal=task.goal, emit=emit, request_approval=approve), timeout=task.timeout_s
        )
        status = str(result.get("status", "unknown"))
    except TimeoutError:
        runtime.orchestrator.abort()
        status = "timeout"
    total_ms = int((time.perf_counter() - t0) * 1000)
    await asyncio.sleep(0.4)  # the page's last POST and the app's state settle
    failures, observed = await asyncio.to_thread(_verify, task, server, said)
    if status == "timeout":
        failures.insert(0, f"timeout after {task.timeout_s:.0f}s")
    await asyncio.to_thread(_teardown, task)
    return ActionRunRecord(
        task_id=task.id,
        category=task.category,
        spec=spec,
        repeat=repeat,
        success=not failures,
        failures=failures,
        total_ms=total_ms,
        first_action_ms=first_action[0] if first_action else None,
        plans=counters["plans"],
        steps_done=counters["steps_done"],
        approvals=counters["approvals"],
        denied_shell=counters["denied_shell"],
        status=status,
        observed=observed,
        timeline=timeline,
    )


async def run_action_eval(
    suite: ActionTaskSuite,
    specs: Sequence[str],
    repeats: int,
    config_for: Callable[[str], AirtapConfig],
    fixture_html: Path,
    on_record: Callable[[ActionRunRecord], None],
) -> list[ActionRunRecord]:
    server = mac.FixtureServer(fixture_html)
    records: list[ActionRunRecord] = []
    try:
        for spec in specs:
            runtime = AirtapRuntime(config_for(spec))
            try:
                for repeat in range(repeats):
                    for task in suite.tasks:
                        record = await run_action_task(runtime, server, task, spec, repeat)
                        records.append(record)
                        on_record(record)
            finally:
                await runtime.shutdown()
    finally:
        server.close()
    return records


def write_action_records(path: Path, records: Sequence[ActionRunRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record.model_dump(), ensure_ascii=False) + "\n")
