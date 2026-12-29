"""Fixed, read-only tools with owner-supplied capabilities and live permission checks."""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

from ..acquisition.budgets import PROVIDERS
from ..acquisition.permissions import Action, Permissions
from ..applications import methods
from ..knowledge.notebook import Notebook
from ..knowledge.records import Entry, digest, key
from ..knowledge.search import Index
from ..project import Project, encode

MAX_BYTES = 65_536
DEFAULT = frozenset({"methods", "compute"})
NAMES = DEFAULT | {"search", "job_status", "suggest"}
_METHODS = {m.key: m for m in methods.default_registry().methods}


def _normal_or_zero(value: float) -> bool:
    return math.isfinite(value) and (value == 0 or abs(value) >= sys.float_info.min)


def parse_decimal(token: str) -> float:
    """Reject a JSON literal if converting it would silently change its decimal value."""
    if (
        type(token) is not str
        or not 1 <= len(token) <= 128
        or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", token)
    ):
        raise ValueError("Expected a bounded JSON number")
    value = float(token)
    try:
        # Comparing decimal spellings accepts common inputs such as 0.1. Reject
        # subnormals independently because even short round trips can be misleading.
        if _normal_or_zero(value) and Decimal(token) == Decimal(str(value)):
            return value
    except InvalidOperation:
        pass
    raise ValueError("Number exceeds supported decimal range or precision")


def _object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def _check(value: object) -> None:
    """Check direct SDK input too, before dispatch or recursive serialization."""
    work = [(value, 0)]
    count = 0
    remaining = MAX_BYTES
    while work:
        item, depth = work.pop()
        count += 1
        if count > 2048 or depth > 12:
            raise ValueError("Input too complex")
        if type(item) is dict:
            if len(item) > 64 or any(type(k) is not str or len(k) > 128 for k in item):
                raise ValueError("Invalid object")
            work.extend((v, depth + 1) for v in item.values())
        elif type(item) is list:
            if len(item) > 256:
                raise ValueError("Array too large")
            work.extend((v, depth + 1) for v in item)
        elif type(item) is str:
            remaining -= len(item)
            if remaining < 0:
                raise ValueError("Input too large")
        elif not (
            (type(item) is float and _normal_or_zero(item))
            or (type(item) is int and item.bit_length() <= 63)
            or item is None
            or type(item) is bool
        ):
            raise ValueError("Expected bounded JSON")
    if len(encode(value).encode()) > MAX_BYTES:
        raise ValueError("Input too large")


class InvalidObject(ValueError):
    """The JSON value is well formed but an object was required."""


def decode(body: bytes) -> dict:
    """Accept one bounded UTF-8 object. Duplicate members and non-finite values fail."""
    if type(body) is not bytes or not 0 < len(body) <= MAX_BYTES:
        raise ValueError("Invalid body size")
    try:
        value = json.loads(
            body.decode("utf-8"), object_pairs_hook=_object, parse_float=parse_decimal
        )
    except RecursionError:
        raise ValueError("Input too complex") from None
    if type(value) is not dict:
        raise InvalidObject("Expected JSON object")
    _check(value)
    return value


