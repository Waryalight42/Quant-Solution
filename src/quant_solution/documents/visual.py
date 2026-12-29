"""In-memory PDF and raster adapters for the project's resource-limited worker."""

from __future__ import annotations

import csv
import math
from contextlib import closing
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

from .base import Box, Extraction, Refused, Region, Unavailable

_MAX_BYTES = 16 * 1024 * 1024
_MAX_PAGES = 64
_MAX_PIXELS = 8_000_000
_MAX_SIDE = 8192
_MAX_REGIONS = 10_000
_MAX_TEXT = 65_536
_MAX_OBJECTS = 100_000
_DPI = 216


def _backend(name: str) -> Any:
    try:
        return import_module(name)
    except (ImportError, OSError):
        raise Unavailable(f"Install the local {name} backend before extraction") from None


def _bounds(box: Box | None, width: float, height: float) -> Box:
    if not (0 < width <= 14_400 and 0 < height <= 14_400):
        raise Refused("Invalid or oversized page dimensions")
    if box is None:
        return (0.0, 0.0, width, height)
    if (
        not isinstance(box, tuple)
        or len(box) != 4
        or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
    ):
        raise Refused("Expected four finite coordinates")
    left, top, right, bottom = box
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise Refused("Requested box is outside the page")
    return float(left), float(top), float(right), float(bottom)


def _pixels(width: int, height: int) -> None:
    if not 0 < width <= _MAX_SIDE or not 0 < height <= _MAX_SIDE or width * height > _MAX_PIXELS:
        raise Refused("Image dimensions exceed local limits")


def _append(output: list[Region], item: Region) -> None:
    if len(output) >= _MAX_REGIONS or len(item.raw) > _MAX_TEXT:
        raise Refused("Document exceeds the observation limit")
    output.append(item)


def _name(obj: dict, key: str) -> str:
    # pypdf resolves an indirect value on subscripting, unlike dict.get().
    if key in obj and isinstance(value := obj[key], str):
        return value
    return ""


def _check_objects(reader: Any, pdf: Any) -> None:
    """Inspect reachable dictionaries without interpreting actions or expanding streams."""
    pending = [reader.trailer["/Root"]]
    seen: set[tuple[int, int]] = set()
    forbidden = {
        "/AA",
        "/OpenAction",
        "/JS",
        "/JavaScript",
        "/EmbeddedFiles",
        "/EF",
        "/XFA",
        "/RichMediaContent",
        "/RichMediaSettings",
    }
    actions = {
        "/Launch",
        "/JavaScript",
        "/SubmitForm",
        "/ImportData",
        "/GoToR",
        "/GoToE",
        "/Rendition",
        "/Movie",
        "/Sound",
        "/RichMediaExecute",
    }
    examined = 0
    while pending:
        examined += 1
        if examined + len(pending) > _MAX_OBJECTS:
            raise Refused("PDF object graph exceeds the inspection limit")
        obj = pending.pop()
        if isinstance(obj, pdf.generic.IndirectObject):
            key = (obj.idnum, obj.generation)
            if key in seen:
                continue
            seen.add(key)
            obj = obj.get_object()
            if obj is None:
                raise Refused("Missing PDF object")
        if isinstance(obj, dict):
            action = _name(obj, "/S")
            external = isinstance(obj, pdf.generic.StreamObject) and "/F" in obj
            if forbidden.intersection(obj) or action in actions or external:
                raise Refused("Active content and embedded files are unsupported")
            subtype = _name(obj, "/Subtype")
            if subtype in ("/FileAttachment", "/RichMedia", "/Screen", "/3D", "/Movie", "/Sound"):
                raise Refused("Unsupported PDF annotation")
            if subtype == "/Image":
                _pixels(int(obj["/Width"]), int(obj["/Height"]))
            pending.extend(obj.values())
        elif isinstance(obj, list):
            pending.extend(obj)


