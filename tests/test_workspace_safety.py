"""Synthetic workspace, recovery and permission regressions. No provider requests."""

import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition import jobs
from quant_solution.acquisition.budgets import Budget
from quant_solution.acquisition.jobs import Queue
from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.acquisition.pipeline import Catalogue
from quant_solution.acquisition.storage import initialize
from quant_solution.documents.library import Library
from quant_solution.interfaces import cli
from quant_solution.project import Project, timestamp

PAGE = {
    "meta": {"count": 1, "next_cursor": None},
    "results": [{"id": "W7", "display_name": "Synthetic note", "publication_year": 2020}],
}


def replay(_):
    return json.dumps(PAGE).encode()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_mode_flags_must_be_booleans_before_any_write(self):
        root = self.root / "example"
        for flag in (1, "false", None):
            with self.subTest(flag=flag), self.assertRaises((TypeError, ValueError)):
                Project(root, create=flag)  # type: ignore[arg-type]
        self.assertFalse(root.exists())
        project = Project(root, create=True)
        for setting in ({"write": "false"}, {"initialize": 1}):
            with (
                self.subTest(setting=setting),
                self.assertRaises((TypeError, ValueError)),
                project.db(**setting),
            ):
                pass
        with project.db() as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)

    def test_redirected_parent_refused_before_creating_any_children(self):
        # Simulate an OS path attribute without needing special filesystem privileges.
        child = self.root / "nested"
        with patch.object(Path, "is_junction", lambda path: path == self.root):
            for create in (lambda: Project(child, create=True), lambda: initialize(child)):
                with self.subTest(create=create), self.assertRaises(ValueError):
                    create()
                self.assertFalse(child.exists())

    def test_storage_checks_existing_children_before_initializing_siblings(self):
        reviews = self.root / "reviews"
        reviews.mkdir()
        with (
            patch.object(Path, "is_junction", lambda path: path == reviews),
            self.assertRaises(ValueError),
        ):
            initialize(self.root)
        self.assertEqual(list(self.root.iterdir()), [reviews])

    def test_a_hardlinked_snapshot_cannot_replace_another_workspaces_data(self):
        catalogue = Catalogue()
        catalogue.ingest("openalex", "test", PAGE)
        original = catalogue.checkpoint(self.root / "source")
        other = initialize(self.root / "other")
        alias = other / "metadata" / original.name
        before = original.read_bytes()
        try:
            alias.hardlink_to(original)
        except (OSError, NotImplementedError):
            self.skipTest("Hard links unavailable")
        with self.assertRaises(ValueError):
            Catalogue().checkpoint(other)
        self.assertEqual(original.read_bytes(), before)
        with self.assertRaises(ValueError):
            Catalogue.restore(alias)

    def test_unsafe_sqlite_sidecars_are_refused(self):
        project = Project(self.root / "project", create=True)
        root = self.root / "snapshot"
        catalogue = Catalogue()
        path = catalogue.checkpoint(root)
        marker = self.root / "marker"
        marker.write_bytes(b"untouched")
        for db, operation in (
            (project.file, lambda: Project(project.root)),
            (path, lambda: catalogue.checkpoint(root)),
            (path, lambda: Catalogue.restore(path)),
        ):
            sidecar = Path(str(db) + "-shm")
            try:
                sidecar.hardlink_to(marker)
            except (OSError, NotImplementedError):
                self.skipTest("Hard links unavailable")
            self.addCleanup(sidecar.unlink, missing_ok=True)
            with self.subTest(database=db), self.assertRaises(ValueError):
                operation()
            self.assertEqual(marker.read_bytes(), b"untouched")
            sidecar.unlink(missing_ok=True)

    def test_unrelated_legacy_shaped_database_is_preserved(self):
        path = initialize(self.root) / "metadata" / "catalogue.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE records(payload TEXT, queries TEXT)")
            db.execute("INSERT INTO records VALUES ('unrelated text','unrelated query')")
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            Catalogue().checkpoint(self.root)
        self.assertEqual(path.read_bytes(), before)

    def test_empty_query_history_is_not_a_valid_snapshot(self):
        cat = Catalogue()
        cat.ingest("openalex", "synthetic", PAGE)
        path = cat.checkpoint(self.root)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE observations SET queries='[]'")
        with self.assertRaises(ValueError):
            Catalogue.restore(path)

    def test_cli_inspection_does_not_commit_default_limits(self):
        args = ["--project", str(self.root)]
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([*args, "init"]), 0)
            self.assertIn(cli.main([*args, "jobs", "list"]), (0, 3))
            self.assertEqual(cli.main([*args, "document", "synthetic"]), 3)
        project = Project(self.root)
        # The first explicit owner configuration should still be possible.
        Queue(project, total=Budget(requests=1))
        Library(project, quota=4096)


class QueueSafetyTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.queue = Queue(Project(folder.name, create=True))
        self.deadline = timestamp() + 60_000
        for action in (Action.DISCOVER, Action.METADATA, Action.STORE):
            self.queue.permissions.decide(
                "replay:openalex",
                action,
                Decision.ALLOW,
                reason="Test",
                evidence="Synthetic",
                expires_ms=self.deadline,
            )
        self.job = self.queue.submit("openalex", "Example")

    def test_catalogue_refuses_valid_looking_metadata_without_matching_receipt(self):
        self.assertEqual(self.queue.step(self.job, replay=replay), "done")
        self.assertEqual(self.queue.catalogue(self.job).records["openalex", "W7"].year, "2020")
        with self.queue.project.db(write=True) as db:
            db.execute("UPDATE observations SET payload=replace(payload,'2020','2025')")
        with self.assertRaises(ValueError):
            self.queue.catalogue(self.job)

    def test_catalogue_refuses_observation_from_unaccepted_attempt(self):
        self.assertEqual(self.queue.step(self.job, replay=replay), "done")
        with self.queue.project.db(write=True) as db:
            db.execute("UPDATE attempts SET outcome='cancelled'")
        with self.assertRaises(ValueError):
            self.queue.catalogue(self.job)

    def test_expiration_during_final_record_decode_withholds_catalogue(self):
        self.assertEqual(self.queue.step(self.job, replay=replay), "done")
        original = Catalogue.add

        def expire(*args):
            item = original(*args)
            clock.return_value = self.deadline
            return item

        with (
            patch(
                "quant_solution.acquisition.permissions.timestamp", return_value=self.deadline - 1
            ) as clock,
            patch.object(Catalogue, "add", expire),
            self.assertRaises(PermissionError),
        ):
            self.queue.catalogue(self.job)

    def test_expiration_during_page_preparation_cannot_commit_observations(self):
        original = jobs.asdict

        def expire(*args):
            data = original(*args)
            clock.return_value = self.deadline
            return data

        with (
            patch(
                "quant_solution.acquisition.permissions.timestamp", return_value=self.deadline - 1
            ) as clock,
            patch.object(jobs, "asdict", expire),
        ):
            self.assertEqual(self.queue.step(self.job, replay=replay), "held")
        self.assertEqual(self.queue.audit(self.job)[0]["outcome"], "permission_changed")
        self.assertEqual(self.queue.status(self.job)["page"], 0)
        self.assertEqual(self.queue.usage().stored_bytes, 0)
        self.assertFalse(self.queue.catalogue(self.job).records)

    def _authorize_again(self):
        for decision in (Decision.REVOKE, Decision.ALLOW):
            self.queue.permissions.decide(
                "replay:openalex", Action.STORE, decision, reason="Changed", evidence="Synthetic"
            )

    def test_regrant_cannot_reuse_pages_or_cursors_but_a_new_run_can(self):
        first = {"meta": {"count": 2, "next_cursor": "next"}, "results": PAGE["results"]}
        self.assertEqual(
            self.queue.step(self.job, replay=lambda _: json.dumps(first).encode()), "ready"
        )
        self._authorize_again()
        reopened = Queue(Project(self.queue.project.root))
        prior = reopened.usage()
        with self.assertRaises(PermissionError):
            reopened.catalogue(self.job)
        with self.assertRaises(PermissionError):
            reopened.step(self.job, replay=lambda _: self.fail("Stale cursor dispatched"))
        self.assertEqual(reopened.usage(), prior)
        fresh = reopened.submit("openalex", "Example", run="new")
        self.assertEqual(reopened.step(fresh, replay=replay), "done")
        self.assertEqual(len(reopened.catalogue(fresh).history()), 1)
        with self.assertRaises(PermissionError):
            reopened.catalogue()

    def test_unaccepted_reservation_remains_charged_but_does_not_bind_a_cursor(self):
        def interrupted(_):
            raise RuntimeError("Simulated process exit")

        with self.assertRaises(RuntimeError):
            self.queue.step(self.job, replay=interrupted)
        attempt = self.queue.audit(self.job)[0]
        self.queue.resolve(self.job, attempt["id"], retry=True)
        self._authorize_again()
        self.assertEqual(self.queue.step(self.job, replay=replay), "done")
        self.assertEqual(len(self.queue.catalogue(self.job).history()), 1)
        self.assertEqual(self.queue.usage().requests, 2)
        self.assertEqual(self.queue.usage().retries, 1)
        self.assertEqual(
            self.queue.usage().download_bytes, attempt["download_bytes"] + len(replay(None))
        )

    def test_recheck_after_catalogue_sqlite_snapshot(self):
        self.queue.step(self.job, replay=replay)
        with closing(sqlite3.connect(self.queue.project.file)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        original = Catalogue.add

        def replace_authority(*args):
            result = original(*args)
            self._authorize_again()
            return result

        with patch.object(Catalogue, "add", replace_authority), self.assertRaises(PermissionError):
            self.queue.catalogue(self.job)

    def test_lost_observation_cannot_be_reported_as_an_empty_catalogue(self):
        self.queue.step(self.job, replay=replay)
        with self.queue.project.db(write=True) as db:
            db.execute("DELETE FROM observations")
        with self.assertRaises(ValueError):
            self.queue.catalogue(self.job)
        self.assertGreater(self.queue.usage().stored_bytes, 0)

    def test_encoding_overrun_rolls_back_the_page_and_charges_the_request(self):
        original = jobs.asdict

        def slow(*args):
            clock.return_value = 15_000_000_000
            return original(*args)

        with (
            patch.object(jobs.time, "monotonic_ns", return_value=0) as clock,
            patch.object(jobs, "asdict", slow),
        ):
            self.assertEqual(self.queue.step(self.job, replay=replay), "held")
        receipt = self.queue.audit(self.job)[0]
        self.assertEqual(receipt["outcome"], "deadline")
        self.assertEqual(receipt["elapsed_ms"], 15_000)
        self.assertEqual(receipt["download_bytes"], len(replay(None)))
        self.assertEqual(receipt["charged"], 1)
        self.assertEqual(receipt["stored_bytes"], 0)
        self.assertEqual(self.queue.status(self.job)["page"], 0)
        self.assertFalse(self.queue.catalogue(self.job).records)

    def test_utf8_and_empty_duplicate_pages_round_trip(self):
        # Only normalized payload bytes count, including multi-byte characters.
        item = {"id": "W9", "title": "β variance and κόστος"}
        first = {"meta": {"count": 2, "next_cursor": "next"}, "results": [item]}
        second = {"meta": {"count": 2, "next_cursor": None}, "results": [item]}
        self.queue.step(self.job, replay=lambda _: json.dumps(first).encode())
        reopened = Queue(Project(self.queue.project.root))
        self.assertEqual(
            reopened.step(self.job, replay=lambda _: json.dumps(second).encode()), "done"
        )
        loaded = reopened.catalogue(self.job)
        self.assertEqual(len(loaded.history()), 1)
        self.assertEqual(loaded.history()[0].record.title, item["title"])
        self.assertEqual(reopened.audit(self.job)[1]["stored_bytes"], 0)
        snapshot = loaded.checkpoint(self.queue.project.root / "snapshot")
        self.assertEqual(Catalogue.restore(snapshot).history(), loaded.history())
