# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.cli`."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from plex_matcher import Config
from plex_matcher.cli import main
from plex_matcher.sources.base import FakeSource


def _config() -> Config:
    return Config(tmdb_api_key="k", omdb_api_key="k")


# --- Top-level ----------------------------------------------------------


class TestMain:
    def test_version_flag(self) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--version"], stream=io.StringIO())
        # argparse exits with 0 on --version
        assert exc_info.value.code == 0

    def test_version_subcommand(self) -> None:
        out = io.StringIO()
        code = main(["version"], stream=out, config=_config())
        assert code == 0
        assert "plex-matcher" in out.getvalue()

    def test_no_args_defaults_to_version(self) -> None:
        out = io.StringIO()
        code = main([], stream=out, config=_config())
        assert code == 0
        assert "plex-matcher" in out.getvalue()


# --- match <file> -------------------------------------------------------


class TestMatchSubcommand:
    def test_match_file_no_match(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        movie = tmp_path / "Unknown.mkv"
        movie.write_bytes(b"")
        # Wire a FakeSource that returns nothing.
        src = FakeSource("tmdb", candidates_by_query={})
        # Monkey-patch the CLI's reference to MatchController.
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        original = ctrl_module.MatchController

        def patched(config, **kwargs):
            kwargs["sources"] = (src,)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        out = io.StringIO()
        code = main(["match", str(movie)], stream=out, config=_config())
        assert code == 1  # no match
        assert "NO_MATCH" in out.getvalue()

    def test_match_file_perfect_match(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A perfect (title, year) match from 2 confirming sources exits 1 (NO_MATCH).

        Per architecture §6.1, AUTO_MATCH (>= 0.94) requires more than
        just title+year — needs NFO IMDb hint + multiple confirming
        sources. This test verifies the realistic filename-only
        outcome and the CLI's output format.
        """
        from plex_matcher import Candidate
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        good = Candidate(
            source="tmdb",
            source_id="155",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569", "tmdb": "155"},
        )
        other = Candidate(
            source="omdb",
            source_id="tt0468569",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569"},
        )
        src1 = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        src2 = FakeSource("omdb", candidates_by_query={"the dark knight": (other,)})
        original = ctrl_module.MatchController

        def patched(config, **kwargs):
            kwargs["sources"] = (src1, src2)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        movie = tmp_path / "The.Dark.Knight.2008.mkv"
        movie.write_bytes(b"")
        out = io.StringIO()
        code = main(["match", str(movie)], stream=out, config=_config())
        out_str = out.getvalue()
        # NO_MATCH = exit 1 (best score 0.63 < weak threshold 0.70)
        assert code == 1, f"got code={code} output={out_str!r}"
        assert "NO_MATCH" in out_str
        assert "The Dark Knight" in out_str  # best candidate shown

    def test_match_file_json_output(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from plex_matcher import Candidate
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        good = Candidate(
            source="tmdb",
            source_id="155",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569", "tmdb": "155"},
        )
        other = Candidate(
            source="omdb",
            source_id="tt0468569",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569"},
        )
        src1 = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        src2 = FakeSource("omdb", candidates_by_query={"the dark knight": (other,)})
        original = ctrl_module.MatchController

        def patched(config, **kwargs):
            kwargs["sources"] = (src1, src2)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        movie = tmp_path / "The.Dark.Knight.2008.mkv"
        movie.write_bytes(b"")
        out = io.StringIO()
        main(["match", str(movie), "--json"], stream=out, config=_config())
        # Should be valid JSON (one line).
        lines = out.getvalue().strip().splitlines()
        assert len(lines) == 1
        data = json.loads(lines[0])
        assert data["kind"] == "NO_MATCH"
        # No exit-code assertion here — we just want to verify JSON shape.

    def test_match_nonexistent_file(self, tmp_path: Path) -> None:
        nonexistent = tmp_path / "nope.mkv"
        out = io.StringIO()
        code = main(["match", str(nonexistent)], stream=out, config=_config())
        assert code == 2

    def test_match_file_with_api_key_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plex_matcher import Candidate
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        good = Candidate(
            source="tmdb", source_id="155", title="X", year=2020, external_ids={"imdb": "tt1"}
        )
        src = FakeSource("tmdb", candidates_by_query={"x": (good,)})
        original = ctrl_module.MatchController
        captured: dict = {}

        def patched(config, **kwargs):
            captured["tmdb_api_key"] = config.tmdb_api_key
            kwargs["sources"] = (src,)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        movie = tmp_path / "X.mkv"
        movie.write_bytes(b"")
        out = io.StringIO()
        main(["match", str(movie), "--tmdb-api-key", "CLI_KEY"], stream=out, config=_config())
        assert captured["tmdb_api_key"] == "CLI_KEY"


# --- match-folder <folder> ---------------------------------------------


class TestMatchFolderSubcommand:
    def test_match_folder_finds_video_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plex_matcher import Candidate
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        # Create a couple of video files in a folder.
        m1 = tmp_path / "The.Dark.Knight.2008.mkv"
        m2 = tmp_path / "Memento.2000.mp4"
        m1.write_bytes(b"")
        m2.write_bytes(b"")
        # A non-video file should be ignored.
        (tmp_path / "readme.txt").write_text("hello", encoding="utf-8")

        good = Candidate(
            source="tmdb",
            source_id="155",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569", "tmdb": "155"},
        )
        other = Candidate(
            source="tmdb",
            source_id="77",
            title="Memento",
            year=2000,
            external_ids={"imdb": "tt0209144", "tmdb": "77"},
        )
        src = FakeSource(
            "tmdb",
            candidates_by_query={
                "the dark knight": (good,),
                "memento": (other,),
            },
        )
        original = ctrl_module.MatchController

        def patched(config, **kwargs):
            kwargs["sources"] = (src,)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        out = io.StringIO()
        code = main(["match-folder", str(tmp_path)], stream=out, config=_config())
        # Filename-only with 1 source → NO_MATCH for both → exit 1
        assert code == 1
        # Both files should appear in output.
        out_str = out.getvalue()
        assert "The.Dark.Knight.2008.mkv" in out_str
        assert "Memento.2000.mp4" in out_str

    def test_match_folder_recursive(self, tmp_path: Path) -> None:
        # Build a nested structure.
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "deep.mkv").write_bytes(b"")
        (tmp_path / "top.mkv").write_bytes(b"")
        # We don't care about match result here; just check the
        # recursive flag affects which files are picked up.
        from plex_matcher.cli import _list_video_files

        files = _list_video_files(tmp_path, recursive=True)
        names = sorted(p.name for p in files)
        assert names == ["deep.mkv", "top.mkv"]

        non_recursive = _list_video_files(tmp_path, recursive=False)
        assert [p.name for p in non_recursive] == ["top.mkv"]

    def test_match_folder_empty(self, tmp_path: Path) -> None:
        out = io.StringIO()
        code = main(["match-folder", str(tmp_path)], stream=out, config=_config())
        assert code == 1
        assert "no video files" in out.getvalue()

    def test_match_folder_json(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from plex_matcher import Candidate
        from plex_matcher import cli as cli_module
        from plex_matcher import controller as ctrl_module

        m = tmp_path / "The.Dark.Knight.2008.mkv"
        m.write_bytes(b"")
        good = Candidate(
            source="tmdb",
            source_id="155",
            title="The Dark Knight",
            year=2008,
            external_ids={"imdb": "tt0468569", "tmdb": "155"},
        )
        src = FakeSource("tmdb", candidates_by_query={"the dark knight": (good,)})
        original = ctrl_module.MatchController

        def patched(config, **kwargs):
            kwargs["sources"] = (src,)
            return original(config, **kwargs)

        monkeypatch.setattr(cli_module, "MatchController", patched)

        out = io.StringIO()
        code = main(["match-folder", str(tmp_path), "--json"], stream=out, config=_config())
        # 1 source, no NFO → NO_MATCH
        assert code == 1
        # Each line should be valid JSON.
        lines = out.getvalue().strip().splitlines()
        assert len(lines) == 1
        data = json.loads(lines[0])
        assert "file" in data
        assert data["kind"] == "NO_MATCH"


# --- Help / error handling ---------------------------------------------


class TestErrorHandling:
    def test_invalid_command_exits_2(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        import sys

        saved_stderr = sys.stderr
        sys.stderr = err
        try:
            with pytest.raises(SystemExit) as exc_info:
                main(["bogus-command"], stream=out, config=_config())
            assert exc_info.value.code == 2
        finally:
            sys.stderr = saved_stderr
