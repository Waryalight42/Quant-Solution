# Evaluating dependencies for local research

Use the [adoption matrix](adoption.csv) to choose a tool to test or find out
why a package is on hold. The review date is **2026-12-29**. The
[dependency register](../THIRD_PARTY.yml) records attribution for software
the project actually uses. The [project metadata](../pyproject.toml)
and [lockfile](../uv.lock) determine what an installation selects.

The first question is whether the proposed tool improves a result that a
researcher can inspect. For example, recovering a lost minus sign matters
more than producing a smoother paragraph. Start with invented inputs and a
CPU-only comparison. Keep the core usable with the Python 3.12+ standard
library. An optional component must have a clear failure mode when the
component, its assets or the required permissions are missing.

## Where to start

| Need | Start with | Measure before expanding |
| --- | --- | --- |
| Find the same work twice | [OpenAlex and Crossref replay](queries.md) and [reviewable duplicate pairs](identity.md) | Count false merges, missed pairs and ambiguous editions. A second SDK has to preserve the same request budget. |
| Move citations between tools | [Literal citation interchange](citations.md) | Compare ordered authors, dates and omitted fields after a round trip. Use a blank profile for a separate Zotero check. |
| Recover a formula or table | Prefer an authorized structured source, then digital PDF text and geometry. Use OCR for a selected image or page. | Check row and column placement, signs, exponents, units and links to source locations. Report abstentions separately. |
| Verify mathematical output | Restrict the syntax before constructing expressions. Compare to exact arithmetic on a declared domain. | Distinguish equality, counterexamples and undecidable cases. Treat cancelled denominators and missing assumptions explicitly. |
| Search an evidence collection | Start with literal search and exact source IDs. Compare FTS5, BM25 and Tantivy on identical inputs. | Measure hits, ranking, storage, rebuild cost and exclusion of revoked sources. For graphs, add cycles and isolated nodes. |
| Evaluate a calculation | Use invented dated cash flows and an independent decimal or rational calculation. | Fix day counts, compounding, currency and sign conventions. Report residuals and ambiguous solutions. |

The matrix lists a specific next check for each component. A pilot can use
a saved response or a synthetic object. Do not contact a provider to run
these checks. Live requests need their own [permissions, budget and retry
policy](acquisition.md). No live service, corpus download or paid call is
required to reproduce the check below.

## Evidence levels

A subsequent [local protocol check](tools.md) added the Python MCP client
as entry 98. Its measurement covers interoperability using synthetic data.
Rows 99–102 cover the build backend, dependency manager, the screening
trial's HTTP cache guard and the proposed CI checkout step. The hosted
job has not run. [Fresh retrieval tests](search-holdout.md) compare
all five search engines after permission changes.

All 97 original IDs remain stable. The first integrated review measured
37 components in paired comparisons, six with targeted controls and
three within a pipeline. The other 51 have no separate measurement here.
These are counts of components, including shared measurements on a single
pipeline. They cannot be summed as independent experiments.

- `documentary_review` covers the artifact and its constraints. It does
  not certify a complete transitive audit or predict maintenance.
- `installation` lists observed versions in local environments. A service
  can have an interface without an installed client. An installed
  transitive package can have no integration.
- `integration` distinguishes an adapter, a trial, test fixture or metric,
  an indirect dependency and no implementation. An isolated trial can
  exercise a subset of an application.
- `comparison` and `benchmark` separate paired measurements, negative
  controls, pipeline participation and no measurement. See `result_source`
  for the local procedure and known failures.
- `validated_adoption` is the narrow permitted engineering use on tested
  inputs. Experimental and withhold rows carry no deployment endorsement.
  No row confers permission to retrieve, publish or redistribute content.

## Reading a row

- `id` is the stable join key for test results. Import all columns as text
  to preserve versions, dates and revision hashes. `evidence_urls` contains
  space-separated HTTPS links, including versioned package metadata.
