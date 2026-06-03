# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared pytest fixtures.

Keep this file thin. Anything that grows beyond fixtures (helpers,
factories) should go in ``tests/_factories.py`` so it's importable
without conftest's side effects.
"""

from __future__ import annotations

import pytest

from plex_matcher import Candidate, MediaType, ParsedQuery, Score


@pytest.fixture
def movie_query() -> ParsedQuery:
    """A representative movie query: 'The Dark Knight' (2008)."""
    return ParsedQuery(
        media_type=MediaType.MOVIE,
        title="The Dark Knight",
        year=2008,
        raw_filename="The.Dark.Knight.2008.1080p.BluRay.x264-YIFY.mkv",
    )


@pytest.fixture
def episode_query() -> ParsedQuery:
    """A representative TV episode query."""
    return ParsedQuery(
        media_type=MediaType.EPISODE,
        title="Adventure Time",
        season=5,
        episode=12,
        raw_filename="Adventure.Time.S05E12.720p.HDTV.x264-GROUP.mkv",
    )


@pytest.fixture
def dark_knight_candidate() -> Candidate:
    """The correct candidate for the movie_query fixture."""
    return Candidate(
        source="tmdb",
        source_id="155",
        title="The Dark Knight",
        year=2008,
        runtime_minutes=152,
        genres=("Action", "Crime", "Drama"),
        cast=("Christian Bale", "Heath Ledger", "Aaron Eckhart"),
        director="Christopher Nolan",
        collection="The Dark Knight Trilogy",
        external_ids={"imdb": "tt0468569", "tmdb": "155"},
    )


@pytest.fixture
def no_match_score() -> Score:
    """A score object with total 0.0 (for NoMatch-style tests)."""
    return Score(total=0.0, field_signals={}, cross_source_confirmations=0)
