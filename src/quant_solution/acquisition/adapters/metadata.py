"""Strict projection of OpenAlex and Crossref metadata, with no network access."""

import re
from dataclasses import replace
from datetime import date
from urllib.parse import urlsplit

from ..contracts import Identifier, Location, MetadataError, Record, Relation


def text(value, *, required=False) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 65536
        or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value)
        or (required and not value.strip())
    ):
        raise MetadataError("Expected valid metadata text")
    return value


def _optional(value):
    return "" if value is None else text(value)


def _object(value):
    if not isinstance(value, dict):
        raise MetadataError("Expected a metadata object")
    return value


def _array(value):
    if not isinstance(value, list):
        raise MetadataError("Expected a metadata array")
    return value


def _strings(row, key):
    return tuple(text(v) for v in _array(row.get(key, [])))


def doi(value) -> str:
    """Return the normalized DOI, or an empty string for absent or malformed text."""
    value = _optional(value).strip().lower()
    if re.match(r"^https?://(?:dx\.)?doi\.org/", value):
        value = urlsplit(value).path[1:]
    else:
        value = re.sub(r"^doi:\s*", "", value)
    return value if re.fullmatch(r"10\.[0-9]{4,9}/[^\s\\]+", value) else ""


def _openalex_id(value):
    match = re.fullmatch(r"(?:https?://openalex\.org/)?(W[0-9]+)", text(value), re.IGNORECASE)
    if not match:
        raise MetadataError("Expected an OpenAlex work ID")
    return match[1].upper()


def _check_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.username is None
            and not re.search(r"[\s\\]", url)
            and parts.port != 0
        )
    except ValueError:
        valid = False
    if not valid:
        raise MetadataError("Expected an HTTP(S) metadata location without credentials")


def _identifier(item):
    scheme = text(item.scheme, required=True).lower()
    value = text(item.value, required=True)
    if scheme == "doi":
        value = text(doi(value), required=True)
    elif scheme == "openalex":
        value = _openalex_id(value)
    elif re.match(r"^https?://", value, re.IGNORECASE):
        _check_url(value)
        if "?" in value or "#" in value:
            raise MetadataError("Use a stable identifier without query or fragment")
    return Identifier(scheme, value)


def _location(item, *, provider_link):
    url = text(item.url, required=True)
    _check_url(url)
    location = Location(url, text(item.kind, required=True), text(item.version), doi(item.doi))
    if "?" in url or "#" in url:
        # Removing a signed parameter can silently change the resource being described.
        if provider_link:
            return None
        raise MetadataError("Use a stable location without query or fragment")
    return location


def normalize(record: Record) -> Record:
    """Validate direct imports and restored snapshots as well as provider records."""
    if not isinstance(record, Record):
        raise MetadataError("Expected a Record")
    text(record.provider, required=True)
    text(record.identifier, required=True)
    for field in (record.title, record.author, record.kind, record.journal, record.doi):
        text(field)
    if text(record.year) and not re.fullmatch(r"[0-9]{1,4}", record.year):
        raise MetadataError("Expected a numeric year")
    if type(record.retracted) is not bool:
        raise MetadataError("Expected a Boolean retraction flag")
    for items, expected in (
        (record.identifiers, Identifier),
        (record.locations, Location),
        (record.relations, Relation),
        (record.authors, str),
        (record.alternate_titles, str),
    ):
        if not isinstance(items, tuple) or any(not isinstance(i, expected) for i in items):
            raise MetadataError("Expected immutable record fields")
    for value in record.authors + record.alternate_titles:
        text(value)
    identifiers = tuple(_identifier(i) for i in record.identifiers)
    key = doi(record.doi)
    if record.provider == "openalex":
        _openalex_id(record.identifier)
    elif record.provider == "crossref":
        if not key or key != doi(record.identifier):
            raise MetadataError("Crossref requires a matching DOI")
        record = replace(record, identifier=key)
    else:
        if record.doi and not key:
            raise MetadataError("Invalid DOI")
        if re.match(r"^https?://", record.identifier, re.IGNORECASE):
            _identifier(Identifier("uri", record.identifier))
    relations = []
    for relation in record.relations:
        if not isinstance(relation.target, Identifier):
            raise MetadataError("Expected a relation target")
        relations.append(
            Relation(text(relation.kind, required=True).lower(), _identifier(relation.target))
        )
    provider_link = record.provider in ("crossref", "openalex")
    checked = (_location(item, provider_link=provider_link) for item in record.locations)
    locations = tuple(dict.fromkeys(loc for loc in checked if loc is not None))
    return replace(
        record, doi=key, identifiers=identifiers, locations=locations, relations=tuple(relations)
    )


