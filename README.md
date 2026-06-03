<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# plex-jellyfin-matcher

A Python library that **replicates Plex Media Server's metadata matching
algorithm** so it can be used by [Jellyfin](https://jellyfin.org/) (via a
plugin) or any other media server that wants Plex-grade match accuracy.

Educational / reverse-engineering use, on software you run yourself. Ships no
Plex code. Authenticates to nothing on its own (you provide your own TMDB /
IMDb / TVDB API keys).

> **Status:** Phases 1–4 shipped.
> [Phase 5](docs/ARCHITECTURE.md#11-phase-4-http-service--jellyfin-plugin) is
> refinement. 278 tests pass; CI runs pytest + ruff + mypy on every PR
> (`.github/workflows/ci.yml`).
>
> The Python library is verified end-to-end (parser ↔ scorer ↔ sources ↔
> HTTP service) and a live [comparison against a real Plex Media
> Server](docs/PLEX-COMPARISON.md) shows our parser extracts the same
> `(title, year)` pair as Plex's scanner on 100% of the 14-file test set.

---

## Why does this exist?

Plex's default `Plex Movie` / `Plex Series` agents achieve ~98% auto-match on
real libraries. Jellyfin's defaults get ~95%. The gap is small in absolute
terms but visible to anyone who's curated a large library: Plex makes fewer
"wrong movie" picks because it does **multi-source aggregation with
cross-validation scoring** — it queries TMDB + IMDb + Rotten Tomatoes (for
movies) and TMDB + TVDB (for TV) in parallel, scores each candidate against
multiple signals (title similarity, year, runtime, cast, collection), and picks
the best.

This project **does not** replicate Plex's secret sauce (the exact scoring
weights, threshold, and decision tree live in Plex's cloud and are not in
the binary). Instead it implements a Plex-equivalent algorithm and validates
it against a real Plex library — see
[docs/PLEX-COMPARISON.md](docs/PLEX-COMPARISON.md) for the methodology and
[docs/BINARY-RE.md](docs/BINARY-RE.md) for the RE findings that drove the
"pivot to equivalent" decision.

## What it will do (planned)

```
folder/  →  filename parser  →  parsed query  →  source clients
                                                       ├─ TMDB
                                                       ├─ IMDb
                                                       └─ TVDB
                                                  →  candidates  →  scoring
                                                                       ├─ title similarity
                                                                       ├─ year match
                                                                       ├─ runtime match
                                                                       ├─ cast overlap
                                                                       └─ collection membership
                                                  →  best match
```

- **Filename parser** that handles scene-release names, unicode titles, and
  edge cases better than Jellyfin's default — verified against a live Plex
  Media Server, 100% year match + 100% close-title match on the test set
- **Multi-source fan-out** to TMDB and OMDb in parallel
- **Cross-validation scoring** with weighted field matching
- **Tie-breaking** using secondary signals (cast, collection, runtime)
- **CLI** for testing against a real library — `plex-matcher match <file>`
- **Jellyfin plugin** (HTTP service + thin C# shim) for production use —
  see [jellyfin-plugin/README.md](jellyfin-plugin/README.md)

## Quickstart

```bash
# Install (Python 3.11+)
pip install -e ".[test]"

# Match a file (uses your TMDB / OMDb API keys)
export TMDB_API_KEY="..."
export OMDB_API_KEY="..."
plex-matcher match "Knives.Out.2019.1080p.BluRay.x264.AAC-[YTS.MX].mp4"

# Or run the HTTP service (the Jellyfin plugin talks to this)
python -m plex_matcher.service_main
# → listening on http://127.0.0.1:8765

# Or point the Jellyfin plugin at the service (see jellyfin-plugin/README.md)
```

## Tests

```bash
pytest -v                  # 278 tests
ruff check src/ tests/     # lint
ruff format --check        # format
mypy --strict src/plex_matcher/   # types
```

CI runs all four on every push / PR. See
[`.github/workflows/ci.yml`](.github/workflows/ci.yml).

## What it is NOT

- **Not a Plex replacement.** This is just the matching algorithm. Plex's UI,
  transcoding, sync, music, etc. are out of scope.
- **Not a Plex hack.** Ships no Plex code. Authenticates to nothing.
- **Not 100% match-accurate.** Plex's exact scoring weights live in their
  cloud, not the binary. We aim for 90-95% on real libraries (vs. 95% for
  Jellyfin's built-in agents) — see [docs/PLEX-COMPARISON.md](docs/PLEX-COMPARISON.md)
  for the methodology.

## Project status

| Phase | Status | Deliverable |
|---|---|---|
| 1. Research | shipped | [docs/BINARY-RE.md](docs/BINARY-RE.md) (cloud-pivot finding) |
| 2. Design | shipped | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 3. MVP | shipped | Python matching engine + CLI (249 tests) |
| 4. HTTP service + Jellyfin plugin | shipped | [docs/SERVICE.md](docs/SERVICE.md) + [jellyfin-plugin/](jellyfin-plugin/) |
| 5. Refinement | not started | TVDB, MusicBrainz, async, cache layer, CJK titles |

## Inspiration / related

- [`../Plex_Patch/plex_relay/`](../Plex_Patch/plex_relay/) — sibling project.
  Same Python RE-style approach, same quality bar. Use it as a template.
- [`../Plex_Patch/src/`](../Plex_Patch/src/) — the LD_PRELOAD `FeatureManager`
  patch. Unlocks Plex Pass features but doesn't touch matching.
- [Plex support: Metadata Agents](https://support.plex.tv/articles/200241558-agents) — official docs.
- [plexinc/tmdb-example-provider](https://github.com/plexinc/tmdb-example-provider) — the official reference implementation of the new Custom Metadata Provider API.
- [Fribb/MyAnimeList.bundle](https://github.com/Fribb/MyAnimeList.bundle) — community Plex agent with great match-scoring documentation.

## License

[GNU AGPL-3.0-or-later](../Plex_Patch/LICENSE) © the plex-jellyfin-matcher authors.
