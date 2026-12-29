"""Fixture/scorer invariants only. Nothing here invokes a recognizer."""

from __future__ import annotations

import json
import unittest
from dataclasses import fields, replace
from hashlib import sha256
from importlib.resources import files
from importlib.util import find_spec
from io import BytesIO
from itertools import combinations
from unittest.mock import patch

from quant_solution.research import ocr_fixtures as bench
from quant_solution.research.ocr_fixtures import Prediction, normalize, score


def _oracle(split: str = "holdout", *, math_only: bool = False) -> dict[str, list[Prediction]]:
    return {
        case.page.page_id: [
            Prediction(r.text, r.box) for r in case.regions if not math_only or not r.prose
        ]
        for case in bench._examples(split)
    }


class TranscriptionTests(unittest.TestCase):
    def test_normalization_respects_mathematical_distinctions(self) -> None:
        self.assertEqual(normalize("  A₁₂  =\n 10⁻³  "), "A_{12} = 10^{-3}")
        self.assertEqual(normalize("x² − y^{1}"), "x^2 - y^1")
        for left, right in [
            ("+1.05", "−1.05"),
            ("1.05", "105"),
            ("10^2", "102"),
            ("x", "X"),
            ("1 23", "123"),
            ("2×3", "2x3"),
            ("0", "O"),
            ("x_2", "x^2"),
        ]:
            self.assertNotEqual(normalize(left), normalize(right))

    def test_error_alignment(self) -> None:
        for reference, observed, costs in [
            ("-6.30", "+6.30", (1, 0, 1, 1)),
            ("8.23", "823", (1, 0, 1, 1)),
            ("x^8", "x^3", (1, 1, 0, 1)),
            ("x^8", "x8", (1, 0, 1, 1)),
            ("1E+4", "1+4", (1, 0, 1, 1)),
            ("7", "*", (1, 1, 1, 1)),
            ("", "−7", (2, 1, 1, 2)),
            ("kitten", "sitting", (3, 0, 0, 0)),
        ]:
            self.assertEqual(bench._edits(normalize(reference), normalize(observed)), costs)


