# SPDX-License-Identifier: AGPL-3.0-or-later
"""Top-level match orchestration.

:class:`MatchController` is the single composition root for the
matching engine. It wires together the parser, hints, source fan-out,
scorer, and threshold gate. Callers (CLI, HTTP service, Jellyfin
plugin) get one method — :meth:`MatchController.match` — that takes a
file path and returns a :class:`~plex_matcher.models.MatchResult`.

Pipeline
--------

::

    file path
       │
       ▼
    FilenameParser  ──►  ParsedQuery  ──►  HintsParser.merge
                                                   │
                                                   ▼
                                          ParsedQuery (merged)
                                                   │
                       ┌───────────────────────────┼───────────────────────────┐
                       ▼                           ▼                           ▼
                  Source.search ×N (thread-pool fan-out)
                       │                           │                           │
                       └───────────────┬───────────┘
                                       ▼
                                list[Candidate]
                                       │
                                       ▼
                              WeightedScorer.score
                                       │
                                       ▼
                              threshold_kind gate
                                       │
                                       ▼
                                MatchResult
"""

from __future__ import annotations

import concurrent.futures
import logging
from pathlib import Path
from typing import Any, Sequence

from .config import Config
from .errors import AllSourcesDownError, MatchError, SourceError
from .models import (
    Candidate,
    Hints,
    MatchKind,
    MatchResult,
    MediaType,
    ParsedQuery,
    Score,
)
from .parser.filename import FilenameParser
from .parser.hints import HintsParser
from .scoring.weighted import WeightedScorer, threshold_kind
from .sources.base import Source, source_applies

_log = logging.getLogger(__name__)


#: Media types that should look for a tvshow.nfo in the parent folder.
_TV_LIKE: frozenset[MediaType] = frozenset({MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE})


