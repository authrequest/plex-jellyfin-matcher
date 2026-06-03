# SPDX-License-Identifier: AGPL-3.0-or-later
"""Title normalization for the matching engine.

Takes a raw media title (the one that came out of the filename parser,
or one returned by a source) and produces a canonical form suitable for
similarity comparison. Two titles are considered "the same" iff their
normalized forms are close.

The rules mirror those documented in ``docs/ARCHITECTURE.md`` §6.2:

* Lowercase
* Strip diacritics (``café`` → ``cafe``)
* Remove punctuation
* Remove leading articles (``the``, ``a``, ``an``)
* Collapse whitespace
* Strip year if present (``The Dark Knight (2008)`` → ``the dark knight``)
* Strip scene tags (``[YIFY]``, ``1080p``, ``BluRay``, ``x264``, ``GROUP``)
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from .transliterate import transliterate_cjk

# Scene-release / quality tags to strip. Case-insensitive match against
# the bracketed or dotted section, then the bare token.
# Common patterns handled by _SCENE_TAG_RE include:
#   [YIFY], [RARBG], -YIFY, -GROUP
#   1080p, 720p, 2160p, 4k
#   BluRay, BRRip, BDRip, WEB-DL, WEBRip, HDTV, DVDRip
#   x264, x265, h264, h265, hevc, avc, xvid, divx
#   REPACK, PROPER, EXTENDED, Directors.Cut, Remastered, UNRATED, THEATRICAL
#   5.1, 7.1, AAC, AC3, DTS, DD5.1, TrueHD, FLAC
#   MULTi, GERMAN, FRENCH, SPANISH (common scene release languages)
#   INTERNAL, LIMITED, COMPLETE, SUBBED, DUBBED
#   AMZN, NF, ATVP, DSNP, iT (streaming service tags)
#
# The bracket-matching part uses a negative lookahead ``(?!\d{4}[\)\]\}])``
# so we don't strip year-bracketed content like ``(2008)`` or ``[2009]``.
# Those are handled separately by :data:`_TRAILING_YEAR_RE` / :data:`_BARE_YEAR_RE`.
_SCENE_TAG_RE: Final[re.Pattern[str]] = re.compile(
    r"[\[\(\{](?!\d{4}[\)\]\}])([^\[\]\(\)\{\}]{1,40})[\]\)\}]"
    r"|(?:^|[\s\.\-_])"
    r"(?:"
    r"yify|rarbg|etrg|evo|amiable|cmct|ntb|ntg|q|"
    r"\d{3,4}p|4k|2k|uhd|hdr|hdr10\+?|"
    r"bluray|bdrip|brrip|bd25|bd50|"
    r"web[-.]?dl|web[-.]?rip|webrip|hdtv|pdtv|dvdrip|dvd|r5|r6|"
    r"x26[45]|h26[45]|hevc|avc|xvid|divx|"
    r"repack|proper|rerip|"
    r"extended|theatrical|remastered|unrated|uncut|director(?:'s)?[. ]?cut|"
    r"imax|"
    r"complete|limited|internal|"
    r"subbed|dubbed|"
    r"amzn|nf|atvp|dsnp|hmax|hulu|appletv\+|itunes|"
    r"aac|ac3|dts|dd[257]\.[01]|truehd|flac|opus|mp3|"
    r"multi|dual|"
    r"german|french|spanish|italian|latin|japanese|korean|chinese"
    r")(?:[\s\.\-_]|$)",
    re.IGNORECASE,
)

# Year as a trailing parenthetical: "(2008)", "(2008)", " (2008) "
_TRAILING_YEAR_RE: Final[re.Pattern[str]] = re.compile(
    r"\s*[\(\[\{]\s*(19\d{2}|20\d{2})\s*[\)\]\}]\s*$"
)

# Year as a bare word in scene-release names: "The.Dark.Knight.2008.1080p..."
# We only strip a bare 4-digit year if it's surrounded by separators
# (so "2001: A Space Odyssey" is NOT stripped).
_BARE_YEAR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s\.\-_])((?:19|20)\d{2})(?:[\s\.\-_]|$)"
)

# Leading article to drop: "The Dark Knight", "A Bug's Life", "An Apple".
# The leading ``\s*`` tolerates whitespace introduced by scene-tag stripping
# (e.g. ``"[YIFY] The Dark Knight"`` → ``" The Dark Knight"``).
_LEADING_ARTICLE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(the|a|an)\s+", re.IGNORECASE)

# Punctuation to strip (keep alnum + space). Without ``re.ASCII``,
# Python 3's Unicode-aware ``\w`` matches CJK / Cyrillic / Arabic
# letters, so they survive punctuation stripping rather than being
# replaced with a space (which would cause a CJK-only title to
# normalize to empty and raise :class:`ValueError`).
# Transliteration to Latin (e.g. Pinyin for CJK) is a future
# enhancement — for now, CJK titles are preserved as-is for
# similarity comparison (which is better than failing outright).
_PUNCT_RE: Final[re.Pattern[str]] = re.compile(r"[^\w\s]|_")

# Apostrophes (and the typographic / curly variants) are *removed*
# entirely — "Bug's" → "Bugs" — rather than being replaced with a space.
# This is the right behavior for English titles: the apostrophe in
# "Bug's" / "She's" / "It's" is a possessive or contraction, not a word
# boundary. Note: the resulting "bugs" is what we want for both
# similarity and substring containment.
_APOSTROPHE_RE: Final[re.Pattern[str]] = re.compile(r"['\u2019\u02BC]")

# Whitespace collapse.
_WS_RE: Final[re.Pattern[str]] = re.compile(r"\s+")


def _strip_diacritics(text: str) -> str:
    """Decompose, then drop combining marks (NFD)."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_title(raw: str) -> str:
    """Normalize a media title to a canonical form for comparison.

    Examples::

        >>> normalize_title("The Dark Knight (2008)")
        'dark knight'
        >>> normalize_title("The.Dark.Knight.2008.1080p.BluRay.x264-YIFY")
        'dark knight'
        >>> normalize_title("Café de Flore")
        'cafe de flore'
        >>> normalize_title("[YIFY] The Dark Knight [1080p]")
        'dark knight'

    Args:
        raw: The original title (parser output, source candidate, etc.).
            May contain scene tags, years, diacritics, leading articles.

    Returns:
        A lowercase, diacritic-stripped, punctuation-stripped form with
        leading articles removed and scene tags stripped. Never empty
        (raises :class:`ValueError` if input was empty / only punctuation).
    """
    if not raw or not raw.strip():
        raise ValueError("cannot normalize an empty title")

    text = raw

    # 1) Strip bracketed/dotted scene tags first (they may contain years
    #    or other tokens we want to drop). We loop to catch multiple.
    prev = None
    while prev != text:
        prev = text
        text = _SCENE_TAG_RE.sub(" ", text)

    # 2) Strip trailing "(2008)"-style year.
    text = _TRAILING_YEAR_RE.sub("", text)

    # 3) Strip a bare 4-digit year surrounded by separators (scene
    #    release style). Skip "2001: A Space Odyssey" because the colon
    #    is not in our separator set.
    text = _BARE_YEAR_RE.sub(" ", text)

    # 4) Lowercase + diacritics.
    text = _strip_diacritics(text).lower()

    # 4b) CJK transliteration (Romanji for Japanese, Pinyin for Chinese).
    #     Best-effort: requires ``pip install plex-matcher[cjk]``; without
    #     it, CJK text is preserved as-is.
    text = transliterate_cjk(text)

    # 5a) Strip apostrophes (we want "Bug's" → "Bugs", not "Bug s").
    #     Do this BEFORE the general punct step so the apostrophe is
    #     removed entirely instead of replaced with a space.
    text = _APOSTROPHE_RE.sub("", text)

    # 5b) Strip other punctuation (keep alnum + whitespace).
    text = _PUNCT_RE.sub(" ", text)

    # 6) Drop leading article.
    text = _LEADING_ARTICLE_RE.sub("", text)

    # 7) Collapse whitespace.
    text = _WS_RE.sub(" ", text).strip()

    if not text:
        raise ValueError(f"title {raw!r} normalized to empty string")
    return text


def normalize_title_loose(raw: str) -> str:
    """Like :func:`normalize_title` but without removing leading articles.

    Used for substring containment (sub-signal of title_sim): we want to
    know if "spider man" appears in "the amazing spider man 2", not just
    "spider man 2" (the article-stripped forms).
    """
    if not raw or not raw.strip():
        raise ValueError("cannot normalize an empty title")

    text = raw
    prev = None
    while prev != text:
        prev = text
        text = _SCENE_TAG_RE.sub(" ", text)
    text = _TRAILING_YEAR_RE.sub("", text)
    text = _BARE_YEAR_RE.sub(" ", text)
    text = _strip_diacritics(text).lower()
    text = transliterate_cjk(text)
    text = _APOSTROPHE_RE.sub("", text)
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if not text:
        raise ValueError(f"title {raw!r} normalized to empty string")
    return text
