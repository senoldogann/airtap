"""Push-to-talk speech-to-text over a Gemini Live transcription model.

The phone holds the mic button: ``voice_start`` opens an utterance, ``audio_chunk``s stream
16 kHz PCM, ``audio_end`` closes it. Automatic activity detection is off, so the end of the
utterance is the button release (``activityEnd``), not a silence timer. The final transcript
goes straight to the planner; nothing is spoken back and no screen frame leaves the Mac.

One session is reused across utterances and opened lazily on the first press, which hides
the ~300 ms connect behind the time the user holds the button. The server closes idle
sessions (seen after ~60 s), so every chunk of the current utterance is kept: when the
session turns out to be closed, the transcriber reconnects once and replays the utterance.

See docs/decisions/0001-voice-push-to-talk-transcribe.md for the measurements.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Protocol

import websockets
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from websockets.exceptions import ConnectionClosed, WebSocketException

logger = logging.getLogger("airtap.transcribe")

LIVE_WS_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
TRANSCRIBE_LANGUAGES = ("tr-TR", "en-US")
SAMPLE_RATE = 16000
CONNECT_TIMEOUT_S = 5.0
# p95 from release to final transcript is ~340 ms; past this the session is treated as stuck.
FINAL_TIMEOUT_S = 3.0
# Shorter holds are accidental taps: nothing is transcribed or launched.
MIN_UTTERANCE_MS = 250
CONNECT_ATTEMPTS = 2
RETRY_BACKOFF_S = 0.2


class TranscribeError(Exception):
    """The utterance could not be transcribed; the message says why and what was sent."""


class LiveSocket(Protocol):
    """The part of a websockets client connection the transcriber uses."""

    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...

    async def close(self) -> None: ...


Connector = Callable[[], Awaitable[LiveSocket]]
PartialCallback = Callable[[str], Awaitable[None]]


class _Transcription(BaseModel):
    text: str = ""


class _ServerContent(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    input_transcription: _Transcription | None = Field(default=None, alias="inputTranscription")
    interim_input_transcription: _Transcription | None = Field(default=None, alias="interimInputTranscription")
    generation_complete: bool = Field(default=False, alias="generationComplete")
    turn_complete: bool = Field(default=False, alias="turnComplete")


class _SetupComplete(BaseModel):
    pass


class LiveServerMessage(BaseModel):
    """The fields of a Live API server message that transcription needs."""

    model_config = ConfigDict(populate_by_name=True)

    setup_complete: _SetupComplete | None = Field(default=None, alias="setupComplete")
    server_content: _ServerContent | None = Field(default=None, alias="serverContent")


def setup_frame(model: str, languages: tuple[str, ...]) -> str:
    """Setup for a transcription-only session with manual (push-to-talk) activity."""
    return json.dumps(
        {
            "setup": {
                "model": f"models/{model}",
                "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
                "inputAudioTranscription": {"languageCodes": list(languages)},
            }
        }
    )


def activity_start_frame() -> str:
    return json.dumps({"realtimeInput": {"activityStart": {}}})


def activity_end_frame() -> str:
    return json.dumps({"realtimeInput": {"activityEnd": {}}})


def audio_frame(pcm_b64: str, sample_rate: int) -> str:
    return json.dumps({"realtimeInput": {"audio": {"mimeType": f"audio/pcm;rate={sample_rate}", "data": pcm_b64}}})


def parse_server_message(raw: str | bytes) -> LiveServerMessage:
    try:
        return LiveServerMessage.model_validate_json(raw)
    except ValidationError as exc:
        raise TranscribeError(f"unexpected Live server message: {str(raw)[:300]}") from exc


def pcm_b64_ms(pcm_b64: str, sample_rate: int) -> float:
    """Duration of base64 16-bit mono PCM, without decoding it."""
    padding = pcm_b64[-2:].count("=")
    n_bytes = len(pcm_b64) * 3 // 4 - padding
    return n_bytes / 2 / sample_rate * 1000.0


def is_turn_end(msg: LiveServerMessage) -> bool:
    content = msg.server_content
    return content is not None and (content.generation_complete or content.turn_complete)


def final_text(msg: LiveServerMessage) -> str:
    content = msg.server_content
    if content is None or content.input_transcription is None:
        return ""
    return content.input_transcription.text


def interim_text(msg: LiveServerMessage) -> str:
    content = msg.server_content
    if content is None or content.interim_input_transcription is None:
        return ""
    return content.interim_input_transcription.text


def websocket_connector(api_key: str) -> Connector:
    """Opens a real Live API websocket; the key travels only in the request header."""

    async def _connect() -> LiveSocket:
        return await websockets.connect(
            LIVE_WS_URL,
            additional_headers={"x-goog-api-key": api_key},
            open_timeout=CONNECT_TIMEOUT_S,
            max_size=4 * 1024 * 1024,
        )

    return _connect


class LiveTranscriber:
    """Adapter to the Live transcription session; one utterance at a time, in arrival order."""

    def __init__(self, model: str, languages: tuple[str, ...], connect: Connector, min_utterance_ms: float) -> None:
        self.model = model
        self.languages = languages
        self._connect = connect
        self._min_utterance_ms = min_utterance_ms
        self._socket: LiveSocket | None = None
        # Utterances queue up behind each other: a new press during the previous transcript's
        # last ~300 ms buffers its audio instead of being refused.
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._drop_socket()

    async def transcribe(self, audio: AsyncIterator[str], on_partial: PartialCallback) -> str:
        """Streams one utterance's base64 PCM chunks; returns its final transcript.

        Returns "" for a hold shorter than ``min_utterance_ms``. Raises TranscribeError when the
        session cannot be opened or no final transcript arrives in time.

        Invariant: a kept session has no open activity and no turn still to come. Every way out
        of an utterance other than a clean final transcript drops the session.
        """
        async with self._lock:
            sent: list[str] = []
            for attempt in range(1, CONNECT_ATTEMPTS + 1):
                try:
                    return await self._attempt(audio, sent, on_partial)
                except TranscribeError:
                    await self._drop_socket()
                    raise
                except (WebSocketException, OSError, TimeoutError) as exc:
                    await self._drop_socket()
                    logger.warning(
                        "transcribe session failed",
                        extra={"attempt": attempt, "model": self.model, "chunks": len(sent), "error": repr(exc)},
                    )
                    if attempt == CONNECT_ATTEMPTS:
                        raise TranscribeError(
                            f"Live transcription failed after {attempt} attempts (model={self.model}, chunks={len(sent)}): {exc!r}"
                        ) from exc
                    await asyncio.sleep(RETRY_BACKOFF_S * attempt)
            raise AssertionError("unreachable")

    async def _attempt(self, audio: AsyncIterator[str], sent: list[str], on_partial: PartialCallback) -> str:
        ws = await self._session()
        await ws.send(activity_start_frame())
        for chunk in sent:  # replay what an earlier, dead session already got
            await ws.send(audio_frame(chunk, SAMPLE_RATE))
        released = asyncio.Event()
        receiver = asyncio.create_task(self._receive(ws, released, on_partial))
        try:
            async for chunk in audio:
                sent.append(chunk)
                await ws.send(audio_frame(chunk, SAMPLE_RATE))
                if receiver.done():
                    break  # the session died while the user is still talking
            if receiver.done():
                return receiver.result()  # re-raises the receiver's error
            if sum(pcm_b64_ms(c, SAMPLE_RATE) for c in sent) < self._min_utterance_ms:
                # The session already holds an open activity: start fresh next time.
                receiver.cancel()
                await self._drop_socket()
                return ""
            await ws.send(activity_end_frame())
            released.set()
            released_at = time.monotonic()
            try:
                text = await asyncio.wait_for(asyncio.shield(receiver), FINAL_TIMEOUT_S)
            except TimeoutError as exc:
                # A late final would land in the next utterance; never reuse this session.
                await self._drop_socket()
                raise TranscribeError(
                    f"no final transcript {FINAL_TIMEOUT_S:.0f} s after release (model={self.model}, chunks={len(sent)})"
                ) from exc
            logger.info(
                "utterance transcribed",
                extra={"final_ms": round((time.monotonic() - released_at) * 1000), "chunks": len(sent)},
            )
            return text
        finally:
            if not receiver.done():
                receiver.cancel()

    async def _receive(self, ws: LiveSocket, released: asyncio.Event, on_partial: PartialCallback) -> str:
        parts: list[str] = []
        while True:
            msg = parse_server_message(await ws.recv())
            interim = interim_text(msg)
            if interim:
                await on_partial(interim.strip())
            final = final_text(msg)
            if final:
                parts.append(final)
            # With manual activity the model ends a turn only after activityEnd; the guard keeps
            # a premature end from cutting off a user who is still holding the button.
            if is_turn_end(msg) and released.is_set():
                return "".join(parts).strip()

    async def _session(self) -> LiveSocket:
        if self._socket is not None:
            return self._socket
        ws = await self._connect()
        try:
            await ws.send(setup_frame(self.model, self.languages))
            first = parse_server_message(await asyncio.wait_for(ws.recv(), CONNECT_TIMEOUT_S))
        except BaseException:
            await ws.close()
            raise
        if first.setup_complete is None:
            await ws.close()
            raise TranscribeError(f"Live setup refused (model={self.model}): {first.model_dump_json()[:300]}")
        self._socket = ws
        return ws

    async def _drop_socket(self) -> None:
        ws = self._socket
        self._socket = None
        if ws is not None:
            try:
                await ws.close()
            except (ConnectionClosed, OSError) as exc:
                logger.debug("closing a dead transcribe session", extra={"error": repr(exc)})
