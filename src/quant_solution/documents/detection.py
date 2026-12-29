"""Broad formula candidates for review. Detection makes no correctness claim."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .base import Region

_MATH = re.compile(
    r"[∑∫∂∞√≤≥≠±²³]|\\(?:frac|sum|sqrt|int|begin)\b|"
    r"(?<=[\w)%\]])\s*[=^*/<>−+×÷]\s*(?=[\w(.\[−—-])|(?<=\w) - (?=\w)"
)


# Deliberately exclude isolated integers and prose with embedded dates.
_MONEY = r"(?:(?:[A-Z]{3}|[$€£¥₹])\s*)"
_GROUPED = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_AMOUNT = rf"(?:{_GROUPED}(?:\.\d+)?|\.\d+)"
_UNIT = r"(?:[%‰]|bps?|[A-Z]{3}|kg|km|ms|s|m|g|h)"
_SIGN = r"[-+−]\s*"
_QUANTITY = re.compile(
    rf"(?:(?:{_SIGN})?{_MONEY}|{_MONEY}(?:{_SIGN})?){_AMOUNT}"
    rf"|{_MONEY}\(\s*{_AMOUNT}\s*\)|\(\s*{_MONEY}{_AMOUNT}\s*\)"
    rf"|\(\s*{_GROUPED}\.\d+\s*\)"
    rf"|(?:{_SIGN})?(?:{_AMOUNT}\s*{_UNIT}|(?:{_GROUPED})?\.\d+"
    rf"|{_AMOUNT}[eE][-+−]?\d+(?:\s*{_UNIT})?)"
)


@dataclass(frozen=True)
class Candidate:
    locator: str
    raw: str
    start: int
    end: int
    reason: str


def eligible(region: Region) -> bool:
    """A text role that can supply a substantive mathematical anchor."""
    return not (
        region.kind
        in {"citation", "reference", "rights", "script", "footnote", "processing-instruction"}
        or {"rights-text-only", "deleted-text", "reported-original", "quarantine"}.intersection(
            region.warnings
        )
        or any(part.startswith(("reference-", "footnote-")) for part in region.component.split("."))
    )


def detect(region: Region, *, quantities: bool = False) -> tuple[Candidate, ...]:
    """Return line spans inside a region without rewriting signs or scripts."""
    if not eligible(region):
        return ()
    if region.kind in {"formula", "mathml", "tex", "tex-math"}:
        return (
            Candidate(region.locator, region.raw, 0, len(region.raw), "source or parser label"),
        )
    matches = []
    for line in re.finditer(r"[^\n\r]+", region.raw):
        if quantities and _QUANTITY.fullmatch(line.group().strip()):
            matches.append(
                Candidate(region.locator, line.group(), line.start(), line.end(), "quantity")
            )
        elif _MATH.search(line.group()):
            matches.append(
                Candidate(region.locator, line.group(), line.start(), line.end(), "operator")
            )
    return tuple(matches)