- `version` and `date` identify the **reviewed artifact**. For PyPI, the
  date is the earliest UTC file upload at that version. For a GitHub release
  it is the published date. A full commit hash uses the committer date.
  Standards and desktop applications use release announcements. API
  snapshots use the inspection date. The Europe PMC row cites a documented
  release without claiming to identify the deployed server.
- `python` records upstream requirements. Unspecified means no constraint
  was established. A pure wheel can still pull in native libraries. For
  platform wheels, the sample tag and compressed bytes come from the
  Windows x64 release listing, preferring CPython 3.12 or a compatible
  stable ABI where available. These bytes exclude dependencies and models.
  Availability on another OS, ABI or CPU requires a separate check.
- `license` describes the named distribution or reference. `dependencies`
  and `rights` highlight consequential dependencies and additional terms.
  This is a selection review. A distribution needs a complete inventory of
  the resolved artifacts, notices, build options and any modifications.
- `benchmark` records local evidence. `not run` means this review records
  no measurement for that row. An imported module, an available wheel and
  a publisher's performance table do not establish a benchmark result.

| Decision | Meaning |
| --- | --- |
| integrated | Used by a project path, possibly optional or replay-only. See the corresponding tests for coverage. |
| transitive | Used through another component or linked into its runtime. |
| test | Used to build or check invented cases. |
| trial | Selected for an isolated comparison. The benchmark field records what ran. |
| pilot | A candidate for the stated small experiment. A smoke check may already exist. |
| reference | A specification or external interchange target. |
| defer | A missing use case, dependency conflict or operating cost makes this a lower priority. |
| hold | Resolve a rights, trust, compatibility or data-access issue before adoption. |

