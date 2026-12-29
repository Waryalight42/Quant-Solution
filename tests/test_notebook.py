"""Ledger invariants over independent notes, including source and permission changes."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from tempfile import TemporaryDirectory
from typing import TypedDict
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.base import Refused
from quant_solution.documents.library import component_scope, scope
from quant_solution.knowledge.notebook import Conflict, Notebook
from quant_solution.knowledge.records import Anchor, Claim, Formula, Link, Review
from quant_solution.project import Project, encode


class Reviewer(TypedDict):
    actor: str
    reason: str


BY: Reviewer = {"actor": "reviewer", "reason": "Checked the exercise by hand"}


class NotebookTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Project(tmp.name, create=True)
        self.book = Notebook(self.project)
        self.base = self.seed("period", "One cash interval")
        self.source = self.seed("calc", "Let r = 5%. PV = 105/1.05")
        self.claim = Claim(
            "pv",
            "identity",
            "The receipt has present value 100.",
            (Anchor(self.source.id, 17),),
            assumptions=("One interval",),
            formula=Formula("105/1.05", "100"),
        )

    def decide(self, name, action, decision=Decision.ALLOW):
        self.book.library.permissions.decide(
            name, action, decision, reason="Original", evidence="Exercise"
        )

    def seed(self, name, body):
        for action in (Action.STORE, Action.EXTRACT):
            self.decide(scope(name), action)
        doc = self.book.library.ingest(name, body.encode(), "text")
        return self.book.library.observations(self.book.library.extract(doc.id).id)[0]

    def propose_base(self):
        return self.book.propose(
            Claim("term", "definition", "One period", (Anchor(self.base.id),)), **BY
        )

    def accept(self, rev):
        return self.book.review(
            rev.claim.key, rev.token, Review.ACCEPT, acknowledge=rev.claim.declarations, **BY
        )

    def decide_review(self, rev, action):
        return self.book.review(rev.claim.key, rev.token, action, **BY)

    def test_defect_assumptions_and_replay(self):
        flawed = replace(self.claim, formula=Formula("105/0.105", "100"), missing=("period",))
        original = self.book.propose(flawed, **BY)
        self.assertEqual(original.check["status"], "contradiction")
        self.assertIsNotNone(original.check["counterexample"])
        with self.assertRaises(Conflict):
            self.accept(original)
        waiting = self.decide_review(original, Review.REQUEST)
        revised = self.book.correct(self.claim, waiting.token, **BY)
        self.assertEqual(revised.check["status"], "consistent")
        self.assertEqual(self.book.get("pv").status, "corrected")
        with self.assertRaises(Conflict):
            self.decide_review(revised, Review.ACCEPT)
        accepted = self.accept(revised)
        reloaded = Notebook(Project(self.project.root))
        entry, observations = reloaded.inspect("pv")
        self.assertTrue(entry.accepted)
        self.assertEqual(
            [r.token for r in reloaded.history("pv")],
            [original.token, waiting.token, revised.token, accepted.token],
        )
        self.assertEqual(entry.claim.anchors[0].excerpt(observations[0].region.raw), "105/1.05")
        self.assertEqual(
            observations[0].document.artifact.digest, self.source.document.artifact.digest
        )
        self.assertEqual(entry.revision.previous, revised.token)

    def test_events_and_disagreement_require_resolution(self):
        start = self.propose_base()
        prior = self.decide_review(start, Review.DEFER)
        disputed = self.decide_review(prior, Review.DISAGREE)
        with self.assertRaises(Conflict):
            self.accept(disputed)
        reopened = self.decide_review(disputed, Review.REOPEN)
        accepted = self.accept(reopened)
        revoked = self.decide_review(accepted, Review.REVOKE)
        with self.assertRaises(Conflict):
            self.accept(revoked)
        rejected = self.decide_review(self.decide_review(revoked, Review.REOPEN), Review.REJECT)
        self.assertEqual(rejected.number, 8)
        self.assertEqual(self.book.get("term").status, "rejected")

    def test_revision_and_subject_are_bound(self):
        a = self.propose_base()
        b = self.book.propose(self.claim, **BY)
        with self.assertRaises(Conflict):
            self.book.review("pv", a.token, Review.REJECT, **BY)
        with self.assertRaises(Conflict):
            self.book.correct(replace(self.claim, anchors=(Anchor(self.base.id),)), b.token, **BY)
        self.accept(a)
        with self.assertRaises(Conflict):
            self.decide_review(a, Review.REJECT)
        with self.assertRaises(Conflict):
            self.propose_base()

    def test_multiple_actors_cannot_accept_same_prior(self):
        prior = self.propose_base()

        def review(i):
            try:
                self.book.review(
                    "term", prior.token, Review.ACCEPT, actor=f"reader-{i}", reason="Checked"
                )
                return True
            except Conflict:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(review, range(2))), 1)
        self.assertEqual(len(self.book.history("term")), 2)

    def test_missing_prerequisites_then_invalidated_transitively(self):
        child = self.book.propose(replace(self.claim, links=(Link("requires", "term"),)), **BY)
        with self.assertRaises(Conflict):
            self.accept(child)
        base = self.accept(self.propose_base())
        with self.assertRaises(Conflict):
            self.accept(child)
        child = self.accept(self.decide_review(child, Review.REOPEN))
        end = self.accept(
            self.book.propose(
                Claim(
                    "example",
                    "example",
                    "Decision.",
                    (Anchor(self.source.id),),
                    links=(Link("derives_from", "pv"),),
                ),
                **BY,
            )
        )
        self.assertTrue(self.book.get(end.claim.key).accepted)
        next_base = self.book.correct(
            replace(base.claim, statement="One time period"), base.token, **BY
        )
        self.accept(next_base)
        self.assertEqual(self.book.get("pv").status, "invalidated")
        self.assertEqual(self.book.get("example").status, "invalidated")
        self.accept(self.decide_review(child, Review.REOPEN))
        self.assertEqual(self.book.get("example").status, "invalidated")
        self.accept(self.decide_review(end, Review.REOPEN))
        self.assertTrue(self.book.get("example").accepted)

    def test_contesting_evidence_never_transfers_support(self):
        a = self.accept(self.propose_base())
        opposing = replace(self.claim, links=(Link("contradicts", "term"),))
        b = self.book.propose(opposing, **BY)
        self.assertFalse(self.book.get("term").accepted)
        with self.assertRaises(Conflict):
            self.accept(b)
        self.decide_review(b, Review.REJECT)
        self.assertEqual(self.book.get("term").status, "invalidated")
        self.accept(self.decide_review(a, Review.REOPEN))
        self.assertTrue(self.book.get("term").accepted)

    def test_source_revision_invalidates_dependent_and_needs_new_anchors(self):
        a = self.accept(self.propose_base())
        self.accept(self.book.propose(replace(self.claim, links=(Link("requires", "term"),)), **BY))
        changed = self.book.library.ingest("period", b"One new interval", "text")
        self.assertFalse(self.book.entries())
        with self.assertRaises(PermissionError):
            self.decide_review(a, Review.REOPEN)
        row = self.book.library.observations(self.book.library.extract(changed.id).id)[0]
        new = self.book.correct(replace(a.claim, anchors=(Anchor(row.id),)), a.token, **BY)
        self.accept(new)
        self.assertEqual(len(self.book.history("term")), 2)
        # This derivation still uses a superseded source, so its text stays hidden.
        self.assertNotIn("pv", self.book.entries())

    def test_scoped_export_and_revocation(self):
        base = self.accept(self.propose_base())
        after = self.accept(
            self.book.propose(replace(self.claim, links=(Link("requires", "term"),)), **BY)
        )
        chosen = {"pv": after.token}
        for name in ("calc", "period"):
            with self.assertRaises(PermissionError):
                self.book.export(chosen)
            self.decide(scope(name), Action.EXPORT)
        omitted = encode(self.book.export(chosen))
        for private in ("reviewer", "reason", "105/1.05", "term", base.token):
            self.assertNotIn(private, omitted)
        selected = self.book.export(chosen, excerpts=True)
        self.assertEqual(selected["items"][0]["evidence"][0]["excerpt"], "105/1.05")
        with self.assertRaises(PermissionError):
            self.book.export(chosen, redistribute=True)
        self.decide(scope("period"), Action.EXTRACT, Decision.REVOKE)
        self.assertEqual(self.book.entries(), {})
        with self.assertRaises(PermissionError):
            self.book.export(chosen)

    def test_deleted_citations_and_rights_do_not_substantiate_formula(self):
        from quant_solution.documents.detection import detect

        markup = (
            b"<article><license>5+4</license><del>5+4</del>"
            b"<ref><p>5+4</p></ref><p>5+4</p></article>"
        )
        doc = self.book.library.ingest("calc", markup, "jats")
        for part in ("reference-1", "correction-1"):
            for action in (Action.STORE, Action.EXTRACT):
                self.decide(component_scope(doc.id, part), action)
        rows = self.book.library.observations(self.book.library.extract(doc.id).id)
        self.assertEqual(len(rows), 4)
        for i, row in enumerate(rows):
            proposal = self.book.propose(
                Claim(
                    f"case{i}", "identity", "Sum", (Anchor(row.id),), formula=Formula("5+4", "9")
                ),
                **BY,
            )
            if i == 3:
                self.assertTrue(detect(row.region))
                self.accept(proposal)
            else:
                with self.subTest(index=i), self.assertRaises(Conflict):
                    self.accept(proposal)
                self.assertFalse(detect(row.region))

    def test_component_export_needs_each_ruling(self):
        xml = b"<article><fig>Diagram</fig></article>"
        doc = self.book.library.ingest("calc", xml, "jats")
        name = component_scope(doc.id, "figure-1")
        for action in (Action.STORE, Action.EXTRACT):
            self.decide(name, action)
        row = self.book.library.observations(self.book.library.extract(doc.id).id)[0]
        a = self.accept(
            self.book.propose(Claim("demo", "evidence", "Label", (Anchor(row.id),)), **BY)
        )
        self.decide(scope("calc"), Action.EXPORT)
        with self.assertRaises(PermissionError):
            self.book.export({"demo": a.token})
        self.decide(name, Action.EXPORT)
        self.assertTrue(self.book.export({"demo": a.token})["items"])
        self.decide(name, Action.STORE, Decision.REVOKE)
        self.assertNotIn("demo", self.book.entries())

    def test_finite_sampling_does_not_unlock_an_identity(self):
        for index, formula in enumerate(
            (Formula("x/0.5", "2*x"), Formula("x/0.5", "2*x", (("x", "real"),)), None)
        ):
            candidate = self.book.propose(
                replace(self.claim, key=f"reading{index}", formula=formula), **BY
            )
            with self.assertRaises(Conflict):
                self.accept(candidate)
        against = self.book.propose(
            replace(self.claim, anchors=(Anchor(self.source.id, against=True),)), **BY
        )
        with self.assertRaises(Conflict):
            self.accept(against)

    def test_strict_structure_and_integrity_on_read(self):
        from dataclasses import asdict

        self.assertEqual(Claim.from_dict(json.loads(encode(asdict(self.claim)))), self.claim)
        for changes in (
            {"anchors": ()},
            {"anchors": (Anchor(self.base.id, end=500),)},
            {"aliases": ("a", "a")},
            {"key": "space here"},
        ):
            with self.assertRaises(ValueError):
                self.book.propose(replace(self.claim, **changes), **BY)
        a = self.propose_base()
        with self.project.db(write=True) as db:
            db.execute("UPDATE knowledge_events SET payload='{}' WHERE token=?", (a.token,))
        with self.assertRaises(Refused):
            self.book.entries()

    def test_crash_between_event_and_head(self):
        from quant_solution.knowledge import notebook

        original = notebook._read

        def fail(row):
            if row["number"] == 2:
                raise RuntimeError("interrupted")
            return original(row)

        a = self.propose_base()
        with patch.object(notebook, "_read", side_effect=fail), self.assertRaises(RuntimeError):
            self.accept(a)
        self.assertEqual(len(self.book.history("term")), 1)
        self.accept(a)

    def test_obsolete_receipts_never_regain_removed_source_rights(self):
        other = self.seed("withdrawn", "A second interpretation")
        a = self.accept(
            self.book.propose(
                Claim("root", "definition", "Original", (Anchor(self.base.id), Anchor(other.id))),
                **BY,
            )
        )
        b = self.accept(
            self.book.propose(replace(self.claim, links=(Link("requires", "root"),)), **BY)
        )
        c = self.accept(
            self.book.propose(
                Claim(
                    "leaf",
                    "example",
                    "Derived note",
                    (Anchor(self.source.id),),
                    links=(Link("derives_from", "pv"),),
                ),
                **BY,
            )
        )
        self.decide(scope("withdrawn"), Action.EXTRACT, Decision.REVOKE)
        self.assertFalse(self.book.entries())
        with self.assertRaises(PermissionError):
            self.book.propose(
                Claim(
                    "guess",
                    "definition",
                    "Something",
                    (Anchor(self.source.id),),
                    links=(Link("requires", "root"),),
                ),
                **BY,
            )
        new_a = self.book.correct(
            replace(
                a.claim, anchors=(Anchor(self.base.id),), statement="Remaining authorized premise"
            ),
            a.token,
            **BY,
        )
        self.accept(new_a)
        for name in ("period", "calc", "withdrawn"):
            self.decide(scope(name), Action.EXPORT)
        for rev in (b, c):
            self.assertNotIn(rev.claim.key, self.book.entries())
            with self.assertRaises(KeyError):
                self.book.history(rev.claim.key)
            with self.assertRaises(PermissionError):
                self.decide_review(rev, Review.REOPEN)
            with self.assertRaises(PermissionError):
                self.book.export({rev.claim.key: rev.token})
        fresh = self.book.correct(
            replace(b.claim, statement="A fresh reading of the retained exercise."), b.token, **BY
        )
        self.assertEqual(self.book.get("pv").status, "corrected")
        self.accept(fresh)
        self.assertEqual(len(self.book.history("pv")), 2)
        self.assertNotIn("leaf", self.book.entries())

    def test_index_and_export_must_cover_past_premises(self):
        root = self.accept(self.propose_base())
        child = self.accept(
            self.book.propose(replace(self.claim, links=(Link("requires", "term"),)), **BY)
        )
        replacement = self.seed("supplement", "An additional source")
        changed = self.book.correct(
            replace(root.claim, anchors=(*root.claim.anchors, Anchor(replacement.id))),
            root.token,
            **BY,
        )
        self.accept(changed)
        again = self.accept(self.decide_review(child, Review.REOPEN))
        latest = self.book.get("term").revision
        self.accept(
            self.book.correct(replace(latest.claim, anchors=root.claim.anchors), latest.token, **BY)
        )
        self.accept(self.decide_review(again, Review.REOPEN))
        self.assertTrue(self.book.get("pv").accepted)
        for name in ("period", "calc"):
            self.decide(scope(name), Action.INDEX)
            self.decide(scope(name), Action.EXPORT)
        self.assertNotIn("pv", self.book.entries(Action.INDEX))
        with self.assertRaises(PermissionError):
            self.book.export({"pv": self.book.get("pv").token})
        self.decide(scope("supplement"), Action.EXPORT)
        self.assertTrue(self.book.export({"pv": self.book.get("pv").token})["items"])

    def test_challenge_removal_still_needs_fresh_review(self):
        base = self.accept(self.propose_base())
        challenge = self.book.propose(
            replace(self.claim, links=(Link("contradicts", "term"),)), **BY
        )
        self.book.correct(self.claim, challenge.token, **BY)
        self.assertFalse(self.book.get("term").accepted)
        self.accept(self.decide_review(base, Review.REOPEN))
        self.assertTrue(self.book.get("term").accepted)

    def test_restricted_challenger_is_opaque(self):
        from dataclasses import asdict

        base = self.accept(self.propose_base())
        other = self.book.propose(
            replace(self.claim, key="hidden-challenge", links=(Link("contradicts", "term"),)), **BY
        )
        self.decide(scope("calc"), Action.EXTRACT, Decision.REVOKE)
        reopened = self.decide_review(base, Review.REOPEN)
        with self.assertRaises(Conflict):
            self.accept(reopened)
        for item in self.book.history("term"):
            data = encode(asdict(item))
            self.assertNotIn(other.token, data)
            self.assertNotIn(other.claim.key, data)
        for receipt in ("0" * 64, other.token):
            with self.assertRaises(PermissionError):
                self.book.review(other.claim.key, receipt, Review.REOPEN, **BY)

    def test_defer_cannot_silence_unresolved_objections(self):
        event = self.propose_base()
        for action in (Review.REQUEST, Review.DISAGREE):
            event = self.decide_review(event, action)
            for choice in (Review.ACCEPT, Review.DEFER):
                with self.assertRaises(Conflict):
                    self.decide_review(event, choice)

    def test_correct_digest_cannot_hide_an_impossible_transition(self):
        from quant_solution.knowledge.notebook import _append, _heads

        prior = self.propose_base()
        with self.project.db(write=True) as db:
            _append(
                db,
                replace(prior.claim, statement="New text"),
                prior,
                _heads(db),
                Review.ACCEPT,
                "reader",
                "Reviewed",
                prior.check,
                (),
            )
        with self.assertRaises(Refused):
            self.book.get("term")

    def test_replay_size_limit_precedes_json_decode(self):
        self.propose_base()
        with self.project.db(write=True) as db:
            db.execute("UPDATE knowledge_events SET payload=?", (" " * 262145,))
        with self.assertRaisesRegex(Refused, "limit"):
            self.book.entries()

    def test_old_event_corruption_refuses_current_reads(self):
        current = self.accept(self.propose_base())
        self.decide(scope("period"), Action.EXPORT)
        with self.project.db(write=True) as db:
            db.execute("UPDATE knowledge_events SET payload='{}' WHERE number=1")
        with self.assertRaises(Refused):
            self.book.get("term")
        with self.assertRaises(Refused):
            self.book.export({"term": current.token})

    def test_formula_result_is_limited_to_reviewed_transcription(self):
        item = self.book.propose(replace(self.claim, formula=Formula("105/(1+5%)", "100")), **BY)
        with self.assertRaises(Conflict):
            self.accept(item)
        with self.assertRaises(Conflict):
            self.book.review(
                item.claim.key,
                item.token,
                Review.ACCEPT,
                **BY,
                acknowledge=item.claim.declarations,
                transcription="105/(1+0.5%)",
            )
        signed = self.book.review(
            item.claim.key,
            item.token,
            Review.ACCEPT,
            **BY,
            acknowledge=item.claim.declarations,
            transcription="105/(1+5%)",
        )
        self.decide(scope("calc"), Action.EXPORT)
        entry = self.book.export({"pv": signed.token})["items"][0]
        self.assertEqual(entry["statement_review"], "human")
        self.assertEqual(entry["formula_check"]["transcription"], "attested")
        self.assertNotIn("verification", entry)
        self.assertEqual(entry["evidence"][0]["observation"], self.source.id)

    def test_access_expiring_during_review_rolls_back(self):
        from quant_solution.knowledge import notebook

        times = [100]
        with patch(
            "quant_solution.acquisition.permissions.timestamp", side_effect=lambda: times[0]
        ):
            self.book.library.permissions.decide(
                scope("calc"),
                Action.EXTRACT,
                Decision.ALLOW,
                reason="Time-limited",
                evidence="Exercise",
                expires_ms=200,
            )
            row = self.book.library.observations(
                self.book.library.extract(self.source.document.id).id
            )[0]
            event = self.book.propose(replace(self.claim, anchors=(Anchor(row.id, 17),)), **BY)
            original = notebook._append

            def tick(*args, **kwargs):
                result = original(*args, **kwargs)
                times[0] = 201
                return result

            with (
                patch.object(notebook, "_append", side_effect=tick),
                self.assertRaises(PermissionError),
            ):
                self.accept(event)
            with self.project.db() as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM knowledge_events").fetchone()[0], 1
                )

    def test_expiry_during_export_also_covers_prerequisites(self):
        from quant_solution.knowledge import notebook

        self.accept(self.propose_base())
        child = self.accept(
            self.book.propose(replace(self.claim, links=(Link("requires", "term"),)), **BY)
        )
        self.decide(scope("calc"), Action.EXPORT)
        times = [10]
        with patch(
            "quant_solution.acquisition.permissions.timestamp", side_effect=lambda: times[0]
        ):
            self.book.library.permissions.decide(
                scope("period"),
                Action.EXPORT,
                Decision.ALLOW,
                reason="Time-limited",
                evidence="Exercise",
                expires_ms=100,
            )
            old = notebook._visible

            def tick(*args, **kwargs):
                result = old(*args, **kwargs)
                times[0] = 110
                return result

            with (
                patch.object(notebook, "_visible", side_effect=tick),
                self.assertRaises(PermissionError),
            ):
                self.book.export({"pv": child.token})

    def test_transaction_reuse_cannot_restore_an_old_observation(self):
        from quant_solution.documents.library import _EvidenceReader

        with self.project.db() as db:
            reader = _EvidenceReader(db)
            self.assertEqual(reader.read(self.base.id), self.base)
            db.execute("COMMIT")
            self.book.library.ingest("period", b"Replacement period", "text")
            db.execute("BEGIN")
            with self.assertRaises((Refused, RuntimeError)):
                reader.read(self.base.id)
