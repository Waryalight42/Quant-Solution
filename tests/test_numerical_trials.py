"""Offline independent numerical controls and opt-in library profile."""

import json
import math
import subprocess
import unittest
from decimal import Inexact, localcontext
from fractions import Fraction
from unittest.mock import patch

from quant_solution.research import numerical_trials as trial


class NumericalControls(unittest.TestCase):
    report: dict

    @classmethod
    def setUpClass(cls):
        cls.report = trial.benchmark()

    def test_all_methods_independent_targets_and_no_dependency_probe_by_default(self):
        data = self.report
        self.assertEqual(data["anchor"], "2027-01-15")
        self.assertEqual(len(data["cases"]), 50)
        self.assertEqual(len({row["name"] for row in data["cases"]}), 50)
        self.assertEqual(len({row["method"] for row in data["cases"]}), 15)
        self.assertEqual(data["external"], {"status": "not-requested"})
        self.assertFalse(data["versions"])
        self.assertEqual(data["core"]["statuses"], {"solved": 50})
        for implementation in ("direct", "reference"):
            self.assertEqual(data["core"]["summary"][implementation]["passed"], 50)
        json.dumps(data, allow_nan=False)
        with patch.object(trial, "_profile", side_effect=AssertionError("optional probe")):
            self.assertEqual(trial.benchmark()["fixture"], data["fixture"])

    def test_cashflows_include_today_and_preserve_residuals(self):
        rows = self.report["core"]["rows"]
        for name, expected in (
            ("today", 45.0),
            ("cancellation", 1e-5),
            ("near-zero-rate", -1e-4),
            ("par-bond_price", 1000.0),
            ("zero-yield-bond_price", 1320.0),
            ("zero-coupon-duration", float(Fraction(200, 99))),
            ("zero-coupon-convexity", float(Fraction(60000, 9801))),
        ):
            for mode in ("direct", "reference"):
                value = rows[name]["calculations"][mode]["value"]
                self.assertTrue(math.isclose(value, expected, rel_tol=2e-13), (name, mode, value))

    def test_independent_units_discrete_cutoffs_and_reversals(self):
        study = self.report["core"]["experiment"]
        self.assertEqual(study["material_errors"], 5)
        self.assertEqual(study["reversals"], 5)
        self.assertEqual(study["restored"], 1)
        for key, expected in (
            ("unit-rate", 0.57),
            ("unit-basis", 0.57),
            ("unit-gains", -0.44),
            ("unit-amount", 2.0),
            ("close-threshold", 1.0),
            ("no-result", 1.5),
        ):
            row = study["review"][key]
            self.assertTrue(row["corrected"], key)
            self.assertEqual(row["proposal"], expected, key)
        self.assertIsNone(study["review"]["control"]["proposal"])
        for key, expected in (
            ("fractional-expected_shortfall", 0.08),
            ("ties-expected_shortfall", 0.075),
            ("all-gains-value_at_risk", -0.02),
        ):
            self.assertAlmostEqual(
                self.report["core"]["rows"][key]["calculations"]["direct"]["value"], expected
            )

    def test_series_oracle_and_monte_carlo_sampling_unit(self):
        study = self.report["core"]["experiment"]
        mc = study["simulation"]
        self.assertEqual((mc["pairs"], mc["draws"]), (4096, 8192))
        self.assertAlmostEqual(study["independent_call"], 14.223587892782483, places=10)
        self.assertLess(abs(mc["reference"] - study["independent_call"]), 1e-9)
        self.assertLess(abs(mc["estimate"] - study["independent_call"]), 3 * mc["standard_error"])
        with localcontext() as ctx:
            ctx.prec = 4
            ctx.traps[Inexact] = True
            self.assertEqual(trial._call(mc["inputs"]), study["independent_call"])

    def test_explicit_profile_selection_and_deadline(self):
        self.assertRaises(ValueError, trial.benchmark, compare_installed=1)
        with (
            patch.object(trial, "_profile", return_value={}),
            patch.object(subprocess, "run") as run,
        ):
            self.assertEqual(trial._compare(), {"status": "missing-or-unpinned"})
            run.assert_not_called()
        with (
            patch.object(trial, "_profile", return_value=trial._PINS),
            patch.dict("os.environ", {"TEST_ONLY_PRIVATE_VALUE": "dummy"}),
            patch.object(
                subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 1)
            ) as run,
        ):
            self.assertEqual(trial._compare(), {"status": "timeout"})
            args, kwargs = run.call_args
            self.assertIn("-I", args[0])
            self.assertEqual(kwargs["timeout"], 30)
            self.assertNotIn("TEST_ONLY_PRIVATE_VALUE", kwargs["env"])
            self.assertEqual(kwargs["env"]["OPENBLAS_NUM_THREADS"], "1")
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)

    def test_nonfinite_invalid_or_incomplete_records_are_not_successes(self):
        self.assertFalse(trial._record(math.nan, 0)["passed"])
        self.assertFalse(trial._record(math.inf, 0)["passed"])
        self.assertTrue(trial._record(0.0, 1e-11)["absolute_tolerance_only"])
        for body, status in (
            (b"{}", "worker-error"),
            (b"{", "worker-error"),
            (b'{"measurements":{}}', "incomplete"),
            (b"*" * (128 * 1024 + 1), "worker-error"),
        ):
            child = subprocess.CompletedProcess(["worker"], 0, stdout=body)
            with (
                patch.object(trial, "_profile", return_value=trial._PINS),
                patch.object(subprocess, "run", return_value=child),
            ):
                self.assertEqual(trial._compare(), {"status": status})


