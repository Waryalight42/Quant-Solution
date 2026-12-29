"""Independent dated-cash-flow checks, including deliberate precision disagreements."""

import json
import math
import subprocess
import unittest
from datetime import date, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from unittest.mock import Mock, patch

from quant_solution.research import cashflow_trials as trial


def _annual(*amounts: str) -> trial.Schedule:
    return trial.Schedule(
        tuple(
            ((date(2028, 1, 1) + timedelta(days=365 * i)).isoformat(), amount, "USD")
            for i, amount in enumerate(amounts)
        )
    )


class ScheduleTests(unittest.TestCase):
    def test_canonical_integer_cents(self):
        schedule = _annual("-999999999999.99", "999999999999.98")
        self.assertEqual(schedule.cents, (-99999999999999, 99999999999998))
        self.assertEqual(trial.present_value(schedule, Decimal(0)), Decimal("-0.01"))
        for text in (
            "1000000000000.00",
            "1",
            "1.0",
            "1.000",
            "1.239",
            "0.019",
            "+1.00",
            "-0.00",
            "01.00",
            "-00.10",
            "1e2",
            "NaN",
            "inf",
            "١.٢٣",
            " 0.00",
            "0.00\n",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                _annual(text, "0.00")

    def test_dates_currency_cardinality_and_types(self):
        first = ("2028-01-01", "-1.00", "USD")
        last = ("2028-01-02", "1.00", "USD")
        for rows in (
            (),
            (first,),
            (first,) * 17,
            [first, last],
            (first, list(last)),
            (first, ("2028-01-02", "1.00")),
            (first, ("2028-01-02", 1.0, "USD")),
            (first, ("2028-01-02", True, "USD")),
            (first, ("2028-01-02", "1.00", "EUR")),
            (first, first),
            (last, first),
            (first, ("2031-01-01", "1.00", "USD")),
            (first, ("2029-02-29", "1.00", "USD")),
            (first, ("20280102", "1.00", "USD")),
            (first, ("2028-W06-5", "1.00", "USD")),
            (first, ("2028-01-02T10:00", "1.00", "USD")),
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                trial.Schedule(rows)  # type: ignore[arg-type]

    def test_date_offsets_preserve_zeros_and_leap_days(self):
        regular = _annual("0.00", "-1.00", "1.10")
        self.assertEqual(regular.offsets, (0, 365, 730))
        self.assertEqual(trial.periodic_cashflows(regular), (0.0, -1.0, 1.1))
        gap = trial.Schedule((regular.rows[0], regular.rows[-1]))
        self.assertEqual(trial.periodic_cashflows(gap), (0.0, 0.0, 1.1))
        leap = trial.Schedule((("2028-01-01", "-1.00", "USD"), ("2029-01-01", "1.10", "USD")))
        self.assertEqual(leap.offsets, (0, 366))
        self.assertIsNone(trial.periodic_cashflows(leap))
        self.assertLess(trial.present_value(leap, Decimal("0.1")), 0)
        self.assertEqual(trial.review_roots(regular).status, "unique")

    def test_rate_domain_and_decimal_context(self):
        s = _annual("-1.00", "1.10")
        for rate in (
            True,
            0.1,
            "0.1",
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("-0.9501"),
            Decimal("10.001"),
        ):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                trial.present_value(s, rate)  # type: ignore[arg-type]
        expected = trial.present_value(s, Decimal("-0.95"))
        with localcontext() as ctx:
            ctx.prec = 3
            ctx.traps[Inexact] = True
            self.assertEqual(trial.present_value(s, Decimal("-0.95")), expected)
            self.assertEqual(trial.review_roots(s).status, "unique")
            self.assertAlmostEqual(float(trial.present_value(s, Decimal(10))), -0.9)


class RootTests(unittest.TestCase):
    def test_conventional_rates_enclose_exact_ratios_in_both_directions(self):
        for c in (7, 21, 50, 99, 100, 101, 117, 200, 999):
            amount = f"{c // 100}.{c % 100:02}"
            for s in (_annual("-1.00", amount), _annual("1.00", "-" + amount)):
                row = trial.review_roots(s)
                self.assertEqual((row.status, row.sign_changes), ("unique", 1))
                lo, hi = map(Fraction, row.intervals[0])
                self.assertLessEqual(lo, Fraction(c - 100, 100))
                self.assertGreaterEqual(hi, Fraction(c - 100, 100))
                self.assertLess(hi - lo, Fraction(1, 10**18))

    def test_known_double_crossing_and_tangency(self):
        both = trial.review_roots(_annual("-100.00", "230.00", "-132.00"))
        self.assertEqual(both.status, "multiple")
        for interval, r in zip(both.intervals, (Fraction(1, 10), Fraction(1, 5)), strict=True):
            lo, hi = map(Fraction, interval)
            self.assertLessEqual(lo, r)
            self.assertGreaterEqual(hi, r)
        tangent = trial.review_roots(_annual("-100.00", "220.00", "-121.00"))
        self.assertEqual(tangent, trial.RootReview("repeated", 2, (("0.1", "0.1"),)))

    def test_irregular_roots_factored_independently(self):
        s = trial.Schedule(
            (
                ("2027-03-01", "-100.00", "USD"),
                ("2027-08-30", "110.00", "USD"),
                ("2028-03-01", "90.00", "USD"),
                ("2028-08-30", "-99.00", "USD"),
            )
        )
        self.assertEqual(s.offsets, (0, 182, 366, 548))
        # The polynomial factors as (-100+110*x^182)*(1-0.9*x^366).
        roots = trial.review_roots(s)
        self.assertEqual(roots.status, "multiple")
        for interval, ratio, days in zip(
            roots.intervals, (Fraction(9, 10), Fraction(11, 10)), (366, 182), strict=True
        ):
            lo, hi = map(Fraction, interval)
            self.assertLessEqual((1 + lo) ** days, ratio**365)
            self.assertGreaterEqual((1 + hi) ** days, ratio**365)

    def test_no_guess_for_missing_indeterminate_repeated_or_ambiguous_roots(self):
        candidate = Mock(side_effect=AssertionError("unsafe rate call"))
        for amounts, status in (
            (("-1.00", "2.30", "-1.32"), "multiple"),
            (("-1.00", "2.20", "-1.21"), "repeated"),
            (("-1.00", "1.00", "-1.00"), "none"),
            (("0.00", "1.00"), "none"),
            (("0.00", "0.00"), "indeterminate"),
            (("-1.00", "12.00"), "unresolved"),
            (("-1.00", "3.00", "-3.00", "1.00"), "unresolved"),
        ):
            s = _annual(*amounts)
            review = trial.review_roots(s)
            self.assertEqual(review.status, status)
            self.assertEqual(
                trial._rate_result(s, review, candidate), {"status": "withheld", "reason": status}
            )
        candidate.assert_not_called()

    def test_candidate_needs_both_a_rate_and_a_small_usd_residual(self):
        s = _annual("-999999999999.99", "999999999999.98")
        review = trial.review_roots(s)
        for output, status in (
            (None, "missing"),
            (math.nan, "missing"),
            (math.inf, "missing"),
            (-1.0, "error"),
            (0.0, "fail"),
            (-1e-14, "pass"),
        ):
            result = trial._rate_result(s, review, Mock(return_value=output))
            self.assertEqual(result["status"], status)
        self.assertEqual(
            trial._rate_result(s, review, Mock(side_effect=RuntimeError))["status"], "error"
        )


class CashflowTrialTests(unittest.TestCase):
    def test_default_is_offline_and_distinguishes_projection_error(self):
        with (
            patch.object(trial, "_profile", side_effect=AssertionError("probe")),
            patch.object(trial.subprocess, "run", side_effect=AssertionError("worker")),
        ):
            report = trial.benchmark()
        self.assertEqual(report["external"], {"status": "not-requested"})
        self.assertEqual(report["versions"], {})
        self.assertEqual(report["day_count"], "ACT/365F")
        self.assertEqual(len(report["cases"]), 17)
        json.dumps(report, allow_nan=False)
        for rows in report["core"]["measurements"].values():
            aligned = [row for row in rows.values() if row["status"] != "withheld"]
            self.assertEqual(len(aligned), 10)
            self.assertTrue(all(row["matches_projected"] for row in aligned))
            self.assertEqual(rows["cent-residual"]["status"], "fail")
            self.assertEqual(rows["cent-residual"]["value_usd"], -0.010009765625)
            self.assertAlmostEqual(rows["tiny-rate"]["value_usd"], -0.000099, places=16)
            self.assertEqual(rows["leap-anniversary"]["reason"], "irregular")
        with self.assertRaises(ValueError):
            trial.benchmark(compare_installed=1)  # type: ignore[arg-type]

    def test_opt_in_fails_closed(self):
        with (
            patch.object(trial, "_profile", return_value={}),
            patch.object(trial.subprocess, "run", side_effect=AssertionError("worker")),
        ):
            self.assertEqual(trial._compare(), {"status": "missing-or-unpinned"})
        for stop, expected in (
            (OSError, "unavailable"),
            (subprocess.TimeoutExpired("x", 30), "timeout"),
        ):
            with (
                patch.object(trial, "_profile", return_value=trial._PINS),
                patch.object(trial.subprocess, "run", side_effect=stop),
            ):
                self.assertEqual(trial._compare()["status"], expected)
        for output, expected in (
            (b"broken", "worker-error"),
            (b'{"measurements":{}}', "incomplete"),
        ):
            with (
                patch.object(trial, "_profile", return_value=trial._PINS),
                patch.object(
                    trial.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)
                ),
            ):
                self.assertEqual(trial._compare()["status"], expected)

    def test_pinned_profile_end_to_end(self):
        if trial._profile() != trial._PINS:
            self.skipTest("Optional pinned cash-flow environment is absent")
        report = trial.benchmark(compare_installed=True)
        output = report["external"]
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["polars"]["threads"], 1)
        self.assertEqual(set(output["polars"]["round_trips"]), set(report["cases"]))
        self.assertEqual(output["polars"]["extra_digits_cast"], ["1.23", "-1.24"])
        self.assertEqual(len(output["summary"]), 9)
        for name, summary in output["summary"].items():
            if "-rate-" in name:
                self.assertEqual(summary, {"passed": 10, "withheld": 7, "failed": []})
                for key, ref in report["cases"].items():
                    if ref["roots"]["status"] != "unique":
                        row = output["measurements"][name][key]
                        self.assertEqual(
                            row, {"status": "withheld", "reason": ref["roots"]["status"]}
                        )
            else:
                failed = ["tiny-rate"] if name.endswith("cents") else ["cent-residual", "tiny-rate"]
                self.assertEqual(summary["failed"], failed)
        json.dumps(report, allow_nan=False)
