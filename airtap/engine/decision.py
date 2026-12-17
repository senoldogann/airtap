"""Law 1: Gemini Decision 2 Reflex Gate & Checkpoint Verifier (~150ms, $0 output).

Official Dec 2026 Decisions API (`POST /v1beta/decisions`) contract:
- `choice` questions use `"criteria": {option_key: description}` -> answer has `"choice"` + `"probabilities"` + `"confidence"`
- `score` questions use `"criteria": [level0, level1, level2]` -> answer has `"score"` + `"probabilities"` + `"confidence"`
- `noul` questions use `"criteria": {"true_description": ..., "false_description": ...}` -> answer has `"noul"` (float prob) + `"confidence"`
- Usage tokens read from `usage.total_input_tokens` (or `usageMetadata.inputTokenCount`)
- Asymmetric risk escalation: `probabilities["2"] >= 0.25` triggers `risk = 2`
- Missing answer keys raise explicitly (no silent defaults) and NEVER promote errors to fast-path
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx

from airtap.config import GEMINI_DECISION_MODEL
from airtap.engine.prompt_cache import touch_line, touched_label_line, untrusted_ui_block
from airtap.engine.ui_select import PROMPT_ELEMENTS, prompt_view
from airtap.models import CheckpointDecision, DesktopSnapshot, LaneType, ReflexDecision, RiskLevel, TouchPoint
from airtap.redact import redact_secrets

logger = logging.getLogger("airtap.decision")

DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"

_HIGH_RISK_RE = re.compile(
    r"\b(delete|remove|pay|buy|checkout|send|publish|transfer|approve|allow|trust|authorize|rm\b|curl\b|sudo\b|sil|gönder|öde|satın al|onayla|izin ver)\b",
    re.I,
)
_CLICK_WORDS_RE = re.compile(r"\b(click|tap|press|open|hit|tıkla|bas|aç|seç)\b", re.I)
_SHELL_WORDS_RE = re.compile(r"\b(git |pytest|npm |docker|ls |terminal|komut|testleri çalıştır)\b", re.I)


class DecisionApiError(RuntimeError):
    """The Decisions API answered an HTTP error; the message carries status and body."""


def _choice_counts(questions: dict[str, Any]) -> dict[str, int]:
    return {name: len(q.get("criteria") or ()) for name, q in questions.items() if isinstance(q, dict)}


def _parse_noul(ans: dict[str, Any]) -> tuple[bool, float]:
    if "noul" not in ans:
        raise KeyError("Missing 'noul' field in Decision 2 answer")
    raw = ans["noul"]
    val = bool(raw) if isinstance(raw, bool) else (float(raw) >= 0.5)
    conf = float(ans.get("confidence", abs(float(raw) - 0.5) * 2 if not isinstance(raw, bool) else 0.9))
    return val, conf


def instant_target_criteria(snapshot: DesktopSnapshot) -> dict[str, str] | None:
    """The one-click target options for the reflex, or None when the window lists no element.

    The API needs 2 to 255 options per choice question; a window without elements left only "none",
    and every such reflex failed with HTTP 400, which disabled the fast path (action eval, 2026-12-17)."""
    if not snapshot.elements:
        return None
    criteria = {el.id: el.compact_line() for el in snapshot.elements}
    criteria["none"] = "No single UI element satisfies the goal; planning or clarification is needed."
    return criteria


def _as_lane(value: str) -> LaneType:
    """Narrow the model's free-text lane answer; unknown answers take the safe planner lane."""
    match value:
        case "instant_1click" | "shell_cdp" | "macro_plan" | "clarify_user":
            return value
        case _:
            return "macro_plan"


def _parse_choice(ans: dict[str, Any]) -> tuple[str, float]:
    if "choice" not in ans:
        raise KeyError("Missing 'choice' field in Decision 2 answer")
    return str(ans["choice"]), float(ans.get("confidence", 0.0))


