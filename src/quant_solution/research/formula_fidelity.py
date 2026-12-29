"""Original two-column documents with geometry labels for offline regression studies."""

from __future__ import annotations

import hashlib
import io
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ..documents.base import Region
from ..documents.detection import detect
from ..documents.engines import from_wire
from ..documents.library import local_file
from ..infrastructure.isolated import run
from ..project import fingerprint

# Predeclared source text and roles, never passed to the detector.
_CASES = (
    ("fraction", "v = 1/3"),
    ("decimal", "x / 0.5 = 2x"),
    ("exponent", "z = 1.04²"),
    ("negative", "r = −0.015"),
    ("index", "s_2 = 5"),
    ("greek", "A = π r²"),
    ("matrix", "M = [[2,1],[0,3]]"),
    ("integral", "∫ x dx = x²/2 + C"),
    ("sum", "L = ∑ v_i"),
    ("derivative", "d(x²)/dx = 2x"),
    ("probability", "P(A) = 0.375"),
    ("root", "t = √(1 + r)"),
    ("period", "PV = 105 / 1.05"),
    ("percent", "5% = 0.05"),
    ("control", "Seasonal harvest index"),
    ("control", "Values in metric tons"),
)


@dataclass(frozen=True)
class Label:
    category: str
    text: str
    x: float
    top: float

    @property
    def box(self):
        return (self.x - 7, self.top - 24, self.x + 247, self.top + 9)


