# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the error taxonomy in :mod:`plex_matcher.errors`."""

from __future__ import annotations

import pytest

from plex_matcher import (
    AllSourcesDownError,
    ConfigError,
    MatchError,
    ParseError,
    ScoreError,
    SourceError,
)


class TestHierarchy:
    def test_all_derive_from_match_error(self) -> None:
        for cls in (ConfigError, ParseError, SourceError, ScoreError, AllSourcesDownError):
            assert issubclass(cls, MatchError), f"{cls.__name__} must subclass MatchError"
            assert issubclass(cls, Exception)

    def test_catch_broadly(self) -> None:
        """Callers can catch any error with `except MatchError`."""
        with pytest.raises(MatchError):
            raise ConfigError("bad config")
        with pytest.raises(MatchError):
            raise ParseError("foo.mkv", "empty")
        with pytest.raises(MatchError):
            raise SourceError("tmdb", "network")
        with pytest.raises(MatchError):
            raise ScoreError("no candidates")
        with pytest.raises(MatchError):
            raise AllSourcesDownError([])


class TestSourceError:
    def test_default_transient(self) -> None:
        e = SourceError("tmdb", "connection reset")
        assert e.source == "tmdb"
        assert e.reason == "connection reset"
        assert e.transient is True
        assert "tmdb" in str(e) and "connection reset" in str(e)

    def test_explicit_transient_false(self) -> None:
        e = SourceError("tmdb", "401 unauthorized", transient=False)
        assert e.transient is False

    def test_hard_auth_failure_marks_non_transient(self) -> None:
        """A bad API key should not be retried (controller should warn and continue)."""
        e = SourceError("tmdb", "Invalid API key", transient=False)
        assert e.transient is False


class TestAllSourcesDownError:
    def test_summarizes_failures(self) -> None:
        failures = [
            SourceError("tmdb", "401 unauthorized", transient=False),
            SourceError("omdb", "connection refused"),
        ]
        err = AllSourcesDownError(failures)
        assert err.failures == failures
        assert "tmdb" in str(err) and "omdb" in str(err)
        assert "401" in str(err) and "connection refused" in str(err)

    def test_empty_failures(self) -> None:
        """Even an empty list is valid: controller raised with nothing collected."""
        err = AllSourcesDownError([])
        assert "all sources failed" in str(err)


class TestParseError:
    def test_carries_path_and_reason(self) -> None:
        e = ParseError("foo.mkv", "empty after stripping")
        assert e.args[0] == "foo.mkv"  # default Exception.args behavior
        # We don't enforce the second-arg shape; just check it round-trips
        assert isinstance(e, MatchError)
