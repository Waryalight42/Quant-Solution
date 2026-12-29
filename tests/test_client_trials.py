"""Synthetic metadata only. SDK imports and their fixed mock endpoints stay in tests."""

import json
import socket
import unittest
from contextlib import ExitStack, aclosing
from importlib.metadata import PackageNotFoundError, version
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from quant_solution.acquisition import queries
from quant_solution.acquisition.adapters.metadata import parse
from quant_solution.acquisition.adapters.transport import LIMIT
from quant_solution.acquisition.jobs import decode_page
from quant_solution.project import encode
from quant_solution.research.client_trials import (
    QUERY,
    SIZE,
    benchmark,
    fixture,
    from_habanero,
    from_pyalex,
)


def _installed(distribution, expected):
    try:
        return version(distribution) == expected
    except PackageNotFoundError:
        return False


def _body(provider):
    return encode(fixture(provider)).encode()


def _duplicate(provider):
    return _body(provider).replace(b'"title":', b'"title":"discarded","title":', 1)


class Rows(list):
    """Shape of an eager OpenAlex response for the dependency-free tests."""

    def __init__(self, page):
        super().__init__(page["results"])
        self.meta = page["meta"]


class PageTests(unittest.TestCase):
    def test_orders_eligibility_and_exact_doi_replay(self):
        report = benchmark()
        self.assertEqual(report, benchmark())
        self.assertEqual(report["observations_after_replay"], 8)
        self.assertEqual(report["doi_groups"], 4)
        self.assertEqual(report["relevant"], [2, 4])
        oa, cr = (report["providers"][name] for name in ("openalex", "crossref"))
        self.assertEqual(oa["as_received"]["order"], [1, 2, 3, 4])
        self.assertEqual(oa["as_received"]["flagged_in_top_2"], 1)
        self.assertEqual(oa["title_overlap"]["order"], [1, 4, 3, 2])
        self.assertEqual(cr["as_received"]["order"], [2, 4, 3, 1])
        self.assertEqual(cr["as_received"]["recall_at_2"], 1)
        self.assertEqual(cr["title_overlap"]["order"], [4, 1, 3, 2])
        self.assertEqual(cr["title_overlap"]["precision_at_2"], 0.5)

    def test_whole_page_validation_and_source_provenance(self):
        raw = fixture("openalex")
        rows = Rows(raw)
        page = from_pyalex(rows, size=SIZE)
        self.assertEqual(page.records, tuple(parse("openalex", raw)))
        self.assertFalse(page.source_checked)
        self.assertTrue(page.records[0].retracted)
        self.assertNotIn(raw["meta"]["next_cursor"], repr(page))
        self.assertTrue(from_pyalex(rows, size=SIZE, source=_body("openalex")).source_checked)
        rows.reverse()
        with self.assertRaises(ValueError):
            from_pyalex(rows, size=SIZE, source=_body("openalex"))
        rows.reverse()
        rows.meta["next_cursor"] = "alternate"
        with self.assertRaises(ValueError):
            from_pyalex(rows, size=SIZE, source=_body("openalex"))
        rows.meta["timed_out"] = True
        with self.assertRaises(ValueError):
            from_pyalex(rows, size=SIZE)
        crossref = fixture("crossref")
        self.assertFalse(from_habanero(crossref, size=SIZE).source_checked)
        for invalid in (b"", b"[]", b"x" * (LIMIT + 1), _duplicate("crossref")):
            with self.assertRaises((TypeError, ValueError)):
                from_habanero(crossref, size=SIZE, source=invalid)
        crossref["message"]["items"][-1]["DOI"] = "missing"
        with self.assertRaises(ValueError):
            from_habanero(crossref, size=SIZE)

    def test_refuse_batches_lazy_objects_and_missing_metadata(self):
        def forbidden():
            raise AssertionError("must never start pagination")
            yield

        class LazyRows(Rows):
            def __iter__(self):
                return forbidden()

            def __len__(self):
                raise AssertionError("must use materialized length")

        lazy = LazyRows(fixture("openalex"))
        self.assertEqual(len(from_pyalex(lazy, size=SIZE).records), SIZE)
        with self.assertRaises(ValueError):
            from_habanero({"message": {"items": lazy}}, size=SIZE)
        rows = Rows(fixture("openalex"))
        rows.meta = None
        for value in (forbidden(), [fixture("crossref")], rows, None):
            with self.assertRaises(ValueError):
                from_pyalex(value, size=SIZE)
            with self.assertRaises(ValueError):
                from_habanero(value, size=SIZE)
        for size in (0, True, 3, 101):
            with self.assertRaises(ValueError):
                from_habanero(fixture("crossref"), size=size)
        bad_cursor = fixture("crossref")
        bad_cursor["message"]["next-cursor"] = "*"
        with self.assertRaises(ValueError):
            from_habanero(bad_cursor, size=SIZE)
        short = fixture("crossref")
        short["message"]["items"].pop()
        self.assertIsNone(from_habanero(short, size=SIZE).next_cursor)


