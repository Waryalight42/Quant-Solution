"""Source fidelity and failure controls for the offline reader comparison."""

import hashlib
import json
import unittest
from importlib.metadata import PackageNotFoundError, version
from types import SimpleNamespace
from unittest.mock import patch

from quant_solution.documents.base import Refused
from quant_solution.research import markup_trials as trial


def _available(package: str) -> bool:
    try:
        return version(package) == trial._PINS[package]
    except PackageNotFoundError:
        return False


class ReaderSafety(unittest.TestCase):
    def test_envelope_rejected_before_parsing(self):
        with patch.object(trial, "extract") as parse:
            for data in (b"", b"<?", b"<!", b"\0", b"a" * 16_385):
                with self.subTest(size=len(data)), self.assertRaises(Refused):
                    trial._gate(data, "jats")
            parse.assert_not_called()

    def test_ambiguous_identity_and_reference_are_refused(self):
        for body in (
            '<p id="d">A</p><p id="d">B</p>',
            '<xref ref-type="fn" rid="no-such-id">a</xref>',
            '<xref ref-type="fn" rid="a">a</xref><p id="a">text</p>',
            '<xref ref-type="fn" rid="a b">a</xref><fn id="a">A</fn><fn id="b">B</fn>',
            '<xref ref-type="fn" rid="a" target="#a">a</xref><fn id="a">A</fn>',
        ):
            with self.subTest(body=body), self.assertRaises(Refused):
                trial._gate(f"<article>{body}</article>".encode(), "jats")
        for body in (
            '<ref type="bibr" target="b1">x</ref>',
            '<ref type="bibr" target="#b1">x</ref><p xml:id="b1">text</p>',
            '<ref type="bibr" target="#b1 #b2">x</ref>',
        ):
            with self.subTest(body=body), self.assertRaises(Refused):
                trial._gate(trial._tei(body).encode(), "tei")

    def test_unsupported_formats_namespaces_and_complexity(self):
        for source, kind in (
            (b"<TEI>no namespace</TEI>", "tei"),
            (b'<html><p><a href="#loc">unsupported trial link</a></p></html>', "html"),
            (b'<article xmlns="urn:invented">X</article>', "jats"),
            (b"<html><p>one</p></html><p>two</p>", "html"),
            (b"<article>" + b"<p>Y</p>" * 256 + b"</article>", "jats"),
            (b"<article>" + b"<sec>" * 60 + b"X" + b"</sec>" * 60 + b"</article>", "jats"),
        ):
            with self.subTest(kind=kind), self.assertRaises(Refused):
                trial._gate(source, kind)
        with self.assertRaises(Refused):
            trial._read("grobid-tei", trial.SAMPLES[0])
        with self.assertRaises(ValueError):
            trial._run("not-a-reader")

    def test_refusal_cannot_be_repaired_by_an_optional_reader(self):
        sample = trial.Sample(
            "ambiguous",
            "jats",
            '<article><p id="a">A</p><p id="a">B</p></article>',
            ("A",),
            (("cell", "A"),),
        )
        with patch.object(trial, "_tree") as tree:
            for engine in ("core", "lxml", "defusedxml"):
                with self.subTest(engine=engine), self.assertRaises(Refused):
                    trial._read(engine, sample)
            tree.assert_not_called()

    def test_sign_precision_and_flattened_math_do_not_get_false_credit(self):
        for value, label in (
            ("10−3", "−3"),
            ("2367", "23"),
            ("−0.250", "0.250"),
            ("5.0001", "5.000"),
            ("1.25%", "1.25"),
            ("4.875%", "+4.875%"),
        ):
            self.assertFalse(trial._contains(value, label))
        self.assertTrue(trial._contains("Result +4.875%.", "+4.875%"))
        self.assertTrue(trial._contains("<mn>23</mn>", "23"))

    def test_repetitions_do_not_inflate_coverage_and_duplicates_refuse(self):
        sample = trial.SAMPLES[0]
        line = trial.Reading(sample.values[0], "output:one", "text")
        with self.assertRaises(Refused):
            trial._measure(sample, [line, line])
        score = trial._measure(sample, [line, trial.Reading(line.raw, "output:two", "text")])
        self.assertEqual(score["counts"]["found"], 1)
        self.assertEqual(score["counts"]["located"], 0)

    def test_missing_or_unreviewed_dependencies_are_visible(self):
        with patch.object(trial, "version", side_effect=PackageNotFoundError):
            self.assertEqual(trial._trial("grobid-tei")["status"], "unavailable")
        with patch.object(trial, "version", return_value="0"):
            self.assertEqual(trial._trial("lxml")["status"], "unreviewed-version")

    def test_child_failure_and_source_mismatch_are_visible(self):
        bad = SimpleNamespace(returncode=1, stdout=b"")
        with patch.object(trial.subprocess, "run", return_value=bad):
            self.assertEqual(trial._run("core")["status"], "worker-error")
        missing = SimpleNamespace(returncode=0, stdout=b'{"status":"ok","cases":{}}')
        with (
            patch.object(trial.subprocess, "run", return_value=missing),
            self.assertRaises(Refused),
        ):
            trial._run("core")


