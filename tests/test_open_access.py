"""Synthetic archived response shapes only. No API clients or externally obtained rows."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from quant_solution.acquisition import queries
from quant_solution.acquisition.adapters import transport
from quant_solution.acquisition.adapters.open_access import (
    RequestSpec,
    plan_europepmc,
    plan_unpaywall,
    replay,
)
from quant_solution.acquisition.contracts import Identifier, Location, MetadataError
from quant_solution.acquisition.jobs import decode_page
from quant_solution.acquisition.permissions import Action, Permissions
from quant_solution.acquisition.pipeline import Catalogue
from quant_solution.project import Project

DOI = "10.99999/spiral.17"
TITLE = "Coupon spacing in fictional spiral bonds"
QUERY = 'TITLE:"spiral bonds" AND OPEN_ACCESS:Y'
JOURNAL = "Simulated Ledger"
LANDING = "https://publisher.invalid/spiral"
CURSOR = "AoI+xY/z=="
BEST = {
    "host_type": "publisher",
    "is_best": True,
    "version": "publishedVersion",
    "license": "cc-by",
    "url_for_landing_page": LANDING,
    "url_for_pdf": None,
    "url": LANDING,
}
REPOSITORY = {
    "host_type": "repository",
    "is_best": False,
    "version": "acceptedVersion",
    "license": None,
    "url_for_landing_page": "https://archive.invalid/17",
    "url_for_pdf": "https://archive.invalid/17.pdf",
    "url": "https://archive.invalid/17.pdf",
}
UNPAYWALL = {
    "doi": DOI.upper(),
    "title": TITLE,
    "year": 2024,
    "journal_name": JOURNAL,
    "is_oa": True,
    "oa_status": "hybrid",
    "genre": "journal-article",
    "best_oa_location": BEST,
    "oa_locations": [BEST, REPOSITORY],
    "oa_locations_embargoed": [],
}
MED = {
    "source": "MED",
    "id": "990000017",
    "pmid": "990000017",
    "pmcid": "PMC990000017",
    "title": TITLE,
    "doi": DOI,
    "pubYear": "2024",
    "isOpenAccess": "Y",
    "license": "cc by",
    "pubTypeList": {"pubType": ["Journal Article", "Research Article"]},
    "journalInfo": {"journal": {"title": JOURNAL}},
    "authorList": {"author": [{"collectiveName": "Synthetic Bond Consortium"}]},
    "abstractText": "Deliberately omitted from the projection.",
    "fullTextUrlList": {
        "fullTextUrl": [
            {
                "availability": "Open access",
                "availabilityCode": "OA",
                "documentStyle": "pdf",
                "url": "https://library.invalid/17.pdf",
            },
            {
                "availability": "Subscription",
                "availabilityCode": "S",
                "documentStyle": "html",
                "url": "https://library.invalid/17?unstable=omit",
            },
        ]
    },
}
PREPRINT = {
    "source": "PPR",
    "id": "PPR990000017",
    "title": TITLE,
    "doi": DOI,
    "pubYear": "2023",
    "versionNumber": 2,
    "pubTypeList": {"pubType": ["Preprint"]},
    "isOpenAccess": "Y",
}
OTHER = {"source": "AGR", "id": "990000017", "title": TITLE, "pubYear": "2024"}


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode()


def _search(
    *rows: dict, total: int = 3, cursor: str = "*", token: str | None = CURSOR, size: int = 2
) -> dict:
    page = {
        "version": "6.9",
        "hitCount": total,
        "request": {
            "queryString": QUERY,
            "resultType": "core",
            "cursorMark": cursor,
            "pageSize": size,
            "sort": "",
            "synonym": False,
        },
        "resultList": {"result": list(rows)},
    }
    if token is not None:
        page["nextCursorMark"] = token
        page["nextPageUrl"] = "https://untrusted.invalid/must-never-be-used"
    return page


class OpenAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.up = plan_unpaywall(DOI)
        self.ep = plan_europepmc(QUERY, size=2)
        for name in ("socket.socket.connect", "socket.getaddrinfo"):
            blocked = self.enterContext(
                patch(name, side_effect=AssertionError("Unexpected network"))
            )
            self.addCleanup(blocked.assert_not_called)

    def test_request_specs_expose_no_contact_and_reject_live_transport(self) -> None:
        spec = plan_unpaywall("https://doi.org/" + DOI.upper())
        self.assertEqual(spec, self.up)
        self.assertEqual(
            (spec.method, spec.host, spec.path), ("GET", "api.unpaywall.org", "/v2/" + DOI)
        )
        self.assertEqual(spec.required_params, ("email",))
        self.assertNotIn(DOI, repr(spec))
        self.assertEqual(self.ep.host, "www.ebi.ac.uk")
        self.assertEqual(urlsplit(self.ep.path).path, "/europepmc/webservices/rest/search")
        self.assertEqual(
            parse_qs(urlsplit(self.ep.path).query),
            {
                "query": [QUERY],
                "resultType": ["core"],
                "format": ["json"],
                "pageSize": ["2"],
                "cursorMark": ["*"],
            },
        )
        self.assertNotIn("spiral", repr(self.ep))
        for spec in (self.up, self.ep):
            with self.assertRaises(ValueError):
                queries.plan(spec.provider, spec.query)

    def test_unpaywall_retains_rights_per_copy_and_excludes_embargoes(self) -> None:
        payload = _json(
            dict(
                UNPAYWALL,
                oa_locations_embargoed=[
                    {
                        "url": "https://later.invalid/17",
                        "version": "submittedVersion",
                        "license": "implied-oa",
                        "host_type": "repository",
                    },
                ],
            )
        )
        page = replay(self.up, payload, max_bytes=len(payload))
        self.assertEqual(page.api_version, "2")
        self.assertEqual(page.response_sha256, sha256(payload).hexdigest())
        self.assertEqual(page.byte_count, len(payload))
        self.assertIsNone(page.next_request)
        record, evidence = page.records[0], page.evidence[0]
        self.assertEqual(record.key, ("unpaywall", DOI))
        self.assertEqual(evidence.key, record.key)
        self.assertEqual(evidence.oa_status, "hybrid")
        self.assertTrue(evidence.is_open)
        self.assertEqual(evidence.license, "")
        self.assertEqual(
            record.locations,
            (
                Location(LANDING, "landing", "publishedVersion"),
                Location("https://archive.invalid/17", "landing", "acceptedVersion"),
                Location("https://archive.invalid/17.pdf", "pdf", "acceptedVersion"),
            ),
        )
        self.assertEqual(len(evidence.copies), 4)
        self.assertEqual(evidence.copies[0].license, "cc-by")
        self.assertTrue(evidence.copies[0].best)
        self.assertEqual(evidence.copies[2].license, "")
        self.assertTrue(evidence.copies[3].embargoed)
        self.assertNotIn(evidence.copies[3].location, record.locations)
        self.assertEqual(page, replay(self.up, payload))

    def test_missing_and_unstable_locations(self) -> None:
        page = replay(
            self.up,
            _json(
                {
                    "doi": DOI,
                    "is_oa": False,
                    "oa_status": "closed",
                    "best_oa_location": None,
                    "oa_locations": [],
                }
            ),
        )
        self.assertFalse(page.evidence[0].is_open)
        self.assertEqual(page.records[0].locations, ())
        for suffix in ("?stale=1", "#fragment"):
            payload = _json(
                {"doi": DOI, "is_oa": True, "best_oa_location": {"url": LANDING + suffix}}
            )
            result = replay(self.up, payload)
            self.assertEqual(result.records[0].locations, ())
            self.assertEqual(result.evidence[0].copies, ())
            self.assertNotIn(suffix, repr(result))
        fallback = replay(self.up, _json({"doi": DOI, "is_oa": True, "best_oa_location": BEST}))
        self.assertEqual(fallback.records[0].locations[0].url, LANDING)

    def test_europepmc_cursor_identity_and_rights(self) -> None:
        page = replay(self.ep, _json(_search(MED, PREPRINT)))
        self.assertEqual(page.api_version, "6.9")
        self.assertEqual(page.hit_count, 3)
        next_spec = page.next_request
        assert next_spec is not None
        self.assertEqual(next_spec.host, self.ep.host)
        self.assertEqual(next_spec.query, QUERY)
        self.assertEqual(next_spec.cursor, CURSOR)
        self.assertEqual(parse_qs(urlsplit(next_spec.path).query)["cursorMark"], [CURSOR])
        self.assertNotIn(CURSOR, repr(next_spec))
        self.assertNotIn("untrusted", next_spec.path)
        self.assertNotIn("Deliberately omitted", repr(page))
        self.assertNotIn("unstable", repr(page))
        article, preprint = page.records
        self.assertEqual(
            article.identifiers,
            (Identifier("pmid", "990000017"), Identifier("pmcid", "PMC990000017")),
        )
        self.assertEqual(article.author, "Synthetic Bond Consortium")
        self.assertEqual(article.journal, JOURNAL)
        self.assertEqual(article.kind, "journal-article")
        self.assertEqual(preprint.kind, "preprint")
        self.assertEqual(page.evidence[1].version_number, "2")
        self.assertEqual(page.evidence[0].license, "cc by")
        (copy,) = page.evidence[0].copies
        self.assertEqual(copy.location, article.locations[0])
        self.assertEqual(copy.availability_code, "OA")
        self.assertEqual(copy.license, "")
        final = replay(next_spec, _json(_search(OTHER, cursor=CURSOR, token=None)))
        self.assertIsNone(final.next_request)
        self.assertNotEqual(final.records[0].key, article.key)
        self.assertEqual(final.records[0].doi, "")
        self.assertIsNone(final.evidence[0].is_open)

    def test_empty_and_complete_result_sets(self) -> None:
        empty = replay(self.ep, _json(_search(total=0, token="*")))
        self.assertEqual(empty.records, ())
        self.assertIsNone(empty.next_request)
        full = replay(self.ep, _json(_search(MED, OTHER, total=2)))
        self.assertIsNone(full.next_request)
        partial = replay(self.ep, _json(_search(MED, total=2)))
        self.assertIsNotNone(partial.next_request)

    def test_retraction_is_not_a_retraction_notice(self) -> None:
        article = dict(MED, pubTypeList={"pubType": ["Journal Article", "Retracted Publication"]})
        notice = dict(OTHER, pubTypeList={"pubType": ["Retraction of Publication"]})
        first, second = replay(self.ep, _json(_search(article, notice, total=2))).records
        self.assertTrue(first.retracted)
        self.assertFalse(second.retracted)
        self.assertEqual((first.kind, second.kind), ("journal-article", "retraction"))

    def test_no_access_claim_grants_permission(self) -> None:
        project = Mock(spec=Project)
        with closing(sqlite3.connect(":memory:")) as db:
            project.schema.side_effect = lambda *ddl: db.executescript(";".join(ddl))
            Permissions(project)
            for page in (
                replay(self.up, _json(UNPAYWALL)),
                replay(self.ep, _json(_search(MED, total=1))),
            ):
                for link in page.records[0].locations:
                    with self.assertRaises(PermissionError):
                        Permissions.require(db, link.url, Action.DOWNLOAD)
            self.assertEqual(db.execute("SELECT count(*) FROM permission").fetchone()[0], 0)

    def test_compare_existing_and_extended_catalogue(self) -> None:
        catalogue = Catalogue()
        catalogue.ingest(
            "openalex",
            QUERY,
            {
                "results": [
                    {
                        "id": "W990000017",
                        "title": TITLE,
                        "doi": "https://doi.org/" + DOI.upper(),
                        "publication_year": 2024,
                        "type": "article",
                        "primary_location": {
                            "landing_page_url": LANDING,
                            "version": "publishedVersion",
                            "source": {"display_name": JOURNAL},
                        },
                    }
                ]
            },
        )
        catalogue.ingest(
            "crossref",
            QUERY,
            {
                "message": {
                    "items": [
                        {
                            "DOI": DOI,
                            "title": [TITLE],
                            "type": "journal-article",
                            "issued": {"date-parts": [[2024]]},
                            "container-title": [JOURNAL],
                        }
                    ]
                }
            },
        )

        def counts() -> tuple[int, ...]:
            return (
                len(catalogue.history()),
                len(catalogue.groups()),
                len(catalogue.versions()),
                sum(len(v.locations) for v in catalogue.versions()),
                sum(len(v.records) for v in catalogue.versions() if v.kind == "journal-article"),
            )

        self.assertEqual(counts(), (2, 1, 1, 1, 2))
        page = replay(self.ep, _json(_search(MED, PREPRINT)))
        assert page.next_request is not None
        end = replay(page.next_request, _json(_search(OTHER, cursor=CURSOR, token=None)))
        additions = (replay(self.up, _json(UNPAYWALL)), page, end)
        for _ in range(2):
            for batch in additions:
                for record in batch.records:
                    catalogue.add(record, QUERY)
            self.assertEqual(counts(), (6, 2, 3, 4, 4))
        journal = next(v for v in catalogue.versions() if v.kind == "journal-article")
        self.assertEqual(
            {r.provider for r in journal.records},
            {"unpaywall", "europepmc", "openalex", "crossref"},
        )
        self.assertEqual({r.doi for r in journal.records}, {DOI})
        self.assertEqual({r.year for r in journal.records}, {"2024"})
        self.assertEqual(journal.conflicts, ())
        self.assertEqual(sorted(len(g) for g in catalogue.groups()), [1, 5])
        self.assertEqual(
            {v.kind for v in catalogue.versions()}, {"journal-article", "preprint", "unknown"}
        )

    def test_replay_keeps_licensing_separate_from_bibliographic_revisions(self) -> None:
        updated: dict = deepcopy(UNPAYWALL)
        updated["best_oa_location"]["license"] = "cc-by-nc"
        first, second = (replay(self.up, _json(value)) for value in (UNPAYWALL, updated))
        self.assertEqual(first.records, second.records)
        self.assertNotEqual(first.evidence, second.evidence)
        self.assertNotEqual(first.response_sha256, second.response_sha256)
        catalogue = Catalogue()
        for page in first, second:
            catalogue.add(page.records[0], QUERY)
        self.assertEqual(len(catalogue.history()), 1)
        changed = replay(self.up, _json(dict(UNPAYWALL, year=2025)))
        catalogue.add(changed.records[0], QUERY)
        self.assertEqual(catalogue.conflicts(first.records[0].key), ("year",))

    def test_cross_provider_validation_matrix(self) -> None:
        pages = {
            "openalex": {
                "results": [
                    {
                        "id": "W990000017",
                        "title": TITLE,
                        "publication_year": 2024,
                        "primary_location": {"landing_page_url": LANDING},
                    }
                ]
            },
            "crossref": {
                "message": {
                    "items": [
                        {
                            "DOI": DOI,
                            "title": [TITLE],
                            "issued": {"date-parts": [[2024]]},
                            "URL": LANDING,
                        }
                    ]
                }
            },
            "unpaywall": UNPAYWALL,
            "europepmc": _search(MED, total=1, token=None),
        }
        plans = {"unpaywall": self.up, "europepmc": self.ep}

        def check(provider: str, payload: bytes) -> None:
            if provider in plans:
                replay(plans[provider], payload)
            else:
                Catalogue().ingest(provider, QUERY, decode_page(payload))

        for provider, page in pages.items():
            body = _json(page)
            check(provider, body)
            malformed = {
                "non-text title": body.replace(_json(TITLE), b"7"),
                "impossible year": body.replace(b"2024", b"10001"),
                "URL userinfo": body.replace(b"https://", b"https://@"),
                "duplicate key": b'{"duplicate":0,"duplicate":1,' + body[1:],
            }
            for problem, variant in malformed.items():
                self.assertNotEqual(body, variant)
                with (
                    self.subTest(provider=provider, problem=problem),
                    self.assertRaises(ValueError),
                ):
                    check(provider, variant)

    def test_bad_request_or_body(self) -> None:
        for value in ("", "10.1/short", DOI + "/../x", DOI + "?skip", DOI + "#fragment"):
            with self.assertRaises(ValueError):
                plan_unpaywall(value)
        for size in (0, -1, True, 101):
            with self.assertRaises(ValueError):
                plan_europepmc(QUERY, size=size)
        for query in ("", "a\nb", "https://example.invalid", "@" + QUERY, "x" * 1501):
            with self.assertRaises(ValueError):
                plan_europepmc(query)
        with self.assertRaises(ValueError):
            RequestSpec("europepmc", QUERY, 2, "manual")
        with self.assertRaises(ValueError):
            RequestSpec("other", QUERY, 2, "*")
        for limit in (0, True, transport.LIMIT + 1, len(_json(UNPAYWALL)) - 1):
            with self.assertRaises(MetadataError):
                replay(self.up, _json(UNPAYWALL), max_bytes=limit)
        with self.assertRaises(MetadataError):
            replay(self.ep, b" " * (transport.LIMIT + 1))
        for invalid in (
            b"\xff",
            b"[1]",
            b'{"a": 1, "a": 2}',
            b'{"x":Infinity}',
            b'{"x":1e400}',
            rb'{"x":"\udfff"}',
            b"{" + b'"x":[' * 1200,
        ):
            with self.assertRaisesRegex(MetadataError, "UTF-8 JSON"):
                replay(self.up, invalid)

    def test_unpaywall_failure_cases(self) -> None:
        changes: dict
        for changes in (
            {"doi": DOI + ".other"},
            {"doi": None},
            {"year": True},
            {"title": ["wrong"]},
            {"is_oa": "Y"},
            {"is_oa": False},
            {"oa_locations": None},
            {"oa_locations": [42]},
            {"oa_status": []},
            {"oa_status": "closed"},
            {"year": "2024"},
            {"best_oa_location": None},
            {"best_oa_location": dict(BEST, is_best=False)},
            {"oa_locations": [{"url": "file:///not-allowed"}]},
            {"oa_locations": [{"url": "https://@archive.invalid/a?unstable=1"}]},
            {"oa_locations_embargoed": [BEST]},
            {"oa_locations": [{"license": "cc-by"}]},
            {"best_oa_location": dict(BEST, license=123)},
            {"error": True},
        ):
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValueError):
                replay(self.up, _json(dict(UNPAYWALL, **changes)))

    def test_malformed_europepmc_page_has_no_partial_projection(self) -> None:
        catalogue = Catalogue()
        changes: dict
        for changes in (
            {"source": None},
            {"id": "not-numeric"},
            {"pmid": "1"},
            {"pmcid": "17"},
            {"doi": "invalid"},
            {"pubYear": 20000},
            {"isOpenAccess": True},
            {"authorList": {"author": "name"}},
            {"journalInfo": []},
            {"versionNumber": False},
            {"pubTypeList": {"pubType": [None]}},
            {"fullTextUrlList": {"fullTextUrl": [{"url": "javascript:void(0)"}]}},
            {"fullTextUrlList": {"fullTextUrl": [{"url": LANDING, "availabilityCode": 3}]}},
        ):
            body = _json(_search(OTHER, dict(MED, **changes), total=2))
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValueError):
                for row in replay(self.ep, body).records:
                    catalogue.add(row, QUERY)
        self.assertEqual(catalogue.history(), ())

    def test_mismatched_page_echo_and_total(self) -> None:
        for field, invalid in (
            ("queryString", "other"),
            ("cursorMark", "different"),
            ("pageSize", 1),
            ("resultType", "lite"),
            ("sort", "CITED desc"),
            ("synonym", True),
        ):
            page = _search(MED)
            page["request"][field] = invalid
            with self.assertRaises(MetadataError):
                replay(self.ep, _json(page))
        for page in (
            _search(MED, total=0),
            _search(MED, total=True),
            _search(MED, OTHER, PREPRINT),
            _search(total=1),
            _search(MED, MED),
            _search(MED, token=None),
            _search(MED, token="*"),
            _search(MED, token="bad cursor"),
            dict(_search(MED), version="unrecognized"),
            dict(_search(MED), request=None),
            dict(_search(MED), resultList=[]),
        ):
            with self.assertRaises(ValueError):
                replay(self.ep, _json(page))

    def test_cursor_cycles_and_snapshot_drift(self) -> None:
        first = replay(self.ep, _json(_search(MED, total=4)))
        second = first.next_request
        assert second is not None
        for page in (
            _search(PREPRINT, total=4, cursor=CURSOR, token=CURSOR),
            _search(MED, total=4, cursor=CURSOR, token="b"),
            _search(PREPRINT, total=5, cursor=CURSOR, token="b"),
            dict(_search(PREPRINT, total=4, cursor=CURSOR, token="b"), version="6.8"),
        ):
            with self.assertRaises(MetadataError):
                replay(second, _json(page))
        third = replay(second, _json(_search(PREPRINT, total=4, cursor=CURSOR, token="b")))
        assert third.next_request is not None
        with self.assertRaises(MetadataError):
            replay(third.next_request, _json(_search(OTHER, total=4, cursor="b", token=CURSOR)))


if __name__ == "__main__":
    unittest.main()
