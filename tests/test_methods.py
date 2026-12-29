"""Independent arithmetic, method registration and transparent selection."""

from __future__ import annotations

import json
import math
import statistics
import unittest
from dataclasses import asdict, replace
from decimal import Decimal, FloatOperation, localcontext
from fractions import Fraction
from importlib.util import find_spec
from random import Random

from quant_solution.applications.methods import (
    Case,
    Criteria,
    Implementation,
    Method,
    Parameter,
    Registry,
    Values,
    build,
    compute,
    default_registry,
    explore,
    solve,
)


def square(data: Values) -> float:
    value = data["side"]
    assert isinstance(value, float)
    return value * value


def custom(key: str = "square") -> Method:
    return Method(
        key,
        "Square area",
        ("tile area",),
        "Find the area of a square floor",
        "side^2",
        (Parameter("side", "length"),),
        "area",
        "area units",
        ("Straight sides",),
        ("Square",),
        ("No wastage allowance",),
        "Check length units before multiplying.",
    )


def routine(name: str = "direct") -> Implementation:
    return Implementation(name, square, "Multiply", "Multiply side by itself", "O(1)")


class CatalogueTests(unittest.TestCase):
    def test_all_cases_are_runnable_and_serializable(self):
        registry = default_registry()
        methods = registry.methods
        self.assertGreaterEqual(len(methods), 15)
        checks = 0
        for method in methods:
            with self.subTest(method=method.key):
                result = build(method.key)
                self.assertEqual(result.method, method)
                self.assertEqual(result, build(method.key, registry=registry))
                self.assertTrue(result.checks)
                self.assertTrue(all(c.passed for c in result.checks))
                self.assertEqual({i.name for i in result.implementations}, {"direct", "reference"})
                self.assertTrue(
                    all(
                        i.algorithm and i.complexity and i.call and i.pseudocode
                        for i in result.implementations
                    )
                )
                checks += len(result.checks)
                values = result.checks[0].values
                solution = solve(method.key, values)
                self.assertEqual(solution.status, "solved")
                self.assertEqual(solution.method, method.key)
                self.assertEqual(solution.unit, method.unit)
                self.assertEqual(len(solution.calculations), 2)
                json.dumps([asdict(solution), asdict(result)], allow_nan=False)
        self.assertGreaterEqual(checks, 36)

    def test_explore_objective_alias_expression_variable_and_filters(self):
        for query in (
            "DCF",
            "net present value",
            "npv",
            "How do I discount a sequence of future payments?",
            "sum(cashflows[t]/(1+rate)^t)",
        ):
            with self.subTest(query=query):
                first = explore(query)[0]
                self.assertEqual(first.method, "npv")
                self.assertTrue(first.reasons)
        self.assertEqual(explore(variables=("cashflows",))[0].method, "npv")
        options = explore(
            criteria=Criteria(
                output="variance", constraints=("long only",), assumptions=("sample denominator",)
            )
        )
        self.assertEqual([m.method for m in options], ["portfolio_variance"])
        self.assertEqual(explore("npv", criteria=Criteria(constraints=("long only",))), ())
        self.assertEqual(explore("telescope repair"), ())
        self.assertEqual(explore("123456789 arithmetic")[0].method, "mean")
        self.assertEqual(explore("123456789 unknown"), ())

    def test_missing_unused_and_disallowed_work(self):
        result = solve("npv", {"cashflows": [-10, 12]})
        self.assertEqual(result.status, "missing-inputs")
        self.assertEqual(result.candidates[0].missing, ("rate",))
        self.assertTrue(result.candidates[0].assumptions)
        self.assertTrue(result.candidates[0].limitations)
        self.assertFalse(result.calculations)
        extra = solve("npv", {"cashflows": [1, 2], "rate": 0.02, "other": 1})
        self.assertEqual(extra.status, "unused-inputs")
        self.assertEqual(extra.candidates[0].unused, ("other",))
        self.assertIsNone(extra.value)
        self.assertEqual(solve("telescope", {}).status, "no-match")
        self.assertEqual(solve("npv", {"cashflows": [1, 2], "rate": -1}).status, "outside-domain")
        self.assertEqual(
            solve("DCF", {"rate": 0, "cashflows": [1, 2]}).input_digest,
            solve("NPV", {"cashflows": (1.0, 2.0), "rate": 0.0}).input_digest,
        )

    def test_ambiguous_objectives_require_a_tiebreak(self):
        registry = Registry()
        for key in ("tile_one", "tile_two"):
            registry.register(custom(key))
            registry.register_implementation(key, routine())
        answer = solve("tile area", {"side": 3}, registry=registry)
        self.assertEqual(answer.status, "ambiguous")
        self.assertIsNone(answer.method)
        selected = solve(
            "tile area", {"side": 3}, criteria=Criteria(preferred=("tile_two",)), registry=registry
        )
        self.assertEqual(selected.method, "tile_two")
        self.assertEqual(selected.value, 9)
        self.assertEqual(selected.status, "unverified")

    def test_extension_validation_and_no_global_side_effects(self):
        registry = default_registry()
        registry.register(custom())
        self.assertEqual(
            solve("square", {"side": 5}, registry=registry).status, "no-implementation"
        )
        registry.register_implementation("square", routine())
        inputs = {"side": 4}
        registry.register_case("square", Case("example", inputs, 16, "Count a four by four grid"))
        inputs["side"] = 9
        result = build("square", registry=registry)
        self.assertEqual(result.checks[0].values, {"side": 4})
        self.assertTrue(result.checks[0].passed)
        result.checks[0].values["side"] = 123
        self.assertEqual(build("square", registry=registry).checks[0].values["side"], 4)
        self.assertEqual(compute("square", {"side": 3}, registry=registry), 9.0)
        self.assertEqual(solve("square", {"side": 3}, registry=registry).status, "unverified")
        registry.register_implementation(
            "square", replace(routine("alternate"), calculate=lambda data: square(data) + 1)
        )
        result2 = solve("square", {"side": 3}, registry=registry)
        self.assertEqual(result2.status, "disagreement")
        self.assertIsNone(result2.value)
        self.assertFalse(build("square", registry=registry).checks[-1].passed)
        with self.assertRaises(ValueError):
            build("square")

    def test_failed_example_or_invalid_result_withholds_answer(self):
        registry = Registry()
        registry.register(custom())
        registry.register_implementation("square", routine())
        registry.register_case("square", Case("bad", {"side": 3}, 8, "Intentionally incorrect"))
        answer = solve("square", {"side": 4}, registry=registry)
        self.assertEqual(answer.status, "failed-validation")
        self.assertIsNone(answer.value)
        registry.register_implementation(
            "square", replace(routine("other"), calculate=lambda _: math.inf)
        )
        self.assertEqual(solve("square", {"side": 2}, registry=registry).status, "outside-domain")

    def test_duplicate_and_invalid_registration(self):
        registry = Registry()
        method = custom()
        with self.assertRaises(ValueError):
            registry.register(replace(method, parameters=method.parameters * 2))
        registry.register(method)
        with self.assertRaises(ValueError):
            registry.register(method)
        registry.register_implementation("square", routine())
        with self.assertRaises(ValueError):
            registry.register_implementation("square", routine())
        sample = Case("sample", {"side": 2}, 4, "Hand check")
        registry.register_case("square", sample)
        for invalid in (
            sample,
            replace(sample, name="other", values={}),
            replace(sample, name="bad", expected=math.inf),
        ):
            with self.assertRaises(ValueError):
                registry.register_case("square", invalid)
        with self.assertRaises(ValueError):
            compute("square", {"side": 2}, implementation="missing", registry=registry)

    def test_thresholds_and_text_bounds(self):
        for criteria in (
            Criteria(atol=math.nan),
            Criteria(rtol=-1),
            Criteria(atol=True),
            Criteria(preferred=("not valid",)),
            Criteria(constraints=("a", "a")),
        ):
            with self.assertRaises(ValueError):
                explore(criteria=criteria)
        with self.assertRaises(ValueError):
            explore("x" * 1025)
        with self.assertRaises(ValueError):
            explore("bad\ntext")
        with self.assertRaises(ValueError):
            explore(variables=("name",) * 33)
        registry = Registry()
        registry.register(custom())
        registry.register_implementation("square", routine())
        registry.register_implementation(
            "square", replace(routine("near"), calculate=lambda x: square(x) + 1e-6)
        )
        registry.register_case("square", Case("sample", {"side": 2}, 4, "Hand check"))
        self.assertEqual(solve("square", {"side": 2}, registry=registry).status, "disagreement")
        self.assertEqual(
            solve("square", {"side": 2}, criteria=Criteria(atol=1e-5), registry=registry).status,
            "solved",
        )