class ReaderComparison(unittest.TestCase):
    report: dict

    @classmethod
    def setUpClass(cls):
        cls.report = trial.benchmark()["readers"]

    def test_same_source_digests_and_locators(self):
        for name, report in self.report.items():
            if report["status"] in {"unavailable", "unreviewed-version"}:
                self.assertNotEqual(name, "core")
                continue
            self.assertEqual(report["status"], "ok", name)
            self.assertEqual(report["outbound_attempts"], 0)
            for sample in trial.SAMPLES:
                if sample.kind not in trial._FORMATS[name]:
                    self.assertNotIn(sample.name, report["cases"])
                    continue
                result = report["cases"][sample.name]
                self.assertEqual(result["decision"], "review-only")
                self.assertEqual(
                    result["sha256"], hashlib.sha256(sample.source.encode()).hexdigest()
                )
                locators = {r["locator"] for r in result["readings"]}
                self.assertEqual(len(locators), len(result["readings"]))
                self.assertTrue(all(set(found) <= locators for found in result["values"].values()))
        json.dumps(self.report, allow_nan=False)

    def test_core_retains_quarantine_and_revision_markers(self):
        core = self.report["core"]
        self.assertEqual(core["totals"]["html"]["found"], 12)
        self.assertEqual(core["totals"]["jats"]["found"], 8)
        self.assertGreater(core["totals"]["tei"]["quarantined"], 0)
        correction = core["cases"]["html-revision"]["readings"]
        self.assertIn(("47.50", "original"), [(r["raw"], r["role"]) for r in correction])
        self.assertIn(("74.50", "replacement"), [(r["raw"], r["role"]) for r in correction])

    @unittest.skipUnless(_available("lxml") and _available("defusedxml"), "Optional XML parsers")
    def test_shared_projection_retains_exact_tails_references_and_math(self):
        left, right = self.report["lxml"], self.report["defusedxml"]
        for key, row in right["cases"].items():
            self.assertEqual(row, left["cases"][key])
            self.assertEqual(row["status"], "read")
            self.assertEqual(row["counts"]["roles_found"], row["counts"]["roles"])
        citation = right["cases"]["tei-citation"]["readings"]
        self.assertTrue(any(r["raw"] == "#b7" and r["role"] == "target" for r in citation))
        self.assertTrue(any(r["raw"] == "b7" and r["role"] == "identity" for r in citation))
        tail = next(r for r in citation if r["locator"].endswith("tail()"))
        self.assertEqual(tail["raw"], " before fees of 1.75 bp.")
        self.assertIn(trial._TEI, tail["locator"])
        self.assertEqual(left["cases"]["html-nested"]["counts"]["roles_found"], 2)

    @unittest.skipUnless(_available("lxml"), "Optional lxml")
    def test_strict_html_refusal_cannot_count_as_menu_removal(self):
        report = self.report["lxml-html"]
        for row in report["cases"].values():
            if row["status"] == "refused":
                self.assertFalse(row["readings"])
                self.assertEqual(row["counts"]["found"], 0)
        if report["versions"]["libxml2"] == "2.11.9":
            self.assertEqual(report["totals"]["html"]["refused"], 4)

    @unittest.skipUnless(_available("lxml") and _available("trafilatura"), "Optional Trafilatura")
    def test_article_output_has_no_source_anchor_or_inferred_exponent(self):
        report = self.report["trafilatura"]
        self.assertEqual(report["totals"]["html"]["located"], 0)
        self.assertEqual(report["totals"]["html"]["distractors_found"], 0)
        self.assertEqual(report["cases"]["html-power"]["roles"][0]["matches"], [])
        for row in report["cases"].values():
            self.assertTrue(all(r["locator"].startswith("output:") for r in row["readings"]))
        # The flattened fraction must never score as two separate values.
        fraction = report["cases"]["html-fraction"]
        if any("2367" in r["raw"] for r in fraction["readings"]):
            self.assertEqual(fraction["values"]["23"], [])
            self.assertEqual(fraction["values"]["67"], [])

    @unittest.skipUnless(_available("grobid-tei") and _available("defusedxml"), "Optional TEI")
    def test_bibliographic_id_is_distinct_from_raw_target_and_title_sign(self):
        cases = self.report["grobid-tei"]["cases"]
        reading = cases["tei-citation"]["readings"]
        self.assertTrue(any(r["role"] == "cited-id" and r["raw"] == "b7" for r in reading))
        self.assertEqual(cases["tei-citation"]["roles"][0]["matches"], [])
        title = next(r for r in cases["tei-formula"]["readings"] if r["role"] == "title")
        self.assertEqual(title["raw"], "Signed change 4.875%")
        self.assertEqual(cases["tei-formula"]["values"]["+4.875%"], [])
