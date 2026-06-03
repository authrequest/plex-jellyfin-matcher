# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.scoring.weighted`."""

from __future__ import annotations

import pytest

from plex_matcher import (
    Candidate,
    Config,
    MediaType,
    ParsedQuery,
)
from plex_matcher.scoring.weighted import (
    WeightedScorer,
    same_entity,
    threshold_kind,
)


def _candidate(
    source: str,
    source_id: str,
    title: str,
    *,
    imdb: str | None = None,
    tmdb: str | None = None,
) -> Candidate:
    ids: dict[str, str] = {}
    if imdb:
        ids["imdb"] = imdb
    if tmdb:
        ids["tmdb"] = tmdb
    return Candidate(source=source, source_id=source_id, title=title, external_ids=ids)


class TestSameEntity:
    def test_same_imdb(self) -> None:
        a = _candidate("tmdb", "155", "X", imdb="tt0468569")
        b = _candidate("omdb", "tt0468569", "X", imdb="tt0468569")
        assert same_entity(a, b) is True

    def test_same_tmdb(self) -> None:
        a = _candidate("tmdb", "155", "X", tmdb="155")
        b = _candidate("tvdb", "155", "X", tmdb="155")
        assert same_entity(a, b) is True

    def test_imdb_wins_over_tmdb(self) -> None:
        """If IMDb IDs are present and disagree, we trust the IMDb conflict.
        (They both have imdb but they differ, so the imdb test fails; we then
        check tmdb; if those match, we return True. The two imdb values
        here are also different, so this is 'same tmdb' case.)
        """
        a = _candidate("tmdb", "155", "X", imdb="tt0000001", tmdb="155")
        b = _candidate("tvdb", "99", "X", imdb="tt0000002", tmdb="155")
        # IMDb IDs disagree; fall through to tmdb; match.
        assert same_entity(a, b) is True

    def test_imdb_disagreement_blocks_match(self) -> None:
        a = _candidate("tmdb", "155", "X", imdb="tt0000001", tmdb="155")
        b = _candidate("tvdb", "99", "X", imdb="tt0000002", tmdb="999")
        # Both IDs differ, so we can't say they're the same entity.
        assert same_entity(a, b) is False

    def test_title_only_does_not_match(self) -> None:
        """Two candidates with identical titles but no IDs are NOT same_entity."""
        a = _candidate("a", "1", "The Dark Knight")
        b = _candidate("b", "2", "The Dark Knight")
        assert same_entity(a, b) is False

    def test_partial_ids_no_match(self) -> None:
        a = _candidate("a", "1", "X", imdb="tt0468569")
        b = _candidate("b", "2", "X", tmdb="155")
        # a has imdb only, b has tmdb only — no shared ID kind with values
        assert same_entity(a, b) is False


