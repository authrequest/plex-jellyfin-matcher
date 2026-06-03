# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hints merging.

Real-world libraries have multiple sources of metadata about a media
file, and they should be combined with a clear priority. The order
(per ``docs/ARCHITECTURE.md`` §3.1) is:

1. NFO (Kodi/Jellyfin convention) — explicit, user-curated
2. Filename — best-effort regex
3. Folder — usually ``"Movie (Year)/Movie.mkv"``
4. User-provided — last resort, often manual

Later sources only fill in fields that earlier sources left empty;
they do *not* override. So a filename that parsed ``title="The Dark
Knight"`` keeps that title even if the folder name is ``"The Dark
Knight (2008) BluRay"`` (the folder adds the year, doesn't change
the title).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ParseError
from ..models import Hints


@dataclass(frozen=True, slots=True)
class HintsParser:
    """Combine multiple hint sources into a single :class:`Hints`.

    Stateless and thread-safe. Reads NFO files from disk; the caller
    is responsible for path resolution (``foo.mkv`` → ``foo.nfo``).
    """

    def from_nfo(self, nfo_path: str | Path) -> Hints:
        """Parse a Kodi-style ``movie.nfo`` / ``tvshow.nfo`` / ``episodenfo.nfo``.

        Recognized tags (case-sensitive, matching the Kodi spec):
        ``<title>``, ``<year>``, ``<id>`` (IMDb; recognized by leading ``tt``),
        ``<seasonnum>``, ``<episodenum>``.

        Args:
            nfo_path: Path to the NFO file.

        Returns:
            A :class:`Hints` with whatever was found. Empty Hints if
            the file is missing or had no recognized tags.

        Raises:
            ParseError: if the file is present but the XML is malformed.
        """
        p = Path(nfo_path)
        if not p.is_file():
            return Hints()
        try:
            tree = ET.parse(p)
        except ET.ParseError as exc:
            raise ParseError(str(p), f"malformed XML: {exc}") from exc
        return self._from_xml_root(tree.getroot())

    def from_nfo_string(self, nfo_text: str) -> Hints:
        """Parse NFO content from a string (for tests; no disk I/O)."""
        if not nfo_text or not nfo_text.strip():
            return Hints()
        try:
            root = ET.fromstring(nfo_text)
        except ET.ParseError as exc:
            raise ParseError("<string>", f"malformed XML: {exc}") from exc
        return self._from_xml_root(root)

    @staticmethod
    def _from_xml_root(root: ET.Element | None) -> Hints:
        if root is None:
            return Hints()
        title = _text_of(root, "title")
        year_txt = _text_of(root, "year")
        id_txt = _text_of(root, "id")
        season_txt = _text_of(root, "seasonnum")
        episode_txt = _text_of(root, "episodenum")

        imdb_id: str | None = None
        if id_txt and id_txt.strip().lower().startswith("tt"):
            imdb_id = id_txt.strip()

        year_int = _safe_int(year_txt)
        season_int = _safe_int(season_txt)
        episode_int = _safe_int(episode_txt)

        return Hints(
            imdb_id=imdb_id,
            title=title,
            year=year_int,
            season=season_int,
            episode=episode_int,
        )

    def merge(
        self,
        *,
        nfo: Hints | None = None,
        filename: Hints | None = None,
        folder: Hints | None = None,
        user: Hints | None = None,
    ) -> Hints:
        """Merge hints in priority order: ``nfo > filename > folder > user``.

        Each field of the returned :class:`Hints` is taken from the
        highest-priority source that has a non-empty value for it.
        Sources may be ``None`` (treat as "nothing provided").
        """
        sources: tuple[Hints, ...] = tuple(
            s for s in (nfo, filename, folder, user) if s is not None
        )
        str_fields = ("imdb_id", "tmdb_id", "tvdb_id", "title")
        int_fields = ("year", "season", "episode")
        kwargs: dict[str, Any] = {}
        for field_name in str_fields:
            val = _first_present(getattr(s, field_name) for s in sources)
            if val is not None and isinstance(val, str):
                kwargs[field_name] = val
        for field_name in int_fields:
            val = _first_present(getattr(s, field_name) for s in sources)
            if val is not None and isinstance(val, int) and not isinstance(val, bool):
                kwargs[field_name] = val
        return Hints(**kwargs)


def _text_of(root: ET.Element, tag: str) -> str | None:
    """Return the text of a child element, or None if absent/empty."""
    el = root.find(tag)
    if el is None or el.text is None:
        return None
    text = el.text.strip()
    return text or None


def _safe_int(value: str | None) -> int | None:
    """Parse an int from a string, returning None on failure."""
    if value is None:
        return None
    try:
        return int(value.strip())
    except (ValueError, AttributeError):
        return None


def _first_present(values: Any) -> Any:
    """Return the first non-None, non-empty value from an iterable."""
    for v in values:
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        return v
    return None
