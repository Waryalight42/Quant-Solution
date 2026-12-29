"""Independent local evidence checks with invented amounts and disposable workspaces."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from fractions import Fraction
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.applications.quantimpact import evidence
from quant_solution.documents.library import Observation, scope
from quant_solution.documents.money import check_balance, read_amount
from quant_solution.knowledge import search
from quant_solution.knowledge.gaps import Limits, Objective, investigate
from quant_solution.knowledge.notebook import Conflict, Notebook
from quant_solution.knowledge.records import Anchor, Claim, Formula, Link, Review, Revision
from quant_solution.project import Project


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.book = Notebook(Project(scratch.name, create=True))
        self.lib = self.book.library

    def rule(self, source: str, action: Action, decision: Decision = Decision.ALLOW):
        self.lib.permissions.decide(
            scope(source), action, decision, reason="Local exercise", evidence="Original test lines"
        )

    def notes(self, source: str, body: str) -> list[Observation]:
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            self.rule(source, action)
        doc = self.lib.ingest(source, body.encode(), "text", reference="synthetic")
        run = self.lib.extract(doc.id)
        return self.lib.observations(run.id)

    def accept(self, claim: Claim) -> Revision:
        proposal = self.book.propose(claim, actor="author", reason="New observation")
        return self.book.review(
            claim.key,
            proposal.token,
            Review.ACCEPT,
            actor="reader",
            reason="Reviewed order and scope",
            acknowledge=claim.declarations,
        )

    def schedule(
        self,
        rows: list[Observation],
        *,
        subject: str = "plan",
        declarations: tuple[str, ...] = evidence.CONVENTIONS,
    ) -> Revision:
        return self.accept(
            Claim(
                subject,
                "financial_application",
                "Ordered payments",
                tuple(Anchor(r.id) for r in rows),
                assumptions=declarations,
            )
        )

    def assess(self, receipt: Revision, **overrides):
        options: dict[str, Any] = {
            "marker": "USD",
            "rate": Decimal("0.10"),
            "assumptions": evidence.CONVENTIONS,
            "reported": 10,
            "threshold": 0,
            "materiality": 0.01,
        }
        options.update(overrides)
        return evidence.assess_npv(self.book, receipt.claim.key, receipt.token, **options)

    def test_signs_grouping_and_decimal_context(self):
        valid = (
            ("USD 41.00−", "USD", "-41.00"),
            ("(£1,205.50)", "£", "-1205.50"),
            ("EUR\u202f−0.50", "EUR", "-0.50"),
            ("+ € 0.05", "€", "0.05"),
            ("GBP -0.00", "GBP", "-0.00"),
            (" − USD\u00a0999,999,999,999.99 ", "USD", "-999999999999.99"),
        )
        with localcontext() as context:
            context.prec = 2
            for text, marker, signed in valid:
                with self.subTest(text=text):
                    parsed = read_amount(text)
                    assert parsed is not None
                    self.assertEqual((parsed.raw, parsed.marker), (text, marker))
                    self.assertEqual(parsed.value.as_tuple(), Decimal(signed).as_tuple())
        for text in (
            "USD 2.00–",
            "(USD -2.00)",
            "−USD 2.00-",
            "+$2.00−",
            "$-+2.00",
            "EUR 1.000,00",
            "GBP 01.00",
            "$1,23.00",
            "USD 1,000.000",
            "USD 3.0",
            "AUD 2.00",
            "USD $2.00",
            "USD ２.00",
            "£\u200b4.00",
            "$1.00\n$2.00",
            "$1.00 per day",
            "USD 3.00 million",
            "USD 1,000,000,000,000.00",
        ):
            with self.subTest(text=text):
                self.assertIsNone(read_amount(text))

    def test_balance_requires_single_ocr_run_and_rechecks_source(self):
        rows = self.notes("balance", "USD 999,999,999,999.99\n(USD 999,999,999,999.98)\n$ 0.01")
        ids = tuple(row.id for row in rows[:2])
        run = rows[0].run
        threshold = Decimal("0.01")

        def balance(selected=ids):
            return check_balance(self.lib, run, selected, marker="USD", reserve=threshold)

        with self.assertRaises(ValueError):
            balance()
        # Only the engine tag is substituted to exercise the isolated balance scorer.
        # This is no measure of optical recognition accuracy.
        readings = [replace(row, engine="rapidocr") for row in rows]
        with patch.object(self.lib, "observations", return_value=readings), localcontext() as ctx:
            ctx.prec = 2
            result = balance()
            self.assertEqual(result.net, threshold)
            self.assertFalse(result.below_reserve)
            with self.assertRaises(ValueError):
                balance((ids[0], ids[0]))
            with self.assertRaises(ValueError):
                balance((*ids, rows[2].id))
            with self.assertRaises(PermissionError):
                balance((ids[0], "f" * 64))
        with (
            patch.object(self.lib, "observations", side_effect=(readings, readings[1:])),
            self.assertRaises(PermissionError),
        ):
            balance()
        self.rule("balance", Action.EXTRACT, Decision.REVOKE)
        with self.assertRaises(PermissionError):
            balance()

    def test_anchors_cannot_clip_sign_units_or_precision(self):
        rows = self.notes(
            "clips",
            "-USD 100.00\nUSD 100.00-\n(USD 100.00)\nUSD 100.00 thousand\nUSD 100.001\nUSD 121.00",
        )
        for i, (start, end) in enumerate(((1, None), (0, 10), (1, 11), (0, 10), (0, 10))):
            with self.subTest(line=rows[i].region.raw):
                anchors = (Anchor(rows[i].id, start, end), Anchor(rows[-1].id))
                receipt = self.accept(
                    Claim(
                        f"clip{i}",
                        "financial_application",
                        "Payments",
                        anchors,
                        assumptions=evidence.CONVENTIONS,
                    )
                )
                with self.assertRaises(ValueError):
                    self.assess(receipt)
        for i in range(3):
            with self.subTest(whole=rows[i].region.raw):
                ok = self.schedule([rows[i], rows[-1]], subject=f"whole{i}")
                assessment = self.assess(ok)
                self.assertEqual(
                    (assessment.reference_numerator, assessment.reference_denominator), (10, 1)
                )

    def test_first_payment_is_now_and_order_is_pinned(self):
        rows = self.notes("ordered", "(USD 100.00)\nUSD 55.00\nUSD 72.60")
        for i, selected in enumerate((rows, list(reversed(rows)))):
            accepted = self.schedule(selected, subject=f"flow{i}")
            result = self.assess(accepted, reported=-1, injected=True)
            amounts: tuple[int, ...] = (-10000, 5500, 7260)
            if i:
                amounts = tuple(reversed(amounts))
            exact = sum(
                Fraction(cents, 100) * Fraction(10, 11) ** j for j, cents in enumerate(amounts)
            )
            self.assertEqual(
                Fraction(result.reference_numerator, result.reference_denominator), exact
            )
            self.assertEqual(result.observations, tuple(row.id for row in selected))
            self.assertEqual(result.source_count, 1)
            self.assertEqual(result.impact["origin"], "injected report")
            self.assertEqual(result.impact["decision_reversals"], 1)
        early = self.schedule(rows, subject="incomplete", declarations=evidence.CONVENTIONS[:-1])
        with self.assertRaises(ValueError):
            self.assess(early)
        with self.assertRaises(PermissionError):
            self.assess(accepted, assumptions=evidence.CONVENTIONS[:-1])
        for rate in (Decimal("NaN"), Decimal(-1), Decimal("0.0000000000001"), 0.1):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                self.assess(accepted, rate=rate)

    def test_mixed_literal_currency_markers_are_ambiguous(self):
        rows = self.notes("money", "-USD 8.00\n$8.80\nEUR 8.80\nGBP 8.80")
        for i, partner in enumerate(rows[1:]):
            receipt = self.schedule([rows[0], partner], subject=f"mixed{i}")
            with self.assertRaises(ValueError):
                self.assess(receipt)

    def test_report_one_cent_from_exact_answer_is_material(self):
        receipt = self.schedule(self.notes("boundary", "-USD 100.00\nUSD 121.00"))
        for report in (9.99, 10.01):
            with self.subTest(report=report):
                result = self.assess(receipt, reported=report)
                self.assertEqual(result.impact["material_errors"], 1)
                self.assertTrue(result.impact["cases"][0]["material"])
        self.assertEqual(self.assess(receipt, reported=10).impact["material_errors"], 0)

    def test_threshold_rounded_onto_exact_reference_is_refused(self):
        receipt = self.schedule(self.notes("rounded", "-USD 0.01\nUSD 3.25"))
        # The exact NPV lies just below a decision boundary. Rounding it to a
        # binary64 reference alone would conceal the caller's decision reversal.
        reference = Fraction(32393, 10700)
        threshold = 3.0273831775700937
        self.assertLess(reference, Fraction(str(threshold)))
        self.assertEqual(float(reference), threshold)
        with self.assertRaises(ArithmeticError):
            self.assess(receipt, rate=Decimal("0.07"), reported=4, threshold=threshold)

    def test_assessment_requires_each_source_and_the_current_review(self):
        initial = self.notes("start", "USD -40.00")
        income = self.notes("later", "USD 55.00")
        receipt = self.schedule(initial + income)
        self.assertEqual(self.assess(receipt).source_count, 2)
        self.rule("later", Action.INDEX, Decision.REVOKE)
        with self.assertRaises(PermissionError):
            self.assess(receipt)
        self.assertTrue(self.book.get("plan").accepted)
        self.rule("later", Action.INDEX)
        replacement = self.book.correct(
            replace(receipt.claim, statement="Corrected explanation"),
            receipt.token,
            actor="new-reader",
            reason="Reconsidered the schedule",
        )
        with self.assertRaises(PermissionError):
            self.assess(replacement)
        approved = self.book.review(
            "plan",
            replacement.token,
            Review.ACCEPT,
            actor="new-reader",
            reason="Reviewed again",
            acknowledge=evidence.CONVENTIONS,
        )
        with self.assertRaises(PermissionError):
            self.assess(receipt)
        self.assertEqual(self.assess(approved).revision, approved.token)
        self.rule("start", Action.STORE, Decision.REVOKE)
        with self.assertRaises(PermissionError):
            self.assess(approved)

    def test_transient_renewal_during_impact_invalidates_the_assessment(self):
        receipt = self.schedule(self.notes("ledger", "USD -100.00\nUSD 121.00"))
        original = evidence.evaluate

        def renew(*args, **kwargs):
            result = original(*args, **kwargs)
            self.rule("ledger", Action.INDEX, Decision.REVOKE)
            self.rule("ledger", Action.INDEX)
            return result

        with (
            patch.object(evidence, "evaluate", side_effect=renew),
            self.assertRaises(PermissionError),
        ):
            self.assess(receipt)
        self.assertEqual(self.assess(receipt).revision, receipt.token)

    def test_rights_notice_cannot_attest_an_identity(self):
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            self.rule("article", action)
        body = (
            b"<article><front><article-meta><permissions><copyright-statement>2+2"
            b"</copyright-statement></permissions></article-meta></front>"
            b"<body><p>Substantive evidence</p></body></article>"
        )
        doc = self.lib.ingest("article", body, "jats", reference="synthetic")
        rights, paragraph = self.lib.observations(self.lib.extract(doc.id).id)
        self.assertIn("rights-text-only", rights.region.warnings)
        formula = Formula("2+2", "4")
        for subject, anchors in (
            ("rights", (Anchor(rights.id),)),
            ("both", (Anchor(rights.id), Anchor(paragraph.id))),
        ):
            claim = Claim(subject, "identity", "An arithmetic reading", anchors, formula=formula)
            proposal = self.book.propose(claim, actor="editor", reason="Check attribution")
            with self.assertRaises(Conflict):
                self.book.review(
                    subject,
                    proposal.token,
                    Review.ACCEPT,
                    actor="reader",
                    reason="No transcription supplied",
                )
        with search.Index(self.book) as index:
            self.assertEqual(index.find("arithmetic"), ())

    def test_early_lead_still_needs_all_declarations_and_byte_budget(self):
        first, second = self.notes("terms", "Principal\nYield")
        self.accept(
            Claim(
                "basis", "definition", "Prêt", (Anchor(first.id),), assumptions=("nominal amount",)
            )
        )
        self.accept(
            Claim(
                "value",
                "definition",
                "Net",
                (Anchor(second.id),),
                links=(Link("requires", "basis"),),
            )
        )
        request = Objective(
            "Prêt?", ("value",), variables=("rate",), inputs=(("rate", "0.02 per period"),)
        )
        step = investigate(self.book, request, Limits(requests=3, leads=1), strategy="relevance")
        self.assertTrue(step.withheld)
        self.assertEqual(step.undeclared, ("nominal amount",))
        complete = replace(request, assumptions=("nominal amount",))
        for strategy in ("requirements", "relevance"):
            result = investigate(
                self.book,
                complete,
                Limits(requests=3, leads=1, evidence_bytes=8),
                strategy=strategy,
            )
            self.assertEqual(result.verified_targets, ("value",))
            self.assertEqual((result.requests, result.evidence_bytes), (3, 8))
            self.assertEqual({item.subject for item in result.supported}, {"value", "basis"})
            limited = investigate(
                self.book, complete, Limits(leads=1, evidence_bytes=7), strategy=strategy
            )
            self.assertTrue(limited.withheld)
            self.assertIn("bytes", limited.stops)
            self.assertLessEqual(limited.evidence_bytes, 7)
        absent = investigate(self.book, replace(complete, inputs=()), Limits(leads=0))
        self.assertTrue(absent.withheld)
        self.assertEqual(absent.missing, ("rate",))
        self.assertTrue(investigate(self.book, complete, Limits(depth=0, leads=0)).withheld)

    def test_loss_of_premise_removes_cached_and_discovered_dependents(self):
        premise = self.notes("underlying", "Item A")[0]
        application = self.notes("reader", "Item B")[0]
        self.accept(Claim("basis", "definition", "Basis only", (Anchor(premise.id),)))
        receipt = self.accept(
            Claim(
                "derived",
                "definition",
                "Linked cash result",
                (Anchor(application.id),),
                links=(Link("applies_to", "basis"),),
            )
        )
        objective = Objective("cash?", ("derived",))
        with search.Index(self.book) as index:
            self.assertEqual(index.find("cash")[0].token, receipt.token)
            self.assertFalse(investigate(self.book, objective).withheld)
            self.rule("underlying", Action.INDEX, Decision.REVOKE)
            self.assertEqual(index.find("cash", status=""), ())
            hidden = investigate(self.book, objective)
            self.assertTrue(hidden.withheld)
            self.assertEqual(hidden.supported + hidden.related, ())
            self.assertNotIn("basis", repr(hidden))
            self.rule("underlying", Action.INDEX)
            self.assertEqual(index.find("cash")[0].token, receipt.token)
            self.rule("underlying", Action.EXTRACT, Decision.REVOKE)
            self.assertEqual(index.find("cash"), ())
            with self.assertRaises(KeyError):
                self.book.history("derived")

    def test_expired_nonmatching_corpus_entry_invalidates_current_scores(self):
        public = self.notes("lasting", "Stable data")[0]
        transient = self.notes("short", "Short-lived data")[0]
        self.accept(Claim("stable", "definition", "Durable ledger", (Anchor(public.id),)))
        self.accept(Claim("fleeting", "definition", "Temporary finding", (Anchor(transient.id),)))
        moment = 1000
        original = search._core

        def expiring(corpus):
            score = original(corpus)

            def calculate(query):
                nonlocal moment
                values = score(query)
                moment = 2000
                return values

            return calculate

        with patch("quant_solution.acquisition.permissions.timestamp", side_effect=lambda: moment):
            self.lib.permissions.decide(
                scope("short"),
                Action.INDEX,
                Decision.ALLOW,
                reason="Brief access",
                evidence="Temporary",
                expires_ms=2000,
            )
            generation = self.book.generation()
            with search.Index(self.book) as index:
                with (
                    patch.object(search, "_core", side_effect=expiring),
                    self.assertRaises(PermissionError),
                ):
                    index.find("durable")
                self.assertEqual(self.book.generation(), generation)
                self.assertEqual([h.subject for h in index.find("durable")], ["stable"])
                self.assertEqual(index.find("temporary"), ())

    def test_discovered_key_is_not_exposed_if_its_source_is_withdrawn(self):
        row = self.notes("temporary", "Own evidence")[0]
        self.accept(Claim("concealed", "definition", "Rare statement", (Anchor(row.id),)))
        inspect = self.book.inspect

        def withdraw(subject):
            self.rule("temporary", Action.EXTRACT, Decision.REVOKE)
            return inspect(subject)

        with (
            patch.object(self.book, "inspect", side_effect=withdraw),
            self.assertRaises(PermissionError) as caught,
        ):
            investigate(self.book, Objective("Rare?"))
        self.assertNotIn("concealed", str(caught.exception))

    def test_normalization_expansion_keeps_explicit_target_usable(self):
        note = self.notes("roman", "Term")[0]
        self.accept(Claim("anchor", "definition", "Ordinal definition", (Anchor(note.id),)))
        # NFKC expands each single Roman numeral into four ASCII characters.
        objective = Objective("Ⅷ" * 81, ("anchor",))
        result = investigate(self.book, objective)
        self.assertEqual(result.verified_targets, ("anchor",))
        self.assertEqual(result.requests, 2)
        self.accept(Claim("early", "definition", "Needle", (Anchor(note.id),)))
        self.accept(Claim("late", "definition", "x22", (Anchor(note.id),)))
        query = "Ⅷ" * 81 + " needle " + " ".join(f"x{i}" for i in range(25))
        leads = investigate(self.book, Objective(query))
        self.assertEqual(tuple(f.subject for f in leads.related), ("early",))
        self.assertTrue(leads.withheld)


if __name__ == "__main__":
    unittest.main()
