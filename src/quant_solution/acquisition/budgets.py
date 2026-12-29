"""Persistent reservations shared by all queues in a project."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass

from ..project import Project, encode

PROVIDERS = ("openalex", "crossref")


@dataclass(frozen=True)
class Budget:
    requests: int = 50
    download_bytes: int = 20_000_000
    elapsed_ms: int = 180_000
    stored_bytes: int = 10_000_000
    money_micros: int = 0
    parallel: int = 1
    retries: int = 3
    attempt_ms: int = 10_000
    page_bytes: int = 2_000_000

    def __post_init__(self):
        if any(type(x) is not int or not 0 <= x <= 10**12 for x in asdict(self).values()):
            raise ValueError("Budgets must be nonnegative bounded integers")
        if not 1 <= self.parallel <= 16 or not 1 <= self.attempt_ms <= 60_000:
            raise ValueError("Invalid concurrency or timeout")
        if not 1 <= self.page_bytes <= 2_000_000:
            raise ValueError("Invalid response limit")


@dataclass(frozen=True)
class Usage:
    requests: int
    download_bytes: int
    elapsed_ms: int
    stored_bytes: int
    money_micros: int
    parallel: int
    retries: int


def usage(db: sqlite3.Connection, scope: str) -> Usage:
    row = db.execute(
        """SELECT coalesce(sum(charged),0), coalesce(sum(download_bytes),0), coalesce(sum(elapsed_ms),0),
           coalesce(sum(stored_bytes),0), coalesce(sum(money_micros),0),
           count(*) FILTER(WHERE outcome='reserved'),coalesce(sum(retry),0)
           FROM attempts WHERE (?='all' OR provider=?)""",
        (scope, scope),
    ).fetchone()
    return Usage(*row)


def configure(project: Project, total: Budget | None, by_provider: dict[str, Budget] | None):
    """First use fixes the ceilings. Opening the project can never reset them."""
    if by_provider and by_provider.keys() - set(PROVIDERS):
        raise ValueError("Unknown provider")
    with project.db(write=True) as db:
        for scope in ("all", *PROVIDERS):
            spec = total if scope == "all" else (by_provider or {}).get(scope)
            saved = db.execute("SELECT spec FROM budgets WHERE scope=?", (scope,)).fetchone()
            if spec is not None and not isinstance(spec, Budget):
                raise ValueError("Expected a budget")
            if saved:
                if spec is not None and saved[0] != encode(asdict(spec)):
                    raise ValueError("Project budget already fixed")
            else:
                db.execute(
                    "INSERT INTO budgets VALUES (?,?)",
                    (scope, encode(asdict(spec or total or Budget()))),
                )


def limits(db: sqlite3.Connection, provider: str):
    for scope in ("all", provider):
        row = db.execute("SELECT spec FROM budgets WHERE scope=?", (scope,)).fetchone()
        yield Budget(**json.loads(row[0])), usage(db, scope)


class BudgetExceeded(RuntimeError):
    pass


def allowance(db: sqlite3.Connection, provider: str, cost: int, retry: bool) -> tuple[int, int]:
    size, timeout = 2_000_000, 60_000
    for cap, used in limits(db, provider):
        if used.parallel >= cap.parallel:
            raise BlockingIOError("Concurrent work limit")
        if used.requests >= cap.requests or (retry and used.retries >= cap.retries):
            raise BudgetExceeded("Request or retry ceiling")
        if used.money_micros + cost > cap.money_micros:
            raise BudgetExceeded("Monetary ceiling")
        if used.stored_bytes >= cap.stored_bytes:
            raise BudgetExceeded("Logical storage ceiling")
        size = min(size, cap.page_bytes, cap.download_bytes - used.download_bytes)
        timeout = min(timeout, cap.attempt_ms, cap.elapsed_ms - used.elapsed_ms)
    if size <= 0 or timeout <= 0:
        raise BudgetExceeded("Transfer or active time ceiling")
    return size, timeout
