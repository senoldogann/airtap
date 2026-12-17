"""Hardened FastAPI server bridging Phone PWA, macOS Companion, Live Stream & Hybrid Engine."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import logging
import secrets
import socket
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image

from airtap import __version__
from airtap.config import AirtapConfig, get_lan_ip
from airtap.engine.decision import DecisionGate
from airtap.engine.imagegen import GEMINI_IMAGE_MODEL, GeminiImageClient
from airtap.engine.live import GeminiLiveBridge
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner
from airtap.models import AgentCursorEvent, ApprovalRequest, TouchPoint, WSEnvelope, now_ms
from airtap.os.cdp import close_cdp_client
from airtap.os.executor import SpeculativeExecutor
from airtap.os.native_bridge import GlobalEscWatcher, NativeDaemonClient, NativeScreenStream, has_native_binary
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.server.tunnel import make_qr_svg

logger = logging.getLogger("airtap.server")

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
UI_DIST_DIR = UI_DIR / "dist"
_TOUCH_TTL_MS = 10_000


class AirtapRuntime:
    """Shared runtime state with non-blocking STOP lane, stream backpressure, and persistent daemon."""

    def __init__(self, config: AirtapConfig, public_base_url: str | None = None):
        self.config = config
        self.public_base_url = public_base_url or f"http://{get_lan_ip()}:{config.port}"
        self.screen = ScreenCapture(
            max_width=config.stream_max_width,
            quality=config.stream_quality,
            demo_mode=config.demo_mode,
        )
        self.inspector = AXInspector(demo_mode=config.demo_mode)
        self.daemon: NativeDaemonClient | None = NativeDaemonClient() if (not config.demo_mode and has_native_binary()) else None
        self.decider = DecisionGate(
            api_key=config.gemini_api_key,
            model=config.decider_model,
            demo_mode=config.demo_mode,
        )
        self.planner = MacroPlanner(config)
        self.executor = SpeculativeExecutor(
            self.inspector,
            dry_run=config.dry_run,
            yolo_mode=config.yolo_mode,
            daemon=self.daemon,
            image_client=(
                GeminiImageClient(config.gemini_api_key, GEMINI_IMAGE_MODEL, attempts=3, timeout_s=60.0)
                if (config.gemini_api_key and not config.demo_mode)
                else None
            ),
            cursor_sink=self.push_cursor,
        )
        self.orchestrator = AgentOrchestrator(
            config=config,
            screen=self.screen,
            inspector=self.inspector,
            decider=self.decider,
            planner=self.planner,
            executor=self.executor,
            daemon=self.daemon,
        )

        self.control_clients: set[WebSocket] = set()
        self.stream_clients: set[WebSocket] = set()
        self._stream_inflight: dict[WebSocket, int] = {}
        self._stream_last_send_ts: dict[WebSocket, float] = {}
        self._client_touches: dict[WebSocket, TouchPoint] = {}
        self._pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self._pending_approval_reqs: dict[str, ApprovalRequest] = {}
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._stream_task: asyncio.Task[None] | None = None
        self._native_stream: NativeScreenStream | None = None
        self._esc_watcher: GlobalEscWatcher | None = None
        self._live_bridge: GeminiLiveBridge | None = None
        self._live_lock = asyncio.Lock()
        self._live_cooldown_until: float = 0.0
        self._last_live_frame_ts: float = 0.0
        self._last_mic_ts: float = 0.0
        self._mic_owner_ws: WebSocket | None = None
        self._audio_queues: dict[WebSocket, asyncio.Queue[tuple[str, dict[str, Any], float]]] = {}
        self._audio_workers: dict[WebSocket, asyncio.Task[None]] = {}
        self._overlay_note: str = ""
        # Bounded: a slow phone link drops the oldest cursor moves instead of lagging behind.
        self._cursor_queue: deque[AgentCursorEvent] = deque(maxlen=16)
        self._cursor_wake = asyncio.Event()
        self._cursor_lock = asyncio.Lock()
        self._cursor_task: asyncio.Task[None] | None = None

    @property
    def pairing_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/m?token={self.config.pair_token}"

    @property
    def desktop_url(self) -> str:
        return f"http://127.0.0.1:{self.config.port}/desktop?token={self.config.pair_token}"

    def verify_token(self, token: str | None) -> bool:
        if not token:
            return False
        return secrets.compare_digest(token, self.config.pair_token)

    def is_allowed_origin(self, origin: str | None) -> bool:
        if not origin:
            return True
        try:
            host = (urlparse(origin).hostname or "").lower()
        except Exception:
            return False
        pub_host = (urlparse(self.public_base_url).hostname or "").lower()
        lan_host = get_lan_ip().lower()
        return host in {"localhost", "127.0.0.1", "::1", pub_host, lan_host}

    def push_cursor(self, event: AgentCursorEvent) -> None:
        """Executor sink: queue the agent cursor for broadcast without blocking the action."""
        self._cursor_queue.append(event)
        self._cursor_wake.set()
        if self._cursor_task is None or self._cursor_task.done():
            self._cursor_task = self._spawn_bg(self._cursor_broadcast_loop())

    async def _cursor_broadcast_loop(self) -> None:
        while True:
            await self._cursor_wake.wait()
            self._cursor_wake.clear()
            await self._drain_cursor_queue()

    async def _drain_cursor_queue(self) -> None:
        """Send queued cursor events in order; shared by the worker and broadcast()."""
        async with self._cursor_lock:
            while self._cursor_queue:
                await self.broadcast("agent_cursor", self._cursor_queue.popleft().model_dump())

    def _spawn_bg(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def start_background_watchers(self) -> None:
        if not self.config.demo_mode and has_native_binary() and self._esc_watcher is None:
            self._esc_watcher = GlobalEscWatcher(on_kill=self.trigger_stop)
            await self._esc_watcher.start()

    async def shutdown(self) -> None:
        self.trigger_stop()
        all_tasks: list[asyncio.Task[Any]] = []
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            all_tasks.append(self._stream_task)
        for t in list(self._active_tasks) + list(self._bg_tasks) + list(self._audio_workers.values()):
            if not t.done():
                t.cancel()
                all_tasks.append(t)
        self._audio_workers.clear()
        self._audio_queues.clear()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)

        if self._esc_watcher:
            await self._esc_watcher.stop()
            self._esc_watcher = None
        if self._native_stream:
            await self._native_stream.stop()
            self._native_stream = None
        if self._live_bridge:
            await self._live_bridge.close()
            self._live_bridge = None
        if self.daemon:
            await self.daemon.close()
        await self.decider.close()
        await self.planner.close()
        await close_cdp_client()

    def _close_zombie_ws(self, ws: WebSocket, code: int = 1013) -> None:
        async def _closer() -> None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(code=code), timeout=1.0)

        self._spawn_bg(_closer())

    async def broadcast(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        audio_only_ws: WebSocket | None = None,
    ) -> None:
        # Keep global order: cursor moves queued before this event go out first, so e.g.
        # run_finished never overtakes the last click ripple.
        if event_type != "agent_cursor" and self._cursor_queue:
            await self._drain_cursor_queue()
        # Notify Gemini Live when a run completes or needs approval so voice speaks naturally
        if self._live_bridge and self._live_bridge.connected:
            if event_type == "approval_required":
                self._spawn_bg(
                    self._live_bridge.send_run_status(f"Approval needed on phone for: {payload.get('title', 'sensitive action')}")
                )
            elif event_type == "run_finished":
                st = payload.get("status", "completed")
                err = payload.get("error")
                msg = f"Action failed: {err}" if err else f"Action finished ({st} in {payload.get('total_ms', 0)}ms)."
                self._spawn_bg(self._live_bridge.send_run_status(msg))

        clients = list(self.control_clients)
        if not clients:
            return

        has_audio = event_type == "assistant_say" and bool(payload.get("audio_b64"))
        full_env = WSEnvelope(type=event_type, payload=payload).model_dump_json()
        text_only_env: str | None = None
        if has_audio and audio_only_ws is not None:
            stripped = dict(payload)
            stripped["audio_b64"] = None
            text_only_env = WSEnvelope(type=event_type, payload=stripped).model_dump_json()

        send_targets: list[tuple[WebSocket, str]] = []
        for ws in clients:
            if has_audio and audio_only_ws is not None and ws is not audio_only_ws:
                # Desktop/HUD receives text captions without replaying phone voice audio on Mac speakers
                if payload.get("text"):
                    assert text_only_env is not None
                    send_targets.append((ws, text_only_env))
            else:
                send_targets.append((ws, full_env))

        if not send_targets:
            return

        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_text(msg), timeout=2.0) for ws, msg in send_targets),
            return_exceptions=True,
        )
        for (ws, _msg), res in zip(send_targets, results, strict=True):
            if isinstance(res, Exception):
                self.control_clients.discard(ws)
                self._client_touches.pop(ws, None)
                if self._mic_owner_ws is ws:
                    self._mic_owner_ws = None
                self._close_zombie_ws(ws, code=1013)

    async def request_approval(self, req: ApprovalRequest) -> bool:
        if not self.control_clients:
            await self.broadcast(
                "assistant_say",
                {"text": "Bağlı cihaz olmadığı için kritik onay otomatik reddedildi.", "audio_b64": None},
            )
            return False

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_approvals[req.approval_id] = fut
        self._pending_approval_reqs[req.approval_id] = req
        await self.broadcast("approval_required", req.model_dump())
        try:
            return await asyncio.wait_for(fut, timeout=float(req.timeout_s))
        except TimeoutError:
            return False
        finally:
            self._pending_approvals.pop(req.approval_id, None)
            self._pending_approval_reqs.pop(req.approval_id, None)

    def resolve_approval(self, approval_id: str, approved: bool) -> bool:
        fut = self._pending_approvals.get(approval_id)
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False

    def trigger_stop(self) -> None:
        self.orchestrator.abort()
        for fut in list(self._pending_approvals.values()):
            if not fut.done():
                fut.set_result(False)
        for task in list(self._active_tasks):
            if not task.done():
                task.cancel()

    def _get_fresh_touch(self, ws: WebSocket | None = None) -> TouchPoint | None:
        now = now_ms()
        tp: TouchPoint | None = None
        if ws is not None:
            tp = self._client_touches.pop(ws, None)
        else:
            for c_ws in list(self._client_touches.keys()):
                tp = self._client_touches.pop(c_ws, None)
                break
        if tp is not None and (now - tp.timestamp_ms) <= _TOUCH_TTL_MS:
            return tp
        return None

    def launch_command(self, goal: str, touch: TouchPoint | None) -> bool:
        live_tasks = [t for t in self._active_tasks if not t.done()]
        if live_tasks:
            return False

        async def _runner() -> None:
            try:
                await self.orchestrator.handle_goal(
                    goal=goal,
                    touch=touch,
                    emit=self.broadcast,
                    request_approval=self.request_approval,
                )
            except asyncio.CancelledError:
                await self.broadcast(
                    "run_finished",
                    {"plan_id": "", "status": "aborted", "total_ms": 0, "total_cost_usd": 0.0, "saved_routine": False},
                )
                raise

        def _on_done(t: asyncio.Task[Any]) -> None:
            self._active_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.error("Escaped exception in command runner: %s", exc, exc_info=exc)
                self._spawn_bg(
                    self.broadcast(
                        "run_finished",
                        {
                            "plan_id": "",
                            "status": "failed",
                            "error": f"{exc.__class__.__name__}: {exc}",
                            "total_ms": 0,
                            "total_cost_usd": 0.0,
                            "saved_routine": False,
                        },
                    )
                )

        task = asyncio.create_task(_runner())
        self._active_tasks.add(task)
        task.add_done_callback(_on_done)
        return True

    async def ensure_live_bridge(self) -> GeminiLiveBridge | None:
        if not self.config.live_voice_available or not self.config.gemini_api_key:
            return None
        if self._live_bridge and self._live_bridge.connected:
            return self._live_bridge
        now = time.monotonic()
        if now < self._live_cooldown_until:
            return None

        async with self._live_lock:
            if self._live_bridge and self._live_bridge.connected:
                return self._live_bridge
            if time.monotonic() < self._live_cooldown_until:
                return None

            if self._live_bridge is None:

                async def _on_goal(goal: str) -> dict[str, Any]:
                    touch = self._get_fresh_touch(self._mic_owner_ws)
                    accepted = self.launch_command(goal, touch)
                    return {"status": "accepted" if accepted else "busy"}

                async def _on_out(text: str, audio_b64: str | None) -> None:
                    await self.broadcast(
                        "assistant_say",
                        {"text": text, "audio_b64": audio_b64},
                        audio_only_ws=self._mic_owner_ws,
                    )

                async def _on_interrupted() -> None:
                    await self.broadcast("assistant_interrupted", {})

                async def _on_user_heard(text: str) -> None:
                    await self.broadcast("user_heard", {"text": text})

                async def _on_state(state: str, detail: str) -> None:
                    await self.broadcast("voice_state", {"state": state, "detail": detail})

                self._live_bridge = GeminiLiveBridge(
                    self.config.gemini_api_key,
                    model=self.config.live_model,
                    on_dispatch_goal=_on_goal,
                    on_assistant_output=_on_out,
                    on_interrupted=_on_interrupted,
                    on_user_heard=_on_user_heard,
                    on_state_change=_on_state,
                )

            try:
                if self._live_bridge.resume_handle:
                    await self._live_bridge.reconnect()
                else:
                    await self._live_bridge.connect()
                return self._live_bridge
            except Exception as exc:
                self._live_cooldown_until = time.monotonic() + 5.0
                logger.warning("Gemini Live connect failed (%s); 5s cooldown", exc)
                await self.broadcast(
                    "voice_state",
                    {"state": "error", "detail": f"Gemini Live bağlanamadı ({exc.__class__.__name__}), tekrar deneniyor."},
                )
                return None

    @staticmethod
    def _downscale_for_live_b64(frame_bytes: bytes, max_width: int = 768) -> tuple[str, str]:
        try:
            with Image.open(io.BytesIO(frame_bytes)) as img:
                if img.width > max_width:
                    new_h = max(1, int(img.height * (max_width / img.width)))
                    img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=52, optimize=False)
                return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg"
        except Exception:
            return base64.b64encode(frame_bytes).decode("ascii"), "image/jpeg"

    async def _send_live_video_frame(self, frame_bytes: bytes) -> None:
        bridge = self._live_bridge
        if not bridge or not bridge.connected:
            return
        b64, mime = await asyncio.to_thread(self._downscale_for_live_b64, frame_bytes, 768)
        await bridge.send_screen_frame(b64, mime)

    async def _broadcast_frame(self, frame_bytes: bytes, mime: str = "image/jpeg") -> None:
        self.screen.update_latest_frame(frame_bytes, mime)

        # Send 1 FPS downscaled video to Gemini Live ONLY while mic is actively streaming (last 8s)
        now = time.monotonic()
        if (
            self._live_bridge
            and self._live_bridge.connected
            and (now - self._last_mic_ts) <= 8.0
            and (now - self._last_live_frame_ts) >= 1.0
        ):
            self._last_live_frame_ts = now
            self._spawn_bg(self._send_live_video_frame(frame_bytes))

        clients = list(self.stream_clients)
        if not clients:
            return

        ready_clients: list[WebSocket] = []
        for ws in clients:
            inflight = self._stream_inflight.get(ws, 0)
            # Auto-recover if a client ack was dropped over cellular/tunnel (>1.2s stale)
            if inflight >= 3 and (now - self._stream_last_send_ts.get(ws, 0.0)) > 1.2:
                inflight = 0
                self._stream_inflight[ws] = 0
            if inflight < 3:
                ready_clients.append(ws)
        if not ready_clients:
            return

        for ws in ready_clients:
            self._stream_inflight[ws] = self._stream_inflight.get(ws, 0) + 1
            self._stream_last_send_ts[ws] = now

        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_bytes(frame_bytes), timeout=1.8) for ws in ready_clients),
            return_exceptions=True,
        )
        for ws, res in zip(ready_clients, results, strict=True):
            if isinstance(res, Exception):
                self.stream_clients.discard(ws)
                self._stream_inflight.pop(ws, None)
                self._stream_last_send_ts.pop(ws, None)
                self._close_zombie_ws(ws, code=1013)

    async def _stream_loop(self) -> None:
        eff_fps = min(self.config.stream_fps, 12) if self.config.use_tunnel else self.config.stream_fps
        if not self.config.demo_mode and has_native_binary():
            native_failures = 0
            while self.stream_clients and native_failures < 3:
                ns = NativeScreenStream(
                    fps=eff_fps,
                    max_width=self.config.stream_max_width,
                    quality=self.config.stream_quality,
                )
                self._native_stream = ns
                got_frames = 0
                try:
                    await ns.start()
                    while self.stream_clients:
                        frame = await ns.read_frame()
                        if frame is None:
                            logger.warning("Native ScreenCaptureKit stream ended; restarting native supervisor")
                            break
                        got_frames += 1
                        native_failures = 0
                        await self._broadcast_frame(frame, "image/jpeg")
                except asyncio.CancelledError:
                    raise
                except FileNotFoundError as exc:
                    logger.warning("NativeScreenStream binary missing (%s); falling back to Python capture", exc)
                    break
                except Exception as exc:
                    logger.warning("NativeScreenStream failed (%s); retrying native stream", exc)
                finally:
                    await ns.stop()
                    self._native_stream = None

                if not self.stream_clients:
                    return
                native_failures += 1
                if native_failures < 3:
                    await asyncio.sleep(0.25 * native_failures)

        while self.stream_clients:
            interval = 1.0 / max(1, min(eff_fps, 24))
            frame_bytes, mime = await asyncio.to_thread(
                self.screen.capture_frame_bytes,
                force=False,
                overlay_text=self._overlay_note,
            )
            if frame_bytes is not None:
                await self._broadcast_frame(frame_bytes, mime)
            await asyncio.sleep(interval)

    def ensure_stream_running(self) -> None:
        if self._stream_task is None or self._stream_task.done():
            self._stream_task = asyncio.create_task(self._stream_loop())

    def hello_payload(self) -> dict[str, Any]:
        w, h = self.screen.screen_size
        return {
            "hostname": socket.gethostname(),
            "pairing_url": self.pairing_url,
            "screen_w": w,
            "screen_h": h,
            "connected_clients": len(self.control_clients),
            "esc_armed": bool(self._esc_watcher and self._esc_watcher.armed),
            "pending_approvals": [r.model_dump() for r in self._pending_approval_reqs.values()],
            **self.config.public_summary(),
        }


def create_app(runtime: AirtapRuntime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start_background_watchers()
        try:
            yield
        finally:
            await runtime.shutdown()

    app = FastAPI(title="Airtap", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.runtime = runtime

    assets_dir = UI_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="airtap-assets")

    @app.get("/studio-concrete.jpg")
    async def studio_backdrop() -> Response:
        img = UI_DIST_DIR / "studio-concrete.jpg"
        if not img.is_file():
            raise HTTPException(status_code=404, detail="Backdrop not found")
        return FileResponse(str(img), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        resp = await call_next(request)
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def root(request: Request, token: str | None = Query(default=None)) -> HTMLResponse:
        ua = request.headers.get("user-agent", "").lower()
        is_mobile = any(k in ua for k in ("iphone", "ipad", "android", "mobile"))
        target = "mobile.html" if is_mobile else "desktop.html"
        return _serve_ui(target, runtime, token)

    @app.get("/m", response_class=HTMLResponse)
    async def mobile_ui(token: str | None = Query(default=None)) -> HTMLResponse:
        return _serve_ui("mobile.html", runtime, token)

    @app.get("/desktop", response_class=HTMLResponse)
    async def desktop_ui(token: str | None = Query(default=None)) -> HTMLResponse:
        return _serve_ui("desktop.html", runtime, token)

    @app.get("/manifest.webmanifest")
    async def manifest() -> JSONResponse:
        return JSONResponse(
            content={
                "name": "Airtap",
                "short_name": "Airtap",
                "display": "standalone",
                "background_color": "#8f8a82",
                "theme_color": "#8f8a82",
                "start_url": "/m",
            },
            media_type="application/manifest+json",
        )

    @app.get("/api/qr.svg")
    async def qr_svg(token: str | None = Query(default=None)) -> Response:
        if not runtime.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        return Response(content=make_qr_svg(runtime.pairing_url), media_type="image/svg+xml")

    @app.get("/api/status")
    async def api_status(token: str | None = Query(default=None)) -> JSONResponse:
        if not runtime.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        return JSONResponse(runtime.hello_payload())

    @app.post("/api/stop")
    async def api_stop(token: str | None = Query(default=None)) -> JSONResponse:
        if not runtime.verify_token(token):
            raise HTTPException(status_code=401, detail="Invalid token")
        runtime.trigger_stop()
        runtime._spawn_bg(runtime.broadcast("assistant_say", {"text": "Durduruldu.", "audio_b64": None}))
        return JSONResponse({"ok": True})

    @app.websocket("/ws/stream")
    async def ws_stream(ws: WebSocket, token: str | None = Query(default=None)) -> None:
        if not runtime.verify_token(token):
            await ws.close(code=4401)
            return
        if not runtime.is_allowed_origin(ws.headers.get("origin")):
            await ws.close(code=4403)
            return
        await ws.accept()
        runtime.stream_clients.add(ws)
        runtime._stream_inflight[ws] = 0

        # Zero-delay first frame from cached GPU bytes when already warm
        first_bytes = runtime.screen.get_latest_frame_raw()
        if first_bytes is None:
            first_bytes, _ = await asyncio.to_thread(runtime.screen.capture_frame_bytes, force=True, overlay_text=runtime._overlay_note)
        if first_bytes:
            runtime._stream_inflight[ws] = 1
            await ws.send_bytes(first_bytes)
        runtime.ensure_stream_running()
        try:
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text("pong")
                elif msg == "ack" or '"ack"' in msg:
                    cur = runtime._stream_inflight.get(ws, 0)
                    runtime._stream_inflight[ws] = max(0, cur - 1)
        except WebSocketDisconnect:
            pass
        finally:
            runtime.stream_clients.discard(ws)
            runtime._stream_inflight.pop(ws, None)
            runtime._stream_last_send_ts.pop(ws, None)

    async def _handle_touch_preview(ws: WebSocket, payload: dict[str, Any]) -> None:
        try:
            x_norm = float(payload.get("x_norm", 0.5))
            y_norm = float(payload.get("y_norm", 0.5))
        except (TypeError, ValueError):
            return
        tp = await runtime.inspector.resolve_touch_async(
            x_norm,
            y_norm,
            runtime.screen.screen_size,
            daemon=runtime.daemon,
            bbox_norm=payload.get("bbox_norm"),
        )
        runtime._client_touches[ws] = tp
        runtime._overlay_note = f"Touch-to-Point: {tp.resolved_ax_id or 'xy'} {tp.resolved_label or ''} @({tp.screen_x},{tp.screen_y})"
        await runtime.broadcast("touch_resolved", tp.model_dump())

    def _enqueue_client_audio(ws: WebSocket, kind: str, payload: dict[str, Any]) -> None:
        q = runtime._audio_queues.get(ws)
        if q is None:
            q = asyncio.Queue(maxsize=64)
            runtime._audio_queues[ws] = q

            async def _worker(owner_ws: WebSocket = ws, queue: asyncio.Queue[tuple[str, dict[str, Any], float]] = q) -> None:
                try:
                    while True:
                        ev_kind, ev_payload, ts = await queue.get()
                        if ev_kind == "voice_start":
                            runtime._mic_owner_ws = owner_ws
                            runtime._last_mic_ts = time.monotonic()
                            bridge = await runtime.ensure_live_bridge()
                            if bridge and bridge.connected:
                                with contextlib.suppress(Exception):
                                    await owner_ws.send_text(
                                        WSEnvelope(
                                            type="voice_state",
                                            payload={"state": "connected", "detail": "Ses hazır"},
                                        ).model_dump_json()
                                    )
                        elif ev_kind == "audio_chunk":
                            # Only drop truly stale bursts (>4.0s old) so opening sentence never drops during initial connect
                            if (time.monotonic() - ts) > 4.0:
                                continue
                            pcm_b64 = str(ev_payload.get("pcm_b64", ""))
                            if not pcm_b64:
                                continue
                            try:
                                sr = int(ev_payload.get("sample_rate", 16000))
                            except (TypeError, ValueError):
                                sr = 16000
                            runtime._mic_owner_ws = owner_ws
                            runtime._last_mic_ts = time.monotonic()
                            bridge = await runtime.ensure_live_bridge()
                            if bridge:
                                await bridge.send_audio_pcm(pcm_b64, sample_rate=sr)
                        elif ev_kind == "audio_end" and runtime._live_bridge and runtime._live_bridge.connected:
                            await runtime._live_bridge.send_audio_end()
                except asyncio.CancelledError:
                    raise

            runtime._audio_workers[ws] = asyncio.create_task(_worker())

        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait((kind, payload, time.monotonic()))

    @app.websocket("/ws/control")
    async def ws_control(ws: WebSocket, token: str | None = Query(default=None)) -> None:
        if not runtime.verify_token(token):
            await ws.close(code=4401)
            return
        if not runtime.is_allowed_origin(ws.headers.get("origin")):
            await ws.close(code=4403)
            return
        await ws.accept()
        runtime.control_clients.add(ws)
        await ws.send_text(WSEnvelope(type="hello", payload=runtime.hello_payload()).model_dump_json())
        runtime._spawn_bg(runtime.broadcast("clients_changed", {"connected_clients": len(runtime.control_clients)}))

        try:
            while True:
                raw = await ws.receive_text()
                try:
                    env = WSEnvelope.model_validate_json(raw)
                except Exception:
                    await ws.send_text(
                        WSEnvelope(
                            type="assistant_say",
                            payload={"text": "Geçersiz mesaj formatı yoksayıldı.", "audio_b64": None},
                        ).model_dump_json()
                    )
                    continue

                etype = env.type
                payload = env.payload

                # Fast-Lane Ping, STOP & Approval: zero awaits ahead of safety interrupts!
                if etype == "ping":
                    await ws.send_text(WSEnvelope(type="pong", payload={"ts": now_ms()}).model_dump_json())

                elif etype == "stop":
                    runtime.trigger_stop()
                    runtime._spawn_bg(runtime.broadcast("assistant_say", {"text": "Durduruldu.", "audio_b64": None}))

                elif etype == "approval_response":
                    aid = str(payload.get("approval_id", ""))
                    approved = bool(payload.get("approved", False))
                    runtime.resolve_approval(aid, approved)

                elif etype == "touch_clear":
                    runtime._client_touches.pop(ws, None)

                elif etype == "set_mode":
                    if "dry_run" in payload or "yolo" in payload:
                        want_dry = bool(payload.get("dry_run", runtime.config.dry_run))
                        want_yolo = bool(payload.get("yolo", False if want_dry else runtime.config.yolo_mode))
                        if (not want_dry or want_yolo) and not runtime.config.allow_live_mode:
                            await ws.send_text(
                                WSEnvelope(
                                    type="assistant_say",
                                    payload={
                                        "text": "Canlı/YOLO mod kapalı. Sunucuyu `airtap start --live` veya `--yolo` ile başlat.",
                                        "audio_b64": None,
                                    },
                                ).model_dump_json()
                            )
                        else:
                            runtime.config.dry_run = want_dry
                            runtime.executor.dry_run = want_dry or runtime.inspector.demo_mode
                            eff_yolo = want_yolo and (not runtime.executor.dry_run) and (not runtime.inspector.demo_mode)
                            runtime.config.yolo_mode = eff_yolo
                            runtime.executor.yolo_mode = eff_yolo
                    if "fps" in payload:
                        with contextlib.suppress(TypeError, ValueError):
                            runtime.config.stream_fps = max(1, min(int(payload["fps"]), 24))
                    runtime._spawn_bg(runtime.broadcast("hello", runtime.hello_payload()))

                elif etype == "touch_preview":
                    runtime._spawn_bg(_handle_touch_preview(ws, payload))

                elif etype == "command":
                    goal = str(payload.get("goal", "")).strip()
                    touch_data = payload.get("touch")
                    touch: TouchPoint | None = None
                    if touch_data:
                        try:
                            touch = TouchPoint.model_validate(touch_data)
                        except Exception:
                            touch = None
                    if touch is None:
                        touch = runtime._get_fresh_touch(ws)
                    else:
                        runtime._client_touches.pop(ws, None)

                    if not goal and touch and touch.resolved_label:
                        goal = f"Click {touch.resolved_label}"
                    if goal:
                        runtime._overlay_note = f"Running: {goal[:72]}"
                        accepted = runtime.launch_command(goal, touch)
                        if not accepted:
                            await ws.send_text(
                                WSEnvelope(
                                    type="assistant_say",
                                    payload={
                                        "text": "Önceki görev hâlâ çalışıyor. İptal etmek için STOP'a bas.",
                                        "audio_b64": None,
                                    },
                                ).model_dump_json()
                            )

                elif etype == "voice_start":
                    _enqueue_client_audio(ws, "voice_start", payload)

                elif etype == "audio_chunk":
                    _enqueue_client_audio(ws, "audio_chunk", payload)

                elif etype == "audio_end":
                    _enqueue_client_audio(ws, "audio_end", payload)

                elif etype == "type_direct":
                    txt = str(payload.get("text", ""))
                    press_enter = bool(payload.get("enter", False))
                    if txt or press_enter:
                        from airtap.models import MacroStep

                        step = MacroStep(op="type", text=txt, enter=press_enter, risk=0)
                        run_dry = runtime.executor.dry_run or runtime.inspector.demo_mode

                        async def _do_type(s: MacroStep = step, dry: bool = run_dry) -> None:
                            await runtime.executor._run_single_step(s, None, asyncio.Event(), run_dry=dry)

                        runtime._spawn_bg(_do_type())

                elif etype == "key_direct":
                    key_name = str(payload.get("key", "")).strip()
                    if key_name:
                        from airtap.models import MacroStep

                        step = MacroStep(op="key", name=key_name, risk=0)
                        run_dry = runtime.executor.dry_run or runtime.inspector.demo_mode

                        async def _do_key(s: MacroStep = step, dry: bool = run_dry) -> None:
                            await runtime.executor._run_single_step(s, None, asyncio.Event(), run_dry=dry)

                        runtime._spawn_bg(_do_key())

        except WebSocketDisconnect:
            pass
        finally:
            runtime.control_clients.discard(ws)
            runtime._client_touches.pop(ws, None)
            if runtime._mic_owner_ws is ws:
                runtime._mic_owner_ws = None
            worker = runtime._audio_workers.pop(ws, None)
            runtime._audio_queues.pop(ws, None)
            if worker and not worker.done():
                worker.cancel()
            runtime._spawn_bg(runtime.broadcast("clients_changed", {"connected_clients": len(runtime.control_clients)}))

    return app


def _serve_ui(filename: str, runtime: AirtapRuntime, token: str | None) -> HTMLResponse:
    dist_path = UI_DIST_DIR / filename
    path = dist_path if dist_path.is_file() else (UI_DIR / filename)
    if not path.is_file():
        return HTMLResponse("<h1>Airtap UI not built yet</h1>", status_code=500)
    html = path.read_text(encoding="utf-8")
    safe_token = token if (token is not None and runtime.verify_token(token)) else ""
    html = html.replace("__AIRTAP_TOKEN__", safe_token)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
