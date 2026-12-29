# Screening order and bibliography interchange

The offline trial compares ways to allocate a fixed number of human
reviews. It also checks how much metadata survives a narrow transfer to
CoLRev. Neither operation changes the source catalogue. No reviews are
automatically accepted or rejected.

## What the comparison showed

Two invented searches each contain 18 distinct records. One known positive
and one known negative start each run. Six of the remaining 16 records qualify.
The trial presents those 16 in their original order, reverse order and an
order determined by a title digest. Each method receives the same seeds and
order. The table counts qualifying records found at each additional budget
across both topics and all three orders.

| Method | After 3 reviews | After 6 | After 9 | Recall after 9 |
| --- | ---: | ---: | ---: | ---: |
| Input order | 5 | 11 | 18 | 50.0% |
| Query term overlap | 1 | 11 | 16 | 44.4% |
| Signed term feedback | 9 | 21 | 27 | 75.0% |
| ASReview, titles | 6 | 18 | 24 | 66.7% |
| ASReview, titles and abstracts | 12 | 21 | 24 | 66.7% |

Each column has 36 possible hits across six runs. The runs repeat the same
12 qualifying candidates in different orders. These are correlated
observations. They do not establish a real-world accuracy advantage.
ASReview with abstracts found more relevant records early. By six reviews
the lightweight feedback method had caught up. By nine it found three more
hits across the repeats. Plain query overlap sometimes promoted distractors
that reused the search terms.

Run the ASReview trial in a **dedicated single-threaded process**. Its
optional dataset loader otherwise installs a global HTTP cache and creates
a SQLite file in the working directory at import. This adapter temporarily
suppresses cache installation during import. It cannot undo an earlier
import in another library. Use a fresh interpreter and a temporary working
directory. The trial only supplies in-memory records.

The underlying topic results show why keeping the methods separate matters.
Each triplet below gives hits after 3, 6 and 9 reviews for a single topic.
The adaptive methods gave the same counts in each presentation order.

| Inclusion rule | Feedback | ASReview titles | ASReview with abstracts |
| --- | --- | --- | --- |
| Forecast a future corporate credit downgrade | 2, 4, 5 | 1, 2, 4 | 2, 4, 4 |
| Compare option hedge policies with trading costs | 1, 3, 4 | 1, 4, 4 | 2, 3, 4 |

An event study after a downgrade and a fee-free hedge comparison are negative
controls. The trial uses independently authored labels, including cases in
which the abstract changes how a title should be interpreted. It has no
independent human adjudication. A second reviewer, permissioned real records,
more topics, varying prevalence and multiple seed selections would be needed
before choosing a default.

### Reproduce the checks

Run from the project root with the package available on the Python path.
The first two commands need only the core installation. The third requires
the separate optional environment below.

```sh
python -m quant_solution.research.screening_trials
python -m unittest discover -s tests -p test_screening_trials.py -v
python -m quant_solution.research.screening_trials --asreview --colrev
```

Each optional flag can run independently. The JSON includes per-run selections,
precision and recall at each budget, fixture hashes, package versions and the
aggregate hits. Precision divides hits by additional reviews. Recall divides
hits by the six unseeded positives. Scores exclude the two seeds. Both methods
that learn from decisions see each new label only after selecting that record.
ASReview fits the vocabulary and inverse document frequencies on the whole
unlabeled text pool including seed texts, then trains only on revealed labels.
The query-overlap and feedback controls use title and abstract. The latter
scores binary term vectors against the difference between positive and negative
class means, normalizing for the number of distinct terms. Ties keep input order.

The two fixtures lock topic, query, texts and labels by SHA-256.

| Topic | Digest |
| --- | --- |
| Corporate debt | `58810646e588dc603633d27b79bc337d88ac9dbf12d74522e9a0176ca508ddba` |
| Hedge costs | `90d23f684e0b81d18ff6a3fa3b2a8a4dfd18f230d00539d505cca5c78089e678` |

## Reuse the adapters

```python
from quant_solution.acquisition.contracts import Record
from quant_solution.research.screening_trials import prioritize

batch = [
    Record("demo", "a", "Trading expenses", kind="article"),
    Record("demo", "b", "Crop yields", kind="article"),
    Record("demo", "c", "Costs of rebalancing", kind="article"),
]
decisions = {batch[0].key: True, batch[1].key: False}
abstracts = {batch[2].key: "Trading expenses under monthly rebalancing."}
order = prioritize(batch, decisions, abstracts=abstracts, method="feedback")
assert order == (batch[2].key,)
```

