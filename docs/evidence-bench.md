# Benchmarking evidence discovery

These [QuantBench](quantbench.md) extensions replay existing synthetic
[identity](identity.md), [retrieval](retrieval.md) and
[investigation](investigation.md) trials. The examples have been used in
development. They are suitable for regression checks. Generalization to an
unseen collection has not been tested.

## Run

Use a local temporary directory and one thread per numerical library.
Set `RAYON_NUM_THREADS=1` for Tantivy. The first command uses the standard
library and includes the five default QuantBench cases. The second adds the
`matching` and `retrieval` integrations, if already installed. No downloads
or live queries occur.

```sh
python -m quant_solution.research.evidence_bench
python -m quant_solution.research.evidence_bench --matching --compare fts5 --compare bm25 --compare tantivy --compare latent --repeats 3 --json
```

Exit 0 means every selected check passed, 1 indicates failure and 2 denotes
partial coverage or a usage error. Missing Python distributions are named
in skipped cases. Request `fts5` only with a SQLite build that supports it.
An explicitly selected but unavailable SQLite engine fails its check. Each
optional case runs independently. Missing extras leave core checks enabled.

```python
from quant_solution.research.evidence_bench import cases
from quant_solution.research.quantbench import manifest, run, summary

selected = cases(matching=True, alternatives=("fts5",))
print(manifest(extensions=selected)["sha256"])
report = run(repeats=1, extensions=selected)
print(summary(report))
```

The combined manifest for the first command is
`15dc57dbc46786d60a54d7c86ed4cb272e14f8ce20f0293d5608493d50f218f9`.
For the second it is
`df3cce65c515c59bc9921d8d53d5478df4f0e9bf46bb748d38c1502386e8e080`.
The extension checks its own catalog of inputs, references, limits, package
requirements and expected counts before planning and during execution.
The regular QuantBench manifests remain unchanged. After deliberate changes
review individual labels and recompute the affected digests. Keep old
results separate. Compare reports with identical options, repeats and
environments. Expected counts include known errors, so a pass alone says
nothing about fitness for use.

## Results from three repeats

One Windows CPU run used CPython 3.13.1 with SQLite 3.45.3, BibDedupe
0.12.0, pandas 2.3.3, rank-bm25 0.2.2, Tantivy 0.27.0 and NumPy 2.6.0.
All 13 cases matched expected counts on every repetition.

| Case | Median ms per whole replay | Peak Python bytes | Retained file bytes |
| --- | ---: | ---: | ---: |
| Literal identity | 7.039 | 37,606 | 0 |
| Literal with BibDedupe and warning | 1,444.701 | 155,658 | 0 |
| Both investigation strategies | 2,552.483 | 240,673 | 0 |
| Retrieval, core | 1,488.482 | 1,159,200 | 135,168 |
| Retrieval, FTS5 | 1,414.185 | 175,111 | 135,168 |
| Retrieval, rank-bm25 | 1,464.423 | 5,463,575 | 135,168 |
| Retrieval, Tantivy | 1,594.954 | 333,903 | 135,168 |
| Retrieval, latent | 1,493.206 | 228,722 | 135,168 |

These timings include fixture construction, validation and scoring under
Python allocation tracing. The matching run also includes a subprocess.
Each search trial builds a fresh notebook, rebuilds its index and measures
public queries as well as a scoring pass. See the individual trials for
timings of narrower operations. Peaks exclude child processes and native
allocations. File counts capture bytes left in the trial directory before
cleanup. The investigation trial removes its own temporary workspace
before returning, so its zero does not imply zero disk use.

### Duplicate suggestions

Of 66 possible pairs across 12 records, four represent the same edition.
Literal matching found two, with no extras. BibDedupe found all four,
with two extras. A warning based on title tokens flagged both extras.
That warning was added after the issue was observed. Treat it as an
exploratory diagnostic. The trial preserved all 12 versions and made no
merge decisions.

### Retrieval

Each engine received the same 24 notes, 12 positive queries and two
negative controls. Ranking was capped at three hits. On positive queries
each lexical engine returned 25 relevant hits in 36 slots, with mean
recall 0.833 and mean reciprocal rank 1.000. Latent search returned
22 relevant hits, with mean recall 0.750 and mean reciprocal rank 0.958.
Every engine returned unrelated hits for one negative query. The negative
controls are scored separately. Each positive query has two or three
relevant notes, so both per-query fractions can be represented exactly
in sixths. Divide each total in sixths by 72 for its mean.

### Investigation

Both policies faced eight questions with five local requests, three leads,
depth four and 65,536 evidence bytes per question. Both used 31 requests,
found one omitted assumption, covered six publication families and abstained
on all four unsupported questions. Inspecting requirements first found
16 relevant document hits and supported all four answerable questions.
Inspecting related leads first found 14 hits and supported three. That is
7.75 versus 10.33 requests per supported answer across the entire fixture.
No external charges or independent human assessments were involved.
