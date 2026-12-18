"""Configuration, provider registry, and secure secret loading for Airtap."""

from __future__ import annotations

import os
import secrets
import socket
from pathlib import Path

from pydantic import BaseModel, Field

OPENCODE_BASE_URL = os.environ.get("OPENCODE_BASE_URL", "https://opencode.ai/inference/openai/v1")
# OpenCode Go subscription: chat-route models only (see docs/landscape.md); needs x-opencode-session.
OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_PORT = 8942
OPENCODE_DEFAULT_MODEL = "deepseek-v4.1-flash-ultra-fast"
OPENCODE_FREE_MODEL = "deepseek-v4.1-flash-free"
GEMINI_DECISION_MODEL = "gemini-decision-2"
GEMINI_PLANNER_MODEL = "gemini-3.5-flash-lite"
# Smart lane: gemini-4-hydrogen @low passed 66/66 plans at p95 3.2 s where gemini-3.8-flash passed 64/66 at
# p95 5.2 s (planning eval, 2026-12-17); 3.8-flash costs the same from 2027-01-01.
GEMINI_SMART_PLANNER_MODEL = "gemini-4-hydrogen"
# Push-to-talk transcription (docs/decisions/0001-voice-push-to-talk-transcribe.md). Listed by the
# live models API but undocumented; the documented gemini-transcribe-live-1 is ~50 ms slower (p50).
GEMINI_TRANSCRIBE_MODEL = "gemini-3.5-transcribe-live"
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# Cost table in USD per 1M tokens (Dec 2026 verified rates)
MODEL_PRICING: dict[str, dict[str, float]] = {
    "gemini-decision-2": {"input": 0.10, "cached_input": 0.10, "output": 0.00},
    "deepseek-v4.1-flash-ultra-fast": {"input": 1.20, "cached_input": 0.024, "output": 4.80},
    "deepseek-v4.1-flash-free": {"input": 0.00, "cached_input": 0.00, "output": 0.00},
    "glm-5.3-flash-free": {"input": 0.00, "cached_input": 0.00, "output": 0.00},
    "big-pickle": {"input": 0.00, "cached_input": 0.00, "output": 0.00},
    "deepseek-v4.1-flash": {"input": 0.15, "cached_input": 0.003, "output": 0.60},
    "deepseek-flash": {"input": 0.15, "cached_input": 0.003, "output": 0.60},
    "deepseek-chat": {"input": 0.15, "cached_input": 0.003, "output": 0.60},
    "gemini-3.1-flash-lite": {"input": 0.25, "cached_input": 0.025, "output": 1.50},
    # Verified 2026-12-17: https://aistudio.google.com/docs/models/gemini-3.5-flash-lite (via https://ai.google.dev/gemini-api/docs/pricing)
    "gemini-3.5-flash-lite": {"input": 0.30, "cached_input": 0.03, "output": 2.50},
    "gemini-3.8-flash": {"input": 0.75, "cached_input": 0.075, "output": 3.75},
    "gemini-4-hydrogen": {"input": 1.50, "cached_input": 0.15, "output": 7.50},
    "demo": {"input": 0.0, "cached_input": 0.0, "output": 0.0},
}


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    cached_tokens: int = 0,
    completion_tokens: int = 0,
) -> float:
    clean = model.strip()
    for prefix in ("openrouter:", "opencode-go:", "opencode:", "gemini:", "deepseek:", "ollama:"):
        if clean.startswith(prefix):
            clean = clean[len(prefix) :]
            break
    for suffix in (":nitro", ":free", ":floor"):
        if clean.endswith(suffix):
            clean = clean[: -len(suffix)]
            break
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    rates = MODEL_PRICING.get(clean, {"input": 0.50, "cached_input": 0.05, "output": 2.00})
    uncached = max(0, prompt_tokens - cached_tokens)
    cost = ((uncached * rates["input"]) + (cached_tokens * rates["cached_input"]) + (completion_tokens * rates["output"])) / 1_000_000.0
    return round(cost, 6)


def _load_dotenv_into_env(paths: list[Path]) -> None:
    """Minimal .env loader (never overwrites already-exported env vars)."""
    for path in paths:
        if not path.is_file():
            continue
        try:
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            continue


