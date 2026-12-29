"""Run the public walkthrough against real queues, extraction, reviews and export."""

import json
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from quant_solution.applications import walkthrough
from quant_solution.project import fingerprint


class WalkthroughTests(unittest.TestCase):
    report: dict
    summary: dict

    @classmethod
    def setUpClass(cls):
        with (
            patch(
                "quant_solution.acquisition.adapters.transport.fetch",
                side_effect=AssertionError("provider traffic"),
            ),
            patch("socket.getaddrinfo", side_effect=AssertionError("name lookup")),
            patch("socket.socket.connect", side_effect=AssertionError("network traffic")),
        ):
            cls.report = json.loads(json.dumps(walkthrough.run(), allow_nan=False))
            cls.summary = cls.report["summary"]

    def test_catalogue_and_separate_source_authority(self):
        discovery = self.summary["discovery"]
        self.assertEqual(discovery["states"], ["done", "done"])
        self.assertEqual(discovery["attempts"], 4)
        self.assertEqual(discovery["article_providers"], ["crossref", "openalex"])
        self.assertEqual(
            (discovery["received"], discovery["observations"], discovery["replayed_duplicates"]),
            (6, 5, 1),
        )
        self.assertEqual(discovery["year_revisions"], ["2024", "2025"])
        self.assertEqual(discovery["works"], 2)
        self.assertEqual(discovery["versions"], ["correction", "journal-article", "preprint"])
        self.assertEqual(discovery["relationships"], ["correction-of", "is-preprint-of"])
        self.assertTrue(discovery["download_denied"])
        self.assertEqual(self.summary["review"]["reference"], discovery["article"])
        for stage in ("import", "extraction", "export", "redistribution"):
            self.assertEqual(self.summary["denials"][stage], "PermissionError")

    def test_formula_error_stays_separate_from_the_original_and_requires_review(self):
        review = self.summary["review"]
        self.assertEqual(review["expression_location"], "line:2")
        self.assertEqual(review["original"], "-80 + 99 / (1 + 0.10)")
        self.assertEqual(review["mistyped"], "-80 - 99 / (1 + 0.10)")
        self.assertEqual(review["draft_status"], "contradiction")
        self.assertEqual(review["counterexample"]["basis"], "rational")
        self.assertEqual(review["counterexample"]["left"], "-170")
        self.assertEqual(review["blocked_approval"], "Conflict")
        self.assertTrue(review["withheld"])
        self.assertEqual(review["correction_status"], "consistent")
        self.assertEqual(review["missing_acknowledgement"], "Conflict")
        self.assertEqual(review["formula_history"], ["propose", "correct", "accept"])
        self.assertEqual(review["reviewer"], "scripted-synthetic-reviewer")
        self.assertEqual(review["formula_reviewer"], review["reviewer"])
        self.assertTrue(review["formula_attested"])

    def test_formula_callback_uses_a_fresh_revision_without_relabeling_the_schedule(self):
        reviewer = Mock(spec=walkthrough.Reviewer)
        reviewer.correct.side_effect = lambda card: card.source
        reviewer.attest.side_effect = lambda card: walkthrough.Attestation(
            card.token, card.reading, card.assumptions
        )
        report = walkthrough.run(reviewer=reviewer)
        reviewer.correct.assert_called_once()
        reviewer.attest.assert_called_once()
        (draft,) = reviewer.correct.call_args.args
        (revised,) = reviewer.attest.call_args.args
        self.assertEqual(draft.location, "line:2")
        self.assertEqual(draft.source, "-80 + 99 / (1 + 0.10)")
        self.assertEqual(draft.reading, "-80 - 99 / (1 + 0.10)")
        self.assertIn("0.10", draft.timing)
        self.assertNotEqual(draft.token, revised.token)
        self.assertEqual((draft.status, revised.status), ("contradiction", "consistent"))
        self.assertEqual(revised.reading, "((-80)+(99/(1+0.10)))")
        self.assertEqual(revised.assumptions, draft.assumptions)
        review = report["summary"]["review"]
        self.assertTrue(review["formula_attested"])
        self.assertEqual(review["formula_reviewer"], "local-formula-reviewer")
        self.assertEqual(review["reviewer"], "scripted-synthetic-reviewer")
        self.assertEqual(report["export"]["items"][0]["statement_review"], "scripted")
        self.assertEqual(
            json.loads(json.dumps(report["summary"]["calculation"])), self.summary["calculation"]
        )

    def test_no_scoring_or_export_without_a_complete_current_attestation(self):
        reviewer = Mock(spec=walkthrough.Reviewer)

        def attest(card):
            draft = reviewer.correct.call_args.args[0]
            if mode == "declined":
                return None
            return walkthrough.Attestation(
                draft.token if mode == "stale" else card.token,
                draft.reading if mode == "wrong reading" else card.reading,
                card.assumptions[:-1] if mode == "missing" else card.assumptions,
            )

        with (
            patch.object(walkthrough.Notebook, "export", side_effect=AssertionError("export")),
            patch.object(walkthrough, "assess_npv", side_effect=AssertionError("valuation")),
        ):
            for reading in (None, "10", "-80 - 99 / (1 + 0.10)"):
                with self.subTest(reading=reading), self.assertRaises(walkthrough.Conflict):
                    reviewer.correct.return_value = reading
                    walkthrough.run(reviewer=reviewer)
                reviewer.attest.assert_not_called()
            reviewer.correct.side_effect = lambda card: card.source
            reviewer.attest.side_effect = attest
            for mode in ("declined", "stale", "wrong reading", "missing"):
                with self.subTest(mode=mode), self.assertRaises(walkthrough.Conflict):
                    walkthrough.run(reviewer=reviewer)
            self.assertEqual(reviewer.attest.call_count, 4)

    def test_prerequisites_rate_and_assumptions(self):
        coverage = self.summary["calculation"]["coverage"]
        self.assertEqual(
            coverage["dependencies"],
            [["harvest.npv", "requires", "discount"], ["discount", "requires", "period"]],
        )
        self.assertTrue(coverage["initially_withheld"])
        self.assertEqual(coverage["missing"], ["rate"])
        self.assertCountEqual(coverage["undeclared"], self.summary["review"]["declarations"])
        self.assertEqual(coverage["supported"], ["discount", "harvest.npv", "period"])
        self.assertEqual(coverage["hits"], coverage["verified_targets"])
        self.assertEqual(coverage["verified_targets"], ["harvest.npv"])
        self.assertEqual(coverage["indexed"], 3)

    def test_independent_valuation_reversal_and_restoration(self):
        calc = self.summary["calculation"]
        self.assertEqual(calc["marker"], "USD")
        self.assertEqual(calc["cashflows"], ["-80.00", "99.00"])
        self.assertEqual(calc["rate"], "0.10")
        self.assertEqual(Fraction(calc["exact_npv"]), -80 + Fraction(99 * 10, 11))
        self.assertAlmostEqual(calc["estimate"], 10)
        self.assertEqual(calc["control_reversals"], 0)
        self.assertTrue(calc["injected"])
        reversal = calc["perturbation"]
        self.assertEqual(reversal["reported"], -170)
        self.assertEqual(reversal["absolute_error"], 180)
        self.assertEqual(reversal["threshold"], 0)
        self.assertTrue(reversal["decision_reversal"])
        self.assertEqual(reversal["proposal"], 10)
        self.assertTrue(reversal["reversal_resolved"])
        self.assertTrue(calc["reproduced"])
        recovery = self.summary["recovery"]
        self.assertEqual(recovery["states"], ["running", "held", "retry", "done"])
        self.assertEqual(recovery["outcomes"], ["uncertain", "accepted"])
        self.assertTrue(recovery["uncertain_charged"])
        self.assertEqual(recovery["received"], 3)

    def test_export_and_sdk_are_scoped(self):
        self.assertEqual(self.summary["denials"]["stale_export"], "Conflict")
        package = self.report["export"]
        self.assertFalse(package["redistribution_checked"])
        (item,) = package["items"]
        self.assertEqual(item["key"], "harvest.npv")
        self.assertRegex(item["token"], "^[0-9a-f]{64}$")
        self.assertEqual(item["statement_review"], "scripted")
        self.assertEqual(item["requires"], [])
        self.assertEqual(item["other_prerequisites"], 1)
        self.assertEqual([ref["locator"] for ref in item["evidence"]], ["line:3", "line:4"])
        for ref in item["evidence"]:
            self.assertNotIn("excerpt", ref)
            self.assertEqual(ref["artifact"], self.summary["review"]["artifact"])
        sdk = self.summary["sdk"]
        self.assertEqual((sdk["before_export"], sdk["model_hits"]), (0, 0))
        self.assertEqual(sdk["hits"], [item["key"]])
        self.assertAlmostEqual(sdk["npv"], 10)

    def test_fresh_run_repeats_summary_and_removes_files(self):
        with TemporaryDirectory() as tmp:
            with patch.object(
                walkthrough,
                "TemporaryDirectory",
                side_effect=lambda **kw: TemporaryDirectory(dir=tmp, **kw),
            ):
                rerun = walkthrough.run()
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertNotIn(tmp, json.dumps(rerun))
        self.assertEqual(fingerprint(self.summary), self.report["result_digest"])
        self.assertEqual(rerun["result_digest"], self.report["result_digest"])
        self.assertEqual(json.loads(json.dumps(rerun["summary"])), self.summary)
        with self.assertRaises(TypeError):
            walkthrough.run(Mock(spec=walkthrough.Reviewer))  # type: ignore[call-arg]

    def test_change_receipt_and_recompute_from_extracted_text(self):
        altered = walkthrough._NOTE.replace("99", "110")
        with patch.object(walkthrough, "_NOTE", altered):
            alternate = walkthrough.run()
        self.assertNotEqual(alternate["result_digest"], self.report["result_digest"])
        calc = alternate["summary"]["calculation"]
        self.assertEqual(Decimal(calc["cashflows"][1]), Decimal(110))
        self.assertEqual(Fraction(calc["exact_npv"]), 20)
        self.assertEqual(calc["perturbation"]["reported"], -180)
        self.assertEqual(calc["perturbation"]["absolute_error"], 200)
        self.assertAlmostEqual(alternate["summary"]["sdk"]["npv"], 20)

    def test_ambiguous_amount_stops_before_assessment_or_export(self):
        altered = walkthrough._NOTE.replace("USD 99.00", "EUR 99.00")
        with (
            patch.object(walkthrough, "_NOTE", altered),
            patch.object(walkthrough.Notebook, "export", side_effect=AssertionError("export")),
            patch.object(walkthrough, "assess_npv", side_effect=AssertionError("valuation")),
            self.assertRaisesRegex(RuntimeError, "Ambiguous synthetic payment"),
        ):
            walkthrough.run()
