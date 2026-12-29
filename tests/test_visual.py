"""Small synthetic documents only. Optical tests require an explicit local language pack."""

from __future__ import annotations

import os
import unittest
from importlib.util import find_spec
from io import BytesIO
from unittest.mock import patch

from quant_solution.documents import visual
from quant_solution.documents.base import Refused, Unavailable

_PDF = find_spec("pypdf") is not None
_LAYOUT = _PDF and find_spec("pdfplumber") is not None
_REPORT = find_spec("reportlab") is not None
_PIL = find_spec("PIL") is not None
_DATA = os.environ.get("QS_TEST_TESSDATA")
_OCR = _PIL and find_spec("tesserocr") is not None and bool(_DATA)


def _report() -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    out = BytesIO()
    doc = Canvas(out, pagesize=(520, 420), invariant=1)
    doc.setFont("Helvetica-Bold", 18)
    for i in range(3):
        doc.drawString(40, 360 - i * 30, f"Alpha {i}")
        doc.drawString(290, 360 - i * 30, f"Beta {i}")
    doc.grid([40, 260, 480], [50, 100, 150])
    for i in range(2):
        doc.drawString(50, 120 - i * 50, f"Net {i}")
        doc.drawString(290, 120 - i * 50, f"Total {i}")
    doc.showPage()
    doc.setFont("Helvetica-Bold", 28)
    doc.drawString(50, 200, "REVENUE 2026")
    doc.save()
    return out.getvalue()


def _raster(fmt: str = "PNG", *, blank: bool = False) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    out = BytesIO()
    image = Image.new("L", (530, 145), 255)
    if not blank:
        ImageDraw.Draw(image).text(
            (60, 40), "REVENUE 2026", font=ImageFont.load_default(size=48), fill=0
        )
    image.save(out, format=fmt)
    return out.getvalue()


class InputTests(unittest.TestCase):
    def test_invalid_input_never_imports_optional_engines(self):
        with patch.object(visual, "_backend") as loader:
            for kind, data in (
                ("ppt", b"x"),
                ("pdf", b""),
                ("jpeg", b"not jpeg"),
                ("png", b"not png"),
                ("pdf", b"%PDF-1.7\nno trailer"),
            ):
                with self.subTest(kind=kind), self.assertRaises(Refused):
                    visual.extract(data, kind)
            for page in (0, -1, True):
                with self.assertRaises(Refused):
                    visual.extract(b"%PDF-1.7\n%%EOF", "pdf", page=page)
            with self.assertRaises(Refused):
                visual.extract(b"x", "png", page=2)
            with self.assertRaises(Refused):
                visual.extract(b"x", "pdf", engine="tesserocr")
            with self.assertRaises(Refused):
                visual.extract(b"x", "pdf", engine="unknown")
            with self.assertRaises(Refused):
                visual.extract(b"x", "jpeg", engine="pypdf")
            loader.assert_not_called()

    def test_missing_backend_and_resource_failures(self):
        with (
            patch.object(visual, "import_module", side_effect=ImportError("fixture")),
            self.assertRaises(Unavailable),
        ):
            visual.extract(b"%PDF-1.7\n%%EOF", "pdf")
        with (
            patch.object(visual, "_reader", side_effect=MemoryError),
            self.assertRaises(MemoryError),
        ):
            visual.extract(b"x", "pdf")

    def test_backend_diagnostics_do_not_echo_payload(self):
        with (
            patch.object(visual, "_reader", side_effect=ValueError("mock contents")),
            self.assertRaises(Refused) as caught,
        ):
            visual.extract(b"x", "pdf")
        self.assertNotIn("mock contents", str(caught.exception))


