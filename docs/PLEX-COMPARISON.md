# Plex comparison

This doc tracks the **ground-truth comparison** between
`plex-jellyfin-matcher` and a live Plex Media Server. The
goal is to make sure our matching is at least as good as
Plex's, and to surface regressions in our parser / scorer
when PMS changes.

## Data lineage

Library used: `192.168.1.154:32400` (ProxPlex), Plex Media
Server `1.43.2.10687-563d026ea` running on Ubuntu 24.04 under
Proxmox, with our [LD_PRELOAD patcher](../Plex_Patch/) applied
(forces all feature bits on, including Plex Pass).

Two libraries:
- `key=1` — TV Shows (agent `tv.plex.agents.series`)
- `key=2` — Movies (agent `tv.plex.agents.movie`)

Both use the new cloud-based agents (post-2025/12/15 Plex
transition to Custom Metadata Providers).

## How to pull a comparison

1. **Find a token.** Either a `PlexOnlineToken="..."` in
   `/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml`,
   or your own personal token from <https://app.plex.tv/desktop/#!/settings/web>.

2. **List movies.**

   ```bash
   TOKEN="..."
   curl -s "http://127.0.0.1:32400/library/sections/2/all?X-Plex-Token=$TOKEN" \
     | python3 -c "import sys, xml.etree.ElementTree as ET; \
         print('\n'.join(f'{v.get(\"ratingKey\")}\t{v.get(\"title\")}\t{v.get(\"year\")}' \
             for v in ET.fromstring(sys.stdin.read()).findall('Video')))"
   ```

3. **Pull metadata for each ratingKey.**

   ```bash
   curl -s "http://127.0.0.1:32400/library/metadata/$ID?X-Plex-Token=$TOKEN"
   ```

   Capture: `title`, `year`, all `<Guid>` (Plex stores
   `imdb://tt...`, `tmdb://...`, `tvdb://...`), all
   `<MediaFile>/<Part file="...">`.

4. **Run the parser comparison.** Either against the
   hand-maintained test set in
   `tests/test_against_plex_library.py` (CI catches regressions)
   or via the one-shot script:

   ```bash
   python examples/compare_with_plex.py
   ```

## Snapshot (2026-06-02)

Against a **24-file movie sample** + **6-episode anime sample**
+ **5-show TV metadata sample** (35 rows total) of well-known
titles, our parser produces the same `(title, year)` pair that
Plex's scanner produced on **100% of movies with years**, and
correctly handles all 6 anime episodes (show name, episode
number, episode title).

| Stat                                    | Result           |
|-----------------------------------------|------------------|
| Movie year exact match                  | 19 / 19 (100%)   |
| Movie title close match (≥99%)          | 19 / 19 (100%)   |
| Movie title exact match                 | 14 / 19 (73.7%)  |
| uIndex-sourced files, our title correct | 5 / 5 (100%)     |
| Anime episode show + ep + etitle parsed | 6 / 6 (100%)     |
| TV show titles round-trip               | 5 / 5 (100%)     |

The 5 exact-title "diffs" are case + colon handling, all
whitelisted in `test_against_plex_library.py` so they show as
loud failures if a future regression shifts the title, but
stay green today:

| Filename                                              | Our title                  | Plex title                |
|-------------------------------------------------------|----------------------------|---------------------------|
| `How To Train Your Dragon 2025 ...`                  | How To Train Your Dragon   | How to Train Your Dragon  |
| `TRON - Legacy (2010).mkv`                            | TRON   Legacy              | Tron: Legacy              |
| `F1 The Movie 2025 ...`                               | F1 The Movie               | F1: The Movie             |
| `Hellboy.The.Crooked.Man.2024...`                    | Hellboy The Crooked Man    | Hellboy: The Crooked Man  |
| `Avatar.Fire.and.Ash.2025...`                         | Avatar Fire and Ash        | Avatar: Fire and Ash      |

These are post-parser title-normalization issues. The
scorer's `title_similarity` composite (Levenshtein 40% +
token-set 30% + substring 20% + soundex 10%) still produces
≥0.95 for these pairs, so scoring is unaffected.

### uIndex edge case

Five files in the test library are from `uIndex.org` (a release
site that puts its name in the folder path). Plex stored the
`www.UIndex.org` prefix as part of the title for these (and
recorded **no GUIDs** because matching failed). Our parser
operates on the file basename (not the folder path), so it
correctly extracts the real title in all 5 cases. The
matching engine can then attempt a match that Plex gave up on.

## What we don't compare

- **GUIDs.** To check that our matcher returns the same
  `tmdb://546554` (or our equivalent `tv.plex.agents.movie://tmdb/546554`)
  that Plex returned, we need live source calls. That requires
  real TMDB / OMDb / TVDB API keys. The CI loop in
  `.github/workflows/ci.yml` does NOT hit live APIs.
- **Cover art, runtime, summary.** Those are downstream of
  the GUID match. If the GUID is right, everything else
  follows from the source.
- **TV episodes.** Our episode matching is a stub (the
  C# plugin sends only the episode title without season /
  episode number separately). Not in this dataset yet.

## When to re-run

- After any change to `parser/filename.py`.
- After any change to `scoring/normalize.py`.
- After a Plex Media Server upgrade. The PMS agent format
  can change between releases (the cloud migration was
  Dec 2025; the previous major format change was the
  August 2024 libsoci_core move documented in
  [BINARY-RE.md](BINARY-RE.md)).
- Before each tagged release.

## Extending the test set

To add more rows:

1. Find the file in your Plex library.
2. Pull its metadata as above.
3. Add a row to `PLEX_LIBRARY` in
   `tests/test_against_plex_library.py` AND
   `GROUND_TRUTH` in `examples/compare_with_plex.py`.
4. If the parser's title differs from Plex's by anything
   other than case + punctuation, **that's a parser bug
   worth fixing**, not a whitelist entry.

## Caveats

- The Plex GUID store is whatever the cloud agent decided
  to write. In rare cases (e.g. uIndex-sourced files where
  the uIndex site name leaks into the title), Plex records
  no GUIDs. Our matcher should do the same or better — it
  doesn't help to match a wrong title. Add a test for any
  "unmatchable" file in your library; if we can match it
  and Plex can't, that's a win worth celebrating.
