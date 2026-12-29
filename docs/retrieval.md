# Searching and tracing local claims

Use `Index` to find a current reading and `Graph` to inspect how its
author connected it to other claims. Both read a local `Notebook`.
They require active storage, extraction and indexing grants for the
underlying sources, applicable components and prerequisite evidence.
Neither interface grants permission to export a result.

## Inspect a result

Given an existing notebook named `book`, this uses the Python core.

```python
from quant_solution.knowledge.graph import Graph
from quant_solution.knowledge.search import Index

with Index(book) as index:
    for hit in index.find("portfolio covariance", limit=3):
        print(hit.subject, hit.token, hit.matched, hit.statement)
        print(Graph(book).walk(hit.subject, depth=2, limit=20))
```

Each hit names its current revision. Use the token to check that a
subsequent decision still concerns the same reading. A walk is a new
view and can reflect changes since the search.

- `find` and `rebuild` default to accepted claims. Set `kind="definition"`
  to restrict the kind, or `status="pending"` to inspect proposals.
  An explicit `status=""` includes unaccepted and invalidated readings.
  Revoked reviews are always excluded. Empty filters must be strings.
- The index covers keys, kinds, statements, aliases, assumptions and formula
  readings. Observed source text, review notes and formula comparators
  remain outside the index.
- Queries accept 1–24 distinct terms, up to 256 printable characters and
  1–100 results. Normalization uses Unicode NFKC and case folding.
  Punctuation and underscores separate terms. Quotes, `OR`, `NOT` and
  wildcards have no special syntax. Lexical engines match any literal
  term. Scores sort high to low, with the subject key breaking ties.
- An index holds a single in-memory selection of up to 400,000 tokens.
  A new selection, review revision or changed status triggers a rebuild.
  `index.rebuild()` explicitly discards the cache and returns the selected
  count. The context manager closes it even if work is interrupted.
  There is no separate on-disk index to recover.
- The notebook is read before and after scoring or traversal. A changed
  selection during the operation raises `PermissionError`. Refresh before
  trying again. The cache has no background expiry task. An idle cache can
  occupy memory until the next access or close. Close it promptly.
  These checks assume one trusted local process and directory.

## Narrow a search with exact words

Suppose a notebook uses “buffer” for both cash reserves and computer
storage. Keep only hits with both “cash” and “daily” and omit hits with
either “storage” or “weekly”.

```python
with Index(book) as index:
    hits = index.find(
        "buffer",
        required=("cash", "daily"),
        excluded=("storage", "weekly"),
        limit=3,
    )
```

The command line uses the same filters on accepted claims.

```sh
python -m quant_solution --project ./study search buffer --require cash --require daily --exclude storage --exclude weekly --limit 3
```

- Both keyword arguments default to empty tuples. Supply up to 24 entries
  per tuple. Repeat either CLI option once per word. Each entry must be
  one alphanumeric word of at most 256 characters before and after Unicode
  NFKC normalization and case folding. Use separate words for phrases.
- “Reserve” and “reserve” count as the same word. “Reserves” is distinct.
  Repetition within one filter has no additional effect. Requiring and
  excluding the same normalized word raises an error.
- These checks use the full indexed vocabulary, including aliases and
  assumptions. A word appearing only in a source excerpt does not qualify.
  The terms can occur in different fields. A match does not show that
  the words have the intended meaning or that the claim proves anything.
- The engine ranks the original query over the authorized selection.
  Qualifiers skip candidates before the result limit, preserving scores
  and order. They cannot add a candidate. The `matched` field lists only
  original query terms. Even excluded records can contribute to authorized
  corpus statistics, so a permission change during search requires a retry.

Run `python -m unittest discover -s tests -p test_search_constraints.py`
to replay eight synthetic word combinations on five invented claims.
On the tested installation, all five engines returned the expected first
hit on five positive cases and no hit on three negative cases. The same
unqualified “buffer” query returned the storage note first on the four
lexical engines and a deposit note first on the latent engine. These
small exercises check explicit constraints and ordering. They do not
measure retrieval quality on a real collection.

## Follow dependencies

`Graph(book).walk(key)` visits prerequisites breadth first. Use
`reverse=True` for dependents. Edge triples preserve the original
`(subject, relation, target)` direction. The default relationships are
`requires`, `derives_from`, `supported_by`, `implements` and `applies_to`.
For citations only, pass `relations=frozenset({"cites"})`.

The graph includes accessible proposals, rejected and invalidated claims
so a reviewer can inspect unresolved links. It excludes revoked nodes.
A link is an assertion by the author. Check review status separately.

A walk allows depth 0–32 and 1–512 visited nodes. Defaults are 3 and 100.
`truncated` means the window excluded at least one reachable node.
`boundary` records unresolved target keys already written in accessible
links. It conveys neither the target's existence nor its review status.
Starting from an unavailable key raises `KeyError`.

`Graph(book).cycles()` returns sorted cyclic groups of prerequisites.
It uses an iterative strongly connected component algorithm. The optional
`backend="networkx"` computes the same groups. The lower-level
`cycle_groups` helper accepts plain adjacency maps, counts self-loops
and treats target-only vertices as sinks. Notebook claims disallow
self-links. A component can contain several cycles.

