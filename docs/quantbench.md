# QuantBench

QuantBench replays small synthetic exercises through the public software on one
machine. It uses ephemeral local projects, no service calls and no supplied
documents. It never runs an OCR model. Treat these results as regression checks
on invented data. They cannot estimate real-world discovery coverage, financial
risk, extraction accuracy or review effectiveness.

## Run locally

Use Python 3.12+ with the package installed or `src` on `PYTHONPATH`.
Choose a trusted local temporary directory with enough space for the disposable
database and child workers. All trials run serially. Use a dedicated process
with no active Python memory trace.

```sh
python -m quant_solution.research.quantbench --repeats 3
python -m quant_solution.research.quantbench --repeats 3 --json
python -m quant_solution.research.quantbench --optional --repeats 3
python -m unittest discover -s tests -p test_quantbench.py -v
```

The five default cases need only the standard library. With `src` on
`PYTHONPATH`, add `-S` before `-m` to exercise that path without site packages.
The optional checks use the project's math and layout extras and the ReportLab
quality dependency. QuantBench performs no installation. Each absent dependency
is reported by name. A present but broken backend fails its trial.

The CLI prints one summary or JSON object to standard output. Exit codes are
0 for a full pass, 1 for failed checks and 2 for partial coverage. Invalid
arguments also use the standard argument parser's exit code 2. A case is
`changed` if its repeatable counts differ from the frozen expectation,
`unstable` if its counts vary, `error` for an execution or contract failure
and `skipped` for missing optional packages. A failed case takes precedence
over skipped ones. Treat any unexpected change, even a better result, as a
reason to inspect the case before changing its baseline.

## What runs

| Case | Workload per repetition | Evidence checked |
| --- | --- | --- |
| `pipeline` | One dossier | A paginated OpenAlex and Crossref replay, interrupted reservation, reopen and authorized retry, identity resolution, extraction and calculation |
| `malformed` | Seven provider responses | Duplicate JSON keys, nonfinite value, unexpected root, invalid encoding, truncation and two bad records after valid prefixes |
| `math` | Nine claims | Exact arithmetic, sign and exponent errors, a negative counterexample, singularities, finite agreement and unit constraints |
| `numerical` | Eight problems | NPV, par and zero-coupon bonds, mean and ratios, including three refused cases |
| `quantimpact` | Nine observations | Ranked and shuffled review under equal budgets, with a separate unit-evidence ablation |
| `symbolic` | Three claims, optional | A polynomial identity, a square-root counterexample and a removable singularity |
| `native_pdf` | Fourteen formula targets, optional | Exact native text, page-coordinate localization and false alarms on an independently labelled PDF |

The pipeline counts five distinct observations, three versions and two works.
It preserves a year revision, correction and preprint link. The first attempted
request remains uncertain in the audit. Four attempts cover interruption and
completion. Replaying the completed project adds no attempt. Download remains
denied. An independently authored local note references the latest catalogue
observation. The exercise grants storage first, verifies that extraction is
denied, then grants extraction for that note alone.

The scorer checks six line positions, raw formulas and spans against two prose
controls. The extracted assets and liabilities give 450 / 300 = 1.5, contradicting
the note's reported 0.15. Those readings enter a three-row QuantImpact review.
One review resolves one of two decision reversals. The remaining ratio agrees
with a transcribed asset value of 60 where the original amount was 600.
Internal agreement cannot catch that wrong input.

The numerical reference for the cash flows −100, 60 and 60 discounted by
10% is 500/121. Discounting 1,000 by 10% twice gives 100000/121. Both registered
implementations must match the rational references within relative and absolute
tolerances of `1e-12`. Zero liabilities, a rate of −1 and an incomplete bond
request must withhold a value. The math case distinguishes omitted units from an
explicit but empty unit declaration. Finite agreement alone earns no proof credit.

## Freeze and comparison

`manifest()` returns per-case units, counts, package requirements and SHA-256
digests of the inputs and reference data. The label digest covers the independent
references and the expected aggregate counts. Aggregate counts include observed
baseline behaviour such as which mistakes a fixed shuffle corrects. The
implementation uses sorted, compact UTF-8 JSON with finite numbers. The full
digest also covers order, schema and the seed 1729. The input digest for the
PDF covers a predeclared file hash, which the optional trial checks against
the newly rendered bytes. A different renderer can change those bytes.

| Workload | SHA-256 |
| --- | --- |
| Core | `ee416269432054f73963743e4b30c2a99976d30f5db35557ead700fb6b3ae384` |
| With optional cases | `70cbfb990694cb4e7a353200e3d9624c85ae58641c1c2013386a882f1bfa63a1` |

