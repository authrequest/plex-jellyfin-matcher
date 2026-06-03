# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP service exposing the matching engine over JSON.

A thin stdlib-only HTTP wrapper around :class:`MatchController`. The
service implements two API surfaces:

* **Plex-compatible** — ``POST /library/metadata/matches`` accepts
  the Plex Custom Metadata Provider request body and returns a
  Plex-shaped ``MediaContainer`` JSON. The Jellyfin C# plugin calls
  this endpoint, so the wire format matches Plex's cloud API.
* **Native** — ``POST /match`` and ``POST /match-folder`` accept
  simpler JSON for direct CLI/HTTP clients.

Why stdlib only? ``http.server`` ships with Python, has no version
skew with the matching engine, and is fast enough for our
throughput (~10 req/s per Jellyfin server, ~1 req/s per file).
Production users who need async/concurrent-request handling can
swap in ``uvicorn`` + FastAPI by replacing :class:`MatchRequestHandler`
with a FastAPI app (the handler interface is small).

Endpoints
---------

* ``GET  /health`` → ``{"status": "ok", "version": "0.1.0"}``
* ``GET  /version`` → ``{"version": "0.1.0"}``
* ``POST /match`` → ``{"file_path": "..."}`` → :class:`MatchResult` JSON
* ``POST /match-folder`` → ``{"folder_path": "...", "recursive": false}``
  → list of :class:`MatchResult` JSON
* ``POST /library/metadata/matches`` → Plex-compatible request body →
  Plex-compatible response
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Config
from .controller import MatchController
from .errors import AllSourcesDownError, MatchError
from .models import (
    MediaType,
    MatchResult,
    ParsedQuery,
)

_log = logging.getLogger(__name__)

#: Default port for the service (chosen to not conflict with common
#: services; Plex uses 32400, Jellyfin 8096).
DEFAULT_PORT: int = 8765

#: Default bind address. ``127.0.0.1`` is the safe default for
#: single-host Jellyfin integrations. Set to ``0.0.0.0`` to listen
#: on all interfaces (e.g. when the service runs on a different
#: host than Jellyfin).
DEFAULT_HOST: str = "127.0.0.1"


# --- Plex Custom Metadata Provider API compatibility ---------------------


#: Mapping from Plex type codes (``1..4``) to our :class:`MediaType`.
_PLEX_TYPE_TO_MEDIA: dict[int, MediaType] = {
    1: MediaType.MOVIE,
    2: MediaType.SHOW,
    3: MediaType.SEASON,
    4: MediaType.EPISODE,
}


def _plex_request_to_our(plex_req: dict[str, Any]) -> tuple[ParsedQuery, dict[str, Any]]:
    """Translate a Plex request body to a :class:`ParsedQuery`.

    Plex sends::

        {
            "type": 1,        // 1=movie, 2=show, 3=season, 4=episode
            "title": "...",
            "year": 2008,
            "guid": "plex://...",   // optional
            "lang": "en-US",        // ignored
            "manual": false,        // ignored
            "includeAdult": true,   // ignored
            "filename": "...",      // optional
            "hash": "..."           // optional
        }

    For episodes, callers (the Jellyfin C# plugin) may also send:

    * ``season`` / ``episode`` (int)
    * ``episodeTitle`` (str) — the per-episode title, used as a
      confirmation signal in the request and surfaced in the response.

    Returns a ``(query, extras)`` tuple. ``extras`` is a dict of
    fields the Plex request may carry but our model doesn't
    (preserved for future use).
    """
    title = str(plex_req.get("title", "")).strip()
    year_raw = plex_req.get("year")
    year = int(year_raw) if isinstance(year_raw, (int, float)) and year_raw else None
    media_type = _PLEX_TYPE_TO_MEDIA.get(int(plex_req.get("type", 1)), MediaType.MOVIE)
    season_raw = plex_req.get("season")
    season = int(season_raw) if isinstance(season_raw, (int, float)) and season_raw else None
    episode_raw = plex_req.get("episode")
    episode = int(episode_raw) if isinstance(episode_raw, (int, float)) and episode_raw else None
    episode_title = plex_req.get("episodeTitle")
    if not isinstance(episode_title, str):
        episode_title = None
    extras = {
        "guid": plex_req.get("guid"),
        "lang": plex_req.get("lang"),
        "filename": plex_req.get("filename"),
    }
    return (
        ParsedQuery(
            media_type=media_type,
            title=title,
            year=year,
            season=season,
            episode=episode,
            episode_title=episode_title,
            raw_filename=str(plex_req.get("filename", "")) or None,
        ),
        extras,
    )


