"""Frozen synthetic retrieval holdout with hard negatives and withdrawn evidence."""

from __future__ import annotations

import json
from contextlib import ExitStack
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from ..acquisition.permissions import Action, Decision
from ..documents.library import scope
from ..knowledge.notebook import Notebook
from ..knowledge.records import Anchor, Claim, Link, Review
from ..knowledge.search import BACKENDS, Hit, Index
from ..project import Project, fingerprint
from .retrieval_trials import _version

# Each row is an original, invented teaching example. No ranking labels enter the index.
_NOTES = {
    "s01": "Straight line depreciation spreads equipment cost less residual value evenly over useful life.",
    "s02": "An asset costing 900 with a salvage value of 100 loses 200 yearly over four years under equal annual allocation.",
    "s03": "This depreciation worksheet rejects straight line allocation and requires a declining balance schedule.",
    "s04": "The harmonic mean of positive speeds is the count divided by the sum of reciprocal speeds.",
    "s05": "On two equal distance legs at 30 and 60 the overall average speed is 40.",
    "s06": "The average speed for equal time legs at 30 and 60 is 45 because distances differ.",
    "s07": "Inventory turnover divides cost of goods sold by average inventory.",
    "s08": "A retailer with annual cost of sales of 400 and typical stock of 50 rotates its stock eight times.",
    "s09": "Employee turnover at the inventory desk counts departures against average headcount.",
    "s10": "The interquartile range subtracts the first quartile from the third quartile.",
    "s11": "The width of the middle fifty percent is 7 when the lower and upper quartiles are 2 and 9.",
    "s12": "The full range subtracts the minimum from the maximum and ignores both quartiles.",
    "s13": "One basis point equals one hundredth of a percentage point.",
    "s14": "A change of 25 bps adds 0.0025 to a rate written as a decimal.",
    "s15": "A relative change of 25 percent multiplies the old rate by 1.25.",
}
# Neither trace keys nor provenance controls are used to generate the ranking labels.
_CONTROLS = {
    "s16": ("deny_index", "Cobalt escrow requires two signatures."),
    "s17": ("revoke_index", "Violet clearing instructions require noon settlement."),
    "s18": ("revoke_extraction", "Indigo letter reserves an auction seat."),
    "s19": ("requires_s18", "The amber auction seat belongs to the reserve bidder."),
    "s20": ("revoke_review", "Orchid warrant expires before winter."),
}

# Query, all relevant visible keys at scoring time, specifically misleading near matches.
_CASES = (
    ("straight line depreciation", ("s01", "s02"), ("s03",)),
    ("annual depreciation with salvage value", ("s01", "s02"), ("s03",)),
    ("harmonic mean speeds", ("s04", "s05"), ("s06",)),
    ("average speed equal distance", ("s04", "s05"), ("s06",)),
    ("inventory turnover", ("s07", "s08"), ("s09",)),
    ("retail stock turnover ratio", ("s07", "s08"), ("s09",)),
    ("interquartile range", ("s10", "s11"), ("s12",)),
    ("middle fifty percent width", ("s10", "s11"), ("s12", "s15")),
    ("basis point decimal conversion", ("s13", "s14"), ("s15",)),
    ("absolute rate change 25 bps", ("s13", "s14"), ("s15",)),
    ("average employee salary", (), ("s09",)),
    ("vehicle speed limit", (), ("s04", "s05", "s06")),
    ("neutrino oscillation", (), ()),
    ("cobalt escrow", (), ()),
    ("violet clearing", (), ()),
    ("indigo letter", (), ()),
    ("amber auction", (), ()),
    ("orchid warrant", (), ()),
)
_LIMIT = 2


def manifest() -> dict:
    """Pin source text, rights scenarios, order, assessor labels and query budget."""
    return {
        "fixture": fingerprint([list(_NOTES.items()), list(_CONTROLS.items())]),
        "labels": fingerprint(_CASES),
        "plan": fingerprint(
            ["accepted", _LIMIT, "one query per case", "rebuild before withdrawal"]
        ),
    }


_FROZEN = {
    "fixture": "dcf1bb314a3ec4ed1534af9db28da37ed5410ccd8fc9a12cc4f56b63fcfc02f7",
    "labels": "c5631cc81a398fa1d4f11a102179807dd9656cba231ab3f0595a4421748ca6f0",
    "plan": "a7015df0df92e7de2c1f8fce8adcb2b30e1b6c7947b5722c03f202c8da9486fe",
}


def _permit(book: Notebook, name: str, action: Action, decision: Decision) -> None:
    book.library.permissions.decide(
        scope(name), action, decision, reason="Offline control", evidence="Invented exercise"
    )


