# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.sources.omdb` using recorded cassettes."""

from __future__ import annotations

from pathlib import Path

import pytest

from plex_matcher.errors import SourceError
from plex_matcher.http import Cassette, CassetteTransport
from plex_matcher.models import MediaType, ParsedQuery
from plex_matcher.sources.omdb import (
    OMDb,
    _MEDIA_TYPE_TO_OMDB,
    _parse_runtime_minutes,
    _parse_year,
    BASE_URL,
)


FIXTURES = Path(__file__).parent.parent / "fixtures" / "cassettes"


def _omdb_with(cassette_name: str) -> OMDb:
    cassette = Cassette.load(FIXTURES / f"{cassette_name}.json")
    return OMDb(api_key="test_key", transport=CassetteTransport(cassette))


# --- Construction --------------------------------------------------------


class TestOMDbConstruction:
    def test_missing_api_key_raises(self) -> None:
        with pytest.raises(SourceError, match="missing API key"):
            OMDb(api_key="")

    def test_name_is_omdb(self) -> None:
        o = OMDb(api_key="x")
        assert o.name == "omdb"

    def test_base_url_constant(self) -> None:
        assert BASE_URL == "https://www.omdbapi.com/"

    def test_media_type_mapping(self) -> None:
        assert _MEDIA_TYPE_TO_OMDB[MediaType.MOVIE] == "movie"
        assert _MEDIA_TYPE_TO_OMDB[MediaType.SHOW] == "series"
        assert _MEDIA_TYPE_TO_OMDB[MediaType.SEASON] == "series"
        assert _MEDIA_TYPE_TO_OMDB[MediaType.EPISODE] == "episode"


# --- Search --------------------------------------------------------------


class TestOMDbSearch:
    def test_search_returns_candidates(self) -> None:
        omdb = _omdb_with("omdb_search_dark_knight")
        query = ParsedQuery(media_type=MediaType.MOVIE, title="The Dark Knight", year=2008)
        candidates = omdb.search(query)
        assert len(candidates) == 2
        first = candidates[0]
        assert first.title == "The Dark Knight"
        assert first.year == 2008
        assert first.external_ids["imdb"] == "tt0468569"
        assert first.source == "omdb"
        assert first.source_id == "tt0468569"

    def test_search_invalid_api_key_raises(self) -> None:
        omdb = _omdb_with("omdb_invalid_api_key")
        query = ParsedQuery(media_type=MediaType.MOVIE, title="test")
        with pytest.raises(SourceError, match="auth"):
            omdb.search(query)

    def test_search_not_found_returns_empty(self) -> None:
        # Build a cassette that returns "Movie not found" (Response: False, no API key error).
        cassette = Cassette(
            name="omdb_not_found",
            entries=(
                {
                    "request": {
                        "method": "GET",
                        "url": "https://www.omdbapi.com/?apikey=test_key&s=Nonexistent+Movie&type=movie",
                    },
                    "response": {
                        "status_code": 200,
                        "headers": {},
                        "body": '{"Response":"False","Error":"Movie not found!"}',
                    },
                },
            ),
        )
        omdb = OMDb(api_key="test_key", transport=CassetteTransport(cassette))
        query = ParsedQuery(media_type=MediaType.MOVIE, title="Nonexistent Movie")
        assert omdb.search(query) == []


# --- Lookup --------------------------------------------------------------


class TestOMDbLookup:
    def test_lookup_by_imdb_returns_full_candidate(self) -> None:
        omdb = _omdb_with("omdb_lookup_tt0468569")
        c = omdb.lookup("tt0468569", kind="imdb")
        assert c is not None
        assert c.title == "The Dark Knight"
        assert c.year == 2008
        assert c.runtime_minutes == 152
        assert "Action" in c.genres
        assert "Christian Bale" in c.cast
        assert c.director == "Christopher Nolan"
        assert c.overview is not None
        assert "Joker" in c.overview
        assert c.external_ids["imdb"] == "tt0468569"

    def test_lookup_unsupported_kind_returns_none(self) -> None:
        omdb = _omdb_with("omdb_lookup_tt0468569")
        assert omdb.lookup("155", kind="tmdb") is None


# --- Helpers -------------------------------------------------------------


class TestParseRuntimeMinutes:
    def test_normal_format(self) -> None:
        assert _parse_runtime_minutes("152 min") == 152

    def test_empty(self) -> None:
        assert _parse_runtime_minutes("") is None

    def test_none(self) -> None:
        assert _parse_runtime_minutes(None) is None

    def test_no_unit(self) -> None:
        assert _parse_runtime_minutes("152") == 152

    def test_garbage(self) -> None:
        assert _parse_runtime_minutes("N/A") is None


class TestParseYear:
    def test_normal(self) -> None:
        assert _parse_year("2008") == 2008

    def test_range(self) -> None:
        # OMDb uses "2008–2013" for TV series (en-dash).
        assert _parse_year("2008\u20132013") == 2008

    def test_dash_range(self) -> None:
        assert _parse_year("2008-2013") == 2008

    def test_empty(self) -> None:
        assert _parse_year("") is None

    def test_none(self) -> None:
        assert _parse_year(None) is None

    def test_garbage(self) -> None:
        assert _parse_year("not a year") is None
