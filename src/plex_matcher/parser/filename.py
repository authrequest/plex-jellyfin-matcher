# SPDX-License-Identifier: AGPL-3.0-or-later
"""Filename parser for media files.

Handles the messy reality of scene-release names, hand-curated folder
names, and Plex / Jellyfin "Movie (Year)" folder conventions. Output
is a :class:`~plex_matcher.models.ParsedQuery` with as much structured
data as we can extract.

The parser is *permissive*: it returns a query whenever at least a
title can be extracted, and leaves everything else as ``None``. It
only raises :class:`~plex_matcher.errors.ParseError` when we genuinely
have no idea what the file is.

Strategy: a chain of named regexes, each tagging a specific scene
pattern. The first match wins. We do not attempt to be perfect
(there is no perfect scene-name parser); we aim for "correct on the
top ~50 conventions", which is what the benchmark tests.

References:
* ``parse-release-name`` (Python) — the original approach we borrow.
* ``anitools`` / ``guessit`` — heavier, but cover more edge cases.
  Out of scope for MVP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..errors import ParseError
from ..models import MediaType, ParsedQuery
from ..scoring.normalize import _SCENE_TAG_RE

# --- Audio extensions (same story as video — stripped before matching) ---

_AUDIO_EXTS = frozenset(
    {
        "flac",
        "mp3",
        "m4a",
        "ogg",
        "wav",
        "wma",
        "aac",
        "opus",
        "aiff",
        "dsf",
        "dff",
    }
)

# --- Music: "Artist - Album (Year) [Format]", "Artist - Song Name" ------
#
# Artist – Album with year: "The Beatles - Abbey Road (1969) [FLAC]"
_RE_MUSIC_ARTIST_ALBUM: re.Pattern[str] = re.compile(
    r"""^(?P<artist>.+?)\s*-\s*(?P<title>.+?)
        \s*[\(\[]\s*(?P<year>(?:19|20)\d{2})\s*[\)\]]
        (?:[\.\s\-_].*)?$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Artist – Track: "Radiohead - Karma Police.flac"
_RE_MUSIC_ARTIST_TRACK: re.Pattern[str] = re.compile(
    r"""^(?P<artist>.+?)\s*-\s*(?P<title>.+?)$""",
    re.IGNORECASE | re.VERBOSE,
)

# Track number – Title: "01 - Karma Police.flac", "01. Karma Police.flac"
_RE_MUSIC_TRACK_NUMBER: re.Pattern[str] = re.compile(
    r"""^(?P<tracknum>\d{1,3})\s*[-.\s]\s*(?P<title>.+?)$""",
    re.IGNORECASE | re.VERBOSE,
)

# --- Episode: "Title S01E05", "Title S01E05E06", "Show - 1x05 - Foo" ---

