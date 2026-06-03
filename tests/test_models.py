# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the immutable domain models in :mod:`plex_matcher.models`."""

from __future__ import annotations

import pytest

from plex_matcher import (
    EPISODE,
    MOVIE,
    Candidate,
    Hints,
    MatchKind,
    MatchResult,
    MediaType,
    NoMatch,
    ParsedQuery,
    Score,
)


class TestMediaType:
    def test_int_values_match_plex_codes(self) -> None:
        assert MediaType.MOVIE == 1
        assert MediaType.SHOW == 2
        assert MediaType.SEASON == 3
        assert MediaType.EPISODE == 4

    def test_from_int(self) -> None:
        assert MediaType.from_int(1) is MediaType.MOVIE
        assert MediaType.from_int(4) is MediaType.EPISODE

    def test_from_int_raises_on_unknown(self) -> None:
        with pytest.raises(ValueError, match="unknown media type code"):
            MediaType.from_int(99)

    def test_from_int_raises_on_zero(self) -> None:
        with pytest.raises(ValueError, match="unknown media type code"):
            MediaType.from_int(0)

    def test_serializes_as_int(self) -> None:
        """The int mixin lets us serialize/deserialize through JSON."""
        assert int(MediaType.MOVIE) == MOVIE
        assert int(MediaType.EPISODE) == EPISODE


class TestMatchKind:
    def test_three_kinds(self) -> None:
        kinds = {m.value for m in MatchKind}
        assert kinds == {"auto_match", "needs_user_pick", "no_match"}


class TestParsedQuery:
    def test_required_fields(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Inception")
        assert q.title == "Inception"
        assert q.year is None
        assert q.season is None
        assert q.episode is None
        assert q.imdb_id is None
        assert q.raw_filename is None

    def test_accepts_int_media_type_for_ergonomics(self) -> None:
        """Construction from a plain int (e.g. from JSON) coerces to MediaType."""
        q = ParsedQuery(media_type=MOVIE, title="Inception")
        assert q.media_type is MediaType.MOVIE

    def test_frozen(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Inception")
        with pytest.raises((AttributeError, Exception)):  # FrozenInstanceError on CPython
            q.title = "Tenet"  # type: ignore[misc]

    def test_frozen_slots(self) -> None:
        """slots=True means no __dict__; smaller, faster, frozen."""
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Inception")
        with pytest.raises(AttributeError):
            q.__dict__  # type: ignore[attr-defined]


class TestCandidate:
    def test_minimal(self) -> None:
        c = Candidate(source="tmdb", source_id="1", title="Tenet")
        assert c.year is None
        assert c.runtime_minutes is None
        assert c.genres == ()
        assert c.cast == ()
        assert c.external_ids == {}

    def test_has_external_id(self) -> None:
        c = Candidate(
            source="tmdb",
            source_id="1",
            title="X",
            external_ids={"imdb": "tt0468569"},
        )
        assert c.has_external_id("imdb") is True
        assert c.has_external_id("tmdb") is False

    def test_has_external_id_rejects_empty_string(self) -> None:
        c = Candidate(
            source="tmdb",
            source_id="1",
            title="X",
            external_ids={"imdb": ""},
        )
        assert c.has_external_id("imdb") is False

    def test_get_external_id(self) -> None:
        c = Candidate(
            source="tmdb",
            source_id="1",
            title="X",
            external_ids={"tmdb": "155"},
        )
        assert c.get_external_id("tmdb") == "155"
        assert c.get_external_id("imdb") is None


class TestScore:
    def test_total_zero_to_one(self) -> None:
        Score(total=0.0)
        Score(total=1.0)
        with pytest.raises(ValueError, match="must be 0-1"):
            Score(total=1.5)
        with pytest.raises(ValueError, match="must be 0-1"):
            Score(total=-0.1)

    def test_signal_validation(self) -> None:
        with pytest.raises(ValueError, match="signal 'title_sim' must be 0-1"):
            Score(total=0.5, field_signals={"title_sim": 1.5})

    def test_confirmations_non_negative(self) -> None:
        Score(total=0.5, cross_source_confirmations=3)
        with pytest.raises(ValueError, match=">= 0"):
            Score(total=0.5, cross_source_confirmations=-1)

    def test_default_confirmations(self) -> None:
        s = Score(total=0.5)
        assert s.cross_source_confirmations == 0
        assert s.field_signals == {}


class TestMatchResult:
    def test_to_match_requires_auto_match(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet")
        c = Candidate(source="tmdb", source_id="1", title="Tenet")
        s = Score(total=0.96)
        result = MatchResult(
            query=q,
            kind=MatchKind.AUTO_MATCH,
            winner=c,
            winner_score=s,
        )
        assert result.is_match is True
        m = result.to_match()
        assert m.winner is c
        assert m.score is s

    def test_to_match_raises_on_wrong_kind(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet")
        result = MatchResult(query=q, kind=MatchKind.NO_MATCH, reason="none")
        with pytest.raises(ValueError, match="kind=.*need kind=AUTO_MATCH"):
            result.to_match()

    def test_to_no_match(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet")
        result = MatchResult(
            query=q,
            kind=MatchKind.NEEDS_USER_PICK,
            reason="ambiguous",
        )
        nm = result.to_no_match()
        assert nm.reason == "ambiguous"
        assert nm.query is q

    def test_is_user_pick(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet")
        result = MatchResult(query=q, kind=MatchKind.NEEDS_USER_PICK)
        assert result.is_user_pick is True
        assert result.is_match is False


class TestNoMatchDefaultReason:
    def test_default_reason(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="X")
        nm = NoMatch(query=q)
        assert nm.reason == "no candidate met the weak threshold"


class TestHints:
    def test_all_none_default(self) -> None:
        h = Hints()
        assert h.imdb_id is None
        assert h.tmdb_id is None
        assert h.tvdb_id is None
        assert h.title is None
        assert h.year is None
        assert h.season is None
        assert h.episode is None

    def test_frozen(self) -> None:
        h = Hints(title="Tenet")
        with pytest.raises((AttributeError, Exception)):
            h.year = 2010  # type: ignore[misc]