class ArithmeticTests(unittest.TestCase):
    def test_near_zero_discount_preserves_micro_cash_flow(self):
        for rate in (-1e-16, 1e-16, 1e-20, -1e-13):
            values = {"cashflows": (-1e12, 1e12), "rate": rate}
            reference = float(-(10**12) * Fraction(rate) / (1 + Fraction(rate)))
            for style in ("direct", "reference"):
                with self.subTest(style=style, rate=rate):
                    actual = compute("npv", values, implementation=style)
                    self.assertAlmostEqual(actual / reference, 1.0, places=12)
            self.assertEqual(solve("npv", values).status, "solved")

    def test_second_order_discount_cancellation_across_scales(self):
        # The polynomial (1 - 1 / (1 + rate))**2 is positive for any nonzero rate.
        for rate in (1e-20, -1e-60, 1e-100, 1e-150):
            with self.subTest(rate=rate):
                result = solve("npv", {"cashflows": [1, -2, 1], "rate": rate})
                target = float((Fraction(rate) / (1 + Fraction(rate))) ** 2)
                self.assertGreater(target, 0)
                self.assertEqual(result.status, "solved")
                self.assertEqual([c.value for c in result.calculations], [target, target])

    def test_mixed_sign_schedules_against_independent_rational_sums(self):
        rng = Random(10174)
        for rate in (-0.9, -0.001, -1e-49, 0.0, 1e-200, 1e-25, 0.45, 8.0):
            for index in range(20):
                flows = [-1.0, 1.0] + [
                    rng.uniform(-1, 1) * rng.choice([1e9, 1, 1e-100, 1e-222])
                    for _ in range(rng.randint(1, 7))
                ]
                target = sum(Fraction(x) / (1 + Fraction(rate)) ** t for t, x in enumerate(flows))
                with self.subTest(rate=rate, index=index):
                    answer = solve("npv", {"cashflows": flows, "rate": rate})
                    self.assertEqual(answer.status, "solved")
                    self.assertEqual(answer.value, float(target))

    def test_underflow_or_coarse_subnormal_precision_withholds_the_answer(self):
        cases: tuple[tuple[str, dict[str, object]], ...] = (
            ("mean", {"returns": [0, 0, 5e-324]}),
            ("variance", {"returns": [1e-200, 2e-200]}),
            ("variance", {"returns": [1e-161, 2e-161]}),
            ("covariance", {"x": [1e-200, 2e-200], "y": [1e-200, 3e-200]}),
            ("npv", {"cashflows": [1, -2, 1], "rate": 1e-240}),
            ("current_ratio", {"assets": 5e-324, "liabilities": 10}),
            ("bond_price", {"face": 5e-324, "coupon": 0, "yield_rate": 1, "periods": 2}),
        )
        for method, inputs in cases:
            with self.subTest(method=method, inputs=inputs):
                result = solve(method, inputs)
                self.assertEqual(result.status, "outside-domain")
                self.assertIsNone(result.value)
                self.assertTrue(any("resolution" in c.error for c in result.calculations))

    def test_real_zero_and_resolvable_tiny_values_are_preserved(self):
        tiny = math.ulp(0.0)
        self.assertEqual(solve("npv", {"cashflows": [tiny, -tiny], "rate": 0}).value, 0.0)
        self.assertEqual(solve("current_ratio", {"assets": tiny, "liabilities": 1}).value, tiny)
        self.assertEqual(solve("variance", {"returns": [tiny, tiny]}).value, 0.0)
        sampled = solve("variance", {"returns": [0.0, 1e-150]})
        self.assertEqual(sampled.value, float(Fraction(1e-150) ** 2 / 2))

    def test_absolute_tolerance_alone_cannot_certify_the_wrong_intercept(self):
        x, y = (0.1, 0.2, 0.3), (0.3, 0.6, 0.9)
        u, v = tuple(map(Fraction, x)), tuple(map(Fraction, y))
        # Normal equations computed independently from raw sums.
        xx = sum(a * a for a in u)
        xy = sum(a * b for a, b in zip(u, v, strict=True))
        intercept = (xx * sum(v) - xy * sum(u)) / (len(u) * xx - sum(u) ** 2)
        result = solve("regression_intercept", {"x": x, "y": y})
        self.assertEqual(result.calculations[1].value, float(intercept))
        self.assertEqual(result.status, "disagreement")
        self.assertIsNone(result.value)

    def test_resolve_small_option_payoffs_and_withhold_truncated_tails(self):
        terms = {"spot": 100.0, "strike": 100.0, "rate": 0.0, "time": 1.0, "volatility": 1e-21}
        # The cubic correction to this limit is negligible at binary64 precision.
        predicted = terms["spot"] * terms["volatility"] / math.sqrt(math.tau)
        result = solve("call_price", terms)
        self.assertEqual(result.status, "solved")
        for run in result.calculations:
            assert run.value is not None
            self.assertTrue(math.isclose(run.value, predicted, rel_tol=1e-9))
        terms.update(volatility=0.0, rate=1e-21)
        with localcontext() as ctx:
            ctx.prec = 100
            discounted = Decimal(100) * (-Decimal.from_float(terms["rate"])).exp()
            target = float(Decimal(100) - discounted)
        self.assertEqual(solve("call_price", terms).value, target)
        terms.update(volatility=0.01, rate=0.0, strike=200.0)
        self.assertEqual(solve("call_price", terms).status, "outside-domain")

    def test_discounting_against_exact_fractions(self):
        for cashflows in ((-100, 60, 60), (7,), (-99, 0, 0, 120), (5, -4, 3, -2, 1)):
            for rate in (Fraction(-1, 10), Fraction(1, 20), Fraction(0), Fraction(1, 4)):
                exact = sum(Fraction(v) / (1 + rate) ** i for i, v in enumerate(cashflows))
                for style in ("direct", "reference"):
                    result = compute(
                        "npv", {"cashflows": cashflows, "rate": float(rate)}, implementation=style
                    )
                    self.assertAlmostEqual(result, float(exact), places=10)
        with localcontext() as ctx:
            ctx.prec = 3
            ctx.traps[FloatOperation] = True
            self.assertEqual(
                solve("npv", {"cashflows": [-10, 2, 12], "rate": 0.3}).status, "solved"
            )

    def test_bond_sensitivities_match_finite_differences(self):
        inputs = {"face": 1000, "periods": 6, "coupon": 0.037, "yield_rate": 0.05}
        h = 0.0001
        price = compute("bond_price", inputs)
        upper = compute("bond_price", {**inputs, "yield_rate": 0.05 + h})
        lower = compute("bond_price", {**inputs, "yield_rate": 0.05 - h})
        self.assertAlmostEqual(
            compute("duration", inputs), (lower - upper) / (2 * h * price), delta=1e-6
        )
        self.assertAlmostEqual(
            compute("convexity", inputs), (lower + upper - 2 * price) / (h * h * price), delta=1e-5
        )

    def test_compares_with_statistics_and_constrained_grid(self):
        rng = Random(112)
        for _ in range(5):
            x = [rng.uniform(-0.08, 0.15) for _ in range(11)]
            y = [rng.uniform(-0.05, 0.1) for _ in range(11)]
            data = {"x": x, "y": y}
            self.assertAlmostEqual(compute("mean", {"returns": x}), statistics.mean(x))
            self.assertAlmostEqual(compute("variance", {"returns": y}), statistics.variance(y))
            slope, intercept = statistics.linear_regression(x, y)
            for key, expected in (
                ("regression_slope", slope),
                ("regression_intercept", intercept),
                ("covariance", statistics.covariance(x, y)),
            ):
                result = solve(key, data)
                self.assertEqual(result.status, "solved")
                assert result.value is not None
                self.assertAlmostEqual(result.value, expected)
            w = compute("min_variance_weight", data)
            best = compute("portfolio_variance", {**data, "weight": w})
            self.assertTrue(0 <= w <= 1)
            for i in range(41):
                mix = [(i * a + (40 - i) * b) / 40 for a, b in zip(x, y, strict=True)]
                self.assertGreaterEqual(statistics.variance(mix) + 1e-15, best)
        self.assertEqual(compute("min_variance_weight", {"x": [1, 2, 3], "y": [2, 4, 6]}), 1.0)
        self.assertEqual(compute("min_variance_weight", {"y": [1, 2, 3], "x": [2, 4, 6]}), 0.0)

    @unittest.skipUnless(find_spec("numpy"), "Optional independent array comparison")
    def test_numpy_reference(self):
        import numpy as np

        x = [-0.03, 0.05, 0.03, -0.04, 0.01]
        y = [0.01, 0.08, -0.02, -0.01, 0.03]
        matrix = np.cov(x, y, ddof=1)
        self.assertAlmostEqual(compute("covariance", {"x": x, "y": y}), float(matrix[0, 1]))
        w = np.array([0.3, 0.7])
        self.assertAlmostEqual(
            compute("portfolio_variance", {"x": x, "y": y, "weight": 0.3}), float(w @ matrix @ w)
        )

    def test_empirical_tail_convention_ties_and_gains(self):
        series = (-0.10, -0.04, 0, 0.02, 0.08)
        for level, q, es in ((0.7, 0.04, 0.08), (0.8, 0.04, 0.10), (0.81, 0.1, 0.1)):
            for mode in ("direct", "reference"):
                values = {"returns": series, "confidence": level}
                self.assertAlmostEqual(compute("value_at_risk", values, implementation=mode), q)
                self.assertAlmostEqual(
                    compute("expected_shortfall", values, implementation=mode), es
                )
        for key in ("value_at_risk", "expected_shortfall"):
            self.assertAlmostEqual(compute(key, {"returns": [0.01] * 4, "confidence": 0.9}), -0.01)

    def test_option_independent_integral_and_bounds(self):
        for spot, time, rate, volatility in (
            (105.0, 0, 0.1, 0.2),
            (90.0, 1, -0.01, 0),
            (110.0, 2, 0.05, 0.4),
            (85.0, 0.25, -0.05, 0.2),
            (105.0, 4, 0.02, 0.5),
        ):
            values = {
                "spot": spot,
                "strike": 100,
                "time": time,
                "rate": rate,
                "volatility": volatility,
            }
            analytic = compute("call_price", values)
            integral = compute("call_price", values, implementation="reference")
            self.assertAlmostEqual(analytic, integral, delta=1e-7)
            self.assertGreaterEqual(analytic + 1e-10, max(0.0, spot - 100 * math.exp(-rate * time)))
            self.assertLessEqual(analytic, spot)

    def test_reject_invalid_domains_bounds_and_types(self):
        bond = {"face": 100, "coupon": 0.03, "periods": 2, "yield_rate": 0.1}
        bad: list[tuple[str, dict[str, object]]] = [
            ("npv", {"cashflows": [1, 2], "rate": -1}),
            ("npv", {"cashflows": [1] * 256, "rate": -0.99}),
            ("current_ratio", {"assets": 1, "liabilities": 0}),
            ("current_ratio", {"assets": 1, "liabilities": 1e-310}),
            ("variance", {"returns": [1]}),
            ("covariance", {"x": [1, 2], "y": [1]}),
            ("portfolio_variance", {"x": [1, 2], "y": [3, 5], "weight": 1.5}),
            ("min_variance_weight", {"x": [1, 2], "y": [3, 4]}),
            ("regression_slope", {"x": [1, 1], "y": [3, 4]}),
            ("value_at_risk", {"returns": [0], "confidence": 1}),
            ("expected_shortfall", {"returns": [0], "confidence": 1e-100}),
            ("call_price", {"spot": -1, "strike": 2, "rate": 0.1, "time": 1, "volatility": 0.1}),
            ("duration", {**bond, "periods": 0.5}),
            ("convexity", {**bond, "periods": 257}),
            ("bond_price", {**bond, "face": 0}),
        ]
        invalid: object
        for invalid in (True, math.inf, -math.inf, math.nan, 10**500, "1", None, {}):
            bad.append(("npv", {"cashflows": [1], "rate": invalid}))
        for series in ((), [0] * 257, [True], [math.nan], [[1]], 1):
            bad.append(("mean", {"returns": series}))
        for index, (key, data) in enumerate(bad):
            for routine_name in ("direct", "reference"):
                with (
                    self.subTest(index=index, key=key, mode=routine_name),
                    self.assertRaises(ValueError),
                ):
                    compute(key, data, implementation=routine_name)
