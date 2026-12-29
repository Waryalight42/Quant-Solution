"""Index lifecycle, permission changes and literal query behavior on real notebooks."""

import math
import unittest
from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.base import Refused
from quant_solution.documents.library import component_scope, scope
from quant_solution.knowledge import search
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Anchor, Claim, Formula, Link, Review
from quant_solution.knowledge.search import BACKENDS, Index, tokenize
from quant_solution.project import Project, timestamp
from quant_solution.research import retrieval_trials

BY = {"actor": "reader", "reason": "Original ranking exercise"}
AVAILABLE = tuple(b for b in BACKENDS if retrieval_trials._version(b) is not None)
LEXICAL = tuple(b for b in AVAILABLE if b != "latent")


class SearchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Notebook(Project(folder.name, create=True))
        self.anchor = self.seed("study")

    def decide(self, target, action, decision=Decision.ALLOW, expires=None):
        self.book.library.permissions.decide(
            target,
            action,
            decision,
            reason="Original",
            evidence="Exercise",
            expires_ms=expires,
        )

    def seed(self, source):
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            self.decide(scope(source), action)
        library = self.book.library
        document = library.ingest(source, b"5+4", "text")
        return Anchor(library.observations(library.extract(document.id).id)[0].id)

    def submit(self, key, statement, *, anchor=None, kind="example", accept=True, **fields):
        claim = Claim(key, kind, statement, (anchor or self.anchor,), **fields)
        proposal = self.book.propose(claim, **BY)
        return self.accept(proposal) if accept else proposal

    def accept(self, revision):
        return self.book.review(
            revision.claim.key,
            revision.token,
            Review.ACCEPT,
            acknowledge=revision.claim.declarations,
            **BY,
        )

    def test_fields_filters_and_permission_before_indexing(self):
        item = self.submit(
            "calculation",
            "A simple addition",
            kind="identity",
            aliases=("SUM",),
            assumptions=("Integer inputs",),
            formula=Formula("5+4", "9"),
        )
        self.submit("unresolved", "Addition review", accept=False)
        with Index(self.book) as index:
            (result,) = index.find("calculation identity addition sum integer 5 9")
            self.assertEqual(result.token, item.token)
            self.assertEqual(result.statement, item.claim.statement)
            self.assertEqual(result.status, "accepted")
            self.assertEqual(
                result.matched, ("calculation", "identity", "addition", "sum", "integer", "5")
            )
            self.assertFalse(index.find("9"))  # The comparator is not indexed.
            self.assertEqual(index.rebuild(), 1)
            self.assertEqual(index.rebuild(status=""), 2)
            self.assertEqual(index.find("addition", status="pending")[0].subject, "unresolved")
            self.assertFalse(index.find("addition", kind="example"))
            self.assertEqual(index.find("addition", kind="identity")[0].subject, "calculation")
            self.decide(scope("study"), Action.INDEX, Decision.DENY)
            self.assertEqual(index.rebuild(status=""), 0)
            self.assertIn("calculation", self.book.entries())

    def test_literal_terms_no_query_language_and_stable_ties(self):
        self.submit("second", "Café Straße １２３ OR")
        self.submit("first", "Café Straße １２３ OR")
        self.submit("other", "Other words")
        self.assertEqual(tokenize("Ｓtraße_１２３ café"), ("strasse", "123", "café"))
        for backend in LEXICAL:
            with self.subTest(backend=backend), Index(self.book, backend=backend) as index:
                query = '"Straße" OR STRASSE_123 NEAR(*): -excluded'
                hits = index.find(query)
                self.assertEqual([h.subject for h in hits], ["first", "second"])
                self.assertEqual(hits[0].matched, ("strasse", "or", "123"))
                self.assertEqual(hits[0].score, hits[1].score)
                self.assertEqual(index.find("OR", limit=1)[0].subject, "first")
                self.assertFalse(index.find("cafe"))
                self.assertFalse(index.find('"); DROP TABLE docs; --'))
                self.assertEqual(len(index.find("café")), 2)
                self.assertEqual(index.rebuild(), 3)
                self.assertEqual(index.find(query), hits)

    def test_strict_input_limits_and_empty_selection(self):
        with self.assertRaises(ValueError):
            Index(self.book, backend="unknown")
        with Index(self.book) as index:
            self.assertEqual(index.rebuild(), 0)
            self.assertFalse(index.find("example"))
            for query in ("", "*", "a" * 257, "a\nb", " ".join(map(str, range(25)))):
                with self.subTest(query=query), self.assertRaises(ValueError):
                    index.find(query)
            for invalid in (
                {"limit": True},
                {"limit": 101},
                {"limit": 0},
                {"status": False},
                {"status": None},
                {"kind": 0},
                {"kind": "A B"},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    index.find("example", **invalid)

    def test_old_tokens_and_revoked_reviews_never_return(self):
        before = self.submit("record", "Past reading")
        with Index(self.book) as index:
            self.assertEqual(index.find("past")[0].token, before.token)
            revised = self.book.correct(
                replace(before.claim, statement="Future reading"), before.token, **BY
            )
            self.assertFalse(index.find("past", status=""))
            self.assertFalse(index.find("future"))
            self.assertEqual(index.find("future", status="corrected")[0].token, revised.token)
            current = self.accept(revised)
            self.assertEqual(index.find("future")[0].token, current.token)
            self.book.review(
                "record", current.token, Review.REVOKE, actor=BY["actor"], reason=BY["reason"]
            )
            self.assertFalse(index.find("future", status=""))
            self.assertFalse(index.find("future", status="revoked"))
            self.assertEqual(index.rebuild(status=""), 0)

    def test_grant_expiry_and_revocation_invalidate_every_backend(self):
        base = self.submit("base", "Orchid threshold", anchor=self.seed("base"))
        self.submit("child", "Orchid derivative", links=(Link("requires", base.claim.key),))
        self.submit("other", "Separate reading")
        for backend in AVAILABLE:
            with self.subTest(backend=backend), Index(self.book, backend=backend) as index:
                expires = timestamp() + 60_000
                self.decide(scope("base"), Action.INDEX, expires=expires)
                self.assertEqual(index.rebuild(), 3)
                self.assertTrue(index.find("orchid"))
                with patch(
                    "quant_solution.acquisition.permissions.timestamp", return_value=expires
                ):
                    self.assertFalse(index.find("orchid", status=""))
                    self.assertEqual(index.rebuild(), 1)
                    self.assertEqual(index.find("separate")[0].subject, "other")
                self.assertTrue(index.find("orchid"))
                self.decide(scope("base"), Action.INDEX, Decision.REVOKE)
                self.assertFalse(index.find("orchid"))
                self.assertEqual(index.rebuild(), 1)
            self.assertIsNone(index._score)

    def test_component_requires_separate_index_grant(self):
        library = self.book.library
        document = library.ingest("study", b"<article><fig>Sky</fig></article>", "jats")
        target = component_scope(document.id, "figure-1")
        for action in (Action.STORE, Action.EXTRACT):
            self.decide(target, action)
        row = library.observations(library.extract(document.id).id)[0]
        self.submit("blue", "Sky", anchor=Anchor(row.id))
        with Index(self.book) as index:
            self.assertFalse(index.find("sky"))
            self.decide(target, Action.INDEX)
            self.assertEqual(index.find("sky")[0].subject, "blue")
            self.decide(target, Action.EXTRACT, Decision.REVOKE)
            self.assertFalse(index.find("sky", status=""))

    def test_stale_source_replacement_removes_results(self):
        self.submit("prior", "Elm")
        with Index(self.book) as index:
            self.assertEqual(index.rebuild(), 1)
            self.book.library.ingest("study", b"new source", "text")
            self.assertFalse(index.find("elm"))
            self.assertFalse(index.find("elm", status=""))

    def test_altered_scores_do_not_supply_content_or_override_literal_matching(self):
        valid = self.submit("correct", "Orchid")
        self.submit("other", "Separate")
        self.submit("pending", "Orchid", accept=False)
        self.submit("invalid", "Orchid")
        self.submit("negative", "Orchid")
        self.submit("infinite", "Orchid")
        self.submit("malformed", "Orchid")
        with Index(self.book) as index:
            index.rebuild()
            index._score = lambda _: {
                "missing": 100.0,
                "other": 99.0,
                "pending": 98.0,
                "invalid": math.nan,
                "negative": -1.0,
                "infinite": math.inf,
                "malformed": "bad",
                "correct": 1.0,
            }
            (hit,) = index.find("orchid")
            self.assertEqual(hit.token, valid.token)
            self.assertEqual(hit.statement, valid.claim.statement)
            self.assertEqual(index.rebuild(), 6)
            self.assertEqual(len(index.find("orchid")), 5)

    def test_corrupt_ledger_refuses_cached_result_and_discards_index(self):
        valid = self.submit("current", "Orchid")
        with Index(self.book) as index:
            index.rebuild()
            with self.book.project.db(write=True) as db:
                db.execute("UPDATE knowledge_events SET payload='{}' WHERE token=?", (valid.token,))
            with self.assertRaises(Refused):
                index.find("orchid")
            self.assertIsNone(index._score)

    @unittest.skipUnless("latent" in AVAILABLE, "Optional NumPy projection")
    def test_repeated_singular_values_use_stable_row_order(self):
        for letter in "bac":
            self.submit(letter, letter + "s")
        entries = self.book.entries(Action.INDEX)

        def rank(items):
            with (
                patch.object(self.book, "entries", return_value=items),
                Index(self.book, backend="latent") as view,
            ):
                return [(hit.subject, hit.score) for hit in view.find("as")]

        self.assertEqual(rank(entries), rank(dict(sorted(entries.items()))))

    def test_withdraw_restore_between_score_checks_invalidates_query(self):
        self.submit("origin", "Orchid")
        with Index(self.book) as index:
            index.rebuild()
            old = index._score

            def change(words):
                assert old is not None
                result = old(words)
                self.decide(scope("study"), Action.INDEX, Decision.REVOKE)
                self.decide(scope("study"), Action.INDEX, Decision.ALLOW)
                return result

            index._score = change
            with self.assertRaises(PermissionError):
                index.find("orchid")
            self.assertIsNone(index._score)
            self.assertTrue(index.find("orchid"))

    def test_permission_changes_during_scoring_or_build_fail_closed(self):
        self.submit("origin", "Orchid")
        self.submit("other", "Different", anchor=self.seed("other"))
        with Index(self.book) as index:
            index.rebuild()
            original = index._score

            def changed(query):
                assert original is not None
                scores = original(query)
                # Even a non-hit contributed to the inverse document frequencies.
                self.decide(scope("other"), Action.INDEX, Decision.REVOKE)
                return scores

            index._score = changed
            with self.assertRaises(PermissionError):
                index.find("orchid")
            self.assertIsNone(index._score)
            self.assertTrue(index.find("orchid"))
            build = search._core

            def revoked(corpus):
                result = build(corpus)
                self.decide(scope("study"), Action.INDEX, Decision.REVOKE)
                return result

            with patch.object(search, "_core", revoked), self.assertRaises(PermissionError):
                index.rebuild()
            self.assertIsNone(index._score)
            self.assertFalse(index.find("orchid"))

    def test_interrupted_build_discards_partial_cache_and_retries(self):
        self.submit("sample", "Orchid")
        with Index(self.book) as index:
            self.assertTrue(index.find("orchid"))
            with (
                patch.object(search, "_core", side_effect=RuntimeError("interrupted")),
                self.assertRaisesRegex(RuntimeError, "interrupted"),
            ):
                index.rebuild()
            self.assertIsNone(index._score)
            self.assertTrue(index.find("orchid"))
            index.close()
            index.close()
            self.assertEqual(index.rebuild(), 1)

    def test_index_limits_and_missing_optional_backends(self):
        self.submit("sample", "Orchid")
        with Index(self.book) as index:
            with (
                patch.object(search, "terms", return_value=("term",) * 400_001),
                self.assertRaisesRegex(ValueError, "Narrow"),
            ):
                index.rebuild()
            self.assertTrue(index.find("orchid"))
        if "latent" in AVAILABLE:
            with self.assertRaisesRegex(ValueError, "smaller selection"):
                search._latent({str(i): ("a",) for i in range(129)})
            with self.assertRaisesRegex(ValueError, "vocabulary"):
                search._latent({"test": tuple(map(str, range(2049)))})
        for backend in set(BACKENDS) - set(AVAILABLE):
            with Index(self.book, backend=backend) as index, self.assertRaises(RuntimeError):
                index.rebuild()


class RetrievalTrialTests(unittest.TestCase):
    def test_report_includes_calibrated_controls_and_absent_backends(self):
        result = retrieval_trials.benchmark(1)
        self.assertEqual(result["documents"], 24)
        self.assertEqual(len(result["labels"]), 14)
        self.assertTrue(result["graph"]["core"]["correct"])
        self.assertEqual(set(result["search"]), set(BACKENDS))
        for backend, data in result["search"].items():
            self.assertEqual(data["available"], backend in AVAILABLE)
            if not data["available"]:
                continue
            self.assertEqual(set(data["top_3"]), set(result["labels"]))
            self.assertTrue(all(len(order) <= 3 for order in data["top_3"].values()))
            self.assertFalse(data["top_3"]["quasar telescope"])
            self.assertEqual(data["negatives_with_hits"], 1)
        baseline = result["search"]["core"]
        self.assertAlmostEqual(baseline["precision_at_3"], 25 / 36)
        self.assertAlmostEqual(baseline["recall_at_3"], 5 / 6)
        self.assertEqual(baseline["mrr_at_3"], 1.0)
        for invalid in (False, 0, 21):
            with self.assertRaises(ValueError):
                retrieval_trials.benchmark(invalid)
