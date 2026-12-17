"""Law 4: Bulletproof Gemini Live API Streaming Voice & Tool-Calling Bridge.

v0.4 Hardening:
- WebSocket keepalive (`ping_interval=20, ping_timeout=20, max_queue=None`)
- Natural VAD tuning (`START_SENSITIVITY_LOW`, `END_SENSITIVITY_LOW`, `prefixPaddingMs=250`, `silenceDurationMs=750`)
- Ordered bounded outbound send queue + `_tool_call_in_flight` guard (eliminates 1008 Policy Violation races!)
- Decoupled bounded output dispatch queue so slow phone sockets NEVER block `_recv_loop` keepalive pings
- Persistent `reconnect()` preserving `_resume_handle` + proactive reconnect on `goAway`
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import websockets

from airtap.config import GEMINI_LIVE_MODEL

logger = logging.getLogger("airtap.live")

LIVE_WS_BASE = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"

GoalCallback = Callable[[str], Awaitable[dict[str, Any]]]
AudioOutCallback = Callable[[str, str | None], Awaitable[None]]
EventCallback = Callable[[], Awaitable[None]]
CaptionCallback = Callable[[str], Awaitable[None]]
StateCallback = Callable[[str, str], Awaitable[None]]


class GeminiLiveBridge:
    """Manages a persistent, self-healing realtime WebSocket session to Gemini Live API."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = GEMINI_LIVE_MODEL,
        on_dispatch_goal: GoalCallback,
        on_assistant_output: AudioOutCallback,
        on_interrupted: EventCallback | None = None,
        on_user_heard: CaptionCallback | None = None,
        on_state_change: StateCallback | None = None,
    ):
        self.api_key = api_key
        self.model = model
        self.on_dispatch_goal = on_dispatch_goal
        self.on_assistant_output = on_assistant_output
        self.on_interrupted = on_interrupted
        self.on_user_heard = on_user_heard
        self.on_state_change = on_state_change

        self._ws: Any = None
        self._recv_task: asyncio.Task[None] | None = None
        self._send_task: asyncio.Task[None] | None = None
        self._out_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None

        self._send_q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=48)
        self._out_q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=96)
        self._setup_event = asyncio.Event()
        self._connect_lock = asyncio.Lock()
        self._connect_generation = 0

        self._connected = False
        self._closed = False
        self._resume_handle: str | None = None
        self._needs_reconnect = False
        self._tool_call_in_flight = False
        self._out_transcript_buf: list[str] = []

    @property
    def connected(self) -> bool:
        return self._connected and not self._needs_reconnect

    @property
    def resume_handle(self) -> str | None:
        return self._resume_handle

    async def _emit_state(self, state: str, detail: str = "") -> None:
        if self.on_state_change is not None:
            with contextlib.suppress(Exception):
                await self.on_state_change(state, detail)

    def _clear_queue(self, q: asyncio.Queue[Any]) -> None:
        while not q.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()

    def _enqueue_send(self, kind: str, payload: dict[str, Any]) -> None:
        if self._send_q.full():
            # Drop oldest realtime audio/video frame to keep voice ultra-low-latency
            with contextlib.suppress(asyncio.QueueEmpty):
                self._send_q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._send_q.put_nowait((kind, payload))

    def _enqueue_out(self, kind: str, data: Any) -> None:
        if self._out_q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._out_q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._out_q.put_nowait((kind, data))

    def _build_setup_msg(self) -> dict[str, Any]:
        resumption: dict[str, Any] = {"handle": self._resume_handle} if self._resume_handle else {}
        return {
            "setup": {
                "model": f"models/{self.model}",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                },
                "realtimeInputConfig": {
                    "automaticActivityDetection": {
                        "disabled": False,
                        "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
                        "endOfSpeechSensitivity": "END_SENSITIVITY_LOW",
                        "prefixPaddingMs": 250,
                        "silenceDurationMs": 750,
                    }
                },
                "contextWindowCompression": {"slidingWindow": {}},
                "sessionResumption": resumption,
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "systemInstruction": {
                    "parts": [
                        {
                            "text": (
                                "You are Airtap, a silent-by-default voice controller for the user's Mac. "
                                "STRICT RULES:\n"
                                "1. NEVER greet ('Selam', 'Merhaba', 'Hello') or initiate speech on silence, breathing, background noise, or unclear fragments. Stay completely silent unless the user clearly speaks a request or question.\n"
                                "2. EAGER ACTION: The moment you understand an actionable desktop intent—including open-ended tasks like finding an app, drawing, browsing, or coding—IMMEDIATELY call dispatch_goal(goal) with the user's complete request.\n"
                                "3. Keep replies ultra-brief (1-5 words max in the user's language, e.g. 'Açıyorum' or 'Tamam'). Never ramble."
                            )
                        }
                    ]
                },
                "tools": [
                    {
                        "functionDeclarations": [
                            {
                                "name": "dispatch_goal",
                                "behavior": "NON_BLOCKING",
                                "description": "Execute a desktop action or multi-step visual/drawing/app workflow on the user's computer.",
                                "parameters": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "goal": {
                                            "type": "STRING",
                                            "description": "Concise actionable desktop goal preserving the user's full intent.",
                                        }
                                    },
                                    "required": ["goal"],
                                },
                            }
                        ]
                    }
                ],
            }
        }

    async def _teardown_transport(self) -> None:
        self._connected = False
        self._tool_call_in_flight = False
        self._setup_event.set()
        current = asyncio.current_task()
        for attr in ("_send_task", "_recv_task", "_out_task"):
            task = getattr(self, attr)
            if task is not None and task is not current:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if task is not current:
                setattr(self, attr, None)
        if self._ws is not None:
            ws = self._ws
            self._ws = None
            with contextlib.suppress(Exception):
                await ws.close()

    async def connect(self) -> None:
        async with self._connect_lock:
            if self._connected and not self._needs_reconnect:
                return
            await self._connect_locked()

    async def _connect_locked(self) -> None:
        """Open a fresh session. Caller holds ``_connect_lock``."""
        self._closed = False
        # Always tear down: a failed send may have cleared _ws while old reader /
        # dispatcher tasks are still alive and would race the new ones on _out_q.
        await self._teardown_transport()
        self._connect_generation += 1

        self._clear_queue(self._send_q)
        self._clear_queue(self._out_q)
        self._setup_event.clear()
        self._needs_reconnect = False
        self._tool_call_in_flight = False

        self._ws = await websockets.connect(
            LIVE_WS_BASE,
            additional_headers={"x-goog-api-key": self.api_key},
            open_timeout=10.0,
            ping_interval=20,
            ping_timeout=20,
            max_queue=None,
            max_size=4 * 1024 * 1024,
        )

        await self._ws.send(json.dumps(self._build_setup_msg()))
        self._recv_task = asyncio.create_task(self._recv_loop())
        self._out_task = asyncio.create_task(self._out_dispatch_loop())

        try:
            await asyncio.wait_for(self._setup_event.wait(), timeout=10.0)
            self._connected = True
            self._send_task = asyncio.create_task(self._send_loop())
            await self._emit_state("connected", "")
        except Exception:
            await self._teardown_transport()
            raise

    async def reconnect(self) -> None:
        """Reconnect cleanly while preserving `self._resume_handle`."""
        if self._closed:
            return
        generation = self._connect_generation
        async with self._connect_lock:
            # goAway and a dropped-audio path can both ask for a reconnect at once; the
            # second caller must not tear down the session the first one just opened.
            if self._connect_generation != generation and self._connected:
                return
            await self._emit_state("reconnecting", "Ses oturumu yenileniyor")
            self._needs_reconnect = True
            await self._connect_locked()

    async def _send_raw_now(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(payload))
        except Exception as exc:
            logger.warning("Gemini Live send failed: %s", exc)
            self._connected = False
            self._needs_reconnect = True
            with contextlib.suppress(Exception):
                await ws.close()
            if self._ws is ws:
                self._ws = None

    async def _send_loop(self) -> None:
        try:
            while self._connected and self._ws is not None:
                kind, payload = await self._send_q.get()
                if not self._connected or self._ws is None:
                    break
                # Strictly pause realtimeInput while toolCall -> toolResponse is in flight (prevents 1008!)
                if self._tool_call_in_flight and kind in ("audio", "video", "audio_end"):
                    continue
                await self._send_raw_now(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Gemini Live send loop exited: %s", exc)

    async def _send_json(self, payload: dict[str, Any], *, kind: str = "control") -> None:
        if not self._connected or self._ws is None:
            return
        if self._tool_call_in_flight and kind in ("audio", "video", "audio_end"):
            return
        # Direct send fallback when send loop is not running (e.g. unit tests injecting mock _ws)
        if self._send_task is None or self._send_task.done():
            await self._send_raw_now(payload)
            return
        self._enqueue_send(kind, payload)

    async def send_audio_pcm(self, pcm_b64: str, sample_rate: int = 16000) -> None:
        await self._send_json(
            {
                "realtimeInput": {
                    "audio": {
                        "mimeType": f"audio/pcm;rate={sample_rate}",
                        "data": pcm_b64,
                    }
                }
            },
            kind="audio",
        )

    async def send_audio_end(self) -> None:
        """Signal end of user speech stream (called when mic turns off)."""
        await self._send_json({"realtimeInput": {"audioStreamEnd": True}}, kind="audio_end")

    async def send_screen_frame(self, img_b64: str, mime_type: str = "image/jpeg") -> None:
        await self._send_json(
            {
                "realtimeInput": {
                    "video": {
                        "mimeType": mime_type,
                        "data": img_b64,
                    }
                }
            },
            kind="video",
        )

    async def send_run_status(self, text: str) -> None:
        if not text.strip():
            return
        await self._send_json({"realtimeInput": {"text": text.strip()}}, kind="text")

    async def _out_dispatch_loop(self) -> None:
        """Decouples phone WebSocket I/O from Gemini's `_recv_loop` so pings never starve."""
        try:
            while True:
                kind, data = await self._out_q.get()
                try:
                    if kind == "interrupted":
                        if self.on_interrupted is not None:
                            await self.on_interrupted()
                    elif kind == "user_heard":
                        if self.on_user_heard is not None:
                            await self.on_user_heard(str(data))
                    elif kind == "assistant_out":
                        txt, audio_b64 = data
                        await self.on_assistant_output(txt, audio_b64)
                except Exception as exc:
                    logger.debug("Gemini Live output callback error: %s", exc)
        except asyncio.CancelledError:
            raise

    def _schedule_proactive_reconnect(self) -> None:
        if self._closed:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._proactive_reconnect())

    async def _proactive_reconnect(self) -> None:
        try:
            await self.reconnect()
        except Exception as exc:
            logger.warning("Proactive Gemini Live reconnect failed: %s", exc)
            await self._emit_state("error", str(exc))

    async def _recv_loop(self) -> None:
        ws = self._ws
        try:
            async for raw in ws:
                data = json.loads(raw)

                if "setupComplete" in data:
                    self._setup_event.set()
                    continue

                if "sessionResumptionUpdate" in data:
                    upd = data["sessionResumptionUpdate"]
                    if upd.get("resumable") and upd.get("newHandle"):
                        self._resume_handle = str(upd["newHandle"])

                if "goAway" in data:
                    logger.info("Gemini Live goAway received: %s — scheduling seamless reconnect", data["goAway"])
                    self._needs_reconnect = True
                    self._schedule_proactive_reconnect()

                tool_call = data.get("toolCall")
                if tool_call:
                    self._tool_call_in_flight = True
                    try:
                        responses = []
                        for fc in tool_call.get("functionCalls", []):
                            if fc.get("name") == "dispatch_goal":
                                goal = str(fc.get("args", {}).get("goal", "")).strip()
                                if goal:
                                    result = await self.on_dispatch_goal(goal)
                                else:
                                    result = {"status": "empty_goal"}
                                responses.append(
                                    {
                                        "id": fc.get("id"),
                                        "name": "dispatch_goal",
                                        "response": result,
                                    }
                                )
                        if responses and ws is not None:
                            await ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))
                    finally:
                        self._tool_call_in_flight = False

                server_content = data.get("serverContent")
                if server_content:
                    if server_content.get("interrupted"):
                        self._out_transcript_buf.clear()
                        self._clear_queue(self._out_q)
                        self._enqueue_out("interrupted", None)

                    in_tr = server_content.get("inputTranscription", {}).get("text")
                    if in_tr:
                        self._enqueue_out("user_heard", str(in_tr))

                    out_tr = server_content.get("outputTranscription", {}).get("text")
                    if out_tr:
                        self._out_transcript_buf.append(str(out_tr))
                        self._enqueue_out("assistant_out", ("".join(self._out_transcript_buf), None))

                    if "modelTurn" in server_content:
                        for part in server_content["modelTurn"].get("parts", []):
                            txt = part.get("text")
                            inline = part.get("inlineData") or part.get("inline_data") or {}
                            mime_val = str(inline.get("mimeType") or inline.get("mime_type") or "")
                            audio_b64 = inline.get("data") if mime_val.startswith("audio/") else None
                            if txt or audio_b64:
                                self._enqueue_out("assistant_out", (txt or "", audio_b64))

                    if server_content.get("turnComplete"):
                        self._out_transcript_buf.clear()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Gemini Live receive loop closed: %s", exc)
        finally:
            if self._ws is ws:
                self._connected = False
                if not self._closed:
                    self._needs_reconnect = True

    async def close(self) -> None:
        self._closed = True
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reconnect_task
            self._reconnect_task = None
        await self._teardown_transport()