def _openalex(row):
    key = text(row.get("id"), required=True)
    authors = []
    for entry in _array(row.get("authorships", [])):
        author = _object(entry).get("author")
        if author is not None:
            authors.append(_optional(_object(author).get("display_name")))
    year = row.get("publication_year")
    if year is not None and (type(year) is not int or not 1 <= year <= 9999):
        raise MetadataError("Expected an integer publication year")

    ids = _object(row.get("ids", {}))
    identifiers = [
        Identifier(name, text(ids[name], required=True))
        for name in ("openalex", "pmid", "pmcid", "arxiv")
        if ids.get(name) is not None
    ]
    identifiers.extend(Identifier("isbn", value) for value in _strings(ids, "isbn"))
    primary_doi, other_doi = doi(row.get("doi")), doi(ids.get("doi"))
    if other_doi and primary_doi and primary_doi != other_doi:
        identifiers.append(Identifier("doi", other_doi))

    locations = []
    journal = ""
    primary = row.get("primary_location")
    entries = [primary] if primary is not None else []
    for entry in entries + _array(row.get("locations", [])):
        source = _object(entry).get("source")
        if source is not None:
            name = _optional(_object(source).get("display_name"))
            if entry is primary:
                journal = name
        version = _optional(entry.get("version"))
        location_doi = doi(entry.get("doi"))
        for field, role in (("landing_page_url", "landing"), ("pdf_url", "pdf")):
            url = _optional(entry.get(field))
            if url:
                locations.append(Location(url, role, version, location_doi))

    relations = []
    for entry in _array(row.get("pull_notice_works", [])):
        notice = text(_object(entry).get("link_type"), required=True)
        relations.append(Relation("has-" + notice, Identifier("openalex", entry.get("id"))))
    return Record(
        "openalex",
        key,
        _optional(row.get("title")),
        primary_doi or other_doi,
        str(year) if year else "",
        authors[0] if authors else "",
        _optional(row.get("type")),
        journal,
        tuple(identifiers),
        tuple(locations),
        tuple(relations),
        tuple(authors),
        retracted=row.get("is_retracted", False),
    )


def _issued_year(row):
    if "issued" not in row:
        return ""
    parts = _array(_object(row["issued"]).get("date-parts"))
    if len(parts) != 1:
        raise MetadataError("Expected one partial publication date")
    values = _array(parts[0])
    if len(values) > 3 or any(type(number) is not int for number in values):
        raise MetadataError("Invalid date components")
    if not values:
        return ""
    try:
        date(*(values + [1] * (3 - len(values))))
    except (ValueError, OverflowError) as error:
        raise MetadataError("Invalid publication date") from error
    return str(values[0])


def _crossref(row):
    key = doi(row.get("DOI"))
    titles = _strings(row, "title")
    journals = _strings(row, "container-title")
    authors = []
    for entry in _array(row.get("author", [])):
        given, family, name = (
            _optional(_object(entry).get(k)) for k in ("given", "family", "name")
        )
        authors.append(" ".join(filter(None, (given, family))) or name)
    locations = []
    if row.get("URL") is not None:
        locations.append(Location(text(row["URL"])))
    for entry in _array(row.get("link", [])):
        url = text(_object(entry).get("URL"), required=True)
        locations.append(Location(url, "resource", _optional(entry.get("content-version"))))

    relations = []
    for kind, entries in _object(row.get("relation", {})).items():
        for entry in _array(entries):
            scheme = text(_object(entry).get("id-type"), required=True)
            relations.append(Relation(kind, Identifier(scheme, entry.get("id"))))
    for entry in _array(row.get("update-to", [])):
        kind = text(_object(entry).get("type"), required=True)
        relations.append(Relation(kind + "-of", Identifier("doi", entry.get("DOI"))))
    identifiers = tuple(Identifier("isbn", value) for value in _strings(row, "ISBN"))
    kind = _optional(row.get("type"))
    if kind == "posted-content" and _optional(row.get("subtype")) == "preprint":
        kind = "preprint"
    return Record(
        "crossref",
        key,
        titles[0] if titles else "",
        key,
        _issued_year(row),
        authors[0] if authors else "",
        kind,
        journals[0] if journals else "",
        identifiers,
        tuple(locations),
        tuple(relations),
        tuple(authors),
        titles[1:],
    )


def parse(provider, page):
    """Yield normalized records. Catalogue.ingest validates the whole page before adding."""
    if provider == "openalex":
        rows, convert = _object(page).get("results"), _openalex
    elif provider == "crossref":
        rows, convert = _object(_object(page).get("message")).get("items"), _crossref
    else:
        raise MetadataError("Unknown provider")
    for row in _array(rows):
        yield normalize(convert(_object(row)))
