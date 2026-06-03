# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.config`."""

from __future__ import annotations

import textwrap

import pytest

from plex_matcher import (
    Config,
    ConfigError,
    DEFAULT_CROSS_SOURCE_BONUS,
    DEFAULT_CROSS_SOURCE_BONUS_CAP,
    DEFAULT_STRONG_THRESHOLD,
    DEFAULT_WEAK_THRESHOLD,
    DEFAULT_WEIGHTS,
)


class TestDefaults:
    def test_default_construction(self) -> None:
        c = Config()
        assert c.tmdb_api_key is None
        assert c.omdb_api_key is None
        assert c.tvdb_api_key is None
        assert c.tvdb_pin is None
        assert c.strong_match_threshold == DEFAULT_STRONG_THRESHOLD
        assert c.weak_match_threshold == DEFAULT_WEAK_THRESHOLD
        assert c.weights == dict(DEFAULT_WEIGHTS)
        assert c.cross_source_bonus == DEFAULT_CROSS_SOURCE_BONUS
        assert c.cross_source_bonus_cap == DEFAULT_CROSS_SOURCE_BONUS_CAP
        assert c.source_timeout_seconds == 5.0
        assert c.max_candidates_per_source == 10
        assert c.max_alternatives_returned == 5
        assert c.log_level == "INFO"

    def test_defaults_classmethod(self) -> None:
        assert Config.defaults() == Config()

    def test_weight_sum_validation(self) -> None:
        bad_weights = {**DEFAULT_WEIGHTS, "title_sim": 0.50}  # sum = 1.10
        with pytest.raises(ConfigError, match="weights must sum to 1.0"):
            Config(weights=bad_weights)

    def test_negative_weight_rejected(self) -> None:
        bad_weights = {**DEFAULT_WEIGHTS, "title_sim": -0.10}
        # Recompute the others so the sum still equals 1.0
        bad_weights["year_match"] = 0.50  # 0.50
        with pytest.raises(ConfigError, match="is negative"):
            Config(weights=bad_weights)

    def test_threshold_ordering(self) -> None:
        with pytest.raises(ConfigError, match="weak <= strong"):
            Config(strong_match_threshold=0.50, weak_match_threshold=0.90)

    def test_threshold_out_of_range(self) -> None:
        with pytest.raises(ConfigError, match="weak <= strong"):
            Config(strong_match_threshold=1.5, weak_match_threshold=0.5)

    def test_negative_bonus_rejected(self) -> None:
        with pytest.raises(ConfigError, match="cross-source bonus"):
            Config(cross_source_bonus=-0.01)

    def test_zero_timeout_rejected(self) -> None:
        with pytest.raises(ConfigError, match="source_timeout_seconds"):
            Config(source_timeout_seconds=0.0)

    def test_zero_max_candidates_rejected(self) -> None:
        with pytest.raises(ConfigError, match="max_candidates_per_source"):
            Config(max_candidates_per_source=0)


class TestWithOverrides:
    def test_returns_new_config(self) -> None:
        c = Config()
        c2 = c.with_overrides(strong_match_threshold=0.90)
        assert c is not c2
        assert c.strong_match_threshold == 0.94
        assert c2.strong_match_threshold == 0.90

    def test_override_preserves_other_fields(self) -> None:
        c = Config(tmdb_api_key="abc")
        c2 = c.with_overrides(strong_match_threshold=0.90)
        assert c2.tmdb_api_key == "abc"
        assert c2.strong_match_threshold == 0.90


class TestConfiguredSources:
    def test_no_sources_configured(self) -> None:
        c = Config(musicbrainz_contact="")
        assert c.configured_sources() == ()
        assert "tmdb" not in c.configured_sources()
        assert "omdb" not in c.configured_sources()
        assert "tvdb" not in c.configured_sources()
        assert "musicbrainz" not in c.configured_sources()

    def test_tmdb_configured(self) -> None:
        c = Config(tmdb_api_key="abc")
        assert "tmdb" in c.configured_sources()
        assert "omdb" not in c.configured_sources()

    def test_requires_at_least_one_source(self) -> None:
        c = Config(musicbrainz_contact="")
        with pytest.raises(ConfigError, match="no metadata sources configured"):
            c.requires_at_least_one_source()


