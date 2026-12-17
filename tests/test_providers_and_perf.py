"""Production HTTP-adapter (Official Dec 2026 Schemas), Drift/Replan, Process-Group STOP, and Stream Fallback tests."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, CheckpointDecision, DesktopSnapshot, MacroPlan, MacroStep, ReflexDecision
from airtap.os.executor import ExecutionResult, SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture, make_ax_fingerprint
from airtap.server.app import AirtapRuntime, create_app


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


async def test_decision2_official_schema_multimodal_429_and_asymmetric_risk() -> None:
    calls = 0
    captured_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls, captured_body
        calls += 1
        captured_body = json.loads(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(429, json={"error": "rate limit"})
        return httpx.Response(
            200,
            json={
                "answers": {
                    "lane": {"choice": "instant_1click", "confidence": 0.96, "probabilities": {"instant_1click": 0.96}},
                    "instant_target": {"choice": "#1", "confidence": 0.95, "probabilities": {"#1": 0.95}},
                    # Asymmetric risk: score=0.7 but prob["2"]=0.30 (>=0.25) -> MUST escalate to risk=2!
                    "risk": {"score": 0.7, "probabilities": {"0": 0.50, "1": 0.20, "2": 0.30}, "confidence": 0.8},
                    "needs_vision": {"noul": 0.12, "confidence": 0.88},
                },
                "usage": {"total_input_tokens": 420},
            },
        )

    gate = DecisionGate(api_key="test-key", model="gemini-decision-2", demo_mode=False)
    gate._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    res = await gate.reflex("Click Approve", _snap())
    await gate.close()

    assert calls == 2
    # Official schema checks
    assert isinstance(captured_body["input"], list)
    assert captured_body["input"][0]["type"] == "image"
    assert captured_body["input"][0]["resolution"] == "low"
    assert isinstance(captured_body["questions"]["lane"]["criteria"], dict)
    assert "options" not in captured_body["questions"]["lane"]
    assert isinstance(captured_body["questions"]["instant_target"]["criteria"], dict)
    assert isinstance(captured_body["questions"]["risk"]["criteria"], list)

    assert res.lane == "instant_1click"
    assert res.instant_target == "#1"
    assert res.risk == 2  # Asymmetric threshold triggered!
    assert res.is_fast_path is False  # Blocked because risk == 2!
    assert res.needs_vision is False
    assert res.input_tokens == 420
    assert res.output_tokens == 0


async def test_decision2_api_error_never_enables_fast_path() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "internal"})

    gate = DecisionGate(api_key="test-key", model="gemini-decision-2", demo_mode=False)
    gate._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    res = await gate.reflex("Click Approve", _snap())
    await gate.close()

    assert res.provider == "decision-api-fallback"
    assert res.is_fast_path is False


async def test_gemini_planner_filters_thought_parts_and_uses_thinking_level_minimal(tmp_path: Path) -> None:
    captured_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {"thought": True, "text": "internal scratchpad"},
                                {
                                    "text": json.dumps(
                                        {
                                            "summary": "Approve butonuna tıklanıyor.",
                                            "steps": [{"op": "click_ax", "ax_id": "#1", "label": "Approve", "risk": 0}],
                                        }
                                    )
                                },
                            ]
                        },
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 2000,
                    "cachedContentTokenCount": 1800,
                    "candidatesTokenCount": 60,
                },
            },
        )

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="gemini:gemini-3.1-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "test-key"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Approve PR", snapshot=_snap(), needs_vision=True)
    await planner.close()

    assert captured_body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "minimal"
    assert plan.cache_hit_pct == 90.0
    assert len(plan.steps) == 1
    assert plan.steps[0].ax_fingerprint == _snap().elements[0].fingerprint


async def test_truncated_json_from_provider_emits_run_finished_failed(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"summary":"hi","steps":[{"op":"focus_app"'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="opencode:deepseek-v4.1-flash-ultra-fast")
    cfg.data_dir = tmp_path
    cfg.opencode_api_key = "test-key"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=True)
    decider = DecisionGate(demo_mode=True)
    executor = SpeculativeExecutor(inspector, dry_run=True)
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))

    events: list[tuple[str, dict]] = []

    async def emit(t: str, p: dict) -> None:
        events.append((t, p))

    res = await orch.handle_goal(goal="Open settings", emit=emit, request_approval=lambda _r: asyncio.sleep(0, result=True))
    await planner.close()

    assert res["status"] == "failed"
    finished = [p for t, p in events if t == "run_finished"]
    assert len(finished) == 1
    assert finished[0]["status"] == "failed"
    assert "error" in finished[0]


async def test_opencode_deepseek_planner_parses_cached_tokens_and_retries_429(tmp_path: Path) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, text="slow down")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "summary": "Trending açılıyor.",
                                    "steps": [{"op": "open_url", "url": "https://github.com/trending", "risk": 0}],
                                }
                            )
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 2000,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 1850},
                },
            },
        )

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="opencode:deepseek-v4.1-flash-ultra-fast")
    cfg.data_dir = tmp_path
    cfg.opencode_api_key = "test-oc"
    planner = MacroPlanner(cfg)
    planner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    plan = await planner.plan(goal="Open GitHub trending", snapshot=_snap(), needs_vision=False)
    await planner.close()

    assert calls == 2
    assert plan.cache_hit_pct == 92.5
    assert plan.steps[0].op == "open_url"
    assert plan.cost_usd > 0 and plan.cost_usd < 0.001


async def test_drift_triggers_checkpoint_and_replan_with_rebound_plan_id(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=False, demo_mode=False, planner_spec="demo")
    cfg.data_dir = tmp_path
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=False)

    async def fake_snapshot_async(*args, **kwargs):
        return _snap()

    inspector.snapshot_async = fake_snapshot_async  # type: ignore[method-assign]
    decider = DecisionGate(demo_mode=False)
    planner = MacroPlanner(cfg)
    executor = SpeculativeExecutor(inspector, dry_run=False, step_pacing_ms=5)

    replan_reasons: list[str] = []

    async def fake_reflex(_goal, _snap, _touch=None):
        return ReflexDecision(lane="macro_plan", lane_confidence=0.9, risk=0, provider="gemini-decision-2")

    async def fake_checkpoint(_goal, _before, _after, summary):
        return CheckpointDecision(
            goal_done=("Drifted" not in summary),
            needs_replan=("Drifted" in summary),
            provider="gemini-decision-2",
        )

    async def fake_plan(*, goal, snapshot, touch=None, needs_vision=False, drift_context=None):
        if drift_context:
            replan_reasons.append(drift_context)
        return MacroPlan(goal=goal, summary="ok", steps=[MacroStep(op="say", text="done", risk=0)])

    exec_calls = 0

    async def fake_execute(plan, snap, **kwargs):
        nonlocal exec_calls
        exec_calls += 1
        on_step = kwargs.get("on_step")
        if exec_calls == 1:
            return ExecutionResult(completed_steps=0, total_steps=1, drifted=True, drift_reason="Unexpected cookie banner")
        if on_step:
            await on_step(plan.steps[0], "done", "ok", 2)
        return ExecutionResult(completed_steps=1, total_steps=1, drifted=False)

    decider.reflex = fake_reflex  # type: ignore[method-assign]
    decider.checkpoint = fake_checkpoint  # type: ignore[method-assign]
    planner.plan = fake_plan  # type: ignore[method-assign]
    executor.execute_plan = fake_execute  # type: ignore[method-assign]

    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"))
    events: list[tuple[str, dict]] = []

    async def emit(t: str, p: dict) -> None:
        events.append((t, p))

    res = await orch.handle_goal(goal="Test drift", emit=emit, request_approval=lambda _r: asyncio.sleep(0, result=True))
    assert res["status"] == "completed"
    assert exec_calls == 2
    assert replan_reasons == ["Unexpected cookie banner"]
    plan_starts = [p for t, p in events if t == "plan_started"]
    assert len(plan_starts) == 2
    assert plan_starts[1]["lane"] == "replan"
    replan_steps = [p for t, p in events if t == "step_update" and p["plan_id"] == plan_starts[1]["plan_id"]]
    assert len(replan_steps) == 1


async def test_stop_kills_shell_process_group_leaving_zero_orphans(tmp_path: Path) -> None:
    marker = "airtap_killpg_probe_99421"
    inspector = AXInspector(demo_mode=False)
    executor = SpeculativeExecutor(inspector, dry_run=False, step_pacing_ms=5)
    abort_ev = asyncio.Event()
    plan = MacroPlan(goal="Long child", steps=[MacroStep(op="shell", command=f"sleep 29 # {marker}", risk=2)])

    async def trigger_abort() -> None:
        await asyncio.sleep(0.08)
        abort_ev.set()
        executor.terminate_active_process()

    t0 = time.perf_counter()
    aborter = asyncio.create_task(trigger_abort())
    res = await executor.execute_plan(
        plan,
        DesktopSnapshot(),
        abort_event=abort_ev,
        on_approval=lambda _req: asyncio.sleep(0, result=True),
    )
    await aborter
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    assert res.aborted is True
    assert elapsed_ms < 500
    # Verify child `sleep 29` was killed with the process group (no orphan!)
    await asyncio.sleep(0.05)
    ps = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
    assert ps.stdout.strip() == "", f"Orphan child survived STOP: {ps.stdout}"


def test_zero_copy_cached_frame_reused_without_recapture() -> None:
    sc = ScreenCapture(demo_mode=True)
    sc.update_latest_frame(b"\xff\xd8FAKE_GPU_JPEG", "image/jpeg")

    def fail_capture(*args, **kwargs):
        raise AssertionError("Should have reused zero-copy cached GPU frame!")

    sc.capture_image = fail_capture  # type: ignore[method-assign]
    t0 = time.perf_counter()
    b64, mime = sc.capture_image_b64()
    elapsed_ms = (time.perf_counter() - t0) * 1000

    assert mime == "image/jpeg"
    assert len(b64) > 0
    assert elapsed_ms < 10.0


async def test_native_stream_failure_falls_back_to_python_capture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import airtap.server.app as app_mod

    class BrokenNativeStream:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self) -> None:
            raise FileNotFoundError("simulated missing binary")

        async def read_frame(self) -> bytes | None:
            return None

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(app_mod, "has_native_binary", lambda: True)
    monkeypatch.setattr(app_mod, "NativeScreenStream", BrokenNativeStream)

    cfg = AirtapConfig.load(dry_run=True, demo_mode=False, planner_spec="demo")
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8765")
    # Use synthetic image so test works cleanly even headless
    runtime.screen.capture_frame_bytes = lambda **kw: (b"\xff\xd8FALLBACK_FRAME", "image/jpeg")  # type: ignore[method-assign]

    frames: list[bytes] = []

    async def fake_broadcast(frame_bytes: bytes, mime: str = "image/jpeg") -> None:
        frames.append(frame_bytes)
        runtime.stream_clients.clear()

    runtime._broadcast_frame = fake_broadcast  # type: ignore[method-assign]
    runtime.stream_clients.add(object())  # type: ignore[arg-type]

    await asyncio.wait_for(runtime._stream_loop(), timeout=2.0)
    assert frames == [b"\xff\xd8FALLBACK_FRAME"]


def test_websocket_origin_rejection_and_malformed_json(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8765")
    app = create_app(runtime)

    assert runtime.is_allowed_origin("https://evil.example") is False
    assert runtime.is_allowed_origin("http://127.0.0.1:8765") is True

    with TestClient(app) as client, client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:
        _ = json.loads(ws.receive_text())  # hello
        _ = json.loads(ws.receive_text())  # clients_changed
        ws.send_text("{not-valid-json")
        warn = json.loads(ws.receive_text())
        assert warn["type"] == "assistant_say"

        ws.send_text(json.dumps({"type": "touch_preview", "payload": {"x_norm": 0.3, "y_norm": 0.68}}))
        resolved = json.loads(ws.receive_text())
        assert resolved["type"] == "touch_resolved"