class MatchController:
    """Orchestrates a single file-path → :class:`MatchResult` pipeline.

    Args:
        config: A :class:`~plex_matcher.config.Config` instance.
            ``config.configured_sources()`` selects which sources to
            query; if empty, :class:`MatchError` is raised at
            construction time.
        parser: Optional :class:`FilenameParser` (default: a fresh one).
        hints_parser: Optional :class:`HintsParser` (default: a fresh one).
        scorer: Optional :class:`WeightedScorer` (default: built from config).
        sources: Optional explicit list of :class:`Source` instances
            (default: built from ``config.configured_sources()``).
            The explicit list is the test seam — tests pass a
            :class:`FakeSource` (or a real source with a
            :class:`CassetteTransport`) instead of an API-key-built
            client.
        executor: Optional thread-pool executor (default:
            :class:`concurrent.futures.ThreadPoolExecutor` sized to
            ``min(len(sources), 8)``). Tests can pass a synchronous
            executor (e.g. ``concurrent.futures.ThreadPoolExecutor(max_workers=1)``
            or a custom inline executor) to keep threading deterministic.

    Thread-safety
    -------------
    Stateless after construction. The thread-pool is created in
    :meth:`__init__` and shut down in :meth:`close`. For one-off use,
    use the controller as a context manager (``with``).
    """

    def __init__(
        self,
        config: Config,
        *,
        parser: FilenameParser | None = None,
        hints_parser: HintsParser | None = None,
        scorer: WeightedScorer | None = None,
        sources: Sequence[Source] | None = None,
        executor: concurrent.futures.Executor | None = None,
    ) -> None:
        config.requires_at_least_one_source()
        self.config = config
        self.parser = parser if parser is not None else FilenameParser()
        self.hints_parser = hints_parser if hints_parser is not None else HintsParser()
        self.scorer = scorer if scorer is not None else WeightedScorer(config=config)

        # Build the source list. If a list was passed in, use it
        # verbatim (test seam). Otherwise, instantiate clients from
        # config (lazy: only if a key is set).
        if sources is not None:
            self.sources: tuple[Source, ...] = tuple(sources)
        else:
            self.sources = _build_default_sources(config)

        # Thread-pool for fan-out. ``executor=None`` → create a
        # default one (sized to sources). Tests pass an explicit
        # executor to avoid leaking threads.
        self._executor_provided = executor is not None
        self.executor: concurrent.futures.Executor = (
            executor
            if executor is not None
            else concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(self.sources), 8),
                thread_name_prefix="plex-matcher",
            )
        )

    # --- Lifecycle -------------------------------------------------------

    def close(self) -> None:
        """Shut down the thread-pool. Safe to call multiple times."""
        if not self._executor_provided and self.executor is not None:
            self.executor.shutdown(wait=True)
            self.executor = None  # type: ignore[assignment]

    def __enter__(self) -> MatchController:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __del__(self) -> None:
        # Best-effort cleanup. Don't raise from __del__.
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    # --- Public API ------------------------------------------------------

    def match(self, file_path: str | Path) -> MatchResult:
        """Run the full match pipeline for a single file.

        Args:
            file_path: Path to a video file (used for parsing). NFO
                sidecar files (``<file>.nfo`` or
                ``<filename>.nfo``) are auto-discovered and merged as
                hints with the highest priority.

        Returns:
            A :class:`MatchResult`. Callers inspect ``result.kind``:
            :attr:`MatchKind.AUTO_MATCH` → winner accepted;
            :attr:`MatchKind.NEEDS_USER_PICK` → alternatives available;
            :attr:`MatchKind.NO_MATCH` → nothing usable.

        Raises:
            AllSourcesDownError: every configured source raised a
                :class:`SourceError` with ``transient=True`` (or a
                network failure). The aggregated failures are
                attached to the exception.
        """
        path = Path(file_path)
        query = self._parse(path)
        candidates, transient_failures = self._fan_out_search(query)
        return self._gate(query, candidates, transient_failures)

    def match_query(self, query: ParsedQuery) -> MatchResult:
        """Run the match pipeline for a pre-built :class:`ParsedQuery`.

        Skips filename parsing and NFO discovery. Used by the HTTP
        service's Plex-compat endpoint (Plex sends us a structured
        query, not a file path).
        """
        candidates, transient_failures = self._fan_out_search(query)
        return self._gate(query, candidates, transient_failures)

    def match_batch(
        self,
        file_paths: Sequence[str | Path],
    ) -> list[MatchResult]:
        """Run :meth:`match` for each path, returning a list of results.

        Failures in one file do not abort the batch. Per-file
        exceptions are caught and converted to
        :class:`MatchResult` with ``kind=NO_MATCH`` and
        ``reason`` set to the error string.
        """
        results: list[MatchResult] = []
        for p in file_paths:
            try:
                results.append(self.match(p))
            except (AllSourcesDownError, MatchError) as exc:
                _log.warning("match failed for %s: %s", p, exc)
                # Synthesize a NoMatch result so the batch stays
                # well-typed. We don't have a query here, so use
                # a minimal stub from the path stem.
                stub_query = _query_from_path_stem(Path(p))
                results.append(
                    MatchResult(
                        query=stub_query,
                        kind=MatchKind.NO_MATCH,
                        reason=f"error: {exc}",
                    )
                )
        return results

    # --- Pipeline stages -------------------------------------------------

    def _parse(self, path: Path) -> ParsedQuery:
        """Stage 1: parse filename + discover NFO hints."""
        from_query = self.parser.parse(path.name)
        filename_hints = _query_to_hints(from_query)
        nfo_hints = self._discover_nfo_hints(path, from_query)
        if nfo_hints is None:
            return from_query
        merged = self.hints_parser.merge(
            nfo=nfo_hints,
            filename=filename_hints,
        )
        # Apply the merged hints back onto the parsed query.
        return _apply_hints(from_query, merged)

    def _discover_nfo_hints(
        self,
        path: Path,
        base_query: ParsedQuery,
    ) -> Hints | None:
        """Look for an NFO file in standard Plex/Jellyfin locations.

        Search order:
        1. ``<file>.nfo``  (sibling, e.g. ``Movie.mkv.nfo``)
        2. ``<filename>.nfo``  (same dir, same stem)
        3. ``tvshow.nfo`` / ``show.nfo`` (folder-level, for TV)
        4. ``movie.nfo`` (folder-level, for movies)
        """
        candidates = [
            path.with_suffix(path.suffix + ".nfo"),
            path.with_suffix(".nfo"),
        ]
        if base_query.media_type in _TV_LIKE:
            candidates.append(path.parent / "tvshow.nfo")
            candidates.append(path.parent / "show.nfo")
        else:
            candidates.append(path.parent / "movie.nfo")

        for nfo_path in candidates:
            if nfo_path.is_file():
                try:
                    return self.hints_parser.from_nfo(nfo_path)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("failed to parse NFO %s: %s", nfo_path, exc)
                    continue
        return None

    def _fan_out_search(
        self,
        query: ParsedQuery,
    ) -> tuple[list[Candidate], list[SourceError]]:
        """Stage 2: query every applicable source in parallel.

        Returns:
            A tuple of ``(candidates, transient_failures)``. On a
            source failure, we log and continue. If *every* source
            failed with a transient error, the caller raises
            :class:`AllSourcesDownError`.
        """
        applicable: list[Source] = [s for s in self.sources if source_applies(s.name, query)]
        if not applicable:
            return [], []

        candidates: list[Candidate] = []
        failures: list[SourceError] = []

        def _run(source: Source) -> tuple[str, list[Candidate] | SourceError]:
            try:
                return source.name, source.search(query, limit=10)
            except SourceError as exc:
                return source.name, exc

        futures = {self.executor.submit(_run, source): source.name for source in applicable}
        for future in concurrent.futures.as_completed(futures):
            name, result = future.result()
            if isinstance(result, SourceError):
                _log.warning("source %r failed: %s", name, result)
                failures.append(result)
                continue
            candidates.extend(result)

        return candidates, failures

    def _gate(
        self,
        query: ParsedQuery,
        candidates: list[Candidate],
        failures: list[SourceError],
    ) -> MatchResult:
        """Stage 3: score, threshold-gate, and assemble MatchResult."""
        if not candidates:
            if failures and len(failures) == len(self.sources):
                # Every source failed.
                raise AllSourcesDownError(failures)
            # No candidates, no hard failure: return NoMatch.
            return MatchResult(
                query=query,
                kind=MatchKind.NO_MATCH,
                reason="no candidates returned by any source",
            )

        # Score every candidate; collect (candidate, score) pairs.
        scored: list[tuple[Candidate, Score]] = []
        for cand in candidates:
            try:
                score = self.scorer.score(query, cand, candidates)
            except Exception as exc:  # noqa: BLE001
                _log.warning("scoring failed for %s: %s", cand, exc)
                continue
            scored.append((cand, score))

        if not scored:
            return MatchResult(
                query=query,
                kind=MatchKind.NO_MATCH,
                reason="all candidates failed to score",
            )

        # Sort: highest score first, then source preference for ties.
        source_pref = {s.name: i for i, s in enumerate(self.sources)}
        scored.sort(
            key=lambda cs: (cs[1].total, -source_pref.get(cs[0].source, 99)),
            reverse=True,
        )
        winner, winner_score = scored[0]

        # Apply threshold gate.
        kind_str, reason = threshold_kind(winner_score.total, self.config)
        if kind_str == "auto_match":
            return MatchResult(
                query=query,
                kind=MatchKind.AUTO_MATCH,
                winner=winner,
                winner_score=winner_score,
                alternatives=tuple(
                    (c, s) for c, s in scored[1 : 1 + self.config.max_alternatives_returned]
                ),
                threshold=self.config.strong_match_threshold,
            )
        if kind_str == "needs_user_pick":
            return MatchResult(
                query=query,
                kind=MatchKind.NEEDS_USER_PICK,
                winner=winner,
                winner_score=winner_score,
                alternatives=tuple(
                    (c, s) for c, s in scored[1 : 1 + self.config.max_alternatives_returned]
                ),
                threshold=self.config.strong_match_threshold,
                reason=reason,
            )
        # "no_match"
        return MatchResult(
            query=query,
            kind=MatchKind.NO_MATCH,
            winner=winner,
            winner_score=winner_score,
            alternatives=tuple(scored[1:]),
            threshold=self.config.weak_match_threshold,
            reason=reason,
        )