def _reader(data: bytes, page: int | None) -> tuple[Any, list[int]]:
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise Refused("Invalid PDF envelope")
    pdf = _backend("pypdf")
    reader = pdf.PdfReader(BytesIO(data), strict=True, xref_stream_maximum_entries=_MAX_OBJECTS)
    if reader.is_encrypted:
        raise Refused("Encrypted documents are unsupported")
    declared = reader.trailer["/Root"]["/Pages"]["/Count"]
    if not 1 <= declared <= _MAX_PAGES:
        raise Refused("PDF page count exceeds the local limit")
    _check_objects(reader, pdf)
    count = len(reader.pages)
    if count != declared or (page is not None and page > count):
        raise Refused("Invalid PDF page count or selection")
    pages = [page] if page is not None else list(range(1, count + 1))
    for number in pages:
        source = reader.pages[number - 1]
        if source.user_unit != 1 or source.rotation % 90:
            raise Refused("Unsupported PDF coordinate system")
        _bounds(None, float(source.mediabox.width), float(source.mediabox.height))
    return reader, pages


def _plain(reader: Any, pages: list[int], fallback: bool) -> Extraction:
    regions: list[Region] = []
    notes = ["no-layout-coordinates"]
    if fallback:
        notes.append("layout-backend-unavailable")
    for number in pages:
        source = reader.pages[number - 1]
        if tuple(source.cropbox) != tuple(source.mediabox):
            raise Refused("Text-only extraction cannot preserve the PDF crop boundary")
        raw = source.extract_text()
        if not raw.strip():
            notes.append(f"no-native-text-page-{number}")
            continue
        for offset in range(0, len(raw), _MAX_TEXT):
            _append(
                regions,
                Region(
                    raw[offset : offset + _MAX_TEXT],
                    f"page/{number}/offset/{offset}",
                    "page",
                    number,
                    warnings=("native-order-unverified",),
                ),
            )
    return Extraction("pypdf", version("pypdf"), tuple(regions), tuple(notes))


@dataclass(frozen=True)
class _Block:
    raw: str
    box: Box
    kind: str = "line"


def _tables(view: Any) -> list[_Block]:
    if len(view.edges) > 1500:
        raise Refused("Too many line segments for bounded table detection")
    tables: list[_Block] = []
    for table in view.find_tables():
        if len(table.cells) > _MAX_REGIONS or len(tables) >= 128:
            raise Refused("Table geometry exceeds local limits")
        # A nonrectangular grid can surround prose that is not in any cell.
        # Keep the original lines if a bounding box would suppress such words.
        x0, y0, x1, y1 = table.bbox
        covered = math.fsum((c - a) * (d - b) for a, b, c, d in table.cells)
        if not math.isclose(covered, (x1 - x0) * (y1 - y0), rel_tol=1e-10):
            continue
        raw = StringIO()
        csv.writer(raw, delimiter="\t", lineterminator="\n").writerows(
            table.extract(expand_ligatures=False)
        )
        if raw.getvalue().strip():
            tables.append(_Block(raw.getvalue(), table.bbox, "table"))
    return tables


def _row_blocks(words: list[dict], gap: float) -> list[_Block]:
    """Join neighboring words without bridging a potential column gutter."""
    blocks: list[_Block] = []
    for word in sorted(words, key=lambda w: w["x0"]):
        left, top, right, bottom = (word[k] for k in ("x0", "top", "x1", "bottom"))
        raw = word["text"]
        if blocks and left - blocks[-1].box[2] < gap:
            previous = blocks.pop()
            x0, y0, x1, y1 = previous.box
            left, top, right, bottom = x0, min(top, y0), max(right, x1), max(bottom, y1)
            raw = previous.raw + " " + raw
        blocks.append(_Block(raw, (left, top, right, bottom)))
    return blocks


def _turn(box: Box, turns: int) -> Box:
    """Rotate a rectangle clockwise around the coordinate origin."""
    left, top, right, bottom = box
    for _ in range(turns % 4):
        left, top, right, bottom = -bottom, left, -top, right
    return left, top, right, bottom


