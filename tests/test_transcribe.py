"""Push-to-talk transcription: the Live adapter on a fake socket, and the server's voice flow."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import WebSocket
from websockets.exceptions import ConnectionClosedError

from airtap.config import AirtapConfig
from airtap.engine import transcribe
from airtap.engine.transcribe import LiveSocket, LiveTranscriber, TranscribeError
from airtap.models import ApprovalRequest, TouchPoint
from airtap.server.app import _BUSY_TEXT, AirtapRuntime

JsonFrame = dict[str, dict[str, dict[str, str | bool | dict[str, str]]]]


def pcm(ms: int) -> str:
    return base64.b64encode(b"\x00\x00" * (16 * ms)).decode()


class FakeLive:
    """Answers like the transcription model: setupComplete, interim per chunk, final on activityEnd."""

    def __init__(self, transcript: str, fail_after_sends: int | None, answer_final: bool) -> None:
        self.transcript = transcript
        self.fail_after_sends = fail_after_sends
        self.answer_final = answer_final
        self.sent: list[JsonFrame] = []
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def send(self, message: str) -> None:
        if self.fail_after_sends is not None and len(self.sent) >= self.fail_after_sends:
            raise ConnectionClosedError(None, None)
        frame: JsonFrame = json.loads(message)
        self.sent.append(frame)
        realtime = frame.get("realtimeInput", {})
        if "setup" in frame:
            self.inbox.put_nowait(json.dumps({"setupComplete": {}}))
        elif "activityStart" in realtime:
            self.inbox.put_nowait(json.dumps({"serverContent": {}, "voiceActivity": {"type": "ACTIVITY_START"}}))
        elif "audio" in realtime:
            self.inbox.put_nowait(json.dumps({"serverContent": {"interimInputTranscription": {"text": "Safari"}}}))
        elif "activityEnd" in realtime and self.answer_final:
            self.inbox.put_nowait(json.dumps({"serverContent": {"inputTranscription": {"text": self.transcript}}}))
            self.inbox.put_nowait(json.dumps({"serverContent": {"generationComplete": True}}))
            # The real server sends this after the turn ends; the next utterance reads it first.
            self.inbox.put_nowait(json.dumps({"serverContent": {}, "voiceActivity": {"type": "ACTIVITY_END"}}))

    async def recv(self) -> str:
        return await self.inbox.get()

    async def close(self) -> None:
        self.closed = True

    def kinds(self) -> list[str]:
        return [next(iter(f.get("realtimeInput", {"setup": {}}))) for f in self.sent]


class Connector:
    def __init__(self, sockets: list[FakeLive]) -> None:
        self.sockets = sockets
        self.opened = 0

    async def __call__(self) -> LiveSocket:
        sock = self.sockets[self.opened]
        self.opened += 1
        return sock


async def chunks(items: list[str]) -> AsyncIterator[str]:
    for item in items:
        yield item


async def no_partial(_text: str) -> None:
    return None


def transcriber(connect: Connector) -> LiveTranscriber:
    return LiveTranscriber("gemini-3.5-transcribe-live", ("tr-TR", "en-US"), connect, 250)


async def test_one_utterance_is_framed_in_order_and_returns_the_final_transcript() -> None:
    sock = FakeLive(" Safari'yi aç. ", None, True)
    partials: list[str] = []

    async def on_partial(text: str) -> None:
        partials.append(text)

    text = await transcriber(Connector([sock])).transcribe(chunks([pcm(200), pcm(200)]), on_partial)

    assert text == "Safari'yi aç."
    assert sock.kinds() == ["setup", "activityStart", "audio", "audio", "activityEnd"]
    setup = json.loads(transcribe.setup_frame("m", ("tr-TR", "en-US")))["setup"]
    assert setup["realtimeInputConfig"] == {"automaticActivityDetection": {"disabled": True}}
    assert setup["inputAudioTranscription"] == {"languageCodes": ["tr-TR", "en-US"]}
    assert partials == ["Safari", "Safari"]


async def test_session_is_reused_across_utterances() -> None:
    sock = FakeLive("Hesap makinesini aç.", None, True)
    connect = Connector([sock])
    t = transcriber(connect)
    await t.transcribe(chunks([pcm(400)]), no_partial)
    await t.transcribe(chunks([pcm(400)]), no_partial)
    assert connect.opened == 1
    assert sock.kinds().count("activityEnd") == 2


async def test_a_dead_session_is_replaced_and_the_whole_utterance_replayed() -> None:
    # Dies after setup + activityStart + one audio frame, like a server-side idle close.
    dead = FakeLive("", 3, True)
    fresh = FakeLive("Sayfayı aşağı kaydır.", None, True)
    first, second, third = pcm(200), pcm(200), pcm(200)

    text = await transcriber(Connector([dead, fresh])).transcribe(chunks([first, second, third]), no_partial)

    assert text == "Sayfayı aşağı kaydır."
    assert dead.closed
    audio = [f["realtimeInput"]["audio"] for f in fresh.sent if "audio" in f.get("realtimeInput", {})]
    assert [a["data"] for a in audio if isinstance(a, dict)] == [first, second, third]


async def test_a_short_tap_transcribes_nothing() -> None:
    sock = FakeLive("x", None, True)
    text = await transcriber(Connector([sock])).transcribe(chunks([pcm(120)]), no_partial)
    assert text == ""
    assert "activityEnd" not in sock.kinds()
    assert sock.closed  # its activity is still open; the next press starts a fresh session


async def test_no_final_transcript_raises_and_drops_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcribe, "FINAL_TIMEOUT_S", 0.05)
    sock = FakeLive("x", None, False)
    with pytest.raises(TranscribeError, match="no final transcript"):
        await transcriber(Connector([sock])).transcribe(chunks([pcm(400)]), no_partial)
    assert sock.closed


class Phone:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, str | bool | None]]] = []

    async def send_text(self, message: str) -> None:
        env = json.loads(message)
        self.events.append((env["type"], env["payload"]))

    def details(self, event_type: str) -> list[str]:
        return [str(p.get("detail") or p.get("text")) for t, p in self.events if t == event_type]

    @property
    def ws(self) -> WebSocket:
        """The runtime only calls send_text on a control client, which Phone provides."""
        return cast(WebSocket, self)


def voice_runtime(tmp_path: Path, sockets: list[FakeLive]) -> tuple[AirtapRuntime, list[str]]:
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True)
    cfg.data_dir = tmp_path
    runtime = AirtapRuntime(cfg, public_base_url="http://127.0.0.1:8942")
    runtime.transcriber = transcriber(Connector(sockets))
    launched: list[str] = []
    real_launch = runtime.launch_command

    def launch(goal: str, touch: TouchPoint | None) -> bool:
        launched.append(goal)
        return real_launch(goal, touch) if runtime._active_tasks else True

    # Record goals instead of running the orchestrator; keep the real busy check.
    runtime.launch_command = launch  # type: ignore[method-assign]  # instance override in a test
    return runtime, launched


async def settle(runtime: AirtapRuntime) -> None:
    for _ in range(20):
        await asyncio.sleep(0)
    await asyncio.gather(*list(runtime._bg_tasks), return_exceptions=True)


async def test_held_utterance_launches_its_transcript_and_a_second_phone_is_refused(tmp_path: Path) -> None:
    runtime, launched = voice_runtime(tmp_path, [FakeLive("Safari'yi aç.", None, True)])
    phone, other = Phone(), Phone()
    runtime.control_clients.update({phone.ws, other.ws})

    await runtime.voice_start(phone.ws)
    await runtime.voice_chunk(phone.ws, pcm(300))
    await runtime.voice_start(other.ws)
    await runtime.voice_chunk(other.ws, pcm(300))
    runtime.voice_end(phone.ws)
    await settle(runtime)

    assert launched == ["Safari'yi aç."]
    assert other.details("voice_state") == ["Başka bir cihaz şu an konuşuyor."]
    assert ("user_heard", {"text": "Safari'yi aç.", "final": True}) in phone.events


async def test_voice_never_answers_a_pending_approval(tmp_path: Path) -> None:
    runtime, launched = voice_runtime(tmp_path, [FakeLive("Onayla", None, True)])
    phone = Phone()
    runtime.control_clients.add(phone.ws)
    running = asyncio.create_task(asyncio.sleep(10))
    runtime._active_tasks.add(running)
    approval = asyncio.create_task(
        runtime.request_approval(
            ApprovalRequest(approval_id="a1", plan_id="p", step_id="s", title="Send", detail="", op="key", timeout_s=5)
        )
    )
    await asyncio.sleep(0)

    await runtime.voice_start(phone.ws)
    await runtime.voice_chunk(phone.ws, pcm(400))
    runtime.voice_end(phone.ws)
    await settle(runtime)

    assert launched == ["Onayla"]
    assert not approval.done()
    assert _BUSY_TEXT in phone.details("assistant_say")
    runtime.trigger_stop()
    assert await approval is False
    running.cancel()


async def test_release_before_audio_launches_nothing(tmp_path: Path) -> None:
    runtime, launched = voice_runtime(tmp_path, [FakeLive("x", None, True)])
    phone = Phone()
    runtime.control_clients.add(phone.ws)
    await runtime.voice_start(phone.ws)
    runtime.voice_end(phone.ws)
    await settle(runtime)
    assert launched == []
    assert phone.details("voice_state") == ["Ses algılanmadı — mikrofonu basılı tutup konuş."]


async def test_audio_past_the_cap_does_not_open_a_new_utterance(tmp_path: Path) -> None:
    runtime, launched = voice_runtime(tmp_path, [FakeLive("Yeni bir not oluştur.", None, True)])
    phone = Phone()
    runtime.control_clients.add(phone.ws)
    await runtime.voice_start(phone.ws)
    for _ in range(61):
        await runtime.voice_chunk(phone.ws, pcm(1000))
    await runtime.voice_chunk(phone.ws, pcm(1000))  # still streaming after the cap
    await settle(runtime)
    assert launched == ["Yeni bir not oluştur."]
    assert runtime._utterance is None
    assert phone.details("voice_state") == ["Konuşma 60 sn sınırına ulaştı."]


async def test_a_phone_that_disconnects_mid_hold_launches_nothing(tmp_path: Path) -> None:
    runtime, launched = voice_runtime(tmp_path, [FakeLive("Ali'ye mesaj", None, True)])
    phone = Phone()
    runtime.control_clients.add(phone.ws)
    await runtime.voice_start(phone.ws)
    await runtime.voice_chunk(phone.ws, pcm(400))
    runtime.voice_drop(phone.ws)
    await settle(runtime)
    assert launched == []