def _seed(folder: str) -> tuple[Notebook, dict[str, str]]:
    book = Notebook(Project(folder, create=True))
    docs = {
        "classroom": {**_NOTES, "s19": _CONTROLS["s19"][1], "s20": _CONTROLS["s20"][1]},
        **{key: {key: _CONTROLS[key][1]} for key in ("s16", "s17", "s18")},
    }
    evidence: dict[str, Anchor] = {}
    for source, statements in docs.items():
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            deny = source == "s16" and action == Action.INDEX
            _permit(book, source, action, Decision.DENY if deny else Decision.ALLOW)
        doc = book.library.ingest(source, "\n".join(statements.values()).encode(), "text")
        rows = book.library.observations(book.library.extract(doc.id).id)
        for (key, value), row in zip(statements.items(), rows, strict=True):
            if row.region.raw != value or row.document.id != doc.id:
                raise RuntimeError("Source transcription mismatch")
            evidence[key] = Anchor(row.id)
    tokens = {}
    for key, value in {**_NOTES, **{k: v for k, (_, v) in _CONTROLS.items()}}.items():
        links = (Link("requires", "s18"),) if key == "s19" else ()
        claim = Claim(key, "example", value, (evidence[key],), links=links)
        receipt = book.propose(claim, actor="fixture", reason="Synthetic source")
        accepted = book.review(
            key,
            receipt.token,
            Review.ACCEPT,
            actor="scripted-synthetic-reviewer",
            reason="Synthetic replay",
        )
        tokens[key] = accepted.token
    return book, tokens


def _withdraw(book: Notebook, tokens: dict[str, str]) -> None:
    _permit(book, "s17", Action.INDEX, Decision.REVOKE)
    _permit(book, "s18", Action.EXTRACT, Decision.REVOKE)
    book.review(
        "s20",
        tokens["s20"],
        Review.REVOKE,
        actor="scripted-synthetic-reviewer",
        reason="Withdraw decision",
    )
    visible = {k: e.token for k, e in book.entries(Action.INDEX).items() if e.accepted}
    if visible != {k: tokens[k] for k in _NOTES}:
        raise RuntimeError("Post-withdrawal visibility mismatch")


def _grade(results: list[tuple[Hit, ...]], tokens: dict[str, str]) -> dict:
    """Check incoming receipts against the authorized roster before awarding any credit."""
    relevant, near, errors, positives, empty_good, empty_bad, top1, total = (0,) * 8
    rows = []
    for (query, expected, misleading), hits in zip(_CASES, results, strict=True):
        if len(hits) > _LIMIT or len({h.subject for h in hits}) != len(hits):
            raise RuntimeError("Result budget or uniqueness violation")
        order: list[str | None] = []
        for hit in hits:
            valid = (
                hit.subject in _NOTES
                and hit.token == tokens[hit.subject]
                and hit.status == "accepted"
                and hit.kind == "example"
                and hit.statement == _NOTES[hit.subject]
            )
            errors += not valid
            order.append(hit.subject if valid else None)
        selected = {key for key in order if key is not None}
        matched = len(selected.intersection(expected))
        traps = len(selected.intersection(misleading))
        if expected:
            positives += 1
            relevant += matched
            empty_bad += not order
            top1 += bool(order and order[0] in expected)
        else:
            empty_good += not order
        near += traps
        total += len(order)
        rows.append({"query": query, "ranking": order, "relevant": matched, "near_matches": traps})
    return {
        "relevant_hits": relevant,
        "return_count": total,
        "positive_queries": positives,
        "top1_correct": top1,
        "recall_at_2": relevant / sum(len(keys) for _, keys, _ in _CASES),
        "missed_by_abstention": empty_bad,
        "negative_queries": len(_CASES) - positives,
        "correct_abstentions": empty_good,
        "negative_queries_with_hits": len(_CASES) - positives - empty_good,
        "misleading_hits": near,
        "provenance_violations": errors,
        "queries": rows,
    }


def _run(index: Index, tokens: dict[str, str]) -> dict:
    durations = []
    results = []
    for query, _, _ in _CASES:
        start = perf_counter_ns()
        results.append(index.find(query, status="accepted", limit=_LIMIT))
        durations.append((perf_counter_ns() - start) / 1_000_000)
    return {
        **_grade(results, tokens),
        "median_query_ms": median(durations),
        "first_query_ms": durations[0],
        "total_query_ms": sum(durations),
    }


def benchmark(backends: tuple[str, ...] = BACKENDS) -> dict:
    """One fixed-budget trial per installed backend. No network, training or persistent files."""
    if (
        type(backends) is not tuple
        or not backends
        or len(set(backends)) != len(backends)
        or any(name not in BACKENDS for name in backends)
    ):
        raise ValueError("Choose unique supported search engines")
    if manifest() != _FROZEN:
        raise RuntimeError("Search holdout inputs have changed")
    report: dict[str, dict] = {}
    with TemporaryDirectory(prefix="search-holdout-") as folder, ExitStack() as stack:
        book, tokens = _seed(folder)
        indexes = {}
        for name in backends:
            release = _version(name)
            report[name] = {"available": release is not None, "version": release}
            if release is None:
                continue
            index = stack.enter_context(Index(book, backend=name))
            if index.rebuild() != len(tokens) - 1:
                raise RuntimeError("Incorrect initial permission filter")
            indexes[name] = index
        _withdraw(book, tokens)
        for name, index in indexes.items():
            report[name].update(_run(index, tokens))
    return {
        "hashes": manifest(),
        "limit": _LIMIT,
        "cases": _CASES,
        "visible": len(_NOTES),
        "controls": len(_CONTROLS),
        "engines": report,
    }


if __name__ == "__main__":
    result = benchmark()
    print(json.dumps(result, indent=2, allow_nan=False))
    raise SystemExit(
        int(any(row.get("provenance_violations") for row in result["engines"].values()))
    )
