# Import and export citations locally

Use the document library for source permissions, isolated extraction and
storage. For a trusted batch already in memory, the functions below accept
bytes directly. They never open attachments, resolve identifiers or contact
a service. Callers must have permission to process each input and share
each exported field.

## Try an invented citation

```python
from quant_solution.acquisition.pipeline import Catalogue
from quant_solution.documents.citations import dump_csl, extract

source = b'[{"id":1,"type":"book","title":"Clockwork orchards"}]'
batch = extract(source, "csl")
assert batch.regions[0].locator == "/0"

catalogue = Catalogue()
for record in batch.records:
    catalogue.add(record, "orchard reading list")

payload = dump_csl(batch.records)
assert extract(payload, "csl").records[0].title == "Clockwork orchards"
```

DOI lists and CSL JSON only need the standard library. To enable BibTeX
and RIS, install the extra with `uv sync --locked --extra bibliography`.
Installation may download packages. Subsequent conversion works offline.

```python
from quant_solution.documents.citations import dump_ris, extract

bib = b"@article{orchard,title={Clockwork orchards},year=2024}"
records = extract(bib, "bibtex").records
ris = dump_ris(records)
assert extract(ris, "ris").records[0].year == "2024"
```

## What each reader accepts

All inputs use strict UTF-8. A leading byte order mark is optional.
CRLF is normalized to LF. A batch must contain 1–5,000 citations within
2,000,000 bytes. Each citation needs a title or DOI. A projected citation
can contain at most 65,536 characters.

| Format | Accepted input | Locator |
| --- | --- | --- |
| `doi` | One DOI, `doi:` label or DOI resolver URL per nonblank line. Query strings and fragments are refused. | `line:3` counts from one, including blank lines. |
| `csl` | A [CSL JSON](https://github.com/citation-style-language/schema/blob/master/schemas/input/csl-data.json) array. Each item needs a unique string or integer `id` and a supported `type`. | `/0` is a zero-based JSON pointer. |
| `bibtex` | [BibtexParser 2.1.1](https://pypi.org/project/bibtexparser/2.1.1/) entries with unique keys and literal fields. Use UTF-8 for accented text. | `chars:3:51` selects Unicode characters from offset 3 through 50 in the normalized text. |
| `ris` | [Rispy 0.10.0](https://pypi.org/project/rispy/0.10.0/) tagged lines from `TY  -` through `ER  -`. Sequential numeric headers from Rispy are accepted. | `lines:2-8` is an inclusive, one-based range. |

Each record has a corresponding `citation` region. Its text is a display
summary assembled from supported fields. The locator points to the original
entry. Each local identifier combines the SHA-256 of the original bytes with
the locator. Replaying the same bytes produces the same observations.
Changing the file, even its line endings, changes its identifiers. The
catalogue can still group independent observations by their normalized DOI.

## What transfers

Both writers return UTF-8 bytes. They transfer a title, ordered author
display names, year, journal or container name, DOI and supported type.
CSL exports use sequential IDs and literal names. We retain only the year
from a valid partial date. Both writers omit original keys, paths, notes,
abstracts, links, attachments, secondary identifiers and relationships.
Retain the source and its review history separately.

Supported interchange types are journal article, conference paper, book,
chapter, thesis, report, manuscript, document, dataset, collection,
software, patent, webpage and standard. An unqualified article maps to
`JOUR` in RIS. A DOI without a publication type stays unclassified when
reimported without a title. Exports refuse unsupported types and records
marked as retracted.

The readers implement a subset of each format.

- CSL uses `DOI`, `container-title`, one `issued.date-parts` date and
  author objects with a literal or family name. Duplicate JSON keys,
  conflicting names, date ranges and nonintegral numbers are refused.
- BibTeX keeps protective braces inside names and titles. TeX commands,
  backslashes, macros, file references, comments, preambles, unresolved
  fields and partially parsed entries are refused.
- RIS accepts `TI` or `T1`, repeated `AU` or repeated `A1`, `PY` or
  `Y1`, `JO`, `JF` or `T2`, and `DO`. Each field occupies one line.
  Conflicting aliases, repeated singleton fields and incomplete entries
  are refused.

A rejected batch raises `Refused` without returning partial results.
Missing optional parsers raise `Unavailable`. The field checks reject line
breaks, control characters and common path patterns in displayed metadata.
Review actual text for sensitive information before sharing. This format
conversion cannot determine redistribution rights or verify a DOI.

See the [dependency register](../THIRD_PARTY.yml) for attribution. The
upstream [BibtexParser license](https://github.com/sciunto-org/python-bibtexparser/blob/v2.1.1/LICENSE)
and [Rispy license](https://github.com/MrTango/rispy/blob/v0.10.0/LICENSE)
are MIT.
