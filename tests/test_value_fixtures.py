"""Accounting, typesetting and scoring checks. No recognizer or library extraction."""

from __future__ import annotations

import json
import unittest
from dataclasses import fields, replace
from decimal import Decimal, localcontext
from hashlib import sha256
from importlib.resources import files
from importlib.util import find_spec
from io import BytesIO
from unittest.mock import patch

from quant_solution.research import value_fixtures as trial
from quant_solution.research.ocr_fixtures import Page, Prediction
from quant_solution.research.value_fixtures import score, strict_amount


def _oracle() -> dict[str, list[Prediction]]:
    return {
        case.page.page_id: [Prediction(c.text, c.box) for c in case.cells]
        for case in trial._examples()
    }


def _replace(rows: list[Prediction], original: str, reading: str) -> None:
    index = next(i for i, prediction in enumerate(rows) if prediction.text == original)
    rows[index] = replace(rows[index], text=reading)


class AmountFormatTests(unittest.TestCase):
    def test_signs_and_grouping(self) -> None:
        for token in ("£-8,776.50", "-£8776.50", "€8,776.50−", "−$8776.50", "($8,776.50)"):
            self.assertEqual(strict_amount(token), Decimal("-8776.50"))
        for token in (" £46.27 ", "€+46.27", "+$46.27"):
            self.assertEqual(strict_amount(token), Decimal("46.27"))

    def test_refuse_guesses_and_conflicting_signs(self) -> None:
        for invalid in (
            "",
            "0.10",
            "O.10",
            "$1O.10",
            "£ 90.10",
            "$1.5",
            "€1.000",
            "$001.90",
            "$1,23.02",
            "€1.000,00",
            "$.50",
            "1.02$",
            "€1.03\n",
            "£$1.25",
            "−$-9.00",
            "(-€9.00)",
            "(€9.00",
            "$9.00)",
            "£+9.00-",
            "credit $9.00",
            "NaN",
            "£1e2",
            "$" + "9" * 48,
        ):
            self.assertIsNone(strict_amount(invalid))

    def test_exact_cents_are_context_independent(self) -> None:
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(trial._cents(Decimal("-1234567.8900")), -123456789)
            self.assertEqual(trial._cents(strict_amount("$1,234.56")), 123456)
            for value in ("0.001", "sNaN", "-Infinity", "1e999999", "1e-999999"):
                self.assertIsNone(trial._cents(Decimal(value)))
        with self.assertRaises(TypeError):
            trial._cents(4.12)  # type: ignore[arg-type]

    def test_independent_reference_arithmetic(self) -> None:
        self.assertEqual(len(trial._BOOKS), 8)
        self.assertEqual(sum(b.alarm for b in trial._BOOKS), 4)
        self.assertEqual(sum(len(b.amounts) for b in trial._BOOKS), 20)
        for book, table in zip(trial._BOOKS, trial._TABLES, strict=True):
            self.assertIn(len(book.amounts), (2, 3))
            self.assertEqual(sum(book.amounts), book.reference_net)
            self.assertEqual(book.reference_net < book.reserve, book.alarm)
            for cents, (_, printed) in zip(book.amounts, table.rows, strict=True):
                self.assertIn(trial._SYMBOLS[book.currency], printed)
                self.assertEqual(strict_amount(printed), Decimal(cents) / 100)


