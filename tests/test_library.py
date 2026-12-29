import json
import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.base import Refused, Unavailable
from quant_solution.documents.library import Library, component_scope, scope
from quant_solution.infrastructure.isolated import WorkerError, run
from quant_solution.project import Project


class LibraryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = Project(self.root, create=True)
        self.library = Library(self.project)
        self.grant(scope("example"))

    def grant(self, subject, *actions):
        for action in actions or (Action.STORE, Action.EXTRACT):
            self.library.permissions.decide(
                subject, action, Decision.ALLOW, reason="Local test", evidence="Original example"
            )

    def test_empty_permissions_and_unsupported(self):
        with self.assertRaises(PermissionError):
            self.library.import_file("denied", self.root / "missing.pdf")
        self.grant(scope("storage-only"), Action.STORE)
        doc = self.library.ingest("storage-only", b"ok", "text")
        with self.assertRaises(PermissionError):
            self.library.extract(doc.id)
        for kind, data in [
            ("pdf", b"plain"),
            ("xml", b"invalid"),
            ("text", b"\xff"),
            ("markdown", b"\x00bad"),
        ]:
            with self.assertRaises(Refused):
                self.library.ingest("example", data, kind)
        self.assertEqual(
            [r["outcome"] for r in self.library.inspections("example")], ["quarantine"] * 4
        )

    def test_source_identity_and_revision(self):
        self.grant(scope("alias"))
        path = self.root / "paper.md"
        path.write_bytes(b"# Test\n  y = x/0.5  ")
        doc = self.library.import_file("example", path, reference="version:fixture")
        second = self.library.import_file("example", path, reference="version:fixture")
        other = self.library.import_file("alias", path)
        self.assertEqual(doc, second)
        self.assertNotEqual(doc.id, other.id)
        self.assertEqual(other.artifact, doc.artifact)
        with self.project.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM artifacts").fetchone()[0], 1)
        result = self.library.extract(doc.id)
        self.assertEqual(self.library.extract(doc.id), result)
        line = self.library.observations(result.id)[1]
        self.assertEqual(line.region.raw, "  y = x/0.5  ")
        self.assertEqual(line.normalized, "y = x/0.5")
        self.assertEqual(line.region.locator, "line:2")
        reopened = Library(Project(self.root))
        self.assertEqual(reopened.get(line.id), line)
        doc2 = reopened.ingest("example", b"new", "markdown")
        self.assertEqual(doc2.revision, 2)
        with self.assertRaises(Refused):
            reopened.get(line.id)
        self.assertEqual(len(reopened.history("example")), 2)

    def test_artifact_and_region_integrity(self):
        doc = self.library.ingest("example", b"Text", "text")
        result = self.library.extract(doc.id)
        row = self.library.observations(result.id)[0]
        with self.project.db(write=True) as db:
            db.execute("UPDATE regions SET payload='{}'")
        with self.assertRaises(Refused):
            self.library.get(row.id)
        with self.project.db(write=True) as db:
            db.execute("UPDATE artifacts SET content=?", (b"corrupt",))
        with self.assertRaises(Refused):
            self.library.extract(doc.id)
        self.assertEqual(self.library.inspections("example")[-1]["detail"], "integrity")

    def test_interrupt_before_commit(self):
        with self.project.db(write=True) as db:
            db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON documents
                          BEGIN SELECT RAISE(ABORT,'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.library.ingest("example", b"First", "text")
        with self.project.db(write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM artifacts").fetchone()[0], 0)
            db.execute("DROP TRIGGER interrupt")
        doc = self.library.ingest("example", b"First", "text")
        with (
            patch("quant_solution.documents.library.run", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.library.extract(doc.id)
        self.assertEqual(self.library.runs("example"), [])
        recovered = Library(Project(self.root)).extract(doc.id)
        self.assertEqual(self.library.runs("example"), [recovered])

    def test_jats_scoped_grants_and_expiry(self):
        xml = b"<article><body><p>Limit <inline-formula>x &lt; 7</inline-formula> units.</p></body></article>"
        doc = self.library.ingest("example", xml, "jats")
        blocked = self.library.extract(doc.id)
        self.assertEqual(blocked.pending, ("formula-1",))
        self.assertFalse(
            any("7" in obs.region.raw for obs in self.library.observations(blocked.id))
        )
        subject = component_scope(doc.id, "formula-1")
        self.grant(subject)
        permitted = self.library.extract(doc.id)
        self.assertNotEqual(permitted.id, blocked.id)
        self.assertFalse(permitted.pending)
        value = next(obs for obs in self.library.observations(permitted.id) if obs.region.component)
        self.assertIn("7", value.region.raw)
        self.library.permissions.decide(
            subject, Action.EXTRACT, Decision.REVOKE, reason="End test", evidence="Review"
        )
        with self.assertRaises(PermissionError):
            self.library.get(value.id)
        self.grant(subject)
        with self.assertRaises(PermissionError):
            self.library.get(value.id)
        updated = self.library.ingest("example", xml + b" ", "jats")
        self.assertEqual(self.library.extract(updated.id).pending, ("formula-1",))

    def test_parser_denial_and_refusal(self):
        xml = self.library.ingest("example", b"<!DOCTYPE a><a>hello</a>", "xml")
        with self.assertRaises(Refused):
            self.library.extract(xml.id)
        self.assertEqual(self.library.inspections("example")[-1]["outcome"], "quarantine")
        doc = self.library.ingest("example", b"selected", "text")
        with self.assertRaises(Unavailable):
            self.library.extract(doc.id, engine="unavailable")
        self.assertEqual(self.library.inspections("example")[-1]["outcome"], "unavailable")

    def test_late_revocation(self):
        doc = self.library.ingest("example", b"selected", "text")

        def interrupt(*args, **kwargs):
            self.grant(scope("example"), Action.EXTRACT)
            return run(*args, **kwargs)

        with (
            patch("quant_solution.documents.library.run", side_effect=interrupt),
            self.assertRaises(PermissionError),
        ):
            self.library.extract(doc.id)
        self.assertFalse(self.library.runs("example"))

    def test_citations_in_worker(self):
        data = [
            {
                "type": "article-journal",
                "id": "entry",
                "title": "Synthetic results",
                "DOI": "10.99999/flax",
            }
        ]
        doc = self.library.ingest("example", json.dumps(data).encode(), "csl")
        result = self.library.extract(doc.id)
        self.assertEqual(self.library.records(result.id)[0].doi, "10.99999/flax")

    def test_quota_fixed_and_transactional(self):
        small = Library(Project(self.root / "small", create=True), quota=5)
        small.permissions.decide(
            scope("item"), Action.STORE, Decision.ALLOW, reason="Test", evidence="Original"
        )
        small.ingest("item", b"12345", "text")
        with self.assertRaises(Refused):
            small.ingest("item", b"x", "text")
        with self.assertRaises(ValueError):
            Library(small.project, quota=6)
        self.assertEqual(small.current("item").revision, 1)

    def test_worker_limits(self):
        with self.assertRaises(ValueError):
            run("extract", {"kind": "text"}, b"tiny", timeout=0)
        for value in (True, 2048):
            with self.assertRaises(ValueError):
                run("extract", {"kind": "text"}, b"tiny", memory_mb=value)
        with self.assertRaisesRegex(WorkerError, "deadline"):
            run("extract", {"kind": "text"}, b"tiny", timeout=0.00001)
        with self.assertRaisesRegex(WorkerError, "refused"):
            run("not-allowed", {}, b"tiny")

    def test_workspace_guards(self):
        with self.assertRaises(FileNotFoundError):
            Project(self.root / "absent")
        other = self.root / "other"
        other.mkdir()
        with sqlite3.connect(other / "project.sqlite") as db:
            db.execute("CREATE TABLE unrelated(x)")
        db.close()
        with self.assertRaises(ValueError):
            Project(other, create=True)
        if hasattr(os, "link"):
            try:
                os.link(self.project.file, self.root / "linked")
            except OSError:
                self.skipTest("Hard links unavailable")
            with self.assertRaises(ValueError):
                Project(self.root)
