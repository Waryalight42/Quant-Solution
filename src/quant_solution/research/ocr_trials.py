"""Freeze OCR outputs before evaluating them. All examples are generated locally."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from ..acquisition.permissions import Action, Decision
from ..documents.base import Region
from ..documents.detection import detect
from ..documents.library import Library, scope
from ..documents.positions import _candidate, geometry
from ..project import Project, fingerprint
from .ocr_fixtures import Prediction, _examples, _validate, manifest, normalize, pages, score


@dataclass(frozen=True)
class Setting:
    name: str
    engine: str
    data: Path | None = None
    prep: bool = False
    segmentation: str = "auto"


def _prepare(image: bytes, scale: int) -> bytes:
    if scale == 1:
        return image
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image)) as page:
        frame = ImageOps.autocontrast(page.convert("L"), cutoff=1)
        result = frame.resize((page.width * scale, page.height * scale), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    result.save(out, format="PNG")
    return out.getvalue()


def _digest(snapshot: dict) -> str:
    return fingerprint({k: v for k, v in snapshot.items() if k not in ("timing", "digest")})


def _fixtures(split: str):
    if split == "amounts":
        from . import value_fixtures

        return value_fixtures.manifest(), value_fixtures.pages()
    return manifest(split), pages(split)


def capture(setting: Setting, split: str = "calibration") -> dict:
    """No transcripts or ground-truth geometry reach an engine. One child per page."""
    if (
        setting.engine not in ("tesserocr", "rapidocr")
        or type(setting.prep) is not bool
        or setting.segmentation not in ("auto", "sparse", "line", "block")
        or (
            setting.engine == "rapidocr"
            and (setting.data is not None or setting.segmentation != "auto")
        )
        or (setting.engine == "tesserocr" and not isinstance(setting.data, Path))
    ):
        raise ValueError("Choose a local recognizer and matching options")
    identity, images = _fixtures(split)
    if not identity["frozen"]:
        raise ValueError("Fixture differs from the frozen reference")
    measured = []
    document: dict = {
        "setting": setting.name,
        "engine": setting.engine,
        "split": split,
        "pages": {},
        "prep": "gray-contrast1-lanczos2" if setting.prep else "raw",
        "segmentation": setting.segmentation,
    }
    with TemporaryDirectory() as folder:
        lib = Library(Project(folder, create=True))
        for page in images:
            for action in (Action.STORE, Action.EXTRACT):
                lib.permissions.decide(
                    scope(page.page_id),
                    action,
                    Decision.ALLOW,
                    reason="Local evaluation",
                    evidence="Generated fixture",
                )
            scale = 2 if setting.prep else 1
            start = time.perf_counter()
            doc = lib.ingest(page.page_id, _prepare(page.png, scale), "png")
            run = lib.extract(
                doc.id,
                engine=setting.engine,
                tessdata=setting.data,
                segmentation=setting.segmentation,
            )
            rows = lib.observations(run.id)
            measured.append(time.perf_counter() - start)
            if run.engine != setting.engine:
                raise RuntimeError("Engine substitution")
            candidates = []
            for item in rows:
                region = item.region
                if region.units != "px" or region.box is None:
                    raise ValueError("Missing pixel geometry")
                candidates.append(
                    {
                        "text": region.raw.rstrip("\r\n"),
                        "box": [value / scale for value in region.box],
                        "confidence": region.confidence,
                    }
                )
            model = json.loads(rows[0].config).get("language_digest") if rows else None
            document["pages"][page.page_id] = {
                "predictions": candidates,
                "version": run.version,
                "image": doc.artifact.digest,
                "model": model,
            }
    document["fixture"] = identity["sha256"]
    document["timing"] = {
        "seconds": sum(measured),
        "median": statistics.median(measured),
        "pages": measured,
    }
    document["digest"] = _digest(document)
    return document


def _predictions(snapshot: dict) -> dict[str, list[Prediction]]:
    identity, images = _fixtures(snapshot["split"])
    if (
        not identity["frozen"]
        or snapshot["digest"] != _digest(snapshot)
        or identity["sha256"] != snapshot["fixture"]
    ):
        raise ValueError("Prediction or label snapshot changed")
    phase = snapshot.get("prep")
    if phase not in ("raw", "gray-contrast1-lanczos2"):
        raise ValueError("Unknown preprocessing")
    scale = 2 if phase != "raw" else 1
    expected = images
    if set(snapshot["pages"]) != {p.page_id for p in expected}:
        raise ValueError("Missing or unrecognized page")
    readings: dict[str, list[Prediction]] = {}
    versions = set()
    for current in expected:
        record = snapshot["pages"][current.page_id]
        if hashlib.sha256(_prepare(current.png, scale)).hexdigest() != record["image"]:
            raise ValueError("Different pixels were used")
        versions.add(record["version"])
        lines = record["predictions"]
        if not isinstance(lines, list) or len(lines) > 256:
            raise ValueError("Too many lines")
        observations = []
        for line in lines:
            if type(line["text"]) is not str or len(line["text"]) > 2048:
                raise ValueError("Invalid line")
            confidence = line["confidence"]
            if confidence is not None and (
                type(confidence) not in (float, int) or not 0 <= confidence <= 1
            ):
                raise ValueError("Invalid confidence")
            value = Prediction(line["text"], tuple(line["box"]))
            _validate(current, value)
            observations.append(value)
        readings[current.page_id] = observations
    if len(versions) != 1:
        raise ValueError("Mixed recognition versions")
    return readings


def _metrics(
    readings: dict[str, list[Prediction]], split: str, *, verify_distance: bool = False
) -> dict:
    mathematical = {
        page: [p for p in lines if detect(Region(p.text, "synthetic"), quantities=True)]
        for page, lines in readings.items()
    }
    return {
        "all": score(readings, split, verify_distance=verify_distance),
        "math": score(mathematical, split, targets="math", verify_distance=verify_distance),
    }


def evaluate(snapshot: dict, *, verify_distance: bool = False) -> dict:
    return _metrics(_predictions(snapshot), snapshot["split"], verify_distance=verify_distance)


def verify_rates(snapshot: dict) -> dict:
    """Recompute pooled error rates with JiWER on identical geometric matches."""
    from importlib.metadata import version

    import jiwer

    split = snapshot["split"]
    source = _predictions(snapshot)
    report = score(source, split, verify_distance=True)
    truth = {ex.page.page_id: ex.regions for ex in _examples(split)}
    references = []
    outputs = []
    for event in report["regions"]:
        key, i, j = event["page_id"], event["reference"], event["prediction"]
        references.append("" if i is None else truth[key][i].text)
        outputs.append("" if j is None or event["outcome"] == "blank" else source[key][j].text)

    # Preserve whitespace, empty lines, signs and repeated spaces on both sides.
    transform = jiwer.ReduceToListOfListOfChars()
    rates: dict = {"backend": "jiwer", "version": version("jiwer"), "regions": len(references)}
    for name, ref, hyp in (
        ("cer", references, outputs),
        ("normalized_cer", list(map(normalize, references)), list(map(normalize, outputs))),
    ):
        alt = jiwer.process_characters(
            ref, hyp, reference_transform=transform, hypothesis_transform=transform
        )
        if not math.isclose(alt.cer, report["overall"][name], rel_tol=1e-12, abs_tol=1e-12):
            raise RuntimeError("Pooled character error rates disagree")
        rates[name] = alt.cer
    return rates


def layout_review(snapshot: dict, *, verify_distance: bool = False) -> dict:
    """Replay frozen OCR outputs. Report geometry and text effects separately."""
    split = snapshot["split"]
    source = _predictions(snapshot)
    trimmed: dict[str, list[Prediction]] = {}
    proposed: dict[str, list[Prediction]] = {}
    changed = 0
    withheld = 0
    started = time.perf_counter()
    for page in pages(split):
        key = page.page_id
        lines = source[key]
        readings = geometry(page.png, "png", [row.box for row in lines])
        trimmed[key] = []
        proposed[key] = []
        for p, reading in zip(lines, readings, strict=True):
            box = reading.ink or p.box
            trimmed[key].append(Prediction(p.text, box))
            text, flags = _candidate(p.text, reading.pattern)
            changed += int(text is not None)
            withheld += int(bool(flags) and text is None)
            proposed[key].append(Prediction(text or p.text, box))
    elapsed = time.perf_counter() - started
    return {
        "seconds": elapsed,
        "suggestions": changed,
        "ambiguous": withheld,
        "ink": _metrics(trimmed, split, verify_distance=verify_distance),
        "suggested": _metrics(proposed, split, verify_distance=verify_distance),
    }


def _iou(first, second):
    a, b, c, d = first
    e, f, g, h = second
    both = max(0, min(c, g) - max(a, e)) * max(0, min(d, h) - max(b, f))
    return both / ((c - a) * (d - b) + (g - e) * (h - f) - both)


def agreement(primary: dict, secondary: dict) -> dict:
    """Conservative review cue. Never change signs, units or digits to get a match."""
    if primary["fixture"] != secondary["fixture"] or primary["split"] != secondary["split"]:
        raise ValueError("Use identical pages")
    left, right = _predictions(primary), _predictions(secondary)
    kept: dict[str, list[Prediction]] = {}
    for page, items in left.items():
        others = right[page]
        kept[page] = []
        matches = [{i for i, b in enumerate(others) if _iou(a.box, b.box) >= 0.5} for a in items]
        for row, indices in zip(items, matches, strict=True):
            if len(indices) != 1:
                continue
            pos = next(iter(indices))
            if sum(pos in s for s in matches) != 1:
                continue
            if "".join(row.text.split()) == "".join(others[pos].text.split()):
                kept[page].append(row)
    report = _metrics(kept, primary["split"])
    report["withheld"] = sum(map(len, left.values())) - sum(map(len, kept.values()))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--english", type=Path)
    parser.add_argument("--best", type=Path)
    parser.add_argument("--rapid", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--sparse", action="store_true")
    parser.add_argument("--verify-distance", action="store_true")
    parser.add_argument("--verify-rates", action="store_true")
    parser.add_argument("--layout-review", action="store_true")
    parser.add_argument(
        "--split", choices=["calibration", "holdout", "confirmation"], default="calibration"
    )
    args = parser.parse_args()
    settings = []
    for name, model in (("fast", args.english), ("best", args.best)):
        if model is not None:
            settings.append(Setting(name, "tesserocr", model))
    if args.rapid:
        settings.append(Setting("rapid", "rapidocr"))
    if not settings:
        parser.error("Choose at least one installed local engine")
    if args.prepare:
        settings.extend(
            [Setting(cfg.name + "-prepared", cfg.engine, cfg.data, True) for cfg in settings]
        )
    if args.sparse:
        settings.extend(
            [
                Setting(cfg.name + "-sparse", cfg.engine, cfg.data, False, "sparse")
                for cfg in settings
                if cfg.engine == "tesserocr" and not cfg.prep
            ]
        )
    outputs = {cfg.name: capture(cfg, args.split) for cfg in settings}
    summary = {
        k: {
            "digest": doc["digest"],
            "fixture": doc["fixture"],
            "timing": doc["timing"],
            "engine_version": next(iter(doc["pages"].values()))["version"],
            "result": evaluate(doc, verify_distance=args.verify_distance),
        }
        for k, doc in outputs.items()
    }
    if args.verify_rates:
        for name, snap in outputs.items():
            summary[name]["rates_check"] = verify_rates(snap)
    if args.layout_review:
        for name, snap in outputs.items():
            summary[name]["layout_review"] = layout_review(
                snap, verify_distance=args.verify_distance
            )
    if "fast" in outputs and "rapid" in outputs:
        summary["agreement"] = agreement(outputs["fast"], outputs["rapid"])
    if "fast-sparse" in outputs and "rapid" in outputs:
        summary["sparse-agreement"] = agreement(outputs["fast-sparse"], outputs["rapid"])
    print(json.dumps(summary, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
