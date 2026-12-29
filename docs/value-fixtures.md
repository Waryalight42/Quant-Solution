# From scanned amounts to a reserve decision

This offline benchmark asks whether a reading error changes a small account's
reserve check. The reference books and all printed entries are invented.
Eight grayscale pages have 20 amount cells and 36 controls. Each page has
two or three signed entries, all in one currency (USD, GBP or EUR).
Four reference accounts fall below their reserves. An account exactly at its
reserve passes.

## Blind evaluation

1. Choose the recognition engine, segmentation, units and parser before
   examining the results. Check `manifest()["frozen"]` and preserve the
   manifest hash with the run configuration.
2. Send only each page's PNG bytes and opaque page ID to a separate recognition
   process. Do not supply expected boxes, reserve values, row counts, layout
   rules or example transcriptions. Use an authorized local extraction path.
   This module invokes no OCR engine, writes no files and grants no permissions.
3. Preserve all predictions before scoring, including prose and other cells.
   Use one `ocr_fixtures.Prediction(text, box)` per detected cell. Map each
   box back to original pixels, as `(left, top, right, bottom)` from the top
   left with exclusive right and bottom edges. A prediction covering a whole
   row may miss the amount cell. Segmentation belongs to the evaluated system.
4. Use the same saved predictions for all parser comparisons. `score` accepts
   a mapping from page ID to a list or tuple of predictions. Its second
   argument is a function that receives a single text string and returns a
   Python `Decimal` in major currency units or `None`. The evaluator gives
   it no location, currency hint or expected amount. Once these results
   influence tuning, a fresh set is needed for a blind comparison.

The following smoke check exercises missing pages and requires no recognizer.

```python
from quant_solution.research.value_fixtures import manifest, pages, score, strict_amount

assert manifest()["frozen"] and len(pages()) == 8
empty = score({}, strict_amount)
assert empty["amounts"]["missing"] == 20
assert empty["impact"]["incomplete"] == 8
assert empty["impact"]["flip_rate"] is None
```

The `net-ledgers-v1` manifest SHA-256 is
`57de86afadcc4c6f8e4de7fb966566d35e9e91a180427a358471ef9b9cfb1a15`.
It covers the version, matching threshold, comparison rule, baseline grammar,
ordered IDs, dimensions, grayscale pixels, cell annotations and typed ledger
digests. The manifest reports PNG byte hashes separately to allow differences
in compression. The evaluator rejects a changed split. Record the code
revision as well since the digest does not cover all implementation details.

## Amounts and controls

Each prediction matches a cell only at intersection over union of at least
0.50. The labeled cells have positive gaps, so geometry alone identifies
at most one candidate cell. Text never breaks ties. Two detections qualifying
for the same amount make it ambiguous, even if the text agrees. The evaluator
rejects unknown IDs, boxes outside the page, invalid coordinates, over 500
detections per page or a transcript longer than 4,096 characters.

The independent `strict_amount` comparator expects one currency symbol
(`$`, `£` or `€`), a whole-number part and two fractional digits after a
period. Comma grouping is optional and must be consistent. It accepts an
optional sign before or after the symbol, a trailing minus or enclosing
parentheses for a debit. Minus can be ASCII or mathematical. It tolerates
outer spaces and tabs. It rejects conflicting signs, unmarked amounts,
mixed separators, lookalike letters, captions and partial matches.
It makes no attempt to infer missing glyphs or repair a number.

- `amounts.accuracy` divides exact signed cent matches by all 20 references.
  `coverage` divides usable readings by all references. `parsed_accuracy`
  considers only usable readings. `raw_exact` counts identical transcripts
  before numeric interpretation. `sign_errors` counts changes in whether a
  reading is negative.
- Missing, ambiguous, blank, unparsed and visibly conflicting currency cells
  prevent completion. Non-finite or fractional-cent readings are unusable.
  The exact conversion also requires fewer than 10^17 absolute cents, at
  most 32 coefficient digits and a Decimal exponent from −32 through 14.
  Returning a float is a programming error. The evaluator never rounds.
- If a supplied parser accepts a bare number, its unit is assumed from the
  ledger and the omission increments `currency_missing`. `exact_with_symbol`
  counts exact readings with the expected symbol present. An unexpected
  Unicode currency symbol or multiple symbols invalidate an otherwise parsed
  cell. This check does not interpret alphabetic currency codes.
- In `controls`, `accepted` counts non-amount cells with one or more usable
  numeric parses. `false_accept_rate` divides that count by controls with a
  matched prediction. Missing controls are reported separately. Numeric
  predictions outside any cell appear in `accepted_unassigned`.

## Decision impact

All arithmetic uses signed integer cents. A page triggers an alarm if the sum
of its entries is **strictly less than** its preset reserve. Each typed
reference also supplies an independently specified net and expected alarm.
No amounts are combined between currencies or pages.

`impact.complete` requires one usable reading per amount. Incomplete pages
produce no net or decision. `unscored_alarms` counts expected breaches in
those pages. Among complete pages, `missed_alarms` counts an expected breach
that went undetected and `false_alarms` counts an incorrect warning.
`flip_rate` divides their sum by complete pages. `miss_rate` and
`false_alarm_rate` use complete reference breaches and complete reference
non-breaches respectively. A zero denominator gives JSON `null`.

The impact calculation assumes the evaluator knows which cells to sum.
Numbers falsely extracted from a caption or whitespace do not enter the
net. `complete_without_extras` separately counts complete pages with no such
additional numbers. Always report coverage and controls beside the flip
rate. This conditional arithmetic test does not establish that a system can
identify the right account or decide which entries should be posted.

## Reproducibility and limits

The renderer uses the same installed Pillow, FreeType and ReportLab Vera
faces as the [line fixtures](ocr-fixtures.md). New layouts vary column order,
spacing, grouping, debit conventions, magnitude, scan quality and typography.
The pages include fees and number-like captions. They do not cover
multi-currency conversion, decimal-comma formats, handwriting or real
statements. Small, deliberately sensitive margins are overrepresented.

Run `python -m unittest discover -s tests -p test_value_fixtures.py -v`.
The scorer checks include a pair of one-cent changes producing one missed
alarm and one false alarm, two wrong entries whose net error is zero,
an omitted sign, a duplicate detection and an all-missing run. The typed
reference text yields 20 exact cells and no control accepts with the strict
parser. These are evaluator self-checks. OCR performance requires a separate
run on the images.
