"""Independent, synthetic line-level OCR holdout. Never pass labels to a recognizer."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256, shake_256
from importlib.resources import files
from io import BytesIO
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image, ImageFont

Box = tuple[float, float, float, float]
IOU_THRESHOLD = 0.5
VERSION = "synthetic-lines-v1"
FROZEN = {
    "calibration": "73b68add03add1731d42556ffaedaaa31322d07046ade2839a3a63899f6965e5",
    "holdout": "31a6aa38dcb2f6b58806fbaa7f7c0f8da7d4d214d0081e814fd36bf76c9f824b",
    "confirmation": "da5edd51900b3ed977e74e80a63bc49c79c52f26161de9511aabc01e32114826",
}


@dataclass(frozen=True)
class Page:
    page_id: str
    png: bytes
    width: int
    height: int


@dataclass(frozen=True)
class Prediction:
    text: str
    box: Box


@dataclass(frozen=True)
class _Region:
    family: str
    text: str
    box: Box
    prose: bool


@dataclass(frozen=True)
class _Example:
    page: Page
    regions: tuple[_Region, ...]
    pixels_sha256: str


@dataclass(frozen=True)
class _Sheet:
    family: str
    scan: str
    headings: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _column(*lines: str) -> tuple[tuple[str, ...], ...]:
    return tuple((line,) for line in lines)


# Original transcriptions are specified before typesetting. No OCR-derived ground truth.
_CALIBRATION = (
    _Sheet(
        "shipping",
        "print",
        ("Gross mass", "Packaging"),
        (
            ("2.30 kg", "0.15 kg"),
            ("8.65 kg", "0.42 kg"),
        ),
    ),
    _Sheet(
        "geometry",
        "copy",
        ("Measure the drawing",),
        _column(
            "A = b × h / 2",
            "c^2 = a^2 + b^2",
            "C = 2πr",
        ),
    ),
)
_HOLDOUT = (
    _Sheet(
        "changes",
        "skew",
        ("Opening move", "Closing move"),
        (
            ("+0.045%", "−0.045%"),
            ("−12.08%", "+12.80%"),
            ("+1.20 bp", "−1.20 bp"),
        ),
    ),
    _Sheet(
        "currency",
        "copy",
        ("Cash received", "Cash paid"),
        (
            ("$18,040.06", "($1,008.30)"),
            ("€76.50", "(€67.05)"),
            ("£9,701.09", "(£971.90)"),
        ),
    ),
    _Sheet(
        "discount",
        "print",
        ("Discounting a cash flow",),
        _column(
            "D = (1 + y)^{−8}",
            "PV = 104.25 / (1 + r)^3",
            "F = 950 × (1 + 0.034)^5",
            "y = (F / P)^{1/n} − 1",
        ),
    ),
    _Sheet(
        "lags",
        "shadow",
        ("Lagged observations",),
        _column(
            "d_t = P_t − P_{t−1}",
            "u_{12} = x_{12} / x_0",
            "r_t = ln(P_t / P_{t−1})",
            "M_t = (P_t + P_{t−1}) / 2",
        ),
    ),
    _Sheet(
        "magnitudes",
        "print",
        ("Residual", "Scale"),
        (
            ("7.02 × 10^{−5}", "7.02 × 10^5"),
            ("1.6E−08", "1.6E+08"),
            ("3.4 × 10^{−12}", "3.4 × 10^{−2}"),
        ),
    ),
    _Sheet(
        "constraints",
        "skew",
        ("Exposure limits",),
        _column(
            "0 ≤ w ≤ 0.32",
            "−0.4 < h ≤ +0.4",
            "|d| ≥ 0.005",
            "g(x) ≠ 0",
            "L / E < 1.75",
        ),
    ),
    _Sheet(
        "statistics",
        "copy",
        ("Sampling notes",),
        _column(
            "s^2 = E[X^2] − E[X]^2",
            "Cov(X,Y) = E[XY] − E[X] E[Y]",
            "z = (x − m) / s",
            "SE = s / √n",
        ),
    ),
    _Sheet(
        "prose",
        "shadow",
        ("Part II (draft)",),
        _column(
            "The median rose after the review.",
            "A pre-tax figure is shown below.",
            "No adjustment was requested.",
            "Risk and return move together.",
        ),
    ),
    _Sheet("blank", "shadow", (), ()),
)


@dataclass(frozen=True)
class _Block:
    left: int
    baseline: int
    size: int
    family: str
    text: str
    face: str = "Vera"


@dataclass(frozen=True)
class _Layout:
    width: int
    height: int
    scan: str
    blocks: tuple[_Block, ...]


# Independent follow-up. Explicit typography and line placement allow irregular
# paragraphs, unequal columns and standalone displays without reference crops.
_CONFIRMATION = (
    _Layout(
        1220,
        500,
        "reverse",
        (
            _Block(115, 65, 32, "editorial", "Billed", "VeraBI"),
            _Block(485, 65, 32, "editorial", "Refund", "VeraBI"),
            _Block(873, 65, 32, "editorial", "Net due", "VeraBI"),
            _Block(83, 143, 38, "settlement", "£154.40"),
            _Block(490, 143, 38, "settlement", "−£8.44"),
            _Block(851, 143, 38, "settlement", "£145.96", "VeraBd"),
            _Block(62, 223, 38, "settlement", "€2,506.17"),
            _Block(473, 223, 38, "settlement", "−€45.71"),
            _Block(825, 223, 38, "settlement", "€2,460.46", "VeraBd"),
            _Block(75, 316, 38, "settlement", "¥73,850"),
            _Block(470, 316, 38, "settlement", "−¥1,040"),
            _Block(848, 316, 38, "settlement", "¥72,810", "VeraBd"),
            _Block(105, 420, 38, "settlement", "$80.01"),
            _Block(491, 420, 38, "settlement", "−$0.10"),
            _Block(876, 420, 38, "settlement", "$79.91", "VeraBd"),
        ),
    ),
    _Layout(
        982,
        568,
        "print",
        (
            _Block(49, 62, 33, "editorial", "Survival over successive periods", "VeraIt"),
            _Block(219, 156, 46, "survival", "S_0 = 1", "VeraIt"),
            _Block(189, 250, 45, "survival", "S_n = (1 − q)^n"),
            _Block(112, 358, 44, "survival", "S_{j+1} = S_j × (1 − q_j)", "VeraIt"),
            _Block(202, 480, 40, "survival", "L_4 = 1 − S_4"),
        ),
    ),
    _Layout(
        1080,
        445,
        "shadow",
        (
            _Block(372, 56, 34, "editorial", "Polynomial checks", "VeraBI"),
            _Block(242, 148, 47, "polynomials", "f(u) = u^4 − 6u^2 + 9", "VeraIt"),
            _Block(75, 218, 34, "polynomials", "f(−1) = 4"),
            _Block(676, 218, 34, "polynomials", "f(3) = 36"),
            _Block(143, 298, 40, "polynomials", "g(v) = v^{12} ÷ 8"),
            _Block(184, 381, 41, "polynomials", "h(z) = 4z^{−3} + 0.625z", "VeraIt"),
        ),
    ),
    _Layout(
        1178,
        475,
        "copy",
        (
            _Block(68, 55, 31, "editorial", "Integration weights", "VeraBd"),
            _Block(101, 146, 41, "quadrature", "w_0 = w_4 = 1"),
            _Block(692, 146, 41, "quadrature", "w_1 = w_3 = 4"),
            _Block(111, 228, 38, "quadrature", "w_2 = 2", "VeraIt"),
            _Block(182, 313, 42, "quadrature", "H = (b − a) / 12"),
            _Block(285, 411, 45, "quadrature", "E_4 ≈ −1.2 × 10^{−6}"),
        ),
    ),
    _Layout(
        1046,
        457,
        "skew",
        (
            _Block(54, 63, 37, "editorial", "Amendments to § 3.4", "VeraBI"),
            _Block(85, 141, 35, "editorial", "Figure 2.09† was revised."),
            _Block(85, 210, 35, "editorial", "The board signed the memo.¹"),
            _Block(57, 336, 26, "editorial", "¹ An earlier draft omitted the comma.", "VeraIt"),
            _Block(57, 392, 26, "editorial", "† See Appendix 7.03, page 19.", "VeraIt"),
        ),
    ),
    _Layout(
        914,
        530,
        "shadow",
        (
            _Block(90, 70, 37, "editorial", "Proofreader’s notes", "VeraIt"),
            _Block(62, 152, 34, "editorial", "Check the tails of g, j, p, q and y."),
            _Block(83, 234, 32, "editorial", "Use the ordinal symbol in Nº 28."),
            _Block(54, 315, 33, "editorial", "The mark ® follows the name."),
            _Block(61, 385, 33, "editorial", "Revision 5.01 (ii) is filed.", "VeraIt"),
            _Block(563, 463, 26, "editorial", "Vol. III, p. 42", "VeraBI"),
        ),
    ),
)

_SCALE = 2
_WIDTH = 1240
_ANGLES = {"print": 0.0, "copy": -0.64, "skew": 1.05, "shadow": 0.38, "reverse": -1.41}


@lru_cache(maxsize=48)
def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    from PIL import ImageFont

    # Read only the packaged Vera faces. Never fall back to system fonts.
    data = files("reportlab").joinpath("fonts", name + ".ttf").read_bytes()
    return ImageFont.truetype(BytesIO(data), size * _SCALE, layout_engine=ImageFont.Layout.BASIC)


def _line(text: str, face: str, size: int) -> tuple[Image.Image, int]:
    """Render a baseline with raised/lowered runs, returning the ink and its baseline."""
    from PIL import Image, ImageDraw

    ink = Image.new("L", (_WIDTH * _SCALE, 100 * _SCALE))
    draw = ImageDraw.Draw(ink)
    x = 8.0 * _SCALE
    baseline = 65 * _SCALE
    for run in re.split(r"([_^](?:\{[^{}]+\}|.))", text):
        if not run:
            continue
        script = run[0] in "_^"
        font = _font(face, round(size * 0.67) if script else size)
        offset = round({"^": -19, "_": 10}.get(run[0], 0) * size / 43)
        chars = run[1:].strip("{}") if script else run
        draw.text((x, baseline + offset * _SCALE), chars, font=font, anchor="ls", fill=255)
        x += font.getlength(chars)
    bounds = ink.getbbox()
    if not bounds or x >= ink.width or bounds[1] == 0 or bounds[3] == ink.height:
        raise ValueError("Clipped or empty typeset line")
    return ink.crop(bounds), baseline - bounds[1]


def _rotate_box(box: Box, width: int, height: int, angle: float) -> Box:
    # Same centre and screen coordinates as Image.rotate, before optical blur.
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    left, top, right, bottom = box
    cx, cy = width / 2, height / 2
    corners = [(x - cx, y - cy) for x in (left, right) for y in (top, bottom)]
    xs = [cx + c * x + s * y for x, y in corners]
    ys = [cy - s * x + c * y for x, y in corners]
    return math.floor(min(xs)), math.floor(min(ys)), math.ceil(max(xs)), math.ceil(max(ys))


def _scan(canvas: Image.Image, profile: str, page_id: str) -> Image.Image:
    from PIL import Image, ImageChops, ImageFilter

    angle = _ANGLES[profile]
    if angle:
        canvas = canvas.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
    size = canvas.width // _SCALE, canvas.height // _SCALE
    page = canvas.resize(size, Image.Resampling.LANCZOS)
    if profile == "copy":
        # Low sample density and soft edges after enlargement.
        small = page.resize((size[0] // 2, size[1] // 2), Image.Resampling.BOX)
        page = small.resize(size, Image.Resampling.BILINEAR)
    if profile == "shadow":
        # Uneven illumination near the binding, plus mild optical defocus.
        row = bytes(250 - round(71 * (1 - x / page.width) ** 6) for x in range(page.width))
        shade = Image.frombytes("L", (page.width, 1), row).resize(size)
        page = ImageChops.multiply(page, shade).filter(ImageFilter.GaussianBlur(0.85))
    if profile != "print":
        # Deterministic sensor grain, sampled independently for each page.
        noise = shake_256(page_id.encode()).digest(page.width * page.height)
        grain = Image.frombytes("L", size, noise).point([255 - i // 32 for i in range(256)])
        page = ImageChops.multiply(page, grain)
    return page


def _layout(sheet: _Sheet, note_family: str) -> _Layout:
    rows = (sheet.headings, *sheet.rows)
    height = 70 + 90 * (len(rows) if sheet.headings else 5)
    blocks = []
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            prose = i == 0 or sheet.family == "prose"
            blocks.append(
                _Block(
                    82 + j * 604,
                    80 + 90 * i,
                    35 if prose else 43,
                    note_family if prose else sheet.family,
                    text,
                    "VeraBd" if i == 0 else "Vera",
                )
            )
    return _Layout(_WIDTH, height, sheet.scan, tuple(blocks))


_PROSE_FAMILIES = frozenset(("instructions", "prose", "editorial"))


def _render(sheet: _Layout, page_id: str) -> _Example:
    from PIL import Image

    width, height = sheet.width, sheet.height
    canvas = Image.new("L", (width * _SCALE, height * _SCALE), 255)
    regions = []
    for block in sheet.blocks:
        ink, ascent = _line(block.text, block.face, block.size)
        left = block.left * _SCALE
        top = block.baseline * _SCALE - ascent
        if left + ink.width >= canvas.width or top < 0 or top + ink.height >= canvas.height:
            raise ValueError("Line exceeds its page")
        canvas.paste(0, (left, top, left + ink.width, top + ink.height), ink)
        rect = (
            left / _SCALE,
            top / _SCALE,
            (left + ink.width) / _SCALE,
            (top + ink.height) / _SCALE,
        )
        box = _rotate_box(rect, width, height, _ANGLES[sheet.scan])
        regions.append(_Region(block.family, block.text, box, block.family in _PROSE_FAMILIES))
    scan = _scan(canvas, sheet.scan, page_id)
    output = BytesIO()
    scan.save(output, "PNG", compress_level=4)
    page = Page(page_id, output.getvalue(), width, height)
    return _Example(page, tuple(regions), sha256(scan.tobytes()).hexdigest())


@lru_cache(maxsize=3)
def _examples(split: str) -> tuple[_Example, ...]:
    if split not in FROZEN:
        raise ValueError("Unknown split")
    layouts: tuple[_Layout, ...]
    if split == "confirmation":
        layouts = _CONFIRMATION
    else:
        sheets = _CALIBRATION if split == "calibration" else _HOLDOUT
        notes = "instructions" if split == "calibration" else "prose"
        layouts = tuple(_layout(sheet, notes) for sheet in sheets)
    return tuple(_render(sheet, f"{split}-{i:02}") for i, sheet in enumerate(layouts, 1))


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def manifest(split: str = "holdout") -> dict[str, Any]:
    """Pixel/label identity excludes PNG compression differences across encoders."""
    entries = []
    for example in _examples(split):
        page = example.page
        entries.append(
            {
                "page_id": page.page_id,
                "width": page.width,
                "height": page.height,
                "pixels_sha256": example.pixels_sha256,
                "annotations_sha256": _digest([asdict(r) for r in example.regions]),
            }
        )
    digest = _digest([VERSION, split, IOU_THRESHOLD, entries])
    for item, example in zip(entries, _examples(split), strict=True):
        item["png_sha256"] = sha256(example.page.png).hexdigest()
    return {
        "version": VERSION,
        "split": split,
        "sha256": digest,
        "frozen": digest == FROZEN[split],
        "pages": entries,
    }


def pages(split: str = "holdout") -> tuple[Page, ...]:
    """Return only immutable PNGs, dimensions and IDs, with no transcripts or boxes."""
    return tuple(example.page for example in _examples(split))


def calibration_labels() -> dict[str, tuple[Prediction, ...]]:
    """Only the calibration split has a public label-export API."""
    return {
        e.page.page_id: tuple(Prediction(r.text, r.box) for r in e.regions)
        for e in _examples("calibration")
    }


_SUPER = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻"
_SUB = "₀₁₂₃₄₅₆₇₈₉₊₋"
_SCRIPT_MAP = str.maketrans(_SUPER + _SUB, "0123456789+-" * 2)


def normalize(text: str) -> str:
    """Canonicalize typography only. Preserve case, grouping, signs and decimal points."""

    def script(m: re.Match[str]) -> str:
        run = m[0].translate(_SCRIPT_MAP)
        marker = "^" if m[0][0] in _SUPER else "_"
        return marker + (run if len(run) == 1 else "{" + run + "}")

    text = " ".join(unicodedata.normalize("NFC", text).replace("−", "-").split())
    text = re.sub(f"[{_SUPER}]+|[{_SUB}]+", script, text)
    return re.sub(r"([_^])\{([a-zA-Z0-9])\}", r"\1\2", text)


def _operator(text: str, i: int) -> bool:
    if text[i] in "+-*/×÷=≠<>≤≥±√^_%|$€£()[]{}":
        return True
    before, after = text[max(i - 1, 0) : i], text[i + 1 : i + 2]
    if text[i] in ".,":
        return before.isdecimal() or after.isdecimal()
    return text[i] in "Ee" and before.isdecimal() and (after.isdecimal() or after in ("+", "-"))


def _edits(
    reference: str, observed: str, *, extra_operators: str = ""
) -> tuple[int, int, int, int]:
    """Levenshtein cost, digit edits, operator edits, and their union on one alignment."""
    if reference == observed:
        return 0, 0, 0, 0

    def step(
        cost: tuple[int, int, int, int], digit: bool, operator: bool
    ) -> tuple[int, int, int, int]:
        return cost[0] + 1, cost[1] + digit, cost[2] + operator, cost[3] + (digit or operator)

    flags = [
        (c.isdecimal(), _operator(observed, i) or c in extra_operators)
        for i, c in enumerate(observed)
    ]
    row = [(0, 0, 0, 0)]
    for digit, op in flags:
        row.append(step(row[-1], digit, op))
    for i, source in enumerate(reference):
        digit = source.isdecimal()
        op = _operator(reference, i) or source in extra_operators
        prev, row = row, [step(row[0], digit, op)]
        for j, target in enumerate(observed):
            if source == target:
                row.append(prev[j])
                continue
            d, o = flags[j]
            # Equal costs prefer substitution, then deletion, then insertion.
            row.append(
                min(
                    step(prev[j], digit or d, op or o),
                    step(prev[j + 1], digit, op),
                    step(row[-1], d, o),
                    key=lambda cost: cost[0],
                )
            )
    return row[-1]


def _iou(a: Box, b: Box) -> float:
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    intersection = width * height
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return intersection / (area_a + area_b - intersection)


def _validate(page: Page, prediction: Prediction) -> None:
    if not isinstance(prediction, Prediction) or not isinstance(prediction.text, str):
        raise TypeError("Expected a Prediction with a text string")
    box = prediction.box
    if (
        not isinstance(box, (list, tuple))
        or len(box) != 4
        or not all((type(v) is int or (type(v) is float and math.isfinite(v))) for v in box)
    ):
        raise ValueError("Expected four finite pixel coordinates")
    if not (0 <= box[0] < box[2] <= page.width and 0 <= box[1] < box[3] <= page.height):
        raise ValueError("Box must have positive area within the original page")


@dataclass
class _Counts:
    references: int = 0
    predictions: int = 0
    matched: int = 0
    missing: int = 0
    blank: int = 0
    extra: int = 0
    exact: int = 0
    normalized_exact: int = 0
    wrong: int = 0
    character_errors: int = 0
    reference_characters: int = 0
    normalized_character_errors: int = 0
    normalized_reference_characters: int = 0
    critical_digit_errors: int = 0
    critical_operator_errors: int = 0
    critical_errors: int = 0
    critical_regions: int = 0

    def record(
        self, outcome: str, reference: str, raw_errors: int, edits: tuple[int, int, int, int]
    ) -> None:
        self.references += outcome != "extra"
        self.predictions += outcome != "missing"
        self.matched += outcome not in ("missing", "extra")
        self.exact += outcome == "exact"
        self.normalized_exact += outcome in ("exact", "normalized")
        self.missing += outcome == "missing"
        self.blank += outcome == "blank"
        self.extra += outcome == "extra"
        self.wrong += outcome == "wrong"
        self.reference_characters += len(reference)
        self.character_errors += raw_errors
        self.normalized_reference_characters += len(normalize(reference))
        self.normalized_character_errors += edits[0]
        self.critical_digit_errors += edits[1]
        self.critical_operator_errors += edits[2]
        self.critical_errors += edits[3]
        self.critical_regions += edits[3] > 0

    def result(self) -> dict[str, int | float | None]:
        def ratio(numerator: int, denominator: int) -> float | None:
            return numerator / denominator if denominator else None

        return {
            **asdict(self),
            "precision": ratio(self.matched, self.predictions),
            "recall": ratio(self.matched, self.references),
            "exact_rate": ratio(self.exact, self.references),
            "normalized_exact_rate": ratio(self.normalized_exact, self.references),
            "normalized_precision": ratio(self.normalized_exact, self.predictions),
            "cer": ratio(self.character_errors, self.reference_characters),
            "normalized_cer": ratio(
                self.normalized_character_errors, self.normalized_reference_characters
            ),
        }


def score(
    predictions: Mapping[str, Sequence[Prediction]],
    split: str = "holdout",
    *,
    targets: str = "all",
    verify_distance: bool = False,
) -> dict[str, Any]:
    """Score original-page line predictions. No ground-truth text appears in the report."""
    if targets not in ("all", "math"):
        raise ValueError("targets must be 'all' or 'math'")
    examples = _examples(split)
    if set(predictions).difference(e.page.page_id for e in examples):
        raise ValueError("Prediction page not in this split")
    identity = manifest(split)
    if not identity["frozen"]:
        raise RuntimeError("Fixture rendering differs from the frozen pixel or annotation hash")
    if verify_distance:
        from rapidfuzz import __version__ as rapidfuzz_version
        from rapidfuzz.distance import Levenshtein

    overall = _Counts()
    families: dict[str, _Counts] = {}
    details = []

    def record(
        page_id: str,
        family: str,
        index: int | None,
        candidate: int | None,
        iou: float,
        reference: str,
        text: str,
    ) -> None:
        if index is None:
            outcome = "extra"
        elif candidate is None:
            outcome = "missing"
        elif not text.strip():
            outcome = "blank"
            text = ""
        elif reference == text:
            outcome = "exact"
        elif normalize(reference) == normalize(text):
            outcome = "normalized"
        else:
            outcome = "wrong"
        # Keep prior cutoffs, outcomes and operator alphabets unchanged.
        edits = _edits(
            normalize(reference),
            normalize(text),
            extra_operators="¥≈" if split == "confirmation" else "",
        )
        if family in _PROSE_FAMILIES:
            # Hyphens and parenthetical punctuation in captions are not numerical errors.
            edits = (edits[0], 0, 0, 0)
        raw = _edits(reference, text)[0]
        if verify_distance:
            raw_check = Levenshtein.distance(reference, text)
            normalized_check = Levenshtein.distance(normalize(reference), normalize(text))
            if (raw, edits[0]) != (raw_check, normalized_check):
                raise RuntimeError(f"Independent edit distance mismatch on {page_id}")
        for counts in (overall, families.setdefault(family, _Counts())):
            counts.record(outcome, reference, raw, edits)
        details.append(
            {
                "page_id": page_id,
                "family": family,
                "reference": index,
                "prediction": candidate,
                "iou": iou,
                "outcome": outcome,
                "critical_errors": edits[3],
            }
        )

    for example in examples:
        page_id = example.page.page_id
        items = tuple(predictions.get(page_id, ()))
        for item in items:
            _validate(example.page, item)
        unused = set(range(len(items)))
        for i, region in enumerate(example.regions):
            if targets == "math" and region.prose:
                continue
            # Reference boxes have positive gaps. At 0.50 IoU a prediction can
            # qualify for at most one region. Duplicate ties follow input order.
            iou, candidate = max(
                ((_iou(region.box, items[k].box), -k) for k in unused),
                default=(0.0, 0),
            )
            if iou < IOU_THRESHOLD:
                record(page_id, region.family, i, None, 0.0, region.text, "")
            else:
                k = -candidate
                unused.remove(k)
                record(page_id, region.family, i, k, iou, region.text, items[k].text)
        for k in sorted(unused):
            # Duplicates and prose hits stay in their own family. A hallucination
            # in whitespace has no defensible family assignment.
            overlap, family = max(
                ((_iou(r.box, items[k].box), r.family) for r in example.regions),
                default=(0.0, "unassigned"),
            )
            if overlap < IOU_THRESHOLD:
                family = "unassigned"
            record(page_id, family, None, k, overlap, "", items[k].text)
    return {
        "version": VERSION,
        "split": split,
        "manifest_sha256": identity["sha256"],
        "targets": targets,
        "iou_threshold": IOU_THRESHOLD,
        "overall": overall.result(),
        "families": {k: value.result() for k, value in sorted(families.items())},
        "distance_check": {
            "backend": "rapidfuzz.distance.Levenshtein",
            "version": rapidfuzz_version,
            "regions_checked": len(details),
            "raw_verified": True,
            "normalized_verified": True,
        }
        if verify_distance
        else None,
        "regions": details,
    }
