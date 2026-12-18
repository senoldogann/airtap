"""Line art written by the planner's own model as SVG, turned into ordered pen strokes.

The model draws from what it knows a subject looks like: no image model and no tool. It answers with one ``<svg>``;
this module samples every outline (paths, lines, polylines, polygons, circles, ellipses, rects, with their
transforms) into polylines and normalises them to their bounding box, the same ``TracedDrawing`` the image tracer
produces, so the executor fits and draws both the same way.

Pure functions only: text in, strokes out.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from airtap.engine.linetrace import Point, Stroke, TracedDrawing, join_strokes, order_strokes, simplify

SVG_LINE_ART_SYSTEM_PROMPT = (
    "You draw line art as SVG from what you know the subject looks like. Reply with ONE <svg> element only: "
    'no prose, no markdown fence. Use viewBox="0 0 1000 1000" and only <path> elements with '
    'stroke="black" fill="none" stroke-width="4"; no transform, no text, no <defs>, no <use>. Draw clean '
    "continuous outlines like a coloring book: recognisable, well proportioned, the characteristic details of "
    "the subject, 15 to 60 paths, no shading, no hatching. The subject is centred and fully inside the view."
)

# Sampling density: points per stroke follow its length, about one every 1/_SAMPLES_PER_SIDE of the drawing.
_SAMPLES_PER_SIDE = 220
_SIMPLIFY_FRACTION = 1 / 900
_JOIN_GAP = 0.004
_MAX_STROKES = 400

Matrix = tuple[float, float, float, float, float, float]  # a b c d e f: x' = a x + c y + e, y' = b x + d y + f
_IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_SVG_BLOCK = re.compile(r"<svg\b.*?</svg>", re.S | re.I)


class LineArtError(ValueError):
    """The model's answer holds no drawable SVG."""


@dataclass(frozen=True)
class SvgLineArt:
    """A drawing and the SVG it came from (kept next to generated images as the reference)."""

    drawing: TracedDrawing
    svg: str


def line_art_request(subject: str) -> str:
    """The user message for one drawing; pure."""
    return f"Draw: {subject}"


def extract_svg(text: str) -> str:
    """The first ``<svg>...</svg>`` block of a model answer."""
    match = _SVG_BLOCK.search(text)
    if match is None:
        raise LineArtError(f"no <svg> element in the model's answer: {text[:200]!r}")
    return match.group(0)


