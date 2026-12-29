"""Owner-supplied action decisions. Metadata alone cannot authorize full text."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from ..project import Project, text, timestamp


class Action(StrEnum):
    DISCOVER = "discovery"
    METADATA = "metadata"
    DOWNLOAD = "download"
    STORE = "storage"
    EXTRACT = "extraction"
    INDEX = "indexing"
    INFER = "remote-inference"
    EXPORT = "excerpt-export"
    DISTRIBUTE = "redistribution"


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REVIEW = "review"
    REVOKE = "revoke"


@dataclass(frozen=True)
class Ruling:
    revision: int
    scope: str
    action: Action
    decision: Decision
    reason: str
    evidence: str
    reviewed_ms: int
    expires_ms: int | None

    @property
    def status(self) -> str:
        if self.expires_ms is not None and self.expires_ms <= timestamp():
            return "expired"
        return self.decision.value


class Permissions:
    """Append-only local ledger. Scopes are exact identifiers with no inheritance."""

    def __init__(self, project: Project):
        self.project = project
        project.schema(
            """CREATE TABLE IF NOT EXISTS permission (
              revision INTEGER PRIMARY KEY, scope TEXT NOT NULL, action TEXT NOT NULL,
              decision TEXT NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL,
              reviewed_ms INTEGER NOT NULL, expires_ms INTEGER)""",
            "CREATE INDEX IF NOT EXISTS ruling ON permission(scope,action,revision)",
        )

    def decide(
        self,
        scope: str,
        action: Action,
        decision: Decision,
        *,
        reason: str,
        evidence: str,
        expires_ms: int | None = None,
    ) -> Ruling:
        with self.project.db(write=True) as db:
            now = timestamp()
            if expires_ms is not None and (
                type(expires_ms) is not int
                or not now < expires_ms < 2**63
                or Decision(decision) == Decision.REVOKE
            ):
                raise ValueError("Expected a future UTC timestamp for a non-revocation")
            db.execute(
                """INSERT INTO permission(scope,action,decision,reason,evidence,reviewed_ms,expires_ms)
                VALUES (?,?,?,?,?,?,?)""",
                (
                    text(scope),
                    Action(action),
                    Decision(decision),
                    text(reason, 2048),
                    text(evidence, 2048),
                    now,
                    expires_ms,
                ),
            )
            return self.current(db, scope, action)

    @staticmethod
    def current(db: sqlite3.Connection, scope: str, action: Action) -> Ruling:
        action = Action(action)
        row = db.execute(
            "SELECT * FROM permission WHERE scope=? AND action=? ORDER BY revision DESC LIMIT 1",
            (text(scope), action),
        ).fetchone()
        if row is None:
            return Ruling(0, scope, action, Decision.REVIEW, "No decision", "", 0, None)
        return Ruling(row[0], scope, action, Decision(row[3]), *row[4:])

    @classmethod
    def require(cls, db: sqlite3.Connection, scope: str, *actions: Action) -> tuple[int, ...]:
        if not actions:
            raise ValueError("Missing action")
        revisions = []
        for action in actions:
            ruling = cls.current(db, scope, action)
            if ruling.status != Decision.ALLOW:
                raise PermissionError(
                    f"{ruling.action.value} requires permission ({ruling.status})"
                )
            revisions.append(ruling.revision)
        return tuple(revisions)

    def check(self, scope: str, action: Action) -> Ruling:
        with self.project.db() as db:
            return self.current(db, scope, action)

    def history(self, scope: str) -> list[Ruling]:
        with self.project.db() as db:
            return [
                Ruling(row[0], scope, Action(row[2]), Decision(row[3]), *row[4:])
                for row in db.execute(
                    "SELECT * FROM permission WHERE scope=? ORDER BY revision", (text(scope),)
                )
            ]
