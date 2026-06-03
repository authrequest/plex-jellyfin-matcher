# RE-PLAYBOOK.md — how to find the scoring function in the Plex binary

> **Purpose:** concrete steps for the user to run in their existing IDA Pro
> database (`../Plex_Patch/Plex_Media_Server.i64`, May 31, 2026). Goal: extract
> the cross-validation scoring function used by Plex's `Plex Movie` / `Plex
> Series` agents.
>
> **Why the user (not me):** the IDA MCP worker can't spawn in this
> environment, but the user has direct IDA Pro access and the existing
> database. This playbook tells them exactly what to look for so the deep RE
> is fast and focused.

---

## 0 · Setup

- Open `../Plex_Patch/Plex_Media_Server.i64` in IDA Pro 9.x (or whatever
  version produced the database).
- Make sure you have the **Strings** window and **Function List** window open.
- Have the [binary-analysis-patterns skill](https://github.com/ohmyopencode/binary-analysis-patterns)
  in mind for assembly-pattern recognition.

The binary is the `Plex Media Server` PIE executable (23 MB, musl). Symbols
are stripped. The user's existing RE work in the `.i64` database has already
mapped `FeatureManager_apply_feature_list_xml` and the feature bitset — we
need to map new territory.

---

## 1 · Phase A: locate the agent entry points

### 1.1 String searches (in IDA's Strings window, ASCII + UTF-16)

Search for these strings; each will xref into an agent entry point:

```
"com.plexapp.agents.themoviedb"
"com.plexapp.agents.imdb"
"com.plexapp.agents.rottentomatoes"
"com.plexapp.agents.tmdb"
"com.plexapp.agents.thetvdb"
"com.plexapp.agents.lastfm"
"com.plexapp.agents.musicbrainz"
"com.plexapp.agents.gracenote"
"com.plexapp.agents.anidb"
"com.plexapp.agents.opensubtitles"
"com.plexapp.agents.plexmovie"
"com.plexapp.agents.plexseries"
"com.plexapp.agents.plexmusic"
"com.plexapp.agents.personalmedia"
"com.plexapp.agents.none"
```

The first one to xref will be a **registration function** that registers all
the built-in agents with the Agent framework. From there, follow xrefs to
the per-agent initializers.

### 1.2 What to record

For each agent, find the class constructor / `init` function and record:
- **Address:** `0x________`
- **Name you'll give it:** `PlexMovieAgent::PlexMovieAgent` (or similar)
- **What xrefs it:** scanner call sites, configuration loading

Use IDA's **Edit → Functions → Rename** (or `N` shortcut) to name them so
they show up in the function list.

### 1.3 Expected outcome

After Phase A you should have ~10-15 named functions corresponding to the
built-in agents. They live in a cluster — note the address range.

---

## 2 · Phase B: locate the matcher / scoring code

### 2.1 String searches (in the agent code)

Inside the `PlexMovieAgent` function (from Phase A), search for these strings:

```
"year"                       ; year field
"runtime"                    ; runtime field
"collection"                 ; collection membership
"popularity"                 ; TMDB popularity
"vote_average"               ; TMDB rating
"vote_count"                 ; TMDB vote count
"original_title"             ; original title
"alternative_titles"         ; alt titles
"release_date"               ; release date
"imdb_id"                    ; cross-source ID
"external_ids"               ; cross-source IDs container
"belongs_to_collection"      ; collection field
"genre"                      ; genre
"production_company"         ; production company
"spoken_language"            ; language
"origin_country"             ; country
"title"                      ; title field
"original_name"              ; for TV
"first_air_date"             ; TV first air date
"last_air_date"              ; TV last air date
"number_of_episodes"         ; TV
"number_of_seasons"          ; TV
"episode_run_time"           ; TV
"in_production"              ; TV
"created_by"                 ; TV
"networks"                   ; TV
"seasons"                    ; TV
```

These will xref into the **field comparison / scoring** code. The function
that reads 5+ of these in a tight cluster is likely the scorer.

### 2.2 What to look for

The scoring function will have a structure like:

```c
// pseudo-reconstructed
double score_candidate(Movie* candidate, ParsedQuery* query) {
    double title_score   = title_similarity(candidate->title, query->title);
    double year_score    = year_match(candidate->year, query->year);
    double runtime_score = runtime_match(candidate->runtime, query->runtime);
    double coll_score    = collection_match(candidate->collection, query->collection);
    double cast_score    = cast_overlap(candidate->cast, query->cast);
    ...
    return weighted_sum(title_score, year_score, runtime_score, coll_score, cast_score, ...);
}
```

In assembly, look for:
- A function with many **floating-point operations** (`mulsd`, `divsd`, `sqrtsd`)
- Calls to several string-comparison helpers (Levenshtein, Jaro-Winkler, etc.)
- A final `sqrtsd` or `cvtsd2si` near the return — suggests score is normalized to 0-1

### 2.3 What to record

- The scoring function address
- The list of sub-helpers it calls (each is a field-level comparator)
- The approximate weights if you can spot them (look for constants near the
  multiplications)

### 2.4 Expected outcome

After Phase B you should have:
- The main scoring function
- 5-10 sub-helpers (title similarity, year match, runtime match, etc.)
- A guess at the formula (e.g. `0.4 * title + 0.2 * year + 0.1 * runtime + 0.3 * collection`)

---

## 3 · Phase C: locate the multi-source aggregator

### 3.1 What to look for

A function that takes **N candidate sets** (one per source) and produces a
single ranked list. Look for:

- Loops that iterate over multiple input arrays
- Calls to a **merge** or **deduplicate** function (probably external IDs as keys)
- Calls to the scoring function from Phase B (multiple times, once per candidate)
- A **sort** call (likely `std::sort` from the demangled symbol stream)

### 3.2 What to record

- The aggregator function address
- The order it calls the sources in (which source is primary, which is fallback)
- The threshold for "match accepted" vs "let user pick" (look for a comparison
  against a constant near a branch)
- The dedup key (probably `imdb_id` or `tmdb_id`)

### 3.3 Expected outcome

After Phase C you should have:
- The aggregator function
- The source priority order
- The match threshold
- The dedup key

---

## 4 · Phase D: write up findings

Document everything in this file (or a new `docs/BINARY-RE.md`) with the same
format as the **plex_relay Binary → code map** table:

```markdown
### Binary → code map (Plex Movie agent)

