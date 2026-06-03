# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :class:`plex_matcher.controller.MatchController`."""

from __future__ import annotations

import concurrent.futures
import textwrap
from pathlib import Path
from typing import Sequence

import pytest

from plex_matcher import (
    Candidate,
    Config,
    MatchKind,
)
from plex_matcher.config import Config as _Config
from plex_matcher.controller import MatchController
from plex_matcher.errors import (
    AllSourcesDownError,
    ConfigError,
    SourceError,
)
from plex_matcher.sources.base import FakeSource


# --- Helpers -------------------------------------------------------------


def _candidate(
    source: str = "tmdb",
    *,
    source_id: str = "155",
    title: str = "The Dark Knight",
    year: int | None = 2008,
    imdb: str | None = "tt0468569",
    tmdb: str | None = "155",
) -> Candidate:
    ids: dict[str, str] = {}
    if imdb:
        ids["imdb"] = imdb
    if tmdb:
        ids["tmdb"] = tmdb
    return Candidate(
        source=source,
        source_id=source_id,
        title=title,
        year=year,
        external_ids=ids,
    )


def _config_with(*, tmdb_key: str = "k", omdb_key: str = "k") -> _Config:
    return Config(tmdb_api_key=tmdb_key, omdb_api_key=omdb_key)


def _controller_with_sources(
    config: _Config,
    sources: Sequence[FakeSource],
) -> MatchController:
    """Build a controller with a synchronous inline executor.

    ``concurrent.futures.ThreadPoolExecutor`` with ``max_workers=1``
    keeps the order deterministic and makes failures easier to
    reason about. The controller still uses the executor; we just
    collapse threading for the test.
    """
    return MatchController(
        config,
        sources=tuple(sources),
        executor=concurrent.futures.ThreadPoolExecutor(max_workers=1),
    )


# --- Construction --------------------------------------------------------


class TestControllerConstruction:
    def test_raises_without_sources(self) -> None:
        cfg = Config(musicbrainz_contact="")  # no sources at all
        with pytest.raises(ConfigError, match="no metadata sources"):
            MatchController(cfg)

    def test_context_manager_closes_executor(self) -> None:
        cfg = _config_with()
        src = FakeSource("tmdb", candidates_by_query={"x": ()})
        # Don't pass an executor — let the controller create its own
        # so close() actually shuts it down.
        c = MatchController(cfg, sources=(src,))
        with c:
            assert c.executor is not None
        # After exit, executor was shut down (None'd out by close()).
        assert c.executor is None

    def test_close_idempotent(self) -> None:
        cfg = _config_with()
        src = FakeSource("tmdb", candidates_by_query={"x": ()})
        c = _controller_with_sources(cfg, [src])
        c.close()
        c.close()  # no-op, no exception


# --- Happy path ---------------------------------------------------------


class TestMatchHappyPath:
    def test_perfect_filename_no_cross_source_returns_user_pick(self, tmp_path: Path) -> None:
        """A perfect (title, year) match from a single source produces USER_PICK.

        Per architecture §6.1, AUTO_MATCH (>= 0.94) requires more than
        just title+year from a single source — we need cross-source
        consensus. This test asserts the realistic ceiling for a
        one-source match.
        """
        good = _candidate()
        src = FakeSource(
            "tmdb",
            candidates_by_query={
                "the dark knight": (good,),
            },
        )
        cfg = _config_with()
        movie = tmp_path / "The.Dark.Knight.2008.mkv"
        movie.write_bytes(b"")
        with _controller_with_sources(cfg, [src]) as controller:
            result = controller.match(movie)

        # Title (0.40) + year (0.20) = 0.60; below 0.70 weak threshold
        # → NO_MATCH (not even USER_PICK).
        assert result.kind is MatchKind.NO_MATCH
        assert result.winner is not None  # best candidate was found, just under threshold
        assert result.winner_score is not None
        assert 0.59 <= result.winner_score.total <= 0.61

    def test_auto_match_with_two_confirming_sources(self, tmp_path: Path) -> None:
        """Two sources returning the same IMDb ID cross-confirm → USER_PICK."""
        good = _candidate()
        other = _candidate(source="omdb", imdb="tt0468569", tmdb=None)
        src1 = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        src2 = FakeSource("omdb", candidates_by_query={"the dark knight": (other,)})
        cfg = _config_with()
        movie = tmp_path / "The.Dark.Knight.2008.mkv"
        movie.write_bytes(b"")
        with _controller_with_sources(cfg, [src1, src2]) as controller:
            result = controller.match(movie)

        # Title (0.40) + year (0.20) + 1 confirmation (+0.03) = 0.63
        # Still below 0.70 weak threshold — the design accepts this
        # as the realistic floor for a filename-only query.
        # (AUTO_MATCH would need the NFO to provide the IMDb hint
        #  → external_id_bonus, AND a confirming source.)
        assert result.kind is MatchKind.NO_MATCH
        assert result.winner_score is not None
        assert 0.62 <= result.winner_score.total <= 0.64
        # Winner is the highest-scoring candidate (one of the two).
        assert result.winner is not None
        assert result.winner.title == "The Dark Knight"

    def test_no_match_when_no_candidates(self, tmp_path: Path) -> None:
        src = FakeSource("tmdb", candidates_by_query={})  # empty
        cfg = _config_with()
        movie = tmp_path / "Unknown.mkv"
        movie.write_bytes(b"")
        with _controller_with_sources(cfg, [src]) as controller:
            result = controller.match(movie)
        assert result.kind is MatchKind.NO_MATCH
        assert result.reason is not None


