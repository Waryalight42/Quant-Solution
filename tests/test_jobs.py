import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from quant_solution.acquisition.adapters.transport import TransientError
from quant_solution.acquisition.budgets import Budget, BudgetExceeded
from quant_solution.acquisition.jobs import Queue
from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.project import Project, timestamp


def page(cursor=None, year=2023, identifier="W1"):
    return json.dumps(
        {
            "results": [
                {
                    "id": identifier,
                    "title": "Flax and brass",
                    "publication_year": year,
                    "doi": "10.99999/brass",
                }
            ],
            "meta": {"next_cursor": cursor},
        }
    ).encode()


def allow(queue, provider="openalex"):
    for action in (Action.STORE, Action.METADATA, Action.DISCOVER):
        for prefix in ("replay:", "provider:"):
            queue.permissions.decide(
                prefix + provider,
                action,
                Decision.ALLOW,
                evidence="Author-created test",
                reason="Local replay",
            )


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project(self.temp.name, create=True)

    def start(self, **kwargs):
        self.q = Queue(self.project, **kwargs)
        self.job = self.q.submit("openalex", "test")
        allow(self.q)

    def test_permission_expiry_revocation_and_no_inheritance(self):
        q = Queue(self.project)
        job = q.submit("openalex", "test")
        with self.assertRaises(PermissionError):
            q.step(job, replay=lambda _: page())
        self.assertEqual(q.usage().requests, 0)
        allow(q)
        self.assertEqual(q.step(job, replay=lambda _: page()), "done")
        self.assertEqual(q.permissions.check("replay:openalex", Action.DOWNLOAD).status, "review")
        self.assertEqual(q.permissions.check("source:one", Action.STORE).status, "review")
        q.permissions.decide(
            "source:one",
            Action.EXPORT,
            Decision.ALLOW,
            reason="Example",
            evidence="Author",
            expires_ms=timestamp() + 2000,
        )
        with patch(
            "quant_solution.acquisition.permissions.timestamp", return_value=timestamp() + 4000
        ):
            self.assertEqual(q.permissions.check("source:one", Action.EXPORT).status, "expired")
        q.permissions.decide(
            "replay:openalex",
            Action.METADATA,
            Decision.REVOKE,
            reason="Expired agreement",
            evidence="Local review",
        )
        self.assertEqual(len(q.permissions.history("replay:openalex")), 4)
        with self.assertRaises(PermissionError):
            q.catalogue(job)

    def test_idempotent_submission_and_cursor_resume(self):
        self.start()
        self.assertEqual(self.q.submit("openalex", "test"), self.job)
        self.assertEqual(self.q.step(self.job, replay=lambda _: page("second")), "ready")
        q = Queue(Project(self.temp.name))

        def respond(req):
            self.assertEqual(req.cursor, "second")
            return page()

        self.assertEqual(q.step(self.job, replay=respond), "done")
        self.assertEqual(q.usage().requests, 2)
        self.assertEqual(q.usage().download_bytes, len(page("second")) + len(page()))
        self.assertEqual(q.audit(self.job)[-1]["stored_bytes"], 0)
        with self.assertRaises(RuntimeError):
            q.step(self.job, replay=respond)
        self.assertEqual(q.status(self.job)["page"], 2)
        self.assertEqual(q.jobs(), [self.job])

    def test_response_cancelled_during_transfer(self):
        self.start()

        def cancel(_):
            self.q.cancel(self.job)
            with self.assertRaises(RuntimeError):
                self.q.resume(self.job)
            return page()

        self.assertEqual(self.q.step(self.job, replay=cancel), "cancelled")
        self.assertEqual(self.q.usage().stored_bytes, 0)
        self.q.resume(self.job)
        self.assertEqual(self.q.step(self.job, replay=lambda _: page()), "done")
        self.assertEqual(self.q.usage().retries, 1)

    def test_regrant_during_transfer_invalidates_prior_grant(self):
        self.start()

        def revoke(_):
            self.q.permissions.decide(
                "replay:openalex",
                Action.STORE,
                Decision.DENY,
                reason="Changed terms",
                evidence="Review",
            )
            allow(self.q)
            return page()

        self.assertEqual(self.q.step(self.job, replay=revoke), "held")
        self.assertEqual(self.q.audit(self.job)[0]["outcome"], "permission_changed")
        self.assertEqual(self.q.usage().stored_bytes, 0)

    def test_retry_after_and_monotonic_budget(self):
        self.start(total=Budget(retries=1))

        def fail(_):
            raise TransientError("temporary", retry_after=8)

        with patch("quant_solution.acquisition.jobs.timestamp", return_value=100):
            self.assertEqual(self.q.step(self.job, replay=fail), "retry")
            self.assertEqual(self.q.status(self.job)["ready_ms"], 8100)
            with self.assertRaises(BlockingIOError):
                self.q.step(self.job, replay=fail)
        q = Queue(self.project)
        self.assertEqual(q.step(self.job, replay=fail), "exhausted")
        self.assertEqual(q.usage().retries, 1)
        self.assertEqual(q.usage().download_bytes, 4_000_000)
        with self.assertRaises(ValueError):
            Queue(self.project, total=Budget(retries=9))

    def test_crash_reservation_in_another_process(self):
        self.start(total=Budget(requests=2, money_micros=4))
        job = self.q.submit("openalex", "fault", cost_micros=2)
        code = """
from quant_solution.project import Project
from quant_solution.acquisition.jobs import Queue
import sys, os
q=Queue(Project(sys.argv[1]))
q.step(sys.argv[2],replay=lambda _:os._exit(37))
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, self.temp.name, job], timeout=15, check=False
        )
        self.assertEqual(result.returncode, 37)
        reopened = Queue(Project(self.temp.name))
        self.assertEqual(reopened.status(job)["state"], "running")
        with self.assertRaises(RuntimeError):
            reopened.step(job, replay=lambda _: page())
        attempt = reopened.audit(job)[0]["id"]
        pre = reopened.usage()
        reopened.resolve(job, attempt, retry=True)
        self.assertEqual(reopened.usage(), replace(pre, parallel=0))
        self.assertEqual(reopened.usage().elapsed_ms, 10000)
        with self.assertRaises(RuntimeError):
            reopened.resolve(job, attempt)
        self.assertEqual(reopened.step(job, replay=lambda _: page()), "done")
        self.assertEqual(reopened.usage().requests, 2)
        self.assertEqual(reopened.usage().money_micros, 4)
        self.assertEqual(reopened.audit(job)[0]["outcome"], "uncertain")

    def test_atomic_ack_on_sql_failure(self):
        self.start()
        with self.project.db(write=True) as db:
            db.execute("""CREATE TRIGGER fail BEFORE UPDATE ON attempts
                          BEGIN SELECT RAISE(ABORT,'injected'); END""")
        import sqlite3

        with self.assertRaises(sqlite3.IntegrityError):
            self.q.step(self.job, replay=lambda _: page())
        with self.project.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0], 0)
        self.assertEqual(self.q.audit(self.job)[0]["outcome"], "reserved")
        self.assertEqual(self.q.status(self.job)["page"], 0)

    def test_competing_claims(self):
        self.start()
        wait, release = Event(), Event()
        other = self.q.submit("openalex", "second")

        def responder(_):
            wait.set()
            release.wait(5)
            return page()

        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(self.q.step, self.job, replay=responder)
            try:
                self.assertTrue(wait.wait(3))
                with self.assertRaises(RuntimeError):
                    self.q.step(self.job, replay=responder)
                with self.assertRaises(BlockingIOError):
                    Queue(self.project).step(other, replay=responder)
            finally:
                release.set()
            self.assertEqual(task.result(), "done")
        self.assertEqual(self.q.usage().requests, 1)

    def test_limits_and_secret_free_failures(self):
        self.start(total=Budget(stored_bytes=1))
        job = self.q.submit("openalex", "with cost", cost_micros=1)
        with self.assertRaises(BudgetExceeded):
            self.q.step(job, replay=lambda _: page())
        self.assertEqual(self.q.step(self.job, replay=lambda _: page()), "held")
        self.assertEqual(self.q.audit(self.job)[0]["outcome"], "storage_limit")
        self.assertEqual(self.q.usage().stored_bytes, 0)
        self.assertNotIn("query", self.q.status(self.job))
        self.assertNotIn("cursor", self.q.audit(self.job)[0])

    def test_provider_and_total_limits(self):
        self.start(total=Budget(requests=2), providers={"openalex": Budget(requests=1)})
        self.q.step(self.job, replay=lambda _: page("again"))
        self.assertEqual(self.q.status(self.job)["state"], "exhausted")
        with self.assertRaises(BudgetExceeded):
            self.q.step(self.q.submit("openalex", "other"), replay=lambda _: page())
        allow(self.q, "crossref")
        second = self.q.submit("crossref", "test")
        self.q.step(second, replay=lambda _: b'{"message":{"items":[]}}')
        self.assertEqual(self.q.usage("openalex").requests, 1)
        self.assertEqual(self.q.usage().requests, 2)

    def test_deadline_and_body_cap(self):
        self.start(total=Budget(page_bytes=5, download_bytes=5))
        self.q.step(self.job, replay=lambda _: page())
        self.assertEqual(self.q.audit(self.job)[0]["outcome"], "invalid")
        self.assertEqual(self.q.usage().download_bytes, 5)
        with self.assertRaises(BudgetExceeded):
            self.q.step(self.q.submit("openalex", "again"), replay=lambda _: b"{}")

    def test_no_late_success(self):
        self.start()
        with patch(
            "quant_solution.acquisition.jobs.time.monotonic_ns", side_effect=[0, 11_000_000_000]
        ):
            self.assertEqual(self.q.step(self.job, replay=lambda _: page()), "held")
        self.assertEqual(self.q.audit(self.job)[0]["outcome"], "deadline")
        self.assertEqual(self.q.usage().elapsed_ms, 11000)

    def test_modes(self):
        self.start()
        with self.assertRaises(PermissionError):
            self.q.step(self.job, online=True)
        live = self.q.submit("openalex", "external", live=True)
        with self.assertRaises(PermissionError):
            self.q.step(live)
        with self.assertRaises(PermissionError):
            self.q.step(live, replay=lambda _: page())
        self.assertEqual(self.q.usage().requests, 0)

    def test_cursor_loop(self):
        self.start()
        self.q.step(self.job, replay=lambda _: page("abc"))
        self.assertEqual(self.q.step(self.job, replay=lambda _: page("abc")), "held")
        self.assertEqual(self.q.audit(self.job)[1]["outcome"], "cursor_cycle")

    def test_bad_json(self):
        self.start()
        for i, case in enumerate(
            (b'{"results":[],"results":[]}', b'{"results":[],"x":NaN}', b"[]", b"\xff")
        ):
            job = self.q.submit("openalex", "malformed", run=str(i))
            self.assertEqual(self.q.step(job, replay=Mock(return_value=case)), "held")
            self.assertEqual(self.q.audit(job)[0]["outcome"], "invalid")

    def test_real_and_replayed_catalogues_cannot_mix(self):
        self.start()
        self.q.step(self.job, replay=lambda _: page())
        job = self.q.submit("openalex", "test", live=True)
        with patch("quant_solution.acquisition.jobs.transport.fetch", return_value=page(year=2025)):
            self.q.step(job, online=True)
        with self.assertRaises(ValueError):
            self.q.catalogue()
        self.assertEqual(self.q.catalogue(job).records[("openalex", "W1")].year, "2025")
        self.assertEqual(self.q.catalogue(self.job).records[("openalex", "W1")].year, "2023")

    def test_grant_change_before_dispatch(self):
        self.start()
        job = self.q.submit("openalex", "test", live=True)
        claim = self.q._claim

        def changed(*args):
            ticket = claim(*args)
            allow(self.q)
            return ticket

        with (
            patch.object(self.q, "_claim", side_effect=changed),
            patch("quant_solution.acquisition.jobs.transport.fetch") as send,
        ):
            self.assertEqual(self.q.step(job, online=True), "held")
            send.assert_not_called()
        self.assertEqual(self.q.usage().requests, 0)
        self.assertEqual(self.q.usage().download_bytes, 0)

    def test_cancel_does_not_erase_provider_cooldown(self):
        self.start()
        live = self.q.submit("openalex", "test", live=True)

        def wait(*args, **kwargs):
            self.q.cancel(live)
            raise TransientError("rate limit", retry_after=7200)

        with (
            patch("quant_solution.acquisition.jobs.transport.fetch", side_effect=wait),
            patch("quant_solution.acquisition.jobs.timestamp", return_value=100),
        ):
            self.assertEqual(self.q.step(live, online=True), "cancelled")
        with (
            patch("quant_solution.acquisition.jobs.timestamp", return_value=7_200_099),
            patch("quant_solution.acquisition.jobs.transport.fetch") as send,
        ):
            with self.assertRaises(BlockingIOError):
                self.q.step(self.q.submit("openalex", "different", live=True), online=True)
            send.assert_not_called()

    def test_metadata_reverts_without_losing_revision(self):
        self.start()
        for value in (page("a"), page("b", 2024), page()):
            self.q.step(self.job, replay=Mock(return_value=value))
        history = self.q.catalogue().history(("openalex", "W1"))
        self.assertEqual([r.record.year for r in history], ["2023", "2024", "2023"])

    def test_opaque_shared_cursor_and_incomplete_page(self):
        self.start()
        allow(self.q, "crossref")
        job = self.q.submit("crossref", "test", size=1)

        def result(index, token):
            return json.dumps(
                {
                    "message": {
                        "items": [{"DOI": f"10.99999/test{index}"}],
                        "total-results": 4,
                        "next-cursor": token,
                    }
                }
            ).encode()

        for index in (1, 2):
            self.assertEqual(
                self.q.step(job, replay=Mock(return_value=result(index, "opaque"))), "ready"
            )
        self.assertEqual(self.q.step(job, replay=lambda _: result(3, None)), "held")
        self.assertEqual(len(self.q.catalogue(job).records), 2)
        self.assertEqual(self.q.audit(job)[-1]["outcome"], "incomplete_page")

    def test_exhausted_is_not_pending_retry(self):
        self.start(total=Budget(money_micros=1))
        job = self.q.submit("openalex", "test", cost_micros=1)

        def fail(_):
            raise TimeoutError()

        self.assertEqual(self.q.step(job, replay=fail), "exhausted")

    def test_capacity_returns_after_concurrent_settlement(self):
        self.start(total=Budget(parallel=2, download_bytes=1000, page_bytes=800))
        other = self.q.submit("openalex", "another")

        def during(_):
            self.q.step(other, replay=lambda _: page("b").ljust(200))
            self.assertEqual(self.q.status(other)["state"], "busy")
            return page()

        self.q.step(self.job, replay=during)
        self.assertEqual(self.q.status(other)["state"], "ready")
        self.assertEqual(self.q.step(other, replay=lambda _: page()), "done")

    def test_full_replay_offline(self):
        from quant_solution.acquisition.demo import discover

        with patch("socket.socket.connect", side_effect=AssertionError("No network")):
            result = discover(self.project)
            self.assertEqual(result, discover(Project(self.temp.name)))
        self.assertEqual(result["relationships"], ["is-preprint-of", "correction-of"])
        self.assertEqual(result["year_revisions"], ["2024", "2025"])
        self.assertEqual(result["uncertain"], 1)
        self.assertTrue(result["download_denied"])
        self.assertEqual(result["attempts"], 4)
        self.assertEqual((result["observations"], result["versions"], result["works"]), (5, 3, 2))
        self.assertEqual(
            Queue(self.project).permissions.check("provider:openalex", Action.DISCOVER).status,
            "review",
        )
