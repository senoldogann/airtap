"""Planner model sources reached through the official CLIs of the user's own subscriptions.

Airtap never reads, stores or forwards these credentials. It spawns the unmodified program that is
already signed in on this Mac, in an empty working directory, and reads its answer:

- ``claude-cli:<model>``: ``claude -p`` (Claude Pro/Max). The prompt goes in on stdin, built-in tools
  are off (``--tools ""``), no session is saved. Subscription use is meant for ordinary individual
  use; see docs/landscape.md.
- ``agy:<model>``: ``agy -p`` headless mode (Google Antigravity), which Terms section 6 permits for the
  unmodified runtime. ``--sandbox`` restricts its terminal. Antigravity's own system prompt stays in
  place, so Airtap's planner instructions travel inside the prompt.
- ``opencode-free:<model>``: ``opencode run`` with OpenCode's built-in read-only ``plan`` agent. Zen's
  free models answer only OpenCode's own agents (a custom agent gets "Free usage limit reached",
  measured 2026-12-17), so Airtap's instructions travel inside the message.

Images are not sent on these routes yet: the planner treats them as text-only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("airtap.cli_providers")

CLAUDE_CLI = "claude-cli"
ANTIGRAVITY_CLI = "agy"
OPENCODE_FREE = "opencode-free"
CLI_PROVIDERS: tuple[str, ...] = (CLAUDE_CLI, ANTIGRAVITY_CLI, OPENCODE_FREE)

_ERROR_TAIL = 400


class CliProviderError(RuntimeError):
    """A subscription CLI failed, timed out or answered something that is not a reply."""


@dataclass(frozen=True)
class CliCall:
    """One invocation: the argv and what goes in on stdin (empty when the prompt is an argument)."""

    argv: tuple[str, ...]
    stdin_text: str


@dataclass(frozen=True)
class CliReply:
    text: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int


def is_cli_spec(spec: str) -> bool:
    return spec.partition(":")[0] in CLI_PROVIDERS


def _split_spec(spec: str) -> tuple[str, str]:
    provider, _, model = spec.partition(":")
    if provider not in CLI_PROVIDERS:
        raise CliProviderError(f"Not a CLI provider spec: {spec!r} (expected one of {', '.join(CLI_PROVIDERS)})")
    if not model:
        raise CliProviderError(f"CLI provider spec {spec!r} names no model, e.g. {provider}:<model>")
    return provider, model


def _inline_prompt(system_prompt: str, user_text: str) -> str:
    """Planner instructions and the turn as one message, for CLIs whose own system prompt stays."""
    return f"{system_prompt}\n\n=== TASK ===\n{user_text}\n\nAnswer with the JSON object only. Do not use any tools."


def build_cli_call(spec: str, system_prompt: str, user_text: str) -> CliCall:
    """The command line for ``spec``; pure."""
    provider, model = _split_spec(spec)
    if provider == CLAUDE_CLI:
        argv = (
            "claude",
            "-p",
            "--output-format",
            "json",
            "--model",
            model,
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--system-prompt",
            system_prompt,
        )
        return CliCall(argv=argv, stdin_text=user_text)
    if provider == ANTIGRAVITY_CLI:
        prompt = _inline_prompt(system_prompt, user_text)
        argv = ("agy", f"-p={prompt}", "--output-format", "json", "--model", model, "--sandbox")
        return CliCall(argv=argv, stdin_text="")
    prompt = _inline_prompt(system_prompt, user_text)
    argv = ("opencode", "run", "--format", "json", "--archived", "--agent", "plan", "-m", f"opencode/{model}", prompt)
    return CliCall(argv=argv, stdin_text="")


def _as_int(value: object) -> int:
    return value if isinstance(value, int) else 0


def _json_value(raw: str, provider: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliProviderError(f"{provider} printed non-JSON output: {raw[-_ERROR_TAIL:]!r}") from exc


def parse_claude_output(stdout: str) -> CliReply:
    """``claude -p --output-format json`` prints one result object, or a list of events ending in one."""
    value = _json_value(stdout.strip(), CLAUDE_CLI)
    events: list[object] = list(value) if isinstance(value, list) else [value]
    results = [e for e in events if isinstance(e, dict) and e.get("type") == "result"]
    if not results:
        raise CliProviderError(f"claude printed no result event: {stdout[-_ERROR_TAIL:]!r}")
    result = results[-1]
    if result.get("is_error") or result.get("subtype") != "success":
        raise CliProviderError(
            f"claude reported an error: subtype={result.get('subtype')} result={str(result.get('result'))[:_ERROR_TAIL]!r}"
        )
    text = result.get("result")
    if not isinstance(text, str) or not text.strip():
        raise CliProviderError("claude returned an empty result")
    usage = result.get("usage")
    usage_map = usage if isinstance(usage, dict) else {}
    cached = _as_int(usage_map.get("cache_read_input_tokens"))
    fresh = _as_int(usage_map.get("input_tokens")) + _as_int(usage_map.get("cache_creation_input_tokens"))
    return CliReply(text=text, input_tokens=fresh + cached, cached_tokens=cached, output_tokens=_as_int(usage_map.get("output_tokens")))


def parse_agy_output(stdout: str) -> CliReply:
    """``agy -p --output-format json`` prints one envelope with ``status``, ``response`` and ``usage``."""
    value = _json_value(stdout.strip(), ANTIGRAVITY_CLI)
    if not isinstance(value, dict):
        raise CliProviderError(f"agy printed a non-object: {stdout[-_ERROR_TAIL:]!r}")
    if value.get("status") != "SUCCESS":
        raise CliProviderError(f"agy status={value.get('status')} error={str(value.get('error'))[:_ERROR_TAIL]!r}")
    text = value.get("response")
    if not isinstance(text, str) or not text.strip():
        raise CliProviderError("agy returned an empty response")
    usage = value.get("usage")
    usage_map = usage if isinstance(usage, dict) else {}
    return CliReply(
        text=text,
        input_tokens=_as_int(usage_map.get("input_tokens")),
        cached_tokens=_as_int(usage_map.get("cache_read_tokens")),
        output_tokens=_as_int(usage_map.get("output_tokens")),
    )


def parse_opencode_output(stdout: str) -> CliReply:
    """``opencode run --format json`` prints NDJSON events: ``text`` parts, ``step_finish`` with tokens, ``error``."""
    texts: list[str] = []
    input_tokens = 0
    cached_tokens = 0
    output_tokens = 0
    for line in stdout.splitlines():
        if not line.strip():
            continue
        event = _json_value(line, OPENCODE_FREE)
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "error":
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            raise CliProviderError(f"opencode error: {str(message)[:_ERROR_TAIL]}")
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        if kind == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        if kind == "step_finish":
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                cache = tokens.get("cache")
                read = _as_int(cache.get("read")) if isinstance(cache, dict) else 0
                input_tokens += _as_int(tokens.get("input")) + read
                cached_tokens += read
                output_tokens += _as_int(tokens.get("output"))
    text = "".join(texts).strip()
    if not text:
        raise CliProviderError(f"opencode returned no text: {stdout[-_ERROR_TAIL:]!r}")
    return CliReply(text=text, input_tokens=input_tokens, cached_tokens=cached_tokens, output_tokens=output_tokens)


def parse_cli_output(spec: str, stdout: str) -> CliReply:
    provider, _ = _split_spec(spec)
    if provider == CLAUDE_CLI:
        return parse_claude_output(stdout)
    if provider == ANTIGRAVITY_CLI:
        return parse_agy_output(stdout)
    return parse_opencode_output(stdout)


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Force-kill the entire process group created with ``start_new_session=True``."""
    if hasattr(os, "killpg"):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        proc.kill()


