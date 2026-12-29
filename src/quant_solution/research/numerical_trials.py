"""Offline comparisons on authored examples, with explicit unit and date conventions."""

from __future__ import annotations

import json
import math
import os
import random
import subprocess
import sys
import warnings
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from importlib.metadata import PackageNotFoundError, version
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

# The external profile is intentionally separate from the application's lock.
_PINS = {
    "numpy": "2.6.0",
    "numpy-financial": "1.1.0",
    "pandas": "3.1.2",
    "scipy": "1.18.1",
    "statsmodels": "0.15.0",
    "QuantLib": "1.44.1",
    "financetoolkit": "2.4.6",
}
_ATOL = 1e-10
_RTOL = 1e-8
_ANCHOR = "2027-01-15"


@dataclass(frozen=True)
class _Case:
    name: str
    method: str
    values: dict
    unit: str
    expected: float


def _cdf(z: Decimal) -> Decimal:
    # Integrate the normal density's power series from zero. Only used inside
    # the 80-digit reference calculation on these small, fixed arguments.
    if abs(z) > 8:
        raise ValueError("Outside the reference series window")
    pi = Decimal("3.141592653589793238462643383279502884197169399375105820974944592307816406286")
    total = term = z
    for k in range(1, 256):
        term *= -z * z / (2 * k)
        total += term / (2 * k + 1)
        if abs(term) < Decimal("1e-64"):
            return Decimal("0.5") + total / (2 * pi).sqrt()
    raise ValueError("Reference did not converge")


def _call(terms: dict) -> float:
    with localcontext(Context(prec=80)):
        spot, strike, rate, years, sigma = (
            Decimal.from_float(float(terms[k]))
            for k in ("spot", "strike", "rate", "time", "volatility")
        )
        discounted = strike * (-rate * years).exp()
        width = sigma * years.sqrt()
        if width == 0:
            return float(max(Decimal(0), spot - discounted))
        boundary = (discounted / spot).ln() / width + width / 2
        return float(spot * _cdf(width - boundary) - discounted * _cdf(-boundary))


def _scatter(a: tuple[Fraction, ...], b: tuple[Fraction, ...]) -> Fraction:
    # Pairwise differences remove the need to estimate the mean first.
    n = len(a)
    return sum(
        ((a[i] - a[j]) * (b[i] - b[j]) for i, j in combinations(range(n), 2)), Fraction()
    ) / (n * (n - 1))


