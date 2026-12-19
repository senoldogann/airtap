"""Law 2 + Law 3: Hardened Prompt-Cached Multi-Step Macro Planner + Atomic Routine Cache."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from airtap import __version__
from airtap.config import (
    DEEPSEEK_BASE_URL,
    OPENCODE_BASE_URL,
    OPENCODE_GO_BASE_URL,
    OPENROUTER_BASE_URL,
    AirtapConfig,
    estimate_cost_usd,
)
from airtap.engine.ask import steps_through_ask
from airtap.engine.cli_providers import CODEX_CLI, CliProviderError, CliReply, call_cli_provider, codex_model, is_cli_spec
from airtap.engine.codex_server import CodexAppServer
from airtap.engine.dictation import restore_dictation
from airtap.engine.prompt_cache import PromptCacheBuilder
from airtap.engine.routing import RouteInput, choose_planner_route
from airtap.models import DesktopSnapshot, ExpectAssertion, MacroPlan, MacroStep, SavedRoutine, TouchPoint, now_ms

logger = logging.getLogger("airtap.planner")

_VALID_OPS_SUMMARY = (
    "focus_app, launch_app, list_apps, open_url, click_ax, click_xy, double_click, "
    "right_click, drag, draw_path, sketch_image, generate_image, type, hotkey, key, scroll, "
    "wait_ui, observe, shell, say, ask, done"
)


# Subscription CLIs start a process per call; give them room, and one retry.
_CLI_TIMEOUT_S = 60.0
_CLI_ATTEMPTS = 2


@dataclass(frozen=True)
class CompatEndpoint:
    """An OpenAI-compatible chat endpoint and the headers its provider needs."""

    base_url: str
    model: str
    api_key: str
    extra_headers: tuple[tuple[str, str], ...]


class PlannerError(RuntimeError):
    """Raised when a real AI planner call fails or produces invalid output."""


class _SchemaParseError(PlannerError):
    """Raised when the LLM returned syntactically or schema-invalid JSON (eligible for 1 self-repair retry)."""


def _normalize_goal_key(goal: str, app: str) -> str:
    cleaned = re.sub(r"\s+", " ", goal.strip().lower())
    return f"{app.lower()}::{cleaned}"


def _extract_json_object(raw: str) -> dict[str, Any]:
    """Decode the outermost valid JSON object containing 'steps' from arbitrary LLM text."""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    decoder = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            obj, _end = decoder.raw_decode(text, idx)
            if isinstance(obj, dict) and "steps" in obj:
                return obj
        except json.JSONDecodeError:
            pass
        idx = text.find("{", idx + 1)

    raise _SchemaParseError("Model response did not contain a valid JSON object with 'steps'")


def _model_supports_vision(spec: str) -> bool:
    if is_cli_spec(spec):
        return False
    low = spec.lower()
    return any(k in low for k in ("gemini", "deepseek-v4.1-flash", "vl", "claude", "gpt-"))


def _steps_cacheable(steps: list[MacroStep]) -> bool:
    """Only plans that replay the same way and need no approval are cached; replay still passes the safety gate."""
    if not steps:
        return False
    for s in steps:
        if s.risk >= 2 or s.op not in RoutineCache._ALLOWED_OPS:
            return False
        if s.op == "click_ax" and not s.ax_fingerprint:
            return False
    return True


class RoutineCache:
    """Self-compiling $0 local macro cache (~/.airtap/routines.json) with atomic 0600 writes."""

    # Not cached: typed text, shell, URLs, hotkeys and coordinate input (clicks, drags, drawings), which
    # depend on what the goal said or where things were.
    _ALLOWED_OPS: frozenset[str] = frozenset(
        {"focus_app", "launch_app", "click_ax", "key", "scroll", "wait_ui", "observe", "say", "list_apps", "done"}
    )

    def __init__(self, path: Path):
        self.path = path
        self._items: dict[str, SavedRoutine] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load routine cache at %s (%s); starting empty", self.path, exc)
            self._items = {}
            return
        if not isinstance(raw, dict):
            logger.warning("Failed to load routine cache at %s (root is not an object); starting empty", self.path)
            self._items = {}
            return
        for k, v in raw.items():
            if not isinstance(k, str):
                logger.warning("Skipping routine cache entry with non-string key %r in %s", k, self.path)
                continue
            try:
                routine = SavedRoutine.model_validate(v)
            except ValidationError as exc:
                logger.warning("Skipping corrupt routine cache entry %r in %s: %s", k, self.path, exc)
                continue
            if not _steps_cacheable(routine.steps):
                logger.warning("Skipping disallowed routine cache entry %r in %s", k, self.path)
                continue
            self._items[k] = routine

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {k: v.model_dump() for k, v in self._items.items()}
            encoded = json.dumps(data, indent=2, ensure_ascii=False)
            fd, tmp_name = tempfile.mkstemp(prefix=".routines-", suffix=".tmp", dir=str(self.path.parent))
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(encoded)
                os.replace(tmp_name, self.path)
            finally:
                if os.path.exists(tmp_name):
                    with contextlib.suppress(OSError):
                        os.unlink(tmp_name)
        except OSError as exc:
            logger.warning("Failed to persist routine cache to %s: %s", self.path, exc)

    def lookup(self, goal: str, app: str) -> SavedRoutine | None:
        item = self._items.get(_normalize_goal_key(goal, app))
        if item is not None:
            item.hits += 1
            item.updated_ms = now_ms()
            self._save()
        return item

    def store(self, goal: str, app: str, steps: list[MacroStep]) -> bool:
        if not _steps_cacheable(steps):
            return False
        key = _normalize_goal_key(goal, app)
        existing = self._items.get(key)
        hits = (existing.hits + 1) if existing else 1
        self._items[key] = SavedRoutine(
            goal_key=key,
            goal_original=goal,
            app_context=app,
            steps=steps,
            hits=hits,
        )
        self._save()
        return True


class MacroPlanner:
    """One-call multi-step planner with strict Byte-Identical Prefix Caching."""

    def __init__(self, config: AirtapConfig, cache_builder: PromptCacheBuilder | None = None):
        self.config = config
        self.cache_builder = cache_builder or PromptCacheBuilder()
        self._client: httpx.AsyncClient | None = None
        # OpenCode Go routes and caches per conversation: one stable id per planner.
        self._go_session = uuid.uuid4().hex
        self._codex = CodexAppServer(config.data_dir / "cli-workdir")
        # The owner's profile (airtap/engine/profile.py); the server sets it at start and on every edit.
        self.user_profile = ""

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=12.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def write_text(self, system_prompt: str, user_text: str) -> str:
        """A free-text answer from the running fast-lane model, with no tool (line art as SVG).

        Only codex and the subscription CLIs answer here; with a Gemini key the image model draws instead."""
        spec = self.config.planner_spec
        try:
            if spec.partition(":")[0] == CODEX_CLI:
                return (await self._codex_reply(spec, system_prompt, user_text)).text
            if is_cli_spec(spec):
                workdir = self.config.data_dir / "cli-workdir"
                return (await call_cli_provider(spec, system_prompt, user_text, workdir, _CLI_TIMEOUT_S, _CLI_ATTEMPTS)).text
        except CliProviderError as exc:
            raise PlannerError(f"{spec}: {exc}") from exc
        raise PlannerError(f"{spec}: writing line art needs a codex or CLI planner")

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
        await self._codex.aclose()

    def _attach_fingerprints(self, steps: list[MacroStep], snapshot: DesktopSnapshot) -> list[MacroStep]:
        by_id = {el.id: el for el in snapshot.elements}
        for s in steps:
            if s.op == "click_ax" and s.ax_id and not s.ax_fingerprint:
                node = by_id.get(s.ax_id)
                if node:
                    s.ax_fingerprint = node.fingerprint
        return steps

    def _demo_plan(
        self,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: TouchPoint | None,
        prefix_sha256: str,
    ) -> MacroPlan:
        g_low = goal.lower()
        steps: list[MacroStep] = []
        summary = f"Demo planı hazırlandı: {goal}"

        if touch and touch.resolved_ax_id:
            steps.append(
                MacroStep(
                    op="click_ax",
                    ax_id=touch.resolved_ax_id,
                    label=touch.resolved_label or touch.resolved_ax_id,
                    risk=2 if any(w in (touch.resolved_label or "").lower() for w in ("delete", "comment", "send", "approve")) else 0,
                    expect=ExpectAssertion(ax_changed=True),
                )
            )
            summary = f'İşaretlediğin "{touch.resolved_label}" elemanına tıklıyorum.'
        elif "owner_answer" in g_low:
            steps = [MacroStep(op="say", text="Yanıtınla başvuruya devam ediyorum.", risk=0)]
            summary = "Yanıtını aldım."
        elif any(w in g_low for w in ("başvur", "apply")):
            steps = [MacroStep(op="ask", text="Hangi e-posta adresiyle başvurayım?", risk=0)]
            summary = "Başvuru için profilinde olmayan bir bilgi gerekiyor."
        elif any(w in g_low for w in ("delete", "sil")):
            steps = [
                MacroStep(op="focus_app", app="Google Chrome", risk=0, expect=ExpectAssertion(front_app="Google Chrome")),
                MacroStep(op="click_ax", ax_id="#5", label="Delete Branch", risk=2),
            ]
            summary = "Dal silme işlemini hazırladım — silmeden önce telefonundan onay isteyeceğim."
        elif any(w in g_low for w in ("lgtm", "yorum", "comment", "pr")):
            steps = [
                MacroStep(op="focus_app", app="Google Chrome", risk=0, expect=ExpectAssertion(front_app="Google Chrome")),
                MacroStep(op="click_ax", ax_id="#2", label="Write a review comment...", risk=0, expect=ExpectAssertion(ax_changed=True)),
                MacroStep(op="type", text="LGTM! Ship it.", risk=1),
                MacroStep(op="click_ax", ax_id="#4", label="Comment", risk=2),
            ]
            summary = "Yorum kutusuna 'LGTM! Ship it.' yazıp göndermeden önce onayını alacağım."
        else:
            steps = [
                MacroStep(op="focus_app", app="Google Chrome", risk=0, expect=ExpectAssertion(front_app="Google Chrome")),
                MacroStep(op="click_ax", ax_id="#1", label="Search repository...", risk=0, expect=ExpectAssertion(ax_changed=True)),
                MacroStep(op="type", text=goal[:48], enter=True, risk=0),
                MacroStep(op="say", text="Arama tamamlandı.", risk=0),
            ]
            summary = f'"{goal[:40]}" için 4 adımlık tek çağrılı makro çalıştırılıyor.'

        return MacroPlan(
            goal=goal,
            summary=summary,
            steps=self._attach_fingerprints(steps, snapshot),
            cache_prefix_sha256=prefix_sha256,
            cache_hit_tokens=1840,
            prompt_tokens=2030,
            completion_tokens=96,
            latency_ms=42,
            model="demo",
            cost_usd=0.0,
        )

    def _resolve_openai_compat(self, spec: str) -> CompatEndpoint:
        provider, _, model_id = spec.partition(":")
        if provider == "opencode":
            return CompatEndpoint(OPENCODE_BASE_URL, model_id or "deepseek-v4.1-flash-ultra-fast", self.config.opencode_api_key or "", ())
        if provider == "opencode-go":
            if not model_id:
                raise PlannerError("opencode-go needs a model, e.g. opencode-go:deepseek-v4.1-flash")
            if not self.config.opencode_go_api_key:
                raise PlannerError("opencode-go needs OPENCODE_GO_API_KEY (an OpenCode Console key with a Go subscription)")
            headers = (("x-opencode-session", self._go_session), ("User-Agent", f"airtap/{__version__}"))
            return CompatEndpoint(OPENCODE_GO_BASE_URL, model_id, self.config.opencode_go_api_key, headers)
        if provider == "deepseek":
            return CompatEndpoint(DEEPSEEK_BASE_URL, model_id or "deepseek-chat", self.config.deepseek_api_key or "", ())
        if provider == "openrouter":
            return CompatEndpoint(
                OPENROUTER_BASE_URL, model_id or "deepseek/deepseek-v4.1-flash:nitro", self.config.openrouter_api_key or "", ()
            )
        if provider == "ollama":
            return CompatEndpoint("http://127.0.0.1:11434/v1", model_id or "qwen2.5-vl", "ollama", ())
        raise PlannerError(f"Unsupported OpenAI-compatible provider: {provider}")

    async def _post_with_retry(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        client = self._get_client()
        for attempt in range(3):
            try:
                resp = await client.post(url, headers=headers, json=body)
                if resp.status_code in (429, 502, 503) and attempt < 2:
                    delay = 0.25 * (2**attempt)
                    logger.warning("Planner HTTP %s from %s, retrying in %.2fs", resp.status_code, url, delay)
                    await asyncio.sleep(delay)
                    continue
                if resp.status_code >= 400:
                    raise PlannerError(f"Provider HTTP {resp.status_code}: {resp.text[:220]}")
                try:
                    data = resp.json()
                except Exception as exc:
                    raise PlannerError(f"Provider returned non-JSON response: {exc}") from exc
                if not isinstance(data, dict):
                    raise PlannerError("Provider JSON root is not an object")
                return data
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < 2:
                    delay = 0.25 * (2**attempt)
                    logger.warning("Planner network error (%s), retrying in %.2fs", exc, delay)
                    await asyncio.sleep(delay)
                    continue
                raise PlannerError(f"Planner network error: {exc}") from exc
        raise PlannerError("Planner exhausted retries")

    async def _call_openai_compat(
        self,
        *,
        spec: str,
        system_prompt: str,
        user_text: str,
        webp_b64: str | None,
        image_mime: str = "image/webp",
    ) -> tuple[dict[str, Any], int, int, int]:
        endpoint = self._resolve_openai_compat(spec)
        if webp_b64 and _model_supports_vision(spec):
            user_content: Any = [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{webp_b64}"}},
            ]
        else:
            user_content = user_text

        body = {
            "model": endpoint.model,
            "temperature": 0.1,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        headers = {"Content-Type": "application/json", **dict(endpoint.extra_headers)}
        if endpoint.api_key:
            headers["Authorization"] = f"Bearer {endpoint.api_key}"

        data = await self._post_with_retry(f"{endpoint.base_url.rstrip('/')}/chat/completions", headers, body)
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise PlannerError("Provider returned empty choices")
        if choices[0].get("finish_reason") == "length":
            raise _SchemaParseError("Provider response truncated (finish_reason=length)")
        content = choices[0].get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise PlannerError("Provider returned empty/non-text content")

        usage = data.get("usage", {})
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))
        cached_tokens = int(usage.get("prompt_tokens_details", {}).get("cached_tokens", 0) or usage.get("prompt_cache_hit_tokens", 0))
        return _extract_json_object(content), prompt_tokens, cached_tokens, completion_tokens

    async def _call_gemini(
        self,
        *,
        model_id: str,
        system_prompt: str,
        user_text: str,
        webp_b64: str | None,
        image_mime: str = "image/webp",
        thinking_level: str = "minimal",
    ) -> tuple[dict[str, Any], int, int, int]:
        api_key = self.config.gemini_api_key or ""
        parts: list[dict[str, Any]] = [{"text": user_text}]
        if webp_b64:
            parts.append({"inline_data": {"mime_type": image_mime, "data": webp_b64}})

        body = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingLevel": thinking_level},
            },
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        data = await self._post_with_retry(
            url,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            body=body,
        )

        candidates = data.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            raise PlannerError("Gemini returned no candidates")
        cand = candidates[0]
        finish_reason = cand.get("finishReason")
        if finish_reason == "MAX_TOKENS":
            raise _SchemaParseError("Gemini response truncated (finishReason=MAX_TOKENS)")
        content_parts = cand.get("content", {}).get("parts") or []
        text_chunks = [p["text"] for p in content_parts if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")]
        raw_text = "".join(text_chunks).strip()
        if not raw_text:
            raise PlannerError(f"Gemini returned empty text (finishReason={finish_reason})")

        usage = data.get("usageMetadata", {})
        prompt_tokens = int(usage.get("promptTokenCount", 0))
        completion_tokens = int(usage.get("candidatesTokenCount", 0))
        cached_tokens = int(usage.get("cachedContentTokenCount", 0))
        return _extract_json_object(raw_text), prompt_tokens, cached_tokens, completion_tokens

    async def _codex_reply(self, spec: str, system_prompt: str, user_text: str) -> CliReply:
        """One plan from the long-lived codex app server, retried with backoff like the one-shot CLIs."""
        model = codex_model(spec)
        last_error: CliProviderError | None = None
        for attempt in range(1, _CLI_ATTEMPTS + 1):
            try:
                return await self._codex.reply(model, system_prompt, user_text, _CLI_TIMEOUT_S)
            except CliProviderError as exc:
                last_error = exc
                if attempt < _CLI_ATTEMPTS:
                    delay = 0.5 * (2 ** (attempt - 1))
                    logger.warning("codex app-server failed, retrying", extra={"attempt": attempt, "delay_s": delay, "error": str(exc)})
                    await asyncio.sleep(delay)
        assert last_error is not None
        raise last_error

    async def _invoke_provider(
        self,
        *,
        spec: str,
        system_prompt: str,
        user_text: str,
        webp_b64: str | None,
        image_mime: str,
        thinking_level: str = "minimal",
    ) -> tuple[dict[str, Any], int, int, int]:
        if spec.partition(":")[0] == CODEX_CLI:
            try:
                reply = await self._codex_reply(spec, system_prompt, user_text)
            except CliProviderError as exc:
                raise PlannerError(f"{spec}: {exc}") from exc
            return _extract_json_object(reply.text), reply.input_tokens, reply.cached_tokens, reply.output_tokens
        if is_cli_spec(spec):
            try:
                reply = await call_cli_provider(
                    spec, system_prompt, user_text, self.config.data_dir / "cli-workdir", _CLI_TIMEOUT_S, _CLI_ATTEMPTS
                )
            except CliProviderError as exc:
                raise PlannerError(f"{spec}: {exc}") from exc
            return _extract_json_object(reply.text), reply.input_tokens, reply.cached_tokens, reply.output_tokens
        if spec.startswith("gemini:"):
            model_id = spec.split(":", 1)[1]
            return await self._call_gemini(
                model_id=model_id,
                system_prompt=system_prompt,
                user_text=user_text,
                webp_b64=webp_b64,
                image_mime=image_mime,
                thinking_level=thinking_level,
            )
        return await self._call_openai_compat(
            spec=spec,
            system_prompt=system_prompt,
            user_text=user_text,
            webp_b64=webp_b64,
            image_mime=image_mime,
        )

    @staticmethod
    def _validate_steps(parsed: dict[str, Any]) -> list[MacroStep]:
        if "steps" not in parsed:
            raise _SchemaParseError("Planner JSON missing 'steps' field")
        raw_steps = parsed["steps"]
        if not isinstance(raw_steps, list):
            raise _SchemaParseError("Planner JSON 'steps' field is not a list")
        if not raw_steps:
            raise _SchemaParseError(
                "Planner JSON 'steps' needs at least one step. Continue from the current screen without replaying prior actions. "
                "If the requested outcome is already visible, use an explicit done step with the observed reason; "
                "if information is missing, ask with a say step."
            )
        try:
            return [MacroStep.model_validate(s) for s in raw_steps]
        except ValidationError as exc:
            raise _SchemaParseError(f"Step schema validation error: {exc.errors()[:3]}") from exc

    def reads_images(self) -> bool:
        """Whether either planner lane is sent a frame. The subscription CLIs get text only, so a screenshot
        taken for them is wasted and interrupts the phone's H.264 capture (live use, 2026-12-17)."""
        return _model_supports_vision(self.config.planner_spec) or _model_supports_vision(self.config.effective_smart_planner_spec)

    async def plan(
        self,
        *,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: TouchPoint | None = None,
        needs_vision: bool = False,
        drift_context: str | None = None,
        turn_note: str | None = None,
        turn_history: list[str] | None = None,
    ) -> MacroPlan:
        """``drift_context`` says why the last plan failed and routes to the smart lane; ``turn_note`` is
        guidance for a planned next turn (what is already open) and does not. Both reach the prompt."""
        partition = self.cache_builder.build(
            goal=goal,
            snapshot=snapshot,
            touch=touch,
            drift_context=" | ".join(n for n in (drift_context, turn_note) if n) or None,
            turn_history=turn_history,
            profile=self.user_profile,
        )
        spec = self.config.planner_spec
        if spec == "demo" or self.config.demo_mode:
            return self._demo_plan(goal, snapshot, touch, partition.prefix_sha256)

        t0 = time.perf_counter()
        webp = snapshot.frame_webp_b64 if needs_vision else None
        route_base = RouteInput(
            goal=goal,
            fast_spec=spec,
            smart_spec=self.config.effective_smart_planner_spec,
            has_drift_context=bool(drift_context),
            prior_turns=len(turn_history or []),
            is_schema_repair=False,
        )
        route = choose_planner_route(route_base)
        logger.info(
            "planner route",
            extra={"spec": route.spec, "thinking": route.thinking_level, "reason": route.reason},
        )
        total_p_tok = 0
        total_c_tok = 0
        total_o_tok = 0

        try:
            try:
                parsed, p_tok, c_tok, o_tok = await self._invoke_provider(
                    spec=route.spec,
                    system_prompt=partition.frozen_system_prompt,
                    user_text=partition.dynamic_user_message,
                    webp_b64=webp,
                    image_mime=snapshot.frame_mime,
                    thinking_level=route.thinking_level,
                )
                total_p_tok += p_tok
                total_c_tok += c_tok
                total_o_tok += o_tok
                steps = self._validate_steps(parsed)
            except _SchemaParseError as schema_err:
                logger.warning("Planner schema error (%s), attempting 1 automatic repair retry", schema_err)
                repair_msg = (
                    partition.dynamic_user_message
                    + "\n\nSCHEMA_REPAIR_REQUIRED:\n"
                    + f"Your previous JSON failed validation: {schema_err}\n"
                    + f"Return ONLY valid JSON with steps using strictly allowed ops: {_VALID_OPS_SUMMARY}."
                )
                route = choose_planner_route(replace(route_base, is_schema_repair=True))
                parsed, p_tok2, c_tok2, o_tok2 = await self._invoke_provider(
                    spec=route.spec,
                    system_prompt=partition.frozen_system_prompt,
                    user_text=repair_msg,
                    webp_b64=webp,
                    image_mime=snapshot.frame_mime,
                    thinking_level=route.thinking_level,
                )
                total_p_tok += p_tok2
                total_c_tok += c_tok2
                total_o_tok += o_tok2
                steps = self._validate_steps(parsed)
        except PlannerError:
            raise
        except Exception as exc:
            raise PlannerError(f"Unexpected planner failure ({route.spec}): {exc}") from exc

        steps = steps_through_ask(self._attach_fingerprints(restore_dictation(steps, goal), snapshot))
        latency_ms = int((time.perf_counter() - t0) * 1000)
        # Subscription CLIs draw on the user's plan quota, not per-token billing.
        cost = 0.0 if is_cli_spec(route.spec) else estimate_cost_usd(route.spec, total_p_tok, total_c_tok, total_o_tok)
        asks = any(s.op == "ask" for s in steps)
        done_flag = not asks and (bool(parsed.get("done", False)) or any(s.op == "done" for s in steps))

        return MacroPlan(
            goal=goal,
            summary=str(parsed.get("summary", "")),
            steps=steps,
            done=done_flag,
            cache_prefix_sha256=partition.prefix_sha256,
            cache_hit_tokens=total_c_tok,
            prompt_tokens=total_p_tok,
            completion_tokens=total_o_tok,
            latency_ms=latency_ms,
            model=route.spec,
            cost_usd=cost,
        )
