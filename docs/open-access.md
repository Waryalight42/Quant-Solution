# Offline open-access metadata replay

Use `quant_solution.acquisition.adapters.open_access` with an authorized JSON
response already in memory. This module constructs request specifications
and validates one response at a time. It does not send requests, read account
settings, use the acquisition queue, persist responses or open article links.
It uses the existing standard-library decoder, bibliographic contracts and
catalogue normalization. No third-party client or provider data is bundled.

## Try a synthetic DOI and two search pages

```python
import json
from quant_solution.acquisition.adapters.open_access import (
    plan_europepmc, plan_unpaywall, replay,
)
from quant_solution.acquisition.pipeline import Catalogue

catalogue = Catalogue()
doi = "10.99999/synthetic-ledger"
lookup = plan_unpaywall(doi)
body = json.dumps({
    "doi": doi, "is_oa": False, "oa_status": "closed",
    "best_oa_location": None, "oa_locations": [],
}).encode()
doi_page = replay(lookup, body)
catalogue.add(doi_page.records[0], "illustration")

query = "synthetic ledger"
first = plan_europepmc(query, size=1)

def example_page(cursor, row, token=None):
    return json.dumps({
        "version": "6.9", "hitCount": 2,
        "request": {"queryString": query, "cursorMark": cursor,
                    "resultType": "core", "pageSize": 1},
        "resultList": {"result": [row]}, "nextCursorMark": token,
    }).encode()

one = replay(first, example_page("*", {
    "source": "MED", "id": "990000021", "doi": doi, "isOpenAccess": "N",
}, "abc+/="))
assert one.next_request is not None
two = replay(one.next_request, example_page("abc+/=", {
    "source": "AGR", "id": "990000021", "title": "Another ledger",
}))
assert two.next_request is None
for page in (one, two):
    for record, evidence in zip(page.records, page.evidence, strict=True):
        assert record.key == evidence.key
        catalogue.add(record, query)
assert len(catalogue.history()) == 3
assert len(catalogue.groups()) == 2
```

The plans expose `method`, `host`, `path` and `required_params`. Unpaywall's
contact parameter is listed by name only. There is no argument for an email
address. The plans are separate from the live transport's request class.
Keep queries public. A plan's representation omits query and cursor values,
but its attributes and any catalogue snapshot can still contain user text.

## What survives replay

- The returned `Page` holds immutable `records` and positional `evidence`,
  `api_version`, `hit_count`, `byte_count`, `response_sha256` and a possible
  `next_request`. The digest covers the exact supplied bytes and allows
  repeat comparisons. It cannot establish who created the response.
- A Unpaywall observation uses the normalized DOI as its provider key.
  Its `oa_status` and `is_open` apply to the DOI. Each stable location has
  its own reported host type, version, best-copy flag and license label.
  Null or absent licenses remain unknown. Embargoed copies appear only in
  evidence. The adapter does not calculate embargo expiry or rely on
  deprecated author or location evidence fields.
- A Europe PMC observation uses `source:id` so identical IDs in different
  source databases stay distinct. The adapter retains eligible PMID and
  PMCID identifiers, DOI, title, publication year, structured author names,
  journal, selected publication types and stable full-text links. It keeps
  the reported license and version number on the observation's evidence.
  Per-link availability codes do not become copy-specific licenses. An
  absent article access flag gives `None`. Abstracts, affiliations, raw JSON
  and continuation URLs are omitted.
- `Catalogue.add` uses the existing [identity rules](identity.md). Only
  `Record` fields enter the catalogue. A license-only change can alter
  `evidence` and the response hash while the observation revision stays
  unchanged. A caller needing an access-history audit must preserve the
  separate evidence and digest under its own authorized storage policy.
- A link, a license label and an open-access flag are descriptive claims.
  None grants [permission](acquisition.md) to download, extract, index,
  redistribute or send material to a model. Check the intended action,
  the exact publication version and the applicable rights separately.

## Limits and rejection behavior

