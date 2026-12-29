"""Offline, optional screening and CoLRev interchange trials on bounded metadata."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from math import sqrt

from ..acquisition.adapters.metadata import normalize, text
from ..acquisition.contracts import Key, Record
from ..acquisition.identity import publication_kind
from ..acquisition.pipeline import Catalogue
from ..project import fingerprint

MAX_RECORDS = 200
ASREVIEW = {"asreview": "3.3", "scikit-learn": "1.10.0", "rispy": "0.9.0"}
COLREV = {"colrev": "0.17.0", "bibliography-io": "0.4.0"}


def _require(packages: dict[str, str]) -> None:
    for name, required in packages.items():
        try:
            current = version(name)
        except PackageNotFoundError:
            current = None
        if current != required:
            raise ImportError(f"Use {name}=={required} in a separate screening environment")


def _records(records: Sequence[Record]) -> tuple[Record, ...]:
    if not isinstance(records, (list, tuple)) or not 1 <= len(records) <= MAX_RECORDS:
        raise ValueError("Expected 1 to 200 materialized article records")
    batch = tuple(normalize(record) for record in records)
    for record in batch:
        if record.retracted or publication_kind(record) != "journal-article":
            raise ValueError("Review notices, retractions and other editions separately")
        if not record.title.strip() or len(record.title) > 1024:
            raise ValueError("Expected a title up to 1,024 characters")
    keys = {
        (r.provider, r.identifier.rsplit("/", 1)[-1].upper()) if r.provider == "openalex" else r.key
        for r in batch
    }
    known = [r.doi for r in batch if r.doi]
    if len(keys) != len(batch) or len(set(known)) != len(known):
        raise ValueError("Resolve repeated provider keys or DOIs before screening")
    return batch


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"\w{2,}", value.casefold()))


def _feedback(documents: list[set[str]], labels: dict[int, bool], pool: list[int]) -> list[int]:
    """Rank by a signed centroid of binary term vectors, normalized by document length."""
    positive: Counter[str] = Counter()
    negative: Counter[str] = Counter()
    for i, included in labels.items():
        (positive if included else negative).update(documents[i])
    n_pos = sum(labels.values())
    n_neg = len(labels) - n_pos

    def similarity(i: int) -> float:
        terms = documents[i]
        dot = sum(positive[t] * n_neg - negative[t] * n_pos for t in terms)
        return dot / sqrt(max(1, len(terms)))

    return sorted(pool, key=similarity, reverse=True)


def _asreview(texts: list[tuple[str, str]], labels: dict[int, bool], pool: list[int]) -> list[int]:
    _require(ASREVIEW)
    from unittest.mock import patch

    import numpy as np
    import pandas as pd
    import requests_cache

    # The optional dataset loader installs a process-wide HTTP cache on import.
    # This single-purpose ranking process never needs to load a remote dataset.
    with patch.object(requests_cache, "install_cache", new=lambda *args, **kwargs: None):
        from asreview import ActiveLearningCycle
        from asreview.models.classifiers import NaiveBayes
        from asreview.models.feature_extractors import Tfidf
        from asreview.models.queriers import Max
    from threadpoolctl import threadpool_limits

    with threadpool_limits(limits=1):
        cycle = ActiveLearningCycle(
            querier=Max(), classifier=NaiveBayes(), feature_extractor=Tfidf()
        )
        matrix = cycle.transform(pd.DataFrame(texts, columns=["title", "abstract"]))
        cycle.fit(matrix[list(labels)], np.array(list(labels.values()), dtype=int))
        order = cycle.rank(matrix[pool]).tolist()
    if (
        not isinstance(order, list)
        or any(type(i) is not int for i in order)
        or sorted(order) != list(range(len(pool)))
    ):
        raise RuntimeError("Invalid ASReview ranking")
    return [pool[i] for i in order]


def prioritize(
    records: Sequence[Record],
    decisions: Mapping[Key, bool],
    *,
    abstracts: Mapping[Key, str] | None = None,
    method: str = "asreview",
    query: str = "",
) -> tuple[Key, ...]:
    """Rank remaining keys only. Call from a dedicated process for optional ASReview."""
    if method not in ("received", "overlap", "feedback", "asreview"):
        raise ValueError("Unknown screening method")
    batch = _records(records)
    available = {r.key for r in batch}
    if abstracts is None:
        abstracts = {}
    if not isinstance(decisions, Mapping) or not isinstance(abstracts, Mapping):
        raise TypeError("Expected decisions and abstracts keyed by record key")
    if not set(decisions).issubset(available) or not set(abstracts).issubset(available):
        raise ValueError("Unknown record key")
    if any(type(value) is not bool for value in decisions.values()):
        raise ValueError("Use explicit Boolean review decisions")
    if any(len(text(value)) > 4096 for value in abstracts.values()):
        raise ValueError("Abstract exceeds 4,096 characters")
    pool = [i for i, r in enumerate(batch) if r.key not in decisions]
    if not pool:
        return ()
    labels = {i: decisions[r.key] for i, r in enumerate(batch) if r.key in decisions}
    if method in ("feedback", "asreview") and set(labels.values()) != {False, True}:
        raise ValueError("Review at least one positive and one negative seed")
    texts = [(r.title, abstracts.get(r.key, "")) for r in batch]
    if method == "asreview":
        pool = _asreview(texts, labels, pool)
    elif method in ("feedback", "overlap"):
        documents = [_tokens(title + " " + abstract) for title, abstract in texts]
        if method == "feedback":
            pool = _feedback(documents, labels, pool)
        else:
            terms = _tokens(text(query, required=True))
            if not terms:
                raise ValueError("Provide a query with at least one two-character word")
            pool.sort(key=lambda i: len(terms & documents[i]), reverse=True)
    return tuple(batch[i].key for i in pool)


@dataclass(frozen=True)
class Bibliography:
    bibtex: str = field(repr=False)
    key_map: tuple[tuple[str, Key], ...] = field(repr=False)


def colrev_bib(records: Sequence[Record]) -> Bibliography:
    """Round-trip an intentionally narrow, generated BibTeX projection in memory."""
    batch = _records(records)
    rows = []
    keys = []
    for record in batch:
        identifier = "qs" + fingerprint(record.key)
        fields = {
            "title": record.title,
            "year": record.year,
            "doi": record.doi,
            "journal": record.journal,
        }
        if any(
            len(v) > 1024 or v != v.strip() or not v.isprintable() or re.search(r"[{}\\%#$^~]", v)
            for v in fields.values()
        ):
            raise ValueError("Use bounded plain fields without TeX syntax")
        rows.append(
            {
                "ID": identifier,
                "ENTRYTYPE": "article",
                "colrev_origin": "screening/" + identifier,
                "colrev_status": "md_retrieved",
                **{k: v for k, v in fields.items() if v},
            }
        )
        keys.append((identifier, record.key))

    _require(COLREV)
    from bibliography_io import loads, write_string
    from colrev.constants import RecordState
    from colrev.record.bibliography import adapt_bibliography_records
    from colrev.record.record_utils import index_records_by_id

    # The upstream adapter mutates its input. Compare against our original fields.
    indexed = index_records_by_id([row.copy() for row in rows])
    rendered = write_string(list(indexed.values()), format="bibtex")
    loaded = loads(rendered, format="bibtex")
    adapted = adapt_bibliography_records(index_records_by_id(list(loaded.values())))
    expected = {
        item["ID"]: {
            **item,
            "colrev_origin": [item["colrev_origin"]],
            "colrev_status": RecordState.md_retrieved,
        }
        for item in rows
    }
    if adapted != expected:
        raise ValueError("CoLRev round-trip changed the supplied projection")
    return Bibliography(rendered, tuple(keys))


@dataclass(frozen=True)
class _Trial:
    topic: str
    query: str
    texts: tuple[tuple[str, str], ...]
    included: frozenset[int]


# Inclusion rules and labels are authored separately from feature generation.
# Row zero is the positive seed. Row one is the negative seed.
_TRIALS = (
    _Trial(
        "corporate_downgrades",
        "corporate bond rating downgrade prediction",
        (
            (
                "Warnings before a credit downgrade",
                "Predict issuer rating cuts for company bonds from leverage.",
            ),
            ("Sovereign credit events", "Predict government bond rating cuts with tax receipts."),
            (
                "Corporate bond rating downgrade announcements",
                "Estimate equity returns after the public disclosure.",
            ),
            (
                "Leverage and the credit cycle",
                "Forecast rating cuts for corporate debt over the coming year.",
            ),
            (
                "Forecasting corporate bond spreads",
                "Predict the yield gap without modeling changes to grades.",
            ),
            (
                "Rating cuts and reserve policy",
                "Forecast sovereign distress using fiscal accounts.",
            ),
            (
                "A one-year migration model",
                "Predict lower grades for company notes using operating margins.",
            ),
            (
                "Issuer risk before default",
                "Predict company failures without forecasting rating movements.",
            ),
            ("Company bond downgrades", "Forecast credit rating declines for industrial issuers."),
            (
                "Corporate bond rating methodology",
                "Describe how analysts disagree on current credit scores.",
            ),
            (
                "Predicting weaker credit grades",
                "Forecast the next cut for private issuers of listed debt.",
            ),
            ("Household arrears", "Predict missed payments on retail mortgages."),
            (
                "Issuer liquidity warnings",
                "A prospective score anticipates rating cuts on company bonds.",
            ),
            ("Bond downgrade prediction", "Estimate a model only for national treasury notes."),
            ("Debt ratings in historical perspective", "Audit the language of credit reports."),
            ("Forecasting company ratings", "Predict upgrades exclusively for industrial debt."),
            (
                "Cash balances as early signals",
                "Estimate future downward migrations among corporate borrowers.",
            ),
            ("An issuer panel", "Explain leverage after a rating change without forecasting."),
        ),
        frozenset({0, 3, 6, 8, 10, 12, 16}),
    ),
    _Trial(
        "hedge_cost",
        "option hedging transaction cost comparison",
        (
            (
                "Option hedging after trading fees",
                "Compare two delta hedge rules net of transaction costs.",
            ),
            ("Replicating options", "Compare hedge rules under frictionless trading."),
            (
                "A no-trade band for calls",
                "Compare portfolio replication error with fees versus daily rebalancing.",
            ),
            (
                "Option hedging transaction cost comparison",
                "Review earlier studies without testing a strategy.",
            ),
            (
                "Stable portfolio weights",
                "Test two equity allocation rules with commissions, excluding options.",
            ),
            (
                "Hedge policies for currency puts",
                "Benchmark weekly and threshold trades including execution costs.",
            ),
            (
                "Trading costs for option portfolios",
                "Estimate average quoted spreads without comparing any hedge.",
            ),
            (
                "Comparing replication schedules",
                "Ignore bid ask spreads and commissions in this option experiment.",
            ),
            (
                "Discrete option replication",
                "Compare trading rules with proportional transaction fees.",
            ),
            ("An intraday option experiment", "Test two hedges after applying bid ask spreads."),
            ("A low fee hedge fund", "Compare investment fund expenses across three regions."),
            (
                "Rebalancing a short call",
                "Measure one fixed schedule after commissions. No alternative policy.",
            ),
            (
                "Dynamic hedging and turnover",
                "Compare two futures strategies net of costs without options.",
            ),
            (
                "Alternatives for put writers",
                "Evaluate delta versus gamma policies after charging brokerage fees.",
            ),
            ("Option hedging costs", "Derive a frictionless continuous hedge for a call."),
            (
                "Execution frictions in a call book",
                "Contrast two rebalancing intervals with commissions.",
            ),
            ("Option market liquidity", "Forecast transaction volume for exchange operators."),
            ("A new fee regime", "Describe the regulation of derivatives trading."),
        ),
        frozenset({0, 2, 5, 8, 9, 13, 15}),
    ),
)
_BUDGETS = (3, 6, 9)
_ORDERS = ("input", "reverse", "digest")


def _fixture(trial: _Trial) -> tuple[tuple[Record, ...], dict[Key, str], set[Key]]:
    catalogue = Catalogue()
    base = 1000 if trial is _TRIALS[0] else 2000
    rows = [
        {
            "id": f"W{base + i}",
            "title": title,
            "doi": f"10.99999/trial-{base + i}",
            "type": "article",
            "publication_year": 2038,
            "primary_location": {"source": {"display_name": "Imaginary Markets"}},
        }
        for i, (title, _) in enumerate(trial.texts)
    ]
    catalogue.ingest("openalex", trial.query, {"results": rows})
    records = tuple(catalogue.records.values())
    abstracts = {record.key: trial.texts[i][1] for i, record in enumerate(records)}
    relevant = {records[i].key for i in trial.included}
    return records, abstracts, relevant


def _order(records: tuple[Record, ...], variant: str) -> tuple[Record, ...]:
    if variant == "input":
        return records
    tail = records[2:]
    if variant == "reverse":
        return records[:2] + tail[::-1]
    return records[:2] + tuple(sorted(tail, key=lambda r: fingerprint(r.title)))


def _simulate(trial: _Trial, variant: str, method: str, titles_only: bool) -> dict:
    records, abstracts, relevant = _fixture(trial)
    records = _order(records, variant)
    decided = {records[0].key: True, records[1].key: False}
    held_out = len(relevant.difference(decided))
    selected = []
    hits = 0
    checkpoints = {}
    for count in range(1, max(_BUDGETS) + 1):
        ranking = prioritize(
            records,
            decided,
            abstracts={} if titles_only else abstracts,
            method=method,
            query=trial.query,
        )
        chosen = ranking[0]
        selected.append(chosen[1])
        # Reveal only this decision, after ranking. Neither seed contributes to recall.
        decided[chosen] = chosen in relevant
        hits += int(decided[chosen])
        if count in _BUDGETS:
            checkpoints[str(count)] = {
                "hits": hits,
                "precision": hits / count,
                "recall": hits / held_out,
            }
    return {"order": variant, "selected": selected, "budgets": checkpoints}


def benchmark(*, asreview: bool = False, colrev: bool = False) -> dict:
    """Fixed-budget synthetic comparisons. No external dataset, project or network."""
    methods = {
        "received": ("received", False),
        "query": ("overlap", False),
        "feedback": ("feedback", False),
    }
    if asreview:
        methods["asreview_title"] = ("asreview", True)
        methods["asreview_both"] = ("asreview", False)
    report: dict = {
        "version": 1,
        "seeds": 2,
        "pool_size": 16,
        "remaining_relevant": 6,
        "topics": {},
        "versions": {},
    }
    for trial in _TRIALS:
        records, _, _ = _fixture(trial)
        trial_id = fingerprint([trial.topic, trial.query, trial.texts, sorted(trial.included)])
        results = {
            name: [_simulate(trial, variant, method, titles_only) for variant in _ORDERS]
            for name, (method, titles_only) in methods.items()
        }
        outcome = {"fixture_sha256": trial_id, "runs": results}
        if colrev:
            exported = colrev_bib(records)
            outcome["colrev"] = {
                "verified": len(exported.key_map),
                "bytes": len(exported.bibtex.encode()),
            }
        report["topics"][trial.topic] = outcome
    report["hits_by_budget"] = {
        method: {
            str(k): sum(
                run["budgets"][str(k)]["hits"]
                for item in report["topics"].values()
                for run in item["runs"][method]
            )
            for k in _BUDGETS
        }
        for method in methods
    }
    if asreview:
        report["versions"].update(ASREVIEW)
        report["versions"].update(
            {name: version(name) for name in ("numpy", "scipy", "pandas", "threadpoolctl")}
        )
    if colrev:
        report["versions"].update(COLREV)
    return report


def _main() -> None:
    import argparse
    import json
    import os
    import sys

    from ..infrastructure._worker import _offline

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asreview", action="store_true")
    parser.add_argument("--colrev", action="store_true")
    args = parser.parse_args()
    for name in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        os.environ[name] = "1"
    sys.addaudithook(_offline)
    print(json.dumps(benchmark(asreview=args.asreview, colrev=args.colrev), sort_keys=True))


if __name__ == "__main__":
    _main()
