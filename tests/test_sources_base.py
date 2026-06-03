# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.sources.base`."""

from __future__ import annotations

import pytest

from plex_matcher import (
    Candidate,
    FakeSource,
    MediaType,
    ParsedQuery,
    SourceError,
)
from plex_matcher.sources.base import source_applies


class TestFakeSource:
    def test_returns_canned_candidates(self) -> None:
        c = Candidate(source="fake", source_id="1", title="Tenet")
        source = FakeSource("fake", candidates_by_query={"tenet": (c,)})
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet")
        assert source.search(q) == [c]

    def test_unknown_query_returns_empty(self) -> None:
        source = FakeSource("fake")
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Unknown")
        assert source.search(q) == []

    def test_limit_truncates(self) -> None:
        candidates = tuple(
            Candidate(source="fake", source_id=str(i), title=f"X{i}") for i in range(5)
        )
        source = FakeSource("fake", candidates_by_query={"x": candidates})
        q = ParsedQuery(media_type=MediaType.MOVIE, title="X")
        assert len(source.search(q, limit=2)) == 2

    def test_raise_on_search(self) -> None:
        source = FakeSource("fake", raise_on_search=SourceError("fake", "kaboom"))
        q = ParsedQuery(media_type=MediaType.MOVIE, title="X")
        with pytest.raises(SourceError, match="kaboom"):
            source.search(q)

    def test_lookup_is_noop(self) -> None:
        source = FakeSource("fake")
        assert source.lookup("tt0468569", kind="imdb") is None

    def test_satisfies_source_protocol(self) -> None:
        """FakeSource should be usable wherever a Source is expected."""
        source: object = FakeSource("fake")
        assert isinstance(source, type(FakeSource("dummy")))  # type check
        # Direct protocol check:
        from plex_matcher.sources.base import Source

        assert isinstance(source, Source)


class TestSourceApplies:
    def test_tmdb_always_applies(self) -> None:
        for mt in MediaType:
            assert source_applies("tmdb", ParsedQuery(media_type=mt, title="X")) is True

    def test_omdb_always_applies(self) -> None:
        for mt in MediaType:
            assert source_applies("omdb", ParsedQuery(media_type=mt, title="X")) is True

    def test_tvdb_applies_to_tv(self) -> None:
        for mt in (MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE):
            assert source_applies("tvdb", ParsedQuery(media_type=mt, title="X")) is True

    def test_tvdb_does_not_apply_to_movies(self) -> None:
        assert source_applies("tvdb", ParsedQuery(media_type=MediaType.MOVIE, title="X")) is False

    def test_musicbrainz_applies_to_music_types(self) -> None:
        for mt in (MediaType.ARTIST, MediaType.ALBUM, MediaType.TRACK):
            assert source_applies("musicbrainz", ParsedQuery(media_type=mt, title="X")) is True
        for mt in (MediaType.MOVIE, MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE):
            assert source_applies("musicbrainz", ParsedQuery(media_type=mt, title="X")) is False

    def test_unknown_source_applies_conservatively(self) -> None:
        assert source_applies("unknown", ParsedQuery(media_type=MediaType.MOVIE, title="X")) is True
