"""Frozen QuantBench extensions for offline identity, search and investigation trials."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from functools import partial

from ..project import fingerprint
from . import gap_trials, identity_trials, retrieval_trials
from .quantbench import Case, Trial, run, summary

# Pin inputs, labels, metric names, expected counts and package requirements together.
_FROZEN = "6ad1b34bcd2e9ba06f71fd3d4c1ea0658dbabf8f90554e119ab8788938bb9456"
_PACKAGES = {
    "core": (),
    "fts5": (),
    "bm25": ("rank-bm25", "numpy"),
    "tantivy": ("tantivy",),
    "latent": ("numpy",),
}
_GAP_FIELDS = (
    "supported",
    "false_support",
    "appropriate_abstentions",
    "missed_support",
    "relevant_document_hits",
    "distinct_families",
    "missing_assumptions_detected",
    "requests",
)


def _identity(trial: Trial, *, matching: bool) -> dict[str, int]:
    report = identity_trials.benchmark(matching=matching)
    out = {key: report[key] for key in ("versions", "decisions")}
    methods = ("literal", "bib_dedupe", "unchanged_title_tokens") if matching else ("literal",)
    for method in methods:
        row = report[method]
        out[method + "_correct"] = row["correct"]
        out[method + "_extra"] = len(row["extra"])
        out[method + "_missed"] = len(row["missed"])
    return out


def _investigation(trial: Trial) -> dict[str, int]:
    report = gap_trials.benchmark(gap_trials.DEFAULT_BUDGET)
    return {
        strategy + "_" + key: scores[key]
        for strategy, scores in report["strategies"].items()
        for key in _GAP_FIELDS
    }


def _retrieval(trial: Trial, *, backend: str) -> dict[str, int]:
    book = retrieval_trials._seed(str(trial.directory))
    report = retrieval_trials._search(book, backend, repeats=1)
    if not report["available"]:
        raise RuntimeError("Selected search engine unavailable")
    # All positive queries have two or three labels. Use sixths for lossless
    # integer totals of both reciprocal ranks and per-query recall at three.
    hits = reciprocal = recall = false_returns = 0
    ranking = report["top_3"]
    if ranking.keys() != retrieval_trials.LABELS.keys():
        raise ValueError("Incomplete set of queries")
    for query, relevant in retrieval_trials.LABELS.items():
        order = ranking[query]
        if (
            len(order) > 3
            or len(set(order)) != len(order)
            or set(order) - retrieval_trials.NOTES.keys()
        ):
            raise ValueError("Invalid top three")
        if not relevant:
            false_returns += bool(order)
            continue
        ranks = [i for i, key in enumerate(order, 1) if key in relevant]
        hits += len(ranks)
        reciprocal += 6 // ranks[0] if ranks else 0
        recall += len(ranks) * (6 // len(relevant))
    return {
        "relevant_hits": hits,
        "recall_sixths": recall,
        "reciprocal_rank_sixths": reciprocal,
        "negative_queries_with_hits": false_returns,
    }


def _catalogue() -> tuple[Case, ...]:
    identity = Case(
        "identity",
        "pair",
        66,
        identity_trials._SHELF,
        tuple(sorted(identity_trials._EXPECTED)),
        {
            "versions": 12,
            "decisions": 0,
            "literal_correct": 2,
            "literal_extra": 0,
            "literal_missed": 2,
        },
        partial(_identity, matching=False),
    )
    matching = replace(
        identity,
        name="identity_matching",
        measure=partial(_identity, matching=True),
        expected={
            **identity.expected,
            "bib_dedupe_correct": 4,
            "bib_dedupe_extra": 2,
            "bib_dedupe_missed": 0,
            "unchanged_title_tokens_correct": 4,
            "unchanged_title_tokens_extra": 0,
            "unchanged_title_tokens_missed": 0,
        },
        requires=("bib-dedupe", "pandas"),
    )
    questions = gap_trials._questions()
    investigation = Case(
        "investigation",
        "question",
        len(questions),
        {
            "notes": [row[:-1] for row in gap_trials._NOTES],
            "objectives": [asdict(q) for q, _, _ in questions],
            "limits": asdict(gap_trials.DEFAULT_BUDGET),
        },
        {
            "families": [(row[0], row[-1]) for row in gap_trials._NOTES],
            "answers": [(answer, relevant) for _, answer, relevant in questions],
        },
        {
            strategy + "_" + key: count
            for strategy, counts in (
                ("requirements", (4, 0, 4, 0, 16, 6, 1, 31)),
                ("relevance", (3, 0, 4, 1, 14, 6, 1, 31)),
            )
            for key, count in zip(_GAP_FIELDS, counts, strict=True)
        },
        _investigation,
    )
    searches = tuple(
        Case(
            "retrieval_" + engine,
            "query",
            len(retrieval_trials.LABELS),
            {
                "notes": tuple(retrieval_trials.NOTES.items()),
                "queries": tuple(retrieval_trials.LABELS),
                "limit": 3,
            },
            tuple(retrieval_trials.LABELS.values()),
            {
                "relevant_hits": 22 if engine == "latent" else 25,
                "recall_sixths": 54 if engine == "latent" else 60,
                "reciprocal_rank_sixths": 69 if engine == "latent" else 72,
                "negative_queries_with_hits": 1,
            },
            partial(_retrieval, backend=engine),
            requires=packages,
        )
        for engine, packages in _PACKAGES.items()
    )
    return (identity, matching, investigation, *searches)


def _verified() -> tuple[Case, ...]:
    suite = _catalogue()
    if fingerprint([c.entry() for c in suite]) != _FROZEN:
        raise RuntimeError("Evidence fixtures or references changed")
    return suite


def _guard(case: Case) -> Case:
    # Trial fixtures live in their original modules. Recheck those sources
    # and the selected snapshot even if someone edits them after planning.
    def measure(trial: Trial) -> dict[str, int]:
        current = next(c for c in _verified() if c.name == case.name)
        if current.entry() != case.entry():
            raise RuntimeError("Evidence snapshot changed")
        result = dict(case.measure(trial))
        _verified()
        return result

    return replace(case, measure=measure)


def cases(*, matching: bool = False, alternatives: tuple[str, ...] = ()) -> tuple[Case, ...]:
    """Include the core ranker and add explicit comparison engines in canonical order."""
    if (
        type(matching) is not bool
        or type(alternatives) is not tuple
        or any(type(k) is not str or k == "core" or k not in _PACKAGES for k in alternatives)
        or len(set(alternatives)) != len(alternatives)
    ):
        raise ValueError("Select distinct additional search engines")
    wanted = {"identity", "investigation", "retrieval_core"}
    if matching:
        wanted.add("identity_matching")
    wanted.update("retrieval_" + name for name in alternatives)
    return tuple(_guard(c) for c in _verified() if c.name in wanted)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--matching", action="store_true")
    parser.add_argument("--compare", action="append", choices=tuple(_PACKAGES)[1:], default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if len(set(args.compare)) != len(args.compare):
        parser.error("Choose each comparison engine once")
    selected = cases(matching=args.matching, alternatives=tuple(args.compare))
    report = run(repeats=args.repeats, extensions=selected)
    print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else summary(report))
    return {"passed": 0, "failed": 1, "partial": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