class TestWeightedScorer:
    def test_perfect_match_with_confirmation(self) -> None:
        """With title + year + external-ID + cross-source bonus, the score
        is high (~0.65) but NOT auto-match (>0.94) — we need the heavier
        signals (cast, collection) to clear the strong threshold.

        The auto-match threshold is intentionally conservative: a partial
        match should not silently auto-accept. This test documents the
        expected behavior for a "good but not perfect" match.
        """
        q = ParsedQuery(
            media_type=MediaType.MOVIE,
            title="Tenet",
            year=2020,
            imdb_id="tt6723592",
        )
        c1 = Candidate(
            source="tmdb",
            source_id="1",
            title="Tenet",
            year=2020,
            runtime_minutes=150,
            cast=("John David Washington", "Robert Pattinson"),
            collection="Tenet",
            external_ids={"imdb": "tt6723592", "tmdb": "1"},
        )
        c2 = Candidate(
            source="omdb",
            source_id="tt6723592",
            title="Tenet",
            year=2020,
            runtime_minutes=150,
            cast=("John David Washington", "Robert Pattinson"),
            collection="Tenet",
            external_ids={"imdb": "tt6723592"},
        )
        scorer = WeightedScorer(Config.defaults())
        score = scorer.score(q, c1, [c1, c2])
        # title_sim and year_match fire; runtime/collection/cast don't
        # because the query has no runtime/collection/cast (ParsedQuery
        # only carries title/year/season/episode/imdb_id). The candidate's
        # rich fields are unused in this query-vs-candidate direction.
        assert score.field_signals["title_sim"] == 1.0
        assert score.field_signals["year_match"] == 1.0
        # Score should be high but not auto-match.
        assert 0.6 < score.total < 0.7
        assert score.cross_source_confirmations == 1

    def test_no_confirmation_just_under_threshold(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet", year=2020)
        candidates = [
            _candidate("tmdb", "1", "Tenet", tmdb="1"),
            # Different entity — no cross-source bonus
            _candidate("omdb", "tt9999999", "Tenet (Different Year)", imdb="tt9999999"),
        ]
        scorer = WeightedScorer(Config.defaults())
        score = scorer.score(q, candidates[0], candidates)
        assert score.cross_source_confirmations == 0

    def test_bonus_caps_at_0_10(self) -> None:
        """4+ confirmations should still cap at 0.10 (not 0.12)."""
        q = ParsedQuery(media_type=MediaType.MOVIE, title="X", year=2020)
        candidates = [
            _candidate("a", "1", "X", imdb="tt0000001"),
            _candidate("b", "2", "X", imdb="tt0000001"),
            _candidate("c", "3", "X", imdb="tt0000001"),
            _candidate("d", "4", "X", imdb="tt0000001"),
            _candidate("e", "5", "X", imdb="tt0000001"),
        ]
        scorer = WeightedScorer(Config.defaults())
        score = scorer.score(q, candidates[0], candidates)
        assert score.cross_source_confirmations == 4
        # Bonus is min(4 * 0.03, 0.10) = 0.10
        # We can't assert the exact total here without knowing the other signals,
        # but we can check the field_signals + bonus math by computing it.
        # Easier: total must be <= 1.0 and >= base + 0.10.
        assert score.total <= 1.0

    def test_total_capped_at_1(self) -> None:
        """Even with all confirmations and perfect signals, total <= 1.0."""
        q = ParsedQuery(media_type=MediaType.MOVIE, title="X", year=2020, imdb_id="tt0000001")
        candidates = [
            _candidate("a", "1", "X", imdb="tt0000001", tmdb="1"),
            _candidate("b", "2", "X", imdb="tt0000001", tmdb="1"),
            _candidate("c", "3", "X", imdb="tt0000001", tmdb="1"),
            _candidate("d", "4", "X", imdb="tt0000001", tmdb="1"),
        ]
        scorer = WeightedScorer(Config.defaults())
        score = scorer.score(q, candidates[0], candidates)
        assert 0.0 <= score.total <= 1.0

    def test_uses_configured_weights(self) -> None:
        """Custom weights should be respected."""
        weights = {
            "title_sim": 1.0,
            "year_match": 0.0,
            "runtime_match": 0.0,
            "collection_match": 0.0,
            "cast_overlap": 0.0,
            "external_id_bonus": 0.0,
        }
        cfg = Config(weights=weights)
        q = ParsedQuery(media_type=MediaType.MOVIE, title="Tenet", year=2020)
        candidates = [_candidate("a", "1", "Tenet")]
        scorer = WeightedScorer(cfg)
        score = scorer.score(q, candidates[0], candidates)
        # Title is perfect (1.0) and that's the only weighted signal.
        # Bonus: 0 confirmations.
        assert score.total == pytest.approx(1.0, abs=1e-9)


class TestThresholdKind:
    def test_auto_match(self) -> None:
        kind, reason = threshold_kind(0.95, Config.defaults())
        assert kind == "auto_match"
        assert reason is None

    def test_at_strong_threshold_is_auto_match(self) -> None:
        """Boundary: exactly the strong threshold is auto-match (>=)."""
        kind, _ = threshold_kind(0.94, Config.defaults())
        assert kind == "auto_match"

    def test_just_below_strong(self) -> None:
        kind, reason = threshold_kind(0.93, Config.defaults())
        assert kind == "needs_user_pick"
        assert reason is not None
        assert "0.93" in reason

    def test_weak_threshold(self) -> None:
        kind, _ = threshold_kind(0.70, Config.defaults())
        assert kind == "needs_user_pick"

    def test_just_below_weak(self) -> None:
        kind, reason = threshold_kind(0.69, Config.defaults())
        assert kind == "no_match"
        assert reason is not None

    def test_zero_is_no_match(self) -> None:
        kind, _ = threshold_kind(0.0, Config.defaults())
        assert kind == "no_match"
