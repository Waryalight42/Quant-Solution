"""Pixel-based hints for displaced mathematical glyphs, independent of OCR text."""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median

from ..infrastructure.isolated import WorkerError, run
from .base import Box, Refused, Unavailable
from .library import Library, _content, _open_run
from .visual import _backend, _bounds, _image

MAX_LINES = 128


@dataclass(frozen=True)
class LayoutHint:
    observation: str
    raw: str
    proposed: str | None
    findings: tuple[str, ...]
    original_box: Box
    ink_box: Box | None


@dataclass(frozen=True)
class Geometry:
    pattern: str
    ink: Box | None


def _classify(glyphs: list[tuple[int, int, int, int]]) -> str:
    """Estimate the main baseline from the larger printed characters within one line."""
    if len(glyphs) < 3:
        return ""
    heights = sorted(b - t for _, t, _, b in glyphs)
    h = heights[round((len(heights) - 1) * 0.75)]
    if h < 12:
        return ""
    body = [(t, b) for _, t, _, b in glyphs if 0.85 * h <= b - t <= 1.32 * h]
    if len(body) < 2:
        return ""
    top = median(t for t, b in body)
    base = median(b for t, b in body)
    result = []
    for _, t, _, b in glyphs:
        if 0.35 * h <= b - t <= 0.9 * h and b <= base - 0.34 * h and t <= top - 0.08 * h:
            result.append("^")
        elif 0.36 * h <= b - t <= 0.95 * h and b >= base + 0.18 * h and t >= top + 0.32 * h:
            result.append("_")
        else:
            result.append(".")
    # A short dash can be the first sign of an exponent or part of a lowered index.
    for i, (_, a, _, b) in enumerate(glyphs):
        if result[i] != "." or b - a > 0.22 * h:
            continue
        if i + 1 < len(result) and result[i + 1] == "^" and b <= base - 0.65 * h:
            result[i] = "^"
        elif (
            0 < i < len(result) - 1
            and result[i - 1] == result[i + 1] == "_"
            and a >= base - 0.18 * h
        ):
            result[i] = "_"
    return "".join(result) if any(x != "." for x in result) else ""


def _line(image, cv) -> tuple[str, list[int] | None]:
    if min(image.shape) < 12:
        return "", None
    mask = cv.threshold(image, 0, 255, cv.THRESH_BINARY_INV | cv.THRESH_OTSU)[1]
    n, _, stats, _ = cv.connectedComponentsWithStats(mask, connectivity=8)
    if n > 1024:
        return "", None
    glyphs: list[tuple[int, int, int, int]] = []
    for left, top, width, height, area in sorted(stats[1:].tolist()):
        if area < 5:
            continue
        right, bottom = left + width, top + height
        # The two strokes of an equals sign or a dotted letter belong together.
        if (
            glyphs
            and left < glyphs[-1][2]
            and glyphs[-1][2] - left >= min(width, glyphs[-1][2] - glyphs[-1][0]) * 0.35
        ):
            x0, y0, x1, y1 = glyphs.pop()
            left, top, right, bottom = min(left, x0), min(top, y0), max(right, x1), max(bottom, y1)
        glyphs.append((left, top, right, bottom))
    if not glyphs or len(glyphs) > 256:
        return "", None
    edges = [
        min(g[0] for g in glyphs),
        min(g[1] for g in glyphs),
        max(g[2] for g in glyphs),
        max(g[3] for g in glyphs),
    ]
    # Keep an uncertain foreground estimate out of the geometry comparison.
    if (edges[2] - edges[0]) * (edges[3] - edges[1]) < image.size * 0.18:
        return "", None
    return _classify(glyphs), edges


def analyze(data: bytes, *, kind: str, boxes: list) -> dict:
    """Worker entry. Geometry only. No labels, OCR readings or file names."""
    if kind not in ("png", "jpeg") or type(boxes) is not list or not 1 <= len(boxes) <= MAX_LINES:
        raise Refused("Expected bounded image regions")
    cv = _backend("cv2")
    np = _backend("numpy")
    cv.setNumThreads(1)
    total = 0
    readings = []
    with _image(data, kind) as page:
        for box in boxes:
            if type(box) is not list or len(box) != 4:
                raise Refused("Missing geometry")
            left, top, right, bottom = _bounds((box[0], box[1], box[2], box[3]), *page.size)
            x0, y0, x1, y1 = math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)
            size = (x1 - x0) * (y1 - y0)
            total += size
            if size > 1_000_000 or total > 12_000_000:
                raise Refused("Area exceeds local analysis limits")
            with page.crop((x0, y0, x1, y1)) as region:
                mark, edges = _line(np.asarray(region), cv)
                ink = None
                if edges is not None:
                    ink = [
                        max(left, x0 + edges[0]),
                        max(top, y0 + edges[1]),
                        min(right, x0 + edges[2]),
                        min(bottom, y0 + edges[3]),
                    ]
                readings.append([mark, ink])
    return {"geometry": readings}


