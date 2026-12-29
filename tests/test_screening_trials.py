"""Synthetic review budgets, interchange checks and failure boundaries."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from importlib.util import find_spec
from unittest.mock import patch

from quant_solution.acquisition.contracts import Location, Record
from quant_solution.research import screening_trials as lab


def _ready(packages: dict[str, str]) -> bool:
    try:
        lab._require(packages)
    except ImportError:
        return False
    return True


class ScreeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.records, self.abstracts, self.relevant = lab._fixture(lab._TRIALS[0])
        self.decisions = {self.records[0].key: True, self.records[1].key: False}
        for target in ("socket.socket.connect", "socket.getaddrinfo", "socket.socket.sendto"):
            mock = self.enterContext(
                patch(target, side_effect=AssertionError("Unexpected network"))
            )
            self.addCleanup(mock.assert_not_called)
        # urllib3 probes IPv6 loopback availability on import.
        self.enterContext(patch("socket.socket.bind", side_effect=PermissionError("Offline")))

    def test_frozen_cases_and_permutation_checks(self) -> None:
        result = lab.benchmark()
        self.assertEqual(result["versions"], {})
        self.assertEqual(
            [item["fixture_sha256"] for item in result["topics"].values()],
            [
                "58810646e588dc603633d27b79bc337d88ac9dbf12d74522e9a0176ca508ddba",
                "90d23f684e0b81d18ff6a3fa3b2a8a4dfd18f230d00539d505cca5c78089e678",
            ],
        )
        for trial in lab._TRIALS:
            records, abstracts, positives = lab._fixture(trial)
            self.assertEqual(len(records), 18)
            self.assertEqual(len(abstracts), 18)
            self.assertIn(records[0].key, positives)
            self.assertNotIn(records[1].key, positives)
            self.assertEqual(len(positives), 7)
            for variant in lab._ORDERS:
                reordered = lab._order(records, variant)
                self.assertEqual(records[:2], reordered[:2])
                self.assertEqual(set(records), set(reordered))
        self.assertEqual(
            result["hits_by_budget"],
            {
                "received": {"3": 5, "6": 11, "9": 18},
                "query": {"3": 1, "6": 11, "9": 16},
                "feedback": {"3": 9, "6": 21, "9": 27},
            },
        )
        self.assertEqual(result, lab.benchmark())
        json.dumps(result, allow_nan=False)

    def test_method_outputs_and_stable_ties(self) -> None:
        expected = tuple(record.key for record in self.records[2:])
        for method in ("received", "overlap", "feedback"):
            ranking = lab.prioritize(
                self.records, self.decisions, method=method, query="absent_word"
            )
            self.assertCountEqual(ranking, expected)
            if method != "feedback":
                self.assertEqual(ranking, expected)
        decisions = {record.key: record.key in self.relevant for record in self.records}
        self.assertEqual(lab.prioritize(self.records, decisions), ())

    def test_seeds_and_feedback_affect_future_priority_only(self) -> None:
        papers = tuple(
            Record("trial", str(i), title, kind="article")
            for i, title in enumerate(("apples", "pears", "pears and plums", "apples and berries"))
        )
        labels = {papers[0].key: True, papers[1].key: False}
        other = {key: not value for key, value in labels.items()}
        self.assertEqual(lab.prioritize(papers, labels, method="feedback")[0], papers[3].key)
        self.assertEqual(lab.prioritize(papers, other, method="feedback")[0], papers[2].key)
        for decisions in ({}, {papers[0].key: True}, {papers[1].key: False}):
            for method in ("asreview", "feedback"):
                with self.assertRaisesRegex(ValueError, "seed"):
                    lab.prioritize(papers, decisions, method=method)

    def test_ranker_only_receives_text_and_revealed_labels(self) -> None:
        seen: list[dict] = []

        def fake(texts: list, labels: dict, pool: list) -> list:
            self.assertTrue(all(len(item) == 2 for item in texts))
            self.assertEqual(set(labels).intersection(pool), set())
            self.assertEqual(len(labels) + len(pool), len(self.records))
            self.assertEqual(set(labels), set(range(2 + len(seen))))
            self.assertEqual([x[0] for x in texts], [r.title for r in self.records])
            self.assertEqual([x[1] for x in texts], list(self.abstracts.values()))
            self.assertTrue(all(isinstance(v, bool) for v in labels.values()))
            seen.append(labels.copy())
            return pool

        with patch.object(lab, "_asreview", side_effect=fake):
            run = lab._simulate(lab._TRIALS[0], "input", "asreview", False)
        self.assertEqual(len(seen), 9)
        self.assertEqual(len(run["selected"]), 9)
        self.assertEqual(run["budgets"]["6"]["hits"], 2)

    def test_non_article_and_ambiguous_identity_fail_before_import(self) -> None:
        first, second = self.records[:2]
        cases = [
            (),
            (first,) * 201,
            (first, first),
            (first, replace(second, doi=first.doi.upper())),
            (
                replace(first, doi=""),
                replace(first, doi="", identifier="https://openalex.org/W1000"),
            ),
            (replace(first, title=""),),
            (replace(first, title="z" * 1025),),
            (replace(first, kind="preprint"),),
            (replace(first, retracted=True),),
            (replace(first, title="Correction: A second estimate"),),
        ]
        for records in cases:
            with self.assertRaises(ValueError):
                lab.prioritize(records, {}, method="received")
            with self.assertRaises(ValueError):
                lab.colrev_bib(records)

    def test_unknown_keys_bad_labels_and_oversize_values(self) -> None:
        unknown = ("other", "bad")
        with self.assertRaises(ValueError):
            lab.prioritize(self.records, {unknown: True}, method="received")
        with self.assertRaises(ValueError):
            lab.prioritize(self.records, self.decisions, abstracts={unknown: "test"})
        with self.assertRaises(ValueError):
            lab.prioritize(
                self.records, self.decisions, abstracts={self.records[0].key: "x" * 4097}
            )
        with self.assertRaises(ValueError):
            lab.prioritize(self.records, self.decisions, method="unsupported")
        with self.assertRaises(ValueError):
            lab.prioritize(self.records, self.decisions, method="overlap", query="!")
        with self.assertRaises(ValueError):
            lab.prioritize(self.records, {self.records[0].key: 1}, method="received")  # type: ignore[dict-item]

    def test_unsafe_or_ambiguous_tex_inputs(self) -> None:
        for title in ("field } @book{extra", r"\input{file}", "two\nlines", "100%", "trim "):
            with self.assertRaises(ValueError):
                lab.colrev_bib([replace(self.records[0], title=title)])

    def test_optional_import_failures_are_explicit(self) -> None:
        with patch.object(lab, "version", return_value="mismatch"):
            with self.assertRaises(ImportError):
                lab.prioritize(self.records, self.decisions)
            with self.assertRaises(ImportError):
                lab.colrev_bib(self.records)
            self.assertEqual(len(lab.prioritize(self.records, {}, method="received")), 18)

    @unittest.skipUnless(_ready(lab.ASREVIEW), "isolated ASReview dependencies")
    def test_asreview_complete_budget_replay(self) -> None:
        import requests
        import requests_cache

        session, installer = requests.Session, requests_cache.install_cache
        first = lab.benchmark(asreview=True)
        self.assertIs(requests.Session, session)
        self.assertIs(requests_cache.install_cache, installer)
        self.assertEqual(first["hits_by_budget"]["asreview_title"], {"3": 6, "6": 18, "9": 24})
        self.assertEqual(first["hits_by_budget"]["asreview_both"], {"3": 12, "6": 21, "9": 24})
        self.assertEqual(first, lab.benchmark(asreview=True))
        for trial in lab._TRIALS:
            original, _, relevant = lab._fixture(trial)
            possible = {r.key[1] for r in original[2:]}
            for runs in first["topics"][trial.topic]["runs"].values():
                for run in runs:
                    selected = run["selected"]
                    self.assertEqual(len(set(selected)), 9)
                    self.assertTrue(set(selected) <= possible)
                    for size, score in run["budgets"].items():
                        hits = sum(("openalex", item) in relevant for item in selected[: int(size)])
                        self.assertEqual(
                            score, {"hits": hits, "precision": hits / int(size), "recall": hits / 6}
                        )

    @unittest.skipUnless(_ready(lab.ASREVIEW), "isolated ASReview dependencies")
    def test_bad_upstream_order_rejected(self) -> None:
        import numpy as np

        lab.prioritize(self.records, self.decisions)
        with (
            patch("asreview.ActiveLearningCycle.rank", return_value=np.zeros(16, dtype=int)),
            self.assertRaisesRegex(RuntimeError, "ranking"),
        ):
            lab.prioritize(self.records, self.decisions)

    @unittest.skipUnless(_ready(lab.COLREV), "isolated CoLRev dependencies")
    def test_colrev_generated_projection_preserves_scope(self) -> None:
        records = [
            replace(
                self.records[0],
                title="Divergence in Δ earnings",
                locations=(Location("https://unused.invalid/item"),),
                author="Intentionally withheld",
                alternate_titles=("not included",),
            )
        ]
        before = records.copy()
        output = lab.colrev_bib(records)
        self.assertEqual(before, records)
        self.assertIn("Divergence in Δ earnings", output.bibtex)
        self.assertIn("md_retrieved", output.bibtex)
        self.assertIn("screening/", output.bibtex)
        self.assertNotIn("unused.invalid", output.bibtex)
        self.assertNotIn("Intentionally withheld", output.bibtex)
        self.assertNotIn("not included", output.bibtex)
        self.assertEqual(output.key_map[0][1], records[0].key)
        self.assertEqual(output, lab.colrev_bib(records))
        self.assertTrue(
            all(
                row["colrev"]["verified"] == 18
                for row in lab.benchmark(colrev=True)["topics"].values()
            )
        )
        with (
            patch("bibliography_io.loads", return_value={}),
            self.assertRaisesRegex(ValueError, "round-trip"),
        ):
            lab.colrev_bib(records)

    @unittest.skipUnless(_ready(lab.COLREV) and find_spec("bibtexparser"), "needs both parsers")
    def test_independent_bibtex_parse(self) -> None:
        import bibtexparser

        for trial in lab._TRIALS:
            records, _, _ = lab._fixture(trial)
            output = lab.colrev_bib(records)
            library = bibtexparser.parse_string(output.bibtex)
            self.assertFalse(library.failed_blocks)
            self.assertEqual(len(library.entries), len(records))
            keys = dict(output.key_map)
            indexed = {record.key: record for record in records}
            for entry in library.entries:
                source = indexed[keys[entry.key]]
                self.assertEqual(entry.entry_type, "article")
                for key in ("title", "doi", "year", "journal"):
                    self.assertEqual(entry.fields_dict[key].value, getattr(source, key))
                self.assertEqual(entry.fields_dict["colrev_origin"].value, "screening/" + entry.key)
                self.assertEqual(entry.fields_dict["colrev_status"].value, "md_retrieved")


if __name__ == "__main__":
    unittest.main()
