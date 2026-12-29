"""Offline ACT/365F comparisons on synthetic USD schedules. No scalar IRR for ambiguity."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import warnings
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

_PINS = {
    "polars": "2.2.0",
    "polars-runtime-32": "2.2.0",
    "pyxirr": "0.10.8",
    "xirr": "0.1.9",
    "numpy": "2.6.0",
    "scipy": "1.18.1",
}
_AMOUNT = re.compile(r"-?(?:0|[1-9][0-9]{0,11})\.[0-9]{2}")
_MIN_RATE, _MAX_RATE = Fraction(-19, 20), Fraction(10)
_RATE_TOL = 1e-8
_RESIDUAL_USD = 0.005
_DATE = date(2027, 3, 1)


@dataclass(frozen=True)
class Schedule:
    """Strict ISO date, signed two-place amount text and USD per row. No netting."""

    rows: tuple[tuple[str, str, str], ...]
    dates: tuple[date, ...] = field(init=False)
    cents: tuple[int, ...] = field(init=False)

    def __post_init__(self) -> None:
        if type(self.rows) is not tuple or not 2 <= len(self.rows) <= 16:
            raise ValueError("Supply a tuple of 2 to 16 rows")
        dates: list[date] = []
        cents: list[int] = []
        for row in self.rows:
            if type(row) is not tuple or len(row) != 3 or any(type(x) is not str for x in row):
                raise ValueError("Expected a tuple of date, amount and currency strings")
            day, amount, currency = row
            if len(day) != 10 or currency != "USD":
                raise ValueError("Expected YYYY-MM-DD and USD")
            when = date.fromisoformat(day)
            if when.isoformat() != day or (dates and when <= dates[-1]):
                raise ValueError("Use strictly increasing calendar dates")
            if not _AMOUNT.fullmatch(amount) or amount == "-0.00":
                raise ValueError("Expected canonical USD text below one trillion in magnitude")
            dates.append(when)
            cents.append(int(amount.replace(".", "")))
        if (dates[-1] - dates[0]).days > 1095:
            raise ValueError("This trial covers up to 1095 elapsed days")
        object.__setattr__(self, "dates", tuple(dates))
        object.__setattr__(self, "cents", tuple(cents))

    @property
    def offsets(self) -> tuple[int, ...]:
        return tuple((day - self.dates[0]).days for day in self.dates)


def present_value(schedule: Schedule, rate: Decimal) -> Decimal:
    """Value at the first row's date, even when that payment is zero."""
    if not isinstance(rate, Decimal) or not rate.is_finite() or not _MIN_RATE <= rate <= _MAX_RATE:
        raise ValueError("Use a finite Decimal annual effective rate in [-0.95, 10]")
    with localcontext(Context(prec=72)):
        log_growth = (1 + rate).ln()
        return (
            sum(
                (
                    c * (-days * log_growth / 365).exp()
                    for days, c in zip(schedule.offsets, schedule.cents, strict=True)
                ),
                Decimal(0),
            )
            / 100
        )


@dataclass(frozen=True)
class RootReview:
    """Complete distinct root enclosures, or an explicit unresolved state."""

    status: str
    sign_changes: int
    intervals: tuple[tuple[str, str], ...] = ()


def _bisect(
    terms: tuple[tuple[int, int], ...], left: Fraction, right: Fraction
) -> tuple[Fraction, Fraction] | None:
    # Clear the denominator before comparing signs, including near tangencies.
    degree = terms[-1][0]

    def sign_at(x: Fraction) -> int:
        n, d = x.numerator, x.denominator
        return sum(c * n**p * d ** (degree - p) for p, c in terms)

    a, b = sign_at(left), sign_at(right)
    if not a:
        return left, left
    if not b:
        return right, right
    if (a < 0) == (b < 0):
        return None
    for _ in range(88):
        mid = (left + right) / 2
        v = sign_at(mid)
        if not v:
            return mid, mid
        if (v < 0) == (a < 0):
            left = mid
        else:
            right = mid
    return left, right