def _visible_page(source: Any) -> Box:
    # pdfplumber swaps CropBox axes for quarter turns, but an offset crop
    # must also reflect the reversed axes within the displayed MediaBox.
    left, top, right, bottom = source.cropbox or source.bbox
    ml, mt, mr, mb = source.bbox
    if source.rotation in (90, 180):
        top, bottom = mt + mb - bottom, mt + mb - top
    if source.rotation in (180, 270):
        left, right = ml + mr - right, ml + mr - left
    return left, top, right, bottom


def _layout(view: Any) -> tuple[list[_Block], bool]:
    """Group text in writing coordinates, then return to displayed coordinates."""
    turns = view.rotation // 90
    options = {2: {"char_dir": "rtl"}, 3: {"char_dir_rotated": "btt", "line_dir_rotated": "ltr"}}
    words = view.extract_words(expand_ligatures=False, **options.get(turns, {}))
    if len(words) > _MAX_REGIONS:
        raise Refused("Too many words on one page")
    if turns:
        for word in words:
            bounds = (word["x0"], word["top"], word["x1"], word["bottom"])
            word["x0"], word["top"], word["x1"], word["bottom"] = _turn(bounds, -turns)
    # Grid cells from sideways tables do not have a reliable reading direction.
    tables = [] if turns else _tables(view)
    blocks, columns = _order(words, tables, _turn(view.bbox, -turns))
    if turns:
        blocks = [_Block(b.raw, _turn(b.box, turns), b.kind) for b in blocks]
    return blocks, columns


def _order(words: list[dict], tables: list[_Block], bounds: Box) -> tuple[list[_Block], bool]:
    """Use two columns only when a central gutter recurs on distinct baselines."""
    mid = (bounds[0] + bounds[2]) / 2
    rows: list[list[dict]] = []
    for word in sorted(words, key=lambda w: w["top"]):
        x = (word["x0"] + word["x1"]) / 2
        y = (word["top"] + word["bottom"]) / 2
        if any(t.box[0] <= x < t.box[2] and t.box[1] <= y < t.box[3] for t in tables):
            continue
        if not rows or word["top"] - rows[-1][0]["top"] > 3:
            rows.append([])
        rows[-1].append(word)
    lines = [_row_blocks(row, max(18.0, (bounds[2] - bounds[0]) * 0.055)) for row in rows]
    paired = sum(
        any(b.box[2] <= mid for b in line) and any(b.box[0] >= mid for b in line) for line in lines
    )
    blocks = sorted(
        [*tables, *(b for line in lines for b in line)], key=lambda b: (b.box[1], b.box[0])
    )
    if paired < 2:
        return blocks, False
    ordered: list[_Block] = []
    right: list[_Block] = []
    for block in blocks:
        if block.box[0] >= mid:
            right.append(block)
        else:
            if block.box[2] > mid:
                ordered.extend(right)
                right.clear()
            ordered.append(block)
    return ordered + right, True


def _native(data: bytes, layout: Any, pages: list[int], box: Box | None) -> Extraction:
    regions: list[Region] = []
    notes = ["layout-heuristic"]
    with layout.open(BytesIO(data), pages=pages, repair=False) as document:
        if [p.page_number for p in document.pages] != pages:
            raise Refused("PDF engines disagree on page selection")
        for source in document.pages:
            number = source.page_number
            if source.rotation:
                notes.append(f"rotated-page-{number}-text-only")
            x0, y0, x1, y1 = _visible_page(source)
            left, top, right, bottom = _bounds(box, x1 - x0, y1 - y0)
            selection = (x0 + left, y0 + top, x0 + right, y0 + bottom)
            view = source.within_bbox(selection)
            blocks, columns = _layout(view)
            if not blocks:
                notes.append(f"no-native-text-page-{number}")
            if columns:
                notes.append(f"column-order-heuristic-page-{number}")
            for i, block in enumerate(blocks, 1):
                bx, by, ex, ey = block.box
                coords = _bounds((bx - x0, by - y0, ex - x0, ey - y0), x1 - x0, y1 - y0)
                flags = (
                    ("table-grid-heuristic",)
                    if block.kind == "table"
                    else ("word-spacing-inferred",)
                )
                _append(
                    regions,
                    Region(
                        block.raw,
                        f"page/{number}/{block.kind}/{i}",
                        block.kind,
                        number,
                        coords,
                        "pt",
                        warnings=flags,
                    ),
                )
            source.close()
    return Extraction("pdfplumber", version("pdfplumber"), tuple(regions), tuple(notes))


