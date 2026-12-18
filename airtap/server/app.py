"""Hardened FastAPI server bridging Phone PWA, macOS Companion, Live Stream & Hybrid Engine."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import shutil
import socket
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from airtap import __version__
from airtap.config import AirtapConfig, get_lan_ip
from airtap.engine.decision import DecisionGate
from airtap.engine.imagegen import GEMINI_IMAGE_MODEL, GeminiImageClient
from airtap.engine.orchestrator import AgentOrchestrator
from airtap.engine.planner import MacroPlanner
from airtap.engine.planner_choices import (
    PlannerChoice,
    UnavailableChoice,
    available_choices,
    cli_binaries,
    current_choice_id,
    find_choice,
    spec_model,
    unavailable_choices,
)
from airtap.engine.profile import PROFILE_MAX_CHARS, ProfileError, ProfileStore
from airtap.engine.transcribe import (
    MIN_UTTERANCE_MS,
    SAMPLE_RATE,
    TRANSCRIBE_LANGUAGES,
    LiveTranscriber,
    TranscribeError,
    pcm_b64_ms,
    websocket_connector,
)
from airtap.models import AgentCursorEvent, ApprovalRequest, TouchPoint, WSEnvelope, now_ms
from airtap.os.capture_service import (
    MIN_HEAL_INTERVAL_S,
    CaptureServiceError,
    restart_capture_service,
    should_restart_capture_service,
)
from airtap.os.cdp import close_cdp_client
from airtap.os.executor import SpeculativeExecutor
from airtap.os.native_bridge import (
    GlobalEscWatcher,
    NativeDaemonClient,
    NativeH264Stream,
    NativeScreenStream,
    has_native_binary,
)
from airtap.os.perception import AXInspector, ScreenCapture
from airtap.server.direct_input import (
    DirectEvent,
    DirectInput,
    DirectInputError,
    DirectKeys,
    DirectPointer,
    DirectScroll,
    DirectText,
)
from airtap.server.h264_stream import (
    CLOSE_REPLACED,
    CLOSE_UNSUPPORTED,
    MAX_LAG_S,
    START_GRACE_S,
    H264Client,
    bitrate_after_run,
    capture_was_silent,
)
from airtap.server.tunnel import make_qr_svg

logger = logging.getLogger("airtap.server")

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
UI_DIST_DIR = UI_DIR / "dist"
_TOUCH_TTL_MS = 10_000
_BUSY_TEXT = "Önceki görev hâlâ çalışıyor. İptal etmek için STOP'a bas."
# High-rate events kept out of the server log file.
_UNLOGGED_EVENTS: frozenset[str] = frozenset({"agent_cursor", "touch_resolved", "clients_changed"})
_LOGGED_PAYLOAD_CHARS = 2000
# A held button longer than this is a stuck client, not speech.
_MAX_UTTERANCE_MS = 60_000


@dataclass
class VoiceUtterance:
    """One press-and-hold: its phone, and its audio in arrival order (None = released)."""

    owner: WebSocket
    chunks: asyncio.Queue[str | None]
    audio_ms: float
    abandoned: bool


_VOICE_CANCEL_PHRASES: frozenset[str] = frozenset(
    {"dur", "durdur", "iptal", "iptal et", "vazgeç", "vazgec", "boşver", "bosver", "stop", "cancel", "never mind", "nevermind", "hold on"}
)


def is_voice_cancel_phrase(text: str) -> bool:
    """True when a short voice utterance is an explicit stop/cancel command."""
    cleaned = re.sub(r"[.!?…,:;]+$", "", re.sub(r"\s+", " ", text.strip())).strip().replace("İ", "i").lower()
    return cleaned in _VOICE_CANCEL_PHRASES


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
        self.profile_store = ProfileStore(config.data_dir / "profile.md")
        self.planner.user_profile = self.profile_store.load()
        # The demo planner never calls a provider (`MacroPlanner.plan`), so the demo lists the same choices.
        installed_clis = frozenset(b for b in cli_binaries() if shutil.which(b) is not None)
        self.planner_choices: tuple[PlannerChoice, ...] = available_choices(bool(config.gemini_api_key), installed_clis)
        self.planner_unavailable: tuple[UnavailableChoice, ...] = unavailable_choices(bool(config.gemini_api_key), installed_clis)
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
            line_art_writer=self.planner.write_text,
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

        self.direct_input: DirectInput | None = (
            DirectInput(self.daemon, lambda: self.screen.screen_size, self._report_direct_error) if self.daemon else None
        )
        self.control_clients: set[WebSocket] = set()
        self.stream_clients: set[WebSocket] = set()
        self._stream_inflight: dict[WebSocket, int] = {}
        self._stream_last_send_ts: dict[WebSocket, float] = {}
        # The one client on the H.264 live view (decision 0002); a newer one replaces it.
        self._h264_ws: WebSocket | None = None
        self._h264_bitrate = config.stream_h264_start_bitrate
        # Captures that ended without a frame since the last one that streamed, and when replayd was last restarted.
        self._silent_captures = 0
        self._capture_restarted_at = -MIN_HEAL_INTERVAL_S
        self._client_touches: dict[WebSocket, TouchPoint] = {}
        self._pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self._pending_approval_reqs: dict[str, ApprovalRequest] = {}
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._stream_task: asyncio.Task[None] | None = None
        self._native_stream: NativeScreenStream | None = None
        self._esc_watcher: GlobalEscWatcher | None = None
        self.transcriber: LiveTranscriber | None = (
            LiveTranscriber(
                config.transcribe_model,
                TRANSCRIBE_LANGUAGES,
                websocket_connector(config.gemini_api_key),
                MIN_UTTERANCE_MS,
            )
            if (config.gemini_api_key and config.live_voice_available)
            else None
        )
        # The utterance being recorded (button held). Cleared on release, so the next press can
        # start while the previous transcript is still being finalized.
        self._utterance: VoiceUtterance | None = None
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
            self._esc_watcher = GlobalEscWatcher(on_kill=self.trigger_stop, on_armed=self._esc_armed_changed)
            await self._esc_watcher.start()

    async def shutdown(self) -> None:
        self.trigger_stop()
        all_tasks: list[asyncio.Task[Any]] = []
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            all_tasks.append(self._stream_task)
        for t in list(self._active_tasks) + list(self._bg_tasks):
            if not t.done():
                t.cancel()
                all_tasks.append(t)
        self._utterance = None
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)

        if self._esc_watcher:
            await self._esc_watcher.stop()
            self._esc_watcher = None
        if self._native_stream:
            await self._native_stream.stop()
            self._native_stream = None
        if self.transcriber:
            await self.transcriber.close()
        if self.direct_input:
            await self.direct_input.close()
        if self.daemon:
            await self.daemon.close()
        await self.decider.close()
        await self.planner.close()
        await close_cdp_client()

    async def _report_direct_error(self, exc: DirectInputError) -> None:
        await self.broadcast("assistant_say", {"text": f"Doğrudan kontrol: {exc}", "audio_b64": None})

    async def submit_direct(self, event: DirectEvent) -> str | None:
        """Queue one direct input event; returns why it was refused, or None."""
        if self.direct_input is None:
            return "Doğrudan kontrol için Mac yardımcı programı (airtap-mac) gerekiyor."
        # A release always goes through: refusing it after a switch to dry run would keep the button held.
        is_release = isinstance(event, DirectPointer) and event.phase == "release"
        if (self.executor.dry_run or self.inspector.demo_mode) and not is_release:
            return "Prova modunda doğrudan kontrol kapalı."
        self.direct_input.submit(event)
        return None

    def _close_zombie_ws(self, ws: WebSocket, code: int = 1013) -> None:
        async def _closer() -> None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(code=code), timeout=1.0)

        self._spawn_bg(_closer())

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        # Keep global order: cursor moves queued before this event go out first, so e.g.
        # run_finished never overtakes the last click ripple.
        if event_type != "agent_cursor" and self._cursor_queue:
            await self._drain_cursor_queue()
        message = WSEnvelope(type=event_type, payload=payload).model_dump_json()
        if event_type not in _UNLOGGED_EVENTS and not (event_type == "user_heard" and not payload.get("final")):
            logger.info("event", extra={"event": event_type, "payload": message[:_LOGGED_PAYLOAD_CHARS]})
        await self._send_to(list(self.control_clients), message)

    async def tell(self, ws: WebSocket, event_type: str, payload: dict[str, Any]) -> None:
        """Send one event to one control client (e.g. the phone that is talking)."""
        await self._send_to([ws], WSEnvelope(type=event_type, payload=payload).model_dump_json())

    def planner_payload(self) -> dict[str, object]:
        """The running planner, as `hello` and `planner_changed` carry it."""
        return {
            "planner_choice": current_choice_id(self.planner_choices, self.config.planner_spec, self.config.effective_smart_planner_spec),
            "planner_model": self.config.planner_spec,
            "smart_planner_model": self.config.effective_smart_planner_spec,
        }

    async def set_planner(self, ws: WebSocket, choice_id: str) -> None:
        """Switch every following planning call to the chosen model; a run in flight picks it up on its next turn."""
        choice = find_choice(self.planner_choices, choice_id)
        if choice is None:
            await self.tell(
                ws,
                "assistant_say",
                {"text": f"Bu Mac'te '{choice_id}' modeli kullanılamıyor.", "audio_b64": None},
            )
            return
        # The planner and orchestrator share this config object and read the specs per call.
        self.config.planner_spec = choice.fast_spec
        self.config.smart_planner_spec = choice.smart_spec
        logger.info("planner changed", extra={"choice": choice.id, "fast": choice.fast_spec, "smart": choice.smart_spec})
        await self.broadcast("planner_changed", self.planner_payload())

    async def _send_to(self, targets: list[WebSocket], message: str) -> None:
        if not targets:
            return
        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_text(message), timeout=2.0) for ws in targets),
            return_exceptions=True,
        )
        for ws, res in zip(targets, results, strict=True):
            if isinstance(res, Exception):
                # A stalled or closed socket: drop it so it never blocks the next event.
                logger.info("dropping unresponsive control client", extra={"error": repr(res)})
                self.control_clients.discard(ws)
                self._client_touches.pop(ws, None)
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
        # The broadcast is inside the try: a STOP that cancels the run while it is being sent must still
        # remove the approval, or it stays pending for ever and voice "dur" / "iptal" stops working.
        try:
            await self.broadcast("approval_required", req.model_dump())
            if not self.control_clients:  # the only phone was dropped while the request went out
                return False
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

    def release_direct_press(self) -> None:
        """Let go of a mouse button the phone pressed and never released (see DirectInput.release_open_press)."""
        if self.direct_input is not None and self.direct_input.release_open_press():
            logger.info("released a held direct-control button")

    def _esc_armed_changed(self, armed: bool) -> None:
        """Tell every phone at once when the double-Esc kill switch comes or goes (hello carries `esc_armed`)."""
        log = logger.info if armed else logger.warning
        log("double-Esc kill switch armed" if armed else "double-Esc kill switch disarmed")
        self._spawn_bg(self.broadcast("hello", self.hello_payload()))

    def set_run_mode(self, dry_run: bool, yolo: bool) -> None:
        """Switch dry run / YOLO. Going from live to dry run stops the running goal: its plan froze "live" when it
        started, so it would keep posting input while the phone shows dry run."""
        was_live = not self.executor.dry_run
        self.config.dry_run = dry_run
        self.executor.dry_run = dry_run or self.inspector.demo_mode
        eff_yolo = yolo and (not self.executor.dry_run) and (not self.inspector.demo_mode)
        self.config.yolo_mode = eff_yolo
        self.executor.yolo_mode = eff_yolo
        if was_live and self.executor.dry_run:
            self.trigger_stop()

    def trigger_stop(self) -> None:
        self.release_direct_press()
        if self.direct_input is not None and (dropped := self.direct_input.drop_queued_typing()):
            logger.info("STOP dropped queued direct typing", extra={"dropped": dropped})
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

    # Push-to-talk. Ordering comes from the phone's single websocket (TCP), and one phone owns
    # the recording at a time, so no utterance id is needed on the wire.

    async def voice_start(self, ws: WebSocket) -> None:
        current = self._utterance
        if current is not None and current.owner is ws:
            return
        if current is not None:
            await self.tell(ws, "voice_state", {"state": "error", "detail": "Başka bir cihaz şu an konuşuyor."})
            return
        if self.transcriber is None:
            await self.tell(
                ws,
                "voice_state",
                {"state": "error", "detail": "Sesli komut için GEMINI_API_KEY gerekli (demo modunda kapalı)."},
            )
            return
        utterance = VoiceUtterance(owner=ws, chunks=asyncio.Queue(), audio_ms=0.0, abandoned=False)
        self._utterance = utterance
        # Starts the (lazy) session connect and AX snapshot pre-warm now, while the user is still holding the button.
        self._spawn_bg(self.orchestrator.prewarm_snapshot())
        self._spawn_bg(self._run_utterance(self.transcriber, utterance))

    async def voice_chunk(self, ws: WebSocket, pcm_b64: str) -> None:
        utterance = self._utterance
        # Audio outside an utterance (after release, past the cap, or another phone's) is dropped.
        if utterance is None or utterance.owner is not ws or not pcm_b64:
            return
        utterance.chunks.put_nowait(pcm_b64)
        utterance.audio_ms += pcm_b64_ms(pcm_b64, SAMPLE_RATE)
        if utterance.audio_ms > _MAX_UTTERANCE_MS:
            self.voice_end(ws)
            await self.tell(ws, "voice_state", {"state": "error", "detail": "Konuşma 60 sn sınırına ulaştı."})

    def voice_end(self, ws: WebSocket) -> None:
        utterance = self._utterance
        if utterance is None or utterance.owner is not ws:
            return
        utterance.chunks.put_nowait(None)
        self._utterance = None

    def voice_drop(self, ws: WebSocket) -> None:
        """The phone went away mid-hold: launch nothing from half a sentence."""
        utterance = self._utterance
        if utterance is None or utterance.owner is not ws:
            return
        self._utterance = None
        utterance.abandoned = True
        utterance.chunks.put_nowait(None)

    async def _run_utterance(self, transcriber: LiveTranscriber, utterance: VoiceUtterance) -> None:
        async def audio() -> AsyncIterator[str]:
            while (chunk := await utterance.chunks.get()) is not None:
                yield chunk

        async def partial(text: str) -> None:
            if text:
                await self.broadcast("user_heard", {"text": text, "final": False})

        try:
            text = await transcriber.transcribe(audio(), partial)
        except TranscribeError as exc:
            logger.warning("voice transcription failed", extra={"error": str(exc)})
            await self.tell(utterance.owner, "voice_state", {"state": "error", "detail": f"Ses yazıya dökülemedi: {exc}"})
            return
        if utterance.abandoned:
            return
        if not text:
            await self.tell(
                utterance.owner,
                "voice_state",
                {"state": "error", "detail": "Ses algılanmadı — mikrofonu basılı tutup konuş."},
            )
            return
        await self.broadcast("user_heard", {"text": text, "final": True})
        await self.handle_heard_text(text, utterance.owner)

    async def handle_heard_text(self, text: str, owner: WebSocket) -> None:
        """A finished utterance: a cancel phrase stops the run (and denies a waiting approval), anything else is a goal."""
        if is_voice_cancel_phrase(text):
            self.trigger_stop()
            await self.broadcast("assistant_say", {"text": "Durduruldu.", "audio_b64": None})
            return
        self._overlay_note = f"Running: {text[:72]}"
        if not self.launch_command(text, self._get_fresh_touch(owner)):
            await self.tell(owner, "assistant_say", {"text": _BUSY_TEXT, "audio_b64": None})

    async def _broadcast_frame(self, frame_bytes: bytes, mime: str = "image/jpeg") -> None:
        self.screen.update_latest_frame(frame_bytes, mime)

        clients = list(self.stream_clients)
        if not clients:
            return
        now = time.monotonic()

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
        eff_fps = self.stream_fps()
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

    def stream_fps(self) -> int:
        return min(self.config.stream_fps, 12) if self.config.use_tunnel else self.config.stream_fps

    def profile_payload(self) -> dict[str, Any]:
        """The owner's profile as `profile` carries it."""
        return {"text": self.planner.user_profile, "max_chars": PROFILE_MAX_CHARS}

    def h264_fps(self) -> int:
        """The H.264 view's frame cap: its own setting, not the JPEG stream's (the phone's fps choice)."""
        return min(self.config.stream_h264_fps, 12) if self.config.use_tunnel else self.config.stream_h264_fps

    def can_stream_h264(self) -> bool:
        """The demo shows a rendered screen, so it never streams the real one as video."""
        return not self.config.demo_mode and has_native_binary()

    async def serve_h264(self, ws: WebSocket) -> int | None:
        """Stream H.264 to `ws` until it leaves (None) or must be closed (the close code)."""
        previous = self._h264_ws
        self._h264_ws = ws
        if previous is not None:
            self._close_zombie_ws(previous, code=CLOSE_REPLACED)
        fps = self.h264_fps()
        bitrate = self._h264_bitrate
        client = H264Client(
            ws,
            NativeH264Stream(fps=fps, max_width=self.config.stream_h264_max_width, bitrate=bitrate),
            MAX_LAG_S,
            START_GRACE_S,
            lambda jpeg: self.screen.update_latest_frame(jpeg, "image/jpeg"),
        )
        started = time.monotonic()
        try:
            close_code = await client.run()
        finally:
            # A stream another phone replaced says nothing about the new one's link: it leaves the bitrate alone.
            replaced = self._h264_ws is not ws
            if not replaced:
                self._h264_ws = None
        if not replaced:
            await self._heal_capture_after(close_code, client.summary.sent if client.summary is not None else 0)
            run_s = time.monotonic() - started
            peak_bps = client.summary.peak_mbit_per_s * 1e6 if client.summary is not None else 0.0
            self._h264_bitrate = bitrate_after_run(bitrate, self.config.stream_h264_bitrate, close_code, run_s, peak_bps)
            if self._h264_bitrate != bitrate:
                logger.warning(
                    "H.264 bitrate changed",
                    extra={"from_bps": bitrate, "to_bps": self._h264_bitrate, "close_code": close_code, "run_s": round(run_s, 1)},
                )
        return close_code

    async def _heal_capture_after(self, close_code: int | None, frames_sent: int) -> None:
        """Restart macOS's capture service when captures keep ending without a frame (see capture_service)."""
        if frames_sent > 0:
            self._silent_captures = 0
            return
        if not capture_was_silent(close_code, frames_sent):
            return
        self._silent_captures += 1
        now = time.monotonic()
        if not should_restart_capture_service(self._silent_captures, now - self._capture_restarted_at):
            return
        self._capture_restarted_at = now
        try:
            await asyncio.to_thread(restart_capture_service)
        except CaptureServiceError as exc:
            logger.error("could not restart the capture service", extra={"error": str(exc), "silent_captures": self._silent_captures})
            return
        logger.warning("restarted the capture service (replayd)", extra={"silent_captures": self._silent_captures})
        self._silent_captures = 0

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
            **self.planner_payload(),
            "planner_choices": [
                {"id": c.id, "provider": c.provider, "label": c.label, "detail": c.detail, "model": spec_model(c.fast_spec)}
                for c in self.planner_choices
            ],
            "planner_unavailable": [
                {
                    "id": u.choice.id,
                    "provider": u.choice.provider,
                    "label": u.choice.label,
                    "detail": u.choice.detail,
                    "model": spec_model(u.choice.fast_spec),
                    "reason": u.reason,
                }
                for u in self.planner_unavailable
            ],
        }


