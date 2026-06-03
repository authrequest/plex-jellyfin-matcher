# SPDX-License-Identifier: AGPL-3.0-or-later
"""Source protocol and test doubles.

The controller talks to sources via the :class:`Source` protocol. Each
concrete adapter (TMDB, OMDb, TVDB, MusicBrainz) implements it. The
test suite uses :class:`FakeSource` to inject canned candidates
without touching the network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..models import Candidate, MediaType, ParsedQuery


@runtime_checkable
class Source(Protocol):
    """A metadata source (TMDB, OMDb, TVDB, MusicBrainz, ...).

    Implementations must be safe to call concurrently from multiple
    threads; the controller uses a thread pool for fan-out.
    """

    name: str

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        """Search for candidates matching the query.

        Args:
            query: The parsed query (title, year, season, episode, ...).
            limit: Maximum number of candidates to return. The
                controller defaults to 10 per source.

        Returns:
            A list of :class:`Candidate` (possibly empty). Raise
            :class:`~plex_matcher.errors.SourceError` on hard failure
            (auth, network, malformed response). The controller
            catches and logs.
        """
        ...

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        """Look up a candidate by an external ID (e.g. ``"tt0468569"``).

        Args:
            external_id: The ID value (``"tt0468569"``, ``"155"``, ...).
            kind: Which ID kind (``"imdb"``, ``"tmdb"``, ``"tvdb"``).
                Sources that don't recognize the kind should return
                None, not raise.

        Returns:
            A :class:`Candidate` or None if the source doesn't know
            about it.
        """
        ...


@dataclass(frozen=True, slots=True)
class FakeSource:
    """A configurable test double for the :class:`Source` protocol.

    Use in tests by passing a list of :class:`Candidate` for each query
    that should be returned::

        source = FakeSource("fake", candidates_by_query={
            "the dark knight": [Candidate(...), Candidate(...)]
        })
        candidates = source.search(ParsedQuery(MOVIE, "The Dark Knight"))

    If no canned candidates are configured for a query, returns an
    empty list (does *not* raise). This is the "source has nothing"
    case, not the "source errored" case.
    """

    name: str
    candidates_by_query: dict[str, tuple[Candidate, ...]] = field(default_factory=dict)
    raise_on_search: Exception | None = None

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        if self.raise_on_search is not None:
            raise self.raise_on_search
        key = query.title.lower().strip()
        candidates = self.candidates_by_query.get(key, ())
        return list(candidates[:limit])

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        # No-op: a fake source doesn't store lookups.
        del external_id, kind
        return None


# --- Source applicability -----------------------------------------------


def source_applies(source_name: str, query: ParsedQuery) -> bool:
    """Return True iff a source is relevant to this query.

    Per ``docs/ARCHITECTURE.md`` §5:

    * TMDB, OMDb: always applicable (they have movie + TV data).
    * TVDB: only for SHOW/SEASON/EPISODE.
    * MusicBrainz: only for ALBUM/ARTIST (Phase 5 — no media type in MVP).
    """
    if source_name in ("tmdb", "omdb"):
        return True
    if source_name == "tvdb":
        return query.media_type in (MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE)
    if source_name == "musicbrainz":
        return query.media_type in (MediaType.ARTIST, MediaType.ALBUM, MediaType.TRACK)
    # Unknown source: be conservative and include it.
    return True
