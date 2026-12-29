"""Bounded, offline investigation of explicit claim requirements and related leads."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from ..acquisition.permissions import Action
from ..project import text
from .graph import cycle_groups
from .notebook import Notebook
from .records import Entry, key
from .search import Index, tokenize


@dataclass(frozen=True)
class Objective:
    question: str
    targets: tuple[str, ...] = ()
    variables: tuple[str, ...] = ()
    inputs: tuple[tuple[str, str], ...] = ()
    assumptions: tuple[str, ...] = ()

    def __post_init__(self):
        text(self.question, 256)
        if not tokenize(self.question):
            raise ValueError("A searchable question is required")
        for names in (self.targets, self.variables, self.inputs, self.assumptions):
            if type(names) is not tuple or len(names) > 24:
                raise ValueError("Use up to 24 items per field")
        for name in self.targets + self.variables:
            key(name)
        for declaration in self.assumptions:
            text(declaration, 200)
        for pair in self.inputs:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("Supply a variable name and its declared value")
            key(pair[0])
            text(pair[1], 128)
        for names in (
            self.targets,
            self.variables,
            self.assumptions,
            tuple(p[0] for p in self.inputs),
        ):
            if len(set(names)) != len(names):
                raise ValueError("Repeated requirement")

    @property
    def topics(self) -> tuple[str, ...]:
        return tuple(s.strip() for s in self.question.split("?") if s.strip())


@dataclass(frozen=True)
class Limits:
    requests: int = 16
    depth: int = 4
    evidence_bytes: int = 65_536
    leads: int = 5

    def __post_init__(self):
        for n, low, high in (
            (self.requests, 1, 128),
            (self.depth, 0, 16),
            (self.evidence_bytes, 1, 1_048_576),
            (self.leads, 0, 24),
        ):
            if type(n) is not int or not low <= n <= high:
                raise ValueError("Invalid investigation budget")


@dataclass(frozen=True)
class Finding:
    subject: str
    revision: str
    status: str
    statement: str
    sources: tuple[str, ...]
    citations: tuple[str, ...]


@dataclass(frozen=True, order=True)
class Task:
    priority: int
    subject: str
    action: str


@dataclass(frozen=True)
class Investigation:
    objective: Objective
    topics: tuple[str, ...]
    supported: tuple[Finding, ...]
    related: tuple[Finding, ...]
    verified_targets: tuple[str, ...]
    missing: tuple[str, ...]
    undeclared: tuple[str, ...]
    contradictions: tuple[str, ...]
    cycles: tuple[tuple[str, ...], ...]
    tasks: tuple[Task, ...]
    requests: int
    evidence_bytes: int
    stops: tuple[str, ...]

    @property
    def withheld(self) -> bool:
        return not self.verified_targets or len(self.verified_targets) != len(
            self.objective.targets
        )


def _view(book: Notebook) -> dict[str, Entry]:
    return {k: v for k, v in book.entries(Action.INDEX).items() if v.status != "revoked"}


def investigate(
    book: Notebook,
    objective: Objective,
    limits: Limits = Limits(),
    *,
    strategy: str = "requirements",
    backend: str = "core",
) -> Investigation:
    """Check declared targets only. A search match never establishes the answer."""
    if type(objective) is not Objective or type(limits) is not Limits:
        raise TypeError("Expected a structured objective and limits")
    if strategy not in ("requirements", "relevance"):
        raise ValueError("Choose requirements or relevance")
    generation = book.generation()
    view = _view(book)
    required = deque((t, 0) for t in objective.targets)
    leads: deque[tuple[str, int]] = deque()
    spent = used = 0
    scheduled = set(objective.targets)
    seen: dict[str, Finding] = {}
    failed: set[str] = set()
    tasks: set[Task] = set()
    absent = set(objective.variables) - dict(objective.inputs).keys()
    assumptions = set(objective.assumptions)
    undeclared: set[str] = set()
    challenges: set[str] = set()
    stops: set[str] = set()
    if not objective.targets:
        tasks.add(Task(0, "objective", "select exact claim targets"))
    for v in absent:
        tasks.add(Task(0, v, "supply input and unit"))
    missing = set(absent)
    if limits.leads:
        # Both strategies pay the same fixed lookup cost. Lookups use no network.
        with Index(book, backend=backend) as index:
            for topic in objective.topics:
                if spent >= limits.requests:
                    stops.add("requests")
                    break
                # Index bounds the original string and the normalized term count.
                # Unicode normalization can expand one character into several.
                # Trim the bounded original question to preserve complete terms.
                words = tokenize(topic)
                while len(set(words)) > 24:
                    topic = topic[:-1].rstrip()
                    words = tokenize(topic)
                if not words:
                    continue
                spent += 1
                for hit in index.find(topic, status="", limit=limits.leads):
                    if hit.subject not in scheduled and len(leads) < limits.leads:
                        leads.append((hit.subject, 0))
                        scheduled.add(hit.subject)
    # Requirements can also arrive through a path that was previously a lead.
    classified: set[str] = set()
    inspected: set[str] = set()
    while required or leads:
        demand = bool(required) and (strategy == "requirements" or not leads)
        target, level = (required if demand else leads).popleft()
        if level > limits.depth:
            if demand and target not in classified:
                tasks.add(Task(1, target, "extend depth"))
                stops.add("depth")
            continue
        if demand and target in classified or not demand and target in inspected:
            continue
        if target not in inspected and spent >= limits.requests:
            stops.add("requests")
            if demand:
                tasks.add(Task(1, target, "inspect prerequisite"))
            continue
        if demand:
            classified.add(target)
        entry = view.get(target)
        if target not in inspected:
            spent += 1
            inspected.add(target)
            if entry is not None:
                claim = entry.claim
                size = len(claim.statement.encode("utf8"))
                if used + size > limits.evidence_bytes:
                    stops.add("bytes")
                    tasks.add(Task(1, target, "increase reading allowance"))
                    continue
                try:
                    checked, rows = book.inspect(target)
                except KeyError:
                    # A newly withdrawn lead can have a name the caller never supplied.
                    raise PermissionError("Claim unavailable during investigation") from None
                if checked != entry:
                    raise PermissionError("A claim changed during investigation")
                used += size
                sources = tuple(sorted({row.document.id for row in rows}))
                citations = tuple(
                    sorted(
                        {
                            link.target
                            for link in claim.links
                            if link.relation in ("cites", "related", "alternative_to")
                            and link.target in view
                        }
                    )
                )
                seen[target] = Finding(
                    target, entry.token, entry.status, claim.statement, sources, citations
                )
                for other in citations:
                    if other not in scheduled and len(scheduled) < limits.leads + len(
                        objective.targets
                    ):
                        leads.append((other, level + 1))
                        scheduled.add(other)
        if not demand:
            continue
        if not entry or target not in seen:
            missing.add(target)
            tasks.add(Task(1, target, "obtain authorized evidence"))
            failed.add(target)
            continue
        c = entry.claim
        if not entry.accepted:
            failed.add(target)
            tasks.add(Task(1, target, "review current evidence"))
        for definition in c.missing:
            missing.add(definition)
            tasks.add(Task(1, target, "define " + definition))
        for condition in set(c.declarations) - assumptions:
            undeclared.add(condition)
            failed.add(target)
            tasks.add(Task(1, target, "establish " + condition))
        if entry.status == "disputed" or any(
            "contradict" in b or "contrary" in b for b in entry.blockers
        ):
            challenges.add(target)
            failed.add(target)
            tasks.add(Task(0, target, "resolve contrary evidence"))
        required.extend((name, level + 1) for name in c.requires if name not in classified)
    for subject, _ in required:
        if subject not in classified:
            tasks.add(Task(1, subject, "inspect prerequisite"))
    edges = {k: view[k].claim.requires for k in sorted(classified.intersection(seen))}
    cycles = cycle_groups(edges)
    for group in cycles:
        for member in group:
            failed.add(member)
            tasks.add(Task(0, member, "resolve circular definitions"))
    eligible = set(edges) - failed
    # Only the fully explored, acyclic and assumption-complete closure qualifies.
    changed = True
    while changed:
        blocked = {k for k in eligible if not set(edges[k]) <= eligible}
        changed = bool(blocked)
        eligible -= blocked
    if absent:
        eligible.clear()
    result = Investigation(
        objective,
        objective.topics,
        tuple(seen[k] for k in sorted(eligible)),
        tuple(v for k, v in seen.items() if k not in eligible),
        tuple(k for k in objective.targets if k in eligible),
        tuple(sorted(missing)),
        tuple(sorted(undeclared)),
        tuple(sorted(challenges)),
        cycles,
        tuple(sorted(tasks)),
        spent,
        used,
        tuple(sorted(stops)),
    )
    if view != _view(book) or generation != book.generation():
        raise PermissionError("Project changed during investigation")
    return result
