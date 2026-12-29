"""Observable review signals and held-out, synthetic error studies."""

from __future__ import annotations

import json
import math
import random
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from quant_solution.applications.experiments import (
    Observation,
    benchmark,
    evaluate,
    prioritize,
    simulate_call,
    synthetic,
)

OPTION = {"spot": 100, "strike": 100, "time": 1, "rate": 0.03, "volatility": 0.2}


def ratio(key: str, assets: float, reported: float | None) -> Observation:
    return Observation(
        key,
        "current_ratio",
        {"assets": assets, "liabilities": 100},
        reported,
        1.0,
        0.01,
        exposure=100.0,
    )


class ReviewTests(unittest.TestCase):
    def test_quantile_boundary_preserved_by_percent_and_basis_conversions(self):
        for unit, factor in (("percent", 1), ("basis points", 100)):
            row = Observation(
                "v",
                "value_at_risk",
                {"returns": tuple(-i * factor for i in range(1, 101)), "confidence": 57 * factor},
                0.57,
                0.58,
                1e-6,
                units={"returns": unit, "confidence": unit},
            )
            with self.subTest(unit=unit):
                [result] = prioritize([row])
                self.assertEqual(result.recomputed, 0.57)
                self.assertIsNone(result.proposal)
                self.assertNotIn("threshold crossing on recomputation", result.reasons)

    def test_material_or_threshold_difference_cannot_hide_inside_float_tolerance(self):
        for reported, materiality, threshold in (
            (0.999999999, 1e-12, 1.4),
            (0.999999999, 0.01, 1.0),
        ):
            row = replace(ratio("x", 100, reported), materiality=materiality, threshold=threshold)
            [review] = prioritize([row])
            self.assertEqual(review.proposal, 1.0)
            self.assertEqual(
                "threshold crossing on recomputation" in review.reasons, threshold == 1.0
            )
        [small] = prioritize([replace(ratio("x", 100, 1.000000001), materiality=0.01)])
        self.assertIsNone(small.proposal)

    def test_no_correction_if_implementations_disagree_on_the_decision(self):
        # Simulate independent backend outputs inside the former absolute tolerance.
        for direct, reference, reported, threshold, limit in (
            (-1e-20, 1e-20, 1, 2, 0.01),
            (0, 1e-20, 1, 2, 0.01),
            (0.999999999, 1, 2, 1, 0.01),
            (0.999999999, 1, 0.99, 2, 0.01),
            (0.999999999, 1, 2, 3, 1e-10),
        ):
            row = replace(ratio("x", 100, reported), materiality=limit, threshold=threshold)
            with (
                self.subTest(direct=direct, threshold=threshold),
                patch(
                    "quant_solution.applications.experiments.compute",
                    side_effect=[direct, reference],
                ),
            ):
                [review] = prioritize([row])
                self.assertIsNone(review.recomputed)
                self.assertIsNone(review.proposal)

    def test_no_unit_underflow(self):
        row = Observation(
            "x",
            "value_at_risk",
            {"returns": (-5e-324, -0.0001), "confidence": 0.45},
            0.0,
            0.05,
            0.01,
            units={"returns": "basis points"},
        )
        [review] = prioritize([row])
        self.assertIsNone(review.recomputed)
        self.assertIsNone(review.proposal)

    def test_recompute_error_sign_relative_effect_and_inversion(self):
        rows = [ratio("a", 150, 0.15), ratio("b", 50, 1.7)]
        report = evaluate(rows, {"a": 1.5, "b": 0.5}, budget=2)
        self.assertEqual(report["origin"], "caller-supplied")
        self.assertNotIn("injected", report)
        self.assertEqual(report["decision_reversals"], 2)
        self.assertEqual(report["inversions"], 1)
        self.assertEqual(report["comparable_pairs"], 1)
        self.assertEqual(report["rank_changes"], 2)
        self.assertEqual(report["prioritized"]["reversals_resolved"], 2)
        self.assertEqual(report["prioritized"]["corrected"], 2)
        cases = {c["id"]: c for c in report["cases"]}
        self.assertEqual(cases["a"]["rank_change"], 1)
        self.assertEqual(cases["b"]["rank_change"], -1)
        self.assertAlmostEqual(cases["a"]["absolute_error"], 1.35)
        self.assertAlmostEqual(cases["a"]["relative_error"], 0.9)
        self.assertAlmostEqual(cases["a"]["propagated_change"], -135.0)
        self.assertAlmostEqual(cases["b"]["propagated_change"], 120.0)
        self.assertEqual(cases["a"]["proposal"], 1.5)
        self.assertEqual(cases["b"]["proposal"], 0.5)
        self.assertFalse(any("injections" in c for c in cases.values()))

    def test_zero_reference_missing_values_and_noncomparable_units(self):
        rows = [ratio("a", 0, 0.01), Observation("b", "npv", {"cashflows": [1, 2]}, None, 0, 1.0)]
        report = evaluate(rows, {"a": 0.0, "b": 3.0}, budget=2)
        self.assertEqual(report["material_errors"], 1)
        self.assertEqual(report["scorable"], 1)
        self.assertEqual(report["missing_outputs"], 1)
        self.assertEqual(report["comparable_pairs"], 0)
        cases = {c["id"]: c for c in report["cases"]}
        self.assertIsNone(cases["a"]["relative_error"])
        self.assertIsNone(cases["b"]["proposal"])
        self.assertIsNone(cases["b"]["absolute_error"])
        self.assertIsNone(cases["b"]["rank_change"])
        self.assertIsNone(cases["b"]["decision_reversal"])
        self.assertIsNone(cases["b"]["material"])
        self.assertEqual(report["prioritized"]["missing_restored"], 0)
        all_missing = evaluate([rows[1]], {"b": 3.0}, budget=0)
        for key in ("reversal_rate", "material_lift"):
            self.assertIsNone(all_missing[key])
        for key in ("precision", "recall", "corrections_per_budget"):
            self.assertIsNone(all_missing["prioritized"][key])
        json.dumps(all_missing, allow_nan=False)

    def test_materiality_threshold_and_ties(self):
        one = replace(ratio("a", 100, 0.5), materiality=0.5)
        other = replace(one, id="b")
        cases = evaluate((one, other), {"a": 1.0, "b": 1.0}, budget=1)
        self.assertEqual(cases["material_errors"], 2)
        self.assertEqual(cases["decision_reversals"], 2)
        self.assertEqual(cases["inversions"], 0)
        self.assertEqual(cases["rank_changes"], 0)
        self.assertEqual(cases["prioritized"]["ids"], ["a"])
        stricter = replace(other, materiality=0.01)
        self.assertEqual(prioritize([one, stricter])[0].id, "b")

    def test_evaluation_values_never_change_ranking_or_corrections(self):
        rows, truth, labels = synthetic(110)
        ranked = prioritize(rows)
        reverse = tuple(reversed(rows))
        self.assertEqual(ranked, prioritize(reverse))
        report = evaluate(rows, truth, budget=4)
        labels.clear()
        alternate = evaluate(reverse, {k: 1e4 + v for k, v in truth.items()}, budget=4)
        self.assertNotEqual(report["material_errors"], alternate["material_errors"])
        self.assertEqual(report["prioritized"]["ids"], alternate["prioritized"]["ids"])
        for actual, changed, expected in zip(
            report["cases"], alternate["cases"], ranked, strict=True
        ):
            for key, value in asdict(expected).items():
                self.assertEqual(actual[key], value)
                self.assertEqual(changed[key], value)

    def test_explicit_units_only_and_no_imputation(self):
        transcribed = ratio("small", 0.15, 0.0015)
        tagged = replace(transcribed, units={"assets": "thousands"})
        self.assertIsNone(prioritize([transcribed])[0].proposal)
        self.assertAlmostEqual(prioritize([tagged])[0].proposal or 0.0, 1.5)
        basis = Observation(
            "a",
            "npv",
            {"cashflows": [-100, 110], "rate": 1000},
            90.0,
            0,
            0.01,
            units={"rate": "basis points"},
        )
        reviewed = prioritize([basis])[0]
        self.assertIsNotNone(reviewed.proposal)
        assert reviewed.proposal is not None
        self.assertAlmostEqual(reviewed.proposal, 0.0)
        values = {"returns": [-2, -4, -6], "confidence": 80}
        var = Observation(
            "b",
            "value_at_risk",
            values,
            None,
            0.03,
            0.001,
            units={"returns": "percent", "confidence": "percent"},
        )
        result = evaluate([var], {"b": 0.06}, budget=1)
        self.assertEqual(result["prioritized"]["missing_restored"], 1)
        self.assertEqual(values, {"returns": [-2, -4, -6], "confidence": 80})
        missing = replace(basis, values={"cashflows": [-100, 110]}, units={})
        wrong = replace(tagged, units={"assets": "percent"})
        invalid = replace(var, units={"confidence": "unknown"})
        for candidate in (missing, wrong, invalid):
            item = prioritize([candidate])[0]
            self.assertIsNone(item.proposal)
            self.assertIsNone(item.recomputed)
            self.assertTrue(item.reasons)

    def test_sensitivity_amplification_and_boundary(self):
        item = prioritize([ratio("a", 100, 1.0)])[0]
        self.assertEqual(item.critical_input, "liabilities")
        assert item.sensitivity is not None and item.amplification is not None
        self.assertAlmostEqual(item.sensitivity, 1 / 0.99 - 1)
        self.assertAlmostEqual(item.amplification, (1 / 0.99 - 1) / 0.01)
        self.assertIn("threshold crossing under stress", item.reasons)
        assert item.stress_range is not None
        self.assertLess(item.stress_range[0], 1.0)
        self.assertGreater(item.stress_range[1], 1.0)
        # The lower period shock is inadmissible and does not abort other trials.
        bond = Observation(
            "b",
            "duration",
            {"periods": 1, "yield_rate": 0, "coupon": 0, "face": 100},
            1.0,
            1.0,
            0.1,
        )
        observed = prioritize([bond])[0]
        self.assertEqual(observed.critical_input, "periods")
        self.assertEqual(observed.sensitivity, 1.0)

    def test_explicit_failure_and_harm_cases_remain_visible(self):
        consistent = ratio("a", 80, 0.8)
        different = ratio("b", 20, 1.5)
        report = evaluate([consistent, different], {"a": 1.2, "b": 1.5}, budget=2)
        cases = {c["id"]: c for c in report["cases"]}
        self.assertTrue(cases["a"]["material"])
        self.assertIsNone(cases["a"]["proposal"])
        self.assertEqual(cases["b"]["proposal"], 0.2)
        self.assertTrue(cases["b"]["worsened"])
        self.assertEqual(report["prioritized"]["corrected"], 0)
        self.assertEqual(report["prioritized"]["worsened"], 1)

    def test_bad_snapshots_are_refused(self):
        good = ratio("a", 120, 1.2)
        for record in (
            replace(good, reported=math.nan),
            replace(good, threshold=math.inf),
            replace(good, materiality=0),
            replace(good, exposure=-1),
            replace(good, values={"assets": True}),
            replace(good, units={"x": "millions"}),
            replace(good, method="unknown"),
            replace(good, id="a\nb"),
            replace(good, values={"assets": [1] * 257}),
        ):
            with self.assertRaises(ValueError):
                prioritize([record])
        for records in ([], [good, good], [good] * 129):
            with self.assertRaises(ValueError):
                prioritize(records)
        for references in ({}, {"a": math.nan}, {"b": 1}, {"a": 1.2, "c": 3}):
            with self.assertRaises(ValueError):
                evaluate([good], references, budget=1)
        for budget in (-1, 2, True):
            with self.assertRaises(ValueError):
                evaluate([good], {"a": 1.2}, budget=budget)


