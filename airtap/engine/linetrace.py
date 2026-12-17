"""Turn a black-on-white line drawing into ordered pen strokes.

Pure functions only: image bytes in, normalized polylines out. The executor maps the
result into screen points and replays each stroke with the native mouse daemon, so a
generated reference drawing can be physically re-drawn in any canvas app (Excalidraw,
jspaint, Preview markup, ...).

Pipeline: grayscale -> threshold -> crop -> Zhang-Suen thinning -> greedy skeleton walk
-> Ramer-Douglas-Peucker simplification -> short-stroke filter -> nearest-neighbour
ordering -> normalisation to 0..1 inside the ink bounding box (aspect preserved).
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
from PIL import Image

BoolGrid = npt.NDArray[np.bool_]
Point = tuple[float, float]
Stroke = list[Point]

# 8-neighbourhood offsets (dy, dx); orthogonal first so walks prefer straight moves.
_NEIGHBOURS: tuple[tuple[int, int], ...] = (
    (-1, 0),
    (0, 1),
    (1, 0),
    (0, -1),
    (-1, 1),
    (1, 1),
    (1, -1),
    (-1, -1),
)


class LineTraceError(ValueError):
    """Raised when an image contains no traceable line art."""


@dataclass(frozen=True)
class TraceSettings:
    work_width: int
    ink_threshold: int
    smooth_radius: int
    simplify_px: float
    min_stroke_px: float
    join_gap_px: float
    max_strokes: int


@dataclass(frozen=True)
class TracedDrawing:
    """Strokes in 0..1 coordinates of the ink bounding box; ``aspect`` is width / height."""

    strokes: list[Stroke]
    aspect: float
    total_points: int


def load_ink_mask(image_bytes: bytes, work_width: int, ink_threshold: int) -> BoolGrid:
    """Decode an image and return True where the pixel is dark ink, cropped to the ink."""
    with Image.open(io.BytesIO(image_bytes)) as raw:
        gray = raw.convert("L")
        if gray.width > work_width:
            height = max(1, round(gray.height * work_width / gray.width))
            gray = gray.resize((work_width, height), Image.Resampling.LANCZOS)
        pixels = np.asarray(gray, dtype=np.uint8)
    mask: BoolGrid = pixels < ink_threshold
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        raise LineTraceError("image contains no dark line art to trace")
    pad = 2
    y0, y1 = max(0, int(ys.min()) - pad), min(mask.shape[0], int(ys.max()) + pad + 1)
    x0, x1 = max(0, int(xs.min()) - pad), min(mask.shape[1], int(xs.max()) + pad + 1)
    return mask[y0:y1, x0:x1].copy()


def _neighbour_planes(grid: BoolGrid) -> list[npt.NDArray[np.uint8]]:
    """P2..P9 of the Zhang-Suen paper (clockwise from north) as uint8 planes."""
    p = np.pad(grid, 1).astype(np.uint8)
    h, w = grid.shape
    offsets = ((0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0), (0, 0))
    return [p[dy : dy + h, dx : dx + w] for dy, dx in offsets]


def thin(mask: BoolGrid) -> BoolGrid:
    """Zhang-Suen thinning: reduce strokes to a one-pixel-wide skeleton."""
    grid = mask.copy()
    while True:
        changed = False
        for sub_iteration in (0, 1):
            p2, p3, p4, p5, p6, p7, p8, p9 = _neighbour_planes(grid)
            neighbours = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
            ring = (p2, p3, p4, p5, p6, p7, p8, p9, p2)
            transitions = sum(((ring[i] == 0) & (ring[i + 1] == 1)).astype(np.uint8) for i in range(8))
            if sub_iteration == 0:
                cond = ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0)
            else:
                cond = ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0)
            remove = grid & (neighbours >= 2) & (neighbours <= 6) & (transitions == 1) & cond
            if remove.any():
                grid = grid & ~remove
                changed = True
        if not changed:
            return grid


def _degree(skeleton: BoolGrid) -> npt.NDArray[np.uint8]:
    planes = _neighbour_planes(skeleton)
    total = np.zeros(skeleton.shape, dtype=np.uint8)
    for plane in planes:
        total = total + plane
    return total


def walk_skeleton(skeleton: BoolGrid) -> list[list[tuple[int, int]]]:
    """Cover every skeleton pixel with pixel paths, starting at free ends, then loops."""
    h, w = skeleton.shape
    visited = np.zeros_like(skeleton)
    degree = _degree(skeleton)
    ends = [tuple(int(v) for v in yx) for yx in np.argwhere(skeleton & (degree == 1))]
    rest = [tuple(int(v) for v in yx) for yx in np.argwhere(skeleton & (degree != 1))]
    paths: list[list[tuple[int, int]]] = []

    def on(y: int, x: int) -> bool:
        return 0 <= y < h and 0 <= x < w and bool(skeleton[y, x])

    for start in [*ends, *rest]:
        sy, sx = start
        if visited[sy, sx]:
            continue
        path = [(sy, sx)]
        visited[sy, sx] = True
        dy_prev, dx_prev = 0, 0
        while True:
            cy, cx = path[-1]
            best: tuple[int, int] | None = None
            best_score = -10.0
            for dy, dx in _NEIGHBOURS:
                ny, nx = cy + dy, cx + dx
                if not on(ny, nx) or visited[ny, nx]:
                    continue
                score = float(dy * dy_prev + dx * dx_prev) - 0.01 * (abs(dy) + abs(dx))
                if score > best_score:
                    best, best_score = (ny, nx), score
            if best is None:
                break
            dy_prev, dx_prev = best[0] - cy, best[1] - cx
            visited[best] = True
            path.append(best)
        # Close the one-pixel gap to an already drawn junction or loop start.
        ty, tx = path[-1]
        prev = path[-2] if len(path) >= 2 else None
        for dy, dx in _NEIGHBOURS:
            ny, nx = ty + dy, tx + dx
            if on(ny, nx) and visited[ny, nx] and (ny, nx) != prev and (ny, nx) not in path[-3:]:
                path.append((ny, nx))
                break
        paths.append(path)
    return paths


def simplify(points: list[Point], epsilon: float) -> list[Point]:
    """Ramer-Douglas-Peucker polyline simplification (iterative)."""
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack: list[tuple[int, int]] = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        (x0, y0), (x1, y1) = points[first], points[last]
        dx, dy = x1 - x0, y1 - y0
        norm = (dx * dx + dy * dy) ** 0.5
        max_dist, index = -1.0, -1
        for i in range(first + 1, last):
            px, py = points[i]
            if norm == 0.0:
                dist = ((px - x0) ** 2 + (py - y0) ** 2) ** 0.5
            else:
                dist = abs(dy * px - dx * py + x1 * y0 - y1 * x0) / norm
            if dist > max_dist:
                max_dist, index = dist, i
        if index != -1 and max_dist > epsilon:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [p for p, k in zip(points, keep, strict=True) if k]


def smooth(points: list[Point], radius: int) -> list[Point]:
    """Moving-average smoothing that keeps both endpoints fixed (removes pixel staircases)."""
    n = len(points)
    if n < 3 or radius <= 0:
        return list(points)
    out: list[Point] = [points[0]]
    for i in range(1, n - 1):
        r = min(radius, i, n - 1 - i)
        window = points[i - r : i + r + 1]
        out.append(
            (
                sum(p[0] for p in window) / len(window),
                sum(p[1] for p in window) / len(window),
            )
        )
    out.append(points[-1])
    return out


def catmull_rom(points: list[Point], step_px: float) -> list[Point]:
    """Centripetal Catmull-Rom spline through every control point (no overshoot loops).

    Turns a handful of hand-placed vertices into a smooth curve sampled about every
    ``step_px`` units, so a 5-point petal reads as a petal instead of a diamond.
    """
    if len(points) < 3 or step_px <= 0:
        return list(points)
    pts = [points[0], *points, points[-1]]
    out: list[Point] = [points[0]]

    def knot(t: float, a: Point, b: Point) -> float:
        d = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.25
        return t + max(d, 1e-6)

    for i in range(1, len(pts) - 2):
        p0, p1, p2, p3 = pts[i - 1], pts[i], pts[i + 1], pts[i + 2]
        t0 = 0.0
        t1 = knot(t0, p0, p1)
        t2 = knot(t1, p1, p2)
        t3 = knot(t2, p2, p3)
        seg_len = ((p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2) ** 0.5
        n = max(1, int(seg_len / step_px))
        for k in range(1, n + 1):
            t = t1 + (t2 - t1) * k / n
            a1 = _lerp(p0, p1, (t1 - t) / (t1 - t0), (t - t0) / (t1 - t0))
            a2 = _lerp(p1, p2, (t2 - t) / (t2 - t1), (t - t1) / (t2 - t1))
            a3 = _lerp(p2, p3, (t3 - t) / (t3 - t2), (t - t2) / (t3 - t2))
            b1 = _lerp(a1, a2, (t2 - t) / (t2 - t0), (t - t0) / (t2 - t0))
            b2 = _lerp(a2, a3, (t3 - t) / (t3 - t1), (t - t1) / (t3 - t1))
            out.append(_lerp(b1, b2, (t2 - t) / (t2 - t1), (t - t1) / (t2 - t1)))
    return out


def _lerp(a: Point, b: Point, wa: float, wb: float) -> Point:
    return (a[0] * wa + b[0] * wb, a[1] * wa + b[1] * wb)


def stroke_length(stroke: Stroke) -> float:
    return sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(stroke, stroke[1:], strict=False))


def order_strokes(strokes: list[Stroke]) -> list[Stroke]:
    """Greedy nearest-neighbour ordering (reversing strokes when shorter) to cut pen travel."""
    remaining = list(strokes)
    ordered: list[Stroke] = []
    cursor: Point = (0.0, 0.0)
    while remaining:
        best_i, best_rev, best_d = 0, False, float("inf")
        for i, s in enumerate(remaining):
            d_start = (s[0][0] - cursor[0]) ** 2 + (s[0][1] - cursor[1]) ** 2
            d_end = (s[-1][0] - cursor[0]) ** 2 + (s[-1][1] - cursor[1]) ** 2
            if d_start < best_d:
                best_i, best_rev, best_d = i, False, d_start
            if d_end < best_d:
                best_i, best_rev, best_d = i, True, d_end
        chosen = remaining.pop(best_i)
        if best_rev:
            chosen = list(reversed(chosen))
        ordered.append(chosen)
        cursor = chosen[-1]
    return ordered


def join_strokes(ordered: list[Stroke], max_gap: float) -> list[Stroke]:
    """Merge consecutive strokes whose end/start touch: fewer pen lifts, no dashed look."""
    if not ordered:
        return []
    merged: list[Stroke] = [list(ordered[0])]
    for stroke in ordered[1:]:
        last = merged[-1]
        gap = ((stroke[0][0] - last[-1][0]) ** 2 + (stroke[0][1] - last[-1][1]) ** 2) ** 0.5
        if gap <= max_gap:
            last.extend(stroke[1:] if gap == 0.0 else stroke)
        else:
            merged.append(list(stroke))
    return merged


def trace_line_art(image_bytes: bytes, settings: TraceSettings) -> TracedDrawing:
    """Full pipeline: image bytes -> ordered strokes normalised to the ink bounding box."""
    mask = load_ink_mask(image_bytes, settings.work_width, settings.ink_threshold)
    skeleton = thin(mask)
    pixel_paths = walk_skeleton(skeleton)
    strokes: list[Stroke] = []
    for path in pixel_paths:
        pts: Stroke = [(float(x), float(y)) for y, x in path]
        if stroke_length(pts) < settings.min_stroke_px:
            continue
        strokes.append(simplify(smooth(pts, settings.smooth_radius), settings.simplify_px))
    if not strokes:
        raise LineTraceError("no strokes survived tracing; image is empty or too noisy")
    strokes.sort(key=stroke_length, reverse=True)
    strokes = strokes[: settings.max_strokes]
    ordered = join_strokes(order_strokes(strokes), settings.join_gap_px)
    h, w = mask.shape
    normalized = [[(x / w, y / h) for x, y in s] for s in ordered]
    return TracedDrawing(
        strokes=normalized,
        aspect=w / h,
        total_points=sum(len(s) for s in normalized),
    )


def fit_into_box(
    drawing: TracedDrawing,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
) -> list[list[list[float]]]:
    """Place strokes centred inside a screen-point box, preserving the drawing's aspect."""
    if box_w <= 0 or box_h <= 0:
        raise LineTraceError(f"target box has no area: w={box_w} h={box_h}")
    if box_w / box_h > drawing.aspect:
        draw_h = box_h
        draw_w = box_h * drawing.aspect
    else:
        draw_w = box_w
        draw_h = box_w / drawing.aspect
    off_x = box_x + (box_w - draw_w) / 2.0
    off_y = box_y + (box_h - draw_h) / 2.0
    return [[[round(off_x + u * draw_w, 1), round(off_y + v * draw_h, 1)] for u, v in s] for s in drawing.strokes]
