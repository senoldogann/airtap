"""Regression tests for planner JSON extraction, missing 'steps', and MAX_TOKENS/length self-repair."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from airtap.config import AirtapConfig
from airtap.engine.planner import MacroPlanner, _extract_json_object, _SchemaParseError
from airtap.models import AXNode, DesktopSnapshot
from airtap.os.perception import make_ax_fingerprint

_TRUNCATED_PLAN_WITH_VALID_INNER_STEP = (
    '{"summary":"Draw and press 7","steps":[{"op":"key","name":"7","risk":0},{"op":"draw_path","points":[[0.1,'
)


def _snap() -> DesktopSnapshot:
    return DesktopSnapshot(
        front_app="Google Chrome",
        bundle_id="com.google.Chrome",
        window_title="PR #42",
        screen_w=1710,
        screen_h=1112,
        ax_hash="h1",
        frame_webp_b64="ZmFrZWpwZWc=",
        frame_mime="image/jpeg",
        elements=[
            AXNode(
                id="#1",
                role="AXButton",
                title="Approve",
                x=100,
                y=200,
                w=120,
                h=40,
                fingerprint=make_ax_fingerprint("AXButton", "Approve", 100, 200, 1710, 1112),
            )
        ],
    )


def _gemini_plan_response(summary: str, key_name: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "summary": summary,
                                        "steps": [{"op": "key", "name": key_name, "risk": 0}],
                                    }
                                )
                            }
                        ]
                    },
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 1200,
                "cachedContentTokenCount": 1000,
                "candidatesTokenCount": 40,
            },
        },
    )


def _openai_plan_response(summary: str, key_name: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": summary,
                                "steps": [{"op": "key", "name": key_name, "risk": 0}],
                            }
                        )
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 1200,
                "completion_tokens": 40,
                "prompt_tokens_details": {"cached_tokens": 1000},
            },
        },
    )


def test_extract_json_object_rejects_truncated_outer_plan_with_valid_inner_step() -> None:
    with pytest.raises(_SchemaParseError):
        _extract_json_object(_TRUNCATED_PLAN_WITH_VALID_INNER_STEP)


def test_extract_json_object_rejects_object_missing_steps() -> None:
    with pytest.raises(_SchemaParseError):
        _extract_json_object('{"summary": "No steps key here"}')


def test_validate_steps_rejects_missing_steps_field() -> None:
    with pytest.raises(_SchemaParseError, match="missing 'steps' field"):
        MacroPlanner._validate_steps({"summary": "No steps key here"})


async def test_truncated_outer_plan_with_valid_inner_step_triggers_self_repair(tmp_path: Path) -> None:
    calls = 0
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_bodies.append(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": _TRUNCATED_PLAN_WITH_VALID_INNER_STEP}]},
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 800, "candidatesTokenCount": 30},
                },
            )
        return _gemini_plan_response("Repaired plan.", "7")

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="gemini:gemini-3.5-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "test-key"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Press 7", snapshot=_snap())
    await planner.close()

    assert calls == 2
    assert "SCHEMA_REPAIR_REQUIRED" in seen_bodies[1]
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "key"
    assert plan.steps[0].name == "7"


async def test_gemini_max_tokens_empty_text_triggers_self_repair(tmp_path: Path) -> None:
    calls = 0
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_bodies.append(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"thought": True, "text": "thinking exhausted budget"}]},
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 800, "candidatesTokenCount": 1024},
                },
            )
        return _gemini_plan_response("Recovered from MAX_TOKENS empty text.", "return")

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="gemini:gemini-3.5-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "test-key"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Press return", snapshot=_snap())
    await planner.close()

    assert calls == 2
    assert "SCHEMA_REPAIR_REQUIRED" in seen_bodies[1]
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "key"
    assert plan.steps[0].name == "return"


async def test_gemini_max_tokens_truncated_json_triggers_self_repair(tmp_path: Path) -> None:
    calls = 0
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_bodies.append(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"text": _TRUNCATED_PLAN_WITH_VALID_INNER_STEP}]},
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 800, "candidatesTokenCount": 1024},
                },
            )
        return _gemini_plan_response("Recovered from MAX_TOKENS truncated JSON.", "7")

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="gemini:gemini-3.5-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "test-key"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Press 7", snapshot=_snap())
    await planner.close()

    assert calls == 2
    assert "SCHEMA_REPAIR_REQUIRED" in seen_bodies[1]
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "key"
    assert plan.steps[0].name == "7"


async def test_openai_compat_finish_reason_length_triggers_self_repair(tmp_path: Path) -> None:
    calls = 0
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_bodies.append(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"content": _TRUNCATED_PLAN_WITH_VALID_INNER_STEP},
                        }
                    ],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 1024},
                },
            )
        return _openai_plan_response("Recovered from finish_reason length.", "7")

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="opencode:deepseek-v4.1-flash-ultra-fast")
    cfg.data_dir = tmp_path
    cfg.opencode_api_key = "test-oc"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Press 7", snapshot=_snap())
    await planner.close()

    assert calls == 2
    assert "SCHEMA_REPAIR_REQUIRED" in seen_bodies[1]
    assert len(plan.steps) == 1
    assert plan.steps[0].op == "key"
    assert plan.steps[0].name == "7"
