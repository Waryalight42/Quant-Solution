"""Review aids only. Never promote a position guess or an OCR vote to evidence."""

from __future__ import annotations

import unittest
from importlib.util import find_spec
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents import positions
from quant_solution.documents.base import Refused, Region, Unavailable
from quant_solution.documents.detection import detect
from quant_solution.documents.library import Library, scope
from quant_solution.infrastructure.isolated import WorkerError
from quant_solution.project import Project

_IMAGES = all(find_spec(dep) for dep in ("PIL", "cv2", "numpy"))


class RecognitionTests(unittest.TestCase):
    def test_quantity_mode_preserves_literal_signs_and_accounting(self):
        for text in (
            "(1,254.50)",
            "(£98.65)",
            "USD (7,432)",
            "−0.04",
            "−¥144",
            "($1,234)",
            "$−0.42",
            "- $352,789.40",
            "100 kg",
            "$5",
            "0.01%",
            "11 bps",
            ".45",
            "−3.0E-7",
        ):
            with self.subTest(text=text):
                self.assertFalse(detect(Region(text, "s")))
                [row] = detect(Region(text, "s"), quantities=True)
                self.assertEqual((row.raw, row.reason), (text, "quantity"))
        self.assertEqual(detect(Region("+2e−3", "s"), quantities=True)[0].reason, "quantity")
        for word in (
            "(2019)",
            "£+−4",
            "−€−3",
            "(−84)",
            "2009",
            "USD",
            "123.0  season",
            "−",
            "(4,32.0)",
            "0.5.4",
            "EUR (1,23)",
        ):
            self.assertFalse(detect(Region(word, "s"), quantities=True))
        self.assertFalse(detect(Region("$12.34", "s", warnings=("quarantine",)), quantities=True))
        for expr in ("x × 3", "9 ÷ 7"):
            self.assertEqual(detect(Region(expr, "s"))[0].raw, expr)

    def test_only_insert_and_never_repair_base_glyphs(self):
        for raw, code, expected in (
            ("x2 = 3", ".^..", "x^2 = 3"),
            ("y3 + 4", "._..", "y_3 + 4"),
            ("Rk-1", " .___".strip(), "R_{k-1}"),
            ("(1+i)−2", ".....^^", "(1+i)^{−2}"),
            ("b2+c3", ".^.._", "b^2+c_3"),
        ):
            self.assertEqual(positions._candidate(raw, code)[0], expected)
        for text, pattern in (
            ("v2", ".^^"),
            ("x_2", ".._"),
            ("z²", ".^"),
            ("$4", ".^"),
            ("x", "^"),
            ("a-", ".^"),
            ("a:2", ".^^"),
        ):
            value, flags = positions._candidate(text, pattern)
            self.assertIsNone(value)
            self.assertIn("ambiguous alignment", flags)
        self.assertEqual(positions._candidate("ab", ""), (None, ()))

    def test_reject_untrusted_worker_result(self):
        invalid: object
        for invalid in (
            [],
            [["X", None]],
            [["^", [2, 3, 10, 11]]],
            [["^", [0, 0, 9, 9]]],
            [["", [-1, 0, 1, 1]]],
            [["", [2.5, 2.5, float("nan"), 3]]],
            [["." * 257, None]],
            [[{}, None]],
            [[1]],
            [123],
        ):
            with (
                patch.object(positions, "run", return_value={"geometry": invalid}),
                self.assertRaises(Refused),
            ):
                positions.geometry(b"", "png", [(2, 2, 10, 10)])
        for status, error in (("unavailable", Unavailable), ("deadline", Refused)):
            with (
                patch.object(positions, "run", side_effect=WorkerError(status)),
                self.assertRaises(error),
            ):
                positions.geometry(b"", "png", [(0, 0, 1, 1)])

    def test_skip_empty_and_reject_many_before_launch(self):
        with patch.object(positions, "run") as runner:
            self.assertEqual(positions.geometry(b"", "png", []), [])
            with self.assertRaises(Refused):
                positions.geometry(b"", "png", [(0, 0, 1, 1)] * 129)
            runner.assert_not_called()


@unittest.skipUnless(_IMAGES, "Image analysis is optional")
class GeometryTests(unittest.TestCase):
    def test_independent_rectangle_coordinates_and_empty(self):
        from PIL import Image, ImageDraw

        frame = Image.new("L", (144, 88), 255)
        draw = ImageDraw.Draw(frame)
        for left in (28, 47, 82):
            draw.rectangle((left, 22, left + 12, 47), fill=0)
        draw.rectangle((66, 12, 74, 26), fill=0)
        buf = BytesIO()
        frame.save(buf, format="PNG")
        [g, empty] = positions.geometry(buf.getvalue(), "png", [(23, 4, 110, 54), (3, 56, 130, 86)])
        self.assertEqual(g, positions.Geometry("..^.", (28, 12, 95, 48)))
        self.assertEqual(empty, positions.Geometry("", None))
        for x in ([], [[1, 4, 156, 16]], [[True, 4, 6, 16]], [[1, 2, 3]], [[1, 2, 4, 2]]):
            with self.assertRaises(Refused):
                positions.analyze(buf.getvalue(), kind="png", boxes=x)

    @unittest.skipUnless(find_spec("rapidocr"), "Real RapidOCR worker required")
    def test_unchanged_evidence_and_revocation_mid_analysis(self):
        from PIL import Image, ImageDraw, ImageFont

        with TemporaryDirectory() as folder:
            library = Library(Project(folder, create=True))

            def decide(action, choice):
                library.permissions.decide(
                    scope("chart"), action, choice, reason="Test", evidence="Original pixels"
                )

            for action in (Action.STORE, Action.EXTRACT):
                decide(action, Decision.ALLOW)
            frame = Image.new("L", (480, 120), 255)
            ImageDraw.Draw(frame).text(
                (26, 18), "Data 452", font=ImageFont.load_default(size=47), fill=0
            )
            buf = BytesIO()
            frame.save(buf, format="PNG")
            run = library.extract(
                library.ingest("chart", buf.getvalue(), "png").id, engine="rapidocr"
            )
            rows = library.observations(run.id)
            hints = positions.inspect_positions(library, run.id)
            self.assertTrue(rows and hints)
            self.assertEqual(hints[0].observation, rows[0].id)
            self.assertEqual(hints[0].raw, rows[0].region.raw)
            self.assertEqual(hints[0].original_box, rows[0].region.box)
            self.assertEqual(library.observations(run.id), rows)

            def withdraw(data, kind, boxes):
                decide(Action.EXTRACT, Decision.DENY)
                return [positions.Geometry("", None)] * len(boxes)

            with (
                patch.object(positions, "geometry", side_effect=withdraw),
                self.assertRaises(PermissionError),
            ):
                positions.inspect_positions(library, run.id)
            with patch.object(positions, "geometry") as worker:
                with self.assertRaises(PermissionError):
                    positions.inspect_positions(library, run.id)
                worker.assert_not_called()
