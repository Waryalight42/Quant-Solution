"""Offline functional and regression checks for the serial research harness."""

from __future__ import annotations

import io
import json
import tracemalloc
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from quant_solution.research import quantbench as bench


def _probe(trial: bench.Trial) -> dict[str, int]:
    data = trial.directory / "artifact"
    first = not data.exists()
    data.write_bytes(b"xyz")
    return {"correct": int(first and trial.seed == 1729)}


def _broken(trial: bench.Trial) -> dict[str, int]:
    raise RuntimeError(f"do-not-log {trial.directory}")


_PROBE = bench.Case("probe", "item", 1, ["sample"], [True], {"correct": 1}, _probe)


class SuiteTests(unittest.TestCase):
    report: dict

    @classmethod
    def setUpClass(cls) -> None:
        with patch("socket.socket.connect", side_effect=AssertionError("Network prohibited")):
            cls.report = bench.run(repeats=3)

    def test_frozen_manifest(self):
        core, extras = bench.manifest(), bench.manifest(optional=True)
        self.assertEqual(self.report["manifest"], core)
        self.assertEqual(
            core["sha256"], "ee416269432054f73963743e4b30c2a99976d30f5db35557ead700fb6b3ae384"
        )
        self.assertEqual(
            extras["sha256"], "70cbfb990694cb4e7a353200e3d9624c85ae58641c1c2013386a882f1bfa63a1"
        )
        self.assertEqual(core["cases"], extras["cases"][:5])
        for entry in extras["cases"]:
            for key in ("inputs_sha256", "labels_sha256"):
                self.assertRegex(entry[key], "^[0-9a-f]{64}$")
        with patch.object(bench, "_NOTE", "unreviewed"), self.assertRaises(RuntimeError):
            bench.manifest()

    def test_observed_pipeline_and_ledger(self):
        self.assertEqual(self.report["status"], "passed", bench.summary(self.report))
        results = self.report["results"]
        self.assertEqual(
            set(results), {"pipeline", "malformed", "math", "numerical", "quantimpact"}
        )
        flow = results["pipeline"]
        counts = flow["samples"][0]["metrics"]
        self.assertEqual(counts["valid_spans"], 6)
        self.assertEqual(counts["attempts"], 4)
        self.assertEqual(counts["uncertain"], 1)
        self.assertEqual(counts["residual_reversals"], 1)
        self.assertEqual(counts["replay_unchanged"], 1)
        self.assertGreater(flow["storage_bytes"], 0)
        self.assertEqual(
            results["malformed"]["samples"][0]["metrics"], {"atomic": 7, "rejected": 7}
        )
        self.assertEqual(results["math"]["samples"][0]["metrics"]["unsafe_confirmations"], 0)
        self.assertEqual(results["numerical"]["samples"][0]["metrics"]["two_implementations"], 5)
        impact = results["quantimpact"]["samples"][0]["metrics"]
        self.assertEqual(impact["corrected"], 3)
        self.assertEqual(impact["shuffled_corrected"], 1)
        self.assertEqual(impact["full_budget_without_units"], 4)

    def test_measurements_and_replay(self):
        for entry in self.report["manifest"]["cases"]:
            result = self.report["results"][entry["name"]]
            self.assertEqual(len(result["samples"]), 3)
            for sample in result["samples"]:
                self.assertEqual(sample["metrics"], entry["expected"])
                self.assertGreater(sample["elapsed_ns"], 0)
            self.assertGreater(result["peak_python_bytes"], 0)
            self.assertGreater(result["items_per_second"], 0)
            times = sorted(row["elapsed_ns"] for row in result["samples"])
            self.assertEqual(result["median_ns"], times[1])

    def test_json_summary_and_cli(self):
        report = self.report
        encoded = json.dumps(report, allow_nan=False)
        self.assertNotIn("Ledger illustration", encoded)
        self.assertNotIn("clockwork harvests", encoded)
        self.assertEqual(
            set(report["environment"]),
            {"python", "implementation", "system", "pointer_bits", "sqlite", "packages"},
        )
        self.assertEqual(report["environment"]["packages"], {})
        self.assertIn("pipeline passed", bench.summary(report))
        self.assertIn("storage", bench.summary(report))
        self.assertEqual(bench.compare(report, json.loads(encoded))["regressions"], [])
        output = io.StringIO()
        with patch.object(bench, "run", return_value=report), redirect_stdout(output):
            self.assertEqual(bench.main(["--json"]), 0)
        self.assertEqual(json.loads(output.getvalue()), report)

    def test_comparison_ignores_latency_until_requested(self):
        changed = deepcopy(self.report)
        for row in changed["results"]["math"]["samples"]:
            row["elapsed_ns"] *= 2
        result = changed["results"]["math"]
        result["median_ns"] *= 2
        result["items_per_second"] = round(9e9 / result["median_ns"], 4)
        self.assertEqual(bench.compare(self.report, changed)["slowdowns"], [])
        compared = bench.compare(self.report, changed, max_slowdown=0.5)
        self.assertEqual(compared["slowdowns"], ["math"])
        self.assertEqual(compared["median_time_ratio"]["math"], 2)
        self.assertEqual(compared["regressions"], [])

    def test_comparison_refuses_incompatible_or_modified_reports(self):
        for key, new in (
            ("environment", {}),
            ("manifest", bench.manifest(optional=True)),
            ("repeats", 2),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bench.compare(self.report, {**self.report, key: new})
        altered = deepcopy(self.report)
        altered["manifest"]["seed"] += 1
        with self.assertRaises(ValueError):
            bench.compare(altered, altered)
        altered = deepcopy(self.report)
        altered["results"]["math"]["samples"][0]["metrics"]["correct"] = 0
        with self.assertRaises(ValueError):
            bench.compare(self.report, altered)
        for threshold in (True, float("inf"), float("nan"), -1):
            with self.assertRaises(ValueError):
                bench.compare(self.report, self.report, max_slowdown=threshold)
        short = {**self.report, "repeats": 2}
        with self.assertRaises(ValueError):
            bench.compare(short, short, max_slowdown=0.1)

    def test_invalid_inputs(self):
        for n in (0, 11, True):
            with self.assertRaises(ValueError):
                bench.run(repeats=n)
        cases = (
            replace(_PROBE, name="invalid name"),
            replace(_PROBE, name="math"),
            replace(_PROBE, items=0),
            replace(_PROBE, expected={"correct": True}),
            replace(_PROBE, requires=("bad path",)),
        )
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                bench.manifest(extensions=[case])
        tracemalloc.start()
        try:
            with self.assertRaises(RuntimeError):
                bench.run()
            self.assertTrue(tracemalloc.is_tracing())
        finally:
            tracemalloc.stop()

    def test_explicit_extensions_failure_isolation_and_drift(self):
        scratch: list[Path] = []

        def unstable(trial: bench.Trial) -> dict[str, int]:
            scratch.append(trial.directory)
            return {"correct": len(scratch) % 2}

        extra = (
            _PROBE,
            replace(_PROBE, name="drift", measure=unstable),
            replace(_PROBE, name="mismatch", measure=lambda trial: {"correct": 0}),
            replace(_PROBE, name="invalid", measure=lambda trial: {"unexpected": 1}),
            replace(_PROBE, name="exception", measure=_broken),
            replace(_PROBE, name="absent", requires=("quantbench-no-such-package",)),
        )
        changed = bench.run(repeats=2, extensions=extra)
        self.assertEqual(changed["status"], "failed")
        results = changed["results"]
        self.assertEqual(results["probe"]["storage_bytes"], 3)
        self.assertEqual(results["drift"]["status"], "unstable")
        self.assertEqual(results["mismatch"]["mismatches"], ["correct"])
        self.assertEqual(results["exception"]["status"], "error")
        self.assertEqual(results["invalid"]["status"], "error")
        self.assertEqual(results["absent"]["status"], "skipped")
        self.assertNotIn("do-not-log", json.dumps(changed))
        self.assertNotIn("unexpected", json.dumps(changed))
        self.assertEqual(len(set(scratch)), 2)
        for directory in scratch:
            self.assertFalse(directory.exists())
            self.assertNotIn(str(directory), bench.summary(changed))
        good = bench.run(repeats=2, extensions=[replace(c, measure=_probe) for c in extra])
        self.assertEqual(good["status"], "partial")
        comparison = bench.compare(good, changed)
        self.assertEqual(comparison["regressions"], ["drift", "mismatch", "invalid", "exception"])
        self.assertEqual(comparison["skipped"], ["absent"])
        self.assertEqual(bench.compare(changed, good)["improved"], comparison["regressions"])
        self.assertEqual(
            bench.manifest(extensions=[_PROBE])["sha256"],
            bench.manifest(extensions=[replace(_PROBE, measure=_broken)])["sha256"],
        )
        self.assertNotEqual(
            bench.manifest(extensions=[_PROBE])["sha256"],
            bench.manifest(extensions=[replace(_PROBE, labels=[False])])["sha256"],
        )

    def test_optional_dependencies(self):
        report = bench.run(repeats=1, optional=True)
        versions = report["environment"]["packages"]
        self.assertEqual(set(versions), {"sympy", "pypdf", "pdfplumber", "reportlab"})
        for entry in report["manifest"]["cases"]:
            result = report["results"][entry["name"]]
            absent = [p for p in entry["requires"] if versions[p] is None]
            if absent:
                self.assertEqual(result, {"status": "skipped", "missing": absent})
            else:
                self.assertEqual(result["status"], "passed", bench.summary(report))
        self.assertEqual(report["status"], "partial" if None in versions.values() else "passed")
        self.assertEqual(bench.compare(report, report)["current_failures"], [])


if __name__ == "__main__":
    unittest.main()
