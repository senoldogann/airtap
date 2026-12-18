"""The ``codex-cli`` planner through one long-lived ``codex app-server`` (JSON-RPC over stdio).

``codex exec`` starts a process per plan: ~1 s before the turn starts and ~0.5 s after the reply before it exits
(measured 2026-12-18). The app server is started once; each plan opens a fresh ephemeral thread (~15 ms) whose base
instructions are Airtap's planner prompt, so plans stay stateless. On the same prompts the plan p50 fell from 3.2 s
(``codex exec``) to 2.1 s, against 3.4 s for ``claude -p`` with Sonnet.

The model gets no callable tool, exactly as on the ``codex exec`` route (`cli_providers.codex_tool_flags`): code
mode, Terra's only route to tools, fails closed, and web search is off. The app server reads the user's Codex
config (it has no ``--ignore-user-config``), so MCP servers named there are known to it but unreachable for the
model. Airtap never reads ``~/.codex/auth.json``.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path

from airtap.engine.cli_providers import CliProviderError, CliReply, codex_tool_flags

logger = logging.getLogger("airtap.codex_server")

JsonObject = dict[str, object]

_STDERR_TAIL_LINES = 20
_ERROR_TAIL = 400
_READ_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class TurnState:
    """What one plan's turn has produced so far."""

    text: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    finished: bool


EMPTY_TURN = TurnState(text="", input_tokens=0, cached_tokens=0, output_tokens=0, finished=False)


def server_argv() -> tuple[str, ...]:
    """The app server's command line; pure."""
    return ("codex", "app-server", *codex_tool_flags())


def thread_start_params(model: str, system_prompt: str, workdir: Path) -> JsonObject:
    """A fresh, unsaved, read-only thread whose instructions are Airtap's planner prompt; pure."""
    return {
        "model": model,
        "baseInstructions": system_prompt,
        "ephemeral": True,
        "sandbox": "read-only",
        "approvalPolicy": "never",
        "serviceTier": "priority",
        "cwd": str(workdir),
    }


def turn_start_params(thread_id: str, user_text: str) -> JsonObject:
    """One planning turn at low reasoning; pure."""
    return {"threadId": thread_id, "input": [{"type": "text", "text": user_text}], "effort": "low"}


def _as_int(value: object) -> int:
    return value if isinstance(value, int) else 0


def _object(value: object) -> JsonObject:
    return value if isinstance(value, dict) else {}


def apply_notification(state: TurnState, method: str, params: JsonObject) -> TurnState:
    """``state`` after one notification of the turn; pure. Raises ``CliProviderError`` for a failed turn."""
    if method == "item/agentMessage/delta":
        delta = params.get("delta")
        return replace(state, text=state.text + delta) if isinstance(delta, str) else state
    if method == "item/completed":
        item = _object(params.get("item"))
        text = item.get("text")
        if item.get("type") == "agentMessage" and isinstance(text, str):
            return replace(state, text=text)
        return state
    if method == "thread/tokenUsage/updated":
        last = _object(_object(params.get("tokenUsage")).get("last"))
        return replace(
            state,
            input_tokens=_as_int(last.get("inputTokens")),
            cached_tokens=_as_int(last.get("cachedInputTokens")),
            output_tokens=_as_int(last.get("outputTokens")),
        )
    if method == "error":
        if params.get("willRetry") is True:
            return state
        raise CliProviderError(f"codex app-server error: {json.dumps(params.get('error'))[:_ERROR_TAIL]}")
    if method == "turn/completed":
        turn = _object(params.get("turn"))
        status = turn.get("status")
        if status != "completed":
            raise CliProviderError(f"codex turn {status}: {json.dumps(turn.get('error'))[:_ERROR_TAIL]}")
        return replace(state, finished=True)
    return state


def reply_of(state: TurnState) -> CliReply:
    """The planner reply of a finished turn; pure."""
    if not state.text.strip():
        raise CliProviderError("codex returned no agent message")
    return CliReply(text=state.text, input_tokens=state.input_tokens, cached_tokens=state.cached_tokens, output_tokens=state.output_tokens)


