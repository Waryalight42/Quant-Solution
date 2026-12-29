# Can a close match mislead the reviewer?

This small search exercise asks for two records at most. It tests whether
a second suggestion deserves attention and whether an index built before
a withdrawal still respects the current evidence. All examples are
invented. The software does no training, calls no services and keeps no
project after the run.

## Replay

With the package installed, run the following in a fresh process.

```sh
python -B -m quant_solution.research.search_holdout
```

From a checkout put `src` on `PYTHONPATH` and use a direct, writable
temporary directory. Standard-library search is always tested. An SQLite
build with FTS5 enables the second baseline. Install the optional
`retrieval` extra separately for the other three. For comparable resource
limits set `RAYON_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS` and
`OPENBLAS_NUM_THREADS` to `1` before launching Python.

The JSON report includes per-query ranks, expected answers, predeclared
misleading alternatives, paired counts and timings. A missing optional
backend has `available: false` and no scores. An unexpected failure in an
installed engine stops the trial. A returned hit that fails provenance
checks is counted and its identifier replaced by null. A nonzero violation
count makes the module command fail.

## What was fixed before scoring

The [fixture and scorer](../src/quant_solution/research/search_holdout.py)
use 15 visible claims, five access controls and 18 queries unrelated to the
earlier [ranking exercise](retrieval.md). A reviewer question can have
two relevant explanations, including an illustrative worked example with
different wording. Ten positive queries cover five teaching topics. Eight
other queries have no supported record in the visible set. Two of these
have strong lexical distractors, one is unrelated and five target the
controls. The manual labels are judgments about topical relevance, not
proof that a passage establishes a conclusion.

Each engine builds on 19 accepted claims. One has already been excluded
by an explicit denial of indexing. Then the study revokes one indexing
grant, withdraws extraction for another source and its dependent claim,
and revokes a review. It checks that the exact 15 intended accepted
revisions remain. Each existing index receives all 18 queries once in
the frozen order, through the public search API, without a manual rebuild
between the withdrawals and scoring. A valid result must match the
visible key, approved token, statement, kind and current status.

The following SHA-256 values use the package's canonical JSON encoder
and were fixed before the first result.

| Input | SHA-256 |
| --- | --- |
| Ordered notes and access scenarios | `dcf1bb314a3ec4ed1534af9db28da37ed5410ccd8fc9a12cc4f56b63fcfc02f7` |
| Queries, relevant records and misleading alternatives | `c5631cc81a398fa1d4f11a102179807dd9656cba231ab3f0595a4421748ca6f0` |
| Status, budget and withdrawal schedule | `a7015df0df92e7de2c1f8fce8adcb2b30e1b6c7947b5722c03f202c8da9486fe` |

## Observed results

One sequential Windows run under CPython 3.13.1 used one thread per
compute library. The first two quality columns count relevant first hits
among ten positive queries and relevant hits in the top two among twenty
expected query-record pairs. Misleading hits count only the specifically
flagged alternatives over **all** queries. Other unrelated returns are
possible. The latency column gives the median of 18 wall-clock query
times including permission checks. Initial index creation is excluded.
The first call includes any refresh needed after withdrawal.

| Engine | First hit | Recall at 2 | Misleading / returned | Correct abstentions | Median ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Core 3.13.1 | 10/10 | 13/20 | 9/23 | 6/8 | 8.407 |
| SQLite FTS5 3.45.3 | 10/10 | 13/20 | 9/23 | 6/8 | 8.448 |
| rank-bm25 0.2.2 | 10/10 | 13/20 | 9/23 | 6/8 | 8.424 |
| Tantivy 0.27.0 | 10/10 | 13/20 | 9/23 | 6/8 | 11.083 |
| Latent projection, NumPy 2.6.0 | 9/10 | 11/20 | 10/24 | 6/8 | 9.859 |

All engines returned something for every positive query and all missed
the two difficult abstentions. A query about employee salary surfaced
turnover. A speed-limit question surfaced average-speed examples.
Even a correct first hit can have a misleading neighbor. For straight
line depreciation the second result explicitly rejects that method.
For equal-distance travel, the latent projection ranked equal-time
travel first. None of the 116 returns across the five engines failed
the receipt and visibility checks.

This trial gives no reason to switch the default ranker. It exposes a
need for explicit checks of qualifiers, negation and unsupported
questions. Search results alone cannot authorize an answer. The set is
small and hand-labelled, has related pairs of intents, and uses the same
cases for all engines. The 90 queries across engines are not independent
samples. No statistical speed advantage or real-world quality estimate
can be inferred. Future changes should use a **new** held-out collection.
Keep these now-visible cases for regression checks.
