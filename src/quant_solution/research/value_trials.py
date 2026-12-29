"""Measure observed monetary transcription errors separately from injected errors."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..documents.money import decimal_reading
from ..documents.positions import geometry
from .ocr_fixtures import Prediction
from .ocr_trials import Setting, _predictions, capture
from .value_fixtures import pages, score, strict_amount


def _readings(snapshot: dict, *, trim: bool) -> dict[str, list[Prediction]]:
    if snapshot.get("split") != "amounts" or type(trim) is not bool:
        raise ValueError("Select the amount table benchmark")
    source = _predictions(snapshot)
    if not trim:
        return source
    out = {}
    for page in pages():
        rows = source[page.page_id]
        marks = geometry(page.png, "png", [r.box for r in rows])
        out[page.page_id] = [
            Prediction(r.text, mark.ink or r.box) for r, mark in zip(rows, marks, strict=True)
        ]
    return out


def measure(snapshot: dict, *, trim: bool = False) -> dict:
    """Locate by geometry in the scorer. Neither parser receives a label or threshold."""
    observations = _readings(snapshot, trim=trim)
    return {
        "origin": "observed synthetic OCR",
        "predictions": snapshot["digest"],
        "fixture": snapshot["fixture"],
        "setting": snapshot["setting"],
        "recognizer": next(iter(snapshot["pages"].values()))["version"],
        "seconds": snapshot["timing"]["seconds"],
        "trim": trim,
        "candidate": score(observations, decimal_reading),
        "independent": score(observations, strict_amount),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--rapid", action="store_true")
    mode.add_argument("--english", type=Path)
    parser.add_argument("--sparse", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--trim", action="store_true")
    args = parser.parse_args()
    if args.sparse and args.rapid:
        parser.error("Sparse segmentation is for Tesseract only")
    cfg = Setting(
        "rapid" if args.rapid else "english",
        "rapidocr" if args.rapid else "tesserocr",
        args.english,
        args.prepare,
        "sparse" if args.sparse else "auto",
    )
    result = capture(cfg, "amounts")
    print(json.dumps(measure(result, trim=args.trim), allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
