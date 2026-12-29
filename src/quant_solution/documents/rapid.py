"""Offline PP-OCR adapter for the single-use extraction worker."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution, version
from numbers import Real
from pathlib import Path
from typing import Any

from .base import Box, Extraction, Refused, Region, Unavailable
from .engines import check_format
from .library import _source_bytes, local_file
from .visual import _backend, _bounds, _image

# RapidAI's pinned registry and the separately licensed weights are listed in docs/rapid.md.
_V4 = {
    "Det": (
        "ch_PP-OCRv4_det_infer.onnx",
        4_745_517,
        "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    ),
    "Cls": (
        "ch_ppocr_mobile_v2.0_cls_infer.onnx",
        585_532,
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
    "Rec": (
        "ch_PP-OCRv4_rec_infer.onnx",
        10_857_958,
        "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b",
    ),
}
_V6 = {
    "Det": (
        "PP-OCRv6_det_small.onnx",
        9_929_594,
        "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    ),
    "Cls": (
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        585_532,
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
    "Rec": (
        "PP-OCRv6_rec_small.onnx",
        21_234_383,
        "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    ),
}
_MAX_LINES = 128
_MAX_SIDE = 896


@dataclass(frozen=True)
class _Profile:
    opencv: str
    family: str
    models: dict[str, tuple[str, int, str]]


_PROFILES = {
    "3.8.1": _Profile("opencv-python", "ppocrv4", _V4),
    "3.10.1": _Profile("opencv-python-headless", "ppocrv6", _V6),
}
_CV_PACKAGES = (
    "opencv-python",
    "opencv-python-headless",
    "opencv-contrib-python",
    "opencv-contrib-python-headless",
)


def _installed(name: str) -> bool:
    try:
        version(name)
    except PackageNotFoundError:
        return False
    return True


def _profile() -> tuple[str, _Profile, Path]:
    package = distribution("rapidocr")
    profile = _PROFILES.get(package.version)
    if profile is None:
        raise Unavailable("Unreviewed RapidOCR release")
    # These distributions share import names. An import cannot identify which
    # wheel last replaced a file when conflicting variants are installed.
    if {name for name in _CV_PACKAGES if _installed(name)} != {profile.opencv}:
        raise Unavailable("Install only the OpenCV wheel for this RapidOCR release")
    if any(
        _installed(name) for name in ("rapidocrlite", "onnxruntime-gpu", "onnxruntime-directml")
    ):
        raise Unavailable("Conflicting OCR runtime packages")
    directory = package.locate_file("rapidocr/models")
    if not isinstance(directory, Path) or not directory.is_absolute():
        raise Unavailable("Expected a local RapidOCR installation")
    return package.version, profile, directory


def _models(profile: _Profile, directory: Path) -> dict[str, bytes]:
    """Load the three reviewed model files before initializing native inference."""
    weights = {}
    for stage, (name, size, digest) in profile.models.items():
        data = _source_bytes(local_file(directory / name), size)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise Unavailable("RapidOCR model integrity mismatch")
        weights[stage] = data
    return weights


def _engine() -> tuple[Any, str]:
    try:
        release, profile, directory = _profile()
        runtime = version("onnxruntime")
        weights = _models(profile, directory)
        ort = _backend("onnxruntime")
        ort.disable_telemetry_events()
        cv = _backend("cv2")
        cv.setNumThreads(1)
        cv.ocl.setUseOpenCL(False)
        if cv.getNumThreads() != 1 or cv.ocl.useOpenCL():
            raise Unavailable("Expected single-threaded CPU image processing")
        from omegaconf import flag_override
        from rapidocr import RapidOCR

        options = ort.SessionOptions()
        options.enable_cpu_mem_arena = False
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

        # Both releases accept a prebuilt session per stage. Their normal configuration
        # parser rejects nonprimitive objects, so inject them after parsing. This
        # bypasses the model downloader and avoids reopening a checked file by name.
        class LocalOCR(RapidOCR):
            def _load_config(self, *args, **kwargs):
                cfg = super()._load_config(*args, **kwargs)
                with flag_override(cfg, "allow_objects", True):
                    for stage, data in weights.items():
                        session = ort.InferenceSession(
                            data, sess_options=options, providers=["CPUExecutionProvider"]
                        )
                        active = session.get_session_options()
                        if (
                            session.get_providers() != ["CPUExecutionProvider"]
                            or active.intra_op_num_threads != 1
                            or active.inter_op_num_threads != 1
                        ):
                            raise Unavailable("Expected single-threaded CPU inference")
                        if stage == "Rec" and not session.get_modelmeta().custom_metadata_map.get(
                            "character"
                        ):
                            raise Unavailable("Missing embedded recognition alphabet")
                        cfg[stage].session = session
                return cfg

        engine = LocalOCR(
            params={
                "Global.log_level": "error",
                "Global.max_side_len": _MAX_SIDE,
                "Global.min_side_len": 16,
                "Global.text_score": 0.0,
                "Det.limit_type": "max",
                "Det.max_candidates": _MAX_LINES,
                "Rec.rec_batch_num": 1,
                "Cls.cls_batch_num": 1,
            }
        )
        cv_name = "cvheadless" if profile.opencv.endswith("-headless") else "cv"
        revision = (
            f"{release}+ort{runtime}.{cv_name}{version(profile.opencv)}.np{version('numpy')}"
            f".pil{version('Pillow')}.{profile.family}.r1"
        )
        return engine, revision
    except (MemoryError, SystemError, Unavailable):
        raise
    except Exception:  # noqa: BLE001 - suppress library diagnostics and local paths
        raise Unavailable("The reviewed RapidOCR installation is unavailable") from None


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise Refused("Invalid OCR measurement")
    return float(value)


def _regions(output: Any, selection: Box) -> tuple[Region, ...]:
    texts, scores, boxes = output.txts, output.scores, output.boxes
    if texts is None and scores is None and boxes is None:
        return ()
    if (
        not isinstance(texts, (list, tuple))
        or scores is None
        or boxes is None
        or not 0 < len(texts) == len(scores) == len(boxes) <= _MAX_LINES
    ):
        raise Refused("Invalid OCR observations")
    left, top, right, bottom = selection
    lines = []
    for index, (raw, score, points) in enumerate(zip(texts, scores, boxes, strict=True), 1):
        confidence = _number(score)
        if (
            not isinstance(raw, str)
            or not raw.strip()
            or len(raw) > 4096
            or not 0 <= confidence <= 1
            or len(points) != 4
            or any(len(point) != 2 for point in points)
        ):
            raise Refused("Invalid OCR line")
        xs = [_number(point[0]) for point in points]
        ys = [_number(point[1]) for point in points]
        if sum(xs[j - 1] * ys[j] - xs[j] * ys[j - 1] for j in range(4)) == 0:
            raise Refused("Degenerate OCR polygon")
        x0, y0, x1, y1 = _bounds((min(xs), min(ys), max(xs), max(ys)), right - left, bottom - top)
        warnings = ("ocr-unverified", "low-confidence") if confidence < 0.8 else ("ocr-unverified",)
        lines.append(
            Region(
                raw,
                f"page/1/ocr/{index}",
                "line",
                1,
                (left + x0, top + y0, left + x1, top + y1),
                "px",
                confidence,
                warnings,
            )
        )
    return tuple(lines)


def extract(
    data: bytes,
    kind: str,
    *,
    page: int | None = None,
    box: Box | None = None,
    tessdata: str | None = None,
    segmentation: str = "auto",
) -> Extraction:
    """Recognize one selected raster. Use Library for permission and resource checks."""
    if (
        kind not in ("png", "jpeg")
        or (page is not None and (type(page) is not int or page != 1))
        or tessdata is not None
        or segmentation != "auto"
    ):
        raise Refused("Expected one PNG or JPEG without Tesseract options")
    check_format(data, kind)
    try:
        with _image(data, kind) as image:
            selection = _bounds(box, image.width, image.height)
            if any(v != int(v) for v in selection):
                raise Refused("Image boxes require whole pixel coordinates")
            with image.crop(tuple(map(int, selection))) as crop:
                # Avoid an extreme aspect ratio forcing a second resize inside RapidOCR.
                if min(crop.size) < 17 or max(crop.size) > 32 * min(crop.size):
                    raise Refused("OCR selection is too narrow")
                engine, revision = _engine()
                output = engine(_backend("numpy").asarray(crop))
                regions = _regions(output, selection)
        notes = ["ocr-unverified", "reading-order-unverified", "ocr-coverage-unverified"]
        if not regions:
            notes.append("no-text-detected")
        if len(regions) == _MAX_LINES:
            notes.append("ocr-candidate-limit")
        return Extraction("rapidocr", revision, regions, tuple(notes))
    except (MemoryError, SystemError, Unavailable, Refused):
        raise
    except Exception:  # noqa: BLE001 - never echo parser diagnostics or input content
        raise Refused("RapidOCR could not safely read this image") from None
