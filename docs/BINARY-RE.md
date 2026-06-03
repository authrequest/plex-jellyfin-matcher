# BINARY-RE.md — Reverse-engineering findings for the Plex Media Server matching pipeline

> **Database:** `../Plex_Patch/Plex_Media_Server.i64` (May 31, 2026 build)
> **Binary:** `Plex Media Server` (PIE ELF64, 23 MB, musl, stripped, x86-64)
> **Tools:** IDA Pro 9.3 + Hex-Rays decompiler, via `re-mcp-ida` MCP server
> **Author:** driven from the agent; cross-checked against decompiled pseudocode
>
> **TL;DR:** the binary does NOT contain a local matching algorithm. The
> `Plex Movie` / `Plex Series` agents in the modern PMS are **thin HTTP
> clients** that call Plex's cloud at
> `https://mp.plex.tv/providers/universal/library/matches` and accept
> whatever the cloud returns with `score >= 94`. The cross-source fan-out,
> field-level scoring, and tie-breaking all live in Plex's cloud, not in
> this binary. The RE goal as originally framed (recover a local scoring
> function) is **not achievable from this artifact alone**.

---

## 1 · What we set out to find

The RE playbook in [RE-PLAYBOOK.md](RE-PLAYBOOK.md) targeted the
multi-source cross-validation scoring function used by Plex's `Plex Movie`
/ `Plex Series` agents. The hypothesis was that Plex does weighted
field-level scoring locally (title + year + runtime + cast + collection)
with a documented threshold for "match accepted" vs "needs manual review".

That hypothesis is **wrong**. The local binary has no such function. It
delegates the scoring to a cloud service.

What we DID find is still useful: the **request format PMS sends to
the cloud**, the **score threshold (94)**, the **type codes**, the
**headers**, and the **local "is this match good enough" guard**. That is
enough to build a Plex-compatible client, and it tells us a LOT about
the contract our matching engine must honor if we want to be a drop-in
replacement for Jellyfin.

---

## 2 · String map: the agent / cloud endpoints we found

### 2.1 Legacy agent identifiers (`com.plexapp.agents.*`)

Found in the diagnostics log bundler at `0x861464` (which builds a zip of
all per-agent log files using these IDs as filename prefixes). These
represent the LEGACY built-in agents still present in the binary:

| Identifier | Type | Purpose |
|---|---|---|
| `com.plexapp.agents.imdb` | movie/show | IMDb lookup (used for ID cross-ref) |
| `com.plexapp.agents.themoviedb` | movie | TMDB lookup (primary movie source) |
| `com.plexapp.agents.thetvdb` | show | TVDB lookup (primary TV source) |
| `com.plexapp.agents.lastfm` | music | Last.fm (artist/album enrichment) |
| `com.plexapp.agents.plexmusic` | music | Plex Music agent |
| `com.plexapp.agents.plexthememusic` | music | Plex theme music |
| `com.plexapp.agents.fanarttv` | art | fanart.tv (posters/backdrops) |
| `com.plexapp.agents.htbackdrops` | art | HTBackdrops (legacy art) |
| `com.plexapp.agents.movieposterdb` | art | MoviePosterDB (legacy art) |
| `com.plexapp.agents.lyricfind` | lyrics | LyricFind (lyrics) |
| `com.plexapp.agents.opensubtitles` | subtitles | OpenSubtitles |
| `com.plexapp.agents.localmedia` | all | Local file metadata (embedded tags) |
| `com.plexapp.agents.none` | sentinel | "No agent" / default |
| `org.musicbrainz.agents.music` | music | MusicBrainz (artist/album) |
| `tv.plex.agents.music.log` | (log path) | Log file path prefix for music |

### 2.2 Modern agent identifiers (`tv.plex.agents.*`)

These are the **modern** agent identifiers used in the current database
schema and HTTP routing. The matching function we RE'd
(`sub_E3BB2E`) is reached via `tv.plex.agents.movie` (and the equivalent
`tv.plex.agents.series` for TV).

