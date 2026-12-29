"""Local, bounded citation interchange. No path arguments or identifier resolution."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from importlib import import_module
from threading import get_ident

from ..acquisition.adapters import metadata
from ..acquisition.contracts import Record
from .base import Extraction, Refused, Region, Unavailable

_MAX_BYTES = 2_000_000
_MAX_RECORDS = 5_000
_MAX_TEXT = 65_536

# Types with a direct mapping across the supported interchange formats.
_BIB = {
    "article": "article-journal",
    "inproceedings": "paper-conference",
    "conference": "paper-conference",
    "book": "book",
    "inbook": "chapter",
    "incollection": "chapter",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "techreport": "report",
    "unpublished": "manuscript",
    "misc": "document",
    "dataset": "dataset",
    "manual": "document",
    "proceedings": "collection",
}
_RIS = {
    "JOUR": "article-journal",
    "CPAPER": "paper-conference",
    "BOOK": "book",
    "CHAP": "chapter",
    "THES": "thesis",
    "RPRT": "report",
    "MANSCPT": "manuscript",
    "GEN": "document",
    "DATA": "dataset",
    "CONF": "collection",
    "COMP": "software",
    "PAT": "patent",
    "ELEC": "webpage",
    "STAND": "standard",
}
_RIS_OUT = {kind: tag for tag, kind in _RIS.items()}
_RIS.update(EJOUR="article-journal", EBOOK="book", ECHAP="chapter")
_CSL_TYPES = frozenset(_RIS_OUT) | {"article"}
_CSL_FIELDS = {
    key.casefold(): key
    for key in ("id", "type", "DOI", "title", "issued", "author", "container-title")
}


@dataclass(frozen=True)
class _Entry:
    title: str = ""
    doi: str = ""
    year: str = ""
    authors: tuple[str, ...] = ()
    journal: str = ""
    kind: str = ""


def _field(value: str, *, resolver: bool = False) -> str:
    # A value must remain one inert field even when transferred into line-oriented RIS.
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > _MAX_TEXT
        or not value.isprintable()
        or ("://" in value and not resolver)
        or re.search(
            r"""\\|(?:^|[\s(\[="'<])(?:file:|[a-z]:/|(?:~|\.{1,2})?/\S)""", value, re.IGNORECASE
        )
    ):
        raise Refused("Invalid or unsafe citation field")
    return value.strip()


def _get(row: dict, key: str) -> str:
    return _field(row[key]) if key in row else ""


def _doi(value: str) -> str:
    value = _field(value, resolver=True)
    key = metadata.doi(value)
    if not key or "?" in value or "#" in value or "://" in key:
        raise Refused("Expected a DOI without URL parameters")
    return key


def _date(parts: list) -> str:
    if not isinstance(parts, list) or not 1 <= len(parts) <= 3:
        raise Refused("Expected one partial date")
    if any(type(v) not in (str, int) or not re.fullmatch(r"[0-9]{1,4}", str(v)) for v in parts):
        raise Refused("Expected numeric date parts")
    values = [int(value) for value in parts] + [1] * (3 - len(parts))
    return str(date(*values).year)


def _dois(body: str) -> Iterator[tuple[str, _Entry]]:
    for number, line in enumerate(body.split("\n"), 1):
        if line.strip():
            yield f"line:{number}", _Entry(doi=_doi(line))


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Refused("Duplicate JSON key")
    return result


def _no_float(_value: str):
    raise Refused("Expected integral citation numbers")


def _name(person: dict) -> str:
    if not isinstance(person, dict):
        raise Refused("Invalid author")
    keys = ("given", "dropping-particle", "non-dropping-particle", "family", "suffix")
    if "literal" in person:
        if any(key in person for key in keys):
            raise Refused("Ambiguous author name")
        return _field(person["literal"])
    if "family" not in person:
        raise Refused("Expected a family or literal name")
    return _field(" ".join(_get(person, key) for key in keys if key in person))


def _csl(body: str) -> Iterator[tuple[str, _Entry]]:
    rows = json.loads(
        body, object_pairs_hook=_unique, parse_constant=_no_float, parse_float=_no_float
    )
    if not isinstance(rows, list) or len(rows) > _MAX_RECORDS:
        raise Refused("Expected a bounded CSL array")
    seen = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or type(row.get("id")) not in (str, int):
            raise Refused("Expected a CSL item with an ID")
        if any(key != _CSL_FIELDS.get(key.casefold(), key) for key in row):
            raise Refused("Use the CSL spelling for bibliographic fields")
        key = _field(str(row["id"]))
        if key in seen or row.get("type") not in _CSL_TYPES:
            raise Refused("Duplicate ID or unsupported CSL type")
        seen.add(key)
        year = ""
        if "issued" in row:
            issued = row["issued"]
            if not isinstance(issued, dict) or set(issued) != {"date-parts"}:
                raise Refused("Unsupported CSL date")
            parts = issued["date-parts"]
            if not isinstance(parts, list) or len(parts) != 1:
                raise Refused("Expected one issue date")
            year = _date(parts[0])
        people = row.get("author", [])
        if not isinstance(people, list):
            raise Refused("Expected an author list")
        yield (
            f"/{index}",
            _Entry(
                title=_get(row, "title"),
                doi=_doi(row["DOI"]) if "DOI" in row else "",
                year=year,
                authors=tuple(_name(person) for person in people),
                journal=_get(row, "container-title"),
                kind=row["type"],
            ),
        )


def _bibtex(body: str) -> Iterator[tuple[str, _Entry]]:
    import bibtexparser
    from bibtexparser.exceptions import ParsingException
    from bibtexparser.middlewares.enclosing import RemoveEnclosingMiddleware
    from bibtexparser.middlewares.names import split_multiple_persons_names
    from bibtexparser.model import Entry

    if "\\" in body or "^^" in body or re.search(r"@\s*(?:preamble|string)\b", body, re.IGNORECASE):
        raise Refused("TeX commands and macros are unsupported")

    # The splitter can log source fragments on error. Silence only this thread's parse.
    current = get_ident()
    logger = logging.getLogger("bibtexparser.splitter")

    def other_thread(_event: logging.LogRecord) -> bool:
        return get_ident() != current

    logger.addFilter(other_thread)
    try:
        library = bibtexparser.parse_string(body, parse_stack=[RemoveEnclosingMiddleware()])
    except ParsingException:
        raise Refused("Invalid BibTeX input") from None
    finally:
        logger.removeFilter(other_thread)

    offset = 0
    seen = set()
    for block in library.blocks:
        if not isinstance(block, Entry) or not block.raw:
            raise Refused("Unparsed or non-entry BibTeX block")
        start = body.index(block.raw, offset)
        if body[offset:start].strip():
            raise Refused("Unparsed text before entry")
        offset = start + len(block.raw)
        key = _field(block.key).casefold()
        kind = block.entry_type.lower()
        if key in seen or re.search(r"\s", key) or kind not in _BIB:
            raise Refused("Duplicate key or unsupported BibTeX entry")
        seen.add(key)
        fields: dict[str, str] = {}
        for item in block.fields:
            name = item.key.lower()
            if (
                name in fields
                or not re.fullmatch(r"[a-z][a-z0-9_:-]*", name)
                or name in {"file", "files", "attachment", "attachments", "pdf", "filepath"}
                or item.enclosing == "no-enclosing"
            ):
                raise Refused("Unsafe, duplicate or unresolved BibTeX field")
            fields[name] = re.sub(r"[ \t\n]+", " ", item.value).strip()
        people = split_multiple_persons_names(_get(fields, "author"))
        yield (
            f"chars:{start}:{offset}",
            _Entry(
                title=_get(fields, "title"),
                doi=_doi(fields["doi"]) if "doi" in fields else "",
                year=_date([fields["year"]]) if "year" in fields else "",
                authors=tuple(_field(person) for person in people),
                journal=_get(fields, "journal") or _get(fields, "booktitle"),
                kind=_BIB[kind],
            ),
        )
    if body[offset:].strip():
        raise Refused("Unparsed text after entry")


def _ris_date(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]{1,4}(?:/[0-9]{0,2}(?:/[0-9]{0,2}/?)?)?", value):
        raise Refused("Unsupported RIS date")
    parts = value.rstrip("/").split("/")
    _date(parts)
    return tuple(map(int, parts))


def _ris_item(row: dict) -> _Entry:
    def one(*keys: str) -> str:
        values = {_get(row, key) for key in keys if key in row}
        if len(values) > 1:
            raise Refused("Conflicting RIS fields")
        return values.pop() if values else ""

    dates = [_ris_date(_get(row, key)) for key in ("year", "publication_year") if key in row]
    longest = max(dates, key=len, default=())
    if (
        any(longest[: len(parts)] != parts for parts in dates)
        or "first_authors" in row
        and "authors" in row
    ):
        raise Refused("Conflicting RIS years or authors")
    people = row.get("authors", row.get("first_authors", []))
    return _Entry(
        title=one("title", "primary_title"),
        doi=_doi(row["doi"]) if "doi" in row else "",
        year=str(longest[0]) if longest else "",
        authors=tuple(_field(person) for person in people),
        journal=one("journal_name", "alternate_title3", "secondary_title"),
        kind=_RIS[row["type_of_reference"]],
    )


def _ris(body: str) -> Iterator[tuple[str, _Entry]]:
    import rispy

    # Rispy skips text before TY and drops incomplete final entries, so verify framing first.
    lines: list[str] = []
    start = 0
    expected = 1
    numbered = False
    for number, line in enumerate(body.split("\n"), 1):
        if not line.strip() and not lines:
            continue
        if not lines and not numbered and line == f"{expected}.":
            # Rispy's default writer puts the sequence number on its own line.
            numbered = True
            continue
        match = re.fullmatch(r"([A-Z][A-Z0-9])  -(?: (.*))?", line)
        if not match or (match[1] == "TY") != (not lines):
            raise Refused("Expected a complete tagged RIS record")
        if not lines:
            start = number
            numbered = False
        lines.append(line)
        if match[1] == "ER":
            if match[2] and match[2].strip():
                raise Refused("Unexpected content on RIS terminator")
            (row,) = rispy.loads("\n".join(lines), enforce_list_tags=False)
            yield f"lines:{start}-{number}", _ris_item(row)
            lines.clear()
            expected += 1
    if lines or numbered:
        raise Refused("Unterminated RIS record")


def _render(item: _Entry) -> str:
    if not item.title and not item.doi:
        raise Refused("Expected a title or DOI")
    fields = [s for s in (item.title, *item.authors, item.year, item.journal, item.doi) if s]
    if sum(map(len, fields)) + (len(fields) - 1) * 3 > _MAX_TEXT:
        raise Refused("Citation too long")
    return " | ".join(fields)


def extract(data: bytes, kind: str) -> Extraction:
    """Return a whole validated batch or refuse it without echoing input."""
    readers = {"doi": _dois, "csl": _csl, "bibtex": _bibtex, "ris": _ris}
    if type(kind) is not str or kind not in readers:
        raise Refused("Unknown citation format")
    if type(data) is not bytes or not 1 <= len(data) <= _MAX_BYTES:
        raise Refused("Expected a bounded citation file")
    engine = {"bibtex": "bibtexparser", "ris": "rispy"}.get(kind)
    digest = sha256(data).hexdigest()
    try:
        body = data.decode("utf-8-sig").replace("\r\n", "\n")
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]", body):
            raise Refused("Invalid citation control character")
        version = import_module(engine).__version__ if engine else "1"
        regions: list[Region] = []
        records: list[Record] = []
        for locator, item in readers[kind](body):
            if len(records) >= _MAX_RECORDS:
                raise Refused("Too many citations")
            regions.append(Region(_render(item), locator, kind="citation"))
            record = Record(
                provider=f"local-{kind}",
                identifier=f"{digest}:{locator}",
                title=item.title,
                doi=item.doi,
                year=item.year,
                journal=item.journal,
                author=item.authors[0] if item.authors else "",
                authors=item.authors,
                kind="" if not item.title and item.kind == "document" else item.kind,
            )
            records.append(metadata.normalize(record))
        if not records:
            raise Refused("No citations found")
        return Extraction(
            engine or f"local-{kind}",
            version,
            tuple(regions),
            warnings=("bibliographic-projection",),
            records=tuple(records),
        )
    except ImportError:
        raise Unavailable("Install the bibliography extra") from None
    except Refused:
        raise
    except (TypeError, ValueError, LookupError, RecursionError, OverflowError, AttributeError):
        # Discard parser errors that might include source content.
        pass
    raise Refused("Invalid bibliography")


def _project(record: Record) -> _Entry:
    row = metadata.normalize(record)
    names = row.authors or ((row.author,) if row.author else ())
    if names and row.author and names[0] != row.author:
        raise Refused("Conflicting primary author")
    kind = {"journal-article": "article-journal", "": "document"}.get(row.kind, row.kind)
    if kind not in _CSL_TYPES or row.retracted:
        raise Refused("Unsupported type or retracted citation")
    result = _Entry(
        title=_field(row.title) if row.title else "",
        doi=_doi(record.doi) if record.doi else "",
        year=_date([row.year]) if row.year else "",
        authors=tuple(_field(name) for name in names),
        journal=_field(row.journal) if row.journal else "",
        kind=kind,
    )
    _render(result)
    return result


def _dump(records: Iterable[Record], *, ris: bool) -> bytes:
    output = bytearray()
    if ris:
        try:
            import rispy
        except ImportError:
            raise Unavailable("Install the bibliography extra") from None

        class Writer(rispy.RisWriter):
            def set_header(self, count):
                return ""  # Keep only standard tagged lines.

    try:
        for number, record in enumerate(records, 1):
            if number > _MAX_RECORDS:
                raise Refused("Too many citations")
            item = _project(record)
            if ris:
                tag = "JOUR" if item.kind == "article" else _RIS_OUT[item.kind]
                row: dict[str, object] = {
                    "type_of_reference": tag,
                    "title": item.title,
                    "authors": list(item.authors),
                    "year": item.year,
                    "journal_name": item.journal,
                    "doi": item.doi,
                }
                payload = rispy.dumps([{k: v for k, v in row.items() if v}], implementation=Writer)
            else:
                row = {
                    "type": item.kind,
                    "id": f"item-{number}",
                    "title": item.title,
                    "author": [{"literal": name} for name in item.authors],
                    "container-title": item.journal,
                    "DOI": item.doi,
                    "issued": {"date-parts": [[int(item.year)]]} if item.year else None,
                }
                payload = json.dumps({k: v for k, v in row.items() if v}, ensure_ascii=False)
                output.extend(b"," if number > 1 else b"[")
            output.extend(payload.encode())
            if len(output) + int(not ris) > _MAX_BYTES:
                raise Refused("Export exceeds byte limit")
        if not output:
            raise Refused("No citations to export")
        return bytes(output) if ris else bytes(output) + b"]"
    except Refused:
        raise
    except (TypeError, ValueError, AttributeError, OverflowError):
        pass
    raise Refused("Invalid citation for export")


def dump_csl(records: Iterable[Record]) -> bytes:
    """Export only supported bibliographic fields with fresh item IDs."""
    return _dump(records, ris=False)


def dump_ris(records: Iterable[Record]) -> bytes:
    """Export only supported bibliographic fields as UTF-8 tagged lines."""
    return _dump(records, ris=True)
