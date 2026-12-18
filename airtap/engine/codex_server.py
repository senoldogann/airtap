"""The ``codex-cli`` planner through one long-lived ``codex app-server`` (JSON-RPC over stdio).

``codex exec`` starts a process per plan: ~1 s before the turn starts and ~0.5 s after the reply before it exits
(measured 2026-12-18). The app server is started once; each plan opens a fresh ephemeral thread (~15 ms) whose base
instructions are Airtap's planner prompt, so plans stay stateless. On the same prompts the plan p50 fell from 3.2 s
(``codex exec``) to 2.1 s, against 3.4 s for ``claude -p`` with Sonnet.

A new thread first sends a warm-up request of its own, and that takes ~0.7 s; a turn started at once waits for it
(first answer token p50 1.57 s on a thread opened at the turn, 0.79 s on one opened 1.5 s earlier, measured
2026-12-18). So the adapter keeps two spare threads per planner prompt, opened ahead of the next plan, and uses
the oldest one younger than a minute (a spare left 90 s was sometimes as slow as a new thread). A used thread is
unsubscribed, and the server unloads it at once (``thread_unload_delay_secs=0``): threads no longer pile up in
its memory.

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
import time
from collections.abc import Coroutine
from dataclasses import dataclass, replace
from pathlib import Path

from airtap.engine.cli_providers import CliProviderError, CliReply, codex_tool_flags

logger = logging.getLogger("airtap.codex_server")

JsonObject = dict[str, object]

_STDERR_TAIL_LINES = 20
_ERROR_TAIL = 400
_READ_LIMIT = 16 * 1024 * 1024
SPARE_THREADS = 2
SPARE_MAX_AGE_S = 60.0


@dataclass(frozen=True)
class TurnState:
    """What one plan's turn has produced so far."""

    text: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    finished: bool


EMPTY_TURN = TurnState(text="", input_tokens=0, cached_tokens=0, output_tokens=0, finished=False)


@dataclass(frozen=True)
class SpareThread:
    """A thread opened ahead of a plan, so its warm-up request is over when the plan starts."""

    thread_id: str
    opened_s: float  # time.monotonic() when it was opened


@dataclass(frozen=True)
class SparePick:
    """The spare a plan uses (None: open a new thread), the spares kept for later and the expired ones."""

    use: SpareThread | None
    keep: tuple[SpareThread, ...]
    expired: tuple[SpareThread, ...]


def pick_spare(spares: tuple[SpareThread, ...], now_s: float, max_age_s: float) -> SparePick:
    """The oldest spare not older than ``max_age_s`` (it had the longest to warm up); pure. ``spares`` is in opening order."""
    fresh = tuple(sp for sp in spares if now_s - sp.opened_s <= max_age_s)
    expired = tuple(sp for sp in spares if now_s - sp.opened_s > max_age_s)
    return SparePick(use=fresh[0] if fresh else None, keep=fresh[1:], expired=expired)


def server_argv() -> tuple[str, ...]:
    """The app server's command line; pure. A thread let go is unloaded at once, not after the default delay."""
    return ("codex", "app-server", *codex_tool_flags(), "-c", "thread_unload_delay_secs=0")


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
        # Spare threads per (model, planner prompt), in opening order; refills running per key.
        self._spares: dict[tuple[str, str], tuple[SpareThread, ...]] = {}
        self._refilling: set[tuple[str, str]] = set()
        self._background: set[asyncio.Task[None]] = set()

    async def reply(self, model: str, system_prompt: str, user_text: str, timeout_s: float) -> CliReply:
        """One plan on its own ephemeral thread: a warmed spare when one is ready, otherwise a new one."""
        await self._ensure_started()
        key = (model, system_prompt)
        pick = pick_spare(self._spares.get(key, ()), time.monotonic(), SPARE_MAX_AGE_S)
        self._spares[key] = pick.keep
        for expired in pick.expired:
            self._spawn(self._release(expired.thread_id))
        thread_id = pick.use.thread_id if pick.use is not None else await self._open_thread(model, system_prompt)
        self._spawn(self._refill(model, system_prompt))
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
            self._spawn(self._release(thread_id))

    async def _open_thread(self, model: str, system_prompt: str) -> str:
        thread = _object((await self._call("thread/start", thread_start_params(model, system_prompt, self._workdir))).get("thread"))
        thread_id = thread.get("id")
        if not isinstance(thread_id, str):
            raise CliProviderError(f"codex thread/start returned no thread id: {json.dumps(thread)[:_ERROR_TAIL]}")
        return thread_id

    async def _refill(self, model: str, system_prompt: str) -> None:
        """Open spare threads for this prompt until there are ``SPARE_THREADS``; one refill per prompt at a time."""
        key = (model, system_prompt)
        if key in self._refilling:
            return
        self._refilling.add(key)
        try:
            while len(self._spares.get(key, ())) < SPARE_THREADS:
                thread_id = await self._open_thread(model, system_prompt)
                self._spares[key] = (*self._spares.get(key, ()), SpareThread(thread_id=thread_id, opened_s=time.monotonic()))
        except CliProviderError as exc:
            # The next plan opens its own thread; the failure is reported, not hidden.
            logger.warning("codex spare thread not opened", extra={"error": str(exc)})
        finally:
            self._refilling.discard(key)

    async def _release(self, thread_id: str) -> None:
        """Let the server unload a thread no plan will use again."""
        try:
            await self._call("thread/unsubscribe", {"threadId": thread_id})
        except CliProviderError as exc:
            logger.warning("codex thread not released", extra={"thread_id": thread_id, "error": str(exc)})

    def _spawn(self, work: Coroutine[object, object, None]) -> None:
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _interrupt(self, thread_id: str, turn_id: str) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        self._next_id += 1
        self._write(
            {"jsonrpc": "2.0", "id": self._next_id, "method": "turn/interrupt", "params": {"threadId": thread_id, "turnId": turn_id}}
        )

    async def aclose(self) -> None:
        """Stop the app server: its stdin closes, then it is killed if it does not exit.

        Spare-thread work still queued is cancelled first: it would only write to a server being stopped."""
        for task in self._background:
            task.cancel()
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
        self._spares.clear()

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
            self._spares.clear()  # threads of an earlier process are gone with it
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
            self._spares.clear()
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
