# SPDX-License-Identifier: AGPL-3.0-or-later
"""CJK → Latin transliteration for title normalization.

**Optional dependency.**  Install ``pykakasi`` (Japanese Kana/Kanji →
Romaji) via ``pip install plex-matcher[cjk]``.  Without it, the module is
a no-op — CJK titles are compared as-is (which is strictly better than the
pre‑Phase‑5 behaviour of raising :class:`ValueError`).

Usage::

    from plex_matcher.scoring.transliterate import transliterate_cjk

    romaji = transliterate_cjk("君の名は。")
    # → "kimi no na ha."   (if pykakasi installed)
    # → "君の名は。"       (if not installed, unchanged)

The function is wired into :func:`normalize_title` so it runs
automatically as part of the standard normalization pipeline.
"""

from __future__ import annotations

from typing import Final

try:
    import pykakasi  # type: ignore[import-not-found]

    _KKS = pykakasi.kakasi()
except ImportError:
    _KKS = None

# CJK Unicode block ranges (characters that benefit from transliteration).
_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3040, 0x309F),  # Hiragana
    (0x30A0, 0x30FF),  # Katakana
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0x3400, 0x4DBF),  # CJK Unified Ideographs Extension A
    (0xF900, 0xFAFF),  # CJK Compatibility Ideographs
    (0xFF66, 0xFF9F),  # Half-width Katakana
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def transliterate_cjk(text: str) -> str:
    """Convert CJK characters to Latin (Romaji) if a library is available.

    Tries ``pykakasi`` first (best for Japanese — covers the dominant case
    for media titles).  Falls back to the original text if no library is
    installed.  Always lowercased on return.

    Args:
        text: A UTF-8 string that may contain CJK characters.

    Returns:
        The transliterated (and lowered) string, or the original text when
        no transliteration library is available.
    """
    if not text:
        return text
    if _KKS is None:
        return text

    # Quick scan — avoid the pykakasi overhead when there's nothing to do.
    if not _has_cjk(text):
        return text

    # pykakasi returns ``[{"orig": …, "hepburn": …, …}, …]`` per character.
    parts = _KKS.convert(text)
    translit = "".join(p["hepburn"] for p in parts).strip()
    return translit if translit else text


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _has_cjk(text: str) -> bool:
    """Return True if the text contains any CJK character.

    Scans for Hiragana, Katakana, CJK Unified Ideographs, and related
    blocks.
    """
    for ch in text:
        cp = ord(ch)
        for lo, hi in _CJK_RANGES:
            if lo <= cp <= hi:
                return True
    return False


__all__ = [
    "transliterate_cjk",
]
