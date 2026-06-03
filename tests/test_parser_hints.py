# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.parser.hints`."""

from __future__ import annotations

import textwrap

import pytest

from plex_matcher import Hints, HintsParser, ParseError


class TestFromNfoString:
    def test_minimal_movie(self) -> None:
        h = HintsParser().from_nfo_string("<movie><title>Tenet</title></movie>")
        assert h.title == "Tenet"
        assert h.year is None
        assert h.imdb_id is None

    def test_full_movie(self) -> None:
        h = HintsParser().from_nfo_string(
            textwrap.dedent("""
            <movie>
                <title>The Dark Knight</title>
                <year>2008</year>
                <id>tt0468569</id>
            </movie>
        """)
        )
        assert h.title == "The Dark Knight"
        assert h.year == 2008
        assert h.imdb_id == "tt0468569"

    def test_tvshow_with_episode(self) -> None:
        h = HintsParser().from_nfo_string(
            textwrap.dedent("""
            <episodedetails>
                <title>Pilot</title>
                <seasonnum>1</seasonnum>
                <episodenum>1</episodenum>
            </episodedetails>
        """)
        )
        assert h.title == "Pilot"
        assert h.season == 1
        assert h.episode == 1

    def test_non_imdb_id_ignored(self) -> None:
        """``<id>`` that's not an IMDb id (doesn't start with tt) is not stored as imdb_id."""
        h = HintsParser().from_nfo_string("<movie><id>some-random-id</id></movie>")
        assert h.imdb_id is None

    def test_empty_string_returns_empty_hints(self) -> None:
        h = HintsParser().from_nfo_string("")
        assert h.title is None
        assert h.year is None

    def test_malformed_xml_raises(self) -> None:
        with pytest.raises(ParseError, match="malformed XML"):
            HintsParser().from_nfo_string("<movie><title>unclosed</movie>")

    def test_year_non_integer_ignored(self) -> None:
        h = HintsParser().from_nfo_string("<movie><year>not-a-year</year></movie>")
        assert h.year is None


class TestFromNfoFile:
    def test_missing_file_returns_empty(self, tmp_path) -> None:
        h = HintsParser().from_nfo(tmp_path / "nope.nfo")
        assert h.title is None

    def test_existing_file(self, tmp_path) -> None:
        p = tmp_path / "movie.nfo"
        p.write_text("<movie><title>Tenet</title><year>2020</year></movie>")
        h = HintsParser().from_nfo(p)
        assert h.title == "Tenet"
        assert h.year == 2020

    def test_malformed_file_raises(self, tmp_path) -> None:
        p = tmp_path / "bad.nfo"
        p.write_text("<movie><title>broken</movie>")
        with pytest.raises(ParseError, match="malformed XML"):
            HintsParser().from_nfo(p)


class TestMerge:
    def test_priority_nfo_over_filename(self) -> None:
        nfo = Hints(title="From NFO", year=2008)
        filename = Hints(title="From Filename", year=2010)
        merged = HintsParser().merge(nfo=nfo, filename=filename)
        # NFO wins on title (non-empty in both), but year from filename
        # is used because NFO's year would also be non-empty (2008) — NFO wins.
        assert merged.title == "From NFO"
        assert merged.year == 2008

    def test_filename_fills_in_nfo_gaps(self) -> None:
        nfo = Hints(imdb_id="tt0468569")  # no title or year
        filename = Hints(title="The Dark Knight", year=2008)
        merged = HintsParser().merge(nfo=nfo, filename=filename)
        assert merged.imdb_id == "tt0468569"
        assert merged.title == "The Dark Knight"
        assert merged.year == 2008

    def test_all_empty_returns_empty(self) -> None:
        merged = HintsParser().merge()
        assert merged.title is None
        assert merged.year is None
        assert merged.imdb_id is None

    def test_user_fills_last_resort(self) -> None:
        user = Hints(title="User said so")
        merged = HintsParser().merge(user=user)
        assert merged.title == "User said so"

    def test_empty_string_treated_as_absent(self) -> None:
        """Empty strings in higher-priority sources fall through to lower ones."""
        nfo = Hints(title="")  # empty -> falls through
        filename = Hints(title="Real Title")
        merged = HintsParser().merge(nfo=nfo, filename=filename)
        assert merged.title == "Real Title"
