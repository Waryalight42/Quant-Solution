"""Offline ranking and graph controls. Run with python -m quant_solution.research.retrieval_trials."""

from __future__ import annotations

import argparse
import json
import math
import platform
import sqlite3
import tracemalloc
from collections.abc import Callable
from contextlib import closing
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from statistics import mean, median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from ..acquisition.permissions import Action, Decision
from ..documents.library import scope
from ..knowledge.graph import cycle_groups
from ..knowledge.notebook import Notebook
from ..knowledge.records import Anchor, Claim, Review
from ..knowledge.search import BACKENDS, Index, tokenize
from ..project import Project, fingerprint

# Original descriptions of imaginary exercises. Last six are deliberate distractors.
NOTES = {
    "n01": "Discount a future payment in the present value exercise.",
    "n02": "Discount an annuity using each cash flow date.",
    "n03": "Today the present value worksheet discounts a later receipt.",
    "n04": "Estimate covariance between two portfolio returns.",
    "n05": "Use a covariance matrix to compare basket risk.",
    "n06": "Report portfolio variance from asset weights and co-movement.",
    "n07": "Infer implied volatility from a call option quote.",
    "n08": "Use a bracketed solver for implied volatility on a put.",
    "n09": "Compare the call premium against an option model.",
    "n10": "Estimate bond duration from a yield shift.",
    "n11": "Reprice a coupon bond after a rate bump.",
    "n12": "Compare modified duration with a yield sensitivity estimate.",
    "n13": "Save the seed before drawing Monte Carlo samples.",
    "n14": "Simulate random paths with a fixed seed.",
    "n15": "Compare two Monte Carlo runs with paired draws.",
    "n16": "Average the losses beyond a tail threshold.",
    "n17": "Estimate expected shortfall from ranked losses.",
    "n18": "Check the tail average against the shortfall report.",
    "n19": "Measure the duration of the model training session.",
    "n20": "Apply a discount coupon to the lunch receipt.",
    "n21": "Count random raffle draws for the seed exchange.",
    "n22": "Call the vendor for an updated equipment quote.",
    "n23": "Find a matrix inverse by row reduction.",
    "n24": "Plot the average payment processing time.",
}

# Fixed judgments by intent, independent of token overlap and rankings.
LABELS = {
    "present value": ("n01", "n02", "n03"),
    "discount future payment": ("n01", "n02", "n03"),
    "portfolio covariance": ("n04", "n05", "n06"),
    "basket risk matrix": ("n04", "n05", "n06"),
    "implied volatility": ("n07", "n08"),
    "call option quote": ("n07", "n09"),
    "bond duration": ("n10", "n12"),
    "yield shift sensitivity": ("n10", "n11", "n12"),
    "Monte Carlo draws": ("n13", "n15"),
    "random simulation seed": ("n13", "n14"),
    "tail losses": ("n16", "n17", "n18"),
    "expected shortfall": ("n16", "n17", "n18"),
    "orchard yield": (),
    "quasar telescope": (),
}

_PACKAGES = {"networkx": "networkx", "bm25": "rank-bm25", "tantivy": "tantivy", "latent": "numpy"}


def _version(backend: str) -> str | None:
    if backend == "core":
        return platform.python_version()
    if backend == "fts5":
        with closing(sqlite3.connect(":memory:")) as db:
            try:
                db.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
            except sqlite3.OperationalError as error:
                if "no such module" in str(error):
                    return None
                raise
        return sqlite3.sqlite_version
    try:
        return version(_PACKAGES[backend])
    except PackageNotFoundError:
        return None


def _seed(root: str) -> Notebook:
    book = Notebook(Project(root, create=True))
    library = book.library
    for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
        library.permissions.decide(
            scope("exercises"),
            action,
            Decision.ALLOW,
            reason="Original synthetic notes",
            evidence="Local control",
        )
    document = library.ingest("exercises", "\n".join(NOTES.values()).encode(), "text")
    rows = library.observations(library.extract(document.id).id)
    review = {"actor": "fixture", "reason": "Synthetic exercise label"}
    for (key, statement), row in zip(NOTES.items(), rows, strict=True):
        if row.region.raw != statement:
            raise ValueError("Unexpected text extraction")
        claim = Claim(key, "example", statement, (Anchor(row.id),))
        proposal = book.propose(claim, **review)
        book.review(
            key, proposal.token, Review.ACCEPT, actor=review["actor"], reason=review["reason"]
        )
    return book


