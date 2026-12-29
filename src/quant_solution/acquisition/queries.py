"""Plan plain-text searches locally. Optional syntax tools never issue requests."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlencode


@dataclass(frozen=True, slots=True)
class Request:
    """A single page, with no credentials. Avoid printing user text and cursors."""

    provider: str
    query: str = field(repr=False)
    cursor: str = field(repr=False)
    size: int
    host: str
    path: str = field(repr=False)


def _validate(provider: str, size: int) -> None:
    if type(provider) is not str or provider not in ("crossref", "openalex"):
        raise ValueError("Unknown provider")
    if type(size) is not int or not 1 <= size <= 100:
        raise ValueError("Page size must be an integer from 1 to 100")


def _check_query(query: str) -> None:
    if (
        type(query) is not str
        or not 1 <= len(query) <= 1_500
        or not query.isprintable()
        or not any(c.isalnum() for c in query)
    ):
        raise ValueError("Use 1 to 1,500 printable characters including a letter or digit")


def _check_cursor(cursor: str) -> None:
    if (
        type(cursor) is not str
        or not 1 <= len(cursor) <= 8_190
        or not cursor.isascii()
        or not cursor.isprintable()
        or " " in cursor
    ):
        raise ValueError("Expected an opaque, printable ASCII cursor")


def plan(provider: str, query: str, *, cursor: str = "*", size: int = 20) -> Request:
    """Encode a public search without attempting to convert database syntax."""
    _validate(provider, size)
    _check_query(query)
    _check_cursor(cursor)
    if re.search(
        r'\b(?:AND|OR|NOT|NEAR|ADJ)\b|[(){}\[\]"“”*=|?~^<>@\\]|://|(?:^|\s)[\w.-]+:\S', query
    ):
        raise ValueError("Use plain text without fields, Boolean operators, URLs or wildcards")
    if provider == "openalex":
        host = "api.openalex.org"
        params = {"search": query, "per_page": size, "cursor": cursor}
    else:
        host = "api.crossref.org"
        params = {"query.bibliographic": query, "rows": size, "cursor": cursor}
    path = "/works?" + urlencode(params)
    if len(path) > 8_190:
        raise ValueError("Encoded request exceeds 8,190 bytes")
    return Request(provider, query, cursor, size, host, path)


def next_cursor(provider: str, page: dict, size: int) -> str | None:
    """Read provider-specific pagination metadata, without making a follow-up call."""
    _validate(provider, size)
    if type(page) is not dict:
        raise ValueError("Invalid metadata page")
    if provider == "openalex":
        meta = page.get("meta", {})
        if not isinstance(meta, dict) or meta.get("timed_out", False) is not False:
            raise ValueError("Invalid or incomplete OpenAlex metadata")
        rows, token = page.get("results"), meta.get("next_cursor")
    else:
        message = page.get("message")
        if not isinstance(message, dict) or page.get("status", "ok") != "ok":
            raise ValueError("Invalid Crossref metadata")
        rows, token = message.get("items"), message.get("next-cursor")

    if not isinstance(rows, list) or len(rows) > size:
        raise ValueError("Invalid provider page size")
    if token is None or not rows or (provider == "crossref" and len(rows) < size):
        return None
    _check_cursor(token)
    if token == "*":
        raise ValueError("Cannot resume at the initial cursor")
    return token


def _parse(query: str, syntax: str):
    _check_query(query)
    if type(syntax) is not str or syntax not in ("pubmed", "wos"):
        raise ValueError("Supported query syntaxes are pubmed and wos")
    if query.count("(") > 32 or query.count(")") > 32:
        raise ValueError("Too many groups for the local query linter")

    try:
        from search_query.exception import QuerySyntaxError
        from search_query.registry import LATEST_PARSERS
    except ImportError:
        raise ImportError("Install the queries extra to lint or translate") from None

    # The top-level parse helper prints the original query on errors.
    parser = LATEST_PARSERS[syntax](query, silent=True)
    try:
        tree = parser.parse()
    except QuerySyntaxError:
        tree = None
    except (LookupError, ValueError, AssertionError, RecursionError, NotImplementedError):
        raise ValueError("Unsupported query syntax") from None
    codes = tuple(dict.fromkeys(m["code"] for m in parser.linter.messages))
    if tree is None and not codes:
        raise ValueError("Invalid query syntax")
    return tree, codes


def lint(query: str, *, syntax: str = "pubmed") -> tuple[str, ...]:
    """Return Search Query diagnostic codes, without echoing query text."""
    return _parse(query, syntax)[1]


def translate(query: str, *, source: str = "pubmed", target: str = "wos") -> str:
    """Translate a flat PubMed title search for manual review in Web of Science."""
    if source != "pubmed" or target != "wos":
        raise ValueError("Only PubMed to Web of Science translation is supported")
    _check_query(query)
    # PubMed [tiab] also includes author keywords. TI or AB would silently narrow it.
    parts = re.split(r" (AND|OR) ", query)
    operators = set(parts[1::2])
    terms = []
    for part in parts[::2]:
        match = re.fullmatch(r'("[\w][\w .-]*")\[(?i:ti|title)\]', part)
        if not match:
            raise ValueError("Use quoted PubMed title terms tagged [ti] or [Title]")
        terms.append(match[1])
    if len(operators) > 1 or len(terms) != len(set(terms)):
        raise ValueError("Use distinct title terms joined by a single kind of operator")
    tree, codes = _parse(query, source)
    if codes or tree is None:
        raise ValueError("Resolve source query diagnostics before translation")
    try:
        rendered = tree.translate(target_syntax=target).to_string()
    except (LookupError, ValueError, AssertionError, NotImplementedError):
        raise ValueError("Cannot preserve title query") from None
    expected = terms[0] if not operators else "(" + f" {parts[1]} ".join(terms) + ")"
    if rendered != "TI=" + expected or lint(rendered, syntax=target):
        raise ValueError("Cannot verify equivalent title syntax")
    return rendered