class OfflineCase(unittest.TestCase):
    """Replace each client's transport and fail if a fallback reaches a socket."""

    def setUp(self):
        stack = self.enterContext(ExitStack())
        for owner, name in (
            (socket, "getaddrinfo"),
            (socket.socket, "connect"),
            (socket.socket, "connect_ex"),
            (socket.socket, "sendto"),
        ):
            guard = stack.enter_context(
                patch.object(owner, name, side_effect=AssertionError("offline"))
            )
            self.addCleanup(guard.assert_not_called)
        # Some HTTP modules probe local IPv6 support on import.
        stack.enter_context(patch.object(socket.socket, "bind", side_effect=OSError("offline")))

    def assertRequestMatchesPlan(self, provider, url, params):
        planned = queries.plan(provider, QUERY, size=SIZE)
        parsed = urlsplit(url)
        self.assertEqual(
            (parsed.scheme, parsed.netloc, parsed.path), ("https", planned.host, "/works")
        )
        self.assertEqual(params, parse_qs(urlsplit(planned.path).query))

    def assertProjectionMatches(self, provider, projected):
        raw = decode_page(_body(provider))
        self.assertEqual(projected.provider, provider)
        self.assertEqual(projected.records, tuple(parse(provider, raw)))
        self.assertEqual(projected.next_cursor, queries.next_cursor(provider, raw, SIZE))
        self.assertTrue(projected.source_checked)


@unittest.skipUnless(_installed("pyalex", "0.21"), "optional PyAlex 0.21 trial")
class PyAlexTrial(OfflineCase):
    def query(self, body, status=200):
        import pyalex.api
        import requests

        reply = requests.Response()
        reply.status_code = status
        reply.encoding = "utf-8"
        reply._content = body
        with patch.object(pyalex.api, "_get_requests_session") as session:
            get = session.return_value.get
            get.return_value = reply
            result = pyalex.Works().search(QUERY).get(per_page=SIZE, cursor="*")
            get.assert_called_once()
            url = get.call_args.args[0]
            params = parse_qs(urlsplit(url).query)
            params["per_page"] = params.pop("per-page")
            self.assertRequestMatchesPlan("openalex", url, params)
            return result

    def test_eager_projection_and_cursor_are_equivalent(self):
        body = _body("openalex")
        records = self.query(body)
        self.assertProjectionMatches("openalex", from_pyalex(records, size=SIZE, source=body))

    def test_http_invalid_row_partial_page_and_duplicate_keys(self):
        from requests import HTTPError

        with self.assertRaises(HTTPError):
            self.query(b"{}", status=429)
        with self.assertRaises(ValueError):
            self.query(b"unreadable")
        for kind in ("timeout", "year"):
            raw = fixture("openalex")
            if kind == "timeout":
                raw["meta"]["timed_out"] = True
            else:
                raw["results"][-1]["publication_year"] = True
            rows = self.query(encode(raw).encode())
            with self.assertRaises(ValueError):
                from_pyalex(rows, size=SIZE)
        body = _duplicate("openalex")
        rows = self.query(body)
        self.assertFalse(from_pyalex(rows, size=SIZE).source_checked)
        with self.assertRaises(ValueError):
            from_pyalex(rows, size=SIZE, source=body)


