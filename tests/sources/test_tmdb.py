# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.sources.tmdb` using recorded cassettes."""

from __future__ import annotations

from pathlib import Path

import pytest

from plex_matcher.errors import SourceError
from plex_matcher.http import Cassette, CassetteTransport
from plex_matcher.models import MediaType, ParsedQuery
from plex_matcher.sources.tmdb import TMDB, _parse_year, BASE_URL


FIXTURES = Path(__file__).parent.parent / "fixtures" / "cassettes"


def _tmdb_with(cassette_name: str) -> TMDB:
    """Build a TMDB client backed by a :class:`CassetteTransport`."""
    cassette = Cassette.load(FIXTURES / f"{cassette_name}.json")
    return TMDB(api_key="test_key", transport=CassetteTransport(cassette))


# --- Construction --------------------------------------------------------


class TestTMDBConstruction:
    def test_missing_api_key_raises(self) -> None:
        with pytest.raises(SourceError, match="missing API key"):
            TMDB(api_key="")

    def test_name_is_tmdb(self) -> None:
        t = TMDB(api_key="x")
        assert t.name == "tmdb"

    def test_base_url_constant(self) -> None:
        assert BASE_URL == "https://api.themoviedb.org/3"


# --- Search --------------------------------------------------------------


class TestTMDBSearch:
    def test_movie_search_returns_candidates(self) -> None:
        tmdb = _tmdb_with("tmdb_search_dark_knight_2008")
        query = ParsedQuery(
            media_type=MediaType.MOVIE,
            title="The Dark Knight",
            year=2008,
        )
        candidates = tmdb.search(query)
        assert len(candidates) == 2
        # First hit should be the 2008 Dark Knight
        first = candidates[0]
        assert first.title == "The Dark Knight"
        assert first.year == 2008
        assert first.source == "tmdb"
        assert first.source_id == "155"
        assert first.external_ids["tmdb"] == "155"

    def test_movie_search_second_hit_is_rises(self) -> None:
        tmdb = _tmdb_with("tmdb_search_dark_knight_2008")
        query = ParsedQuery(
            media_type=MediaType.MOVIE,
            title="The Dark Knight",
            year=2008,
        )
        candidates = tmdb.search(query)
        assert candidates[1].title == "The Dark Knight Rises"
        assert candidates[1].year == 2012

    def test_movie_search_limit_honored(self) -> None:
        # Build a cassette for the no-year variant.
        from plex_matcher.http import Cassette

        cassette = Cassette(
            name="tmdb_search_no_year",
            entries=(
                {
                    "request": {
                        "method": "GET",
                        "url": "https://api.themoviedb.org/3/search/movie?api_key=test_key&query=The+Dark+Knight&page=1",
                    },
                    "response": {
                        "status_code": 200,
                        "headers": {},
                        "body": '{"results":[{"id":155,"title":"The Dark Knight","release_date":"2008-07-16","overview":"..."},{"id":411,"title":"The Dark Knight Rises","release_date":"2012-07-16","overview":"..."}]}',
                    },
                },
            ),
        )
        tmdb = TMDB(api_key="test_key", transport=CassetteTransport(cassette))
        query = ParsedQuery(media_type=MediaType.MOVIE, title="The Dark Knight")
        candidates = tmdb.search(query, limit=1)
        assert len(candidates) == 1

    def test_tv_search_dispatches_to_tv_endpoint(self) -> None:
        # We can reuse the movie cassette here: the transport will
        # raise because the URL doesn't match. Build a TV cassette
        # manually with one entry.
        from plex_matcher.http import Cassette

        cassette = Cassette(
            name="tv_test",
            entries=(
                {
                    "request": {
                        "method": "GET",
                        "url": "https://api.themoviedb.org/3/search/tv?api_key=test_key&query=Breaking+Bad&first_air_date_year=2008&page=1",
                    },
                    "response": {
                        "status_code": 200,
                        "headers": {},
                        "body": '{"results":[{"id":1396,"name":"Breaking Bad","first_air_date":"2008-01-20","overview":"..."}]}',
                    },
                },
            ),
        )
        tmdb = TMDB(api_key="test_key", transport=CassetteTransport(cassette))
        query = ParsedQuery(
            media_type=MediaType.SHOW,
            title="Breaking Bad",
            year=2008,
        )
        candidates = tmdb.search(query)
        assert len(candidates) == 1
        assert candidates[0].title == "Breaking Bad"
        assert candidates[0].year == 2008
        assert candidates[0].source == "tmdb"

    def test_search_401_raises_non_transient(self) -> None:
        tmdb = _tmdb_with("tmdb_unauthorized_401")
        query = ParsedQuery(media_type=MediaType.MOVIE, title="test", year=2000)
        with pytest.raises(SourceError, match="401") as exc_info:
            tmdb.search(query)
        assert exc_info.value.transient is False


# --- Lookup --------------------------------------------------------------


class TestTMDBLookup:
    def test_lookup_tmdb_id_returns_candidate(self) -> None:
        tmdb = _tmdb_with("tmdb_details_155")
        c = tmdb.lookup("155", kind="tmdb")
        assert c is not None
        assert c.title == "The Dark Knight"
        assert c.year == 2008
        assert c.runtime_minutes == 152
        assert "Action" in c.genres
        assert c.collection == "The Dark Knight Trilogy"
        assert c.external_ids["imdb"] == "tt0468569"

    def test_lookup_tmdb_id_404_returns_none(self) -> None:
        tmdb = _tmdb_with("tmdb_details_404")
        assert tmdb.lookup("99999999", kind="tmdb") is None

    def test_lookup_imdb_id_returns_candidate(self) -> None:
        tmdb = _tmdb_with("tmdb_find_by_imdb_tt0468569")
        c = tmdb.lookup("tt0468569", kind="imdb")
        assert c is not None
        assert c.title == "The Dark Knight"
        assert c.source_id == "155"

    def test_lookup_unsupported_kind_returns_none(self) -> None:
        tmdb = _tmdb_with("tmdb_details_155")
        assert tmdb.lookup("x", kind="rotten_tomatoes") is None


# --- Date parsing -------------------------------------------------------


class TestParseYear:
    def test_valid_date(self) -> None:
        assert _parse_year("2008-07-16") == 2008

    def test_empty(self) -> None:
        assert _parse_year("") is None

    def test_none(self) -> None:
        assert _parse_year(None) is None

    def test_garbage(self) -> None:
        assert _parse_year("not a date") is None
