"""Synthetic regressions for optional CPU OCR, including the permission-checked worker."""

from __future__ import annotations

import hashlib
import unittest
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents import rapid
from quant_solution.documents.base import Refused, Unavailable
from quant_solution.documents.library import Library, scope
from quant_solution.infrastructure.isolated import MAX_INPUT
from quant_solution.project import Project

_PIL = find_spec("PIL") is not None
_NATIVE = _PIL and all(find_spec(m) for m in ("rapidocr", "onnxruntime", "cv2", "numpy"))
_PNG = b"\x89PNG\r\n\x1a\n"


def _page(kind: str = "png", *, blank: bool = False, size=(720, 240)) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    with Image.new("L", size, 255) as image:
        if not blank:
            pen = ImageDraw.Draw(image)
            font = ImageFont.load_default(size=48)
            pen.text((18, 10), "Orbit data 2345", font=font, fill=0)
            pen.text((18, 120), "Maple 15", font=font, fill=0)
        stream = BytesIO()
        image.save(stream, format=kind.upper())
        return stream.getvalue()


def _library(folder: str) -> Library:
    library = Library(Project(folder, create=True))
    for action in (Action.STORE, Action.EXTRACT):
        library.permissions.decide(
            scope("invented"),
            action,
            Decision.ALLOW,
            reason="Synthetic OCR test",
            evidence="Created by the test",
        )
    return library


class RapidContracts(unittest.TestCase):
    def test_invalid_options_and_envelopes_before_inference(self):
        with patch.object(rapid, "_engine") as load:
            for data, kind in (
                (b"", "png"),
                (b"%PDF-1.7", "pdf"),
                (_PNG + b"bad", "png"),
                (_PNG, "jpeg"),
                (b"\xff\xd8\xffbad", "jpeg"),
                (_PNG + bytes(MAX_INPUT), "png"),
            ):
                with self.subTest(kind=kind, size=len(data)), self.assertRaises(Refused):
                    rapid.extract(data, kind)
            for options in (
                {"tessdata": "."},
                {"segmentation": "line"},
                {"page": True},
                {"page": 2},
            ):
                with self.subTest(options=options), self.assertRaises(Refused):
                    rapid.extract(_PNG, "png", **options)
            load.assert_not_called()

    def test_missing_or_unreviewed_package_never_imports_native_runtime(self):
        with (
            patch.object(rapid, "_backend") as backend,
            patch.object(rapid, "distribution") as dist,
        ):
            dist.side_effect = [PackageNotFoundError("rapidocr"), SimpleNamespace(version="0")]
            for _ in range(2):
                with self.assertRaises(Unavailable):
                    rapid._engine()
            backend.assert_not_called()

    def test_profile_refuses_missing_mismatched_and_overlapping_wheels(self):
        for release, expected, wrong in (
            ("3.8.1", "opencv-python", "opencv-python-headless"),
            ("3.10.1", "opencv-python-headless", "opencv-python"),
        ):
            package = SimpleNamespace(version=release, locate_file=lambda _: Path.cwd())
            for installed in (
                set(),
                {wrong},
                {expected, wrong},
                {expected, "opencv-contrib-python"},
                {expected, "opencv-contrib-python-headless"},
                {expected, "rapidocrlite"},
                {expected, "onnxruntime-gpu"},
                {expected, "onnxruntime-directml"},
            ):
                with (
                    self.subTest(release=release, installed=installed),
                    patch.object(rapid, "distribution", return_value=package),
                    patch.object(rapid, "_installed", side_effect=installed.__contains__),
                    patch.object(rapid, "_backend") as backend,
                    patch.object(rapid, "_models") as models,
                ):
                    with self.assertRaises(Unavailable):
                        rapid._engine()
                    models.assert_not_called()
                    backend.assert_not_called()
            with (
                patch.object(rapid, "distribution", return_value=package),
                patch.object(rapid, "_installed", side_effect={expected}.__contains__),
            ):
                selected, profile, _ = rapid._profile()
                self.assertEqual((selected, profile.opencv), (release, expected))
                self.assertEqual(set(profile.models), {"Det", "Rec", "Cls"})

    def test_wrong_hash_size_or_missing_file_prevents_native_load(self):
        digest = hashlib.sha256(b"abc").hexdigest()
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            for release, profile in rapid._PROFILES.items():
                models = {key: (entry[0], 3, digest) for key, entry in profile.models.items()}
                sample = rapid._Profile(profile.opencv, profile.family, models)
                # Corrupt just the final stage. No earlier stage may reach the runtime.
                for key in ("Det", "Cls"):
                    (directory / models[key][0]).write_bytes(b"abc")
                model = directory / models["Rec"][0]
                with (
                    patch.object(rapid, "_profile", return_value=(release, sample, directory)),
                    patch.object(rapid, "version", return_value="1.30.0"),
                    patch.object(rapid, "_backend") as backend,
                ):
                    for data in (None, b"a", b"abcd", b"xyz"):
                        if data is not None:
                            model.write_bytes(data)
                        with (
                            self.subTest(release=release, data=data),
                            self.assertRaises(Unavailable),
                        ):
                            rapid._engine()
                    backend.assert_not_called()
                    model.write_bytes(b"abc")
                    weights = rapid._models(sample, directory)
                    model.write_bytes(b"xyz")
                    self.assertEqual(weights, dict.fromkeys(models, b"abc"))

    def test_polygon_crop_translation_and_confidence(self):
        points = [(2, 4), (25, 3), (28, 10), (3, 11)]
        output = SimpleNamespace(txts=("low", "high"), scores=(0.79, 0.8), boxes=[points] * 2)
        first, second = rapid._regions(output, (20, 40, 75, 100))
        self.assertEqual(first.box, (22, 43, 48, 51))
        self.assertEqual((first.page, first.units, first.kind), (1, "px", "line"))
        self.assertNotEqual(first.locator, second.locator)
        self.assertIn("low-confidence", first.warnings)
        self.assertEqual(second.warnings, ("ocr-unverified",))

    def test_invalid_measurements_never_produce_partial_observations(self):
        points = [(1, 1), (16, 1), (16, 12), (1, 12)]
        for score, box in [
            (float("nan"), points),
            (float("inf"), points),
            (True, points),
            (-0.1, points),
            (1.1, points),
            (0.8, points[:3]),
            (0.8, [(1, 1)] * 4),
            (0.8, [(1, 1), (2, 2), (3, 3), (4, 4)]),
            (0.8, [(float("nan"), 0), *points[1:]]),
            (0.8, [(32, 1), *points[1:]]),
        ]:
            output = SimpleNamespace(txts=("a", "b"), scores=(0.9, score), boxes=(points, box))
            with self.subTest(score=score, box=box), self.assertRaises(Refused):
                rapid._regions(output, (0, 0, 30, 30))
        for texts in [("a",), ("a", ""), ("a", "a" * 4097)]:
            output = SimpleNamespace(txts=texts, scores=(0.8, 0.9), boxes=[points, points])
            with self.assertRaises(Refused):
                rapid._regions(output, (0, 0, 30, 30))

    def test_candidate_cap(self):
        count = rapid._MAX_LINES + 1
        points = [(1, 1), (16, 1), (16, 12), (1, 12)]
        result = SimpleNamespace(txts=("a",) * count, scores=(0.9,) * count, boxes=[points] * count)
        with self.assertRaises(Refused):
            rapid._regions(result, (0, 0, 30, 30))

    def test_failed_worker_does_not_commit_a_run(self):
        with TemporaryDirectory() as folder:
            library = _library(folder)
            document = library.ingest("invented", _PNG + b"truncated", "png")
            with self.assertRaises(Refused):
                library.extract(document.id, engine="rapidocr")
            self.assertEqual(library.runs("invented"), [])
            self.assertEqual(library.inspections("invented")[-1]["outcome"], "quarantine")

    @unittest.skipUnless(_PIL, "Pillow is optional")
    def test_invalid_selection_and_dimensions_precede_native_inference(self):
        page = _page()
        with patch.object(rapid, "_engine") as load:
            for box in ((0, 0, 720.5, 240), (0.5, 0, 720, 240), (0, 0, 720, 15), (0, 0, 720, 19)):
                with self.subTest(box=box), self.assertRaises(Refused):
                    rapid.extract(page, "png", box=box)
            with self.assertRaises(Refused):
                rapid.extract(_page(size=(8193, 32), blank=True), "png")
            load.assert_not_called()

    @unittest.skipUnless(_PIL and find_spec("numpy"), "Image dependencies are optional")
    def test_runtime_fault_is_redacted(self):
        with patch.object(
            rapid, "_engine", return_value=(Mock(side_effect=RuntimeError("secret")), "1")
        ):
            with self.assertRaises(Refused) as raised:
                rapid.extract(_page(), "png")
            self.assertNotIn("secret", str(raised.exception))