A change to the bundled data fails planning until reviewed. Check the inputs,
independent answers, scoring and measured behaviour before updating the bundle
digest, manifest tests and these identifiers together. Never refresh references
automatically from a system under evaluation. A fingerprint detects drift.
It provides no assurance about authorship or the code version. Record the
revision alongside any report used for a release decision.

```python
import json
from quant_solution.research import quantbench

before = quantbench.run(repeats=3)
saved = json.dumps(before, allow_nan=False)
after = quantbench.run(repeats=3)
print(quantbench.summary(after))
print(quantbench.compare(json.loads(saved), after, max_slowdown=0.25))
```

Compare trusted reports from the same machine under similar load. The comparator
requires identical manifests, repeat counts and captured environments. It
recomputes summaries from the saved samples and separates newly failing cases,
current failures, improvements and skips. Timing ratios use current divided
by prior median for passing pairs only. Setting `max_slowdown=0.25` flags a
median increase above 25% and requires at least three repeats. Without that
argument timing is informational. Matching coarse environments cannot establish
that two reports came from identical hardware.

## Example measurements

One local run on 64-bit Windows with CPython 3.13.1 and SQLite 3.45.3 passed
all seven cases over three repetitions. It used SymPy 1.14.0, ReportLab 5.2.0,
pypdf 7.4.2 and pdfplumber 0.11.11. Timing and memory vary with cache state,
dependency versions and machine load.

| Case | Median ms | Items/s | Peak Python bytes | Trial files in bytes |
| --- | ---: | ---: | ---: | ---: |
| Pipeline | 300.931 | 3.32 | 152819 | 102400 |
| Malformed | 0.407 | 17207.47 | 6791 | 0 |
| Math | 4.436 | 2028.63 | 59500 | 0 |
| Numerical | 10.082 | 793.50 | 25154 | 0 |
| QuantImpact | 4.514 | 1993.62 | 42746 | 0 |
| Symbolic | 1552.482 | 1.93 | 45846 | 0 |
| Native PDF | 1103.010 | 12.69 | 8846128 | 0 |

All seven malformed responses were rejected with no partial records. The math
case matched all nine labels, including three unresolved cases. Both native PDF
readers preserved 14 of 14 formulas, with 14 correct position matches and zero
false alarms in the geometry-aware reader.

The nine-observation review contains five material errors, one missing result
and three accurate controls. Three prioritized reviews corrected three errors.
Three shuffled reviews corrected one. Removing unit evidence retained three
resolved reversals at this budget. Full review corrected five issues with
unit evidence and four without. This small constructed example uses one
shuffle and known thresholds. It supports no general ranking or causal claim.

Timing spans the case callback including any child startup, scoring and
database work. It excludes creation of the scratch directory, file accounting
and cleanup. Throughput divides case size by the median duration. There is no
discarded warm-up. Every trial has a fresh directory, but the interpreter and
its caches persist. Peak bytes use `tracemalloc` in the parent during the
callback. Native allocations, child memory and total process RSS are outside
this measure. File size sums regular files left inside the trial directory at
the end of the callback. It misses transient scratch space and filesystem
overhead. Both byte columns show the largest value over the repetitions.

## Extend the suite

```python
from quant_solution.research.quantbench import Case, Trial, run

values = (4, 7, 12, 17)
answers = (True, False, True, False)

def parity(trial: Trial) -> dict[str, int]:
    observed = tuple(value % 2 == 0 for value in values)
    return {"correct": sum(a == b for a, b in zip(observed, answers, strict=True))}

extra = Case("parity", "integer", len(values), values, answers, {"correct": 4}, parity)
assert run(repeats=1, extensions=[extra])["results"]["parity"]["status"] == "passed"
```

Supply up to 32 explicit trusted callbacks. Each receives only the disposable
directory and seed. Keep scoring references separate from the method under
test. Use JSON-compatible synthetic inputs and labels. Give each case a unique
lowercase name, workload unit, item count and expected nonnegative integer
metrics. Use `requires=("package",)` for a distribution that must be present.
The harness never discovers or downloads extensions. It provides no sandbox,
network isolation or timeout for arbitrary callback code.

Reports include case and metric names, counts, digests, coarse platform,
interpreter, SQLite and requested distribution versions. They omit raw
documents, hostnames, user names, paths, environment variables, exception
messages and package build suffixes. Use public, nonsensitive identifiers
and examples even for extensions. A hash can disclose a predictable input
through comparison. Review any saved report before sharing it.