## Choosing an engine

| Backend | Method | Requirements and limits |
| --- | --- | --- |
| `core` | Exhaustive term counts with inverse document frequency and saturating term frequency | Python standard library |
| `fts5` | SQLite BM25 over hex-encoded literal terms | Python's SQLite must include FTS5 |
| `bm25` | rank-bm25 BM25Plus with zero delta | `retrieval` extra, scans in-memory arrays |
| `tantivy` | Tantivy term queries with optional clauses | `retrieval` extra, native in-memory index with a 16 MB writer budget |
| `latent` | NumPy SVD on normalized TF-IDF, cosine threshold 0.2 | `retrieval` extra, 128 claims and 2,048 unique terms maximum |

Pass the backend to `Index(book, backend="fts5")`, for example.
Use the `graph` extra for NetworkX where supported. A missing optional
engine raises `RuntimeError` when needed for a nonempty selection.
Scores have different scales. The latent projection learns only from
the selected notes. It may return a related or spurious hit with
`matched=()`. A wholly unknown query yields no projection.
Treat rankings as suggestions for inspection.

## Reproduce the offline comparison

Run in an installed environment. With only the core installed, the
report marks missing backends as unavailable. A locked environment with
the `graph` and `retrieval` extras exercises all optional paths on supported
platforms. Installing dependencies may require a download. The trial
itself creates a temporary synthetic notebook, prints JSON and removes
the notebook. No provider key, model download or network access is used.

```sh
python -m quant_solution.research.retrieval_trials --repeats 5
python -m unittest discover -s tests -p test_graph.py
python -m unittest discover -s tests -p test_search.py
```

[The trial](../src/quant_solution/research/retrieval_trials.py) defines
24 invented exercises, including six distractors, and fixed relevance
labels by query intent. It runs actual document ingestion, line extraction,
proposal and acceptance. Labels are separate from tokens and ranking code.
The JSON includes all top-three lists and a fingerprint of the corpus and
judgments. Every repeated build must return the same order in that run.

The 12 positive queries contribute equally to each metric. Precision
uses three slots even when fewer hits return. Recall divides by the
number of relevant notes. Reciprocal rank uses the first relevant hit
in the first three, or zero for a miss. The two negative queries are
reported separately.

### Observed example

One local CPU run used CPython 3.13.1, five repetitions and one thread
for each of OpenMP, OpenBLAS, MKL and Rayon. Each engine was warmed up
before five rebuilds and 70 timed public queries. The table shows
medians except for the nearest-rank 95th percentile.

| Engine | P@3 | Recall@3 | MRR@3 | Rebuild ms | Query ms | Query p95 ms | Scoring µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Core | .694 | .833 | 1.000 | 10.29 | 10.59 | 13.73 | 14.10 |
| SQLite 3.45.3 FTS5 | .694 | .833 | 1.000 | 10.51 | 10.07 | 11.85 | 19.60 |
| rank-bm25 0.2.2 | .694 | .833 | 1.000 | 10.31 | 7.92 | 10.82 | 25.20 |
| Tantivy 0.27.0 | .694 | .833 | 1.000 | 12.29 | 8.78 | 12.10 | 9.95 |
| NumPy 2.6.0 latent | .611 | .750 | .958 | 9.58 | 7.71 | 11.30 | 12.55 |

All lexical engines picked the same top threes. The latent projection
ranked a vendor call above both option exercises for “call option quote”.
Every engine returned unrelated financial notes for “orchard yield” and
correctly abstained on “quasar telescope”. The core remains a reasonable
default for small collections.

The public query timing includes notebook replay, two access checks,
selection, ranking and hit construction. Scoring times isolate just the
warm engine call with pre-tokenized terms. Rebuilds of this small corpus
peaked at approximately 139–193 KiB of traced Python allocations.
`tracemalloc` ran separately from wall timing. It misses native buffers,
so these numbers cannot establish a process memory budget. The fixed
engine order, operating system load and tiny corpus limit comparisons.
No real collection, cold start or production throughput was evaluated.

The graph trial separately measures component detection on the same
2,000 vertices and 2,000 directed edges for both engines. Each found
all three planted cyclic groups. The core took 2.31 ms and NetworkX 3.7
took 5.09 ms at the median, including graph construction from adjacency
lists. Their measured peak Python allocations were about 395 KiB and
1,411 KiB respectively. This timing excludes notebook reads.
[The graph tests](../tests/test_graph.py) independently check all 512
three-vertex directed graphs against transitive closure.

## Consistency during use

Search and graph calls check permissions for every contributing record
again before returning. A new permission ruling or notebook event during
the operation also requires a retry, including when a withdrawal was
immediately replaced. This conservative check can interrupt a search for
an unrelated change. A fresh call can proceed with the latest approvals.

The index uses a sorted key order to keep a tied latent projection stable
across insertion orders. Numerical libraries can still differ across
platforms. Low-level cycle checks take at most 16,384 short lowercase
identifiers and 131,072 directed edges in tuples. Traversal takes at most
4,096 keyed entries and rejects a key that disagrees with its claim.
Use Graph and Index with a Notebook to enforce local grants. A bare map
or adjacency table carries no proof of authorization.
