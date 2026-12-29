"""An explicit catalogue of small, independently checkable numerical methods.

The expressions are search text. Only a caller's trusted Python functions run.
"""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from functools import lru_cache, partial
from types import MappingProxyType

from ..project import fingerprint

Number = float | tuple[float, ...]
Values = Mapping[str, Number]
Calculator = Callable[[Values], float]
MAX_VECTOR = 256
MAX_AMOUNT = 1e12
_MAX_RESULT = 1e100


@dataclass(frozen=True)
class Parameter:
    name: str
    unit: str
    shape: str = "scalar"


@dataclass(frozen=True)
class Method:
    key: str
    name: str
    aliases: tuple[str, ...]
    objective: str
    expression: str
    parameters: tuple[Parameter, ...]
    output: str
    unit: str
    assumptions: tuple[str, ...]
    constraints: tuple[str, ...]
    limitations: tuple[str, ...]
    debugging: str


@dataclass(frozen=True)
class Implementation:
    name: str
    calculate: Calculator
    algorithm: str
    pseudocode: str
    complexity: str
    version: str = "1"


@dataclass(frozen=True)
class Case:
    name: str
    values: Mapping[str, object]
    expected: float
    source: str


@dataclass(frozen=True)
class Criteria:
    """Required descriptors filter matches. Preferences break equal scores only."""

    output: str = ""
    assumptions: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    preferred: tuple[str, ...] = ()
    atol: float = 1e-8
    rtol: float = 1e-8


@dataclass(frozen=True)
class Match:
    method: str
    score: int
    reasons: tuple[str, ...]
    missing: tuple[str, ...]
    unused: tuple[str, ...]
    output: str
    unit: str
    assumptions: tuple[str, ...]
    constraints: tuple[str, ...]
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class Calculation:
    implementation: str
    version: str
    value: float | None
    error: str = ""


@dataclass(frozen=True)
class Solution:
    status: str
    method: str | None
    value: float | None
    unit: str
    candidates: tuple[Match, ...]
    calculations: tuple[Calculation, ...]
    criteria: Criteria
    input_digest: str


@dataclass(frozen=True)
class Check:
    implementation: str
    case: str
    values: dict[str, object]
    expected: float
    actual: float | None
    passed: bool
    source: str


@dataclass(frozen=True)
class Recipe:
    name: str
    version: str
    algorithm: str
    pseudocode: str
    complexity: str
    call: str


@dataclass(frozen=True)
class Build:
    method: Method
    implementations: tuple[Recipe, ...]
    checks: tuple[Check, ...]
    criteria: Criteria
    digest: str


def _text(value: str, size: int = 512) -> str:
    if (
        type(value) is not str
        or not 0 < len(value) <= size
        or not value.isprintable()
        or value.strip() != value
    ):
        raise ValueError("Use bounded, printable text without surrounding whitespace")
    return value


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", _text(value, 48)):
        raise ValueError("Use a lower-case method, input or implementation identifier")
    return value


def _labels(items: tuple[str, ...]) -> None:
    if type(items) is not tuple or len(items) > 32:
        raise ValueError("Expected up to 32 labels in a tuple")
    for item in items:
        _text(item)
    if len(set(items)) != len(items):
        raise ValueError("Repeated label")


def _number(value: object, limit: float = MAX_AMOUNT) -> float:
    if (
        not isinstance(value, (float, int))
        or type(value) not in (int, float)
        or not -limit <= value <= limit
    ):
        raise ValueError("Expected a finite, bounded number")
    return float(value)


def _settings(criteria: Criteria) -> None:
    if not isinstance(criteria, Criteria):
        raise TypeError("Expected Criteria")
    if criteria.output != "":
        _text(criteria.output)
    for items in (criteria.assumptions, criteria.constraints, criteria.preferred):
        _labels(items)
    for key in criteria.preferred:
        _identifier(key)
    for tol in (criteria.atol, criteria.rtol):
        if not 0 <= _number(tol) <= 1:
            raise ValueError("Tolerance outside [0, 1]")


def _clean(values: Mapping[str, object]) -> dict[str, Number]:
    if not isinstance(values, Mapping) or len(values) > 32:
        raise ValueError("Expected up to 32 named inputs")
    checked: dict[str, Number] = {}
    for name, value in values.items():
        _identifier(name)
        if isinstance(value, (tuple, list)):
            if type(value) not in (tuple, list) or not 1 <= len(value) <= MAX_VECTOR:
                raise ValueError("Expected a nonempty bounded vector")
            checked[name] = tuple(_number(v) for v in value)
        else:
            checked[name] = _number(value)
    return checked


def _arguments(method: Method, values: Mapping[str, object]) -> Values:
    checked = _clean(values)
    if checked.keys() != {p.name for p in method.parameters}:
        raise ValueError("Missing or unused inputs")
    for p in method.parameters:
        value = checked[p.name]
        if (p.shape == "vector") != isinstance(value, tuple):
            raise ValueError("Input shape mismatch")
        if p.shape == "integer" and (isinstance(value, tuple) or not value.is_integer()):
            raise ValueError("Expected a whole number")
    return MappingProxyType(checked)


@dataclass
class _Entry:
    method: Method
    implementations: dict[str, Implementation] = field(default_factory=dict)
    cases: dict[str, Case] = field(default_factory=dict)
    scale_guard: bool = False


