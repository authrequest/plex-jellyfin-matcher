# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.service`.

These tests run a real :class:`ThreadingHTTPServer` on an ephemeral
port and exercise the HTTP endpoints with the standard-library
:mod:`urllib.request` client. No FastAPI / httpx / requests needed.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from plex_matcher import (
    Candidate,
    Config,
    MatchKind,
)
from plex_matcher.controller import MatchController
from plex_matcher.errors import SourceError
from plex_matcher.models import MatchResult, ParsedQuery
from plex_matcher.service import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    MatchService,
    _our_result_to_plex,
    _plex_request_to_our,
    _result_to_dict,
    _source_error_to_dict,
)
from plex_matcher.sources.base import FakeSource


# --- Test fixtures ------------------------------------------------------


def _free_port() -> int:
    """Find a free TCP port by binding to port 0 and reading back."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _candidate(
    source: str = "tmdb",
    *,
    source_id: str = "155",
    title: str = "The Dark Knight",
    year: int | None = 2008,
    imdb: str | None = "tt0468569",
    tmdb: str | None = "155",
) -> Candidate:
    ids: dict[str, str] = {}
    if imdb:
        ids["imdb"] = imdb
    if tmdb:
        ids["tmdb"] = tmdb
    return Candidate(
        source=source,
        source_id=source_id,
        title=title,
        year=year,
        external_ids=ids,
    )


@pytest.fixture
def service_url() -> str:
    """Start a service on a free port; return the base URL."""
    port = _free_port()
    cfg = Config(tmdb_api_key="k", omdb_api_key="k")
    src = FakeSource("tmdb", candidates_by_query={})
    service = MatchService(
        config=cfg,
        host="127.0.0.1",
        port=port,
        controller_factory=lambda c: MatchController(
            c,
            sources=(src,),
            executor=__import__("concurrent.futures").futures.ThreadPoolExecutor(
                max_workers=1,
            ),
        ),
    )
    server, thread = service.serve_in_thread()
    # Wait for the server to be ready.
    deadline = time.time() + 2.0
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                break
        except OSError:
            time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _http_get(url: str, *, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    """GET ``url``, return ``(status, headers, body)``."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items() if exc.headers else {}), exc.read()


