"""Synthetic examples of the structured extraction contract."""

import json
import unittest
from dataclasses import asdict
from unittest.mock import patch

from quant_solution.documents import structured
from quant_solution.documents.base import Refused
from quant_solution.documents.structured import extract

MML = "http://www.w3.org/1998/Math/MathML"


class ScientificTextTests(unittest.TestCase):
    def test_text_runs_and_exact_utf8_locators(self):
        data = (
            "<article><body><sec><title>Δ</title><p>α<italic>β</italic> &amp; 1.27e−08</p>"
            "<sec><title>Next</title><p>e<sup>−3</sup> mol</p></sec></sec>"
            "<sec><p>Last</p></sec></body></article>"
        ).encode()
        result = extract(data, "jats")
        self.assertEqual(result, extract(data, "jats"))
        self.assertEqual(
            [r.raw for r in result.regions],
            ["Δ", "αβ & 1.27e−08", "Next", "e", "−3", " mol", "Last"],
        )
        first = result.regions[1]
        start = data.index("α".encode())
        self.assertEqual(first.locator, f"/article[1]/body[1]/sec[1]/p[1]#run[1]@b{start}")
        self.assertIn("inline-formatting", first.warnings)
        self.assertEqual(result.regions[4].kind, "superscript")
        self.assertIn("position-sensitive", result.regions[4].warnings)
        self.assertIn("/sec[2]/p[1]", result.regions[-1].locator)
        self.assertEqual(len({r.locator for r in result.regions}), len(result.regions))

    def test_equation_alternatives_and_markup(self):
        data = (
            f'<article xmlns:m="{MML}"><p>Before<inline-formula><alternatives>'
            '<m:math display="inline" id="omitted"><m:semantics><m:mrow>'
            "<m:msup><m:mi>x</m:mi><m:mn>2</m:mn></m:msup><m:mo>&lt;</m:mo>"
            "<m:mn>9</m:mn></m:mrow>"
            '<m:annotation encoding="application/x-tex">x^2 &lt; 9</m:annotation>'
            "</m:semantics></m:math><tex-math><![CDATA[x^{2}<9]]></tex-math>"
            "<alt-text>Square below nine</alt-text></alternatives></inline-formula>"
            "after</p></article>"
        ).encode()
        result = extract(data, "jats")
        plain = [r.raw for r in result.regions if not r.component]
        self.assertEqual(plain, ["Before", "after"])
        formula = [r for r in result.regions if r.component]
        self.assertEqual({r.component for r in formula}, {"formula-1"})
        self.assertIn(("formula", "x2<9"), [(r.kind, r.raw) for r in formula])
        self.assertIn(("tex", "x^{2}<9"), [(r.kind, r.raw) for r in formula])
        self.assertEqual(
            [r.raw for r in formula if r.kind == "alternative"], ["x^2 < 9", "Square below nine"]
        )
        (markup,) = [r for r in formula if r.kind == "mathml"]
        self.assertIn("<msup><mi>x</mi><mn>2</mn></msup><mo>&lt;</mo>", markup.raw)
        self.assertNotIn("omitted", markup.raw)
        self.assertIn("mathml-normalized", markup.warnings)
        self.assertIn("mathml-attributes-omitted", result.warnings)
        self.assertIn("math-structure-required", formula[0].warnings)

    def test_separable_components_no_parent_duplicates(self):
        data = b"""<article><body><p>Opening<disp-quote>Quoted</disp-quote>closing</p>
          <fig><caption><p>Diagram</p></caption><alt-text>Clock</alt-text></fig>
          <table-wrap><caption>Scores</caption><table><tr><th>Level</th><th>Rate</th></tr>
            <tr><td rowspan="2">High</td><td><math><mi>r</mi></math></td></tr></table>
            <table-wrap-foot><fn><p>Note</p></fn></table-wrap-foot></table-wrap>
          <supplementary-material><p>Appendix</p></supplementary-material></body>
          <back><ref-list><ref><mixed-citation>A. <italic>Reed</italic>.</mixed-citation></ref>
          <ref><element-citation><source>Clock Garden</source></element-citation></ref>
          </ref-list></back></article>"""
        result = extract(data, "jats")
        rows = {r.raw: r for r in result.regions}
        self.assertEqual([r.raw for r in result.regions if not r.component], ["Opening", "closing"])
        self.assertEqual(rows["Quoted"].component, "quote-1")
        self.assertEqual(rows["Diagram"].component, "figure-1")
        self.assertEqual(rows["Clock"].kind, "alternative")
        self.assertEqual(rows["Scores"].component, "table-1")
        self.assertEqual(rows["High"].kind, "table-cell")
        self.assertIn("/tr[2]/td[1]", rows["High"].locator)
        self.assertIn("table-span-unresolved", rows["High"].warnings)
        self.assertEqual(rows["r"].component, "table-1.formula-1")
        self.assertEqual(rows["Note"].component, "table-1.footnote-1")
        self.assertEqual(rows["Appendix"].component, "supplement-1")
        self.assertEqual(rows["A. Reed."].component, "reference-1")
        self.assertEqual(rows["Clock Garden"].component, "reference-2")

    def test_html_structure_and_corrections(self):
        data = (
            b"<!doctype html><html><body>\n<p>A<b>B</b>&nbsp;C&minus;&#x32;</p>"
            b'<p><del>1.8</del><ins>1.9</ins></p><section role="doc-bibliography">'
            b'<ol><li><a href="https://example.org/note?ignored=marker">Paper</a></li></ol>'
            b'</section><aside><p role="doc-footnote">Footnote</p></aside></body></html>'
        )
        result = extract(data, "html")
        self.assertEqual(
            [r.raw for r in result.regions], ["AB\u00a0C−2", "1.8", "1.9", "Paper", "Footnote"]
        )
        self.assertTrue(result.regions[0].locator.endswith("@L2C3"))
        self.assertIn("deleted-text", result.regions[1].warnings)
        self.assertIn("inserted-text", result.regions[2].warnings)
        self.assertEqual(result.regions[1].component, "correction-1")
        self.assertEqual(result.regions[2].component, "correction-2")
        self.assertEqual(result.regions[3].component, "reference-1")
        self.assertEqual(result.regions[4].component, "supplement-1.footnote-1")
        self.assertNotIn("marker", json.dumps(asdict(result)))

    def test_pi_target_only_unknown_subtree_and_no_permission_inference(self):
        result = extract(
            b'<?paper source="private-marker"?><document><license>Claim</license>'
            b'<mystery data-note="private-marker"><p>Needs review</p></mystery>'
            b"<p>Visible</p></document>",
            "xml",
        )
        pi, claim, uncertain, plain = result.regions
        self.assertEqual((pi.kind, pi.raw), ("processing-instruction", "paper"))
        self.assertNotIn("private-marker", repr(result))
        self.assertIn("rights-text-only", claim.warnings)
        self.assertEqual(uncertain.component, "unknown-1")
        self.assertIn("quarantine", uncertain.warnings)
        self.assertEqual(plain.component, "")
        self.assertEqual(result.records, ())
        self.assertIsNone(claim.confidence)

    def test_orphans_and_conflicting_hints_are_quarantined(self):
        result = extract(
            b"<article><caption>Detached</caption><td>Orphan</td>"
            b'<figure class="footnote">Ambiguous</figure><p>Normal</p></article>',
            "xml",
        )
        detached, orphan, ambiguous, normal = result.regions
        for item in (detached, orphan, ambiguous):
            self.assertTrue(item.component.startswith("unknown-"))
            self.assertIn("quarantine", item.warnings)
        self.assertEqual(normal.component, "")

    def test_bom_and_different_namespace_aliases_keep_positions(self):
        data = '<document xmlns:f="urn:unrecognized"><f:p>π</f:p><p>β</p></document>'.encode(
            "utf-8-sig"
        )
        unknown, regular = extract(data, "xml").regions
        self.assertEqual(unknown.component, "unknown-1")
        self.assertEqual(regular.component, "")
        self.assertIn("p[2]", regular.locator)
        self.assertTrue(regular.locator.endswith(f"@b{data.index('β'.encode())}"))

    def test_loose_bibliography_material_has_no_unrestricted_copy(self):
        loose, entry = extract(
            b"<article><ref-list>Loose text<ref>Explicit entry</ref></ref-list></article>", "jats"
        ).regions
        self.assertEqual(loose.component, "unknown-1")
        self.assertIn("quarantine", loose.warnings)
        self.assertEqual(entry.component, "reference-1")

    def test_corrections_keep_both_observations(self):
        data = b'<article article-type="correction"><p><sic>2.6</sic><corr>2.8</corr></p></article>'
        first, second = extract(data, "jats").regions
        self.assertEqual((first.raw, second.raw), ("2.6", "2.8"))
        self.assertIn("reported-original", first.warnings)
        self.assertIn("reported-correction", second.warnings)
        self.assertIn("correction-unverified", second.warnings)
        self.assertNotEqual(first.component, second.component)


