# ARCHITECTURE.md — plex-jellyfin-matcher

> **Status:** Phase 2 design (architecture spec). Awaiting review before
> Phase 3 implementation begins.
>
> **Scope of this doc:** the data flow, component model, source API
> selection, scoring algorithm (concrete formula, weights, threshold),
> configuration, error model, test/benchmark plan, and Phase 3/4
> breakdown.
>
> **Prerequisites:** [RESEARCH.md](RESEARCH.md) for the public-info
> background and [BINARY-RE.md](BINARY-RE.md) for what we recovered
> from the binary. This doc builds on those.

---

## 1 · Goal recap

A Python library that takes a media filename (or parsed query) and
returns the best match from public metadata sources, using a
multi-source cross-validation algorithm that mirrors Plex's approach
(without the closed-source cloud advantage). The output is the same
`Match` shape that Plex's cloud returns (`MediaContainer` /
`Metadata`), so it can be served over the same HTTP contract that
Jellyfin plugin code already speaks (Plex Custom Metadata Provider
API).

**Honest target:** 90–95% auto-match accuracy on a 50-item real-world
benchmark, vs Jellyfin's ~90% default. We don't claim 98% because
that requires Plex's private ID graph.

---

## 2 · High-level architecture

```
                  ┌─────────────────────────────────────────────────────┐
                  │              MatchController                        │
                  │  (single composition root, CLI / library entry)     │
                  └─────────────────────────┬───────────────────────────┘
                                            │
        ┌───────────────────────────────────┼───────────────────────────────────┐
        │                                   │                                   │
        ▼                                   ▼                                   ▼
  ┌──────────────┐                 ┌──────────────────┐              ┌──────────────────┐
  │  QueryParser │                 │  SourceRegistry  │              │   Scorer         │
  │  (filenames, │                 │  (fan-out to     │              │   (cross-        │
  │  folders,    │                 │  TMDB, OMDb,     │              │   validation     │
  │  nfo, imdb   │                 │  TVDB, MBz)      │              │   + threshold)   │
  │  hints)      │                 │                  │              │                  │
  └──────┬───────┘                 └────────┬─────────┘              └────────┬─────────┘
         │                                  │                                  │
         │   ParsedQuery                    │   list[Candidate]                │   Match
         │                                  │                                  │
         └──────────────────────────────────┴──────────────────────────────────┘
```

Data flow:

```
1. User / Jellyfin plugin provides a media file path or a query dict
2. QueryParser → ParsedQuery (title, year, season, episode, imdb_id?, etc.)
3. SourceRegistry fans out to all configured Source implementations in parallel
4. Each Source returns list[Candidate] (or SourceError → degrade gracefully)
5. Scorer:
   a. Dedup candidates by external_id (imdb > tmdb > tvdb > rt)
   b. For each unique candidate, score against the ParsedQuery
   c. Apply cross-source confirmation bonus
   d. Sort desc by score
   e. Apply threshold: top score >= 0.94 → auto-match; else "needs user pick"
6. Controller returns a Match (winner + alternatives) or NoMatch
7. Result is rendered as either a Python object (CLI), JSON (HTTP), or
   Plex MediaContainer (Jellyfin plugin)
```

---

## 3 · Component model (concrete Python classes)

The package is `plex_matcher`, mirrors `plex_relay` layout, stdlib-only
by default with `httpx` as an optional dep for HTTP sources.

### 3.1 `plex_matcher.parser` — query extraction

```python
class QueryParser(Protocol):
    def parse(self, file_path: str | Path, hints: Hints = Hints()) -> ParsedQuery: ...

class FilenameParser:        # primary; handles scene-release names
    # Examples: "The.Dark.Knight.2008.1080p.BluRay.x264-GROUP.mkv"
    #           "Adventure Time S05E12 - Something.mkv"
    #           "[YIFY] The Dark Knight (2008) [1080p].mkv"

class NfoParser:             # reads .nfo for explicit imdb_id / title
    # e.g. <movie><title>...</title><id>tt0468569</id></movie>

class HintsParser:           # merges multiple sources of hints
    # priority: nfo > filename > folder > user-provided
```

### 3.2 `plex_matcher.sources` — metadata sources

