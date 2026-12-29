# Resume a metadata search

Run `python examples/acquisition.py` in an installed environment. This example works offline in a temporary directory. Two invented providers describe a draft, a published study and a correction. It interrupts the first attempt before parsing, reopens the database, records the uncertain reservation and explicitly retries. The script checks that repeating a completed run leaves the result unchanged.

For a persistent local exercise use a **new dedicated directory**.

```python
from quant_solution.project import Project
from quant_solution.acquisition.jobs import Queue
from quant_solution.acquisition.demo import discover

project = Project("workspace", create=True)
result = discover(project)
q = Queue(project)
print(result["year_revisions"], result["download_denied"])
print(q.usage())
for job in result["jobs"]:
    print(q.status(job), q.audit(job))
catalogue = q.catalogue(*result["jobs"])
print([version.kind for version in catalogue.versions()])
```

See [identity](identity.md) for version semantics and reversible duplicate decisions. See [queries](queries.md) for the optional search translator and provider constraints. A standalone catalogue snapshot is separate from the project queue. Changes to a returned catalogue are local to that object unless explicitly saved.

## Permission boundaries

The owner supplies evidence and a reason for each decision. A scope is an exact string. There is no wildcard or implication from discovery to download. Review, denial, expiry and revocation all prevent use. Replacing a decision creates another revision. No decision is inferred from the presence of a DOI or open-access link.

```python
from quant_solution.acquisition.permissions import Action, Decision

q.permissions.decide("source:study", Action.DOWNLOAD, Decision.DENY,
                     reason="No full text grant", evidence="Metadata only")
print(q.permissions.check("source:study", Action.DOWNLOAD).status)
```

An offline job requires discovery, metadata and storage decisions on `replay:openalex` or `replay:crossref`. Pass a trusted local callback to `q.step(job, replay=...)`. It receives a planned request and returns bytes. No plugin sandbox is implied. The example authorizes only synthetic replay. A network job separately requires all three actions on `provider:<name>`, `live=True` at submission and `online=True` for each step. Keys are explicit, never read from personal configuration. Do not put sensitive terms in searches. Live and replay results cannot be read together. If a grant changes before dispatch, the request is skipped. A second check before commit discards results when decisions change during a request. Revocation cannot recall an already sent request or erase exported copies. These are local application rules for a trusted operator. Protect the underlying plaintext directory.

Each accepted page and its cursor belong to the grant revisions in force
when it was acquired. A later renewal cannot revive those pages. To
reacquire under current permission, submit a different run label and
request results for that new job explicitly. Earlier charges survive.
A job with no accepted pages has no saved page grant to renew.

A catalogue read checks record identities, payload digests and accepted
page byte counts, then rereads permissions after leaving the SQLite
snapshot. These checks detect inconsistent storage. They cannot establish
authenticity against a writer who can replace records and receipts
together. The attempt deadline covers preparation and insertion of the
page. Final transaction commit time is outside the measurement.

## Queue contract

1. Create the queue once, optionally supplying `total=Budget(...)` and `providers={"openalex": Budget(...)}`. Limits apply across jobs. Reopening with different limits is refused. Use `q.submit(provider, query, size=20, run="default")` and store its returned ID. A different run label creates a new job within the same limits.
2. Each step attempts one page. A successful transaction stores normalized revisions, advances the cursor and settles the reservation. A malformed page, missing cursor with a larger reported total or stalled cursor goes on hold. Look at the latest audit outcome. Index changes can cause incomplete or repeated results.
3. States are ready, running, retry, cancelled, held and done. The current budget can also report busy or exhausted. Check `ready_ms` (UTC epoch milliseconds) before retrying. The queue does not run a background loop. Rate limiting is shared within one project. Network calls to one provider are serialized with at least a second after settlement. A transient response applies bounded exponential backoff and any longer provider delay. Delays over an hour stop automatic retry. Do not bypass provider terms by splitting projects.
4. `q.cancel(job)` stops new dispatch and discards unfinished results. After settlement use `q.resume(job)` for deliberate continuation of a held or cancelled job. If the process died first, **confirm the worker has stopped**, inspect `q.audit(job)`, and call `q.resolve(job, attempt_id, retry=False)`. This preserves the full charge and leaves the job held or cancelled. Explicit retry is available. Old completions cannot commit. There is no exactly-once guarantee outside SQLite.

## Limits and trust

Budgets count attempts, active milliseconds, downloaded response body bytes, logical normalized observation bytes, money in user-defined millionths of one currency, unresolved concurrent claims and retries. Specify a conservative per-request price via `cost_micros`. The software cannot infer account prices, provider billing, free credits or exchange rates. A zero estimate is appropriate only for a known free route. Confirm these externally before any live use. A request reserves the full allowed page and active time before dispatch. An uncertain transfer keeps the reserved byte count. A confirmed undispatched attempt costs zero. Monetary reservations for dispatched requests remain charged.

Headers, TLS overhead, SQLite indexes, audit history, local documents and idle waiting are outside the page meters. The time ceiling is an acceptance check and socket timeout. DNS, system calls and a slow callback may overrun it. Late successes are rejected and measured time is recorded. The database clock, operating system and local owner must be trusted. Never open an untrusted database. External integrations require their own limits, permissions and tests.