def _multiply(m: Matrix, n: Matrix) -> Matrix:
    """m then n applied to a point is n(m(p)); returns n·m."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a2 * a + c2 * b, b2 * a + d2 * b, a2 * c + c2 * d, b2 * c + d2 * d, a2 * e + c2 * f + e2, b2 * e + d2 * f + f2)


def parse_transform(text: str) -> Matrix:
    """An SVG ``transform`` list (matrix, translate, scale, rotate, skewX, skewY) as one matrix."""
    result = _IDENTITY
    for name, args_text in re.findall(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", text):
        args = [float(v) for v in _NUMBER.findall(args_text)]
        if name == "matrix" and len(args) == 6:
            step: Matrix = (args[0], args[1], args[2], args[3], args[4], args[5])
        elif name == "translate" and args:
            step = (1.0, 0.0, 0.0, 1.0, args[0], args[1] if len(args) > 1 else 0.0)
        elif name == "scale" and args:
            step = (args[0], 0.0, 0.0, args[1] if len(args) > 1 else args[0], 0.0, 0.0)
        elif name == "rotate" and args:
            r = math.radians(args[0])
            cx, cy = (args[1], args[2]) if len(args) == 3 else (0.0, 0.0)
            rot: Matrix = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0.0, 0.0)
            step = _multiply(_multiply((1.0, 0.0, 0.0, 1.0, -cx, -cy), rot), (1.0, 0.0, 0.0, 1.0, cx, cy))
        elif name == "skewX" and args:
            step = (1.0, 0.0, math.tan(math.radians(args[0])), 1.0, 0.0, 0.0)
        elif name == "skewY" and args:
            step = (1.0, math.tan(math.radians(args[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            raise LineArtError(f"unreadable transform {name}({args_text})")
        # The list applies right to left: transform="A B" maps p to A(B(p)).
        result = _multiply(step, result)
    return result


def _apply(m: Matrix, p: Point) -> Point:
    a, b, c, d, e, f = m
    return (a * p[0] + c * p[1] + e, b * p[0] + d * p[1] + f)


def _segments(n_hint: float) -> int:
    return max(4, min(200, math.ceil(n_hint)))


def _cubic(p0: Point, p1: Point, p2: Point, p3: Point, step: float) -> list[Point]:
    hull = math.dist(p0, p1) + math.dist(p1, p2) + math.dist(p2, p3)
    n = _segments(hull / step)
    out: list[Point] = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append(
            (
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            )
        )
    return out


def _quadratic(p0: Point, p1: Point, p2: Point, step: float) -> list[Point]:
    n = _segments((math.dist(p0, p1) + math.dist(p1, p2)) / step)
    out: list[Point] = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0], u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))
    return out


def _arc(p0: Point, rx: float, ry: float, phi_deg: float, large: bool, sweep: bool, p1: Point, step: float) -> list[Point]:
    """SVG elliptical arc (endpoint form, SVG 1.1 appendix F.6) sampled to points after ``p0``."""
    if p0 == p1:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [p1]
    phi = math.radians(phi_deg)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx, dy = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x1p, y1p = cos_p * dx + sin_p * dy, -sin_p * dx + cos_p * dy
    lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = cos_p * cxp - sin_p * cyp + (p0[0] + p1[0]) / 2
    cy = sin_p * cxp + cos_p * cyp + (p0[1] + p1[1]) / 2

    def angle(ux: float, uy: float, vx: float, vy: float) -> float:
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    t1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = _segments(abs(dt) * max(rx, ry) / step)
    out: list[Point] = []
    for i in range(1, n + 1):
        t = t1 + dt * i / n
        out.append((cos_p * rx * math.cos(t) - sin_p * ry * math.sin(t) + cx, sin_p * rx * math.cos(t) + cos_p * ry * math.sin(t) + cy))
    return out


def _path_tokens(d: str) -> list[str]:
    """Commands and numbers; an arc's two flags may be written as bare digits ("a5 5 0 0110 10")."""
    tokens: list[str] = []
    i = 0
    flag_slots: list[int] = []  # positions (counted in numbers since the last 'A') that are flags
    since_arc = -1
    while i < len(d):
        ch = d[i]
        if ch.isspace() or ch == ",":
            i += 1
            continue
        if ch.isalpha():
            tokens.append(ch)
            since_arc = 0 if ch in "Aa" else -1
            flag_slots = [3, 4] if ch in "Aa" else []
            i += 1
            continue
        if since_arc >= 0 and (since_arc % 7) in flag_slots and ch in "01":
            tokens.append(ch)
            since_arc += 1
            i += 1
            continue
        match = _NUMBER.match(d, i)
        if match is None:
            raise LineArtError(f"unreadable path data near {d[i : i + 20]!r}")
        tokens.append(match.group(0))
        if since_arc >= 0:
            since_arc += 1
        i = match.end()
    return tokens


def path_strokes(d: str, step: float) -> list[Stroke]:
    """One ``d`` attribute as polylines in its own coordinates: one per subpath."""
    tokens = _path_tokens(d)
    strokes: list[Stroke] = []
    current: Stroke = []
    pos: Point = (0.0, 0.0)
    start: Point = (0.0, 0.0)
    last_ctrl: Point | None = None
    last_cmd = ""
    i = 0
    cmd = ""

    def num() -> float:
        nonlocal i
        if i >= len(tokens) or tokens[i].isalpha():
            raise LineArtError(f"path command {cmd!r} is missing a number")
        value = float(tokens[i])
        i += 1
        return value

    def flush() -> None:
        nonlocal current
        if len(current) >= 2:
            strokes.append(current)
        current = []

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
        elif not cmd:
            raise LineArtError("path data does not start with a command")
        rel = cmd.islower()
        c = cmd.upper()
        base = pos if rel else (0.0, 0.0)
        if c == "Z":
            if current:
                current.append(start)
            flush()
            pos, last_ctrl, last_cmd = start, None, "Z"
            cmd = ""  # Z takes no numbers; the next token must be a command
            continue
        if c == "M":
            flush()
            pos = (base[0] + num(), base[1] + num())
            start = pos
            current = [pos]
            cmd = "l" if rel else "L"  # extra pairs after M are line-tos
            last_ctrl, last_cmd = None, "M"
            continue
        if not current:
            current = [pos]
        if c == "L":
            pos = (base[0] + num(), base[1] + num())
            current.append(pos)
            last_ctrl = None
        elif c == "H":
            pos = ((pos[0] if rel else 0.0) + num(), pos[1])
            current.append(pos)
            last_ctrl = None
        elif c == "V":
            pos = (pos[0], (pos[1] if rel else 0.0) + num())
            current.append(pos)
            last_ctrl = None
        elif c in "CS":
            if c == "C":
                p1 = (base[0] + num(), base[1] + num())
            else:
                p1 = (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1]) if last_ctrl and last_cmd in "CS" else pos
            p2 = (base[0] + num(), base[1] + num())
            p3 = (base[0] + num(), base[1] + num())
            current.extend(_cubic(pos, p1, p2, p3, step))
            pos, last_ctrl = p3, p2
        elif c in "QT":
            if c == "Q":
                p1 = (base[0] + num(), base[1] + num())
            else:
                p1 = (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1]) if last_ctrl and last_cmd in "QT" else pos
            p2 = (base[0] + num(), base[1] + num())
            current.extend(_quadratic(pos, p1, p2, step))
            pos, last_ctrl = p2, p1
        elif c == "A":
            rx, ry, rot = num(), num(), num()
            large, sweep = num() != 0, num() != 0
            end = (base[0] + num(), base[1] + num())
            current.extend(_arc(pos, rx, ry, rot, large, sweep, end, step))
            pos, last_ctrl = end, None
        else:
            raise LineArtError(f"unknown path command {cmd!r}")
        last_cmd = c
    flush()
    return strokes