class Registry:
    """A caller-owned collection. Register trusted code only, never document text."""

    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}

    @property
    def methods(self) -> tuple[Method, ...]:
        return tuple(e.method for e in self._entries.values())

    def _get(self, key: str) -> _Entry:
        if _identifier(key) not in self._entries:
            raise ValueError("Unknown method")
        return self._entries[key]

    def register(self, method: Method) -> None:
        if not isinstance(method, Method) or len(self._entries) >= 128:
            raise ValueError("Invalid method or registry capacity reached")
        if _identifier(method.key) in self._entries:
            raise ValueError("Method already exists")
        for value in (
            method.name,
            method.objective,
            method.expression,
            method.output,
            method.unit,
            method.debugging,
        ):
            _text(value)
        for group in (method.aliases, method.assumptions, method.constraints, method.limitations):
            _labels(group)
        params = method.parameters
        if type(params) is not tuple or not 1 <= len(params) <= 32:
            raise ValueError("Expected a bounded parameter tuple")
        for item in params:
            if not isinstance(item, Parameter) or item.shape not in ("scalar", "vector", "integer"):
                raise ValueError("Unknown parameter shape")
            _identifier(item.name)
            _text(item.unit)
        if len({p.name for p in params}) != len(params):
            raise ValueError("Repeated parameter")
        self._entries[method.key] = _Entry(method)

    def register_implementation(self, key: str, implementation: Implementation) -> None:
        entry = self._get(key)
        if not isinstance(implementation, Implementation) or not callable(implementation.calculate):
            raise TypeError("Expected a trusted implementation")
        name = _identifier(implementation.name)
        if name in entry.implementations or len(entry.implementations) >= 8:
            raise ValueError("Repeated implementation or limit reached")
        for label in (
            implementation.algorithm,
            implementation.pseudocode,
            implementation.complexity,
            implementation.version,
        ):
            _text(label)
        entry.implementations[name] = implementation

    def register_case(self, key: str, case: Case) -> None:
        entry = self._get(key)
        if not isinstance(case, Case) or _text(case.name) in entry.cases or len(entry.cases) >= 32:
            raise ValueError("Invalid, duplicate or excessive validation case")
        entry.cases[case.name] = Case(
            case.name,
            _arguments(entry.method, case.values),
            _number(case.expected, _MAX_RESULT),
            _text(case.source),
        )


def _tokens(text: str) -> set[str]:
    ignored = {
        "a",
        "an",
        "and",
        "calculate",
        "compute",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "of",
        "on",
        "the",
        "to",
        "using",
        "what",
        "with",
    }
    return set(re.findall(r"[^\W_]+", text.casefold())) - ignored


def _contains(wanted: str, labels: tuple[str, ...]) -> bool:
    terms = _tokens(wanted)
    return any(
        wanted.casefold() == label.casefold() or (bool(terms) and terms <= _tokens(label))
        for label in labels
    )


def _preference(item: Match, criteria: Criteria) -> tuple[int, int]:
    priority = criteria.preferred
    return (-item.score, priority.index(item.method) if item.method in priority else len(priority))


def explore(
    query: str = "",
    *,
    variables: tuple[str, ...] = (),
    criteria: Criteria = Criteria(),
    registry: Registry | None = None,
) -> tuple[Match, ...]:
    """Rank literal names, formula text and vocabulary. Descriptions are never executable."""
    _settings(criteria)
    _labels(variables)
    if query != "":
        _text(query, 1024)
    terms = _tokens(query)
    names = {_identifier(n) for n in variables}
    matches = []
    for method in (registry or _builtin()).methods:
        if criteria.output and not _contains(criteria.output, (method.output, method.unit)):
            continue
        if not all(_contains(x, method.assumptions) for x in criteria.assumptions):
            continue
        if not all(_contains(x, method.constraints) for x in criteria.constraints):
            continue
        params = {p.name for p in method.parameters}
        titles = (method.key, method.name, *method.aliases)
        exact = any(query.casefold() == x.casefold() for x in titles)
        expression = "".join(query.split()) == "".join(method.expression.split())
        keywords = _tokens(" ".join(titles))
        context = _tokens(
            " ".join(
                (
                    method.objective,
                    method.output,
                    method.expression,
                    *method.assumptions,
                    *method.constraints,
                    *sorted(params),
                )
            )
        )
        strong = sorted(terms & keywords)
        extra = sorted((terms & context) - keywords)
        if query and not (exact or expression or strong or extra):
            continue
        if not query and names and not names & params:
            continue
        score = 2000 if exact else 1000 if expression else 0
        reasons = []
        if exact or expression:
            reasons.append("Exact name or alias" if exact else "Exact expression")
        for label, hits, weight in (
            ("Name", strong, 5),
            ("Description", extra, 2),
            ("Input", sorted(names & params), 3),
        ):
            if hits:
                reasons.append(f"{label} +{weight} each for " + ", ".join(hits))
                score += weight * len(hits)
        matches.append(
            Match(
                method.key,
                score,
                tuple(reasons),
                tuple(sorted(params - names)),
                tuple(sorted(names - params)),
                method.output,
                method.unit,
                method.assumptions,
                method.constraints,
                method.limitations,
            )
        )
    return tuple(sorted(matches, key=lambda m: (_preference(m, criteria), m.method)))