def _schema(properties: dict, *required: str) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _definitions() -> dict[str, tuple[str, dict]]:
    receipt = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    number = {"type": "number", "minimum": -methods.MAX_AMOUNT, "maximum": methods.MAX_AMOUNT}
    vector = {"type": "array", "items": number, "minItems": 1, "maxItems": methods.MAX_VECTOR}
    values = {
        "type": "object",
        "minProperties": 1,
        "maxProperties": 32,
        "propertyNames": {"pattern": "^[a-z][a-z0-9_]{0,47}$"},
        "additionalProperties": {"oneOf": [number, vector]},
    }
    return {
        "methods": ("List built-in methods and their required inputs.", _schema({})),
        "compute": (
            "Cross-check a built-in numerical method with explicit inputs.",
            _schema(
                {"method": {"type": "string", "enum": sorted(_METHODS)}, "values": values},
                "method",
                "values",
            ),
        ),
        "search": (
            "Find accepted, authorized claim revisions using literal terms.",
            _schema(
                {
                    "query": {"type": "string", "minLength": 1, "maxLength": 256},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "query",
            ),
        ),
        "job_status": (
            "Read saved state and counts for a permitted job.",
            _schema({"job": receipt}, "job"),
        ),
        "suggest": (
            "Preview an offline method suggestion for human review. No action is taken.",
            _schema(
                {
                    "subject": {"type": "string", "pattern": "^[a-z][a-z0-9._-]{0,63}$"},
                    "token": receipt,
                },
                "subject",
                "token",
            ),
        ),
    }


class _Projection(Notebook):
    """Use only Notebook's read paths. Its usual constructor also initializes tables."""

    def __init__(self, project: Project, model: bool):
        self.project = project
        self._actions = (Action.EXPORT, Action.INFER) if model else (Action.EXPORT,)

    def entries(self, *actions: Action) -> dict[str, Entry]:
        # Filter before building an index. Even a non-hit can affect document frequency.
        return super().entries(*actions, *self._actions)


@dataclass(frozen=True)
class ChatAdapter:
    """Offline Chat Completions codec. Only built-in method names cross this boundary."""

    candidates: tuple[str, ...]

    def __post_init__(self):
        if (
            type(self.candidates) is not tuple
            or len(self.candidates) > 3
            or any(type(k) is not str or k not in _METHODS for k in self.candidates)
            or len(set(self.candidates)) != len(self.candidates)
        ):
            raise ValueError("Expected distinct built-in candidates")

    def request(self) -> dict:
        option = {"type": "string", "enum": [*self.candidates, "abstain"]}
        return {
            "model": "offline-example",
            "messages": [
                {
                    "role": "system",
                    "content": "Choose a listed method for human review or abstain.",
                },
                {"role": "user", "content": encode({"ranked_methods": self.candidates})},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "method_suggestion",
                    "strict": True,
                    "schema": _schema({"method": option}, "method"),
                },
            },
        }

    def parse(self, response: bytes) -> str:
        """Return just the enum. Discard all untrusted response metadata."""
        choices = decode(response).get("choices")
        if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
            raise ValueError("Expected one choice")
        choice = choices[0]
        message = choice.get("message")
        if (
            choice.get("finish_reason") != "stop"
            or type(message) is not dict
            or message.get("role") != "assistant"
            or message.keys() - {"role", "content", "refusal"}
            or message.get("refusal") is not None
            or type(message.get("content")) is not str
        ):
            raise ValueError("Incomplete or unexpected assistant message")
        content = decode(message["content"].encode())
        if content.keys() != {"method"} or content["method"] not in (*self.candidates, "abstain"):
            raise ValueError("Unexpected method choice")
        return content["method"]

    def mock(self) -> str:
        """Exercise both halves of the codec without loading a model or contacting a service."""
        ranked = decode(self.request()["messages"][1]["content"].encode())["ranked_methods"]
        content = encode({"method": ranked[0] if ranked else "abstain"})
        message = {"role": "assistant", "content": content}
        return self.parse(
            encode({"choices": [{"finish_reason": "stop", "message": message}]}).encode()
        )


def _search(project: Project, model: bool, query: str, limit: int = 5) -> dict:
    if type(limit) is not int or not 1 <= limit <= 10 or type(query) is not str:
        raise ValueError("Invalid search")
    with Index(_Projection(project, model)) as index:
        hits = index.find(query, limit=limit)
        result = []
        for hit in hits:
            item = {"subject": hit.subject, "token": hit.token}
            if not model:
                item["statement"] = hit.statement
            result.append(item)
        return {"hits": result}


def _suggest(project: Project, subject: str, token: str) -> dict:
    key(subject)
    digest(token)
    book = _Projection(project, True)
    generation = book.generation()

    def current() -> Entry:
        entry = book.entries(Action.INDEX).get(subject)
        if entry is None or not entry.accepted or entry.token != token:
            raise PermissionError("Unavailable")
        return entry

    entry = current()
    matches = methods.explore(entry.claim.statement[:1024].rstrip())
    candidates = tuple(match.method for match in matches[:3])
    if len(matches) > 1 and matches[0].score == matches[1].score:
        candidates = ()
    advice = ChatAdapter(candidates).mock()
    if entry != current() or generation != book.generation():
        raise PermissionError("Changed during review")
    return {"method": advice, "review_required": True, "provider": "offline-mock"}