def _ellipse(cx: float, cy: float, rx: float, ry: float, step: float) -> Stroke:
    n = _segments(2 * math.pi * max(rx, ry) / step)
    return [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n + 1)]


def _float(el: ET.Element, name: str) -> float:
    match = _NUMBER.match(el.get(name, "0").strip())
    return float(match.group(0)) if match else 0.0


def _element_strokes(el: ET.Element, step: float) -> list[Stroke]:
    tag = el.tag.rsplit("}", 1)[-1]
    if tag == "path":
        return path_strokes(el.get("d", ""), step)
    if tag == "line":
        return [[(_float(el, "x1"), _float(el, "y1")), (_float(el, "x2"), _float(el, "y2"))]]
    if tag in ("polyline", "polygon"):
        values = [float(v) for v in _NUMBER.findall(el.get("points", ""))]
        pts: Stroke = list(zip(values[0::2], values[1::2], strict=False))
        if tag == "polygon" and pts:
            pts.append(pts[0])
        return [pts] if len(pts) >= 2 else []
    if tag == "circle":
        r = _float(el, "r")
        return [_ellipse(_float(el, "cx"), _float(el, "cy"), r, r, step)] if r > 0 else []
    if tag == "ellipse":
        rx, ry = _float(el, "rx"), _float(el, "ry")
        return [_ellipse(_float(el, "cx"), _float(el, "cy"), rx, ry, step)] if rx > 0 and ry > 0 else []
    if tag == "rect":
        x, y, w, h = _float(el, "x"), _float(el, "y"), _float(el, "width"), _float(el, "height")
        return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]] if w > 0 and h > 0 else []
    return []


def _walk(el: ET.Element, parent: Matrix, step: float, out: list[Stroke]) -> None:
    tag = el.tag.rsplit("}", 1)[-1]
    if tag in ("defs", "clipPath", "mask", "symbol", "title", "desc", "style", "text"):
        return
    m = _multiply(parse_transform(el.get("transform", "")), parent)
    # Curves are sampled in the element's own units; the step follows its scale so density stays even.
    scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
    out.extend([_apply(m, p) for p in s] for s in _element_strokes(el, step / scale))
    for child in el:
        _walk(child, m, step, out)


def svg_line_art(answer: str) -> SvgLineArt:
    """A model answer holding an ``<svg>`` as ordered strokes normalised to their bounding box."""
    svg = extract_svg(answer)
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise LineArtError(f"the model's SVG is not well-formed XML: {exc}") from exc
    view = [float(v) for v in _NUMBER.findall(root.get("viewBox", ""))]
    side = max(view[2], view[3]) if len(view) == 4 and min(view[2], view[3]) > 0 else 1000.0
    raw: list[Stroke] = []
    _walk(root, _IDENTITY, side / _SAMPLES_PER_SIDE, raw)
    raw = [s for s in raw if len(s) >= 2]
    if not raw:
        raise LineArtError("the model's SVG has no drawable outline")
    xs = [p[0] for s in raw for p in s]
    ys = [p[1] for s in raw for p in s]
    x0, y0 = min(xs), min(ys)
    w, h = max(xs) - x0, max(ys) - y0
    if w <= 0 or h <= 0:
        raise LineArtError(f"the model's drawing has no area: {w:.1f} x {h:.1f}")
    longest = max(w, h)
    simplified = [simplify(s, longest * _SIMPLIFY_FRACTION) for s in raw]
    # Normalise each axis by the box, as the image tracer does; fit_into_box restores the aspect.
    normalized: list[Stroke] = [[((x - x0) / w, (y - y0) / h) for x, y in s] for s in simplified if len(s) >= 2]
    ordered = join_strokes(order_strokes(normalized), _JOIN_GAP)[:_MAX_STROKES]
    return SvgLineArt(
        drawing=TracedDrawing(strokes=ordered, aspect=w / h, total_points=sum(len(s) for s in ordered)),
        svg=svg,
    )