def _image(data: bytes, kind: str) -> Any:
    if kind == "png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or not data.endswith(b"IEND\xaeB\x60\x82"):
            raise Refused("Invalid PNG envelope")
    elif not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise Refused("Invalid JPEG envelope")
    image = _backend("PIL.Image")
    formats = [kind.upper()]
    with image.open(BytesIO(data), formats=formats) as probe:
        _pixels(*probe.size)
        if getattr(probe, "n_frames", 1) != 1 or probe.format != kind.upper():
            raise Refused("Expected one image in the selected format")
        probe.verify()
    with image.open(BytesIO(data), formats=formats) as source:
        source.load()
        if "A" in source.getbands() or "transparency" in source.info:
            rgba = source.convert("RGBA")
            flat = image.new("L", source.size, 255)
            flat.paste(rgba.convert("L"), mask=rgba.getchannel("A"))
            return flat
        return source.convert("L")


def _render(data: bytes, number: int) -> tuple[Any, float, float]:
    pdfium = _backend("pypdfium2")
    _backend("PIL.Image")
    with closing(pdfium.PdfDocument(data)) as doc, closing(doc[number - 1]) as source:
        width, height = source.get_size()
        _bounds(None, width, height)
        scale = _DPI / 72
        _pixels(math.ceil(width * scale), math.ceil(height * scale))
        with closing(
            source.render(
                scale=scale,
                grayscale=True,
                may_draw_forms=False,
                draw_annots=False,
                limit_image_cache=True,
            )
        ) as bitmap:
            _pixels(bitmap.width, bitmap.height)
            return bitmap.to_pil().convert("L"), width, height


def _recognize(
    image: Any,
    number: int,
    width: float,
    height: float,
    units: str,
    box: Box | None,
    tessdata: str | None,
    segmentation: str,
) -> Extraction:
    if not isinstance(tessdata, str) or not tessdata.strip() or tessdata.startswith(("//", "\\\\")):
        raise Unavailable("Select a local directory containing eng.traineddata")
    directory = Path(tessdata)
    model = directory / "eng.traineddata"
    if (
        not model.is_file()
        or model.is_symlink()
        or not 0 < model.stat().st_size <= 32 * 1024 * 1024
    ):
        raise Unavailable("Missing or invalid local English OCR data")
    tess = _backend("tesserocr")
    left, top, right, bottom = _bounds(box, width, height)
    if units == "px" and any(v != int(v) for v in (left, top, right, bottom)):
        raise Refused("Image boxes require whole pixel coordinates")
    sx, sy = image.width / width, image.height / height
    x0, y0 = math.ceil(left * sx), math.ceil(top * sy)
    x1, y1 = min(image.width, math.floor(right * sx)), min(image.height, math.floor(bottom * sy))
    if x1 <= x0 or y1 <= y0:
        raise Refused("Selected area contains no complete pixel")
    cropped = image.crop((x0, y0, x1, y1))
    pixels = cropped.tobytes()
    regions: list[Region] = []
    level = tess.RIL.TEXTLINE
    try:
        api = tess.PyTessBaseAPI(
            path=str(directory.resolve(strict=True)),
            lang="eng",
            oem=tess.OEM.LSTM_ONLY,
            psm={
                "auto": tess.PSM.AUTO,
                "line": tess.PSM.SINGLE_LINE,
                "block": tess.PSM.SINGLE_BLOCK,
                "sparse": tess.PSM.SPARSE_TEXT,
            }[segmentation],
        )
    except (RuntimeError, OSError):
        raise Unavailable("Local English OCR data could not be initialized") from None
    with api:
        api.SetImageBytes(pixels, cropped.width, cropped.height, 1, cropped.width)
        api.SetSourceResolution(_DPI)
        if not api.Recognize():
            raise Refused("OCR did not complete")
        iterator = api.GetIterator()
        while iterator:
            if not iterator.Empty(tess.RIL.WORD):
                raw = iterator.GetUTF8Text(level)
                if raw.strip():
                    x, y, r, b = _bounds(iterator.BoundingBox(level), cropped.width, cropped.height)
                    mapped = ((x + x0) / sx, (y + y0) / sy, (r + x0) / sx, (b + y0) / sy)
                    confidence = iterator.Confidence(level) / 100
                    if not 0 <= confidence <= 1:
                        raise Refused("Invalid OCR confidence")
                    flags = (
                        ("ocr-unverified", "low-confidence")
                        if confidence < 0.8
                        else ("ocr-unverified",)
                    )
                    _append(
                        regions,
                        Region(
                            raw,
                            f"page/{number}/ocr/{len(regions) + 1}",
                            "line",
                            number,
                            mapped,
                            units,
                            confidence,
                            flags,
                        ),
                    )
            if not iterator.Next(level):
                break
    notes = (
        ("english-ocr-unverified",) if regions else ("english-ocr-unverified", "no-text-detected")
    )
    native = tess.tesseract_version().splitlines()[0].split()[-1]
    return Extraction(
        "tesserocr", f"{version('tesserocr')}+tesseract{native}", tuple(regions), notes
    )


