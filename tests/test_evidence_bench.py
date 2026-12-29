"""Offline checks for the paired evidence benchmark extensions."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.research import evidence_bench as evidence
from quant_solution.research import gap_trials, identity_trials, quantbench, retrieval_trials


class EvidenceBenchTests(unittest.TestCase):
    def test_freeze_inputs_and_labels_without_changing_core(self):
        basic = quantbench.manifest()
        defaults = quantbench.manifest(extensions=evidence.cases())
        all_cases = evidence.cases(
            matching=True, alternatives=("latent", "tantivy", "fts5", "bm25")
        )
        optional = quantbench.manifest(extensions=all_cases)
        self.assertEqual(basic["cases"], defaults["cases"][:5])
        self.assertEqual(
            defaults["sha256"], "15dc57dbc46786d60a54d7c86ed4cb272e14f8ce20f0293d5608493d50f218f9"
        )
        self.assertEqual(
            optional["sha256"], "df3cce65c515c59bc9921d8d53d5478df4f0e9bf46bb748d38c1502386e8e080"
        )
        entries = {entry["name"]: entry for entry in optional["cases"]}
        for backend in ("bm25", "fts5", "tantivy", "latent"):
            self.assertEqual(
                entries["retrieval_core"]["inputs_sha256"],
                entries["retrieval_" + backend]["inputs_sha256"],
            )
        self.assertEqual(
            entries["retrieval_core"]["labels_sha256"], entries["retrieval_fts5"]["labels_sha256"]
        )
        self.assertEqual(
            entries["identity"]["inputs_sha256"], entries["identity_matching"]["inputs_sha256"]
        )
        self.assertIn("bib-dedupe", entries["identity_matching"]["requires"])

    def test_reject_unregistered_or_duplicated_backends(self):
        for invalid in (("other",), ("core",), ("fts5", "fts5"), "latent", [1]):
            with self.subTest(selection=invalid), self.assertRaises(ValueError):
                evidence.cases(alternatives=invalid)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            evidence.cases(matching="false")  # type: ignore[arg-type]

    def test_refuse_changed_trial_data_at_planning(self):
        with patch.dict(retrieval_trials.NOTES, n01="Edited"), self.assertRaises(RuntimeError):
            evidence.cases()
        with (
            patch.dict(retrieval_trials.LABELS, {"orchard yield": ("n10",)}),
            self.assertRaises(RuntimeError),
        ):
            evidence.cases()
        limits = replace(gap_trials.DEFAULT_BUDGET, requests=6)
        with patch.object(gap_trials, "DEFAULT_BUDGET", limits), self.assertRaises(RuntimeError):
            evidence.cases()

    def test_refuse_changed_reference_after_planning(self):
        identity, investigation, _ = evidence.cases()
        with TemporaryDirectory() as directory:
            trial = quantbench.Trial(Path(directory), quantbench.SEED)
            with (
                patch.object(identity_trials, "_EXPECTED", {(0, 1)}),
                self.assertRaises(RuntimeError),
            ):
                identity.measure(trial)
            with (
                patch.dict(investigation.expected, requirements_supported=0),
                self.assertRaises(RuntimeError),
            ):
                investigation.measure(trial)

    def test_incomplete_or_duplicate_rankings_cannot_inflate_credit(self):
        ranking: dict[str, list[str]] = {query: [] for query in retrieval_trials.LABELS}
        for invalid in (None, ["n01", "n01"], ["unknown"], list(retrieval_trials.NOTES)[:4]):
            data = {**ranking, "present value": invalid} if invalid else {}
            with (
                self.subTest(order=invalid),
                TemporaryDirectory() as directory,
                patch.object(retrieval_trials, "_seed"),
                patch.object(
                    retrieval_trials, "_search", return_value={"available": True, "top_3": data}
                ),
                self.assertRaises(ValueError),
            ):
                evidence.cases()[-1].measure(quantbench.Trial(Path(directory), quantbench.SEED))

    def test_actual_offline_counts_and_tampered_comparison(self):
        with patch("socket.socket.connect", side_effect=AssertionError("Network prohibited")):
            report = quantbench.run(repeats=1, extensions=evidence.cases())
        self.assertEqual(report["status"], "passed", quantbench.summary(report))
        self.assertNotIn(retrieval_trials.NOTES["n01"], json.dumps(report))
        results = report["results"]
        pairs = results["identity"]["samples"][0]["metrics"]
        self.assertEqual(
            (pairs["literal_correct"], pairs["literal_missed"], pairs["decisions"]), (2, 2, 0)
        )
        gaps = results["investigation"]["samples"][0]["metrics"]
        self.assertEqual(gaps["requirements_requests"], gaps["relevance_requests"])
        self.assertEqual((gaps["requirements_supported"], gaps["relevance_supported"]), (4, 3))
        retrieval = results["retrieval_core"]["samples"][0]["metrics"]
        self.assertEqual(retrieval["negative_queries_with_hits"], 1)
        self.assertEqual(retrieval["relevant_hits"], 25)
        self.assertEqual(
            quantbench.compare(report, json.loads(json.dumps(report)))["current_failures"], []
        )
        altered = deepcopy(report)
        altered["results"]["retrieval_core"]["samples"][0]["metrics"][
            "negative_queries_with_hits"
        ] = 0
        with self.assertRaises(ValueError):
            quantbench.compare(report, altered)