def _cases() -> tuple[_Case, ...]:
    cases: list[_Case] = []
    for label, flows, rate in (
        ("mixed", (-420, 90, 105, 320), 0.045),
        ("negative", (-12, 7, 9), -0.035),
        ("today", (45,), 0.12),
        ("cancellation", (1e12, 0.00001, -1e12), 0.0),
        ("near-zero-rate", (-1e12, 1e12), 1e-16),
    ):
        growth = 1 + Fraction(rate)
        present = sum(Fraction(v) / growth**i for i, v in enumerate(flows))
        cases.append(
            _Case(label, "npv", {"cashflows": flows, "rate": rate}, "amount", float(present))
        )

    for label, face, coupon, rate, periods in (
        ("zero-coupon", 500, 0.0, -0.01, 2),
        ("par", 1000, 0.04, 0.04, 8),
        ("zero-yield", 1000, 0.04, 0.0, 8),
        ("premium", 100, 0.08, 0.03, 12),
    ):
        bond = {"face": face, "coupon": coupon, "yield_rate": rate, "periods": periods}
        growth = 1 + Fraction(rate)
        payments = [face * Fraction(coupon)] * periods
        payments[-1] += face

        # Exact rational sensitivity from price evaluations at a tiny symmetric bump.
        def price(g, stream=payments):
            return sum(p / g**i for i, p in enumerate(stream, 1))

        h = Fraction(1, 10**14)
        base, low, high = price(growth), price(growth - h), price(growth + h)
        for key, unit, result in (
            ("bond_price", "amount", base),
            ("duration", "periods", (low - high) / (2 * h * base)),
            ("convexity", "periods squared", (low + high - 2 * base) / (h * h * base)),
        ):
            cases.append(_Case(f"{label}-{key}", key, bond, unit, float(result)))

    series = (-0.0625, 0.0, 0.03125, 0.09375, -0.03125)
    peer = (0.02, -0.015, 0.01, -0.005, 0.025)
    for label, sample in (
        ("ordinary", series),
        ("offset", tuple(1e11 + i / 65536 for i in range(4))),
        ("constant", (0.0625,) * 3),
    ):
        r = tuple(map(Fraction, sample))
        cases.append(
            _Case(label + "-mean", "mean", {"returns": sample}, "return", float(sum(r) / len(r)))
        )
        cases.append(
            _Case(
                label + "-variance",
                "variance",
                {"returns": sample},
                "return squared",
                float(_scatter(r, r)),
            )
        )

    for label, left, right in (
        ("ordinary", series, peer),
        ("edge", (0.0, 0.02, 0.06), (0.0, 0.04, 0.12)),
    ):
        x, y = tuple(map(Fraction, left)), tuple(map(Fraction, right))
        a, b, c = _scatter(x, x), _scatter(y, y), _scatter(x, y)
        slope = c / a
        interior = (b - c) / (a + b - 2 * c)
        params = {"x": left, "y": right}
        mix = tuple((u + 3 * v) / 4 for u, v in zip(x, y, strict=True))
        for key, unit, result in (
            ("covariance", "return squared", c),
            ("regression_slope", "ratio", slope),
            ("regression_intercept", "return", (sum(y) - slope * sum(x)) / len(x)),
            ("min_variance_weight", "fraction", min(Fraction(1), max(Fraction(0), interior))),
            ("portfolio_variance", "return squared", _scatter(mix, mix)),
        ):
            inputs = {**params, "weight": 0.25} if key == "portfolio_variance" else params
            cases.append(_Case(f"{label}-{key}", key, inputs, unit, float(result)))

    for label, sample, level, quantile, shortfall in (
        ("fractional", (-0.10, -0.04, 0.03, 0.06, 0.08), 0.70, 0.04, 0.08),
        ("integer", (-0.10, -0.04, 0.03, 0.06, 0.08), 0.80, 0.04, 0.10),
        ("ties", (-0.12, -0.03, -0.03, 0.01), 0.50, 0.03, 0.075),
        ("all-gains", (0.01, 0.02, 0.03, 0.04), 0.75, -0.02, -0.01),
        ("cutoff", tuple(-i / 100 for i in range(1, 101)), 0.57, 0.57, 0.79),
    ):
        for key, expected in (("value_at_risk", quantile), ("expected_shortfall", shortfall)):
            cases.append(
                _Case(
                    f"{label}-{key}",
                    key,
                    {"returns": sample, "confidence": level},
                    "loss fraction",
                    expected,
                )
            )

    for label, spot, strike, rate, years, sigma in (
        ("central-call", 102, 99, 0.025, 1.5, 0.22),
        ("negative-rate", 96, 101, -0.015, 0.5, 0.28),
        ("expiry", 123, 103, 0.03, 0.0, 0.2),
        ("zero-volatility", 105, 100, 0.015, 0.75, 0.0),
        ("near-expiry", 100, 100, 0.0, 1 / 365, 0.12),
    ):
        option = {"spot": spot, "strike": strike, "rate": rate, "time": years, "volatility": sigma}
        cases.append(_Case(label, "call_price", option, "amount", _call(option)))
    for label, assets, liabilities in (("balances", 54, 36), ("zero-assets", 0, 42)):
        cases.append(
            _Case(
                label,
                "current_ratio",
                {"assets": assets, "liabilities": liabilities},
                "ratio",
                float(Fraction(assets, liabilities)),
            )
        )
    return tuple(cases)


def _record(value: float, expected: float) -> dict:
    value = float(value)
    if not math.isfinite(value):
        return {"value": None, "passed": False, "error": "non-finite"}
    error = abs(value - expected)
    return {
        "value": value,
        "absolute_error": error,
        "relative_error": error / abs(expected) if expected else None,
        "absolute_tolerance_only": error <= _ATOL
        and error > _RTOL * max(abs(expected), abs(value)),
        "passed": math.isclose(value, expected, abs_tol=_ATOL, rel_tol=_RTOL),
    }


