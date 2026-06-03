# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.scoring.fields`."""

from __future__ import annotations

from plex_matcher import Candidate, MediaType, ParsedQuery
from plex_matcher.scoring.fields import (
    cast_overlap,
    collection_match,
    external_id_bonus,
    runtime_match,
    score_field_signals,
    title_similarity,
    year_match,
)


class TestTitleSimilarity:
    def test_identical_titles(self) -> None:
        assert title_similarity("The Dark Knight", "The Dark Knight") == 1.0

    def test_identical_after_normalization(self) -> None:
        """Scene-release format vs clean title should still be 1.0 after normalize."""
        assert (
            title_similarity(
                "The.Dark.Knight.2008.1080p.BluRay.x264-YIFY",
                "The Dark Knight",
            )
            == 1.0
        )

    def test_case_insensitive(self) -> None:
        assert title_similarity("the dark knight", "The Dark Knight") == 1.0

    def test_article_reordered(self) -> None:
        """'The Dark Knight' vs 'Dark Knight, The' — the article-stripped
        form is 'dark knight' for the first, but 'dark knight, the' for
        the second (trailing article is NOT stripped). They share all
        tokens so token-set is 1.0; substring containment also fires
        because the loose-normalized form of one contains the other.
        Result: high but not 1.0.
        """
        score = title_similarity("The Dark Knight", "Dark Knight, The")
        assert score > 0.7
        assert score < 1.0

    def test_completely_different(self) -> None:
        score = title_similarity("The Matrix", "Forrest Gump")
        assert score < 0.3

    def test_substring_match(self) -> None:
        """'Dark Knight' is a substring of 'The Dark Knight Rises'."""
        score = title_similarity("Dark Knight", "The Dark Knight Rises")
        assert score > 0.5  # Levenshtein + token-set + substring (all high)

    def test_typo_tolerated(self) -> None:
        """'Dark Knyght' vs 'Dark Knight' — Soundex matches the first word."""
        score = title_similarity("Dark Knyght", "Dark Knight")
        # The Levenshtein/token-set signals carry most of the weight, and
        # the first-word soundex is identical (D500), so we should be high.
        assert score > 0.5

    def test_empty_inputs(self) -> None:
        assert title_similarity("", "X") == 0.0
        assert title_similarity("X", "") == 0.0
        assert title_similarity("", "") == 0.0

    def test_diacritics_normalized(self) -> None:
        """'Amelie' vs 'Amélie' should match after diacritics are stripped."""
        score = title_similarity("Amelie", "Amélie")
        assert score > 0.9


class TestYearMatch:
    def test_exact_match(self) -> None:
        assert year_match(2008, 2008) == 1.0

    def test_off_by_one(self) -> None:
        assert year_match(2008, 2009) == 0.5

    def test_off_by_two(self) -> None:
        assert year_match(2008, 2010) == 0.0

    def test_none_returns_zero(self) -> None:
        assert year_match(None, 2008) == 0.0
        assert year_match(2008, None) == 0.0
        assert year_match(None, None) == 0.0


class TestRuntimeMatch:
    def test_exact(self) -> None:
        assert runtime_match(120, 120) == 1.0

    def test_within_5_min(self) -> None:
        assert runtime_match(120, 124) == 1.0
        assert runtime_match(120, 116) == 1.0

    def test_within_15_min(self) -> None:
        assert runtime_match(120, 130) == 0.5
        assert runtime_match(120, 110) == 0.5

    def test_outside_15_min(self) -> None:
        assert runtime_match(120, 140) == 0.0

    def test_none_returns_zero(self) -> None:
        assert runtime_match(None, 120) == 0.0
        assert runtime_match(120, None) == 0.0


class TestCollectionMatch:
    def test_same_collection(self) -> None:
        assert collection_match("The Dark Knight Trilogy", "The Dark Knight Trilogy") == 1.0

    def test_case_insensitive(self) -> None:
        assert collection_match("dark knight trilogy", "DARK KNIGHT TRILOGY") == 1.0

    def test_different_collections(self) -> None:
        assert collection_match("Marvel Cinematic Universe", "DC Extended Universe") == 0.0

    def test_none_returns_zero(self) -> None:
        assert collection_match(None, "X") == 0.0
        assert collection_match("X", None) == 0.0


class TestCastOverlap:
    def test_identical_cast(self) -> None:
        cast = ("Christian Bale", "Heath Ledger")
        assert cast_overlap(cast, cast) == 1.0

    def test_partial_overlap(self) -> None:
        a = ("Christian Bale", "Heath Ledger", "Aaron Eckhart")
        b = ("Christian Bale", "Tom Hardy")
        # intersection=1, union=4, jaccard=0.25
        assert cast_overlap(a, b) == 0.25

    def test_no_overlap(self) -> None:
        assert cast_overlap(("A", "B"), ("C", "D")) == 0.0

    def test_none_or_empty(self) -> None:
        assert cast_overlap(None, ("A",)) == 0.0
        assert cast_overlap(("A",), None) == 0.0
        assert cast_overlap((), ("A",)) == 0.0


class TestExternalIdBonus:
    def _q(self, imdb_id: str | None = None) -> ParsedQuery:
        return ParsedQuery(media_type=MediaType.MOVIE, title="Tenet", imdb_id=imdb_id)

    def _c(self, external_ids: dict[str, str]) -> Candidate:
        return Candidate(source="tmdb", source_id="1", title="Tenet", external_ids=external_ids)

    def test_imdb_match(self) -> None:
        q = self._q(imdb_id="tt0468569")
        c = self._c({"imdb": "tt0468569"})
        # 0.5 raw signal * 1.0 (imdb weight) = 0.5
        assert external_id_bonus(q, c) == 0.5

    def test_imdb_mismatch(self) -> None:
        q = self._q(imdb_id="tt0468569")
        c = self._c({"imdb": "tt9999999"})
        assert external_id_bonus(q, c) == 0.0

    def test_no_query_id(self) -> None:
        q = self._q(imdb_id=None)
        c = self._c({"imdb": "tt0468569"})
        assert external_id_bonus(q, c) == 0.0

    def test_no_candidate_ids(self) -> None:
        q = self._q(imdb_id="tt0468569")
        c = self._c({})
        assert external_id_bonus(q, c) == 0.0


class TestScoreFieldSignals:
    def test_returns_all_signals(self) -> None:
        q = ParsedQuery(media_type=MediaType.MOVIE, title="The Dark Knight", year=2008)
        c = Candidate(
            source="tmdb",
            source_id="155",
            title="The Dark Knight",
            year=2008,
            runtime_minutes=152,
            collection="The Dark Knight Trilogy",
            external_ids={"imdb": "tt0468569"},
        )
        signals = score_field_signals(q, c)
        assert "title_sim" in signals
        assert "year_match" in signals
        assert "runtime_match" in signals
        assert "collection_match" in signals
        assert "cast_overlap" in signals
        assert "external_id_bonus" in signals
        # All values in [0, 1]
        for v in signals.values():
            assert 0.0 <= v <= 1.0
