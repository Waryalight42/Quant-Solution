"""Serial, offline Quant Solution benchmarks with frozen synthetic datasets."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import struct
import sys
import tracemalloc
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from ..acquisition import demo
from ..acquisition.jobs import Queue, decode_page
from ..acquisition.permissions import Action, Decision
from ..acquisition.pipeline import Catalogue
from ..acquisition.queries import plan
from ..applications import experiments, methods
from ..documents.detection import detect
from ..documents.library import Library, scope
from ..project import Project, fingerprint
from ..verification.math import compare as check_math

SEED = 1729
_SCHEMA = 1
# Independent of timing and environment. Re-pin only after a dataset review.
_FROZEN = "cc5252824f8a291d2d6c44f5a3d25a0c931cb5c5a925656d308307f0e40a2556"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")


@dataclass(frozen=True)
class Trial:
    """A fresh disposable workspace. Keep all persistent writes here."""

    directory: Path
    seed: int


@dataclass(frozen=True)
class Case:
    """An explicitly registered local workload with independently specified counts."""

    name: str
    unit: str
    items: int
    inputs: object
    labels: object
    expected: Mapping[str, int]
    measure: Callable[[Trial], Mapping[str, int]]
    requires: tuple[str, ...] = ()

    def entry(self) -> dict:
        if (
            not all(isinstance(s, str) and _NAME.fullmatch(s) for s in (self.name, self.unit))
            or type(self.items) is not int
            or not 1 <= self.items <= 10**9
            or not callable(self.measure)
            or not isinstance(self.requires, tuple)
            or not all(
                isinstance(p, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", p)
                for p in self.requires
            )
        ):
            raise ValueError("Invalid benchmark specification")
        expected = _counts(self.expected)
        return {
            "name": self.name,
            "unit": self.unit,
            "items": self.items,
            "requires": list(self.requires),
            "inputs_sha256": fingerprint(self.inputs),
            "labels_sha256": fingerprint({"references": self.labels, "expected": expected}),
            "expected": expected,
        }


def _counts(values: Mapping[str, int]) -> dict[str, int]:
    if (
        not isinstance(values, Mapping)
        or not 1 <= len(values) <= 64
        or any(
            not isinstance(k, str)
            or not _NAME.fullmatch(k)
            or type(v) is not int
            or not 0 <= v < 2**53
            for k, v in values.items()
        )
    ):
        raise ValueError("Expected bounded nonnegative count metrics")
    return dict(values)


# A newly authored note linked to a metadata observation, never downloaded.
_QUERY = "clockwork harvests"
_NOTE = (
    "Ledger illustration\nA = 450\nL = 300\nR = 0.15\nQ = 450 / 300\n"
    "s = -0.025\nt = 1.04^2\nAmounts in dollars"
)
_TARGETS = ("A = 450", "L = 300", "R = 0.15", "Q = 450 / 300", "s = -0.025", "t = 1.04^2")
# One accurate control and one internally consistent transcription with a lost zero.
_CONTROLS = ((250, 400, 0.625), (60, 500, 0.12))
_REFERENCES = {"q0": 1.5, "q1": 0.625, "q2": 1.2}
_FLOW = {
    "observations": 5,
    "groups": 3,
    "versions": 3,
    "works": 2,
    "relations_correct": 1,
    "revisions_correct": 1,
    "attempts": 4,
    "uncertain": 1,
    "replay_unchanged": 1,
    "download_denied": 1,
    "extraction_denied_before_grant": 1,
    "linked": 1,
    "lines": 8,
    "exact_formulas": 6,
    "extra_formulas": 0,
    "valid_spans": 6,
    "reported_ratio_refuted": 1,
    "ratio_solved": 1,
    "reversals": 2,
    "corrections": 1,
    "residual_reversals": 1,
    "shuffled_corrections": 0,
}


def _pipeline(trial: Trial) -> dict[str, int]:
    project = Project(trial.directory, create=True)
    first = demo.discover(project, _QUERY)
    project = Project(trial.directory)
    replay = demo.discover(project, _QUERY)
    catalogue = Queue(project).catalogue(*replay["jobs"])
    publication = catalogue.history(("openalex", "W9911"))[-1]
    lib = Library(project)
    source = "independent-note"

    def allow(action: Action) -> None:
        lib.permissions.decide(
            scope(source),
            action,
            Decision.ALLOW,
            evidence="Original synthetic note",
            reason="Local exercise",
        )

    allow(Action.STORE)
    doc = lib.ingest(source, _NOTE.encode(), "text", reference=publication.id)
    denied = 0
    try:
        lib.extract(doc.id)
    except PermissionError:
        denied = 1
    allow(Action.EXTRACT)
    parsed = lib.extract(doc.id)
    rows = lib.observations(parsed.id)
    found = [(i, obs.region, f) for i, obs in enumerate(rows) for f in detect(obs.region)]
    hit = {i for i, _, f in found if 1 <= i <= len(_TARGETS) and f.raw == _TARGETS[i - 1]}
    fields = dict(f.raw.split(" = ", 1) for _, _, f in found if " = " in f.raw)
    data = (float(fields["A"]), float(fields["L"]), float(fields["R"]))
    observations = [
        experiments.Observation(
            id=f"q{i}",
            method="current_ratio",
            values={"assets": a, "liabilities": b},
            reported=r,
            threshold=1.0,
            materiality=0.01,
        )
        for i, (a, b, r) in enumerate((data, *_CONTROLS))
    ]
    solved = methods.solve("current_ratio", observations[0].values)
    reviewed = experiments.evaluate(observations, _REFERENCES, budget=1, seed=trial.seed)
    return {
        **{
            k: first[k]
            for k in ("observations", "groups", "versions", "works", "attempts", "uncertain")
        },
        "relations_correct": int(
            sorted(first["relationships"]) == ["correction-of", "is-preprint-of"]
        ),
        "revisions_correct": int(first["year_revisions"] == ["2024", "2025"]),
        "replay_unchanged": int(replay == first),
        "download_denied": int(first["download_denied"]),
        "extraction_denied_before_grant": denied,
        "linked": int(
            publication.record.doi == demo.PAPER
            and lib.history(source)[0].reference == publication.id
            and parsed.document == doc.id
            and all(lib.get(obs.id) == obs for obs in rows)
        ),
        "lines": len(rows),
        "exact_formulas": len(hit),
        "extra_formulas": len(found) - len(hit),
        "valid_spans": sum(
            r.raw[f.start : f.end] == f.raw and f.locator == r.locator for _, r, f in found
        ),
        "reported_ratio_refuted": int(
            check_math(fields["Q"], fields["R"]).status == "contradiction"
        ),
        "ratio_solved": int(solved.status == "solved" and solved.value == _REFERENCES["q0"]),
        "reversals": reviewed["decision_reversals"],
        "corrections": reviewed["prioritized"]["corrected"],
        "residual_reversals": reviewed["decision_reversals"]
        - reviewed["prioritized"]["reversals_resolved"],
        "shuffled_corrections": reviewed["shuffled"]["corrected"],
    }


_INVALID = (
    ("openalex", b'{"results": [], "results": []}'),
    ("openalex", b'{"results": [], "n": NaN}'),
    ("openalex", b"[]"),
    ("openalex", b"\xff"),
    ("openalex", b'{"results":['),
    ("openalex", b'{"results":[{"id":"W7","title":"Valid"},{"id":"W8","title":[1]}]}'),
    (
        "crossref",
        (
            b'{"message":{"items":[{"DOI":"10.99999/a","title":["Valid"]},'
            b'{"DOI":"10.99999/b","title":9}]}}'
        ),
    ),
)


def _malformed(trial: Trial) -> dict[str, int]:
    rejected = atomic = 0
    for provider, body in _INVALID:
        catalogue = Catalogue()
        try:
            catalogue.ingest(provider, _QUERY, decode_page(body))
        except (ValueError, TypeError):
            rejected += 1
            atomic += int(not catalogue.history())
    return {"rejected": rejected, "atomic": atomic}


_CLAIMS: tuple[tuple[str, str, dict[str, str], dict[str, str] | None], ...] = (
    ("0.1+0.2", "0.3", {}, None),
    ("-0.025", "0.025", {}, None),
    ("1.04^2", "1.0816", {}, None),
    ("sqrt(x^2)", "x", {"x": "real"}, None),
    ("x/x", "1", {"x": "real"}, None),
    ("1/0", "0", {}, None),
    ("x+1", "1+x", {"x": "real"}, None),
    ("x+1", "1+x", {"x": "real"}, {}),
    ("x+y", "y+x", {"x": "real", "y": "real"}, {"x": "m", "y": "s"}),
)
_VERDICTS = (
    "consistent",
    "contradiction",
    "consistent",
    "contradiction",
    "unresolved",
    "unresolved",
    "numerical",
    "unresolved",
    "contradiction",
)
_SYMBOLIC = (
    ("(x+2)^2", "x^2+4*x+4", {"x": "real"}, None),
    ("sqrt(x^2)", "x", {"x": "real"}, None),
    ("x/x", "1", {"x": "real"}, None),
)
_PROOFS = ("symbolic", "contradiction", "unresolved")


def _claims(trial: Trial, *, symbolic: bool = False) -> dict[str, int]:
    cases, labels = (_SYMBOLIC, _PROOFS) if symbolic else (_CLAIMS, _VERDICTS)
    answers = [
        check_math(a, b, assumptions=assumptions, units=units, symbolic=symbolic)
        for a, b, assumptions, units in cases
    ]
    return {
        "correct": sum(ans.status == truth for ans, truth in zip(answers, labels, strict=True)),
        "unsafe_confirmations": sum(
            ans.status in ("consistent", "symbolic") and truth not in ("consistent", "symbolic")
            for ans, truth in zip(answers, labels, strict=True)
        ),
        "counterexamples": sum(a.counterexample is not None for a in answers),
        "unresolved": sum(a.status == "unresolved" for a in answers),
    }


# Exact fractions computed independently from the exercise cash flows.
_PROBLEMS: tuple[tuple[str, dict[str, object]], ...] = (
    ("DCF", {"cashflows": [-100, 60, 60], "rate": 0.1}),
    ("bond_price", {"face": 1000, "coupon": 0.05, "yield_rate": 0.05, "periods": 5}),
    ("bond_price", {"face": 1000, "coupon": 0, "yield_rate": 0.1, "periods": 2}),
    ("mean", {"returns": [0.1, -0.2, 0.3, 0.2]}),
    ("current_ratio", {"assets": 0, "liabilities": 99}),
    ("current_ratio", {"assets": 123, "liabilities": 0}),
    ("DCF", {"cashflows": [25, -25], "rate": -1}),
    ("bond_price", {"face": 1000}),
)
_SOLUTIONS = (
    ("solved", 500, 121),
    ("solved", 1000, 1),
    ("solved", 100000, 121),
    ("solved", 1, 10),
    ("solved", 0, 1),
    ("outside-domain", None, None),
    ("outside-domain", None, None),
    ("missing-inputs", None, None),
)


def _numerical(trial: Trial) -> dict[str, int]:
    accurate = independent = withheld = statuses = 0
    for (method, data), (status, n, d) in zip(_PROBLEMS, _SOLUTIONS, strict=True):
        result = methods.solve(method, data)
        statuses += int(result.status == status)
        if n is None or d is None:
            withheld += int(result.value is None)
            continue
        target = n / d
        accurate += int(
            result.value is not None
            and math.isclose(result.value, target, rel_tol=1e-12, abs_tol=1e-12)
        )
        independent += int(
            len({c.implementation for c in result.calculations}) >= 2
            and all(
                c.value is not None and math.isclose(c.value, target, rel_tol=1e-12, abs_tol=1e-12)
                for c in result.calculations
            )
        )
    return {
        "correct_status": statuses,
        "within_tolerance": accurate,
        "two_implementations": independent,
        "withheld": withheld,
    }


# Inputs, reports and exercise boundaries are visible. Truth is held out of ranking.
_ROWS: tuple[tuple[str, dict[str, object], float | None, float, dict[str, str]], ...] = (
    ("current_ratio", {"assets": 0.72, "liabilities": 600}, 0.0012, 1, {"assets": "thousands"}),
    ("current_ratio", {"assets": 700, "liabilities": 1000}, 0.7, 1, {}),
    ("current_ratio", {"assets": 12, "liabilities": 100}, 0.12, 1, {}),
    ("current_ratio", {"assets": 80, "liabilities": 100}, None, 1, {}),
    ("mean", {"returns": [0.05, 0.15]}, 0.1, 0, {}),
    ("mean", {"returns": [-0.2, 0.1]}, 0.05, 0, {}),
    ("npv", {"cashflows": [-100, 121], "rate": 0.1}, -10, 0, {}),
    ("bond_price", {"face": 1000, "coupon": 0.05, "yield_rate": 0.05, "periods": 3}, 1000, 950, {}),
    ("current_ratio", {"assets": 8, "liabilities": 10}, 8, 1, {}),
)
_TRUTH = (1.2, 0.7, 1.2, 0.8, 0.1, -0.05, 10, 1000, 0.8)
_BUDGET = 3


def _impact(trial: Trial) -> dict[str, int]:
    rows = [
        experiments.Observation(f"row{i}", method, values, reported, threshold, 0.01, units)
        for i, (method, values, reported, threshold, units) in enumerate(_ROWS)
    ]
    refs = {f"row{i}": v for i, v in enumerate(_TRUTH)}
    impact = experiments.evaluate(rows, refs, budget=_BUDGET, seed=trial.seed)
    without = experiments.evaluate(
        [replace(row, units={}) for row in rows], refs, budget=_BUDGET, seed=trial.seed
    )
    ranked = impact["prioritized"]
    return {
        "material": impact["material_errors"],
        "missing": impact["missing_outputs"],
        "reversals": impact["decision_reversals"],
        "reviews": ranked["reviews"],
        "corrected": ranked["corrected"],
        "resolved": ranked["reversals_resolved"],
        "worsened": ranked["worsened"],
        "shuffled_corrected": impact["shuffled"]["corrected"],
        "without_units_resolved": without["prioritized"]["reversals_resolved"],
        "full_budget_without_units": without["budget_curve"][-1]["prioritized_corrected"],
        "full_budget_corrected": impact["budget_curve"][-1]["prioritized_corrected"],
    }


_PDF_HASH = "5443b636a18be2c14efc4cb26ab39be184a3a3fedc8cfeebfffd8819915130ec"


def _pdf(trial: Trial) -> dict[str, int]:
    from . import formula_fidelity

    result = formula_fidelity.benchmark()
    page = result["pdfplumber"]["page"]
    return {
        "same_pdf": int(result["fixture"] == _PDF_HASH),
        "text_exact": result["pypdf"]["exact_lines"],
        "localized": page["detected"],
        "localized_exact": page["exact"],
        "false_alarms": page["false_alarms"],
    }


def _builtins() -> tuple[Case, ...]:
    from .formula_fidelity import labels

    replay = [
        hashlib.sha256(demo.fixtures(plan(provider, _QUERY, cursor=cursor))).hexdigest()
        for provider, cursor in (("openalex", "*"), ("openalex", "second"), ("crossref", "*"))
    ]
    return (
        Case(
            "pipeline",
            "dossier",
            1,
            (_QUERY, replay, _NOTE, _CONTROLS, 1, 0.01),
            (_TARGETS, _REFERENCES),
            _FLOW,
            _pipeline,
        ),
        Case(
            "malformed",
            "response",
            len(_INVALID),
            [(provider, body.hex()) for provider, body in _INVALID],
            "reject atomically",
            {"rejected": 7, "atomic": 7},
            _malformed,
        ),
        Case(
            "math",
            "claim",
            len(_CLAIMS),
            _CLAIMS,
            _VERDICTS,
            {"correct": 9, "unsafe_confirmations": 0, "counterexamples": 2, "unresolved": 3},
            _claims,
        ),
        Case(
            "numerical",
            "problem",
            len(_PROBLEMS),
            _PROBLEMS,
            (_SOLUTIONS, 1e-12),
            {"correct_status": 8, "within_tolerance": 5, "two_implementations": 5, "withheld": 3},
            _numerical,
        ),
        Case(
            "quantimpact",
            "observation",
            len(_ROWS),
            (_ROWS, _BUDGET, 0.01),
            _TRUTH,
            {
                "material": 5,
                "missing": 1,
                "reversals": 5,
                "reviews": 3,
                "corrected": 3,
                "resolved": 3,
                "worsened": 0,
                "shuffled_corrected": 1,
                "without_units_resolved": 3,
                "full_budget_without_units": 4,
                "full_budget_corrected": 5,
            },
            _impact,
        ),
        Case(
            "symbolic",
            "claim",
            len(_SYMBOLIC),
            _SYMBOLIC,
            _PROOFS,
            {"correct": 3, "unsafe_confirmations": 0, "counterexamples": 1, "unresolved": 1},
            lambda trial: _claims(trial, symbolic=True),
            ("sympy",),
        ),
        Case(
            "native_pdf",
            "formula",
            14,
            _PDF_HASH,
            [asdict(lab) for lab in labels()],
            {
                "same_pdf": 1,
                "text_exact": 14,
                "localized": 14,
                "localized_exact": 14,
                "false_alarms": 0,
            },
            _pdf,
            ("reportlab", "pypdf", "pdfplumber"),
        ),
    )


def _plan(optional: bool, extensions: Sequence[Case]) -> tuple[tuple[Case, ...], dict]:
    if (
        type(optional) is not bool
        or len(extensions) > 32
        or not all(isinstance(case, Case) for case in extensions)
    ):
        raise ValueError("Expected a boolean and at most 32 explicit cases")
    builtins = _builtins()
    if fingerprint([case.entry() for case in builtins]) != _FROZEN:
        raise RuntimeError("Bundled benchmark data or labels changed")
    cases = tuple(c for c in builtins if optional or not c.requires) + tuple(extensions)
    entries = [case.entry() for case in cases]
    if len({c.name for c in cases}) != len(cases):
        raise ValueError("Duplicate benchmark name")
    data = {"schema": _SCHEMA, "seed": SEED, "cases": entries}
    return cases, {**data, "sha256": fingerprint(data)}


def manifest(*, optional: bool = False, extensions: Sequence[Case] = ()) -> dict:
    """Return input and reference fingerprints without running any benchmark."""
    return _plan(optional, extensions)[1]


def _version(package: str) -> str | None:
    try:
        public = version(package).partition("+")[0]
    except PackageNotFoundError:
        return None
    return public if re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){0,4}", public) else "other"


def _environment(cases: tuple[Case, ...]) -> dict:
    packages = sorted({pkg for c in cases for pkg in c.requires})
    return {
        "python": ".".join(map(str, sys.version_info[:3])),
        "implementation": sys.implementation.name,
        "system": sys.platform,
        "pointer_bits": 8 * struct.calcsize("P"),
        "sqlite": sqlite3.sqlite_version,
        "packages": {package: _version(package) for package in packages},
    }


def _sample(case: Case, entry: dict) -> dict:
    with TemporaryDirectory(prefix="quantbench-") as directory:
        trial = Trial(Path(directory), SEED)
        tracemalloc.start()
        try:
            start = perf_counter_ns()
            values = case.measure(trial)
            elapsed = max(1, perf_counter_ns() - start)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        counts = _counts(values)
        if counts.keys() != entry["expected"].keys() or case.entry() != entry:
            raise ValueError("Metric contract or benchmark inputs changed")
        storage = sum(
            p.stat().st_size
            for p in trial.directory.rglob("*")
            if not p.is_symlink() and p.is_file()
        )
        return {
            "metrics": counts,
            "elapsed_ns": elapsed,
            "peak_python_bytes": peak,
            "storage_bytes": storage,
        }


def _aggregate(entry: dict, samples: list[dict]) -> dict:
    expected = entry["expected"]
    first = samples[0]["metrics"]
    stable = all(s["metrics"] == first for s in samples)
    mismatches = sorted(k for k in expected if any(s["metrics"][k] != expected[k] for s in samples))
    elapsed = int(median(s["elapsed_ns"] for s in samples))
    return {
        "status": "unstable" if not stable else "changed" if mismatches else "passed",
        "mismatches": mismatches,
        "median_ns": elapsed,
        "items_per_second": round(entry["items"] * 1_000_000_000 / elapsed, 4),
        "peak_python_bytes": max(s["peak_python_bytes"] for s in samples),
        "storage_bytes": max(s["storage_bytes"] for s in samples),
        "samples": samples,
    }


def run(*, repeats: int = 3, optional: bool = False, extensions: Sequence[Case] = ()) -> dict:
    """Run the suite serially. The report contains no paths, documents or exception text."""
    if type(repeats) is not int or not 1 <= repeats <= 10:
        raise ValueError("Use 1 to 10 repetitions")
    if tracemalloc.is_tracing():
        raise RuntimeError("Run in a dedicated process without an active memory trace")
    cases, dataset = _plan(optional, extensions)
    environment = _environment(cases)
    results: dict[str, dict] = {}
    for case, entry in zip(cases, dataset["cases"], strict=True):
        missing = [p for p in case.requires if environment["packages"][p] is None]
        if missing:
            results[case.name] = {"status": "skipped", "missing": missing}
            continue
        samples: list[dict] = []
        try:
            for _ in range(repeats):
                samples.append(_sample(case, entry))
            results[case.name] = _aggregate(entry, samples)
        except Exception:  # noqa: BLE001 - isolate trusted extension failures without exposing text
            # Arbitrary exception messages may contain local paths or source text.
            results[case.name] = {"status": "error", "completed": len(samples)}
    states = {result["status"] for result in results.values()}
    status = (
        "failed"
        if states - {"skipped", "passed"}
        else "partial"
        if "skipped" in states
        else "passed"
    )
    return {
        "status": status,
        "origin": "synthetic",
        "manifest": dataset,
        "repeats": repeats,
        "environment": environment,
        "software_version": _version("quant-solution"),
        "results": results,
    }


def _checked_result(report: dict, entry: dict) -> dict:
    """Recompute summaries from observations before comparing saved local reports."""
    result = report["results"][entry["name"]]
    missing = [p for p in entry["requires"] if report["environment"]["packages"][p] is None]
    if missing:
        if result != {"status": "skipped", "missing": missing}:
            raise ValueError("Inconsistent optional dependency status")
        return result
    if result["status"] == "error" and 0 <= result["completed"] < report["repeats"]:
        return result
    samples = result["samples"]
    if len(samples) != report["repeats"] or not samples:
        raise ValueError("Incomplete benchmark observations")
    for sample in samples:
        if (
            _counts(sample["metrics"]).keys() != entry["expected"].keys()
            or any(
                type(sample[k]) is not int or sample[k] < 0
                for k in ("elapsed_ns", "storage_bytes", "peak_python_bytes")
            )
            or not sample["elapsed_ns"]
        ):
            raise ValueError("Invalid benchmark observation")
    if _aggregate(entry, samples) != result:
        raise ValueError("Inconsistent benchmark summary")
    return result


def compare(baseline: dict, current: dict, *, max_slowdown: float | None = None) -> dict:
    """Compare like workloads. Optional slowdown is a fraction of median runtime."""
    if (
        baseline["manifest"] != current["manifest"]
        or baseline["manifest"]["schema"] != _SCHEMA
        or baseline["environment"] != current["environment"]
        or baseline["repeats"] != current["repeats"]
    ):
        raise ValueError("Different manifests, environments or repeat counts")
    data = dict(current["manifest"])
    if data.pop("sha256") != fingerprint(data):
        raise ValueError("Invalid manifest digest")
    if max_slowdown is not None and (
        type(max_slowdown) not in (float, int)
        or not math.isfinite(max_slowdown)
        or max_slowdown < 0
        or current["repeats"] < 3
    ):
        raise ValueError("Timing gates require a finite nonnegative allowance and 3+ repetitions")
    regressions, slowdowns, improved, skipped, failures = [], [], [], [], []
    ratios = {}
    for entry in data["cases"]:
        name = entry["name"]
        old, new = _checked_result(baseline, entry), _checked_result(current, entry)
        if old["status"] == new["status"] == "skipped":
            skipped.append(name)
            continue
        if new["status"] != "passed":
            failures.append(name)
            if old["status"] == "passed":
                regressions.append(name)
        elif old["status"] != "passed":
            improved.append(name)
        else:
            ratio = new["median_ns"] / old["median_ns"]
            ratios[name] = round(ratio, 6)
            if max_slowdown is not None and ratio > 1 + max_slowdown:
                slowdowns.append(name)
    return {
        "regressions": regressions,
        "slowdowns": slowdowns,
        "improved": improved,
        "skipped": skipped,
        "current_failures": failures,
        "median_time_ratio": ratios,
    }


def summary(report: dict) -> str:
    """Render a compact view of stable metrics and measured resources."""
    data = report["manifest"]
    rows = [
        (
            f"QuantBench {report['status']} | synthetic | seed {data['seed']} | "
            f"{report['repeats']} repeat(s) | SHA-256 {data['sha256']}"
        )
    ]
    for entry in data["cases"]:
        name = entry["name"]
        result = report["results"][name]
        status = result["status"]
        label = f"{name} {status}"
        if status == "skipped":
            rows.append(label + " | missing " + ", ".join(result["missing"]))
        elif status == "error":
            rows.append(label + f" | {result['completed']} completed")
        else:
            rows.append(
                f"{label} | {result['median_ns'] / 1e6:.3f} ms | "
                f"{result['items_per_second']:.2f} {entry['unit']}/s | "
                f"Python peak {result['peak_python_bytes']} B | storage {result['storage_bytes']} B"
            )
            if result["mismatches"]:
                rows.append("  Different from reference " + ", ".join(result["mismatches"]))
            if status != "unstable":
                rows.append(
                    "  "
                    + " ".join(
                        f"{k}={v}" for k, v in sorted(result["samples"][0]["metrics"].items())
                    )
                )
    return "\n".join(rows)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--optional", action="store_true", help="Include symbolic and PDF checks")
    parser.add_argument("--json", action="store_true", help="Print JSON on standard output")
    args = parser.parse_args(argv)
    report = run(repeats=args.repeats, optional=args.optional)
    print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else summary(report))
    return {"passed": 0, "failed": 1, "partial": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