class TestFromToml:
    def test_loads_minimal(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text(
            textwrap.dedent("""
            [sources]
            tmdb_api_key = "abc123"
            omdb_api_key = "def456"
        """).strip()
        )
        c = Config.from_toml(p)
        assert c.tmdb_api_key == "abc123"
        assert c.omdb_api_key == "def456"
        assert c.tvdb_api_key is None
        # Defaults still in effect
        assert c.strong_match_threshold == DEFAULT_STRONG_THRESHOLD

    def test_loads_all_sections(self, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text(
            textwrap.dedent("""
            [sources]
            tmdb_api_key = "k1"
            omdb_api_key = "k2"
            tvdb_api_key = "k3"
            tvdb_pin = "pin"
            musicbrainz_contact = "me@example.com"

            [scoring]
            strong_match_threshold = 0.90
            weak_match_threshold = 0.65
            cross_source_bonus = 0.04
            cross_source_bonus_cap = 0.12

            [behavior]
            source_timeout_seconds = 3.5
            max_candidates_per_source = 8
            max_alternatives_returned = 3
            log_level = "DEBUG"
        """).strip()
        )
        c = Config.from_toml(p)
        assert c.tmdb_api_key == "k1"
        assert c.omdb_api_key == "k2"
        assert c.tvdb_api_key == "k3"
        assert c.tvdb_pin == "pin"
        assert c.musicbrainz_contact == "me@example.com"
        assert c.strong_match_threshold == 0.90
        assert c.weak_match_threshold == 0.65
        assert c.cross_source_bonus == 0.04
        assert c.cross_source_bonus_cap == 0.12
        assert c.source_timeout_seconds == 3.5
        assert c.max_candidates_per_source == 8
        assert c.max_alternatives_returned == 3
        assert c.log_level == "DEBUG"

    def test_missing_file(self, tmp_path):
        p = tmp_path / "nope.toml"
        with pytest.raises(ConfigError, match="config file not found"):
            Config.from_toml(p)

    def test_malformed_toml(self, tmp_path):
        p = tmp_path / "bad.toml"
        p.write_text("this is = not = valid = toml [[[[")
        with pytest.raises(ConfigError, match="invalid TOML"):
            Config.from_toml(p)

    def test_invalid_threshold_type(self, tmp_path):
        p = tmp_path / "bad.toml"
        p.write_text('[scoring]\nstrong_match_threshold = "high"\n')
        with pytest.raises(ConfigError, match="strong_match_threshold must be a number"):
            Config.from_toml(p)


class TestFromEnv:
    def test_no_env(self) -> None:
        c = Config.from_env(env={})
        assert c.tmdb_api_key is None
        assert c.omdb_api_key is None
        assert c.tvdb_api_key is None

    def test_all_keys(self) -> None:
        c = Config.from_env(
            env={
                "TMDB_API_KEY": "k1",
                "OMDB_API_KEY": "k2",
                "TVDB_API_KEY": "k3",
                "TVDB_PIN": "pin",
                "MUSICBRAINZ_CONTACT": "me@example.com",
                "PLEX_MATCHER_LOG_LEVEL": "DEBUG",
            }
        )
        assert c.tmdb_api_key == "k1"
        assert c.omdb_api_key == "k2"
        assert c.tvdb_api_key == "k3"
        assert c.tvdb_pin == "pin"
        assert c.musicbrainz_contact == "me@example.com"
        assert c.log_level == "DEBUG"

    def test_empty_string_env_var_ignored(self) -> None:
        c = Config.from_env(env={"TMDB_API_KEY": ""})
        assert c.tmdb_api_key is None
