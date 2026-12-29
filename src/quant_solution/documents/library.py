"""Content-addressed local library with immutable, permission-bound observations."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self

from ..acquisition.contracts import Record, record_from_dict
from ..acquisition.permissions import Action, Decision, Permissions, Ruling
from ..infrastructure.isolated import MAX_INPUT, WorkerError, run
from ..project import Project, direct_path, encode, fingerprint, text, timestamp
from .base import Box, Refused, Region, Unavailable
from .engines import FORMATS, check_format, from_wire

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS file_limits(id INTEGER PRIMARY KEY, quota INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS artifacts(digest TEXT PRIMARY KEY, content BLOB NOT NULL)",
    """CREATE TABLE IF NOT EXISTS documents(
       id TEXT PRIMARY KEY, source TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
       digest TEXT NOT NULL REFERENCES artifacts(digest), reference TEXT NOT NULL,
       imported INTEGER NOT NULL, authorization INTEGER NOT NULL, UNIQUE(source,revision))""",
    """CREATE TABLE IF NOT EXISTS inspections(
       seq INTEGER PRIMARY KEY, source TEXT NOT NULL, digest TEXT NOT NULL,
       outcome TEXT NOT NULL, detail TEXT NOT NULL, recorded INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS runs(
       id TEXT PRIMARY KEY, document TEXT NOT NULL REFERENCES documents(id),
       engine TEXT NOT NULL, version TEXT NOT NULL, config TEXT NOT NULL, warning TEXT NOT NULL,
       pending TEXT NOT NULL, grants TEXT NOT NULL, created INTEGER NOT NULL,
       records TEXT NOT NULL, stored INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS regions(
       id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id), ordinal INTEGER NOT NULL,
       payload TEXT NOT NULL, UNIQUE(run,ordinal))""",
    "CREATE INDEX IF NOT EXISTS run_document ON runs(document)",
)


@dataclass(frozen=True)
class Artifact:
    digest: str
    size: int


@dataclass(frozen=True)
class Document:
    id: str
    source: str
    revision: int
    kind: str
    artifact: Artifact
    reference: str
    imported: int


@dataclass(frozen=True)
class Observation:
    id: str
    run: str
    document: Document
    engine: str
    version: str
    config: str
    region: Region
    normalized: str
    status: str = "unreviewed"


@dataclass(frozen=True)
class Run:
    id: str
    document: str
    engine: str
    version: str
    warnings: tuple[str, ...]
    pending: tuple[str, ...]
    created: int


def scope(source: str) -> str:
    return "source:" + text(source, 160)


def component_scope(document: str, component: str) -> str:
    return f"component:{text(document, 64)}:{text(component, 220)}"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def local_file(path: str | Path) -> Path:
    """Reject network, device, stream and redirected paths before reading bytes."""
    try:
        item = direct_path(path)
    except ValueError as error:
        raise Refused("Choose a direct local path") from error
    return item


def _source_bytes(path: Path, limit: int) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise Refused("Choose a regular local file")
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise Refused("File size outside limits")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (info.st_size, info.st_mtime_ns) != (len(data), after.st_mtime_ns):
            raise Refused("File changed during read")
    return data


def _document(db: sqlite3.Connection, doc_id: str, *, current: bool = True) -> Document:
    row = db.execute(
        """SELECT d.*,length(a.content) AS size FROM documents d
                    JOIN artifacts a ON d.digest=a.digest WHERE d.id=?""",
        (doc_id,),
    ).fetchone()
    if row is None:
        raise KeyError("Unknown document")
    if (
        current
        and db.execute(
            "SELECT 1 FROM documents WHERE source=? AND revision>?",
            (row["source"], row["revision"]),
        ).fetchone()
    ):
        raise Refused("Stale document version")
    if (
        fingerprint(
            [row[k] for k in ("source", "revision", "digest", "kind", "reference", "authorization")]
        )
        != doc_id
    ):
        raise Refused("Document integrity mismatch")
    if Permissions.require(db, scope(row["source"]), Action.STORE) != (row["authorization"],):
        raise PermissionError("Storage grant changed. Reimport the source.")
    return Document(
        row["id"],
        row["source"],
        row["revision"],
        row["kind"],
        Artifact(row["digest"], row["size"]),
        row["reference"],
        row["imported"],
    )


def _content(db: sqlite3.Connection, document: Document) -> bytes:
    data = db.execute(
        "SELECT content FROM artifacts WHERE digest=?", (document.artifact.digest,)
    ).fetchone()[0]
    if _sha(data) != document.artifact.digest:
        raise Refused("Artifact integrity mismatch")
    return data


def _reserve(db: sqlite3.Connection, size: int) -> None:
    # Bind the default only on the first successful storage reservation.
    db.execute("INSERT OR IGNORE INTO file_limits VALUES(1,?)", (128 * 1024**2,))
    available = db.execute("""SELECT quota
        - (SELECT coalesce(sum(length(content)),0) FROM artifacts)
        - (SELECT coalesce(sum(stored),0) FROM runs)
        FROM file_limits WHERE id=1""").fetchone()[0]
    if size > available:
        raise Refused("Library storage limit")


def _components(doc_id: str, name: str) -> list[str]:
    parts = name.split(".")
    return (
        [component_scope(doc_id, ".".join(parts[:i])) for i in range(1, len(parts) + 1)]
        if name
        else []
    )


def _authorize(
    db: sqlite3.Connection, doc: Document, component: str, *actions: Action
) -> dict[str, tuple[int, ...]]:
    return {
        s: Permissions.require(db, s, *actions)
        for s in [scope(doc.source), *_components(doc.id, component)]
    }


class Library:
    """Store authorized source bytes, then explicitly request local extraction."""

    def __init__(self, project: Project, *, quota: int | None = None):
        self.project = project
        self.permissions = Permissions(project)
        if quota is not None and (type(quota) is not int or not 1 <= quota <= 10**12):
            raise ValueError("Invalid document quota")
        project.schema(*_SCHEMA)
        if quota is None:
            return
        with project.db(write=True) as db:
            db.execute("INSERT OR IGNORE INTO file_limits VALUES(1,?)", (quota,))
            if db.execute("SELECT quota FROM file_limits WHERE id=1").fetchone()[0] != quota:
                raise ValueError("Library quota already fixed")

    def _audit(self, source: str, digest: str, outcome: str, detail: str):
        with self.project.db(write=True) as db:
            db.execute(
                """INSERT INTO inspections(source,digest,outcome,detail,recorded)
                        VALUES(?,?,?,?,?)""",
                (source, digest, outcome, detail, timestamp()),
            )

    def inspections(self, source: str) -> list[dict]:
        with self.project.db() as db:
            Permissions.require(db, scope(source), Action.STORE)
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM inspections WHERE source=? ORDER BY seq", (text(source),)
                )
            ]

    def history(self, source: str) -> list[Document]:
        with self.project.db() as db:
            (grant,) = Permissions.require(db, scope(source), Action.STORE)
            return [
                _document(db, r[0], current=False)
                for r in db.execute(
                    "SELECT id FROM documents WHERE source=? AND authorization=? ORDER BY revision",
                    (source, grant),
                )
            ]

    def current(self, source: str) -> Document:
        with self.project.db() as db:
            row = db.execute(
                "SELECT id FROM documents WHERE source=? ORDER BY revision DESC LIMIT 1",
                (text(source),),
            ).fetchone()
            if not row:
                raise KeyError("No document for this source")
            return _document(db, row[0])

    def import_file(
        self, source: str, path: str | Path, *, kind: str | None = None, reference: str = ""
    ) -> Document:
        with self.project.db() as db:
            permit = Permissions.require(db, scope(source), Action.STORE)
        item = local_file(path)
        if kind is None:
            kind = FORMATS.get(item.suffix.lower())
        if not kind:
            raise Refused("Specify a supported source format")
        data = _source_bytes(item, MAX_INPUT)
        return self.ingest(source, data, kind, reference=reference, _permit=permit)

    def ingest(
        self, source: str, data: bytes, kind: str, *, reference: str = "", _permit=None
    ) -> Document:
        """An interrupted transaction can be retried with the same source, data and association."""
        if reference != "":
            text(reference)
        with self.project.db() as db:
            permit = Permissions.require(db, scope(source), Action.STORE)
        if _permit and _permit != permit:
            raise PermissionError("Storage grant changed")
        if type(data) is not bytes or len(data) > MAX_INPUT:
            raise Refused("Invalid file size or type")
        digest = _sha(data)
        try:
            check_format(data, kind)
        except Refused:
            self._audit(source, digest, "quarantine", "format")
            raise
        with self.project.db(write=True) as db:
            if permit != Permissions.require(db, scope(source), Action.STORE):
                raise PermissionError("Storage grant changed")
            prior = db.execute(
                "SELECT * FROM documents WHERE source=? ORDER BY revision DESC LIMIT 1", (source,)
            ).fetchone()
            old = db.execute("SELECT content FROM artifacts WHERE digest=?", (digest,)).fetchone()
            if old:
                if old[0] != data:
                    raise Refused("Stored artifact integrity mismatch")
            else:
                _reserve(db, len(data))
                db.execute("INSERT INTO artifacts VALUES(?,?)", (digest, data))
            if prior and (
                prior["kind"],
                prior["digest"],
                prior["reference"],
                prior["authorization"],
            ) == (kind, digest, reference, permit[0]):
                return _document(db, prior["id"])
            revision = prior["revision"] + 1 if prior else 1
            key = fingerprint([source, revision, digest, kind, reference, permit[0]])
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?,?,?,?)",
                (key, source, revision, kind, digest, reference, timestamp(), permit[0]),
            )
            return _document(db, key)

    def extract(
        self,
        doc_id: str,
        *,
        engine: str = "auto",
        page: int | None = None,
        box: Box | None = None,
        tessdata: str | Path | None = None,
        segmentation: str = "auto",
        timeout: float = 20,
    ) -> Run:
        with self.project.db() as db:
            doc = _document(db, doc_id)
            granted = _authorize(db, doc, "", Action.STORE, Action.EXTRACT)
            latest = db.execute("SELECT max(revision) FROM permission").fetchone()[0]
            try:
                data = _content(db, doc)
            except Refused:
                data = None
        if data is None:
            self._audit(doc.source, doc.artifact.digest, "quarantine", "integrity")
            raise Refused("Artifact integrity mismatch")
        options: dict = {"kind": doc.kind, "engine": text(engine, 64), "page": page, "box": box}
        if segmentation != "auto":
            if engine != "tesserocr" or segmentation not in ("line", "block", "sparse"):
                raise ValueError("Invalid OCR segmentation")
            options["segmentation"] = segmentation
        config = options.copy()
        language_data = None
        if tessdata is not None:
            if engine != "tesserocr":
                raise ValueError("Select tesserocr for local OCR")
            trained = local_file(Path(tessdata) / "eng.traineddata")
            if not trained.exists():
                raise Unavailable("Missing English language data")
            language_data = _source_bytes(trained, MAX_INPUT)
            config["language_digest"] = _sha(language_data)
        try:
            output = from_wire(
                run("extract", options, data, timeout=timeout, language_data=language_data)
            )
        except WorkerError as error:
            unavailable = str(error) == "unavailable"
            self._audit(
                doc.source,
                doc.artifact.digest,
                "unavailable" if unavailable else "quarantine",
                str(error),
            )
            if unavailable:
                raise Unavailable("Optional extraction engine unavailable") from None
            raise Refused(f"Extraction failed ({error})") from None
        except (ValueError, KeyError, TypeError, OverflowError):
            self._audit(doc.source, doc.artifact.digest, "quarantine", "invalid observation")
            raise Refused("Worker produced an invalid observation") from None
        with self.project.db(write=True) as db:
            doc = _document(db, doc_id)
            if _authorize(db, doc, "", Action.STORE, Action.EXTRACT) != granted:
                raise PermissionError("Extraction grant changed")
            pending = set()
            items = []
            for region in output.regions:
                if region.component:
                    try:
                        extra = _authorize(db, doc, region.component, Action.STORE, Action.EXTRACT)
                        if any(max(pair) > latest for pair in extra.values()):
                            raise PermissionError("Component decision changed")
                        granted.update(extra)
                    except PermissionError:
                        parts = region.component.split(".")
                        for depth in range(1, len(parts) + 1):
                            prefix = ".".join(parts[:depth])
                            try:
                                grant = Permissions.require(
                                    db,
                                    component_scope(doc.id, prefix),
                                    Action.STORE,
                                    Action.EXTRACT,
                                )
                                if max(grant) > latest:
                                    pending.add(prefix)
                            except PermissionError:
                                pending.add(prefix)
                        continue
                items.append(encode(asdict(region)))
            records = encode([asdict(r) for r in output.records])
            warning = encode(output.warnings)
            withheld = encode(sorted(pending))
            settings = encode(config)
            permissions = encode(granted)
            key = fingerprint(
                [
                    doc_id,
                    output.engine,
                    output.version,
                    settings,
                    warning,
                    withheld,
                    permissions,
                    records,
                    items,
                ]
            )
            if not db.execute("SELECT 1 FROM runs WHERE id=?", (key,)).fetchone():
                stored = len(
                    (settings + records + warning + withheld + permissions).encode()
                ) + sum(len(item.encode()) for item in items)
                _reserve(db, stored)
                db.execute(
                    "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        doc_id,
                        output.engine,
                        output.version,
                        settings,
                        warning,
                        withheld,
                        permissions,
                        timestamp(),
                        records,
                        stored,
                    ),
                )
                db.executemany(
                    "INSERT INTO regions VALUES(?,?,?,?)",
                    [(fingerprint([key, i, item]), key, i, item) for i, item in enumerate(items)],
                )
            return _run_info(_open_run(db, key)[0])

    def runs(self, source: str) -> list[Run]:
        doc = self.current(source)
        with self.project.db() as db:
            _document(db, doc.id)
            _content(db, doc)
            Permissions.require(db, scope(source), Action.STORE, Action.EXTRACT)
            history = []
            for row in db.execute("SELECT * FROM runs WHERE document=? ORDER BY rowid", (doc.id,)):
                try:
                    _verify_run(db, row, doc)
                except PermissionError:
                    continue
                history.append(_run_info(row))
            return history

    def observations(self, run_id: str) -> list[Observation]:
        with self.project.db() as db:
            record, doc = _open_run(db, run_id)
            grants = json.loads(record["grants"])
            visible = []
            for row in db.execute("SELECT * FROM regions WHERE run=? ORDER BY ordinal", (run_id,)):
                try:
                    visible.append(_observation(db, doc, record, row, grants=grants))
                except PermissionError:
                    # A revoked component must not invalidate unrelated authorized siblings.
                    continue
            return visible

    def records(self, run_id: str) -> tuple[Record, ...]:
        with self.project.db() as db:
            record, _ = _open_run(db, run_id)
            return tuple(record_from_dict(r) for r in json.loads(record["records"]))

    def get(self, region_id: str) -> Observation:
        with self.project.db() as db:
            return observed(db, region_id)


def _run_info(row: sqlite3.Row) -> Run:
    return Run(
        row["id"],
        row["document"],
        row["engine"],
        row["version"],
        tuple(json.loads(row["warning"])),
        tuple(json.loads(row["pending"])),
        row["created"],
    )


def _open_run(db: sqlite3.Connection, run_id: str) -> tuple[sqlite3.Row, Document]:
    row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise KeyError("No such extraction")
    doc = _document(db, row["document"])
    _content(db, doc)
    _verify_run(db, row, doc)
    return row, doc


def _verify_run(db: sqlite3.Connection, row: sqlite3.Row, doc: Document) -> None:
    run_id = row["id"]
    items = []
    for pos, region in enumerate(
        db.execute("SELECT * FROM regions WHERE run=? ORDER BY ordinal", (run_id,))
    ):
        if (
            region["ordinal"] != pos
            or fingerprint([run_id, pos, region["payload"]]) != region["id"]
        ):
            raise Refused("Region integrity mismatch")
        items.append(region["payload"])
    fields = [
        row[k]
        for k in (
            "document",
            "engine",
            "version",
            "config",
            "warning",
            "pending",
            "grants",
            "records",
        )
    ]
    if fingerprint([*fields, items]) != run_id:
        raise Refused("Extraction integrity mismatch")
    grant = Permissions.require(db, scope(doc.source), Action.STORE, Action.EXTRACT)
    if json.loads(row["grants"])[scope(doc.source)] != list(grant):
        raise PermissionError("Extraction authorization changed")


def _observation(
    db: sqlite3.Connection,
    doc: Document,
    record: sqlite3.Row,
    row: sqlite3.Row,
    *actions: Action,
    grants: dict | None = None,
) -> Observation:
    if fingerprint([record["id"], row["ordinal"], row["payload"]]) != row["id"]:
        raise Refused("Observation integrity mismatch")
    data = json.loads(row["payload"])
    data["warnings"] = tuple(data["warnings"])
    if data["box"] is not None:
        data["box"] = tuple(data["box"])
    region = Region(**data)
    if region.component:
        previous = grants if grants is not None else json.loads(record["grants"])
        for item in _components(doc.id, region.component):
            if list(Permissions.require(db, item, Action.STORE, Action.EXTRACT)) != previous[item]:
                raise PermissionError("Component grant changed")
    if actions:
        _authorize(db, doc, region.component, *actions)
    return Observation(
        row["id"],
        record["id"],
        doc,
        record["engine"],
        record["version"],
        record["config"],
        region,
        unicodedata.normalize("NFC", region.raw).strip(),
    )


def observed(db: sqlite3.Connection, region_id: str, *actions: Action) -> Observation:
    """Verify an anchor inside a caller's transaction, including any extra actions."""
    row = db.execute("SELECT * FROM regions WHERE id=?", (region_id,)).fetchone()
    if row is None:
        raise KeyError("Unknown observation")
    record, doc = _open_run(db, row["run"])
    return _observation(db, doc, record, row, *actions)


class _EvidenceReader:
    """Reuse successful integrity checks only within one caller-owned transaction."""

    def __init__(self, db: sqlite3.Connection):
        self._db = db
        self._snapshot = self._state()
        self._expiring: dict[tuple[str, Action], Ruling] = {}
        self._has_deadlines = (
            db.execute("SELECT 1 FROM permission WHERE expires_ms IS NOT NULL LIMIT 1").fetchone()
            is not None
        )
        self._runs: dict[str, tuple[sqlite3.Row, Document, dict]] = {}

    def _state(self) -> tuple[int, int]:
        if not self._db.in_transaction:
            raise RuntimeError("An active project transaction is required")
        return self._db.total_changes, self._db.execute("PRAGMA data_version").fetchone()[0]

    def __enter__(self) -> Self:
        return self

    def __exit__(self, error, *_):
        # This executes before the enclosing project transaction commits.
        self._runs.clear()
        if error is None and any(rule.status != Decision.ALLOW for rule in self._expiring.values()):
            raise PermissionError("A grant expired during the operation")

    def read(self, region_id: str, *actions: Action) -> Observation:
        if self._state() != self._snapshot:
            raise RuntimeError("Use a fresh reader after any database change")
        row = self._db.execute("SELECT * FROM regions WHERE id=?", (region_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown observation")
        run_id = row["run"]
        if run_id not in self._runs:
            record, doc = _open_run(self._db, run_id)
            self._runs[run_id] = (record, doc, json.loads(record["grants"]))
        record, doc, grants = self._runs[run_id]
        if (
            list(Permissions.require(self._db, scope(doc.source), Action.STORE, Action.EXTRACT))
            != grants[scope(doc.source)]
        ):
            raise PermissionError("Extraction grant changed")
        item = _observation(self._db, doc, record, row, *actions, grants=grants)
        if self._has_deadlines:
            for name in (scope(doc.source), *_components(doc.id, item.region.component)):
                for action in (Action.STORE, Action.EXTRACT, *actions):
                    rule = Permissions.current(self._db, name, action)
                    if rule.expires_ms is not None:
                        self._expiring[name, action] = rule
        return item
