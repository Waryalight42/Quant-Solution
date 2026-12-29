"""Public, immutable bibliographic values. No raw provider payloads are retained."""

from dataclasses import dataclass

Key = tuple[str, str]


class MetadataError(ValueError):
    """A provider page or normalized record contains invalid metadata."""


@dataclass(frozen=True, order=True)
class Identifier:
    scheme: str
    value: str


@dataclass(frozen=True, order=True)
class Location:
    url: str
    kind: str = "landing"
    version: str = ""
    doi: str = ""


@dataclass(frozen=True, order=True)
class Relation:
    """One provider assertion, including targets absent from this catalogue."""

    kind: str
    target: Identifier


@dataclass(frozen=True)
class Record:
    provider: str
    identifier: str
    title: str
    doi: str = ""
    year: str = ""
    author: str = ""
    kind: str = ""
    journal: str = ""
    identifiers: tuple[Identifier, ...] = ()
    locations: tuple[Location, ...] = ()
    relations: tuple[Relation, ...] = ()
    authors: tuple[str, ...] = ()
    alternate_titles: tuple[str, ...] = ()
    retracted: bool = False

    @property
    def key(self) -> Key:
        return (self.provider, self.identifier)


def record_from_dict(data: dict) -> Record:
    """Rebuild the immutable structure from JSON or an older eight-field record."""
    if not isinstance(data, dict):
        raise MetadataError("Expected a record object")
    fields = data.copy()
    try:
        for name in ("identifiers", "locations", "relations", "authors", "alternate_titles"):
            values = fields.get(name, ())
            if not isinstance(values, (tuple, list)):
                raise MetadataError("Expected a record field array")
            fields[name] = tuple(values)
        fields["identifiers"] = tuple(Identifier(**item) for item in fields["identifiers"])
        fields["locations"] = tuple(Location(**item) for item in fields["locations"])
        fields["relations"] = tuple(
            Relation(**{**item, "target": Identifier(**item["target"])})
            for item in fields["relations"]
        )
        return Record(**fields)
    except (TypeError, KeyError) as error:
        raise MetadataError("Invalid record structure") from error


@dataclass(frozen=True)
class Observation:
    id: str
    revision: int
    record: Record
    queries: tuple[str, ...]


@dataclass(frozen=True)
class Decision:
    """A review of two specific observations. Later revisions require fresh review."""

    left: str
    right: str
    action: str
    reason: str


@dataclass(frozen=True)
class Relationship:
    source: str
    kind: str
    target: str | None
    target_identifier: Identifier | None
    observation_ids: tuple[str, ...]


@dataclass(frozen=True)
class Version:
    id: str
    work_id: str
    kind: str
    records: tuple[Record, ...]
    locations: tuple[Location, ...]
    identifiers: tuple[Identifier, ...]
    retracted: bool
    conflicts: tuple[str, ...]
    observation_ids: tuple[str, ...]


@dataclass(frozen=True)
class Work:
    id: str
    versions: tuple[Version, ...]
