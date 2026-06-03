# SPDX-License-Identifier: AGPL-3.0-or-later
"""MusicBrainz source client.

Implements the :class:`~plex_matcher.sources.base.Source` protocol
against ``https://musicbrainz.org/ws/2``. MusicBrainz is the
canonical open music metadata database (artists, albums, recordings).

Auth: no API key required. Rate limit: ~50 req/s with a descriptive
``User-Agent`` (our transport sends the ``musicbrainz_contact`` string
from config).

API contract:

* ``GET /ws/2/artist/?query=artist:{NAME}&fmt=json&limit=N``
* ``GET /ws/2/release-group/?query=release:{NAME}&artist:{MBID}&fmt=json&limit=N``
* ``GET /ws/2/recording/?query=recording:{NAME}&artist:{MBID}&fmt=json&limit=N``

Reference: https://musicbrainz.org/doc/MusicBrainz_API

Note:
    Music filename parsing is not yet implemented. Users construct
    music queries programmatically (``ParsedQuery`` with
    ``media_type=ARTIST``/``ALBUM``/``TRACK``) or through the HTTP
    service's ``/match`` endpoint. The :func:`source_applies` function
    in :mod:`.base` restricts the source to these media types.
"""

from __future__ import annotations

import logging
from typing import Any

from ..errors import SourceError
from ..http import Transport
from ..models import Candidate, MediaType, ParsedQuery
from .base import Source

_log = logging.getLogger(__name__)

#: MusicBrainz API base URL (ends with ``/ws/2``).
BASE_URL = "https://musicbrainz.org/ws/2"


