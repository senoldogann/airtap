"""SVG line art from the planner model: path parsing, transforms, normalisation, and the executor's use of it."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

import pytest

from airtap.engine.svg_lineart import (
    SVG_LINE_ART_SYSTEM_PROMPT,
    LineArtError,
    extract_svg,
    parse_transform,
    path_strokes,
    svg_line_art,
)
from airtap.models import DesktopSnapshot, MacroPlan, MacroStep
from airtap.os import executor as executor_module
from airtap.os.executor import SpeculativeExecutor, sketch_target_box
from airtap.os.perception import AXInspector
from tests.test_sketch import _FakeDaemon

_FLOWER = (
    "Here you go:\n```svg\n"
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000">'
    '<path d="M500 900 L500 500" stroke="black" fill="none"/>'
    '<path d="M500 500 C400 300 600 300 500 500 Z" stroke="black" fill="none"/>'
    '<g transform="translate(100 0)"><circle cx="400" cy="420" r="40"/></g>'
    '<path d="M300 900 h400 v-60 h-400 z"/>'
    "</svg>\n```"
)


def _close(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return math.isclose(a[0], b[0], abs_tol=1e-6) and math.isclose(a[1], b[1], abs_tol=1e-6)


def test_lines_relative_moves_and_closepath_make_one_stroke_per_subpath() -> None:
    strokes = path_strokes("M10 10 l10 0 v10 H10 z m50 0 L70 60", 1.0)
    assert len(strokes) == 2
    assert all(_close(p, q) for p, q in zip(strokes[0], [(10, 10), (20, 10), (20, 20), (10, 20), (10, 10)], strict=True))
    # After z the pen is back at the subpath start, so the relative m starts at (60, 10).
    assert _close(strokes[1][0], (60, 10)) and _close(strokes[1][-1], (70, 60))


def test_curves_end_on_their_endpoints_and_compact_arc_flags_parse() -> None:
    cubic = path_strokes("M0 0 C0 100 100 100 100 0", 1.0)[0]
    assert _close(cubic[0], (0, 0)) and _close(cubic[-1], (100, 0)) and len(cubic) > 10
    quad = path_strokes("M0 0 q50 100 100 0", 1.0)[0]
    assert _close(quad[-1], (100, 0)) and max(y for _, y in quad) > 40
    # "a5 5 0 0110 0": flags 0 and 1 written without separators, then the endpoint (10, 0): a half circle.
    arc = path_strokes("M0 0 a5 5 0 0110 0", 0.5)[0]
    assert _close(arc[-1], (10, 0)) and len(arc) > 5
    assert all(math.isclose(math.dist(p, (5, 0)), 5, rel_tol=0.02) for p in arc)
    # Radii too small for the chord are scaled up (SVG F.6.6), so the same half circle comes out.
    small = path_strokes("M0 0 A1 1 0 0 1 10 0", 0.5)[0]
    assert all(math.isclose(math.dist(p, (5, 0)), 5, rel_tol=0.02) for p in small)


def test_transforms_compose_in_document_order() -> None:
    m = parse_transform("translate(10 20) scale(2)")
    # x' = 2x + 10, y' = 2y + 20
    assert m == pytest.approx((2.0, 0.0, 0.0, 2.0, 10.0, 20.0))
    r = parse_transform("rotate(90)")
    assert r == pytest.approx((0.0, 1.0, -1.0, 0.0, 0.0, 0.0), abs=1e-9)


def test_model_answer_becomes_normalised_strokes_with_the_drawing_aspect() -> None:
    art = svg_line_art(_FLOWER)
    assert art.svg.startswith("<svg") and art.svg.endswith("</svg>")
    points = [p for s in art.drawing.strokes for p in s]
    assert all(-1e-9 <= c <= 1 + 1e-9 for p in points for c in p)
    assert min(x for x, _ in points) == pytest.approx(0) and max(y for _, y in points) == pytest.approx(1)
    # Ink spans x 300..700 (the base) and y 350 (the petal's top) ..900; the translated circle stays inside.
    assert art.drawing.aspect == pytest.approx(400 / 550, rel=0.01)


@pytest.mark.parametrize(
    "answer",
    ["I cannot draw that.", "<svg viewBox='0 0 10 10'><path d='M1 1 L2'</svg>", "<svg viewBox='0 0 10 10'><text>hi</text></svg>"],
)
def test_answers_without_a_drawable_svg_raise(answer: str) -> None:
    with pytest.raises(LineArtError):
        svg_line_art(answer)


def test_extract_svg_ignores_surrounding_prose() -> None:
    assert extract_svg("sure! <SVG viewBox='0 0 1 1'></SVG> done") == "<SVG viewBox='0 0 1 1'></SVG>"


async def test_sketch_image_without_an_image_model_draws_the_planner_svg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor_module, "GENERATED_IMAGE_DIR", tmp_path)
    daemon = _FakeDaemon()
    asked: list[tuple[str, str]] = []

    async def writer(system: str, user: str) -> str:
        asked.append((system, user))
        return _FLOWER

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
        image_client=None,
        line_art_writer=writer,
    )
    snap = DesktopSnapshot(
        front_app="Google Chrome",
        bundle_id="com.google.Chrome",
        screen_w=1440,
        screen_h=900,
        canvas_bounds={"x": 0, "y": 80, "w": 1440, "h": 800},
    )
    plan = MacroPlan(goal="draw", steps=[MacroStep(op="sketch_image", prompt="an orchid")])
    res = await executor.execute_plan(plan, snap, abort_event=asyncio.Event())
    assert res.completed_steps == 1, res.step_logs
    assert asked == [(SVG_LINE_ART_SYSTEM_PROMPT, "Draw: an orchid")]
    assert len(daemon.strokes) >= 3
    bx, by, bw, bh = sketch_target_box(snap)
    for stroke in daemon.strokes:
        for x, y in stroke:
            assert bx - 0.5 <= x <= bx + bw + 0.5
            assert by - 0.5 <= y <= by + bh + 0.5
    assert [p.suffix for p in tmp_path.iterdir()] == [".svg"]
    assert daemon.pointer == (12.0, 34.0)
