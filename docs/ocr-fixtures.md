# Synthetic OCR line benchmark

Use this small offline benchmark to measure whether a recognizer locates and
transcribes financial and mathematical lines. The tests exercise typesetting,
labels and scoring. They make no claim about any OCR model's accuracy.

## Frozen inputs

| Split | Pages | Labeled regions | Purpose |
| --- | ---: | ---: | --- |
| `calibration` | 2 | 10 | Shipping weights, geometry and instructions |
| `holdout` | 9 | 50 | 35 numeric or mathematical lines and 15 prose lines |
| `confirmation` | 6 | 43 | 26 numeric or mathematical lines and 17 prose lines |

The confirmation pages were rendered and frozen separately after the first
holdout had been examined. They include signed refunds, polynomial examples,
integration weights, survival probabilities and two prose controls. The
confirmation scorer extends the critical operator set with yen and the
approximation sign. No existing split changed. See [recognition results](ocr-comparison.md).

The holdout covers signed changes, currency amounts, discounting, lagged
indices, orders of magnitude, exposure inequalities and sampling statistics.
It includes separate columns, a prose-only page and a blank scan. The prose
page is a negative control when detecting only math. A blank scan has no
expected regions in either scoring mode. Families and transcriptions are
disjoint between splits. Some visual conventions and fonts are shared.

The source defines transcriptions before rendering. Script runs use a smaller
face above or below the baseline. Annotations use the ink extents of the
typeset runs, transformed through the page rotation and rounded outward.
The renderer works at double resolution, then applies one fixed profile per
page. Profiles cover clear print, slanted scans, low-resolution copies and
uneven illumination with soft focus. Non-print profiles include deterministic
sensor grain. These effects approximate scans. They do not establish
performance on handwriting, mixed fonts, real statements or dense PDFs.
Content and degradation vary together, so a family difference cannot isolate
the effect of a particular degradation.

### Reproduce the inputs

The reference environment used Pillow 13.0.0 with FreeType 2.14.3 and ReportLab
5.2.0. Regular and bold Bitstream Vera faces are read from the installed
ReportLab package. The project distributes no font files. Install the project's
`layout` or `ocr` extra plus its `quality` dependency group for rendering.
The optional independent check uses RapidFuzz 4.0.1 from `metrics`.
With these packages already available, run from the project environment.

```sh
python -m unittest discover -s tests -p "test_ocr_fixtures.py" -v
```

The `synthetic-lines-v1` split hashes are SHA-256 digests.

| Split | Manifest SHA-256 |
| --- | --- |
| `calibration` | `73b68add03add1731d42556ffaedaaa31322d07046ade2839a3a63899f6965e5` |
| `holdout` | `31a6aa38dcb2f6b58806fbaa7f7c0f8da7d4d214d0081e814fd36bf76c9f824b` |
| `confirmation` | `da5edd51900b3ed977e74e80a63bc49c79c52f26161de9511aabc01e32114826` |

`manifest(split)` reports page hashes and a `frozen` flag. The split digest
covers the version, split name, matching threshold and ordered page IDs,
dimensions, grayscale pixel digests and annotation digests. Annotation hashes
include the family, prose flag, original text and pixel box. Separate PNG byte
hashes allow transport checks without making encoder compression part of
the split identity. Rendering can vary with native libraries. If the frozen
digest differs, scoring stops. Check the renderer versions and report the
difference. A deliberate change requires a new benchmark version.

## Recognition protocol

1. Tune only on `pages("calibration")` and `calibration_labels()`. Choose
   the scoring mode, recognizer, preprocessing and grouping rules in advance.
2. Freeze that configuration. Use a separate recognition process that receives
   only PNG bytes and an opaque ID. Give it no fixture source, reference boxes,
   family names or annotations. Each `Page` exposes `page_id`, `png`,
   `width` and `height`. Map resized or cropped outputs back to original pixels.
3. Preserve the predictions and run configuration before scoring. Record the
   manifest hash, package versions and the relevant code revision. These are
   public synthetic examples. Once results inform tuning, a fresh holdout is
   needed for a new independent assessment.

A scorer input is a mapping from page ID to an ordered sequence of
`Prediction(text, box)` records. Each item describes one line within one
column. The box uses `(left, top, right, bottom)` pixel edges from the top left,
with right and bottom excluded. Fractional edges are valid. Unknown page IDs,
non-finite edges, out-of-page boxes and nonpositive areas are rejected.

The following smoke check makes no recognition calls. Its calibration result
checks the scorer with the labels themselves. The empty holdout example
demonstrates how absent predictions are counted.

```python
from quant_solution.research.ocr_fixtures import (
    calibration_labels, manifest, pages, score,
)

assert manifest()["frozen"]
assert len(pages()) == 9
assert score(calibration_labels(), "calibration")["overall"]["exact"] == 10
assert score({})["overall"]["missing"] == 50
```

For real predictions, call `score(predictions, targets="all")`. Set
`targets="math"` for a detector that should return only mathematical or
numeric lines. Prose hits then count as extras. Pass `verify_distance=True`
to check every raw and normalized edit distance against
`rapidfuzz.distance.Levenshtein.distance`, including blank, missing and extra
regions. A disagreement raises an error. The `distance_check` result records
the backend, version and number of comparisons by region. The check is off by
default and does not independently validate alignment or critical-error labels.

## Reading the report

- `overall` pools counts across the split. `families` applies the same
  definitions per family. `regions` gives the page ID, zero-based reference and
  prediction indices, intersection over union (IoU), outcome and critical edit
  count. It excludes the actual text.
- Match by geometry alone at IoU of at least 0.50. Reference boxes have
  positive gaps, so one prediction can qualify for at most one reference.
  Highest IoU wins, with input order breaking ties. Duplicates are extras.
  Extras meeting the threshold inherit the overlapped family. Others are
  `unassigned` and still count in the overall results.
- `precision` and `recall` measure localization. A matched whitespace-only
  or empty transcript is `blank` and counts as a localized region with all
  reference characters deleted. A reference with no match is `missing`.
  Absent pages contribute all their reference regions as missing. A
  geometrically unmatched prediction is `extra`.
- `exact_rate` and `normalized_exact_rate` divide correct lines by all
  references. `normalized_precision` divides normalized hits by all predicted
  boxes. `normalized_exact` includes exact hits. Region outcomes distinguish
  `exact`, `normalized` and `wrong` after handling blanks and misses.
- `cer` is summed character-level Levenshtein edits divided by reference
  characters. It counts missing lines as deletions and extras as insertions.
  It can exceed one. `normalized_cer` applies the same rule after normalization.
  A zero denominator gives JSON `null`.
- Normalization uses Unicode NFC, collapses whitespace, maps the mathematical
  minus to ASCII hyphen-minus and converts Unicode superscript or subscript
  digit/sign runs to `^` or `_` notation. Multiple script characters use braces.
  Single alphanumeric script braces are optional. Case, internal word breaks,
  decimal marks, signs, grouping separators and operator distinctions remain.
- `critical_digit_errors` and `critical_operator_errors` count normalized edits
  involving decimal digits or mathematical and financial symbols, including
  signs, decimal and grouping marks next to digits, script markers and
  scientific-notation exponents. Both categories can flag one substitution.
  `critical_errors` counts their union and `critical_regions` counts affected
  regions. Caption and prose families are excluded from critical counts.
  For equal edit costs, the alignment prefers a character match, then a
  substitution, deletion or insertion. These flags support review and do
  not measure financial harm or mathematical equivalence.