def _candidate(raw: str, pattern: str) -> tuple[str | None, tuple[str, ...]]:
    """Only insert position notation on unambiguous, one-glyph-per-character alignment."""
    if not pattern:
        return None, ()
    flags = tuple(tag for code, tag in (("^", "raised"), ("_", "lowered")) if code in pattern)
    offsets = [i for i, c in enumerate(raw) if not c.isspace()]
    if len(offsets) != len(pattern) or pattern[0] != "." or any(c in raw for c in "^_{}"):
        return None, (*flags, "ambiguous alignment")
    parts = []
    cursor = 0
    i = 0
    while i < len(pattern):
        symbol = pattern[i]
        if symbol == ".":
            i += 1
            continue
        j = i + 1
        while j < len(pattern) and pattern[j] == symbol:
            j += 1
        start, end = offsets[i], offsets[j - 1] + 1
        value = raw[start:end]
        if (
            not (raw[offsets[i - 1]].isalnum() or raw[offsets[i - 1]] in ")]")
            or len(value) > 12
            or any(not (c.isalnum() or c in "+−-/") for c in value)
            or not any(c.isalnum() for c in value)
            or any(c in "⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉" for c in value)
        ):
            return None, (*flags, "ambiguous alignment")
        parts.append(raw[cursor:start])
        parts.append(symbol + (value if len(value) == 1 else "{" + value + "}"))
        cursor = end
        i = j
    return "".join(parts) + raw[cursor:], flags


def geometry(data: bytes, kind: str, boxes: list[Box]) -> list[Geometry]:
    if not boxes:
        return []
    if len(boxes) > MAX_LINES:
        raise Refused("Select fewer regions")
    try:
        response = run("positions", {"kind": kind, "boxes": boxes}, data)
    except WorkerError as exc:
        if str(exc) == "unavailable":
            raise Unavailable("Install image analysis dependencies") from None
        raise Refused("Position analysis unavailable") from None
    values = response.get("geometry")
    if type(values) is not list or len(values) != len(boxes):
        raise Refused("Invalid position response")
    parsed = []
    for value, box in zip(values, boxes, strict=True):
        if type(value) is not list or len(value) != 2:
            raise Refused("Invalid layout response")
        mark, edges = value
        if type(mark) is not str or len(mark) > 256 or not set(mark) <= set(".^_"):
            raise Refused("Invalid position response")
        ink = None
        if edges is not None:
            if type(edges) is not list or len(edges) != 4:
                raise Refused("Invalid ink geometry")
            ink = _bounds((edges[0], edges[1], edges[2], edges[3]), box[2], box[3])
            if ink[0] < box[0] or ink[1] < box[1]:
                raise Refused("Invalid ink geometry")
        parsed.append(Geometry(mark, ink))
    return parsed


def inspect_positions(library: Library, run_id: str) -> tuple[LayoutHint, ...]:
    """Check line placement against a permitted source snapshot. No claim is approved."""
    rows = library.observations(run_id)
    with library.project.db() as db:
        _, doc = _open_run(db, run_id)
        if doc.kind not in ("png", "jpeg"):
            raise ValueError("Select a raster extraction")
        data = _content(db, doc)
    boxes = []
    for row in rows:
        if row.region.units != "px" or row.region.box is None:
            raise ValueError("Missing pixel geometry")
        boxes.append(row.region.box)
    marks = geometry(data, doc.kind, boxes)
    if rows != library.observations(run_id):
        raise PermissionError("Permissions changed")
    result = []
    for row, box, reading in zip(rows, boxes, marks, strict=True):
        mark = reading.pattern
        if mark or reading.ink is not None:
            raw = row.region.raw
            value, flags = _candidate(raw, mark)
            result.append(LayoutHint(row.id, raw, value, flags, box, reading.ink))
    return tuple(result)
