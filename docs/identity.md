# Publication identity and metadata revisions

The catalogue records what each source said. It does not choose the most
accurate year, download a document, or establish permission to use one.
All examples here use invented metadata and need no network connection.

## Inspect a change

```python
from dataclasses import replace
from tempfile import TemporaryDirectory
from quant_solution.acquisition.contracts import Record
from quant_solution.acquisition.pipeline import Catalogue

cat = Catalogue()
paper = Record("ris", "clock-1", "Lunar sundial crops", "10.99999/dial", "2024")
cat.add(paper, "sundials")
cat.add(paper, "clocks")
cat.add(replace(paper, year="2025"), "revised bibliography")

first, latest = cat.history(paper.key)
assert first.queries == ("clocks", "sundials")
assert latest.revision == 2
assert cat.conflicts(paper.key) == ("year",)

with TemporaryDirectory() as root:
    reopened = Catalogue.restore(cat.checkpoint(root))
    assert reopened.history() == cat.history()
```

`add(record, query)` accepts a bibliographic record with a stable, source-specific
identifier. Use a separate provider name or identifier namespace for independent
imports that reuse entry keys. The first eight positional fields of `Record` are
provider, identifier, title, DOI, year, first author, publication type and journal.
Additional immutable fields hold identifiers, locations, relations, authors,
alternate titles and a retraction flag.

`ingest(provider, query, page)` validates all projected records before applying
a page. Malformed consumed fields raise `ValueError`. Missing values are allowed
for optional fields. Crossref needs a valid DOI and its title, when supplied,
must be a string array. OpenAlex needs a numeric W identifier or its standard
URL. An invalid OpenAlex DOI string is treated as missing. The provider key
retains its original OpenAlex spelling.

Only projected fields count as evidence. Two consecutive identical records
for a key share one revision with a growing set of queries. A changed value
creates another revision, even if the new value matches an older revision.
Order reflects ingestion, not publication time. `records[key]` exposes the
latest observation's record and `queries[key]` the union of its query history.
Treat both mappings as read-only. Use `history(key)` for individual revisions
or `history()` for all revisions in ingestion order.

## Interpret the views

| Method | Interpretation |
| --- | --- |
| `groups()` | The original exact normalized DOI groups. Each DOI-less provider key stands alone. |
| `versions()` | Editions based on the primary DOI or a provider identifier and the publication kind. Each includes contributing records, observation IDs, locations, identifiers and conflicts. |
| `works()` | Connected versions linked by explicit edition relationships or accepted same-work reviews. |
| `relationships()` | Directed links between versions, with evidence IDs. Missing or ambiguous targets retain their asserted identifier and have `target=None`. |

A shared title never establishes identity. Ambiguous editions with the same DOI
remain separate when their kinds disagree. Untyped records join a single known
kind for that identifier. A preprint and journal article can share a work while
keeping independent versions. The automatic link rules recognize preprint,
version, manuscript and identity relationships. Secondary identifiers alone
do not create links. A location's URL, role, version label and optional DOI
describe a reported copy. No full text is read. The provider adapters omit
entire location URLs that carry queries or fragments to avoid keeping signed
links. Userinfo in a URL is rejected. Use stable HTTP(S) location URLs without
query parameters or fragments in direct imports.

Correction, erratum and retraction notices stay separate from the affected
paper. Explicit update relations take precedence over title cues such as
“Erratum to” and “Retraction of”. These cues are fallible. A retraction flag
or resolved retraction notice marks the affected version for review. An
unflagged item may still have been retracted. `conflicts(key)` compares
revisions for one source. `version.conflicts` compares current assertions
across sources. Both list differing fields without choosing a winner.

View IDs are deterministic for the same evidence. A newly linked edition or
changed classification can change a view ID. Cite the immutable observation ID
and keep the catalogue snapshot when a reproducible decision matters.

## Review an uncertain match

```python
from quant_solution.acquisition.contracts import Record
from quant_solution.acquisition.pipeline import Catalogue

cat = Catalogue()
a = Record("ris", "a", "Lunar sundial crops", year="2024")
b = Record("bibtex", "b", "Lunar sundial crops", year="2025")
cat.add(a, "one")
cat.add(b, "two")
cat.decide(a.key, b.key, "accept", "Checked the two editions")
assert len(cat.works()) == 1 and len(cat.versions()) == 2
cat.decide(a.key, b.key, "undo")
assert len(cat.works()) == 2
```

An acceptance adds one same-work link. A rejection suppresses the pair from
future suggestions. Undo removes that review's effect. Other links, including
explicit provider relationships, can still connect the versions. Decisions
are symmetric and bound to the exact two revisions. A new revision makes
the old decision inactive. `decision(left, right)` returns the current review
and `decisions` retains the ordered history, including reversals.

With the optional `matching` extra, call `list(cat.suggestions())` for candidate
key pairs. Eligible journal articles require a title, first author and year.
At least one DOI in the pair must be missing. Retracted versions and recognized
notices are excluded. BibDedupe suggestions can miss matches or link unrelated
papers. Review them before accepting.

Matching uses one isolated Python process, one CPU worker and a 30-second
subprocess timeout. The process receives only the matching fields and local
row numbers via a pipe. Its Python audit hook blocks common outgoing socket
operations. No metadata is supplied in command arguments. The matching extra
must be available to the current interpreter in isolated mode. Each batch is
limited to 200 eligible records and 1,024 characters per matching text field.
Use smaller catalogues for larger reviews and account for missed cross-batch pairs.

## Snapshot scope and limits

Use one writer and one dedicated directory per catalogue. Each explicit
checkpoint replaces the snapshot in a single SQLite transaction. Opening a
legacy snapshot is read-only. Saving upgrades the surviving rows to the new
history format. Earlier values overwritten by legacy software cannot be
reconstructed. Unknown database versions are rejected.

Queries, metadata, locations, review reasons and history are stored in plaintext.
Use authorized metadata and avoid storing secrets. Keep local snapshots out
of source control. The snapshot is separate from a discovery queue's job log.

Field references include [OpenAlex work attributes](https://help.openalex.org/data/works/attributes/),
[OpenAlex locations](https://help.openalex.org/data/locations/),
[Crossref JSON fields](https://github.com/CrossRef/rest-api-doc/blob/master/api_format.md)
and [Crossref relationship types](https://www.crossref.org/documentation/schema-library/markup-guide-metadata-segments/relationships/).

## Comparing candidate lists

Run `python -m quant_solution.research.identity_trials --matching` in an
environment with the matching extra. Twelve invented DOI-less records
represent 66 pairs with four hand-labeled positives. Matching the
case-folded title, author, year and kind exactly found two positives
and no extras. BibDedupe 0.12.0 plus the eligibility filters found all
four and two extras. Both extras confused variance with covariance.

`acquisition.adapters.matching.title_disagreement(left, right)` marks
differences in the sequence of words and selected operator tokens. On
replay this marked both extras and no positives. The warning was designed
after seeing this failure. It can overlook punctuation and mathematical
signs, and it can flag good matches with revised wording. This diagnostic
does not suppress a suggestion or create a decision. Inspect all versions.
