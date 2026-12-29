"""Bounded, inert text extraction from a strict subset of XML, JATS and HTML."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from html import escape
from html.entities import html5
from html.parser import HTMLParser
from typing import NoReturn
from xml.parsers import expat

from .base import Extraction, Refused, Region

MAX_BYTES = 2_000_000
MAX_DEPTH = 48
MAX_NODES = 20_000
MAX_ATTRIBUTES = 32
MAX_INSTRUCTIONS = 16
MAX_REGION = 65_536
_MAX_OUTPUT = 8 * 1024 * 1024 - 4096

_MATHML = "http://www.w3.org/1998/Math/MathML"
_XHTML = "http://www.w3.org/1999/xhtml"
_NAME = re.compile(r"[a-z_][a-z0-9_.-]{0,63}")


def _names(value: str) -> frozenset[str]:
    return frozenset(value.split())


_FORBIDDEN = _names(
    """
    script style iframe frame frameset object embed applet link base form input button textarea
    svg foreignobject canvas audio video track template noscript portal include fallback
    transform stylesheet import processing-instruction annotation-xml
"""
)
_UNSAFE_ATTRS = _names(
    """
    style src srcset srcdoc poster data action formaction background ping http-equiv base
    schemalocation nonamespaceschemalocation
"""
)
_VOID = _names("br hr wbr img meta col")
_INLINE = _names(
    """
    a abbr b bdi bdo bold break-inline cite code em ext-link i italic kbd mark monospace
    named-content overline roman sans-serif sc small span strong styled-content time tt u
    underline uri var xref
"""
)
_CONTAINERS = _names(
    """
    article article-set front article-meta journal-meta journal-title-group journal-title
    title-group article-id journal-id publisher publisher-name contrib-group contrib name surname
    given-names aff institution address pub-date day month year volume issue fpage lpage
    abstract kwd-group kwd body sec section back p para list list-item listitem boxed-text
    fn-group ref-list notes ack statement def-list def-item term def display-quote
    html head main header footer div ol ul dl dt dd pre address nav hr br wbr meta
    document root chapter book part content text paragraph theorem proof definition lemma
    corollary proposition example label caption figcaption table-wrap-group thead tbody tfoot
    tr col colgroup table-wrap-foot alternatives disp-formula-group tex-math
    element-citation mixed-citation citation person-group source pub-id etal
    license license-p permissions copyright-statement copyright-year copyright-holder
"""
)
_MATH_TAGS = _names(
    """
    math semantics annotation mi mn mo mrow mtext mspace ms mfrac msqrt mroot mstyle
    merror mpadded mphantom mfenced menclose msub msup msubsup munder mover munderover
    mmultiscripts mprescripts none mtable mtr mlabeledtr mtd maligngroup malignmark
