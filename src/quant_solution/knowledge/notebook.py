"""Append-only human decisions over exact local evidence and prerequisite revisions."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict, deque
from dataclasses import asdict

from ..acquisition.permissions import Action
from ..documents.base import Refused
from ..documents.detection import eligible
from ..documents.library import Library, Observation, _EvidenceReader
from ..project import Project, encode, fingerprint, text, timestamp
from .records import CHALLENGES, Claim, Entry, Review, Revision, digest, key

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS knowledge_events(
        seq INTEGER PRIMARY KEY, subject TEXT NOT NULL, number INTEGER NOT NULL, token TEXT UNIQUE NOT NULL,
        parent TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(subject,number))""",
    """CREATE TABLE IF NOT EXISTS knowledge_heads(
        subject TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL REFERENCES knowledge_events(token))""",
)
_REVIEWABLE = {
    Review.PROPOSE,
    Review.CORRECT,
    Review.REOPEN,
    Review.REQUEST,
    Review.DEFER,
    Review.DISAGREE,
}
_INACTIVE = {Review.REJECT, Review.REVOKE}
_MAX_CURRENT = 4096


class Conflict(ValueError):
    """The requested decision needs additional evidence or a current review."""


def _read(row: sqlite3.Row) -> Revision:
    if fingerprint([row["subject"], row["number"], row["parent"], row["payload"]]) != row["token"]:
        raise Refused("Review integrity mismatch")
    data = json.loads(row["payload"])
    claim = Claim.from_dict(data.pop("claim"))
    if claim.key != row["subject"]:
        raise Refused("Review subject mismatch")
    data["action"] = Review(data["action"])
    data["acknowledged"] = tuple(data["acknowledged"])
    return Revision(claim, row["number"], row["token"], row["parent"], **data)


class _Ledger(dict[str, Revision]):
    """Ordered receipt chains. No unvalidated head may contribute to a decision."""

    def __init__(self):
        super().__init__()
        self.events: dict[str, Revision] = {}
        self.alerts: dict[str, str] = {}
        self.size = 0


def _transition(prior: Revision | None, event: Revision) -> bool:
    """Structural checks independent of current grant or dependency status."""
    action = event.action
    if action != Review.ACCEPT and (event.acknowledged or event.transcription):
        return False
    if prior is None:
        return action == Review.PROPOSE
    if action == Review.CORRECT:
        return event.claim != prior.claim
    if action == Review.PROPOSE or event.claim != prior.claim or event.check != prior.check:
        return False
    if prior.action in _INACTIVE:
        return action in (Review.REOPEN, Review.REVOKE)
    if prior.action in (Review.REQUEST, Review.DISAGREE):
        return action in (
            Review.REOPEN,
            Review.REVOKE,
            Review.REJECT,
            Review.REQUEST,
            Review.DISAGREE,
        )
    if action == Review.ACCEPT:
        formula = event.claim.formula
        return (
            prior.action in _REVIEWABLE
            and event.acknowledged == event.claim.declarations
            and (
                not event.transcription
                or (formula is not None and event.transcription == formula.reading)
            )
        )
    return True


def _heads(db: sqlite3.Connection) -> _Ledger:
    heads = _Ledger()
    count, total, largest = db.execute("""
        SELECT count(*), coalesce(sum(length(cast(payload AS BLOB))),0),
               coalesce(max(length(cast(payload AS BLOB))),0)
        FROM (SELECT payload FROM knowledge_events LIMIT 32769)
        """).fetchone()
    if count > 32768 or total > 32 * 1024**2 or largest > 256 * 1024:
        raise Refused("Review history exceeds local limits")
    for row in db.execute("SELECT * FROM knowledge_events ORDER BY seq"):
        try:
            event = _read(row)
            if type(event.check) is not dict or type(event.check.get("status")) is not str:
                raise Refused("Invalid check record")
            text(event.actor, 128)
            text(event.reason, 1024)
        except Refused:
            raise
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            raise Refused("Malformed review record") from None
        name = event.claim.key
        prior = heads.get(name)
        if event.previous != (prior.token if prior else "") or event.number != (
            prior.number + 1 if prior else 1
        ):
            raise Refused("Broken review chain")
        if not _transition(prior, event):
            raise Refused("Invalid review transition")
        if event.dependencies != _dependencies(event.claim, heads):
            raise Refused("Broken dependency receipt")
        if event.challenge_digest != heads.alerts.get(name, ""):
            raise Refused("Broken challenge receipt")
        for source in (prior, event):
            if source:
                for link in source.claim.links:
                    if link.relation in CHALLENGES:
                        heads.alerts[link.target] = fingerprint([link.target, event.token])
        heads[name] = event
        heads.events[event.token] = event
        heads.size += len(row["payload"].encode())
    if len(heads) > _MAX_CURRENT:
        raise Refused("Project exceeds the local review limit")
    if dict(db.execute("SELECT subject,token FROM knowledge_heads")) != {
        k: r.token for k, r in heads.items()
    }:
        raise Refused("Incomplete review history")
    return heads


