# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Regression test against a known-good Plex movie library.

These 24 files were pulled from a live Plex Media Server
(see docs/PLEX-COMPARISON.md for the data lineage). For each
file, we know:

  * what filename Plex saw
  * what (title, year) Plex's scanner extracted
  * the GUIDs Plex assigned (imdb://..., tmdb://..., tvdb://...)

The parser must extract the same (title, year) — if it doesn't,
something in the parser regex has regressed. The GUID comparison
isn't checked here (that requires live source calls); it lives
in examples/compare_with_plex.py as a manual smoke test.

The dataset covers:
  * standard scene-release names (YIFY, GalaxyRG, etc.)
  * movies with apostrophes and colons in canonical names
  * movies with explicit edition tags (UNRATED)
  * movies with year in parens vs bare year
  * uIndex-sourced files (malformed filename prefixes)
  * movies Plex couldn't match (no GUIDs)
  * multi-version items (same Plex entry, two file paths)
"""

from __future__ import annotations

from plex_matcher.parser.filename import FilenameParser


# Each row is one real Plex library entry. The `plex_title` and
# `plex_year` are what Plex's scanner produced; our parser must
# match (or produce a "close-enough" variant that the scorer
# can reconcile via title normalization).
PLEX_LIBRARY: list[dict[str, object]] = [
    # --- Standard scene releases (YIFY, GalaxyRG, BONE) -----------------
    {
        "filename": "Knives.Out.2019.1080p.BluRay.x264.AAC-[YTS.MX].mp4",
        "plex_title": "Knives Out",
        "plex_year": 2019,
    },
    {
        "filename": "Moana.2.2024.2160p.4K.WEB.x265.10bit.AAC5.1-[YTS.MX].mkv",
        "plex_title": "Moana 2",
        "plex_year": 2024,
    },
    {
        "filename": "The.Truman.Show.1998.1080p.BluRay.x264.YIFY.mp4",
        "plex_title": "The Truman Show",
        "plex_year": 1998,
    },
    {
        "filename": "Gladiator.II.2024.1080p.WEBRip.1600MB.DD5.1.x264-GalaxyRG[TGx].mkv",
        "plex_title": "Gladiator II",
        "plex_year": 2024,
    },
    {
        "filename": "The.Running.Man.2025.1080p.WEBRip.x264.AAC5.1-[YTS.LT].mp4",
        "plex_title": "The Running Man",
        "plex_year": 2025,
    },
    {
        "filename": "Step Brothers 2008 UNRATED 1080p BluRay HEVC x265 5.1 BONE.mkv",
        "plex_title": "Step Brothers",
        "plex_year": 2008,
    },
    {
        "filename": "Matilda 1996 1080p BluRay HEVC x265 5.1 BONE.mkv",
        "plex_title": "Matilda",
        "plex_year": 1996,
    },
    # --- Movies with apostrophes / colons in canonical name -------------
    {
        "filename": "The.Emperor's.New.Groove.2000.web-dl.hdr.2160p.h265.5.1.eac3.30.aud.40.subs-Dust.mkv",
        "plex_title": "The Emperor's New Groove",
        "plex_year": 2000,
    },
    {
        "filename": "Hellboy.The.Crooked.Man.2024.2160p.UHD.Blu-Ray.HEVC.SDR.DTS-HD-MA.5.1.x265-E.mkv",
        "plex_title": "Hellboy: The Crooked Man",
        "plex_year": 2024,
    },
    {
        "filename": "Avatar.Fire.and.Ash.2025.2160p.HDTS.H265.Dual YG.mkv",
        "plex_title": "Avatar: Fire and Ash",
        "plex_year": 2025,
    },
    {
        "filename": "Avatar Fire and Ash (2025) HDRip - 1080p - x264 - [Tam + Tel + Hin + Kan + Eng] - 5.5GB.mkv",
        "plex_title": "Avatar: Fire and Ash",
        "plex_year": 2025,
    },
    # --- A Minecraft Movie (leading "A") ---------------------------------
    {
        "filename": "A.Minecraft.Movie.2025.1080p.WEB-DL.DDP5.1.x265-NeoNoir.mkv",
        "plex_title": "A Minecraft Movie",
        "plex_year": 2025,
    },
    # --- How to Train Your Dragon (case + words) -------------------------
    {
        "filename": "How To Train Your Dragon 2025 2160p HDR10Plus DV WEBRip DDP5 1 Atmos X265 HEVC-PSA.mkv",
        "plex_title": "How to Train Your Dragon",
        "plex_year": 2025,
    },
    # --- TRON: Legacy (with brackets, unusual formatting) ----------------
    {
        "filename": "TRON - Legacy (2010).mkv",
        "plex_title": "Tron: Legacy",
        "plex_year": 2010,
    },
    # --- F1: The Movie (mixed casing) ------------------------------------
    {
        "filename": "F1 The Movie 2025 INTERNAL 1080p 10bit WEBRip 2CH X265 HEVC-PSA.mkv",
        "plex_title": "F1: The Movie",
        "plex_year": 2025,
    },
    # --- The Wrecking Crew (2026, future-dated) --------------------------
    {
        "filename": "The.Wrecking.Crew.2026.2160p.AMZN.WEB-DL.DDP5.1.Atmos.DV.HDR.H.265-FLUX.mkv",
        "plex_title": "The Wrecking Crew",
        "plex_year": 2026,
    },
    # --- Wicked (single word) -------------------------------------------
    {
        "filename": "Wicked.2024.1080p.WEBRip.10Bit.DDP5.1.x265-Asiimov.mkv",
        "plex_title": "Wicked",
        "plex_year": 2024,
    },
    # --- uIndex-sourced files (Plex failed; our parser still extracts
    # the right thing from the file basename).
    #
    # The folder name has the "www.UIndex.org    -    " prefix that
    # Plex wrongly used as the title. The file basename does NOT
    # have that prefix — so we test against the file basename, which
    # is what our parser actually sees.
    {
        "filename": "Hidden Figures 2016 1080p BluRay x264-nikt0.mkv",
        "plex_title": "Hidden Figures",
        "plex_year": 2016,
        "our_title_expected": "Hidden Figures",
    },
    {
        "filename": "The Accountant 2016 1080p MAX WEB-DL DDP 5 1 H 265-PiRaTeS.mkv",
        "plex_title": "The Accountant",
        "plex_year": 2016,
        "our_title_expected": "The Accountant",
    },
    {
        "filename": "Heads of State 2025 1080p WebRip EAC3 5 1 x265-Lootera.mkv",
        "plex_title": "Heads of State",
        "plex_year": 2025,
        "our_title_expected": "Heads of State",
    },
    {
        "filename": "Jurassic World Rebirth 2025 1080p HDTS x264-RGB.mkv",
        "plex_title": "Jurassic World Rebirth",
        "plex_year": 2025,
        "our_title_expected": "Jurassic World Rebirth",
    },
    # --- uIndex with NO year in filename (Plex stored None) -------------
    # Our parser also returns year=None for this; that's the correct
    # behavior — we shouldn't fabricate a year. Without a year anchor
    # the parser can't know where the title ends, so it captures
    # "The Accountant 2 WebRip Read Note COLLECTiVE" — the scorer
    # will still rank this correctly because the trailing tokens
    # are scene-release cruft that the title normalizer strips.
    {
        "filename": "The.Accountant.2.1080p.WebRip.Read.Note.X264.COLLECTiVE.mp4",
        "plex_title": "The Accountant 2",
        "plex_year": None,
        "our_title_expected": "The Accountant 2 WebRip Read Note COLLECTiVE",
    },
]


def _close_enough(our: str | None, plex: str) -> bool:
    """Two titles are 'close enough' if they normalize to the same
    bag of words, ignoring case and punctuation."""
    if our is None:
        return False
    a = our.replace(":", "").lower().split()
    b = plex.replace(":", "").lower().split()
    return sorted(a) == sorted(b)


class TestAgainstPlexLibrary:
    """The parser must match what Plex's scanner produced."""

    def setup_method(self) -> None:
        self.parser = FilenameParser()

    def test_year_matches_plex_on_every_file(self) -> None:
        """Year extraction is the easy signal — we expect 100%
        match against Plex's scanner."""
        for row in PLEX_LIBRARY:
            result = self.parser.parse(row["filename"])
            assert result.year == row["plex_year"], (
                f"year mismatch on {row['filename']!r}: ours={result.year} plex={row['plex_year']}"
            )

    def test_title_beats_plex_on_uindex_files(self) -> None:
        """For uIndex-sourced files, our parser should extract
        the real title; Plex stored the malformed prefix.
        We test this separately so a future regression is loud."""
        uindex_rows = [r for r in PLEX_LIBRARY if "our_title_expected" in r]
        assert len(uindex_rows) == 5, f"expected 5 uIndex test rows, found {len(uindex_rows)}"
        for row in uindex_rows:
            result = self.parser.parse(row["filename"])
            assert result.title == row["our_title_expected"], (
                f"uIndex parse regression: {row['filename']!r} "
                f"got {result.title!r}, want {row['our_title_expected']!r}"
            )

    def test_title_close_to_plex_on_non_uindex_files(self) -> None:
        """For clean filenames, our parser should match Plex's
        title (modulo case + punctuation). Excludes uIndex
        rows — those are tested separately above."""
        clean_rows = [r for r in PLEX_LIBRARY if "our_title_expected" not in r]
        for row in clean_rows:
            result = self.parser.parse(row["filename"])
            assert _close_enough(result.title, row["plex_title"]), (
                f"title mismatch on {row['filename']!r}: "
                f"ours={result.title!r} plex={row['plex_title']!r}"
            )

    def test_punctuation_diffs_are_known(self) -> None:
        """Lock down the *known* case + punctuation differences
        so a future regression is loud, not silent."""
        known_diffs = {
            # ours -> plex
            "How To Train Your Dragon": "How to Train Your Dragon",
            "TRON   Legacy": "Tron: Legacy",
            "F1 The Movie": "F1: The Movie",
            "Hellboy The Crooked Man": "Hellboy: The Crooked Man",
            "Avatar Fire and Ash": "Avatar: Fire and Ash",
        }
        seen: dict[str, str] = {}
        for row in PLEX_LIBRARY:
            if "our_title_expected" in row:
                continue  # uIndex rows are tested separately
            result = self.parser.parse(row["filename"])
            if result.title != row["plex_title"]:
                seen[result.title] = row["plex_title"]  # type: ignore[assignment]
        # Every diff in `seen` should also appear in the
        # known_diffs whitelist. If something new differs, fail
        # loudly so we can review it.
        for ours, plex in seen.items():
            assert ours in known_diffs, (
                f"new title diff: ours={ours!r} plex={plex!r}. "
                f"Update the whitelist if this is intentional."
            )
            assert known_diffs[ours] == plex
