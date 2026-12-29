"""Deterministic, non-destructive views of current bibliographic evidence."""

import json
import re
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256

from .contracts import Identifier, Relationship, Version, Work

_VERSION_LINKS = frozenset(
    {
        "is-preprint-of",
        "has-preprint",
        "is-version-of",
        "has-version",
        "is-manuscript-of",
        "has-manuscript",
        "is-identical-to",
    }
)
_NOTICES = {"retraction", "correction", "erratum"}
_NOTICE_TITLE = re.compile(
    r"^(?:author |publisher )?(retraction|correction|corrigendum|erratum)"
    r"(?: notice)?(?:\s+(?:of|to|for)\b|\s*[:–—]|$)",
    re.IGNORECASE,
)


def _id(namespace, *values):
    data = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    return namespace + ":" + sha256(data).hexdigest()


def observation_id(record, revision):
    # Query membership can grow without changing the evidence under review.
    return _id("observation", asdict(record), revision)


def publication_kind(record):
    """Classify notices conservatively, even when indexed as ordinary articles."""
    kind = record.kind.strip().lower()
    if kind in _NOTICES:
        return kind
    for relation in record.relations:
        if relation.kind in {"retraction-of", "is-retraction-of", "retracts"}:
            return "retraction"
        if relation.kind in {"erratum-of", "is-erratum-of"}:
            return "erratum"
        if relation.kind in {"correction-of", "is-correction-of", "corrects"}:
            return "correction"
    prefix = _NOTICE_TITLE.match(record.title.strip())
    if prefix:
        kind = prefix[1].lower()
    if kind == "corrigendum":
        return "correction"
    if any(link.kind == "is-preprint-of" for link in record.relations):
        return "preprint"
    if kind in ("article", "journal-article", "article-journal"):
        return "journal-article"
    return kind or "unknown"


def conflicts(records):
    """Fields on which nonempty current or historical assertions disagree."""
    fields = ("title", "doi", "year", "author", "journal", "authors")
    result = [name for name in fields if len({getattr(r, name) for r in records} - {"", ()}) > 1]
    if len({publication_kind(r) for r in records} - {"unknown"}) > 1:
        result.append("kind")
    if len({r.retracted for r in records}) > 1:
        result.append("retracted")
    return tuple(result)


def _primary(record):
    if record.doi:
        return Identifier("doi", record.doi)
    return _provider_id(record)


def _provider_id(record):
    value = record.identifier
    if record.provider == "openalex":
        value = value.rsplit("/", 1)[-1].upper()
    return Identifier(record.provider, value)


def _version_buckets(observations):
    # Leave ambiguous, untyped assertions separate from contradictory named editions.
    kinds = defaultdict(set)
    for item in observations:
        kind = publication_kind(item.record)
        if kind != "unknown":
            kinds[_primary(item.record)].add(kind)
    buckets = defaultdict(list)
    roles = {}
    for item in observations:
        key, kind = _primary(item.record), publication_kind(item.record)
        if kind == "unknown" and len(kinds[key]) == 1:
            (kind,) = kinds[key]
        version = _id("version", key.scheme, key.value, kind)
        buckets[version].append(item)
        roles[version] = kind
    return buckets, roles


def resolve(observations, decisions):
    """Return works and provenance-bearing edges for the current observations."""
    buckets, roles = _version_buckets(observations)
    index = defaultdict(set)
    membership = {}
    retracted = set()
    for version, items in buckets.items():
        for item in items:
            membership[item.id] = version
            index[_primary(item.record)].add(version)
            index[_provider_id(item.record)].add(version)
            if item.record.retracted:
                retracted.add(version)

    # Components combine related versions into work views, never into a shared record.
    parent = {version: version for version in buckets}

    def root(version):
        while parent[version] != version:
            parent[version] = parent[parent[version]]
            version = parent[version]
        return version

    def link(source, target):
        first, second = sorted((root(source), root(target)))
        parent[second] = first

    edges = []
    for version, items in buckets.items():
        for item in items:
            for relation in item.record.relations:
                matches = index.get(relation.target, ())
                target = next(iter(matches)) if len(matches) == 1 else None
                kind = relation.kind
                edges.append(Relationship(version, kind, target, relation.target, (item.id,)))
                if kind in {"has-retraction", "is-retracted-by"}:
                    retracted.add(version)
                if target is None:
                    continue
                if kind in {"retraction-of", "is-retraction-of", "retracts"}:
                    retracted.add(target)
                if kind in _VERSION_LINKS and not ({roles[version], roles[target]} & _NOTICES):
                    link(version, target)
    for decision in decisions:
        source = membership.get(decision.left)
        target = membership.get(decision.right)
        if decision.action == "accept" and source and target:
            link(source, target)
            edges.append(
                Relationship(source, "same-work", target, None, (decision.left, decision.right))
            )

    families = defaultdict(list)
    for version, items in buckets.items():
        records = tuple(item.record for item in items)
        work = _id("work", root(version))
        locations = sorted({loc for record in records for loc in record.locations})
        ids = {
            identifier
            for record in records
            for identifier in (_primary(record), _provider_id(record), *record.identifiers)
        }
        families[work].append(
            Version(
                version,
                work,
                roles[version],
                records,
                tuple(locations),
                tuple(sorted(ids)),
                version in retracted,
                conflicts(records),
                tuple(item.id for item in items),
            )
        )
    works = tuple(Work(key, tuple(versions)) for key, versions in families.items())
    return works, tuple(edges)
