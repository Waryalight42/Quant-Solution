# A one-year cash flow, from evidence to decision

A research note says that paying USD 80 today brings USD 99 in one year.
At a 10% effective annual rate, does the net present value reach zero?
The exercise shows how a single sign error reverses the answer, which
evidence the calculation relies on and what a reviewer can share.

## Run the study

With the package installed, run

```sh
python -m quant_solution.applications.walkthrough
```

From a checkout, put `src` on `PYTHONPATH` first. Python 3.12+ and the
standard library suffice. Use a direct, writable local temporary directory.
Each run initializes an empty project there and removes it on exit. It reads
only its own invented data and requires no account, network, model or
preexisting workspace. For persistent studies see the [CLI guide](cli.md).

Look in `summary.calculation` for the control and injected results.

| Reading | Calculation | NPV (USD) | Meets the zero threshold |
| --- | --- | ---: | --- |
| Source | −80 + 99 / 1.10 | 10 | Yes |
| Mistyped | −80 − 99 / 1.10 | −170 | No |

The exact reference uses the two signed amounts and the decimal rate as
fractions. It gives a discounted receipt of 90 and an absolute error of
180 on the altered reading. The test uses USD 1 as the materiality
threshold. These amounts illustrate an error mechanism using a fixed rate
and equally spaced cash flows. They are educational examples.

## Follow the evidence in the JSON report

1. **Discovery.** A fixed objective supplies a query to simulated OpenAlex
   and Crossref pages. The queue interrupts an attempt and reopens the
   project. One exact repeat among six records leaves five observations,
   including a year revision. The two providers identify the same article.
   A preprint belongs to its work and a correction belongs to another.
   A saved catalogue reloads with the same history and works. A full-text
   download is refused. This measures replay behavior only.
2. **Source.** The exercise writes an independent four-line text note
   linked to the article version. Import and extraction each fail until
   the corresponding permission is granted. The line extractor retains the
   note, formula and both complete signed amount lines. No OCR engine runs.
3. **Review.** A minus replaces a plus in a draft transcription. An exact
   counterexample blocks approval and the investigator withholds support.
   The exercise rereads line 2, normalizes the correction and requires
   fresh approval of the rate, spacing and time-zero assumptions. The
   original evidence survives. The default reviewer is scripted.
4. **Prerequisites.** The schedule requires the discount identity, which
   requires a definition of the period. The index rebuilds from three
   records. The first investigation lacks a rate and declared assumptions.
   Supplying them supports the requested record under these conventions.
   This checks explicit dependencies rather than inferring truth from text.
5. **Impact.** The calculation compares the control and injected outcomes,
   checks the reversal and tests the proposed correction. Reopening the
   project reproduces both the assessment and the coverage report.
6. **Recovery.** A separate simulated interruption leaves an outstanding
   reservation. The study reopens the queue, records uncertain usage,
   resumes and completes a retry. The states are `running`, `held`,
   `retry` and `done`. It checks the valuation again. No real process is
   killed or external charge incurred.
7. **Export and SDK.** Before an export grant, the SDK returns no match.
   With a grant, it finds the schedule and recomputes the NPV. The exercise
   exports only the current schedule and its two evidence references,
   omitting quotations and the prerequisite identity. Stale tokens and
   redistribution fail. Model-facing search remains empty without a
   separate inference grant.

The complete JSON report includes original synthetic lines and intermediate
checks. Only its `export` field is the selected export and even that carries
no redistribution permission. `result_digest` covers the repeatable
`summary` only. Revision tokens in `export` describe a particular disposable
project and can change on the next run.

## Participate in formula review

A trusted local Python interface can supply a reviewer. The first call asks
for an exact transcription of the source span. The second shows the
normalized reading and its independent check on a new revision. Save this
example as a local script and run it in an interactive terminal if you
want to make both decisions.

```python
from quant_solution.applications.walkthrough import Attestation, run
from quant_solution.knowledge.notebook import Conflict


class LocalReview:
    def correct(self, card):
        print(card.timing)
        print("Source", card.location, card.source)
        print("Draft", card.reading, card.status)
        return input("Retype the formula or press Enter to stop: ") or None

    def attest(self, card):
        print("Source", card.source)
        print("Reconstruction", card.reading, card.status)
        for condition in card.assumptions:
            print(condition)
        if input("Accept this reading and every assumption? [yes/no] ") != "yes":
            return None
        return Attestation(card.token, card.reading, card.assumptions)


try:
    result = run(reviewer=LocalReview())
except Conflict as error:
    print("Study stopped", error)
else:
    print(result["summary"]["review"]["formula_reviewer"])
    print(result["summary"]["calculation"]["exact_npv"])
```

Declining either step, reusing the draft token, changing the reading or
omitting a condition stops the study before valuation and export. The
callback is trusted code in your own process. Its presence records a local
formula decision and cannot authenticate who made it. The period and
schedule decisions remain scripted, including the exported schedule's
`statement_review` field. The example stores no lasting review history.
See [review semantics](review.md), [permission scopes](tools.md) and
[valuation limits](impact.md) before using the underlying APIs.
