# SPDX-License-Identifier: AGPL-3.0-or-later
"""Immutable domain models.

Frozen dataclasses + Enums only. No setters, no mutable state. Models are
freely shareable across threads. The shape of this module is the public
contract; downstream consumers (CLI, HTTP service, Jellyfin plugin) all
import from here.

Type code convention follows the Plex Custom Metadata Provider API
(``docs/RESEARCH.md`` §1.2): ``1=movie, 2=show, 3=season, 4=episode``.
We expose both a :class:`MediaType` enum (preferred) and the integer
constants (for serialization compatibility with the Plex API).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Final


# --- Type-code constants (Plex Custom Metadata Provider API) ------------

MOVIE: Final = 1
SHOW: Final = 2
SEASON: Final = 3
EPISODE: Final = 4
ALBUM: Final = 5
ARTIST: Final = 6
TRACK: Final = 7


class MediaType(int, Enum):
    """Media type. ``int`` mixin lets the enum serialize as its int value.

    Matches the Plex Custom Metadata Provider API codes:

    * ``MOVIE   = 1``
    * ``SHOW    = 2``
    * ``SEASON  = 3``
    * ``EPISODE = 4``
    """

    MOVIE = 1
    SHOW = 2
    SEASON = 3
    EPISODE = 4
    ALBUM = 5
    ARTIST = 6
    TRACK = 7

    @classmethod
    def from_int(cls, value: int) -> MediaType:
        """Coerce an int (e.g. from JSON) into a :class:`MediaType`.

        Raises:
            ValueError: if ``value`` is not a known Plex type code.
        """
        try:
            return cls(value)
        except ValueError as exc:
            raise ValueError(
                f"unknown media type code {value!r}; expected one of {[m.value for m in cls]}"
            ) from exc


class MatchKind(Enum):
    """How confident the matcher is in a result.

    * ``AUTO_MATCH``     – winner score >= strong threshold (default 0.94); accept.
    * ``NEEDS_USER_PICK`` – winner score in [weak, strong); return alternatives
      so the user (or Jellyfin UI) can pick.
    * ``NO_MATCH``       – all candidates below weak threshold; the lookup failed.
    """

    AUTO_MATCH = "auto_match"
    NEEDS_USER_PICK = "needs_user_pick"
    NO_MATCH = "no_match"


# --- Hints (external clues provided by the user / Jellyfin) -------------


@dataclass(frozen=True, slots=True)
class Hints:
    """External metadata hints that pre-empt the filename parser.

    Priority (per ``docs/ARCHITECTURE.md`` §3.1) is:
    ``nfo > filename > folder > user-provided``. The :class:`HintsParser`
    merges them in that order; later fields win on conflict only when
    the earlier source is empty.
    """

    imdb_id: str | None = None  # "tt0468569"
    tmdb_id: str | None = None  # "155"
    tvdb_id: str | None = None  # stringified int
    title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None


# --- Parser output ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """What the filename/folder parser extracted from a media file's path.

    This is the input to the matching engine. Most fields are optional
    because real-world filenames have varying quality (year, episode,
    release group, etc.).
    """

    media_type: MediaType
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    # Anime-style "Show - 001 - Title" gives a separate episode
    # title that the matcher can use as an additional signal.
    # None for SxxExx filenames (the show name is the only title).
    episode_title: str | None = None
    imdb_id: str | None = None  # "tt0468569"
    raw_filename: str | None = None  # original path, for debugging
    # Future fields (not in MVP):
    # - resolution: int | None
    # - source: str | None ("BluRay", "WEB-DL", etc.)
    # - release_group: str | None
    # - edition: str | None

    def __post_init__(self) -> None:
        # MediaType is permissive: allow int input for ergonomic construction
        # from JSON / DB rows. Coerce once.
        if not isinstance(self.media_type, MediaType):
            object.__setattr__(self, "media_type", MediaType.from_int(self.media_type))


# --- Source results -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class Candidate:
    """A single match candidate returned by one online source.

    Candidates from different sources are merged by the aggregator;
    the same physical movie can show up as multiple :class:`Candidate`
    instances (one per source) and is deduplicated via :attr:`external_ids`.
    """

    source: str  # "tmdb", "omdb", "tvdb", "musicbrainz"
    source_id: str  # source-specific ID
    title: str
    year: int | None = None
    runtime_minutes: int | None = None
    overview: str | None = None
    genres: tuple[str, ...] = field(default_factory=tuple)
    cast: tuple[str, ...] = field(default_factory=tuple)
    director: str | None = None
    collection: str | None = None  # e.g. "The Dark Knight Trilogy"
    external_ids: dict[str, str] = field(default_factory=dict)
    # ``external_ids`` keys: "imdb", "tmdb", "tvdb", "rt", "musicbrainz" (values are strings).
    # TV-only:
    seasons: int | None = None
    episodes: int | None = None
    # Episode title from the source (TVDB extended details) — used as a
    # scoring signal when the query also carries an episode title.
    episode_title: str | None = None

    def has_external_id(self, kind: str) -> bool:
        """Return True iff this candidate carries an external ID of ``kind``."""
        return kind in self.external_ids and bool(self.external_ids[kind])

    def get_external_id(self, kind: str) -> str | None:
        """Return the external ID of ``kind``, or None."""
        return self.external_ids.get(kind)


# --- Scoring output -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class Score:
    """The output of the scoring function for one candidate vs one query.

    All sub-scores are 0.0-1.0. ``total`` is the weighted sum, also 0.0-1.0.
    The ``field_signals`` dict is for debugging / explainability; downstream
    UIs can render "this match scored 0.96 because title 0.97 + year 1.00
    + cast 0.80".

    ``cross_source_confirmations`` is the number of *other* sources that
    returned the same entity (matched via :func:`same_entity`). A
    candidate with 2 confirmations gets the +0.06 cross-source bonus
    (capped at +0.10 → max 3 confirmations).
    """

    total: float
    field_signals: dict[str, float] = field(default_factory=dict)
    cross_source_confirmations: int = 0

    def __post_init__(self) -> None:
        if not 0.0 <= self.total <= 1.0:
            raise ValueError(f"score.total must be 0-1, got {self.total!r}")
        if self.cross_source_confirmations < 0:
            raise ValueError(
                f"cross_source_confirmations must be >= 0, got {self.cross_source_confirmations}"
            )
        for name, value in self.field_signals.items():
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"signal {name!r} must be 0-1, got {value!r}")


# --- Final result types -------------------------------------------------


@dataclass(frozen=True, slots=True)
class Match:
    """A strong, accepted match (winner + alternatives)."""

    query: ParsedQuery
    winner: Candidate
    score: Score
    alternatives: tuple[tuple[Candidate, Score], ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class NoMatch:
    """Returned when no candidate clears the weak threshold."""

    query: ParsedQuery
    ranked_alternatives: tuple[tuple[Candidate, Score], ...] = field(default_factory=tuple)
    reason: str = "no candidate met the weak threshold"


@dataclass(frozen=True, slots=True)
class MatchResult:
    """The unified result type returned by the controller.

    Discriminated by :attr:`kind` (a :class:`MatchKind` enum). Callers
    should pattern-match on the kind and pull the relevant field. We
    could use a tagged union (``Match | NoMatch``) instead, but the
    single dataclass with an explicit kind makes consumer code simpler
    (no ``isinstance`` checks needed in CLI / HTTP layers).
    """

    query: ParsedQuery
    kind: MatchKind
    winner: Candidate | None = None
    winner_score: Score | None = None
    alternatives: tuple[tuple[Candidate, Score], ...] = field(default_factory=tuple)
    threshold: float = 0.94
    reason: str | None = None

    @property
    def is_match(self) -> bool:
        """True iff :attr:`kind` is :attr:`MatchKind.AUTO_MATCH`."""
        return self.kind is MatchKind.AUTO_MATCH

    @property
    def is_user_pick(self) -> bool:
        """True iff alternatives are worth showing to the user."""
        return self.kind is MatchKind.NEEDS_USER_PICK

    def to_match(self) -> Match:
        """Coerce to :class:`Match` (caller must check :attr:`is_match` first)."""
        if not self.is_match or self.winner is None or self.winner_score is None:
            raise ValueError(
                f"MatchResult.to_match() called on kind={self.kind.value!r}; "
                f"need kind=AUTO_MATCH with a winner"
            )
        return Match(
            query=self.query,
            winner=self.winner,
            score=self.winner_score,
            alternatives=self.alternatives,
        )

    def to_no_match(self) -> NoMatch:
        """Coerce to :class:`NoMatch` (caller must check the kind first)."""
        return NoMatch(
            query=self.query,
            ranked_alternatives=self.alternatives,
            reason=self.reason or "no candidate met the weak threshold",
        )