def _experiment(case: _Case) -> dict:
    from quant_solution.applications.experiments import Observation, evaluate, simulate_call

    losses = tuple(-i / 100 for i in range(1, 101))
    rows = [
        Observation(
            "unit-rate",
            "value_at_risk",
            {"returns": losses, "confidence": 57},
            0.58,
            0.575,
            0.005,
            {"confidence": "percent"},
        ),
        Observation(
            "unit-basis",
            "value_at_risk",
            {"returns": losses, "confidence": 5700},
            0.58,
            0.575,
            0.005,
            {"confidence": "basis points"},
        ),
        Observation(
            "unit-gains",
            "value_at_risk",
            {"returns": tuple(i / 100 for i in range(1, 101)), "confidence": 57},
            -0.43,
            -0.435,
            0.005,
            {"confidence": "percent"},
        ),
        Observation(
            "unit-amount",
            "current_ratio",
            {"assets": 0.24, "liabilities": 120},
            0.002,
            1,
            0.01,
            {"assets": "thousands"},
        ),
        Observation(
            "no-result", "current_ratio", {"assets": 120, "liabilities": 80}, None, 1, 0.01
        ),
        Observation(
            "close-threshold",
            "current_ratio",
            {"assets": 90, "liabilities": 90},
            0.999999999,
            1,
            1e-12,
        ),
        Observation("control", "current_ratio", {"assets": 42, "liabilities": 70}, 0.6, 1, 0.01),
    ]
    truth = dict(zip((r.id for r in rows), (0.57, 0.57, -0.44, 2, 1.5, 1, 0.6), strict=True))
    result = evaluate(rows, truth, budget=len(rows), seed=1907)
    simulation = simulate_call(case.values, seed=1907, pairs=4096)
    return {
        "review": {
            item["id"]: {
                k: item[k]
                for k in (
                    "reference",
                    "recomputed",
                    "reported",
                    "proposal",
                    "material",
                    "decision_reversal",
                    "corrected",
                )
            }
            for item in result["cases"]
        },
        "material_errors": result["material_errors"],
        "reversals": result["decision_reversals"],
        "restored": result["prioritized"]["missing_restored"],
        "simulation": simulation,
        "independent_call": case.expected,
    }


def _core(cases: tuple[_Case, ...]) -> dict:
    from quant_solution.applications.methods import default_registry, solve

    units = {m.key: m.unit for m in default_registry().methods}
    if units.keys() != {case.method for case in cases}:
        raise ValueError("Numerical trial coverage changed")
    rows = {}
    for case in cases:
        result = solve(case.method, case.values)
        if case.unit != result.unit or result.method != case.method:
            raise ValueError("Method or output unit changed")
        rows[case.name] = {
            "status": result.status,
            "calculations": {
                c.implementation: _record(c.value, case.expected)
                if c.value is not None
                else {"passed": False, "value": None}
                for c in result.calculations
            },
        }
    return {
        "rows": rows,
        "experiment": _experiment(next(c for c in cases if c.name == "central-call")),
    }