class _ResolutionError(ArithmeticError):
    """A value cannot be resolved safely on the requested output scale."""


def _represent(value: Fraction | Decimal) -> float:
    result = float(value)
    if value and abs(result) < sys.float_info.min:
        # At the bottom of binary64, a rounded zero or one step can be a
        # substantial part of the result. Compare against the unrounded ratio.
        exact = Fraction(value)
        if abs(Fraction(result) - exact) * 10**8 > abs(exact):
            raise _ResolutionError
    return result


def _run(implementation: Implementation, values: Values) -> Calculation:
    try:
        answer = _number(implementation.calculate(values), _MAX_RESULT)
    except _ResolutionError:
        return Calculation(
            implementation.name,
            implementation.version,
            None,
            "Insufficient numerical resolution at this scale",
        )
    except (ValueError, TypeError, LookupError, ArithmeticError):
        return Calculation(
            implementation.name,
            implementation.version,
            None,
            "Outside numerical domain or invalid implementation output",
        )
    return Calculation(implementation.name, implementation.version, answer)


def compute(
    method: str,
    values: Mapping[str, object],
    *,
    implementation: str = "direct",
    registry: Registry | None = None,
) -> float:
    """Run exactly one implementation. Use solve() to cross-check it."""
    entry = (registry or _builtin())._get(method)
    routine = entry.implementations.get(_identifier(implementation))
    if routine is None:
        raise ValueError("Unknown implementation")
    result = _run(routine, _arguments(entry.method, values))
    if result.value is None:
        raise ValueError(result.error)
    return result.value


def _close(left: float, right: float, criteria: Criteria) -> bool:
    return math.isclose(left, right, rel_tol=criteria.rtol, abs_tol=criteria.atol)


def build(
    method: str, *, criteria: Criteria = Criteria(), registry: Registry | None = None
) -> Build:
    """Show algorithm recipes and run each declared check independently."""
    _settings(criteria)
    entry = (registry or _builtin())._get(method)
    recipes = []
    checks = []
    for routine in entry.implementations.values():
        recipes.append(
            Recipe(
                routine.name,
                routine.version,
                routine.algorithm,
                routine.pseudocode,
                routine.complexity,
                f"compute({method!r}, values, implementation={routine.name!r}, registry=registry)",
            )
        )
        for case in entry.cases.values():
            measured = _run(routine, _arguments(entry.method, case.values)).value
            checks.append(
                Check(
                    routine.name,
                    case.name,
                    dict(case.values),
                    case.expected,
                    measured,
                    measured is not None and _close(measured, case.expected, criteria),
                    case.source,
                )
            )
    digest = fingerprint(
        [
            asdict(entry.method),
            [asdict(x) for x in recipes],
            [asdict(c) for c in checks],
            asdict(criteria),
        ]
    )
    return Build(entry.method, tuple(recipes), tuple(checks), criteria, digest)


def solve(
    objective: str,
    values: Mapping[str, object],
    *,
    criteria: Criteria = Criteria(),
    registry: Registry | None = None,
) -> Solution:
    """Return alternatives, missing variables and independent calculations for the top match."""
    _text(objective, 1024)
    clean = _clean(values)
    digest = fingerprint(clean)
    choices = explore(objective, variables=tuple(clean), criteria=criteria, registry=registry)

    def report(
        status: str,
        match: Match | None = None,
        runs: tuple[Calculation, ...] = (),
        answer: float | None = None,
    ) -> Solution:
        return Solution(
            status,
            match.method if match else None,
            answer,
            match.unit if match else "",
            choices,
            runs,
            criteria,
            digest,
        )

    if not choices:
        return report("no-match")
    best = choices[0]
    if len(choices) > 1 and _preference(choices[1], criteria) == _preference(best, criteria):
        return report("ambiguous")
    if best.missing or best.unused:
        return report("missing-inputs" if best.missing else "unused-inputs", best)
    entry = (registry or _builtin())._get(best.method)
    args = _arguments(entry.method, clean)
    runs = tuple(_run(r, args) for r in entry.implementations.values())
    if not runs:
        return report("no-implementation", best)
    if any(r.value is None for r in runs):
        return report("outside-domain", best, runs)
    results = [r.value for r in runs if r.value is not None]
    # The absolute tolerance alone can accept a lost sign or a zero instead
    # of a small but representable value. Keep extension tolerances caller-owned.
    if not _close(min(results), max(results), criteria) or (
        entry.scale_guard and not math.isclose(min(results), max(results), rel_tol=1e-8)
    ):
        return report("disagreement", best, runs)
    checks = build(best.method, criteria=criteria, registry=registry).checks
    if any(not c.passed for c in checks):
        return report("failed-validation", best, runs)
    status = "solved" if len(runs) > 1 and checks else "unverified"
    return report(status, best, runs, results[0])


# Decimal references work from the exact binary64 inputs. The empirical confidence
# level uses its printed decimal value to make boundaries such as 0.95 explicit.
def _scalar(data: Values, key: str) -> float:
    value = data[key]
    if isinstance(value, tuple):
        raise TypeError("Expected a scalar")
    return value


