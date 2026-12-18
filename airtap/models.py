"""Canonical Pydantic v2 data structures for Airtap.

Strictly mirrors DATA_STRUCTURES.md.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from airtap.redact import redact_secrets


def now_ms() -> int:
    return int(time.time() * 1000)


def short_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# 1. Perception & Spatial Models
# ---------------------------------------------------------------------------


class TouchPoint(BaseModel):
    x_norm: float = Field(ge=0.0, le=1.0)
    y_norm: float = Field(ge=0.0, le=1.0)
    bbox_norm: list[float] | None = None
    screen_x: int | None = None
    screen_y: int | None = None
    resolved_ax_id: str | None = None
    resolved_label: str | None = None
    timestamp_ms: int = Field(default_factory=now_ms)

    @field_validator("resolved_label")
    @classmethod
    def _mask_label(cls, label: str | None) -> str | None:
        """The touched control's text goes to the planner and the phone, like any screen text."""
        return None if label is None else redact_secrets(label)


class AXNode(BaseModel):
    id: str
    role: str
    title: str = ""
    value: str | None = None
    x: int
    y: int
    w: int
    h: int
    enabled: bool = True
    fingerprint: str = ""
    source: str = "ax"

    @field_validator("title")
    @classmethod
    def _mask_title(cls, title: str) -> str:
        """Screen text leaves the Mac in prompts and events: secrets are masked where it is read."""
        return redact_secrets(title)

    @field_validator("value")
    @classmethod
    def _mask_value(cls, value: str | None) -> str | None:
        return None if value is None else redact_secrets(value)

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    def compact_line(self) -> str:
        val_part = f' val="{self.value[:28]}"' if self.value else ""
        label = self.title[:48] if self.title else "(unnamed)"
        return f'{self.id} {self.role} "{label}"{val_part} @({self.cx},{self.cy})'


class DesktopSnapshot(BaseModel):
    front_app: str = "Unknown"
    bundle_id: str = ""
    window_title: str = ""
    screen_w: int = 1440
    screen_h: int = 900
    ax_hash: str = ""
    elements: list[AXNode] = Field(default_factory=list)
    canvas_bounds: dict[str, int] | None = None
    running_apps: list[str] = Field(default_factory=list)
    installed_apps: list[str] = Field(default_factory=list)
    frame_webp_b64: str | None = None
    frame_mime: str = "image/webp"
    captured_ms: int = 0
    # Static text inside the window, top to bottom: what a planner without a frame reads results and answers from.
    page_text: list[str] = Field(default_factory=list)

    @field_validator("window_title")
    @classmethod
    def _mask_window_title(cls, window_title: str) -> str:
        return redact_secrets(window_title)

    @field_validator("page_text")
    @classmethod
    def _mask_page_text(cls, page_text: list[str]) -> list[str]:
        return [redact_secrets(t) for t in page_text]

    def compact_ax_text(self) -> str:
        lines = [f"APP: {self.front_app} | WINDOW: {self.window_title or '(none)'} | SCREEN: {self.screen_w}x{self.screen_h}pt"]
        if self.canvas_bounds:
            cb = self.canvas_bounds
            lines.append(f"CANVAS_BOUNDS: x={cb.get('x', 0)} y={cb.get('y', 0)} w={cb.get('w', 0)} h={cb.get('h', 0)}")
        if self.running_apps:
            lines.append("RUNNING_APPS: " + ", ".join(self.running_apps[:18]))
        if self.installed_apps:
            lines.append("INSTALLED_APPS: " + ", ".join(self.installed_apps[:45]))
        for el in self.elements:
            lines.append(el.compact_line())
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 2. Hybrid AI Engine Models
# ---------------------------------------------------------------------------

LaneType = Literal["instant_1click", "shell_cdp", "macro_plan", "clarify_user"]
RiskLevel = Literal[0, 1, 2]
StepOp = Literal[
    "focus_app",
    "launch_app",
    "list_apps",
    "open_url",
    "click_ax",
    "click_xy",
    "double_click",
    "right_click",
    "drag",
    "draw_path",
    "type",
    "hotkey",
    "key",
    "scroll",
    "wait_ui",
    "observe",
    "sketch_image",
    "generate_image",
    "shell",
    "say",
    "ask",
    "done",
]


class ReflexDecision(BaseModel):
    lane: LaneType = "macro_plan"
    lane_confidence: float = 0.0
    instant_target: str = "none"
    instant_target_confidence: float = 0.0
    risk: RiskLevel = 0
    needs_vision: bool = False
    latency_ms: int = 0
    provider: str = "heuristic"
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def is_fast_path(self) -> bool:
        return (
            self.lane == "instant_1click"
            and self.lane_confidence >= 0.85
            and self.instant_target != "none"
            and self.instant_target_confidence >= 0.90
            and self.risk < 2
        )