def review_roots(schedule: Schedule) -> RootReview:
    """Count sign changes and enclose roots conservatively without choosing one."""
    flows = [(d, c) for d, c in zip(schedule.offsets, schedule.cents, strict=True) if c]
    if not flows:
        return RootReview("indeterminate", 0)
    changes = sum((c < 0) != (v < 0) for (_, c), (_, v) in pairwise(flows))
    if not changes:
        return RootReview("none", 0)
    if changes > 2:
        return RootReview("unresolved", changes)

    # Factor away leading zeros. x=(1+r)^(-tick/365) makes the remaining
    # equation an integer polynomial and 365/tick an integer for inversion.
    start = flows[0][0]
    tick = math.gcd(365, *(d - start for d, _ in flows))
    terms = tuple(((d - start) // tick, c) for d, c in flows)
    cuts = [Fraction(0), Fraction(32)]
    if changes == 2:
        if terms[-1][0] == 2:
            a, b, c = (value for _, value in terms)
            discriminant = b * b - 4 * a * c
            if discriminant < 0:
                return RootReview("none", changes)
            cuts.insert(1, Fraction(-b, 2 * c))
        else:
            # A split at zero annual return can separate a gain from a loss.
            # Two sign reversals only bound the count. Never infer absence.
            if sum(v for _, v in terms) == 0:
                return RootReview("unresolved", changes)
            cuts.insert(1, Fraction(1))

    enclosures: set[tuple[Fraction, Fraction]] = set()
    for lo, hi in pairwise(cuts):
        interval = _bisect(terms, lo, hi) if lo < hi else None
        if not interval or not interval[0]:
            return RootReview("unresolved", changes)
        left, right = interval
        power = 365 // tick
        lower, upper = right ** (-power) - 1, left ** (-power) - 1
        if lower < _MIN_RATE or upper > _MAX_RATE:
            return RootReview("unresolved", changes)
        enclosures.add((lower, upper))

    # For two crossings, Descartes' bound is attained. A repeated root is
    # reported only at the exact rational vertex of a quadratic.
    status = "unique" if changes == 1 else "multiple" if len(enclosures) == 2 else "repeated"
    scale = 10**20
    with localcontext(Context(prec=50)):
        intervals = tuple(
            (
                str(Decimal(math.floor(lo * scale)) / scale),
                str(Decimal(math.ceil(hi * scale)) / scale),
            )
            for lo, hi in sorted(enclosures)
        )
    if len(intervals) == 2 and Decimal(intervals[0][1]) >= Decimal(intervals[1][0]):
        return RootReview("unresolved", changes)
    return RootReview(status, changes, intervals)


@dataclass(frozen=True)
class _Case:
    name: str
    schedule: Schedule
    rate: Decimal


def _cases() -> tuple[_Case, ...]:
    def case(name: str, days: tuple[int, ...], cents: tuple[int, ...], rate: str = "0.05") -> _Case:
        def row(d: int, c: int) -> tuple[str, str, str]:
            amount = f"{'-' if c < 0 else ''}{abs(c) // 100}.{abs(c) % 100:02}"
            return (_DATE + timedelta(days=d)).isoformat(), amount, "USD"

        return _Case(
            name,
            Schedule(tuple(row(d, c) for d, c in zip(days, cents, strict=True))),
            Decimal(rate),
        )

    annual = (0, 365)
    years = (0, 365, 730)
    return (
        case("gain", annual, (-10000, 11000)),
        case("loss", annual, (10000, -3000), "-0.4"),
        case("skipped-year", (0, 730), (-10000, 12100)),
        case("leap-anniversary", (0, 366), (-10000, 11000)),
        case("staggered", (0, 47, 254, 611), (-120003, 20001, 30002, 88003)),
        case("irregular-loss", (0, 24, 376), (-10000, 1234, 6578), "-0.15"),
        case("leading-zero", (0, 91, 492), (0, -12345, 13579)),
        case("one-cent", (0, 90, 400), (-1, 0, 1), "0"),
        case("cent-residual", annual, (-99999999999999, 99999999999998), "0"),
        case("tiny-rate", annual, (-99000000000000, 99000000000000), "1e-16"),
        case("two-gains", years, (-10000, 23000, -13200), "0.15"),
        case("gain-and-loss", (0, 182, 366, 548), (-10000, 11000, 9000, -9900)),
        case("tangent", years, (-10000, 22000, -12100), "0.1"),
        case("no-real-root", years, (-10000, 10000, -10000)),
        case("one-sign", (0, 30), (5, 20)),
        case("all-zero", annual, (0, 0)),
        case("higher-degree", (0, 365, 730, 1095), (-100000, 360000, -431000, 171600)),
    )


def periodic_cashflows(schedule: Schedule) -> tuple[float, ...] | None:
    """Return the core's USD vector only when every offset is a multiple of 365."""
    if any(d % 365 for d in schedule.offsets):
        return None
    annual = [0.0] * (1 + schedule.offsets[-1] // 365)
    for d, c in zip(schedule.offsets, schedule.cents, strict=True):
        annual[d // 365] = c / 100
    return tuple(annual)


def _npv_result(expected: Decimal, value: float) -> dict:
    if not math.isfinite(value):
        return {"status": "nonfinite"}
    error = abs(value - float(expected))
    return {
        "value_usd": value,
        "error_usd": error,
        "status": "pass"
        if math.isclose(value, float(expected), rel_tol=1e-12, abs_tol=1e-8)
        else "fail",
    }


def _rate_result(
    schedule: Schedule, review: RootReview, candidate: Callable[[], float | None]
) -> dict:
    if review.status != "unique" or review.sign_changes != 1:
        return {"status": "withheld", "reason": review.status}
    try:
        value = candidate()
        if value is None or not math.isfinite(value):
            return {"status": "missing"}
        rate = Decimal.from_float(float(value))
        residual = abs(float(present_value(schedule, rate)))
    except (ArithmeticError, RuntimeError, TypeError, ValueError) as exc:
        return {"status": "error", "type": type(exc).__name__}
    lo, hi = map(Decimal, review.intervals[0])
    with localcontext(Context(prec=72)):
        error = float(max(Decimal(0), lo - rate, rate - hi))
    return {
        "rate": float(value),
        "interval_distance": error,
        "residual_usd": residual,
        "status": "pass" if error <= _RATE_TOL and residual <= _RESIDUAL_USD else "fail",
    }


def _summary(rows: dict) -> dict:
    return {
        "passed": sum(r["status"] == "pass" for r in rows.values()),
        "withheld": sum(r["status"] == "withheld" for r in rows.values()),
        "failed": [name for name, r in rows.items() if r["status"] not in ("pass", "withheld")],
    }


def _core(cases: tuple[_Case, ...]) -> tuple[dict, dict]:
    from quant_solution.applications.methods import compute

    refs = {}
    runs: dict[str, dict] = {"direct": {}, "reference": {}}
    for case in cases:
        s = case.schedule
        expected = present_value(s, case.rate)
        refs[case.name] = {
            "schedule": s.rows,
            "annual_rate": str(case.rate),
            "xnpv_usd": str(expected),
            "roots": asdict(review_roots(s)),
        }
        flows = periodic_cashflows(s)
        for implementation, rows in runs.items():
            if flows is None:
                rows[case.name] = {"status": "withheld", "reason": "irregular"}
                continue
            answer = compute(
                "npv", {"cashflows": flows, "rate": float(case.rate)}, implementation=implementation
            )
            # Separate loss at the USD-to-binary64 boundary from arithmetic error.
            growth = 1 + Fraction(float(case.rate))
            projected = sum(Fraction(a) / growth**k for k, a in enumerate(flows))
            rows[case.name] = {
                **_npv_result(expected, answer),
                "projected_target_usd": float(projected),
                "matches_projected": math.isclose(
                    answer, float(projected), rel_tol=1e-12, abs_tol=1e-8
                ),
            }
    return refs, runs


def _through_polars(schedule: Schedule) -> Schedule:
    import polars as pl

    frame = pl.DataFrame(
        schedule.rows, schema=["day", "amount", "currency"], orient="row"
    ).with_columns(
        pl.col("day").str.to_date("%Y-%m-%d", strict=True),
        pl.col("amount").cast(pl.Decimal(18, 2), strict=True),
    )
    restored = Schedule(tuple((d.isoformat(), str(v), unit) for d, v, unit in frame.iter_rows()))
    if restored != schedule:
        raise ValueError("Table conversion changed the schedule")
    return restored


def _discount(schedule: Schedule, rate: float) -> float:
    """Compensated cents objective for an independent bracketed SciPy check."""
    adjustments = (
        c * math.expm1(-math.log1p(rate) * d / 365)
        for d, c in zip(schedule.offsets, schedule.cents, strict=True)
    )
    return math.fsum((sum(schedule.cents), *adjustments))


def _optional() -> dict:
    import polars as pl
    import pyxirr
    from scipy.optimize import brentq
    from xirr import math as xm

    day_count = pyxirr.DayCount.ACT_365F
    runs: dict[str, dict] = {}
    restored: list[str] = []
    for case in _cases():
        s = _through_polars(case.schedule)
        restored.append(case.name)
        review = review_roots(s)
        expected = present_value(s, case.rate)
        rate = float(case.rate)
        for unit, divisor in (("usd", 1), ("cents", 100)):
            amounts = [c / 100 if unit == "usd" else c for c in s.cents]
            mapping = dict(zip(s.dates, amounts, strict=True))
            py_value = pyxirr.xnpv(rate, s.dates, amounts, day_count=day_count)
            xm_value = xm.xnpv(mapping, rate)
            for engine, value, solver in (
                ("pyxirr", py_value, partial(pyxirr.xirr, s.dates, amounts, day_count=day_count)),
                ("xirr", xm_value, partial(xm.xirr, mapping)),
            ):
                runs.setdefault(f"{engine}-npv-{unit}", {})[case.name] = _npv_result(
                    expected, value / divisor
                )
                runs.setdefault(f"{engine}-rate-{unit}", {})[case.name] = _rate_result(
                    s, review, solver
                )

        runs.setdefault("scipy-rate-cents", {})[case.name] = _rate_result(
            s,
            review,
            partial(brentq, partial(_discount, s), float(_MIN_RATE), float(_MAX_RATE), xtol=1e-20),
        )
    excess = pl.Series(["1.234", "-1.239"]).cast(pl.Decimal(18, 2), strict=True)
    return {
        "measurements": runs,
        "polars": {
            "round_trips": restored,
            "threads": pl.thread_pool_size(),
            "extra_digits_cast": [str(x) for x in excess.to_list()],
        },
    }


def _profile() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for dist in _PINS:
        try:
            versions[dist] = version(dist)
        except PackageNotFoundError:
            versions[dist] = None
    return versions


def _child() -> None:
    from quant_solution.infrastructure._worker import _cap, _offline

    _cap(640)
    sys.addaudithook(_offline)
    if not sys.flags.isolated or _profile() != _PINS:
        raise RuntimeError("Use the pinned trial environment")
    start = perf_counter()
    with warnings.catch_warnings(record=True) as messages:
        report = _optional()
    report["warning_classes"] = dict(Counter(w.category.__name__ for w in messages))
    report["worker_ms"] = (perf_counter() - start) * 1000
    payload = json.dumps(report, allow_nan=False).encode()
    if len(payload) > 128 * 1024:
        raise RuntimeError("Oversize response")
    sys.stdout.buffer.write(payload)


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
            POLARS_MAX_THREADS="1",
            RAYON_NUM_THREADS="1",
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
        results = report["measurements"]
        names = {c.name for c in _cases()}
        if len(results) != 9 or any(set(rows) != names for rows in results.values()):
            return {"status": "incomplete"}
        report["summary"] = {key: _summary(rows) for key, rows in results.items()}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"status": "worker-error"}
    return {**report, "status": "ok"}


def benchmark(*, compare_installed: bool = False) -> dict:
    """Cross-check only the built-in synthetic schedules. No downloads or live data."""
    from quant_solution.project import fingerprint

    if type(compare_installed) is not bool:
        raise ValueError("Use a boolean to opt in to the pinned trial")
    refs, core = _core(_cases())
    return {
        "fixture": fingerprint(
            {name: (row["schedule"], row["annual_rate"]) for name, row in refs.items()}
        ),
        "day_count": "ACT/365F",
        "currency": "USD",
        "tolerances": {
            "rate": _RATE_TOL,
            "residual_usd": _RESIDUAL_USD,
            "npv_absolute_usd": 1e-8,
            "npv_relative": 1e-12,
        },
        "cases": refs,
        "core": {"measurements": core, "summary": {k: _summary(v) for k, v in core.items()}},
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