def _optional(cases: tuple[_Case, ...]) -> dict:
    """Only called in the offline child, on the fixed collection."""
    if not sys.flags.isolated:
        raise RuntimeError("Use the external comparison worker")
    import numpy as np
    import numpy_financial as npf
    import pandas as pd
    import QuantLib as ql
    from financetoolkit.fixedincome.bonds import bond_model as ft_bond
    from financetoolkit.options.pricing.black_scholes_model import get_black_scholes
    from financetoolkit.ratios.liquidity_model import get_current_ratio
    from financetoolkit.risk.value_at_risk.cvar_model import get_cvar_historic
    from financetoolkit.risk.value_at_risk.var_model import get_var_historic
    from scipy.integrate import quad
    from scipy.optimize import brentq, minimize_scalar
    from scipy.stats import linregress
    from statsmodels.regression.linear_model import OLS

    day = ql.Thirty360(ql.Thirty360.BondBasis)
    start = ql.DateParser.parseISO(_ANCHOR)
    methods = {
        "bond_price": ft_bond.get_bond_price,
        "duration": ft_bond.get_modified_duration,
        "convexity": ft_bond.get_convexity,
    }
    measurements: dict[str, dict] = {}
    differences: dict[str, dict] = {}
    alternatives: dict[str, dict] = {}
    for case in cases:
        key, p = case.method, case.values
        scores = {}
        if key == "npv" or key in methods:
            if key == "npv":
                rate = p["rate"]
                flows = p["cashflows"]
                scores["numpy-financial"] = npf.npv(rate, flows)
            else:
                face, coupon, n, rate = p["face"], p["coupon"], p["periods"], p["yield_rate"]
                flows = (0.0,) + (face * coupon,) * (n - 1) + (face * (1 + coupon),)
                price = methods[key](face, coupon, n, rate, 1)
                if key == "convexity":
                    # Effective one-basis-point convexity has a different target.
                    # Reprice in rational arithmetic at that bump for this comparison.
                    step = Fraction(1, 10000)

                    def price_at(move, stream=flows, y=rate):
                        return sum(
                            Fraction(v) / (1 + Fraction(y) + move) ** i
                            for i, v in enumerate(stream)
                        )

                    center = price_at(0)
                    target = (price_at(step) + price_at(-step) - 2 * center) / (
                        step * step * center
                    )
                    differences[case.name] = {
                        "value": float(price),
                        "definition": "one-bp convexity",
                        "alternative_target": float(target),
                        "alternative_check": _record(price, float(target)),
                        "difference_from_analytic": float(price) - case.expected,
                    }
                else:
                    scores["financetoolkit"] = price
                if key == "bond_price":
                    scores["numpy-financial"] = npf.pv(rate, n, -face * coupon, -face, when="end")
            leg = [
                ql.SimpleCashFlow(value, ql.Date(15, 1, 2027 + i)) for i, value in enumerate(flows)
            ]
            discount = ql.InterestRate(rate, day, ql.Compounded, ql.Annual)
            if key == "duration":
                value = ql.CashFlows.duration(leg, discount, ql.Duration.Modified, False, start)
            elif key == "convexity":
                value = ql.CashFlows.convexity(leg, discount, False, start, start)
            else:
                value = ql.CashFlows.npv(leg, discount, True, start, start)
            scores["quantlib"] = value

        elif key in ("mean", "variance"):
            vector = np.asarray(p["returns"], dtype=np.float64)
            series = pd.Series(vector)
            scores["numpy"] = np.mean(vector) if key == "mean" else np.var(vector, ddof=1)
            scores["pandas"] = series.mean() if key == "mean" else series.var(ddof=1)
            if case.name == "offset-variance":
                alternatives["shifted-numpy-variance"] = _record(
                    np.var(vector - vector[0], ddof=1), case.expected
                )
        elif key in (
            "covariance",
            "portfolio_variance",
            "min_variance_weight",
            "regression_slope",
            "regression_intercept",
        ):
            x, y = np.asarray(p["x"]), np.asarray(p["y"])
            if key == "covariance":
                scores["numpy"] = np.cov(x, y, ddof=1)[0, 1]
                scores["pandas"] = pd.Series(x).cov(pd.Series(y), ddof=1)
            elif key == "portfolio_variance":
                weights = np.array([p["weight"], 1 - p["weight"]])
                scores["numpy"] = weights @ np.cov(x, y, ddof=1) @ weights
            elif key == "min_variance_weight":

                def objective(w, a=x, b=y):
                    return np.var(w * a + (1 - w) * b, ddof=1)

                result = minimize_scalar(
                    objective, bounds=(0, 1), method="bounded", options={"xatol": 1e-12}
                )
                if not result.success:
                    raise ArithmeticError("Constrained fit failed")
                scores["scipy"] = min((0.0, result.x, 1.0), key=objective)
                if case.name == "ordinary-min_variance_weight":
                    # Probe the first-order condition independently of the optimizer's
                    # position tolerance and compare the actual objective values.
                    def gradient(w, a=x, b=y):
                        return 2 * np.cov(b + w * (a - b), a - b, ddof=1)[0, 1]

                    root = brentq(gradient, 0.0, 1.0, xtol=1e-14)
                    alternatives["bracketed-weight"] = {
                        **_record(root, case.expected),
                        "bounded_objective_gap": float(
                            abs(objective(scores["scipy"]) - objective(case.expected))
                        ),
                    }
            else:
                design = np.column_stack((np.ones(len(x)), x))
                column = int(key == "regression_slope")
                scores["numpy"] = np.linalg.lstsq(design, y, rcond=None)[0][column]
                scores["statsmodels"] = (
                    OLS(y, design, hasconst=True, missing="raise").fit().params[column]
                )
                fit = linregress(x, y)
                scores["scipy"] = fit.slope if column else fit.intercept
        elif key in ("value_at_risk", "expected_shortfall"):
            confidence = p["confidence"]
            losses = -np.asarray(p["returns"])
            q = np.quantile(losses, confidence, method="inverted_cdf")
            alpha = float(1 - Fraction(str(confidence)))
            if key == "value_at_risk":
                scores["numpy"] = q
                alternative = -get_var_historic(pd.Series(-losses), alpha)
                definition = "linear interpolation"
            else:
                scores["numpy"] = q + np.maximum(0, losses - q).mean() / alpha
                alternative = -get_cvar_historic(pd.Series(-losses), alpha)
                definition = "whole returns at or below interpolated cutoff"
            # Independently recover the toolkit's interpolation and inclusive
            # whole-observation convention using exact rational order positions.
            ordered = sorted(Fraction(v) for v in p["returns"])
            position = (1 - Fraction(str(confidence))) * (len(ordered) - 1)
            lower_index = int(position)
            part = position - lower_index
            cutoff = ordered[lower_index] * (1 - part) + ordered[lower_index + 1] * part
            worst = [v for v in ordered if v <= cutoff]
            alternate = -cutoff if key == "value_at_risk" else -sum(worst) / len(worst)
            differences[case.name] = {
                "value": float(alternative),
                "alternative_target": float(alternate),
                "alternative_check": _record(alternative, float(alternate)),
                "definition": definition,
                "difference_from_empirical": float(alternative) - case.expected,
            }
        elif key == "call_price":
            spot, strike, rate, t, sigma = (
                p[k] for k in ("spot", "strike", "rate", "time", "volatility")
            )
            width = sigma * math.sqrt(t)
            discount = math.exp(-rate * t)
            scores["quantlib"] = ql.blackFormula(
                ql.Option.Call, strike, spot / discount, width, discount
            )
            scores["financetoolkit"] = get_black_scholes(spot, strike, rate, sigma, t)
            if width:
                lower = math.log(strike * discount / spot) / width + width / 2

                def payoff(z, w=width, s=spot, k=strike * discount):
                    return (
                        max(0, s * math.exp(-w * w / 2 + w * z) - k)
                        * math.exp(-z * z / 2)
                        / math.sqrt(math.tau)
                    )

                value, error = quad(payoff, lower, 14.0, epsabs=1e-12, epsrel=1e-12)
                if error > 1e-9:
                    raise ArithmeticError("Inconclusive integral")
                scores["scipy"] = value
        elif key == "current_ratio":
            date = pd.DatetimeIndex([_ANCHOR])
            assets = pd.Series([p["assets"]], index=date)
            liabilities = pd.Series([p["liabilities"]], index=date)
            scores["financetoolkit"] = get_current_ratio(assets, liabilities).iloc[0]
        else:
            raise ValueError("Uncovered case")
        for engine, actual in scores.items():
            measurements.setdefault(engine, {})[case.name] = _record(actual, case.expected)

    # Reproduce the same independent pairs via a vectorized terminal-price path.
    # The annual rate is continuous, volatility is annual and t is in years.
    option = next(c for c in cases if c.name == "central-call").values
    width = option["volatility"] * math.sqrt(option["time"])
    discount = math.exp(-option["rate"] * option["time"])
    rng = random.Random(1907)
    uniforms = np.array([[rng.random(), rng.random()] for _ in range(4096)])
    shocks = np.sqrt(-2 * np.log1p(-uniforms[:, 0])) * np.cos(2 * np.pi * uniforms[:, 1])
    terminal = (
        option["spot"] / discount * np.exp(-(width**2) / 2 + width * np.stack((shocks, -shocks)))
    )
    paired = discount * np.maximum(terminal - option["strike"], 0).mean(axis=0)
    mc = {
        "estimate": float(paired.mean()),
        "standard_error": float(paired.std(ddof=1) / math.sqrt(len(paired))),
    }

    # Pairwise date alignment, singular designs and invalid denominators need guards.
    first = pd.Series([12.0], index=[_ANCHOR])
    other = pd.Series([8.0], index=["2027-01-16"])
    design = np.ones((3, 2))
    singular = OLS(np.array([2.0, 3.0, 4.0]), design, hasconst=True).fit()
    controls = {
        "zero_liability_finite": bool(np.isfinite(get_current_ratio(first, first * 0).iloc[0])),
        "unaligned_date_missing": int(get_current_ratio(first, other).isna().sum()),
        "singular_rank": int(singular.model.rank),
        "singular_columns": int(design.shape[1]),
        "singular_finite": bool(np.isfinite(singular.params).all()),
        "provider_clients_imported": [
            k for k in ("yfinance", "curl_cffi", "requests") if k in sys.modules
        ],
    }
    return {
        "measurements": measurements,
        "convention_checks": differences,
        "diagnostics": alternatives,
        "simulation": mc,
        "controls": controls,
    }