@unittest.skipUnless(find_spec("PIL") and find_spec("reportlab"), "Needs rendering dependencies")
class LedgerTests(unittest.TestCase):
    def test_frozen_content_and_replay(self) -> None:
        expected = "57de86afadcc4c6f8e4de7fb966566d35e9e91a180427a358471ef9b9cfb1a15"
        first = trial.pages()
        m = trial.manifest()
        self.assertTrue(m["frozen"])
        self.assertEqual(m["sha256"], expected)
        self.assertEqual([f.name for f in fields(Page)], ["page_id", "png", "width", "height"])
        self.assertEqual(len({page.page_id for page in first}), 8)
        self.assertEqual(len({page.width for page in first}), 8)
        for p, entry in zip(first, m["pages"], strict=True):
            self.assertEqual(sha256(p.png).hexdigest(), entry["png_sha256"])
        trial._examples.cache_clear()
        self.assertEqual(trial.pages(), first)
        self.assertEqual(trial.manifest(), m)
        book = replace(trial._BOOKS[0], reserve=1)
        with patch.object(trial, "_BOOKS", (book, *trial._BOOKS[1:])):
            self.assertFalse(trial.manifest()["frozen"])
            with self.assertRaises(RuntimeError):
                score({}, strict_amount)

    def test_visible_ink_and_font_coverage(self) -> None:
        from PIL import Image, ImageDraw
        from reportlab.pdfbase.ttfonts import TTFontFile

        chars = {ord(c) for ex in trial._examples() for cell in ex.cells for c in cell.text}
        for face in ("Vera.ttf", "VeraBd.ttf", "VeraIt.ttf"):
            data = files("reportlab").joinpath("fonts", face).read_bytes()
            font = TTFontFile(BytesIO(data))
            self.assertTrue(all(font.charToGlyph.get(code) for code in chars))
        for example in trial._examples():
            page = example.page
            with Image.open(BytesIO(page.png)) as image:
                self.assertEqual(image.mode, "L")
                self.assertEqual(image.size, (page.width, page.height))
                self.assertFalse(image.info)
                self.assertEqual(sha256(image.tobytes()).hexdigest(), example.pixels)
                ink = image.point(lambda pixel: 255 if pixel < 128 else 0)
            draw = ImageDraw.Draw(ink)
            for i, cell in enumerate(example.cells):
                x, y, a, b = cell.box
                self.assertTrue(0 < x < a < page.width and 0 < y < b < page.height)
                self.assertTrue(ink.crop(cell.box).getbbox())
                for previous in example.cells[:i]:
                    l, t, r, z = previous.box
                    self.assertTrue(a < l or r < x or b < t or z < y)
                draw.rectangle((x, y, a - 1, b - 1), fill=0)
            self.assertIsNone(ink.getbbox())

    def test_accounting_oracle_and_controls(self) -> None:
        calls: list[str] = []

        def checked(token: str) -> Decimal | None:
            calls.append(token)
            return strict_amount(token)

        report = score({k: list(reversed(v)) for k, v in _oracle().items()}, checked)
        self.assertEqual(len(calls), 56)
        self.assertEqual(report["amounts"]["exact"], 20)
        self.assertEqual(report["amounts"]["exact_with_symbol"], 20)
        self.assertEqual(report["controls"]["matched"], 36)
        self.assertEqual(report["controls"]["accepted"], 0)
        self.assertEqual(report["impact"]["net_exact"], 8)
        self.assertEqual(report["impact"]["complete_without_extras"], 8)
        self.assertEqual(report["impact"]["flips"], 0)
        self.assertEqual(report["impact"]["scored_alarms"], 4)
        json.dumps(report, allow_nan=False)

    def test_one_cent_errors_cross_both_sides_of_boundary(self) -> None:
        predictions = _oracle()
        first, second = list(predictions.values())[:2]
        _replace(first, "−$14.71", "−$14.70")
        _replace(second, "€−832.03", "€−832.04")
        report = score(predictions, strict_amount)
        impact = report["impact"]
        self.assertEqual(report["amounts"]["wrong"], 2)
        self.assertEqual(report["pages"][0]["error_cents"], 1)
        self.assertEqual(report["pages"][1]["error_cents"], -1)
        self.assertEqual(impact["net_exact"], 6)
        self.assertEqual(impact["missed_alarms"], 1)
        self.assertEqual(impact["false_alarms"], 1)
        self.assertEqual(impact["flip_rate"], 2 / 8)
        self.assertEqual(impact["miss_rate"], 1 / 4)
        self.assertEqual(impact["false_alarm_rate"], 1 / 4)

    def test_sign_loss_and_offsetting_errors(self) -> None:
        predictions = _oracle()
        first, second = list(predictions.values())[:2]
        _replace(first, "($1,210.10)", "$1,210.10")
        _replace(second, "€982.03", "€981.03")
        _replace(second, "€−832.03", "€−831.03")
        report = score(predictions, strict_amount)
        self.assertEqual(report["amounts"]["sign_errors"], 1)
        self.assertEqual(report["amounts"]["wrong"], 3)
        self.assertEqual(report["pages"][0]["decision"], "missed_alarm")
        self.assertEqual(report["pages"][1]["error_cents"], 0)
        self.assertEqual(report["impact"]["net_exact"], 7)

    def test_incomplete_pages_never_default_to_zero(self) -> None:
        predictions = _oracle()
        first, second, third, fourth = list(predictions.values())[:4]
        first.pop(2)
        _replace(second, "€982.03", " ")
        third.append(third[2])
        _replace(fourth, "$+88.55", "$+88.O5")
        report = score(predictions, strict_amount)
        for outcome in ("missing", "blank", "ambiguous", "unparsed"):
            self.assertEqual(report["amounts"][outcome], 1)
        self.assertEqual(report["impact"]["complete"], 4)
        self.assertEqual(report["impact"]["unscored_alarms"], 2)
        for page in report["pages"][:4]:
            self.assertIsNone(page["net_cents"])
            self.assertIsNone(page["alarm"])
            self.assertEqual(page["decision"], "incomplete")
        empty = score({}, strict_amount)
        self.assertEqual(empty["impact"]["incomplete"], 8)
        self.assertIsNone(empty["impact"]["flip_rate"])
        self.assertIsNone(empty["controls"]["false_accept_rate"])
        self.assertIsNone(empty["amounts"]["parsed_accuracy"])

    def test_controls_and_unassigned_amounts_do_not_enter_oracle_totals(self) -> None:
        predictions = _oracle()
        rows = next(iter(predictions.values()))
        rows[0] = replace(rows[0], text="$0.20")
        rows.append(Prediction("€50.00", (3, 3, 32, 21)))
        result = score(predictions, strict_amount)
        self.assertEqual(result["controls"]["accepted"], 1)
        self.assertEqual(result["controls"]["accepted_unassigned"], 1)
        self.assertEqual(result["controls"]["false_accept_rate"], 1 / 36)
        self.assertEqual(result["impact"]["net_exact"], 8)
        self.assertEqual(result["impact"]["complete_without_extras"], 7)

    def test_currency_conflicts_and_absent_symbols(self) -> None:
        predictions = _oracle()
        first, second = list(predictions.values())[:2]
        _replace(first, "−$14.71", "−£14.71")
        _replace(second, "€982.03", "982.03")
        report = score(predictions, lambda s: Decimal(s) if s == "982.03" else strict_amount(s))
        self.assertEqual(report["amounts"]["currency_missing"], 1)
        self.assertEqual(report["amounts"]["currency_conflict"], 1)
        self.assertEqual(report["amounts"]["exact"], 19)
        self.assertEqual(report["amounts"]["exact_with_symbol"], 18)
        self.assertEqual(report["impact"]["complete"], 7)

    def test_bad_coordinates_unknown_pages_and_bad_callbacks(self) -> None:
        key = trial.pages()[0].page_id
        for coordinates in ((-1, 1, 20, 20), (0, 0, 0, 2), (0, 0, float("inf"), 5)):
            with self.assertRaises(ValueError):
                score({key: [Prediction("$9.99", coordinates)]}, strict_amount)
        with self.assertRaises(ValueError):
            score({"bad": []}, strict_amount)
        with self.assertRaises(ValueError):
            score({key: [Prediction("a", (0, 0, 1, 1))] * 501}, strict_amount)
        report = score(_oracle(), lambda _: Decimal("1.001"))
        self.assertEqual(report["amounts"]["unparsed"], 20)
        self.assertEqual(report["impact"]["complete"], 0)


if __name__ == "__main__":
    unittest.main()
