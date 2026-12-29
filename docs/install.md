# Install and start a local study

Use an authorized source checkout and Python 3.12 or later. The core
requires SQLite in the Python build. A graphical desktop, credentials,
model weights and paid services are unnecessary. Installation and
runtime are separate steps.

## From a checkout

Run these commands from the directory containing `pyproject.toml`.
The first command may download build dependencies.

```sh
uv sync --locked
uv run --offline quant-solution --help
uv run --offline python -m quant_solution.applications.walkthrough
```

For a no-install source preview, set `PYTHONPATH` to `src` in a disposable
shell. Run `python -B -S -m quant_solution methods npv`. The `-S` flag skips
site packages, so use it only for the source preview and core checks.

## From a locally built wheel

Create a fresh virtual environment with `python -m venv .venv` outside
the checkout. Activate it using `.venv\Scripts\Activate.ps1` in PowerShell
or `. .venv/bin/activate` on POSIX. Use the wheel path from the
[local build](development.md).

```sh
python -m pip install --no-index --no-deps quant_solution-0.1.0-py3-none-any.whl
python -I -m quant_solution methods npv
python -I -m quant_solution.research.quantbench --repeats 1
```

## Keep a project

Choose a new dedicated folder under your own control.

```sh
quant-solution --project ./study init
quant-solution --project ./study jobs list
quant-solution --project ./study permissions example
```

An empty queue is expected. Permissions start unresolved. The
[worked CLI example](cli.md) creates a disposable note and shows how to
record a grant, extract an observation and enter a claim. Replacing its
source with someone else's file requires a separate rights decision.
Use `python -m quant_solution.interfaces.review` to inspect existing claims
in the optional Tk window.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Command missing | Activate the environment, or use `python -m quant_solution` with the installed interpreter. |
| Data unavailable | Confirm directory, current source, expiry and individual permissions. A renewed grant cannot reopen earlier pages. |
| Changed revision | Reload the current evidence before deciding. Never reuse an old review token. |
| Engine unavailable | Choose a supported local format, or install the matching extra. For example `uv sync --locked --extra layout` adds PDF layout support. |
| OCR fails | Verify the separate engine and language assets against the [OCR guide](ocr-comparison.md). Start with a plain text note. |
| Partial benchmark | Check the named missing packages. Use the core run first. Skips supply no quality evidence. |
| Tk unavailable | Keep using the CLI. A headless Python build may lack Tk or a display. |
| Database refused | Preserve it. Verify its format and paths, then reproduce with a new empty folder. Do not overwrite an unrelated database. |

Use `uv sync` only in a project-specific environment. Include each desired
extra in a sync operation. The [matrix](adoption.md) also describes isolated
experiments that are outside the normal installation.
