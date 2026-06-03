# SPDX-License-Identifier: AGPL-3.0-or-later
"""Open Movie Database (OMDb) source client.

Implements the :class:`~plex_matcher.sources.base.Source` protocol
against ``https://www.omdbapi.com/``. OMDb is the verification source
for the MVP (returns IMDb + Rotten Tomatoes + Metacritic ratings in a
single call, free tier 1000 req/day).

API contract:
* ``GET /?apikey=KEY&s=TITLE&type=movie&y=YEAR`` (search by title)
* ``GET /?apikey=KEY&i=tt0468569`` (lookup by IMDb ID)
* ``GET /?apikey=KEY&t=TITLE&y=YEAR`` (search by exact title)

Reference: https://www.omdbapi.com/
"""

from __future__ import annotations

import logging
from typing import Any

from ..errors import SourceError
from ..http import Transport
from ..models import Candidate, MediaType, ParsedQuery
from .base import Source

_log = logging.getLogger(__name__)

#: OMDb base URL (HTTPS works on the free tier).
BASE_URL = "https://www.omdbapi.com/"

#: OMDb types: ``"movie"``, ``"series"``, ``"episode"``. Map our
#: :class:`MediaType` to OMDb's type parameter.
_MEDIA_TYPE_TO_OMDB: dict[MediaType, str] = {
    MediaType.MOVIE: "movie",
    MediaType.SHOW: "series",
    MediaType.SEASON: "series",
    MediaType.EPISODE: "episode",
}


