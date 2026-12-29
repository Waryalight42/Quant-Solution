"""Compare an explicit sequence of reviewed amounts with a reported NPV."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from ...documents.detection import eligible
from ...documents.money import read_amount
from ...knowledge.gaps import Limits, Objective, investigate
from ...knowledge.notebook import Notebook
from ...knowledge.records import digest, key
from ..experiments import Observation, evaluate
from ..methods import default_registry, solve

CONVENTIONS = next(m.assumptions for m in default_registry().methods if m.key == "npv")


@dataclass(frozen=True)
class Assessment:
    revision: str
    source_count: int
    observations: tuple[str, ...]
    marker: str
    rate: str
    estimate: float
    reference_numerator: int
    reference_denominator: int
    injected: bool
    impact: dict


def assess_npv(
    book: Notebook,
    subject: str,
    revision: str,
    *,
    marker: str,
    rate: Decimal,
    assumptions: tuple[str, ...],
    reported: float,
    threshold: float,
    materiality: float,
    injected: bool = False,
) -> Assessment:
    """A local review aid. The caller supplies the reported value and its origin."""
    key(subject)
    digest(revision)
    if (
        type(injected) is not bool
        or type(rate) is not Decimal
        or not rate.is_finite()
        or type(marker) is not str
        or type(assumptions) is not tuple
        or not -1 < rate <= 10
        or not -12 <= int(str(rate.as_tuple().exponent)) <= 0
        or type(reported) not in (int, float)
    ):
        raise ValueError("Use a finite effective decimal rate with at most twelve places")
    generation = book.generation()
    result = investigate(
        book,
        Objective("Discount approved cash flows?", (subject,), assumptions=assumptions),
        Limits(leads=0),
    )
    if result.withheld:
        raise PermissionError("Missing current reviewed support")
    try:
        entry, rows = book.inspect(subject)
    except KeyError:
        raise PermissionError("Evidence withdrawn before assessment") from None
    claim = entry.claim
    if entry.token != revision or not entry.accepted or claim.kind != "financial_application":
        raise PermissionError("Select the current accepted financial application")
    if not set(CONVENTIONS) <= set(claim.declarations) or not 2 <= len(rows) <= 12:
        raise ValueError("Review timing and rate conventions on an ordered schedule")
    amounts = []
    spans: dict[str, list[tuple[int, int]]] = {}
    for anchor, row in zip(claim.anchors, rows, strict=True):
        if not eligible(row.region) or anchor.against:
            raise ValueError("An amount requires substantive evidence")
        end = anchor.end if anchor.end is not None else len(row.region.raw)
        used = spans.setdefault(row.id, [])
        if any(start < end and stop > anchor.start for start, stop in used):
            raise ValueError("Overlapping cash flow observations")
        used.append((anchor.start, end))
        raw = row.region.raw
        # An excerpt that drops a sign, precision, or scale changes the value.
        before = raw[: anchor.start].rsplit("\n", 1)[-1]
        after = raw[end:].split("\n", 1)[0]
        if before.strip(" \t") or after.strip(" \t\r"):
            raise ValueError("Select the complete signed amount line")
        amount = read_amount(anchor.excerpt(raw).rstrip("\r\n"))
        if amount is None or amount.marker != marker:
            raise ValueError("Resolve ambiguous currency or digits before valuation")
        amounts.append(amount.value)
    inputs = {"cashflows": tuple(float(x) for x in amounts), "rate": float(rate)}
    solution = solve("npv", inputs)
    if solution.status != "solved" or solution.value is None:
        raise ArithmeticError("Independent numerical paths disagree")
    reference = sum(
        (Fraction(a) / (1 + Fraction(rate)) ** i for i, a in enumerate(amounts)), Fraction(0)
    )
    row_in = Observation("checked", "npv", inputs, reported, threshold, materiality)
    impact = evaluate((row_in,), {"checked": float(reference)}, budget=1)
    for approximation in (solution.value, impact["cases"][0]["recomputed"]):
        if (
            approximation is None
            or not math.isfinite(approximation)
            or abs(Fraction(approximation) - reference) >= Fraction(str(materiality))
            or (approximation >= threshold) != (reference >= Fraction(str(threshold)))
        ):
            raise ArithmeticError("A numeric approximation changes the review outcome")
    entry_score = impact["cases"][0]
    target = Fraction(str(threshold))
    exact_report = Fraction(str(reported))
    if entry_score["material"] != (
        abs(exact_report - reference) >= Fraction(str(materiality))
    ) or entry_score["decision_reversal"] != ((exact_report >= target) != (reference >= target)):
        raise ArithmeticError("Reported comparison changes at full precision")
    impact["origin"] = "injected report" if injected else "caller report"
    if (
        generation != book.generation()
        or investigate(book, result.objective, Limits(leads=0)) != result
    ):
        raise PermissionError("Evidence changed during computation")
    return Assessment(
        revision,
        len({r.document.id for r in rows}),
        tuple(r.id for r in rows),
        marker,
        str(rate),
        solution.value,
        reference.numerator,
        reference.denominator,
        injected,
        impact,
    )
