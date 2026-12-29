"""Pair-level duplicate suggestion controls with predeclared version labels."""

from __future__ import annotations

import json
from itertools import combinations
from time import perf_counter

from ..acquisition.adapters.matching import title_disagreement
from ..acquisition.pipeline import Catalogue
from ..project import fingerprint

# A positive means the same edition, never just the same intellectual work.
_SHELF = (
    ("Timing payments in a lantern market", "Aster Blue", 2025, "article"),
    ("Timing payments in a lantern market", "Aster Blue", 2025, "article"),
    ("Timing payments in a lantern market", "Aster Blue", 2025, "preprint"),
    ("Correction: Timing payments in a lantern market", "Aster Blue", 2025, "article"),
    ("Estimating tax noise in a two city economy", "Willow Grey", 2022, "article"),
    ("Estimating tax noise in a two-city economy", "Willow Grey", 2022, "article"),
    ("A practical approach to comparing basket variance", "Jules Snow", 2023, "article"),
    ("A Practical Approach to Comparing Basket Variance", "Jules Snow", 2023, "article"),
    ("A practical approach to comparing basket covariance", "Jules Snow", 2023, "article"),
    ("Unequal interest periods on local routes", "Robin Brick", 2020, "article"),
    ("Unequal interest periods on local routes", "Robin Brick", 2021, "article"),
    ("Unequal interest periods on local routes", "Aster Blue", 2017, "article"),
)
_EXPECTED = {(0, 1), (4, 5), (6, 7), (9, 10)}


def _measure(pairs: set[tuple[int, int]]) -> dict:
    tp = len(pairs & _EXPECTED)
    total = len(_SHELF) * (len(_SHELF) - 1) // 2
    return {
        "suggested": len(pairs),
        "correct": tp,
        "extra": sorted(pairs - _EXPECTED),
        "missed": sorted(_EXPECTED - pairs),
        "precision": tp / len(pairs) if pairs else None,
        "recall": tp / len(_EXPECTED),
        "false_positive_rate": len(pairs - _EXPECTED) / (total - len(_EXPECTED)),
    }


def benchmark(*, matching: bool = False) -> dict:
    catalogue = Catalogue()
    for i, (title, author, year, kind) in enumerate(_SHELF):
        catalogue.ingest(
            "openalex",
            "synthetic",
            {
                "results": [
                    {
                        "id": f"W{100 + i}",
                        "title": title,
                        "publication_year": year,
                        "authorships": [{"author": {"display_name": author}}],
                        "type": kind,
                        "primary_location": {"source": {"display_name": "Paper Garden"}},
                    }
                ]
            },
        )
    literal = {
        (a, b)
        for a, b in combinations(range(len(_SHELF)), 2)
        if _SHELF[a][0].casefold() == _SHELF[b][0].casefold() and _SHELF[a][1:] == _SHELF[b][1:]
    }
    result: dict = {
        "fixture": fingerprint(_SHELF),
        "labels": fingerprint(sorted(_EXPECTED)),
        "literal": _measure(literal),
        "bib_dedupe": None,
    }
    if matching:
        start = perf_counter()
        pairs = set()
        for left, right in catalogue.suggestions():
            a, b = sorted((int(left[1][1:]) - 100, int(right[1][1:]) - 100))
            pairs.add((a, b))
        result["bib_dedupe"] = _measure(pairs)
        result["unchanged_title_tokens"] = _measure(
            {(i, j) for i, j in pairs if not title_disagreement(_SHELF[i][0], _SHELF[j][0])}
        )
        result["seconds"] = perf_counter() - start
    result["versions"] = len(catalogue.versions())
    result["decisions"] = len(catalogue.decisions)
    return result


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--matching", action="store_true")
    print(json.dumps(benchmark(matching=cli.parse_args().matching), indent=2))