def _vector(data: Values, key: str) -> tuple[float, ...]:
    value = data[key]
    if not isinstance(value, tuple):
        raise TypeError("Expected a vector")
    return value


def _terms(data: Values, bond: bool) -> tuple[tuple[float, ...], float]:
    if bond:
        periods = int(_scalar(data, "periods"))
        coupon = _scalar(data, "coupon")
        face = _scalar(data, "face")
        rate = _scalar(data, "yield_rate")
        if not 1 <= periods <= MAX_VECTOR or not 0 <= coupon <= 10 or not face > 0:
            raise ValueError("Invalid bond terms")
        payment = coupon * face
        flows = (0.0,) + (payment,) * (periods - 1) + (payment + face,)
    else:
        flows = _vector(data, "cashflows")
        rate = _scalar(data, "rate")
    if not -1 < rate <= 10 or abs(math.log1p(rate)) * (len(flows) - 1) > 200:
        raise ValueError("Unsupported discount factor")
    return flows, rate


def _exact_present(flows: tuple[float, ...], rate: float) -> float:
    """Evaluate a badly cancelling sum with one common integer denominator."""
    growth = 1 + Fraction(rate)
    p, q = growth.as_integer_ratio()
    # Every binary64 denominator is a power of two, so the largest divides
    # cleanly by all others. Avoid reducing a large fraction at every step.
    parts = [x.as_integer_ratio() for x in flows]
    scale = max(d for _, d in parts)
    # q is a power of two, and p-q is the rate numerator. Shifts avoid
    # repeated products of thousand-bit factors when the rate is tiny.
    shift = q.bit_length() - 1
    total, power = 0, 1
    for index, (numerator, denominator) in enumerate(reversed(parts)):
        if index:
            power = (power << shift) + power * (p - q)
        total = (total << shift) + numerator * (scale // denominator) * power
    denominator = scale * power
    result = total / denominator
    if total and abs(result) < sys.float_info.min:
        a, b = result.as_integer_ratio()
        if abs(total * b - a * denominator) * 10**8 > abs(total * b):
            raise _ResolutionError
    return result


def _present(data: Values, *, bond: bool = False, order: int = 0) -> float:
    flows, rate = _terms(data, bond)
    if not bond and min(flows) < 0 < max(flows):
        return _exact_present(flows, rate)
    if not bond and abs(math.log1p(rate)) * (len(flows) - 1) < 0.25:
        exponent = -math.log1p(rate)
        changes = (amount * math.expm1(t * exponent) for t, amount in enumerate(flows))
        return math.fsum((*flows, *changes))
    growth = 1 + rate
    pv = tuple(amount / growth**t for t, amount in enumerate(flows))
    price = math.fsum(pv)
    if price == 0 and any(flows):
        raise _ResolutionError
    if order == 0:
        return price
    if order == 1:
        return math.fsum(t * amount for t, amount in enumerate(pv)) / (price * growth)
    return math.fsum(t * (t + 1) * amount for t, amount in enumerate(pv)) / (price * growth**2)


def _backward(data: Values, *, bond: bool = False, order: int = 0) -> float:
    """Backward substitution, differentiating the recurrence twice."""
    _, rate = _terms(data, bond)
    # Mixed-sign flows can cancel across hundreds of decimal places. Cover
    # the admitted discounted magnitudes down through binary64 subnormals.
    if not bond and not rate:
        # A binary64 amount may have up to 1074 decimal places. At zero
        # discount the full input expansion fits and exact opposites cancel.
        with localcontext(Context(prec=1100)):
            return _represent(sum((Decimal(x) for x in _vector(data, "cashflows")), Decimal()))
    with localcontext(Context(prec=80 if bond else 480)):
        growth = 1 + Decimal(rate)
        if bond:
            face = Decimal(_scalar(data, "face"))
            payment = face * Decimal(_scalar(data, "coupon"))
            price = face
            steps = int(_scalar(data, "periods"))
            amounts = (payment,) * steps
        else:
            flows = _vector(data, "cashflows")
            price = Decimal(0)
            amounts = tuple(Decimal(x) for x in reversed(flows[1:]))
        first = second = Decimal(0)
        for amount in amounts:
            price = (price + amount) / growth
            if order:
                first = (first - price) / growth
            if order == 2:
                second = (second - 2 * first) / growth
        if not bond:
            return _represent(price + Decimal(_vector(data, "cashflows")[0]))
        if order == 0:
            return _represent(price)
        return float((-first if order == 1 else second) / price)


def _pair(data: Values) -> tuple[tuple[float, ...], tuple[float, ...]]:
    x, y = _vector(data, "x"), _vector(data, "y")
    if len(x) < 2 or len(x) != len(y):
        raise ValueError("Expected at least two matched observations")
    return x, y


def _center(series: tuple[float, ...]) -> tuple[float, ...]:
    shifted = tuple(x - series[0] for x in series)
    mean = math.fsum(shifted) / len(series)
    return tuple(x - mean for x in shifted)


def _sample(data: Values, *, target: str) -> float:
    if target in ("mean", "variance"):
        sample = _vector(data, "returns")
        if target == "mean":
            total = math.fsum(sample)
            if total and total / len(sample) == 0:
                raise _ResolutionError
            return total / len(sample)
        variance = math.fsum(d * d for d in _center(sample)) / (len(sample) - 1)
        if variance == 0 and min(sample) != max(sample):
            raise _ResolutionError
        return variance

    x, y = _pair(data)
    a, b = _center(x), _center(y)
    xy = math.fsum(u * v for u, v in zip(a, b, strict=True))
    if target == "covariance":
        return xy / (len(x) - 1)
    if target == "portfolio":
        w = _scalar(data, "weight")
        if not 0 <= w <= 1:
            raise ValueError("Weight outside [0, 1]")
        return math.fsum((w * u + (1 - w) * v) ** 2 for u, v in zip(a, b, strict=True)) / (
            len(x) - 1
        )
    if target == "minimum":
        diff = tuple(u - v for u, v in zip(a, b, strict=True))
        denominator = math.fsum(v * v for v in diff)
        if denominator <= 1e-24 * math.fsum(u * u + v * v for u, v in zip(a, b, strict=True)):
            raise ValueError("No numerically stable unique weight")
        optimum = -math.fsum(u * v for u, v in zip(diff, b, strict=True)) / denominator
        return min(1.0, max(0.0, optimum))
    slope = xy / math.fsum(u * u for u in a)
    if target == "slope":
        return slope
    return math.fsum(v - slope * u for u, v in zip(x, y, strict=True)) / len(x)


def _moments(data: Values, *, target: str) -> float:
    """Independent one-pass rational updates for the joint central moments."""
    x, y = (_vector(data, "returns"),) * 2 if target in ("mean", "variance") else _pair(data)
    mx = my = xx = xy = yy = Fraction(0)
    for n, (a, b) in enumerate(zip(x, y, strict=True), 1):
        u, v = Fraction(a), Fraction(b)
        dx, dy = u - mx, v - my
        mx += dx / n
        my += dy / n
        xx += dx * (u - mx)
        xy += dx * (v - my)
        yy += dy * (v - my)
    if target == "mean":
        return _represent(mx)
    if target in ("variance", "covariance"):
        return _represent(xy / (len(x) - 1))
    if target == "portfolio":
        weight = Fraction(_scalar(data, "weight"))
        if not 0 <= weight <= 1:
            raise ValueError("Weight outside [0, 1]")
        variance = weight**2 * xx + (1 - weight) ** 2 * yy + 2 * weight * (1 - weight) * xy
        return _represent(max(variance, Fraction(0)) / (len(x) - 1))
    if target == "minimum":
        denominator = xx + yy - 2 * xy
        if denominator <= Fraction(1, 10**24) * (xx + yy):
            raise ValueError("No numerically stable unique weight")
        return _represent(min(Fraction(1), max(Fraction(0), (yy - xy) / denominator)))
    slope = xy / xx
    return _represent(slope if target == "slope" else my - mx * slope)


def _tail(data: Values, *, average: bool, reference: bool) -> float:
    losses = tuple(-r for r in _vector(data, "returns"))
    level = Decimal(str(_scalar(data, "confidence")))
    if not Decimal("1e-12") <= level <= Decimal("0.999999999999"):
        raise ValueError("Confidence too close to the boundary")
    with localcontext(Context(prec=80)):
        tail = (1 - level) * len(losses)
        if reference:
            # The variational formula integrates all mass above the empirical quantile.
            ascending = sorted(Fraction(loss) for loss in losses)
            q = next(loss for i, loss in enumerate(ascending, 1) if i >= level * len(losses))
            if not average:
                return float(q)
            excess = sum((max(loss - q, Fraction()) for loss in ascending), Fraction())
            return _represent(q + excess / Fraction(tail))
        descending = sorted(losses, reverse=True)
        count = int(tail)
        if not average:
            return descending[count]
        weighted = descending[count] * float(tail - count)
        return math.fsum([*descending[:count], weighted]) / float(tail)


def _call(data: Values, *, reference: bool) -> float:
    spot, strike, rate, time, sigma = (
        _scalar(data, k) for k in ("spot", "strike", "rate", "time", "volatility")
    )
    if (
        min(spot, strike) < 1e-9
        or not 0 <= time <= 30
        or not 0 <= sigma <= 3
        or abs(rate) > 2
        or sigma * math.sqrt(time) > 8
    ):
        raise ValueError("Unsupported option terms")
    if time == 0:
        return max(0.0, spot - strike)
    width = sigma * math.sqrt(time)
    if not sigma:
        if reference:
            with localcontext(Context(prec=400)):
                discounted = Decimal(strike) * (-Decimal(rate) * Decimal(time)).exp()
                value = _represent(max(Decimal(0), Decimal(spot) - discounted))
        else:
            value = max(0.0, math.fsum((spot, -strike, -strike * math.expm1(-rate * time))))
        if value == 0 and spot == strike and rate > 0:
            raise _ResolutionError
        return value
    if width < sys.float_info.min:
        raise _ResolutionError
    log_ratio = (
        math.log1p((spot - strike) / strike)
        if abs(spot - strike) < strike / 2
        else math.log(spot / strike)
    )
    carry = math.fsum((log_ratio, rate * time))
    if not reference:
        if spot == strike and rate == 0:
            # Avoid subtracting two nearly identical normal probabilities.
            value = spot * math.erf(width / math.sqrt(8))
        else:
            cost = strike * math.exp(-rate * time)
            d1 = carry / width + width / 2
            d2 = d1 - width
            value = 0.5 * (
                spot * math.erfc(-d1 / math.sqrt(2)) - cost * math.erfc(-d2 / math.sqrt(2))
            )
        if value < sys.float_info.min:
            raise _ResolutionError
        return value

    # On the positive-payoff interval, factor out the stock density.
    # expm1 preserves the difference when the log payoff ratio is tiny.
    left = max(-12.0, width / 2 - carry / width)
    right = 12.0 + width
    if left >= right:
        raise _ResolutionError
    count = 4096
    step = (right - left) / count

    def weighted(i: int) -> float:
        z = left + i * step
        gain = max(0.0, carry + width * (z - width / 2))
        value = spot * math.exp(-0.5 * (z - width) ** 2) * -math.expm1(-gain)
        weight = 1 if i in (0, count) else 2 if i % 2 == 0 else 4
        return weight * value

    estimate = step * math.fsum(weighted(i) for i in range(count + 1)) / (3 * math.sqrt(math.tau))
    if estimate < sys.float_info.min:
        raise _ResolutionError
    return estimate


def _ratio(data: Values, *, reference: bool) -> float:
    assets = _scalar(data, "assets")
    liabilities = _scalar(data, "liabilities")
    if assets < 0 or liabilities <= 0:
        raise ValueError("Expected nonnegative assets and positive current liabilities")
    if not reference:
        if assets and assets / liabilities == 0:
            raise _ResolutionError
        return assets / liabilities
    with localcontext(Context(prec=80)):
        return _represent(Decimal(assets) / Decimal(liabilities))


def _install(
    registry: Registry,
    method: Method,
    direct: Calculator,
    reference: Calculator,
    algorithms: tuple[tuple[str, str, str], tuple[str, str, str]],
    *cases: Case,
) -> None:
    registry.register(method)
    registry._get(method.key).scale_guard = True
    for name, fn, recipe in zip(
        ("direct", "reference"), (direct, reference), algorithms, strict=True
    ):
        registry.register_implementation(method.key, Implementation(name, fn, *recipe, version="2"))
    for case in cases:
        registry.register_case(method.key, case)


def _cash_methods(registry: Registry) -> None:
    discount = ("Rates are effective decimals per period", "Cash flows are equally spaced")
    constraints = ("Fixed rate", "No interpolation")
    limits = ("No taxes, transaction costs or default model", "Extreme discount factors refused")
    debug = "Check time zero, payment frequency, rate units and the sign of each payment."
    method = Method(
        "npv",
        "Net present value",
        ("DCF", "discounted cash flow", "present value"),
        "Discount a sequence of future payments including an initial investment",
        "sum(cashflows[t] / (1 + rate)^t)",
        (Parameter("cashflows", "amount", "vector"), Parameter("rate", "decimal per period")),
        "present value",
        "amount",
        (*discount, "First amount occurs at time zero"),
        constraints,
        limits,
        debug,
    )
    _install(
        registry,
        method,
        _present,
        _backward,
        (
            (
                "Present value by period",
                "Use exact integer weights for mixed signs, otherwise discount by period",
                "O(n) arithmetic steps, O(n) space, mixed-sign integer widths grow with n",
            ),
            (
                "Backward decimal valuation",
                "Start at maturity, discount each subtotal and add the prior cash flow",
                "O(n) time and space",
            ),
        ),
        Case(
            "Break even",
            {"cashflows": (-100, 0, 121), "rate": 0.1},
            0.0,
            "121 divided by 1.21 repays 100",
        ),
        Case(
            "Zero discount",
            {"cashflows": (-50, 30, 35), "rate": 0},
            15.0,
            "Sum the signed cash flows",
        ),
    )

    terms = (
        Parameter("face", "amount"),
        Parameter("coupon", "decimal per period"),
        Parameter("yield_rate", "decimal per period"),
        Parameter("periods", "periods", "integer"),
    )
    examples = {"face": 121, "coupon": 0, "yield_rate": 0.1, "periods": 2}
    for order, (
        key,
        name,
        aliases,
        objective,
        expression,
        output,
        unit,
        expected,
        source,
    ) in enumerate(
        (
            (
                "bond_price",
                "Bond price",
                ("fixed coupon bond", "bond valuation"),
                "Value coupons and face at a constant yield",
                "P = sum(payment[t] / (1 + yield_rate)^t)",
                "price",
                "amount",
                100.0,
                "A single redemption of 121 discounted for two periods",
            ),
            (
                "duration",
                "Modified duration",
                ("bond duration", "yield sensitivity"),
                "Estimate fractional price sensitivity to a yield change",
                "D = -P' / P",
                "modified duration",
                "periods",
                2 / 1.1,
                "Two-period zero coupon duration is 2 / 1.1",
            ),
            (
                "convexity",
                "Bond convexity",
                ("yield curvature",),
                "Estimate second order bond price sensitivity",
                "C = P'' / P",
                "convexity",
                "periods squared",
                6 / 1.21,
                "Two-period zero coupon convexity is 2 times 3 / 1.21",
            ),
        )
    ):
        method = Method(
            key,
            name,
            aliases,
            objective,
            expression,
            terms,
            output,
            unit,
            (*discount, "Redemption at par", "Valuation on a coupon date"),
            constraints,
            limits,
            debug,
        )
        extra = (
            ()
            if order
            else (
                Case(
                    "Par",
                    {"face": 100, "coupon": 0.04, "yield_rate": 0.04, "periods": 4},
                    100.0,
                    "Yield equals coupon at issue",
                ),
            )
        )
        _install(
            registry,
            method,
            partial(_present, bond=True, order=order),
            partial(_backward, bond=True, order=order),
            (
                (
                    "Discounted payment moments",
                    (
                        "Sum discounted coupons and principal",
                        "Weight present values by period and divide by price times gross yield",
                        "Weight present values by t(t+1) and divide by price times squared gross yield",
                    )[order],
                    "O(n) time and space",
                ),
                (
                    "Differentiated backward recursion",
                    "Roll price P back by gross yield g, then set d=(d-P)/g and dd=(dd-2d)/g",
                    "O(n) time and space",
                ),
            ),
            Case("Zero coupon", examples, expected, source),
            *extra,
        )


def _sample_methods(registry: Registry) -> None:
    vector = (Parameter("returns", "periodic decimal", "vector"),)
    paired = (
        Parameter("x", "periodic decimal", "vector"),
        Parameter("y", "periodic decimal", "vector"),
    )
    mixture = (*paired, Parameter("weight", "fraction in x"))
    sample = {"returns": (-0.1, 0, 0.1)}
    joint = {"x": (-0.2, 0, 0.2), "y": (0.1, 0, -0.1)}
    line = {"x": (1, 2, 3), "y": (3, 5, 7)}
    specs = (
        (
            "mean",
            "mean",
            "Arithmetic mean",
            ("average return", "sample mean"),
            "Estimate the center of one return series",
            "sum(returns) / n",
            vector,
            "mean return",
            "return",
            Case("Symmetric sample", sample, 0.0, "Opposite returns cancel"),
        ),
        (
            "variance",
            "variance",
            "Sample variance",
            ("return variance",),
            "Estimate dispersion of a single series",
            "sum((returns - mean)^2) / (n - 1)",
            vector,
            "variance",
            "return squared",
            Case("Centered sample", sample, 0.01, "Two squared offsets of 0.01 divided by two"),
        ),
        (
            "covariance",
            "covariance",
            "Sample covariance",
            ("co-movement", "cov"),
            "Measure joint movement of two aligned series",
            "sum((x - mean_x) * (y - mean_y)) / (n - 1)",
            paired,
            "covariance",
            "return squared",
            Case("Affine pair", line, 2.0, "Twice the unit sample variance of x"),
        ),
        (
            "portfolio",
            "portfolio_variance",
            "Portfolio variance",
            ("two asset risk", "portfolio risk"),
            "Compute dispersion of a fixed weight two asset portfolio",
            "var(weight * x + (1 - weight) * y)",
            mixture,
            "variance",
            "return squared",
            Case(
                "Equal weights",
                {**joint, "weight": 0.5},
                0.0025,
                "Mixture has two offsets of magnitude 0.05",
            ),
        ),
        (
            "minimum",
            "min_variance_weight",
            "Minimum variance weight",
            ("minimum risk allocation", "portfolio optimization"),
            "Minimize two asset portfolio variance without short selling",
            "clip((var(y) - cov(x,y)) / var(x-y), 0, 1)",
            paired,
            "weight in x",
            "fraction",
            Case(
                "Matching offsets", joint, 1 / 3, "One third in x exactly offsets the returns of y"
            ),
        ),
        (
            "slope",
            "regression_slope",
            "Regression slope",
            ("OLS coefficient", "beta", "linear regression slope"),
            "Fit the slope of y on x with an intercept",
            "cov(x,y) / var(x)",
            paired,
            "slope",
            "ratio",
            Case("Exact line", line, 2.0, "Each step in x raises y by two"),
        ),
        (
            "intercept",
            "regression_intercept",
            "Regression intercept",
            ("OLS intercept", "alpha"),
            "Fit a linear intercept for y on x",
            "mean_y - slope * mean_x",
            paired,
            "intercept",
            "return",
            Case("Exact line", line, 1.0, "Extending the line to x equals zero gives one"),
        ),
    )
    for target, key, name, aliases, objective, expression, params, output, unit, case in specs:
        assumptions: tuple[str, ...] = ("Observations carry equal weight",)
        constraints: tuple[str, ...] = ("Historical sample",)
        if params != vector:
            assumptions += ("Series are aligned to identical periods",)
        if target in ("minimum", "portfolio"):
            constraints += ("Long only", "Fully invested")
        if target in ("slope", "intercept"):
            constraints += ("Ordinary least squares with intercept",)
        if target in ("variance", "portfolio", "covariance"):
            assumptions += ("Sample denominator n minus one",)
        method = Method(
            key,
            name,
            aliases,
            objective,
            expression,
            params,
            output,
            unit,
            assumptions,
            constraints,
            ("Historical sample only", "No missing observations or annualization"),
            "Check pair ordering, duplicate periods, decimals, constant predictors and sample size.",
        )
        _install(
            registry,
            method,
            partial(_sample, target=target),
            partial(_moments, target=target),
            (
                (
                    "Centered sample arithmetic" if target != "mean" else "Compensated summation",
                    expression,
                    "O(n) time and space",
                ),
                (
                    "Online rational moments",
                    "Update means and centered products per observation, then use the requested moment identity",
                    "O(n) time and O(1) additional space after validation",
                ),
            ),
            case,
        )


def _other_methods(registry: Registry) -> None:
    for average in (False, True):
        key = "expected_shortfall" if average else "value_at_risk"
        method = Method(
            key,
            "Historical expected shortfall" if average else "Historical value at risk",
            ("ES", "CVaR", "tail average loss") if average else ("VaR", "loss quantile"),
            "Average loss in the worst probability mass"
            if average
            else "Estimate a discrete loss percentile",
            "VaR + mean(max(loss - VaR, 0)) / (1 - confidence)"
            if average
            else "quantile(-returns, confidence)",
            (
                Parameter("returns", "periodic decimal", "vector"),
                Parameter("confidence", "fraction"),
            ),
            "expected shortfall" if average else "value at risk",
            "loss fraction",
            ("Loss equals negative return", "Equally probable historical observations"),
            ("Fractional tail mass" if average else "Left empirical quantile",),
            (
                "No extrapolation beyond the sample",
                "An all-gain sample can produce a negative loss",
            ),
            "Check the sign, confidence level, observation horizon and ties at the cutoff.",
        )
        data = {"returns": (-0.10, -0.04, 0, 0.02, 0.08), "confidence": 0.7}
        _install(
            registry,
            method,
            partial(_tail, average=average, reference=False),
            partial(_tail, average=average, reference=True),
            (
                (
                    "Descending losses",
                    "Take whole worst losses and a fractional boundary"
                    if average
                    else "Index descending losses at floor(n times tail probability)",
                    "O(n log n) time and O(n) space",
                ),
                (
                    "Empirical distribution",
                    "Find the first ascending cumulative mass at confidence"
                    + (" and add the mean excess divided by tail probability" if average else ""),
                    "O(n log n) time and O(n) space",
                ),
            ),
            Case(
                "Partial last observation",
                data,
                0.08 if average else 0.04,
                "The worst 1.5 observations contain 0.10 and half of 0.04"
                if average
                else "The fourth of five ascending losses is 0.04",
            ),
        )

    method = Method(
        "call_price",
        "European call price",
        ("Black Scholes", "BSM", "call option"),
        "Value the right to buy at expiry without dividends",
        "spot * N(d1) - strike * exp(-rate * time) * N(d2)",
        (
            Parameter("spot", "amount"),
            Parameter("strike", "amount"),
            Parameter("rate", "continuous annual decimal"),
            Parameter("time", "years"),
            Parameter("volatility", "annual decimal"),
        ),
        "option price",
        "amount",
        ("Lognormal terminal price", "Constant volatility and rate", "No dividends"),
        ("European exercise",),
        ("No transaction costs or volatility surface", "Finite numerical integration window"),
        "Use years and annual continuous rates. At expiry compare intrinsic value.",
    )
    _install(
        registry,
        method,
        partial(_call, reference=False),
        partial(_call, reference=True),
        (
            (
                "Black Scholes normal tails",
                "Use erf at zero-rate parity, otherwise subtract complementary normal-tail terms",
                "O(1) time and space",
            ),
            (
                "Discounted payoff integral",
                "Apply Simpson integration over the positive payoff region with 4096 panels",
                "O(panels) time and O(1) additional space",
            ),
        ),
        Case(
            "At the money",
            {"spot": 100, "strike": 100, "rate": 0, "time": 1, "volatility": 0.2},
            7.9655674554058,
            "100 times erf(0.1 divided by square root of two)",
        ),
        Case(
            "Expiry",
            {"spot": 105, "strike": 100, "rate": 0.02, "time": 0, "volatility": 0.4},
            5,
            "Immediate exercise payoff",
        ),
    )

    method = Method(
        "current_ratio",
        "Current ratio",
        ("liquidity ratio", "working capital ratio"),
        "Compare current assets with current liabilities",
        "assets / liabilities",
        (Parameter("assets", "amount"), Parameter("liabilities", "amount")),
        "current ratio",
        "ratio",
        ("Same currency, scale and reporting date",),
        ("Positive liabilities",),
        ("Asset quality and collection timing are omitted",),
        "Confirm both balances are current and reported in the same units.",
    )
    _install(
        registry,
        method,
        partial(_ratio, reference=False),
        partial(_ratio, reference=True),
        (
            ("Division", "Divide current assets by current liabilities", "O(1) time and space"),
            (
                "Decimal quotient",
                "Divide exact binary inputs at 80 decimal digits, then round once",
                "O(1) time and space at fixed precision",
            ),
        ),
        Case(
            "Small balance sheet",
            {"assets": 36, "liabilities": 24},
            1.5,
            "Three units cover two units",
        ),
    )


def default_registry() -> Registry:
    """Create an independent registry. Edits cannot alter another caller's defaults."""
    registry = Registry()
    _cash_methods(registry)
    _sample_methods(registry)
    _other_methods(registry)
    return registry


@lru_cache(maxsize=1)
def _builtin() -> Registry:
    return default_registry()
