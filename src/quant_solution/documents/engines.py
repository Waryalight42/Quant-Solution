"""Native and optional engines with explicit format routing."""

from __future__ import annotations

import math
import re
from collections.abc import Callable

from ..acquisition.adapters.metadata import normalize
from ..acquisition.contracts import record_from_dict
from ..infrastructure.isolated import MAX_INPUT
from .base import Box, Extraction, Refused, Region, Unavailable

FORMATS = {
    ".txt": "text",
    ".md": "markdown",
    ".xml": "xml",
    ".jats": "jats",
    ".htm": "html",
    ".html": "html",
    ".pdf": "pdf",
    ".png": "png",
    ".jpeg": "jpeg",
    ".jpg": "jpeg",
    ".bib": "bibtex",
    ".ris": "ris",
    ".doi": "doi",
    ".json": "csl",
}
MAGIC = {"pdf": b"%PDF-", "png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff"}
TEXT = {"text", "markdown"}
STRUCTURED = {"jats", "xml", "html"}
BIBLIOGRAPHY = {"doi", "bibtex", "ris", "csl"}


def check_format(data: bytes, kind: str) -> None:
    if not isinstance(data, bytes) or not data or len(data) > MAX_INPUT:
        raise Refused("Invalid size")
    if kind in MAGIC:
        if not data.startswith(MAGIC[kind]):
            raise Refused("Signature mismatch")
        return
    if kind not in TEXT | STRUCTURED | BIBLIOGRAPHY or len(data) > 2_000_000:
        raise Refused("Unknown format or text size exceeded")
    if data.startswith((b"%PDF-", b"PK\x03\x04")):
        raise Refused("Unexpected binary signature")
    try:
        value = data.decode("utf-8-sig")
    except UnicodeError:
        raise Refused("UTF-8 required") from None
    if not value.strip() or re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", value):
        raise Refused("Empty text or unexpected controls")
    if kind in STRUCTURED and not value.lstrip().startswith("<"):
        raise Refused("Expected markup")


def _lines(data: bytes, kind: str) -> Extraction:
    regions: list[Region] = []
    for index, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        if len(line) > 65536 or len(regions) >= 10000:
            raise Refused("Line limit")
        role = "heading" if kind == "markdown" and line.startswith("#") else "text"
        if re.search(r"[=∑∫√≤≥]|\\(?:frac|sum|sqrt)\b", line):
            role = "formula"
        regions.append(Region(line, f"line:{index}", role, page=1))
    return Extraction("lines", "1", tuple(regions))


def _structured(data: bytes, kind: str) -> Extraction:
    from .structured import extract as markup

    return markup(data, kind)


def _bibliography(data: bytes, kind: str) -> Extraction:
    from .citations import extract as parse

    return parse(data, kind)


def registry() -> dict[str, Callable[[bytes, str], Extraction]]:
    return {
        **dict.fromkeys(TEXT, _lines),
        **dict.fromkeys(STRUCTURED, _structured),
        **dict.fromkeys(BIBLIOGRAPHY, _bibliography),
    }


def extract(
    data: bytes,
    *,
    kind: str,
    engine: str = "auto",
    page: int | None = None,
    box: Box | None = None,
    tessdata: str | None = None,
    segmentation: str = "auto",
) -> Extraction:
    """Low-level parser dispatch. Use Library for permission checks and resource isolation."""
    check_format(data, kind)
    if box is not None:
        if not isinstance(box, (tuple, list)) or len(box) != 4:
            raise Refused("Expected four coordinates")
        box = (box[0], box[1], box[2], box[3])
    if engine == "rapidocr":
        from .rapid import extract as rapid

        return rapid(
            data,
            kind,
            page=page,
            box=box,
            tessdata=tessdata,
            segmentation=segmentation,
        )
    if kind in MAGIC:
        from .visual import extract as visual

        return visual(
            data,
            kind,
            engine=engine,
            page=page,
            box=box,
            tessdata=tessdata,
            segmentation=segmentation,
        )
    if (
        engine not in {"auto", "native"}
        or segmentation != "auto"
        or page is not None
        or box is not None
        or tessdata is not None
    ):
        raise Unavailable("Unsupported options")
    return registry()[kind](data, kind)


def from_wire(response: dict) -> Extraction:
    """Validate each locator before accepting output from a child."""
    regions: list[Region] = []

    def clean(label, limit):
        return isinstance(label, str) and 0 < len(label) <= limit and label.isprintable()

    def flags(values):
        return (
            isinstance(values, list) and len(values) <= 256 and all(clean(v, 256) for v in values)
        )

    if (
        not isinstance(response, dict)
        or not clean(response.get("engine"), 128)
        or not clean(response.get("version"), 128)
        or not flags(response.get("warnings"))
        or not isinstance(response.get("regions"), list)
        or not isinstance(response.get("records"), list)
    ):
        raise Refused("Malformed extraction")
    seen = set()
    for item in response["regions"]:
        if (
            not isinstance(item, dict)
            or not flags(item.get("warnings"))
            or not clean(item.get("locator"), 2048)
            or item["locator"] in seen
            or not clean(item.get("kind"), 128)
            or not isinstance(item.get("raw"), str)
            or not isinstance(item.get("component"), str)
            or item.get("units") not in {"", "px", "pt"}
            or (item.get("confidence") is not None and type(item["confidence"]) not in (int, float))
            or (item.get("box") is not None and not isinstance(item["box"], list))
        ):
            raise Refused("Malformed region")
        seen.add(item["locator"])
        fields = item.copy()
        fields["warnings"] = tuple(fields["warnings"])
        if fields["box"] is not None:
            fields["box"] = tuple(fields["box"])
        row = Region(**fields)
        if (
            not row.locator
            or len(row.locator) > 2048
            or len(row.raw) > 65536
            or (row.confidence is not None and not 0 <= row.confidence <= 1)
            or (row.page is not None and (type(row.page) is not int or row.page < 1))
            or len(row.component) > 220
            or not re.fullmatch(r"[\w.-]*", row.component)
            or any(len(w) > 256 for w in row.warnings)
        ):
            raise Refused("Invalid observation")
        if row.box is not None and (
            len(row.box) != 4
            or not all(type(n) in (int, float) and math.isfinite(n) for n in row.box)
            or row.box[2] <= row.box[0]
            or row.box[3] <= row.box[1]
            or not row.units
            or not row.page
        ):
            raise Refused("Invalid region box")
        regions.append(row)
    if len(regions) > 10000:
        raise Refused("Observation limit")
    if response["records"] and (
        len(response["records"]) != len(regions)
        or any(row.component or row.kind != "citation" for row in regions)
    ):
        raise Refused("Unbound citation")
    return Extraction(
        response["engine"],
        response["version"],
        tuple(regions),
        tuple(response["warnings"]),
        tuple(normalize(record_from_dict(r)) for r in response["records"]),
    )
