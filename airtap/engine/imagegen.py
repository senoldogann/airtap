"""Gemini image-generation adapter (thin I/O edge; no business logic).

Two prompt builders feed it:
- ``line_art_prompt`` asks for clean black outlines on white, which ``linetrace`` turns
  into pen strokes so the agent can physically re-draw a realistic subject on a canvas.
- ``picture_prompt`` asks for a finished, realistic picture that is saved and opened.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger("airtap.imagegen")

GEMINI_IMAGE_MODEL = "gemini-3.1-flash-image"
_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_ASPECTS = frozenset({"1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16", "21:9"})


class ImageGenerationError(RuntimeError):
    """Raised when the image model fails or returns no image."""


class ImageRequestRejected(ImageGenerationError):
    """Raised for 4xx responses (bad key, bad request, safety block) that a retry cannot fix."""


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    mime: str
    model: str
    latency_ms: int


def line_art_prompt(subject: str) -> str:
    return (
        f"Clean black ink line drawing of {subject}. Pure white background, only crisp "
        "uniform-width black outlines, accurate realistic proportions and recognisable details, "
        "no shading, no hatching, no fill, no color, no text, no watermark, no ground shadow. "
        "Single subject centred and fully visible with a margin. Technical illustration / "
        "coloring book style."
    )


def picture_prompt(subject: str) -> str:
    return f"{subject}. High quality, realistic, sharp focus, well composed, natural lighting, no text, no watermark."


def normalize_aspect(aspect: str | None) -> str:
    """Return a Gemini-supported aspect ratio; unknown values are rejected loudly."""
    if aspect is None or not aspect.strip():
        return "16:9"
    value = aspect.strip()
    if value not in _ASPECTS:
        raise ImageGenerationError(f"unsupported aspect ratio {value!r}; use one of {sorted(_ASPECTS)}")
    return value


def output_path(directory: Path, subject: str, mime: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", subject.lower()).strip("-")[:48] or "image"
    ext = ".png" if mime == "image/png" else ".jpg"
    return directory / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}{ext}"


class GeminiImageClient:
    """Calls Gemini ``generateContent`` with IMAGE output; retries transient failures."""

    def __init__(self, api_key: str, model: str, attempts: int, timeout_s: float):
        if not api_key:
            raise ImageGenerationError("GEMINI_API_KEY is required for image generation")
        self._api_key = api_key
        self._model = model
        self._attempts = attempts
        self._timeout_s = timeout_s

    async def generate(self, prompt: str, aspect_ratio: str) -> GeneratedImage:
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": aspect_ratio},
            },
        }
        url = _ENDPOINT.format(model=self._model)
        headers = {"x-goog-api-key": self._api_key, "Content-Type": "application/json"}
        last_error: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                    resp = await client.post(url, headers=headers, json=body)
                if resp.status_code in _RETRYABLE_STATUS:
                    raise ImageGenerationError(f"image model {self._model} HTTP {resp.status_code}: {resp.text[:400]}")
                if resp.status_code != 200:
                    raise ImageRequestRejected(f"image model {self._model} HTTP {resp.status_code}: {resp.text[:400]}")
                return _parse_image(resp.json(), self._model, int((time.perf_counter() - t0) * 1000))
            except ImageRequestRejected:
                raise
            except (httpx.TransportError, ImageGenerationError) as exc:
                last_error = exc
                logger.warning(
                    "image generation attempt failed",
                    extra={"attempt": attempt, "attempts": self._attempts, "model": self._model, "error": str(exc)},
                )
                if attempt < self._attempts:
                    await asyncio.sleep(0.8 * (2 ** (attempt - 1)))
        raise ImageGenerationError(f"image generation failed after {self._attempts} attempts: {last_error}")


def _parse_image(payload: dict[str, object], model: str, latency_ms: int) -> GeneratedImage:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ImageGenerationError(f"image model returned no candidates: {str(payload)[:400]}")
    first = candidates[0]
    content = first.get("content") if isinstance(first, dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        reason = first.get("finishReason") if isinstance(first, dict) else None
        raise ImageGenerationError(f"image model returned no parts (finishReason={reason})")
    for part in parts:
        if not isinstance(part, dict):
            continue
        inline = part.get("inlineData") or part.get("inline_data")
        if isinstance(inline, dict) and isinstance(inline.get("data"), str):
            mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
            return GeneratedImage(
                data=base64.b64decode(inline["data"]),
                mime=str(mime),
                model=model,
                latency_ms=latency_ms,
            )
    raise ImageGenerationError("image model response contained no inline image data")
