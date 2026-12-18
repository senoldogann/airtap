"""Parsers of the subscription CLIs' output, on output captured from each CLI on 2026-12-17."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from airtap.engine.cli_providers import (
    CliProviderError,
    build_cli_call,
    codex_instructions_path,
    parse_agy_output,
    parse_claude_output,
    parse_codex_output,
    parse_opencode_output,
)

PLAN = '{"steps":[{"op":"launch_app","app":"Notes"}],"done":false}'


def test_claude_event_list_with_result() -> None:
    stdout = json.dumps(
        [
            {"type": "system", "subtype": "init"},
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": PLAN,
                "usage": {"input_tokens": 12, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 900, "output_tokens": 21},
            },
        ]
    )
    reply = parse_claude_output(stdout)
    assert (reply.text, reply.input_tokens, reply.cached_tokens, reply.output_tokens) == (PLAN, 915, 900, 21)


def test_claude_error_result_raises() -> None:
    stdout = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Not logged in"})
    with pytest.raises(CliProviderError, match="Not logged in"):
        parse_claude_output(stdout)


def test_agy_envelope() -> None:
    stdout = json.dumps(
        {
            "conversation_id": "acefeb54",
            "status": "SUCCESS",
            "response": PLAN + "\n",
            "duration_seconds": 1.97,
            "num_turns": 1,
            "usage": {"input_tokens": 11359, "output_tokens": 37, "thinking_tokens": 19, "cache_read_tokens": 0, "total_tokens": 11396},
        }
    )
    reply = parse_agy_output(stdout)
    assert (reply.text.strip(), reply.input_tokens, reply.output_tokens) == (PLAN, 11359, 37)


def test_opencode_ndjson_text_and_tokens() -> None:
    events = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "text", "part": {"type": "text", "text": PLAN}},
        {
            "type": "step_finish",
            "part": {"type": "step-finish", "tokens": {"input": 77, "output": 21, "reasoning": 21, "cache": {"read": 10368, "write": 0}}},
        },
    ]
    reply = parse_opencode_output("\n".join(json.dumps(e) for e in events))
    assert (reply.text, reply.input_tokens, reply.cached_tokens, reply.output_tokens) == (PLAN, 10445, 10368, 21)


def test_opencode_free_limit_error_raises() -> None:
    stdout = json.dumps({"type": "error", "error": {"type": "unknown", "message": "Free usage limit reached."}})
    with pytest.raises(CliProviderError, match="Free usage limit"):
        parse_opencode_output(stdout)


def test_claude_prompt_goes_on_stdin_with_tools_off() -> None:
    call = build_cli_call("claude-cli:haiku", "SYSTEM", "-starts with a dash", Path("/tmp/w"))
    assert call.stdin_text == "-starts with a dash"
    assert call.argv[call.argv.index("--tools") + 1] == ""
    assert "-starts with a dash" not in call.argv


def test_spec_without_model_is_rejected() -> None:
    with pytest.raises(CliProviderError, match="names no model"):
        build_cli_call("agy:", "s", "u", Path("/tmp/w"))


def test_codex_reply_is_the_last_agent_message_with_turn_usage() -> None:
    # Shape of `codex exec --json` (codex-cli 0.177.4, 2026-12-18).
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "i0", "type": "agent_message", "text": PLAN}},
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 13434, "cached_input_tokens": 10240, "output_tokens": 85, "reasoning_output_tokens": 0},
        },
    ]
    reply = parse_codex_output("\n".join(json.dumps(e) for e in events))
    assert (reply.text, reply.input_tokens, reply.cached_tokens, reply.output_tokens) == (PLAN, 13434, 10240, 85)


def test_codex_turn_failure_raises() -> None:
    stdout = json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})
    with pytest.raises(CliProviderError, match="usage limit"):
        parse_codex_output(stdout)


def test_codex_runs_read_only_with_airtap_instructions_and_the_prompt_on_stdin() -> None:
    workdir = Path("/tmp/w")
    call = build_cli_call("codex-cli:gpt-6.1-terra", "SYSTEM", "-starts with a dash", workdir)
    assert call.stdin_text == "-starts with a dash" and call.argv[-1] == "-"
    assert call.argv[call.argv.index("--sandbox") + 1] == "read-only"
    assert call.argv[call.argv.index("-m") + 1] == "gpt-6.1-terra"
    assert f'model_instructions_file="{codex_instructions_path(workdir, "SYSTEM")}"' in call.argv
    assert "service_tier=priority" in call.argv and "--ignore-user-config" in call.argv
    disabled = {call.argv[i + 1] for i, arg in enumerate(call.argv) if arg == "--disable"}
    # Screen text reaches the planner, so no tool may be callable (web search still ran on request before 2026-12-18).
    assert {"code_mode_host", "shell_tool", "unified_exec", "computer_use", "browser_use", "apps"} <= disabled
    assert "web_search=disabled" in call.argv


def test_a_codex_model_not_probed_tool_free_is_refused() -> None:
    with pytest.raises(CliProviderError, match="verified to plan with no callable tool"):
        build_cli_call("codex-cli:gpt-6.2-sol", "s", "u", Path("/tmp/w"))
