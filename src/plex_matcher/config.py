# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration for the matching engine.

A frozen dataclass; loaded from a TOML file, environment variables, or
built programmatically. The controller consumes a :class:`Config`; this
module is the only place that knows about TOML / env-var formats.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover — Python 3.10 fallback via tomli
    import tomli as tomllib  # type: ignore[import-not-found, no-redef]

from .errors import ConfigError

#: Default weights (sum to 1.0; see ``docs/ARCHITECTURE.md`` §6.1).
DEFAULT_WEIGHTS: Final[dict[str, float]] = {
    "title_sim": 0.40,
    "year_match": 0.20,
    "runtime_match": 0.08,
    "collection_match": 0.13,
    "cast_overlap": 0.10,
    "external_id_bonus": 0.05,
    "episode_title_match": 0.04,
}

#: Default thresholds (mirror Plex's 94/100 gate; see ``docs/ARCHITECTURE.md`` §6.4).
DEFAULT_STRONG_THRESHOLD: Final = 0.94
DEFAULT_WEAK_THRESHOLD: Final = 0.70

#: Cross-source bonus: +0.03 per confirmation, capped at +0.10.
DEFAULT_CROSS_SOURCE_BONUS: Final = 0.03
DEFAULT_CROSS_SOURCE_BONUS_CAP: Final = 0.10


