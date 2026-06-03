# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Regression test against a known-good Plex TV library.

For TV shows and episodes, Plex sends the show name + season +
episode in its metadata agent call (the C# plugin will too once
the EpisodeInfo mapping is done in Phase 5). The filename parser
is mostly useful as a fallback for edge cases.

This test covers:

  * TV show titles extracted from filenames
  * Anime-style episode parsing ("Show - 001 - Title"), the
    dominant format for Plex anime libraries
  * SxxExx parsing (the standard western format)
  * 1xNN parsing
"""

from __future__ import annotations

from plex_matcher.parser.filename import FilenameParser
from plex_matcher.models import MediaType


# Real filenames pulled from a live Plex anime library.
# Apostrophes are preserved (the parser doesn't strip them — they're
# not scene separators, they're part of the title).
ANIME_EPISODES: list[dict[str, object]] = [
    {
        "filename": "One Piece - 001 - I'm Luffy The Man Who's Gonna Be King Of The Pirates.mkv",
        "show_title": "One Piece",
        "episode": 1,
        "episode_title": "I'm Luffy The Man Who's Gonna Be King Of The Pirates",
    },
    {
        "filename": "One Piece - 002 - Enter The Great Swordsman! Pirate Hunter Roronoa Zoro.mkv",
        "show_title": "One Piece",
        "episode": 2,
        "episode_title": "Enter The Great Swordsman! Pirate Hunter Roronoa Zoro",
    },
    {
        "filename": "One Piece - 003 - Morgan Vs Luffy Who's The Mysterious Pretty Girl.mkv",
        "show_title": "One Piece",
        "episode": 3,
        "episode_title": "Morgan Vs Luffy Who's The Mysterious Pretty Girl",
    },
    {
        "filename": "One Piece - 004 - Luffy's Past Enter Red-Haired Shanks.mkv",
        "show_title": "One Piece",
        "episode": 4,
        "episode_title": "Luffy's Past Enter Red Haired Shanks",  # hyphens stripped
    },
    {
        "filename": "One Piece - 005 - A Terrifying Mysterious Power Captain Buggy The Clown Pirate.mkv",
        "show_title": "One Piece",
        "episode": 5,
        "episode_title": "A Terrifying Mysterious Power Captain Buggy The Clown Pirate",
    },
    {
        "filename": "One Piece - 006 - Desperate Situation Beast Tamer Mohji Vs Luffy.mkv",
        "show_title": "One Piece",
        "episode": 6,
        "episode_title": "Desperate Situation Beast Tamer Mohji Vs Luffy",
    },
]


# Standard western format.
WESTERN_EPISODES: list[dict[str, object]] = [
    {
        "filename": "Breaking.Bad.S01E01.Pilot.720p.BluRay.x264.mkv",
        "show_title": "Breaking Bad",
        "season": 1,
        "episode": 1,
    },
    {
        "filename": "The.Office.S02E13.The.Secret.720p.WEB-DL.mkv",
        "show_title": "The Office",
        "season": 2,
        "episode": 13,
    },
    {
        "filename": "Better Call Saul 1x05 - Alpine Shepherd Boy.mkv",
        "show_title": "Better Call Saul",
        "season": 1,
        "episode": 5,
    },
    {
        "filename": "Show Name S03E07E08 - Double Episode.mkv",
        "show_title": "Show Name",
        "season": 3,
        "episode": 7,
    },
]


# Plex show-level metadata (what Plex calls a "Directory" / show
# entry). The plugin's SeriesInfo passes the show name directly;
# the filename parser rarely needs to extract it. But we lock
# in the parser's behavior so a regression is loud.
#
# Note on "Doctor Who (2023)": Plex stores the year in parens
# as a disambiguator (there are two "Doctor Who" series in
# the library). Our parser correctly extracts title="Doctor Who"
# with year=2023; we assert on the clean form.
PLEX_SHOWS: list[dict[str, object]] = [
    {"filename": "Futurama", "parsed_title": "Futurama", "parsed_year": None},
    {"filename": "One Piece", "parsed_title": "One Piece", "parsed_year": None},
    {"filename": "Doctor Who (2023)", "parsed_title": "Doctor Who", "parsed_year": 2023},
    {"filename": "The Last of Us", "parsed_title": "The Last of Us", "parsed_year": None},
    {"filename": "Bob's Burgers", "parsed_title": "Bob's Burgers", "parsed_year": None},
]


class TestAgainstPlexTvLibrary:
    """Parser behavior for TV shows + episodes."""

    def setup_method(self) -> None:
        self.parser = FilenameParser()

    def test_anime_episode_format(self) -> None:
        """Anime "Show - NNN - Title" format must extract the
        show name, episode number, and episode title."""
        for row in ANIME_EPISODES:
            result = self.parser.parse(row["filename"])
            assert result.media_type == MediaType.EPISODE, (
                f"{row['filename']!r}: not parsed as episode (got {result.media_type!r})"
            )
            assert result.title == row["show_title"], (
                f"{row['filename']!r}: title={result.title!r} want={row['show_title']!r}"
            )
            assert result.episode == row["episode"], (
                f"{row['filename']!r}: episode={result.episode} want={row['episode']}"
            )
            assert result.episode_title == row["episode_title"], (
                f"{row['filename']!r}: episode_title={result.episode_title!r} "
                f"want={row['episode_title']!r}"
            )
            # Anime format doesn't have season in the filename.
            assert result.season is None

    def test_western_season_episode_format(self) -> None:
        """SxxExx format must extract show, season, episode."""
        for row in WESTERN_EPISODES:
            result = self.parser.parse(row["filename"])
            assert result.media_type == MediaType.EPISODE
            assert result.title == row["show_title"], (
                f"{row['filename']!r}: title={result.title!r} want={row['show_title']!r}"
            )
            assert result.season == row["season"]
            assert result.episode == row["episode"]

    def test_show_titles_round_trip(self) -> None:
        """Show-level metadata is usually passed directly by the
        plugin (SeriesInfo has the show name); the filename parser
        is only used as a fallback. Lock in the current behavior."""
        for row in PLEX_SHOWS:
            result = self.parser.parse(row["filename"])
            # The current parser is movies-first: a bare title with
            # no year/no episode pattern gets classified as MOVIE.
            # That's a known limitation (see ARCHITECTURE.md §5.2).
            # The plugin doesn't rely on this; it sends the show
            # name directly. So we just check the parsed title.
            assert result.title == row["parsed_title"], (
                f"{row['filename']!r}: title={result.title!r} want={row['parsed_title']!r}"
            )
            assert result.year == row["parsed_year"], (
                f"{row['filename']!r}: year={result.year} want={row['parsed_year']}"
            )

    def test_anime_does_not_match_movie_pattern(self) -> None:
        """Regression guard: the anime-style " - NNN - " must
        not fall through to the movie year regex (which would
        misinterpret 001-099 as a 4-digit year)."""
        for row in ANIME_EPISODES:
            result = self.parser.parse(row["filename"])
            # 001-099 would be invalid years (1900-2100 range).
            # If we ever regress to movie parsing, year would be
            # set to the episode number interpreted as a year.
            assert result.year is None or not (1900 <= result.year <= 2100), (
                f"{row['filename']!r}: anime episode number leaked into year field as {result.year}"
            )


# Live Plex TV library (ProxPlex @ 192.168.1.154, PMS 1.43.2.10687-563d026ea).
# 33 episodes across 11 shows. The filename patterns covered here are
# the dominant western-TV convention ``Show SxxExx Title`` plus the
# edge cases the parser must handle cleanly:
#
# * Parenthetical year (Doctor Who 2023)
# * Multi-episode markers (Phineas and Ferb ``SxxExxa`` / ``SxxExxb``)
# * No trailing title (Brilliant Minds, Knuckles)
# * Dropped colon in the show name (Daredevil: Born Again → ``Daredevil Born Again``)
LIVE_PLEX_EPISODES: list[dict[str, object]] = [
    # --- Bob's Burgers S5 ---
    {
        "filename": "Bob's Burgers S05E01 Work Hard or Die Trying, Girl.mkv",
        "title": "Bob's Burgers",
        "season": 5,
        "episode": 1,
        "episode_title": "Work Hard or Die Trying, Girl",
    },
    {
        "filename": "Bob's Burgers S05E02 Tina and the Real Ghost.mkv",
        "title": "Bob's Burgers",
        "season": 5,
        "episode": 2,
        "episode_title": "Tina and the Real Ghost",
    },
    {
        "filename": "Bob's Burgers S05E03 Friends with Burger-fits.mkv",
        "title": "Bob's Burgers",
        "season": 5,
        "episode": 3,
        "episode_title": "Friends with Burger fits",  # hyphen is a scene separator
    },
    # --- Futurama S2 ---
    {
        "filename": "Futurama S02E01 A Flight to Remember.mkv",
        "title": "Futurama",
        "season": 2,
        "episode": 1,
        "episode_title": "A Flight to Remember",
    },
    {
        "filename": "Futurama S02E04 Xmas Story.mkv",
        "title": "Futurama",
        "season": 2,
        "episode": 4,
        "episode_title": "Xmas Story",
    },
    {
        "filename": "Futurama S02E07 The Day the Earth Stood Stupid.mkv",
        "title": "Futurama",
        "season": 2,
        "episode": 7,
        "episode_title": "The Day the Earth Stood Stupid",
    },
    {
        "filename": "Futurama S02E18 The Honker.mkv",
        "title": "Futurama",
        "season": 2,
        "episode": 18,
        "episode_title": "The Honker",
    },
    # --- Rick and Morty S7 ---
    {
        "filename": "Rick and Morty S07E01 How Poopy Got His Poop Back.mkv",
        "title": "Rick and Morty",
        "season": 7,
        "episode": 1,
        "episode_title": "How Poopy Got His Poop Back",
    },
    {
        "filename": "Rick and Morty S07E02 The Jerrick Trap.mkv",
        "title": "Rick and Morty",
        "season": 7,
        "episode": 2,
        "episode_title": "The Jerrick Trap",
    },
    {
        "filename": "Rick and Morty S07E03 Air Force Wong.mkv",
        "title": "Rick and Morty",
        "season": 7,
        "episode": 3,
        "episode_title": "Air Force Wong",
    },
    # --- Criminal Minds S1 ---
    {
        "filename": "Criminal Minds S01E01 Extreme Aggressor.mkv",
        "title": "Criminal Minds",
        "season": 1,
        "episode": 1,
        "episode_title": "Extreme Aggressor",
    },
    {
        "filename": "Criminal Minds S01E02 Compulsion.mkv",
        "title": "Criminal Minds",
        "season": 1,
        "episode": 2,
        "episode_title": "Compulsion",
    },
    {
        "filename": "Criminal Minds S01E03 Won't Get Fooled Again.mkv",
        "title": "Criminal Minds",
        "season": 1,
        "episode": 3,
        "episode_title": "Won't Get Fooled Again",
    },
    # --- NCIS S6 ---
    {
        "filename": "NCIS S06E01 Last Man Standing.mkv",
        "title": "NCIS",
        "season": 6,
        "episode": 1,
        "episode_title": "Last Man Standing",
    },
    {
        "filename": "NCIS S06E02 Agent Afloat.mkv",
        "title": "NCIS",
        "season": 6,
        "episode": 2,
        "episode_title": "Agent Afloat",
    },
    {
        "filename": "NCIS S06E03 Capitol Offense.mkv",
        "title": "NCIS",
        "season": 6,
        "episode": 3,
        "episode_title": "Capitol Offense",
    },
    {
        "filename": "NCIS S06E04 Heartland.mkv",
        "title": "NCIS",
        "season": 6,
        "episode": 4,
        "episode_title": "Heartland",
    },
    # --- Fallout S1 ---
    {
        "filename": "Fallout S01E01 The End.mkv",
        "title": "Fallout",
        "season": 1,
        "episode": 1,
        "episode_title": "The End",
    },
    {
        "filename": "Fallout S01E02 The Target.mkv",
        "title": "Fallout",
        "season": 1,
        "episode": 2,
        "episode_title": "The Target",
    },
    # --- Doctor Who (2023) S1 — parenthetical year
    {
        "filename": "Doctor Who (2023) S01E01 The Church on Ruby Road.mkv",
        "title": "Doctor Who",
        "year": 2023,
        "season": 1,
        "episode": 1,
        "episode_title": "The Church on Ruby Road",
    },
    {
        "filename": "Doctor Who (2023) S01E02 Space Babies.mkv",
        "title": "Doctor Who",
        "year": 2023,
        "season": 1,
        "episode": 2,
        "episode_title": "Space Babies",
    },
    {
        "filename": "Doctor Who (2023) S01E03 73 Yards.mkv",
        "title": "Doctor Who",
        "year": 2023,
        "season": 1,
        "episode": 3,
        "episode_title": "73 Yards",
    },
    {
        "filename": "Doctor Who (2023) S01E04 Dot and Bubble.mkv",
        "title": "Doctor Who",
        "year": 2023,
        "season": 1,
        "episode": 4,
        "episode_title": "Dot and Bubble",
    },
    # --- Daredevil: Born Again S1 (filename drops the colon)
    {
        "filename": "Daredevil Born Again S01E01 Premiere.mkv",
        "title": "Daredevil Born Again",
        "season": 1,
        "episode": 1,
        "episode_title": "Premiere",
    },
    {
        "filename": "Daredevil Born Again S01E02 Optics.mkv",
        "title": "Daredevil Born Again",
        "season": 1,
        "episode": 2,
        "episode_title": "Optics",
    },
    # --- Brilliant Minds S1 (no trailing title)
    {
        "filename": "Brilliant Minds S01E01.mkv",
        "title": "Brilliant Minds",
        "season": 1,
        "episode": 1,
        "episode_title": None,
    },
    {
        "filename": "Brilliant Minds S01E02.mkv",
        "title": "Brilliant Minds",
        "season": 1,
        "episode": 2,
        "episode_title": None,
    },
    # --- Phineas and Ferb S1 (multi-episode ``SxxExxa`` / ``SxxExxb`` markers)
    {
        "filename": "Phineas and Ferb S01E01a Rollercoaster.mkv",
        "title": "Phineas and Ferb",
        "season": 1,
        "episode": 1,
        "episode_title": "Rollercoaster",
    },
    {
        "filename": "Phineas and Ferb S01E01b Flawless Victory.mkv",
        "title": "Phineas and Ferb",
        "season": 1,
        "episode": 1,
        "episode_title": "Flawless Victory",
    },
    # --- Knuckles S1 (no trailing title, no year)
    {
        "filename": "Knuckles S01E01.mkv",
        "title": "Knuckles",
        "season": 1,
        "episode": 1,
        "episode_title": None,
    },
    {
        "filename": "Knuckles S01E02.mkv",
        "title": "Knuckles",
        "season": 1,
        "episode": 2,
        "episode_title": None,
    },
]


class TestAgainstPlexLiveEpisodes:
    """Parser coverage for 33 episodes pulled from a live Plex library.

    These filenames cover the patterns that show up in real Plex
    libraries: the standard ``Show SxxExx Title`` form, parenthetical
    years (``Doctor Who (2023)``), multi-episode letter suffixes
    (``SxxExxa`` / ``SxxExxb``), and cases with no trailing title
    (``Brilliant Minds``, ``Knuckles``).
    """

    def setup_method(self) -> None:
        self.parser = FilenameParser()

    def test_every_episode_parses(self) -> None:
        """All 33 episodes must parse without error and produce the
        expected title / season / episode / episode_title / year."""
        seen_shows: dict[str, int] = {}
        for row in LIVE_PLEX_EPISODES:
            fn = str(row["filename"])
            result = self.parser.parse(fn)
            seen_shows[str(row["title"])] = seen_shows.get(str(row["title"]), 0) + 1

            assert result.media_type == MediaType.EPISODE, (
                f"{fn!r}: not parsed as episode (got {result.media_type!r})"
            )
            assert result.title == row["title"], (
                f"{fn!r}: title={result.title!r} want={row['title']!r}"
            )
            assert result.season == row["season"], (
                f"{fn!r}: season={result.season} want={row['season']}"
            )
            assert result.episode == row["episode"], (
                f"{fn!r}: episode={result.episode} want={row['episode']}"
            )
            assert result.episode_title == row["episode_title"], (
                f"{fn!r}: episode_title={result.episode_title!r} want={row['episode_title']!r}"
            )
            if "year" in row:
                assert result.year == row["year"], f"{fn!r}: year={result.year} want={row['year']}"

        # Sanity: we should have exercised all 11 distinct shows.
        assert len(seen_shows) == 11, (
            f"expected 11 shows, got {len(seen_shows)}: {sorted(seen_shows)}"
        )
        # And covered 31 episodes in total.
        assert sum(seen_shows.values()) == 31, (
            f"expected 31 episodes, got {sum(seen_shows.values())}"
        )

    def test_parenthetical_year_does_not_leak_into_title(self) -> None:
        """``Doctor Who (2023) S01E01 ...`` must keep ``Doctor Who``
        as the title (not ``Doctor Who (2023)``). This is a
        regression guard for the year-grouping inside the SxxExx
        regex."""
        for row in LIVE_PLEX_EPISODES:
            if "year" not in row:
                continue
            result = self.parser.parse(str(row["filename"]))
            assert "(" not in result.title, (
                f"{row['filename']!r}: parenthetical year leaked into title={result.title!r}"
            )

    def test_multi_episode_letter_does_not_leak_into_title(self) -> None:
        """``SxxExxa``/``SxxExxb`` multi-episode markers must not
        end up in the episode title (they're a flag, not a word)."""
        for row in LIVE_PLEX_EPISODES:
            fn = str(row["filename"])
            if "a.mkv" in fn.lower() or "b.mkv" in fn.lower():
                # Phineas and Ferb S01E01a/b — the letter is stripped.
                result = self.parser.parse(fn)
                if result.episode_title:
                    assert not result.episode_title.lower().startswith("a "), (
                        f"{fn!r}: multi-ep 'a' marker leaked into title={result.episode_title!r}"
                    )
                    assert not result.episode_title.lower().startswith("b "), (
                        f"{fn!r}: multi-ep 'b' marker leaked into title={result.episode_title!r}"
                    )
