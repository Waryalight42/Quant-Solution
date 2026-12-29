# Offline scholarly client trials

Keep the existing queue and provider transport for new acquisitions. They enforce
per-request authorization, a byte budget and explicit pagination. The two
converters in `quant_solution.research.client_trials` are useful when another
tool has **already materialized** one authorized page. Neither converter imports
an SDK, contacts a provider or installs anything.

## Using an existing result

```python
from quant_solution.acquisition.pipeline import Catalogue
from quant_solution.project import encode
from quant_solution.research.client_trials import SIZE, fixture, from_habanero

# A fresh synthetic dictionary has the shape of a single Crossref.works result.
response = fixture("crossref")
body = encode(response).encode()
page = from_habanero(response, size=SIZE, source=body)
catalogue = Catalogue()
for record in page.records:
    catalogue.add(record, "synthetic orchard trial")
print(len(catalogue.history()), page.source_checked)  # 4 True
```

For an eager PyAlex result, use `from_pyalex(response, size=requested_size)`.
Preserve the result object's `meta` field. A plain list has lost the envelope.
Pass the **requested** page size so short-page handling matches the existing
cursor parser. Supply one Crossref dictionary to `from_habanero`. A batch,
generator or paginator is rejected.

The converters return ordered validated records and a possible continuation
cursor. They finish the entire page before returning any rows. A cursor grants
no permission to resume. The caller remains responsible for source access and
for recording the original query. The converters cannot reconstruct past HTTP
status codes, costs, timeouts or authorizations.

The optional `source` argument accepts the original JSON response bytes, up to
the transport's 2,000,000-byte cap. It runs the project's strict decoder and
checks normalized records in order and the effective cursor against the SDK
projection. `source_checked=True` means those checks passed. This says nothing
about omitted fields, authenticity or rights. Reserializing an SDK result cannot
recover discarded duplicate keys. The example generates bytes from an invented
fixture only. Without the original bytes, leave `source` unset and retain the
default `source_checked=False`.

## Package decisions

All three release wheels included MIT license texts. No SDK code is vendored.
Preserve upstream copyright and permission notices if redistributing these
packages. The package counts include each client and its resolved dependencies
in the separate Windows CPython 3.13.1 experiment. The combined installation
contained 38 distributions. Counts can change as transitive versions change.

| Distribution | Packages | Mocked behavior and decision |
| --- | ---: | --- |
| [PyAlex 0.21](https://pypi.org/project/pyalex/0.21/) | 6 | The eager search preserved all four records, their order, the timeout flag and the cursor. A one-page adapter is useful. The observed request used `per-page` where the local planner uses `per_page`. The test compares the decoded parameter values after accounting for this spelling. |
| [Habanero 2.9.2](https://pypi.org/project/habanero/2.9.2/) | 12 | The bibliographic query and page size matched the local planner. The default cursor path requested a second mocked page and returned a list. With `cursor_max=0`, one call returned one compatible dictionary. Keep only single-page conversion. |
| [OpenAlex Official 0.3.3](https://pypi.org/project/openalex-official/0.3.3/) | 24 | The CLI's internal `OpenAlexAPIClient.list_works` preserved raw rows and cursor. Complete and timed-out pages became indistinguishable. Its listing signature takes a filter instead of a search argument and puts the key field in request parameters. The test supplied an empty value in an injected fake session. Keep this client experimental and isolated. |

[OurResearch's project](https://github.com/ourresearch/openalex-official) describes
a bulk-download CLI. Its installed distribution metadata reported 0.3.3 while
the module's version string reported 0.3.2. Tests select by distribution
metadata. The similarly named [openalex 0.1.0](https://pypi.org/project/openalex/0.1.0/)
describes itself as unofficial and was excluded.

The official CLI brought in `aiobotocore` and `botocore`. Both resolved versions
required `python-dateutil<3`, and the trial selected 2.9.0.post0 while the
project lock at trial time held 4.0.0. Keep the optional experiment separate
from the shared lock. There is no runtime dependency change for either converter.

## What was exercised

Nine tests passed with the three pinned clients installed. Three core tests
also pass without them. The other six skip unless their corresponding release
is present. The tests substitute in-memory HTTP responses and guard against
socket connections, name resolution and datagram sends. They exercise the
actual client methods, with no API credentials or live requests.

- All three clients encountered HTTP 429 and malformed JSON fixtures. The
  official listing raised its credit-exhaustion exception on a zero-remaining
  header. The test makes no claim about a real account's remaining allowance.
- PyAlex and Habanero both decoded a duplicate title key into an ordinary
  result. Providing the original bytes made the strict decoder reject each.
  Invalid final rows, changed order, changed cursors and incomplete envelopes
  are covered separately.
- The official listing produced identical values after flipping the timeout
  flag. This is why no converter accepts its raw work list as a complete page.

## Synthetic ranking control

Run `benchmark()` from the same module. It emits the fixture fingerprints,
rank orders and metrics, then checks catalogue replay by counting observations
and DOI groups. Four invented works appear in both pages. The fixtures mark
works 2 and 4 relevant by construction. Work 2 uses synonyms and shares none
of the query terms. Work 1 has a retraction flag in the OpenAlex fixture.
Its absence from the other page is no assurance of publication status.

| Constructed order | Work labels | Precision at 2 | Recall at 2 | First relevant rank |
| --- | --- | ---: | ---: | ---: |
| OpenAlex fixture | 1, 2, 3, 4 | 0.5 | 0.5 | 2 |
| Same rows by title overlap | 1, 4, 3, 2 | 0.5 | 0.5 | 2 |
| Crossref fixture | 2, 4, 3, 1 | 1.0 | 1.0 | 1 |
| Same rows by title overlap | 4, 1, 3, 2 | 0.5 | 0.5 | 1 |

The control sorts by the number of distinct case-folded query words present
in the title, retaining input order on ties. Work 2 fell from first to fourth
in the second example. Retain source order and expose any reranking separately.
These hand-constructed orders cannot estimate real provider relevance.
Replaying both pages produced eight provider observations and four DOI groups.

## Repeating the optional trials

The following PowerShell commands use a separate environment from the project
root. Use a fresh location if it already exists. The first two commands may
access public package infrastructure. Only wheels are requested. The trial
pins the clients and leaves transitive versions to the resolver.

```powershell
uv --no-config --cache-dir .local/client-trials/cache venv --no-project --no-python-downloads --python 3.13 .local/client-trials/env
uv --no-config --cache-dir .local/client-trials/cache pip install --python .local/client-trials/env/Scripts/python.exe --no-python-downloads --only-binary :all: --default-index https://pypi.org/simple --keyring-provider disabled pyalex==0.21 habanero==2.9.2 openalex-official==0.3.3
uv --no-config --offline pip check --python .local/client-trials/env/Scripts/python.exe
$env:PYTHONPATH = "src"
.local/client-trials/env/Scripts/python.exe -B -m unittest discover -s tests -p test_client_trials.py -v
.local/client-trials/env/Scripts/python.exe -B -c "from quant_solution.research.client_trials import benchmark; print(benchmark())"
```