@unittest.skipUnless(_NATIVE, "Requires the optional RapidOCR CPU wheels")
class RapidWorker(unittest.TestCase):
    def test_real_png_and_cropped_jpeg_with_permissions(self):
        with TemporaryDirectory() as folder:
            library = _library(folder)
            for kind, box in [("png", None), ("jpeg", (0, 100, 720, 240))]:
                with self.subTest(kind=kind):
                    document = library.ingest("invented", _page(kind), kind)
                    run = library.extract(document.id, engine="rapidocr", page=1, box=box)
                    self.assertEqual(run.engine, "rapidocr")
                    release = version("rapidocr")
                    family, cv = {
                        "3.8.1": ("ppocrv4", ".cv4."),
                        "3.10.1": ("ppocrv6", ".cvheadless4."),
                    }[release]
                    self.assertTrue(run.version.startswith(release + "+ort"))
                    self.assertIn(cv, run.version)
                    self.assertTrue(run.version.endswith(f".{family}.r1"))
                    self.assertIn("ocr-unverified", run.warnings)
                    rows = library.observations(run.id)
                    text = " ".join(row.region.raw for row in rows)
                    self.assertIn("Maple", text)
                    self.assertEqual("Orbit" in text, box is None)
                    for row in rows:
                        self.assertEqual(row.status, "unreviewed")
                        self.assertEqual(row.region.units, "px")
                        assert row.region.box is not None and row.region.confidence is not None
                        x0, y0, x1, y1 = row.region.box
                        self.assertTrue(0 <= x0 < x1 <= 720)
                        self.assertTrue((100 if box else 0) <= y0 < y1 <= 240)
                        self.assertTrue(0 <= row.region.confidence <= 1)

    def test_denied_extraction_never_invokes_worker(self):
        with TemporaryDirectory() as folder:
            library = _library(folder)
            document = library.ingest("invented", _page(), "png")
            library.permissions.decide(
                scope("invented"),
                Action.EXTRACT,
                Decision.DENY,
                reason="Test denial",
                evidence="Created by the test",
            )
            with patch("quant_solution.documents.library.run") as worker:
                with self.assertRaises(PermissionError):
                    library.extract(document.id, engine="rapidocr")
                worker.assert_not_called()

    def test_blank_image_returns_no_text_warning(self):
        with TemporaryDirectory() as folder:
            library = _library(folder)
            document = library.ingest("invented", _page(blank=True), "png")
            run = library.extract(document.id, engine="rapidocr")
            self.assertEqual(library.observations(run.id), [])
            self.assertIn("no-text-detected", run.warnings)