def _parse_risk_score(ans: dict[str, Any]) -> RiskLevel:
    if "score" not in ans and "probabilities" not in ans:
        raise KeyError("Missing 'score'/'probabilities' in Decision 2 risk answer")
    probs = ans.get("probabilities") or {}
    p2 = float(probs.get("2", 0.0))
    score = float(ans.get("score", 0.0))
    # Asymmetric risk threshold: even 25% probability of risk=2 escalates to phone confirmation
    if p2 >= 0.25 or score >= 1.45:
        return 2
    if score >= 0.65:
        return 1
    return 0


class DecisionGate:
    """150ms Reflex & Checkpoint layer powered by Gemini Decision 2."""

    def __init__(self, api_key: str | None = None, model: str = GEMINI_DECISION_MODEL, demo_mode: bool = False):
        self.api_key = api_key
        self.model = model
        self.demo_mode = demo_mode
        self._client: httpx.AsyncClient | None = None

    @property
    def is_live(self) -> bool:
        return bool(self.api_key) and not self.demo_mode

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=2.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    def conservative_fallback(
        self,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: TouchPoint | None,
    ) -> ReflexDecision:
        """Return a conservative planner-routed reflex decision without fast-path when live reflex is capped."""
        return self._heuristic_reflex(
            goal,
            snapshot,
            touch,
            allow_fast_path=False,
            provider_label="reflex-timeout-fallback",
        )

    async def _call_decisions_api(
        self,
        input_text: str,
        questions: dict[str, Any],
        *,
        image_webp_b64: str | None = None,
        image_mime: str = "image/webp",
    ) -> tuple[dict[str, Any], int]:
        if not self.api_key:
            raise RuntimeError("Missing GEMINI_API_KEY")

        if image_webp_b64:
            input_payload: Any = [
                {
                    "type": "image",
                    "mime_type": image_mime,
                    "data": image_webp_b64,
                    "resolution": "low",
                },
                {"type": "text", "text": input_text},
            ]
        else:
            input_payload = [{"type": "text", "text": input_text}]

        payload = {
            "model": self.model,
            "input": input_payload,
            "questions": questions,
        }
        client = self._get_client()

        for attempt in range(2):
            try:
                resp = await client.post(
                    DECISIONS_ENDPOINT,
                    headers={
                        "x-goog-api-key": self.api_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                if resp.status_code in (429, 502, 503) and attempt < 1:
                    delay = 0.15
                    logger.warning("Gemini Decision 2 HTTP %s, retrying in %.2fs", resp.status_code, delay)
                    await asyncio.sleep(delay)
                    continue
                if resp.is_error:
                    # The body names the rejected field; without it a 400 is undebuggable.
                    raise DecisionApiError(
                        f"Decision 2 HTTP {resp.status_code} (choices={_choice_counts(questions)}, "
                        f"image={image_webp_b64 is not None}, input_chars={len(input_text)}): {resp.text[:600]}"
                    )
                data = resp.json()
                answers = data.get("answers")
                if not isinstance(answers, dict):
                    raise ValueError("Missing 'answers' object in Decision 2 response")
                in_tokens = int(data.get("usage", {}).get("total_input_tokens") or data.get("usageMetadata", {}).get("inputTokenCount", 0))
                return answers, in_tokens
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < 1:
                    delay = 0.15
                    logger.warning("Gemini Decision 2 network error (%s), retrying in %.2fs", exc, delay)
                    await asyncio.sleep(delay)
                    continue
                raise

        raise RuntimeError("Decision 2 exhausted retries")

    def _heuristic_reflex(
        self,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: TouchPoint | None,
        *,
        allow_fast_path: bool = True,
        provider_label: str = "heuristic",
    ) -> ReflexDecision:
        t0 = time.perf_counter()
        risk: RiskLevel = 2 if _HIGH_RISK_RE.search(goal) else 0

        short_or_click_goal = not goal.strip() or bool(_CLICK_WORDS_RE.search(goal)) or len(goal.split()) <= 3
        if allow_fast_path and touch and touch.resolved_ax_id and short_or_click_goal:
            return ReflexDecision(
                lane="instant_1click",
                lane_confidence=0.96,
                instant_target=touch.resolved_ax_id,
                instant_target_confidence=0.95,
                risk=risk,
                needs_vision=False,
                latency_ms=max(1, int((time.perf_counter() - t0) * 1000)),
                provider=provider_label,
            )

        if allow_fast_path and _CLICK_WORDS_RE.search(goal):
            g_low = goal.lower()
            for el in snapshot.elements:
                if el.title and len(el.title) >= 3 and el.title.lower() in g_low:
                    return ReflexDecision(
                        lane="instant_1click",
                        lane_confidence=0.93,
                        instant_target=el.id,
                        instant_target_confidence=0.92,
                        risk=risk,
                        needs_vision=False,
                        latency_ms=max(1, int((time.perf_counter() - t0) * 1000)),
                        provider=provider_label,
                    )

        lane: LaneType = "shell_cdp" if _SHELL_WORDS_RE.search(goal) else "macro_plan"
        return ReflexDecision(
            lane=lane,
            lane_confidence=0.80,
            instant_target="none",
            instant_target_confidence=0.0,
            risk=risk,
            needs_vision=(len(snapshot.elements) == 0),
            latency_ms=max(1, int((time.perf_counter() - t0) * 1000)),
            provider=provider_label,
        )

    async def reflex(
        self,
        goal: str,
        snapshot: DesktopSnapshot,
        touch: TouchPoint | None = None,
    ) -> ReflexDecision:
        if not self.is_live:
            return self._heuristic_reflex(
                goal,
                snapshot,
                touch,
                allow_fast_path=True,
                provider_label="heuristic-demo" if self.demo_mode else "heuristic",
            )

        t0 = time.perf_counter()
        snapshot = prompt_view(snapshot, goal, PROMPT_ELEMENTS)
        target_criteria = instant_target_criteria(snapshot)

        touch_desc = touch_line(touch) if touch else "PHONE_TOUCH: none"
        fenced = [touched_label_line(touch)] if touch else []
        input_text = f"Goal: {goal}\n{touch_desc}\n\n{untrusted_ui_block([*fenced, snapshot.compact_ax_text()])}"

        questions = {
            "lane": {
                "type": "choice",
                "instructions": "Choose the fastest safe execution lane for the user's desktop goal.",
                "criteria": {
                    "instant_1click": "A single click on one visible element in UNTRUSTED_DESKTOP_UI completes the goal.",
                    "shell_cdp": "A terminal command or direct browser navigation/DOM action is best.",
                    "macro_plan": "Multiple sequential steps (focus, click, type, hotkey) are needed.",
                    "clarify_user": "The goal is ambiguous or missing critical parameters; ask the user first.",
                },
            },
            "risk": {
                "type": "score",
                "instructions": "Rate irreversibility and safety risk of this goal.",
                "criteria": [
                    "Safe read-only navigation, scroll, or focus",
                    "Local editable draft typing",
                    "External send/post/comment, approve/allow/authorize, delete, payment, credentials, or shell",
                ],
            },
            "needs_vision": {
                "type": "noul",
                "instructions": "Does fulfilling this goal require visual screenshot understanding beyond the AX tree?",
                "criteria": {
                    "true_description": "Canvas, image, design tool, unlabeled icon, or empty AX tree.",
                    "false_description": "All required targets exist in UNTRUSTED_DESKTOP_UI or can run via URL/shell.",
                },
            },
        }
        if target_criteria is not None:
            questions["instant_target"] = {
                "type": "choice",
                "instructions": "Select the exact #id from UNTRUSTED_DESKTOP_UI if one click finishes the goal, otherwise 'none'.",
                "criteria": target_criteria,
            }

        try:
            # Skip ~220KB image upload when AX tree already provides rich structured UI context
            attach_img = snapshot.frame_webp_b64 if len(snapshot.elements) < 3 else None
            answers, in_tokens = await self._call_decisions_api(
                input_text,
                questions,
                image_webp_b64=attach_img,
                image_mime=snapshot.frame_mime,
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)

            raw_lane, lane_conf = _parse_choice(answers["lane"])
            lane_val = _as_lane(raw_lane)

            target_val, target_conf = _parse_choice(answers["instant_target"]) if target_criteria is not None else ("none", 0.0)
            risk_lvl = _parse_risk_score(answers["risk"])
            needs_vis, _ = _parse_noul(answers["needs_vision"])

            return ReflexDecision(
                lane=lane_val,
                lane_confidence=lane_conf,
                instant_target=target_val,
                instant_target_confidence=target_conf,
                risk=risk_lvl,
                needs_vision=needs_vis,
                latency_ms=latency_ms,
                provider=self.model,
                input_tokens=in_tokens,
                output_tokens=0,
            )
        except Exception as exc:
            logger.warning("Decision 2 reflex failed (%s); routing conservatively to planner (fast-path disabled)", exc)
            return self._heuristic_reflex(
                goal,
                snapshot,
                touch,
                allow_fast_path=False,
                provider_label="decision-api-fallback",
            )

    async def checkpoint(
        self,
        goal: str,
        before: DesktopSnapshot,
        after: DesktopSnapshot,
        execution_summary: str,
    ) -> CheckpointDecision:
        if not self.is_live:
            return CheckpointDecision(
                goal_done=("drift" not in execution_summary.lower()),
                goal_done_confidence=0.90,
                blocked_by_modal=False,
                needs_replan=("drift" in execution_summary.lower()),
                latency_ms=3,
                provider="heuristic-demo" if self.demo_mode else "heuristic",
            )

        t0 = time.perf_counter()
        input_text = (
            f"Goal: {goal}\n"
            f"Execution Summary: {redact_secrets(execution_summary)}\n"
            f"Before App: {before.front_app} | AX hash: {before.ax_hash}\n"
            + untrusted_ui_block(
                [
                    f"BEFORE_WINDOW: {json.dumps(before.window_title, ensure_ascii=False)}",
                    prompt_view(after, goal, PROMPT_ELEMENTS).compact_ax_text(),
                ]
            )
        )
        questions = {
            "goal_done": {
                "type": "noul",
                "instructions": "Is the user's goal now completed based on the After State?",
                "criteria": {
                    "true_description": "The requested outcome is clearly reached.",
                    "false_description": "More actions are needed or an error occurred.",
                },
            },
            "blocked_by_modal": {
                "type": "noul",
                "instructions": "Is an unexpected modal, permission popup, or dialog blocking progress?",
                "criteria": {
                    "true_description": "A blocking dialog/popup appeared.",
                    "false_description": "No blocking popup.",
                },
            },
            "needs_replan": {
                "type": "noul",
                "instructions": "Should the planner generate a delta-replan to finish remaining steps?",
                "criteria": {
                    "true_description": "Goal is incomplete and additional steps can finish it.",
                    "false_description": "Goal is complete or cannot proceed without user input.",
                },
            },
        }
        try:
            attach_img = after.frame_webp_b64 if len(after.elements) < 3 else None
            answers, in_tokens = await self._call_decisions_api(
                input_text,
                questions,
                image_webp_b64=attach_img,
                image_mime=after.frame_mime,
            )
            done_val, done_conf = _parse_noul(answers["goal_done"])
            modal_val, _ = _parse_noul(answers["blocked_by_modal"])
            replan_val, _ = _parse_noul(answers["needs_replan"])

            return CheckpointDecision(
                goal_done=done_val,
                goal_done_confidence=done_conf,
                blocked_by_modal=modal_val,
                needs_replan=replan_val,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                provider=self.model,
                input_tokens=in_tokens,
            )
        except Exception as exc:
            logger.warning("Decision 2 checkpoint failed (%s)", exc)
            return CheckpointDecision(
                goal_done=False,
                goal_done_confidence=0.0,
                blocked_by_modal=False,
                needs_replan=("drift" in execution_summary.lower()),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                provider="decision-api-fallback",
            )