```python
class Source(Protocol):
    name: str
    def search(self, query: ParsedQuery, *, limit: int = 10) -> list[Candidate]: ...
    def lookup(self, external_id: ExternalId) -> Candidate | None: ...

class TMDB(Source):           # themoviedb.org; movies + TV; free API key
class OMDb(Source):           # omdbapi.com; IMDb/RT/Metacritic ratings
class TVDB(Source):           # thetvdb.com; TV-focused; v4 API, free tier
class MusicBrainz(Source):    # musicbrainz.org; music; free, no key needed
```

All sources implement the `Source` protocol. The `SourceRegistry` is
configured with a list of sources; missing or down sources are skipped
gracefully (the scorer just gets fewer candidates).

### 3.3 `plex_matcher.scoring` — the algorithm

```python
class Scorer(Protocol):
    def score(self, query: ParsedQuery, candidate: Candidate) -> Score: ...

class WeightedScorer:        # the default; linear combination of field signals
    # See §6 for the full algorithm spec.

class FieldScorer(Protocol):  # one per field
    def title_similarity(self, a: str, b: str) -> float: ...       # 0..1
    def year_match(self, a: int | None, b: int | None) -> float: ...  # 0..1
    def runtime_match(self, a: int | None, b: int | None) -> float: ...
    def collection_match(self, a: str | None, b: str | None) -> float: ...
    def cast_overlap(self, a: tuple[str, ...], b: tuple[str, ...]) -> float: ...
```

### 3.4 `plex_matcher.controller` — composition root

```python
class MatchController:
    def __init__(
        self,
        *,
        parser: QueryParser,
        sources: Sequence[Source],
        scorer: Scorer,
        threshold: float = 0.94,
    ): ...
    def match(self, file_path: str | Path, hints: Hints = Hints()) -> MatchResult: ...
    def search(self, query: ParsedQuery) -> MatchResult: ...  # for manual / no file

    @classmethod
    def from_config(cls, config: Config) -> MatchController: ...
```

### 3.5 `plex_matcher.models` — value objects

Already defined in skeleton (`src/plex_matcher/models.py`):

```python
@dataclass(frozen=True)
class ParsedQuery:
    media_type: MediaType          # MOVIE | SHOW | SEASON | EPISODE
    title: str
    year: int | None
    season: int | None
    episode: int | None
    imdb_id: str | None            # tt0468569
    raw_filename: str | None       # for debugging

@dataclass(frozen=True)
class Candidate:
    source: str                    # "tmdb", "omdb", "tvdb", "musicbrainz"
    source_id: str                 # provider-specific ID
    title: str
    year: int | None
    runtime_minutes: int | None
    genres: tuple[str, ...]
    cast: tuple[str, ...]
    collection: str | None
    external_ids: dict[ExternalIdKind, str]   # {"imdb": "tt0468569", "tmdb": 155}

@dataclass(frozen=True)
class Score:
    total: float                   # 0..1
    field_signals: dict[str, float]
    cross_source_confirmations: int

@dataclass(frozen=True)
class Match:
    query: ParsedQuery
    winner: Candidate
    winner_score: Score
    alternatives: tuple[tuple[Candidate, Score], ...]

@dataclass(frozen=True)
class NoMatch:
    query: ParsedQuery
    ranked_alternatives: tuple[tuple[Candidate, Score], ...]
    reason: str                    # "best score 0.62 < threshold 0.94"
```

### 3.6 `plex_matcher.cli` — entry point

```python
# plex-matcher match "movies/The.Dark.Knight.2008.mkv"
# plex-matcher match --json "movies/The.Dark.Knight.2008.mkv"
# plex-matcher serve --port 8765      # Phase 4
```

---

## 4 · Source API selection (concrete)

| Source | Why included | Free tier | API key required | What it gives us |
|---|---|---|---|---|
| **TMDB** | Best movie metadata, strong TV, free | 40 req / 10s | Yes (free signup) | title, year, runtime, genres, cast, collection, imdb_id, poster |
| **OMDb** | IMDb / RT / Metacritic ratings, single endpoint | 1000 req/day | Yes (free signup) | title, year, runtime, imdb_id, imdb_rating, rt_rating, metacritic |
| **TVDB** | Best TV metadata, v4 API | 5000 req/month (free) | Yes (free signup) | title, year, seasons, episodes, runtime, cast |
| **MusicBrainz** | Music metadata, no key needed for low volume | generous (1 req/s) | No (recommended: set User-Agent) | artist, album, track, year, MBID |