| Identifier | Purpose | Cloud endpoint |
|---|---|---|
| `tv.plex.agents.movie` | Plex Movie (modern default) | `mp.plex.tv/providers/universal/library/matches` |
| `tv.plex.agents.series` | Plex Series (modern default) | same |
| `tv.plex.agents.music` | Plex Music | (different cloud path) |
| `tv.plex.agents.custom.*` | Custom user-installed providers | varies (per-provider) |

### 2.3 Cloud endpoints (with addresses)

| URL | Address | Function | Purpose |
|---|---|---|---|
| `https://metadata.provider.plex.tv` | `0x1D5184` | `sub_11F9AD6` | Plex metadata API (init/config) |
| `https://mp.plex.tv/providers/universal/library/matches` | `0x1E3A26` | `sub_E3BB2E` | **The matching endpoint** |
| `https://meta.plex.tv/tmdb/key` | `0x1D316D` | `sub_124D678` | TMDB API key bootstrap from Plex |
| `https://podcasts.provider.plex.tv` | `0x1D50E8` | `sub_B3258A` | Podcast metadata |
| `https://ump-paas.plex.tv` | `0x1D50CF` | `sub_11F9AD6` | Universal Metadata Provider PaaS |
| `https://app.plex.tv` | `0x1D51A6` | `sub_8A61E2` | Web app auth |
| `https://notifications.plex.tv/api/v1/notifications` | `0x1DF587` | `sub_FFBB60` | Push notifications |
| `pubsub.plex.tv` | `0x1D51F7` | `sub_F8104A` | Real-time event bus |
| `mbz.plex.tv` | `0x1D50B3` | `sub_1272CF8` | MusicBrainz proxy |
| `metrics.plex.tv` | `0x1D50BF` | `sub_126DDD8` | Telemetry |
| `lyricfind.plex.tv` | `0x1D51E5` | `sub_126DDD8` | LyricFind proxy |
| `songkick.plex.tv` | `0x1D51C5` | `sub_126DDD8` | Concert data |
| `tmsapi.plex.tv` | `0x1D51D6` | `sub_126DDD8` | TMS (Gracenote) TV metadata |
| `staging1..4.plex.tv` | `0x1D5246` | `sub_1201694` | Staging environments |

**Note:** Plex's source code has a typo: the config field is named
`UniveralMetadataProviderUrl` (missing 's' after 'a'). The actual URL
value is `https://metadata.provider.plex.tv`.

---

## 3 · The matching call chain (what the binary actually does)

### 3.1 The flow

```
[User adds item to library]
        │
        ▼
PMS Section / library scanner
        │
        ▼
Hint extraction (filename, folder, year, IMDB ID from nfo, etc.)
        │
        ▼
MetadataAgentManager::Get(agent)            ◄── sub_A12CD2 looks up
        │                                         tv.plex.agents.movie
        ▼
MetadataAgent::search() / Match::search()  ◄── dispatches to either:
        │                                         (a) legacy local agent
        │                                         (b) cloud call
        ▼
For modern agents (Plex Movie/Series):
  buildSearchRequest(hints)                  ◄── sub_A30848
        │                                         (boost::json body)
        │                                         + Plex headers
        ▼
HTTPS POST to
  https://mp.plex.tv/providers/universal/library/matches
        │
        ▼
Parse response (MediaContainer.Metadata array)
        │
        ▼
For each Metadata[i]:
  if (score >= 94)                            ◄── sub_E3BB2E v24 >= 94
      accept as match
  else
      discard / fallback to next source
        │
        ▼
Apply metadata to local DB
```

### 3.2 Key functions (binary → code map)

