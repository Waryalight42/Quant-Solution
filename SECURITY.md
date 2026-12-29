# Security and privacy

## Report a problem

Use private vulnerability reporting in the repository's Security tab if
enabled. Otherwise request a private contact from a maintainer without
posting details. Never include credentials, actual documents, databases
or personal data. Provide the affected version, platform, prerequisites,
impact and a minimal invented example privately. There is no maintained
stable release or promised response time yet.

## Trust boundaries

- Run locally as an ordinary user. Use a dedicated folder on a trusted
  local disk. Keep the directory, its temporary files, backups and any
  exported reports under your control. The SQLite database is plaintext.
  Permissions are an application policy for a cooperative operator with
  lawful access. Local administrators and programs with filesystem
  access can bypass it. A reviewer label does not authenticate a person.
- Avoid shared writable folders. Direct path and sidecar checks reduce
  accidental redirection. A writer racing a filesystem operation can
  defeat a precheck. Run separate processes for different trust domains.
- Treat documents and model output as untrusted data. Parsing uses bounded
  workers for selected operations. These processes share the user's OS
  privileges. Use an independent OS sandbox for untrusted native parsers.
  Never install executable code recommended by a document.
- Network discovery requires explicit selection. Live requests disclose
  queries and may incur provider charges. Inspect terms and budgets first.
  Do not put keys in queries, command arguments or saved project notes.
  The JSON dispatcher opens no socket. Keep MCP on a private pipe and
  allow only the minimum tools and job IDs.
- Review exported selections and permissions before sharing. Revocation
  invalidates access through the affected workflow. It cannot retrieve
  an earlier export, erase backups or clear information already seen.
  Close readers before archiving or removing a workspace under your own
  retention policy. This project does not implement secure erasure.

See [local acquisition](docs/acquisition.md), [document limits](docs/documents.md)
and [tool scopes](docs/tools.md) for the controls and their limitations.
