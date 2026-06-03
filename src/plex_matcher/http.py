# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP transport layer.

Abstracts the network round-trip so source clients (TMDB, OMDb, etc.)
can be tested without hitting the network. The contract is the
:class:`Transport` protocol; two implementations ship in-tree:

* :class:`HttpTransport` — production, uses :mod:`urllib.request`
  (stdlib only, no ``httpx`` dependency required).
* :class:`CassetteTransport` — test, replays recorded HTTP exchanges
  from JSON files under ``tests/cassettes/``.

Why urllib over httpx? ``httpx`` is a great library but it's a heavy
dep (~200KB) for a feature (multi-source fan-out to 4 APIs) that
only needs 4 HTTP endpoints. urllib is stdlib, has no version-skew
risk, and is plenty fast for our throughput (~10 requests per match,
serialized through the source's thread-pool).

Caveats:

* urllib's default ``User-Agent`` is ``Python-urllib/X.Y``, which
  some APIs (MusicBrainz in particular) reject. We send a custom UA
  on every request so the matcher is identifiable.
* urllib raises :class:`urllib.error.URLError` (not a clean HTTP
  status) on 4xx/5xx; we wrap it in :class:`SourceError` so callers
  only ever see the domain error.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .errors import SourceError


#: Default User-Agent string sent on every request. Some APIs (notably
#: MusicBrainz) require a descriptive UA; we identify the library and
#: a contact channel.
DEFAULT_USER_AGENT: str = (
    "plex-jellyfin-matcher/0.1 (+https://github.com/authrequest/plex-jellyfin-matcher)"
)


def _normalize_url(url: str) -> str:
    """Re-encode a URL with query parameters sorted alphabetically.

    Used by :class:`CassetteTransport` so cassette authors can write
    URLs in any parameter order and still match the request.
    """
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    # parse_qsl preserves order, sort, re-encode
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    pairs.sort()
    new_qs = urllib.parse.urlencode(pairs)
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, new_qs, parsed.fragment)
    )


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """A single HTTP response, as seen by source clients.

    Mirrors the shape of ``requests.Response`` closely enough to be a
    drop-in mental model. ``body`` is the raw bytes; ``text`` is the
    decoded form (UTF-8, with errors='replace' so a malformed payload
    never raises on read).
    """

    status_code: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        """Decode ``body`` as UTF-8 (replacing invalid bytes)."""
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """Parse ``body`` as JSON. Raises :class:`SourceError` on parse error."""
        try:
            return json.loads(self.body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SourceError(
                "http",
                f"malformed JSON in response: {exc}",
                transient=False,
            ) from exc

    def raise_for_status(self) -> None:
        """Raise :class:`SourceError` on 4xx/5xx."""
        if 400 <= self.status_code < 600:
            raise SourceError(
                "http",
                f"HTTP {self.status_code}: {self.text[:200]!r}",
                transient=self.status_code >= 500,  # 5xx is transient; 4xx is not
            )


@runtime_checkable
class Transport(Protocol):
    """A network round-trip abstraction.

    Implementations are safe to call from multiple threads (urllib is;
    the cassette transport is pure-Python and read-only).
    """

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse:
        """Issue an HTTP request and return the response.

        Args:
            method: ``"GET"``, ``"POST"``, etc.
            url: The full URL (query string may be appended from ``params``).
            params: Optional query-string parameters. ``None`` values are
                omitted (so we don't send ``"?key=None"``); other values
                are URL-encoded via :func:`urllib.parse.urlencode`.
            headers: Optional request headers (e.g. ``User-Agent``,
                ``Accept``, ``Authorization``). The transport may add
                defaults (``User-Agent`` if not provided).
            body: Optional request body bytes (for POST/PUT). When set,
                ``params`` is still appended to the URL query string.
            timeout: Socket timeout in seconds.

        Returns:
            An :class:`HttpResponse`. Callers are expected to call
            :meth:`HttpResponse.raise_for_status` to convert 4xx/5xx
            into :class:`SourceError`.

        Raises:
            SourceError: on network failure (DNS, connect, timeout,
                malformed response). All urllib-internal exceptions
                are caught and re-raised as :class:`SourceError`.
        """
        ...


# --- Production transport: urllib ----------------------------------------


class HttpTransport:
    """Production transport backed by :mod:`urllib.request`.

    Stateless and thread-safe. The ``user_agent`` is sent on every
    request unless the caller provides their own ``User-Agent`` header.
    """

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT) -> None:
        self.user_agent = user_agent

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse:
        # Build the full URL with query string.
        full_url = url
        if params:
            # Drop None values so we don't send "?apikey=None"
            cleaned = {k: v for k, v in params.items() if v is not None}
            if cleaned:
                qs = urllib.parse.urlencode(cleaned)
                sep = "&" if "?" in url else "?"
                full_url = f"{url}{sep}{qs}"

        # Merge default User-Agent with caller's headers.
        merged_headers = dict(headers or {})
        merged_headers.setdefault("User-Agent", self.user_agent)
        merged_headers.setdefault("Accept", "application/json")

        req = urllib.request.Request(
            full_url,
            data=body,
            method=method,
            headers=merged_headers,
        )

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                return HttpResponse(
                    status_code=resp.status,
                    body=resp.read(),
                    headers=dict(resp.headers.items()),
                )
        except urllib.error.HTTPError as exc:
            # 4xx / 5xx: still return a HttpResponse so the caller can
            # inspect the body (e.g. parse OMDb's {"Response":"False"}).
            return HttpResponse(
                status_code=exc.code,
                body=exc.read() if hasattr(exc, "read") else b"",
                headers=dict(exc.headers.items()) if exc.headers else {},
            )
        except urllib.error.URLError as exc:
            raise SourceError("http", f"network error: {exc.reason}", transient=True) from exc
        except (TimeoutError, OSError) as exc:
            raise SourceError("http", f"network timeout: {exc}", transient=True) from exc