@unittest.skipUnless(trial._profile() == trial._PINS, "Isolated numerical profile required")
class InstalledControls(unittest.TestCase):
    results: dict

    @classmethod
    def setUpClass(cls):
        cls.results = trial.benchmark(compare_installed=True)
        if cls.results["external"]["status"] != "ok":
            raise AssertionError(cls.results["external"]["status"])

    def test_actual_all_seven_libraries_and_independent_conventions(self):
        out = self.results["external"]
        self.assertEqual(set(out["summary"]), {name.lower() for name in trial._PINS})
        self.assertEqual(out["convention_summary"]["count"], 14)
        self.assertEqual(out["convention_summary"]["passed"], 14)
        conventions = out["convention_checks"]
        self.assertAlmostEqual(conventions["fractional-value_at_risk"]["value"], 0.026)
        self.assertAlmostEqual(conventions["fractional-expected_shortfall"]["value"], 0.07)
        self.assertAlmostEqual(conventions["ties-expected_shortfall"]["value"], 0.06)
        for key, count in (
            ("financetoolkit", 15),
            ("statsmodels", 4),
            ("pandas", 8),
            ("numpy", 24),
        ):
            self.assertEqual(out["summary"][key]["passed"], count)
        for key in ("quantlib", "numpy-financial"):
            self.assertEqual(set(out["summary"][key]["failed"]), {"cancellation", "near-zero-rate"})
        self.assertLessEqual(
            set(out["summary"]["scipy"]["failed"]), {"ordinary-min_variance_weight"}
        )

    def test_roundoff_diagnostics_missing_dates_and_singular_design(self):
        out = self.results["external"]
        self.assertTrue(out["diagnostics"]["bracketed-weight"]["passed"])
        self.assertTrue(out["diagnostics"]["shifted-numpy-variance"]["passed"])
        self.assertLess(out["diagnostics"]["bracketed-weight"]["bounded_objective_gap"], 1e-16)
        variance = out["measurements"]["numpy"]["offset-variance"]
        self.assertAlmostEqual(variance["relative_error"], 0.2)
        self.assertTrue(variance["absolute_tolerance_only"])
        controls = out["controls"]
        self.assertFalse(controls["zero_liability_finite"])
        self.assertEqual(controls["unaligned_date_missing"], 2)
        self.assertLess(controls["singular_rank"], controls["singular_columns"])
        self.assertTrue(controls["singular_finite"])
        self.assertEqual(controls["provider_clients_imported"], [])

    def test_numpy_monte_carlo_replay_preserves_pair_variance(self):
        mc = self.results["core"]["experiment"]["simulation"]
        for key, actual in self.results["external"]["simulation"].items():
            self.assertAlmostEqual(actual, mc[key], places=11)
        json.dumps(self.results, allow_nan=False)
