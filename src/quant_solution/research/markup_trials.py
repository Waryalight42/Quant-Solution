"""Compare local markup readers on fixed invented pages. No URL or document arguments."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.parsers import expat

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from quant_solution.documents.base import Extraction, Refused
from quant_solution.documents.structured import extract
from quant_solution.infrastructure._worker import _cap, _offline

_TEI = "http://www.tei-c.org/ns/1.0"
_MATH = "http://www.w3.org/1998/Math/MathML"
_XML_ID = "http://www.w3.org/XML/1998/namespace|id"
_FORMATS = {
    "core": ("html", "jats", "tei"),
    "lxml": ("html", "jats", "tei"),
    "lxml-html": ("html",),
    "defusedxml": ("jats", "tei"),
    "trafilatura": ("html",),
    "grobid-tei": ("tei",),
}
_PINS = {
    "lxml": "6.2.1",
    "defusedxml": "0.7.1",
    "trafilatura": "2.4.0",
    "grobid-tei": "0.3.0",
}
_LIMIT = 512 * 1024


@dataclass(frozen=True)
class Sample:
    name: str
    kind: str
    source: str
    values: tuple[str, ...]
    roles: tuple[tuple[str, str], ...]
    distractor: str = ""

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.source.encode()).hexdigest()


def _html(body: str) -> str:
    return (
        "<html><body><nav>Market menu 88.80%</nav><main><article>"
        f"{body}</article></main><footer>Office directory</footer></body></html>"
    )


def _tei(body: str, *, back: str = "", title: str = "Synthetic risk memo") -> str:
    return (
        f'<TEI xmlns="{_TEI}"><teiHeader><fileDesc><sourceDesc><biblStruct>'
        f"<analytic><title>{title}</title></analytic></biblStruct></sourceDesc>"
        f"</fileDesc></teiHeader><text><body>{body}</body>{back}</text></TEI>"
    )


# Authored labels are independent of the parser outputs. Each value scores at most once.
SAMPLES = (
    Sample(
        "html-returns",
        "html",
        _html(
            "<h1>Orchard hedge</h1><p>The invented basket declined by −2.375% in April. "
            "The local ledger records the signed return before any fees are charged.</p>"
            "<table><tr><th>Spread</th><th>Carry</th></tr><tr><td>17.25 bp</td>"
            "<td>+1.40%</td></tr></table>"
        ),
        ("−2.375%", "17.25 bp", "+1.40%"),
        (("cell", "17.25 bp"), ("cell", "+1.40%")),
        "88.80%",
    ),
    Sample(
        "html-power",
        "html",
        _html(
            "<h1>Scaling experiment</h1><p>The worksheet places the exponent above the "
            "baseline. Keep the sign when reading 10<sup>−3</sup> and compare the "
            "separate control value of 0.0010 in this invented illustration.</p>"
        ),
        ("−3", "0.0010"),
        (("superscript", "−3"),),
        "88.80%",
    ),
    Sample(
        "html-revision",
        "html",
        _html(
            "<h1>Revised reserve</h1><p>Two versions coexist in the synthetic ledger. "
            "The old balance was <del>47.50</del> and the replacement was <ins>74.50</ins>. "
            "Retain both until an editor has checked the record.</p>"
        ),
        ("47.50", "74.50"),
        (("original", "47.50"), ("replacement", "74.50")),
        "88.80%",
    ),
    Sample(
        "html-nested",
        "html",
        "<html><body><div><p>Nested exposure illustrations retain the sign and precision of "
        "each separate cash amount in the invented reserve schedule.</p>"
        "<table><tr><td>18.095</td><td><table><tr><td>−7.045</td></tr></table>"
        "</td></tr></table></div></body></html>",
        ("18.095", "−7.045"),
        (("cell", "18.095"), ("cell", "−7.045")),
    ),
    Sample(
        "html-fraction",
        "html",
        _html(
            "<h1>Liquidity share</h1><p>For the invented bank, the numerator is available "
            "cash and the denominator is the full reserve. The allocation is "
            f'<math xmlns="{_MATH}"><mfrac><mn>23</mn><mn>67</mn></mfrac></math>'
            " of a total shown as 770.05 units.</p>"
        ),
        ("23", "67", "770.05"),
        (("mathml", "23"), ("mathml", "67")),
        "88.80%",
    ),
    Sample(
        "jats-math",
        "jats",
        f'<article xmlns:m="{_MATH}"><body><sec><title>Weight ratio</title>'
        "<p>Scale the reserve of 80.25 by <inline-formula><m:math><m:mfrac>"
        "<m:mn>13</m:mn><m:mn>29</m:mn></m:mfrac></m:math></inline-formula>"
        " before reporting the result.</p></sec></body></article>",
        ("80.25", "13", "29"),
        (("mathml", "13"), ("mathml", "29")),
    ),
    Sample(
        "jats-reference",
        "jats",
        '<article><body><p>Cost of 3.75 bp is explained by <xref ref-type="fn" rid="n5">'
        'note five</xref>.</p></body><back><fn-group><fn id="n5"><p>Floor −0.125%</p>'
        "</fn></fn-group></back></article>",
        ("3.75 bp", "−0.125%"),
        (("target", "n5"), ("note", "−0.125%")),
    ),
    Sample(
        "jats-table",
        "jats",
        "<article><body><table-wrap><table><tr><td>31.040</td><td>−8.005</td>"
        "</tr></table></table-wrap><disp-formula><tex-math>r = a + b</tex-math>"
        "</disp-formula></body></article>",
        ("31.040", "−8.005", "r = a + b"),
        (("cell", "31.040"), ("cell", "−8.005"), ("tex", "r = a + b")),
    ),
    Sample(
        "tei-citation",
        "tei",
        _tei(
            '<div><head>Costs</head><p>The spread was +3.125% in <ref type="bibr" '
            'target="#b7">[7]</ref> before fees of 1.75 bp.</p></div>',
            back='<back><listBibl><biblStruct xml:id="b7"><analytic><title>Basket series</title>'
            "</analytic></biblStruct></listBibl></back>",
        ),
        ("+3.125%", "1.75 bp"),
        (("target", "#b7"),),
    ),
    Sample(
        "tei-correction",
        "tei",
        _tei(
            "<div><head>Inventory</head><p>Reported balance <choice><sic>52.70</sic>"
            "<corr>25.70</corr></choice> remains subject to review.</p>"
            "<note><p>Reconciliation margin −0.60%</p></note></div>"
        ),
        ("52.70", "25.70", "−0.60%"),
        (("original", "52.70"), ("replacement", "25.70"), ("note", "−0.60%")),
    ),
    Sample(
        "tei-formula",
        "tei",
        _tei(
            "<div><head>Sensitivity</head><p>Compare <formula>u = v + w</formula> to the "
            "computed control at 1.625%.</p><table><row><cell>42.125</cell></row></table></div>",
            title="Signed change +4.875%",
        ),
        ("+4.875%", "u = v + w", "1.625%", "42.125"),
        (("formula", "u = v + w"), ("cell", "42.125")),
    ),
)


@dataclass(frozen=True)
class Reading:
    raw: str
    locator: str
    role: str
    component: str = ""
    warnings: tuple[str, ...] = ()


def _gate(data: bytes, kind: str) -> Extraction:
    """Accept only a small, XML-compatible subset shared by the fixed trials."""
    roots = {"html": "html", "jats": "article", "tei": f"{_TEI}|TEI"}
    if (
        kind not in roots
        or type(data) is not bytes
        or not 0 < len(data) <= 16_384
        or b"<!" in data
        or b"<?" in data
        or b"\0" in data
    ):
        raise Refused("Unsupported trial envelope")
    # Apply existing active-content, attribute, depth and size limits before any add-on.
    baseline = extract(data, "xml" if kind == "tei" else kind)
    identities: dict[str, str] = {}
    links: list[tuple[str, str]] = []
    count = 0

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal count
        ns, _, name = tag.rpartition("|")
        if (
            (not count and tag != roots[kind])
            or ns not in ({_TEI, _MATH} if kind == "tei" else {"", _MATH})
            or count >= 256
            or ("id" in attrs and _XML_ID in attrs)
            or any(key.rsplit("|", 1)[-1].lower() == "href" for key in attrs)
            or ("rid" in attrs and "target" in attrs)
            or (ns == _MATH and name not in {"math", "mn", "mfrac"})
        ):
            raise Refused("Unexpected trial structure")
        count += 1
        identifier = attrs.get("id", attrs.get(_XML_ID))
        if identifier is not None:
            if identifier in identities or not re.fullmatch(r"[A-Za-z][\w.-]{0,63}", identifier):
                raise Refused("Ambiguous source identity")
            identities[identifier] = name
        if name == "xref" and kind == "jats" and attrs.get("ref-type") == "fn":
            links.append((attrs.get("rid", ""), "fn"))
        elif name == "ref" and kind == "tei" and attrs.get("type") == "bibr":
            target = attrs.get("target", "")
            if not target.startswith("#"):
                raise Refused("Expected local TEI reference")
            links.append((target[1:], "biblStruct"))
        elif name in {"ref", "xref"} or "rid" in attrs or "target" in attrs:
            raise Refused("Unsupported trial reference")

    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator="|")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = start
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        raise Refused("Expected XML-compatible markup") from None
    if any(identities.get(target) != required for target, required in links):
        raise Refused("Ambiguous or missing local reference")
    return baseline


def _core(result: Extraction) -> list[Reading]:
    output = []
    for region in result.regions:
        role = region.kind
        if role == "table-cell":
            role = "cell"
        if any(c.startswith("footnote-") for c in region.component.split(".")):
            role = "note"
        if {"reported-original", "deleted-text"}.intersection(region.warnings):
            role = "original"
        elif {"reported-correction", "inserted-text"}.intersection(region.warnings):
            role = "replacement"
        output.append(Reading(region.raw, region.locator, role, region.component, region.warnings))
    return output


_ROLES = {
    "td": "cell",
    "cell": "cell",
    "note": "note",
    "fn": "note",
    "math": "mathml",
    "sup": "superscript",
    "tex-math": "tex",
    "formula": "formula",
    "del": "original",
    "sic": "original",
    "ins": "replacement",
    "corr": "replacement",
}


def _tree(root: Any) -> list[Reading]:
    """One shared tree projection. Preserve text and tails as separate source nodes."""
    rows: list[Reading] = []

    def visit(node: Any, path: str, parent_role: str) -> None:
        local = node.tag.rsplit("}", 1)[-1]
        role = _ROLES.get(local, parent_role)
        for key in ("id", "{http://www.w3.org/XML/1998/namespace}id"):
            if key in node.attrib:
                rows.append(Reading(node.attrib[key], f"{path}/@{key}", "identity"))
        for key in ("rid", "target"):
            if key in node.attrib:
                rows.append(Reading(node.attrib[key], f"{path}/@{key}", "target"))
        if node.text and node.text.strip():
            rows.append(Reading(node.text, f"{path}/text()", role))
        for index, child in enumerate(node, 1):
            child_path = f"{path}/{child.tag}[{index}]"
            visit(child, child_path, role)
            if child.tail and child.tail.strip():
                rows.append(Reading(child.tail, f"{child_path}/tail()", role))

    visit(root, f"/{root.tag}[1]", "text")
    return rows


def _read(engine: str, sample: Sample) -> list[Reading]:
    if sample.kind not in _FORMATS.get(engine, ()):
        raise Refused("Unsupported reader and markup combination")
    data = sample.source.encode()
    baseline = _gate(data, sample.kind)
    if engine == "core":
        return _core(baseline)
    if engine in {"lxml", "lxml-html"}:
        from lxml import etree

        if engine == "lxml-html":
            parser = etree.HTMLParser(encoding="utf-8", no_network=True, recover=False)
        else:
            parser = etree.XMLParser(
                no_network=True,
                load_dtd=False,
                resolve_entities=False,
                dtd_validation=False,
                attribute_defaults=False,
                recover=False,
                huge_tree=False,
                decompress=False,
            )
        try:
            return _tree(etree.fromstring(data, parser=parser))
        except etree.XMLSyntaxError:
            raise Refused("Strict parser rejected the page") from None
    if engine == "defusedxml":
        from defusedxml import ElementTree

        return _tree(
            ElementTree.fromstring(
                data, forbid_dtd=True, forbid_entities=True, forbid_external=True
            )
        )
    if engine == "trafilatura":
        from trafilatura import extract as article

        raw = article(
            sample.source,
            fast=True,
            include_tables=True,
            include_comments=False,
            include_images=False,
            include_links=False,
            with_metadata=False,
            deduplicate=False,
        )
        return [Reading(raw, "output:article", "text")] if raw else []
    from grobid_tei import TEIDocument

    document = TEIDocument.from_bytes(data)
    rows = [
        Reading(value, f"output:metadata/{key}", key) for key, value in document.metadata().items()
    ]
    for number, paragraph in enumerate(document.iter_paragraphs(min_chars=1), 1):
        rows.append(Reading(paragraph, f"output:paragraph/{number}", "text"))
    for number, ref in enumerate(document.references(include_citation_counts=True), 1):
        if ref.tei_id and ref.in_text_citation_count:
            rows.append(Reading(ref.tei_id, f"output:reference/{number}", "cited-id"))
    for number, (section, ids) in enumerate(document.citations_by_section().items(), 1):
        rows.append(Reading(section, f"output:section/{number}", "section"))
        for index, identifier in enumerate(ids, 1):
            rows.append(Reading(identifier, f"output:section/{number}/cite/{index}", "cited-id"))
    return rows


def _contains(raw: str, label: str) -> bool:
    # A signed loss must not match the magnitude alone, nor a rounded prefix.
    return re.search(r"(?<![\w.+−-])" + re.escape(label) + r"(?![\w%]|\.\d)", raw) is not None


def _measure(sample: Sample, rows: list[Reading]) -> dict:
    if (
        len(rows) > 512
        or len({r.locator for r in rows}) != len(rows)
        or any(not r.locator or not r.raw or len(r.raw) > 32_768 for r in rows)
    ):
        raise Refused("Invalid or ambiguous reader output")
    values = {
        label: [
            r.locator
            for r in rows
            if r.role not in {"target", "identity", "cited-id"} and _contains(r.raw, label)
        ]
        for label in sample.values
    }
    roles = [
        {
            "role": role,
            "value": label,
            "matches": [r.locator for r in rows if role == r.role and _contains(r.raw, label)],
        }
        for role, label in sample.roles
    ]
    return {
        "sha256": sample.digest,
        "kind": sample.kind,
        "decision": "review-only",
        "values": values,
        "roles": roles,
        "readings": [asdict(r) for r in rows],
        "counts": {
            "found": sum(bool(matches) for matches in values.values()),
            "values": len(values),
            "located": sum(
                any(loc.startswith("/") for loc in matches) for matches in values.values()
            ),
            "roles_found": sum(bool(r["matches"]) for r in roles),
            "roles": len(roles),
            "distractors_found": int(
                bool(sample.distractor) and any(_contains(r.raw, sample.distractor) for r in rows)
            ),
            "distractors": int(bool(sample.distractor)),
            "quarantined": sum("quarantine" in r.warnings for r in rows),
        },
    }


def _trial(engine: str) -> dict:
    required = {"core": (), "trafilatura": ("lxml",), "grobid-tei": ("defusedxml",)}
    package = "lxml" if engine == "lxml-html" else engine
    packages = () if engine == "core" else (package, *required.get(engine, ()))
    try:
        versions = {name: version(name) for name in packages}
    except PackageNotFoundError:
        return {"status": "unavailable"}
    if any(release != _PINS[name] for name, release in versions.items()):
        return {"status": "unreviewed-version", "versions": versions}
    if "lxml" in versions:
        from lxml import etree

        versions["libxml2"] = ".".join(map(str, etree.LIBXML_VERSION))
    if engine == "core":
        versions["structured"] = _gate(SAMPLES[0].source.encode(), SAMPLES[0].kind).version
    cases = {}
    totals: dict[str, Counter] = {kind: Counter() for kind in _FORMATS[engine]}
    for sample in SAMPLES:
        if sample.kind not in totals:
            continue
        try:
            result = _measure(sample, _read(engine, sample))
            result["status"] = "read"
        except Refused:
            result = _measure(sample, [])
            result["status"] = "refused"
        result["counts"]["refused"] = int(result["status"] == "refused")
        result["counts"]["pages"] = 1
        cases[sample.name] = result
        totals[sample.kind].update(result["counts"])
    return {
        "status": "ok",
        "versions": versions,
        "cases": cases,
        "totals": totals,
        "expat": expat.EXPAT_VERSION,
        "python": sys.version.split()[0],
    }


def _child(engine: str) -> None:
    _cap(384)
    attempts = 0

    def guard(event: str, args: tuple) -> None:
        nonlocal attempts
        if event in {"socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo"}:
            attempts += 1
        _offline(event, args)

    sys.addaudithook(guard)
    with open(os.devnull, "w") as sink, redirect_stdout(sink):
        result = _trial(engine)
        result["outbound_attempts"] = attempts
        if attempts:
            result = {"status": "network-refused", "outbound_attempts": attempts}
        payload = json.dumps(result, allow_nan=False, sort_keys=True).encode()
    if len(payload) > _LIMIT:
        raise Refused("Trial output limit")
    sys.stdout.buffer.write(payload)


def _run(engine: str) -> dict:
    if engine not in _FORMATS:
        raise ValueError("Unknown markup trial")
    command = [sys.executable, "-I", "-B", "-X", "utf8"]
    if sys.flags.no_site or engine == "core":
        command.append("-S")
    command.extend([str(Path(__file__).resolve()), "--worker", engine])
    with TemporaryDirectory() as folder:
        env = {
            k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL") if k in os.environ
        }
        env.update(
            TMP=folder,
            TEMP=folder,
            TMPDIR=folder,
            HOME=folder,
            USERPROFILE=folder,
            APPDATA=folder,
            LOCALAPPDATA=folder,
            XDG_CACHE_HOME=folder,
            OMP_THREAD_LIMIT="1",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            BLIS_NUM_THREADS="1",
        )
        try:
            child = subprocess.run(
                command,
                cwd=folder,
                env=env,
                timeout=20,
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout"}
        except OSError:
            return {"status": "worker-error"}
    if child.returncode or not 0 < len(child.stdout) <= _LIMIT:
        return {"status": "worker-error"}
    report = json.loads(child.stdout)
    if report["status"] == "ok":
        expected = {s.name: s.digest for s in SAMPLES if s.kind in _FORMATS[engine]}
        if {key: row["sha256"] for key, row in report["cases"].items()} != expected:
            raise Refused("Trial source mismatch")
    return report


def benchmark() -> dict:
    """Compare the same synthetic pages, grouped by each reader's supported formats."""
    return {
        "fixture": hashlib.sha256(
            json.dumps([asdict(s) for s in SAMPLES], sort_keys=True).encode()
        ).hexdigest(),
        "readers": {engine: _run(engine) for engine in _FORMATS},
    }


if __name__ == "__main__":
    if len(sys.argv) == 1:
        print(json.dumps(benchmark(), indent=2, allow_nan=False))
    elif (
        sys.flags.isolated
        and len(sys.argv) == 3
        and sys.argv[1] == "--worker"
        and sys.argv[2] in _FORMATS
    ):
        _child(sys.argv[2])
    else:
        raise SystemExit("Only fixed synthetic inputs are accepted.")
