"""Replayable catalogue with immutable metadata revisions and reversible reviews."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

from ..project import check_database, direct_path
from . import identity
from .adapters.metadata import normalize, parse, text
from .contracts import (
    Decision,
    Key,
    MetadataError,
    Observation,
    Record,
    Relationship,
    Version,
    Work,
    record_from_dict,
)
from .storage import initialize

_APPLICATION_ID = 0x514B4145
_SCHEMA = 1


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise MetadataError("Ambiguous catalogue record")
    return result


def _observation(payload: str, query_data: str) -> tuple[Record, list[str]]:
    if type(payload) is not str or type(query_data) is not str:
        raise MetadataError("Invalid catalogue row")
    try:
        record = normalize(record_from_dict(json.loads(payload, object_pairs_hook=_unique_fields)))
        queries = json.loads(query_data)
    except RecursionError:
        raise MetadataError("Excessive catalogue nesting") from None
    if not isinstance(queries, list) or not queries:
        raise MetadataError("Expected a nonempty query list")
    for query in queries:
        text(query, required=True)
    return record, queries


def _format(db, *, writing=False):
    (app,) = db.execute("PRAGMA application_id").fetchone()
    (schema,) = db.execute("PRAGMA user_version").fetchone()
    names = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if app == 0 and schema == 0:
        if writing and not names:
            return None
        if names == {"records"}:
            columns = [row[1] for row in db.execute("PRAGMA table_info(records)")]
            if columns == ["payload", "queries"]:
                return 0
    if app == _APPLICATION_ID and schema == _SCHEMA and names == {"observations", "decisions"}:
        return schema
    raise ValueError("Unsupported catalogue format")


class Catalogue:
    def __init__(self):
        self.records: dict[Key, Record] = {}
        self.queries: dict[Key, set[str]] = defaultdict(set)
        self._observations: dict[str, Observation] = {}
        self._revisions: dict[Key, list[str]] = defaultdict(list)
        self._decisions: list[Decision] = []
        self._reviews: dict[tuple[str, str], Decision] = {}

    def _append(self, record, queries):
        key = record.key
        revisions = self._revisions[key]
        if revisions and self.records[key] == record:
            current = self._observations[revisions[-1]]
            queries = sorted(set(current.queries).union(queries))
            item = replace(current, queries=tuple(queries))
        else:
            revision = len(revisions) + 1
            item = Observation(
                identity.observation_id(record, revision),
                revision,
                record,
                tuple(sorted(set(queries))),
            )
            revisions.append(item.id)
        self.records[key] = record
        self.queries[key].update(queries)
        self._observations[item.id] = item
        return item

    def add(self, record: Record, query: str) -> Observation:
        """Add a normalized interchange record, or associate a new query with a replay."""
        return self._append(normalize(record), (text(query, required=True),))

    def ingest(self, provider, query, page):
        text(query, required=True)
        batch = list(parse(provider, page))
        for record in batch:
            self._append(record, (query,))

    def history(self, key: Key | None = None) -> tuple[Observation, ...]:
        if key is None:
            return tuple(self._observations.values())
        return tuple(self._observations[i] for i in self._revisions.get(key, ()))

    def conflicts(self, key: Key) -> tuple[str, ...]:
        return identity.conflicts(tuple(item.record for item in self.history(key)))

    def groups(self):
        """Original exact-DOI view. No decisions or fuzzy matches alter these groups."""
        groups = defaultdict(list)
        for record in self.records.values():
            groups[record.doi or record.key].append(record)
        return list(groups.values())

    def _resolve(self):
        current = [self._observations[ids[-1]] for ids in self._revisions.values()]
        return identity.resolve(current, self._reviews.values())

    def works(self) -> tuple[Work, ...]:
        return self._resolve()[0]

    def versions(self) -> tuple[Version, ...]:
        return tuple(version for work in self.works() for version in work.versions)

    def relationships(self) -> tuple[Relationship, ...]:
        return self._resolve()[1]

    def _pair(self, left: Key, right: Key) -> tuple[str, str]:
        if left == right or left not in self.records or right not in self.records:
            raise ValueError("Review requires two different known records")
        a, b = self._revisions[left][-1], self._revisions[right][-1]
        return (a, b) if a < b else (b, a)

    @property
    def decisions(self) -> tuple[Decision, ...]:
        return tuple(self._decisions)

    def decision(self, left: Key, right: Key) -> Decision | None:
        return self._reviews.get(self._pair(left, right))

    def _review(self, item):
        pair = (item.left, item.right)
        if (
            item.action not in ("accept", "reject", "undo")
            or item.left not in self._observations
            or item.right not in self._observations
            or item.left >= item.right
            or self._observations[item.left].record.key == self._observations[item.right].record.key
        ):
            raise ValueError("Invalid review decision")
        text(item.reason)
        if item.action == "undo":
            if pair not in self._reviews:
                raise ValueError("No active decision to undo")
            del self._reviews[pair]
        else:
            self._reviews[pair] = item
        self._decisions.append(item)
        return item

    def decide(self, left: Key, right: Key, action: str, reason: str = "") -> Decision:
        """Review a proposed same-work link, bound to the two current revisions."""
        a, b = self._pair(left, right)
        return self._review(Decision(a, b, action, reason))

    def suggestions(self):
        from .adapters.matching import candidates

        eligible = [
            record
            for version in self.versions()
            if not version.retracted
            for record in version.records
        ]
        for left, right in candidates(eligible):
            if not (left.doi and right.doi) and not self.decision(left.key, right.key):
                yield left.key, right.key

    def checkpoint(self, root):
        """Replace a dedicated snapshot transactionally, upgrading legacy data on save."""
        path = Path(root) / "metadata" / "catalogue.sqlite"
        check_database(path)
        initialize(root)
        check_database(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE")
            schema = _format(db, writing=True)
            if schema == 0:
                # Legacy files had no application ID. Column names alone cannot
                # distinguish a catalogue from an unrelated local database.
                for payload, queries in db.execute("SELECT payload, queries FROM records"):
                    _observation(payload, queries)
                db.execute("DROP TABLE records")
            if schema != _SCHEMA:
                db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                db.execute(f"PRAGMA user_version={_SCHEMA}")
                db.execute("""CREATE TABLE observations (
                    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, revision INTEGER NOT NULL,
                    payload TEXT NOT NULL, queries TEXT NOT NULL)""")
                db.execute("""CREATE TABLE decisions (
                    seq INTEGER PRIMARY KEY, left_id TEXT NOT NULL, right_id TEXT NOT NULL,
                    action TEXT NOT NULL, reason TEXT NOT NULL)""")
            db.execute("DELETE FROM decisions")
            db.execute("DELETE FROM observations")
            db.executemany(
                "INSERT INTO observations VALUES (NULL, ?, ?, ?, ?)",
                (
                    (
                        item.id,
                        item.revision,
                        json.dumps(asdict(item.record)),
                        json.dumps(item.queries),
                    )
                    for item in self._observations.values()
                ),
            )
            db.executemany(
                "INSERT INTO decisions VALUES (NULL, ?, ?, ?, ?)",
                ((item.left, item.right, item.action, item.reason) for item in self._decisions),
            )
        return path

    @classmethod
    def restore(cls, path):
        """Read without modifying any snapshot. Rebuild all derived views from evidence."""
        result = cls()
        file = direct_path(path)
        check_database(file)
        uri = file.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            schema = _format(db)
            statement = (
                "SELECT id, revision, payload, queries FROM observations ORDER BY seq"
                if schema
                else "SELECT NULL, NULL, payload, queries FROM records ORDER BY rowid"
            )
            for expected, revision, payload, query_data in db.execute(statement):
                record, queries = _observation(payload, query_data)
                item = result._append(record, queries)
                if schema and (expected != item.id or revision != item.revision):
                    raise ValueError("Inconsistent observation history")
            if schema:
                for fields in db.execute(
                    "SELECT left_id, right_id, action, reason FROM decisions ORDER BY seq"
                ):
                    result._review(Decision(*fields))
        return result