# --- Helpers -------------------------------------------------------------


def _build_default_sources(config: Config) -> tuple[Source, ...]:
    """Build source clients from a :class:`Config`.

    Only sources whose keys are present are instantiated. This is
    the production wiring (CLI / HTTP service / Jellyfin plugin).
    Tests should pass an explicit ``sources=`` list to the
    constructor instead.
    """
    out: list[Source] = []
    if config.tmdb_api_key:
        from .sources.tmdb import TMDB

        out.append(TMDB(api_key=config.tmdb_api_key))
    if config.omdb_api_key:
        from .sources.omdb import OMDb

        out.append(OMDb(api_key=config.omdb_api_key))
    if config.tvdb_api_key and config.tvdb_pin:
        from .sources.tvdb import TVDB

        out.append(TVDB(api_key=config.tvdb_api_key, pin=config.tvdb_pin))
    if config.musicbrainz_contact:
        from .sources.musicbrainz import MusicBrainz

        out.append(MusicBrainz(contact=config.musicbrainz_contact))
    return tuple(out)


def _query_to_hints(query: ParsedQuery) -> Hints:
    """Convert a :class:`ParsedQuery` to a :class:`Hints`.

    Used so the filename parser's output can be merged with NFO
    hints via the same priority machinery.
    """
    return Hints(
        imdb_id=query.imdb_id,
        title=query.title,
        year=query.year,
        season=query.season,
        episode=query.episode,
    )


def _apply_hints(query: ParsedQuery, hints: Hints) -> ParsedQuery:
    """Return a copy of ``query`` with any non-None fields of ``hints`` applied.

    NFO wins where it has data; the query keeps everything else.
    The returned :class:`ParsedQuery` is a new instance (frozen, so
    we must use :func:`dataclasses.replace`).
    """
    import dataclasses

    overrides: dict[str, Any] = {}
    if hints.title is not None:
        overrides["title"] = hints.title
    if hints.year is not None:
        overrides["year"] = hints.year
    if hints.season is not None:
        overrides["season"] = hints.season
    if hints.episode is not None:
        overrides["episode"] = hints.episode
    if hints.imdb_id is not None:
        overrides["imdb_id"] = hints.imdb_id
    if not overrides:
        return query
    return dataclasses.replace(query, **overrides)


def _query_from_path_stem(path: Path) -> ParsedQuery:
    """Build a minimal :class:`ParsedQuery` from a path (for stub error results)."""
    from .parser.filename import FilenameParser

    try:
        return FilenameParser().parse(path.name)
    except Exception:  # noqa: BLE001
        return ParsedQuery(
            media_type=MediaType.MOVIE,
            title=path.stem,
            raw_filename=path.name,
        )


__all__ = ["MatchController"]
