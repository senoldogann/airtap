"""sketch_image pipeline: line-art tracing, coordinate spaces, and stroke replay."""

from __future__ import annotations

import asyncio
import io
import os
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from airtap.engine.imagegen import GEMINI_IMAGE_MODEL, GeminiImageClient, GeneratedImage, line_art_prompt
from airtap.engine.linetrace import TraceSettings, catmull_rom, trace_line_art
from airtap.models import AgentCursorEvent, DesktopSnapshot, MacroPlan, MacroStep
from airtap.os import executor as executor_module
from airtap.os.executor import _SKETCH_TRACE, SpeculativeExecutor, resolve_space, sketch_target_box
from airtap.os.perception import AXInspector


def _synthetic_line_art() -> bytes:
    img = Image.new("RGB", (800, 450), "white")
    draw = ImageDraw.Draw(img)
    draw.ellipse((100, 100, 300, 300), outline="black", width=4)
    draw.ellipse((500, 100, 700, 300), outline="black", width=4)
    draw.line((150, 380, 650, 380), fill="black", width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_trace_line_art_returns_normalised_ordered_strokes() -> None:
    settings = TraceSettings(
        work_width=800, ink_threshold=150, smooth_radius=3, simplify_px=0.9, min_stroke_px=6.0, join_gap_px=2.5, max_strokes=100
    )
    drawing = trace_line_art(_synthetic_line_art(), settings)
    assert 3 <= len(drawing.strokes) <= 12
    assert all(0.0 <= c <= 1.0 for s in drawing.strokes for p in s for c in p)
    assert drawing.aspect > 1.5  # ink box is ~600x284


def test_catmull_rom_passes_through_vertices() -> None:
    pts = [(0.0, 0.0), (50.0, 40.0), (100.0, 0.0)]
    curve = catmull_rom(pts, 4.0)
    assert curve[0] == pts[0] and curve[-1] == pts[-1]
    assert any(abs(x - 50.0) < 1e-6 and abs(y - 40.0) < 1e-6 for x, y in curve)
    assert len(curve) > 20


def test_resolve_space_treats_unspecified_normalised_coords_as_screen_norm() -> None:
    assert resolve_space(MacroStep(op="click_xy", x=0.5, y=0.3)) == "screen_norm"
    assert resolve_space(MacroStep(op="click_xy", x=640, y=300)) == "screen_pt"
    assert resolve_space(MacroStep(op="click_xy", x=0.5, y=0.3, space="canvas_norm")) == "canvas_norm"
    assert resolve_space(MacroStep(op="draw_path", points=[[0.1, 0.2], [0.3, 0.4]])) == "screen_norm"


class _FakeImageClient:
    async def generate(self, prompt: str, aspect_ratio: str) -> GeneratedImage:
        return GeneratedImage(data=_synthetic_line_art(), mime="image/png", model="fake", latency_ms=1)


class _FakeDaemon:
    """Records strokes and tracks where the real pointer is, like CGEvent posting does."""

    def __init__(self) -> None:
        self.strokes: list[list[list[float]]] = []
        self.pointer: tuple[float, float] = (12.0, 34.0)

    async def draw_path(self, points: list[list[float]], *, duration_ms: int, button: str) -> dict[str, Any]:
        self.strokes.append(points)
        self.pointer = (points[-1][0], points[-1][1])
        return {"ok": True}

    async def pointer_get(self) -> dict[str, Any]:
        return {"ok": True, "x": self.pointer[0], "y": self.pointer[1]}

    async def pointer_move(self, x: float, y: float) -> dict[str, Any]:
        self.pointer = (x, y)
        return {"ok": True}

    async def front_app(self) -> dict[str, Any]:
        return {"ok": True, "front_app": "Chrome", "bundle_id": "com.google.Chrome"}


async def test_sketch_image_replays_every_stroke_inside_canvas_margins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor_module, "GENERATED_IMAGE_DIR", tmp_path)
    daemon = _FakeDaemon()
    cursor_events: list[AgentCursorEvent] = []
    inspector = AXInspector(demo_mode=False)

    async def fresh_snapshot(*_args: Any, **_kwargs: Any) -> DesktopSnapshot:
        return snap

    inspector.snapshot_async = fresh_snapshot  # type: ignore[method-assign]  # no real AX in tests
    executor = SpeculativeExecutor(
        inspector,
        dry_run=False,
        yolo_mode=True,
        step_pacing_ms=0,
        daemon=daemon,  # type: ignore[arg-type]  # duck-typed fake of NativeDaemonClient
        image_client=_FakeImageClient(),  # type: ignore[arg-type]  # duck-typed fake
        cursor_sink=cursor_events.append,
    )
    snap = DesktopSnapshot(
        front_app="Google Chrome",
        bundle_id="com.google.Chrome",
        screen_w=1440,
        screen_h=900,
        canvas_bounds={"x": 0, "y": 80, "w": 1440, "h": 800},
    )
    plan = MacroPlan(goal="draw", steps=[MacroStep(op="sketch_image", prompt="two wheels")])
    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event())
    assert res.completed_steps == 1, res.step_logs
    assert len(daemon.strokes) >= 3
    bx, by, bw, bh = sketch_target_box(snap)
    for stroke in daemon.strokes:
        for x, y in stroke:
            assert bx - 0.5 <= x <= bx + bw + 0.5
            assert by - 0.5 <= y <= by + bh + 0.5
    # The agent's own cursor follows every stroke; the user's pointer ends where it started.
    draw_events = [e for e in cursor_events if e.kind == "draw"]
    assert len(draw_events) == len(daemon.strokes)
    assert [e.seq for e in cursor_events] == sorted(e.seq for e in cursor_events)
    assert daemon.pointer == (12.0, 34.0)


@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="needs GEMINI_API_KEY for the real image model")
async def test_real_gemini_line_art_traces_into_hundreds_of_strokes() -> None:
    client = GeminiImageClient(os.environ["GEMINI_API_KEY"], GEMINI_IMAGE_MODEL, attempts=2, timeout_s=60.0)
    image = await client.generate(line_art_prompt("a Porsche 911 Carrera, side profile view"), "16:9")
    drawing = trace_line_art(image.data, _SKETCH_TRACE)
    assert 60 <= len(drawing.strokes) <= _SKETCH_TRACE.max_strokes