def _job_view(project: Project, job: str, model: bool) -> tuple[tuple[int, ...], dict]:
    actions = (Action.EXPORT, Action.INFER) if model else (Action.EXPORT,)
    with project.db() as db:
        # An explicit job scope is independent of acquisition permissions.
        disclosure = Permissions.require(db, "job:" + job, *actions)
        row = db.execute(
            "SELECT provider,mode,state,page,received,retry FROM jobs WHERE id=?", (job,)
        ).fetchone()
        if not row or row["provider"] not in PROVIDERS or row["mode"] not in ("live", "offline"):
            raise PermissionError("Unavailable")
        origin = ("provider:" if row["mode"] == "live" else "replay:") + row["provider"]
        grants = Permissions.require(db, origin, Action.DISCOVER, Action.METADATA, Action.STORE)
        counts = {k: row[k] for k in ("page", "received", "retry")}
        if row["state"] not in {"ready", "running", "retry", "held", "cancelled", "done"} or any(
            type(n) is not int or not 0 <= n <= 2**63 - 1 for n in counts.values()
        ):
            raise ValueError("Invalid state")
        return disclosure + grants, {"state": row["state"], **counts}


def _status(project: Project, job: str, model: bool) -> dict:
    snapshot = _job_view(project, job, model)
    if snapshot != _job_view(project, job, model):
        raise PermissionError("Job state changed")
    return snapshot[1]


def _compute(method: str, values: dict) -> dict:
    if type(method) is not str or method not in _METHODS or type(values) is not dict:
        raise ValueError("Unknown method or inputs")
    solution = methods.solve(method, values)
    if solution.method != method or solution.status != "solved":
        raise ValueError("Invalid inputs or cross-check failed")
    descriptor = _METHODS[method]
    return {
        "method": method,
        "value": solution.value,
        "unit": solution.unit,
        "calculations": [asdict(run) for run in solution.calculations],
        "assumptions": list(descriptor.assumptions),
        "limitations": list(descriptor.limitations),
        "input_digest": solution.input_digest,
    }


@dataclass(frozen=True, slots=True)
class Tools:
    """Owner-controlled capabilities. Requests can only narrow access."""

    project: Project | None = None
    allow: frozenset[str] = DEFAULT
    jobs: frozenset[str] = frozenset()

    def __post_init__(self):
        if (
            type(self.allow) is not frozenset
            or not self.allow <= NAMES
            or type(self.jobs) is not frozenset
            or len(self.jobs) > 128
            or (self.allow - DEFAULT and type(self.project) is not Project)
            or (self.jobs and "job_status" not in self.allow)
        ):
            raise ValueError("Invalid tool configuration")
        for job in self.jobs:
            digest(job)

    def list_tools(self) -> list[dict]:
        return [
            {
                "name": name,
                "description": description,
                "inputSchema": schema,
                "annotations": {"readOnlyHint": True, "openWorldHint": False},
            }
            for name, (description, schema) in _definitions().items()
            if name in self.allow
        ]

    def call(self, name: str, arguments: dict) -> dict:
        """Local human-facing calls may return reviewed statements after disclosure checks."""
        return self._run(name, arguments, model=False)

    def call_for_model(self, name: str, arguments: dict) -> dict:
        """Require inference rights and omit all document prose from results."""
        return self._run(name, arguments, model=True)

    def _run(self, name: str, arguments: dict, *, model: bool) -> dict:
        if type(name) is not str or name not in self.allow:
            raise PermissionError("Tool unavailable")
        if type(arguments) is not dict:
            raise ValueError("Expected arguments")
        _check(arguments)
        schema = _definitions()[name][1]
        if not set(schema["required"]) <= arguments.keys() <= schema["properties"].keys():
            raise ValueError("Missing or unexpected argument")
        try:
            if name == "methods":
                return {
                    "methods": [
                        {
                            "method": m.key,
                            "name": m.name,
                            "unit": m.unit,
                            "parameters": [asdict(p) for p in m.parameters],
                        }
                        for m in _METHODS.values()
                    ]
                }
            if name == "compute":
                return _compute(**arguments)
            if self.project is None:
                raise PermissionError("Unavailable")
            if name == "search":
                return _search(self.project, model, **arguments)
            if name == "suggest":
                return _suggest(self.project, **arguments)
            if name == "job_status":
                job = digest(arguments["job"])
                if job not in self.jobs:
                    raise PermissionError("Unavailable")
                return _status(self.project, job, model)
        except PermissionError:
            raise PermissionError("Tool data unavailable") from None
        except (TypeError, ValueError, ArithmeticError):
            raise ValueError("Invalid tool input or data") from None
        raise PermissionError("Unavailable")
