# SPDX-License-Identifier: AGPL-3.0-or-later
"""TheTVDB (TVDB) source client.

Implements the :class:`~plex_matcher.sources.base.Source` protocol
against ``https://api4.thetvdb.com/v4``. TVDB v4 requires a two-step
auth: (1) ``POST /v4/login`` with apikey + pin to obtain a JWT, then
(2) Bearer auth on every subsequent request.

API contract:

* ``POST /v4/login`` → ``{"data": {"token": "eyJ..."}}``
* ``GET  /v4/search?query=TITLE&type=series&limit=N`` → ``{"data": [...]}``
* ``GET  /v4/series/{id}/extended`` → ``{"data": {genres, runtime, cast, ...}}``

Reference: https://thetvdb.github.io/api/v4

Note:
    TVDB is TV-only (movies are on TMDB/OMDb). The
    :func:`~plex_matcher.sources.base.source_applies` function already
    restricts this source to SHOW/SEASON/EPISODE media types.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import logging
from typing import Any

from ..errors import SourceError
from ..http import Transport
from ..models import Candidate, MediaType, ParsedQuery
from .base import Source

_log = logging.getLogger(__name__)

#: TVDB v4 base URL.
BASE_URL = "https://api4.thetvdb.com/v4"


class TVDB(Source):
    """TVDB v4 source adapter.

    Auth is lazy: the first :meth:`search` or :meth:`lookup` call
    triggers ``POST /v4/login`` if no token is cached. On a 401
    response the token is invalidated and a single re-auth + retry is
    attempted.

    Args:
        api_key: TVDB v4 API key (required).
        pin: TVDB v4 PIN (required).
        transport: HTTP transport (default:
            :class:`~plex_matcher.http.HttpTransport`). Override in
            tests with a :class:`~plex_matcher.http.CassetteTransport`.
    """

    name: str = "tvdb"

    def __init__(
        self,
        api_key: str,
        pin: str,
        transport: Transport | None = None,
    ) -> None:
        if not api_key:
            raise SourceError("tvdb", "missing API key; set TVDB_API_KEY", transient=False)
        if not pin:
            raise SourceError("tvdb", "missing PIN; set TVDB_PIN", transient=False)
        self.api_key = api_key
        self.pin = pin
        self._token: str | None = None
        self.transport: Transport
        if transport is not None:
            self.transport = transport
        else:
            from ..http import HttpTransport

            self.transport = HttpTransport()

    # --- Public API -------------------------------------------------------

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        """Search TVDB.

        Only searches TV series (TVDB has no movie data). Returns a
        (possibly empty) list of :class:`Candidate`.
        """
        if query.media_type not in (MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE):
            return []
        return self._search_series(query, limit=limit)

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        """Look up a candidate by TVDB ID.

        Fetches the extended series endpoint for richer data (runtime,
        genres, cast).

        Args:
            external_id: The TVDB numeric ID as a string.
            kind: ``"tvdb"`` only.

        Returns:
            A :class:`Candidate` or None if not found.
        """
        if kind != "tvdb":
            return None
        return self._get_series_extended(external_id)

    # --- Auth helpers -----------------------------------------------------

    def _ensure_auth(self) -> None:
        """Authenticate if not already authenticated."""
        if self._token is not None:
            return
        self._authenticate()

    def _authenticate(self) -> None:
        """POST /v4/login and cache the JWT token."""
        body_bytes = json.dumps({"apikey": self.api_key, "pin": self.pin}).encode("utf-8")
        try:
            resp = self.transport.request(
                "POST",
                f"{BASE_URL}/login",
                body=body_bytes,
                headers={"Content-Type": "application/json"},
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tvdb", f"auth request failed: {exc}", transient=True) from exc

        if resp.status_code != 200:
            raise SourceError(
                "tvdb",
                f"auth HTTP {resp.status_code}: {resp.text[:200]!r}",
                transient=resp.status_code >= 500,
            )

        data = resp.json()
        token_raw = data.get("data", {}).get("token")
        if not isinstance(token_raw, str) or not token_raw:
            raise SourceError(
                "tvdb",
                "auth response missing token",
                transient=False,
            )
        self._token = token_raw

    def _invalidate_auth(self) -> None:
        """Drop the cached token so the next request re-authenticates."""
        self._token = None

    # --- Search helpers ---------------------------------------------------

    def _search_series(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        """GET /v4/search and return basic candidates.

        When the query has both ``season`` and ``episode`` set, attempts
        to enrich the top candidate with the per-episode title from
        ``/series/{id}/extended`` (which feeds the
        ``episode_title_match`` scoring signal).
        """
        self._ensure_auth()
        assert self._token is not None  # _ensure_auth guarantees it

        params: dict[str, str | int | float | bool | None] = {
            "query": query.title,
            "type": "series",
            "limit": limit,
        }
        if query.year is not None:
            params["year"] = query.year

        resp = self._request_with_auth("GET", f"{BASE_URL}/search", params=params)
        if resp.status_code != 200:
            raise SourceError("tvdb", f"search HTTP {resp.status_code}", transient=True)

        data = resp.json()
        results = data.get("data", []) if isinstance(data, dict) else []
        candidates = [c for c in (_search_hit_to_candidate(r) for r in results) if c is not None][
            :limit
        ]

        # Extended-details enrichment: fetch ``/series/{id}/extended`` for
        # the top N candidates to populate runtime, genres, cast, and
        # (for episode queries) episode_title.  This is an extra API call
        # per candidate but dramatically improves scoring signal quality.
        enriched = self._enrich_top_n(candidates, limit, query=query)
        if enriched is not None:
            candidates = enriched

        return candidates

    # --- Extended-details enrichment ----------------------------------------

    _ENRICH_COUNT: int = 3  # top N candidates to enrich

    def _enrich_top_n(
        self,
        candidates: list[Candidate],
        limit: int,
        *,
        query: ParsedQuery,
    ) -> list[Candidate] | None:
        """Fetch extended details for up to :attr:`_ENRICH_COUNT` candidates.

        Returns a new list with enriched candidates replacing the originals,
        or ``None`` if no enrichment was attempted (empty candidates / no
        transport).
        """
        if not candidates:
            return None

        n = min(self._ENRICH_COUNT, limit, len(candidates))
        out = list(candidates)

        for i in range(n):
            tvdb_id = candidates[i].source_id
            try:
                extended = self._get_series_extended(
                    tvdb_id,
                    season=query.season,
                    episode=query.episode,
                )
            except SourceError:
                _log.warning(
                    "tvdb: failed to fetch extended details for candidate %s (%s)",
                    tvdb_id,
                    candidates[i].title,
                )
                continue

            if extended is None:
                continue

            # Build the enriched candidate. Preserve the original's
            # external_ids (the extended endpoint fills some but we
            # might lose the original search-hit mapping).
            enriched = dataclasses.replace(extended, external_ids=candidates[i].external_ids)
            out[i] = enriched

        return out

    # --- Extended details -------------------------------------------------

    def _get_series_extended(
        self,
        tvdb_id: str,
        *,
        season: int | None = None,
        episode: int | None = None,
    ) -> Candidate | None:
        """GET /v4/series/{id}/extended for richer data.

        When ``season`` and ``episode`` are given, searches the episodes
        array for a matching entry and populates ``Candidate.episode_title``
        from it.

        Handles 404 as "not found"; raises on other errors.
        """
        self._ensure_auth()
        assert self._token is not None

        resp = self._request_with_auth("GET", f"{BASE_URL}/series/{tvdb_id}/extended")

        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise SourceError("tvdb", f"extended HTTP {resp.status_code}", transient=True)

        data = resp.json()
        series = data.get("data", {}) if isinstance(data, dict) else {}
        if not isinstance(series, dict):
            return None

        candidate = _extended_to_candidate(series, external_tvdb_id=tvdb_id)
        if candidate is None:
            return None

        # Episode title enrichment: search the extended response's episodes
        # array for the matching season+episode.
        if season is not None and episode is not None:
            ep_title = _find_episode_title(series, s=season, ep=episode)
            if ep_title is not None:
                candidate = _candidate_with_ep_title(candidate, ep_title)

        return candidate

    # --- Low-level request with token ------------------------------------

    def _request_with_auth(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        body: bytes | None = None,
    ) -> Any:
        """Issue a request with the Bearer token set.

        Automatically adds ``Authorization: Bearer <token>`` to the
        request headers. On 401, attempts a single re-auth + retry.
        """
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._token}",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"

        resp = self._raw_request(method, url, params=params, headers=headers, body=body)

        # 401 → re-auth and retry once
        if resp.status_code == 401:
            _log.info("tvdb: got 401, re-authenticating and retrying")
            self._invalidate_auth()
            self._ensure_auth()
            headers["Authorization"] = f"Bearer {self._token}"
            resp = self._raw_request(method, url, params=params, headers=headers, body=body)

        return resp

    def _raw_request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> Any:
        """Thin wrapper around ``self.transport.request`` with logging."""
        try:
            return self.transport.request(
                method,
                url,
                params=params,
                headers=headers,
                body=body,
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tvdb", f"request failed: {exc}", transient=True) from exc


# --- JSON → Candidate converters ----------------------------------------


def _parse_year(date_str: str | None) -> int | None:
    """Parse a TVDB date string (YYYY-MM-DD, possibly with T+time) into a year.

    Handles both ``"2011-04-17"`` and ``"2011-04-17T00:00:00.000Z"``
    formats.
    """
    if not date_str:
        return None
    # Strip time suffix after 'T' if present.
    clean = date_str.split("T")[0]
    try:
        return _dt.date.fromisoformat(clean).year
    except ValueError:
        return None


def _search_hit_to_candidate(hit: dict[str, Any]) -> Candidate | None:
    """Convert a single /v4/search result item to a Candidate."""
    if not isinstance(hit, dict):
        return None
    tvdb_id = hit.get("tvdb_id")
    title = hit.get("name")
    if tvdb_id is None or not title:
        return None

    return Candidate(
        source="tvdb",
        source_id=str(tvdb_id),
        title=title,
        year=_parse_year(hit.get("first_air_time")),
        runtime_minutes=None,  # not in /search response; needs /series/{id}/extended
        overview=hit.get("overview"),
        genres=(),
        cast=(),
        director=None,
        collection=None,
        external_ids={"tvdb": str(tvdb_id)},
    )


def _extended_to_candidate(
    data: dict[str, Any],
    *,
    external_tvdb_id: str | None = None,
) -> Candidate | None:
    """Convert a /v4/series/{id}/extended response to a richer Candidate.

    Includes runtime, genres (by name), and cast (main credited roles)
    that the search response doesn't carry.
    """
    if not isinstance(data, dict):
        return None
    tvdb_id = data.get("id")
    title = data.get("name")
    if tvdb_id is None or not title:
        return None

    # Genres: [{"id": ..., "name": "Animation"}, ...]
    genre_dicts = data.get("genres", []) or []
    genres: tuple[str, ...] = tuple(
        g["name"] for g in genre_dicts if isinstance(g, dict) and "name" in g
    )

    # Runtime is an integer in minutes (or None).
    runtime_raw = data.get("runtime")
    runtime: int | None = None
    if isinstance(runtime_raw, (int, float)) and runtime_raw > 0:
        runtime = int(runtime_raw)

    # Cast characters: [{"personName": "Kit Harington", "role": "Main", ...}, ...]
    # We include every character entry that has a personName.
    char_list = data.get("characters", []) or []
    cast: tuple[str, ...] = tuple(
        c["personName"]
        for c in char_list
        if isinstance(c, dict) and isinstance(c.get("personName"), str) and c["personName"]
    )

    # External IDs — the extended response sometimes carries remote IDs
    # (IMDb, TMDB). For now we only set tvdb.
    external_ids: dict[str, str] = {"tvdb": str(tvdb_id)}

    return Candidate(
        source="tvdb",
        source_id=str(tvdb_id),
        title=title,
        year=_parse_year(data.get("firstAired")),
        runtime_minutes=runtime,
        overview=data.get("overview"),
        genres=genres,
        cast=cast,
        director=None,
        collection=None,
        external_ids=external_ids,
    )


# --- Episode-title helpers ------------------------------------------------


def _find_episode_title(
    series_data: dict[str, Any],
    *,
    s: int,
    ep: int,
) -> str | None:
    """Search the extended response's ``episodes`` array for a matching entry.

    Matches on ``airedSeason`` (or ``seasonNumber``) and
    ``airedEpisodeNumber`` (or ``number``). Returns the episode's
    ``name``, or None if not found.
    """
    episodes = series_data.get("episodes", [])
    if not isinstance(episodes, list):
        return None
    for ep_data in episodes:
        if not isinstance(ep_data, dict):
            continue
        aired_season = ep_data.get("airedSeason") or ep_data.get("seasonNumber")
        aired_number = ep_data.get("airedEpisodeNumber") or ep_data.get("number")
        if aired_season == s and aired_number == ep:
            name = ep_data.get("name")
            if isinstance(name, str) and name:
                return name
    return None


def _candidate_with_ep_title(
    candidate: Candidate,
    ep_title: str,
) -> Candidate:
    """Return a copy of ``candidate`` with ``episode_title`` set.

    Uses :func:`dataclasses.replace` because :class:`Candidate` is frozen.
    """
    return dataclasses.replace(candidate, episode_title=ep_title)


# --- Default transport singleton (module-level) -------------------------

_default_transport_instance: Transport | None = None


def _get_default_transport() -> Transport:
    """Return a shared :class:`HttpTransport` (lazy singleton)."""
    global _default_transport_instance
    if _default_transport_instance is None:
        from ..http import HttpTransport  # local import to avoid cycle

        _default_transport_instance = HttpTransport()
    return _default_transport_instance