class CodexAppServer:
    """Adapter: owns the app-server process and routes its notifications to the turn waiting for them."""

    def __init__(self, workdir: Path) -> None:
        self._workdir = workdir
        self._proc: asyncio.subprocess.Process | None = None
        self._start_lock = asyncio.Lock()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[JsonObject]] = {}
        self._threads: dict[str, asyncio.Queue[JsonObject]] = {}
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=_STDERR_TAIL_LINES)
        self._tasks: list[asyncio.Task[None]] = []

    async def reply(self, model: str, system_prompt: str, user_text: str, timeout_s: float) -> CliReply:
        """One plan on a fresh ephemeral thread."""
        await self._ensure_started()
        thread = _object((await self._call("thread/start", thread_start_params(model, system_prompt, self._workdir))).get("thread"))
        thread_id = thread.get("id")
        if not isinstance(thread_id, str):
            raise CliProviderError(f"codex thread/start returned no thread id: {json.dumps(thread)[:_ERROR_TAIL]}")
        queue: asyncio.Queue[JsonObject] = asyncio.Queue()
        self._threads[thread_id] = queue
        turn_id: str | None = None
        try:
            async with asyncio.timeout(timeout_s):
                started = _object((await self._call("turn/start", turn_start_params(thread_id, user_text))).get("turn"))
                started_id = started.get("id")
                turn_id = started_id if isinstance(started_id, str) else None
                state = EMPTY_TURN
                while not state.finished:
                    note = await queue.get()
                    method = note.get("method")
                    state = apply_notification(state, method if isinstance(method, str) else "", _object(note.get("params")))
                turn_id = None
                return reply_of(state)
        except TimeoutError as exc:
            raise CliProviderError(f"codex app-server turn timed out after {timeout_s:.0f}s") from exc
        finally:
            del self._threads[thread_id]
            if turn_id is not None:
                # A discarded or timed-out plan: stop the model instead of letting it finish unread.
                self._interrupt(thread_id, turn_id)

    def _interrupt(self, thread_id: str, turn_id: str) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        self._next_id += 1
        self._write(
            {"jsonrpc": "2.0", "id": self._next_id, "method": "turn/interrupt", "params": {"threadId": thread_id, "turnId": turn_id}}
        )

    async def aclose(self) -> None:
        """Stop the app server: its stdin closes, then it is killed if it does not exit."""
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        for task in self._tasks:
            task.cancel()
        self._tasks = []

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return
            self._workdir.mkdir(parents=True, exist_ok=True)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *server_argv(),
                    cwd=str(self._workdir),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=_READ_LIMIT,
                )
            except FileNotFoundError as exc:
                raise CliProviderError("codex is not installed or not on PATH (spec codex-cli)") from exc
            self._proc = proc
            self._tasks = [asyncio.create_task(self._read_stdout(proc)), asyncio.create_task(self._read_stderr(proc))]
            await self._call("initialize", {"clientInfo": {"name": "airtap", "version": "1"}})
            self._write({"jsonrpc": "2.0", "method": "initialized", "params": {}})
            logger.info("codex app-server started", extra={"pid": proc.pid})

    def _write(self, message: JsonObject) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise CliProviderError(f"codex app-server is not running; stderr={list(self._stderr_tail)!r}")
        proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))

    async def _call(self, method: str, params: JsonObject) -> JsonObject:
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[JsonObject] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            return await future
        finally:
            self._pending.pop(request_id, None)

    async def _read_stdout(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while line := await proc.stdout.readline():
            message = json.loads(line)
            if not isinstance(message, dict):
                continue
            self._dispatch(message)
        await proc.wait()
        error = CliProviderError(f"codex app-server exited {proc.returncode}; stderr={list(self._stderr_tail)!r}")
        if self._proc is proc:  # not stopped by aclose()
            logger.warning("codex app-server exited", extra={"returncode": proc.returncode, "stderr": list(self._stderr_tail)})
        for future in self._pending.values():
            if not future.done():
                future.set_exception(error)
        for queue in self._threads.values():
            queue.put_nowait({"method": "error", "params": {"error": str(error), "willRetry": False}})

    def _dispatch(self, message: JsonObject) -> None:
        request_id = message.get("id")
        method = message.get("method")
        if isinstance(request_id, int) and not isinstance(method, str):
            future = self._pending.get(request_id)
            if future is None or future.done():
                return
            if "error" in message:
                future.set_exception(CliProviderError(f"codex app-server: {json.dumps(message['error'])[:_ERROR_TAIL]}"))
            else:
                future.set_result(_object(message.get("result")))
            return
        params = _object(message.get("params"))
        thread_id = params.get("threadId")
        if request_id is not None and isinstance(method, str):
            # A request from the server (an approval, a tool question): the planner answers nothing, so the
            # request is refused and the turn that asked fails instead of waiting for its timeout.
            self._write({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Airtap planner: refused"}})
            if isinstance(thread_id, str) and thread_id in self._threads:
                refusal: JsonObject = {"error": f"server request {method} refused", "willRetry": False}
                self._threads[thread_id].put_nowait({"method": "error", "params": refusal})
            return
        if isinstance(thread_id, str) and thread_id in self._threads:
            self._threads[thread_id].put_nowait(message)

    async def _read_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        while line := await proc.stderr.readline():
            self._stderr_tail.append(line.decode("utf-8", errors="replace").rstrip())
