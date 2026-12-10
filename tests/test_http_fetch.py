from __future__ import annotations

import io
import json
import unittest
from unittest import mock

from genomi.runtime import http_json, http_text


class _Response(io.BytesIO):
    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class PublicSourceFetchTests(unittest.TestCase):
    """Every public-source read identifies itself as Genomi; some sources refuse anonymous clients."""

    def _opened(self, body: bytes, call) -> mock.MagicMock:
        with mock.patch("urllib.request.urlopen", return_value=_Response(body)) as urlopen:
            self.result = call()
        return urlopen.call_args.args[0]

    def test_fetch_json_identifies_the_client(self) -> None:
        request = self._opened(b'{"stId": "R-HSA-70635"}', lambda: http_json.fetch_json("https://example.org/pathway"))

        self.assertEqual(self.result, {"stId": "R-HSA-70635"})
        self.assertEqual(request.get_header("User-agent"), http_json.USER_AGENT)
        self.assertEqual(request.get_header("Accept"), "application/json")

    def test_fetch_text_and_bytes_identify_the_client(self) -> None:
        text_request = self._opened(b"hsa:1\tpath:hsa00010\n", lambda: http_text.fetch_text("https://example.org/link"))
        self.assertEqual(self.result, "hsa:1\tpath:hsa00010\n")
        bytes_request = self._opened(b"\x1f\x8b", lambda: http_text.fetch_bytes("https://example.org/table.gz"))
        self.assertEqual(self.result, b"\x1f\x8b")

        self.assertEqual(text_request.get_header("User-agent"), http_json.USER_AGENT)
        self.assertEqual(bytes_request.get_header("User-agent"), http_json.USER_AGENT)

    def test_post_graphql_sends_the_query_and_raises_on_graphql_errors(self) -> None:
        request = self._opened(
            b'{"data": {"disease": {"id": "MONDO_1"}}}',
            lambda: http_json.post_graphql("https://example.org/graphql", "query Q { x }", {"id": "MONDO_1"}),
        )

        self.assertEqual(self.result["data"]["disease"]["id"], "MONDO_1")
        self.assertEqual(json.loads(request.data), {"query": "query Q { x }", "variables": {"id": "MONDO_1"}})
        self.assertEqual(request.get_method(), "POST")
        with mock.patch("urllib.request.urlopen", return_value=_Response(b'{"errors": [{"message": "bad field"}]}')):
            with self.assertRaisesRegex(ValueError, "bad field"):
                http_json.post_graphql("https://example.org/graphql", "query Q { x }", {})