@dataclass(frozen=True, slots=True)
class Config:
    """Matching-engine configuration. Immutable; use :func:`with_overrides` to mutate."""

    # --- API keys (None = source disabled) --------------------------------
    tmdb_api_key: str | None = None
    omdb_api_key: str | None = None
    tvdb_api_key: str | None = None
    tvdb_pin: str | None = None  # TVDB v4 needs both
    musicbrainz_contact: str = (
        "plex-jellyfin-matcher (https://github.com/authrequest/plex-jellyfin-matcher)"
    )

    # --- Scoring knobs (overridable for tuning) ----------------------------
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    strong_match_threshold: float = DEFAULT_STRONG_THRESHOLD
    weak_match_threshold: float = DEFAULT_WEAK_THRESHOLD
    cross_source_bonus: float = DEFAULT_CROSS_SOURCE_BONUS
    cross_source_bonus_cap: float = DEFAULT_CROSS_SOURCE_BONUS_CAP

    # --- Behavior ---------------------------------------------------------
    source_timeout_seconds: float = 5.0
    max_candidates_per_source: int = 10
    max_alternatives_returned: int = 5
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        # Validate eagerly. Check negatives first so the error message is
        # informative (the sum check would otherwise fire with a confusing
        # "weights sum to 0.85" when the real issue is a -0.10 entry).
        for name, w in self.weights.items():
            if w < 0:
                raise ConfigError(f"weight {name!r} is negative: {w}")
        weight_sum = sum(self.weights.values())
        if abs(weight_sum - 1.0) > 0.001:
            raise ConfigError(
                f"weights must sum to 1.0, got {weight_sum:.3f} (weights={self.weights})"
            )
        if not 0.0 <= self.weak_match_threshold <= self.strong_match_threshold <= 1.0:
            raise ConfigError(
                f"thresholds must satisfy 0 <= weak <= strong <= 1, "
                f"got weak={self.weak_match_threshold} strong={self.strong_match_threshold}"
            )
        if self.cross_source_bonus < 0 or self.cross_source_bonus_cap < 0:
            raise ConfigError("cross-source bonus values must be non-negative")
        if self.source_timeout_seconds <= 0:
            raise ConfigError(
                f"source_timeout_seconds must be > 0, got {self.source_timeout_seconds}"
            )
        if self.max_candidates_per_source <= 0:
            raise ConfigError(
                f"max_candidates_per_source must be > 0, got {self.max_candidates_per_source}"
            )

    # --- Source listing ----------------------------------------------------

    def configured_sources(self) -> tuple[str, ...]:
        """Names of sources that have the keys they need.

        Returns a tuple of source identifiers ("tmdb", "omdb", "tvdb",
        "musicbrainz") suitable for instantiating concrete clients. The
        controller uses this to decide which clients to spin up.

        Note: MusicBrainz is listed in the result for completeness but
        no client is shipped in MVP (see :mod:`plex_matcher.sources`
        — Phase 5 work). The controller's :func:`_build_default_sources`
        skips MusicBrainz until that module lands.
        """
        configured: list[str] = []
        if self.tmdb_api_key:
            configured.append("tmdb")
        if self.omdb_api_key:
            configured.append("omdb")
        if self.tvdb_api_key:
            configured.append("tvdb")
        # MusicBrainz needs no key, just a contact string (per ToS).
        # The default contact is the project URL — enabled by default.
        if self.musicbrainz_contact:
            configured.append("musicbrainz")
        return tuple(configured)

    def requires_at_least_one_source(self) -> None:
        """Raise :class:`ConfigError` if no source is configured.

        The matching engine is useless with zero sources. The controller
        calls this on startup to fail fast with a clear message instead
        of producing empty :class:`~plex_matcher.models.NoMatch` results.
        """
        if not self.configured_sources():
            raise ConfigError(
                "no metadata sources configured; set at least one of "
                "TMDB_API_KEY / OMDB_API_KEY / TVDB_API_KEY in the "
                "environment, or supply keys in the config TOML "
                "(see docs/ARCHITECTURE.md §7)"
            )

    # --- Immutable updates -------------------------------------------------

    def with_overrides(self, **kwargs: Any) -> Config:
        """Return a copy of this config with the given fields replaced.

        Useful for tests and CLI flags that tweak a single knob without
        re-parsing TOML. Example::

            cfg = Config.from_env().with_overrides(strong_match_threshold=0.90)

        Note:
            The ``kwargs`` type is ``Any`` because dataclass field types
            are unions (``str | None``, ``dict[str, float]``, ``float``,
            ``int``) and mypy can't narrow ``**kwargs`` automatically.
            Callers are responsible for passing values of the right type;
            :meth:`__post_init__` validates them.
        """
        return replace(self, **kwargs)

    # --- Constructors ------------------------------------------------------

    @classmethod
    def defaults(cls) -> Config:
        """Return a Config with all defaults, no sources configured.

        Equivalent to ``Config()`` but spelled out for symmetry with
        :meth:`from_toml` / :meth:`from_env`.
        """
        return cls()

    @classmethod
    def from_toml(cls, path: str | Path) -> Config:
        """Load a :class:`Config` from a TOML file.

        Schema (all sections optional; absent sections fall back to
        defaults)::

            [sources]
            tmdb_api_key  = "..."
            omdb_api_key  = "..."
            tvdb_api_key  = "..."
            tvdb_pin      = "..."
            musicbrainz_contact = "you@example.com"

            [scoring]
            strong_match_threshold = 0.94
            weak_match_threshold   = 0.70
            cross_source_bonus     = 0.03
            cross_source_bonus_cap = 0.10

            [behavior]
            source_timeout_seconds    = 5.0
            max_candidates_per_source = 10
            max_alternatives_returned = 5
            log_level                 = "INFO"

        Raises:
            ConfigError: if the file is missing, malformed, or violates
                an invariant (see :meth:`__post_init__`).
        """
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        try:
            with path.open("rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
        return cls._from_mapping(data)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        """Load a :class:`Config` from environment variables.

        Recognized env vars:
        ``TMDB_API_KEY``, ``OMDB_API_KEY``, ``TVDB_API_KEY``, ``TVDB_PIN``,
        ``MUSICBRAINZ_CONTACT``, ``PLEX_MATCHER_LOG_LEVEL``,
        ``PLEX_MATCHER_STRONG_THRESHOLD``, ``PLEX_MATCHER_WEAK_THRESHOLD``,
        ``PLEX_MATCHER_TIMEOUT``.

        Args:
            env: Mapping to read from. Defaults to ``os.environ``. The
                parameter exists so tests can pass a stubbed environment.
        """
        e: dict[str, str] = os.environ if env is None else env  # type: ignore[assignment]
        return cls._from_mapping(
            {
                "sources": {
                    "tmdb_api_key": e.get("TMDB_API_KEY"),
                    "omdb_api_key": e.get("OMDB_API_KEY"),
                    "tvdb_api_key": e.get("TVDB_API_KEY"),
                    "tvdb_pin": e.get("TVDB_PIN"),
                    "musicbrainz_contact": e.get("MUSICBRAINZ_CONTACT"),
                },
                "behavior": {
                    "log_level": e.get("PLEX_MATCHER_LOG_LEVEL"),
                },
            }
        )

    @classmethod
    def _from_mapping(cls, data: dict[str, object]) -> Config:
        """Internal: convert a nested dict to a :class:`Config`.

        The mapping is expected to follow the TOML schema in
        :meth:`from_toml`. Empty / None leaves (e.g. an unset env var)
        are dropped so the dataclass defaults apply.

        Note: the kwargs dict is built with values of type ``object``
        because TOML / env-var parsing produces a heterogeneous dict.
        Each value is validated before being added, then we construct
        the Config by passing them through ``**kwargs`` — the ``Any``
        cast is necessary because dataclass field types are unions.
        """
        sources = _as_dict(data.get("sources"))
        scoring = _as_dict(data.get("scoring"))
        behavior = _as_dict(data.get("behavior"))

        kwargs: dict[str, Any] = {}

        # --- sources ---
        for key in ("tmdb_api_key", "omdb_api_key", "tvdb_api_key", "tvdb_pin"):
            val = sources.get(key)
            if isinstance(val, str) and val:
                kwargs[key] = val

        mb_contact = sources.get("musicbrainz_contact")
        if isinstance(mb_contact, str) and mb_contact:
            kwargs["musicbrainz_contact"] = mb_contact

        # --- scoring ---
        for key in (
            "strong_match_threshold",
            "weak_match_threshold",
            "cross_source_bonus",
            "cross_source_bonus_cap",
        ):
            val = scoring.get(key)
            if val is not None:
                if not isinstance(val, (int, float)):
                    raise ConfigError(f"scoring.{key} must be a number, got {type(val).__name__}")
                kwargs[key] = float(val)

        # --- behavior ---
        timeout = behavior.get("source_timeout_seconds")
        if timeout is not None:
            if not isinstance(timeout, (int, float)):
                raise ConfigError(
                    f"behavior.source_timeout_seconds must be a number, got {type(timeout).__name__}"
                )
            kwargs["source_timeout_seconds"] = float(timeout)

        for key in ("max_candidates_per_source", "max_alternatives_returned"):
            val = behavior.get(key)
            if val is not None:
                if not isinstance(val, int) or isinstance(val, bool):
                    raise ConfigError(
                        f"behavior.{key} must be an integer, got {type(val).__name__}"
                    )
                kwargs[key] = val

        log_level = behavior.get("log_level")
        if isinstance(log_level, str) and log_level:
            kwargs["log_level"] = log_level

        return cls(**kwargs)


def _as_dict(value: object) -> dict[str, object]:
    """Coerce a mapping-like value to a plain dict; treat None / non-mappings as empty."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"expected a TOML table, got {type(value).__name__}: {value!r}")
    return value