@unittest.skipUnless(find_spec("PIL") and find_spec("reportlab"), "Needs Pillow and ReportLab")
class FixtureTests(unittest.TestCase):
    def test_embedded_font_coverage(self) -> None:
        from reportlab.pdfbase.ttfonts import TTFontFile

        chars = {
            ord(c)
            for split in ("holdout", "calibration", "confirmation")
            for example in bench._examples(split)
            for r in example.regions
            for c in r.text
        }
        for name in ("Vera.ttf", "VeraBd.ttf", "VeraIt.ttf", "VeraBI.ttf"):
            data = files("reportlab").joinpath("fonts", name).read_bytes()
            face = TTFontFile(BytesIO(data))
            self.assertFalse({code for code in chars if not face.charToGlyph.get(code)})

    @unittest.skipUnless(find_spec("rapidfuzz"), "Needs the metrics extra")
    def test_independent_distance_check(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        rows[0] = replace(rows[0], text="")
        rows[1] = replace(rows[1], text="With edits")
        rows[3] = replace(rows[3], text=rows[3].text.replace("−", "-"))
        rows.pop()
        rows.append(rows[2])
        report = score(predictions, verify_distance=True)
        check = report["distance_check"]
        self.assertEqual(check["regions_checked"], 51)
        self.assertTrue(check["raw_verified"])
        self.assertTrue(check["normalized_verified"])
        self.assertIsNone(score(predictions)["distance_check"])
        with (
            patch("rapidfuzz.distance.Levenshtein.distance", return_value=-1),
            self.assertRaises(RuntimeError),
        ):
            score(predictions, verify_distance=True)

    def test_manifest_and_replay(self) -> None:
        self.assertEqual(
            [f.name for f in fields(bench.Page)], ["page_id", "png", "width", "height"]
        )
        for split, expected in (
            ("calibration", "73b68add03add1731d42556ffaedaaa31322d07046ade2839a3a63899f6965e5"),
            ("holdout", "31a6aa38dcb2f6b58806fbaa7f7c0f8da7d4d214d0081e814fd36bf76c9f824b"),
            ("confirmation", "da5edd51900b3ed977e74e80a63bc49c79c52f26161de9511aabc01e32114826"),
        ):
            first = bench.pages(split)
            manifest = bench.manifest(split)
            self.assertEqual(manifest["sha256"], expected)
            self.assertTrue(manifest["frozen"])
            for entry, page in zip(manifest["pages"], first, strict=True):
                self.assertEqual(entry["png_sha256"], sha256(page.png).hexdigest())
            bench._examples.cache_clear()
            bench._font.cache_clear()
            self.assertEqual(bench.pages(split), first)
            self.assertEqual(bench.manifest(split), manifest)

    def test_annotations_are_disjoint_and_cover_rendered_ink(self) -> None:
        from PIL import Image, ImageDraw

        by_split = []
        for split in ("calibration", "holdout", "confirmation"):
            families = set()
            texts: set[str] = set()
            for example in bench._examples(split):
                page = example.page
                with Image.open(BytesIO(page.png)) as image:
                    self.assertEqual(image.size, (page.width, page.height))
                    self.assertEqual(image.mode, "L")
                    self.assertEqual(sha256(image.tobytes()).hexdigest(), example.pixels_sha256)
                    ink = image.point(lambda v: 255 if v < 128 else 0)
                draw = ImageDraw.Draw(ink)
                for i, region in enumerate(example.regions):
                    families.add(region.family)
                    self.assertNotIn(normalize(region.text), texts)
                    texts.add(normalize(region.text))
                    x, y, right, bottom = region.box
                    self.assertTrue(0 < x < right < page.width and 0 < y < bottom < page.height)
                    for other in example.regions[:i]:
                        a, b, c, d = other.box
                        self.assertTrue(right < a or c < x or bottom < b or d < y)
                    self.assertIsNotNone(ink.crop(region.box).getbbox())
                    draw.rectangle((x, y, right - 1, bottom - 1), fill=0)
                self.assertIsNone(ink.getbbox())
            by_split.append((families, texts))
        for first, second in combinations(by_split, 2):
            for values, other_values in zip(first, second, strict=True):
                self.assertTrue(values.isdisjoint(other_values))

    def test_confirmation_layout_and_controls(self) -> None:
        pages = bench.pages("confirmation")
        self.assertEqual(len(pages), 6)
        self.assertEqual(len({page.width for page in pages}), 6)
        all_lines = _oracle("confirmation")
        all_result = score(all_lines, "confirmation")["overall"]
        self.assertEqual(all_result["reference_characters"], 674)
        self.assertEqual(all_result["exact"], 43)
        self.assertEqual(all_result["cer"], 0)
        mixed = score(all_lines, "confirmation", targets="math")
        self.assertEqual(mixed["overall"]["exact"], 26)
        self.assertEqual(mixed["families"]["editorial"]["extra"], 17)
        self.assertEqual(mixed["overall"]["precision"], 26 / 43)
        numeric_only = _oracle("confirmation", math_only=True)
        self.assertEqual(sum(not items for items in numeric_only.values()), 2)
        math_result = score(numeric_only, "confirmation", targets="math")["overall"]
        self.assertEqual(math_result["reference_characters"], 292)
        self.assertEqual(math_result["precision"], 1)
        self.assertEqual(math_result["recall"], 1)
        self.assertEqual(math_result["critical_errors"], 0)
        with self.assertRaises(ValueError):
            score(all_lines, "holdout")

    def test_confirmation_new_operators_and_script_mistakes(self) -> None:
        predictions = _oracle("confirmation")
        for symbol in "¥≈^_":
            candidates = (
                (lines, i)
                for lines in predictions.values()
                for i, item in enumerate(lines)
                if symbol in item.text
            )
            lines, i = next(candidates)
            lines[i] = replace(lines[i], text=lines[i].text.replace(symbol, "", 1))
        totals = score(predictions, "confirmation")["overall"]
        self.assertEqual(totals["critical_operator_errors"], 4)
        self.assertEqual(totals["critical_digit_errors"], 0)
        self.assertEqual(totals["cer"], 4 / 674)

    def test_confirmation_editorial_markers_are_not_equations(self) -> None:
        # Even mathematically plausible OCR substitutions over footnotes or section
        # numbers must not improve math recall.
        predictions = _oracle("confirmation", math_only=True)
        controls = [
            case for case in bench._examples("confirmation") if all(r.prose for r in case.regions)
        ]
        for case in controls:
            predictions[case.page.page_id] = [Prediction("x^2", r.box) for r in case.regions]
        report = score(predictions, "confirmation", targets="math")
        self.assertEqual(report["families"]["editorial"]["extra"], 11)
        self.assertEqual(report["overall"]["precision"], 26 / 37)
        self.assertEqual(report["overall"]["recall"], 1)
        self.assertEqual(report["overall"]["normalized_cer"], 33 / 292)

    def test_modified_annotations_cannot_be_scored(self) -> None:
        example = bench._examples("holdout")[0]
        altered = replace(example, regions=example.regions[:-1])
        with patch.object(bench, "_examples", return_value=(altered,)):
            self.assertFalse(bench.manifest()["frozen"])
            with self.assertRaises(RuntimeError):
                score({})

    def test_oracle_in_any_order(self) -> None:
        calibration = score(bench.calibration_labels(), "calibration")
        self.assertEqual(calibration["overall"]["exact"], 10)
        report = score({key: rows[::-1] for key, rows in _oracle().items()})
        self.assertEqual(report["overall"]["references"], 50)
        self.assertEqual(report["overall"]["reference_characters"], 735)
        self.assertEqual(len(report["regions"]), 50)
        for row in [report["overall"], *report["families"].values()]:
            self.assertEqual(row["exact_rate"], 1)
            self.assertEqual(row["normalized_exact_rate"], 1)
            self.assertEqual(row["cer"], 0)
            self.assertEqual(row["normalized_cer"], 0)
            self.assertEqual(row["critical_errors"], 0)
            self.assertEqual(row["precision"], 1)
            self.assertEqual(row["recall"], 1)
        json.dumps(report, allow_nan=False)

    def test_cross_column_sign_swap_is_not_two_hits(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        left, right = rows[2:4]
        rows[2] = replace(left, text=right.text)
        rows[3] = replace(right, text=left.text)
        result = score(predictions)
        changed = result["families"]["changes"]
        self.assertEqual(changed["wrong"], 2)
        self.assertEqual(changed["critical_operator_errors"], 2)
        self.assertEqual(changed["critical_digit_errors"], 0)
        self.assertEqual(changed["critical_regions"], 2)
        self.assertEqual(result["overall"]["exact"], 48)
        self.assertEqual(result["overall"]["cer"], 2 / 735)

    def test_normalized_minus_digit_and_decimal_edits(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        rows[2] = replace(rows[2], text=rows[2].text.replace("0", "8", 1))
        rows[3] = replace(rows[3], text=rows[3].text.replace("−", "-"))
        rows[4] = replace(rows[4], text=rows[4].text.replace(".", ""))
        totals = score(predictions)["overall"]
        self.assertEqual(totals["exact"], 47)
        self.assertEqual(totals["normalized_exact"], 48)
        self.assertEqual(totals["critical_digit_errors"], 1)
        self.assertEqual(totals["critical_operator_errors"], 1)
        self.assertEqual(totals["cer"], 3 / 735)
        self.assertEqual(totals["normalized_cer"], 2 / 735)

    def test_missing_blank_and_duplicate_stay_distinct(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        rows[0] = replace(rows[0], text=" \n")
        rows.pop()
        rows.append(rows[1])
        result = score(predictions)["overall"]
        self.assertEqual(result["matched"], 49)
        self.assertEqual(result["extra"], 1)
        self.assertEqual(result["blank"], 1)
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["wrong"], 0)
        self.assertEqual(result["exact"], 48)
        self.assertEqual(result["precision"], 49 / 50)
        self.assertEqual(result["recall"], 49 / 50)
        empty = score({})["overall"]
        self.assertEqual(empty["missing"], 50)
        self.assertEqual(empty["cer"], 1)
        self.assertIsNone(empty["precision"])
        self.assertEqual(empty["recall"], 0)

    def test_controls_and_insertions(self) -> None:
        predictions = _oracle(math_only=True)
        totals = score(predictions, targets="math")["overall"]
        self.assertEqual(totals["exact"], 35)
        self.assertEqual(totals["precision"], 1)
        self.assertEqual(totals["reference_characters"], 467)
        report = score(_oracle(), targets="math")
        self.assertEqual(report["families"]["prose"]["extra"], 15)
        self.assertEqual(report["overall"]["precision"], 35 / 50)
        self.assertEqual(report["overall"]["recall"], 1)
        self.assertEqual(report["overall"]["critical_errors"], 0)
        blank = next(p.page.page_id for p in bench._examples("holdout") if not p.regions)
        predictions[blank] = [Prediction("99", (25, 25, 65, 65))]
        report = score(predictions, targets="math")
        self.assertEqual(report["families"]["unassigned"]["extra"], 1)
        self.assertEqual(report["overall"]["critical_digit_errors"], 2)
        self.assertEqual(report["overall"]["cer"], 2 / 467)

    def test_iou_boundary_and_duplicate_order(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        original = rows[0]
        a, b, c, d = original.box
        rows[0] = replace(original, box=(a, b, (a + c) / 2, d))
        self.assertEqual(score(predictions)["overall"]["exact"], 50)
        rows[0] = replace(original, box=(a, b, (a + c) / 2 - 1, d))
        totals = score(predictions)["overall"]
        self.assertEqual((totals["missing"], totals["extra"]), (1, 1))
        self.assertEqual(totals["character_errors"], 2 * len(original.text))
        rows[0] = replace(original, text="wrong")
        rows.append(original)
        totals = score(predictions)["overall"]
        self.assertEqual((totals["wrong"], totals["extra"]), (1, 1))

    def test_reject_bad_ids_and_boxes(self) -> None:
        key = bench.pages()[0].page_id
        for box in (
            (-1, 0, 1, 2),
            (0, 0, 0, 1),
            (0, 0, 1, 99999),
            (0, 0, float("nan"), 1),
            (0, 0, 2, float("inf")),
        ):
            with self.assertRaises(ValueError):
                score({key: [Prediction("x", box)]})
        with self.assertRaises(ValueError):
            score({"unknown": []})
        with self.assertRaises(ValueError):
            score({}, "bogus")
        with self.assertRaises(ValueError):
            score({}, targets="unknown")


if __name__ == "__main__":
    unittest.main()
