"""The codex-cli planner's app-server adapter, against a fake `codex` that speaks the app-server's JSON-RPC.

Message shapes follow `codex app-server generate-json-schema` (codex-cli 0.177.4, 2026-12-18)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from airtap.engine.cli_providers import CliProviderError
from airtap.engine.codex_server import EMPTY_TURN, CodexAppServer, SpareThread, apply_notification, pick_spare, reply_of

PLAN = '{"steps":[{"op":"focus_app","app":"Notes"}],"done":true}'

# A fake app server. MODE picks the turn's behaviour; every request it sees is appended to LOG.
_FAKE = r"""
import json, os, sys
mode, log = os.environ["FAKE_MODE"], os.environ["FAKE_LOG"]
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n"); sys.stdout.flush()
threads = 0
for line in sys.stdin:
    msg = json.loads(line)
    with open(log, "a") as f:
        f.write(json.dumps({"method": msg.get("method"), "params": msg.get("params"), "argv": sys.argv[1:]}) + "\n")
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"id": rid, "result": {}})
    elif method == "thread/start":
        threads += 1
        send({"id": rid, "result": {"thread": {"id": f"th{threads}"}}})
    elif method == "thread/unsubscribe":
        send({"id": rid, "result": {"status": "unsubscribed"}})
    elif method == "turn/start":
        thread = msg["params"]["threadId"]
        send({"id": rid, "result": {"turn": {"id": "tu1", "status": "inProgress"}}})
        base = {"threadId": thread, "turnId": "tu1"}
        if mode == "ok":
            for part in (PLAN[:20], PLAN[20:]):
                send({"method": "item/agentMessage/delta", "params": {**base, "itemId": "i1", "delta": part}})
            usage = {"last": {"inputTokens": 12700, "cachedInputTokens": 10240, "outputTokens": 81}}
            send({"method": "thread/tokenUsage/updated", "params": {**base, "tokenUsage": usage}})
            send({"method": "turn/completed", "params": {"threadId": thread, "turn": {"id": "tu1", "status": "completed"}}})
        elif mode == "approval":
            send({"id": 99, "method": "item/commandExecution/requestApproval", "params": {**base, "command": "cat x"}})
        elif mode == "crash":
            sys.exit(3)
        # mode "hang": never answers, so the turn is interrupted
