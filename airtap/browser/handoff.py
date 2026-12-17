"""Challenge detection and Human Handoff Engine for Airtap's isolated browser workspace.

Security & compliance policy:
Airtap NEVER attempts to bypass CAPTCHA, reCAPTCHA, Cloudflare Turnstile/Managed
Challenges, passkey prompts, or 2FA programmatically. Instead, ``ChallengeDetector``
identifies verification walls and ``HumanHandoffEngine`` pauses browser execution
so the user can complete verification from the iPhone live view and resume cleanly.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

HandoffReason = Literal[
    "cloudflare_challenge",
    "recaptcha",
    "hcaptcha",
    "two_factor_auth",
    "passkey_prompt",
    "payment_confirmation",
    "login_required",
]

HandoffState = Literal[
    "pending",
    "in_progress",
    "completed",
    "cancelled",
    "timed_out",
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def extract_domain(url: str) -> str:
    """Return the normalized lowercase hostname for a URL, or an empty string."""
    parsed = urlparse(url)
    return (parsed.hostname or "").lower()


class HandoffRequest(BaseModel):
    """Structured state for a single human-in-the-loop browser handoff."""

    handoff_id: str = Field(default_factory=lambda: f"ho_{uuid.uuid4().hex[:12]}")
    task_id: str
    tab_id: str
    url: str
    domain: str
    reason: HandoffReason
    title: str
    instructions: str
    state: HandoffState = "pending"
    created_ms: int = Field(default_factory=_now_ms)
    timeout_s: float = Field(default=300.0, gt=0.0)
    resolved_ms: int | None = None


class HandoffError(RuntimeError):
    """Base error for Human Handoff Engine failures."""


class HandoffIncompleteError(HandoffError):
    """Raised when a handoff finishes without user completion (cancelled or timed out)."""

    def __init__(self, request: HandoffRequest) -> None:
        self.request = request
        super().__init__(f"Human handoff {request.handoff_id} ({request.reason}) ended in state '{request.state}'")


HandoffEventCallback = Callable[[str, HandoffRequest], Awaitable[None] | None]


_DEFAULT_TITLES: dict[HandoffReason, str] = {
    "cloudflare_challenge": "Cloudflare verification required",
    "recaptcha": "reCAPTCHA verification required",
    "hcaptcha": "hCaptcha verification required",
    "two_factor_auth": "Two-factor authentication required",
    "passkey_prompt": "Passkey confirmation required",
    "payment_confirmation": "Payment confirmation required",
    "login_required": "Sign-in required",
}


def default_handoff_title(reason: HandoffReason) -> str:
    """Return a concise UI title for a handoff reason."""
    return _DEFAULT_TITLES[reason]


def default_handoff_instructions(reason: HandoffReason, domain: str) -> str:
    """Return clear, user-facing instructions for the iPhone handoff sheet."""
    target = domain or "this page"
    instructions: dict[HandoffReason, str] = {
        "cloudflare_challenge": f"Complete the Cloudflare verification on {target}, then tap Resume.",
        "recaptcha": f"Complete the reCAPTCHA challenge on {target}, then tap Resume.",
        "hcaptcha": f"Complete the hCaptcha challenge on {target}, then tap Resume.",
        "two_factor_auth": f"Enter your two-factor authentication code on {target}, then tap Resume.",
        "passkey_prompt": f"Approve the passkey prompt for {target} on your device, then tap Resume.",
        "payment_confirmation": f"Review and confirm the payment details on {target}, then tap Resume.",
        "login_required": f"Sign in to {target} in the live view, then tap Resume.",
    }
    return instructions[reason]


class ChallengeDetector:
    """Detects bot challenges, 2FA/passkey prompts, payment confirmations, and login walls."""

    _CLOUDFLARE_RE = re.compile(
        r"(challenges\.cloudflare\.com|cf-turnstile|cf_chl_opt|cf-challenge|cdn-cgi/challenge-platform|"
        r"just a moment\.{0,3}|checking your browser|attention required!\s*\|\s*cloudflare)",
        re.IGNORECASE,
    )
    _RECAPTCHA_RE = re.compile(
        r"(g-recaptcha|google\.com/recaptcha|recaptcha/api|recaptcha-anchor|recaptcha_challenge)",
        re.IGNORECASE,
    )
    _HCAPTCHA_RE = re.compile(
        r"(h-captcha|hcaptcha\.com|data-hcaptcha|hcaptcha-box|hcaptcha-response)",
        re.IGNORECASE,
    )
    _PASSKEY_RE = re.compile(
        r"(navigator\.credentials\.get|webauthn|sign in with a passkey|passkey[_ -]?prompt|use a passkey|fido2)",
        re.IGNORECASE,
    )
    _TWO_FACTOR_RE = re.compile(
        r"(one-time-code|two[- ]factor|2fa|totp|authenticator app|verification code|"
        r"6-digit code|sms code|mfa[_ -]?code|enter[_ -]?otp|/2fa\b|/mfa\b|/two-factor\b)",
        re.IGNORECASE,
    )
    _PAYMENT_RE = re.compile(
        r"(checkout\.stripe\.com|js\.stripe\.com|cc-number|cc-csc|card-number|"
        r"complete purchase|confirm payment|place order|3d secure|/checkout\b|/payment\b)",
        re.IGNORECASE,
    )
    _LOGIN_RE = re.compile(
        r"(type=[\"']password[\"']|current-password|autocomplete=[\"']current-password[\"']|"
        r"/login\b|/signin\b|/sign-in\b|/auth/login\b|\bsign in\b|\blog in\b)",
        re.IGNORECASE,
    )

    def detect(
        self,
        *,
        url: str = "",
        title: str = "",
        dom_markers: Sequence[str] = (),
        html_snippet: str = "",
    ) -> HandoffReason | None:
        """Inspect page metadata and DOM markers and return a ``HandoffReason`` if human help is needed."""
        combined = "\n".join([url, title, *dom_markers, html_snippet])
        if not combined.strip():
            return None

        if self._CLOUDFLARE_RE.search(combined):
            return "cloudflare_challenge"
        if self._RECAPTCHA_RE.search(combined):
            return "recaptcha"
        if self._HCAPTCHA_RE.search(combined):
            return "hcaptcha"
        if self._PASSKEY_RE.search(combined):
            return "passkey_prompt"
        if self._TWO_FACTOR_RE.search(combined):
            return "two_factor_auth"
        if self._PAYMENT_RE.search(combined):
            return "payment_confirmation"
        if self._LOGIN_RE.search(combined):
            return "login_required"
        return None


class HumanHandoffEngine:
    """Pauses browser automation for human verification and resumes cleanly on completion."""

    def __init__(
        self,
        on_event: HandoffEventCallback | None = None,
        default_timeout_s: float = 300.0,
    ) -> None:
        if default_timeout_s <= 0:
            raise ValueError("default_timeout_s must be positive")
        self._on_event = on_event
        self._default_timeout_s = default_timeout_s
        self._requests: dict[str, HandoffRequest] = {}
        self._events: dict[str, asyncio.Event] = {}

    async def _emit(self, event_name: str, request: HandoffRequest) -> None:
        if self._on_event is None:
            return
        result = self._on_event(event_name, request)
        if result is not None:
            await result

    async def request_handoff(
        self,
        *,
        task_id: str,
        tab_id: str,
        url: str,
        reason: HandoffReason,
        title: str | None = None,
        instructions: str | None = None,
        timeout_s: float | None = None,
    ) -> HandoffRequest:
        """Emit ``handoff_required`` and pause until completed, cancelled, or timed out."""
        domain = extract_domain(url)
        effective_timeout = self._default_timeout_s if timeout_s is None else timeout_s
        request = HandoffRequest(
            task_id=task_id,
            tab_id=tab_id,
            url=url,
            domain=domain,
            reason=reason,
            title=title or default_handoff_title(reason),
            instructions=instructions or default_handoff_instructions(reason, domain),
            timeout_s=effective_timeout,
        )
        gate = asyncio.Event()
        self._requests[request.handoff_id] = request
        self._events[request.handoff_id] = gate

        await self._emit("handoff_required", request)

        try:
            await asyncio.wait_for(gate.wait(), timeout=effective_timeout)
        except TimeoutError:
            if request.state in ("pending", "in_progress"):
                request.state = "timed_out"
                request.resolved_ms = _now_ms()
            await self._emit("handoff_timed_out", request)
            return request
        finally:
            self._events.pop(request.handoff_id, None)

        if request.state == "completed":
            await self._emit("handoff_completed", request)
        elif request.state == "cancelled":
            await self._emit("handoff_cancelled", request)
        return request

    def mark_in_progress(self, handoff_id: str) -> HandoffRequest:
        """Mark a pending handoff as actively being handled by the user."""
        request = self._get_or_raise(handoff_id)
        if request.state == "pending":
            request.state = "in_progress"
        return request

    def complete_handoff(self, handoff_id: str) -> HandoffRequest:
        """Resolve a paused handoff as completed and wake the awaiting task."""
        request = self._get_or_raise(handoff_id)
        if request.state in ("pending", "in_progress"):
            request.state = "completed"
            request.resolved_ms = _now_ms()
            gate = self._events.get(handoff_id)
            if gate is not None:
                gate.set()
        return request

    def cancel_handoff(self, handoff_id: str) -> HandoffRequest:
        """Cancel a paused handoff and wake the awaiting task."""
        request = self._get_or_raise(handoff_id)
        if request.state in ("pending", "in_progress"):
            request.state = "cancelled"
            request.resolved_ms = _now_ms()
            gate = self._events.get(handoff_id)
            if gate is not None:
                gate.set()
        return request

    def get_handoff(self, handoff_id: str) -> HandoffRequest | None:
        """Return a handoff request by ID, or ``None`` if unknown."""
        return self._requests.get(handoff_id)

    def list_pending(self) -> list[HandoffRequest]:
        """Return all currently active (pending or in-progress) handoffs."""
        return [req for req in self._requests.values() if req.state in ("pending", "in_progress")]

    def list_handoffs(self) -> list[HandoffRequest]:
        """Return all recorded handoff requests."""
        return list(self._requests.values())

    def _get_or_raise(self, handoff_id: str) -> HandoffRequest:
        request = self._requests.get(handoff_id)
        if request is None:
            raise KeyError(f"Unknown handoff_id: {handoff_id}")
        return request
