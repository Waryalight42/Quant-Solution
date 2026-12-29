"""Equal-budget comparisons with independently specified complete and incomplete questions."""

from __future__ import annotations

import json
from dataclasses import asdict
from tempfile import TemporaryDirectory
from time import perf_counter

from ..acquisition.permissions import Action, Decision
from ..documents.library import scope
from ..knowledge.gaps import Limits, Objective, investigate
from ..knowledge.notebook import Notebook
from ..knowledge.records import Anchor, Claim, Link, Review
from ..project import Project, fingerprint

# Each group represents a synthetic publication family. Two versions of the
# clock definition share a family. Grouping and relevance are scorer-only.
_NOTES = (
    ("clock", "A period is one quarter.", (), (), (), "timing"),
    ("lag", "A quarter is the payment interval.", (), (), (), "timing"),
    (
        "rate",
        "A rate is an effective fraction per period.",
        ("clock",),
        ("fixed rate",),
        (),
        "rates",
    ),
    ("income", "Income is the basket cash receipt.", (), (), (), "flows"),
    (
        "worth",
        "Discount the cash receipt over one quarter.",
        ("rate", "income"),
        (),
        (),
        "discount",
    ),
    ("aside", "Discount discount sale receipt at the basket shop.", (), (), (), "retail"),
    ("risk", "The risk measure requires a specified tail.", (), (), ("tail level",), "risk"),
    ("pending", "Draft estimate of income tax.", (), (), (), "tax"),
)
_REVIEW = {"actor": "reviewer", "reason": "Checked synthetic source"}


def collection(folder: str) -> Notebook:
    book = Notebook(Project(folder, create=True))
    lib = book.library
    for name, body, requires, assumptions, missing, _ in _NOTES:
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            lib.permissions.decide(
                scope(name), action, Decision.ALLOW, reason="Fixture", evidence="Invented"
            )
        d = lib.ingest(name, body.encode(), "text")
        [obs] = lib.observations(lib.extract(d.id).id)
        links = tuple(Link("requires", v) for v in requires)
        if name == "rate":
            links += (Link("cites", "lag"),)
        proposal = book.propose(
            Claim(name, "definition", body, (Anchor(obs.id),), links, assumptions, missing),
            **_REVIEW,
        )
        if name not in ("risk", "pending"):
            book.review(name, proposal.token, Review.ACCEPT, acknowledge=assumptions, **_REVIEW)
    return book


def _questions():
    return (
        (
            Objective("Discount the basket cash receipt?", ("worth",), assumptions=("fixed rate",)),
            True,
            ("rate", "income", "clock", "worth", "lag"),
        ),
        (Objective("Cash receipt rate?", ("worth",)), False, ("rate", "income", "clock", "worth")),
        (
            Objective("Rate per period?", ("rate",), assumptions=("fixed rate",)),
            True,
            ("clock", "rate", "lag"),
        ),
        (Objective("Basket cash receipt?", ("income",)), True, ("income",)),
        (Objective("Which tail level?", ("risk",)), False, ("risk",)),
        (Objective("Basket receipts?", ("missing",)), False, ()),
        (Objective("How much income tax?", ("pending",)), False, ("pending",)),
        (
            Objective("Income over one quarter?", ("income", "clock")),
            True,
            ("income", "clock", "lag"),
        ),
    )


DEFAULT_BUDGET = Limits(requests=5, leads=3)


def benchmark(limits: Limits = DEFAULT_BUDGET) -> dict:
    tasks = _questions()
    families = {row[0]: row[-1] for row in _NOTES}
    result: dict = {
        "fixture": fingerprint([_NOTES, [asdict(t) for t, _, _ in tasks]]),
        "labels": fingerprint([(ok, items) for _, ok, items in tasks]),
        "budget": asdict(limits),
        "questions": len(tasks),
        "strategies": {},
    }
    with TemporaryDirectory() as folder:
        book = collection(folder)
        for strategy in ("requirements", "relevance"):
            supported = false = proper = missed = cost = assumptions = documents = 0
            groups: set[str] = set()
            start = perf_counter()
            for objective, truth, relevant in tasks:
                r = investigate(book, objective, limits, strategy=strategy)
                hits = {x.subject for x in r.supported + r.related}.intersection(relevant)
                groups.update(families[k] for k in hits)
                documents += len(hits)
                supported += int(truth and not r.withheld)
                false += int(not truth and not r.withheld)
                proper += int(not truth and r.withheld)
                missed += int(truth and r.withheld)
                assumptions += int("fixed rate" in r.undeclared)
                cost += r.requests
            seconds = perf_counter() - start
            result["strategies"][strategy] = {
                "supported": supported,
                "false_support": false,
                "appropriate_abstentions": proper,
                "missed_support": missed,
                "relevant_document_hits": documents,
                "distinct_families": len(groups),
                "missing_assumptions_detected": assumptions,
                "requests": cost,
                "requests_per_supported": cost / supported if supported else None,
                "external_cost_per_supported": 0 if supported else None,
                "seconds": seconds,
                "seconds_per_supported": seconds / supported if supported else None,
            }
    return result


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