""".replace("PLAN", repr(PLAN))


def _fake_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = tmp_path / "fake_codex.py"
    script.write_text(_FAKE, encoding="utf-8")
    codex = bin_dir / "codex"
    codex.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    codex.chmod(codex.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_MODE", mode)
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


def _requests(log: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


async def test_a_plan_comes_from_a_fresh_read_only_thread_with_airtap_instructions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _fake_codex(tmp_path, monkeypatch, "ok")
    server = CodexAppServer(tmp_path / "work")
    try:
        first = await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL: notes", 5.0)
        second = await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL: notes", 5.0)
    finally:
        await server.aclose()
    assert (first.text, first.input_tokens, first.cached_tokens, first.output_tokens) == (PLAN, 12700, 10240, 81)
    assert second.text == PLAN
    requests = _requests(log)
    assert [r["method"] for r in requests].count("initialize") == 1  # one process for both plans
    thread = next(r["params"] for r in requests if r["method"] == "thread/start")
    assert isinstance(thread, dict)
    assert thread["baseInstructions"] == "SYSTEM" and thread["ephemeral"] is True and thread["sandbox"] == "read-only"
    argv = requests[0]["argv"]
    assert isinstance(argv, list) and "code_mode_host" in argv and "web_search=disabled" in argv


async def test_the_next_plan_runs_on_a_spare_thread_opened_ahead_and_a_used_thread_is_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _fake_codex(tmp_path, monkeypatch, "ok")
    server = CodexAppServer(tmp_path / "work")
    try:
        await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL: one", 5.0)
        for _ in range(200):  # the two spares are opened in the background
            if [r["method"] for r in _requests(log)].count("thread/start") == 3:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL: two", 5.0)
        for _ in range(200):
            if [r["method"] for r in _requests(log)].count("thread/unsubscribe") == 2:
                break
            await asyncio.sleep(0.01)
    finally:
        await server.aclose()
    requests = _requests(log)
    turns = [r["params"] for r in requests if r["method"] == "turn/start"]
    assert [t["threadId"] for t in turns if isinstance(t, dict)] == ["th1", "th2"]  # th1 opened at the plan, th2 ahead of it
    released = [r["params"] for r in requests if r["method"] == "thread/unsubscribe"]
    assert released == [{"threadId": "th1"}, {"threadId": "th2"}]
    argv = requests[0]["argv"]
    assert isinstance(argv, list) and "thread_unload_delay_secs=0" in argv


async def test_closing_right_after_a_plan_logs_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_codex(tmp_path, monkeypatch, "ok")
    caplog.set_level("WARNING", logger="airtap.codex_server")
    server = CodexAppServer(tmp_path / "work")
    await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL", 5.0)
    await server.aclose()  # the used thread's release and the spare refill are still queued
    await asyncio.sleep(0.05)
    assert [r.getMessage() for r in caplog.records] == []


def test_the_oldest_spare_within_a_minute_is_used_and_older_ones_expire() -> None:
    old, warm, new = SpareThread("a", 0.0), SpareThread("b", 50.0), SpareThread("c", 99.0)
    pick = pick_spare((old, warm, new), now_s=100.0, max_age_s=60.0)
    assert (pick.use, pick.keep, pick.expired) == (warm, (new,), (old,))
    assert pick_spare((old,), now_s=100.0, max_age_s=60.0).use is None


async def test_a_server_request_is_refused_and_fails_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_codex(tmp_path, monkeypatch, "approval")
    server = CodexAppServer(tmp_path / "work")
    try:
        with pytest.raises(CliProviderError, match="refused"):
            await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL", 5.0)
    finally:
        await server.aclose()


async def test_a_crashed_server_fails_the_turn_and_the_next_plan_restarts_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _fake_codex(tmp_path, monkeypatch, "crash")
    server = CodexAppServer(tmp_path / "work")
    try:
        with pytest.raises(CliProviderError, match="exited 3"):
            await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL", 5.0)
        monkeypatch.setenv("FAKE_MODE", "ok")
        reply = await server.reply("gpt-6.1-terra", "SYSTEM", "GOAL", 5.0)
    finally:
        await server.aclose()
    assert reply.text == PLAN
    assert [r["method"] for r in _requests(log)].count("initialize") == 2


async def test_a_cancelled_plan_interrupts_its_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _fake_codex(tmp_path, monkeypatch, "hang")
    server = CodexAppServer(tmp_path / "work")
    try:
        task = asyncio.create_task(server.reply("gpt-6.1-terra", "SYSTEM", "GOAL", 5.0))
        for _ in range(200):
            if log.exists() and "turn/start" in log.read_text(encoding="utf-8"):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(200):
            if "turn/interrupt" in log.read_text(encoding="utf-8"):
                break
            await asyncio.sleep(0.01)
    finally:
        await server.aclose()
    interrupt = next(r["params"] for r in _requests(log) if r["method"] == "turn/interrupt")
    assert interrupt == {"threadId": "th1", "turnId": "tu1"}


def test_a_failed_turn_raises_and_a_retried_error_does_not() -> None:
    state = apply_notification(EMPTY_TURN, "error", {"error": {"message": "overloaded"}, "willRetry": True})
    assert state == EMPTY_TURN
    with pytest.raises(CliProviderError, match="usage limit"):
        apply_notification(EMPTY_TURN, "error", {"error": {"message": "usage limit"}, "willRetry": False})
    with pytest.raises(CliProviderError, match="codex turn failed"):
        apply_notification(EMPTY_TURN, "turn/completed", {"turn": {"status": "failed", "error": {"message": "x"}}})
    with pytest.raises(CliProviderError, match="no agent message"):
        reply_of(apply_notification(EMPTY_TURN, "turn/completed", {"turn": {"status": "completed"}}))
