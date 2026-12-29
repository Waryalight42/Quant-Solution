import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.applications.quantimpact import evidence
from quant_solution.documents.library import scope
from quant_solution.documents.money import check_balance, decimal_reading, read_amount
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Anchor, Claim, Review
from quant_solution.project import Project
from quant_solution.research.value_trials import measure


class MoneyTests(unittest.TestCase):
    def test_signs_and_literal_markers(self):
        with localcontext() as ctx:
            ctx.prec = 2
            for line in ("(£1,480.03)", "−£1480.03", "£−1,480.03", "£1,480.03-", "£ 1,480.03 −"):
                item = read_amount(line)
                assert item
                self.assertEqual(item.raw, line)
                self.assertEqual(item.marker, "£")
                self.assertEqual(item.value, Decimal("-1480.03"))
        self.assertEqual(decimal_reading("USD +7.05"), Decimal("7.05"))
        for line in (
            "-€-1.00",
            "($-1.00)",
            "($1.00)-",
            "10.00",
            "9",
            "$1.000",
            "$1,,123.40",
            "$O.00",
            "$2,40",
            "£2.00 EUR",
            "$1.00\n",
            "$1e2.00",
            "USD 1 02.00",
        ):
            self.assertIsNone(read_amount(line))

    def test_unrelated_snapshot_refused(self):
        with self.assertRaises(ValueError):
            measure({"split": "calibration"})


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.book = Notebook(Project(root.name, create=True))
        self.lib = self.book.library
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            self.lib.permissions.decide(
                scope("deposit"), action, Decision.ALLOW, reason="Study", evidence="Exercise"
            )
        d = self.lib.ingest("deposit", b"($100.00)\n$121.00\n", "text")
        self.extraction = self.lib.extract(d.id)
        self.rows = self.lib.observations(self.extraction.id)
        self.claim = Claim(
            "fund",
            "financial_application",
            "Two equally spaced payments",
            tuple(Anchor(r.id) for r in self.rows),
            assumptions=evidence.CONVENTIONS,
        )
        self.by = {"actor": "reviewer", "reason": "Read the two signed amounts"}
        self.initial = self.book.propose(self.claim, **self.by)
        self.rv = self.book.review(
            "fund", self.initial.token, Review.ACCEPT, acknowledge=self.claim.assumptions, **self.by
        )
        self.args: dict[str, Any] = {
            "marker": "$",
            "rate": Decimal("0.10"),
            "reported": -110,
            "threshold": 0,
            "materiality": 0.01,
            "assumptions": evidence.CONVENTIONS,
        }

    def test_signed_decision_and_origin(self):
        r = evidence.assess_npv(self.book, "fund", self.rv.token, injected=True, **self.args)
        self.assertAlmostEqual(r.estimate, 10.0)
        self.assertEqual((r.reference_numerator, r.reference_denominator), (10, 1))
        self.assertEqual(r.impact["decision_reversals"], 1)
        self.assertEqual(r.impact["origin"], "injected report")
        self.assertEqual(r.impact["prioritized"]["corrected"], 1)
        self.assertEqual(self.book.get("fund").token, self.rv.token)

    def test_wrong_revision_units_or_assumptions(self):
        with self.assertRaises(PermissionError):
            evidence.assess_npv(self.book, "fund", self.initial.token, **self.args)
        for change in (
            {"marker": "EUR"},
            {"rate": Decimal("1e-1000")},
            {"rate": Decimal("NaN")},
            {"assumptions": ()},
        ):
            with self.assertRaises((ValueError, PermissionError)):
                evidence.assess_npv(self.book, "fund", self.rv.token, **{**self.args, **change})

    def test_permission_withdrawn_during_run(self):
        original = evidence.solve

        def change(*args, **kwargs):
            solved = original(*args, **kwargs)
            self.lib.permissions.decide(
                scope("deposit"), Action.INDEX, Decision.REVOKE, reason="Closed", evidence="Study"
            )
            return solved

        with (
            patch.object(evidence, "solve", side_effect=change),
            self.assertRaises(PermissionError),
        ):
            evidence.assess_npv(self.book, "fund", self.rv.token, **self.args)

    def test_selection_and_aggregation(self):
        ids = tuple(r.id for r in self.rows)

        def balance(keys=ids, unit="$"):
            return check_balance(
                self.lib, self.extraction.id, keys, marker=unit, reserve=Decimal("21.01")
            )

        with self.assertRaises(ValueError):
            balance()
        with self.assertRaises(ValueError):
            balance(ids + ids)
        with self.assertRaises(PermissionError):
            balance(("a" * 64,))
        simulated = [replace(r, engine="tesserocr") for r in self.rows]
        with patch.object(self.lib, "observations", return_value=simulated), localcontext() as ctx:
            ctx.prec = 1
            self.assertTrue(balance().below_reserve)
            self.assertEqual(balance().net, Decimal("21.00"))
            with self.assertRaises(ValueError):
                balance(unit="€")
        with (
            patch.object(self.lib, "observations", side_effect=[simulated, []]),
            self.assertRaises(PermissionError),
        ):
            balance()
