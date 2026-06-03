# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the :mod:`plex_matcher.http` transport layer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plex_matcher.errors import SourceError
from plex_matcher.http import (
    DEFAULT_USER_AGENT,
    Cassette,
    CassetteTransport,
    HttpResponse,
    HttpTransport,
    Transport,
)


# --- HttpResponse -------------------------------------------------------


class TestHttpResponse:
    def test_text_decodes_utf8(self) -> None:
        r = HttpResponse(status_code=200, body="héllo".encode("utf-8"))
        assert r.text == "héllo"

    def test_text_replaces_invalid_bytes(self) -> None:
        r = HttpResponse(status_code=200, body=b"\xff\xfe garbage")
        # "replace" inserts U+FFFD; the exact char is fine.
        assert "garbage" in r.text

    def test_json_parses_valid(self) -> None:
        r = HttpResponse(status_code=200, body=b'{"a": 1}')
        assert r.json() == {"a": 1}

    def test_json_raises_sourceerror_on_garbage(self) -> None:
        r = HttpResponse(status_code=200, body=b"not json")
        with pytest.raises(SourceError, match="malformed JSON"):
            r.json()

    def test_raise_for_status_4xx(self) -> None:
        r = HttpResponse(status_code=404, body=b"not found")
        with pytest.raises(SourceError, match="HTTP 404") as exc_info:
            r.raise_for_status()
        assert exc_info.value.transient is False

    def test_raise_for_status_5xx_is_transient(self) -> None:
        r = HttpResponse(status_code=503, body=b"down")
        with pytest.raises(SourceError) as exc_info:
            r.raise_for_status()
        assert exc_info.value.transient is True

    def test_raise_for_status_2xx_no_raise(self) -> None:
        r = HttpResponse(status_code=200, body=b"ok")
        r.raise_for_status()  # should not raise

    def test_raise_for_status_3xx_no_raise(self) -> None:
        r = HttpResponse(status_code=301, body=b"")
        r.raise_for_status()  # 3xx is not an error for our purposes


# --- Transport Protocol -------------------------------------------------


def test_http_transport_is_a_transport() -> None:
    """``HttpTransport`` should satisfy the :class:`Transport` protocol."""
    t: Transport = HttpTransport()
    assert isinstance(t, Transport)


# --- Cassette -----------------------------------------------------------


class TestCassetteLoad:
    def test_load_minimal_cassette(self, tmp_path: Path) -> None:
        p = tmp_path / "test.json"
        p.write_text(
            json.dumps(
                {
                    "name": "demo",
                    "entries": [
                        {
                            "request": {"method": "GET", "url": "https://example.com"},
                            "response": {"status_code": 200, "body": "ok", "headers": {}},
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        c = Cassette.load(p)
        assert c.name == "demo"
        assert len(c.entries) == 1


# --- CassetteTransport --------------------------------------------------


def _make_cassette(entries: list[dict]) -> Cassette:
    return Cassette(name="test", entries=tuple(entries))


class TestCassetteTransport:
    def test_request_returns_recorded_response(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "GET", "url": "https://api.example.com/v1"},
                    "response": {"status_code": 200, "body": "hello", "headers": {"X-Frame": "1"}},
                },
            ]
        )
        t = CassetteTransport(cassette)
        r = t.request("GET", "https://api.example.com/v1")
        assert r.status_code == 200
        assert r.text == "hello"
        assert r.headers["X-Frame"] == "1"

    def test_request_records_call(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "GET", "url": "https://x"},
                    "response": {"status_code": 200, "body": ""},
                },
            ]
        )
        t = CassetteTransport(cassette)
        t.request("GET", "https://x")
        assert t.calls == ({"method": "GET", "url": "https://x"},)

    def test_request_method_case_insensitive(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "get", "url": "https://x"},
                    "response": {"status_code": 200, "body": "ok"},
                },
            ]
        )
        t = CassetteTransport(cassette)
        r = t.request("GET", "https://x")
        assert r.status_code == 200

    def test_request_with_params_builds_url(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "GET", "url": "https://x?a=1&b=2"},
                    "response": {"status_code": 200, "body": ""},
                },
            ]
        )
        t = CassetteTransport(cassette)
        r = t.request("GET", "https://x", params={"a": 1, "b": 2})
        assert r.status_code == 200

    def test_request_omits_none_params(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "GET", "url": "https://x?b=2"},
                    "response": {"status_code": 200, "body": ""},
                },
            ]
        )
        t = CassetteTransport(cassette)
        r = t.request("GET", "https://x", params={"a": None, "b": 2})
        assert r.status_code == 200

    def test_request_no_match_raises(self) -> None:
        cassette = _make_cassette(
            [
                {
                    "request": {"method": "GET", "url": "https://other"},
                    "response": {"status_code": 200, "body": ""},
                },
            ]
        )
        t = CassetteTransport(cassette)
        with pytest.raises(SourceError, match="no entry for"):
            t.request("GET", "https://missing")

    def test_request_empty_cassette_raises(self) -> None:
        cassette = _make_cassette([])
        t = CassetteTransport(cassette)
        with pytest.raises(SourceError, match="no entry for"):
            t.request("GET", "https://anything")


# --- HttpTransport (real network) ---------------------------------------


class TestHttpTransportDefaults:
    def test_default_user_agent_contains_library_name(self) -> None:
        assert "plex" in DEFAULT_USER_AGENT.lower()

    def test_custom_user_agent(self) -> None:
        t = HttpTransport(user_agent="my-app/1.0")
        assert t.user_agent == "my-app/1.0"


# Note: real-network tests for HttpTransport are intentionally omitted
# from the unit suite. The production code path is exercised via the
# CassetteTransport in the source tests (test_tmdb.py, test_omdb.py).
# End-to-end smoke tests against a local mock server live in
# tests/integration/ (Phase 4+).