# ``episode_title`` is captured as the trailing text after the season/episode
# marker. ``(?P<ep_letter>[a-z])?`` handles multi-episode releases where the
# episode number is followed by ``a``/``b``/``c`` (e.g. ``S01E01a Rollercoaster``,
# ``S01E01b Flawless Victory``). The optional year group lets us extract
# ``(2023)`` from ``Doctor Who (2023) S01E01 ...`` so the show name is
# disambiguated from older series of the same name.
_RE_EPISODE_SE: re.Pattern[str] = re.compile(
    r"""^(?P<title>.+?)
        (?:\s*[\(\[]\s*(?P<year>(?:19|20)\d{2})\s*[\)\]])?
        [.\s]+
        S(?P<season>\d{1,2})
        E(?P<episode>\d{1,3})
        (?:E(?P<episode_end>\d{1,3}))?
        (?P<ep_letter>[a-z])?
        (?:[.\s]+(?P<episode_title>.+?))?$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_RE_EPISODE_X: re.Pattern[str] = re.compile(
    r"""^(?P<title>.+?)
        (?:\s*[\(\[]\s*(?P<year>(?:19|20)\d{2})\s*[\)\]])?
        [\s\.\-_]+(?P<season>\d{1,2})x(?P<episode>\d{1,3})
        (?:[\s\.\-_]+(?P<episode_end>\d{1,3}))?
        (?P<ep_letter>[a-z])?
        (?:[\s\.\-_]+(?P<episode_title>.+?))?$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Anime style: "Show - 001 - Episode Title" (no season; comes from
# the parent folder). Plex data shows this is the dominant format
# for anime releases. The episode number is 1-4 digits (animers
# happily use absolute episode counts beyond 999).
_RE_EPISODE_ANIME: re.Pattern[str] = re.compile(
    r"""^(?P<title>.+?)\s*-\s*(?P<episode>\d{1,4})\s*-\s*(?P<episode_title>.+?)$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# "Show - 1x05 - Episode Title" handled above by the x-form, with the
# leading "Show - " extracted as the title.

# --- Movie: "Title (2008)", "Title 2008", "Title.Year.Quality.Group" ---

# Parenthetical year: "The Dark Knight (2008)" / "Movie (2008) [1080p]"
# / "Title (2008) HDRip - 1080p - x264 ..." (year in parens, then more
# scene-release cruft). The (?:[\.\s\-_].*)?$ at the end mirrors the
# bare-year regex and allows trailing text.
_RE_MOVIE_PAREN_YEAR: re.Pattern[str] = re.compile(
    r"""^(?P<title>.+?)\s*[\(\[]\s*(?P<year>(?:19|20)\d{2})\s*[\)\]]
        (?:[\.\s\-_].*)?$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Bare year in dotted form: "The.Dark.Knight.2008.1080p.BluRay.x264-YIFY"
# The tail pattern is permissive because scene-release tails contain dashes
# (e.g. "x264-YIFY", "WEB-DL").
_RE_MOVIE_BARE_YEAR: re.Pattern[str] = re.compile(
    r"""^(?P<title>.+?)[\.\s\-_]+(?P<year>(?:19|20)\d{2})(?:[\.\s\-_].*)?$
    """,
    re.IGNORECASE | re.VERBOSE,
)

# "Title" with no year — fallback.

# --- Year extraction (shared helper) -------------------------------------


def _parse_year(value: str | None) -> int | None:
    """Parse a 4-digit year, returning None on garbage or missing."""
    if value is None:
        return None
    try:
        year = int(value)
    except ValueError:
        return None
    if 1900 <= year <= 2100:
        return year
    return None


# --- File extension stripping -------------------------------------------

_VIDEO_EXTS = frozenset(
    {
        "mkv",
        "mp4",
        "avi",
        "mov",
        "wmv",
        "flv",
        "webm",
        "ts",
        "m2ts",
        "mpg",
        "mpeg",
        "m4v",
        "ogv",
        "ogm",
    }
)

_NFO_EXTS = frozenset({"nfo"})


def _strip_ext(path: str | Path) -> str:
    """Strip a known video/audio/NFO extension. Returns the basename (no dir)."""
    p = Path(path)
    suffix = p.suffix.lstrip(".").lower()
    if suffix in _VIDEO_EXTS or suffix in _AUDIO_EXTS or suffix in _NFO_EXTS:
        return p.stem
    return p.name


# --- FilenameParser -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class FilenameParser:
    """Parse a media filename into a :class:`ParsedQuery`.

    Stateless and thread-safe. The parser does *not* look at the
    filesystem (no NFO reads, no folder traversal) — that's the
    :class:`HintsParser`'s job.

    Patterns are tried in order of specificity:

    1. Episode patterns (SxxExx, 1x05, anime)
    2. Music patterns (``Artist - Album (Year)``, ``Artist - Song``,
       ``## - Song``) — only for audio file extensions
    3. Movie patterns (year in parens, bare year)
    4. Bare-title fallback (assumes movie for video, track for audio)
    """

    def parse(self, file_path: str | Path) -> ParsedQuery:
        """Parse ``file_path`` into a :class:`ParsedQuery`.

        Args:
            file_path: A file path (basename or full path). The
                extension is stripped if it's a known video format.

        Returns:
            A :class:`ParsedQuery` with at least ``media_type`` and
            ``title`` populated. Year/season/episode populated when
            the filename carried them.

        Raises:
            ParseError: if no title can be extracted (the input is
                something like ``".mkv"``).
        """
        raw = str(file_path)
        stem = _strip_ext(raw)
        if not stem or not stem.strip():
            raise ParseError(raw, "empty filename after stripping extension")

        # Strip folder if a full path was given — we only want the basename.
        stem = Path(stem).name

        # Check if the original file is an audio file (for music routing).
        orig_suffix = Path(raw).suffix.lstrip(".").lower()
        is_audio = orig_suffix in _AUDIO_EXTS

        # Strip bracketed scene tags before regex matching so they don't
        # confuse the title group. E.g. "[YIFY] The Dark Knight (2008) [1080p]"
        # → " The Dark Knight (2008) " (the [YIFY] and [1080p] become spaces).
        # This is a lightweight scene-tag strip; full normalization (lowercase,
        # article removal, etc.) happens at comparison time.
        stem = _SCENE_TAG_RE.sub(" ", stem).strip()
        if not stem:
            raise ParseError(raw, "filename is only scene tags")

        # Try the patterns in order of specificity: episodes first
        # (they're most constrained), then music patterns (audio files),
        # then year-tagged movies, then bare-title fallback.
        m = _RE_EPISODE_SE.match(stem)
        if m:
            ep_title_raw = m.group("episode_title")
            return ParsedQuery(
                media_type=MediaType.EPISODE,
                title=_clean_title(m.group("title")),
                year=_parse_year(m.group("year")),
                season=int(m.group("season")),
                episode=int(m.group("episode")),
                episode_title=_clean_title(ep_title_raw) if ep_title_raw else None,
                raw_filename=raw,
            )

        m = _RE_EPISODE_X.match(stem)
        if m:
            ep_title_raw = m.group("episode_title")
            return ParsedQuery(
                media_type=MediaType.EPISODE,
                title=_clean_title(m.group("title")),
                year=_parse_year(m.group("year")),
                season=int(m.group("season")),
                episode=int(m.group("episode")),
                episode_title=_clean_title(ep_title_raw) if ep_title_raw else None,
                raw_filename=raw,
            )

        m = _RE_EPISODE_ANIME.match(stem)
        if m:
            # Anime style: "Show - 001 - Title" — title is the show
            # name, episode is the absolute episode number, episode
            # title goes into episode_title (Jellyfin / Plex carry
            # it separately). Season is None because it comes from
            # the parent folder, which the filename parser doesn't
            # see.
            return ParsedQuery(
                media_type=MediaType.EPISODE,
                title=_clean_title(m.group("title")),
                season=None,
                episode=int(m.group("episode")),
                episode_title=_clean_title(m.group("episode_title")),
                raw_filename=raw,
            )

        # --- Music patterns (only for audio files) ---
        if is_audio:
            m = _RE_MUSIC_ARTIST_ALBUM.match(stem)
            if m:
                return ParsedQuery(
                    media_type=MediaType.ALBUM,
                    title=_clean_title(m.group("title")),
                    year=_parse_year(m.group("year")),
                    raw_filename=raw,
                )

            m = _RE_MUSIC_ARTIST_TRACK.match(stem)
            if m:
                return ParsedQuery(
                    media_type=MediaType.TRACK,
                    title=_clean_title(m.group("title")),
                    raw_filename=raw,
                )

            m = _RE_MUSIC_TRACK_NUMBER.match(stem)
            if m:
                return ParsedQuery(
                    media_type=MediaType.TRACK,
                    title=_clean_title(m.group("title")),
                    raw_filename=raw,
                )

            # Audio file with no matching pattern: fall back to TRACK
            # with the cleaned stem as title rather than MOVIE.
            cleaned = _clean_title(stem)
            if not cleaned:
                raise ParseError(raw, "audio title cleaned to empty string")
            return ParsedQuery(
                media_type=MediaType.TRACK,
                title=cleaned,
                raw_filename=raw,
            )

        m = _RE_MOVIE_PAREN_YEAR.match(stem)
        if m:
            return ParsedQuery(
                media_type=MediaType.MOVIE,
                title=_clean_title(m.group("title")),
                year=_parse_year(m.group("year")),
                raw_filename=raw,
            )

        m = _RE_MOVIE_BARE_YEAR.match(stem)
        if m:
            return ParsedQuery(
                media_type=MediaType.MOVIE,
                title=_clean_title(m.group("title")),
                year=_parse_year(m.group("year")),
                raw_filename=raw,
            )

        # Bare title — assume movie (most common case in a mixed library).
        cleaned = _clean_title(stem)
        if not cleaned:
            raise ParseError(raw, "title cleaned to empty string")
        return ParsedQuery(
            media_type=MediaType.MOVIE,
            title=cleaned,
            raw_filename=raw,
        )


# --- Title cleaning (post-match) ----------------------------------------

# Replace scene separators with spaces; everything else falls to
# scoring/normalize.py.
_SEPARATOR_RE = re.compile(r"[._\-]+")


def _clean_title(raw: str) -> str:
    """Clean a matched title group: collapse scene separators, trim.

    The full normalization (lowercase, diacritics, scene tags) is
    done by :func:`plex_matcher.scoring.normalize.normalize_title`
    at comparison time; here we just need a *readable* title for the
    query, since candidates from TMDB/OMDb have already-normalized
    forms.
    """
    text = _SEPARATOR_RE.sub(" ", raw).strip()
    return text