- Supply a list or tuple of up to 200 article records, explicit Boolean
  decisions keyed by `record.key` and any separately authorized abstracts.
  Titles are capped at 1,024 characters and abstracts at 4,096. No abstract is
  inferred from a link. The ranker returns only unreviewed keys.
- `received`, `overlap` with `query=...` and `feedback` need no optional
  import. `asreview` uses the upstream `ActiveLearningCycle` with `Tfidf`,
  `NaiveBayes` and `Max`. Both adaptive methods need one example of each
  class. The adapter refuses bad inputs and unsupported package versions.
  It never substitutes a different method. Resolve duplicate keys, shared
  DOIs and retractions or notices separately. Different DOI-less records can
  still describe the same work.
- `colrev_bib(batch)` returns `bibtex` and a local `key_map`. CoLRev indexes
  generated IDs, bibliography-io writes and reparses BibTeX in memory, and
  CoLRev restores structured origins and `md_retrieved` status. The adapter
  compares every projected field before returning. The map retains provider
  keys. Digest-based IDs do not anonymize the bibliography.
- The projection covers article type, title, DOI, year and journal when
  available. Generated IDs, origins and initial status support interchange.
  It omits author names, abstracts, links, revision history and review
  decisions. Fields with control characters or unsupported TeX syntax are
  refused. Treat the returned text as metadata. Do not execute it as TeX.
  This is an in-memory transfer check, with no project import or Git operation.
- The two 18-record exports measured 8,465 and 8,444 UTF-8 bytes. Both
  round-tripped exactly for the stated fields. A separate bibtexparser 2.1.1
  parse verified all 36 entries. bibliography-io rejected JSON writing.
  Importing CoLRev's full record module in the narrow environment required
  another package, `dictdiffer`. Neither full application was validated.

## Dependencies and isolation

[ASReview 3.3](https://pypi.org/project/asreview/3.3/) declares Apache-2.0
and Python 3.11+. Its [active-learning API](https://asreview.readthedocs.io/en/stable/technical/reference/asreview.ActiveLearningCycle.html)
supports separate feature extraction, training and ranking. ASReview requires
`rispy~=0.9.0`, incompatible with this project's bibliography extra. Its
import registers an SQLAlchemy event handler and also loads dataset clients.
Use a dedicated interpreter. The command installs the project's offline audit
hook before optional imports and limits CPU threads. During testing the guard
blocked urllib3's IPv6 loopback bind probe. No requests, datasets, servers or
external connections were used. Direct Python imports do not install a global
audit hook. Use trusted packages in an offline environment. The hook cannot
isolate arbitrary native code.

[CoLRev 0.17.0](https://pypi.org/project/colrev/0.17.0/) is MIT licensed
and specifies Python 3.10 through 3.13. Its standalone record helpers worked
with [bibliography-io 0.4.0](https://pypi.org/project/bibliography-io/0.4.0/),
also MIT licensed. These imports avoided the full Git, Docker, PDF and
language-detection stack. No library source or wheel is redistributed.

The component trial used CPython 3.13.1 on Windows x64. It downloaded 22
verified wheels (17,830,168 bytes) and package metadata (15,099,117 bytes).
Existing numerical dependencies were reused. The following pins describe
the narrow test environment, including the independent parser. They are
**incomplete for the full applications**. Use a separate environment for
component testing. With a matching pre-populated wheel directory, the pins
can be saved as a requirements file and installed there with
`python -m pip install --no-index --find-links wheels --only-binary=:all: --no-deps -r screening.txt`.
The isolated package set is outside the project's default lock and needs
its own dependency and license review before distribution.

```text
asreview==3.3
attrs==26.1.0
bibliography-io==0.4.0
bibtexparser==2.1.1
cattrs==26.2.1
certifi==2026.11.20
charset-normalizer==3.5.3
cloudpickle==3.1.3
colorama==0.4.6
colrev==0.17.0
filelock==4.7.0
idna==3.22
joblib==1.6.0
jsonschema==4.26.0
jsonschema-specifications==2025.9.1
narwhals==2.31.0
numpy==2.6.0
packaging==26.4
pandas==2.3.3
platformdirs==4.16.0
pyalex==0.21
pylatexenc==2.12
python-dateutil==4.0.0
pytz==2026.6
pyyaml==6.0.5
referencing==0.37.0
requests==2.34.2
requests-cache==1.4.0
rispy==0.9.0
rpds-py==2026.12.2
scikit-learn==1.10.0
scipy==1.18.1
six==1.17.0
sqlalchemy==2.1.10
synergy-dataset==2.3
tabulate==0.10.0
threadpoolctl==3.8.0
tqdm==4.70.2
typing-extensions==4.16.0
tzdata==2026.6
url-normalize==4.1.0
urllib3==2.8.1
```