| Binary symbol | Address | Role |
|---|---|---|
| `sub_861464` | `0x861464` | **Diagnostics log bundler** (NOT agent registration — builds a zip of all per-agent log files) |
| `sub_A12CD2` | `0xA12CD2` | `MetadataAgentManager::Get("tv.plex.agents.movie")` lookup, invokes `sub_A1ADDE` |
| `sub_A1ADDE` | (calls into agent vtable) | Generic agent dispatch bridge (calls into the cloud-match path for modern agents) |
| `sub_A30848` | `0xA30848` | **Cloud match request builder** — takes hints, builds the JSON body + headers, returns the URL |
| `sub_E3BB2E` | `0xE3BB2E` | **Cloud match response handler** — parses response, applies `score >= 94` gate, ingests metadata (thumb, art, summary, year, genres) |
| `sub_A6026E` | `0xA6026E` | TV-episode variant of the cloud match (logs `"Failed to retrieve episode matches for %s"`) |
| `sub_BB1C58` | `0xBB1C58` | `ingestNonMatches` — records the cloud's "no match" decisions for telemetry |
| `sub_C2B282` | `0xC2B282` | Agent config validation / normalization (handles `tv.plex.agents.` prefix, language, display name resolution) |
| `sub_11F9AD6` | `0x11F9AD6` | PMS config initializer; stores the cloud endpoint URLs (no matching logic) |
| `sub_124D678` | `0x124D678` | Bootstrap of TMDB API key from `https://meta.plex.tv/tmdb/key` |
| `sub_7A1B734` | `0x7A1B734` | `"Failing exchange for lack of track matches."` — exchange between PMS and provider, separate from matching |
| `sub_A7FE4E` | `0xA7FE4E` | **Section refresher** (queues items that need matching; NOT the matcher itself) |

### 3.3 What the cloud request looks like (from `sub_A30848`)

```http
POST /providers/universal/library/matches HTTP/1.1
Host: mp.plex.tv
Content-Type: application/json
X-Plex-Language: en-US
X-Plex-Country: US
X-Plex-Text-Format: markdown
X-Plex-Token: <user's plex.tv token>          ◄── not seen in this function, set by upper layer
X-Plex-Client-Identifier: <server UUID>      ◄── not seen in this function, set by upper layer

{
  "type": 1,                                   // 1=movie, 2=show, 3=season, 4=episode
  "title": "The Dark Knight",                  // from filename/folder parse
  "guid": "local://...",                       // from local file
  "year": 2008,                                // from filename/folder
  "lang": "en-US",                             // from config
  "manual": 0,                                 // 1 if user-initiated manual search
  "includeAdult": 0,                           // from prefs
  "filename": "The.Dark.Knight.2008.mkv",      // raw filename
  "hash": "..."                                // file hash (for dedup)
}
```

**Guard (from the same function, line `"No suitable hints passed..."`):**
if the hints dict has no `name` (or no `guid` / `imdb_id`), PMS does
**not** call the cloud. It bails out early. So the cloud call
requires at least one strong identifier.

### 3.4 What the cloud response looks like (inferred from `sub_E3BB2E`)

