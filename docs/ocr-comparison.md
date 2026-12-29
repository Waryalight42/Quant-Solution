# Which OCR reading should I review?

For small, printed formulas try **PP-OCRv6 with an ink outline**. Inspect
the proposed script positions next to the original image before copying any
formula. For a faster first look at separated columns, try Tesseract's
`segmentation="sparse"`. Keep the unmodified source, bounding box and
transcription. No choice is reliable enough here for automatic approval.

## What the numbers mean

[Independent synthetic pages](ocr-fixtures.md) supply labels from typesetting.
The first set of nine evaluation pages became development material after
inspection. The rules for the six *confirmation* pages were fixed before
scoring. The recognizer saw page pixels alone. Both accuracy tables use
one-to-one region matches at intersection over union ≥ 0.50. Each matched
reading must also equal the reference after the limited typography
normalization in the fixture guide to count as a normalized match.

*Ink* trims the original box to connected foreground marks within it.
*Hint* applies the optional position suggestions to the trimmed result.
Those columns count normalized matches out of **all** labels. The raw
character error rate (CER) includes missing and extra lines. Timing is
seconds per split including the one-use CPU workers, model initialization
and library storage. It excludes scoring and the optional position pass.
Timings are single observations on Windows x64 and CPython 3.13.1.

### Confirmation, 43 regions including 26 quantitative lines

| Engine and setting | Located | Extra | Exact | Normalized | Ink | Hint | Raw CER | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Tesseract fast | 38 | 1 | 19 | 19 | 19 | 19 | .214 | 2.37 |
| Tesseract best | 38 | 1 | 18 | 18 | 18 | 18 | .240 | 3.40 |
| Fast sparse | 43 | 2 | 20 | 20 | 20 | 20 | .156 | 2.20 |
| Best sparse | 43 | 2 | 19 | 19 | 19 | 19 | .178 | 2.75 |
| Fast enlarged | 37 | 2 | 19 | 19 | 19 | 19 | .274 | 3.00 |
| Best enlarged | 37 | 2 | 17 | 17 | 17 | 17 | .279 | 3.64 |
| PP-OCRv4 | 43 | 0 | 12 | 15 | 15 | 18 | .134 | 10.36 |
| PP-OCRv4 enlarged | 43 | 0 | 11 | 15 | 15 | 19 | .107 | 11.63 |
| PP-OCRv6 | 29 | 14 | 15 | 18 | 32 | 35 | .349 | 11.71 |
| PP-OCRv6 enlarged | 28 | 15 | 14 | 19 | 34 | 36 | .372 | 14.72 |

PP-OCRv6 localized all 43 regions after trimming. The three proposed script
readings on the original-resolution pages brought the **overall** CER from
.076 after trimming to .059. Two digit edits and six critical operator edits
remained. Enlargement also reached .059 but left four digit and eleven
operator edits. A single whole-line match count hides those differences.

The original detector found 22 of 26 quantitative lines with PP-OCRv6
and hints, of which 17 matched after normalization. It missed currency signs
preceded by a minus. After that result, a revised quantity grammar recovered
all four cases. On replay it located 26 and matched 21, with no extra hits.
This last result is a regression check on inspected data. It needs new
independent pages. The detector flags literal strings and never treats
a currency mark or parentheses as a verified accounting convention.

### Earlier development set, 50 regions including 35 quantitative lines

| Engine and setting | Located | Extra | Exact | Normalized | Ink | Hint | Raw CER |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Fast / best | 34 / 34 | 8 / 8 | 11 / 11 | 11 / 12 | 11 / 12 | 11 / 12 | .596 / .599 |
| Fast / best sparse | 49 / 49 | 21 / 22 | 24 / 23 | 24 / 24 | 24 / 24 | 24 / 24 | .263 / .261 |
| Fast / best enlarged | 26 / 26 | 12 / 12 | 8 / 8 | 8 / 8 | 8 / 8 | 8 / 8 | .765 / .766 |
| PP-OCRv4 | 50 | 0 | 17 | 23 | 23 | 30 | .144 |
| PP-OCRv4 enlarged | 50 | 0 | 20 | 25 | 25 | 30 | .128 |
| PP-OCRv6 | 35 | 15 | 21 | 23 | 37 | 43 | .420 |
| PP-OCRv6 enlarged | 36 | 14 | 21 | 25 | 37 | 45 | .393 |

The first v6 readings came from a separate compatibility probe. The
confirmation set used the [integrated CPU worker](rapid.md) throughout.
Cross-engine agreement is a weak cue. Fast sparse and PP-OCRv4 agreed
after removing whitespace in 19 regions on each split. Only 13 of those
19 original readings were exact on confirmation, down from 19 earlier.
Whitespace can change meaning. One earlier v6 reading even reversed an
equation. Similar CER does not establish mathematical equivalence.

## Reproduce the comparison

The [fixture guide](ocr-fixtures.md) specifies rendering dependencies.
Use the [separate RapidOCR profiles](rapid.md). For Tesseract use the OCR
extra and separate directories each containing `eng.traineddata` from
[fast](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd)
and [best](https://github.com/tesseract-ocr/tessdata_best/tree/e12c65a915945e4c28e237a9b52bc4a8f39a0cec).
Check the digests in [the third-party register](../THIRD_PARTY.yml).
No trial downloads data. Use only the switches for installed components.

```sh
python -m quant_solution.research.ocr_trials --split confirmation --rapid --layout-review
python -m quant_solution.research.ocr_trials --split holdout --english fast --best best --sparse --prepare --verify-distance --verify-rates
```

Add `--prepare` to the first command for enlarged RapidOCR results.
The extra pass uses grayscale autocontrast at 1% and 2× Lanczos resizing.
Coordinates are converted back to the original page. Install the metrics
extra for the two verification switches. RapidFuzz checks individual edit
distances. JiWER reaggregates raw and normalized CER, retaining whitespace
and counting insertions on blank references. JiWER itself uses RapidFuzz.
Both checks agreed across all 20 original engine and split combinations.
Neither independently checks region alignment or the meaning of an error.

For other analyses, call `capture(Setting("rapid", "rapidocr"), "confirmation")`
from `quant_solution.research.ocr_trials`. Hold on to that snapshot before
calling `evaluate`, `layout_review` or `agreement`. Digests detect changes to
the saved predictions and settings. Replay also checks the rendered pixels,
page inventory, versions, bounds and prediction sizes. These consistency
checks cannot authenticate who ran an experiment.

## Inspect a source locally

```python
from quant_solution.documents.positions import inspect_positions

# library is a Library and run is a permitted raster extraction.
for hint in inspect_positions(library, run.id):
    print(hint.observation, hint.original_box, hint.ink_box)
    print(hint.raw, hint.proposed, hint.findings)
```

This operation rechecks current permissions after image analysis. It uses
OpenCV Otsu thresholding and connected components. The estimated main text
baseline comes from taller glyphs. Only aligned runs with compatible
characters receive a proposed `^` or `_` insertion. An uncertain grouping
produces a flag or no suggestion. Pixel crops stay inside the selected box,
with at most 128 lines, one million pixels per crop and twelve million in
total. Original records remain unchanged. Superscripted notes, touching
symbols, skew, touching columns, variables with similar shapes and missing
signs all need visual review. Results cover only these synthetic printed
pages. Test unseen document families before relying on this ordering.
