# Offline command line

Use `quant-solution` after installation or `python -m quant_solution` with
the package on your Python path. Run `--help` on any command. The following
checks work without a project or optional dependencies.

```shell
python -m quant_solution methods npv
python -m quant_solution solve npv --value 'cashflows=[-100,110]' --value rate=0
python -m quant_solution benchmark
```

The example starts at period zero and returns 10 amount units. Use a
built-in method key and repeat `--value NAME=JSON` for numbers and numeric
arrays. Decimal inputs must survive conversion to a normal floating-point
value or zero and back to the same decimal. Short values such as 0.1 work,
but inputs that underflow or silently lose significant digits are refused.
Calculations still use floating point. Inspect `result.status` before using any value. `benchmark --details`
adds individual cases from the synthetic review exercise.

## First project

Use `python -m quant_solution --project ./study init` for a persistent
directory. Use direct local paths with no symbolic links, junctions or
parent traversal. Avoid hard links to database files. Inspecting an empty
queue or library leaves its initial limits available for configuration.
A first successful storage reservation selects the default document quota
unless you have explicitly configured one. Place `--project` before the command. The following Python
example creates a disposable project, calls the same CLI and removes only
its temporary files when finished. The review step is scripted solely for
the line invented here. Examine real evidence before recording a decision.

```python
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory() as tmp:
    project = Path(tmp) / "study"
    source = Path(tmp) / "example.txt"
    source.write_text("A discount factor prices a later payment.\n", encoding="utf-8")

    def run(*args):
        command = [sys.executable, "-m", "quant_solution", "--project", str(project), *args]
        return json.loads(subprocess.check_output(command))["result"]

    run("init")
    notes = ["--reason", "Self-authored example", "--evidence", "Written here"]
    for action in ("storage", "extraction", "indexing"):
        run("permission", "demo", action, "allow", *notes)
    doc = run("import", "demo", str(source))
    extraction = run("extract", doc["document"])
    row = run("observations", extraction["run"])["items"][0]
    observation = row["observation"]
    print(run("evidence", observation, "--text")["untrusted_text"])

    review = ["--actor", "scripted-synthetic-reviewer", "--reason", "Scripted example"]
    pending = run("claim", "factor", "--kind", "definition",
                  "--statement", "A discount factor prices a later payment.",
                  "--anchor", observation, *review)
    print(run("queue")["items"])
    accepted = run("review", "factor", pending["token"], "accept", *review)
    print(run("search", "discount")["hits"])
    print(run("graph", "factor")["nodes"])
    print(run("gaps", "How is a payment priced?", "--target", "factor")["verified_targets"])

    run("permission", "demo", "excerpt-export", "allow", *notes)
    selection = "factor=" + accepted["token"]
    exported = run("export", selection)["items"][0]
    assert exported["statement_review"] == "scripted"
    print(exported["statement"])
```

## Continue a review

- `permissions SOURCE` reports the five local actions. `permission SOURCE
  ACTION DECISION --reason NOTE --evidence NOTE` records one ruling. Choose
  `allow`, `deny`, `review` or `revoke`. Optional `--expires-ms` uses a future
  UTC epoch time in milliseconds. A new grant cannot restore an old receipt.
  Reimport after changing a storage grant and re-extract after changing an
  extraction grant.
- `document SOURCE` recovers the current document ID. `runs SOURCE` and
  `observations RUN` list authorized results. Use `--offset` and `--limit`
  to page through lists. Extraction may report `pending` components.
  Review each one separately using `--component DOCUMENT:PART` on
  `permission`. Grant storage and extraction on each required prefix before
  running `extract DOCUMENT` again. Optional visual engines need installed
  local dependencies.
- `evidence ID` shows location metadata. Add `--text` only for a local
  inspection of the original region. Treat source text as untrusted. Never
  route it into a shell, a command argument list or an automated approval.
- `claim` accepts repeated `--anchor ID:START:END` and `--against` spans.
  Indices count characters from zero and exclude the end. Omit both indices
  for the whole observation. Use `--link requires=KEY` for a prerequisite,
  `--assume` for declarations and `--reading` with `--reference` for a
  formula check. A consistent check alone cannot approve a claim.
- `inspect KEY --history` shows the current claim, blockers and readable
  revision receipts. `correct KEY TOKEN` takes the full replacement with
  all desired spans, links and declarations. Review the fresh token.
  `review KEY TOKEN accept` requires each declaration as `--ack` in order
  and an exact `--transcription` for reconstructed formulas. Supply
  `--actor` and `--reason` on every claim, correction and decision.
- `queue` lists unresolved reviews. `search` finds accepted claims.
  `graph KEY --reverse` finds dependents and `graph --cycles` checks for
  cycles. `gaps QUESTION --target KEY` checks explicit requirements. Inspect
  `withheld` and `stops` before interpreting the result.
- `export KEY=TOKEN` requires current, accepted revisions with
  `excerpt-export` permission. Supply additional selections explicitly.
  `--excerpts` includes the chosen spans. `--redistribute` also checks
  `redistribution`. No command publishes the result.

## Interrupted jobs

`jobs list` and `jobs status ID` show saved identifiers, counters and any
outstanding attempt. `jobs cancel ID` requests cancellation. Confirm the
worker has stopped before `jobs recover ID ATTEMPT --worker-stopped`.
An uncertain attempt stays charged. Recovery normally holds the job.
`--retry` allows a later retry. A cancelled job stays cancelled.
`jobs resume ID` reopens settled, held or cancelled work. These commands
never submit jobs, run requests or contact providers.

## Output and privacy

Success prints one JSON object with `ok` and `result` on standard output
and exits 0. Failures print `ok: false`, `error` and a static `hint` on
standard error. Exit 2 means invalid input, 3 unavailable access or data,
4 a refusal or state conflict and 5 a local execution failure. Help is text.

Use a trusted local project directory. Keep secrets out of command arguments
and notes, which may persist in shell history or project records. The CLI
omits permission evidence, reviewer notes, paths, provider queries and
cursors from receipts. Local inspection and search can reveal authorized
material. Keep their output private and use `export` for reviewed transfers.
