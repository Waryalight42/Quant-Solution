import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.library import scope
from quant_solution.knowledge.gaps import Limits, Objective, investigate
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Claim, Link
from quant_solution.research.gap_trials import benchmark, collection

BY = {"actor": "tester", "reason": "Fixture"}


class GapsTest(unittest.TestCase):
    book: Notebook

    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.book = collection(directory.name)

    def test_known_inputs_and_evidence_are_separate(self):
        query = Objective(
            "How much? Which rate?", ("worth",), ("x",), (("x", "17 EUR"),), ("fixed rate",)
        )
        report = investigate(self.book, query)
        self.assertFalse(report.withheld)
        self.assertEqual(report.topics, ("How much", "Which rate"))
        self.assertEqual(
            {v.subject for v in report.supported}, {"worth", "clock", "rate", "income"}
        )
        self.assertIn("lag", [v.subject for v in report.related])
        self.assertTrue(all(v.sources and v.revision for v in report.supported))
        self.assertTrue(
            investigate(
                self.book, Objective("Which rate?", ("worth",), ("x",), assumptions=("fixed rate",))
            ).withheld
        )

    def test_assumptions_and_missing_definitions(self):
        result = investigate(self.book, Objective("What is the rate?", ("worth", "risk")))
        self.assertTrue(result.withheld)
        self.assertEqual(result.undeclared, ("fixed rate",))
        self.assertIn("tail level", result.missing)
        self.assertNotIn("worth", [row.subject for row in result.supported])

    def test_stops_have_no_implicit_support(self):
        query = Objective("Discount?", ("worth",), assumptions=("fixed rate",))
        for field, n, reason in (
            ("requests", 1, "requests"),
            ("depth", 1, "depth"),
            ("evidence_bytes", 3, "bytes"),
        ):
            bounds = Limits(**{field: n})
            report = investigate(self.book, query, bounds)
            self.assertTrue(report.withheld)
            self.assertIn(reason, report.stops)
            self.assertLessEqual(report.requests, bounds.requests)
            self.assertLessEqual(report.evidence_bytes, bounds.evidence_bytes)

    def test_text_only_retrieval_never_answers(self):
        result = investigate(self.book, Objective("Discount the receipt?"))
        self.assertTrue(result.related)
        self.assertTrue(result.withheld)
        self.assertFalse(result.supported)

    def test_cycles_and_contradiction(self):
        anchor = self.book.get("income").claim.anchors
        for k, target in (("node1", "node2"), ("node2", "node1")):
            self.book.propose(
                Claim(k, "definition", "Chain", anchor, (Link("requires", target),)), **BY
            )
        result = investigate(self.book, Objective("Chain?", ("node1",)), Limits(leads=0))
        self.assertTrue(result.withheld)
        self.assertEqual(result.cycles, (("node1", "node2"),))
        self.assertEqual(result.requests, 2)
        self.book.propose(
            Claim("challenge", "definition", "Contrary", anchor, (Link("contradicts", "aside"),)),
            **BY,
        )
        result = investigate(self.book, Objective("Discount?", ("aside",)))
        self.assertEqual(result.contradictions, ("aside",))
        self.assertTrue(result.withheld)

    def test_hidden_source_and_midrun_permission_change(self):
        inspect = self.book.inspect

        def withdraw(subject):
            result = inspect(subject)
            self.book.library.permissions.decide(
                scope("pending"), Action.INDEX, Decision.REVOKE, reason="Test", evidence="Control"
            )
            return result

        obj = Objective("Income tax?", ("pending",))
        with (
            patch.object(self.book, "inspect", side_effect=withdraw),
            self.assertRaises(PermissionError),
        ):
            investigate(self.book, obj)
        result = investigate(self.book, obj)
        self.assertIn("pending", result.missing)
        self.assertNotIn("Draft estimate", str(result))

    def test_invalid_controls(self):
        for call in (
            lambda: Limits(depth=True),
            lambda: Limits(leads=-1),
            lambda: Objective("???"),
            lambda: Objective("rate", ("a", "a")),
            lambda: Objective("rate", inputs=(("x", "1"), ("x", "2"))),
            lambda: investigate(self.book, Objective("rate"), strategy="remote"),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_equal_budget_and_no_false_support(self):
        runs = benchmark()["strategies"]
        for data in runs.values():
            self.assertEqual(data["false_support"], 0)
            self.assertEqual(data["appropriate_abstentions"], 4)
            self.assertLessEqual(data["requests"], 40)
        self.assertEqual(runs["requirements"]["supported"], 4)
        self.assertEqual(runs["requirements"]["missing_assumptions_detected"], 1)