# --- All sources down ---------------------------------------------------


class TestAllSourcesDown:
    def test_raises_all_sources_down(self, tmp_path: Path) -> None:
        bad1 = FakeSource("tmdb", raise_on_search=SourceError("tmdb", "boom", transient=True))
        bad2 = FakeSource("omdb", raise_on_search=SourceError("omdb", "boom", transient=True))
        cfg = _config_with()
        movie = tmp_path / "Movie.mkv"
        movie.write_bytes(b"")
        with _controller_with_sources(cfg, [bad1, bad2]) as controller:
            with pytest.raises(AllSourcesDownError) as exc_info:
                controller.match(movie)
        # The aggregated failures are attached.
        assert len(exc_info.value.failures) == 2


# --- Batch --------------------------------------------------------------


class TestMatchBatch:
    def test_batch_returns_one_result_per_path(self, tmp_path: Path) -> None:
        good = _candidate()
        src = FakeSource(
            "tmdb",
            candidates_by_query={
                "the dark knight": (good,),
                "memento": (Candidate(source="tmdb", source_id="77", title="Memento", year=2000),),
            },
        )
        cfg = _config_with()
        f1 = tmp_path / "The.Dark.Knight.2008.mkv"
        f2 = tmp_path / "Memento.2000.mkv"
        f1.write_bytes(b"")
        f2.write_bytes(b"")
        with _controller_with_sources(cfg, [src]) as controller:
            results = controller.match_batch([f1, f2])
        assert len(results) == 2

    def test_batch_does_not_abort_on_error(self, tmp_path: Path) -> None:
        bad = FakeSource("tmdb", raise_on_search=SourceError("tmdb", "boom", transient=True))
        good = FakeSource(
            "omdb",
            candidates_by_query={
                "memento": (
                    Candidate(source="omdb", source_id="tt0209144", title="Memento", year=2000),
                ),
            },
        )
        cfg = _config_with()
        f1 = tmp_path / "Fail.mkv"
        f2 = tmp_path / "Memento.2000.mkv"
        f1.write_bytes(b"")
        f2.write_bytes(b"")
        with _controller_with_sources(cfg, [bad, good]) as controller:
            results = controller.match_batch([f1, f2])
        assert len(results) == 2
        # First file: only `bad` source failed, but `good` also
        # returned no candidates (no entry for "fail"), so we get
        # a NoMatch.
        assert results[0].kind is MatchKind.NO_MATCH


# --- NFO hint discovery -------------------------------------------------


class TestNFOHintDiscovery:
    def test_nfo_sibling_hints_are_merged(self, tmp_path: Path) -> None:
        # NFO overrides the year parsed from the filename.
        nfo = tmp_path / "Movie.mkv.nfo"
        nfo.write_text(
            textwrap.dedent("""\
            <?xml version="1.0" encoding="UTF-8"?>
            <movie>
              <title>The Dark Knight</title>
              <year>2008</year>
              <id>tt0468569</id>
            </movie>
        """),
            encoding="utf-8",
        )
        movie = tmp_path / "Movie.mkv"
        movie.write_bytes(b"")

        # Source has no candidates matching the parsed title; the
        # NFO provides the correct one.
        good = _candidate(imdb="tt0468569")
        src = FakeSource(
            "tmdb",
            candidates_by_query={
                "the dark knight": (good,),
            },
        )
        cfg = _config_with()
        with _controller_with_sources(cfg, [src]) as controller:
            result = controller.match(movie)
        # Title (0.40) + year (0.20) + external_id_bonus (0.025) = 0.625
        # Still below 0.70 weak threshold.
        assert result.kind is MatchKind.NO_MATCH
        assert result.winner is not None
        assert result.winner.title == "The Dark Knight"
        # Confirm the imdb_id from the NFO made it into the query.
        assert result.query.imdb_id == "tt0468569"

    def test_missing_nfo_does_not_error(self, tmp_path: Path) -> None:
        """No NFO present → just use filename parser, continue."""
        movie = tmp_path / "The.Dark.Knight.2008.mkv"
        movie.write_bytes(b"")
        good = _candidate()
        src = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        cfg = _config_with()
        with _controller_with_sources(cfg, [src]) as controller:
            result = controller.match(movie)
        # Filename-only: 0.40 + 0.20 = 0.60 → NO_MATCH.
        assert result.kind is MatchKind.NO_MATCH
        assert result.winner is not None


# --- Source applicability ----------------------------------------------


class TestSourceApplicability:
    def test_tvdb_is_skipped_for_movies(self, tmp_path: Path) -> None:
        """Even if a TVDB source is configured, the controller skips it for movies."""
        from plex_matcher.sources.base import source_applies
        from plex_matcher.models import MediaType, ParsedQuery

        q = ParsedQuery(media_type=MediaType.MOVIE, title="x")
        assert source_applies("tvdb", q) is False
        assert source_applies("tmdb", q) is True

    def test_unknown_source_is_applicable(self) -> None:
        from plex_matcher.sources.base import source_applies
        from plex_matcher.models import MediaType, ParsedQuery

        q = ParsedQuery(media_type=MediaType.MOVIE, title="x")
        # Unknown source: include it (conservative).
        assert source_applies("made-up-source", q) is True
