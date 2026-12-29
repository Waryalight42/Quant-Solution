"""Synthetic cash ledgers with separate pixel, exact-cent and reserve checks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from typing import Any

from .ocr_fixtures import (
    _ANGLES,
    _SCALE,
    IOU_THRESHOLD,
    Box,
    Page,
    Prediction,
    _digest,
    _iou,
    _line,
    _rotate_box,
    _scan,
    _validate,
)

VERSION = "net-ledgers-v1"
FROZEN = "57de86afadcc4c6f8e4de7fb966566d35e9e91a180427a358471ef9b9cfb1a15"
Parser = Callable[[str], Decimal | None]

# A separate, deliberately strict comparator. Never infer a currency or repair glyphs.
_STRICT = re.compile(
    r"(?P<left>\()?(?P<before>[+−-]?)(?P<unit>[$£€])(?P<after>[+−-]?)"
    r"(?P<number>(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)\.[0-9]{2})"
    r"(?P<trailing>[−-]?)(?P<right>\))?"
)


def strict_amount(value: str) -> Decimal | None:
    """One USD, GBP or EUR symbol and exactly two decimals. No character repair."""
    if not isinstance(value, str) or len(value) > 48:
        return None
    match = _STRICT.fullmatch(value.strip(" \t"))
    if match is None or bool(match["left"]) != bool(match["right"]):
        return None
    signs = match["before"] + match["after"] + match["trailing"]
    if len(signs) + int(bool(match["left"])) > 1:
        return None
    digits = match["number"].replace(",", "")
    if len(digits) > 18:
        return None
    negative = match["left"] or signs in ("−", "-")
    return Decimal(("-" if negative else "") + digits)


@dataclass(frozen=True)
class _Ledger:
    currency: str
    amounts: tuple[int, ...]
    reserve: int
    reference_net: int
    alarm: bool


@dataclass(frozen=True)
class _Table:
    heading: str
    caption: str
    rows: tuple[tuple[str, str], ...]
    width: int
    height: int
    left: int
    right: int
    step: int
    font: str
    size: int
    profile: str
    reverse: bool = False


@dataclass(frozen=True)
class _Cell:
    text: str
    box: Box
    row: int | None = None


@dataclass(frozen=True)
class _Example:
    page: Page
    pixels: str
    cells: tuple[_Cell, ...]


# The original accounting values, reserve and expected decisions are separately
# authored integers in hundredths. These are never derived from a parser.
_BOOKS = (
    _Ledger("USD", (132480, -121010, -1471), 10000, 9999, True),
    _Ledger("EUR", (98203, -83203), 15000, 15000, False),
    _Ledger("GBP", (204052092, -203489080, -13011), 550000, 550001, False),
    _Ledger("USD", (8855, -9005), 0, -150, True),
    _Ledger("EUR", (5000890, -4900096, -804), 100000, 99990, True),
    _Ledger("GBP", (31420, -1419), 30000, 30001, False),
    _Ledger("USD", (-972035, 1214, 1000000), 29200, 29179, True),
    _Ledger("EUR", (91, -6), 80, 85, False),
)
_SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}

# Typeset copy. No threshold, decision or result is printed.
_TABLES = (
    _Table(
        "Clearing entries",
        "Schedule 8.03, first copy",
        (
            ("Opening credit", "+$1,324.80"),
            ("Cash disbursed", "($1,210.10)"),
            ("Posting fee", "−$14.71"),
        ),
        1132,
        518,
        68,
        1030,
        90,
        "Vera",
        44,
        "print",
    ),
    _Table(
        "Deposit release",
        "Reference 006.58",
        (
            ("Held on account", "€982.03"),
            ("Funds returned", "€−832.03"),
        ),
        984,
        430,
        75,
        923,
        103,
        "VeraBd",
        41,
        "skew",
        True,
    ),
    _Table(
        "Custody transfers",
        "Prepared under rule 14.7 (b)",
        (
            ("Incoming wire", "£2,040,520.92"),
            ("Dealer payment", "£2,034,890.80-"),
            ("Custodian fee", "(£130.11)"),
        ),
        1340,
        561,
        102,
        1245,
        104,
        "Vera",
        46,
        "shadow",
    ),
    _Table(
        "Reimbursement run",
        "Batch ID 43-211",
        (
            ("Cash advanced", "$+88.55"),
            ("Expenses", "-$90.05"),
        ),
        925,
        409,
        49,
        856,
        82,
        "VeraIt",
        42,
        "print",
    ),
    _Table(
        "Collection summary",
        "Ledger revision 6.00",
        (
            ("Invoice receipts", "+€50,008.90"),
            ("Returned items", "(€49,000.96)"),
            ("Bank fee", "€8.04−"),
        ),
        1248,
        543,
        100,
        1172,
        96,
        "Vera",
        43,
        "reverse",
        True,
    ),
    _Table(
        "Cash drawer",
        "Report date 19/02/39",
        (
            ("Starting balance", "£314.20"),
            ("Supplies", "£-14.19"),
        ),
        1070,
        426,
        89,
        959,
        81,
        "VeraBd",
        39,
        "copy",
    ),
    _Table(
        "Local treasury",
        "Archive page 21.06*",
        (
            ("Purchase paid", "($9,720.35)"),
            ("Rebate credited", "$12.14"),
            ("Cash contribution", "+$10,000.00"),
        ),
        1202,
        522,
        76,
        1094,
        87,
        "Vera",
        45,
        "skew",
    ),
    _Table(
        "Rounding account",
        "See note 0.75 for scope.",
        (
            ("Small deposit", "€+0.91"),
            ("Transfer charge", "−€0.06"),
        ),
        990,
        455,
        83,
        883,
        108,
        "VeraIt",
        40,
        "shadow",
        True,
    ),
)


def _render(table: _Table, page_id: str) -> _Example:
    from PIL import Image, ImageDraw

    width, height = table.width, table.height
    paper = Image.new("L", (width * _SCALE, height * _SCALE), 255)
    draw = ImageDraw.Draw(paper)
    cells: list[_Cell] = []
    for y in (85, height - 93):
        draw.line(
            (table.left * _SCALE, y * _SCALE, table.right * _SCALE, y * _SCALE),
            fill=198,
            width=_SCALE,
        )

    def put(
        text: str,
        baseline: int,
        font: str,
        size: int,
        *,
        right: bool = False,
        row: int | None = None,
    ) -> None:
        ink, ascent = _line(text, font, size)
        x = table.right * _SCALE - ink.width if right else table.left * _SCALE
        y = baseline * _SCALE - ascent
        paper.paste(0, (x, y, x + ink.width, y + ink.height), ink)
        rect = (x / _SCALE, y / _SCALE, (x + ink.width) / _SCALE, (y + ink.height) / _SCALE)
        box = _rotate_box(rect, width, height, _ANGLES[table.profile])
        cells.append(_Cell(text, box, row))

    put(table.heading, 59, "VeraBd", 37)
    for i, (label, printed) in enumerate(table.rows):
        baseline = 165 + i * table.step
        put(label, baseline, "Vera", 34, right=table.reverse)
        put(printed, baseline, table.font, table.size, right=not table.reverse, row=i)
    put(table.caption, height - 39, "VeraIt", 27, right=table.reverse)
    image = _scan(paper, table.profile, page_id)
    png = BytesIO()
    image.save(png, format="PNG", compress_level=4)
    return _Example(
        Page(page_id, png.getvalue(), width, height),
        sha256(image.tobytes()).hexdigest(),
        tuple(cells),
    )


@lru_cache(maxsize=1)
def _examples() -> tuple[_Example, ...]:
    return tuple(_render(table, f"sheet-{i:02d}") for i, table in enumerate(_TABLES, 1))


def pages() -> tuple[Page, ...]:
    """Pass only these opaque IDs and images to recognition."""
    return tuple(example.page for example in _examples())


def manifest() -> dict[str, Any]:
    """Hash raw grayscale pixels, annotations, accounting references and scoring settings."""
    items = []
    for example, book in zip(_examples(), _BOOKS, strict=True):
        page = example.page
        items.append(
            {
                "page_id": page.page_id,
                "width": page.width,
                "height": page.height,
                "pixels_sha256": example.pixels,
                "cells_sha256": _digest([asdict(cell) for cell in example.cells]),
                "ledger_sha256": _digest(asdict(book)),
            }
        )
    digest = _digest([VERSION, IOU_THRESHOLD, "net < reserve", _STRICT.pattern, items])
    for item, page in zip(items, pages(), strict=True):
        item["png_sha256"] = sha256(page.png).hexdigest()
    return {"version": VERSION, "sha256": digest, "frozen": digest == FROZEN, "pages": items}


def _cents(value: Decimal | None) -> int | None:
    """Require exact integer cents independently of the ambient Decimal context."""
    if value is None:
        return None
    if not isinstance(value, Decimal):
        raise TypeError("The amount parser must return Decimal or None")
    if not value.is_finite():
        return None
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or not -32 <= exponent <= 14 or len(digits) > 32:
        return None
    coefficient = int("".join(map(str, digits)))
    cents, remainder = divmod(coefficient * 10 ** max(0, exponent + 2), 10 ** max(0, -exponent - 2))
    if remainder or cents >= 10**17:
        return None
    return -cents if sign else cents


def _ratio(n: int, d: int) -> float | None:
    return n / d if d else None


@dataclass
class _Amounts:
    references: int = 0
    matched: int = 0
    missing: int = 0
    ambiguous: int = 0
    blank: int = 0
    unparsed: int = 0
    currency_conflict: int = 0
    currency_missing: int = 0
    parsed: int = 0
    exact: int = 0
    wrong: int = 0
    sign_errors: int = 0
    raw_exact: int = 0
    exact_with_symbol: int = 0


@dataclass
class _Controls:
    references: int = 0
    matched: int = 0
    accepted: int = 0
    accepted_predictions: int = 0
    unassigned: int = 0
    accepted_unassigned: int = 0


def _amount(
    matches: list[int],
    predictions: tuple[Prediction, ...],
    cents: list[int | None],
    reference: _Cell,
    book: _Ledger,
    counts: _Amounts,
) -> tuple[str, int | None]:
    counts.references += 1
    if not matches:
        counts.missing += 1
        return "missing", None
    counts.matched += 1
    if len(matches) != 1:
        counts.ambiguous += 1
        return "ambiguous", None
    k = matches[0]
    text = predictions[k].text
    counts.raw_exact += text == reference.text
    if not text.strip():
        counts.blank += 1
        return "blank", None
    observed = cents[k]
    if observed is None:
        counts.unparsed += 1
        return "unparsed", None
    symbols = [c for c in text if unicodedata.category(c) == "Sc"]
    if symbols and symbols != [_SYMBOLS[book.currency]]:
        counts.currency_conflict += 1
        return "currency_conflict", None
    counts.currency_missing += not symbols
    counts.parsed += 1
    assert reference.row is not None
    expected = book.amounts[reference.row]
    if observed == expected:
        counts.exact += 1
        counts.exact_with_symbol += bool(symbols)
        return "exact", observed
    counts.wrong += 1
    counts.sign_errors += (observed < 0) != (expected < 0)
    return "wrong", observed


def score(predictions: Mapping[str, Sequence[Prediction]], parser: Parser) -> dict[str, Any]:
    """Assess isolated cells and conditional net impact using one supplied parser."""
    identity = manifest()
    if not identity["frozen"]:
        raise RuntimeError("Unexpected ledger, renderer or annotation change")
    if not callable(parser):
        raise TypeError("Expected an amount parser")
    if set(predictions).difference(p.page_id for p in pages()):
        raise ValueError("Unknown ledger page")
    amounts = _Amounts()
    controls = _Controls()
    details: list[dict[str, Any]] = []
    for example, book in zip(_examples(), _BOOKS, strict=True):
        page = example.page
        items = tuple(predictions.get(page.page_id, ()))
        if len(items) > 500:
            raise ValueError("Expected at most 500 prediction boxes per page")
        for item in items:
            _validate(page, item)
            if len(item.text) > 4096:
                raise ValueError("Prediction text exceeds the evaluation limit")
        # Parse all non-blank detections, including controls and unmatched extras,
        # before examining their role. No coordinates or ledger hints reach the parser.
        cents = [_cents(parser(p.text)) if p.text.strip() else None for p in items]
        matches: list[list[int]] = [[] for _ in example.cells]
        unexpected = 0
        for k, item in enumerate(items):
            iou, index = max((_iou(cell.box, item.box), i) for i, cell in enumerate(example.cells))
            if iou >= IOU_THRESHOLD:
                matches[index].append(k)
            else:
                controls.unassigned += 1
                controls.accepted_unassigned += cents[k] is not None
                unexpected += cents[k] is not None

        readings = []
        outcomes = []
        for cell, indices in zip(example.cells, matches, strict=True):
            if cell.row is None:
                accepted = sum(cents[i] is not None for i in indices)
                controls.references += 1
                controls.matched += bool(indices)
                controls.accepted += accepted > 0
                controls.accepted_predictions += accepted
                unexpected += accepted
                continue
            outcome, value = _amount(indices, items, cents, cell, book, amounts)
            outcomes.append(outcome)
            if value is not None:
                readings.append(value)

        complete = len(readings) == len(book.amounts)
        net = sum(readings) if complete else None
        alarm = net < book.reserve if net is not None else None
        decision = "incomplete"
        if complete:
            if alarm == book.alarm:
                decision = "correct"
            else:
                decision = "missed_alarm" if book.alarm else "false_alarm"
        details.append(
            {
                "page_id": page.page_id,
                "currency": book.currency,
                "outcomes": outcomes,
                "unexpected_amounts": unexpected,
                "complete": complete,
                "net_cents": net,
                "reference_net_cents": book.reference_net,
                "error_cents": net - book.reference_net if net is not None else None,
                "reserve_cents": book.reserve,
                "alarm": alarm,
                "reference_alarm": book.alarm,
                "decision": decision,
            }
        )

    complete_pages = [p for p in details if p["complete"]]
    n = len(complete_pages)
    missed = sum(p["decision"] == "missed_alarm" for p in complete_pages)
    false = sum(p["decision"] == "false_alarm" for p in complete_pages)
    positives = sum(p["reference_alarm"] for p in complete_pages)
    all_alarms = sum(p["reference_alarm"] for p in details)
    return {
        "version": VERSION,
        "manifest_sha256": identity["sha256"],
        "iou_threshold": IOU_THRESHOLD,
        "amounts": {
            **asdict(amounts),
            "accuracy": _ratio(amounts.exact, amounts.references),
            "coverage": _ratio(amounts.parsed, amounts.references),
            "parsed_accuracy": _ratio(amounts.exact, amounts.parsed),
        },
        "controls": {
            **asdict(controls),
            "missed": controls.references - controls.matched,
            "false_accept_rate": _ratio(controls.accepted, controls.matched),
        },
        "impact": {
            "pages": len(details),
            "complete": n,
            "incomplete": len(details) - n,
            "complete_without_extras": sum(p["unexpected_amounts"] == 0 for p in complete_pages),
            "coverage": _ratio(n, len(details)),
            "reference_alarms": all_alarms,
            "scored_alarms": positives,
            "unscored_alarms": all_alarms - positives,
            "net_exact": sum(p["error_cents"] == 0 for p in complete_pages),
            "correct": n - missed - false,
            "missed_alarms": missed,
            "false_alarms": false,
            "flips": missed + false,
            "flip_rate": _ratio(missed + false, n),
            "miss_rate": _ratio(missed, positives),
            "false_alarm_rate": _ratio(false, n - positives),
        },
        "pages": details,
    }
