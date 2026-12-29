# From printed amounts to an error study

The [synthetic ledger](value-fixtures.md) has eight pages, 20 monetary
cells, 36 control cells and four reserve alarms. All readings were saved
before scoring. Two independently written, conservative decimal parsers
agreed on the measured counts. Each expects explicit currency and two
decimal places. Both reject incomplete or ambiguous cells.

| Recognizer | Located | Exact amounts | Complete balances | Incorrect balances among complete |
| --- | ---: | ---: | ---: | ---: |
| Tesseract fast | 9 | 8 | 2 | 0 |
| Tesseract best | 9 | 9 | 3 | 0 |
| Fast sparse | 20 | 17 | 5 | 0 |
| Best sparse | 20 | 18 | 6 | 0 |
| PP-OCRv4 | 20 | 8 | 3 | 0 |
| PP-OCRv6 | 19 | 19 | 7 | 0 |
| PP-OCRv6 with trimmed boxes | 20 | 20 | 8 | 0 |

No false alarm or missed alarm occurred among complete pages. Incomplete
pages remain unscored decisions. One PP-OCRv6 amount was outside the
matching tolerance before trimming. No control cell was accepted. Twofold
enlargement of either RapidOCR profile left the counts unchanged. Run
`python -m quant_solution.research.value_trials --rapid --trim` or replace
`--rapid --trim` with `--english fast --sparse` using the corresponding
[installed environment](ocr-comparison.md). A scorer knows where the
reference cells are. A real user must select and check every row.

`documents.money.read_amount` parses one literal token, preserving its
marker and signs. A dollar sign does not determine the jurisdiction.
`check_balance` requires an explicit set of distinct OCR observations from
one authorized run, one literal marker and a Decimal reserve. The comparison
uses integer cents. The caller is responsible for completeness, overlaps
between distinct detections and order. This helper never posts a transaction.

## Discounted payments

Use `applications.quantimpact.evidence.assess_npv` with an accepted
`financial_application` claim whose ordered anchors contain one signed
amount each on its own complete line or cell. Text around a selected span can change a sign or a scale. Partial lines are refused. Check headers for units before approval. Declare and acknowledge the three timing assumptions from
`CONVENTIONS` on the claim. An explicit review token pins the evidence.
Resolve any prerequisites before calculation. For example, after reviewing
the exercise `($100.00)` followed by `$121.00` at time one, run the following.

```python
from decimal import Decimal
from quant_solution.applications.quantimpact.evidence import CONVENTIONS, assess_npv

assessment = assess_npv(book, "fund", revision.token, marker="$",
    rate=Decimal("0.10"), assumptions=CONVENTIONS, reported=-110,
    threshold=0, materiality=.01, injected=True)
assert assessment.reference_numerator == 10
assert assessment.reference_denominator == 1
assert assessment.impact["decision_reversals"] == 1
```

The rate is a scenario input. The report is a deliberate perturbation in
this example. The calculation checks direct and backward methods against
rational arithmetic on the original cents and decimal rate. It refuses
material discrepancies, changed decisions from numerical approximation,
mixed markers, repeated spans and loss of permission. The caller decides
whether source amounts are accurate, authorized and equally spaced. No
review or permission is granted by this function.

[Method selection and injected experiments](methods.md),
[numerical alternatives](numerical-trials.md) and
[irregular-date schedules](cashflow-trials.md) have separate assumptions.
Run `python -m unittest discover -s tests -p test_value_trials.py` for
the signed calculation and revocation checks. All cases are educational.

## Agreement at a review boundary

A recomputation needs two estimates within relative tolerance 1e-8.
An absolute tolerance alone could accept a lost sign near zero. A proposed
value is withheld if the estimates cross the decision threshold, differ by
at least the materiality amount or disagree on whether the reported error
is material. The same checks apply to one-at-a-time stress scenarios.
An unresolved shock contributes no bound. The resulting envelope covers
only the scenarios that could be checked.
