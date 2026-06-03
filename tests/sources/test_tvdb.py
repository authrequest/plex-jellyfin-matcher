# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.sources.tvdb` using inline cassettes."""

from __future__ import annotations

import pytest

from plex_matcher.errors import SourceError
from plex_matcher.http import Cassette, CassetteTransport
from plex_matcher.models import MediaType, ParsedQuery
from typing import Any

from plex_matcher.sources.tvdb import TVDB, _parse_year, BASE_URL

# --- Helpers --------------------------------------------------------------


def _tvdb_with(cassette: Cassette) -> TVDB:
    """Build a TVDB client backed by a :class:`CassetteTransport`."""
    return TVDB(api_key="test_key", pin="test_pin", transport=CassetteTransport(cassette))


_AUTH_ENTRY: dict[str, Any] = {
    "request": {"method": "POST", "url": "https://api4.thetvdb.com/v4/login"},
    "response": {
        "status_code": 200,
        "headers": {"Content-Type": "application/json"},
        "body": '{"status":"success","data":{"token":"eyJhbGciOiJIUzI1NiJ9.test"}}',
    },
}

_SEARCH_HITS: str = (
    '{"status":"success","data":['
    '{"tvdb_id":73244,"name":"The Office US",'
    '"first_air_time":"2005-03-24T00:00:00.000Z",'
    '"overview":"Dunder Mifflin paper company employees."},'
    '{"tvdb_id":76684,"name":"The Office UK",'
    '"first_air_time":"2001-07-09T00:00:00.000Z",'
    '"overview":"The original British version."}'
    "]}"
)

_EXTENDED_DATA: str = (
    '{"status":"success","data":{'
    '"id":73244,'
    '"name":"The Office US",'
    '"slug":"the-office-us",'
    '"firstAired":"2005-03-24",'
    '"runtime":22,'
    '"overview":"Dunder Mifflin paper company employees.",'
    '"status":{"name":"Ended"},'
    '"originalCountry":"us",'
    '"originalLanguage":"en",'
    '"genres":[{"id":1,"name":"Comedy"}],'
    '"characters":['
    '{"id":1,"name":"Michael Scott","personName":"Steve Carell","role":"Main","sort":0},'
    '{"id":2,"name":"Dwight Schrute","personName":"Rainn Wilson","role":"Main","sort":1},'
    '{"id":3,"name":"Jim Halpert","personName":"John Krasinski","role":"Main","sort":2}'
    "]}}"
)


# --- Construction --------------------------------------------------------


class TestTVDBConstruction:
    def test_missing_api_key_raises(self) -> None:
        with pytest.raises(SourceError, match="missing API key"):
            TVDB(api_key="", pin="x")

    def test_missing_pin_raises(self) -> None:
        with pytest.raises(SourceError, match="missing PIN"):
            TVDB(api_key="x", pin="")

    def test_name_is_tvdb(self) -> None:
        t = TVDB(api_key="x", pin="y")
        assert t.name == "tvdb"

    def test_base_url_constant(self) -> None:
        assert BASE_URL == "https://api4.thetvdb.com/v4"


# --- Media type dispatch --------------------------------------------------


class TestTVDBMediaDispatch:
    def test_movie_query_returns_empty(self) -> None:
        """TVDB is TV-only; movie queries should return empty lists."""
        tvdb = TVDB(api_key="x", pin="y")
        query = ParsedQuery(media_type=MediaType.MOVIE, title="The Dark Knight", year=2008)
        candidates = tvdb.search(query)
        assert candidates == []


# --- Search --------------------------------------------------------------