async def _run_once(call: CliCall, workdir: Path, timeout_s: float) -> str:
    proc = await asyncio.create_subprocess_exec(
        *call.argv,
        cwd=str(workdir),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(call.stdin_text.encode("utf-8")), timeout=timeout_s)
    except TimeoutError as exc:
        _kill_process_group(proc)
        await proc.wait()
        raise CliProviderError(f"{call.argv[0]} timed out after {timeout_s:.0f}s") from exc
    except BaseException:
        _kill_process_group(proc)
        await proc.wait()
        raise
    stdout = out.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        stderr = err.decode("utf-8", errors="replace")
        raise CliProviderError(
            f"{call.argv[0]} exited {proc.returncode}: stderr={stderr[-_ERROR_TAIL:]!r} stdout={stdout[-_ERROR_TAIL:]!r}"
        )
    return stdout


async def call_cli_provider(spec: str, system_prompt: str, user_text: str, workdir: Path, timeout_s: float, attempts: int) -> CliReply:
    """Run the CLI for ``spec`` and parse its reply, retrying the same call with backoff."""
    call = build_cli_call(spec, system_prompt, user_text)
    workdir.mkdir(parents=True, exist_ok=True)
    last_error: CliProviderError | None = None
    for attempt in range(1, attempts + 1):
        try:
            return parse_cli_output(spec, await _run_once(call, workdir, timeout_s))
        except FileNotFoundError as exc:
            raise CliProviderError(f"{call.argv[0]} is not installed or not on PATH (spec {spec})") from exc
        except CliProviderError as exc:
            last_error = exc
            if attempt < attempts:
                delay = 0.5 * (2 ** (attempt - 1))
                logger.warning(
                    "cli provider failed, retrying", extra={"spec": spec, "attempt": attempt, "delay_s": delay, "error": str(exc)}
                )
                await asyncio.sleep(delay)
    if last_error is None:
        raise CliProviderError(f"attempts must be >= 1, got {attempts}")
    raise last_error