def _http_post(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    """POST ``payload`` (JSON) to ``url``, return ``(status, headers, body)``."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items() if exc.headers else {}), exc.read()


# --- Service construction -----------------------------------------------


class TestServiceConstants:
    def test_default_host(self) -> None:
        assert DEFAULT_HOST == "127.0.0.1"

    def test_default_port(self) -> None:
        assert DEFAULT_PORT == 8765


# --- Health / version endpoints -----------------------------------------


class TestHealthEndpoint:
    def test_health_returns_ok(self, service_url: str) -> None:
        status, _, body = _http_get(f"{service_url}/health")
        assert status == 200
        data = json.loads(body)
        assert data["status"] == "ok"
        assert "version" in data

    def test_version_returns_version(self, service_url: str) -> None:
        status, _, body = _http_get(f"{service_url}/version")
        assert status == 200
        data = json.loads(body)
        assert "version" in data

    def test_unknown_path_returns_404(self, service_url: str) -> None:
        status, _, body = _http_get(f"{service_url}/nope")
        assert status == 404
        data = json.loads(body)
        assert "error" in data


# --- /match endpoint ----------------------------------------------------


class TestMatchEndpoint:
    def test_match_file_not_found(self, service_url: str) -> None:
        status, _, body = _http_post(
            f"{service_url}/match",
            {"file_path": ""},
        )
        assert status == 400
        data = json.loads(body)
        assert "file_path" in data["error"]

    def test_match_file_no_match(self, service_url: str, tmp_path) -> None:
        movie = tmp_path / "Unknown.mkv"
        movie.write_bytes(b"")
        status, _, body = _http_post(
            f"{service_url}/match",
            {"file_path": str(movie)},
        )
        assert status == 200
        data = json.loads(body)
        assert data["kind"] == "NO_MATCH"

    def test_match_file_with_candidate(self, service_url: str, tmp_path) -> None:
        # Restart the service with a FakeSource that returns the candidate.
        port = _free_port()
        good = _candidate()
        src = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        cfg = Config(tmdb_api_key="k", omdb_api_key="k")
        service = MatchService(
            config=cfg,
            host="127.0.0.1",
            port=port,
            controller_factory=lambda c: MatchController(
                c,
                sources=(src,),
                executor=__import__("concurrent.futures").futures.ThreadPoolExecutor(
                    max_workers=1,
                ),
            ),
        )
        server, thread = service.serve_in_thread()
        try:
            time.sleep(0.05)  # let the server bind
            movie = tmp_path / "The.Dark.Knight.2008.mkv"
            movie.write_bytes(b"")
            status, _, body = _http_post(
                f"http://127.0.0.1:{port}/match",
                {"file_path": str(movie)},
            )
            assert status == 200
            data = json.loads(body)
            # Filename-only with 1 source: 0.40 + 0.20 = 0.60 → NO_MATCH
            assert data["kind"] == "NO_MATCH"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_match_all_sources_down(self, tmp_path) -> None:
        port = _free_port()
        bad = FakeSource("tmdb", raise_on_search=SourceError("tmdb", "boom", transient=True))
        cfg = Config(tmdb_api_key="k")
        service = MatchService(
            config=cfg,
            host="127.0.0.1",
            port=port,
            controller_factory=lambda c: MatchController(
                c,
                sources=(bad,),
                executor=__import__("concurrent.futures").futures.ThreadPoolExecutor(
                    max_workers=1,
                ),
            ),
        )
        server, thread = service.serve_in_thread()
        try:
            time.sleep(0.05)
            movie = tmp_path / "Movie.mkv"
            movie.write_bytes(b"")
            status, _, body = _http_post(
                f"http://127.0.0.1:{port}/match",
                {"file_path": str(movie)},
            )
            assert status == 503
            data = json.loads(body)
            assert "all sources down" in data["error"]
            assert "failures" in data
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_match_with_per_request_api_keys(self, service_url: str, tmp_path) -> None:
        movie = tmp_path / "X.mkv"
        movie.write_bytes(b"")
        # Per-request keys should not crash; the FakeSource has no
        # candidates so we get NO_MATCH.
        status, _, body = _http_post(
            f"{service_url}/match",
            {"file_path": str(movie), "tmdb_api_key": "per-request"},
        )
        assert status == 200
        data = json.loads(body)
        assert data["kind"] == "NO_MATCH"

    def test_match_malformed_json(self, service_url: str) -> None:
        body = b"this is not json"
        req = urllib.request.Request(
            f"{service_url}/match",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 400

    def test_match_non_object_body(self, service_url: str) -> None:
        status, _, body = _http_post(
            f"{service_url}/match",
            ["not", "a", "dict"],
        )
        assert status == 400


# --- /match-folder endpoint --------------------------------------------


class TestMatchFolderEndpoint:
    def test_match_folder_requires_path(self, service_url: str) -> None:
        status, _, body = _http_post(
            f"{service_url}/match-folder",
            {},
        )
        assert status == 400
        data = json.loads(body)
        assert "folder_path" in data["error"]

    def test_match_folder_not_a_directory(self, service_url: str) -> None:
        status, _, body = _http_post(
            f"{service_url}/match-folder",
            {"folder_path": "/nonexistent/abc/xyz"},
        )
        assert status == 400
        data = json.loads(body)
        assert "not a directory" in data["error"]

    def test_match_folder_empty(self, service_url: str, tmp_path) -> None:
        status, _, body = _http_post(
            f"{service_url}/match-folder",
            {"folder_path": str(tmp_path)},
        )
        assert status == 200
        data = json.loads(body)
        assert data["results"] == []


# --- /library/metadata/matches endpoint (Plex compat) ------------------


class TestPlexCompatEndpoint:
    def test_plex_request_translation(self) -> None:
        q, extras = _plex_request_to_our(
            {
                "type": 1,
                "title": "The Dark Knight",
                "year": 2008,
            }
        )
        assert q.title == "The Dark Knight"
        assert q.year == 2008
        assert q.media_type.value == 1
        assert "guid" in extras

    def test_plex_request_episode(self) -> None:
        q, _ = _plex_request_to_our(
            {
                "type": 4,
                "title": "Adventure Time",
                "year": 2017,
            }
        )
        assert q.media_type.value == 4

    def test_plex_request_garbage_year(self) -> None:
        q, _ = _plex_request_to_our(
            {
                "type": 1,
                "title": "X",
                "year": "not a year",
            }
        )
        assert q.year is None

    def test_plex_response_no_winner(self) -> None:
        result = MatchResult(
            query=ParsedQuery(media_type=1, title="X"),  # type: ignore[arg-type]
            kind=MatchKind.NO_MATCH,
            reason="no candidates",
        )
        d = _our_result_to_plex(result)
        assert d["MediaContainer"]["size"] == 0
        assert d["MediaContainer"]["Metadata"] == []

    def test_plex_response_with_winner(self) -> None:
        from plex_matcher.models import Score

        result = MatchResult(
            query=ParsedQuery(media_type=1, title="X"),  # type: ignore[arg-type]
            kind=MatchKind.AUTO_MATCH,
            winner=_candidate(),
            winner_score=Score(total=0.95, field_signals={}),
        )
        d = _our_result_to_plex(result)
        assert d["MediaContainer"]["size"] == 1
        m = d["MediaContainer"]["Metadata"][0]
        assert m["title"] == "The Dark Knight"
        assert m["year"] == 2008
        assert m["score"] == 95
        assert "tv.plex.agents.movie" in m["guid"]

    def test_plex_endpoint_no_match(self, service_url: str) -> None:
        status, _, body = _http_post(
            f"{service_url}/library/metadata/matches",
            {"type": 1, "title": "Unknown", "year": 2020},
        )
        assert status == 200
        d = json.loads(body)
        assert d["MediaContainer"]["size"] == 0

    def test_plex_endpoint_invalid_request(self, service_url: str) -> None:
        # Missing required 'title' field — still parses (title="").
        status, _, body = _http_post(
            f"{service_url}/library/metadata/matches",
            {"type": 1},
        )
        assert status == 200  # empty query is acceptable; returns empty container


# --- Episode title flow -------------------------------------------------


class TestEpisodeTitleFlow:
    """``episode_title`` (and ``season``/``episode``) round-trips
    through the Plex compat layer unchanged."""

    def test_plex_request_carries_episode_fields(self) -> None:
        q, _extras = _plex_request_to_our(
            {
                "type": 4,
                "title": "Bob's Burgers",
                "year": 2011,
                "season": 5,
                "episode": 1,
                "episodeTitle": "Work Hard or Die Trying, Girl",
            }
        )
        assert q.media_type.value == 4
        assert q.title == "Bob's Burgers"
        assert q.year == 2011
        assert q.season == 5
        assert q.episode == 1
        assert q.episode_title == "Work Hard or Die Trying, Girl"

    def test_plex_request_omits_episode_fields(self) -> None:
        q, _ = _plex_request_to_our(
            {
                "type": 1,
                "title": "The Dark Knight",
                "year": 2008,
            }
        )
        assert q.season is None
        assert q.episode is None
        assert q.episode_title is None

    def test_plex_request_garbage_episode_fields(self) -> None:
        # Bad values should be silently dropped to None, not crash.
        q, _ = _plex_request_to_our(
            {
                "type": 4,
                "title": "X",
                "season": "not a number",
                "episode": [],
                "episodeTitle": 42,  # wrong type
            }
        )
        assert q.season is None
        assert q.episode is None
        assert q.episode_title is None

    def test_plex_response_includes_episode_fields_for_episodes(self) -> None:
        from plex_matcher.models import Score

        result = MatchResult(
            query=ParsedQuery(
                media_type=4,  # type: ignore[arg-type]
                title="Bob's Burgers",
                year=2011,
                season=5,
                episode=1,
                episode_title="Work Hard or Die Trying, Girl",
            ),
            kind=MatchKind.AUTO_MATCH,
            winner=_candidate(
                source="tmdb",
                source_id="42281",
                title="Bob's Burgers",
                year=2011,
            ),
            winner_score=Score(total=0.96, field_signals={}),
        )
        d = _our_result_to_plex(result)
        m = d["MediaContainer"]["Metadata"][0]
        assert m["season"] == 5
        assert m["episode"] == 1
        assert m["episodeTitle"] == "Work Hard or Die Trying, Girl"
        # Show-level winner still uses the series agent.
        assert "tv.plex.agents.series" in m["guid"]

    def test_plex_response_omits_episode_fields_for_movies(self) -> None:
        from plex_matcher.models import Score

        result = MatchResult(
            query=ParsedQuery(
                media_type=1,  # type: ignore[arg-type]
                title="The Dark Knight",
                year=2008,
            ),
            kind=MatchKind.AUTO_MATCH,
            winner=_candidate(),
            winner_score=Score(total=0.95, field_signals={}),
        )
        d = _our_result_to_plex(result)
        m = d["MediaContainer"]["Metadata"][0]
        assert "season" not in m
        assert "episode" not in m
        assert "episodeTitle" not in m
        assert "tv.plex.agents.movie" in m["guid"]

    def test_plex_response_partial_episode_fields(self) -> None:
        # Only some fields set (e.g. season + episode but no title).
        from plex_matcher.models import Score

        result = MatchResult(
            query=ParsedQuery(
                media_type=4,  # type: ignore[arg-type]
                title="Brilliant Minds",
                season=1,
                episode=1,
            ),
            kind=MatchKind.AUTO_MATCH,
            winner=_candidate(
                source="tmdb",
                source_id="123",
                title="Brilliant Minds",
                year=2024,
            ),
            winner_score=Score(total=0.94, field_signals={}),
        )
        d = _our_result_to_plex(result)
        m = d["MediaContainer"]["Metadata"][0]
        assert m["season"] == 1
        assert m["episode"] == 1
        assert "episodeTitle" not in m  # unset → not in response

    def test_plex_endpoint_round_trip_episode(self, service_url: str) -> None:
        # Send an episode request to the live service. No source matches
        # → empty MediaContainer, but the request is accepted.
        status, _, body = _http_post(
            f"{service_url}/library/metadata/matches",
            {
                "type": 4,
                "title": "Bob's Burgers",
                "year": 2011,
                "season": 5,
                "episode": 1,
                "episodeTitle": "Work Hard or Die Trying, Girl",
            },
        )
        assert status == 200
        d = json.loads(body)
        assert d["MediaContainer"]["size"] == 0  # no source candidates

    def test_plex_endpoint_episode_with_match(
        self,
    ) -> None:
        # Spin up a service whose FakeSource returns a winner, so
        # we can verify the response *echoes* the parsed episode
        # fields back to the caller.
        port = _free_port()
        good = _candidate(
            source="tmdb",
            source_id="42281",
            title="Bob's Burgers",
            year=2011,
        )
        src = FakeSource("tmdb", candidates_by_query={"bob's burgers": (good,)})
        cfg = Config(tmdb_api_key="k", omdb_api_key="k")
        service = MatchService(
            config=cfg,
            host="127.0.0.1",
            port=port,
            controller_factory=lambda c: MatchController(
                c,
                sources=(src,),
                executor=__import__("concurrent.futures").futures.ThreadPoolExecutor(
                    max_workers=1,
                ),
            ),
        )
        server, thread = service.serve_in_thread()
        try:
            time.sleep(0.05)
            status, _, body = _http_post(
                f"http://127.0.0.1:{port}/library/metadata/matches",
                {
                    "type": 4,
                    "title": "Bob's Burgers",
                    "year": 2011,
                    "season": 5,
                    "episode": 1,
                    "episodeTitle": "Work Hard or Die Trying, Girl",
                },
            )
            assert status == 200
            d = json.loads(body)
            assert d["MediaContainer"]["size"] == 1
            m = d["MediaContainer"]["Metadata"][0]
            assert m["title"] == "Bob's Burgers"
            assert m["year"] == 2011
            assert m["season"] == 5
            assert m["episode"] == 1
            assert m["episodeTitle"] == "Work Hard or Die Trying, Girl"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


# --- Helpers ------------------------------------------------------------


class TestResultToDict:
    def test_minimal(self) -> None:
        result = MatchResult(
            query=ParsedQuery(media_type=1, title="X"),  # type: ignore[arg-type]
            kind=MatchKind.NO_MATCH,
            reason="nope",
        )
        d = _result_to_dict(result)
        assert d["kind"] == "NO_MATCH"
        assert d["reason"] == "nope"
        assert "winner" not in d
        assert "winner_score" not in d
        assert d["alternatives"] == []

    def test_with_winner(self) -> None:
        from plex_matcher.models import Score

        result = MatchResult(
            query=ParsedQuery(media_type=1, title="X"),  # type: ignore[arg-type]
            kind=MatchKind.AUTO_MATCH,
            winner=_candidate(),
            winner_score=Score(total=0.95, field_signals={}),
        )
        d = _result_to_dict(result)
        assert d["winner"]["title"] == "The Dark Knight"
        assert d["winner_score"]["total"] == 0.95


class TestSourceErrorToDict:
    def test_known_source_error(self) -> None:
        exc = SourceError("tmdb", "boom", transient=True)
        d = _source_error_to_dict(exc)
        assert d["source"] == "tmdb"
        assert d["transient"] is True

    def test_unknown_exception(self) -> None:
        d = _source_error_to_dict(RuntimeError("x"))
        assert d["source"] == "unknown"
        assert d["transient"] is True
