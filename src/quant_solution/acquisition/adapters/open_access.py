"""Offline Unpaywall DOI and Europe PMC search replay. No request is dispatched."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from hashlib import sha256
from urllib.parse import quote, urlencode

from ..contracts import Identifier, Key, Location, MetadataError, Record
from ..jobs import decode_page
from ..queries import _check_cursor, _check_query
from .metadata import _array, _location, _object, _optional, doi, normalize, text
from .transport import LIMIT


@dataclass(frozen=True, slots=True)
class RequestSpec:
    """An offline plan. Continuation state belongs to a single supplied result set."""

    provider: str
    query: str = field(repr=False)
    size: int
    cursor: str = field(repr=False)
    _cursors: frozenset[bytes] = field(default=frozenset(), repr=False)
    _identifiers: frozenset[str] = field(default=frozenset(), repr=False)
    _total: int | None = field(default=None, repr=False)
    _version: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if type(self.size) is not int or not 1 <= self.size <= 100:
            raise MetadataError("Expected a page size from 1 through 100")
        if self.provider == "unpaywall":
            if self.size != 1 or self.cursor != "" or self.query != _doi(self.query):
                raise MetadataError("Expected one normalized Unpaywall DOI")
        elif self.provider == "europepmc":
            _check_query(self.query)
            _check_cursor(self.cursor)
            if "@" in self.query or "://" in self.query:
                raise MetadataError("Use public search terms without contact information or URLs")
            if (self.cursor == "*") != (self._total is None):
                raise MetadataError("Use the continuation from a replayed page")
        else:
            raise MetadataError("Unsupported provider")
        if len(self.path) > 8190:
            raise MetadataError("Request path exceeds the local limit")

    @property
    def method(self) -> str:
        return "GET"

    @property
    def host(self) -> str:
        return "api.unpaywall.org" if self.provider == "unpaywall" else "www.ebi.ac.uk"

    @property
    def required_params(self) -> tuple[str, ...]:
        """Parameter names only. A live Unpaywall request would require a contact."""
        return ("email",) if self.provider == "unpaywall" else ()

    @property
    def path(self) -> str:
        if self.provider == "unpaywall":
            return "/v2/" + quote(self.query, safe="/")
        return "/europepmc/webservices/rest/search?" + urlencode(
            {
                "query": self.query,
                "format": "json",
                "resultType": "core",
                "pageSize": self.size,
                "cursorMark": self.cursor,
            }
        )


@dataclass(frozen=True, slots=True)
class CopyEvidence:
    """Assertions about one stable link. Its license string applies at this scope only."""

    location: Location
    license: str = ""
    host_type: str = ""
    best: bool = False
    embargoed: bool = False
    availability: str = ""
    availability_code: str = ""


@dataclass(frozen=True, slots=True)
class AccessEvidence:
    """Descriptive metadata only. No permission decision is represented or issued."""

    key: Key
    is_open: bool | None
    copies: tuple[CopyEvidence, ...]
    oa_status: str = ""
    license: str = ""
    version_number: str = ""


@dataclass(frozen=True, slots=True)
class Page:
    records: tuple[Record, ...]
    evidence: tuple[AccessEvidence, ...]
    api_version: str
    hit_count: int
    next_request: RequestSpec | None
    byte_count: int
    response_sha256: str


def _doi(value: object) -> str:
    raw = text(value, required=True)
    key = doi(raw)
    if (
        not key
        or not raw.isprintable()
        or any(c in raw for c in "?#@")
        or any(part in ("", ".", "..") for part in key.split("/"))
    ):
        raise MetadataError("Expected a stable DOI")
    return key


def plan_unpaywall(identifier: str) -> RequestSpec:
    return RequestSpec("unpaywall", _doi(identifier), 1, "")


def plan_europepmc(query: str, *, size: int = 20) -> RequestSpec:
    return RequestSpec("europepmc", query, size, "*")


def _year(value: object) -> str:
    if value is None:
        return ""
    if type(value) is int and 1 <= value <= 9999:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,3}", value):
        return value
    raise MetadataError("Expected a publication year")


def _unpaywall_links(row: dict, *, best: bool, embargoed: bool) -> list[CopyEvidence]:
    version = _optional(row.get("version"))
    license_label = _optional(row.get("license"))
    host_type = _optional(row.get("host_type"))
    flag = row.get("is_best", best)
    if type(flag) is not bool or (best and not flag) or (embargoed and flag):
        raise MetadataError("Inconsistent Unpaywall location flag")
    result = []
    urls: set[str] = set()
    for name, kind in (
        ("url_for_landing_page", "landing"),
        ("url_for_pdf", "pdf"),
        ("url", "resource"),
    ):
        url = _optional(row.get(name))
        if not url or (name == "url" and url in urls):
            continue
        urls.add(url)
        stable = _location(Location(url, kind, version), provider_link=True)
        if stable:
            result.append(CopyEvidence(stable, license_label, host_type, flag, embargoed))
    if not urls:
        raise MetadataError("Missing Unpaywall location URL")
    return result


def _unpaywall(spec: RequestSpec, data: dict) -> tuple[Record, AccessEvidence]:
    key = _doi(data.get("doi"))
    if key != spec.query:
        raise MetadataError("Response DOI differs from the planned DOI")
    is_open = data.get("is_oa")
    if type(is_open) is not bool:
        raise MetadataError("Expected a Boolean is_oa")
    current = _array(data.get("oa_locations", []))
    best = data.get("best_oa_location")
    status = _optional(data.get("oa_status"))
    if "best_oa_location" in data and is_open != (best is not None):
        raise MetadataError("Inconsistent best location and access flag")
    if not is_open and current:
        raise MetadataError("A closed DOI reports current open locations")
    if (
        status in {"closed", "hybrid", "green", "bronze", "gold"}
        and (status == "closed") == is_open
    ):
        raise MetadataError("Inconsistent Unpaywall status and access flag")
    if data.get("year") is not None and type(data["year"]) is not int:
        raise MetadataError("Expected an integer publication year")
    copies = []
    if best is not None:
        copies.extend(_unpaywall_links(_object(best), best=True, embargoed=False))
    for row in current:
        copies.extend(_unpaywall_links(_object(row), best=row == best, embargoed=False))
    for row in _array(data.get("oa_locations_embargoed", [])):
        copies.extend(_unpaywall_links(_object(row), best=False, embargoed=True))
    record = normalize(
        Record(
            "unpaywall",
            key,
            _optional(data.get("title")),
            doi=key,
            year=_year(data.get("year")),
            kind=_optional(data.get("genre")),
            journal=_optional(data.get("journal_name")),
            locations=tuple(c.location for c in copies if not c.embargoed),
        )
    )
    return record, AccessEvidence(
        record.key,
        is_open,
        tuple(dict.fromkeys(copies)),
        oa_status=status,
    )


def _nested(row: dict, outer: str, inner: str) -> list:
    if outer not in row:
        return []
    return _array(_object(row[outer]).get(inner, []))


def _epmc_types(row: dict) -> tuple[str, bool]:
    types = {text(t, required=True).strip().lower() for t in _nested(row, "pubTypeList", "pubType")}
    if row["source"] == "PPR":
        types.add("preprint")
    retracted = "retracted publication" in types
    for label, kind in (
        ("retraction of publication", "retraction"),
        ("published erratum", "erratum"),
        ("preprint", "preprint"),
        ("journal article", "journal-article"),
    ):
        if label in types:
            return kind, retracted
    return "", retracted


def _epmc_copy(entry: dict) -> CopyEvidence | None:
    style = _optional(entry.get("documentStyle")).lower()
    kind = {"pdf": "pdf", "html": "html", "doi": "landing", "abs": "abstract"}.get(
        style, "resource"
    )
    code = _optional(entry.get("availabilityCode"))
    availability = _optional(entry.get("availability"))
    url = text(entry.get("url"), required=True)
    loc = _location(Location(url, kind), provider_link=True)
    if loc is None:
        return None
    return CopyEvidence(loc, availability=availability, availability_code=code)


def _epmc_record(row: dict) -> tuple[Record, AccessEvidence]:
    source, value = text(row.get("source")), text(row.get("id"))
    if not re.fullmatch(r"[A-Z]{2,10}", source) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value
    ):
        raise MetadataError("Expected a Europe PMC source and identifier")
    ids = []
    for name, pattern, namespace in (
        ("pmid", r"[1-9][0-9]*", "MED"),
        ("pmcid", r"PMC[1-9][0-9]*", "PMC"),
    ):
        identity = _optional(row.get(name))
        if source == namespace:
            if identity and identity != value:
                raise MetadataError("Europe PMC identifier conflict")
            identity = value
        if identity:
            if not re.fullmatch(pattern, identity):
                raise MetadataError("Invalid publication identifier")
            ids.append(Identifier(name, identity))

    authors = []
    for entry in _nested(row, "authorList", "author"):
        name = _optional(_object(entry).get("fullName")) or _optional(entry.get("collectiveName"))
        if name:
            authors.append(name)
    journal = _object(_object(row.get("journalInfo", {})).get("journal", {}))
    kind, retracted = _epmc_types(row)
    copies = tuple(
        dict.fromkeys(
            copy
            for item in _nested(row, "fullTextUrlList", "fullTextUrl")
            if (copy := _epmc_copy(_object(item))) is not None
        )
    )
    record = normalize(
        Record(
            "europepmc",
            f"{source}:{value}",
            _optional(row.get("title")),
            doi=_doi(row["doi"]) if row.get("doi") is not None else "",
            year=_year(row.get("pubYear")),
            author=authors[0] if authors else "",
            kind=kind,
            journal=_optional(journal.get("title")) or _optional(row.get("journalTitle")),
            identifiers=tuple(ids),
            locations=tuple(c.location for c in copies),
            authors=tuple(authors),
            retracted=retracted,
        )
    )
    flag = row.get("isOpenAccess")
    if flag is not None and flag not in ("Y", "N", "y", "n"):
        raise MetadataError("Expected a Europe PMC access flag")
    version = row.get("versionNumber")
    if version is not None and (
        type(version) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,8}", str(version))
    ):
        raise MetadataError("Invalid version number")
    return record, AccessEvidence(
        record.key,
        None if flag is None else flag in ("Y", "y"),
        copies,
        license=_optional(row.get("license")),
        version_number="" if version is None else str(version),
    )


def _europepmc(
    spec: RequestSpec, data: dict
) -> tuple[tuple[Record, ...], tuple[AccessEvidence, ...], str, int, RequestSpec | None]:
    version = text(data.get("version"), required=True)
    if not re.fullmatch(r"6\.[0-9]{1,3}(?:\.[0-9]{1,3})?", version):
        raise MetadataError("Expected a Europe PMC 6.x search response")
    total = data.get("hitCount")
    if type(total) is not int or not 0 <= total < 2**63:
        raise MetadataError("Invalid search hit count")
    if spec._total is not None and (spec._total != total or spec._version != version):
        raise MetadataError("Result set changed during replay")
    echo = _object(data.get("request"))
    if (
        echo.get("queryString") != spec.query
        or echo.get("cursorMark") != spec.cursor
        or text(echo.get("resultType")).lower() != "core"
        or type(echo.get("pageSize")) is not int
        or echo["pageSize"] != spec.size
        or echo.get("sort", "") not in ("", "score desc")
        or (echo.get("synonym", False) is not False and echo["synonym"] != "false")
    ):
        raise MetadataError("Response does not match the planned search")
    rows = _array(_object(data.get("resultList")).get("result", []))
    if len(rows) > spec.size or len(rows) + len(spec._identifiers) > total:
        raise MetadataError("Result count exceeds the planned page or reported total")

    pairs = tuple(_epmc_record(_object(row)) for row in rows)
    records = tuple(record for record, _ in pairs)
    evidence = tuple(item for _, item in pairs)
    identifiers = spec._identifiers.union(r.identifier for r in records)
    if len(identifiers) != len(spec._identifiers) + len(records):
        raise MetadataError("Duplicate source identifier within the result set")

    cursor = data.get("nextCursorMark")
    if cursor is not None:
        _check_cursor(cursor)
    continuation = None
    if len(identifiers) < total:
        cursors = spec._cursors | {sha256(spec.cursor.encode("ascii")).digest()}
        if not rows or cursor is None or sha256(cursor.encode("ascii")).digest() in cursors:
            raise MetadataError("Incomplete result set or repeated cursor")
        # Never follow a provider-supplied URL. Only the opaque cursor is reused.
        continuation = replace(
            spec,
            cursor=cursor,
            _cursors=cursors,
            _identifiers=identifiers,
            _total=total,
            _version=version,
        )
    return records, evidence, version, total, continuation


def replay(spec: RequestSpec, body: bytes, *, max_bytes: int = LIMIT) -> Page:
    """Validate one supplied UTF-8 JSON body atomically. No queue, storage or transport."""
    if type(spec) is not RequestSpec or type(body) is not bytes:
        raise TypeError("Expected a request specification and JSON bytes")
    if type(max_bytes) is not int or not 1 <= max_bytes <= LIMIT or len(body) > max_bytes:
        raise MetadataError("Invalid or exceeded page byte limit")
    try:
        data = decode_page(body)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise MetadataError("Expected one unambiguous UTF-8 JSON object") from None
    if data.get("error") is not None and data.get("error") is not False:
        raise MetadataError("Provider reported an error")
    if spec.provider == "unpaywall":
        record, item = _unpaywall(spec, data)
        return Page((record,), (item,), "2", 1, None, len(body), sha256(body).hexdigest())
    records, evidence, version, total, continuation = _europepmc(spec, data)
    return Page(
        records, evidence, version, total, continuation, len(body), sha256(body).hexdigest()
    )