@unittest.skipUnless(_PDF, "requires the pdf extra")
class PdfTests(unittest.TestCase):
    def test_invalid_envelopes_and_page_count(self):
        from pypdf import PdfWriter

        with self.assertRaises(Refused):
            visual.extract(b"%PDF-1.7\nmalformed\n%%EOF", "pdf")
        builder = PdfWriter()
        for _ in range(65):
            builder.add_blank_page(200, 200)
        out = BytesIO()
        builder.write(out)
        with self.assertRaises(Refused):
            visual.extract(out.getvalue(), "pdf", page=1)

    def test_refuse_encryption_attachments_and_open_actions(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject

        for choice in ("encrypted", "attachment", "action"):
            builder = PdfWriter()
            builder.add_blank_page(200, 200)
            if choice == "encrypted":
                builder.encrypt("synthetic")
            elif choice == "attachment":
                builder.add_attachment("sample.txt", b"example")
            else:
                builder.root_object[NameObject("/OpenAction")] = DictionaryObject()
            out = BytesIO()
            builder.write(out)
            with self.subTest(choice=choice), self.assertRaises(Refused):
                visual.extract(out.getvalue(), "pdf", engine="pypdf")

    def test_blank_page_never_starts_ocr(self):
        from pypdf import PdfWriter

        builder = PdfWriter()
        builder.add_blank_page(200, 200)
        out = BytesIO()
        builder.write(out)
        with patch.object(visual, "_recognize") as recognize:
            result = visual.extract(out.getvalue(), "pdf")
            self.assertFalse(result.regions)
            self.assertIn("no-native-text-page-1", result.warnings)
            recognize.assert_not_called()

    @unittest.skipUnless(_REPORT, "requires synthetic PDF generator")
    def test_plain_page_and_missing_layout(self):
        doc = _report()
        plain = visual.extract(doc, "pdf", page=2, engine="pypdf")
        self.assertEqual(plain.engine, "pypdf")
        self.assertEqual(plain.regions[0].raw.strip(), "REVENUE 2026")
        self.assertIsNone(plain.regions[0].box)
        with self.assertRaises(Refused):
            visual.extract(doc, "pdf", page=3)
        original = visual._backend

        def missing(name: str):
            if name == "pdfplumber":
                raise Unavailable("test")
            return original(name)

        with patch.object(visual, "_backend", side_effect=missing):
            fallback = visual.extract(doc, "pdf", page=2)
            self.assertEqual(fallback.regions, plain.regions)
            self.assertIn("layout-backend-unavailable", fallback.warnings)
            with self.assertRaises(Unavailable):
                visual.extract(doc, "pdf", page=1, box=(0, 0, 10, 10))
            with self.assertRaises(Unavailable):
                visual.extract(doc, "pdf", engine="pdfplumber")


@unittest.skipUnless(_REPORT and _LAYOUT, "requires layout and synthetic PDF generator")
class LayoutTests(unittest.TestCase):
    def test_column_order_and_grid_without_duplicate_lines(self):
        result = visual.extract(_report(), "pdf")
        self.assertEqual(result.engine, "pdfplumber")
        self.assertIn("column-order-heuristic-page-1", result.warnings)
        self.assertEqual(
            [r.raw for r in result.regions[:6]],
            [f"{label} {i}" for label in ("Alpha", "Beta") for i in range(3)],
        )
        table = result.regions[6]
        self.assertEqual(table.kind, "table")
        self.assertEqual(table.raw, "Net 0\tTotal 0\nNet 1\tTotal 1\n")
        self.assertEqual(table.box, (40, 270, 480, 370))
        self.assertEqual(table.units, "pt")
        self.assertEqual(len(result.regions), 8)
        self.assertEqual(result.regions[-1].page, 2)
        self.assertEqual(len({r.locator for r in result.regions}), 8)

    def test_crop_retains_original_coordinates(self):
        doc = _report()
        crop = visual.extract(doc, "pdf", engine="pdfplumber", page=1, box=(250, 20, 500, 150))
        self.assertEqual([r.raw for r in crop.regions], ["Beta 0", "Beta 1", "Beta 2"])
        for region in crop.regions:
            assert region.box
            self.assertAlmostEqual(region.box[0], 290)
            self.assertLessEqual(region.box[3], 150)
        again = visual.extract(doc, "pdf", engine="pdfplumber", page=1, box=(250, 20, 500, 150))
        self.assertEqual(crop, again)
        for bad in (
            (-1, 0, 30, 30),
            (0, 0, 521, 12),
            (0, 5, 3, 2),
            (1, 1, 1, 3),
            (0, 0, float("nan"), 1),
        ):
            with self.subTest(box=bad), self.assertRaises(Refused):
                visual.extract(doc, "pdf", box=bad)

    def test_rotated_cropbox_preserves_text_and_display_coordinates(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject

        for angle, bounds in (
            (90, (60, 25, 100, 240)),
            (180, (175, 60, 395, 105)),
            (270, (30, 170, 80, 395)),
        ):
            with self.subTest(angle=angle):
                page = PdfReader(BytesIO(_report())).pages[1]
                page.cropbox = RectangleObject([20, 130, 435, 260])
                page.rotate(angle)
                writer = PdfWriter()
                writer.add_page(page)
                out = BytesIO()
                writer.write(out)
                result = visual.extract(out.getvalue(), "pdf", engine="pdfplumber", box=bounds)
                self.assertEqual([r.raw for r in result.regions], ["REVENUE 2026"])
                self.assertIn("rotated-page-1-text-only", result.warnings)
                assert result.regions[0].box
                x, y, r, b = result.regions[0].box
                self.assertTrue(bounds[0] <= x < r <= bounds[2] and bounds[1] <= y < b <= bounds[3])

    def test_offset_cropbox_has_visible_page_coordinates(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject

        doc = PdfReader(BytesIO(_report()))
        page = doc.pages[0]
        page.cropbox = RectangleObject([250, 270, 500, 400])
        writer = PdfWriter()
        writer.add_page(page)
        out = BytesIO()
        writer.write(out)
        result = visual.extract(out.getvalue(), "pdf", engine="pdfplumber")
        self.assertEqual([r.raw for r in result.regions], ["Beta 0", "Beta 1", "Beta 2"])
        assert result.regions[0].box
        self.assertAlmostEqual(result.regions[0].box[0], 40)
        with self.assertRaises(Refused):
            visual.extract(out.getvalue(), "pdf", engine="pypdf")


@unittest.skipUnless(_PIL, "requires Pillow")
class ImageTests(unittest.TestCase):
    def test_kind_and_explicit_engine_selection(self):
        with self.assertRaises(Refused):
            visual.extract(_raster(), "jpeg")
        with self.assertRaises(Refused):
            visual.extract(_raster("JPEG")[:-3], "jpeg")
        for fmt in ("PNG", "JPEG"):
            with self.subTest(fmt=fmt):
                data = _raster(fmt)
                with self.assertRaises(Unavailable):
                    visual.extract(data, fmt.lower(), tessdata=_DATA)
                with self.assertRaises(Unavailable):
                    visual.extract(data, fmt.lower(), engine="tesserocr")

    def test_dimension_limits_and_frame_count(self):
        from PIL import Image

        for size in ((8193, 1), (3000, 2700)):
            out = BytesIO()
            Image.new("1", size).save(out, format="PNG")
            with self.assertRaises(Refused):
                visual.extract(out.getvalue(), "png", engine="tesserocr")
        out = BytesIO()
        first = Image.new("L", (12, 12), 0)
        first.save(out, format="PNG", save_all=True, append_images=[Image.new("L", (12, 12), 255)])
        with self.assertRaises(Refused):
            visual.extract(out.getvalue(), "png", engine="tesserocr")


@unittest.skipUnless(_OCR, "requires OCR extra and QS_TEST_TESSDATA")
class OpticalTests(unittest.TestCase):
    def test_image_crop_and_confidence(self):
        for fmt in ("PNG", "JPEG"):
            with self.subTest(fmt=fmt):
                result = visual.extract(
                    _raster(fmt),
                    fmt.lower(),
                    engine="tesserocr",
                    box=(40, 20, 490, 130),
                    tessdata=_DATA,
                )
                self.assertEqual(result.engine, "tesserocr")
                region = result.regions[0]
                self.assertIn("2026", region.raw)
                self.assertIn("ocr-unverified", region.warnings)
                self.assertEqual(region.units, "px")
                assert region.confidence is not None and region.box is not None
                self.assertTrue(0 <= region.confidence <= 1)
                self.assertTrue(60 <= region.box[0] < 80)
                self.assertGreater(region.box[1], 40)
        with self.assertRaises(Refused):
            visual.extract(_raster(), "png", engine="tesserocr", box=(0, 0, 5.5, 8), tessdata=_DATA)

    def test_blank_image_has_no_invented_observation(self):
        result = visual.extract(_raster(blank=True), "png", engine="tesserocr", tessdata=_DATA)
        self.assertFalse(result.regions)
        self.assertIn("no-text-detected", result.warnings)

    @unittest.skipUnless(_REPORT and _PDF and find_spec("pypdfium2"), "requires PDF rendering")
    def test_selected_pdf_page_and_crop(self):
        result = visual.extract(
            _report(), "pdf", page=2, engine="tesserocr", box=(25, 160, 400, 260), tessdata=_DATA
        )
        region = result.regions[0]
        self.assertIn("2026", region.raw)
        self.assertEqual(region.page, 2)
        self.assertEqual(region.units, "pt")
        assert region.box
        self.assertTrue(45 < region.box[0] < 70)
        self.assertTrue(190 < region.box[1] < 220)
