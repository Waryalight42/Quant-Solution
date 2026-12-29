# Plan and review a search

A plan describes one page of bibliographic metadata. You can inspect the
request, replay a saved response or review a translation with no network
access. The examples below use invented terms and responses.

## Plan two pages offline

```python
from quant_solution.acquisition.queries import next_cursor, plan

first = plan("crossref", "clockwork orchards", size=1)
assert first.host == "api.crossref.org"
assert first.path == "/works?query.bibliographic=clockwork+orchards&rows=1&cursor=%2A"

page = {"message": {"items": [{"DOI": "10.99999/orchard"}], "next-cursor": "example+/="}}
token = next_cursor(first.provider, page, first.size)
if token is not None:
    second = plan(first.provider, first.query, cursor=token, size=first.size)
    assert second.path.endswith("cursor=example%2B%2F%3D")
```

Use plain text. Each service applies its own matching and ranking.
[OpenAlex search](https://help.openalex.org/api/searching/) covers titles,
abstracts and other indexed text. Crossref uses `query.bibliographic`.
Submitting the same words can produce different sets of works.

- Both providers accept 1–100 rows through this adapter. The default is 20.
- Supply 1–1,500 printable characters including a letter or digit. The
  encoded path and parameters must fit in 8,190 ASCII bytes.
- The planner rejects recognizable database syntax, including quoted phrases,
  field tags, uppercase Boolean operators and wildcards. It also rejects
  control characters, URL schemes and email addresses. This validation
  cannot detect all private text. Inspect the exact terms before sharing.
- Pass the opaque continuation token verbatim. The planner handles encoding.
  Keep the query and size fixed. The queue stops if a token repeats and the page makes no progress.
- An empty page or missing continuation ends a walk. A
  [short Crossref page](https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/)
  also ends it. Follow [OpenAlex's cursor](https://help.openalex.org/api/paging/)
  on a short, nonempty page. A timed-out OpenAlex page raises `ValueError`.
  Changing indexes and tied relevance scores can produce duplicates or gaps.
  Keep provider IDs and avoid claiming complete coverage.

## Review structured searches locally

Install the optional parser with `uv sync --locked --extra queries`. Package
installation may download files. These functions never submit a search.

```python
from quant_solution.acquisition.queries import lint, translate

assert "PARSE_0002" in lint('("orchard"[ti]')
source = '"clockwork orchard"[Title] AND "harvest"[ti]'
draft = translate(source)
assert draft == 'TI=("clockwork orchard" AND "harvest")'
assert lint(draft, syntax="wos") == ()
```

`lint` returns distinct diagnostic codes for a single PubMed or Web of
Science (`wos`) search. An empty tuple means the parser reported no issues.
Use the [upstream diagnostic definitions](https://github.com/CoLRev-Environment/search-query/blob/0.15.0/search_query/constants.py)
to interpret a code. Unsupported syntax can raise `ValueError`. The local
linter accepts up to 32 opening and 32 closing parentheses.

`translate` supports one direction, PubMed to Web of Science. Use distinct,
quoted title terms tagged `[ti]` or `[Title]`. Join terms with either
` AND ` or ` OR ` throughout. The adapter checks the source, runs the
upstream translator, verifies the exact title field, terms and operators,
then checks the target. Review the draft manually since databases index
different collections. No translated syntax is submitted to a REST provider.

We reject mixed operators, nested groups, proximity, wildcard and combined
fields. For example,
[PubMed's title/abstract field](https://pubmed.ncbi.nlm.nih.gov/help/#titleabstract-tiab)
includes author keywords. Expanding that field into title and abstract alone
would lose part of the search.

## Network access and limits

Only call `quant_solution.acquisition.adapters.transport.fetch` with
`online=True` after approving the destination, terms and possible costs.
This low-level function returns bytes for one page. The caller controls
pacing and retry decisions. Use the job queue for durable accounting.
The query and cursor are readable in `Request.path` and are sent to the
selected provider. The plan contains no API key. Avoid logging request
paths, headers or responses.

| Service | Caller responsibilities |
| --- | --- |
| [Crossref public pool](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/) | Serialize searches with at most one per second. This adapter sends an application identifier and omits personal contact details. It rejects API keys. |
| [OpenAlex](https://help.openalex.org/api/authentication/) | The first page can use the anonymous network budget. For later pages, pass the user's own key through the `api_key` argument. The adapter sends a bearer header only to OpenAlex. Check the account budget and [current costs](https://help.openalex.org/access/pricing/) first. |

The adapter rechecks the plan and opens one HTTPS connection to the
provider's fixed works endpoint. It reads no saved credentials and follows
no redirects. It rejects encoded bodies other than identity, unexpected
declared media types, ambiguous framing, and bodies beyond `max_bytes`
(default and hard maximum 2,000,000). If no length is declared and the
body reaches the exact cap, the adapter fails without reading an extra
byte. This limit is for body bytes read by the application. HTTP headers,
TLS overhead and internal buffering are outside it.

The default timeout is 10 seconds. Use a positive number of seconds up to
86,400. Socket timeouts and elapsed time checks between reads help bound
work. DNS resolution and an individual blocking
operation can exceed that interval. A strict wall-clock cutoff requires
process-level supervision.

`TransientError` is an `OSError` for interrupted connections, short bodies
and HTTP 408, 425, 429, 500, 502, 503 or 504. Its `retry_after` reports
seconds from a valid delay or HTTP date, otherwise zero. Apply backoff and
respect the provider's remaining budget. A
[rate-limit response](https://help.openalex.org/api/errors/) can reflect
an exhausted daily allowance. Other HTTP failures and TLS failures raise
`OSError`. No retry happens inside `fetch`.

## Integration choices

| Package reviewed | Decision |
| --- | --- |
| [Search Query 0.15.0](https://pypi.org/project/search-query/0.15.0/) · [MIT](https://github.com/CoLRev-Environment/search-query/blob/0.15.0/LICENSE) | Optional offline syntax tools. Pure Python with no runtime dependencies on Python 3.12+. The beta package's versioned parser registry enables silent diagnostics. Retest it on every upgrade. |
| [Habanero 2.9.2](https://pypi.org/project/habanero/2.9.2/) · MIT | Useful broader Crossref client. Its [HTTP and related dependencies](https://github.com/sckott/habanero/blob/v2.9.2/pyproject.toml) would add a second request stack for one endpoint. Live transport deferred. See the [offline client comparison](client-trials.md). |
| [PyAlex 0.21](https://pypi.org/project/pyalex/0.21/) · MIT | Rich OpenAlex filters and pagination. Its [requests and urllib3 stack](https://github.com/J535D165/pyalex/blob/v0.21/pyproject.toml) and shared configuration would need separate controls for credentials and request budgets. Live transport deferred. See the [offline client comparison](client-trials.md). |
| [OpenAlex Official 0.3.3](https://pypi.org/project/openalex-official/0.3.3/) · MIT | The [bulk CLI](https://github.com/ourresearch/openalex-official) supports concurrent file downloads and storage. Those operations need separate rights, cost and storage review. Live transport deferred. See the [offline client comparison](client-trials.md). |

Search Query is by Eckhardt et al. See the [project paper](https://doi.org/10.21105/joss.08775)
and [third-party register](../THIRD_PARTY.yml). No provider SDK is bundled.
Tests use in-memory HTTP responses and a real optional parser when installed.
They establish local behavior only. They do not verify live service access,
pricing, recall or permission to acquire full text.

## Repeat the local timing check

After installing the queries extra, run this in a single Python process.
Each value is the median time in milliseconds for a batch after warmup.
This excludes network and provider latency.

```python
from statistics import median
from timeit import repeat
from quant_solution.acquisition.queries import plan, translate

def plan_pair():
    plan("openalex", "clockwork orchards", size=20)
    plan("crossref", "clockwork orchards", size=20)

def translate_title():
    translate('"clockwork orchard"[Title] AND "harvest"[ti]')

for action, count in [(plan_pair, 1000), (translate_title, 100)]:
    action()
    seconds = repeat(action, number=count, repeat=5)
    print(action.__name__, count, median(seconds) * 1000)
```