class CheckpointDecision(BaseModel):
    goal_done: bool = True
    goal_done_confidence: float = 0.9
    blocked_by_modal: bool = False
    needs_replan: bool = False
    latency_ms: int = 0
    provider: str = "heuristic"
    input_tokens: int = 0


class ExpectAssertion(BaseModel):
    front_app: str | None = None
    ax_changed: bool | None = None
    contains_text: str | None = None
    url_contains: str | None = None
    wait_ms: int | None = None


class MacroStep(BaseModel):
    id: str = Field(default_factory=lambda: short_id("s"))
    op: StepOp
    app: str | None = None
    url: str | None = None
    ax_id: str | None = None
    ax_fingerprint: str | None = None
    label: str | None = None
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    points: list[list[float]] | None = None
    space: Literal["screen_pt", "screen_norm", "canvas_norm"] = "screen_pt"
    duration_ms: int = 240
    button: Literal["left", "right"] = "left"
    text: str | None = None
    enter: bool = False
    keys: list[str] | None = None
    name: str | None = None
    dx: int = 0
    dy: int = 0
    wait_ms: int = 300
    command: str | None = None
    prompt: str | None = None
    aspect: str | None = None
    reason: str | None = None
    success: bool = True
    risk: RiskLevel = 0
    expect: ExpectAssertion | None = None

    @model_validator(mode="after")
    def _app_ops_name_an_app(self) -> MacroStep:
        # An app step without a name ran as a Finder focus and passed as done (live use, 2026-12-17); now
        # the planner's schema repair asks the model again.
        if self.op in ("focus_app", "launch_app") and not (self.app or "").strip():
            raise ValueError(f"{self.op} needs 'app'")
        return self


class MacroPlan(BaseModel):
    plan_id: str = Field(default_factory=lambda: short_id("pln"))
    goal: str
    summary: str = ""
    lane: LaneType = "macro_plan"
    steps: list[MacroStep] = Field(default_factory=list)
    done: bool = False
    cache_prefix_sha256: str = ""
    cache_hit_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    model: str = "demo"
    cost_usd: float = 0.0

    @property
    def cache_hit_pct(self) -> float:
        if self.prompt_tokens <= 0:
            return 0.0
        return round((self.cache_hit_tokens / self.prompt_tokens) * 100.0, 1)


# ---------------------------------------------------------------------------
# 3. Prompt Cache Partition Contract
# ---------------------------------------------------------------------------


class PromptCachePartition(BaseModel):
    prefix_sha256: str
    frozen_system_prompt: str
    dynamic_user_message: str


# ---------------------------------------------------------------------------
# 4. Safety, Approval & WebSocket Wire Protocol
# ---------------------------------------------------------------------------


class ApprovalRequest(BaseModel):
    approval_id: str = Field(default_factory=lambda: short_id("apr"))
    plan_id: str
    step_id: str
    title: str
    detail: str
    risk: RiskLevel = 2
    op: str
    timeout_s: int = 45
    screenshot_b64: str | None = None
    screenshot_mime: str = "image/jpeg"

    @field_validator("title", "detail")
    @classmethod
    def _mask_text(cls, text: str) -> str:
        """The request goes to the phone and server.log; a typed key or token in it is masked."""
        return redact_secrets(text)


class SavedRoutine(BaseModel):
    goal_key: str
    goal_original: str
    app_context: str
    steps: list[MacroStep]
    hits: int = 1
    updated_ms: int = Field(default_factory=now_ms)


AgentCursorKind = Literal["click", "double_click", "right_click", "drag", "draw", "scroll", "type", "key", "status"]


class AgentCursorEvent(BaseModel):
    """Display-only position of the agent's own cursor, broadcast as ``agent_cursor``.

    Coordinates are global screen points (top-left origin of the main display), the
    same space the daemon injects in. ``x``/``y`` are None for actions without a
    position (typing, hotkeys, app launches): the cursor stays put and shows ``label``.
    ``path`` (drag/draw) is the route the pointer follows over ``duration_ms``.
    """

    kind: AgentCursorKind
    x: float | None = None
    y: float | None = None
    path: list[list[float]] = Field(default_factory=list)
    duration_ms: int = 0
    label: str = ""
    screen_w: int = 0
    screen_h: int = 0
    seq: int = 0


class WSEnvelope(BaseModel):
    type: str
    ts_ms: int = Field(default_factory=now_ms)
    payload: dict[str, Any] = Field(default_factory=dict)