class SyntheticTests(unittest.TestCase):
    def test_reproducible_outcomes_and_controls(self):
        before = random.getstate()
        report = benchmark()
        self.assertEqual(report, benchmark(seed=1729, budget=6))
        self.assertEqual(random.getstate(), before)
        self.assertNotEqual(report["fixture_digest"], benchmark(seed=123)["fixture_digest"])
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["origin"], "synthetic")
        self.assertEqual(report["injected"], 45)
        self.assertEqual(report["controls"], 15)
        self.assertEqual(report["scorable"], 51)
        self.assertEqual(report["missing_outputs"], 9)
        self.assertEqual(report["material_errors"], 35)
        self.assertEqual(report["decision_reversals"], 17)
        self.assertEqual(report["inversions"], 17)
        self.assertEqual(report["rank_changes"], 22)
        self.assertEqual(report["prioritized"]["corrected"], 6)
        self.assertEqual(report["prioritized"]["material_found"], 6)
        self.assertEqual(report["prioritized"]["reversals_resolved"], 5)
        self.assertEqual(report["shuffled"]["corrected"], 2)
        self.assertAlmostEqual(report["expected_random_material"], 3.5)
        self.assertAlmostEqual(report["material_lift"], 6 / 3.5)
        self.assertEqual(report["without_unit_evidence"]["corrected"], 5)
        self.assertEqual(report["without_unit_evidence"]["worsened"], 1)
        self.assertTrue(
            all(
                not c["material"] and not c["decision_reversal"]
                for c in report["cases"]
                if not c["injections"]
            )
        )

    def test_budget_curve_and_injection_labels(self):
        report = benchmark(budget=15)
        tags = {
            "sign",
            "decimal",
            "missing-exponent",
            "units",
            "percentage",
            "periods",
            "missing-assumption",
            "swapped-variables",
            "corrupted-table",
            "formula-transcription",
            "interacting",
        }
        self.assertEqual(set(report["injection_counts"]), tags)
        self.assertEqual(set(report["by_injection"]), tags)
        self.assertEqual(report["by_injection"]["missing-assumption"]["missing"], 3)
        self.assertGreater(report["prioritized"]["worsened"], 0)
        for case in report["cases"]:
            if "interacting" in case["injections"]:
                self.assertGreaterEqual(len(case["injections"]), 3)
        curve = report["budget_curve"]
        self.assertEqual(curve[0]["budget"], 0)
        self.assertEqual(curve[-1]["budget"], report["count"])
        for key in ("corrected", "material"):
            self.assertEqual(curve[-1]["prioritized_" + key], curve[-1]["shuffled_" + key])
            counts = [item["prioritized_" + key] for item in curve]
            self.assertEqual(counts, sorted(counts))
        self.assertEqual(curve[-1]["prioritized_corrected"], 16)
        self.assertEqual(curve[-1]["prioritized_worsened"], 1)

    def test_simulation_uses_pair_standard_errors(self):
        simulated = simulate_call(OPTION)
        self.assertEqual(simulated, simulate_call(OPTION))
        self.assertEqual(simulated["draws"], 4096)
        self.assertAlmostEqual(simulated["reference"], 9.41340338, places=7)
        self.assertAlmostEqual(simulated["estimate"], 9.4222075153, places=7)
        self.assertAlmostEqual(simulated["standard_error"], 0.1578243066, places=7)
        low, high = simulated["approximate_95_percent_interval"]
        self.assertLess(low, simulated["reference"])
        self.assertGreater(high, simulated["reference"])
        deterministic = simulate_call({**OPTION, "spot": 120, "time": 0}, pairs=5)
        self.assertEqual(deterministic["estimate"], 20)
        self.assertEqual(deterministic["standard_error"], 0)
        self.assertIsNone(deterministic["standardized_error"])

    def test_invalid_seeds_and_resource_limits(self):
        for seed in (-1, 2**32, True):
            with self.assertRaises(ValueError):
                benchmark(seed=seed)
            with self.assertRaises(ValueError):
                simulate_call(OPTION, seed=seed)
        for pairs in (1, 20001, True):
            with self.assertRaises(ValueError):
                simulate_call(OPTION, pairs=pairs)
        with self.assertRaises(ValueError):
            simulate_call({**OPTION, "volatility": math.inf})
        with self.assertRaises(ValueError):
            benchmark(budget=61)
