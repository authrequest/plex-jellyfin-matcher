# SPDX-License-Identifier: AGPL-3.0-or-later
"""plex-matcher: Plex-style metadata matching for Jellyfin and other media servers.

A clean-room reimplementation of the scoring algorithm used by Plex's
``Plex Movie`` / ``Plex Series`` agents. See ``docs/ARCHITECTURE.md`` for
the design and ``docs/BINARY-RE.md`` for what we recovered from the
Plex binary (cloud-pivot context).

Public API surface (importable as ``plex_matcher.MatchController`` etc.)::

    # Composition root (one-stop entry point)
    from plex_matcher import Config, MatchController

    # Domain types
    from plex_matcher import (
        Candidate, Hints, Match, MatchKind, MatchResult,
        MediaType, NoMatch, ParsedQuery, Score,
    )

    # Errors
    from plex_matcher import (
        MatchError, ConfigError, ParseError,
        ScoreError, SourceError, AllSourcesDownError,
    )

    # Parsing
    from plex_matcher import FilenameParser, HintsParser

    # Scoring
    from plex_matcher import WeightedScorer, normalize_title

    # Sources
    from plex_matcher import Source, FakeSource, TMDB, OMDb, MusicBrainz

    # HTTP transport (production + test)
    from plex_matcher import (
        HttpTransport, Transport, CassetteTransport, HttpResponse, Cassette,
    )

    # HTTP service (Phase 4)
    from plex_matcher import MatchService
    # python -m plex_matcher.service_main
"""

from __future__ import annotations

__version__ = "0.1.0"

# --- Domain models ------------------------------------------------------
from .models import (
    ALBUM,
    ARTIST,
    EPISODE,
    MOVIE,
    SEASON,
    SHOW,
    TRACK,
    Candidate,
    Hints,
    Match,
    MatchKind,
    MatchResult,
    MediaType,
    NoMatch,
    ParsedQuery,
    Score,
)

# --- Errors -------------------------------------------------------------
from .errors import (
    AllSourcesDownError,
    ConfigError,
    MatchError,
    ParseError,
    ScoreError,
    SourceError,
)

# --- Config -------------------------------------------------------------
from .config import (
    Config,
    DEFAULT_CROSS_SOURCE_BONUS,
    DEFAULT_CROSS_SOURCE_BONUS_CAP,
    DEFAULT_STRONG_THRESHOLD,
    DEFAULT_WEAK_THRESHOLD,
    DEFAULT_WEIGHTS,
)

# --- Parsing ------------------------------------------------------------
from .parser import FilenameParser, HintsParser

# --- Scoring ------------------------------------------------------------
from .scoring import (
    WeightedScorer,
    normalize_title,
    normalize_title_loose,
    same_entity,
    title_similarity,
    transliterate_cjk,
    year_match,
)

# --- Sources ------------------------------------------------------------
from .sources import FakeSource, Source, source_applies
from .sources.musicbrainz import MusicBrainz
from .sources.tmdb import TMDB
from .sources.omdb import OMDb

# --- HTTP transport -----------------------------------------------------
from .http import (
    Cassette,
    CassetteTransport,
    HttpResponse,
    HttpTransport,
    Transport,
)

# --- Composition root ---------------------------------------------------
from .controller import MatchController

# --- HTTP service -------------------------------------------------------
from .service import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    MatchService,
)

# --- Public re-exports --------------------------------------------------
__all__ = [
    # Version
    "__version__",
    # Models
    "ALBUM",
    "ARTIST",
    "Candidate",
    "EPISODE",
    "Hints",
    "Match",
    "MatchKind",
    "MatchResult",
    "MediaType",
    "MOVIE",
    "NoMatch",
    "ParsedQuery",
    "Score",
    "SEASON",
    "SHOW",
    "TRACK",
    # Errors
    "AllSourcesDownError",
    "ConfigError",
    "MatchError",
    "ParseError",
    "ScoreError",
    "SourceError",
    # Config
    "Config",
    "DEFAULT_CROSS_SOURCE_BONUS",
    "DEFAULT_CROSS_SOURCE_BONUS_CAP",
    "DEFAULT_STRONG_THRESHOLD",
    "DEFAULT_WEAK_THRESHOLD",
    "DEFAULT_WEIGHTS",
    # Parsing
    "FilenameParser",
    "HintsParser",
    # Scoring
    "WeightedScorer",
    "normalize_title",
    "normalize_title_loose",
    "same_entity",
    "title_similarity",
    "transliterate_cjk",
    "year_match",
    # Sources
    "FakeSource",
    "MusicBrainz",
    "OMDb",
    "Source",
    "TMDB",
    "source_applies",
    # Transport
    "Cassette",
    "CassetteTransport",
    "HttpResponse",
    "HttpTransport",
    "Transport",
    # Composition
    "MatchController",
    # HTTP service
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "MatchService",
]