**Out of scope for MVP** (consider for Phase 5):
- **Rotten Tomatoes direct** — paid API, no free tier; OMDb already gives us RT ratings
- **AniDB** — niche (anime); add as optional plugin source
- **Fandom / Wikipedia** — unstructured, no API; scrape-only
- **Plex's cloud** — closed-source; would need a Plex account; not portable

**Source fail policy:** if a source times out or returns 5xx, log it and
continue. The remaining sources still produce candidates. The match
just has slightly less cross-source confirmation.

---

## 5 · The cross-source fan-out pattern

```python
# pseudo-code for the SourceRegistry.search method

def search(self, query: ParsedQuery) -> list[Candidate]:
    candidates: list[Candidate] = []
    futures: list[concurrent.futures.Future] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(self.sources)) as ex:
        for source in self.sources:
            if not self._source_applicable(source, query):
                continue
            futures.append(ex.submit(self._safe_search, source, query))

        for fut in concurrent.futures.as_completed(futures, timeout=10.0):
            try:
                candidates.extend(fut.result())
            except SourceError as e:
                log.warning(f"source {e.source} failed: {e}")
            except concurrent.futures.TimeoutError:
                log.warning("source timed out")

    return candidates
```

Sources applicable to a query:
- TMDB: always
- OMDb: always (has imdb_id lookup via `?i=tt0468569`)
- TVDB: only for SHOW/SEASON/EPISODE
- MusicBrainz: only for ALBUM/ARTIST (future)

---

## 6 · Scoring algorithm (the core spec)

This is the meat. The full algorithm with all field-level signal
definitions, the cross-source bonus, and the threshold logic.

### 6.1 Field-level signals (each 0..1)

| Signal | Definition | Weight | Notes |
|---|---|---|---|
| `title_sim` | Composite of 4 sub-signals | **0.40** | The most important signal |
| `year_match` | Discrete match: 1.0 if exact, 0.5 if ±1, 0.0 if >1 | 0.20 | Allows for release-year ambiguity |
| `runtime_match` | 1.0 if within 5min, 0.5 if within 15min, 0.0 if off | 0.10 | Ignored if either side is None |
| `collection_match` | 1.0 if both belong to same franchise, else 0.0 | 0.15 | Key for sequels ("Spider-Man 2" vs "Spider-Man 3") |
| `cast_overlap` | Jaccard index of normalized cast sets | 0.10 | Skipped if either is empty |
| `external_id_bonus` | 0.5 if any external ID matches query hints, scaled by ID kind weight | 0.05 | "imdb" 1.0, "tmdb" 0.8, "tvdb" 0.6 |

Sum of weights: 1.00. Total score is the weighted sum.

### 6.2 Title similarity (composite of 4 sub-signals)

```python
def title_similarity(a: str, b: str) -> float:
    a_norm = _normalize_title(a)   # lowercase, strip punctuation, remove "the"
    b_norm = _normalize_title(b)

    # Sub-signal 1: normalized Levenshtein ratio (40%)
    lev = Levenshtein.ratio(a_norm, b_norm)

    # Sub-signal 2: token-set ratio (30%) — handles "The X" vs "X, The"
    #   and "X: Subtitle" vs "X"
    tset = _token_set_ratio(a_norm, b_norm)

    # Sub-signal 3: substring containment (20%) — handles truncated titles
    cont = _substring_containment(a_norm, b_norm)

    # Sub-signal 4: Soundex/Metaphone match (10%) — handles typos
    phon = 1.0 if _soundex_match(a_norm, b_norm) else 0.0

    return 0.40 * lev + 0.30 * tset + 0.20 * cont + 0.10 * phon
```

`_normalize_title` rules:
- Lowercase
- Strip diacritics (café → cafe)
- Remove punctuation
- Remove "the", "a", "an" as leading words
- Collapse whitespace
- Strip year if present ("The Dark Knight (2008)" → "the dark knight")
- Strip scene tags ("[YIFY]", "1080p", "BluRay", "x264", "GROUP")

