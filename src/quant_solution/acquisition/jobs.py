"""Crash-conservative paged acquisition with short SQLite transactions."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from ..project import Project, encode, fingerprint, text, timestamp
from . import budgets, queries
from .adapters import metadata, transport
from .budgets import Budget
from .contracts import Record, record_from_dict
from .permissions import Action, Permissions
from .pipeline import Catalogue

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS budgets(scope TEXT PRIMARY KEY, spec TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS jobs(
       id TEXT PRIMARY KEY, provider TEXT NOT NULL, query TEXT NOT NULL, size INTEGER NOT NULL,
       mode TEXT NOT NULL, cost INTEGER NOT NULL, state TEXT NOT NULL, cursor TEXT,
       received INTEGER NOT NULL DEFAULT 0, page INTEGER NOT NULL DEFAULT 0, retry INTEGER NOT NULL DEFAULT 0,
       ready_ms INTEGER NOT NULL DEFAULT 0, created_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS attempts(
       id INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), provider TEXT NOT NULL,
       page INTEGER NOT NULL, cursor TEXT NOT NULL, retry INTEGER NOT NULL,
       started_ms INTEGER NOT NULL, finished_ms INTEGER, outcome TEXT NOT NULL, charged INTEGER NOT NULL DEFAULT 1,
       download_bytes INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL,
       money_micros INTEGER NOT NULL, stored_bytes INTEGER NOT NULL DEFAULT 0,
       grant_ids TEXT NOT NULL, next_live_ms INTEGER NOT NULL DEFAULT 0)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_active_job ON attempts(job)
       WHERE outcome='reserved'""",
    "CREATE INDEX IF NOT EXISTS accepted_by_job ON attempts(job,id) WHERE outcome='accepted'",
    """CREATE TABLE IF NOT EXISTS observations(
       job TEXT NOT NULL REFERENCES jobs(id), entity TEXT NOT NULL, digest TEXT NOT NULL,
       payload TEXT NOT NULL, attempt INTEGER NOT NULL REFERENCES attempts(id),
       seq INTEGER PRIMARY KEY)""",
    "CREATE INDEX IF NOT EXISTS observation_key ON observations(job,entity,seq)",
)


@dataclass(frozen=True)
class Ticket:
    job: str
    attempt: int
    request: queries.Request
    timeout_ms: int
    limit: int
    grants: tuple[int, ...]
    live: bool