def labels() -> tuple[Label, ...]:
    return tuple(
        Label(kind, value, 42 + 276 * (i // 8), 85 + 67 * (i % 8))
        for i, (kind, value) in enumerate(_CASES)
    )


def paper() -> bytes:
    """Deterministic PDF. No generated publication or font is distributed."""
    import reportlab
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    font = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    if not font.is_file():
        raise RuntimeError("Fixture font unavailable")
    pdfmetrics.registerFont(TTFont("ExampleVera", str(font)))
    output = io.BytesIO()
    pdf = Canvas(output, pagesize=(600, 680), invariant=True, pageCompression=1)
    pdf.setTitle("Clockwork harvest study")
    pdf.setFont("ExampleVera", 18)
    for target in labels():
        pdf.drawString(target.x, 680 - target.top, target.text)
    pdf.setFont("ExampleVera", 10)
    pdf.drawString(42, 36, "1. All quantities are invented.")
    pdf.showPage()
    pdf.setFont("ExampleVera", 14)
    for line in (440, 480, 520, 560):
        pdf.line(40, line, 460, line)
    for col in (40, 240, 340, 460):
        pdf.line(col, 440, col, 560)
    for row, values in enumerate(
        (("Scenario", "Period", "Cash"), ("Seed", "0", "-100"), ("Fruit", "1", "105"))
    ):
        for pos, value in zip((48, 248, 348), values, strict=True):
            pdf.drawString(pos, 532 - 40 * row, value)
    pdf.save()
    return output.getvalue()


def _compact(value: str) -> str:
    return "".join(value.split())


def score(regions: tuple[Region, ...]) -> dict:
    """One-to-one assignment by observed position only. No text-based alignment."""
    truth = labels()
    hits = set()
    precise = normalized = false_alarm = 0
    failures = []
    for item in regions:
        if item.page != 1 or item.units != "pt" or not item.box:
            continue
        left, top, _, bottom = item.box
        for candidate in detect(item):
            options = [
                i
                for i, lab in enumerate(truth)
                if lab.category != "control"
                and lab.box[0] <= left <= lab.box[2]
                and lab.box[1] <= (top + bottom) / 2 <= lab.box[3]
            ]
            if len(options) != 1 or options[0] in hits:
                false_alarm += 1
                continue
            ix = options[0]
            hits.add(ix)
            raw = candidate.raw
            precise += int(raw == truth[ix].text)
            if _compact(raw) == _compact(truth[ix].text):
                normalized += 1
            else:
                failures.append({"label": truth[ix].category, "observed": raw})
    target_count = sum(t.category != "control" for t in truth)
    return {
        "targets": target_count,
        "detected": len(hits),
        "false_alarms": false_alarm,
        "missed": [
            t.category for i, t in enumerate(truth) if t.category != "control" and i not in hits
        ],
        "exact": precise,
        "whitespace_normalized": normalized,
        "failures": failures,
    }


def _language(directory: Path) -> bytes:
    with local_file(directory / "eng.traineddata").open("rb") as stream:
        data = stream.read(16 * 1024 * 1024 + 1)
    if not 0 < len(data) <= 16 * 1024 * 1024:
        raise ValueError("Expected bounded English language data")
    return data


def benchmark(
    tessdata: Path | None = None, *, crops: bool = False, line_mode: bool = False
) -> dict:
    """Run only on local generated fixtures. A full page and supplied crops are distinct tasks."""
    data = paper()
    report: dict = {
        "fixture": hashlib.sha256(data).hexdigest(),
        "labels": fingerprint([asdict(x) for x in labels()]),
    }
    start = time.perf_counter()
    plain = from_wire(run("extract", {"kind": "pdf", "page": 1, "engine": "pypdf"}, data))
    lines = [c.raw for r in plain.regions for c in detect(r)]
    # A text-only engine cannot be evaluated on positional localization.
    report["pypdf"] = {
        "version": plain.version,
        "candidates": len(lines),
        "exact_lines": sum(lab.text in lines for lab in labels() if lab.category != "control"),
        "page_seconds": round(time.perf_counter() - start, 4),
    }
    for engine in ["pdfplumber", "tesserocr"] if tessdata else ["pdfplumber"]:
        options: dict = {"kind": "pdf", "page": 1, "engine": engine}
        trained = _language(tessdata) if engine == "tesserocr" and tessdata else None
        if trained:
            report["model"] = hashlib.sha256(trained).hexdigest()
        start = time.perf_counter()
        reading = from_wire(run("extract", options, data, language_data=trained))
        report[engine] = {
            "version": reading.version,
            "page": score(reading.regions),
            "page_seconds": round(time.perf_counter() - start, 4),
        }
        if crops:
            if trained and line_mode:
                options["segmentation"] = "line"
            exact = relaxed = miss = line_exact = 0
            start = time.perf_counter()
            for lab in labels():
                if lab.category == "control":
                    continue
                clip = from_wire(
                    run("extract", {**options, "box": lab.box}, data, language_data=trained)
                )
                actual = " ".join(r.raw for r in clip.regions)
                miss += int(not actual.strip())
                exact += int(actual == lab.text)
                line_exact += int(actual.removesuffix("\n").removesuffix("\r") == lab.text)
                relaxed += int(_compact(actual) == _compact(lab.text))
            report[engine]["given_crop"] = {
                "segmentation": options.get("segmentation", "auto"),
                "targets": sum(x.category != "control" for x in labels()),
                "exact": exact,
                "exact_line": line_exact,
                "whitespace_normalized": relaxed,
                "empty": miss,
                "seconds": round(time.perf_counter() - start, 4),
            }
    return report


def scanned(tessdata: Path) -> dict:
    """Fresh raster control with the same labels before and after degradation."""
    from PIL import Image, ImageDraw, ImageFilter

    targets = ("Y = -125.75", "R = 8.25%", "W = (2+3)/10", "B = 1.025^3")
    trained = _language(tessdata)
    manifest = fingerprint(targets)
    out: dict = {"labels": manifest, "targets": len(targets)}
    source = Image.new("L", (800, 420), 255)
    draw = ImageDraw.Draw(source)
    for i, label in enumerate(targets):
        draw.text((36, 28 + 96 * i), label, font_size=56, fill=10)
    poor = source.resize((200, 105)).filter(ImageFilter.GaussianBlur(0.62)).resize(source.size)
    for name, image in (("clean", source), ("degraded", poor)):
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        reading = from_wire(
            run(
                "extract",
                {"kind": "png", "engine": "tesserocr"},
                buf.getvalue(),
                language_data=trained,
            )
        )
        seen = set()
        correct = detected = false_alarm = 0
        readings = []
        for region in reading.regions:
            readings.append(region.raw.strip())
            if not region.box:
                continue
            index = int((region.box[1] + region.box[3]) / 2 // 96)
            if index not in range(len(targets)) or index in seen:
                false_alarm += 1
                continue
            seen.add(index)
            correct += int(_compact(region.raw) == _compact(targets[index]))
            detected += int(bool(detect(region)))
        out[name] = {
            "detected": detected,
            "whitespace_normalized": correct,
            "unmatched_regions": false_alarm,
            "observed": readings,
        }
    return out