`replay(spec, body, max_bytes=...)` accepts UTF-8 bytes with a local maximum
of 2,000,000 bytes per response. A caller can lower the cap. Ambiguous JSON
objects, non-finite values, malformed consumed fields and invalid identities
fail before any records return. Unrecognized fields are ignored. The
projection is a strict subset of the provider formats. For example, DOI
strings containing `?`, `#`, `@` or dot segments are rejected. The shared
location validator rejects non-HTTP(S) and userinfo URLs. It drops whole
links carrying queries or fragments, including some legitimate viewer links.

Europe PMC replay expects a 6.x `core` JSON response with the planned query,
cursor, page size and result type echoed under `request`, default relevance
order and no synonym expansion. Local limits are 1–100 results per page,
1,500 printable query characters and 8,190 encoded path bytes. Begin with
`*`. A continuation carries the original search, the reported total, service
version, seen source identifiers and prior cursor hashes. It uses only
`nextCursorMark` to rebuild the fixed endpoint. Stop at the reported
`hitCount`, even if a final token exists. A short page can continue. An
empty or stalled page before the total, a repeated source ID, a changed
total or version, and cursor cycles during continuation fail validation.

Each replay validates one page. An earlier page that the caller already
added stays in the catalogue if a later page fails. For an all-or-nothing
import, validate the complete bounded sequence before adding its records.
Continuation memory grows with the number of seen records and pages.
The code cannot detect every index change, confirm live availability or
guarantee the completeness of an external archive.

## Synthetic comparison

Run `python -m unittest discover -s tests -p "test_open_access.py" -v`.
The suite blocks DNS resolution and socket connections. One invented case
starts with two descriptions of the same paper. It adds one Unpaywall DOI
response and two Europe PMC pages covering the paper, a preprint with the
same DOI and another, DOI-less item with the same title.

| Measured catalogue property | OpenAlex + Crossref | All four providers | After repeat |
| --- | ---: | ---: | ---: |
| Independent observations | 2 | 6 | 6 |
| Exact DOI groups including singletons | 1 | 2 | 2 |
| Publication versions | 1 | 3 | 3 |
| Distinct locations across versions | 1 | 4 | 4 |
| Observations for the journal version | 2 | 4 | 4 |

A second comparison accepted one valid synthetic response per provider.
All 16 malformed variants were rejected across the four providers, covering
a non-text title, invalid year, URL userinfo and duplicate JSON key. The
in-memory ledger test found zero download grants. These are regression
checks on fixed cases. Live compatibility, coverage and retrieval quality
remain unmeasured.

## Interface and rights references

- [Unpaywall REST API](https://www.unpaywall.org/products/api) documents
  the v2 DOI endpoint, a required email parameter and a requested daily
  ceiling of 100,000 calls. See its [data format](https://unpaywall.org/data-format)
  for copy-specific licenses and versions. The [service terms](https://data.unpaywall.org/legal/terms-of-service)
  describe conditions on service use and possible third-party restrictions.
- [Europe PMC REST documentation](https://dev.europepmc.org/RestfulWebService)
  and its [6.9.0 release notes](https://dev.europepmc.org/docs/Europe_PMC_RESTful_Release_Notes.pdf)
  are the reference for this projection. The reported response version is
  retained independently. The [shared field guide](https://dev.europepmc.org/docs/EBI_Europe_PMC_Web_Service_Reference.pdf)
  and [EMBL-EBI training examples](https://www.ebi.ac.uk/training/online/courses/embl-ebi-programmatically/wp-content/uploads/sites/128/2020/11/Webinar-slides-Europe-PMC-programmatically_2020.pdf#page=15)
  describe publication fields and paginated response shapes.
- [EMBL-EBI terms](https://www.ebi.ac.uk/about/terms-of-use/) address
  attribution and third-party rights. [Europe PMC copyright guidance](https://dev.europepmc.org/Copyright)
  restricts automated article collection to designated services and calls
  for reviewing the individual article's license.
