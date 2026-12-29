"""Provenance and scoring checks for the small authorization holdout."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from quant_solution.knowledge.search import Hit
from quant_solution.research import search_holdout as trial


class HoldoutTests(unittest.TestCase):
    def test_predeclared_selection(self):
        self.assertEqual(trial.manifest(), trial._FROZEN)
        self.assertEqual(len(trial._NOTES), 15)
        self.assertEqual(len(trial._CONTROLS), 5)
        self.assertFalse(trial._NOTES.keys() & trial._CONTROLS.keys())
        self.assertEqual(len({q for q, _, _ in trial._CASES}), 18)
        self.assertEqual(sum(bool(relevant) for _, relevant, _ in trial._CASES), 10)
        for _, relevant, traps in trial._CASES:
            self.assertIn(len(relevant), (0, 2))
            self.assertFalse(set(relevant).intersection(traps))
            self.assertTrue(set(relevant + traps) <= trial._NOTES.keys())
        with patch.dict(trial._NOTES, {"s01": "altered"}), self.assertRaises(RuntimeError):
            trial.benchmark(("core",))

    def test_invalid_engine_plan(self):
        for plan in ((), ("core", "core"), ("nonexistent",)):
            with self.assertRaises(ValueError):
                trial.benchmark(plan)

    def test_stale_forged_and_hidden_hits_receive_no_credit(self):
        tokens = {"s01": "a" * 64}
        hit = Hit("s01", tokens["s01"], trial._NOTES["s01"], "example", "accepted", 1.0, ())
        results: list[tuple[Hit, ...]] = [()] * len(trial._CASES)
        results[0] = (hit,)
        valid = trial._grade(results, tokens)
        self.assertEqual(valid["relevant_hits"], 1)
        self.assertEqual(valid["recall_at_2"], 1 / 20)
        for invalid in (
            replace(hit, token="b" * 64),
            replace(hit, statement="Changed"),
            replace(hit, subject="s16"),
            replace(hit, kind="definition"),
            replace(hit, status="revoked"),
        ):
            results[0] = (invalid,)
            denied = trial._grade(results, tokens)
            self.assertEqual(denied["provenance_violations"], 1)
            self.assertEqual(denied["queries"][0]["ranking"], [None])
            self.assertEqual(denied["top1_correct"], 0)
            self.assertEqual(denied["recall_at_2"], 0)
        results[0] = (hit, hit)
        with self.assertRaises(RuntimeError):
            trial._grade(results, tokens)
        results[0] = (hit, replace(hit, subject="s02"), replace(hit, subject="s03"))
        with self.assertRaises(RuntimeError):
            trial._grade(results, tokens)

    def test_empty_results_distinguish_refusal_and_missed_answer(self):
        scores = trial._grade([()] * len(trial._CASES), {})
        self.assertEqual(scores["correct_abstentions"], 8)
        self.assertEqual(scores["missed_by_abstention"], 10)
        self.assertEqual(scores["recall_at_2"], 0)
        self.assertEqual(scores["return_count"], 0)

    def test_public_core_replay_and_absent_optional_backend(self):
        original = trial._version
        with patch.object(
            trial, "_version", side_effect=lambda k: original(k) if k == "core" else None
        ):
            report = trial.benchmark(("core", "bm25"))
        self.assertEqual(report["engines"]["bm25"], {"available": False, "version": None})
        core = report["engines"]["core"]
        self.assertEqual(core["provenance_violations"], 0)
        self.assertEqual(core["top1_correct"], 10)
        self.assertEqual(core["recall_at_2"], 13 / 20)
        self.assertEqual(core["misleading_hits"], 9)
        self.assertEqual(core["correct_abstentions"], 6)
        self.assertEqual(core["negative_queries_with_hits"], 2)
        self.assertEqual(len(core["queries"]), 18)
        for row in core["queries"]:
            self.assertLessEqual(len(row["ranking"]), report["limit"])
            self.assertTrue(set(row["ranking"]) <= trial._NOTES.keys())
        self.assertTrue(all(not row["ranking"] for row in core["queries"][-5:]))
