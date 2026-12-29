"""A local command surface for the project owner. Documents never supply command options."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict

from ..acquisition.budgets import PROVIDERS
from ..acquisition.jobs import Queue
from ..acquisition.permissions import Action, Decision, Permissions, Ruling
from ..applications import experiments, methods
from ..documents.base import Refused, Unavailable
from ..documents.engines import FORMATS
from ..documents.library import Library, Observation, component_scope, local_file, scope
from ..integrations.tools import parse_decimal
from ..knowledge.gaps import Limits, Objective, investigate
from ..knowledge.graph import Graph
from ..knowledge.notebook import Conflict, Notebook
from ..knowledge.records import (
    DEPENDENCIES,
    RELATIONS,
    Anchor,
    Claim,
    Entry,
    Formula,
    Link,
    Review,
    Revision,
    digest,
    key,
)
from ..knowledge.search import Index
from ..project import Project

_ACTIONS = (Action.STORE, Action.EXTRACT, Action.INDEX, Action.EXPORT, Action.DISTRIBUTE)
_DECISIONS = [v.value for v in Review if v not in (Review.PROPOSE, Review.CORRECT)]
_DEFAULT = "Use --help for the command syntax."


class _Help(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        super().__init__(allow_abbrev=False, **kwargs)

    def error(self, message):
        # argparse embeds rejected arguments, including file names, in its normal diagnostics.
        raise ValueError("Invalid command")

    def exit(self, status=0, message=None):
        if status:
            raise ValueError("Invalid command")
        raise _Help


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="quant-solution",
        description="Review local evidence or run built-in numerical checks. No network requests.",
        epilog="Start with quant-solution --project ./study init. Only methods, solve and benchmark work without a project.",
    )
    parser.add_argument(
        "--project", metavar="DIR", help="trusted local directory, before the command"
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, description: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=description, description=description)

    def audit(p):
        p.add_argument("--actor", required=True, help="local reviewer label")
        p.add_argument("--reason", required=True, help="decision note, never a credential")

    def many(p, name, metavar, help_text=""):
        p.add_argument(
            "--" + name,
            action="append",
            default=[],
            metavar=metavar,
            help=help_text or "repeat as needed",
        )

    def page(p):
        p.add_argument("--offset", type=int, default=0)
        p.add_argument("--limit", type=int, default=25, help="1 to 100 rows, default 25")

    command("init", "Initialize or verify a project without granting permissions.")
    for name, description in (
        ("permission", "Record one owner ruling for a source and an action."),
        ("permissions", "Show current local rulings without private notes."),
    ):
        p = command(name, description)
        p.add_argument("source", help="short lowercase source key")
        p.add_argument(
            "--component", metavar="DOCUMENT:PART", help="scope this to an exact component"
        )
        if name == "permission":
            p.add_argument("action", choices=[a.value for a in _ACTIONS])
            p.add_argument("decision", choices=[d.value for d in Decision])
            p.add_argument("--reason", required=True)
            p.add_argument("--evidence", required=True, help="nonsecret evidence note or reference")
            p.add_argument("--expires-ms", type=int, help="future UTC epoch milliseconds")

    p = command("import", "Store an authorized local file as a versioned document.")
    p.add_argument("source")
    p.add_argument("file")
    p.add_argument(
        "--kind", choices=sorted(set(FORMATS.values())), help="defaults to the file extension"
    )
    p = command("document", "Look up the current document receipt for a source.")
    p.add_argument("source")
    p = command("extract", "Extract one exact document revision using a local worker.")
    p.add_argument("document")
    p.add_argument(
        "--engine",
        default="auto",
        choices=("auto", "native", "pypdf", "pdfplumber", "tesserocr", "rapidocr"),
    )
    p.add_argument("--page", type=int, help="one-based page for visual extraction")
    p.add_argument("--tessdata", metavar="DIR", help="existing local language data for tesserocr")
    p.add_argument(
        "--box",
        nargs=4,
        type=float,
        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
        help="visual crop in page units",
    )
    p.add_argument(
        "--segmentation",
        choices=("auto", "line", "block", "sparse"),
        default="auto",
        help="tesserocr layout",
    )
    p = command("runs", "Find the current document and its authorized extraction runs.")
    p.add_argument("source")
    page(p)
    p = command("observations", "List locations and identifiers from one extraction.")
    p.add_argument("run")
    page(p)
    p = command(
        "evidence", "Inspect a location. Add --text to display its untrusted original text."
    )
    p.add_argument("observation")
    p.add_argument("--text", action="store_true")

    for name, description in (
        ("claim", "Propose a typed claim with one or more evidence spans."),
        ("correct", "Submit a full replacement for fresh review, including all spans and links."),
    ):
        p = command(name, description)
        p.add_argument("subject")
        if name == "correct":
            p.add_argument("token", help="current revision token")
        p.add_argument("--kind", required=True, help="lowercase type, e.g. definition or identity")
        p.add_argument("--statement", required=True)
        many(
            p,
            "anchor",
            "ID[:START:END]",
            "supporting observation, optional half-open character span",
        )
        many(p, "against", "ID[:START:END]", "contrary observation")
        many(p, "link", "RELATION=KEY", "typed link, e.g. requires=base")
        many(p, "assume", "TEXT")
        many(p, "missing", "TEXT")
        many(p, "alias", "TEXT")
        p.add_argument("--reading", help="formula as read, paired with --reference")
        p.add_argument("--reference", help="comparison expression")
        many(p, "domain", "NAME=DOMAIN")
        many(p, "unit", "NAME=UNIT")
        audit(p)
    p = command("review", "Record a decision about an exact claim revision.")
    p.add_argument("subject")
    p.add_argument("token")
    p.add_argument("decision", choices=_DECISIONS)
    many(p, "ack", "DECLARATION", "acknowledge each declaration in order when accepting")
    p.add_argument("--transcription", default="", help="attest an exact reconstructed reading")
    audit(p)
    p = command("inspect", "Read one current claim, its blockers and its evidence references.")
    p.add_argument("subject")
    p.add_argument("--history", action="store_true", help="include readable revision receipts")
    p = command("queue", "List claims that need human review.")
    page(p)
    p = command("search", "Find accepted claims by literal terms.")
    p.add_argument("query")
    many(p, "require", "WORD", "require this indexed word, repeat to require all")
    many(p, "exclude", "WORD", "omit claims with this indexed word, repeat to exclude any")
    p.add_argument("--kind", default="")
    p.add_argument("--limit", type=int, default=10)
    p = command("graph", "Walk authorized dependencies or list cycles with --cycles.")
    start = p.add_mutually_exclusive_group(required=True)
    start.add_argument("subject", nargs="?")
    start.add_argument("--cycles", action="store_true")
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--reverse", action="store_true")
    many(p, "relation", "TYPE", "restrict links to these types instead of the dependency set")
    p = command("gaps", "Investigate explicit goals and missing requirements offline.")
    p.add_argument("question")
    many(p, "target", "KEY", "claim required for the answer")
    many(p, "variable", "KEY")
    many(p, "input", "NAME=VALUE")
    many(p, "assume", "TEXT")
    p.add_argument("--depth", type=int, default=4)
    p.add_argument("--requests", type=int, default=16, help="maximum local inspections")

    p = command("jobs", "Manage existing job receipts without dispatching any request.")
    jobs = p.add_subparsers(dest="operation", required=True)
    page(jobs.add_parser("list", help="list saved job IDs"))
    for operation, description in (
        ("status", "read state and any reserved attempt number"),
        ("cancel", "mark ready, retrying, held or running work cancelled"),
        ("resume", "make a held or cancelled job ready after settlement"),
        ("recover", "mark a stopped worker's outstanding reservation uncertain and charged"),
    ):
        j = jobs.add_parser(operation, help=description, description=description)
        j.add_argument("job")
        if operation == "recover":
            j.add_argument("attempt", type=int)
            j.add_argument(
                "--worker-stopped",
                action="store_true",
                required=True,
                help="confirm that the worker has stopped",
            )
            j.add_argument(
                "--retry", action="store_true", help="permit a future retry, otherwise hold"
            )
    p = command("export", "Export only selected, accepted and explicitly permitted revisions.")
    p.add_argument("selection", metavar="KEY=TOKEN", nargs="+")
    p.add_argument("--excerpts", action="store_true", help="include only the selected anchor spans")
    p.add_argument(
        "--redistribute", action="store_true", help="also require redistribution permission"
    )

    p = command("methods", "List built-in methods or inspect the inputs and units of one.")
    p.add_argument("method", nargs="?")
    p = command("solve", "Cross-check a built-in method. No expressions or plugins.")
    p.add_argument("method", help="exact built-in key from methods")
    many(p, "value", "NAME=NUMBER", "repeat for each parameter, using JSON arrays for vectors")
    p = command("benchmark", "Run the deterministic synthetic review benchmark.")
    p.add_argument("--details", action="store_true", help="include individual synthetic cases")
    return parser


def _page(args: argparse.Namespace, items: list) -> dict:
    if not 1 <= args.limit <= 100 or args.offset < 0:
        raise ValueError("Invalid list window")
    end = args.offset + args.limit
    return {"items": items[args.offset : end], "next_offset": end if end < len(items) else None}


def _pairs(items: list[str]) -> tuple[tuple[str, str], ...]:
    pairs = []
    for item in items:
        name, _, value = item.partition("=")
        if not name or not value:
            raise ValueError("Expected name=value")
        pairs.append((name, value))
    return tuple(pairs)


def _unique(items: list[str]) -> dict[str, str]:
    pairs = _pairs(items)
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Repeated name")
    return dict(pairs)


def _numerical(args: argparse.Namespace) -> dict:
    if args.command == "benchmark":
        report = experiments.benchmark()
        if not args.details:
            report.pop("cases", None)
        return report
    available = {m.key: m for m in methods.default_registry().methods}
    if not args.method and args.command == "methods":
        return {
            "methods": [{"key": m.key, "name": m.name, "unit": m.unit} for m in available.values()]
        }
    if args.method not in available:
        raise ValueError("Choose a built-in method")
    method = available[args.method]
    if args.command == "methods":
        return asdict(method)
    inputs = _unique(args.value)
    if inputs.keys() - {p.name for p in method.parameters}:
        raise ValueError("Unknown parameter")
    values = {name: json.loads(value, parse_float=parse_decimal) for name, value in inputs.items()}
    return asdict(methods.solve(method.key, values))


def _ruling(row: Ruling) -> dict:
    return {
        "revision": row.revision,
        "action": row.action,
        "status": row.status,
        "expires_ms": row.expires_ms,
    }


def _permissions(project: Project, args: argparse.Namespace) -> dict:
    ledger = Permissions(project)
    subject = scope(key(args.source))
    if args.component is not None:
        doc, _, part = args.component.partition(":")
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", part):
            raise ValueError("Invalid component")
        if Library(project).current(args.source).id != digest(doc):
            raise Conflict("Stale document")
        subject = component_scope(doc, part)
    if args.command == "permissions":
        return {"rulings": [_ruling(ledger.check(subject, a)) for a in _ACTIONS]}
    return _ruling(
        ledger.decide(
            subject,
            Action(args.action),
            Decision(args.decision),
            reason=args.reason,
            evidence=args.evidence,
            expires_ms=args.expires_ms,
        )
    )


def _location(obs: Observation) -> dict:
    region = obs.region
    return {
        "observation": obs.id,
        "document": obs.document.id,
        "run": obs.run,
        "revision": obs.document.revision,
        "artifact": obs.document.artifact.digest,
        "engine": obs.engine,
        "version": obs.version,
        "kind": region.kind,
        "locator": region.locator,
        "page": region.page,
        "box": region.box,
        "units": region.units,
        "warnings": region.warnings,
        "confidence": region.confidence,
        "component": region.component,
        "characters": len(region.raw),
        "status": obs.status,
    }


def _documents(lib: Library, args: argparse.Namespace) -> dict:
    if args.command in ("import", "document"):
        source = key(args.source)
        doc = (
            lib.current(source)
            if args.command == "document"
            else lib.import_file(source, args.file, kind=args.kind)
        )
        return {
            "document": doc.id,
            "revision": doc.revision,
            "kind": doc.kind,
            "artifact": doc.artifact.digest,
            "bytes": doc.artifact.size,
        }
    if args.command == "extract":
        run = lib.extract(
            digest(args.document),
            engine=args.engine,
            page=args.page,
            tessdata=args.tessdata,
            box=tuple(args.box) if args.box else None,
            segmentation=args.segmentation,
        )
        return {
            "run": run.id,
            "document": run.document,
            "engine": run.engine,
            "version": run.version,
            "warnings": run.warnings,
            "pending": run.pending,
        }
    if args.command == "runs":
        history = lib.runs(key(args.source))
        return _page(
            args,
            [
                {
                    "run": r.id,
                    "document": r.document,
                    "engine": r.engine,
                    "version": r.version,
                    "warnings": r.warnings,
                    "pending": r.pending,
                }
                for r in history
            ],
        )
    if args.command == "observations":
        window = _page(args, lib.observations(digest(args.run)))
        window["items"] = [_location(obs) for obs in window["items"]]
        return window
    observation = lib.get(digest(args.observation))
    location = _location(observation)
    if args.text:
        location["untrusted_text"] = observation.region.raw
    return location


def _anchor(spec: str, against: bool) -> Anchor:
    parts = spec.split(":")
    if len(parts) == 1:
        return Anchor(spec, against=against)
    if len(parts) != 3 or any(not re.fullmatch("[0-9]{1,5}", p) for p in parts[1:]):
        raise ValueError("Expected observation:start:end")
    return Anchor(parts[0], int(parts[1]), int(parts[2]), against)


def _claim(args: argparse.Namespace) -> Claim:
    formula = None
    if args.reading is not None or args.reference is not None or args.domain or args.unit:
        formula = Formula(args.reading, args.reference, _pairs(args.domain), _pairs(args.unit))
    anchors = tuple(_anchor(a, False) for a in args.anchor) + tuple(
        _anchor(a, True) for a in args.against
    )
    return Claim(
        args.subject,
        args.kind,
        args.statement,
        anchors,
        links=tuple(Link(name, value) for name, value in _pairs(args.link)),
        assumptions=tuple(args.assume),
        missing=tuple(args.missing),
        aliases=tuple(args.alias),
        formula=formula,
    )


def _receipt(rev: Revision) -> dict:
    return {
        "subject": rev.claim.key,
        "token": rev.token,
        "number": rev.number,
        "action": rev.action,
        "formula_check": rev.check["status"],
    }


def _entry(item: Entry) -> dict:
    return {
        **_receipt(item.revision),
        "kind": item.claim.kind,
        "status": item.status,
        "blockers": item.blockers,
    }


def _knowledge(book: Notebook, args: argparse.Namespace) -> dict:
    command = args.command
    if command == "claim":
        return _receipt(book.propose(_claim(args), actor=args.actor, reason=args.reason))
    if command == "correct":
        return _receipt(
            book.correct(_claim(args), args.token, actor=args.actor, reason=args.reason)
        )
    if command == "review":
        return _receipt(
            book.review(
                key(args.subject),
                digest(args.token),
                Review(args.decision),
                actor=args.actor,
                reason=args.reason,
                acknowledge=tuple(args.ack),
                transcription=args.transcription,
            )
        )
    if command == "inspect":
        result: dict = {}
        if args.history:
            result["history"] = [_receipt(r) for r in book.history(args.subject)]
        entry = book.get(args.subject)
        result.update(
            _entry(entry), claim=asdict(entry.claim), declarations=entry.claim.declarations
        )
        return result
    if command == "queue":
        entries = book.entries()
        return _page(
            args,
            [
                _entry(e)
                for _, e in sorted(entries.items())
                if e.status not in {"accepted", "rejected", "revoked"}
            ],
        )
    if command == "search":
        with Index(book) as index:
            hits = index.find(
                args.query,
                kind=args.kind,
                limit=args.limit,
                required=tuple(args.require),
                excluded=tuple(args.exclude),
            )
            return {"hits": [asdict(hit) for hit in hits]}
    if command == "graph":
        graph = Graph(book)
        if args.cycles:
            if args.relation or args.reverse or args.depth != 3 or args.limit != 100:
                raise ValueError("Cycle lookup takes no walk options")
            return {"cycles": graph.cycles()}
        relations = frozenset(args.relation) or DEPENDENCIES
        if not relations <= RELATIONS:
            raise ValueError("Invalid relationship")
        return asdict(
            graph.walk(
                args.subject,
                depth=args.depth,
                limit=args.limit,
                reverse=args.reverse,
                relations=relations,
            )
        )
    if command == "gaps":
        goal = Objective(
            args.question,
            tuple(args.target),
            tuple(args.variable),
            _pairs(args.input),
            tuple(args.assume),
        )
        report = investigate(book, goal, Limits(depth=args.depth, requests=args.requests))
        summary = asdict(report)
        # Do not echo the question, supplied values or assumptions as an input log.
        summary.pop("objective")
        summary.pop("topics")
        return {**summary, "withheld": report.withheld}
    if command == "export":
        selection = {key(k): digest(t) for k, t in _unique(args.selection).items()}
        return book.export(selection, redistribute=args.redistribute, excerpts=args.excerpts)
    raise ValueError("Unknown command")


def _jobs(queue: Queue, args: argparse.Namespace) -> dict:
    if args.operation == "list":
        return _page(args, [digest(job) for job in queue.jobs()])
    job = digest(args.job)
    if args.operation == "cancel":
        queue.cancel(job)
    elif args.operation == "recover":
        queue.resolve(job, args.attempt, retry=args.retry)
    elif args.operation == "resume":
        queue.resume(job)
    row = queue.status(job)
    if (
        row["provider"] not in PROVIDERS
        or row["mode"] not in ("offline", "live")
        or row["state"]
        not in {
            "ready",
            "running",
            "cancelled",
            "retry",
            "held",
            "done",
            "busy",
            "exhausted",
        }
    ):
        raise Refused("Unknown job")
    counts = {name: int(row[name]) for name in ("page", "received", "retry", "ready_ms")}
    reserved = [int(r["id"]) for r in queue.audit(job) if r["outcome"] == "reserved"]
    return {
        "job": job,
        "provider": row["provider"],
        "mode": row["mode"],
        "state": row["state"],
        "outstanding": reserved,
        **counts,
    }


def _dispatch(args: argparse.Namespace) -> dict:
    command = args.command
    if command in ("methods", "solve", "benchmark"):
        return _numerical(args)
    if not args.project:
        raise ValueError("Select a local project")
    project = Project(local_file(args.project), create=command == "init")
    if command == "init":
        return {"project": "ready"}
    if command in ("permissions", "permission"):
        return _permissions(project, args)
    if command in ("import", "document", "extract", "runs", "observations", "evidence"):
        return _documents(Library(project), args)
    if command == "jobs":
        # Inspecting an empty queue must not select request budgets for the owner.
        with project.db() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='jobs'"
            ).fetchone():
                if args.operation == "list":
                    return _page(args, [])
                raise KeyError("Unknown job")
        return _jobs(Queue(project), args)
    return _knowledge(Notebook(project), args)


def _encode(obj: dict) -> str:
    # Escape control characters, bidi controls and terminal sequences in untrusted records.
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )


def _failure(status: int, error: str, hint: str) -> int:
    print(_encode({"ok": False, "error": error, "hint": hint}), file=sys.stderr)
    return status


def main(argv: Sequence[str] | None = None) -> int:
    """Process one command. Only explicit help output is plain text."""
    try:
        tokens = list(sys.argv[1:] if argv is None else argv)
        if (
            len(tokens) > 512
            or any(type(t) is not str for t in tokens)
            or sum(map(len, tokens)) > 65536
        ):
            raise ValueError("Oversize invocation")
        if sum(t.partition("=")[0] == "--project" for t in tokens) > 1:
            raise ValueError("Choose one project")
        args = _parser().parse_args(tokens)
        result = _encode({"ok": True, "result": _dispatch(args)})
        if len(result) > 8 * 1024 * 1024:
            return _failure(4, "response_too_large", "Request fewer records or omit excerpts.")
        print(result)
        return 0
    except _Help:
        return 0
    except Conflict:
        return _failure(
            4, "review_conflict", "Refresh the revision, evidence and review requirements."
        )
    except (KeyError, PermissionError, FileNotFoundError):
        return _failure(
            3, "unavailable", "Check the local project, current permissions and exact identifiers."
        )
    except Refused:
        return _failure(4, "refused", "Check the file, format, integrity and resource limits.")
    except Unavailable:
        return _failure(4, "engine_unavailable", "Choose an installed local extraction engine.")
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _failure(2, "invalid_request", _DEFAULT)
    except RuntimeError:
        return _failure(4, "state_conflict", "Check the current state before retrying.")
    except Exception:  # noqa: BLE001 - never put external exception details on the terminal
        return _failure(5, "operation_failed", "Check the local project and system resources.")
