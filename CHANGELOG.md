# Changes

## Unreleased · 0.1.0 development series

### Try locally

- Replay discovery across two providers. Review changed metadata, preserve
  separate versions and resume interrupted attempts under persistent limits.
- Inspect authorized local records, connect prerequisites, investigate
  missing support and export specific reviewed revisions.
- Compare numerical implementations and measure the impact of a transcription
  error with [the synthetic study](docs/walkthrough.md). Run
  [QuantBench](docs/quantbench.md) for repeatable regression checks.
- Use the command line, optional Tk reviewer, Python tools, in-process JSON
  dispatcher or MCP over local standard input and output.

### Compatibility and limits

Existing projects should be backed up before opening. A dedicated legacy
catalogue snapshot is validated and upgraded on save. Accepted acquisition
pages are tied to their original permission revisions. A changed grant
requires a new run to reacquire those pages. The default document limit
is now set on first storage unless selected explicitly. Empty inspections
leave initial budgets available for configuration.

Numerical requests may now be withheld for loss of precision or an
unstable decision. Review signed amounts as complete lines or cells.
Search, OCR and relevance experiments use small synthetic samples.
Provider behavior, supervised use and portability need separate checks.
The project is licensed under [Apache 2.0](LICENSE). Third-party terms remain separate.