class RefusalTests(unittest.TestCase):
    def reject(self, kind: str, *samples: bytes):
        for i, data in enumerate(samples):
            with self.subTest(index=i), self.assertRaises(Refused) as caught:
                extract(data, kind)
            self.assertNotIn("private-marker", str(caught.exception))

    @patch("socket.getaddrinfo", side_effect=AssertionError("unexpected name lookup"))
    @patch("socket.socket.connect", side_effect=AssertionError("unexpected connection"))
    def test_dtd_entities_resources_and_code_offline(self, connect, lookup):
        self.reject(
            "xml",
            b'<!DOCTYPE doc [<!ENTITY ex SYSTEM "https://example.org/private-marker">]>'
            b"<doc>&ex;</doc>",
            b'<!DOCTYPE doc SYSTEM "https://example.org/private-marker"><doc>X</doc>',
            b'<!DOCTYPE doc [<!ENTITY a "x"><!ENTITY b "&a;&a;">]><doc>&b;</doc>',
            b"<doc>&unknown;</doc>",
            b'<article xmlns:xi="http://www.w3.org/2001/XInclude"><xi:include href="file"/></article>',
            b'<?xml-stylesheet href="private-marker"?><p>A</p>',
            b'<article><graphic xmlns:x="http://www.w3.org/1999/xlink" x:href="file"/></article>',
            b"<article><math><annotation-xml>hidden</annotation-xml></math></article>",
            b'<doc xmlns:s="urn:other"><s:script>private-marker</s:script></doc>',
            b'<article><math><mi href="https://example.org">X</mi></math></article>',
        )
        self.reject(
            "html",
            b'<!DOCTYPE html SYSTEM "file"><p>Hi</p>',
            b'<img src="https://example.org/file"/><p>Hello</p>',
            b'<p onclick="private-marker">X</p>',
            b'<p style="color:red">x</p>',
            b"<p><script>private-marker</script></p>",
            b"<iframe>Text</iframe>",
            b'<p><a href="javascript:alert(0)">read</a></p>',
            b'<p><a href="java&#x73;cript:alert(0)">read</a></p>',
            b'<meta http-equiv="refresh"/><p>X</p>',
            b"<p>&unknown;</p>",
        )
        connect.assert_not_called()
        lookup.assert_not_called()

    def test_reject_invalid_encoding_kind_and_structure(self):
        self.reject(
            "xml",
            b"",
            b"<p>one\x00two</p>",
            b"\xff<p>bad</p>",
            b"<p>&#0;</p>",
            b'<?xml version="1.0" encoding="ISO-8859-1"?><p>test</p>',
            b"<article><p>x</article>",
            b"<p>one</p><p>two</p>",
            b"<document/>",
        )
        self.reject("jats", b"<document>wrong root</document>")
        self.reject(
            "html",
            b"<p><b>X</p>",
            b"<p>A",
            b"<p></p></p>",
            b"<p>&#xD800;</p>",
            b'<p a="1" a="2">X</p>',
            b'<meta charset="latin1"><p>X</p>',
        )
        self.reject("pdf", b"<article>test</article>")

    def test_size_depth_node_attribute_and_instruction_budgets(self):
        depth = structured.MAX_DEPTH
        self.assertEqual(
            extract(b"<p>" * depth + b"X" + b"</p>" * depth, "xml").regions[0].raw, "X"
        )
        attrs = b" ".join(f'a{i}="ok"'.encode() for i in range(structured.MAX_ATTRIBUTES + 1))
        spaces = b" ".join(
            f'xmlns:a{i}="urn:{i}"'.encode() for i in range(structured.MAX_ATTRIBUTES + 1)
        )
        self.reject(
            "xml",
            b"<doc>" + b"x" * structured.MAX_BYTES + b"</doc>",
            b"<p>" * (depth + 1) + b"X" + b"</p>" * (depth + 1),
            b"<document>X" + b"<p/>" * structured.MAX_NODES + b"</document>",
            b"<p " + attrs + b">X</p>",
            b"<p " + spaces + b">X</p>",
            b'<p a="' + b"x" * 2049 + b'">X</p>',
            b"<?meta data?>" * (structured.MAX_INSTRUCTIONS + 1) + b"<p>X</p>",
            b"<?meta " + b"x" * 2049 + b"?><p>X</p>",
            b"<p>" + b"x" * (structured.MAX_REGION + 1) + b"</p>",
        )
        self.reject(
            "html", b"<p " + attrs + b">X</p>", b"<p>" * (depth + 1) + b"X" + b"</p>" * (depth + 1)
        )

    def test_output_budget_fails_closed(self):
        with patch.object(structured, "_MAX_OUTPUT", 300):
            self.reject("xml", b"<article><p>One</p><p>Two</p><p>Three</p></article>")
