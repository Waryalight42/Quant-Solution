"""Self-contained formula fixtures. The optional checks use a local worker."""

import json
import unittest
from dataclasses import asdict
from decimal import Decimal, localcontext
from fractions import Fraction
from importlib.util import find_spec
from unittest.mock import patch

from quant_solution.infrastructure.isolated import WorkerError
from quant_solution.verification.math import FormulaError, compare, parse

REAL = {"x": "real"}


class SyntaxTests(unittest.TestCase):
    def test_source_tree_explicit_signs_and_notation(self):
        raw = r"−\frac{x²}{.5} × 5%"
        reading = parse(raw)
        self.assertEqual(reading.status, "parsed")
        self.assertEqual(reading.raw, raw)
        self.assertEqual(reading.variables, ("x",))
        self.assertEqual(reading.tree.op, "*")
        self.assertEqual(reading.tree.args[0].op, "neg")
        self.assertEqual(reading.normalized, "((-((x^2)/.5))*(5/100))")
        self.assertIn("² -> ^2", reading.transformations)
        self.assertIn("% -> divide literal by 100", reading.transformations)
        self.assertEqual(parse("s_2").variables, ("s_2",))

    def test_precedence_and_script_reconstruction(self):
        for text, correct in [
            ("-2^2", "-4"),
            ("(-2)^2", "4"),
            ("2⁻³", "1/8"),
            ("-2**(-3)", "-1/8"),
            ("1 + 2 × 3^2 ÷ 9", "3"),
            ("1/2/3", "1/6"),
            ("4−1−2", "1"),
            ("1e−4", "0.0001"),
            ("√(4) + 2·3", "8"),
            (r"\sqrt{4^{2}}", "4"),
            ("−12.5%", "-1/8"),
            ("2^+2", "4"),
            ("-.5²", "-1/4"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(compare(text, correct).status, "consistent")
        self.assertEqual(parse("π*r²").normalized, "(pi*(r^2))")

    def test_no_guessing_or_interpreting_source_as_code(self):
        for raw in (
            "",
            " ",
            "1+",
            "1..2",
            "2x",
            "x y",
            "2(3)",
            "√x",
            "x=3",
            "a:b",
            "foo(1)",
            "f(x)",
            "1%2",
            "x%",
            "x^2^2",
            "x^0.5",
            "5^x",
            "NaN",
            "Infinity",
            r"\input{file}",
            "x.a",
            "x[0]",
            "x\n+1",
            "x\t-1",
            "x\u202e1",
            "__import__('os')",
            "lambda: 1",
            "1;foo()",
            "[1,2]",
            "1//2",
            "log(1,2)",
            "svar(1)",
            "diff(1/x,x)",
            "diff(log(x),x)",
            "integral(x,x,0,n)",
            "diff(y,x)",
            "binom(1,2,.5)",
            "fv(1,.1,1.5)",
            "fv(1,.1,integral(x,x,0,2))",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(FormulaError):
                    parse(raw)
                self.assertEqual(compare(raw, "1").status, "review")

    def test_limits_apply_before_optional_worker(self):
        inputs = (
            "(" * 21 + "1" + ")" * 21,
            "-" * 21 + "1",
            "2^17",
            "(2^8)^5",
            "2^-17",
            "1e31",
            "1e-31",
            "2" * 25,
            "z" * 25,
            " " * 512 + "1",
            "1+" * 65 + "1",
            "+".join("abcdefghi"),
            "var(" * 10 + "0" + ",1)" * 10,
            "diff(x^12*x^6,x)",
            "integral(x^16*x,x,0,1)",
            "1e30^16",
        )
        with patch("quant_solution.verification.math.run") as worker:
            for raw in inputs:
                with self.subTest(raw=raw):
                    self.assertIn(compare(raw, "1", symbolic=True).status, {"review", "unresolved"})
            worker.assert_not_called()


class AlgebraTests(unittest.TestCase):
    def test_division_decimal_counterexample_and_sign(self):
        report = compare("x/0", "x/0.5", assumptions=REAL)
        self.assertEqual(report.status, "unresolved")
        self.assertIn("left: division by zero", report.samples[0].issues)
        self.assertIn("0 != 0", report.requirements)
        self.assertEqual(compare("x/0.5", "2*x", assumptions=REAL).status, "numerical")
        for a, b in (("0.015", "0.15"), ("5%", "5"), ("−2", "2"), ("1e-30", "0"), ("3^2", "3*2")):
            with self.subTest(a=a):
                result = compare(a, b)
                self.assertEqual(result.status, "contradiction")
                assert result.counterexample is not None
                self.assertEqual(result.counterexample.basis, "rational")
                self.assertNotEqual(result.counterexample.left, result.counterexample.right)

    def test_guard_before_simplification(self):
        with patch("quant_solution.verification.math.run") as worker:
            for a, b, domains in (
                ("x/x", "1", REAL),
                ("x^0", "1", REAL),
                ("0^0", "1", {}),
                ("0^-1", "0", {}),
                ("log(0)", "0", {}),
                ("sqrt(-1)", "0", {}),
                ("1/0", "1/0", {}),
                ("sqrt(x)^2", "x", REAL),
                ("(x^2-1)/(x-1)", "x+1", REAL),
            ):
                with self.subTest(a=a):
                    result = compare(a, b, assumptions=domains, symbolic=True)
                    self.assertEqual(result.status, "unresolved")
                    self.assertIsNone(result.symbolic)
            # The pole lies beyond the deterministic samples.
            result = compare("(x-13)/(x-13)", "1", assumptions=REAL, symbolic=True)
            self.assertEqual(result.status, "review")
            self.assertIn("(x-13) != 0", result.reasons)
            worker.assert_not_called()
        self.assertEqual(compare("x/x", "1", assumptions={"x": "nonzero"}).status, "numerical")
        self.assertEqual(compare("1/(1+x^2)", "1/(1+x^2)", assumptions=REAL).status, "consistent")

    def test_assumptions_change_counterexample(self):
        for domains in (
            None,
            {},
            {"x": "complex"},
            {"y": "positive"},
            {"x": "positive", "y": "real"},
        ):
            with self.subTest(domains=domains):
                self.assertEqual(
                    compare("sqrt(x^2)", "x", assumptions=domains).status, "unresolved"
                )
        result = compare("sqrt(x^2)", "x", assumptions=REAL)
        self.assertEqual(result.status, "contradiction")
        assert result.counterexample is not None
        self.assertEqual(result.counterexample.point, {"x": "-1"})
        self.assertEqual((result.counterexample.left, result.counterexample.right), ("1", "-1"))
        self.assertEqual(
            compare("sqrt(x^2)", "x", assumptions={"x": "nonnegative"}).status, "numerical"
        )
        self.assertEqual(compare("sqrt(x^2)", "abs(x)", assumptions=REAL).status, "numerical")
        self.assertEqual(
            compare("exp(log(x))", "x", assumptions={"x": "positive"}).status, "numerical"
        )

    def test_deterministic_points_and_nonlinked_coordinates(self):
        first = compare("x+y", "y+x", assumptions={"x": "integer", "y": "real"})
        second = compare("x+y", "y+x", assumptions={"y": "real", "x": "integer"})
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(asdict(first)), json.dumps(asdict(second)))
        self.assertTrue(all(Fraction(s.point["x"]).denominator == 1 for s in first.samples))
        self.assertEqual(
            compare("x+y", "2*x", assumptions={"x": "real", "y": "real"}).status, "contradiction"
        )
        aliased = compare("a+b+c+d", "e+b+c+d", assumptions={k: "probability" for k in "abcde"})
        self.assertEqual(aliased.status, "contradiction")
        self.assertLessEqual(len(aliased.samples), 30)

    def test_approximation_and_precision_budget(self):
        with localcontext() as context:
            context.prec = 4
            result = compare("sqrt(2)^2", "2")
            self.assertEqual(context.prec, 4)
        self.assertEqual(result.status, "numerical")
        self.assertEqual(result.samples[0].basis, "decimal-34-68")
        self.assertEqual(compare("sqrt(2)", "1.4").status, "contradiction")
        self.assertEqual(compare("pi", "3.14").status, "contradiction")
        for raw in ("exp(1e-30)-1", "sqrt(1+(1e-30)^3)-1", "log(1+(1e-30)^3)", "exp(101)"):
            with self.subTest(raw=raw):
                result = compare(raw, "0")
                self.assertEqual(result.status, "review")
                self.assertEqual(result.samples[0].result, "unstable")

    def test_explicit_unit_declarations(self):
        pair = {"x": "real", "y": "positive"}
        units = {"x": "USD", "y": "year"}
        for a, b in (("x", "y"), ("x+y", "x"), ("x/y", "x*y"), ("log(y)", "x"), ("fv(x,y,2)", "x")):
            with self.subTest(a=a):
                result = compare(a, b, assumptions=pair, units=units)
                self.assertEqual(result.status, "contradiction")
                self.assertFalse(result.samples)
        self.assertEqual(compare("x/y*y", "x", assumptions=pair, units=units).status, "numerical")
        self.assertEqual(
            compare("diff(x^2,x)", "2*x", assumptions=REAL, units={"x": "USD"}).status, "numerical"
        )
        self.assertEqual(
            compare("sqrt(x^2)", "abs(x)", assumptions=REAL, units={"x": "USD/year"}).status,
            "numerical",
        )
        for invalid in ({}, {"x": "%"}, {"x": "USD//s"}, {"x": "/USD"}, {"x": "1" + "a" * 64}):
            with self.subTest(units=invalid):
                self.assertEqual(
                    compare("x", "x", assumptions=REAL, units=invalid).status, "unresolved"
                )
        self.assertEqual(
            compare("sqrt(x)", "x", assumptions=REAL, units={"x": "m"}).status, "unresolved"
        )


class AppliedTests(unittest.TestCase):
    def test_power_rule_and_reversed_integrals(self):
        for n in range(1, 17):
            with self.subTest(n=n):
                derivative = f"{n}*x^{n - 1}" if n > 1 else "1"
                result = compare(f"diff(x^{n},x)", derivative, assumptions=REAL)
                self.assertEqual(result.status, "numerical")
                self.assertEqual(
                    compare(f"integral(x^{n},x,1,0)", f"-1/{n + 1}").status, "consistent"
                )
        self.assertEqual(compare("diff((x-3)^2/2,x)", "x-3", assumptions=REAL).status, "numerical")
        self.assertEqual(compare("integral(3*x^2-2*x+1,x,-1,2)", "9").status, "consistent")
        self.assertEqual(
            compare("integral(x,x,0,1)+x", "x+.5", assumptions=REAL).status, "numerical"
        )

    def test_statistics_by_independent_pairwise_distances(self):
        for sample in ((1, 2, 3), (-5, 1, 1, 7), (8, 8, 8), (10**18, 10**18 + 1, 10**18 + 2)):
            n = len(sample)
            text = ",".join(map(str, sample))
            distances = sum((x - y) ** 2 for i, x in enumerate(sample) for y in sample[:i])
            for function, answer in (
                ("mean", Fraction(sum(sample), n)),
                ("var", Fraction(distances, n * n)),
                ("svar", Fraction(distances, n * (n - 1))),
            ):
                with self.subTest(sample=sample, function=function):
                    self.assertEqual(
                        compare(f"{function}({text})", str(answer)).status, "consistent"
                    )
        self.assertEqual(compare("sd(2,4,4,4,5,5,7,9)", "2").status, "consistent")
        self.assertEqual(compare("var(1,2,3)", "svar(1,2,3)").status, "contradiction")

    def test_normalized_binomial_probabilities_and_endpoints(self):
        for n in range(5):
            for p in ("0", "1", "0.25"):
                text = "+".join(f"binom({n},{k},{p})" for k in range(n + 1))
                with self.subTest(n=n, p=p):
                    self.assertEqual(compare(text, "1").status, "consistent")
        self.assertEqual(compare("binom(4,2,50%)", "3/8").status, "consistent")
        for raw in ("prob(-.1)", "prob(1.001)", "binom(0,0,2)", "binom(3,0,-.2)"):
            with self.subTest(raw=raw):
                self.assertEqual(compare(raw, "1").status, "unresolved")
        self.assertEqual(
            compare("prob(x)", "x", assumptions={"x": "probability"}).status, "numerical"
        )

    def test_constant_period_rates_by_independent_cash_rollforward(self):
        cash = Decimal(80)
        for n in range(9):
            with self.subTest(n=n):
                self.assertEqual(compare(f"fv(80,5%,{n})", str(cash)).status, "consistent")
                self.assertEqual(compare(f"pv({cash},bps(500),{n})", "80").status, "consistent")
            cash *= Decimal("1.05")
        self.assertEqual(compare("pv(105,.05,1)", "100").status, "consistent")
        self.assertEqual(compare("pv(105,5,1)", "100").status, "contradiction")
        self.assertEqual(compare("fv(100,-5%,1)", "95").status, "consistent")
        self.assertEqual(compare("fv(100,-100%,0)", "100").status, "unresolved")
        self.assertEqual(compare("bps(25)", "0.25%").status, "consistent")

    def test_matrix_solution_reconstructed_from_known_vectors(self):
        for a, b, c, d in [(1, 1, 1, -1), (3, 2, -4, 2), (0, 2, 3, 0), (1, 5, -3, -6)]:
            for x, y in [(-3, 2), (0, 0), (4, -1)]:
                e, f = a * x + b * y, c * x + d * y
                inputs = f"{a},{b},{c},{d},{e},{f}"
                with self.subTest(inputs=inputs):
                    self.assertEqual(compare(f"solve2x({inputs})", str(x)).status, "consistent")
                    self.assertEqual(compare(f"solve2y({inputs})", str(y)).status, "consistent")
        self.assertEqual(compare("det2(1,2,2,4)", "0").status, "consistent")
        for f in (2, 3):
            result = compare(f"solve2x(1,2,2,4,1,{f})", "1")
            self.assertEqual(result.status, "unresolved")
            self.assertIn("left: division by zero", result.samples[0].issues)


class OptionalWorkerTests(unittest.TestCase):
    @patch("quant_solution.verification.math.run", side_effect=WorkerError("unavailable"))
    def test_no_implicit_backend_and_explicit_unavailability(self, worker):
        self.assertEqual(compare("1/2", ".5").status, "consistent")
        self.assertEqual(compare("5", "6", symbolic=True).status, "contradiction")
        worker.assert_not_called()
        result = compare("1/2", ".5", symbolic=True)
        self.assertEqual(result.status, "review")
        self.assertEqual(result.samples[0].result, "exact")
        assert result.symbolic is not None
        self.assertEqual(result.symbolic.status, "unavailable")
        worker.assert_called_once_with(
            "symbolic",
            {"left": "1/2", "right": ".5", "assumptions": {}},
            b"",
            timeout=6,
            memory_mb=384,
        )

    @patch("quant_solution.verification.math.run", return_value={"status": "match"})
    def test_incomplete_worker_response_is_not_a_confirmation(self, worker):
        result = compare("1+1", "2", symbolic=True)
        self.assertEqual(result.status, "review")
        self.assertEqual(result.samples[0].result, "exact")
        worker.assert_called_once()

    @unittest.skipUnless(find_spec("sympy"), "math extra absent")
    def test_isolated_symbolic_crosschecks(self):
        for a, b, domains in (
            ("(x+1)^2", "x^2+2*x+1", REAL),
            ("sqrt(x^2)", "x", {"x": "nonnegative"}),
            ("diff(2*x^3,x)+integral(x,x,0,2)", "6*x^2+2", REAL),
            ("solve2x(1,1,1,-1,7,3)+var(1,2,3)", "5+2/3", {}),
        ):
            with self.subTest(a=a):
                result = compare(a, b, assumptions=domains, symbolic=True)
                self.assertEqual(result.status, "symbolic", result.symbolic)
                assert result.symbolic is not None
                self.assertEqual(result.symbolic.status, "match")
                self.assertEqual(result.symbolic.version, "1.14.0")

    @unittest.skipUnless(find_spec("sympy"), "math extra absent")
    def test_finite_samples_do_not_establish_identity(self):
        # This nonzero polynomial vanishes on every probability probe.
        expression = "x*(x-1)*(2*x-1)*(3*x-1)"
        domains = {"x": "probability"}
        self.assertEqual(compare(expression, "0", assumptions=domains).status, "numerical")
        result = compare(expression, "0", assumptions=domains, symbolic=True)
        self.assertEqual(result.status, "review")
        assert result.symbolic is not None
        self.assertEqual(result.symbolic.status, "inconclusive")
