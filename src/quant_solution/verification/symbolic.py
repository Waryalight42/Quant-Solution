"""Optional fixed-constructor translation for the resource-limited worker only.

The caller checks the original domain and units *before* symbolic cancellation.
Never substitute text into an expression interpreter.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from .math import MAX_VARIABLES, FormulaError, Node, _metadata, parse

_ASSUMPTIONS = {
    "real": "real",
    "integer": "integer",
    "positive": "positive",
    "nonnegative": "nonnegative",
    "nonzero": "nonzero",
    "negative": "negative",
    "probability": "nonnegative",
}


def verify(*, left: str, right: str, assumptions: dict[str, str]) -> dict[str, str]:
    """Worker entry point. Compare values, without inferring equality of domains."""
    import sympy as sp

    first, second = parse(left), parse(right)
    names = tuple(sorted(set(first.variables + second.variables)))
    if len(names) > MAX_VARIABLES:
        raise FormulaError("variable limit")
    declared = _metadata(names, assumptions)
    symbols = {
        name: sp.Symbol(name, **{_ASSUMPTIONS[kind]: True}) for name, kind in declared.items()
    }

    def translate(node: Node, env: dict[str, Any]) -> Any:
        op = node.op
        if op == "number":
            value = Fraction(node.value)
            return sp.Rational(value.numerator, value.denominator)
        if op == "pi":
            return sp.pi
        if op == "name":
            return env[node.value]
        if op == "integral":
            source, var, lo, hi = node.args
            variable = sp.Dummy(real=True)
            body = translate(source, {var.value: variable})
            primitive = sp.Poly(body, variable).integrate()
            return primitive.eval(translate(hi, env)) - primitive.eval(translate(lo, env))
        args = tuple(translate(a, env) for a in node.args)
        a = args[0]
        if op == "diff":
            return sp.diff(a, args[1])
        if op == "neg":
            return -a
        if op == "+":
            return a + args[1]
        if op == "-":
            return a - args[1]
        if op == "*":
            return a * args[1]
        if op == "/":
            return a / args[1]
        if op == "^":
            return a ** int(node.value)
        if op in {"sqrt", "abs", "log", "exp"}:
            return {"sqrt": sp.sqrt, "abs": sp.Abs, "log": sp.log, "exp": sp.exp}[op](a)
        if op in {"mean", "var", "svar", "sd"}:
            n = len(args)
            average = sp.Add(*args) / n
            if op == "mean":
                return average
            # Raw moments cross-check the core's centered deviations.
            variance = sp.Add(*(item**2 for item in args)) / n - average**2
            if op == "svar":
                return variance * n / (n - 1)
            return sp.sqrt(variance) if op == "sd" else variance
        if op == "prob":
            return a
        if op == "binom":
            n, k, p = args
            return sp.binomial(n, k) * p**k * (1 - p) ** (n - k)
        if op == "bps":
            return a / 10_000
        if op in {"pv", "fv"}:
            cash, rate, count = args
            return cash * (1 + rate) ** (-count if op == "pv" else count)
        if op in {"det2", "solve2x", "solve2y"}:
            matrix = sp.Matrix(2, 2, args[:4])
            if op == "det2":
                return matrix.det()
            solution = matrix.inv() * sp.Matrix(args[4:])
            return solution[0 if op == "solve2x" else 1]
        raise FormulaError("unsupported symbolic operation")

    x, y = translate(first.tree, symbols), translate(second.tree, symbols)
    if x == y:
        status, method = "match", "SymPy canonical forms"
    elif sp.cancel(x - y) == sp.S.Zero:
        status, method = "match", "SymPy rational cancellation"
    else:
        status, method = "inconclusive", "nonzero or unreduced residual"
    return {"status": status, "method": method, "version": sp.__version__}
