"""Regression controls for the synthetic image trial driver."""

from __future__ import annotations

import hashlib
import os
import unittest
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from quant_solution.research import ocr_trials as trial
from quant_solution.research.ocr_fixtures import calibration_labels

_RENDER = find_spec("reportlab") and find_spec("PIL")
_DISTANCE = find_spec("rapidfuzz") and find_spec("jiwer")


def calibration() -> dict:
    # This perfect self-check tests the evaluator only. No OCR is invoked.
    labels = calibration_labels()
    result: dict = {
        "split": "calibration",
        "prep": "raw",
        "fixture": trial.manifest("calibration")["sha256"],
        "pages": {},
    }
    for p in trial.pages("calibration"):
        result["pages"][p.page_id] = {
            "image": hashlib.sha256(p.png).hexdigest(),
            "version": "self-check",
            "predictions": [
                {"text": x.text, "box": list(x.box), "confidence": None} for x in labels[p.page_id]
            ],
        }
    result["digest"] = trial._digest(result)
    return result


class SettingContract(unittest.TestCase):
    def test_options_refused_before_import_or_execution(self):
        with patch.object(trial, "pages") as reader:
            for setting in (
                trial.Setting("fast", "tesserocr"),
                trial.Setting("other", "auto"),
                trial.Setting("rapid", "rapidocr", Path("ignored")),
                trial.Setting("rapid", "rapidocr", segmentation="sparse"),
            ):
                with self.assertRaises(ValueError):
                    trial.capture(setting)
            reader.assert_not_called()


@unittest.skipUnless(_RENDER, "Synthetic typesetting is optional")
class SnapshotTests(unittest.TestCase):
    def test_snapshot_binds_page_set_pixels_version_and_geometry(self):
        snap = calibration()
        self.assertEqual(trial.evaluate(snap)["all"]["overall"]["exact"], 10)
        key = next(iter(snap["pages"]))
        mutated = deepcopy(snap)
        mutated["pages"][key]["predictions"][0]["text"] += "2"
        with self.assertRaises(ValueError):
            trial.evaluate(mutated)
        value: object
        for field, value in (
            ("image", "a" * 64),
            ("version", "different"),
            ("predictions", [None] * 257),
        ):
            mutated = deepcopy(snap)
            mutated["pages"][key][field] = value
            mutated["digest"] = trial._digest(mutated)
            with self.assertRaises(ValueError):
                trial.evaluate(mutated)
        for field, value in (("text", "1" * 2049), ("confidence", True), ("box", [0, 0, 2, 0])):
            mutated = deepcopy(snap)
            mutated["pages"][key]["predictions"][0][field] = value
            mutated["digest"] = trial._digest(mutated)
            with self.assertRaises(ValueError):
                trial.agreement(snap, mutated)
        snap["pages"].pop(key)
        snap["digest"] = trial._digest(snap)
        with self.assertRaises(ValueError):
            trial.evaluate(snap)

    def test_vote_abstains_when_two_rows_overlap_or_sign_changed(self):
        source = calibration()
        other = deepcopy(source)
        rows = next(iter(other["pages"].values()))["predictions"]
        rows[0]["text"] = "-" + rows[0]["text"]
        rows.append(rows[1])
        other["digest"] = trial._digest(other)
        before = deepcopy(other)
        report = trial.agreement(source, other)
        self.assertEqual(report["withheld"], 2)
        self.assertEqual(report["all"]["overall"]["matched"], 8)
        self.assertEqual(other, before)
        other["fixture"] = "different"
        with self.assertRaises(ValueError):
            trial.agreement(source, other)

    @unittest.skipUnless(_DISTANCE, "Install metrics for pooled checks")
    def test_missing_extra_and_spaces_survive_independent_metrics(self):
        snap = calibration()
        rows = next(iter(snap["pages"].values()))["predictions"]
        rows.pop()
        rows[0]["text"] += "   "
        rows.append(rows[1])
        snap["digest"] = trial._digest(snap)
        rates = trial.verify_rates(snap)
        expected = trial.evaluate(snap)["all"]["overall"]
        self.assertEqual(rates["regions"], 11)
        self.assertGreater(rates["cer"], rates["normalized_cer"])
        self.assertEqual(rates["cer"], expected["cer"])
        with patch("jiwer.process_characters") as fake:
            fake.return_value.cer = 0
            with self.assertRaises(RuntimeError):
                trial.verify_rates(snap)

    @unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "Install an OpenCV profile")
    def test_layout_review_separates_ink_and_transcription(self):
        snap = calibration()
        before = deepcopy(snap)
        report = trial.layout_review(snap)
        self.assertEqual(report["ink"]["all"]["overall"]["exact"], 10)
        self.assertEqual(snap, before)
        self.assertIn("suggested", report)

    @unittest.skipUnless(find_spec("tesserocr") and os.getenv("QS_TEST_TESSDATA"), "Needs English")
    def test_sparse_capture_with_real_engine_and_bound_model(self):
        data = Path(os.environ["QS_TEST_TESSDATA"])
        run = trial.capture(trial.Setting("sparse", "tesserocr", data, segmentation="sparse"))
        self.assertTrue(trial.evaluate(run)["all"]["overall"]["matched"])
        expected = hashlib.sha256((data / "eng.traineddata").read_bytes()).hexdigest()
        self.assertEqual({page["model"] for page in run["pages"].values()}, {expected})
