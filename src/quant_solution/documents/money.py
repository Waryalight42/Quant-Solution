"""Conservative readings of printed amounts. No OCR repair, conversion or posting."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .library import Library

# This notation uses a period decimal separator and optional comma groups.
# A bare currency symbol is a glyph, never an inferred jurisdiction.
_NUMBER = re.compile(r"(?:0|[1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})\.[0-9]{2}")
_PREFIX = re.compile(r"(USD|EUR|GBP|[$£€])")
_MINUS = ("-", "−")


@dataclass(frozen=True)
class Amount:
    raw: str
    marker: str
    value: Decimal
    notation: str


def read_amount(text: str) -> Amount | None:
    """Read one unambiguous amount with an explicit unit. Preserve sign and text."""
    if type(text) is not str:
        raise TypeError("An amount requires text")
    if (
        len(text) > 64
        or not text
        or any(not (c.isprintable() or c in "\u00a0\u202f") for c in text)
    ):
        return None
    line = text.strip()
    if not line:
        return None
    notation = "unsigned"
    negative = False
    if line.startswith("(") and line.endswith(")"):
        line = line[1:-1].strip()
        notation = "parentheses"
        negative = True
    elif line.endswith(_MINUS):
        line = line[:-1].rstrip()
        notation = "trailing minus"
        negative = True
    elif line.startswith((*_MINUS, "+")):
        negative = line[0] in _MINUS
        notation = "leading sign"
        line = line[1:].lstrip()
    match = _PREFIX.match(line)
    if not match:
        return None
    marker = match[0]
    digits = line[len(marker) :].lstrip()
    if notation == "unsigned" and digits.startswith((*_MINUS, "+")):
        negative = digits[0] in _MINUS
        notation = "sign after unit"
        digits = digits[1:].lstrip()
    if not _NUMBER.fullmatch(digits):
        return None
    value = Decimal(digits.replace(",", ""))
    return Amount(text, marker, value.copy_negate() if negative else value, notation)


def decimal_reading(text: str) -> Decimal | None:
    """For isolated single-currency evaluation only. Do not aggregate without units."""
    amount = read_amount(text)
    return None if amount is None else amount.value


@dataclass(frozen=True)
class Balance:
    marker: str
    net: Decimal
    below_reserve: bool
    observations: tuple[str, ...]


def check_balance(
    library: Library, run_id: str, observations: tuple[str, ...], *, marker: str, reserve: Decimal
) -> Balance:
    """Recompute an explicitly selected set of lines for review. Never infer completeness."""
    if (
        type(observations) is not tuple
        or not 1 <= len(observations) <= 128
        or any(type(k) is not str or len(k) != 64 for k in observations)
        or len(set(observations)) != len(observations)
        or type(marker) is not str
        or not _PREFIX.fullmatch(marker)
        or type(reserve) is not Decimal
        or not reserve.is_finite()
        or reserve.as_tuple().exponent not in (0, -1, -2)
        or reserve.copy_abs() > 10**14
    ):
        raise ValueError("Select unique observations, one unit and a reserve in whole cents")
    rows = library.observations(run_id)
    available = {r.id: r for r in rows}
    cents = 0
    for key in observations:
        if key not in available:
            raise PermissionError("Observation unavailable for this extraction")
        row = available[key]
        if row.engine not in ("rapidocr", "tesserocr"):
            raise ValueError("Expected an OCR observation")
        amount = read_amount(row.region.raw.rstrip("\r\n"))
        if amount is None or amount.marker != marker:
            raise ValueError("Resolve mixed units or uncertain readings before comparing")
        # Coefficient and sign come from literal text, independently of Decimal context.
        number = amount.value.as_tuple()
        cents += (-1 if number.sign else 1) * int("".join(map(str, number.digits)))
    net = Decimal(f"{cents}e-2")
    if library.observations(run_id) != rows:
        raise PermissionError("Source changed during comparison")
    return Balance(marker, net, net < reserve, observations)