def _evidence(reader: _EvidenceReader, claim: Claim, *actions: Action) -> list[Observation]:
    output = []
    for anchor in claim.anchors:
        observation = reader.read(anchor.observation, *actions)
        anchor.excerpt(observation.region.raw)
        output.append(observation)
    return output


def _incoming(heads: dict[str, Revision]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = defaultdict(dict)
    for k, r in heads.items():
        for link in r.claim.links:
            if link.relation in CHALLENGES:
                result[link.target][k] = r.token
    return result


def _dependencies(claim: Claim, heads: dict[str, Revision]) -> dict[str, str]:
    return {k: heads[k].token if k in heads else "" for k in claim.requires}


def _problems(
    r: Revision, rows: list[Observation], heads: _Ledger, incoming: dict[str, str]
) -> list[str]:
    claim = r.claim
    out = []
    if claim.missing:
        out.append("missing definitions")
    if any(a.against for a in claim.anchors):
        out.append("contrary observation")
    if not any(not a.against for a in claim.anchors):
        out.append("no supporting observation")
    if any(
        "quarantine" in o.region.warnings or o.region.kind == "processing-instruction" for o in rows
    ):
        out.append("unresolved source structure")
    if (claim.formula is not None or claim.kind not in ("evidence", "implementation")) and not any(
        not anchor.against and eligible(row.region)
        for anchor, row in zip(claim.anchors, rows, strict=True)
    ):
        out.append("no substantive supporting span")
    if claim.kind == "identity" and claim.formula is None:
        out.append("identity needs a checked reading")
    if claim.formula is not None and r.check["status"] not in ("consistent", "symbolic"):
        out.append("formula " + r.check["status"])
    if any(heads[k].action not in _INACTIVE for k in incoming):
        out.append("contradiction or replacement pending")
    if any(
        l.relation == "contradicts"
        and (l.target not in heads or heads[l.target].action not in _INACTIVE)
        for l in claim.links
    ):
        out.append("contradiction requires resolution")
    if r.dependencies != _dependencies(claim, heads) or r.challenge_digest != heads.alerts.get(
        claim.key, ""
    ):
        out.append("linked evidence changed")
    if any(k not in heads for k in claim.requires):
        out.append("missing prerequisite")
    if r.action == Review.ACCEPT and r.acknowledged != claim.declarations:
        out.append("assumptions not acknowledged")
    return out


def _permitted(heads: _Ledger, reader: _EvidenceReader, *actions: Action) -> set[str]:
    # Resolve exact historic receipts before looking at the latest heads.
    # Reopening never severs provenance. An explicit correction replaces the reading.
    allowed: set[str] = set()
    seen: dict[tuple, bool] = {}
    for token, r in heads.events.items():
        if r.action not in (Review.PROPOSE, Review.CORRECT) and r.previous not in allowed:
            continue
        if any(t and t not in allowed for t in r.dependencies.values()):
            continue
        if r.claim.anchors not in seen:
            try:
                _evidence(reader, r.claim, *actions)
                seen[r.claim.anchors] = True
            except (KeyError, PermissionError, Refused):
                seen[r.claim.anchors] = False
        if seen[r.claim.anchors]:
            allowed.add(token)
    return allowed


def _visible(heads: _Ledger, reader: _EvidenceReader, *actions: Action) -> dict[str, Entry]:
    """Propagate denial separately from invalidity. No search index is trusted for either."""
    pending: dict[str, list[str]] = {}
    hidden: set[str] = set()
    blocked: set[str] = set()
    dependents: dict[str, list[str]] = defaultdict(list)
    conflicts = _incoming(heads)
    allowed = _permitted(heads, reader, *actions)
    for k, r in heads.items():
        for target in r.claim.requires:
            dependents[target].append(k)
        if r.token not in allowed:
            hidden.add(k)
            continue
        try:
            evidence = _evidence(reader, r.claim, *actions)
        except (KeyError, PermissionError, Refused):
            hidden.add(k)
            continue
        errors = _problems(r, evidence, heads, conflicts.get(k, {}))
        pending[k] = errors
        if errors or r.action != Review.ACCEPT:
            blocked.add(k)
    # A derivative must never restore a withdrawn source through a different permission.
    removed = deque(hidden)
    while removed:
        for item in dependents[removed.popleft()]:
            if item not in hidden:
                hidden.add(item)
                removed.append(item)
    queue = deque(blocked)
    while queue:
        for item in dependents[queue.popleft()]:
            if item in hidden:
                continue
            if "unaccepted prerequisite" not in pending[item]:
                pending[item].append("unaccepted prerequisite")
            if item not in blocked:
                blocked.add(item)
                queue.append(item)
    return {k: Entry(heads[k], tuple(errors)) for k, errors in pending.items() if k not in hidden}


def _append(
    db: sqlite3.Connection,
    claim: Claim,
    before: Revision | None,
    heads: _Ledger,
    action: Review,
    actor: str,
    reason: str,
    check: dict,
    acknowledged: tuple[str, ...],
    transcription: str = "",
) -> Revision:
    number = before.number + 1 if before else 1
    prior = before.token if before else ""
    payload = encode(
        {
            "recorded_ms": timestamp(),
            "claim": asdict(claim),
            "action": action,
            "actor": text(actor, 128),
            "reason": text(reason, 1024),
            "check": check,
            "dependencies": _dependencies(claim, heads),
            "challenge_digest": heads.alerts.get(claim.key, ""),
            "transcription": transcription,
            "acknowledged": acknowledged,
        }
    )
    if (
        len(payload.encode()) > 256 * 1024
        or heads.size + len(payload.encode()) > 32 * 1024**2
        or len(heads.events) >= 32768
    ):
        raise ValueError("Review payload too large")
    token = fingerprint([claim.key, number, prior, payload])
    db.execute(
        "INSERT INTO knowledge_events(subject,number,token,parent,payload) VALUES(?,?,?,?,?)",
        (claim.key, number, token, prior, payload),
    )
    db.execute(
        """INSERT INTO knowledge_heads VALUES(?,?) ON CONFLICT(subject)
        DO UPDATE SET token=excluded.token""",
        (claim.key, token),
    )
    return _read(db.execute("SELECT * FROM knowledge_events WHERE token=?", (token,)).fetchone())


def _sources(db: sqlite3.Connection, claim: Claim) -> set[str]:
    sources = set()
    for anchor in claim.anchors:
        row = db.execute(
            """SELECT d.source FROM regions g JOIN runs r ON g.run=r.id
            JOIN documents d ON d.id=r.document WHERE g.id=?""",
            (anchor.observation,),
        ).fetchone()
        if not row:
            raise Conflict("Original evidence unavailable")
        sources.add(row[0])
    return sources


def _prior(heads: dict[str, Revision], subject: str, expected: str) -> Revision:
    before = heads.get(key(subject))
    if not before or before.token != digest(expected):
        raise Conflict("Refresh and select the exact claim revision")
    return before


class Notebook:
    """One trusted local owner. Reviewer labels document decisions, not authentication."""

    def __init__(self, project: Project):
        self.project = project
        self.library = Library(project)
        project.schema(*_SCHEMA)

    def propose(self, claim: Claim, *, actor: str, reason: str) -> Revision:
        return self._submit(claim, actor, reason, None)

    def correct(self, claim: Claim, expected: str, *, actor: str, reason: str) -> Revision:
        """Always opens a fresh review. A correction cannot inherit an acceptance."""
        digest(expected)
        return self._submit(claim, actor, reason, expected)

    def _submit(self, claim: Claim, actor: str, reason: str, expected: str | None) -> Revision:
        if type(claim) is not Claim:
            raise ValueError("Expected a claim")
        with self.project.db() as db, _EvidenceReader(db) as reader:
            _evidence(reader, claim)
        check = claim.formula.check() if claim.formula else {"status": "unverified"}
        with self.project.db(write=True) as db, _EvidenceReader(db) as reader:
            heads = _heads(db)
            _evidence(reader, claim)
            if claim.links:
                available = _visible(heads, reader)
                if any(
                    link.target in heads and link.target not in available for link in claim.links
                ):
                    raise PermissionError("A linked record is unavailable")
            if expected is None:
                if claim.key in heads or len(heads) >= _MAX_CURRENT:
                    raise Conflict("Choose a new key in a project with capacity")
                before = None
                action = Review.PROPOSE
            else:
                before = _prior(heads, claim.key, expected)
                if not _sources(db, before.claim).intersection(_sources(db, claim)):
                    raise Conflict("Use a new claim for unrelated evidence")
                if claim == before.claim:
                    raise Conflict("A correction requires a revised claim")
                action = Review.CORRECT
            return _append(db, claim, before, heads, action, actor, reason, check, ())

    def review(
        self,
        subject: str,
        expected: str,
        action: Review,
        *,
        actor: str,
        reason: str,
        acknowledge: tuple[str, ...] = (),
        transcription: str = "",
    ) -> Revision:
        action = Review(action)
        if action in (Review.PROPOSE, Review.CORRECT):
            raise ValueError("Supply the complete new claim")
        if type(transcription) is not str or type(acknowledge) is not tuple:
            raise ValueError("Invalid acknowledgement")
        if action != Review.ACCEPT and (acknowledge != () or transcription):
            raise ValueError("Only acceptance records assumptions")
        with self.project.db(write=True) as db, _EvidenceReader(db) as reader:
            heads = _heads(db)
            view = _visible(heads, reader)
            if subject not in view:
                raise PermissionError("Recheck the source and prerequisites")
            before = _prior(heads, subject, expected)
            if before.action in (Review.REQUEST, Review.DISAGREE) and action not in (
                Review.REOPEN,
                Review.REVOKE,
                Review.REJECT,
                Review.REQUEST,
                Review.DISAGREE,
            ):
                raise Conflict("Address outstanding evidence requests first")
            if action == Review.ACCEPT:
                if before.action not in _REVIEWABLE:
                    raise Conflict("Reopen before acceptance")
                if view[subject].blockers:
                    raise Conflict(", ".join(view[subject].blockers))
                formula = before.claim.formula
                if formula is not None:
                    rows = _evidence(reader, before.claim)
                    exact = any(
                        eligible(o.region) and a.excerpt(o.region.raw).strip() == formula.reading
                        for a, o in zip(before.claim.anchors, rows, strict=True)
                    )
                    if (not exact or transcription) and transcription != formula.reading:
                        raise Conflict("Attest the reconstructed reading exactly")
                elif transcription:
                    raise Conflict("No reconstructed reading")
                if acknowledge != before.claim.declarations:
                    raise Conflict("Explicitly acknowledge the complete current assumptions")
            elif before.action in _INACTIVE and action not in (Review.REOPEN, Review.REVOKE):
                raise Conflict("Reopen this decision first")
            return _append(
                db,
                before.claim,
                before,
                heads,
                action,
                actor,
                reason,
                before.check,
                acknowledge,
                transcription,
            )

    def generation(self) -> tuple[int, int]:
        """Compare only within this project, as an addition to current grant checks."""
        with self.project.db() as db:
            return (
                db.execute("SELECT COALESCE(MAX(revision),0) FROM permission").fetchone()[0],
                db.execute("SELECT COALESCE(MAX(seq),0) FROM knowledge_events").fetchone()[0],
            )

    def entries(self, *actions: Action) -> dict[str, Entry]:
        with self.project.db() as db, _EvidenceReader(db) as reader:
            return _visible(_heads(db), reader, *actions)

    def get(self, subject: str) -> Entry:
        return self.entries()[key(subject)]

    def inspect(self, subject: str) -> tuple[Entry, list[Observation]]:
        with self.project.db() as db, _EvidenceReader(db) as reader:
            entry = _visible(_heads(db), reader)[key(subject)]
            return entry, _evidence(reader, entry.claim)

    def history(self, subject: str) -> tuple[Revision, ...]:
        """Return readable history only. Old decisions are never a current verdict."""
        with self.project.db() as db, _EvidenceReader(db) as reader:
            heads = _heads(db)
            visible = _visible(heads, reader)
            if key(subject) not in visible:
                raise KeyError("Unavailable claim")
            allowed = _permitted(heads, reader)
            return tuple(
                r
                for token, r in heads.events.items()
                if token in allowed
                and r.claim.key == subject
                and all(k not in heads or k in visible for k in r.claim.requires)
            )

    def export(
        self, selections: dict[str, str], *, redistribute: bool = False, excerpts: bool = False
    ) -> dict:
        """Require exact tokens for each selected claim. Default output omits quotations."""
        if (
            type(selections) is not dict
            or not 1 <= len(selections) <= 100
            or type(redistribute) is not bool
            or type(excerpts) is not bool
        ):
            raise ValueError("Select 1 to 100 revisions and explicit export options")
        actions = (Action.EXPORT, Action.DISTRIBUTE) if redistribute else (Action.EXPORT,)
        items = []
        with self.project.db() as db, _EvidenceReader(db) as reader:
            heads = _heads(db)
            view = _visible(heads, reader, *actions)
            for subject, expected in sorted(selections.items()):
                if subject not in view or not view[subject].accepted:
                    raise PermissionError(
                        "Only current, accepted, permitted selections can be exported"
                    )
                r = _prior(heads, subject, expected)
                claim = r.claim
                refs = []
                for tag, obs in zip(claim.anchors, _evidence(reader, claim, *actions), strict=True):
                    ref: dict = {
                        "artifact": obs.document.artifact.digest,
                        "observation": obs.id,
                        "engine": obs.engine,
                        "version": obs.version,
                        "revision": obs.document.revision,
                        "locator": obs.region.locator,
                        "page": obs.region.page,
                        "box": obs.region.box,
                        "units": obs.region.units,
                        "span": [tag.start, tag.end or len(obs.region.raw)],
                    }
                    if excerpts:
                        ref["excerpt"] = tag.excerpt(obs.region.raw)
                    refs.append(ref)
                items.append(
                    {
                        "key": subject,
                        "token": r.token,
                        "kind": claim.kind,
                        "statement": claim.statement,
                        "assumptions": claim.declarations,
                        "statement_review": "scripted"
                        if r.actor == "scripted-synthetic-reviewer"
                        else "human",
                        "formula_check": {
                            "scope": "reading versus reference only",
                            "status": r.check["status"],
                            "reading_digest": fingerprint(claim.formula.reading),
                            "reference_digest": fingerprint(claim.formula.reference),
                            "transcription": "attested" if r.transcription else "exact span",
                        }
                        if claim.formula
                        else None,
                        "evidence": refs,
                        "requires": [k for k in claim.requires if k in selections],
                        "other_prerequisites": sum(k not in selections for k in claim.requires),
                    }
                )
        result = {
            "format": "reviewed-claims-v1",
            "redistribution_checked": redistribute,
            "items": items,
        }
        if len(encode(result).encode()) > 4 * 1024**2:
            raise ValueError("Choose fewer claims or omit excerpts")
        # New transaction catches permission expiry or a changed dependency during serialization.
        fresh = self.entries(*actions)
        if any(
            k not in fresh or not fresh[k].accepted or fresh[k].token != t
            for k, t in selections.items()
        ):
            raise PermissionError("An export decision changed")
        return result
