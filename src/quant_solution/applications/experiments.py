"""Reproducible, local error studies. Review sees observations, never adjudication labels."""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from types import MappingProxyType

from ..project import fingerprint
from .methods import Method, Number, _clean, _number, _text, compute, default_registry

_MAX_CASES = 128
_MAX_OUTPUT = 1e20
_STEP = 0.01


@dataclass(frozen=True)
class Observation:
    """Amounts are as transcribed. Unit labels come from the observed source."""

    id: str
    method: str
    values: Mapping[str, object]
    reported: float | None
    threshold: float
    materiality: float
    units: Mapping[str, str] = field(default_factory=dict)
    exposure: float = 1.0


@dataclass(frozen=True)
class Review:
    id: str
    method: str
    score: float
    reasons: tuple[str, ...]
    recomputed: float | None
    proposal: float | None
    critical_input: str | None
    sensitivity: float | None
    amplification: float | None
    stress_range: tuple[float, float] | None


@lru_cache(maxsize=1)
def _definitions() -> dict[str, Method]:
    return {m.key: m for m in default_registry().methods}


def _integer(value: int, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Expected a bounded integer")
    return value


def _seed(seed: int) -> int:
    return _integer(seed, 0, 2**32 - 1)


def _snapshot(observations: Sequence[Observation]) -> tuple[Observation, ...]:
    if type(observations) not in (list, tuple) or not 1 <= len(observations) <= _MAX_CASES:
        raise ValueError("Expected a nonempty list or tuple of up to 128 observations")
    rows = []
    seen = set()
    for row in observations:
        if (
            not isinstance(row, Observation)
            or _text(row.id, 80) in seen
            or _text(row.method, 48) not in _definitions()
        ):
            raise ValueError("Unknown method or duplicate observation")
        seen.add(row.id)
        materiality = _number(row.materiality)
        exposure = _number(row.exposure)
        if materiality < 1e-12 or exposure <= 0:
            raise ValueError("Expected positive exposure and materiality of at least 1e-12")
        values = _clean(row.values)
        units = row.units
        if (
            not isinstance(units, Mapping)
            or len(units) > len(values)
            or any(key not in values for key in units)
        ):
            raise ValueError("Units require a supplied input")
        labels = {k: _text(u, 80) for k, u in units.items()}
        reported = None if row.reported is None else _number(row.reported, _MAX_OUTPUT)
        rows.append(
            Observation(
                row.id,
                row.method,
                MappingProxyType(values),
                reported,
                _number(row.threshold),
                materiality,
                MappingProxyType(labels),
                exposure,
            )
        )
    return tuple(rows)


def _scale(value: Number, multiplier: float) -> Number:
    return tuple(x * multiplier for x in value) if isinstance(value, tuple) else value * multiplier


def _convert(value: Number, factor: Fraction) -> Number:
    """Apply the unit ratio to the stated decimal, rounding only once to binary64."""

    def change(x: float) -> float:
        converted = float(Fraction(str(x)) * factor)
        if converted == 0 and x != 0:
            raise ValueError("Unit conversion underflow")
        return converted

    return tuple(change(x) for x in value) if isinstance(value, tuple) else change(value)


def _canonical(row: Observation) -> tuple[dict[str, Number], bool]:
    method = _definitions()[row.method]
    expected = {p.name: p.unit for p in method.parameters}
    values = _clean(row.values)
    converted = False
    for name, unit in row.units.items():
        target = expected.get(name)
        if target is None:
            raise ValueError("Unknown parameter")
        if unit == target:
            continue
        if target == "amount" and unit in ("thousands", "millions"):
            factor = Fraction(1_000 if unit == "thousands" else 1_000_000)
        elif ("decimal" in target or target == "fraction") and unit in ("percent", "basis points"):
            factor = Fraction(1, 100 if unit == "percent" else 10_000)
        else:
            raise ValueError("Unsupported unit conversion")
        values[name] = _convert(values[name], factor)
        converted = True
    return values, converted


def _checked(method: str, values: Mapping[str, object], row: Observation | None = None) -> float:
    direct = compute(method, values)
    reference = compute(method, values, implementation="reference")
    if not math.isclose(direct, reference, rel_tol=1e-8, abs_tol=0):
        raise ValueError("Independent estimates disagree")
    if row is None:
        return _number(reference, _MAX_OUTPUT)
    # A tiny error relative to the amount can still flip the review decision.
    limit = Fraction(str(row.materiality))
    if (
        _crosses(direct, reference, row.threshold)
        or abs(_difference(direct, reference)) >= limit
        or (
            row.reported is not None
            and (abs(_difference(direct, row.reported)) >= limit)
            != (abs(_difference(reference, row.reported)) >= limit)
        )
    ):
        raise ValueError("Independent estimates disagree")
    return _number(reference, _MAX_OUTPUT)


def _stress(
    row: Observation, values: dict[str, Number], base: float
) -> tuple[str | None, float | None, float | None, tuple[float, float]]:
    """One-at-a-time shocks. A full vector moves as one declared input."""
    low = high = base
    sensitivity = None
    strongest = None
    amplification = None
    for param in _definitions()[row.method].parameters:
        original = values[param.name]
        for direction in (-1, 1):
            if param.shape == "integer" and isinstance(original, float) and original:
                change: Number = original + direction
                fraction = 1 / abs(original)
            else:
                change = _scale(original, 1 + direction * _STEP)
                fraction = _STEP
            if change == original:
                continue
            try:
                value = _checked(row.method, {**values, param.name: change}, row)
            except ValueError:
                continue
            low = min(low, value)
            high = max(high, value)
            delta = abs(value - base)
            if sensitivity is None or delta > sensitivity:
                strongest = param.name
                sensitivity = delta
            ratio = delta / max(abs(base), row.materiality) / fraction
            amplification = ratio if amplification is None else max(amplification, ratio)
    return strongest, sensitivity, amplification, (low, high)


def _difference(a: float, b: float) -> Fraction:
    """Compare the declared decimals before rounding the signed difference."""
    return Fraction(str(a)) - Fraction(str(b))


def _crosses(a: float, b: float, threshold: float) -> bool:
    return (a >= threshold) != (b >= threshold)


def _review(row: Observation) -> Review:
    reasons = []
    try:
        values, converted = _canonical(row)
        checked = _checked(row.method, values, row)
    except ValueError:
        # Missing information is a reason for review, never an imputation rule.
        return Review(
            row.id,
            row.method,
            4.0,
            ("requires input or model review",),
            None,
            None,
            None,
            None,
            None,
            None,
        )
    score = 0.0
    if converted:
        reasons.append("declared unit conversion")
        score += 1
    proposal = None
    if row.reported is None:
        reasons.append("absent result")
        score += 4
        proposal = checked
    elif (
        _crosses(checked, row.reported, row.threshold)
        or abs(_difference(checked, row.reported)) >= Fraction(str(row.materiality))
        or not math.isclose(row.reported, checked, rel_tol=1e-8, abs_tol=1e-8)
    ):
        reasons.append("arithmetic discrepancy")
        gap = abs(checked - row.reported) / row.materiality
        score += 2 + min(6.0, math.log1p(gap))
        proposal = checked
        if _crosses(checked, row.reported, row.threshold):
            reasons.append("threshold crossing on recomputation")
            score += 2
    critical, sensitivity, amplification, bounds = _stress(row, values, checked)
    if _crosses(*bounds, row.threshold):
        reasons.append("threshold crossing under stress")
        score += 1
    if sensitivity is not None:
        score += sensitivity / (sensitivity + row.materiality)
    return Review(
        row.id,
        row.method,
        score,
        tuple(reasons),
        checked,
        proposal,
        critical,
        sensitivity,
        amplification,
        bounds,
    )


def prioritize(observations: Sequence[Observation]) -> tuple[Review, ...]:
    """Recompute from observed evidence. Proposals always require human review."""
    rows = _snapshot(observations)
    return tuple(sorted((_review(r) for r in rows), key=lambda x: (-x.score, x.id)))


def _ratio(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    result = numerator / denominator
    return result if math.isfinite(result) else None


def _ranks(
    rows: tuple[Observation, ...], references: dict[str, float]
) -> tuple[dict[str, int], int, int]:
    # Equal values receive the same rank. Only like methods with numeric results compete.
    numeric = [r for r in rows if r.reported is not None]
    changes = {r.id: 0 for r in numeric}
    inversions = pairs = 0

    def order(a: float, b: float) -> int:
        return 0 if math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12) else 1 if a > b else -1

    for a, b in combinations(numeric, 2):
        if a.method != b.method or a.reported is None or b.reported is None:
            continue
        before = order(references[a.id], references[b.id])
        after = order(a.reported, b.reported)
        changes[a.id] += int(after < 0) - int(before < 0)
        changes[b.id] += int(after > 0) - int(before > 0)
        pairs += 1
        inversions += int(before * after < 0)
    return changes, inversions, pairs


def _budget(ids: list[str], cases: dict[str, dict], budget: int, total_material: int) -> dict:
    selected = [cases[k] for k in ids[:budget]]
    found = sum(bool(c["material"]) for c in selected)
    corrected = sum(c["corrected"] for c in selected)
    harmed = sum(c["worsened"] for c in selected)
    return {
        "ids": ids[:budget],
        "reviews": budget,
        "material_found": found,
        "reversals_found": sum(bool(c["decision_reversal"]) for c in selected),
        "proposed": sum(c["proposal"] is not None for c in selected),
        "corrected": corrected,
        "missing_restored": sum(c["corrected"] and c["reported"] is None for c in selected),
        "reversals_resolved": sum(c["reversal_resolved"] for c in selected),
        "worsened": harmed,
        "corrections_per_budget": _ratio(corrected, budget),
        "precision": _ratio(found, budget),
        "recall": _ratio(found, total_material),
    }


def evaluate(
    observations: Sequence[Observation],
    references: Mapping[str, float],
    *,
    budget: int,
    seed: int = 1729,
) -> dict:
    """Evaluate reported outputs against caller-adjudicated values, after freezing review."""
    rows = _snapshot(observations)
    _integer(budget, 0, len(rows))
    _seed(seed)
    ranked = prioritize(rows)
    # No reference, injection type or clean input participates above this line.
    if (
        not isinstance(references, Mapping)
        or len(references) != len(rows)
        or any(r.id not in references for r in rows)
    ):
        raise ValueError("Provide exactly one independent value per observation")
    expected = {r.id: _number(references[r.id], _MAX_OUTPUT) for r in rows}
    changes, inversions, pairs = _ranks(rows, expected)
    by_id = {r.id: r for r in rows}
    cases: dict[str, dict] = {}
    for review in ranked:
        row = by_id[review.id]
        truth = expected[row.id]
        original = row.reported
        limit = Fraction(str(row.materiality))
        exact = None if original is None else _difference(original, truth)
        delta = None if exact is None else float(exact)
        absolute = None if delta is None else abs(delta)
        relative = None if absolute is None else _ratio(absolute, abs(truth))
        material = None if exact is None else abs(exact) >= limit
        reversal = None if original is None else _crosses(original, truth, row.threshold)
        proposal = review.proposal
        proposed_gap = None if proposal is None else abs(_difference(proposal, truth))
        after = None if proposed_gap is None else float(proposed_gap)
        restored = (
            proposed_gap is not None
            and proposed_gap < limit
            and (material is True or original is None)
        )
        worsened = after is not None and absolute is not None and after > absolute + 1e-12
        cases[row.id] = {
            **asdict(review),
            "reported": original,
            "reference": truth,
            "threshold": row.threshold,
            "materiality": row.materiality,
            "exposure": row.exposure,
            "absolute_error": absolute,
            "relative_error": relative,
            "material": material,
            "decision_reversal": reversal,
            "reversal_resolved": reversal is True
            and proposal is not None
            and not _crosses(proposal, truth, row.threshold),
            "rank_change": changes.get(row.id),
            "propagated_change": None if delta is None else delta * row.exposure,
            "proposal_error": after,
            "corrected": restored,
            "worsened": worsened,
        }
    material_total = sum(bool(c["material"]) for c in cases.values())
    numeric = sum(r.reported is not None for r in rows)
    reversals = sum(bool(c["decision_reversal"]) for c in cases.values())
    shuffled = sorted(cases)
    random.Random(seed).shuffle(shuffled)
    policy = _budget(list(cases), cases, budget, material_total)
    baseline = _budget(shuffled, cases, budget, material_total)
    expected_random = budget * material_total / len(rows)
    possible = sum(c["corrected"] for c in cases.values())
    curve = []
    for size in sorted({0, 1, budget, len(rows) // 4, len(rows) // 2, len(rows)}):
        targeted = _budget(list(cases), cases, size, material_total)
        random_order = _budget(shuffled, cases, size, material_total)
        curve.append(
            {
                "budget": size,
                "prioritized_corrected": targeted["corrected"],
                "shuffled_corrected": random_order["corrected"],
                "expected_random_corrected": possible * size / len(rows),
                "prioritized_material": targeted["material_found"],
                "shuffled_material": random_order["material_found"],
                "expected_random_material": size * material_total / len(rows),
                "prioritized_worsened": targeted["worsened"],
            }
        )
    return {
        "origin": "caller-supplied",
        "seed": seed,
        "budget": budget,
        "count": len(rows),
        "scorable": numeric,
        "missing_outputs": len(rows) - numeric,
        "material_errors": material_total,
        "decision_reversals": reversals,
        "reversal_rate": _ratio(reversals, numeric),
        "rank_changes": sum(delta != 0 for delta in changes.values()),
        "inversions": inversions,
        "comparable_pairs": pairs,
        "prioritized": policy,
        "shuffled": baseline,
        "budget_curve": curve,
        "expected_random_material": expected_random,
        "material_lift": _ratio(policy["material_found"], expected_random),
        "cases": list(cases.values()),
    }


def simulate_call(values: Mapping[str, object], *, seed: int = 1729, pairs: int = 2048) -> dict:
    """Antithetic Monte Carlo, with independent pairs as the sampling units."""
    rng = random.Random(_seed(seed))
    _integer(pairs, 2, 20000)
    clean = _clean(values)
    target = _checked("call_price", clean)
    scalars = {k: v for k, v in clean.items() if isinstance(v, float)}
    spot = scalars["spot"]
    cost = scalars["strike"] * math.exp(-scalars["rate"] * scalars["time"])
    width = scalars["volatility"] * math.sqrt(scalars["time"])
    center = -(width**2) / 2
    samples = []
    for _ in range(pairs):
        z = math.sqrt(-2 * math.log(1 - rng.random())) * math.cos(math.tau * rng.random())
        up = max(0.0, spot * math.exp(center + width * z) - cost)
        down = max(0.0, spot * math.exp(center - width * z) - cost)
        samples.append((up + down) / 2)
    estimate = statistics.fmean(samples)
    error = statistics.stdev(samples) / math.sqrt(pairs)
    return {
        "seed": seed,
        "pairs": pairs,
        "draws": 2 * pairs,
        "inputs": scalars,
        "reference": target,
        "estimate": estimate,
        "standard_error": error,
        "absolute_error": abs(estimate - target),
        "standardized_error": _ratio(estimate - target, error),
        "approximate_95_percent_interval": (estimate - 1.96 * error, estimate + 1.96 * error),
    }


def _invent(method: str, rng: random.Random) -> tuple[dict[str, Number], float, float, float]:
    """Generate inputs and fix the threshold, materiality and exposure before injection."""
    if method == "npv":
        flows = (-100.0, *(rng.uniform(30, 52) for _ in range(3)))
        return {"cashflows": flows, "rate": rng.uniform(0.03, 0.14)}, 0.0, 1.0, 10.0
    if method in ("bond_price", "duration", "convexity"):
        data: dict[str, Number] = {
            "face": 1000.0,
            "periods": float(rng.randint(3, 10)),
            "coupon": rng.uniform(0.02, 0.08),
            "yield_rate": rng.uniform(0.02, 0.08),
        }
        threshold, materiality = {
            "bond_price": (1000.0, 5.0),
            "duration": (5.0, 0.05),
            "convexity": (30.0, 0.5),
        }[method]
        return data, threshold, materiality, 10.0
    if method == "current_ratio":
        return {"assets": rng.uniform(70, 150), "liabilities": rng.uniform(70, 110)}, 1.2, 0.01, 1.0
    if method == "call_price":
        return (
            {
                "spot": rng.uniform(90, 110),
                "strike": 100.0,
                "time": 1.0,
                "rate": 0.03,
                "volatility": rng.uniform(0.12, 0.3),
            },
            8.0,
            0.2,
            100.0,
        )
    series = tuple(rng.uniform(-0.1, 0.13) for _ in range(12))
    if method in ("mean", "variance", "value_at_risk", "expected_shortfall"):
        data = {"returns": series}
        if method in ("value_at_risk", "expected_shortfall"):
            data["confidence"] = 0.8
        threshold, materiality = {
            "mean": (0.01, 0.002),
            "variance": (0.003, 0.0002),
            "value_at_risk": (0.05, 0.003),
            "expected_shortfall": (0.08, 0.003),
        }[method]
        return data, threshold, materiality, 1000.0
    data = {"x": series, "y": tuple(0.01 + 0.45 * x + rng.uniform(-0.05, 0.05) for x in series)}
    if method == "portfolio_variance":
        data["weight"] = 0.4
    threshold, materiality = {
        "covariance": (0.002, 0.0002),
        "portfolio_variance": (0.002, 0.0002),
        "min_variance_weight": (0.5, 0.01),
        "regression_slope": (0.5, 0.02),
        "regression_intercept": (0.01, 0.002),
    }[method]
    return data, threshold, materiality, 10.0


def _perturb(
    method: str, values: dict[str, Number], variant: int
) -> tuple[tuple[str, ...], dict[str, str], float | None]:
    """Controlled transcription mistakes. No arbitrary expression is evaluated."""
    labels: tuple[str, ...] = ()
    units: dict[str, str] = {}
    if variant < 0:
        return labels, units, compute(method, values)
    if method == "npv":
        flows = values["cashflows"]
        rate = values["rate"]
        assert isinstance(flows, tuple) and isinstance(rate, float)
        if variant == 0:
            values["cashflows"] = (-flows[0], *flows[1:])
            labels = ("sign",)
        else:
            labels = ("missing-exponent",)
            if variant == 2:
                rate *= 10
                values["rate"] = rate
                labels += ("decimal", "interacting")
            return labels, units, flows[0] + math.fsum(flows[1:]) / (1 + rate)
    elif method == "bond_price":
        labels = ("units",)
        values["face"] = _scale(values["face"], 0.001)
        units["face"] = "thousands"
    elif method == "duration":
        labels = ("percentage",)
        values["yield_rate"] = _scale(values["yield_rate"], 100.0)
        units["yield_rate"] = "percent"
    elif method == "convexity":
        labels = ("periods",)
        periods = values["periods"]
        assert isinstance(periods, float)
        values["periods"] = periods + 1
    elif method == "mean":
        labels = ("decimal",)
        series = values["returns"]
        assert isinstance(series, tuple)
        values["returns"] = (series[0] * 10, *series[1:])
    elif method in ("variance", "covariance"):
        labels = ("corrupted-table",)
        column = "returns" if method == "variance" else "y"
        series = values[column]
        assert isinstance(series, tuple)
        # Duplicate a cell, or lose one row in just one of two paired columns.
        values[column] = (series[1], *series[1:]) if method == "variance" else series[:-1]
    elif method == "portfolio_variance":
        x, y, w = values["x"], values["y"], values["weight"]
        assert isinstance(x, tuple) and isinstance(y, tuple) and isinstance(w, float)
        # The observed worksheet omitted the cross term.
        return (
            ("formula-transcription",),
            units,
            w * w * statistics.variance(x) + (1 - w) ** 2 * statistics.variance(y),
        )
    elif method in ("min_variance_weight", "regression_slope", "regression_intercept"):
        labels = ("swapped-variables",)
        values["x"], values["y"] = values["y"], values["x"]
        if method == "regression_intercept":
            labels += ("sign", "interacting")
            values["y"] = _scale(values["y"], -1)
    elif method == "value_at_risk":
        labels = ("percentage",)
        values["confidence"] = 80.0
        units["confidence"] = "percent"
    elif method == "expected_shortfall":
        return ("formula-transcription",), units, compute("value_at_risk", values)
    elif method == "call_price":
        labels = ("missing-assumption",)
        del values["volatility"]
    elif method == "current_ratio":
        labels = ("swapped-variables",)
        values["assets"], values["liabilities"] = values["liabilities"], values["assets"]
    else:
        raise ValueError("No declared perturbation for this method")
    try:
        reported: float | None = compute(method, values)
    except ValueError:
        reported = None
    return labels, units, reported


def synthetic(
    seed: int = 1729,
) -> tuple[tuple[Observation, ...], dict[str, float], dict[str, tuple[str, ...]]]:
    """Four independent cases per method. The second and third outputs are evaluation-only."""
    rng = random.Random(_seed(seed))
    identifiers = random.Random(seed ^ 0x83A927D4)
    rows = []
    expected = {}
    labels = {}
    for method in _definitions():
        for variant in range(-1, 3):
            key = f"item-{identifiers.getrandbits(80):020x}"
            values, threshold, materiality, exposure = _invent(method, rng)
            expected[key] = _checked(method, values)
            labels[key], units, reported = _perturb(method, values, variant)
            rows.append(
                Observation(key, method, values, reported, threshold, materiality, units, exposure)
            )
    identifiers.shuffle(rows)
    return tuple(rows), expected, labels


def benchmark(*, seed: int = 1729, budget: int = 6) -> dict:
    """Score invented mistakes and controls, keeping known error labels out of prioritization."""
    _seed(seed)
    _integer(budget, 0, 4 * len(_definitions()))
    rows, expected, labels = synthetic(seed)
    report = evaluate(rows, expected, budget=budget, seed=seed)
    # Same observations and outcomes, but remove the unit annotations before recomputing.
    unlabelled = evaluate(
        tuple(replace(row, units={}) for row in rows), expected, budget=budget, seed=seed
    )
    for case in report["cases"]:
        case["injections"] = labels[case["id"]]
    counts = {
        tag: sum(tag in group for group in labels.values())
        for tag in sorted({tag for group in labels.values() for tag in group})
    }
    breakdown = {}
    chosen = set(report["prioritized"]["ids"])
    for tag in counts:
        matching = [c for c in report["cases"] if tag in c["injections"]]
        breakdown[tag] = {
            "count": len(matching),
            "missing": sum(c["reported"] is None for c in matching),
            "material": sum(bool(c["material"]) for c in matching),
            "reversals": sum(bool(c["decision_reversal"]) for c in matching),
            "reviewed": sum(c["id"] in chosen for c in matching),
            "corrected_in_budget": sum(c["id"] in chosen and c["corrected"] for c in matching),
        }
    report.update(
        origin="synthetic",
        by_injection=breakdown,
        without_unit_evidence=unlabelled["prioritized"],
        version=1,
        fixture_digest=fingerprint([asdict(r) for r in rows]),
        references_digest=fingerprint(expected),
        labels_digest=fingerprint(labels),
        methods=len(_definitions()),
        injected=sum(bool(label) for label in labels.values()),
        controls=sum(not label for label in labels.values()),
        injection_counts=counts,
        simulation=simulate_call(
            {"spot": 100, "strike": 100, "time": 1, "rate": 0.03, "volatility": 0.2}, seed=seed
        ),
        limitations=(
            "Only invented transcriptions and controls.",
            "Observed inputs can agree with a wrong calculation when a source value is wrong.",
            "Proposals are scored against held-out values and require human review.",
            "An assigned threshold describes the exercise only.",
            "Some cases have more than one injection. Categories overlap.",
        ),
    )
    return report
