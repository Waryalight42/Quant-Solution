"""Offline publication identity tests. All bibliographic examples are invented."""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, asdict, replace
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from quant_solution.acquisition.adapters import matching, metadata
from quant_solution.acquisition.contracts import Identifier, Location, Record, Relation
from quant_solution.acquisition.pipeline import Catalogue

DOI = "10.99999/moon-dial"
TITLE = "Harvest cycles of imaginary lunar sundials"
PAPER: dict[str, Any] = {
    "id": "W51",
    "title": TITLE,
    "doi": DOI,
    "publication_year": 2024,
    "authorships": [{"author": {"display_name": "River Copper"}}],
    "type": "article",
    "primary_location": {"source": {"display_name": "Clock Gardens"}},
}
ENTRY: dict[str, Any] = {
    "DOI": DOI,
    "title": [TITLE],
    "type": "journal-article",
    "author": [{"given": "River", "family": "Copper"}],
    "issued": {"date-parts": [[2024, 2, 29]]},
}
IMPORTED = Record("bibtex", "dial", TITLE, DOI, "2024", "River Copper", "article", "Clock Gardens")


def crossref(*items):
    return {"message": {"items": list(items)}}


class MetadataTests(unittest.TestCase):
    def test_doi(self):
        for value in (
            DOI.upper(),
            " DOI: " + DOI,
            "https://DX.DOI.ORG/" + DOI,
            "https://doi.org/" + DOI + "?view=landing",
        ):
            self.assertEqual(metadata.doi(value), DOI)
        for invalid in ("https://doiXorg/" + DOI, "10.123/abc", "10.1234/a b", None):
            self.assertEqual(metadata.doi(invalid), "")
        with self.assertRaises(ValueError):
            metadata.doi(False)
        (record,) = metadata.parse("openalex", {"results": [dict(PAPER, doi="bad")]})
        self.assertEqual(record.doi, "")

    def test_invalid_page_shape(self):
        for provider, page in (
            ("other", {}),
            ("crossref", []),
            ("crossref", {"message": []}),
            ("openalex", {"results": {}}),
            ("openalex", {}),
            ("crossref", crossref(None)),
        ):
            with self.subTest(provider=provider, page=page), self.assertRaises(ValueError):
                list(metadata.parse(provider, page))

    def test_crossref_nested_fields_are_atomic(self):
        malformed: list[dict[str, Any]] = [
            {"title": "not an array"},
            {"title": [TITLE, 123]},
            {"DOI": "bad"},
            {"container-title": "wrong"},
            {"author": {}},
            {"author": [{}, False]},
            {"author": [{"family": []}]},
            {"issued": []},
            {"issued": {}},
            {"issued": {"date-parts": [2024]}},
            {"issued": {"date-parts": [[True]]}},
            {"issued": {"date-parts": [[2023, 2, 29]]}},
            {"link": [{"URL": []}]},
            {"relation": {"is-version-of": {}}},
            {"relation": {"has-version": [False]}},
            {"update-to": [{"DOI": "invalid", "type": "correction"}]},
            {"URL": "file:///examples/dial"},
            {"ISBN": [False]},
        ]
        for fields in malformed:
            with self.subTest(fields=fields):
                cat = Catalogue()
                with self.assertRaises(ValueError):
                    cat.ingest("crossref", "clocks", crossref(ENTRY, {**ENTRY, **fields}))
                self.assertFalse(cat.history())
                self.assertFalse(cat.queries)

    def test_openalex_nested_fields_are_atomic(self):
        malformed: list[dict[str, Any]] = [
            {"id": ""},
            {"id": "https://example.org/W51"},
            {"title": {}},
            {"doi": []},
            {"authorships": "none"},
            {"authorships": [{}, {"author": 3}]},
            {"authorships": [{"author": {"display_name": False}}]},
            {"publication_year": True},
            {"publication_year": "2024"},
            {"is_retracted": 1},
            {"primary_location": []},
            {"primary_location": {"source": False}},
            {"primary_location": {"source": {"display_name": {}}}},
            {"locations": [None]},
            {"locations": [{"pdf_url": "https://reader@example.org/dial"}]},
            {"locations": [{"landing_page_url": 0}]},
            {"ids": {"pmid": 51}},
            {"pull_notice_works": [{"link_type": "retraction", "id": []}]},
        ]
        for fields in malformed:
            with self.subTest(fields=fields):
                cat = Catalogue()
                cat.add(IMPORTED, "original")
                with self.assertRaises(ValueError):
                    cat.ingest("openalex", "clocks", {"results": [PAPER, {**PAPER, **fields}]})
                self.assertEqual([item.record for item in cat.history()], [IMPORTED])

    def test_transient_location_links_are_never_persisted(self):
        cat = Catalogue()
        base = "https://example.org/dial"
        links = [{"URL": base + "?temporary=marker"}, {"URL": base + "#marker"}]
        cat.ingest("crossref", "clocks", crossref(dict(ENTRY, URL=base, link=links)))
        cat.ingest(
            "openalex",
            "time",
            {
                "results": [
                    dict(
                        PAPER,
                        locations=[
                            {"pdf_url": base + "?temporary=marker", "landing_page_url": base}
                        ],
                    )
                ]
            },
        )
        (version,) = cat.versions()
        self.assertEqual(version.locations, (Location(base),))
        self.assertNotIn("marker", repr(cat.history()))
        with self.assertRaises(ValueError):
            cat.add(replace(IMPORTED, identifier="https://reader@example.org/dial"), "user")
        with self.assertRaises(ValueError):
            cat.add(replace(IMPORTED, locations=(Location(base + "?temporary=marker"),)), "user")

    def test_direct_input_validation(self):
        invalid_target: Any = 1
        changes: tuple[dict[str, Any], ...] = (
            {"title": 0},
            {"doi": "bad"},
            {"authors": ["A"]},
            {"year": "future"},
            {"retracted": 1},
            {"relations": (Relation("a", invalid_target),)},
            {"locations": (Location("javascript:alert(1)"),)},
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                Catalogue().add(replace(IMPORTED, **change), "test")
        bad_queries: tuple[Any, ...] = (None, " ", {}, 3)
        for query in bad_queries:
            with self.assertRaises(ValueError):
                Catalogue().add(IMPORTED, query)


class IdentityTests(unittest.TestCase):
    def test_revisions_keep_query_evidence_and_conflicts(self):
        cat = Catalogue()
        first = cat.add(IMPORTED, "tides")
        replay = cat.add(replace(IMPORTED, doi="DOI:" + DOI.upper()), "clocks")
        self.assertEqual(replay.id, first.id)
        self.assertEqual(replay.queries, ("clocks", "tides"))
        with self.assertRaises(FrozenInstanceError):
            first.record.title = "change"  # type: ignore[misc]  # Verify runtime immutability.
        changed = cat.add(replace(IMPORTED, year="2025"), "new")
        self.assertEqual(changed.revision, 2)
        self.assertEqual(cat.conflicts(IMPORTED.key), ("year",))
        self.assertEqual(cat.records[IMPORTED.key].year, "2025")
        restored_value = cat.add(IMPORTED, "back")
        self.assertEqual(restored_value.revision, 3)
        self.assertNotEqual(restored_value.id, first.id)
        self.assertEqual(cat.queries[IMPORTED.key], {"tides", "clocks", "new", "back"})
        self.assertEqual(cat.history(IMPORTED.key), (replay, changed, restored_value))
        self.assertEqual(cat.history(("missing", "item")), ())

    def test_identifier_locations_and_disagreement(self):
        landing = "https://example.org/dial"
        pdf = {"pdf_url": landing + ".pdf", "version": "acceptedVersion", "doi": DOI}
        oa = dict(PAPER, locations=[pdf, pdf], ids={"pmid": "51", "openalex": "W51"})
        cr = dict(
            ENTRY,
            title=[TITLE, "Moon clocks"],
            URL=landing,
            author=[{"name": "Lunar Research Guild"}],
            issued={"date-parts": [[2023]]},
        )
        cat = Catalogue()
        cat.ingest("openalex", "clocks", {"results": [oa]})
        cat.ingest("crossref", "gears", crossref(cr))
        (version,) = cat.versions()
        self.assertEqual(len(version.records), 2)
        self.assertTrue({"year", "author"}.issubset(version.conflicts))
        self.assertEqual(version.records[1].alternate_titles, ("Moon clocks",))
        self.assertIn(Identifier("pmid", "51"), version.identifiers)
        self.assertIn(Identifier("doi", DOI), version.identifiers)
        self.assertEqual(
            version.locations,
            (Location(landing), Location(landing + ".pdf", "pdf", "acceptedVersion", DOI)),
        )
        self.assertEqual(version.observation_ids, tuple(r.id for r in cat.history()))

    def test_preprint_journal_corrective_notices_and_retraction(self):
        cat = Catalogue()
        preprint = {
            "DOI": DOI + "-p",
            "type": "posted-content",
            "subtype": "preprint",
            "relation": {"is-preprint-of": [{"id": DOI, "id-type": "doi"}]},
        }
        cat.ingest("crossref", "sundial", crossref(preprint))
        (dangling,) = cat.relationships()
        self.assertIsNone(dangling.target)
        self.assertEqual(dangling.target_identifier, Identifier("doi", DOI))
        updates = [
            dict(ENTRY, DOI=DOI + "-" + kind, **{"update-to": [{"type": kind, "DOI": DOI}]})
            for kind in ("correction", "erratum", "retraction")
        ]
        cat.ingest("crossref", "sundial", crossref(ENTRY, *updates))
        versions = {v.kind: v for v in cat.versions()}
        self.assertEqual(
            set(versions), {"journal-article", "preprint", "correction", "erratum", "retraction"}
        )
        article = versions["journal-article"]
        self.assertEqual(article.work_id, versions["preprint"].work_id)
        self.assertTrue(article.retracted)
        self.assertFalse(versions["retraction"].retracted)
        self.assertEqual(len(cat.works()), 4)
        self.assertEqual(len(cat.groups()), 5)
        self.assertEqual(len(cat.relationships()), 4)
        for link in cat.relationships():
            self.assertEqual(link.target, article.id)
            self.assertEqual(len(link.observation_ids), 1)

    def test_retracted_target_excluded_from_matching(self):
        cat = Catalogue()
        update = {"DOI": DOI + "-notice", "update-to": [{"DOI": DOI, "type": "retraction"}]}
        cat.ingest("crossref", "clocks", crossref(ENTRY, update))
        cat.add(replace(IMPORTED, doi=""), "clocks")
        with patch.object(matching, "_run") as worker:
            self.assertEqual(list(cat.suggestions()), [])
            worker.assert_not_called()

    def test_notice_and_article_with_same_doi_are_distinct_versions(self):
        cat = Catalogue()
        cat.add(IMPORTED, "a")
        cat.ingest("openalex", "b", {"results": [dict(PAPER, title="Erratum: " + TITLE)]})
        self.assertEqual(len(cat.groups()), 1)
        self.assertEqual({v.kind for v in cat.versions()}, {"erratum", "journal-article"})
        self.assertEqual(len(cat.works()), 2)

    def test_openalex_retraction_and_identifier_resolution(self):
        cat = Catalogue()
        original = dict(
            PAPER,
            is_retracted=True,
            pull_notice_works=[{"link_type": "retraction", "id": "https://openalex.org/W52"}],
        )
        notice = {"id": "W52", "type": "retraction", "title": "Retraction of " + TITLE}
        cat.ingest("openalex", "clocks", {"results": [original, notice]})
        article, notice_version = cat.versions()
        self.assertTrue(article.retracted)
        self.assertFalse(notice_version.retracted)
        self.assertEqual(cat.relationships()[0].target, notice_version.id)

    def test_review_is_reversible_and_scoped_to_current_observations(self):
        cat = Catalogue()
        other = replace(IMPORTED, provider="ris", doi="")
        left, right = IMPORTED.key, other.key
        cat.add(IMPORTED, "one")
        cat.add(other, "two")
        pair = (IMPORTED, other)
        with patch.object(matching, "candidates", return_value=[pair]):
            self.assertEqual(list(cat.suggestions()), [(left, right)])
            cat.decide(right, left, "reject", "Check author")
            self.assertFalse(list(cat.suggestions()))
            cat.decide(left, right, "undo")
            self.assertEqual(list(cat.suggestions()), [(left, right)])
            accepted = cat.decide(left, right, "accept")
            self.assertEqual(cat.decision(right, left), accepted)
            self.assertFalse(list(cat.suggestions()))
        self.assertEqual(len(cat.works()), 1)
        self.assertEqual(len(cat.versions()), 2)
        self.assertEqual(len(cat.groups()), 2)
        cat.add(other, "second query")
        self.assertEqual(cat.decision(left, right), accepted)
        cat.add(replace(other, year="2026"), "updated")
        self.assertIsNone(cat.decision(left, right))
        self.assertEqual(len(cat.works()), 2)
        self.assertEqual(len(cat.decisions), 3)
        for a, b, action in (
            (left, right, "undo"),
            (left, left, "accept"),
            (left, right, "delete"),
            (left, ("ris", "missing"), "reject"),
        ):
            with self.assertRaises(ValueError):
                cat.decide(a, b, action)


class SnapshotTests(unittest.TestCase):
    def test_save_reopen_and_replace(self):
        cat = Catalogue()
        cat.ingest("openalex", "clocks", {"results": [PAPER]})
        cat.ingest("openalex", "gears", {"results": [dict(PAPER, publication_year=2025)]})
        cat.ingest(
            "crossref",
            "tides",
            crossref(
                dict(
                    ENTRY,
                    URL="https://example.org/dial",
                    relation={"is-version-of": [{"id-type": "doi", "id": DOI + "-p"}]},
                )
            ),
        )
        cat.add(
            replace(IMPORTED, doi="", identifiers=(Identifier("arxiv", "2601.00000"),)),
            "user import",
        )
        keys = (IMPORTED.key, ("openalex", PAPER["id"]))
        cat.decide(*keys, "accept", "Same study")
        with TemporaryDirectory() as root:
            path = cat.checkpoint(root)
            restored = Catalogue.restore(str(path))
            self.assertEqual(restored.history(), cat.history())
            self.assertEqual(restored.works(), cat.works())
            self.assertEqual(restored.relationships(), cat.relationships())
            self.assertEqual(restored.decisions, cat.decisions)
            self.assertEqual(restored.queries, cat.queries)
            restored.decide(*keys, "undo")
            restored.checkpoint(root)
            reopened = Catalogue.restore(path)
            self.assertIsNone(reopened.decision(*keys))
            self.assertEqual(reopened.decisions, restored.decisions)
            self.assertEqual(len(reopened.history()), 4)

    def test_old_snapshot_read_only_until_explicit_save(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "metadata" / "catalogue.sqlite"
            path.parent.mkdir()
            legacy = {
                name: value for name, value in asdict(IMPORTED).items() if isinstance(value, str)
            }
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE records (payload TEXT, queries TEXT)")
                db.execute(
                    "INSERT INTO records VALUES (?, ?)",
                    (json.dumps(legacy), json.dumps(["old", "query"])),
                )
            original = path.read_bytes()
            cat = Catalogue.restore(path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(cat.records[IMPORTED.key], IMPORTED)
            cat.add(replace(IMPORTED, year="2026"), "new")
            upgraded = Catalogue.restore(cat.checkpoint(root))
            self.assertEqual(upgraded.history(), cat.history())
            self.assertEqual(upgraded.queries[IMPORTED.key], {"old", "query", "new"})

    def test_rollback_and_unknown_schema_protection(self):
        cat = Catalogue()
        cat.add(IMPORTED, "one")
        with TemporaryDirectory() as root:
            path = cat.checkpoint(root)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TRIGGER stop BEFORE INSERT ON observations BEGIN
                              SELECT RAISE(ABORT, 'simulated interruption'); END""")
            cat.add(replace(IMPORTED, title="New"), "two")
            with self.assertRaises(sqlite3.IntegrityError):
                cat.checkpoint(root)
            self.assertEqual(Catalogue.restore(path).records[IMPORTED.key], IMPORTED)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA user_version=1000")
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                cat.checkpoint(root)
            with self.assertRaises(ValueError):
                Catalogue.restore(path)
            self.assertEqual(path.read_bytes(), before)

    def test_inconsistent_history_is_rejected(self):
        cat = Catalogue()
        cat.add(IMPORTED, "one")
        with TemporaryDirectory() as root:
            path = cat.checkpoint(root)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE observations SET revision=8")
            with self.assertRaises(ValueError):
                Catalogue.restore(path)


class MatchingTests(unittest.TestCase):
    def test_worker_input_and_failure_are_bounded(self):
        rows = [IMPORTED, replace(IMPORTED, identifier="clock", doi="")]
        with patch.dict(os.environ, {"QA_MARKER": "do-not-inherit"}):
            with patch.object(
                subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, stdout=b"[[0, 1]]"),
            ) as run:
                self.assertEqual(list(matching.candidates(rows)), [tuple(rows)])
                args, kwargs = run.call_args
                self.assertNotIn(TITLE, str(args))
                self.assertNotIn("QA_MARKER", kwargs["env"])
                self.assertNotIn("provider", kwargs["input"].decode())
                self.assertGreater(kwargs["timeout"], 0)
            with (
                patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired([], 1)),
                self.assertRaises(TimeoutError),
            ):
                list(matching.candidates(rows))
            with patch.object(subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    list(matching.candidates(rows * matching.MAX_RECORDS))
                run.assert_not_called()

    @unittest.skipUnless(find_spec("bib_dedupe"), "optional matching extra")
    def test_real_matching_is_quiet_and_isolated(self):
        cat = Catalogue()
        cat.ingest(
            "openalex",
            "clocks",
            {
                "results": [
                    dict(PAPER, doi=None),
                    dict(PAPER, id="W52", doi=None),
                    dict(PAPER, id="W53", type="preprint", doi=None),
                    dict(PAPER, id="W54", title="Correction: " + TITLE, doi=None),
                ]
            },
        )
        modules = {name for name in sys.modules if name.startswith(("pandas", "bib_dedupe"))}
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            links = list(cat.suggestions())
        self.assertEqual(links, [(("openalex", "W51"), ("openalex", "W52"))])
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(
            modules, {name for name in sys.modules if name.startswith(("pandas", "bib_dedupe"))}
        )
        self.assertEqual(len(cat.groups()), 4)
