# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for :mod:`plex_matcher.scoring.normalize`."""

from __future__ import annotations

import pytest

from plex_matcher.scoring.normalize import normalize_title, normalize_title_loose


class TestNormalizeTitle:
    def test_lowercase(self) -> None:
        # Note: "The Dark Knight" normalizes to "dark knight" because the
        # leading article is stripped — this is intentional, see ARCHITECTURE.md §6.2.
        assert normalize_title("The Dark Knight") == "dark knight"

    def test_strip_punctuation(self) -> None:
        assert normalize_title("Hello, World!") == "hello world"

    def test_collapse_whitespace(self) -> None:
        assert normalize_title("  multiple   spaces  ") == "multiple spaces"

    def test_strip_diacritics(self) -> None:
        assert normalize_title("Café de Flore") == "cafe de flore"
        assert normalize_title("naïve") == "naive"
        assert normalize_title("Amélie") == "amelie"

    def test_strip_leading_article(self) -> None:
        assert normalize_title("The Dark Knight") == "dark knight"
        assert normalize_title("A Bug's Life") == "bugs life"
        assert normalize_title("An Apple") == "apple"

    def test_apostrophe_removed_not_replaced(self) -> None:
        """'Bug's' should become 'Bugs', not 'Bug s'."""
        assert normalize_title("Bug's") == "bugs"
        assert normalize_title("A Bug's Life") == "bugs life"

    def test_typographic_apostrophe_removed(self) -> None:
        """The curly apostrophe (’) used in smart quotes is also stripped."""
        assert normalize_title("Bug\u2019s") == "bugs"

    def test_strip_paren_year(self) -> None:
        assert normalize_title("The Dark Knight (2008)") == "dark knight"
        assert normalize_title("Movie [2019]") == "movie"

    def test_strip_scene_tags_brackets(self) -> None:
        assert normalize_title("[YIFY] The Dark Knight") == "dark knight"
        assert normalize_title("(YIFY) The Dark Knight") == "dark knight"
        assert normalize_title("{YIFY} The Dark Knight") == "dark knight"

    def test_strip_scene_tags_resolution(self) -> None:
        for tag in ("1080p", "720p", "2160p", "4k", "2k", "UHD", "HDR"):
            assert normalize_title(f"Movie {tag}") == "movie", f"failed for {tag}"

    def test_strip_scene_tags_source(self) -> None:
        for tag in ("BluRay", "WEB-DL", "WEB.DL", "WEBRip", "HDTV", "DVDRip"):
            assert normalize_title(f"Movie {tag}") == "movie", f"failed for {tag}"

    def test_strip_scene_tags_codec(self) -> None:
        for tag in ("x264", "x265", "h264", "h265", "HEVC", "XviD", "DivX"):
            assert normalize_title(f"Movie {tag}") == "movie", f"failed for {tag}"

    def test_strip_release_group(self) -> None:
        # The regex matches the group name as a token
        result = normalize_title("Movie.Name-YIFY")
        assert "yify" not in result
        assert "movie" in result

    def test_full_scene_release(self) -> None:
        assert normalize_title("The.Dark.Knight.2008.1080p.BluRay.x264-YIFY") == "dark knight"

    def test_empty_raises(self) -> None:
        with pytest.raises(ValueError, match="empty title"):
            normalize_title("")
        with pytest.raises(ValueError, match="empty title"):
            normalize_title("   ")

    def test_only_punctuation_raises(self) -> None:
        with pytest.raises(ValueError, match="normalized to empty"):
            normalize_title("...!!!")

    def test_strip_year_in_dotted_form(self) -> None:
        """'The.Dark.Knight.2008.1080p' -> 'dark knight' (year stripped, 1080p stripped)."""
        assert normalize_title("The.Dark.Knight.2008.1080p") == "dark knight"

    def test_unicode_chinese_survives(self) -> None:
        """CJK characters are now preserved (no ``re.ASCII`` on `_PUNCT_RE`),
        so a CJK-only title normalizes to itself (lowercased but intact).
        """
        result = normalize_title("电影")
        assert result == "电影"


class TestNormalizeTitleLoose:
    def test_keeps_leading_article(self) -> None:
        """Loose form is for substring containment; it should keep 'the' etc."""
        assert normalize_title_loose("The Dark Knight") == "the dark knight"

    def test_still_strips_scene_tags(self) -> None:
        assert normalize_title_loose("[YIFY] The Dark Knight") == "the dark knight"

    def test_still_strips_year(self) -> None:
        assert normalize_title_loose("The Dark Knight (2008)") == "the dark knight"

    def test_article_difference_is_useful(self) -> None:
        """Verify the article-stripped form differs from the loose form,
        so the substring-containment sub-signal can use both forms.
        """
        assert normalize_title("The Dark Knight") != normalize_title_loose("The Dark Knight")