def _our_result_to_plex(result: MatchResult) -> dict[str, Any]:
    """Translate a :class:`MatchResult` to a Plex-shaped response.

    Plex expects a ``MediaContainer`` with a ``Metadata`` array. Each
    metadata entry is keyed by ``guid`` (``tv.plex.agents.movie://<id>``).
    We only include the winner; alternatives are dropped (Plex picks
    one, not several).

    This is the wire format the Jellyfin C# plugin consumes.
    """
    metadata: list[dict[str, Any]] = []
    if result.winner is not None and result.winner_score is not None:
        cand = result.winner
        if result.query.media_type is MediaType.MOVIE:
            agent = "tv.plex.agents.movie"
        elif result.query.media_type in (MediaType.SHOW, MediaType.SEASON, MediaType.EPISODE):
            agent = "tv.plex.agents.series"
        else:
            agent = "tv.plex.agents.movie"
        guid = f"{agent}://{cand.source}/{cand.source_id}"
        entry: dict[str, Any] = {
            "title": cand.title,
            "year": cand.year,
            "guid": guid,
            "score": round(result.winner_score.total * 100),
            "source": cand.source,
            "sourceId": cand.source_id,
        }
        if cand.runtime_minutes is not None:
            entry["duration"] = cand.runtime_minutes * 60 * 1000  # Plex uses ms
        if cand.overview:
            entry["summary"] = cand.overview
        if cand.genres:
            entry["Genre"] = [{"tag": g} for g in cand.genres]
        if cand.cast:
            entry["Role"] = [{"tag": a} for a in cand.cast]
        if cand.director:
            entry["Director"] = [{"tag": cand.director}]
        if cand.collection:
            entry["Collection"] = [{"tag": cand.collection}]
        if cand.external_ids:
            entry["Guid"] = [
                {"id": f"tv.plex.agents.{kind}://{val}"} for kind, val in cand.external_ids.items()
            ]
        # For TV episode queries, surface the season/episode/title
        # from the parsed query so the C# plugin can confirm the
        # match at the episode level. The match itself is at the
        # show level (we don't have episode-level candidates).
        if result.query.media_type is MediaType.EPISODE:
            if result.query.season is not None:
                entry["season"] = result.query.season
            if result.query.episode is not None:
                entry["episode"] = result.query.episode
            if result.query.episode_title:
                entry["episodeTitle"] = result.query.episode_title
        metadata.append(entry)

    return {
        "MediaContainer": {
            "size": len(metadata),
            "Metadata": metadata,
        }
    }


