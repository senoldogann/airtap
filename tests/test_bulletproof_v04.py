"""Hardcore v0.4 Bulletproof Stress Tests.

Verifies:
1. Zombie WebSocket explicit close (code 1013) on send failure/timeout
2. TTS audio isolation (audio_b64 sent ONLY to mic owner, captions to desktop/HUD)
3. App-level ping -> pong heartbeats on /ws/control & /ws/stream
4. GeminiLiveBridge tool-call pause gate (1008 prevention), VAD tuning, and resume handle persistence
5. Cloudflared HTTP/2 flag (--protocol http2)
6. MacroPlanner automatic schema self-repair (1 retry on ValidationError)
7. Multi-turn visual drawing agent loop (list_apps -> launch_app -> observe -> draw_path in canvas_norm -> done)
8. Live macOS Swift engine (list_apps, canvas_bounds, screenshot) + compiled macOS 26 Living Cell HUD binary
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from airtap.config import AirtapConfig
from airtap.engine.decision import DecisionGate
from airtap.engine.live import GeminiLiveBridge
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner, RoutineCache
from airtap.models import AXNode, DesktopSnapshot, MacroPlan, MacroStep, ReflexDecision
from airtap.os.executor import SpeculativeExecutor
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.server.app import AirtapRuntime, create_app


async def test_zombie_websocket_closed_with_1013_and_audio_routed_only_to_mic_owner(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")

    closed_codes: list[int] = []
    phone_msgs: list[dict[str, Any]] = []
    desktop_msgs: list[dict[str, Any]] = []

    class _HungWS:
        async def send_text(self, _msg: str) -> None:
            raise TimeoutError("simulated cellular stall")

        async def send_bytes(self, _data: bytes) -> None:
            raise TimeoutError("simulated stream stall")

        async def close(self, code: int = 1000) -> None:
            closed_codes.append(code)

    class _GoodWS:
        def __init__(self, sink: list[dict[str, Any]]):
            self.sink = sink

        async def send_text(self, msg: str) -> None:
            self.sink.append(json.loads(msg))

    hung_ctrl = _HungWS()
    hung_stream = _HungWS()
    phone_ws = _GoodWS(phone_msgs)
    desktop_ws = _GoodWS(desktop_msgs)

    runtime.control_clients.update({hung_ctrl, phone_ws, desktop_ws})  # type: ignore[arg-type]
    runtime.stream_clients.add(hung_stream)  # type: ignore[arg-type]

    # Broadcast assistant TTS audio targeting ONLY phone_ws
    await runtime.broadcast(
        "assistant_say",
        {"text": "Tamam açıyorum", "audio_b64": "AAAA"},
        audio_only_ws=phone_ws,  # type: ignore[arg-type]
    )
    await runtime._broadcast_frame(b"\xff\xd8FRAME", "image/jpeg")
    await asyncio.sleep(0.05)

    assert hung_ctrl not in runtime.control_clients
    assert hung_stream not in runtime.stream_clients
    assert closed_codes.count(1013) == 2

    assert len(phone_msgs) == 1
    assert phone_msgs[0]["payload"]["audio_b64"] == "AAAA"
    assert len(desktop_msgs) == 1
    assert desktop_msgs[0]["payload"]["audio_b64"] is None
    assert desktop_msgs[0]["payload"]["text"] == "Tamam açıyorum"


def test_control_and_stream_ping_pong_heartbeats(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    app = create_app(runtime)

    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/control?token={cfg.pair_token}") as ws:
            _ = ws.receive_text()  # hello
            _ = ws.receive_text()  # clients_changed
            ws.send_text(json.dumps({"type": "ping", "payload": {}}))
            pong = json.loads(ws.receive_text())
            assert pong["type"] == "pong"
            assert "ts" in pong["payload"]

        with client.websocket_connect(f"/ws/stream?token={cfg.pair_token}") as sws:
            first = sws.receive_bytes()
            assert len(first) > 10
            sws.send_text("ping")
            # May receive an extra frame before pong; read until text pong
            got_pong = False
            for _ in range(5):
                msg = sws.receive()
                if msg.get("text") == "pong":
                    got_pong = True
                    break
            assert got_pong is True


async def test_live_bridge_tool_call_pause_gate_vad_and_resume_handle() -> None:
    sent: list[dict[str, Any]] = []

    class _FakeWS:
        async def send(self, payload: str) -> None:
            sent.append(json.loads(payload))

        async def close(self) -> None:
            pass

    bridge = GeminiLiveBridge(
        api_key="test-key",
        on_dispatch_goal=lambda _g: asyncio.sleep(0, result={"status": "accepted"}),
        on_assistant_output=lambda _t, _a: asyncio.sleep(0),
    )

    # 1. Verify natural VAD tuning and sessionResumption handle inclusion
    bridge._resume_handle = "resume_token_xyz"
    setup = bridge._build_setup_msg()["setup"]
    vad = setup["realtimeInputConfig"]["automaticActivityDetection"]
    assert vad["startOfSpeechSensitivity"] == "START_SENSITIVITY_LOW"
    assert vad["endOfSpeechSensitivity"] == "END_SENSITIVITY_LOW"
    assert vad["prefixPaddingMs"] == 250
    assert vad["silenceDurationMs"] == 750
    assert setup["sessionResumption"] == {"handle": "resume_token_xyz"}

    # 2. Verify toolCall in-flight gate suppresses realtimeInput audio/video (prevents 1008)
    bridge._ws = _FakeWS()
    bridge._connected = True
    bridge._tool_call_in_flight = True
    await bridge.send_audio_pcm("AAAA")
    await bridge.send_screen_frame("BBBB")
    await bridge.send_audio_end()
    assert sent == []

    # 3. Once toolResponse completes, realtimeInput flows normally again
    bridge._tool_call_in_flight = False
    await bridge.send_audio_pcm("CCCC")
    assert len(sent) == 1
    assert sent[0]["realtimeInput"]["audio"]["data"] == "CCCC"


def test_quick_tunnel_enables_http2_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from airtap.server import tunnel as tunnel_mod

    captured_cmd: list[str] = []

    class _FakeProc:
        stdout = io.StringIO("")
        stderr = io.StringIO("https://http2-test-airtap.trycloudflare.com\nRegistered tunnel connection connIndex=0\n")

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(tunnel_mod.shutil, "which", lambda _name: "/opt/homebrew/bin/cloudflared")
    monkeypatch.setattr(tunnel_mod.subprocess, "Popen", lambda cmd, **_kw: captured_cmd.extend(cmd) or _FakeProc())

    qt = tunnel_mod.QuickTunnel(8942)
    url = qt.start(timeout_s=2.0)
    assert qt.is_alive is True
    qt.stop()
    assert url == "https://http2-test-airtap.trycloudflare.com"
    assert "--protocol" in captured_cmd
    assert captured_cmd[captured_cmd.index("--protocol") + 1] == "http2"
    assert "--config" in captured_cmd
    assert captured_cmd[captured_cmd.index("--config") + 1] == os.devnull


async def test_planner_auto_repairs_schema_validation_error_once(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=False, demo_mode=False, planner_spec="gemini:gemini-3.1-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "fake-key"
    planner = MacroPlanner(cfg)

    calls: list[str] = []

    async def fake_invoke(*, spec: str, system_prompt: str, user_text: str, webp_b64: str | None, image_mime: str, **_kw: Any):
        calls.append(user_text)
        if len(calls) == 1:
            # First call emits invalid op name -> triggers automatic schema repair
            return (
                {"summary": "Bad op", "steps": [{"op": "magic_flower", "x": 0.5, "y": 0.5}]},
                1500,
                1200,
                40,
            )
        # Second call repairs to valid draw_path + done
        return (
            {
                "summary": "Çiçek çizildi",
                "done": True,
                "steps": [
                    {
                        "op": "draw_path",
                        "space": "canvas_norm",
                        "points": [[0.4, 0.4], [0.6, 0.4], [0.5, 0.6]],
                        "duration_ms": 200,
                    },
                    {"op": "done", "reason": "ok"},
                ],
            },
            1600,
            1200,
            60,
        )

    planner._invoke_provider = fake_invoke  # type: ignore[method-assign]
    snap = DesktopSnapshot(front_app="Freeform", screen_w=1710, screen_h=1112, canvas_bounds={"x": 0, "y": 80, "w": 1710, "h": 950})
    plan = await planner.plan(goal="Çiçek çiz", snapshot=snap, needs_vision=True)

    assert len(calls) == 2
    assert "SCHEMA_REPAIR_REQUIRED" in calls[1]
    assert plan.done is True
    assert [s.op for s in plan.steps] == ["draw_path", "done"]
    assert plan.prompt_tokens == 3100


async def test_multiturn_visual_flower_drawing_agent_loop_with_canvas_norm(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=False, yolo_mode=False, demo_mode=False, planner_spec="gemini:gemini-3.1-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "fake-key"

    daemon_calls: list[tuple[str, Any]] = []

    class _MockDaemon:
        async def list_apps(self) -> dict[str, Any]:
            daemon_calls.append(("list_apps", None))
            return {"ok": True, "installed": ["Freeform", "Notes", "Safari"], "running": ["Finder"]}

        async def launch_app(self, app: str) -> dict[str, Any]:
            daemon_calls.append(("launch_app", app))
            return {"ok": True, "app": app, "front_app": app}

        async def screenshot(self, max_width: int = 1024, quality: int = 64) -> dict[str, Any]:
            daemon_calls.append(("screenshot", max_width))
            return {"ok": True, "b64": "ZmFrZWpwZWc=", "mime": "image/jpeg"}

        async def draw_path(self, points: list[list[float]], duration_ms: int = 450, button: str = "left") -> dict[str, Any]:
            daemon_calls.append(("draw_path", points))
            return {"ok": True, "points": len(points)}

        async def mouse_click(self, x: float, y: float, button: str = "left", clicks: int = 1) -> dict[str, Any]:
            daemon_calls.append(("mouse_click", (x, y, clicks)))
            return {"ok": True}

        async def pointer_get(self) -> dict[str, Any]:
            return {"ok": True, "x": 5.0, "y": 5.0}

        async def pointer_move(self, x: float, y: float) -> dict[str, Any]:
            daemon_calls.append(("pointer_move", (x, y)))
            return {"ok": True}

    daemon = _MockDaemon()
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=False)

    snap_turn = 0

    async def fake_snapshot_async(_size, daemon=None, allow_ocr=False):
        nonlocal snap_turn
        snap_turn += 1
        if snap_turn == 1:
            return DesktopSnapshot(front_app="Finder", window_title="Desktop", screen_w=1000, screen_h=800, elements=[])
        return DesktopSnapshot(
            front_app="Freeform",
            window_title="Untitled",
            screen_w=1000,
            screen_h=800,
            canvas_bounds={"x": 100, "y": 100, "w": 800, "h": 600},
            elements=[AXNode(id="#1", role="AXButton", title="Draw", x=480, y=40, w=40, h=30)],
        )

    inspector.snapshot_async = fake_snapshot_async  # type: ignore[method-assign]

    decider = DecisionGate(demo_mode=True)

    async def fake_reflex(_goal, _snap, _touch=None):
        return ReflexDecision(lane="macro_plan", lane_confidence=0.95, risk=0, needs_vision=True)

    decider.reflex = fake_reflex  # type: ignore[method-assign]

    planner = MacroPlanner(cfg)
    plan_turns: list[dict[str, Any]] = []

    async def fake_plan(*, goal: str, snapshot: DesktopSnapshot, touch=None, needs_vision=False, drift_context=None, turn_history=None):
        plan_turns.append(
            {
                "front_app": snapshot.front_app,
                "installed_apps": list(snapshot.installed_apps),
                "needs_vision": needs_vision,
                "has_frame": bool(snapshot.frame_webp_b64),
                "turn_history": list(turn_history or []),
            }
        )
        if len(plan_turns) == 1:
            return MacroPlan(
                goal=goal,
                summary="Freeform açılıyor.",
                done=False,
                steps=[
                    MacroStep(op="launch_app", app="Freeform", risk=0),
                    MacroStep(op="observe", reason="Tuvali gör"),
                ],
            )
        return MacroPlan(
            goal=goal,
            summary="Çiçek çiziliyor.",
            done=True,
            steps=[
                MacroStep(
                    op="draw_path",
                    space="canvas_norm",
                    points=[[0.5, 0.5], [0.75, 0.25], [0.25, 0.75]],
                    duration_ms=250,
                    risk=0,
                ),
                MacroStep(op="done", reason="Çiçek tamam"),
            ],
        )

    planner.plan = fake_plan  # type: ignore[method-assign]
    executor = SpeculativeExecutor(inspector, dry_run=False, yolo_mode=False, daemon=daemon)  # type: ignore[arg-type]
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"), daemon=daemon)  # type: ignore[arg-type]

    approvals: list[Any] = []
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(t: str, p: dict[str, Any]) -> None:
        events.append((t, p))

    async def on_approval(req) -> bool:
        approvals.append(req)
        return False

    res = await orch.handle_goal(
        goal="Bilgisayarda bir çizim programı bul ve çiçek çiz",
        emit=emit,
        request_approval=on_approval,
    )

    assert res["status"] == "completed"
    assert approvals == []  # In-canvas draw_path must NEVER trigger false Risk-2 popup!
    assert len(plan_turns) == 2
    assert "Freeform" in plan_turns[0]["installed_apps"]
    assert plan_turns[0]["needs_vision"] is True
    assert plan_turns[1]["front_app"] == "Freeform"
    assert plan_turns[1]["has_frame"] is True
    assert len(plan_turns[1]["turn_history"]) == 1

    # Verify canvas_norm (0.5,0.5) inside {x:100, y:100, w:800, h:600} mapped exactly to (500, 400)!
    draw_calls = [arg for name, arg in daemon_calls if name == "draw_path"]
    assert len(draw_calls) == 1
    curve = draw_calls[0]
    assert curve[0] == [500.0, 400.0]
    assert curve[-1] == [300.0, 550.0]
    # Smoothed with a Catmull-Rom spline that still passes through every vertex.
    assert len(curve) > 3
    assert [700.0, 250.0] in curve


async def test_antiloop_guard_breaks_repeated_app_launch_and_parses_running_app_dicts(tmp_path: Path) -> None:
    cfg = AirtapConfig.load(dry_run=False, yolo_mode=True, demo_mode=False, planner_spec="gemini:gemini-3.1-flash-lite")
    cfg.data_dir = tmp_path
    cfg.gemini_api_key = "fake-key"

    launch_count = 0

    class _LoopDaemon:
        async def list_apps(self) -> dict[str, Any]:
            return {
                "ok": True,
                "installed": ["Freeform", "Notes", "Google Chrome"],
                "running": [{"name": "Finder", "bundle_id": "com.apple.finder", "active": True}],
            }

        async def launch_app(self, app: str) -> dict[str, Any]:
            nonlocal launch_count
            launch_count += 1
            return {"ok": True, "app": app}

        async def screenshot(self, max_width: int = 1024, quality: int = 64) -> dict[str, Any]:
            return {"ok": True, "b64": "ZmFrZQ==", "mime": "image/jpeg"}

        async def hotkey(self, keys: list[str]) -> dict[str, Any]:
            return {"ok": True}

        async def front_app(self) -> dict[str, Any]:
            return {"ok": True, "front_app": "Freeform"}

    daemon = _LoopDaemon()
    screen = ScreenCapture(demo_mode=True)
    inspector = AXInspector(demo_mode=False)

    async def fake_snap(_size, daemon=None, allow_ocr=False):
        return DesktopSnapshot(front_app="Freeform", screen_w=1440, screen_h=900, elements=[])

    inspector.snapshot_async = fake_snap  # type: ignore[method-assign]
    decider = DecisionGate(demo_mode=True)

    async def fake_reflex(_goal, _snap, _touch=None):
        return ReflexDecision(lane="macro_plan", lane_confidence=0.95, risk=0, needs_vision=True)

    decider.reflex = fake_reflex  # type: ignore[method-assign]

    planner = MacroPlanner(cfg)
    seen_drifts: list[str] = []
    seen_running: list[list[str]] = []

    async def stubborn_planner(
        *, goal: str, snapshot: DesktopSnapshot, touch=None, needs_vision=False, drift_context=None, turn_history=None
    ):
        seen_running.append(list(snapshot.running_apps))
        if drift_context:
            seen_drifts.append(drift_context)
        # Simulates the exact bug where a model keeps repeating launch_app("Freeform") + cmd+n!
        return MacroPlan(
            goal=goal,
            summary="Freeform açılıyor",
            done=False,
            steps=[
                MacroStep(op="launch_app", app="Freeform", risk=0),
                MacroStep(op="hotkey", keys=["cmd", "n"], risk=0),
                MacroStep(op="observe", reason="bak"),
            ],
        )

    planner.plan = stubborn_planner  # type: ignore[method-assign]
    executor = SpeculativeExecutor(inspector, dry_run=False, yolo_mode=True, daemon=daemon)  # type: ignore[arg-type]
    orch = AgentOrchestrator(cfg, screen, inspector, decider, planner, executor, RoutineCache(tmp_path / "r.json"), daemon=daemon)  # type: ignore[arg-type]

    events: list[tuple[str, dict[str, Any]]] = []
    res = await orch.handle_goal(
        goal="çiçek yap",
        emit=lambda t, p: asyncio.sleep(0, result=events.append((t, p))),
        request_approval=lambda _r: asyncio.sleep(0, result=True),
    )

    assert res["status"] == "completed"
    # Anti-loop guard MUST stop after Turn 1 (never execute launch_app 6-8 times in a loop!)
    assert launch_count == 1
    assert any("Finder" in r for r in seen_running)
    assert any("LOOP_DETECTED" in d for d in seen_drifts)


def test_macos_native_v04_daemon_and_hud_binary() -> None:
    if platform.system() != "Darwin":
        pytest.skip("macOS only")

    from airtap.os.native_bridge import NativeDaemonClient

    root = Path(__file__).resolve().parent.parent
    hud_bin = root / "airtap" / "bin" / "airtap-hud"
    assert hud_bin.is_file() and os.access(hud_bin, os.X_OK)

    # Also verify zero .innerHTML in built dist HTML files
    for name in ("desktop.html", "mobile.html"):
        dist_html = (root / "airtap" / "ui" / "dist" / name).read_text(encoding="utf-8")
        assert ".innerHTML" not in dist_html

    async def _live_check() -> None:
        daemon = NativeDaemonClient()
        try:
            apps = await daemon.list_apps()
            assert apps["ok"] is True
            assert len(apps.get("installed", [])) > 5

            ax = await daemon.ax_tree(max_nodes=8)
            assert ax["ok"] is True

            shot = await daemon.screenshot(max_width=640, quality=55)
            assert shot["ok"] is True
            assert len(str(shot.get("b64", ""))) > 1000
        finally:
            await daemon.close()

    asyncio.run(_live_check())
