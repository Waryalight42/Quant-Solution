"""The offline controls never promote a parser match to a proof or a review decision."""

import inspect
import json
import subprocess
import unittest
from fractions import Fraction
from unittest.mock import patch

from quant_solution.research import math_trials as trial


class MathTrialTests(unittest.TestCase):
    report: dict

    @classmethod
    def setUpClass(cls):
        cls.report = trial.benchmark()

    def test_fixed_labels_and_exact_arithmetic_controls(self):
        self.assertEqual(
            self.report["fixture"],
            "a817b543126917c1b8966658a3adf2f8eb91ef3e5407bed940da370101d98ba1",
        )
        self.assertEqual(self.report["labels"], {"equal": 16, "different": 9, "withhold": 11})
        self.assertFalse(self.report["proof_checked"])
        rows = {row["name"]: row for row in self.report["pairs"]}
        self.assertEqual(len(rows), 36)
        for name, rational in (
            ("future-value", 80 * Fraction(105, 100) ** 2),
            ("present-value", 121 / Fraction(11, 10) ** 2),
            ("basis-points", Fraction(35, 10_000)),
            ("determinant", Fraction(2 * 5 - 1 * 3)),
            ("signed-power", Fraction(1, 2**3)),
            ("percent", Fraction(125, 1000)),
        ):
            with self.subTest(name=name):
                self.assertEqual(rows[name]["label"], "equal")
                self.assertEqual(Fraction(rows[name]["right"]), rational)

    def test_core_uses_domains_and_distinguishes_samples_from_consistency(self):
        core = self.report["engines"]["core"]
        self.assertEqual(core["status"], "ok")
        counts = core["counts"]
        self.assertEqual(counts["matched_different"], 0)
        self.assertEqual(counts["matched_withhold"], 0)
        self.assertEqual(counts["sample_only"], 3)
        rows = core["pairs"]
        for name in ("root-real", "determinant-sign", "cash-sign-error", "rounding", "wrong-scale"):
            self.assertEqual(rows[name]["status"], "contradiction", name)
        for name in ("root-positive", "division-nonzero", "cancel-negative"):
            self.assertEqual(rows[name]["status"], "numerical", name)
        for name in (
            "division-real",
            "division-undeclared",
            "root-undeclared",
            "zero-divisor",
            "indeterminate",
            "singular",
            "rate-floor",
            "cancel-real",
        ):
            self.assertEqual(rows[name]["status"], "unresolved", name)
        self.assertEqual(rows["off-grid-pole"]["status"], "review")
        self.assertIn("(x-17) != 0", rows["off-grid-pole"]["details"])
        self.assertNotIn("answers", core)

    def test_backends_run_or_identify_the_exact_missing_profile(self):
        for engine, report in self.report["engines"].items():
            reason = trial._skip(engine, self.report["versions"])
            self.assertEqual(report["status"], reason or "ok", engine)
            if reason:
                self.assertNotIn("counts", report)
                continue
            counts = report["counts"]
            self.assertEqual(sum(v for k, v in counts.items() if k != "parsed"), 36)
            self.assertEqual(len(report["pairs"]), 36)
            self.assertGreater(report["elapsed_ms"], 0)

    def test_pinned_external_profiles_and_ambiguous_candidates(self):
        engines = self.report["engines"]
        mv = engines["math-verify"]
        if mv["status"] == "missing-or-unpinned":
            self.skipTest("Requires an isolated, pinned parser profile")
        direct = engines["latex2sympy2"]
        self.assertEqual(mv["status"], "ok")
        self.assertEqual(direct["status"], "ok")
        self.assertNotIn("answers", direct)
        self.assertEqual(mv["extraction"]["control_candidates"], 1)
        self.assertTrue(mv["answers"]["two-answers"]["detected"])
        self.assertFalse(mv["answers"]["two-answers"]["exact_scalar"])
        for engine in (mv, direct):
            self.assertEqual(engine["counts"]["matched_withhold"], 4)
            for name in ("division-real", "division-undeclared", "off-grid-pole", "cancel-real"):
                self.assertEqual(engine["pairs"][name]["status"], "match", name)
            self.assertEqual(engine["pairs"]["matrix"]["status"], "match")
            self.assertEqual(engine["pairs"]["swapped-rows"]["status"], "no-match")
            self.assertEqual(engine["pairs"]["trailing-plus"]["status"], "parse-rejected")
        strict = engines["sympy-strict"]
        if self.report["versions"]["antlr4-python3-runtime"] == "4.11.0":
            self.assertEqual(mv["extraction"]["exact_single"], 4)
            self.assertEqual(direct["pairs"]["percent"]["error"], "AttributeError")
            # Fresh strict-parser workers have disagreed on 0/0 versus zero.
            # Both outcomes leave the independently authored judgment withheld.
            outcome = strict["pairs"]["indeterminate"]["status"]
            self.assertIn(outcome, {"match", "no-match"})
            self.assertEqual(strict["counts"]["matched_withhold"], 5 + (outcome == "match"))
            self.assertEqual(strict["pairs"]["zero-divisor"]["status"], "match")
        else:
            self.assertEqual(mv["extraction"]["exact_single"], 5)
            self.assertEqual(direct["pairs"]["percent"]["status"], "match")
            self.assertEqual(direct["pairs"]["wrong-scale"]["status"], "no-match")
            self.assertEqual(strict["status"], "requires-antlr-4.11")

    def test_followup_scale_and_rounding_checks_are_separate_from_heldout_counts(self):
        diagnostic_names = {item["name"] for item in self.report["diagnostics"]}
        self.assertEqual(len(diagnostic_names), 4)
        self.assertTrue(diagnostic_names.isdisjoint(p["name"] for p in self.report["pairs"]))
        engines = self.report["engines"]
        exact = engines["core"]["diagnostics"]
        self.assertEqual(exact["integer-percent-value"]["status"], "consistent")
        for name in ("integer-percent-scale", "close-decimals", "tiny-decimals"):
            self.assertEqual(exact[name]["status"], "contradiction")
        for engine in ("math-verify", "latex2sympy2", "sympy-strict"):
            report = engines[engine]
            if report["status"] != "ok":
                continue
            checks = report["diagnostics"]
            for name in ("close-decimals", "tiny-decimals"):
                self.assertEqual(checks[name]["status"], "match")
            if self.report["versions"]["antlr4-python3-runtime"] == "4.13.2":
                self.assertEqual(checks["integer-percent-scale"]["status"], "match")
                self.assertEqual(checks["integer-percent-value"]["status"], "match")

    def test_no_arbitrary_text_and_no_silent_version_substitution(self):
        self.assertFalse(inspect.signature(trial.benchmark).parameters)
        with patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                trial._run("2+3")
            run.assert_not_called()
        self.assertEqual(trial._skip("math-verify", {}), "missing-or-unpinned")
        self.assertEqual(trial._skip("core", {}), "")
        changed = {**trial._PINS, "math-verify": "0.0.0"}
        self.assertEqual(trial._skip("math-verify", changed), "missing-or-unpinned")

    def test_timeout_has_no_result_and_child_has_no_input_or_caller_secrets(self):
        with (
            patch.dict("os.environ", {"TEST_TRIAL_SECRET": "synthetic"}),
            patch.object(
                subprocess, "run", side_effect=subprocess.TimeoutExpired("trial", 1)
            ) as run,
        ):
            self.assertEqual(trial._run("core"), {"status": "timeout"})
        args, options = run.call_args
        self.assertIn("-I", args[0])
        self.assertIn("-S", args[0])
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertEqual(options["timeout"], 20)
        self.assertEqual(options["env"]["OMP_NUM_THREADS"], "1")
        self.assertNotIn("TEST_TRIAL_SECRET", options["env"])

    def test_invalid_partial_or_oversize_worker_output_never_counts_as_agreement(self):
        changed = json.loads(json.dumps(self.report["engines"]["core"]))
        changed["pairs"]["unary"]["status"] = "proof"
        for raw, expected in (
            (b"{}", "worker-error"),
            (b'{"pairs":{}}', "incomplete"),
            (b" " * (trial._OUTPUT_BYTES + 1), "worker-error"),
            (json.dumps(changed).encode(), "worker-error"),
        ):
            child = subprocess.CompletedProcess(["trial"], 0, stdout=raw)
            with patch.object(subprocess, "run", return_value=child):
                self.assertEqual(trial._run("core"), {"status": expected})