# --- Service class ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MatchService:
    """The HTTP service. Wraps a :class:`MatchController` per-request.

    The service is stateless across requests: each request creates
    its own controller (which spawns a thread-pool for fan-out). The
    service itself owns the :class:`ThreadingHTTPServer` lifecycle.

    Args:
        config: A :class:`Config` with at least one source configured.
        host: Bind address (default: ``127.0.0.1``).
        port: Listen port (default: 8765).
        controller_factory: Optional callable to build a controller
            per request. Default: ``MatchController``. Tests use
            this to inject a controller with mock sources.

    Thread-safety
    -------------
    The :class:`ThreadingHTTPServer` handles one request per thread;
    each controller has its own thread-pool. No shared mutable state.
    """

    config: Config
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    controller_factory: Callable[[Config], MatchController] = MatchController

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        """Build a :class:`BaseHTTPRequestHandler` subclass bound to ``self``.

        The closure captures ``self`` (the service), so each handler
        instance has access to the config and controller factory.
        """

        outer = self

        class _Handler(BaseHTTPRequestHandler):
            # Quieter logs by default; service-level logging is enough.
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                _log.debug(format, *args)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": "ok", "version": __version__},
                    )
                elif self.path == "/version":
                    self._send_json(HTTPStatus.OK, {"version": __version__})
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": f"unknown path: {self.path}"},
                    )

            def do_POST(self) -> None:  # noqa: N802
                try:
                    body = self._read_json_body()
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return

                if self.path == "/match":
                    self._handle_match(body)
                elif self.path == "/match-folder":
                    self._handle_match_folder(body)
                elif self.path == "/library/metadata/matches":
                    self._handle_plex_matches(body)
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": f"unknown path: {self.path}"},
                    )

            # --- Request handlers -------------------------------------

            def _handle_match(self, body: dict[str, Any]) -> None:
                file_path = body.get("file_path")
                if not isinstance(file_path, str) or not file_path:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "file_path (str) is required"},
                    )
                    return
                controller = outer._build_controller(body)
                try:
                    result = controller.match(file_path)
                except AllSourcesDownError as exc:
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {
                            "error": "all sources down",
                            "failures": [_source_error_to_dict(f) for f in exc.failures],
                        },
                    )
                    return
                except MatchError as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": str(exc)},
                    )
                    return
                finally:
                    controller.close()
                self._send_json(HTTPStatus.OK, _result_to_dict(result))

            def _handle_match_folder(self, body: dict[str, Any]) -> None:
                folder_path = body.get("folder_path")
                recursive = bool(body.get("recursive", False))
                if not isinstance(folder_path, str) or not folder_path:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "folder_path (str) is required"},
                    )
                    return
                folder = Path(folder_path)
                if not folder.is_dir():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"not a directory: {folder_path}"},
                    )
                    return
                # Build a list of video files (mirror CLI logic).
                from .cli import _list_video_files

                files = _list_video_files(folder, recursive=recursive)
                controller = outer._build_controller(body)
                results: list[dict[str, Any]] = []
                try:
                    for p in files:
                        try:
                            result = controller.match(p)
                        except (AllSourcesDownError, MatchError) as exc:
                            results.append({"file": str(p), "error": str(exc)})
                            continue
                        d = _result_to_dict(result)
                        d["file"] = str(p)
                        results.append(d)
                finally:
                    controller.close()
                self._send_json(HTTPStatus.OK, {"results": results})

            def _handle_plex_matches(self, body: dict[str, Any]) -> None:
                """Plex Custom Metadata Provider compatibility endpoint."""
                try:
                    query, _extras = _plex_request_to_our(body)
                except (ValueError, TypeError) as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"invalid Plex request: {exc}"},
                    )
                    return
                controller = outer._build_controller(body)
                try:
                    result = controller.match_query(query)
                except AllSourcesDownError:
                    # Plex expects an empty MediaContainer, not an error,
                    # when no matches are found. We return an empty
                    # container and let the client fall back to the next
                    # metadata source.
                    self._send_json(
                        HTTPStatus.OK,
                        {"MediaContainer": {"size": 0, "Metadata": []}},
                    )
                    return
                except MatchError as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": str(exc)},
                    )
                    return
                finally:
                    controller.close()
                self._send_json(HTTPStatus.OK, _our_result_to_plex(result))

            # --- I/O helpers -----------------------------------------

            def _read_json_body(self) -> dict[str, Any]:
                length_str = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_str)
                except ValueError as exc:
                    raise ValueError(f"bad Content-Length: {length_str!r}") from exc
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ValueError(f"malformed JSON body: {exc}") from exc
                if not isinstance(data, dict):
                    raise ValueError("body must be a JSON object")
                return data

            def _send_json(self, status: HTTPStatus, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return _Handler

    def serve_forever(self) -> None:
        """Start the HTTP server and block until ``shutdown()`` is called.

        Standard :class:`ThreadingHTTPServer` flow. Use
        :meth:`serve_in_thread` from tests / production entry points
        that need to call :meth:`shutdown` from another thread.
        """
        handler = self.make_handler()
        server = ThreadingHTTPServer((self.host, self.port), handler)
        try:
            _log.info(
                "plex-matcher service listening on http://%s:%d",
                self.host,
                self.port,
            )
            server.serve_forever()
        finally:
            server.server_close()

    def serve_in_thread(self) -> tuple[ThreadingHTTPServer, threading.Thread]:
        """Start the server in a background thread.

        Returns:
            ``(server, thread)``. The caller is responsible for calling
            ``server.shutdown()`` and ``thread.join()`` when done.
        """
        handler = self.make_handler()
        server = ThreadingHTTPServer((self.host, self.port), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _log.info(
            "plex-matcher service listening on http://%s:%d (threaded)",
            self.host,
            self.port,
        )
        return server, thread

    def _build_controller(self, body: dict[str, Any]) -> MatchController:
        """Build a controller for one request. Stateless."""
        # The body may carry per-request API keys (``tmdb_api_key``,
        # ``omdb_api_key``). If present, layer them on top of the
        # service's config.
        overrides: dict[str, Any] = {}
        if "tmdb_api_key" in body:
            overrides["tmdb_api_key"] = body["tmdb_api_key"]
        if "omdb_api_key" in body:
            overrides["omdb_api_key"] = body["omdb_api_key"]
        if "tvdb_api_key" in body:
            overrides["tvdb_api_key"] = body["tvdb_api_key"]
        if "tvdb_pin" in body:
            overrides["tvdb_pin"] = body["tvdb_pin"]
        config = self.config.with_overrides(**overrides) if overrides else self.config
        return self.controller_factory(config)


# --- Helpers ------------------------------------------------------------


def _result_to_dict(result: MatchResult) -> dict[str, Any]:
    """Convert a :class:`MatchResult` to a JSON-serializable dict."""
    d: dict[str, Any] = {
        "kind": result.kind.name,
        "query": dataclasses.asdict(result.query),
        "reason": result.reason,
    }
    if result.winner is not None:
        d["winner"] = dataclasses.asdict(result.winner)
    if result.winner_score is not None:
        d["winner_score"] = dataclasses.asdict(result.winner_score)
    d["alternatives"] = [
        {"candidate": dataclasses.asdict(c), "score": dataclasses.asdict(s)}
        for c, s in result.alternatives
    ]
    d["threshold"] = result.threshold
    return d


def _source_error_to_dict(exc: Any) -> dict[str, Any]:
    return {
        "source": getattr(exc, "source", "unknown"),
        "reason": str(exc),
        "transient": getattr(exc, "transient", True),
    }


__all__ = ["MatchService", "DEFAULT_HOST", "DEFAULT_PORT"]
