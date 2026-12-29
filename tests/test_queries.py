"""Synthetic queries and HTTP responses. No external accounts or requests."""

import io
import ssl
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.client import BadStatusLine, HTTPResponse
from importlib.util import find_spec
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from quant_solution.acquisition import queries
from quant_solution.acquisition.adapters import transport
from quant_solution.acquisition.adapters.transport import TransientError, fetch
from quant_solution.acquisition.queries import next_cursor, plan


def malformed(*values: object) -> tuple[Any, ...]:
    """Supply deliberately untyped inputs at the public boundary."""
    return values


class PlanningTests(unittest.TestCase):
    def test_round_trip_and_redacted_repr(self):
        for name, term, count in (
            ("openalex", "search", "per_page"),
            ("crossref", "query.bibliographic", "rows"),
        ):
            token = "synthetic+/=&#x"
            request = plan(name, "café & x+y 40%", cursor=token, size=100)
            self.assertEqual(request.host, f"api.{name}.org")
            self.assertEqual(urlsplit(request.path).path, "/works")
            self.assertEqual(
                parse_qs(urlsplit(request.path).query),
                {term: [request.query], count: ["100"], "cursor": [token]},
            )
            self.assertNotIn("café", repr(request))
            self.assertNotIn("synthetic", repr(request))
            with self.assertRaises(FrozenInstanceError):
                request.host = "example.invalid"  # type: ignore[misc]

    def test_documented_offline_walk(self):
        first = plan("crossref", "clockwork orchards", size=1)
        self.assertEqual(
            first.path, "/works?query.bibliographic=clockwork+orchards&rows=1&cursor=%2A"
        )
        page = {"message": {"items": [{"DOI": "10.99999/orchard"}], "next-cursor": "example+/="}}
        token = next_cursor(first.provider, page, first.size)
        assert token is not None
        second = plan(first.provider, first.query, cursor=token, size=first.size)
        self.assertTrue(second.path.endswith("cursor=example%2B%2F%3D"))

    def test_validate_provider_arguments(self):
        for name in malformed("OpenAlex", "other", None, []):
            with self.assertRaises(ValueError):
                plan(name, "draft")
            with self.assertRaises(ValueError):
                next_cursor(name, {}, 1)
        for size in malformed(False, True, 0, -1, 101, 3.0, "5"):
            with self.assertRaises(ValueError):
                plan("crossref", "draft", size=size)
            with self.assertRaises(ValueError):
                next_cursor("crossref", {}, size)
        for token in malformed("", "a b", "\n", "ó", None, 1, "+" * 3000):
            with self.assertRaises(ValueError):
                plan("openalex", "draft", cursor=token)

    def test_reject_complex_or_invalid_queries(self):
        for query in malformed(
            None,
            1,
            "",
            " ",
            "a\n",
            "q\0r",
            "x" * 1501,
            "雲" * 1400,
            "x OR y",
            "title:orchard",
            "(x AND y)",
            '"a"[Title]',
            "TI=orchard",
            "https://example.invalid",
            "x* y",
            "a NEAR/3 b",
            "a@example.invalid",
            "seed\u202ecost",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                plan("crossref", query)
        self.assertEqual(plan("crossref", "x" * 1500).size, 20)
        self.assertEqual(plan("openalex", "black and white").cursor, "*")

    def test_crossref_stops_at_short_page(self):
        page = {"message": {"items": [{}], "next-cursor": "synthetic+/="}}
        self.assertEqual(next_cursor("crossref", page, 1), "synthetic+/=")
        self.assertIsNone(next_cursor("crossref", page, 2))
        self.assertIsNone(next_cursor("crossref", {"message": {"items": [{}]}}, 1))

    def test_openalex_follows_explicit_continuation(self):
        page = {"results": [{}], "meta": {"next_cursor": "synthetic+/="}}
        self.assertEqual(next_cursor("openalex", page, 2), "synthetic+/=")
        self.assertIsNone(next_cursor("openalex", {"results": []}, 2))
        terminal = {"results": [{}], "meta": {"next_cursor": None}}
        self.assertIsNone(next_cursor("openalex", terminal, 1))

    def test_reject_invalid_metadata(self):
        for page in malformed(
            None,
            [],
            {},
            {"results": "", "meta": {}},
            {"results": [], "meta": []},
            {"results": [{}], "meta": {"timed_out": True}},
            {"results": [{}, {}]},
        ):
            with self.assertRaises(ValueError):
                next_cursor("openalex", page, 1)
        for token in malformed(23, "*", "bad\ncursor", ""):
            with self.assertRaises(ValueError):
                next_cursor("openalex", {"results": [{}], "meta": {"next_cursor": token}}, 1)
        for page in malformed(
            {"message": []},
            {"message": {}},
            {"message": {"items": [{}]}, "status": "failed"},
        ):
            with self.assertRaises(ValueError):
                next_cursor("crossref", page, 1)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.request = plan("openalex", "clockwork orchards")
        self.factory = self.enterContext(patch.object(transport, "HTTPSConnection"))
        self.connection = self.factory.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.getheader.return_value = None
        self.response.read1.side_effect = [b"{}", b""]

    def test_require_explicit_consent_and_bounded_options(self):
        for enabled in malformed(False, 1, "true", None):
            with self.assertRaises(PermissionError):
                fetch(self.request, online=enabled, api_key="demonstration")
        for count in malformed(True, -1, 0, 3.0, transport.LIMIT + 1):
            with self.assertRaises(ValueError):
                fetch(self.request, online=True, max_bytes=count)
        for timeout in malformed(False, -1, 0, "10", float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                fetch(self.request, online=True, timeout=timeout)
        self.factory.assert_not_called()

    def test_revalidate_request_at_network_boundary(self):
        for request in (
            replace(self.request, host="example.invalid"),
            replace(self.request, path="/elsewhere"),
            replace(self.request, size=9),
            replace(self.request, provider="crossref"),
        ):
            with self.assertRaises(ValueError):
                fetch(request, online=True, api_key="demonstration")
        self.factory.assert_not_called()

    def test_explicit_openalex_authorization_only(self):
        second = plan("openalex", "orchard", cursor="example+/=")
        with self.assertRaises(PermissionError):
            fetch(second, online=True)
        with self.assertRaises(ValueError):
            fetch(plan("crossref", "orchard"), online=True, api_key="demonstration")
        for token in malformed(True, "", "bad\r\nheader", "non ASCII", "Ø", "a" * 513):
            with self.assertRaises(ValueError):
                fetch(second, online=True, api_key=token)
        self.factory.assert_not_called()
        self.assertEqual(fetch(second, online=True, api_key="demonstration"), b"{}")
        self.factory.assert_called_once_with("api.openalex.org", timeout=10)
        call = self.connection.request.call_args
        self.assertEqual(call.args, ("GET", second.path))
        self.assertNotIn("demonstration", second.path)
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer demonstration")
        self.response.close.assert_called_once()
        self.connection.close.assert_called_once()

    def test_no_ambient_credentials(self):
        with patch("os.environ", {"OPENALEX_API_KEY": "demonstration"}):
            fetch(self.request, online=True)
        self.assertNotIn("Authorization", self.connection.request.call_args.kwargs["headers"])
        self.assertNotIn("demonstration", str(self.connection.request.call_args))

    def test_no_redirect_no_automatic_retries(self):
        for status in (302, 307, 400, 401, 403, 404, 501):
            self.response.status = status
            with self.assertRaises(OSError) as caught:
                fetch(self.request, online=True)
            self.assertNotIsInstance(caught.exception, TransientError)
        self.assertEqual(self.factory.call_count, 7)
        self.response.read1.assert_not_called()

    def test_retryable_status_and_delay(self):
        self.response.getheader.return_value = "15"
        for status in (408, 425, 429, 500, 502, 503, 504):
            self.response.status = status
            with self.assertRaises(TransientError) as caught:
                fetch(self.request, online=True)
            self.assertEqual(caught.exception.retry_after, 15.0)
        self.assertEqual(self.factory.call_count, 7)
        self.response.read1.assert_not_called()

    def test_retry_after_http_date_or_invalid_value(self):
        self.response.status = 429
        later = datetime.now(UTC) + timedelta(minutes=10)
        self.response.getheader.return_value = format_datetime(later, usegmt=True)
        with self.assertRaises(TransientError) as caught:
            fetch(self.request, online=True)
        self.assertAlmostEqual(caught.exception.retry_after, 600, delta=3)
        for header in (None, "", "-3", "NaN", "inf", "a" * 4096):
            self.response.getheader.return_value = header
            with self.assertRaises(TransientError) as caught:
                fetch(self.request, online=True)
            self.assertEqual(caught.exception.retry_after, 0.0)

    def test_classify_failures_without_echoing_sensitive_text(self):
        for failure in (TimeoutError, ConnectionResetError, ssl.SSLError, BadStatusLine):
            self.connection.request.side_effect = failure("sensitive")
            with self.assertRaises(OSError) as caught:
                fetch(self.request, online=True)
            self.assertEqual(
                isinstance(caught.exception, TransientError),
                failure in (TimeoutError, ConnectionResetError),
            )
            self.assertNotIn("sensitive", str(caught.exception))
            self.assertIsNone(caught.exception.__context__)
        self.assertEqual(self.connection.close.call_count, 4)

    def test_deadline_between_reads(self):
        with (
            patch.object(transport, "monotonic", side_effect=[0, 1, 2, 11]),
            self.assertRaises(TransientError),
        ):
            fetch(self.request, online=True)
        self.response.read1.assert_called_once()
        self.connection.close.assert_called_once()

    def test_byte_limit_and_encoding(self):
        self.response.read1.side_effect = [b"ab", b"c"]
        with self.assertRaises(ValueError):
            fetch(self.request, online=True, max_bytes=2)
        self.response.read1.assert_called_once_with(2)
        self.response.read1.reset_mock()
        for name, value in (
            ("Content-Length", "3"),
            ("Content-Length", "-4"),
            ("Content-Encoding", "gzip"),
            ("Content-Type", "text/html"),
        ):
            self.response.getheader.side_effect = {name: value}.get
            with self.assertRaises(ValueError):
                fetch(self.request, online=True, max_bytes=2)
        self.response.read1.assert_not_called()

    def test_multiple_reads_stay_within_budget(self):
        self.response.read1.side_effect = [b"X" * 65_536, b"XYZ", b""]
        self.assertEqual(len(fetch(self.request, online=True, max_bytes=65_540)), 65_539)
        self.assertEqual([c.args[0] for c in self.response.read1.call_args_list], [65_536, 4, 1])

    def test_reject_ambiguous_framing_before_reading(self):
        self.response.getheader.side_effect = {
            "Transfer-Encoding": "chunked",
            "Content-Length": "2",
        }.get
        with self.assertRaises(ValueError):
            fetch(self.request, online=True)
        self.response.read1.assert_not_called()
        self.response.close.assert_called_once()
        self.connection.close.assert_called_once()

    def test_read_real_http_framing_without_a_socket(self):
        for headers, body in (
            (b"Content-Length: 2", b"{}"),
            (b"Transfer-Encoding: chunked", b"2\r\n{}\r\n0\r\n\r\n"),
            (b"Content-Type: application/vnd.crossref-api-message+json", b"{}"),
            (b"Content-Length: 3", b"{}"),
        ):
            stream = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n\r\n" + body)
            sock = Mock()
            sock.makefile.return_value = stream
            response = HTTPResponse(sock)
            response.begin()
            self.connection.getresponse.return_value = response
            if headers == b"Content-Length: 3":
                with self.assertRaises(TransientError):
                    fetch(self.request, online=True, max_bytes=3)
            else:
                cap = 2 if headers == b"Content-Length: 2" else 3
                self.assertEqual(fetch(self.request, online=True, max_bytes=cap), b"{}")
            self.assertTrue(stream.closed)


class SyntaxTests(unittest.TestCase):
    def test_optional_dependency_and_unsupported_targets(self):
        with patch.dict("sys.modules", {"search_query.registry": None}):
            with self.assertRaisesRegex(ImportError, "queries extra"):
                queries.lint('"orchard"[ti]')
            self.assertEqual(plan("crossref", "orchard").provider, "crossref")
        for name in malformed("crossref", "openalex", "other"):
            with self.assertRaises(ValueError):
                queries.translate('"orchard"[ti]', target=name)
            with self.assertRaises(ValueError):
                queries.lint("orchard", syntax=name)

    def test_no_lossy_translation(self):
        for value in (
            '"orchard"[Title/Abstract]',
            '"orchard"[tiab]',
            '"orchard*"[ti]',
            "orchard",
            '"a"[ti] AND "b"[ti] OR "c"[ti]',
            '"orchard"[ti] OR "orchard"[ti]',
        ):
            with self.assertRaises(ValueError):
                queries.translate(value)

    def test_decline_unverified_output_and_excessive_grouping(self):
        tree = Mock()
        tree.translate.return_value.to_string.return_value = 'AB="orchard"'
        with (
            patch.object(queries, "_parse", return_value=(tree, ())),
            self.assertRaises(ValueError),
        ):
            queries.translate('"orchard"[ti]')
        with self.assertRaises(ValueError):
            queries.lint("(" * 33 + "orchard" + ")" * 33)

    @unittest.skipUnless(find_spec("search_query"), "optional queries extra")
    def test_real_linter_and_title_translation_offline(self):
        output = io.StringIO()
        with (
            patch("socket.socket.connect", side_effect=AssertionError("Network disabled")),
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            self.assertIn("PARSE_0002", queries.lint('("orchard"[ti]'))
            self.assertEqual(queries.lint('"orchard"[ti]'), ())
            self.assertEqual(queries.translate('"orchard"[ti]'), 'TI="orchard"')
            for op in ("AND", "OR"):
                source = f'"clockwork orchard"[Title] {op} "harvest"[ti]'
                target = f'TI=("clockwork orchard" {op} "harvest")'
                self.assertEqual(queries.translate(source), target)
                self.assertEqual(queries.lint(target, syntax="wos"), ())
        self.assertEqual(output.getvalue(), "")
