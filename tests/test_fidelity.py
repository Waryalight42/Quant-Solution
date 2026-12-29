"""Extraction tests with independent role labels and explicit refusal paths."""

import json
import os
import unittest
from dataclasses import asdict
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.base import Extraction, Refused, Region
from quant_solution.documents.detection import detect
from quant_solution.documents.engines import from_wire
from quant_solution.documents.library import Library, component_scope, local_file, scope
from quant_solution.documents.structured import extract
from quant_solution.project import Project
from quant_solution.research.formula_fidelity import labels, paper, score


class DetectorTests(unittest.TestCase):
    def test_line_spans_and_types(self):
        content = "Caption\r\nr = —0.04\n5% = 0.05\nordinary words"
        rows = detect(Region(content, "demo"))
        self.assertEqual([r.raw for r in rows], ["r = —0.04", "5% = 0.05"])
        for item in rows:
            self.assertEqual(content[item.start : item.end], item.raw)
        for role in ("tex", "mathml", "formula"):
            self.assertEqual(len(detect(Region("x_{1}", "label", role))), 1)
        self.assertFalse(detect(Region("x = y", "blocked", component="reference-1.table-1")))
        self.assertFalse(detect(Region("x = y", "deferred", warnings=("quarantine",))))

    def test_detached_bibliography_and_linked_corrections(self):
        result = extract(
            b"""<article><citation>alpha</citation><element-citation>beta</element-citation>
        <mixed-citation>gamma</mixed-citation><ref-list><article-title>delta</article-title></ref-list>
        <supplementary-material><fn-group>Note</fn-group></supplementary-material>
        <license>foo/bar</license><tex-math>x_{i}</tex-math></article>""",
            "jats",
        )
        self.assertTrue(all(r.component for r in result.regions[:5]))
        self.assertIn("quarantine", result.regions[3].warnings)
        self.assertIn("supplement-", result.regions[4].component)
        self.assertIn(".unknown-", result.regions[4].component)
        self.assertEqual([m.raw for r in result.regions for m in detect(r)], ["x_{i}"])
        html = extract(
            b'<html><body><p>before<span role="doc-bibliography">note</span>after</p></body></html>',
            "html",
        )
        self.assertEqual([x.raw for x in html.regions if not x.component], ["before", "after"])

    def test_position_matching_does_not_reuse_one_target(self):
        first = labels()[0]
        wrong = Region("v = 13", "a", page=1, box=first.box, units="pt")
        exact = Region(first.text, "b", page=1, box=first.box, units="pt")
        other = Region(first.text, "c", page=2, box=first.box, units="pt")
        scorecard = score((wrong, exact, other))
        self.assertEqual(scorecard["detected"], 1)
        self.assertEqual(scorecard["exact"], 0)
        self.assertEqual(scorecard["false_alarms"], 1)
        self.assertEqual(scorecard["failures"][0]["label"], "fraction")

    def test_untrusted_worker_output(self):
        good = json.loads(json.dumps(asdict(Extraction("demo", "1", (Region("text", "anchor"),)))))
        self.assertEqual(from_wire(good).regions[0].raw, "text")
        cases: tuple[dict[str, object], ...] = (
            {"raw": []},
            {"confidence": True},
            {"locator": None},
            {"kind": []},
            {"box": [1, 2, 3, 4], "page": 0},
            {"warnings": "x"},
        )
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(Refused):
                from_wire({**good, "regions": [{**good["regions"][0], **fields}]})
        for regions in ([None], good["regions"] * 2):
            with self.assertRaises(Refused):
                from_wire({**good, "regions": regions})

    def test_reject_share_and_stream_before_access(self):
        for name in (
            "//example.invalid/share/test",
            r"\/example.invalid/share",
            r"/\host/share",
            "file.txt:extra",
        ):
            with self.subTest(name=name), self.assertRaises(Refused):
                local_file(name)


class BindingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lib = Library(Project(directory.name, create=True))
        self.grant(scope("seed"))

    def grant(self, name, actions=(Action.STORE, Action.EXTRACT)):
        for action in actions:
            self.lib.permissions.decide(
                name, action, Decision.ALLOW, reason="Test only", evidence="Original"
            )

    def test_revocation_keeps_unrelated_siblings_and_blocks_stale_history(self):
        doc = self.lib.ingest("seed", b"<article><p>title</p><fig>figure</fig></article>", "jats")
        name = component_scope(doc.id, "figure-1")
        self.grant(name)
        original = self.lib.extract(doc.id)
        self.lib.permissions.decide(
            name, Action.STORE, Decision.REVOKE, reason="review", evidence="updated"
        )
        self.assertEqual([r.region.raw for r in self.lib.observations(original.id)], ["title"])
        self.grant(scope("seed"), (Action.EXTRACT,))
        self.assertEqual(self.lib.runs("seed"), [])
        self.grant(scope("seed"))
        current = self.lib.ingest("seed", b"new", "text")
        self.assertEqual(self.lib.history("seed"), [current])

    def test_ancestors_and_permitted_members(self):
        doc = self.lib.ingest(
            "seed",
            b"<article><table><tr><td><math><mi>x</mi></math></td></tr></table></article>",
            "jats",
        )
        result = self.lib.extract(doc.id)
        self.assertEqual(result.pending, ("table-1", "table-1.formula-1"))
        self.assertEqual(self.lib.observations(result.id), [])
        for part in result.pending:
            self.grant(component_scope(doc.id, part))
        after = self.lib.extract(doc.id)
        self.assertFalse(after.pending)
        self.assertTrue(self.lib.observations(after.id))

    def test_tampered_snapshot_refuses_reuse(self):
        doc = self.lib.ingest("seed", b"apple\nbrass", "text")
        result = self.lib.extract(doc.id)
        with self.lib.project.db(write=True) as db:
            db.execute("UPDATE runs SET version='other'")
        with self.assertRaises(Refused):
            self.lib.records(result.id)
        with self.assertRaises(Refused):
            self.lib.runs("seed")
        with self.lib.project.db(write=True) as db:
            db.execute("UPDATE runs SET version='1'")
            db.execute("DELETE FROM regions WHERE ordinal=1")
        with self.assertRaises(Refused):
            self.lib.extract(doc.id)

    def test_worker_sanitizes_setup_errors(self):
        from quant_solution.infrastructure.isolated import WorkerError, run

        for target in (
            "quant_solution.infrastructure.isolated.TemporaryDirectory",
            "pathlib.Path.write_bytes",
        ):
            with (
                patch(target, side_effect=OSError("sensitive path")),
                self.assertRaisesRegex(WorkerError, "^unavailable$"),
            ):
                run("extract", {}, b"source", language_data=b"model")

    def test_language_data_bound_to_snapshot(self):
        trained = self.lib.project.root / "eng.traineddata"
        trained.write_bytes(b"first")
        doc = self.lib.ingest("seed", b"example", "text")

        def mock(operation, settings, data, *, language_data, timeout):
            trained.write_bytes(b"second")
            self.assertEqual(language_data, b"first")
            self.assertNotIn("tessdata", settings)
            return json.loads(
                json.dumps(asdict(Extraction("demo", "1", (Region("text", "anchor"),))))
            )

        with patch("quant_solution.documents.library.run", side_effect=mock):
            result = self.lib.extract(
                doc.id, engine="tesserocr", tessdata=trained.parent, segmentation="line"
            )
            self.assertEqual(
                json.loads(self.lib.observations(result.id)[0].config)["segmentation"], "line"
            )
        with self.assertRaises(ValueError):
            self.lib.extract(doc.id, segmentation="block")

    @unittest.skipUnless(
        all(find_spec(pkg) for pkg in ("pypdf", "pdfplumber", "reportlab")),
        "Layout and fixture extras required",
    )
    def test_irregular_grid_preserves_surrounding_text(self):
        from io import BytesIO

        from reportlab.pdfgen.canvas import Canvas

        buf = BytesIO()
        page = Canvas(buf, pagesize=(300, 250), invariant=1)
        for x, y in [(20, 170), (120, 170), (20, 120)]:
            page.rect(x, y, 100, 50)
        for x, y, s in [(34, 190, "A"), (135, 190, "B"), (34, 140, "C"), (135, 140, "NOTE")]:
            page.drawString(x, y, s)
        page.save()
        doc = self.lib.ingest("seed", buf.getvalue(), "pdf")
        rows = self.lib.observations(self.lib.extract(doc.id, engine="pdfplumber").id)
        self.assertCountEqual(" ".join(r.region.raw for r in rows).split(), ["A", "B", "C", "NOTE"])

    @unittest.skipUnless(
        all(find_spec(pkg) for pkg in ("pypdf", "pdfplumber", "reportlab")),
        "Layout and fixture extras required",
    )
    def test_public_pdf_in_worker(self):
        raw = paper()
        self.assertEqual(raw, paper())
        doc = self.lib.ingest("seed", raw, "pdf")
        rows = self.lib.observations(self.lib.extract(doc.id).id)
        report = score(tuple(row.region for row in rows))
        self.assertEqual(report["detected"], 14)
        self.assertEqual(report["exact"], 14)
        self.assertEqual(report["false_alarms"], 0)
        self.assertTrue(any(r.region.kind == "table" and "-100" in r.region.raw for r in rows))

    @unittest.skipUnless(
        os.getenv("QS_TEST_TESSDATA")
        and all(find_spec(pkg) for pkg in ("pypdf", "pypdfium2", "tesserocr", "reportlab", "PIL")),
        "explicit English OCR test directory and optional packages required",
    )
    def test_real_pdf_ocr_in_worker(self):
        doc = self.lib.ingest("seed", paper(), "pdf")
        result = self.lib.extract(
            doc.id, page=1, engine="tesserocr", tessdata=Path(os.environ["QS_TEST_TESSDATA"])
        )
        rows = self.lib.observations(result.id)
        self.assertTrue(rows)
        self.assertIn("language_digest", json.loads(rows[0].config))
        self.assertTrue(all(item.status == "unreviewed" for item in rows))
        self.assertTrue(all(item.region.confidence is not None for item in rows))
