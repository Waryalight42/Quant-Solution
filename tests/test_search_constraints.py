"""Independent exact-word checks on invented liquidity and storage notes."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.library import scope
from quant_solution.interfaces import cli
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Anchor, Claim, Review
from quant_solution.knowledge.search import BACKENDS, Index
from quant_solution.project import Project
from quant_solution.research.retrieval_trials import _version

AVAILABLE = tuple(name for name in BACKENDS if _version(name) is not None)
REVIEW = {"actor": "scripted-synthetic-reviewer", "reason": "Invented local exercise"}
# Each answer set is specified by the fixture author, independently of search scores.
NOTES = (
    ("a", "Buffer buffer buffer buffer for storage backup", (), ()),
    ("b", "Buffer cash settlement on weekly collateral", (), ()),
    ("c", "Buffer cash settlement for accounts", ("Contingent",), ("Daily",)),
    ("d", "Buffer cash settlement daily with insurance", (), ()),
    ("e", "Buffer cash settlements daily for deposits", (), ()),
)
CASES: tuple[tuple[tuple[str, ...], tuple[str, ...], set[str]], ...] = (
    (("cash", "settlement", "daily"), ("insurance",), {"c"}),
    (("weekly",), (), {"b"}),
    (("daily", "settlements"), (), {"e"}),
    (("cash", "daily"), ("contingent", "deposits"), {"d"}),
    (("cash", "contingent"), ("insurance", "weekly"), {"c"}),
    (("backup",), ("storage",), set()),
    (("unlisted",), (), set()),
    (("sourceonly",), (), set()),
)


class SearchConstraints(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Notebook(Project(folder.name, create=True))
        library = self.book.library
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            library.permissions.decide(
                scope("notes"), action, Decision.ALLOW, reason="Synthetic", evidence="Exercise"
            )
        source = library.ingest("notes", b"sourceonly", "text")
        anchor = Anchor(library.observations(library.extract(source.id).id)[0].id)
        for name, statement, aliases, assumptions in NOTES:
            claim = Claim(
                name, "example", statement, (anchor,), aliases=aliases, assumptions=assumptions
            )
            revision = self.book.propose(claim, **REVIEW)
            self.book.review(
                name, revision.token, Review.ACCEPT, acknowledge=claim.declarations, **REVIEW
            )

    def revoke(self):
        self.book.library.permissions.decide(
            scope("notes"), Action.INDEX, Decision.REVOKE, reason="Withdrawn", evidence="Exercise"
        )

    def test_required_and_excluded_before_limit_with_unchanged_scores(self):
        for backend in AVAILABLE:
            with self.subTest(backend=backend), Index(self.book, backend=backend) as index:
                initial = index.find("buffer")
                self.assertEqual(initial, index.find("buffer", required=(), excluded=()))
                for required, excluded, expected in CASES:
                    with self.subTest(required=required, excluded=excluded):
                        result = index.find("buffer", required=required, excluded=excluded, limit=1)
                        self.assertEqual({hit.subject for hit in result}, expected)
                        self.assertEqual(
                            result, tuple(hit for hit in initial if hit.subject in expected)
                        )
                self.assertEqual(index.find("buffer"), initial)
                if backend == "core":
                    self.assertEqual(initial[0].subject, "a")
                    self.assertEqual(
                        index.find("buffer", required=("cash",), limit=1),
                        tuple(h for h in initial if h.subject != "a")[:1],
                    )

    def test_normalize_only_words_and_preserve_other_filters(self):
        with Index(self.book) as index:
            hits = index.find(
                "buffer",
                required=("ＣＡＳＨ", "cash", "daily"),
                excluded=("INSURANCE", "deposits"),
                kind="example",
            )
            self.assertEqual([h.subject for h in hits], ["c"])
            self.assertEqual(hits[0].matched, ("buffer",))
            self.assertFalse(index.find("buffer", required=("cash",), kind="theorem"))
            self.assertFalse(index.find("buffer", required=("cash",), status="pending"))
            self.assertFalse(index.find("missing", required=("cash",)))

    def test_reject_invalid_constraints_before_reading(self):
        with (
            Index(self.book) as index,
            patch.object(self.book, "entries", side_effect=AssertionError),
        ):
            bad: Any
            for bad in (
                None,
                [],
                "cash",
                (False,),
                ("",),
                ("!",),
                ("-cash",),
                ("cash flow",),
                ("cash_flow",),
                ("x" * 257,),
                ("Ⅷ" * 65,),
                ("cash",) * 25,
            ):
                for key in ("required", "excluded"):
                    with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                        index.find("buffer", **{key: bad})
            with self.assertRaises(ValueError):
                index.find("buffer", required=("CASH",), excluded=("ｃａｓｈ",))

    def test_cached_qualifiers_cannot_bypass_withdrawal(self):
        indexes = [self.enterContext(Index(self.book, backend=b)) for b in AVAILABLE]
        for index in indexes:
            self.assertTrue(index.find("buffer", required=("cash",)))
        self.revoke()
        for index in indexes:
            self.assertFalse(index.find("buffer", required=("cash",), status=""))

    def test_mid_score_withdrawal_invalidates_even_an_empty_selection(self):
        with Index(self.book) as index:
            index.rebuild()
            rank = index._score
            assert rank is not None

            def revoke_after_score(words):
                result = rank(words)
                self.revoke()
                return result

            index._score = revoke_after_score
            with self.assertRaises(PermissionError):
                index.find("buffer", excluded=("buffer",))
            self.assertIsNone(index._score)

    def test_cli_repeatable_options_and_redacted_conflict(self):
        args = ["--project", str(self.book.project.root), "search", "buffer", "--limit", "1"]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(
                [
                    *args,
                    "--require",
                    "cash",
                    "--require",
                    "daily",
                    "--exclude",
                    "insurance",
                    "--exclude",
                    "deposits",
                ]
            )
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual(
            [h["subject"] for h in json.loads(out.getvalue())["result"]["hits"]], ["c"]
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([*args, "--require", "PrivateWord", "--exclude", "privateword"])
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertNotIn("privateword", err.getvalue().lower())
