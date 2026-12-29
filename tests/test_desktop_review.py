"""Use real temporary ledgers. A graphical smoke test always keeps the root withdrawn."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from quant_solution.acquisition.permissions import Action, Decision, timestamp
from quant_solution.documents.library import scope
from quant_solution.interfaces import review
from quant_solution.knowledge.notebook import Conflict, Notebook
from quant_solution.knowledge.records import Anchor, Claim, Formula, Review
from quant_solution.project import Project


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.book = Notebook(Project(self.path, create=True))
        self.session = review.Session(self.path)

    def seed(self, *, expires=None):
        for action in (Action.STORE, Action.EXTRACT):
            self.book.library.permissions.decide(
                scope("example"),
                action,
                Decision.ALLOW,
                reason="Local study",
                evidence="Invented note",
                expires_ms=expires,
            )
        doc = self.book.library.ingest("example", b"PV = 105/1.05\nOne period.", "text")
        source, period = self.book.library.observations(self.book.library.extract(doc.id).id)
        base = Claim(
            "pv",
            "identity",
            "Present value is 100.",
            (Anchor(source.id, 5), Anchor(period.id)),
            assumptions=("One period", "Five percent discount rate"),
            formula=Formula("105 / 1.05", "100"),
        )
        self.book.propose(base, actor="author", reason="Calculate the present value")
        self.book.propose(
            Claim("other", "definition", "Contrary note", (Anchor(period.id, against=True),)),
            actor="author",
            reason="Check for disagreement",
        )
        return base

    def panel(self):
        (item,) = self.session.queue("PV")
        return self.session.inspect(item)

    def test_empty_and_missing_folder_never_creates_a_project(self):
        self.assertFalse(self.session.queue())
        missing = self.path / "missing"
        with self.assertRaises(FileNotFoundError):
            review.Session(missing)
        self.assertFalse(missing.exists())
        with self.assertRaises(ValueError):
            review.Session("")

    def test_permissions_and_exact_spans_are_independent_of_attestation(self):
        claim = self.seed()
        panel = self.panel()
        self.assertEqual(panel.entry.claim, claim)
        self.assertIn("Store #", panel.permissions[0])
        self.assertIn("Extract #", panel.permissions[0])
        self.assertIn("105 / 1.05", review._claim(panel.entry))
        self.assertEqual(claim.anchors[0].excerpt(panel.observations[0].region.raw), "105/1.05")
        self.assertEqual(review._display("a\u202eb\0"), "a\\u202eb\\x00")
        self.assertIn("Accept", panel.choices)
        with self.assertRaises(review.Incomplete):
            self.session.submit("Accept", "reviewer", "")
        for assumptions, reading in (
            (claim.declarations, "105/1.05"),
            (claim.declarations[:1], "105 / 1.05"),
        ):
            with self.assertRaises(review.Incomplete):
                self.session.submit(
                    "Accept", "reviewer", "Compared", acknowledge=assumptions, transcription=reading
                )
        accepted = self.session.submit(
            "Accept",
            "reviewer",
            "Compared",
            acknowledge=claim.declarations,
            transcription="105 / 1.05",
        )
        self.assertEqual(accepted.action, Review.ACCEPT)
        self.assertEqual(accepted.transcription, "105 / 1.05")
        self.assertEqual(accepted.acknowledged, claim.declarations)
        self.assertEqual(len(self.book.history("pv")), 2)
        self.assertFalse(self.session.queue("pv"))
        (item,) = self.session.queue(mode="Accepted")
        self.assertNotIn("Accept", self.session.inspect(item).choices)
        with self.assertRaises(PermissionError):
            self.book.export({"pv": accepted.token})

    def test_counterevidence_and_outstanding_request_prevent_approval(self):
        self.seed()
        (blocked,) = self.session.queue(mode="Blocked")
        panel = self.session.inspect(blocked)
        self.assertIn("contrary observation", panel.entry.blockers)
        self.assertNotIn("Accept", panel.choices)
        with self.assertRaises(review.Incomplete):
            self.session.submit("Accept", "reader", "disputed")
        self.panel()
        self.session.submit("Request evidence", "reader", "Missing timing detail")
        self.assertNotIn("Accept", self.panel().choices)
        self.session.submit("Reopen", "reader", "Review timing again")
        self.assertIn("Accept", self.panel().choices)

    def test_reject_stale_selection_and_grant_withdrawal(self):
        self.seed()
        panel = self.panel()
        self.book.review(
            "pv", panel.entry.token, Review.DEFER, actor="other", reason="Review later"
        )
        with self.assertRaises(Conflict):
            self.session.submit("Reject", "reader", "Old decision")
        self.assertIsNone(self.session.selected)
        self.assertEqual(self.panel().entry.status, "deferred")
        self.book.library.permissions.decide(
            scope("example"),
            Action.EXTRACT,
            Decision.REVOKE,
            reason="Withdraw",
            evidence="Local note",
        )
        with self.assertRaises(Conflict):
            self.session.submit("Reopen", "reader", "No authority")
        self.assertEqual(self.session.queue(mode="All visible"), ())

    def test_expiry_without_a_write_invalidates_session(self):
        end = timestamp() + 600_000
        self.seed(expires=end)
        self.panel()
        with patch.object(review, "timestamp", return_value=end), self.assertRaises(Conflict):
            self.session.check()
        self.assertIsNone(self.session.selected)
        self.assertEqual(self.session.items, ())

    def test_large_source_context_and_replacement(self):
        self.seed()
        note = ("x" * 65520 + " END USD 12").encode()
        library = self.book.library
        doc = library.ingest("example", note, "text")
        (row,) = library.observations(library.extract(doc.id).id)
        claim = Claim("long", "evidence", "Read the end.", (Anchor(row.id, 65525),))
        self.book.propose(claim, actor="author", reason="Large source")
        (item,) = self.session.queue(mode="All visible")
        panel = self.session.inspect(item)
        raw = panel.observations[0].region.raw
        self.assertEqual(review._display(raw), note.decode())
        self.assertEqual(claim.anchors[0].excerpt(raw), "USD 12")
        library.ingest("example", b"New value", "text")
        with self.assertRaises(Conflict):
            self.session.submit("Accept", "reader", "Old span")
        self.assertFalse(self.session.queue(mode="All visible"))

    def test_absent_tk_does_not_prevent_headless_operation(self):
        with patch.dict(sys.modules, {"tkinter": None}), patch.object(sys, "stderr"):
            self.assertEqual(review.main(), 2)
            self.assertFalse(self.session.queue())

    def test_hidden_window_real_decision_and_redaction(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tk unavailable")
        try:
            root = review._root()
        except tk.TclError:
            self.skipTest("No graphical display")
        root.withdraw()
        self.addCleanup(root.destroy)
        ui = review.Window(root)
        ui.picker = Mock(return_value=str(self.path))
        ui.open()
        self.assertIn("No visible", ui.message.get())
        self.seed()
        ui.query.insert(0, "pv")
        ui.refresh()
        (item,) = ui.tree.get_children()
        ui.tree.selection_set(item)
        ui.select()
        self.assertIn("105 / 1.05", ui.claim.get("1.0", "end"))
        self.assertEqual(ui.source.get(*ui.source.tag_ranges("span")), "105/1.05")
        ui.choice.set("Accept")
        ui.form()
        ui.actor.insert(0, "reader")
        ui.reason.insert(0, "Checked both lines")
        ui.reading.insert(0, "105 / 1.05")
        ui.save.invoke()
        self.assertIn("Open each observation", ui.message.get())
        ui.anchor.current(1)
        ui.show_source()
        ui.save.invoke()
        self.assertIn("tick each", ui.message.get())
        self.assertEqual(len(ui.checks), 2)
        for control, (_, flag) in zip(ui.conditions.winfo_children(), ui.checks, strict=True):
            self.assertFalse(flag.get())
            if not isinstance(control, tk.Checkbutton):
                self.fail("Each assumption requires its own control")
            control.invoke()
            self.assertTrue(flag.get())
        ui.save.invoke()
        self.assertTrue(self.book.get("pv").accepted)
        self.assertEqual(ui.claim.get("1.0", "end-1c"), "")
        ui.filter.set("Accepted")
        ui.refresh()
        ui.tree.selection_set(ui.tree.get_children()[0])
        ui.select()
        self.book.library.permissions.decide(
            scope("example"),
            Action.STORE,
            Decision.REVOKE,
            reason="Withdraw",
            evidence="Local note",
        )
        root.after_cancel(ui.timer)
        ui.check()
        self.assertIsNone(ui.session)
        self.assertEqual(ui.tree.get_children(), ())
        self.assertEqual(ui.source.get("1.0", "end-1c"), "")
        self.assertIn("changed", ui.message.get())
        self.assertEqual(ui.query.get(), "")
        self.assertEqual(ui.actor.get(), "")
        root.update_idletasks()
        self.assertEqual(root.state(), "withdrawn")
        self.assertFalse(root.winfo_ismapped())
