# RESEARCH.md — what we know about Plex's matching algorithm

> **Purpose:** this is the public-info research log. We start with what we
> can learn from open sources, the new Plex Custom Metadata Provider API, and
> community RE work. The "gaps" section at the bottom is what the binary RE
> in [RE-PLAYBOOK.md](RE-PLAYBOOK.md) needs to fill in.

---

## 1 · The Plex Custom Metadata Provider API (the external contract)

In Dec 2025, Plex [announced](https://forums.plex.tv/t/announcement-custom-metadata-providers/934384)
a complete replacement of the legacy `.bundle` plugin system. The new system
is a **standardized HTTP API** that any language or runtime can implement.
Plex's own `Plex Movie` / `Plex Series` agents use this same API internally
against their own backend services.

The reference implementation is
[plexinc/tmdb-example-provider](https://github.com/plexinc/tmdb-example-provider)
(TypeScript). It documents the **exact contract** we need to implement.

### 1.1 MediaProvider definition (the descriptor)

Every provider exposes a `MediaProvider` JSON object that tells Plex what it
is and what it supports:

```json
{
  "MediaProvider": {
    "identifier": "tv.plex.agents.custom.example.themoviedb.tv",
    "title": "TheMovieDB Example TV Provider",
    "version": "1.0.0",
    "Types": [...],
    "Feature": [...]
  }
}
```

### 1.2 Match types (numeric codes)

| Type | Meaning | Input fields |
|---|---|---|
| `1` | (Movie — per Plex docs) | `title`, `year` |
| `2` | Show | `title`, `year` |
| `3` | Season | `parentTitle`, `index` |
| `4` | Episode | `grandparentTitle`, `parentIndex`, `index` |
| `?` | (Album — per Music Pass agents) | `title`, `year` |
| `?` | (Artist) | `title` |

These are not formally documented; the example provider uses 1/2/3/4 for
movie/show/season/episode based on usage.

### 1.3 Match inputs

From the example provider's `POST /tv/library/metadata/matches`:

```json
{ "type": 2, "title": "Adventure Time", "year": 2010 }
{ "type": 2, "guid": "tvdb://152831" }
{ "type": 3, "parentTitle": "Adventure Time", "index": 1 }
{ "type": 4, "grandparentTitle": "Adventure Time", "parentIndex": 1, "index": 1 }
{ "type": 2, "title": "Star", "manual": 1 }    // manual search, multiple results
```

**Optional headers:**

- `X-Plex-Language` — locale, e.g. `"en-US"`
- `X-Plex-Country` — content rating region, e.g. `"US"`

### 1.4 Match output

```json
{
  "MediaContainer": {
    "offset": 0,
    "totalSize": 1,
    "identifier": "tv.plex.agents.custom.example.themoviedb.tv",
    "size": 1,
    "Metadata": [
      {
        "type": "show",
        "ratingKey": "tmdb-show-15260",
        "guid": "tv.plex.agents.custom.example.themoviedb.tv://show/tmdb-show-15260",
        "title": "Adventure Time",
        "year": 2010,
        ...
      }
    ]
  }
}
```

GUID format is **provider-namespaced**: `tv.plex.agents.<provider-id>://<type>/<external-id>`.

### 1.5 What this means for our matcher

Our `MatchController` will:
1. Accept a Plex-style match request (from a Jellyfin plugin shim)
2. Internally call our own filename parser + scoring engine
3. Return a Plex-style match response

We **don't** need to implement the HTTP API surface for the MVP — just the
core algorithm. The HTTP shim is Phase 4.

---

## 2 · The legacy API (older `.bundle` agents still in use)

The legacy plugin system used a different model: each `.bundle` is a directory
of Python (or other-language) files that PMS loads as a plugin. The agent
calls into online sources via the `Agent` framework.

Reference impl: [Fribb/MyAnimeList.bundle](https://github.com/Fribb/MyAnimeList.bundle).
Documents the legacy search-then-update flow:

1. **Search** — agent calls online source, returns N candidates
2. **Score** — each candidate gets a 1-100 match score based on title
   similarity (calculated by the agent itself, not by PMS)
3. **Pick best** — agent returns the highest-scoring candidate as the default
   match
4. **Update** — PMS calls the agent to populate the metadata for that match

Key insight: **the scoring was done by each individual agent**, not by PMS
itself. PMS's role was to orchestrate and store the result. This is the
"weak" approach — each agent's scoring is independent.

The new `Plex Movie` / `Plex Series` agents (the ones with the accuracy edge)
presumably do scoring **inside PMS** rather than delegating to per-source
agents. That's why the new API is so simple: the provider just returns
candidates, and Plex does the cross-validation.

This is our target: **replicate the in-PMS scoring function**.

---

## 3 · The metadata priority hierarchy (Plex + Jellyfin both)

From the [Ambedo definitive guide](https://www.bulkmetadataeditor.com/tools/fix-plex-metadata):

1. **Embedded metadata in the file** (MP4 `Title` atom, ID3 tags, MKV track tags)
2. **File and folder names** — parsed for title, year, season/episode
3. **Online databases** (TMDB, TVDB, MusicBrainz) — queried with parsed title + year
4. **User overrides** — manual edits stored in the server DB

The "bad title" bug: junk `Title` atoms left by encoders take priority over
well-named files. Both Plex and Jellyfin have this; fix is the same — fix
the embedded tags or use `.plexmatch` / `.nfo` override files.

For our purposes: **our matcher operates at layer 3**. Layer 1/2 are handled
by the file scanner (Plex/Jellyfin) and feed into our scoring engine.

---

## 4 · The Plex Movie / Plex Series agent (what we need to RE)

### 4.1 What it does (from Plex support docs)

> The Plex Movie agent "fetches information from local or online resources
> for information about your movie media." It aggregates from TMDB, IMDb,
> Rotten Tomatoes, and more.
>
> — [Plex support: Metadata Agents](https://support.plex.tv/articles/200241558-agents)

Plex explicitly recommends it over the legacy `The Movie Database` agent
(which only queries TMDB). The new default is what gives Plex the accuracy
edge.

### 4.2 What we know about the scoring (educated guess from observed behavior)

Plex's `Plex Movie` agent must be doing **at minimum**:

- **Multi-source fan-out** — queries TMDB + IMDb + RT in parallel for each
  match candidate
- **Per-candidate scoring** — each candidate gets a score from 0-1
- **Field-level signals** — at least: title similarity, year match, runtime
  match, collection membership
- **Cross-source confirmation** — if two sources return the same candidate,
  boost the score (consensus)
- **Tie-breaking** — when scores are close, use secondary signals (cast,
  director, language, country)

What's **probably** in there but we can't confirm without RE:

- **Phonetic matching** — for typo'd titles (Soundex / Metaphone)
- **Stemming / token sorting** — "The Dark Knight" vs "Dark Knight, The"
- **Hash-based candidate pre-filtering** — speed optimization, not accuracy
- **Per-user learned weights** — Plex has telemetry; maybe it tunes weights
  per server. (Unlikely; probably globally tuned.)
- **Scene-release tag stripping** — `[YIFY]`, `[GROUP]`, `1080p.BluRay.x264`

### 4.3 What we DON'T know (the RE gaps)

These are what the binary RE in [RE-PLAYBOOK.md](RE-PLAYBOOK.md) needs to find:

1. **The exact scoring formula** — what weights does Plex use? Is it a
   weighted sum, a learned model, or something else?
2. **The threshold for "match accepted" vs "needs manual review"** — where
   does Plex decide "this is the right movie" vs "let the user pick"?
3. **The cross-source merge logic** — when TMDB says A and IMDb says B, how
   does Plex decide? Does it prefer one source? Average scores? Require
   consensus?
4. **The fallback chain** — when TMDB is wrong, does Plex fall back to IMDb
   automatically, or only when the user does "Fix Match"?
5. **The runtime / collection / cast signals** — what specific fields are
   compared, and with what weights?
6. **The pre-filter / candidate selection** — TMDB search returns 20 results;
   does Plex score all 20 or pre-filter to top 5 first?

### 4.4 ✅ RESOLVED by [BINARY-RE.md](BINARY-RE.md)

The binary RE has answered the questions in §4.3. **Bottom line: the
scoring happens in Plex's cloud, not in the binary.** The binary is
just a thin HTTP client. The findings:

- **Threshold = 94** (out of 100) — `if (v24 >= 94)` is the local gate
- **Score is an integer 0–100** in the cloud response, not a float
- **The request body** is JSON: `{type, title, guid, year, lang, manual, includeAdult, filename, hash}`
- **The headers** are: `Content-Type: application/json`, `X-Plex-Language`, `X-Plex-Country`, `X-Plex-Text-Format: markdown`
- **The cloud endpoint** is `https://mp.plex.tv/providers/universal/library/matches`
- **The required hints** for a cloud call are at least one of: `name`, `year`, `guid`, `hash`, `filename`, `imdb_id` — otherwise PMS bails locally with `"No suitable hints passed for movie search, not requesting cloud matches"`
- **The match types** are `1=movie, 2=show, 3=season, 4=episode` (matches the public Custom Metadata Provider API contract)

**What this means for us:** the cloud does the cross-source fan-out,
the field-level scoring, the cross-source ID resolution, and the
tie-breaking. The binary only does hint extraction + threshold-based
acceptance. We **cannot** RE the scoring algorithm from the binary
alone — it lives on Plex's server.

**What we can do:** build a Plex-equivalent matcher that:
1. Calls public APIs (TMDB, OMDb, TVDB, MusicBrainz) directly
2. Does its own cross-source fan-out
3. Does its own cross-validation scoring
4. Uses the same 0-100 score scale and 94 threshold
5. Calibrates weights against a benchmark library

Honest target: **90–95%** auto-match accuracy (vs Plex's claimed 98%,
which is a cloud advantage we can't fully replicate).

---

## 5 · Public open-source signals to read

| Source | What it teaches us | URL |
|---|---|---|
| `plexinc/tmdb-example-provider` | The exact HTTP API contract; what a "good" match response looks like | https://github.com/plexinc/tmdb-example-provider |
| `Fribb/MyAnimeList.bundle` | Legacy agent scoring approach; how a third-party agent returns scored candidates | https://github.com/Fribb/MyAnimeList.bundle |
| `Audnexus` | Audiobook matching against Audible | https://audnex.us/ |
| `malvinarum/Plex-Media-Server-Custom-Metadata` | Cloudflare Workers reference impl of the new provider API for music/audiobook | https://github.com/malvinarum/Plex-Media-Server-Custom-Metadata |
| `Darklyter/Stash-Plex-Metadata-Agent` | FastAPI reference impl for adult content (Stash) | https://github.com/Darklyter/Stash-Plex-Metadata-Agent |
| `taxel/PlexTraktSync#2038` | Community discussion of "Metadata Agent" vs "Source" terminology | https://github.com/Taxel/PlexTraktSync/discussions/2038 |
| `pkkid/python-plexapi#498` | Python-plexapi PR adding intro/credit marker support — shows the runtime data model | https://github.com/pkkid/python-plexapi/pull/498 |

---

## 6 · Adjacent systems (NOT matching, but worth understanding)

These are separate Plex features that are sometimes confused with matching:

- **Gracenote music fingerprinting** (Plex Pass) — audio fingerprinting for
  unknown tracks, not metadata matching for known tracks. Out of scope.
- **Skip Intro / Skip Credits** (Plex Pass) — audio histogram analysis for
  chapter markers. Out of scope.
- **Plex Discover** — recommendation engine, uses watch history. Out of scope.
- **Plex Relay** (already reversed in `../Plex_Patch/plex_relay/`) — reverse
  SSH tunnel to Plex's relay host. Out of scope.

---

## 7 · Jellyfin's existing matching (what we're improving)

From [Jellyfin docs](https://jellyfin.org/docs/general/server/metadata):

Default providers:
- The Movie Database (TMDb) — default for movies
- The Open Movie Database API (OMDb) — English only
- Local .nfo files
- TheTVDB, fanart.tv, AniDB — official plugins

The [JellyWatch 2026 guide](https://jellywatch.app/blog/jellyfin-metadata-fix-tmdb-nfo-artwork-guide-2026) devotes most of its length to file-naming workarounds because Jellyfin's filename parser is brittle. Our parser needs to do better.

The [Jellyfin #13924 issue](https://github.com/jellyfin/jellyfin/issues/13924) shows a concrete Jellyfin failure: enabling TVDB first, then IMDB as a fallback, but IMDB still overrides TVDB's plot info. **No cross-source scoring** — just first-non-empty wins.

---

## 8 · What the MVP must demonstrate

The MVP will be a Python CLI that:

1. Scans a folder of movie files
2. Parses each filename
3. Queries TMDB
4. Scores candidates using a Plex-inspired algorithm
5. Outputs JSON: `{file, parsed_query, top_match, score, alternatives}`

Success criteria:
- **>98% auto-match accuracy** on a 50-item known library
- **Better than Jellyfin's default** on the same 50-item library (head-to-head)
- **<500ms per file** on a single thread (no premature optimization)
- **Zero network/disk in test suite** (Protocol-based seams)

---

## 9 · Sources

- Plex support: [Metadata Agents](https://support.plex.tv/articles/200241558-agents)
- Plex forums: [Custom Metadata Providers announcement](https://forums.plex.tv/t/announcement-custom-metadata-providers/934384) (Dec 2025)
- Plex blog: [Go ahead and Skip that Intro](https://www.plex.tv/blog/go-ahead-and-skip-that-intro/) (audio histogram disclosure)
- Plex support: [Skip TV Show Intros](https://support.plex.tv/articles/skip-content/)
- Plex support: [Migrating to Plex TV Series agent](https://support.plex.tv/articles/migrating-a-tv-library-to-use-the-new-plex-tv-series-agent-scanner/)
- plexinc/tmdb-example-provider: [GitHub](https://github.com/plexinc/tmdb-example-provider)
- Fribb/MyAnimeList.bundle: [GitHub](https://github.com/Fribb/MyAnimeList.bundle)
- Jellyfin docs: [Metadata](https://jellyfin.org/docs/general/server/metadata)
- Jellyfin issue #13924: [Cannot select metadata provider](https://github.com/jellyfin/jellyfin/issues/13924)
- HomeDock 2026: [Plex vs Jellyfin comparison](https://www.homedock.cloud/blog/self-hosting/plex-vs-jellyfin-2026) (98% vs 95% claim)
- Ambedo 2026: [How to Fix Plex & Jellyfin Metadata](https://www.bulkmetadataeditor.com/tools/fix-plex-metadata)
- JellyWatch 2026: [Fix Jellyfin Wrong Metadata](https://jellywatch.app/blog/jellyfin-metadata-fix-tmdb-nfo-artwork-guide-2026)
