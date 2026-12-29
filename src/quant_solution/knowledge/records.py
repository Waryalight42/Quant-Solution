"""Checks shared by the notebook, search and review interfaces."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from enum import StrEnum

from ..project import text
from ..verification.math import compare

DEPENDENCIES = frozenset({"requires", "derives_from", "supported_by", "implements", "applies_to"})
CHALLENGES = frozenset({"contradicts", "corrects", "supersedes"})
RELATIONS = (
    DEPENDENCIES
    | CHALLENGES
    | {"defines", "generalizes", "specializes", "supports", "alternative_to", "cites", "related"}
)
TYPES = (
    "definition",
    "theorem",
    "lemma",
    "corollary",
    "identity",
    "inequality",
    "algorithm",
    "numerical_method",
    "distribution",
    "statistical_test",
    "financial_model",
    "financial_application",
    "variable",
    "research_method",
    "evidence",
    "implementation",
    "example",
)


def key(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"[a-z][a-z0-9._-]{0,63}", value):
        raise ValueError("Expected a short lowercase key")
    return value


def digest(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Expected an exact revision or observation identifier")
    return value


def _sequence(items, *, count=32, size=200) -> tuple:
    if type(items) is not tuple or len(items) > count:
        raise ValueError("Expected a bounded tuple")
    if size:
        for item in items:
            text(item, size)
    if len(set(items)) != len(items):
        raise ValueError("Duplicate entry")
    return items


class Review(StrEnum):
    PROPOSE = "propose"
    ACCEPT = "accept"
    REJECT = "reject"
    CORRECT = "correct"
    DEFER = "defer"
    REQUEST = "request_evidence"
    DISAGREE = "disagree"
    REOPEN = "reopen"
    REVOKE = "revoke"


@dataclass(frozen=True)
class Anchor:
    observation: str
    start: int = 0
    end: int | None = None
    against: bool = False

    def __post_init__(self):
        digest(self.observation)
        if (
            type(self.start) is not int
            or not 0 <= self.start < 65536
            or self.end is not None
            and (type(self.end) is not int or not self.start < self.end <= 65536)
            or type(self.against) is not bool
        ):
            raise ValueError("Invalid observation span")

    def excerpt(self, raw: str) -> str:
        if self.start >= len(raw) or (self.end is not None and self.end > len(raw)):
            raise ValueError("Span outside original observation")
        result = raw[self.start : self.end]
        if not result.strip():
            raise ValueError("Missing evidence text")
        return result


@dataclass(frozen=True)
class Link:
    relation: str
    target: str

    def __post_init__(self):
        key(self.target)
        if self.relation not in RELATIONS:
            raise ValueError("Unknown relationship")


@dataclass(frozen=True)
class Formula:
    """The reviewed reading and comparator, separate from the observed source."""

    reading: str
    reference: str
    domains: tuple[tuple[str, str], ...] = ()
    units: tuple[tuple[str, str], ...] = ()
    symbolic: bool = False

    def __post_init__(self):
        text(self.reading)
        text(self.reference)
        for pairs in (self.domains, self.units):
            for pair in _sequence(pairs, count=8, size=0):
                if type(pair) is not tuple or len(pair) != 2:
                    raise ValueError("Expected name and declaration")
                text(pair[0], 64)
                text(pair[1], 64)
            if len(dict(pairs)) != len(pairs):
                raise ValueError("Repeated symbol")
        if type(self.symbolic) is not bool:
            raise ValueError("Expected boolean symbolic option")

    def check(self) -> dict:
        result = compare(
            self.reading,
            self.reference,
            assumptions=dict(self.domains),
            units=dict(self.units) or None,
            symbolic=self.symbolic,
        )
        return {
            "status": result.status,
            "reasons": list(result.reasons),
            "requirements": list(result.requirements),
            "samples": len(result.samples),
            "counterexample": asdict(result.counterexample) if result.counterexample else None,
            "normalized": result.left.normalized if result.left else None,
            "transformations": list(result.left.transformations) if result.left else [],
            "backend": asdict(result.symbolic) if result.symbolic else None,
        }


@dataclass(frozen=True)
class Claim:
    key: str
    kind: str
    statement: str
    anchors: tuple[Anchor, ...]
    links: tuple[Link, ...] = ()
    assumptions: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    formula: Formula | None = None

    def __post_init__(self):
        key(self.key)
        key(self.kind)  # Domain extensions use the same key grammar.
        text(self.statement, 4096)
        if not self.anchors or not all(
            type(a) is Anchor for a in _sequence(self.anchors, count=12, size=0)
        ):
            raise ValueError("Select at least one observation")
        if not all(type(a) is Link for a in _sequence(self.links, size=0)):
            raise ValueError("Expected typed links")
        if any(a.target == self.key for a in self.links):
            raise ValueError("A claim cannot cite itself")
        for entries in (self.assumptions, self.missing, self.aliases):
            _sequence(entries, count=16)
        if self.formula is not None and type(self.formula) is not Formula:
            raise ValueError("Expected a formula")

    @property
    def requires(self) -> tuple[str, ...]:
        return tuple(sorted({link.target for link in self.links if link.relation in DEPENDENCIES}))

    @property
    def declarations(self) -> tuple[str, ...]:
        items = list(self.assumptions)
        if self.formula:
            items.extend(f"{name} in {domain}" for name, domain in self.formula.domains)
            items.extend(f"{name} [{label}]" for name, label in self.formula.units)
        return tuple(dict.fromkeys(items))

    @classmethod
    def from_dict(cls, obj: dict) -> Claim:
        fields = obj.copy()
        fields["anchors"] = tuple(Anchor(**a) for a in fields["anchors"])
        fields["links"] = tuple(Link(**a) for a in fields.get("links", ()))
        for name in ("assumptions", "missing", "aliases"):
            value = fields.get(name, ())
            if type(value) not in (list, tuple):
                raise ValueError("Expected an array")
            fields[name] = tuple(value)
        if fields.get("formula") is not None:
            formula = fields["formula"].copy()
            for name in ("domains", "units"):
                values = formula.get(name, ())
                if type(values) not in (list, tuple) or any(
                    type(v) not in (list, tuple) for v in values
                ):
                    raise ValueError("Expected pairs")
                formula[name] = tuple(tuple(pair) for pair in values)
            fields["formula"] = Formula(**formula)
        return cls(**fields)


@dataclass(frozen=True)
class Revision:
    claim: Claim
    number: int
    token: str
    previous: str
    recorded_ms: int
    action: Review
    actor: str
    reason: str
    check: dict
    dependencies: dict[str, str]
    acknowledged: tuple[str, ...]
    challenge_digest: str
    transcription: str


@dataclass(frozen=True)
class Entry:
    revision: Revision
    blockers: tuple[str, ...]

    @property
    def claim(self) -> Claim:
        return self.revision.claim

    @property
    def token(self) -> str:
        return self.revision.token

    @property
    def accepted(self) -> bool:
        return self.revision.action == Review.ACCEPT and not self.blockers

    @property
    def status(self) -> str:
        if self.revision.action == Review.ACCEPT:
            return "accepted" if self.accepted else "invalidated"
        return {
            Review.PROPOSE: "pending",
            Review.REJECT: "rejected",
            Review.CORRECT: "corrected",
            Review.DEFER: "deferred",
            Review.REQUEST: "evidence_requested",
            Review.DISAGREE: "disputed",
            Review.REOPEN: "reopened",
            Review.REVOKE: "revoked",
        }[self.revision.action]
