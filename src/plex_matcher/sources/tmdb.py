# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Movie Database (TMDB) source client.

Implements the :class:`~plex_matcher.sources.base.Source` protocol
against ``https://api.themoviedb.org/3``. TMDB is the primary movie
metadata source for the MVP (best-in-class movie data, free tier
40 req/10s, free API key).

API contract:
* ``GET /search/movie?api_key=KEY&query=TITLE&year=YEAR``
* ``GET /search/tv?api_key=KEY&query=TITLE&first_air_date_year=YEAR``
* ``GET /movie/{id}?api_key=KEY`` (lookup, for richer details)
* ``GET /movie/{id}/external_ids?api_key=KEY`` (IMDb/TMDB cross-link)

Reference: https://developer.themoviedb.org/reference/intro/getting-started
"""

from __future__ import annotations

import datetime as _dt
import logging
from typing import Any

from ..errors import SourceError
from ..http import Transport
from ..models import Candidate, MediaType, ParsedQuery
from .base import Source

_log = logging.getLogger(__name__)

#: TMDB v3 base URL.
BASE_URL = "https://api.themoviedb.org/3"


class TMDB(Source):
    """TMDB source adapter.

    Args:
        api_key: TMDB v3 API key (required).
        transport: HTTP transport (default: :class:`~plex_matcher.http.HttpTransport`).
            Override in tests with a :class:`~plex_matcher.http.CassetteTransport`.
    """

    name: str = "tmdb"

    def __init__(self, api_key: str, transport: Transport | None = None) -> None:
        if not api_key:
            raise SourceError("tmdb", "missing API key; set TMDB_API_KEY", transient=False)
        self.api_key = api_key
        self.transport: Transport
        if transport is not None:
            self.transport = transport
        else:
            from ..http import HttpTransport

            self.transport = HttpTransport()

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        """Search TMDB for the given query.

        Dispatches to ``/search/movie`` or ``/search/tv`` based on the
        query's media type. Returns a list of :class:`Candidate`s
        (possibly empty). Raises :class:`SourceError` on network /
        auth / parse failure; the controller catches and continues.
        """
        if query.media_type is MediaType.MOVIE:
            return self._search_movie(query, limit=limit)
        if query.media_type in (MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE):
            return self._search_tv(query, limit=limit)
        # Unknown media type: try both
        return self._search_movie(query, limit=limit) + self._search_tv(query, limit=limit)

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        """Look up by TMDB ID or IMDb ID.

        Args:
            external_id: The ID value. For ``kind="tmdb"``, an integer
                string. For ``kind="imdb"``, an ``tt...`` string (TMDB
                resolves via the ``/find`` endpoint).
            kind: ``"tmdb"`` or ``"imdb"``.

        Returns:
            A :class:`Candidate` or None. TMDB returns 404 on miss;
            we treat that as "not found" and return None.
        """
        if kind == "tmdb":
            return self._get_movie_details(external_id)
        if kind == "imdb":
            return self._find_by_imdb(external_id)
        return None

    # --- Private search helpers ------------------------------------------

    def _search_movie(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        params: dict[str, str | int | float | bool | None] = {
            "api_key": self.api_key,
            "query": query.title,
            "page": 1,
        }
        if query.year is not None:
            params["year"] = query.year
        try:
            resp = self.transport.request(
                "GET",
                f"{BASE_URL}/search/movie",
                params=params,
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tmdb", f"search failed: {exc}", transient=True) from exc

        if resp.status_code == 401:
            raise SourceError("tmdb", "401 unauthorized (bad API key?)", transient=False)
        if resp.status_code != 200:
            raise SourceError("tmdb", f"search HTTP {resp.status_code}", transient=True)

        data = resp.json()
        results = data.get("results", []) if isinstance(data, dict) else []
        return [c for c in (_movie_search_hit_to_candidate(r) for r in results) if c is not None][
            :limit
        ]

    def _search_tv(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        params: dict[str, str | int | float | bool | None] = {
            "api_key": self.api_key,
            "query": query.title,
            "page": 1,
        }
        if query.year is not None:
            # TMDB expects first_air_date_year for TV search.
            params["first_air_date_year"] = query.year
        try:
            resp = self.transport.request(
                "GET",
                f"{BASE_URL}/search/tv",
                params=params,
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tmdb", f"tv search failed: {exc}", transient=True) from exc

        if resp.status_code == 401:
            raise SourceError("tmdb", "401 unauthorized (bad API key?)", transient=False)
        if resp.status_code != 200:
            raise SourceError("tmdb", f"tv search HTTP {resp.status_code}", transient=True)

        data = resp.json()
        results = data.get("results", []) if isinstance(data, dict) else []
        return [c for c in (_tv_search_hit_to_candidate(r) for r in results) if c is not None][
            :limit
        ]

    def _get_movie_details(self, tmdb_id: str) -> Candidate | None:
        """Fetch /movie/{id} for richer details (runtime, collection)."""
        try:
            resp = self.transport.request(
                "GET",
                f"{BASE_URL}/movie/{tmdb_id}",
                params={"api_key": self.api_key},
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tmdb", f"details failed: {exc}", transient=True) from exc

        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise SourceError("tmdb", f"details HTTP {resp.status_code}", transient=True)

        data = resp.json()
        if not isinstance(data, dict):
            return None
        return _movie_details_to_candidate(data, external_tmdb_id=tmdb_id)

    def _find_by_imdb(self, imdb_id: str) -> Candidate | None:
        """Resolve an IMDb ID to a TMDB movie via the /find endpoint."""
        try:
            resp = self.transport.request(
                "GET",
                f"{BASE_URL}/find/{imdb_id}",
                params={"api_key": self.api_key, "external_source": "imdb_id"},
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("tmdb", f"find failed: {exc}", transient=True) from exc

        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict):
            return None
        movies = data.get("movie_results", [])
        if not movies:
            return None
        first = movies[0]
        tmdb_id = str(first.get("id", ""))
        if not tmdb_id:
            return None
        return _movie_search_hit_to_candidate(first)


# --- JSON → Candidate converters ----------------------------------------


def _parse_year(date_str: str | None) -> int | None:
    """Parse a TMDB date string (YYYY-MM-DD) into a year, or None."""
    if not date_str:
        return None
    try:
        return _dt.date.fromisoformat(date_str).year
    except ValueError:
        return None


def _movie_search_hit_to_candidate(hit: dict[str, Any]) -> Candidate | None:
    """Convert a single /search/movie result to a Candidate."""
    if not isinstance(hit, dict):
        return None
    tmdb_id = hit.get("id")
    title = hit.get("title") or hit.get("original_title")
    if tmdb_id is None or not title:
        return None
    return Candidate(
        source="tmdb",
        source_id=str(tmdb_id),
        title=title,
        year=_parse_year(hit.get("release_date")),
        runtime_minutes=None,  # not in /search response; needs /movie/{id}
        overview=hit.get("overview"),
        genres=(),  # not in /search response (genre_ids is just IDs)
        cast=(),
        director=None,
        collection=None,
        external_ids={"tmdb": str(tmdb_id)},
    )


def _movie_details_to_candidate(
    data: dict[str, Any],
    *,
    external_tmdb_id: str | None = None,
) -> Candidate | None:
    """Convert a /movie/{id} response to a richer Candidate.

    This is called from :meth:`TMDB._get_movie_details` and includes
    fields the search response doesn't carry: runtime, genres (by
    name), collection name. Cast is *not* included here — the search
    call is the hot path, and we'd hit TMDB's /credits endpoint
    separately for cast (Phase 5 enrichment).
    """
    if not isinstance(data, dict):
        return None
    tmdb_id = data.get("id")
    title = data.get("title") or data.get("original_title")
    if tmdb_id is None or not title:
        return None

    # Genres: list of {"id": ..., "name": ...}
    genre_dicts = data.get("genres", []) or []
    genres: tuple[str, ...] = tuple(
        g["name"] for g in genre_dicts if isinstance(g, dict) and "name" in g
    )

    # Collection: {"id": ..., "name": ...} or None
    collection_dict = data.get("belongs_to_collection")
    collection: str | None = None
    if isinstance(collection_dict, dict):
        collection = collection_dict.get("name")

    # External IDs (imdb_id is on /movie/{id}, not /search)
    external_ids: dict[str, str] = {"tmdb": str(tmdb_id)}
    imdb_id = data.get("imdb_id")
    if isinstance(imdb_id, str) and imdb_id:
        external_ids["imdb"] = imdb_id

    return Candidate(
        source="tmdb",
        source_id=str(tmdb_id),
        title=title,
        year=_parse_year(data.get("release_date")),
        runtime_minutes=int(data["runtime"]) if data.get("runtime") else None,
        overview=data.get("overview"),
        genres=genres,
        cast=(),
        director=None,
        collection=collection,
        external_ids=external_ids,
    )


def _tv_search_hit_to_candidate(hit: dict[str, Any]) -> Candidate | None:
    """Convert a single /search/tv result to a Candidate."""
    if not isinstance(hit, dict):
        return None
    tmdb_id = hit.get("id")
    title = hit.get("name") or hit.get("original_name")
    if tmdb_id is None or not title:
        return None
    return Candidate(
        source="tmdb",
        source_id=str(tmdb_id),
        title=title,
        year=_parse_year(hit.get("first_air_date")),
        runtime_minutes=None,
        overview=hit.get("overview"),
        genres=(),
        cast=(),
        director=None,
        collection=None,
        external_ids={"tmdb": str(tmdb_id)},
    )


# --- Default transport singleton (module-level) -------------------------

_default_transport_instance: Transport | None = None


def _get_default_transport() -> Transport:
    """Return a shared :class:`HttpTransport` (lazy singleton)."""
    global _default_transport_instance
    if _default_transport_instance is None:
        from ..http import HttpTransport  # local import to avoid cycle

        _default_transport_instance = HttpTransport()
    return _default_transport_instance
