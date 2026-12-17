"""Verification tests for PLAN.md Step C.11: Short spoken result on the phone (on-device TTS)."""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SPOKEN_TS = _REPO_ROOT / "frontend" / "src" / "lib" / "spokenResult.ts"
_USE_AIRTAP_TS = _REPO_ROOT / "frontend" / "src" / "hooks" / "useAirtap.ts"
_MOBILE_APP_TSX = _REPO_ROOT / "frontend" / "src" / "MobileApp.tsx"
_IOS_VOICE_SWIFT = _REPO_ROOT / "ios" / "Airtap" / "Sources" / "VoiceEngine.swift"
_IOS_CLIENT_SWIFT = _REPO_ROOT / "ios" / "Airtap" / "Sources" / "AirtapClient.swift"
_IOS_CONTENT_SWIFT = _REPO_ROOT / "ios" / "Airtap" / "Sources" / "ContentView.swift"

_SERVER_ACTION_FILES: tuple[Path, ...] = (
    _REPO_ROOT / "airtap" / "engine" / "orchestrator.py",
    _REPO_ROOT / "airtap" / "os" / "executor.py",
    _REPO_ROOT / "airtap" / "server" / "app.py",
)

_FORBIDDEN_TTS_MODULES: frozenset[str] = frozenset(
    {
        "pyttsx3",
        "gtts",
        "edge_tts",
        "kokoro",
        "piper",
        "elevenlabs",
    }
)


def test_spoken_result_ts_module_exports_required_api() -> None:
    assert _SPOKEN_TS.is_file(), "frontend/src/lib/spokenResult.ts must exist"
    source = _SPOKEN_TS.read_text(encoding="utf-8")

    for symbol in (
        "export const TTS_STORAGE_KEY = 'airtap_tts_enabled'",
        "export function formatSpokenResult(raw: string): string",
        "export function detectSpeechLang(text: string): SpeechLang",
        "export function speakOnDevice(text: string, enabled: boolean): boolean",
        "export function stopSpeakingOnDevice(): void",
    ):
        assert symbol in source, f"Missing expected export in spokenResult.ts: {symbol}"

    assert "window.speechSynthesis" in source
    assert "synth.cancel()" in source
    assert "utterance.rate = 1.05" in source
    assert "tr-TR" in source
    assert "en-US" in source


def test_phone_pwa_wires_on_device_tts_and_cancels_on_ptt_and_stop() -> None:
    hook_src = _USE_AIRTAP_TS.read_text(encoding="utf-8")
    assert "from '../lib/spokenResult'" in hook_src
    assert "speakOnDevice(p.text, ttsEnabledRef.current)" in hook_src
    assert "stopSpeakingOnDevice()" in hook_src
    assert "options.mode === 'mobile' && !hasServerAudio" in hook_src

    mobile_src = _MOBILE_APP_TSX.read_text(encoding="utf-8")
    assert "from '@/lib/spokenResult'" in mobile_src
    assert "loadTtsEnabled" in mobile_src
    assert "saveTtsEnabled" in mobile_src
    assert "ttsEnabled" in mobile_src
    # Liquid Glass invariant: stage canvas stays intact
    assert "ref={air.attachCanvas}" in mobile_src


def test_ios_client_wires_avspeechsynthesizer_and_cancels_on_ptt() -> None:
    voice_src = _IOS_VOICE_SWIFT.read_text(encoding="utf-8")
    assert "AVSpeechSynthesizer" in voice_src
    assert "AVSpeechUtterance" in voice_src
    assert 'static let storageKey = "airtap_tts_enabled"' in voice_src
    assert "tr-TR" in voice_src
    assert "en-US" in voice_src
    assert "stopSpeaking()" in voice_src

    client_src = _IOS_CLIENT_SWIFT.read_text(encoding="utf-8")
    assert "var onAssistantText: ((String) -> Void)?" in client_src
    assert "onAssistantText?(txt)" in client_src

    content_src = _IOS_CONTENT_SWIFT.read_text(encoding="utf-8")
    assert "@AppStorage(SpokenResultFormatter.storageKey)" in content_src
    assert "eng?.speakResult(txt)" in content_src


def test_server_action_path_has_zero_blocking_tts_calls() -> None:
    """Exit criterion: on-device TTS runs only on the phone client, adding 0 ms to first action."""
    for path in _SERVER_ACTION_FILES:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_mod = alias.name.split(".")[0].lower()
                    assert top_mod not in _FORBIDDEN_TTS_MODULES, f"Forbidden TTS import {alias.name} in {path}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mod = node.module.split(".")[0].lower()
                assert top_mod not in _FORBIDDEN_TTS_MODULES, f"Forbidden TTS import {node.module} in {path}"

        assert "AVSpeechSynthesizer" not in source
        assert "speechSynthesis" not in source