### 6.3 Cross-source confirmation bonus

When the same candidate is returned by multiple sources, boost its score.
This is the key to Plex's accuracy — consensus = right.

```python
def cross_source_bonus(candidate: Candidate, all_candidates: list[Candidate]) -> int:
    """Count how many other sources returned the same candidate (matched by external_id)."""
    matches = 0
    for other in all_candidates:
        if other is candidate:
            continue
        if _same_entity(candidate, other):
            matches += 1
    return matches

# Apply bonus: +0.03 per extra confirmation, capped at +0.10
# (so 3+ confirmations = max bonus)
bonus = min(cross_source_bonus(c, all) * 0.03, 0.10)
final_score = min(weighted_sum + bonus, 1.0)
```

`_same_entity` rules (in order):
1. If both have `imdb_id` and they match → same
2. Else if both have `tmdb_id` and they match → same
3. Else if both have `tvdb_id` and they match → same
4. Else NOT same (don't trust title-only matches; they could be different cuts)

### 6.4 Threshold logic

Mirror Plex's 94/100 threshold (per [BINARY-RE.md §4](BINARY-RE.md#4--the-94-threshold--what-we-learned)):

```python
STRONG_MATCH_THRESHOLD = 0.94      # auto-accept
WEAK_MATCH_THRESHOLD = 0.70        # return as alternative
# < 0.70 → don't return, just log

def threshold(score: float) -> MatchKind:
    if score >= STRONG_MATCH_THRESHOLD:
        return MatchKind.AUTO_MATCH
    if score >= WEAK_MATCH_THRESHOLD:
        return MatchKind.NEEDS_USER_PICK  # return as alternative
    return MatchKind.NO_MATCH
```

The result type:

```python
@dataclass(frozen=True)
class MatchResult:
    query: ParsedQuery
    kind: MatchKind                    # AUTO_MATCH | NEEDS_USER_PICK | NO_MATCH
    winner: Candidate | None
    winner_score: Score | None
    alternatives: tuple[tuple[Candidate, Score], ...]   # top 5, regardless of threshold
    threshold: float = 0.94
    reason: str | None = None          # for NEEDS_USER_PICK / NO_MATCH
```

### 6.5 The full scoring formula in one place

```python
def score(query: ParsedQuery, candidate: Candidate, all_candidates: list[Candidate]) -> Score:
    signals: dict[str, float] = {}

    signals["title_sim"]     = title_similarity(query.title, candidate.title)
    signals["year_match"]    = year_match(query.year, candidate.year)
    signals["runtime_match"] = runtime_match(query.runtime_minutes, candidate.runtime_minutes)
    signals["collection_match"] = collection_match(None, candidate.collection)  # query has none
    signals["cast_overlap"]  = cast_overlap(query.cast, candidate.cast)
    signals["external_id_bonus"] = external_id_bonus(query, candidate)

    weights = {
        "title_sim": 0.40,
        "year_match": 0.20,
        "runtime_match": 0.10,
        "collection_match": 0.15,
        "cast_overlap": 0.10,
        "external_id_bonus": 0.05,
    }

    total = sum(signals[k] * weights[k] for k in weights)

    # Cross-source confirmation bonus
    bonus = min(cross_source_bonus(candidate, all_candidates) * 0.03, 0.10)
    total = min(total + bonus, 1.0)

    return Score(
        total=total,
        field_signals=signals,
        cross_source_confirmations=cross_source_bonus(candidate, all_candidates),
    )
```

---

## 7 · Configuration

`Config` is a frozen dataclass with sane defaults; loaded from a TOML
file in user data dir or passed programmatically.

```python
@dataclass(frozen=True)
class Config:
    # Sources
    tmdb_api_key: str | None = None
    omdb_api_key: str | None = None
    tvdb_api_key: str | None = None
    tvdb_pin: str | None = None              # TVDB v4 needs API key + pin
    musicbrainz_contact: str = "plex-jellyfin-matcher@example.com"  # required by MBz ToS

    # Scoring weights (overridable for tuning)
    weights: dict[str, float] = field(default_factory=lambda: DEFAULT_WEIGHTS)

    # Thresholds
    strong_match_threshold: float = 0.94
    weak_match_threshold: float = 0.70

    # Behavior
    source_timeout_seconds: float = 5.0
    max_candidates_per_source: int = 10
    max_alternatives_returned: int = 5

    @classmethod
    def from_toml(cls, path: Path) -> Config: ...
    @classmethod
    def from_env(cls) -> Config: ...          # reads TMDB_API_KEY, OMDB_API_KEY, etc.
```

A user with no API keys configured gets a clear error: `"matching
requires at least one source; set TMDB_API_KEY or OMDB_API_KEY in
env or config.toml"`.

---

## 8 · Error model

Single rooted hierarchy (matches `plex_relay` style):

```python
class MatchError(Exception):                   # base
    """Root of all plex_matcher errors."""

class ConfigError(MatchError):                 # bad / missing config
    """Configuration is invalid or missing required keys."""

class ParseError(MatchError):                  # filename parser failure
    """Filename or query could not be parsed."""
    def __init__(self, file_path: str, reason: str): ...

class SourceError(MatchError):                 # one source failed
    """A single source failed; the match may still succeed with other sources."""
    def __init__(self, source: str, reason: str, transient: bool = True): ...

class ScoreError(MatchError):                  # scoring failed
    """Scoring algorithm could not produce a result."""

class AllSourcesDownError(MatchError):         # all sources failed
    """Every configured source failed; the match cannot proceed."""
```

A `SourceError` is **transient** and gracefully degraded. An
`AllSourcesDownError` is hard — the match is impossible.

---

## 9 · Test / benchmark plan

### 9.1 Unit tests (no network, no disk)

- `tests/test_scoring.py` — pure-Python; tests each field-level scorer
  in isolation
- `tests/test_parser.py` — fixtures with 50+ real-world filenames
  (scene releases, unicode, edge cases)
- `tests/test_models.py` — frozen dataclass invariants, validation
- `tests/test_controller.py` — uses `FakeSource` protocol impl, tests
  fan-out, dedup, threshold

### 9.2 Source contract tests (uses `vcr.py` cassettes)

- `tests/sources/test_tmdb.py` — recorded HTTP exchanges; tests against
  cassettes, never hits the live API
- `tests/sources/test_omdb.py` — same
- `tests/sources/test_tvdb.py` — same
- `tests/sources/test_musicbrainz.py` — same

### 9.3 Integration / benchmark (against a real test library)

- `examples/benchmark/` — 50-item hand-curated test library with
  ground-truth matches
- `examples/benchmark/run_benchmark.py` — runs the matcher against
  every file, reports auto-match rate, weak-match rate, no-match rate
- Success criterion: **>90% auto-match**, **>5% weak-match** (acceptable
  alternatives), **<5% no-match** (incorrect)
- Compare head-to-head with Jellyfin's default on the same library

### 9.4 What we won't test (out of scope)

- Live accuracy across millions of files (Plex has this; we don't need it)
- Edge cases of every scene-release naming convention (we cover the top 50)
- Performance under load (single-thread is the contract; 500ms/file is
  the bar)

---

## 10 · Phase 3 (MVP) breakdown

Ordered by dependency. Each is a deliverable that can be reviewed
independently.

| # | Deliverable | Effort | Verifies |
|---|---|---|---|
| 3.1 | `models.py` finalization (already mostly done in skeleton) | 0.5 day | `python -c "from plex_matcher.models import Match"` |
| 3.2 | `errors.py` finalization + tests | 0.5 day | pytest passes |
| 3.3 | `parser/filename.py` with `parse-release-name` style regex chain | 1 day | 50-fixture test passes |
| 3.4 | `sources/base.py` Source protocol + `FakeSource` for tests | 0.5 day | protocol check |
| 3.5 | `sources/tmdb.py` with httpx client + VCR cassettes | 1 day | cassettes pass |
| 3.6 | `sources/omdb.py` similar | 0.5 day | cassettes pass |
| 3.7 | `scoring/field_scorers.py` (title_sim, year_match, etc.) | 1 day | unit tests pass |
| 3.8 | `scoring/weighted.py` the formula | 0.5 day | unit tests pass |
| 3.9 | `controller.py` composition root | 0.5 day | end-to-end smoke test |
| 3.10 | `cli.py` argparse entry point | 0.5 day | `plex-matcher match file.mkv` works |
| 3.11 | `examples/benchmark/` 50-item library + runner | 1 day | benchmark reports >90% auto-match |
| 3.12 | `config.py` + TOML loading | 0.5 day | config from TOML works |
| 3.13 | README updates with usage examples | 0.5 day | clear instructions |

**Total Phase 3 estimate:** ~8–10 days of focused work. Matches the
AGENTS.md "2-3 weeks" estimate (with buffer for iteration).

### 10.1 What's in scope for MVP

- Movies + TV (not music; MusicBrainz is a stretch goal)
- TMDB + OMDb (the two main movie sources)
- Filename parser for English scene releases
- CLI: `plex-matcher match <file>` and `plex-matcher match <folder>`
- Benchmark on a 50-item test library

### 10.2 What's out of scope for MVP (Phase 5+)

- TVDB integration (TMDB is good enough for TV MVP)
- MusicBrainz / music
- AniDB
- Fuzzy title matching in non-Latin scripts (CJK, Cyrillic, Arabic)
- Hash-based candidate pre-filtering (speed optimization)
- User-configurable weights UI

---

## 11 · Phase 4 (Jellyfin integration) breakdown

Once MVP is done, the Jellyfin integration is two pieces:

1. **HTTP service in Python** — exposes the same Plex Custom Metadata
   Provider API contract. Same `/library/metadata/matches` endpoint,
   same JSON shape. ~1 day.

2. **Thin C# Jellyfin plugin** — 6–12 files, ~500 lines. Calls the
   HTTP service, returns Metadata to Jellyfin. ~2–3 days. Mirrors the
   structure of `plexinc/tmdb-example-provider` but in C#/.NET.

The HTTP service uses `uvicorn` (optional dep) and the same Python
codebase. The C# plugin is in a sibling directory, e.g.
`plex-jellyfin-matcher-jellyfin-plugin/`.

---

## 12 · Open questions (to resolve in Phase 2 review)

1. **Default weights** — are 0.40/0.20/0.10/0.15/0.10/0.05 the right
   starting point? We won't know without a benchmark. Phase 3 will
   calibrate.
2. **Threshold 94** — is this the right number for us, or should it be
   90/95? Plex uses 94 for EPG. Movie/Series might be different.
3. **Music in MVP?** — TBD based on time. MusicBrainz is free, so
   cost is low. But the schema is different and adds complexity.
4. **Cache layer** — should the controller cache results by
   `(file_path, mtime)` to avoid re-scoring? Probably yes, but
   trivial to add later.
5. **Async vs threaded fan-out** — `asyncio` + `httpx.AsyncClient`
   is more modern than `concurrent.futures.ThreadPoolExecutor` +
   `requests`. But `asyncio` adds complexity for a stdlib-only ethos.
   Decision: start with threads + `urllib.request`, migrate to
   `asyncio` if perf demands.

---

## 13 · Definition of "done" for the project

The project is **done** when:

- [ ] All Phase 3 deliverables in §10.1 are merged
- [ ] Benchmark reports **>90% auto-match** on the 50-item library
- [ ] Benchmark head-to-head with Jellyfin default shows **measurable
      improvement** (e.g. 93% vs 88% on the same library)
- [ ] `ruff check` + `mypy --strict` pass clean
- [ ] `pytest` passes with no network/disk access (Protocol-based seams
      verified)
- [ ] README has clear setup + usage instructions
- [ ] AGPL-3.0-or-later LICENSE in place
- [ ] **Honest accuracy claim in README** — we say 90–95%, not 98%

Stretch goals (Phase 5):
- [ ] TVDB + MusicBrainz + AniDB integrations
- [ ] Jellyfin C# plugin (Phase 4)
- [ ] Web UI for tuning weights
- [ ] Multi-language filename parser

---

## 14 · File-by-file plan for Phase 3

```
plex-jellyfin-matcher/
├── AGENTS.md                                (update: pivot history)
├── README.md                                (update: honest accuracy claim)
├── pyproject.toml                           (already done; add httpx optional)
├── LICENSE                                  (AGPL-3.0-or-later)
├── docs/
│   ├── RESEARCH.md                          (done)
│   ├── RE-PLAYBOOK.md                       (done; archive?)
│   ├── BINARY-RE.md                         (done)
│   ├── ARCHITECTURE.md                      (this file; pending review)
│   └── BENCHMARK.md                         (Phase 3, after benchmark runs)
├── src/plex_matcher/
│   ├── __init__.py                          (exports MatchController, etc.)
│   ├── errors.py                            (4-error hierarchy; finalize)
│   ├── models.py                            (frozen dataclasses; finalize)
│   ├── config.py                            (NEW: Config + from_toml + from_env)
│   ├── parser/
│   │   ├── __init__.py
│   │   ├── filename.py                      (NEW: FilenameParser)
│   │   ├── nfo.py                           (NEW: NfoParser, Phase 3 stretch)
│   │   └── hints.py                         (NEW: HintsParser)
│   ├── sources/
│   │   ├── __init__.py
│   │   ├── base.py                          (NEW: Source protocol, FakeSource)
│   │   ├── tmdb.py                          (NEW: TMDB client)
│   │   ├── omdb.py                          (NEW: OMDb client)
│   │   ├── tvdb.py                          (Phase 5)
│   │   └── musicbrainz.py                   (Phase 5)
│   ├── scoring/
│   │   ├── __init__.py
│   │   ├── fields.py                        (NEW: title_sim, year_match, etc.)
│   │   ├── normalize.py                     (NEW: title normalization helpers)
│   │   └── weighted.py                      (NEW: WeightedScorer)
│   ├── controller.py                        (NEW: MatchController)
│   └── cli.py                               (NEW: argparse entry)
├── tests/
│   ├── conftest.py                          (NEW: fixtures, FakeSource, VCR config)
│   ├── test_models.py
│   ├── test_errors.py
│   ├── test_parser_filename.py
│   ├── test_scoring_fields.py
│   ├── test_scoring_weighted.py
│   ├── test_controller.py
│   └── sources/
│       ├── test_tmdb.py                     (with VCR cassettes)
│       └── test_omdb.py                     (with VCR cassettes)
├── examples/
│   ├── benchmark/                           (NEW: 50-item test library)
│   │   ├── library/
│   │   ├── ground_truth.json
│   │   └── run_benchmark.py
│   └── usage_example.py
└── .github/
    └── workflows/
        └── ci.yml                           (NEW: pytest + ruff + mypy on push)
```

The skeleton already has the directory structure; Phase 3 is filling
in the empty files.

---

## 15 · What we explicitly are NOT building (and why)

- **Not building a Plex server clone.** Plex's full stack is huge; we
  just want the matching algorithm's external contract.
- **Not building a metadata scraper.** We use official APIs (TMDB,
  OMDb, TVDB, MusicBrainz) — these are well-documented, free, and
  support the use case.
- **Not building a UI.** CLI only for MVP. Web UI in Phase 5.
- **Not building a Plex-cloud reverse-engineered shim.** That would
  require a Plex account for every user and break if Plex changes the
  cloud. Out of scope.

---

## 16 · What I'm asking the user to confirm

Before I start Phase 3 implementation:

1. **Source selection** — TMDB + OMDb as the MVP primary sources.
   MusicBrainz + TVDB in Phase 5. RT via OMDb. **Confirm?**
2. **Default weights** — 0.40 title / 0.20 year / 0.15 collection /
   0.10 runtime / 0.10 cast / 0.05 external_id. Placeholders to be
   calibrated. **Confirm or adjust?**
3. **Thresholds** — strong 0.94, weak 0.70. **Confirm?**
4. **Cross-source bonus** — +0.03 per confirmation, capped at +0.10.
   **Confirm?**
5. **Title similarity composite** — Levenshtein (40%) + token-set (30%)
   + substring (20%) + soundex (10%). **Confirm?**
6. **No music in MVP** — Movies + TV only for Phase 3. **Confirm?**

If any of these are wrong, easy to change before code lands. If all
good, I can start Phase 3.