def _job(db: sqlite3.Connection, job: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    if not row:
        raise KeyError("No such job")
    return row


def _grants(db: sqlite3.Connection, provider: str, mode: str) -> tuple[int, ...]:
    if provider not in budgets.PROVIDERS or mode not in ("live", "offline"):
        raise ValueError("Unrecognized acquisition origin")
    scope = ("provider:" if mode == "live" else "replay:") + provider
    return Permissions.require(db, scope, Action.DISCOVER, Action.METADATA, Action.STORE)


def _receipts(
    db: sqlite3.Connection, job: sqlite3.Row, grants: tuple[int, ...]
) -> dict[tuple[str, int], int]:
    """Bind accepted pages, including their continuation cursors, to the original grants."""
    expected = encode(grants)
    sizes: dict[tuple[str, int], int] = {}
    for page in db.execute(
        """SELECT id, provider, page, grant_ids, stored_bytes, charged FROM attempts
           WHERE job=? AND outcome='accepted' ORDER BY id""",
        (job["id"],),
    ):
        if (
            page["page"] != len(sizes)
            or page["provider"] != job["provider"]
            or page["charged"] != 1
            or type(page["stored_bytes"]) is not int
            or page["stored_bytes"] < 0
        ):
            raise ValueError("Inconsistent acquisition receipt")
        if page["grant_ids"] != expected:
            raise PermissionError("Acquisition grants changed. Start a new run.")
        sizes[job["id"], page["id"]] = page["stored_bytes"]
    if len(sizes) != job["page"]:
        raise ValueError("Missing acquisition receipt")
    return sizes


def _record(row: sqlite3.Row) -> Record:
    """Validate one normalized observation."""
    if type(row["payload"]) is not str:
        raise ValueError("Invalid acquisition payload")
    try:
        data = json.loads(row["payload"], object_pairs_hook=_object)
        if fingerprint(data) != row["digest"]:
            raise ValueError("Inconsistent acquisition payload")
        record = record_from_dict(data)
    except RecursionError:
        raise ValueError("Invalid acquisition payload") from None
    if record.provider != row["provider"] or fingerprint(record.key) != row["entity"]:
        raise ValueError("Inconsistent acquisition identity")
    return record


class Queue:
    """A persistent project-wide queue. One call to step performs at most one request."""

    def __init__(
        self,
        project: Project,
        *,
        total: Budget | None = None,
        providers: dict[str, Budget] | None = None,
    ):
        self.project = project
        self.permissions = Permissions(project)
        project.schema(*_SCHEMA)
        budgets.configure(project, total, providers)

    def submit(
        self,
        provider: str,
        query: str,
        *,
        size: int = 20,
        live: bool = False,
        cost_micros: int = 0,
        run: str = "default",
    ) -> str:
        """Repeat submissions are idempotent unless the caller selects a fresh run."""
        request = queries.plan(provider, query, size=size)
        if type(live) is not bool or type(cost_micros) is not int or not 0 <= cost_micros <= 10**12:
            raise ValueError("Invalid request settings")
        mode = "live" if live else "offline"
        values = (provider, request.query, size, mode, cost_micros)
        job = fingerprint([values, text(run, 128)])
        with self.project.db(write=True) as db:
            db.execute(
                """INSERT OR IGNORE INTO jobs(id,provider,query,size,mode,cost,state,cursor,created_ms)
                VALUES(?,?,?,?,?,?,'ready','*',?)""",
                (job, *values, timestamp()),
            )
        return job

    def status(self, job: str) -> dict:
        with self.project.db() as db:
            row = dict(_job(db, job))
            if row["state"] in ("ready", "retry"):
                try:
                    budgets.allowance(db, row["provider"], row["cost"], row["retry"] > 0)
                except budgets.BudgetExceeded as error:
                    row["state"] = "busy" if budgets.usage(db, "all").parallel else "exhausted"
                    row["reason"] = str(error)
                except BlockingIOError:
                    row["state"] = "busy"
            return {k: v for k, v in row.items() if k not in ("query", "cursor")}

    def jobs(self) -> list[str]:
        with self.project.db() as db:
            return [row[0] for row in db.execute("SELECT id FROM jobs ORDER BY rowid")]

    def usage(self, scope: str = "all") -> budgets.Usage:
        if scope not in ("all", *budgets.PROVIDERS):
            raise ValueError("Unknown scope")
        with self.project.db() as db:
            return budgets.usage(db, scope)

    def audit(self, job: str) -> list[dict]:
        with self.project.db() as db:
            _job(db, job)
            return [
                {k: r[k] for k in dict(r) if k != "cursor"}
                for r in db.execute("SELECT * FROM attempts WHERE job=? ORDER BY id", (job,))
            ]

    def _claim(self, job: str, live: bool) -> Ticket:
        with self.project.db(write=True) as db:
            row = _job(db, job)
            if (row["mode"] == "live") != live:
                raise PermissionError("Job mode mismatch")
            if row["state"] not in ("ready", "retry"):
                raise RuntimeError("Job unavailable. Inspect status first.")
            now = timestamp()
            if row["ready_ms"] > now:
                raise BlockingIOError("Backoff in progress")
            provider = row["provider"]
            grants = _grants(db, provider, row["mode"])
            _receipts(db, row, grants)
            if (
                live
                and db.execute(
                    """SELECT 1 FROM attempts a JOIN jobs j ON j.id=a.job WHERE j.mode='live'
                   AND a.provider=? AND (a.outcome='reserved' OR a.next_live_ms>?) LIMIT 1""",
                    (provider, now),
                ).fetchone()
            ):
                raise BlockingIOError("Provider busy or cooling down")
            req = queries.plan(provider, row["query"], cursor=row["cursor"], size=row["size"])
            retry = row["retry"] > 0
            size, timeout = budgets.allowance(db, provider, row["cost"], retry)
            attempt = db.execute(
                """INSERT INTO attempts(job,provider,page,cursor,retry,started_ms,outcome,
                    download_bytes,elapsed_ms,money_micros,grant_ids)
                    VALUES(?,?,?,?,?,?,'reserved',?,?,?,?) RETURNING id""",
                (
                    job,
                    provider,
                    row["page"],
                    row["cursor"],
                    int(retry),
                    now,
                    size,
                    timeout,
                    row["cost"],
                    encode(grants),
                ),
            ).fetchone()[0]
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
            return Ticket(job, attempt, req, timeout, size, grants, live)

    def cancel(self, job: str) -> None:
        with self.project.db(write=True) as db:
            state = _job(db, job)["state"]
            if state in ("running", "ready", "retry", "held"):
                db.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job,))

    def resolve(self, job: str, attempt: int, *, retry: bool = False) -> None:
        """Owner has stopped the worker. Never refund an unconfirmed attempt."""
        if type(attempt) is not int or type(retry) is not bool:
            raise ValueError("Invalid recovery parameters")
        with self.project.db(write=True) as db:
            row = _job(db, job)
            now = timestamp()
            if not db.execute(
                """UPDATE attempts SET outcome='uncertain',finished_ms=?,next_live_ms=?
                   WHERE job=? AND id=? AND outcome='reserved'""",
                (now, now + 1000, job, attempt),
            ).rowcount:
                raise RuntimeError("No matching outstanding attempt")
            state = "cancelled" if row["state"] == "cancelled" else ("retry" if retry else "held")
            db.execute(
                "UPDATE jobs SET state=?,retry=retry+1,ready_ms=? WHERE id=?", (state, now, job)
            )

    def catalogue(self, *jobs: str) -> Catalogue:
        result = Catalogue()
        with self.project.db() as db:
            selected = set(jobs)
            if len(selected) > db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER):
                raise ValueError("Select fewer acquisition jobs")
            rows = (
                (_job(db, job) for job in selected)
                if selected
                else db.execute("SELECT id,provider,mode,page FROM jobs")
            )
            grants: dict[tuple[str, str], tuple[int, ...]] = {}
            remaining: dict[tuple[str, int], int] = {}
            for row in rows:
                origin = row["provider"], row["mode"]
                if origin not in grants:
                    grants[origin] = _grants(db, *origin)
                remaining.update(_receipts(db, row, grants[origin]))
            if len({mode for _, mode in grants}) > 1:
                raise ValueError(
                    "Select jobs in one mode. Replay and live catalogues must be separate."
                )
            sql = """SELECT o.job, o.entity, o.digest, o.payload, o.attempt,
                             j.query, j.provider, j.mode
                     FROM observations o LEFT JOIN jobs j ON j.id=o.job"""
            if selected:
                sql += " WHERE o.job IN (" + ",".join("?" for _ in selected) + ")"
            for item in db.execute(sql + " ORDER BY o.seq", tuple(selected)):
                origin = item["provider"], item["mode"]
                receipt = item["job"], item["attempt"]
                if origin not in grants or receipt not in remaining:
                    raise ValueError("Missing acquisition receipt")
                _grants(db, *origin)
                result.add(_record(item), item["query"])
                remaining[receipt] -= len(item["payload"].encode())
            if any(remaining.values()):
                raise ValueError("Acquisition page size mismatch")
        # Grant expiry or a committed revocation can occur during the read.
        # A new transaction sees revisions hidden by the original SQLite snapshot.
        with self.project.db() as db:
            for origin, expected in grants.items():
                if _grants(db, *origin) != expected:
                    raise PermissionError("Acquisition permission changed")
        return result

    def resume(self, job: str) -> None:
        """Explicit resumption of a held or cancelled job after all attempts have settled."""
        with self.project.db(write=True) as db:
            row = _job(db, job)
            if (
                row["state"] not in {"held", "cancelled"}
                or db.execute(
                    "SELECT 1 FROM attempts WHERE job=? AND outcome='reserved'", (job,)
                ).fetchone()
            ):
                raise RuntimeError("Cannot resume. Check outstanding attempts.")
            db.execute(
                "UPDATE jobs SET state=? WHERE id=?", ("retry" if row["retry"] else "ready", job)
            )

    def step(
        self,
        job: str,
        *,
        replay: Callable[[queries.Request], bytes] | None = None,
        online: bool = False,
        api_key: str | None = None,
    ) -> str:
        """Run one page. Offline callbacks are trusted local code, never document data."""
        if (
            type(online) is not bool
            or (online and replay is not None)
            or (not online and (not callable(replay) or api_key is not None))
        ):
            raise PermissionError("Choose offline replay or explicitly authorized network access")
        ticket = self._claim(job, online)
        start = time.monotonic_ns()
        downloaded = ticket.limit
        cursor = None
        expected = None
        records: list[Record] = []
        dispatched = False
        delay = 0.0
        try:
            with self.project.db() as db:
                row = _job(db, job)
                if (
                    row["state"] != "running"
                    or _grants(db, row["provider"], row["mode"]) != ticket.grants
                    or not db.execute(
                        "SELECT 1 FROM attempts WHERE id=? AND outcome='reserved'",
                        (ticket.attempt,),
                    ).fetchone()
                ):
                    raise PermissionError("Dispatch no longer authorized")
            dispatched = True
            if replay is None:
                body = transport.fetch(
                    ticket.request,
                    online=True,
                    max_bytes=ticket.limit,
                    timeout=ticket.timeout_ms / 1000,
                    api_key=api_key,
                )
            else:
                body = replay(ticket.request)
            if not isinstance(body, bytes) or len(body) > ticket.limit:
                raise ValueError("Page exceeds reservation")
            downloaded = len(body)
            page = decode_page(body)
            # Validate the page size before constructing potentially thousands of records.
            cursor = queries.next_cursor(ticket.request.provider, page, ticket.request.size)
            records = list(metadata.parse(ticket.request.provider, page))
            if ticket.request.provider == "openalex":
                expected = page.get("meta", {}).get("count")
            else:
                expected = page["message"].get("total-results")
            if expected is not None and (type(expected) is not int or expected < 0):
                raise ValueError("Invalid reported count")
            if cursor is not None:
                queries.plan(
                    ticket.request.provider,
                    ticket.request.query,
                    cursor=cursor,
                    size=ticket.request.size,
                )
            outcome = "accepted"
        except transport.TransientError as exc:
            outcome = "transient"
            delay = exc.retry_after
            if (
                not isinstance(delay, (int, float))
                or not math.isfinite(delay)
                or not 0 <= delay <= 10**11
            ):
                outcome, delay = "retry_after_out_of_range", 10**11
            elif delay > 3600:
                outcome = "long_cooldown"
        except (TimeoutError, ConnectionError):
            outcome = "transient"
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError, IndexError):
            outcome = "invalid"
        except OSError:
            outcome = "transport_error"
        # Unexpected exceptions, power loss or process termination leave a visible reservation.
        return self._finish(
            ticket, outcome, downloaded, start, records, cursor, delay, expected, dispatched
        )

    def _finish(
        self,
        t: Ticket,
        outcome: str,
        size: int,
        start_ns: int,
        records: list[Record],
        cursor: str | None,
        delay: float,
        expected: int | None,
        dispatched: bool,
    ) -> str:
        with self.project.db(write=True) as db:
            row = _job(db, t.job)
            if not db.execute(
                "SELECT 1 FROM attempts WHERE id=? AND job=? AND outcome='reserved'",
                (t.attempt, t.job),
            ).fetchone():
                raise RuntimeError("Stale attempt")
            elapsed = max(1, math.ceil((time.monotonic_ns() - start_ns) / 1_000_000))
            provider = t.request.provider
            retry = row["retry"]
            state = "held"
            added = 0
            try:
                if _grants(db, provider, row["mode"]) != t.grants:
                    outcome = "permission_changed"
            except PermissionError:
                outcome = "permission_changed"
            if row["state"] == "cancelled":
                outcome = "cancelled"
            elif elapsed > t.timeout_ms and outcome == "accepted":
                outcome = "deadline"
            elif (
                outcome == "accepted"
                and cursor is None
                and expected is not None
                and expected > row["received"] + len(records)
            ):
                outcome = "incomplete_page"

            if outcome == "accepted":
                payloads = []
                latest = {}
                for record in records:
                    data = asdict(record)
                    entity = fingerprint(record.key)
                    key = fingerprint(data)
                    if entity not in latest:
                        prev = db.execute(
                            "SELECT digest FROM observations WHERE job=? AND entity=? ORDER BY seq DESC LIMIT 1",
                            (t.job, entity),
                        ).fetchone()
                        latest[entity] = prev[0] if prev else None
                    if key != latest[entity]:
                        payloads.append((t.job, entity, key, encode(data), t.attempt))
                        latest[entity] = key
                needed = sum(len(p[3].encode()) for p in payloads)
                # Roll back only the page when processing outlives a grant or deadline.
                # The dispatched request and processing time still count towards limits.
                db.execute("SAVEPOINT accepted_page")
                if (
                    not payloads
                    and cursor is not None
                    and db.execute(
                        "SELECT 1 FROM attempts WHERE job=? AND cursor=?", (t.job, cursor)
                    ).fetchone()
                ):
                    outcome = "cursor_cycle"
                elif any(
                    used.stored_bytes + needed > cap.stored_bytes
                    for cap, used in budgets.limits(db, provider)
                ):
                    outcome = "storage_limit"
                else:
                    db.executemany(
                        "INSERT INTO observations(job,entity,digest,payload,attempt) VALUES(?,?,?,?,?)",
                        payloads,
                    )
                    try:
                        if _grants(db, provider, row["mode"]) != t.grants:
                            raise PermissionError("Permission changed")
                    except PermissionError:
                        outcome = "permission_changed"
                elapsed = max(1, math.ceil((time.monotonic_ns() - start_ns) / 1_000_000))
                if outcome == "accepted" and elapsed > t.timeout_ms:
                    outcome = "deadline"
                if outcome != "accepted":
                    db.execute("ROLLBACK TO accepted_page")
                else:
                    added = needed
                    state = "ready" if cursor is not None else "done"
                    retry = 0
                db.execute("RELEASE accepted_page")
            now = timestamp()
            next_time = now
            if outcome != "accepted":
                cursor = row["cursor"]
                retry += int(dispatched)
                if outcome == "cancelled":
                    state = "cancelled"
                if outcome == "transient":
                    next_time += math.ceil(1000 * max(delay, min(60, 2 ** min(retry - 1, 6))))
                    state = "retry"
            cooldown = max(now + 1000, next_time, now + math.ceil(delay * 1000)) if t.live else 0
            db.execute(
                """UPDATE attempts SET outcome=?,finished_ms=?,download_bytes=?,
                       elapsed_ms=?,stored_bytes=?,next_live_ms=? WHERE id=?""",
                (outcome, now, size, elapsed, added, cooldown, t.attempt),
            )
            if not dispatched:
                db.execute(
                    """UPDATE attempts SET charged=0,download_bytes=0,elapsed_ms=0,
                           money_micros=0,retry=0,next_live_ms=0 WHERE id=?""",
                    (t.attempt,),
                )
            accepted = int(outcome == "accepted")
            db.execute(
                """UPDATE jobs SET state=?,cursor=?,page=page+?,retry=?,ready_ms=?,
                       received=received+? WHERE id=?""",
                (state, cursor, accepted, retry, next_time, len(records) * accepted, t.job),
            )
        return self.status(t.job)["state"]


def _object(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("Ambiguous JSON object")
    return data


def decode_page(body: bytes) -> dict:
    page = json.loads(body.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(page, dict):
        raise TypeError("Expected object")
    # Reject non-finite values, malformed Unicode and very deep nesting.
    encode(page).encode("utf-8")
    return page