def extract(
    data: bytes,
    kind: str,
    *,
    engine: str = "auto",
    page: int | None = None,
    box: Box | None = None,
    tessdata: str | None = None,
    segmentation: str = "auto",
) -> Extraction:
    """Read native text or explicitly recognize a raster in an isolated worker."""
    if type(data) is not bytes or not 0 < len(data) <= _MAX_BYTES:
        raise Refused("Expected a bounded nonempty document")
    if page is not None and (type(page) is not int or page < 1):
        raise Refused("Page numbering starts at one")
    if kind not in ("pdf", "png", "jpeg") or engine not in (
        "auto",
        "pypdf",
        "pdfplumber",
        "tesserocr",
    ):
        raise Refused("Unsupported visual format or engine")
    if segmentation != "auto" and (
        engine != "tesserocr" or segmentation not in ("line", "block", "sparse")
    ):
        raise Refused("Unsupported OCR page segmentation")
    if kind != "pdf" and (page not in (None, 1) or engine in ("pypdf", "pdfplumber")):
        raise Refused("Invalid image selection")
    if kind == "pdf" and engine == "tesserocr" and page is None:
        raise Refused("Select one PDF page for OCR")
    try:
        if kind != "pdf":
            image = _image(data, kind)
            if engine != "tesserocr":
                raise Unavailable("Images require explicit local OCR")
            return _recognize(
                image, 1, image.width, image.height, "px", box, tessdata, segmentation
            )
        reader, pages = _reader(data, page)
        if engine == "tesserocr":
            image, width, height = _render(data, pages[0])
            return _recognize(image, pages[0], width, height, "pt", box, tessdata, segmentation)
        if engine != "pypdf":
            try:
                layout = _backend("pdfplumber")
            except Unavailable:
                if engine != "auto":
                    raise
            else:
                return _native(data, layout, pages, box)
        if box is not None:
            raise Unavailable("A PDF region requires a layout or explicit OCR backend")
        return _plain(reader, pages, engine == "auto")
    except (Unavailable, Refused):
        raise
    except Exception as error:
        # Native and Python parsers use unrelated exception hierarchies. Keep resource
        # failures visible to the worker and avoid echoing document data in diagnostics.
        if isinstance(error, (MemoryError, SystemError)):
            raise
        raise Refused("The selected backend could not safely read the document") from None