"""
)
_SCOPES = {
    "figure": {"figure", "fig", "img", "graphic", "inline-graphic"},
    "table": {"table-wrap", "table"},
    "formula": {"disp-formula", "inline-formula", "equation", "formula", "math", "tex-math"},
    "quote": {"q", "blockquote", "disp-quote", "display-quote"},
    "supplement": {
        "supplement",
        "supplementary-material",
        "supplementary-material-wrap",
        "media",
        "app",
        "appendix",
        "aside",
        "sub-article",
    },
    "reference": {"ref", "reference"},
    "footnote": {"fn", "footnote"},
    "correction": {"correction", "corr", "erratum", "sic", "s", "strike", "del", "ins"},
}
_SCOPE_FOR = {tag: scope for scope, tags in _SCOPES.items() for tag in tags}
_TITLE = _names("title article-title subtitle h1 h2 h3 h4 h5 h6")
_KIND = {
    "sup": "superscript",
    "sub": "subscript",
    "td": "table-cell",
    "th": "table-header",
    "alt-text": "alternative",
    "annotation": "alternative",
    "tex-math": "tex",
    "caption": "caption",
    "figcaption": "caption",
}
_REVIEW = {
    "math": "math-structure-required",
    "sup": "position-sensitive",
    "sub": "position-sensitive",
    "del": "deleted-text",
    "ins": "inserted-text",
    "sic": "reported-original",
    "corr": "reported-correction",
    "alternatives": "alternative-representations",
    "annotation": "alternative-representations",
    "license": "rights-text-only",
    "permissions": "rights-text-only",
    "tex-math": "tex-unverified",
}


def _refuse(*args) -> NoReturn:
    raise Refused("Unsupported or unsafe structured document")


def _name(value: str) -> tuple[str, str]:
    namespace, _, local = value.rpartition("\x1f")
    local = local.lower()
    if not _NAME.fullmatch(local):
        _refuse()
    return namespace, local


def _attributes(attributes: list[tuple[str, str | None]]) -> dict[str, str]:
    if len(attributes) > MAX_ATTRIBUTES:
        _refuse()
    result = {}
    for key, value in attributes:
        _, name = _name(key)
        if (
            value is None
            or len(value) > 2048
            or name in result
            or name.startswith("on")
            or name in _UNSAFE_ATTRS
        ):
            _refuse()
        result[name] = value
    return result


@dataclass
class _Frame:
    name: str = ""
    path: str = ""
    owner: str = ""
    kind: str = "text"
    component: str = ""
    scope: str = ""
    warnings: tuple[str, ...] = ()
    group: str = ""
    counts: Counter[str] = field(default_factory=Counter)


class _Document:
    def __init__(self, kind: str):
        self.kind = kind
        self.frames = [_Frame()]
        self.regions: list[Region] = []
        self.scopes: Counter[str] = Counter()
        self.segments: Counter[str] = Counter()
        self.warnings: set[str] = set()
        self.nodes = self.instructions = self.size = self.attribute_size = 0
        self.run: list[str] = []
        self.run_start = ""
        self.run_size = 0
        self.run_flags: set[str] = set()
        self.math: list[str] | None = None
        self.math_start = ""

    def count(self) -> None:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            _refuse()

    def emit(self, raw: str, path: str, pos: str, kind: str, flags: tuple[str, ...]) -> None:
        if not raw.strip():
            return
        self.segments[path] += 1
        locator = f"{path}#run[{self.segments[path]}]@{pos}"
        if len(locator) > 2048 or len(raw) > MAX_REGION or len(self.regions) >= 10_000:
            _refuse()
        frame = self.frames[-1]
        component = frame.component
        if (
            frame.group
            and not any(entry.startswith(frame.group + "-") for entry in component.split("."))
            and kind != "processing-instruction"
        ):
            # A loose text run in a bibliography or footnote group has no reliable boundary.
            self.scopes["unknown"] += 1
            component = ".".join(filter(None, (component, f"unknown-{self.scopes['unknown']}")))
            flags = (*flags, "quarantine")
            self.warnings.add("unrecognized-structure")
        entry = Region(
            raw,
            locator,
            kind,
            warnings=tuple(sorted(set(flags))),
            component=component,
        )
        self.size += len(json.dumps(asdict(entry))) + 2
        if self.size > _MAX_OUTPUT:
            _refuse()
        self.regions.append(entry)

    def flush(self) -> None:
        frame = self.frames[-1]
        if self.run:
            self.emit(
                "".join(self.run), frame.owner, self.run_start, frame.kind, tuple(self.run_flags)
            )
            self.run.clear()
            self.run_flags.clear()
            self.run_size = 0

    def text(self, raw: str, pos: str) -> None:
        if not raw:
            return
        if len(self.frames) == 1:
            if raw.strip():
                _refuse()
            return
        self.count()
        if self.math is not None:
            self.math.append(escape(raw, quote=False))
        if not self.run:
            self.run_start = pos
        self.run_size += len(raw)
        if self.run_size > MAX_REGION:
            _refuse()
        self.run.append(raw)
        self.run_flags.update(self.frames[-1].warnings)

    def instruction(self, target: str, payload: str, pos: str) -> None:
        self.count()
        self.instructions += 1
        if (
            self.instructions > MAX_INSTRUCTIONS
            or len(payload) > 2048
            or not _NAME.fullmatch(target.lower())
            or self.math is not None
            or target.lower() in {"php", "script", "javascript", "xml-stylesheet", "xml-model"}
        ):
            _refuse()
        self.flush()
        self.emit(
            target,
            self.frames[-1].path + "/processing-instruction()",
            pos,
            "processing-instruction",
            ("instruction-payload-omitted",),
        )
        self.warnings.add("processing-instructions-omitted")

    def start(self, qname: str, attributes: list[tuple[str, str | None]], pos: str) -> None:
        self.count()
        namespace, name = _name(qname)
        parent = self.frames[-1]
        if name in _FORBIDDEN or len(self.frames) > MAX_DEPTH:
            _refuse()
        if self.kind == "jats" and not parent.name and name != "article":
            _refuse()
        attrs = _attributes(attributes)
        self.attribute_size += sum(len(k) + len(v) for k, v in attrs.items())
        if self.attribute_size > 131_072:
            _refuse()
        flags = set(parent.warnings)
        if "href" in attrs:
            link = attrs["href"].strip()
            if name not in {
                "a",
                "ext-link",
                "uri",
                "related-article",
            } or not link.lower().startswith(("#", "https://", "http://")):
                _refuse()
            flags.add("link-target-omitted")
        if name == "meta" and attrs.get("charset", "utf-8").lower() != "utf-8":
            _refuse()
        if name in _REVIEW:
            flags.add(_REVIEW[name])
        if "rowspan" in attrs or "colspan" in attrs:
            flags.add("table-span-unresolved")

        group = parent.group
        markers = set(" ".join(attrs.get(a, "") for a in ("class", "role", "id")).lower().split())
        if markers & {"references", "bibliography", "doc-bibliography"} or name == "ref-list":
            group = "reference"
        if markers & {"footnotes", "endnotes", "doc-endnotes"} or name == "fn-group":
            group = "footnote"

        parent.counts[name] += 1
        path = f"{parent.path}/{name}[{parent.counts[name]}]"
        if len(path) > 1960:
            _refuse()
        scope = _SCOPE_FOR.get(name, "")
        inline = bool(parent.name) and name in _INLINE and parent.group == group
        # Conflicting structural hints and detached fragments require their own review.
        scopes = {scope} if scope else set()
        if (
            name in {"citation", "mixed-citation", "element-citation"}
            and parent.scope != "reference"
        ):
            scopes.add("reference")
        if name in {"li", "list-item", "p"} and group and parent.scope != group:
            scopes.add(group)
        if markers & {"doc-footnote", "doc-endnote", "footnote"}:
            scopes.add("footnote")
        if markers & {"doc-biblioentry", "reference"}:
            scopes.add("reference")
        if attrs.get("article-type", "").lower() in {"correction", "erratum", "retraction"}:
            scopes.add("correction")
        if (
            name in {"td", "th", "tr", "thead", "tbody", "tfoot", "table-wrap-foot"}
            and parent.scope != "table"
        ):
            scopes.add("unknown")
        if name in {"caption", "figcaption", "alt-text", "annotation"} and not parent.component:
            scopes.add("unknown")
        scope = "unknown" if len(scopes) > 1 else next(iter(scopes), "")
        if self.math is not None:
            if (
                namespace not in ("", _MATHML, _XHTML)
                or name not in _MATH_TAGS
                or name == "math"
                or scope
            ):
                _refuse()
            inline = name != "annotation"
            self.math.append(f"<{name}>")
        elif namespace not in ("", _MATHML, _XHTML) or (
            not scope
            and name not in _INLINE
            and name not in _TITLE
            and name not in _KIND
            and name not in _CONTAINERS
            and name != "li"
        ):
            scope = "unknown"
        if name == "math":
            self.math = ["<math>"]
            self.math_start = pos
        if self.math is not None and attrs:
            self.warnings.add("mathml-attributes-omitted")

        component = parent.component
        if scope:
            inline = False
            if scope == "unknown":
                flags.add("quarantine")
                self.warnings.add("unrecognized-structure")
            if scope == "correction":
                flags.add("correction-unverified")
            if scope == "formula":
                flags.add("formula-unverified")
            # An inner table or a second quotation is distinct. A wrapper and
            # its immediate representation share one grant.
            shared = scope == parent.scope and (
                (scope == "table" and parent.name == "table-wrap")
                or (scope == "formula" and name in {"tex-math", "math"})
                or (scope == "figure" and name in {"img", "graphic", "inline-graphic"})
                or (scope == "unknown" and "quarantine" in parent.warnings)
            )
            if not shared:
                self.scopes[scope] += 1
                component = ".".join(filter(None, (component, f"{scope}-{self.scopes[scope]}")))
                if len(component) > 128:
                    _refuse()
        if not inline:
            self.flush()
        kind = _KIND.get(name, scope or parent.kind)
        if name in _TITLE:
            kind = "title"
        if inline and self.math is None and name not in {"span", "a", "xref"}:
            flags.add("inline-formatting")
        self.frames.append(
            _Frame(
                name,
                path,
                parent.owner if inline else path,
                kind,
                component,
                scope or parent.scope,
                tuple(sorted(flags)),
                group,
            )
        )

    def end(self, qname: str) -> None:
        _, name = _name(qname)
        frame = self.frames[-1]
        if frame.name != name:
            _refuse()
        if frame.path == frame.owner:
            self.flush()
        if self.math is not None:
            self.math.append(f"</{name}>")
            if name == "math":
                self.emit(
                    "".join(self.math),
                    frame.path,
                    self.math_start,
                    "mathml",
                    (*frame.warnings, "mathml-normalized"),
                )
                self.math = None
        self.frames.pop()

    def finish(self) -> Extraction:
        if len(self.frames) != 1 or not any(
            r.kind != "processing-instruction" for r in self.regions
        ):
            _refuse()
        return Extraction(
            "structured-" + self.kind, "2", tuple(self.regions), tuple(sorted(self.warnings))
        )


def _xml(doc: _Document, data: bytes) -> None:
    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator="\x1f")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse
    parser.SkippedEntityHandler = _refuse

    def declaration(version, encoding, standalone):
        if version != "1.0" or (encoding and encoding.lower() != "utf-8"):
            _refuse()

    namespaces = 0

    def namespace(prefix, uri):
        nonlocal namespaces
        namespaces += 1
        if namespaces > MAX_ATTRIBUTES or len(prefix or "") > 64 or len(uri or "") > 512:
            _refuse()
        doc.attribute_size += len(prefix or "") + len(uri or "")

    def start(name, attributes):
        nonlocal namespaces
        if len(attributes) + namespaces > MAX_ATTRIBUTES:
            _refuse()
        namespaces = 0
        doc.start(name, list(attributes.items()), f"b{parser.CurrentByteIndex}")

    parser.StartNamespaceDeclHandler = namespace
    parser.XmlDeclHandler = declaration
    parser.StartElementHandler = start
    parser.EndElementHandler = doc.end
    parser.CharacterDataHandler = lambda value: doc.text(value, f"b{parser.CurrentByteIndex}")
    parser.ProcessingInstructionHandler = lambda name, content: doc.instruction(
        name, content, f"b{parser.CurrentByteIndex}"
    )
    parser.CommentHandler = lambda value: doc.count()
    parser.Parse(data, True)


class _HTML(HTMLParser):
    """Balanced, explicitly closed HTML only. No browser error recovery."""

    def __init__(self, doc: _Document):
        super().__init__(convert_charrefs=False)
        self.doc = doc
        self.declaration_seen = False

    def position(self) -> str:
        line, column = self.getpos()
        return f"L{line}C{column}"

    def handle_starttag(self, tag, attrs):
        self.doc.start(tag, attrs, self.position())
        if tag in _VOID:
            self.doc.end(tag)

    def handle_startendtag(self, tag, attrs):
        self.doc.start(tag, attrs, self.position())
        self.doc.end(tag)

    def handle_endtag(self, tag):
        self.doc.end(tag)

    def handle_data(self, data):
        if "<" in data:
            _refuse()
        self.doc.text(data, self.position())

    def handle_entityref(self, name):
        value = html5.get(name + ";")
        if not value:
            _refuse()
        self.doc.text(value, self.position())

    def handle_charref(self, name):
        if len(name) > 8:
            _refuse()
        code = int(name[1:], 16) if name.startswith(("x", "X")) else int(name)
        if (code < 32 and code not in (9, 10, 13)) or 0xD800 <= code <= 0xDFFF:
            _refuse()
        self.doc.text(chr(code), self.position())

    def handle_comment(self, data):
        self.doc.count()

    def handle_decl(self, decl):
        if self.declaration_seen or self.doc.nodes or decl.lower().split() != ["doctype", "html"]:
            _refuse()
        self.declaration_seen = True

    def unknown_decl(self, data):
        _refuse()

    def handle_pi(self, data):
        _refuse()


def extract(data: bytes, kind: str) -> Extraction:
    """Project inert structured observations. No permission follows from a successful parse."""
    if (
        type(data) is not bytes
        or not 0 < len(data) <= MAX_BYTES
        or kind not in ("xml", "jats", "html")
    ):
        _refuse()
    doc = _Document(kind)
    try:
        source = data.decode("utf-8-sig", errors="strict")
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", source):
            _refuse()
        if kind == "html":
            if re.search(r"<!(?!--|doctype\s+html\s*>)", source, re.IGNORECASE):
                _refuse()
            html = _HTML(doc)
            html.feed(source)
            html.close()
        else:
            _xml(doc, data)
        return doc.finish()
    except Refused:
        raise
    except (
        expat.ExpatError,
        UnicodeError,
        ValueError,
        OverflowError,
        AssertionError,
        RecursionError,
    ):
        raise Refused("Malformed structured document") from None