Recheck source activity and release history before changing a pin.
A release date alone cannot establish ongoing support. The observed
[MathML converter](https://pypi.org/project/mathml2latex/0.2.12/) dates
to 2019. Test unsupported nodes before relying on it. The
[FinQA authors](https://github.com/czyssrs/FinQA/blob/0f16e2867befa6840783e58be38c9efb9229d742/README.md)
document a corrected evaluation leak. Record the exact evaluator revision
and split with every score.

## Compatibility decisions

| Dependency boundary | Consequence |
| --- | --- |
| [ASReview 3.3](https://pypi.org/pypi/asreview/3.3/json) requires `rispy~=0.9.0`. | The bibliography extra selects 0.10.0. Use file exchange for a separate screening comparison. |
| [FinanceToolkit 2.4.6](https://pypi.org/pypi/financetoolkit/2.4.6/json) requires pandas 3 or newer. | Matching selects 2.3.3. Preserve that environment and use invented tables for an independent comparison. |
| [Marker 2.2.1](https://pypi.org/pypi/marker-pdf/2.2.1/json) and [Unstructured 0.27.40](https://pypi.org/pypi/unstructured/0.27.40/json) require RapidFuzz below 4. | They conflict with 4.0.1. Unstructured also [documents default analytics](https://pypi.org/project/unstructured/0.27.40/). Verify import-time behavior in isolation. |
| [RAG-Anything 1.4.4](https://pypi.org/pypi/raganything/1.4.4/json) requires LightRAG below 1.5 and selects MinerU 3.x on Python 3.12. | Reassess those exact versions. The reviewed LightRAG 1.5.8 and MinerU 4.5.6 pair cannot satisfy this combination. |
| [NetworkX 3.7](https://pypi.org/pypi/networkx/3.7/json) excludes Python 3.14.1. | The graph extra has an interpreter marker. Verify availability at runtime even when installation succeeds. |

## Cost and trust boundaries

The footprint labels describe **what to budget**. They are engineering
estimates for choosing a test, with measured or upstream figures identified
separately. RAM and GPU use are unknown unless explicitly measured or
documented for the chosen configuration.

| Footprint | CPU, memory and storage checks |
| --- | --- |
| record | One bounded input on CPU. Cap bytes, tokens, nesting and output. |
| page | One page or image on CPU. A 2,000 by 3,000 RGB image alone occupies 18,000,000 bytes before decoder buffers or copies. |
| batch | Cap rows, pair comparisons, numerical array sizes and worker threads. Check peak RAM in a fresh process. |
| index | Measure build time, query time, RAM and disk separately. A dense float32 array alone uses four bytes per dimension per vector. |
| model | Identify the exact weights and runtime, check CPU support and measure peak memory. Document GPU needs and how to supply assets locally. |
| gpu | The reviewed local path requires an accelerator. [olmOCR](https://pypi.org/project/olmocr/0.4.27/) specifies at least 12 GB NVIDIA VRAM and 30 GB free storage. |
| service | Account for the whole application and its stores. [RAGFlow](https://ragflow.io/docs/v1.1.0/launch_ragflow_from_source) suggests four CPU cores, 16 GB RAM and 50 GB free disk before local models. |

`local` describes the intended in-process or worker path. `replay` permits
offline provider fixtures. `network` describes a remote interface.
`assets` requires separate files. `mixed` flags a choice of routes or a
component with potential external behavior. These labels describe the
reviewed use case. An offline claim requires observing the entire run,
including imports, cache misses and error paths, with egress blocked.

- Check [XML risks](https://docs.python.org/3/library/xml.html), reject
  external resolution and put expensive parsers under time and memory
  limits. Keep document text away from evaluators such as
  [SymPy parse_expr](https://docs.sympy.org/latest/modules/parsing.html).
- Treat indexes as derived user data. Keep them out of distributions,
  recheck access when serving hits and test deletion across every store.
  Leave [native extension loading](https://www.sqlite.org/loadext.html)
  disabled in normal use. Rebuild externally supplied indexes from
  authorized inputs instead of trusting their serialized contents.
- Pin model and tokenizer files separately from code. The
  [Surya model](https://huggingface.co/datalab-to/surya-ocr-2) has its
  own commercial conditions. The [MinerU license](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md)
  adds service attribution and commercial thresholds. Preserve applicable
  notices and review actual distribution and service terms before use.
- Keep public tests synthetic. [OmniDocBench data](https://huggingface.co/datasets/opendatalab/OmniDocBench)
  is restricted to noncommercial research. The [FinCriticalED card](https://huggingface.co/datasets/TheFinAI/FinCriticalED)
  lists 848 image and HTML pairs plus source and citation conditions.
  The [project description](https://github.com/The-FinAI/FinCriticalED)
  reports 859 pages. Establish which cases were evaluated before comparing scores.

## Reproduce the SQLite check

A standalone **SQLite 3.45.3** check on CPython 3.13.1, Windows x64,
found exactly 20 matching IDs in 1,000 invented rows. Five warm batches
of 100 queries took 5.028, 5.001, 4.969, 4.981 and 5.103 milliseconds.
The median was **5.001 ms per batch**. Rerunning the example from this
page returned the same IDs with a 6.191 ms median. The timings vary with
system load. The check measures an in-memory phrase query and result
materialization. It excludes setup, disk I/O, permission checks and
indexing. It does not establish application latency, ranking quality or a
performance threshold.

```python
from statistics import median
import sqlite3
from timeit import repeat

db = sqlite3.connect(":memory:")
db.execute("CREATE VIRTUAL TABLE chunks USING fts5(body)")
db.executemany(
    "INSERT INTO chunks(rowid,body) VALUES (?,?)",
    ((i, "copper clocks" if i % 50 == 0 else "clocks copper") for i in range(1, 1001)),
)

def query():
    return db.execute(
        "SELECT rowid FROM chunks WHERE chunks MATCH ? ORDER BY rowid",
        ('"copper clocks"',),
    ).fetchall()

assert query() == [(i,) for i in range(50, 1001, 50)]
times = repeat(query, repeat=5, number=100)
print(sqlite3.sqlite_version, [round(x * 1000, 3) for x in times])
print(round(median(times) * 1000, 3), "ms per 100 queries")
db.close()
```

An interpreter built without [FTS5](https://www.sqlite.org/fts5.html)
can report a missing module at table creation. Record that environment as
unsupported for this check. The example uses a fixed phrase. A parameter
binds SQL values while the FTS query language still interprets the supplied
text, so a user-facing literal search also needs query escaping and limits.
