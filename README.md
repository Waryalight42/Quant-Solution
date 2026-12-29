# Quant Solution

Quant Solution is a local Python toolkit for tracing a calculation back to
its supporting documents. Import evidence you have permission to use,
review a claim, follow its prerequisites and test how a transcription
error changes a result. The core runs offline without an AI account.

**Development preview.** Licensed under [Apache 2.0](LICENSE). This
snapshot uses synthetic examples and is unsuitable for investment decisions.
Keep local research folders private. They store plaintext.

## Try the signed cash flow study

From an authorized checkout with Python 3.12+ and uv, run

```sh
uv sync --locked
uv run --offline python -m quant_solution.applications.walkthrough
uv run --offline quant-solution methods npv
uv run --offline quant-solution solve npv --value 'cashflows=[-80,99]' --value rate=0.1
```

Installation may need a package download. The walkthrough uses a disposable
workspace, replays two simulated providers, refuses a restricted download
and recovers an interrupted attempt. Read `summary.calculation`. The
reviewed result is 10. Flipping the receipt's sign gives −170 and reverses
the decision. Review is scripted unless a caller supplies the
[review callback](docs/walkthrough.md).

| Goal | Starting point |
| --- | --- |
| Set up an empty study or diagnose a problem | [Installation and first run](docs/install.md) |
| Import, inspect and correct a source | [Command line](docs/cli.md) · [Desktop reviewer](docs/desktop-review.md) |
| Understand permission and recovery decisions | [Queue](docs/acquisition.md) · [Documents](docs/documents.md) · [Security](SECURITY.md) |
| Reconstruct formulas and track assumptions | [Math](docs/mathematics.md) · [Evidence](docs/review.md) · [OCR comparisons](docs/ocr-comparison.md) |
| Explore relationships and missing evidence | [Search](docs/retrieval.md) · [Investigation](docs/investigation.md) |
| Compare numerical methods and perturbations | [Solve, explore, build](docs/methods.md) · [QuantImpact](docs/impact.md) |
| Reproduce benchmarks and examine failure cases | [QuantBench](docs/quantbench.md) · [Evidence trials](docs/evidence-bench.md) · [Search holdout](docs/search-holdout.md) |
| Integrate or extend the toolkit | [SDK, dispatch and MCP](docs/tools.md) · [Architecture](docs/architecture.md) · [Developer checks](docs/development.md) |
| Evaluate dependencies | [Adoption matrix](docs/adoption.md) · [Attribution](THIRD_PARTY.yml) |

## Contributing

Start with a synthetic example and open an issue to discuss the scope of a change.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the review workflow.

## Clone

```sh
git clone https://github.com/Waryalight42/Quant-Solution.git
cd Quant-Solution
```

Open the cloned folder in Codex on your own computer.

## Knowledge Acquisition Engine

Python 3.12+ with uv. Installation may download dependencies. The example
and tests use invented metadata and require no provider account.

    uv sync --locked
    uv run --offline python examples/example.py
    uv run --offline python -m unittest discover -s tests
    uv sync --locked --extra matching
    uv run --offline --extra matching python -m unittest discover -s tests

Use Catalogue.ingest(provider, query, page) with OpenAlex or Crossref JSON.
Replay keeps immutable revisions when a provider record changes.
groups() groups normalized DOIs and keeps independent provider observations.
Without a DOI each OpenAlex ID stands alone. Crossref requires a DOI.
With matching installed, list(catalogue.suggestions()) returns review pairs
for article records with title, first author and year where a DOI is missing.
Suggestions can be wrong and never modify groups.

Save with path = catalogue.checkpoint("workspace") and reopen using
Catalogue.restore(path). Use a dedicated folder per catalogue. Each save
replaces its previous snapshot. Queries and metadata are stored in plaintext.

### Optional network

Import search from quant_solution.acquisition.adapters.providers.
Calling search("crossref", query, online=True) sends the query to Crossref.
For "openalex", pass api_key separately if required. Only use public queries
and check provider costs first. This low-level helper has no persistent accounting. Each call requests up to 20 results once,
with a 10-second socket timeout and 2 MB response limit. No redirects,
retries, pagination or full text in this helper. For persistence and pacing use [the queue](docs/acquisition.md).
See THIRD_PARTY.yml for attribution and provider references.

Read the [unreleased changes](CHANGELOG.md) before opening an existing workspace.
Use synthetic fixtures when proposing changes.