@unittest.skipUnless(_installed("habanero", "2.9.2"), "optional Habanero 2.9.2 trial")
class HabaneroTrial(OfflineCase):
    @staticmethod
    def response(body, status=200):
        import httpx2

        return httpx2.Response(
            status,
            content=body,
            headers={"Content-Type": "application/json"},
            request=httpx2.Request("GET", "https://example.invalid/works"),
        )

    def query(self, body, status=200):
        import httpx2
        from habanero import Crossref

        with patch.object(httpx2, "get", return_value=self.response(body, status)) as get:
            result = Crossref().works(
                query_bibliographic=QUERY, limit=SIZE, cursor="*", cursor_max=0
            )
            get.assert_called_once()
            params = {k: [v] for k, v in get.call_args.kwargs["params"].items()}
            self.assertRequestMatchesPlan("crossref", get.call_args.args[0], params)
            return result

    def test_single_page_and_default_pagination_difference(self):
        import httpx2
        from habanero import Crossref

        body = _body("crossref")
        result = self.query(body)
        self.assertProjectionMatches("crossref", from_habanero(result, size=SIZE, source=body))
        end = {"status": "ok", "message": {"items": [], "total-results": 8}}
        with patch.object(
            httpx2, "get", side_effect=[self.response(body), self.response(encode(end).encode())]
        ) as get:
            batch = Crossref().works(query_bibliographic=QUERY, limit=SIZE, cursor="*")
            self.assertEqual(get.call_count, 2)
            self.assertIsInstance(batch, list)
            with self.assertRaises(ValueError):
                from_habanero(batch, size=SIZE)

    def test_http_invalid_row_and_duplicate_keys(self):
        from habanero import RequestError

        with self.assertRaises(RequestError) as caught:
            self.query(b'{"message":[{"message":"busy"}]}', status=429)
        self.assertEqual(caught.exception.status_code, 429)
        with self.assertRaises(ValueError):
            self.query(b"unreadable")
        raw = fixture("crossref")
        raw["message"]["items"][-1]["DOI"] = None
        page = self.query(encode(raw).encode())
        with self.assertRaises(ValueError):
            from_habanero(page, size=SIZE)
        body = _duplicate("crossref")
        page = self.query(body)
        self.assertFalse(from_habanero(page, size=SIZE).source_checked)
        with self.assertRaises(ValueError):
            from_habanero(page, size=SIZE, source=body)


class _Session:
    """Tiny in-memory aiohttp session and response for the listing path only."""

    def __init__(self, body, status):
        self.body = body
        self.status = status
        self.headers = {"X-RateLimit-Remaining": "0"}
        self.calls = 0
        self.keys: set[str] = set()

    def get(self, url, *, params):
        if url != "https://api.openalex.org/works" or self.calls:
            raise AssertionError("unexpected request")
        self.calls += 1
        self.keys = set(params)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise AssertionError("unhandled HTTP error")

    async def json(self):
        return json.loads(self.body)


@unittest.skipUnless(_installed("openalex-official", "0.3.3"), "optional OpenAlex CLI 0.3.3 trial")
class OfficialListingTrial(OfflineCase):
    def query(self, body, status=200):
        from openalex_cli.api_client import OpenAlexAPIClient

        session = _Session(body, status)
        client = OpenAlexAPIClient(api_key="", session=session, per_page=SIZE)

        async def one_page():
            async with aclosing(client.list_works()) as pages:
                return await anext(pages)

        # All operations complete synchronously in the fake session. Any need
        # for a real event loop, timer or socket is an explicit test failure.
        call = one_page()
        try:
            with self.assertRaises(StopIteration) as finished:
                call.send(None)
        finally:
            call.close()
        self.assertEqual(session.calls, 1)
        self.assertEqual(session.keys, {"api_key", "cursor", "per-page"})
        return finished.exception.value

    def test_row_fidelity_does_not_preserve_incomplete_envelope(self):
        raw = fixture("openalex")
        result = self.query(encode(raw).encode())
        works, cursor = result
        self.assertEqual(cursor, queries.next_cursor("openalex", raw, SIZE))
        self.assertEqual([w.raw_data for w in works], raw["results"])
        raw["meta"]["timed_out"] = True
        with self.assertRaises(ValueError):
            queries.next_cursor("openalex", raw, SIZE)
        # A page rejected by the baseline became indistinguishable from success.
        self.assertEqual(result, self.query(encode(raw).encode()))
        with self.assertRaises(ValueError):
            from_pyalex(works, size=SIZE)

    def test_credits_and_malformed_body(self):
        from openalex_cli.api_client import CreditsExhaustedError

        with self.assertRaises(CreditsExhaustedError):
            self.query(b"{}", 429)
        with self.assertRaises(ValueError):
            self.query(b"unreadable")
