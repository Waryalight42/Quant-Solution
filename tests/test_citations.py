"""Offline citation-interchange checks using only invented records."""

import io
import json
import logging
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from importlib.util import find_spec
from unittest.mock import patch

from quant_solution.acquisition.adapters.metadata import normalize
from quant_solution.acquisition.contracts import Location, Record
from quant_solution.acquisition.pipeline import Catalogue
from quant_solution.documents.base import Refused, Unavailable
from quant_solution.documents.citations import dump_csl, dump_ris, extract

DOI = "10.99999/brass"
TITLE = "Clockwork orchards of Sylvérie"
AUTHORS = ("Lune Quill", "The Orchard Guild")
ITEM = {
    "id": "unused-cite-key",
    "type": "article-journal",
    "DOI": DOI,
    "issued": {"date-parts": [[2024, 2, 29]]},
    "title": TITLE,
    "container-title": "The Brass Ledger",
    "author": [{"given": "Lune", "family": "Quill"}, {"literal": AUTHORS[1]}],
    "note": "unused-note",
    "URL": "https://example.invalid/?unused-location",
}
RECORD = Record(
    "offline",
    "unused-identifier",
    TITLE,
    DOI,
    "2024",
    AUTHORS[0],
    "article-journal",
    "The Brass Ledger",
    authors=AUTHORS,
    locations=(Location("https://example.invalid/unused-link"),),
)
BIB = """@article{unused-cite-key,
  title = {Clockwork orchards of Sylvérie},
  author = {Lune Quill and The Orchard Guild},
  year = 2024,
  journal = "The Brass Ledger",
  doi = {10.99999/brass},
  note = {unused-note},
}
"""
RIS = """TY  - JOUR
TI  - Clockwork orchards of Sylvérie
AU  - Lune Quill
AU  - The Orchard Guild
PY  - 2024
JO  - The Brass Ledger
DO  - 10.99999/brass
L1  - unused-file
N1  - unused-note
ER  -
"""
HAS_RIS = find_spec("rispy") is not None
HAS_BIB = find_spec("bibtexparser") is not None


class CitationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch("socket.socket.connect", side_effect=AssertionError("Offline only"))
        )

    def check_projection(self, data, kind, locator):
        result = extract(data, kind)
        self.assertNotIn("unused-", repr(asdict(result)))
        self.assertEqual(len(result.records), 1)
        self.assertEqual(len(result.regions), 1)
        region = result.regions[0]
        self.assertEqual(region.kind, "citation")
        self.assertEqual(region.locator, locator)
        self.assertIn(TITLE, region.raw)
        row = result.records[0]
        self.assertEqual(row.provider, "local-" + kind)
        self.assertEqual(normalize(row), row)
        self.assertEqual(
            row,
            replace(RECORD, provider=row.provider, identifier=row.identifier, locations=()),
        )

    def test_doi_lines_are_independent_observations(self):
        batch = b"\xef\xbb\xbfdoi: 10.99999/BRASS\r\n\r\nhttps://doi.org/10.99999/brass\r\n"
        result = extract(batch, "doi")
        self.assertEqual([r.doi for r in result.records], [DOI, DOI])
        self.assertEqual([r.locator for r in result.regions], ["line:1", "line:3"])
        self.assertEqual(len({r.key for r in result.records}), 2)
        self.assertEqual(result, extract(batch, "doi"))

    def test_refuse_whole_malformed_doi_file(self):
        for suffix in (b"not a doi", b"10.99999/", b"\xff", b"\x00", b"10.99999/x?secret=1"):
            with self.assertRaises(Refused) as caught:
                extract(DOI.encode() + b"\n" + suffix, "doi")
            self.assertNotIn(DOI, str(caught.exception))

    def test_empty_or_over_limit(self):
        for data in (b"", b"\n", b"1" * 2_000_001, b"10.99999/q\n" * 5_001):
            with self.assertRaises(Refused):
                extract(data, "doi")
        with self.assertRaises(Refused):
            extract(b"[]", "other")
        with self.assertRaises(Refused):
            dump_csl([])

    def test_csl_strips_nonbibliographic_fields(self):
        self.check_projection(json.dumps([ITEM]).encode(), "csl", "/0")

    def test_ids_without_doi_are_source_and_position_bound(self):
        first = {"type": "book", "id": 1, "title": "Spinning mills"}
        second = dict(first, id=2)
        both = json.dumps([first, second]).encode()
        rows = extract(both, "csl").records
        self.assertNotEqual(rows[0].identifier, rows[1].identifier)
        self.assertNotEqual(rows[0].identifier, extract(both + b"\n", "csl").records[0].identifier)
        self.assertEqual(rows, extract(both, "csl").records)

    def test_bad_csl_entries_abort_the_batch(self):
        for change in (
            {"issued": {"date-parts": [[2023, 2, 29]]}},
            {"issued": {"date-parts": [[2024], [2025]]}},
            {"issued": {"date-parts": [[True]]}},
            {"author": [{"given": "No family"}]},
            {"author": [{"literal": "Ambiguous", "family": "Name"}]},
            {"author": "Name"},
            {"type": "other"},
            {"DOI": "bad"},
            {"doi": "10.99999/conflict"},
            {"id": True},
            {"title": None},
            {"title": "secret\nER  -"},
            {"title": "a" * 65_537},
        ):
            with self.assertRaises(Refused) as caught:
                extract(json.dumps([ITEM, {**ITEM, "id": "second", **change}]).encode(), "csl")
            self.assertNotIn("secret", str(caught.exception))

    def test_bad_csl_structure_and_duplicates(self):
        for data in (
            b"{}",
            b"[]",
            b"[{}]",
            b'[{"id":1,"type":"book"}]',
            b'[{"id":1,"type":"book","title":"a","title":"b"}]',
            b'[{"id":1,"type":"book","title":"a","weight":NaN}]',
            json.dumps([ITEM, ITEM]).encode(),
            json.dumps([ITEM, 1]).encode(),
        ):
            with self.assertRaises(Refused):
                extract(data, "csl")

    def test_csl_round_trip(self):
        payload = dump_csl([RECORD])
        self.assertNotIn(b"unused-", payload)
        self.assertEqual(json.loads(payload)[0]["id"], "item-1")
        self.check_projection(payload, "csl", "/0")
        self.assertEqual(dump_csl(extract(payload, "csl").records), payload)

    def test_doi_only_roundtrip_catalogue_identity(self):
        catalogue = Catalogue()
        catalogue.add(RECORD, "test")
        batch = extract(DOI.encode(), "doi")
        batches = [batch, extract(dump_csl(batch.records), "csl")]
        if HAS_RIS:
            batches.append(extract(dump_ris(batch.records), "ris"))
        for result in batches:
            (record,) = result.records
            self.assertEqual((record.doi, record.kind), (DOI, ""))
            catalogue.add(record, "test")
            catalogue.add(record, "test")
        (version,) = catalogue.versions()
        self.assertEqual(len(version.records), len(batches) + 1)

    def test_byte_limits_on_exports(self):
        large = replace(RECORD, title="X" * 64_000)
        with self.assertRaises(Refused):
            dump_csl([large] * 32)
        if HAS_RIS:
            with self.assertRaises(Refused):
                dump_ris([large] * 32)

    @unittest.skipUnless(HAS_BIB and HAS_RIS, "optional bibliography extra")
    def test_cross_format_transfer(self):
        bib = extract(BIB.encode(), "bibtex")
        ris = extract(dump_ris(bib.records), "ris")
        csl = extract(dump_csl(ris.records), "csl")
        self.assertEqual(dump_csl(bib.records), dump_csl(csl.records))
        self.assertEqual(dump_ris(csl.records), dump_ris(bib.records))
        for output in (dump_csl(csl.records), dump_ris(ris.records)):
            self.assertNotIn(b"unused-", output)
            self.assertNotIn(bib.records[0].identifier.encode(), output)

    def test_export_rejects_injection_and_invalid_values(self):
        for change in (
            {"title": "\nTY  - GEN"},
            {"author": "A", "authors": ("A", "B\rER  -")},
            {"journal": "Line\u2028separator"},
            {"title": "file:///discarded"},
            {"title": "https://example.invalid/unused-location"},
            {"doi": "bad"},
            {"author": "inconsistent"},
            {"retracted": True},
            {"kind": "unknown"},
            {"year": "0"},
        ):
            row = replace(RECORD, **change)
            with self.assertRaises(Refused):
                dump_csl([RECORD, row])
            if HAS_RIS:
                with self.assertRaises(Refused):
                    dump_ris([RECORD, row])

    def test_optional_integrations_fail_closed(self):
        with patch.dict("sys.modules", {"rispy": None, "bibtexparser": None}):
            for kind in ("ris", "bibtex"):
                with self.assertRaises(Unavailable):
                    extract(b"title", kind)
            with self.assertRaises(Unavailable):
                dump_ris([RECORD])
            self.assertEqual(extract(dump_csl([RECORD]), "csl").records[0].doi, DOI)

    @unittest.skipUnless(HAS_RIS, "optional bibliography extra")
    def test_ris_round_trip_and_aliases(self):
        self.check_projection(RIS.encode(), "ris", "lines:1-10")
        aliases = RIS.replace("AU  -", "A1  -").replace("PY  - 2024", "Y1  - 2024/02/29/")
        self.check_projection(aliases.replace("TI  -", "T1  -").encode(), "ris", "lines:1-10")
        for alias in ("2024", "2024/2/29", "2024/02/"):
            data = aliases.replace("Y1  -", f"PY  - {alias}\nY1  -")
            self.assertEqual(extract(data.encode(), "ris").records[0].year, "2024")
        payload = dump_ris([RECORD, RECORD])
        self.assertNotIn(b"unused-", payload)
        self.assertTrue(payload.startswith(b"TY  - JOUR"))
        self.assertEqual(dump_ris(extract(payload, "ris").records), payload)
        self.assertEqual(len(extract(payload, "ris").records), 2)

    @unittest.skipUnless(HAS_RIS, "optional bibliography extra")
    def test_numbered_rispy_input(self):
        import rispy

        entries = [{"type_of_reference": "BOOK", "title": "Orchard"}] * 2
        payload = rispy.dumps(entries).encode()
        self.assertEqual(len(extract(payload, "ris").records), 2)
        with self.assertRaises(Refused):
            extract(payload + b"3.\n", "ris")

    @unittest.skipUnless(HAS_RIS, "optional bibliography extra")
    def test_bad_ris_framing_and_duplicate_fields(self):
        for tail in (
            "TY  - JOUR\nTI  - incomplete",
            "TY  - JOUR\n" + RIS,
            "unparsed",
            "ER  -",
            RIS.replace("ER  -", "ER  - extra"),
            RIS.replace("TI  -", "TI  -extra\nTI  -"),
            RIS.replace("DO  -", "DO  - 10.99999/other\nDO  -"),
            RIS.replace("PY  - 2024", "PY  - 2023/2/29/"),
            RIS.replace("PY  - 2024", "PY  - 2024/////////"),
            RIS.replace("PY  - 2024", "PY  - 2024/03/01/\nY1  - 2024/02/29/"),
            RIS.replace("TI  -", "TI  - A\nTI  -"),
        ):
            with self.assertRaises(Refused):
                extract((RIS + tail).encode(), "ris")

    @unittest.skipUnless(HAS_BIB, "optional bibliography extra")
    def test_bibtex_coauthors_and_locations(self):
        self.check_projection(BIB.encode(), "bibtex", f"chars:0:{len(BIB.rstrip())}")
        second = "@book{clock,title={Spring},author={{Water and Air} and A. Vale}}"
        result = extract((BIB + second).encode(), "bibtex")
        self.assertEqual(result.records[1].authors, ("{Water and Air}", "A. Vale"))
        self.assertEqual(result.regions[1].locator, f"chars:{len(BIB)}:{len(BIB + second)}")

    @unittest.skipUnless(HAS_BIB, "optional bibliography extra")
    def test_bibtex_refuses_partial_and_active_input_silently(self):
        log = logging.getLogger("bibtexparser.splitter")
        before = list(log.filters)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for tail in (
                "@article{bad, title={unfinished}",
                "orphan text",
                BIB,
                "@article{bad, title={A}, TITLE={B}}",
                "@article{bad, title={A}, file={unused-file}}",
                "@preamble{unused}",
                "@string{unused = {Unused}}",
                "@book{x,title=undeclared}",
                r"@article{bad,title={\input{unused}}}",
                "@book{x,title={^^unused}}",
            ):
                with self.assertRaises(Refused) as caught:
                    extract((BIB + tail).encode(), "bibtex")
                self.assertNotIn("unused", str(caught.exception))
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(before, log.filters)