class MusicBrainz(Source):
    """MusicBrainz source adapter.

    Args:
        contact: Contact string for the ``User-Agent`` header (per
            MusicBrainz ToS). Default: the project's contact URL.
        transport: HTTP transport (default:
            :class:`~plex_matcher.http.HttpTransport`). Override in
            tests with a :class:`~plex_matcher.http.CassetteTransport`.
    """

    name: str = "musicbrainz"

    def __init__(self, contact: str = "", transport: Transport | None = None) -> None:
        self.contact = contact
        self.transport: Transport
        if transport is not None:
            self.transport = transport
        else:
            from ..http import HttpTransport

            self.transport = HttpTransport()

    # --- Public API -------------------------------------------------------

    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]:
        """Search MusicBrainz.

        Dispatches to the appropriate endpoint based on media type:
        ``ARTIST`` → ``/artist``, ``ALBUM`` → ``/release-group``,
        ``TRACK`` → ``/recording``. Returns an empty list for
        unsupported media types (movie/show/season/episode).
        """
        if query.media_type is MediaType.ARTIST:
            return self._search_artist(query, limit=limit)
        if query.media_type is MediaType.ALBUM:
            return self._search_album(query, limit=limit)
        if query.media_type is MediaType.TRACK:
            return self._search_track(query, limit=limit)
        return []

    def lookup(self, external_id: str, *, kind: str) -> Candidate | None:
        """Look up a candidate by MusicBrainz ID.

        Only supports ``kind="musicbrainz"``. Returns a basic candidate
        (no artist-search enrichment — Phase 5+).

        Args:
            external_id: The MusicBrainz UUID as a string.
            kind: ``"musicbrainz"`` only.

        Returns:
            A :class:`Candidate` or None if not found.
        """
        if kind != "musicbrainz":
            return None
        # For now, lookup by MBID is a basic stub that constructs a
        # minimal candidate. Full enrichment (artist details, album
        # listing) is deferred to Phase 5+.
        return Candidate(
            source="musicbrainz",
            source_id=external_id,
            title="",
            external_ids={"musicbrainz": external_id},
        )

    # --- Search helpers ---------------------------------------------------

    def _search_artist(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        """GET /ws/2/artist/ and return candidates."""
        params: dict[str, str | int | float | bool | None] = {
            "query": f"artist:{query.title}",
            "fmt": "json",
            "limit": limit,
        }
        resp = self._request("GET", f"{BASE_URL}/artist", params=params)
        if resp.status_code != 200:
            raise SourceError(
                "musicbrainz",
                f"artist search HTTP {resp.status_code}",
                transient=True,
            )
        data = resp.json()
        raw = [
            _artist_to_candidate(a)
            for a in (data.get("artists", []) if isinstance(data, dict) else [])
        ]
        return [c for c in raw if c is not None][:limit]

    def _search_album(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        """GET /ws/2/release-group/ and return candidates."""
        params: dict[str, str | int | float | bool | None] = {
            "query": f"release:{query.title}",
            "fmt": "json",
            "limit": limit,
        }
        # If the query carries an artist hint (title like "Artist - Album"),
        # we could refine. For now, just search by release name.
        resp = self._request("GET", f"{BASE_URL}/release-group", params=params)
        if resp.status_code != 200:
            raise SourceError(
                "musicbrainz",
                f"album search HTTP {resp.status_code}",
                transient=True,
            )
        data = resp.json()
        raw = [
            _release_group_to_candidate(rg)
            for rg in (data.get("release-groups", []) if isinstance(data, dict) else [])
        ]
        return [c for c in raw if c is not None][:limit]

    def _search_track(self, query: ParsedQuery, *, limit: int) -> list[Candidate]:
        """GET /ws/2/recording/ and return candidates."""
        params: dict[str, str | int | float | bool | None] = {
            "query": f"recording:{query.title}",
            "fmt": "json",
            "limit": limit,
        }
        resp = self._request("GET", f"{BASE_URL}/recording", params=params)
        if resp.status_code != 200:
            raise SourceError(
                "musicbrainz",
                f"track search HTTP {resp.status_code}",
                transient=True,
            )
        data = resp.json()
        raw = [
            _recording_to_candidate(rec)
            for rec in (data.get("recordings", []) if isinstance(data, dict) else [])
        ]
        return [c for c in raw if c is not None][:limit]

    # --- Low-level request -----------------------------------------------

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
    ) -> Any:
        """Thin wrapper around ``self.transport.request`` with musicbrainz defaults."""
        headers: dict[str, str] = {}
        if self.contact:
            headers.setdefault("User-Agent", self.contact)
        try:
            return self.transport.request(
                method,
                url,
                params=params,
                headers=headers,
                timeout=5.0,
            )
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("musicbrainz", f"request failed: {exc}", transient=True) from exc


# --- JSON → Candidate converters ----------------------------------------


def _artist_to_candidate(data: dict[str, Any]) -> Candidate | None:
    """Convert a single /artist search result to a Candidate."""
    if not isinstance(data, dict):
        return None
    mbid = data.get("id")
    name = data.get("name")
    if not mbid or not name:
        return None
    # Artist year comes from life-span.begin (the formation year).
    year: int | None = None
    lifespan = data.get("life-span")
    if isinstance(lifespan, dict):
        begin = lifespan.get("begin")
        if isinstance(begin, str) and begin.isdigit():
            year = int(begin)
    return Candidate(
        source="musicbrainz",
        source_id=str(mbid),
        title=name,
        year=year,
        overview=data.get("disambiguation"),
        external_ids={"musicbrainz": str(mbid)},
    )


def _release_group_to_candidate(data: dict[str, Any]) -> Candidate | None:
    """Convert a single /release-group search result to a Candidate."""
    if not isinstance(data, dict):
        return None
    mbid = data.get("id")
    title = data.get("title")
    if not mbid or not title:
        return None
    year: int | None = None
    # Release date as "YYYY-MM-DD" or "YYYY" from first-release-date.
    first_release = data.get("first-release-date")
    if isinstance(first_release, str):
        year_str = first_release.split("-")[0]
        if year_str.isdigit():
            year = int(year_str)
    # Primary type / secondary types.
    primary = data.get("primary-type") or ""
    secondary_list = data.get("secondary-types", []) or []
    genres: tuple[str, ...] = ()
    if primary:
        genres = (primary,)
    if secondary_list:
        genres = genres + tuple(str(s) for s in secondary_list if isinstance(s, str))
    # Artist credit (first artist).
    artist_name: str | None = None
    credits = data.get("artist-credit", [])
    if credits and isinstance(credits[0], dict):
        ac = credits[0].get("artist")
        if isinstance(ac, dict):
            artist_name = ac.get("name")
    return Candidate(
        source="musicbrainz",
        source_id=str(mbid),
        title=title,
        year=year,
        genres=genres,
        collection=artist_name,
        external_ids={"musicbrainz": str(mbid)},
    )


def _recording_to_candidate(data: dict[str, Any]) -> Candidate | None:
    """Convert a single /recording search result to a Candidate."""
    if not isinstance(data, dict):
        return None
    mbid = data.get("id")
    title = data.get("title")
    if not mbid or not title:
        return None
    year: int | None = None
    # Recording usually doesn't carry year directly; look at first
    # release date if available.
    releases = data.get("releases", [])
    first_release = None
    if releases and isinstance(releases[0], dict):
        first_release = releases[0].get("date")
    if isinstance(first_release, str):
        year_str = first_release.split("-")[0]
        if year_str.isdigit():
            year = int(year_str)
    # Artist name from the first artist-credit.
    artist_name: str | None = None
    credits = data.get("artist-credit", [])
    if credits and isinstance(credits[0], dict):
        ac = credits[0].get("artist")
        if isinstance(ac, dict):
            artist_name = ac.get("name")
    return Candidate(
        source="musicbrainz",
        source_id=str(mbid),
        title=title,
        year=year,
        runtime_minutes=None,
        cast=(),
        collection=artist_name,
        external_ids={"musicbrainz": str(mbid)},
    )
