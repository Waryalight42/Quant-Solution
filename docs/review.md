# Review a local claim

A reviewer decides whether a statement is supportable from specified source spans. A mathematics check only compares a particular reading with a particular reference under declared domains and units. Neither the comparison nor a search hit approves prose.

The following example starts after the first extraction in [Import and inspect](documents.md), inside the temporary directory context.

```python
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Anchor, Claim, Formula, Review

book = Notebook(library.project)
row = next(o for o in library.observations(result.id) if o.region.kind == "formula")
start = row.region.raw.index("105")
claim = Claim(
    "receipt", "identity", "Present value for the specified period is 100.",
    (Anchor(row.id, start),),
    assumptions=("One period at five percent",),
    formula=Formula("105 / 1.05", "100"),
)
proposal = book.propose(claim, actor="scripted-synthetic-reviewer", reason="Exercise check")
entry, observations = book.inspect("receipt")
print(observations[0].region.raw, entry.revision.check, entry.blockers)
# In a real project the human reviews the original source before this call.
accepted = book.review(
    "receipt", proposal.token, Review.ACCEPT,
    actor="scripted-synthetic-reviewer", reason="Scripted example using the stated timing convention",
    acknowledge=("One period at five percent",),
)
assert book.get("receipt").accepted
```

Use `book.correct(replacement, token, actor=..., reason=...)` to submit a full revised claim. Include a fresh statement and the authorized anchors on which it actually depends. Reuse a key only when at least one source is shared. The correction always needs a new review. For a reconstructed formula that differs from every exact span the reviewer must supply the exact new reading in `transcription=` on acceptance. The comparison is run by the library. Arbitrary verification labels cannot be supplied. A numerical sampling result alone cannot unlock an identity.

## What a decision means

- Anchors use zero-based Unicode offsets in the raw observation and an exclusive end. Omit the end for the rest of the region. `against=True` denotes counterevidence and blocks acceptance.
- Add `Link("requires", "term")` to name a prerequisite. Hard dependencies also include `derives_from`, `supported_by`, `implements` and `applies_to`. Unresolved keys, pending decisions, cycles, challenges, quarantined regions or missing definitions block approval. `contradicts`, `supersedes` and `corrects` trigger review of the target. Withdrawing a challenge never silently restores a prior approval.
- `Review.DEFER` postpones review. `REQUEST` and `DISAGREE` need correction or an explicit `REOPEN` before approval. `REJECT` and `REVOKE` withdraw a decision. Reopen after an authorized premise changes, inspect the new evidence and record a fresh decision. A stale reviewer token cannot approve a replacement.
- `entries()` and `history(key)` follow exact recorded prerequisite revisions, including prior decisions after reopening. If a source or component is withdrawn or superseded, derived material that depends on the lost content stays hidden. Replacing a prerequisite alone cannot recover that material. An independently corrected, re-anchored version starts its own evidence chain. Keep the decision token if you plan to replace an inaccessible version.
- `book.export({"receipt": accepted.token})` checks excerpt-export permission on each source and component including prerequisite history. The default omits source text, reviewer identity, reasons and unselected links. `excerpts=True` includes selected spans. `redistribute=True` additionally checks redistribution. The statement itself may contain sensitive information. Manually review every output before sharing. Past exports and backups are outside application revocation.

## Operating limits

This is a single-owner local review ledger. A reviewer name is an audit label. The database does not authenticate people, encrypt content or provide signatures. Hashes and receipts detect accidental inconsistency, with no protection against an owner rewriting the database. Keep trusted backups. Readers check action grants and their expiry, and operate on a transaction snapshot. Permissions cannot recall data already returned.

The current review implementation verifies the event history during reads. It limits a project to 4,096 current keys, 32,768 events and 32 MiB of event payloads. Individual events have a 256 KiB limit. Export at most 100 decisions and 4 MiB at a time. Split large exercises across projects. Use `python -B -m unittest discover -s tests -p test_notebook.py` for restart, corruption, concurrent decisions, rollback, expiry and withdrawal checks.

## Evidence roles and replay limits

A license, removed wording, reference entry or footnote can document
context. It cannot by itself substantiate a mathematical assertion. A
formula requires a substantive supporting span. Quarantined structures
still block approval. An exact text match in a contextual span cannot
stand in for transcription review of the substantive source. Source
classification follows [the detector](../src/quant_solution/documents/detection.py).
Descriptive evidence and implementation notes without formulas can record
context under the normal review and component grants.

Replay checks the chain of claim and check values as well as the receipt
digest. Changing a statement requires a correction event. Replay refuses
an oversized history before decoding receipts. Individual payloads are
limited to 256 KiB, the history to 32 MiB and 32,768 events, and the active
catalogue to 4,096 subjects. These checks cannot authenticate a database
against a malicious owner.

## Reviewer identity

Reviewer names are local declarations. The example actor
`scripted-synthetic-reviewer` is reserved for scripted demonstrations.
Exports label this actor's review as `scripted`. For other actors the
`human` field records the caller's declaration only. The library cannot
authenticate an operator. Do not treat an automated test as evidence
of independent human approval.
