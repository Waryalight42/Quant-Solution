# From a source to a checked result

The project owner controls a local folder and a SQLite database.
Acquisition, document access and review use short transactions. Search
builds a replaceable view of permitted revisions. Numerical code can also
run by itself with explicit inputs.

| Boundary | Durable record | Decision at this boundary |
| --- | --- | --- |
| Discovery | Job, request reservation, attempt and observation | Can this provider and operation use the remaining budget? |
| Identity | Publication observation and grouping suggestion | Which version, correction or edition does the record describe? |
| Local library | Content digest, source revision, run and region | Can these bytes be stored and this component extracted? |
| Notebook | Claim, ordered spans, declarations, reviewer and revision | Is the exact reading and its supporting chain current? |
| Search and investigation | Index derived from permitted claims, bounded tasks | What is relevant, supported, absent or contradicted? |
| Computation | Method, inputs, reference, result and assumptions | Do independent paths agree at the relevant scale? |
| Export | Explicit selections, tokens and evidence pointers | Can these specific current findings leave the local view? |

A catalogue snapshot is a standalone interchange file. It cannot restore
a queue's spending history. A job receipt is independent of document
rights. Finding a publication grants no authority to download it.
A region is immutable evidence. A later correction creates a new claim
revision while preserving the observation.

## Extension boundaries

- Add a provider behind the [acquisition contracts](acquisition.md).
  Use deterministic replay and test malformed pages and cancellation.
- Keep a new parser in the bounded extraction path and preserve the raw
  location, uncertainty, version and [component permissions](documents.md).
- Filter before building a search index. Even a document absent from the
  returned hits can affect ranking. Recheck after permission changes.
- Use a separate [method registry](methods.md) for trusted code. Add
  independent reference calculations and domain failures. Never evaluate
  a user-supplied string as code.
- Register trusted offline exercises as [QuantBench cases](quantbench.md).
  Freeze fixtures and labels separately. A regression pass may include
  expected misses or false positives.
- [Tool integrations](tools.md) expose limited operations. Model suggestions
  confer no permissions. The CLI is a separate local owner interface.

There is no resident worker, implicit document synchronization, hosted
inference endpoint or automatic publication in the core workflow.