class OMDb(Source):
    """OMDb source adapter.

    Args:
        api_key: OMDb API key (required).
        transport: HTTP transport (default: :class:`~plex_matcher.http.HttpTransport`).
            Override in tests with a :class:`~plex_matcher.http.CassetteTransport`.
    """

    name: str = "omdb"

    def __init__(self, api_key: str, transport: Transport | None = None) -> None:
        if not api_key:
            raise SourceError("omdb", "missing API key; set OMDB_API_KEY", transient=False)
        self.api_key = api_key
        self.transport: Transport
        if transport is not None:
            self.transport = transport
        else:
            from ..http import HttpTransport

            self.transport = HttpTransport()

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        """Search OMDb for the given query.

        Uses the ``s=`` (search) endpoint, filtered by ``type=`` and
        ``y=`` (year). OMDb returns at most 10 results per page and
        no pagination on the free tier, so ``limit`` is honored but
        never exceeded by upstream.

        OMDb's title search is loose — no relevance ranking. We
        return whatever it gives us; the scorer's cross-source
        consensus and title similarity handle ranking.
        """
        params: dict[str, str | int | float | bool | None] = {
            "apikey": self.api_key,
            "s": query.title,
        }
        omdb_type = _MEDIA_TYPE_TO_OMDB.get(query.media_type)
        if omdb_type is not None:
            params["type"] = omdb_type
        if query.year is not None:
            params["y"] = query.year

        try:
            resp = self.transport.request(
                "GET",
                BASE_URL,
                params=params,
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("omdb", f"search failed: {exc}", transient=True) from exc

        if resp.status_code != 200:
            raise SourceError("omdb", f"search HTTP {resp.status_code}", transient=True)

        data = resp.json()
        # OMDb returns {"Response": "False", "Error": "..."} on miss
        # or auth failure; we surface that as a non-transient error.
        if not isinstance(data, dict):
            raise SourceError("omdb", "non-JSON response", transient=False)
        if str(data.get("Response", "True")).lower() == "false":
            err = data.get("Error", "unknown error")
            if "Invalid API key" in err or "API key" in err:
                raise SourceError("omdb", f"auth: {err}", transient=False)
            # Not-found is not a hard error — return empty.
            return []

        results = data.get("Search", [])
        if not isinstance(results, list):
            return []
        return [c for c in (_omdb_search_hit_to_candidate(r) for r in results) if c is not None][
            :limit
        ]

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        """Look up by IMDb ID (OMDb's native key).

        Args:
            external_id: The IMDb ID (``tt0468569``).
            kind: Must be ``"imdb"`` for OMDb. Other kinds return None.

        Returns:
            A :class:`Candidate` or None on 404 / not found.
        """
        if kind != "imdb":
            return None
        try:
            resp = self.transport.request(
                "GET",
                BASE_URL,
                params={
                    "apikey": self.api_key,
                    "i": external_id,
                    # Request Rotten Tomatoes too; OMDb returns it
                    # in the Ratings array only if requested.
                    "tomatoes": "true",
                },
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("omdb", f"lookup failed: {exc}", transient=True) from exc

        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict):
            return None
        if str(data.get("Response", "True")).lower() == "false":
            return None
        return _omdb_details_to_candidate(data)


# --- JSON → Candidate converters ----------------------------------------


def _parse_runtime_minutes(runtime_str: str | None) -> int | None:
    """Parse OMDb's ``"142 min"`` runtime string into an int, or None."""
    if not runtime_str or not isinstance(runtime_str, str):
        return None
    # OMDb format: "142 min" — split on whitespace and take the first
    # numeric token.
    parts = runtime_str.split()
    for token in parts:
        try:
            return int(token)
        except ValueError:
            continue
    return None


def _parse_year(year_str: str | None) -> int | None:
    """Parse OMDb's year string (``"2008"`` or ``"2008-2013"`` for series)."""
    if not year_str or not isinstance(year_str, str):
        return None
    # Take the first year (start year for series).
    first = year_str.split("–")[0].split("-")[0].strip()
    try:
        return int(first)
    except ValueError:
        return None


def _omdb_search_hit_to_candidate(hit: dict[str, Any]) -> Candidate | None:
    """Convert a single OMDb search hit (from ``s=``) to a Candidate.

    Search hits are sparse — they include imdbID, Title, Year, Type,
    Poster. Runtime, plot, cast etc. require a follow-up lookup.
    """
    if not isinstance(hit, dict):
        return None
    imdb_id = hit.get("imdbID")
    title = hit.get("Title")
    if not imdb_id or not title:
        return None
    return Candidate(
        source="omdb",
        source_id=imdb_id,
        title=title,
        year=_parse_year(hit.get("Year")),
        runtime_minutes=None,  # not in search response
        overview=None,  # not in search response
        genres=(),  # not in search response
        cast=(),  # not in search response
        director=None,  # not in search response
        collection=None,  # OMDb doesn't have a collection concept
        external_ids={"imdb": imdb_id},
    )


def _omdb_details_to_candidate(data: dict[str, Any]) -> Candidate | None:
    """Convert a full OMDb response (from ``i=`` or ``t=``) to a Candidate.

    OMDb's detail response is rich: it includes plot, runtime, genre
    list, director, actors, IMDb/RT/Metacritic ratings, box office,
    and awards. We map the most useful fields.
    """
    if not isinstance(data, dict):
        return None
    imdb_id = data.get("imdbID")
    title = data.get("Title")
    if not imdb_id or not title:
        return None

    # Genres: comma-separated string, e.g. "Action, Crime, Drama"
    genres_str = data.get("Genre") or ""
    genres: tuple[str, ...] = tuple(g.strip() for g in genres_str.split(",") if g.strip())

    # Cast: comma-separated string, e.g. "Christian Bale, Heath Ledger"
    cast_str = data.get("Actors") or ""
    cast: tuple[str, ...] = tuple(a.strip() for a in cast_str.split(",") if a.strip())

    return Candidate(
        source="omdb",
        source_id=imdb_id,
        title=title,
        year=_parse_year(data.get("Year")),
        runtime_minutes=_parse_runtime_minutes(data.get("Runtime")),
        overview=data.get("Plot"),
        genres=genres,
        cast=cast,
        director=data.get("Director") or None,
        collection=None,  # OMDb doesn't expose collections
        external_ids={"imdb": imdb_id},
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