def _peak(operation: Callable[[], object]) -> int | None:
    """Separate from wall timing. Native memory is outside this measurement."""
    if tracemalloc.is_tracing():
        return None
    tracemalloc.start()
    try:
        operation()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _time[T](operation: Callable[[], T]) -> tuple[T, float]:
    start = perf_counter_ns()
    result = operation()
    return result, (perf_counter_ns() - start) / 1_000_000


def _quality(ranking: dict[str, list[str]]) -> dict:
    precision, recall, reciprocal = [], [], []
    false_returns = 0
    for query, relevant in LABELS.items():
        order = ranking[query]
        if not relevant:
            false_returns += bool(order)
            continue
        ranks = [i for i, key in enumerate(order, 1) if key in relevant]
        precision.append(len(ranks) / 3)
        recall.append(len(ranks) / len(relevant))
        reciprocal.append(1 / ranks[0] if ranks else 0)
    return {
        "precision_at_3": mean(precision),
        "recall_at_3": mean(recall),
        "mrr_at_3": mean(reciprocal),
        "negatives_with_hits": false_returns,
    }


def _search(book: Notebook, backend: str, repeats: int) -> dict:
    release = _version(backend)
    if release is None:
        return {"available": False}
    with Index(book, backend=backend) as index:
        if index.rebuild() != len(NOTES):
            raise ValueError("Incomplete benchmark corpus")
        ranking: dict[str, list[str]] = {}
        builds, queries, scoring = [], [], []
        for _ in range(repeats):
            count, elapsed = _time(index.rebuild)
            if count != len(NOTES):
                raise ValueError("Benchmark selection changed")
            builds.append(elapsed)
            for query in LABELS:
                hits, elapsed = _time(partial(index.find, query, limit=3))
                queries.append(elapsed)
                order = [hit.subject for hit in hits]
                if ranking.setdefault(query, order) != order:
                    raise ValueError("Unstable order after rebuild")
            # Isolate the engine cost from notebook replay for this synthetic
            # collection only. The quality figures above use the full public path.
            with index._selection("", "accepted") as view:
                score = index._prepare(view)
                for query in LABELS:
                    words = tuple(dict.fromkeys(tokenize(query)))
                    _, elapsed = _time(partial(score, words))
                    scoring.append(elapsed)
        return {
            "available": True,
            "version": release,
            **_quality(ranking),
            "top_3": ranking,
            "rebuild_median_ms": median(builds),
            "query_median_ms": median(queries),
            "query_p95_ms": sorted(queries)[math.ceil(len(queries) * 0.95) - 1],
            "scoring_median_us": 1000 * median(scoring),
            "rebuild_peak_python_bytes": _peak(index.rebuild),
        }


def _graph(repeats: int) -> dict:
    # Two back-edges in a long chain, plus a disconnected pair and an isolate.
    edges: dict[str, tuple[str, ...]] = {f"v{i}": (f"v{i + 1}",) for i in range(1996)}
    edges.update({"v1996": (), "v1997": ("v1998",), "v1998": ("v1997",), "v1999": ()})
    edges["v12"] += ("v10",)
    edges["v1901"] += ("v1900",)
    expected = (("v10", "v11", "v12"), ("v1900", "v1901"), ("v1997", "v1998"))
    output: dict = {
        "vertices": len(edges),
        "edges": sum(map(len, edges.values())),
        "expected": expected,
    }
    for backend in ("core", "networkx"):
        release = _version(backend)
        if release is None:
            output[backend] = {"available": False}
            continue

        def run(engine=backend):
            result = cycle_groups(edges, engine)
            if result != expected:
                raise ValueError("Incorrect graph components")
            return result

        run()
        output[backend] = {
            "available": True,
            "version": release,
            "median_ms": median(_time(run)[1] for _ in range(repeats)),
            "peak_python_bytes": _peak(run),
            "correct": True,
        }
    return output


def benchmark(repeats: int = 5) -> dict:
    """Use a new temporary notebook and report per-backend results and missing extras."""
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("Choose between 1 and 20 repetitions")
    with TemporaryDirectory() as folder:
        book = _seed(folder)
        return {
            "repeats": repeats,
            "fixture": fingerprint([NOTES, LABELS]),
            "documents": len(NOTES),
            "labels": LABELS,
            "graph": _graph(repeats),
            "search": {backend: _search(book, backend, repeats) for backend in BACKENDS},
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    print(json.dumps(benchmark(parser.parse_args().repeats), indent=2, allow_nan=False))
