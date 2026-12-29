import unittest
from importlib.util import find_spec
from unittest.mock import patch

from quant_solution.acquisition.adapters import providers, transport
from quant_solution.acquisition.pipeline import Catalogue

TITLE = "Seasonal yields of imaginary clockwork orchards"
DOI = "10.99999/orchard"
OA = {
    "id": "W1",
    "title": TITLE,
    "doi": "https://doi.org/10.99999/ORCHARD",
    "publication_year": 2020,
    "type": "article",
    "authorships": [{"author": {"display_name": "Sam Quill"}}],
    "primary_location": {"source": {"display_name": "Invented Orchard Reports"}},
}
CR = {
    "message": {
        "items": [
            {
                "DOI": DOI,
                "title": [TITLE],
                "type": "journal-article",
                "issued": {"date-parts": [[2021]]},
            }
        ]
    }
}


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.catalogue = Catalogue()

    def load(self, *rows):
        self.catalogue.ingest("openalex", "orchard", {"results": list(rows)})

    def test_replay_and_conflict(self):
        self.load(OA)
        self.load(OA)
        self.catalogue.ingest("crossref", "fruit", CR)
        (group,) = self.catalogue.groups()
        self.assertEqual([r.year for r in group], ["2020", "2021"])
        self.assertEqual(self.catalogue.queries[("crossref", DOI)], {"fruit"})

    def test_no_title_merge(self):
        self.load(
            OA,
            dict(OA, id="W2", doi=None, type="preprint"),
            dict(OA, id="W3", doi=DOI + "-erratum", title="Erratum: " + TITLE),
            dict(OA, id="W4", doi="bad", title=TITLE + "s"),
        )
        self.assertEqual(len(self.catalogue.groups()), 4)

    def test_bad_page_atomic(self):
        with self.assertRaises(ValueError):
            self.load(OA, dict(OA, id=""))
        self.assertFalse(self.catalogue.records)

    @patch.object(transport, "HTTPSConnection")
    def test_offline(self, connection):
        with self.assertRaises(PermissionError):
            providers.search("openalex", "test")
        connection.assert_not_called()

    @patch.object(transport, "HTTPSConnection")
    def test_transport(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = None
        response.read1.side_effect = [b'{"results":[]}', b""]
        self.assertEqual(providers.search("openalex", "a & b", online=True), {"results": []})
        self.assertIn("search=a+%26+b", connection.return_value.request.call_args.args[1])
        response.status = 302
        with self.assertRaises(OSError):
            providers.search("crossref", "test", online=True)
        self.assertEqual(connection.return_value.request.call_count, 2)
        response.status = 200
        response.getheader.side_effect = lambda k: (
            str(providers.LIMIT + 1) if k == "Content-Length" else None
        )
        with self.assertRaises(ValueError):
            providers.search("crossref", "test", online=True)

    @unittest.skipUnless(find_spec("bib_dedupe"), "optional matching extra")
    @patch("socket.socket.connect", side_effect=AssertionError("unexpected network"))
    def test_review_only(self, connect):
        self.load(
            dict(OA, doi=None),
            dict(OA, id="W2", doi=None),
            dict(OA, id="W3", type="preprint", doi=None),
        )
        links = list(self.catalogue.suggestions())
        self.assertEqual(len(links), 1)
        self.assertEqual(set(links[0]), {("openalex", "W1"), ("openalex", "W2")})
        self.assertEqual(len(self.catalogue.groups()), 3)
        connect.assert_not_called()

    def test_checkpoint_replay(self):
        from tempfile import TemporaryDirectory

        self.load(OA)
        with TemporaryDirectory() as root:
            restored = Catalogue.restore(self.catalogue.checkpoint(root))
            restored.ingest("openalex", "second", {"results": [OA]})
            self.assertEqual(restored.records, self.catalogue.records)
            self.assertEqual(restored.queries[("openalex", "W1")], {"orchard", "second"})