def _profile() -> dict[str, str | None]:
    installed: dict[str, str | None] = {}
    for dist in _PINS:
        try:
            installed[dist] = version(dist)
        except PackageNotFoundError:
            installed[dist] = None
    return installed


def _child() -> None:
    from quant_solution.infrastructure._worker import _cap, _offline

    _cap(640)
    sys.addaudithook(_offline)
    if not sys.flags.isolated or _profile() != _PINS:
        raise RuntimeError("Use the pinned trial environment")
    start = perf_counter_ns()
    with (
        open(os.devnull, "w") as sink,
        redirect_stdout(sink),
        warnings.catch_warnings(record=True) as messages,
    ):
        report = _optional(_cases())
        report["warning_classes"] = dict(Counter(w.category.__name__ for w in messages))
        report["worker_ms"] = (perf_counter_ns() - start) / 1_000_000
        output = json.dumps(report, allow_nan=False).encode()
    if len(output) > 128 * 1024:
        raise RuntimeError("Oversize response")
    sys.stdout.buffer.write(output)


def _compare() -> dict:
    if _profile() != _PINS:
        return {"status": "missing-or-unpinned"}
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--worker"]
    with TemporaryDirectory() as tmp:
        env = {
            k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LC_ALL", "LANG") if k in os.environ
        }
        env.update(
            TEMP=tmp,
            TMP=tmp,
            TMPDIR=tmp,
            HOME=tmp,
            USERPROFILE=tmp,
            LOCALAPPDATA=tmp,
            APPDATA=tmp,
            OMP_THREAD_LIMIT="1",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            BLIS_NUM_THREADS="1",
            NUMEXPR_NUM_THREADS="1",
            FINANCETOOLKIT_STRICT_ERRORS="1",
        )
        try:
            run = subprocess.run(
                cmd,
                env=env,
                cwd=tmp,
                check=False,
                timeout=30,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout"}
        except OSError:
            return {"status": "unavailable"}
    if run.returncode or not 0 < len(run.stdout) <= 128 * 1024:
        return {"status": "worker-error"}
    try:
        report = json.loads(run.stdout)
        if set(report["measurements"]) != {key.lower() for key in _PINS}:
            return {"status": "incomplete"}
        report["summary"] = {key: _summary(rows) for key, rows in report["measurements"].items()}
        report["convention_summary"] = _summary(
            {key: row["alternative_check"] for key, row in report["convention_checks"].items()}
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"status": "worker-error"}
    return {**report, "status": "ok"}


def _summary(rows: dict) -> dict:
    return {
        "count": len(rows),
        "passed": sum(r["passed"] for r in rows.values()),
        "failed": [key for key, r in rows.items() if not r["passed"]],
        "absolute_tolerance_only": [
            key for key, r in rows.items() if r.get("absolute_tolerance_only")
        ],
    }


def benchmark(*, compare_installed: bool = False) -> dict:
    """Use independent references for fixed synthetic cases. External comparisons are opt-in."""
    from quant_solution.project import fingerprint

    if type(compare_installed) is not bool:
        raise ValueError("Choose whether to compare the installed trial profile")
    cases = _cases()
    source = [asdict(c) for c in cases]
    report = _core(cases)
    report["summary"] = {
        key: _summary({k: r["calculations"][key] for k, r in report["rows"].items()})
        for key in ("direct", "reference")
    }
    report["statuses"] = dict(Counter(row["status"] for row in report["rows"].values()))
    return {
        "fixture": fingerprint(source),
        "cases": source,
        "anchor": _ANCHOR,
        "relative_tolerance": _RTOL,
        "absolute_tolerance": _ATOL,
        "core": report,
        "versions": _profile() if compare_installed else {},
        "external": _compare() if compare_installed else {"status": "not-requested"},
    }


if __name__ == "__main__":
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    if sys.argv[1:] == ["--worker"] and sys.flags.isolated:
        _child()
    elif sys.argv[1:] in ([], ["--compare"]):
        print(
            json.dumps(benchmark(compare_installed=bool(sys.argv[1:])), indent=2, allow_nan=False)
        )
    else:
        raise SystemExit("The only option is --compare for a pinned local environment.")
