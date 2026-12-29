"""Offline projection of already materialized pages and a synthetic order control.

No SDK imports, HTTP calls or iteration over paginators. Only the optional tests
exercise client request handling, with the transport replaced before use.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..acquisition import queries
from ..acquisition.adapters.metadata import parse
from ..acquisition.adapters.transport import LIMIT
from ..acquisition.contracts import Record
from ..acquisition.jobs import decode_page
from ..acquisition.pipeline import Catalogue
from ..project import encode, fingerprint


@dataclass(frozen=True)
class Page:
    provider: str
    records: tuple[Record, ...]
    next_cursor: str | None = field(repr=False)
    source_checked: bool = False


def _project(provider: str, page: dict, size: int) -> Page:
    # Validate the envelope before touching rows and finish the whole projection
    # before exposing any record. A failed page cannot partly mutate a catalogue.
    cursor = queries.next_cursor(provider, page, size)
    return Page(provider, tuple(parse(provider, page)), cursor)


def _source(provider: str, body: bytes, size: int) -> Page:
    if type(body) is not bytes or not 0 < len(body) <= LIMIT:
        raise ValueError("Expected one bounded provider response")
    return _project(provider, decode_page(body), size)


def _checked(provider: str, page: dict, size: int, source: bytes | None) -> Page:
    projected = _project(provider, page, size)
    if source is None:
        return projected
    if projected != _source(provider, source, size):
        raise ValueError("Client projection differs from the supplied provider page")
    return Page(provider, projected.records, projected.next_cursor, True)


def from_pyalex(response: object, *, size: int, source: bytes | None = None) -> Page:
    """Project an eager Works.get() result with its original page metadata."""
    if not isinstance(response, list) or type(response) is list:
        raise ValueError("Expected a materialized PyAlex result with metadata")
    try:
        meta = vars(response).get("meta")
    except TypeError:
        meta = None
    if type(meta) is not dict:
        raise ValueError("Missing OpenAlex page metadata")
    # Read the eager list storage directly, never a client's iterator override.
    if list.__len__(response) > 100:
        raise ValueError("Invalid provider page size")
    rows = list.copy(response)
    return _checked("openalex", {"meta": meta, "results": rows}, size, source)


def from_habanero(response: object, *, size: int, source: bytes | None = None) -> Page:
    """Project a single Crossref.works result. Refuse batches and paginators."""
    if type(response) is not dict:
        raise ValueError("Expected one materialized Habanero page")
    message = response.get("message")
    if type(message) is not dict or type(message.get("items")) is not list:
        raise ValueError("Expected materialized Crossref rows")
    return _checked("crossref", response, size, source)


# The labels below are authored for this control. No publication was queried.
QUERY = "clockwork orchard yield"
SIZE = 4
_TITLES = {
    1: "Clockwork orchard yield archive",
    2: "Losses in mechanical fruit groves",
    3: "Clockwork orchard maintenance",
    4: "Clockwork orchard yield forecasts",
}
_RELEVANT = {2, 4}
_ORDER = {"openalex": (1, 2, 3, 4), "crossref": (2, 4, 3, 1)}


def _doi(i: int) -> str:
    return f"10.0000/invented.orchard.{i}"


def fixture(provider: str) -> dict:
    """Fresh four-row page. The order is engineered, never a provider ranking claim."""
    if provider not in _ORDER:
        raise ValueError("Unknown provider")
    rows: list[dict] = []
    for i in _ORDER[provider]:
        location = f"https://example.invalid/orchard/{i}"
        if provider == "openalex":
            rows.append(
                {
                    "id": f"W0000000000000000{i}",
                    "doi": "doi:" + _doi(i).upper(),
                    "title": _TITLES[i],
                    "publication_year": 2040 + i,
                    "type": "article",
                    "authorships": [{"author": {"display_name": "Winter Finch"}}],
                    "primary_location": {
                        "landing_page_url": location,
                        "source": {"display_name": "The Invented Orchard"},
                    },
                    "is_retracted": i == 1,
                }
            )
        else:
            rows.append(
                {
                    "DOI": _doi(i),
                    "title": [_TITLES[i], f"Orchard alias {i}"],
                    "issued": {"date-parts": [[2040 + i]]},
                    "type": "journal-article",
                    "container-title": ["The Invented Orchard"],
                    "URL": location,
                    "author": [{"given": "Winter", "family": "Finch"}],
                }
            )
    if provider == "openalex":
        return {
            "meta": {"count": 8, "next_cursor": "made-up+second/=", "timed_out": False},
            "results": rows,
        }
    return {
        "status": "ok",
        "message": {"total-results": 8, "items": rows, "next-cursor": "made-up+second/="},
    }


def _ranking(records: tuple[Record, ...]) -> dict:
    labels = {_doi(i): i for i in _TITLES}
    order = [labels[row.doi] for row in records]
    hits = sum(i in _RELEVANT for i in order[:2])
    rank = next((k for k, i in enumerate(order, 1) if i in _RELEVANT), None)
    return {
        "order": order,
        "precision_at_2": hits / 2,
        "recall_at_2": hits / len(_RELEVANT),
        "first_relevant_rank": rank,
        "flagged_in_top_2": sum(r.retracted for r in records[:2]),
    }


def benchmark() -> dict:
    """Reproduce two synthetic rankings and a separate title-overlap control."""
    catalogue = Catalogue()
    output: dict = {}
    terms = set(QUERY.split())

    def overlap(row: Record) -> int:
        return len(terms.intersection(row.title.casefold().split()))

    for provider in _ORDER:
        raw = fixture(provider)
        page = _source(provider, encode(raw).encode(), SIZE)
        catalogue.ingest(provider, QUERY, raw)
        for row in page.records:
            catalogue.add(row, QUERY)
        by_title = tuple(sorted(page.records, key=overlap, reverse=True))
        output[provider] = {
            "fixture": fingerprint(raw),
            "as_received": _ranking(page.records),
            "title_overlap": _ranking(by_title),
        }
    return {
        "providers": output,
        "relevant": sorted(_RELEVANT),
        "observations_after_replay": len(catalogue.history()),
        "doi_groups": len(catalogue.groups()),
    }