class TestTVDBSearch:
    def test_auth_is_lazy(self) -> None:
        """Auth should NOT happen at construction, only on first search."""
        tvdb = TVDB(api_key="x", pin="y")
        # No exception at construction means lazy auth works
        assert tvdb._token is None

    def test_search_returns_candidates(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_search",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://api4.thetvdb.com/v4/search"
                                "?query=The+Office&type=series&limit=10"
                            ),
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": _SEARCH_HITS,
                        },
                    },
                ),
            )
        )
        query = ParsedQuery(media_type=MediaType.SHOW, title="The Office")
        candidates = tvdb.search(query)
        assert len(candidates) == 2
        first = candidates[0]
        assert first.title == "The Office US"
        assert first.year == 2005
        assert first.source == "tvdb"
        assert first.source_id == "73244"
        assert first.external_ids["tvdb"] == "73244"

    def test_search_caches_auth_token(self) -> None:
        """A second search should NOT re-authenticate.

        Note: the extended-detail enrichment loop adds extra calls to
        ``/series/{id}/extended`` for each candidate; these fail silently
        (cassette has no extended entries). We verify auth caching by
        checking that the *second* search doesn't hit ``/login``.
        """
        transport = CassetteTransport(
            Cassette(
                name="tvdb_search_cached",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://api4.thetvdb.com/v4/search"
                                "?query=The+Office&type=series&limit=10"
                            ),
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": _SEARCH_HITS,
                        },
                    },
                ),
            )
        )
        tvdb = TVDB(api_key="test_key", pin="test_pin", transport=transport)
        query = ParsedQuery(media_type=MediaType.SHOW, title="The Office")
        # First search → auth + search + 2 extended (fail)
        tvdb.search(query)
        assert transport.calls[0]["url"] == "https://api4.thetvdb.com/v4/login"

        # Second search → search + 2 extended (fail) = 3 more calls; NO new auth
        tvdb.search(query)
        login_calls = [c for c in transport.calls if "login" in c["url"]]
        assert len(login_calls) == 1  # still only the first login

    def test_search_with_year(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_search_year",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://api4.thetvdb.com/v4/search"
                                "?query=The+Office&type=series&year=2005&limit=10"
                            ),
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": _SEARCH_HITS,
                        },
                    },
                ),
            )
        )
        query = ParsedQuery(media_type=MediaType.SHOW, title="The Office", year=2005)
        candidates = tvdb.search(query)
        assert len(candidates) >= 1

    def test_search_limit_honored(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_search_limit",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://api4.thetvdb.com/v4/search"
                                "?query=The+Office&type=series&limit=1"
                            ),
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": _SEARCH_HITS,
                        },
                    },
                ),
            )
        )
        query = ParsedQuery(media_type=MediaType.SHOW, title="The Office")
        candidates = tvdb.search(query, limit=1)
        # The cassette has 2 results but the source slices to 1
        assert len(candidates) == 1

    def test_search_no_results(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_search_empty",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": (
                                "https://api4.thetvdb.com/v4/search"
                                "?query=XXXXXXXXXX&type=series&limit=10"
                            ),
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": '{"status":"success","data":[]}',
                        },
                    },
                ),
            )
        )
        query = ParsedQuery(media_type=MediaType.SHOW, title="XXXXXXXXXX")
        candidates = tvdb.search(query)
        assert candidates == []

    def test_search_auth_failure_401(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_auth_401",
                entries=(
                    {
                        "request": {"method": "POST", "url": "https://api4.thetvdb.com/v4/login"},
                        "response": {
                            "status_code": 401,
                            "headers": {"Content-Type": "application/json"},
                            "body": '{"status":"failure","message":"Invalid API key"}',
                        },
                    },
                ),
            )
        )
        query = ParsedQuery(media_type=MediaType.SHOW, title="The Office")
        with pytest.raises(SourceError, match="auth HTTP 401") as exc_info:
            tvdb.search(query)
        assert exc_info.value.transient is False


# --- Lookup --------------------------------------------------------------


class TestTVDBCLookup:
    def test_lookup_tvdb_id_returns_extended(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_extended",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://api4.thetvdb.com/v4/series/73244/extended",
                        },
                        "response": {
                            "status_code": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body": _EXTENDED_DATA,
                        },
                    },
                ),
            )
        )
        c = tvdb.lookup("73244", kind="tvdb")
        assert c is not None
        assert c.title == "The Office US"
        assert c.year == 2005
        assert c.runtime_minutes == 22
        assert c.source == "tvdb"
        assert c.source_id == "73244"
        assert "Comedy" in c.genres
        assert "Steve Carell" in c.cast
        assert "Rainn Wilson" in c.cast
        assert "John Krasinski" in c.cast
        assert c.external_ids["tvdb"] == "73244"

    def test_lookup_unsupported_kind_returns_none(self) -> None:
        tvdb = TVDB(api_key="x", pin="y")
        assert tvdb.lookup("x", kind="imdb") is None

    def test_lookup_404_returns_none(self) -> None:
        tvdb = _tvdb_with(
            Cassette(
                name="tvdb_extended_404",
                entries=(
                    _AUTH_ENTRY,
                    {
                        "request": {
                            "method": "GET",
                            "url": "https://api4.thetvdb.com/v4/series/99999999/extended",
                        },
                        "response": {
                            "status_code": 404,
                            "headers": {"Content-Type": "application/json"},
                            "body": '{"status":"failure","message":"Not found"}',
                        },
                    },
                ),
            )
        )
        assert tvdb.lookup("99999999", kind="tvdb") is None


# --- Date parsing -------------------------------------------------------


class TestParseYear:
    def test_valid_date_iso(self) -> None:
        assert _parse_year("2005-03-24") == 2005

    def test_valid_date_with_time(self) -> None:
        assert _parse_year("2005-03-24T00:00:00.000Z") == 2005

    def test_empty(self) -> None:
        assert _parse_year("") is None

    def test_none(self) -> None:
        assert _parse_year(None) is None

    def test_garbage(self) -> None:
        assert _parse_year("not a date") is None
