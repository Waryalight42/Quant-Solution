"""Contracts for bounded, side-effect-free extraction adapters."""

from __future__ import annotations

from dataclasses import dataclass

from ..acquisition.contracts import Record

Box = tuple[float, float, float, float]


class Refused(ValueError):
    """Input rejected without exposing its contents."""


class Unavailable(RuntimeError):
    """Optional engine or local resources unavailable."""


@dataclass(frozen=True)
class Region:
    """A location within the source. Box coordinates are left, top, right, bottom."""

    raw: str
    locator: str
    kind: str = "text"
    page: int | None = None
    box: Box | None = None
    units: str = ""
    confidence: float | None = None
    warnings: tuple[str, ...] = ()
    component: str = ""


@dataclass(frozen=True)
class Extraction:
    engine: str
    version: str
    regions: tuple[Region, ...]
    warnings: tuple[str, ...] = ()
    records: tuple[Record, ...] = ()