class ApprovalDecisionBody(BaseModel):
    approved: bool


def _extract_request_token(request: Request, query_token: str | None) -> str | None:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        bearer = auth_header[7:].strip()
        if bearer:
            return bearer
    return query_token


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

    @app.get("/backdrop-waves.jpg")
    async def phone_backdrop() -> Response:
        """The phone's wallpaper: a local file (git-ignored), so a checkout without it shows index.css's colours."""
        img = UI_DIST_DIR / "backdrop-waves.jpg"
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
    async def manifest(token: str | None = Query(default=None)) -> JSONResponse:
        """A Home Screen web app on iOS gets storage of its own, without the token Safari kept, so a
        valid token rides in its start URL (the icon then opens connected, with no address bar)."""
        valid = runtime.verify_token(token)
        return JSONResponse(
            content={
                "name": "Airtap",
                "short_name": "Airtap",
                "display": "standalone",
                "background_color": "#aa9d91",
                "theme_color": "#aa9d91",
                "start_url": f"/m?token={quote(runtime.config.pair_token)}" if valid else "/m",
                "scope": "/",
            },
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-store"},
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

    @app.post("/api/approvals/{approval_id}")
    async def api_resolve_approval(
        approval_id: str,
        body: ApprovalDecisionBody,
        request: Request,
        token: str | None = Query(default=None),
    ) -> JSONResponse:
        if not runtime.verify_token(_extract_request_token(request, token)):
            raise HTTPException(status_code=401, detail="Invalid token")
        if not runtime.resolve_approval(approval_id, body.approved):
            raise HTTPException(status_code=404, detail="Approval not found or already resolved")
        return JSONResponse({"ok": True, "approval_id": approval_id, "approved": body.approved})

    @app.websocket("/ws/stream")
    async def ws_stream(
        ws: WebSocket,
        token: str | None = Query(default=None),
        codec: str | None = Query(default=None),
    ) -> None:
        if not runtime.verify_token(token):
            await _reject(ws, 4401)
            return
        if not runtime.is_allowed_origin(ws.headers.get("origin")):
            await _reject(ws, 4403)
            return
        await ws.accept()
        if codec == "h264":
            if not runtime.can_stream_h264():
                await ws.close(code=CLOSE_UNSUPPORTED)
                return
            close_code = await runtime.serve_h264(ws)
            if close_code is not None:
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await ws.close(code=close_code)
            return
        if codec not in (None, "jpeg"):
            await ws.close(code=CLOSE_UNSUPPORTED)
            return
        # Registered inside the try: a client lost while its first frame is sent stays out of stream_clients,
        # which would otherwise keep the capture loop running for nobody.
        try:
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

    async def _answer_pointer_where(ws: WebSocket, direct_input: DirectInput) -> None:
        try:
            px, py = await direct_input.pointer_norm()
        except DirectInputError as exc:
            logger.warning("pointer position unavailable", extra={"reason": str(exc)})
            return
        await runtime.tell(ws, "pointer_at", {"x_norm": px, "y_norm": py})

    @app.websocket("/ws/control")
    async def ws_control(ws: WebSocket, token: str | None = Query(default=None)) -> None:
        if not runtime.verify_token(token):
            await _reject(ws, 4401)
            return
        if not runtime.is_allowed_origin(ws.headers.get("origin")):
            await _reject(ws, 4403)
            return
        await ws.accept()
        # Registered inside the try: a phone lost during the hello must not stay counted, or approvals wait
        # for a client that is gone.
        try:
            runtime.control_clients.add(ws)
            await ws.send_text(WSEnvelope(type="hello", payload=runtime.hello_payload()).model_dump_json())
            runtime._spawn_bg(runtime.broadcast("clients_changed", {"connected_clients": len(runtime.control_clients)}))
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
                            runtime.set_run_mode(want_dry, want_yolo)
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
                            await runtime.tell(ws, "assistant_say", {"text": _BUSY_TEXT, "audio_b64": None})

                elif etype == "set_planner":
                    await runtime.set_planner(ws, str(payload.get("choice", "")))

                elif etype == "voice_start":
                    await runtime.voice_start(ws)

                elif etype == "audio_chunk":
                    await runtime.voice_chunk(ws, str(payload.get("pcm_b64", "")))

                elif etype == "audio_end":
                    runtime.voice_end(ws)

                elif etype == "profile_get":
                    await ws.send_text(WSEnvelope(type="profile", payload=runtime.profile_payload()).model_dump_json())

                elif etype == "profile_set":
                    text = payload.get("text")
                    if not isinstance(text, str):
                        await ws.send_text(WSEnvelope(type="profile_error", payload={"message": "text must be a string"}).model_dump_json())
                        continue
                    try:
                        runtime.planner.user_profile = await asyncio.to_thread(runtime.profile_store.save, text)
                    except ProfileError as exc:
                        await ws.send_text(WSEnvelope(type="profile_error", payload={"message": str(exc)}).model_dump_json())
                        continue
                    await ws.send_text(WSEnvelope(type="profile", payload=runtime.profile_payload()).model_dump_json())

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

                elif etype == "pointer_where":
                    # Answered in the background: the daemon call waits behind a running agent step, and STOP
                    # must still be read meanwhile.
                    if runtime.direct_input is not None:
                        runtime._spawn_bg(_answer_pointer_where(ws, runtime.direct_input))

                elif etype in _DIRECT_MODELS:
                    try:
                        direct: DirectEvent = _DIRECT_MODELS[etype].model_validate(payload)
                    except ValidationError as exc:
                        logger.warning("direct input rejected", extra={"type": etype, "errors": exc.errors()})
                        continue
                    refused = await runtime.submit_direct(direct)
                    if refused is not None:
                        await ws.send_text(WSEnvelope(type="assistant_say", payload={"text": refused, "audio_b64": None}).model_dump_json())

                elif etype == "key_direct":
                    key_name = str(payload.get("key", "")).strip()
                    if key_name:
                        from airtap.models import MacroStep

                        key_step = MacroStep(op="key", name=key_name, risk=0)
                        key_dry = runtime.executor.dry_run or runtime.inspector.demo_mode

                        async def _do_key(s: MacroStep = key_step, dry: bool = key_dry) -> None:
                            await runtime.executor._run_single_step(s, None, asyncio.Event(), run_dry=dry)

                        runtime._spawn_bg(_do_key())

        except WebSocketDisconnect:
            pass
        finally:
            runtime.control_clients.discard(ws)
            runtime.release_direct_press()
            runtime._client_touches.pop(ws, None)
            runtime.voice_drop(ws)
            runtime._spawn_bg(runtime.broadcast("clients_changed", {"connected_clients": len(runtime.control_clients)}))

    return app


# Direct control messages, all fed to the daemon in order through one queue.
_DIRECT_MODELS: dict[str, type[DirectPointer] | type[DirectScroll] | type[DirectText] | type[DirectKeys]] = {
    "pointer_direct": DirectPointer,
    "scroll_direct": DirectScroll,
    "text_direct": DirectText,
    "keys_direct": DirectKeys,
}


async def _reject(ws: WebSocket, code: int) -> None:
    """Close a socket the server refuses with a code the page can read.

    A close before the handshake becomes an HTTP 403 and the browser sees only 1006, so a page holding an
    old token (the server restarted) retried forever instead of asking for the new link."""
    await ws.accept()
    await ws.close(code=code)


def _serve_ui(filename: str, runtime: AirtapRuntime, token: str | None) -> HTMLResponse:
    dist_path = UI_DIST_DIR / filename
    path = dist_path if dist_path.is_file() else (UI_DIR / filename)
    if not path.is_file():
        return HTMLResponse("<h1>Airtap UI not built yet</h1>", status_code=500)
    html = path.read_text(encoding="utf-8")
    # The page gets the server's own token, never the request's text: nothing a visitor sends is echoed into HTML.
    safe_token = runtime.config.pair_token if runtime.verify_token(token) else ""
    html = html.replace("__AIRTAP_TOKEN__", safe_token)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
