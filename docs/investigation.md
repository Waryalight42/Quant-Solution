# Investigating a question with a local notebook

Use a question for discovery. To evaluate support, also supply the exact
claim keys the answer needs. The researcher makes this connection. A search
hit alone cannot establish relevance to the intended question.

```python
from tempfile import TemporaryDirectory
from quant_solution.knowledge.gaps import Limits, Objective, investigate
from quant_solution.research.gap_trials import collection

with TemporaryDirectory() as temp:
    book = collection(temp)  # Creates eight invented notes.
    task = Objective("Discount the basket receipt?", ("worth",))
    result = investigate(book, task, Limits(requests=5))
    assert result.withheld and result.undeclared == ("fixed rate",)
    print(result.tasks)
    declared = Objective(task.question, task.targets, assumptions=("fixed rate",))
    assert investigate(book, declared).verified_targets == ("worth",)
```

The report decomposes question marks into search topics. A local index
lookup and the first inspection of each subject cost one request each.
The default cap is 16 lookups or inspections, four prerequisite edges,
five related leads and 65,536 bytes of returned claim statements. The
index and permission replay have their own storage and size limits.
A UTF-8 allowance is enforced before inspecting the evidence for a finding.
Setting `leads=0` limits traversal to declared targets and prerequisites.
`requires`, `implements`, `supported_by`, `derives_from` and `applies_to`
are hard dependencies. Citations, alternatives and related publications
are optional leads. No network request or inference happens.

Use `variables=("rate",)` and `inputs=(("rate","0.02 per quarter"),)`
to declare a named input. Missing names block all targets. These are
reports of what the user supplied. They do not verify units, numerical
validity or logical compatibility. Assumptions, formula domains and
units require an exact matching declaration. An accepted prerequisite
still needs a complete and accessible chain. Challenges, unaccepted
decisions, missing definitions, cycles and budget stops on required
paths prevent support. Related findings can include disputed records,
so always check status. Keep results local. Use the notebook export
operation for any permitted disclosure. Rerun after a source or grant change.

## Equal-budget exercise

Run `python -m quant_solution.research.gap_trials`. Eight invented questions
share eight short notes. The reference relevance sets and publication
families are used only after ranking. Four questions have sufficient
support under the declared inputs. The comparison gives both strategies
five requests per question, three leads, depth four and 64 KiB for statements.

| Inspection order | Relevant hits | Families | Supported | False support | Correct abstentions | Requests per supported target set |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Required claims first | 16 | 6 | 4 | 0 | 4 | 7.75 |
| Related leads first | 14 | 6 | 3 | 0 | 4 | 10.33 |

Both spent 31 local requests in total, found the omitted assumption once
and incurred no external cost. Elapsed time per supported question was
32 and 43 ms respectively in one Windows run. A permitted prerequisite
could go unexamined when the relevance-first strategy spent the last
request on a lead. The sample is a regression exercise with shared notes.
It cannot estimate the general rate of unsupported answers or performance
on an independent collection.