| Binary symbol | Address | Code |
| --- | --- | --- |
| PlexMovieAgent::PlexMovieAgent | 0x?????? | ... |
| score_candidate (title similarity) | 0x?????? | ... |
| score_candidate (year match) | 0x?????? | ... |
| ... |
| aggregate_matches (multi-source) | 0x?????? | ... |
| match threshold | 0x?????? (constant) | 0.85 (best guess) |
```

Then update [RESEARCH.md §4.3 "What we DON'T know"](RESEARCH.md#43-what-we-dont-know-the-re-gaps)
with the answers you found.

---

## 5 · Sanity checks

Before declaring the RE done:

- [ ] The scoring function you found actually gets called from the agent (check
  the call graph, not just string xrefs)
- [ ] The aggregator is called from the agent's main `search` / `match` method
- [ ] The threshold constant you found is actually a comparison target (not
  some unrelated configuration value)
- [ ] The function signature matches what you'd expect (query in, candidates
  out, or query in, score out)

---

## 6 · If you get stuck

- The `FeatureManager_apply_feature_list_xml` RE work in `../Plex_Patch/src/`
  shows the level of rigor needed.
- `../Plex_Patch/plex_relay/` shows what a finished RE writeup looks like
  (architecture, code map, error model, security, performance).
- If a function is too optimized to read, try IDA's **decompiler view** (F5)
  for a C-like reconstruction. Always cross-check with the disassembly.
- For strings, use IDA's `Strings` window with both ASCII and UTF-16 checked.

---

## 7 · Hand-off to me

Once you have the RE writeup in `docs/BINARY-RE.md`, ping me and I'll:

1. **Design the algorithm spec** from your RE findings (Phase 2)
2. **Implement the Python matching engine** (Phase 3)
3. **Verify against a benchmark library** that we both contribute to
4. **Wire up the Jellyfin plugin** (Phase 4)

The RE is the hardest part; the implementation is mostly translating what
you find into clean, testable Python.
