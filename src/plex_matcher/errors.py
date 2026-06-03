# SPDX-License-Identifier: AGPL-3.0-or-later
"""Error taxonomy.

All failures derive from :class:`MatchError`, so callers can catch the
subsystem broadly or a specific mode. Adapter exceptions (``urllib``,
``OSError``, ``json``, ``tomllib``) are caught at the boundary and
re-raised as domain errors — they never leak past the ``Source`` /
``Parser`` / ``Config`` layers.
"""

from __future__ import annotations


class MatchError(Exception):
    """Root of the matching error hierarchy."""


class ConfigError(MatchError):
    """Configuration is invalid or missing required keys.

    Raised eagerly in :mod:`plex_matcher.config` at construction time.
    Examples: missing API key for the only configured source, malformed
    TOML, contradictory thresholds.
    """


class ParseError(MatchError):
    """Filename or folder could not be parsed into a query.

    Raised by :mod:`plex_matcher.parser`. The parser is permissive: it
    returns a :class:`~plex_matcher.models.ParsedQuery` whenever at least
    a title can be extracted, so this is reserved for "we genuinely have
    no idea what this file is" cases.
    """


class SourceError(MatchError):
    """A single metadata source failed (network, auth, rate-limit, malformed).

    This is **transient** by default — the controller logs it and continues
    with the remaining sources. A single down source does not abort the
    whole match; it just reduces cross-source confidence.

    Attributes:
        source: Name of the failed source (e.g. ``"tmdb"``).
        reason: Human-readable error description (no secrets).
        transient: ``True`` (default) if the controller should keep going.
            Set ``False`` for hard auth failures (bad API key) that retry
            would not help.
    """

    def __init__(self, source: str, reason: str, *, transient: bool = True) -> None:
        super().__init__(f"{source}: {reason}")
        self.source = source
        self.reason = reason
        self.transient = transient


class ScoreError(MatchError):
    """Scoring engine could not produce a match.

    Examples: every candidate's score was NaN, or the result set was empty
    even after fanning out. Usually this is a logic bug; if the lookup
    simply found nothing, the controller returns :class:`~plex_matcher.models.NoMatch`
    instead of raising.
    """


class AllSourcesDownError(MatchError):
    """Every configured source failed; the match cannot proceed.

    This is the *hard* failure mode (vs the *soft* per-source
    :class:`SourceError`). The controller raises it only when at least
    one source was configured and every one of them raised
    :class:`SourceError` with ``transient=True``. A user with zero
    sources configured gets a :class:`ConfigError` instead, not this.
    """

    def __init__(self, failures: list[SourceError]) -> None:
        summary = "; ".join(f"{f.source}: {f.reason}" for f in failures)
        super().__init__(f"all sources failed: {summary}")
        self.failures = failures
