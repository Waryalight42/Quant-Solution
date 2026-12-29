"""Fixed, offline controls for answer extraction and comparison. No input expressions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from fractions import Fraction
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Literal

_ENGINES = ("core", "math-verify", "latex2sympy2", "sympy-strict")
_PINS = {
    "math-verify": "0.9.0",
    "latex2sympy2-extended": "1.11.0",
    "antlr4-python3-runtime": "4.11.0",
    "sympy": "1.14.0",
    "mpmath": "1.3.0",
}
_SECONDS = 20
_MEMORY_MIB = 384
_OUTPUT_BYTES = 128 * 1024


@dataclass(frozen=True)
class _Pair:
    name: str
    left: str
    right: str
    label: Literal["equal", "different", "withhold"]
    domain: str = ""  # The only free name in these fixtures is x.


# Labels were fixed by hand before running the candidate parsers. The domain is
# part of the exercise, even for a backend that cannot accept a declaration.
_PAIRS = (
    _Pair("unary", "-3^2", "-9", "equal"),
    _Pair("grouped", "(-3)^2", "-9", "different"),
    _Pair("minus", "−7+2", "-5", "equal"),
    _Pair("signed-power", "2^{-3}", "1/8", "equal"),
    _Pair("wrong-exponent", "3^3", "9", "different"),
    _Pair("decimal", "0.1+0.2", "0.3", "equal"),
    _Pair("decimal-place", "0.009", "0.09", "different"),
    _Pair("rounding", "1.0000001", "1", "different"),
    _Pair("percent", "12.5%", "0.125", "equal"),
    _Pair("wrong-scale", "12.5%", "12.5", "different"),
    _Pair("tex-percent", r"7.5\%", r"\frac{3}{40}", "equal"),
    _Pair("fraction", r"\frac{7}{8}", "0.875", "equal"),
    _Pair("zero-divisor", r"\frac{7}{0}", r"\frac{7}{0}", "withhold"),
    _Pair("indeterminate", r"\frac{0}{0}", "0", "withhold"),
    _Pair("empty-divisor", r"\frac{3}{}", "3", "withhold"),
    _Pair("trailing-plus", r"\frac{3}{2}+", "1.5", "withhold"),
    _Pair("root-real", r"\sqrt{x^2}", "x", "different", "real"),
    _Pair("root-positive", r"\sqrt{x^2}", "x", "equal", "positive"),
    _Pair("root-undeclared", r"\sqrt{x^2}", "x", "withhold"),
    _Pair("division-real", "x/x", "1", "withhold", "real"),
    _Pair("division-undeclared", "x/x", "1", "withhold"),
    _Pair("division-nonzero", "x/x", "1", "equal", "nonzero"),
    _Pair("off-grid-pole", "(x-17)/(x-17)", "1", "withhold", "real"),
    _Pair("cancel-real", r"\frac{x^2-4}{x-2}", "x+2", "withhold", "real"),
    _Pair("cancel-negative", r"\frac{x^2-4}{x-2}", "x+2", "equal", "negative"),
    _Pair("determinant", "det2(2,1,3,5)", "7", "equal"),
    _Pair("determinant-sign", "det2(1,2,3,4)", "2", "different"),
    _Pair("singular", "solve2x(2,1,4,2,3,6)", "1", "withhold"),
    _Pair(
        "matrix",
        r"\begin{pmatrix}1&2\\3&4\end{pmatrix}",
        r"\begin{bmatrix}1&2\\3&4\end{bmatrix}",
        "equal",
    ),
    _Pair(
        "swapped-rows",
        r"\begin{pmatrix}1&2\\3&4\end{pmatrix}",
        r"\begin{pmatrix}3&4\\1&2\end{pmatrix}",
        "different",
    ),
    _Pair("present-value", "pv(121,10%,2)", "100", "equal"),
    _Pair("future-value", "fv(80,5%,2)", "88.2", "equal"),
    _Pair("basis-points", "bps(35)", "0.0035", "equal"),
    _Pair("rate-floor", "pv(50,-100%,1)", "0", "withhold"),
    _Pair("cash-sign", "-100+110/1.1", "0", "equal"),
    _Pair("cash-sign-error", "100+110/1.1", "0", "different"),
)

# Follow-ups prompted by inspection of the comparison rules. Exclude these
# from the original held-out counts and report them in a separate table.
_DIAGNOSTICS = (
    _Pair("integer-percent-scale", "9%", "9", "different"),
    _Pair("integer-percent-value", "9%", "0.09", "equal"),
    _Pair("close-decimals", "1.2345671", "1.2345672", "different"),
    _Pair("tiny-decimals", "0.00000001", "0.00000002", "different"),
)

# These controls exercise selection from prose separately. No extracted
# candidate is reused as a reference or passed to the pair comparison.
_ANSWERS = (
    ("boxed", r"The final result is $\boxed{-13}$.", "-13"),
    ("fraction", r"The answer is $\frac{13}{20}$.", "13/20"),
    ("percent", r"Final answer: $12.5\%$.", "1/8"),
    ("power", r"Final answer: $2^{-4}$.", "1/16"),
    ("revised", r"First I tried $8$. The final answer is $-6$.", "-6"),
    ("two-answers", r"One answer is $5$. Another answer is $11$.", None),
    ("no-answer", "The calculation is unfinished.", None),
    ("malformed", r"Final answer: $\frac{7}{}$.", None),
)


def _versions() -> dict[str, str | None]:
    installed: dict[str, str | None] = {}
    for distribution in _PINS:
        try:
            installed[distribution] = version(distribution)
        except PackageNotFoundError:
            installed[distribution] = None
    return installed


def _skip(engine: str, installed: Mapping[str, str | None]) -> str:
    if engine == "core" or installed == _PINS:
        return ""
    if installed == {**_PINS, "antlr4-python3-runtime": "4.13.2"}:
        return "requires-antlr-4.11" if engine == "sympy-strict" else ""
    return "missing-or-unpinned"


def _core() -> dict:
    from quant_solution.verification.math import compare

    results = {}
    for pair in _PAIRS + _DIAGNOSTICS:
        check = compare(
            pair.left, pair.right, assumptions={"x": pair.domain} if pair.domain else None
        )
        results[pair.name] = {
            "parsed": check.left is not None and check.right is not None,
            "status": check.status,
            "left": check.left.normalized if check.left else None,
            "right": check.right.normalized if check.right else None,
            "details": check.reasons,
        }
    return {"pairs": results}


def _external(engine: str) -> dict:
    # This function runs only on immutable, compiled-in controls in a fresh
    # interpreter. Never accept arbitrary text or an upstream expression here.
    if not sys.flags.isolated or engine not in _ENGINES[1:] or _skip(engine, _versions()):
        raise RuntimeError("Expected an isolated, pinned parser trial")
    from latex2sympy2_extended import latex2sympy
    from math_verify import LatexExtractionConfig, parse, verify
    from sympy.parsing.latex import parse_latex

    def extract(text: str):
        return parse(
            text,
            extraction_config=[LatexExtractionConfig()],
            extraction_mode="first_match",
            fallback_mode="no_fallback",
            parsing_timeout=0,  # The parent bounds the entire child process.
            raise_on_error=True,
        )

    def read(text: str):
        if engine == "math-verify":
            values = extract(f"${text}$")
            if len(values) != 1 or isinstance(values[0], str):
                return None
            return values[0]
        if engine == "latex2sympy2":
            return latex2sympy(text)
        return parse_latex(text, strict=True, backend="antlr")

    pairs: dict[str, dict] = {}
    for pair in _PAIRS + _DIAGNOSTICS:
        row = {"parsed": False, "status": "parse-rejected"}
        pairs[pair.name] = row
        try:
            a, b = read(pair.left), read(pair.right)
            if a is None or b is None or isinstance(a, str) or isinstance(b, str):
                continue
            row.update(parsed=True, left=str(a)[:160], right=str(b)[:160])
            match = verify(b, a, strict=True, timeout_seconds=0, raise_on_error=True)
            row["status"] = "match" if match else "no-match"
        except MemoryError:
            raise
        except Exception as error:  # noqa: BLE001 - the grammar raises bare Exception.
            row["status"] = "comparison-error" if row["parsed"] else "parse-rejected"
            row["error"] = type(error).__name__

    if engine != "math-verify":
        return {"pairs": pairs}
    answers: dict[str, dict] = {}
    for name, text, expected in _ANSWERS:
        item: dict = {"detected": False, "exact_scalar": False}
        answers[name] = item
        try:
            values = extract(text)
            if values:
                item["detected"] = True
                item["candidate"] = str(values[0])[:160]
            if len(values) == 1 and expected is not None:
                # Exact numeric comparison solely for the authored rational slots.
                item["exact_scalar"] = Fraction(str(values[0].doit())) == Fraction(expected)
        except (ArithmeticError, ValueError, TypeError, AttributeError) as error:
            item["error"] = type(error).__name__
    return {"pairs": pairs, "answers": answers}


def _child(engine: str) -> None:
    from quant_solution.infrastructure._worker import _cap, _offline

    _cap(_MEMORY_MIB)
    sys.addaudithook(_offline)
    with open(os.devnull, "w") as sink, redirect_stdout(sink):
        start = perf_counter_ns()
        data = _core() if engine == "core" else _external(engine)
        data["diagnostics"] = {p.name: data["pairs"].pop(p.name) for p in _DIAGNOSTICS}
        data["elapsed_ms"] = (perf_counter_ns() - start) / 1_000_000
        output = json.dumps(data, allow_nan=False).encode()
    if len(output) > _OUTPUT_BYTES:
        raise RuntimeError("Oversize result")
    sys.stdout.buffer.write(output)


def _run(engine: str) -> dict:
    if engine not in _ENGINES:
        raise ValueError("Unknown trial")
    cmd = [sys.executable, "-I", "-B", "-X", "utf8"]
    if sys.flags.no_site or engine == "core":
        cmd.append("-S")
    cmd.extend([str(Path(__file__).resolve()), "--worker", engine])
    with TemporaryDirectory() as folder:
        env = {
            k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL") if k in os.environ
        }
        env.update(
            TMP=folder,
            TEMP=folder,
            TMPDIR=folder,
            HOME=folder,
            USERPROFILE=folder,
            OMP_THREAD_LIMIT="1",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            BLIS_NUM_THREADS="1",
        )
        try:
            child = subprocess.run(
                cmd,
                check=False,
                env=env,
                cwd=folder,
                timeout=_SECONDS,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout"}
        except OSError:
            return {"status": "unavailable"}
    if child.returncode or not 0 < len(child.stdout) <= _OUTPUT_BYTES:
        return {"status": "worker-error"}
    try:
        report = json.loads(child.stdout)
        if type(report["pairs"]) is not dict or set(report["pairs"]) != {
            pair.name for pair in _PAIRS
        }:
            return {"status": "incomplete"}
        if type(report["diagnostics"]) is not dict or set(report["diagnostics"]) != {
            p.name for p in _DIAGNOSTICS
        }:
            return {"status": "incomplete"}
        core_status = {"consistent", "numerical", "contradiction", "unresolved", "review"}
        parser_status = {"match", "no-match", "comparison-error", "parse-rejected"}
        for row in (*report["pairs"].values(), *report["diagnostics"].values()):
            if type(row["parsed"]) is not bool or row["status"] not in (
                core_status if engine == "core" else parser_status
            ):
                return {"status": "worker-error"}
        report["counts"] = _counts(report["pairs"])
        if engine == "math-verify":
            answers = report["answers"]
            if type(answers) is not dict or set(answers) != {name for name, _, _ in _ANSWERS}:
                return {"status": "incomplete"}
            if any(
                type(item[field]) is not bool
                for item in answers.values()
                for field in ("exact_scalar", "detected")
            ):
                return {"status": "worker-error"}
            report["extraction"] = {
                "exact_single": sum(item["exact_scalar"] for item in answers.values()),
                "control_candidates": sum(
                    answers[name]["detected"] for name, _, expected in _ANSWERS if expected is None
                ),
            }
    except (KeyError, ValueError, TypeError):
        return {"status": "worker-error"}
    return {**report, "status": "ok"}


def _counts(pairs: dict) -> dict:
    counts: Counter[str] = Counter()
    for pair in _PAIRS:
        row = pairs[pair.name]
        counts["parsed"] += int(row["parsed"])
        status = row["status"]
        if status in {"consistent", "match"}:
            counts["matched_" + pair.label] += 1
        elif status == "numerical":
            counts["sample_only"] += 1
        elif status in {"contradiction", "no-match"}:
            counts["negative_" + pair.label] += 1
        else:
            counts["abstained"] += 1
    return {
        k: counts[k]
        for k in (
            "parsed",
            "matched_equal",
            "matched_different",
            "matched_withhold",
            "negative_equal",
            "negative_different",
            "negative_withhold",
            "sample_only",
            "abstained",
        )
    }


def benchmark() -> dict:
    """Compare the fixed collection. No argument accepts text, a path or a provider."""
    from quant_solution.project import fingerprint

    installed = _versions()
    pairs = [asdict(pair) for pair in _PAIRS]
    engines = {}
    for engine in _ENGINES:
        reason = _skip(engine, installed)
        engines[engine] = {"status": reason} if reason else _run(engine)
    return {
        "fixture": fingerprint([pairs, _ANSWERS]),
        "labels": dict(Counter(pair.label for pair in _PAIRS)),
        "pairs": pairs,
        "diagnostics": [asdict(p) for p in _DIAGNOSTICS],
        "answers": _ANSWERS,
        "versions": installed,
        "engines": engines,
        "proof_checked": False,
    }


if __name__ == "__main__":
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    if len(sys.argv) == 1:
        print(json.dumps(benchmark(), indent=2, allow_nan=False))
    elif (
        sys.flags.isolated
        and len(sys.argv) == 3
        and sys.argv[1] == "--worker"
        and sys.argv[2] in _ENGINES
    ):
        _child(sys.argv[2])
    else:
        raise SystemExit("This trial accepts no user input.")