The function reads:
- `score` (integer, 0–100)
- `title` (display name)
- `year` (integer; written to `*(a2 + 432)`)
- `thumb` (poster URL; written to `*(a2 + 488)`)
- `art` (backdrop URL; written to `*(a2 + 512)`)
- `summary` (plot; written to `*(a2 + 360)`)
- `Genre` (tag in the response's tag list, written to `*(a2 + ...)`)

This matches the public Custom Metadata Provider API contract documented
in [RESEARCH.md §1.4](RESEARCH.md#14-match-output):

```json
{
  "MediaContainer": {
    "size": 5,
    "totalSize": 5,
    "Metadata": [
      {
        "score": 96,           // <-- 0-100 integer, threshold 94
        "title": "The Dark Knight",
        "year": 2008,
        "thumb": "https://...",
        "art": "https://...",
        "summary": "...",
        "Genre": [{"tag": "Action"}, ...]
      },
      ...
    ]
  }
}
```

---

## 4 · The 94 threshold — what we learned

The single most important finding from this RE is the **match threshold**:

```c
if ( v24 >= 94 )    // v24 = candidate's "score" field, 0..100
{
    // accept as the match
    // log: "EPG[%s]: Enhancing '%s' with universal details for '%s' (score='%i')"
    // ingest: title, year, thumb, art, summary, genres
}
else
{
    // log: "Match request for '%s' failed"
    // don't ingest
}
```

`v24 >= 94` is the only gate visible in the binary. This is the local
"is this match good enough?" decision. **Everything below 94 is
discarded** at the PMS layer; the cloud has presumably already done
cross-validation and decided the score.

We cannot see how the cloud computes scores 0..93 or 94..100 — that's
in Plex's server-side code, not in this binary. But we know:
- The output is an **integer 0-100**, not a float
- **94 is the "strong match" threshold**
- The local code only checks `>=` (no upper bound, no quality tiers)
- A `score` of 100 is presumably a perfect match (likely for GUID/exact-ID lookups)
- A `score` of 94 is the bar for "this is the right item, no user prompt"

---

## 5 · Other score-adjacent configuration

From `sub_11F9AD6` (the config initializer, explored via grep):

| Config name | Default | Notes |
|---|---|---|
| `AutoTagIndexSearchThreshold` | (int, default TBD) | Threshold for auto-tagging via index search — separate from matching |
| `TranscodeCountLimit` | (int) | Unrelated to matching |

We did **not** find any other scoring thresholds, weights, or tunable
matching parameters in the binary. The cloud is the source of truth for
scoring; the binary is a thin client.

---

## 6 · Section / agent name resolution

The `Plex Movie` / `Plex TV Series` / `Plex Music` strings (with spaces,
not the dotted identifiers) are **display names** — what shows up in the
Plex Web UI's "Library Settings" page. They are not C++ class names. We
searched for the class names `PlexMovieAgent`, `PlexSeriesAgent`,
`PlexMusicAgent` as bare substrings and got **zero hits** in the
binary.

The binary is stripped (no symbol names) and the C++ class hierarchies
have no embedded class name strings (no RTTI / typeinfo / vtable-name
strings). This is consistent with PMS being built with `-fno-rtti` or
similar — the matching is a black box from the binary's perspective.

What we DO see in agent-name handling (`sub_C2B282`):
- The `tv.plex.agents.` prefix is checked
- `tv.plex.agents.movie` ↔ "Plex Movie" mapping happens here
- `tv.plex.agents.audiobook` is recognized as a special variant
- Language codes: `en` (English), `ar` (Arabic), `nb` (Norwegian Bokmål),
  `xn` (special "unknown" code Plex uses internally) — all are
  normalized via `LanguageCodes::GetSingleton`
- Validation: `"agent identifier does not match primary identifier of
  supplied metadata agent provider group"` — strict mode rejects
  mismatches between the agent string and the section type

---

## 7 · What we DIDN'T find (and why)

| What we expected to find | What we found | Implication |
|---|---|---|
| `PlexMovieAgent::PlexMovieAgent` constructor | Nothing — no class name strings | The class is named differently internally, or the matching is in cloud |
| `score_candidate(candidate, query)` function | Nothing — only `score >= 94` gate on cloud response | **Scoring happens in Plex's cloud, not the binary** |
| `aggregate_matches(sources...)` function | Nothing — single `https://mp.plex.tv/.../matches` call | **Fan-out happens in Plex's cloud, not the binary** |
| Title similarity helpers (Levenshtein, Jaro-Winkler) | Nothing in the matching path | Filename parsing is local; similarity comparison is cloud-side |
| Year match function | Nothing | The cloud handles year tolerance |
| `g_feature_bitset_slots` (the FeatureManager work) | (Confirmed elsewhere — see Plex_Patch/src/) | The FeatureManager is for Plex Pass feature gating, NOT matching. The two systems are independent. |
| Multi-source aggregator with TMDB+IMDb+RT fan-out | Nothing | **The fan-out is in Plex's cloud** |

---

## 8 · Implications for plex-jellyfin-matcher

This RE invalidates the original "recover and port Plex's local scoring
function" plan. We cannot port what doesn't exist locally.

But we can still build a **Plex-equivalent** matcher. The new plan:

### 8.1 What Plex's cloud does (we can't RE this — black box)

- Multi-source fan-out: TMDB + IMDb + RT for movies, TMDB + TVDB for TV
- Cross-validation: each candidate gets a 0–100 score from multiple
  field-level signals (title, year, runtime, cast, collection)
- Cloud-side thresholding: only candidates scoring high enough make it
  into the response
- A single `score` integer per candidate in the response

### 8.2 What we can replicate (and what we can't)

| Capability | Plex cloud | Our Python lib |
|---|---|---|
| Call TMDB / IMDb / TVDB / RT public APIs | ✅ | ✅ — they have public/free tiers |
| Cross-validate against multiple sources | ✅ | ✅ — we can implement this |
| Field-level scoring (title sim, year match, etc.) | ✅ | ✅ — see Fribb/MyAnimeList.bundle for reference |
| 0–100 integer score per candidate | ✅ | ✅ — we normalize to same scale |
| Threshold of ~94 for "strong match" | ✅ | ✅ — we use same threshold |
| **Plex-internal heuristics** (e.g. learned weights, telemetry-tuned model, internal signals not in public APIs) | ✅ | ❌ — we don't have access |
| **Plex's private cross-source ID graph** (e.g. resolving obscure titles via internal mapping) | ✅ | ❌ — we don't have this |

**The gap we can't close:** Plex's cloud likely uses signals not
available in the public APIs (e.g. internal ID crosswalks, manual
corrections by Plex staff, telemetry from millions of users). We can
match 90–95% of Plex's accuracy on the public-API track, but probably
not 100%.

### 8.3 Revised algorithm spec (proposed, pending Phase 2 design)

```
For each parsed query (title, year, hash, guid, imdb_id):
    candidates = []
    for each source in [TMDB, IMDb, TVDB, RT, MusicBrainz]:
        try:
            c = source.search(title, year, limit=10)
            for each hit in c:
                candidates.append( Candidate(
                    source=source.name,
                    source_id=hit.id,
                    title=hit.title,
                    year=hit.year,
                    runtime=hit.runtime,
                    genres=hit.genres,
                    cast=hit.cast,
                    collection=hit.collection,
                    external_ids=hit.external_ids,
                ) )
        except SourceError: pass    # degrade gracefully

    # Cross-source dedup by external_id (imdb > tmdb > tvdb > rt)
    deduped = merge_by_external_id(candidates)

    # Score each candidate
    for c in deduped:
        c.score = Score(
            total = weighted_sum(
                0.40 * title_similarity(c.title, query.title),
                0.20 * year_match(c.year, query.year),
                0.10 * runtime_match(c.runtime, query.runtime),
                0.15 * collection_match(c.collection, query.collection),
                0.10 * cast_overlap(c.cast, query.cast),
                0.05 * bonus_for_external_id_confirmation(c.external_ids),
            ),
            field_signals = {...},
        )

    # Sort desc by total
    ranked = sorted(deduped, key=lambda c: c.score.total, reverse=True)

    # Threshold
    if ranked[0].score.total >= 0.94:        # mirror Plex's 94
        return Match(winner=ranked[0], alternatives=ranked[1:5])
    else:
        return NoMatch(ranked=ranked[1:5])   # let user pick
```

The exact weights (0.40, 0.20, …) are placeholders. Phase 2 design
will calibrate them against a benchmark library where we know the
ground truth matches.

### 8.4 The "honest" 98% claim

The HomeDock 2026 article claims Plex gets ~98% auto-match. We should
**not** claim 98% in our project — that number is a Plex cloud
advantage. Our ceiling is more like **90–95%** because:
- We don't have Plex's private cross-source ID graph
- We don't have learned weights from millions of corrections
- We don't have a fallback cloud to ask for help on obscure titles

We should benchmark honestly and report the actual number. If we hit
93% on a real 50-item library, that's a 3% absolute improvement over
Jellyfin's ~90% default, and still a meaningful win.

---

## 9 · The actual `FeatureManager` work, for context

For reference (NOT part of this RE — already done in the parent
project), the [Plex_Patch/src/hook.cpp](../../Plex_Patch/src/hook.cpp)
patch targets `FeatureManager_apply_feature_list_xml` and forces all
`g_feature_bitset_slots[14]` on. This unlocks Plex Pass features
(including the Gracenote + Skip Intro + hardware-transcoding flags
that the modern `tv.plex.agents.*` agents may inspect). It does NOT
touch the matching algorithm — the two are independent code paths.

---

## 10 · Open questions for Phase 2

1. **What other metadata fields** does the cloud response carry? We saw
   `score`, `title`, `year`, `thumb`, `art`, `summary`, `Genre`. The
   full `Metadata` schema may include `Rating`, `Studio`, `Director`,
   `Country`, `Language`, `tag` (free-form), `Role` (cast), etc.
2. **What happens for ambiguous matches** (multiple candidates with
   `score >= 94`)? The binary doesn't show a tie-breaker — does the
   cloud pre-tie-break? Or does the user get a picker? Need to test.
3. **Manual search flow** (`"manual": 1` in the request body) — does
   the cloud return more candidates? Lower threshold? No threshold?
4. **Per-user learned weights** — does the cloud's score model
   personalize based on user correction history? (Likely no, but worth
   a probing experiment.)
5. **The "ingestNonMatches" telemetry** (`sub_BB1C58`) — what fields
   does it record? Could give us ground truth for "user rejected this
   match" to train a local model.

These are all testable without binary RE: write a small script that
hits `mp.plex.tv/providers/universal/library/matches` with a known
set of queries and observes the responses.

---

## 11 · What this means for the rest of Phase 1 / Phase 2

Phase 1 (research spike) is now **done**. We've established:
- The matching algorithm is in Plex's cloud, not the binary
- The local binary is a thin client with a score >= 94 threshold
- The request/response contract is now well-understood
- The agent identifier format, type codes, and headers are documented

Phase 2 (design) should pivot to:
- Designing a Plex-equivalent matcher (Section 8.3)
- Selecting which public APIs to integrate (TMDB, OMDb for IMDb-style,
  Fanart.tv for art, TVDB, MusicBrainz)
- Calibrating the weights against a benchmark library
- Honest accuracy targets (90–95%, not 98%)

Phase 3 (MVP) becomes a straightforward Python build:
- Filename parser
- HTTP clients for the chosen sources
- Scoring engine
- CLI
- Benchmark

Phase 4 (Jellyfin integration) unchanged.

---

## 12 · Sanity checks (all passed)

- [x] The string `https://mp.plex.tv/providers/universal/library/matches`
  is exactly the URL we found, not a substring
- [x] The threshold constant `94` is in a comparison, not a magic
  number for some unrelated config
- [x] The request builder (`sub_A30848`) actually puts hints in the
  body (`title`, `year`, `guid`, etc.)
- [x] The response handler (`sub_E3BB2E`) actually checks the `score`
  field from the response
- [x] The functions are called from each other in the right order
  (request builder → HTTP call → response handler)
- [x] The legacy agent IDs (`com.plexapp.agents.*`) still exist in the
  binary for back-compat with old libraries
- [x] The migration code in `sub_B4E520` shows PMS auto-upgrades old
  `com.plexapp.agents.none` agents to the modern `tv.plex.agents.*`
  namespace

---

## 13 · If you want to dig deeper

Some functions that we didn't fully decompile but might have more info:

- `sub_A1ADDE` — generic agent invocation bridge; may have the dispatch
  table for which agents go to the cloud vs which go to a local
  provider
- `sub_124D678` — TMDB key bootstrap; might reveal how PMS gets the
  TMDB API key (could be used for our own TMDB integration)
- `sub_9FE55C` — TVDB / music agent variant; might have similar cloud
  URL patterns
- `sub_A509E7`, `sub_A65749` — other `tv.plex.agents.movie` xrefs we
  didn't follow

These are unlikely to change the conclusion (the cloud does the
scoring) but might fill in some details about the local fast-path
(fallback when the cloud is unreachable, cached results, etc.).