# --- Test transport: cassette replay ------------------------------------


@dataclass(frozen=True, slots=True)
class Cassette:
    """A recorded HTTP exchange, stored on disk as JSON.

    One cassette = one named recording. The cassette matches incoming
    requests by method + URL-with-query; on a miss it raises
    :class:`SourceError` so tests fail loudly instead of silently
    hitting the network.

    Cassettes are stored in ``tests/cassettes/{name}.json`` with the
    shape::

        {
            "name": "tmdb_search_dark_knight",
            "entries": [
                {
                    "request": {
                        "method": "GET",
                        "url": "https://api.themoviedb.org/3/search/movie?api_key=...&query=The+Dark+Knight"
                    },
                    "response": {
                        "status_code": 200,
                        "body": "{\"results\":[...]}",
                        "headers": {"Content-Type": "application/json"}
                    }
                }
            ]
        }
    """

    name: str
    entries: tuple[dict[str, Any], ...]

    @classmethod
    def load(cls, path: str | Path) -> Cassette:
        """Load a cassette from a JSON file."""
        p = Path(path)
        with p.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(
            name=data.get("name", p.stem),
            entries=tuple(data.get("entries", ())),
        )


class CassetteTransport:
    """Test transport that replays a :class:`Cassette` on every request.

    A request matches an entry iff its method (case-insensitive) and
    URL (including query string) match. On a match, the recorded
    response is returned (status, body, headers). On a miss,
    :class:`SourceError` is raised so the test fails loudly.

    Cassette state is **mutable** (``_calls`` records every request),
    so tests can assert on what was requested. The ``entries`` tuple
    is the immutable source-of-truth; ``_calls`` is the side-effect
    log.
    """

    def __init__(self, cassette: Cassette) -> None:
        self.cassette = cassette
        self._calls: list[dict[str, str]] = []

    @property
    def calls(self) -> tuple[dict[str, str], ...]:
        """A read-only view of requests received so far."""
        return tuple(self._calls)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse:
        # Build the same full URL we'd send on the wire.
        full_url = url
        if params:
            cleaned = {k: v for k, v in params.items() if v is not None}
            if cleaned:
                qs = urllib.parse.urlencode(cleaned)
                sep = "&" if "?" in url else "?"
                full_url = f"{url}{sep}{qs}"

        # Normalize the URL for matching so parameter order doesn't
        # matter (the cassette author may have written
        # ``?a=1&b=2`` but the caller passes ``params={"b": 2, "a": 1}``).
        normalized_url = _normalize_url(full_url)

        self._calls.append({"method": method.upper(), "url": full_url})

        for entry in self.cassette.entries:
            req = entry.get("request", {})
            if req.get("method", "").upper() != method.upper():
                continue
            if _normalize_url(req.get("url", "")) != normalized_url:
                continue
            resp = entry.get("response", {})
            return HttpResponse(
                status_code=int(resp.get("status_code", 200)),
                body=resp.get("body", "").encode("utf-8")
                if isinstance(resp.get("body"), str)
                else resp.get("body", b""),
                headers=dict(resp.get("headers", {})),
            )

        raise SourceError(
            "cassette",
            f"cassette {self.cassette.name!r} has no entry for "
            f"{method} {full_url!r}; recorded entries: "
            f"{[e.get('request', {}).get('url') for e in self.cassette.entries]}",
            transient=False,
        )
