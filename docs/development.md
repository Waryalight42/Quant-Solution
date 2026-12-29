# Develop and verify a local change

Use a dedicated checkout and a separate project environment. Inspect the
current branch and working tree before editing. Start with the smallest
relevant test, then exercise the core and the extras involved. The
[contribution guide](../CONTRIBUTING.md) covers review and handoff.

## Reproduce the checks

Python 3.12+ is required. The reference Windows runs used CPython 3.13.1.
For the core, put `src` on `PYTHONPATH` and run
`python -B -S -m unittest discover -s tests`. Optional dependencies will
be skipped. Check individual skip reasons with `-v`.

The following commands use uv from the checkout. First installation can
download packages. Keep optional models and datasets separate. Use a
direct, local temporary directory. Constrain OpenMP, BLAS and Rayon to
one thread each when comparing runtimes.

```sh
uv sync --locked --group quality --all-extras
uv run --offline --no-sync ruff check src tests tools
uv run --offline --no-sync ruff format --check src tests tools
uv run --offline --no-sync mypy src tests tools
uv run --offline --no-sync python -B -m unittest discover -s tests
uv run --offline --no-sync python -B -m quant_solution.research.quantbench --optional --repeats 3
```

Runtime extras do not install every [trial environment](adoption.md).
For example, the official [MCP test client](tools.md) runs separately.
Report the engine, version, actual fixtures, skips and disagreements.
A missing backend is not a passing trial. The proposed CI job exercises
only the source core. It does not deploy or upload artifacts.

## Inspect local distributions

Build only from a clean, reviewed tree. This example uses a shell with
uv, Python and the build backend available. Reuse a fixed timestamp to
compare wheels. The source archive can contain variable tar timestamps. The optional
`--normalize` step below checks the original artifacts, then creates a
separate archive of the same reviewed files in sorted order with fixed
metadata under `dist/normalized/`. Use a fresh output directory for each
build. The tool will not replace an earlier copy. Compare the normalized
hashes using the same interpreter and compression library.

```sh
export SOURCE_DATE_EPOCH=1704067200
uv lock --check
uv build --no-sources --build-constraints profiles/build.txt --out-dir dist
python -I -B tools/audit_dist.py dist/quant_solution-0.1.0-py3-none-any.whl dist/quant_solution-0.1.0.tar.gz --source . --normalize
uv export --locked --all-extras --no-dev --format cyclonedx1.5 --output-file dist/optional.cdx.json
```

In PowerShell set `$env:SOURCE_DATE_EPOCH="1704067200"` instead of the
first line. Add `--offline` to uv commands in a populated environment.
The inventory is generated from the lockfile. It includes optional
dependencies across platforms, not necessarily the packages installed on
this machine. It excludes external weights and separate trial environments.
Keep machine-generated archives and inventories outside source control.

The audit compares package source and attribution, validates wheel
`RECORD` hashes and screens contents without extracting the archives.
It verifies Apache-2.0 metadata and both license and attribution files. Heuristics cannot establish disclosure safety
alone. Inspect all changes and notices manually before distribution.

[Install the wheel](install.md) in a new folder, clear `PYTHONPATH` and
run the example with `python -I -m quant_solution.applications.walkthrough`.
Pass `--installed` followed by that environment's site-packages directory
to repeat the audit against the installed files. Repeat on a separate
computer before making portability claims.