def get_lan_ip() -> str:
    """Best-effort local LAN IP for same-WiFi QR pairing."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


class AirtapConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = DEFAULT_PORT
    dry_run: bool = True
    allow_live_mode: bool = False  # Only True when CLI was explicitly launched with --live or --yolo
    yolo_mode: bool = False  # Opt-in zero-approval live mode (STOP / Escx2 still armed!)
    demo_mode: bool = False
    use_tunnel: bool = False
    stream_fps: int = 24
    # Up to the Mac's logical width (1710 on a 15" Air): a still screen reaches the phone 1:1.
    stream_max_width: int = 1920
    stream_quality: int = 72
    # H.264 live view (decision 0002): a still screen costs almost nothing, so this caps motion only.
    stream_h264_bitrate: int = 5_000_000
    # Where a stream starts; it doubles toward the cap only when a clean minute pressed against it. Measured on
    # the phone away from home, 2026-12-18 at 60 fps: 5 and 2.5 Mbit/s fell behind within 6 s, 1.25 ran 110 s
    # clean (ack p95 153 ms).
    stream_h264_start_bitrate: int = 1_250_000
    # The H.264 view's frame cap (the daemon allows 60). ScreenCaptureKit sends a frame only when the screen
    # changes, so a still screen costs nothing at any cap; a 60 Hz panel (MacBook Air) never gives more than 60.
    stream_h264_fps: int = 60
    # The phone zooms its H.264 view (fit to height in portrait), so it gets real pixels, not points: a 15" Air's
    # 2560 px panel. Measured 2026-12-17: +24 % edge energy at the phone's scale vs 1710, same keyframe size.
    stream_h264_max_width: int = 2560

    # Pairing security
    pair_token: str = Field(default_factory=lambda: secrets.token_urlsafe(18))
    pair_pin: str = Field(default_factory=lambda: f"{secrets.randbelow(900000) + 100000}")

    # Model routing (BYOM)
    decider_model: str = GEMINI_DECISION_MODEL
    planner_spec: str = "auto"  # fast lane, e.g. gemini:gemini-3.5-flash-lite | opencode:deepseek-v4.1-flash-ultra-fast | demo
    # Smart lane for complex goals / recovery (see airtap.engine.routing). Equal to planner_spec
    # when the user pinned a planner or no Gemini key exists, which disables routing.
    smart_planner_spec: str = "auto"
    transcribe_model: str = GEMINI_TRANSCRIBE_MODEL

    # API Keys (loaded from env / .env, never serialized to client)
    gemini_api_key: str | None = None
    opencode_api_key: str | None = None
    opencode_go_api_key: str | None = None
    deepseek_api_key: str | None = None
    openrouter_api_key: str | None = None

    # Data directory
    data_dir: Path = Field(default_factory=lambda: Path.home() / ".airtap")

    @classmethod
    def load(
        cls,
        *,
        dry_run: bool = True,
        yolo_mode: bool = False,
        demo_mode: bool = False,
        port: int = DEFAULT_PORT,
        use_tunnel: bool = False,
        planner_spec: str = "auto",
    ) -> AirtapConfig:
        _load_dotenv_into_env([Path.cwd() / ".env", Path.home() / ".airtap" / ".env"])

        gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        opencode_key = os.environ.get("OPENCODE_API_KEY")
        opencode_go_key = os.environ.get("OPENCODE_GO_API_KEY")
        deepseek_key = os.environ.get("DEEPSEEK_API_KEY")
        openrouter_key = os.environ.get("OPENROUTER_API_KEY")

        resolved_planner = planner_spec
        if demo_mode or planner_spec == "demo":
            demo_mode = True
            resolved_planner = "demo"
        elif planner_spec == "auto":
            if opencode_key:
                resolved_planner = f"opencode:{OPENCODE_DEFAULT_MODEL}"
            elif gemini_key:
                resolved_planner = f"gemini:{GEMINI_PLANNER_MODEL}"
            elif deepseek_key:
                resolved_planner = "deepseek:deepseek-chat"
            elif openrouter_key:
                resolved_planner = "openrouter:deepseek/deepseek-v4.1-flash:nitro"
            else:
                resolved_planner = "demo"
                demo_mode = True

        smart_planner = resolved_planner
        if planner_spec == "auto" and gemini_key and not demo_mode:
            smart_planner = f"gemini:{os.environ.get('AIRTAP_SMART_MODEL', GEMINI_SMART_PLANNER_MODEL)}"

        if demo_mode:
            dry_run = True
            yolo_mode = False
        if dry_run:
            yolo_mode = False

        resolved_decider = GEMINI_DECISION_MODEL if (gemini_key and not demo_mode) else "heuristic"

        cfg = cls(
            host="0.0.0.0",
            port=port,
            dry_run=dry_run,
            allow_live_mode=(not dry_run) and (not demo_mode),
            yolo_mode=yolo_mode and (not dry_run) and (not demo_mode),
            demo_mode=demo_mode,
            use_tunnel=use_tunnel,
            decider_model=resolved_decider,
            planner_spec=resolved_planner,
            smart_planner_spec=smart_planner,
            gemini_api_key=gemini_key,
            opencode_api_key=opencode_key,
            opencode_go_api_key=opencode_go_key,
            deepseek_api_key=deepseek_key,
            openrouter_api_key=openrouter_key,
            transcribe_model=os.environ.get("AIRTAP_TRANSCRIBE_MODEL", GEMINI_TRANSCRIBE_MODEL),
        )
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        return cfg

    @property
    def effective_smart_planner_spec(self) -> str:
        """The smart-lane spec; "auto" (a config built without load()) means no separate lane."""
        if self.smart_planner_spec == "auto":
            return self.planner_spec
        return self.smart_planner_spec

    @property
    def live_voice_available(self) -> bool:
        return bool(self.gemini_api_key) and not self.demo_mode

    def public_summary(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "allow_live_mode": self.allow_live_mode,
            "yolo_mode": self.yolo_mode,
            "demo_mode": self.demo_mode,
            "decider_model": self.decider_model,
            "planner_model": self.planner_spec,
            "smart_planner_model": self.effective_smart_planner_spec,
            # Wire name kept for clients; the value is the transcription model.
            "live_model": self.transcribe_model if self.live_voice_available else "browser-stt",
            "live_voice_available": self.live_voice_available,
            "stream_fps": self.stream_fps,
        }
