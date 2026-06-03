# Jellyfin Plugin

The Jellyfin plugin is the runtime consumer of the
[`plex-jellyfin-matcher`](../) Python service. This document
covers the plugin's design, the wire contract with the
service, and the conventions it follows.

## Why a separate plugin?

Jellyfin plugins are C# assemblies loaded into the Jellyfin
server process. They cannot call arbitrary Python code — the
two runtimes are isolated. The plugin therefore has two
options for using the Python matching engine:

1. **Embed the engine.** Re-implement the matching in C#.
   - Cost: ~5,000+ lines of C# to replicate `parser`,
     `scoring`, `sources/*`. The scoring thresholds and
     source adapters would drift from the Python reference.
2. **Call it over HTTP.** Make the plugin a thin transport
   adapter.
   - Cost: ~500 lines of C# (this plugin).
   - The Python service is the single source of truth for
     matching behavior. Tune the algorithm in one place.

This plugin picks option 2.

## Structure

```
jellyfin-plugin/
├── README.md                     # user-facing install + config
└── PlexJellyfinMatcher/          # the .NET project
    ├── Jellyfin.Plugin.PlexMatcher.csproj
    ├── meta.json                 # Jellyfin plugin manifest
    ├── Plugin.cs                 # entry point (IPlugin)
    ├── PlexMatcherApiClient.cs   # HTTP client + wire types
    ├── PlexMatcherProvider.cs    # the actual provider
    └── Configuration/
        └── PluginConfiguration.cs  # user settings
```

| File                       | Lines | Role                                              |
|----------------------------|------:|---------------------------------------------------|
| `Plugin.cs`                |   ~50 | Manifest hook. Jellyfin discovers the plugin via reflection. |
| `PluginConfiguration.cs`   |   ~50 | User settings (URL, timeout, verbosity).          |
| `PlexMatcherApiClient.cs`  |  ~150 | HTTP client. Source-generated JSON for fast startup. |
| `PlexMatcherProvider.cs`   |  ~200 | The actual `IRemoteMetadataProvider` for movies, shows, episodes. |
| `.csproj` + `meta.json`    |   ~50 | Build target (.NET 9) and Jellyfin manifest.      |

Total: ~500 lines of C#.

## Wire contract with the Python service

The plugin speaks Plex's Custom Metadata Provider API
verbatim. This is a deliberate choice: it lets the same
Python service back any Plex-compatible client, and it makes
the plugin interchangeable with Plex's own tmdb-example
provider.

### Request

```json
POST /library/metadata/matches
{
  "type": 1,                 // 1=movie, 2=show, 3=season, 4=episode
  "title": "The Dark Knight",
  "year": 2008,
  "filename": "The.Dark.Knight.2008.1080p.BluRay.x264.mkv",
  "lang": "en-US",
  "guid": null,
  "manual": false,
  "includeAdult": false,
  "hash": null
}
```

For **episode** lookups (``type=4``) the plugin also sends
the season number, episode number, and per-episode title.
``title`` is the **show** name (from ``EpisodeInfo.SeriesName``),
and ``episodeTitle`` is the per-episode name (from
``EpisodeInfo.Name``):

```json
POST /library/metadata/matches
{
  "type": 4,
  "title": "Bob's Burgers",           # show name
  "year": 2011,
  "season": 5,
  "episode": 1,
  "episodeTitle": "Work Hard or Die Trying, Girl",
  "filename": "Bob's.Burgers.S05E01.mkv"
}
```

The plugin populates `title` from the Jellyfin item's
`Name` (or `SeriesName` for episodes), `year` from
`ProductionYear`, `season` from `ParentIndexNumber`,
`episode` from `IndexNumber`, `episodeTitle` from `Name`,
and `filename` from the on-disk path. The Python service
is responsible for parsing the filename (it already does
for `/match` and `/match-folder`).

### Response

**Movie / show response:**
```json
{
  "MediaContainer": {
    "size": 1,
    "Metadata": [{
      "title": "The Dark Knight",
      "year": 2008,
      "guid": "tv.plex.agents.movie://tmdb/155",
      "score": 95,
      "source": "tmdb",
      "sourceId": "155",
      "duration": 9120000,
      "summary": "Batman raises the stakes in his war on crime...",
      "Genre":    [{"tag": "Action"}, {"tag": "Crime"}],
      "Role":     [{"tag": "Christian Bale"}],
      "Director": [{"tag": "Christopher Nolan"}],
      "Collection": [{"tag": "The Dark Knight Trilogy"}]
    }]
  }
}
```

**Episode response:**

The service matches at the **show** level (no episode-level
candidates from TMDB/OMDb). The parsed season/episode/title
from the request are echoed back in the metadata entry:

```json
{
  "MediaContainer": {
    "size": 1,
    "Metadata": [{
      "title": "Bob's Burgers",
      "year": 2011,
      "guid": "tv.plex.agents.series://tmdb/42281",
      "score": 96,
      "source": "tmdb",
      "sourceId": "42281",
      "season": 5,
      "episode": 1,
      "episodeTitle": "Work Hard or Die Trying, Girl",
      "Guid": [{"id": "tv.plex.agents.tmdb://42281"}]
    }]
  }
}
```

The plugin extracts the first `Metadata` element (if any)
and applies it to the Jellyfin item. The fields that the
plugin currently maps:

| Wire field       | Jellyfin field                          |
|------------------|-----------------------------------------|
| `title`          | `BaseItem.Name` (episode: ``info.Name`` preserved) |
| `year`           | `BaseItem.ProductionYear`               |
| `summary`        | `BaseItem.Overview`                     |
| `duration` (ms)  | `BaseItem.RunTimeTicks` (100ns units)   |
| `guid`           | `BaseItem.ProviderIds["PlexMatcher"]`   |
| `Genre[].tag`    | `BaseItem.Genres`                       |
| `Director[].tag` | `BaseItem.People` (type `Director`)     |
| `Role[].tag`     | `BaseItem.People` (type `Actor`)        |
| `season`         | (informational — match is at show level) |
| `episode`        | (informational — match is at show level) |
| `episodeTitle`   | (informational — match is at show level) |
| `Collection[].tag` | (not yet mapped; Phase 5)            |

Fields deliberately not mapped yet (Phase 5+):

- **Image URLs** (`thumb`, `art`, `poster`): the Python
  service doesn't return image URLs in Phase 4. Image
  fetching is independent of metadata matching and is
  usually handled by Jellyfin's image fetchers talking
  to TMDB/OpenMovieDB directly. We could add this once
  the service exposes image URLs.
- **Studio / Network / Status / Airs**: TV series has
  fields the current service doesn't return.
- **Children** (seasons/episodes of a series): not yet
  supported.

## Why `IRemoteMetadataProvider` × 3?

Jellyfin's metadata API is per-item-type. A provider that
matches movies must implement
`IRemoteMetadataProvider<Movie, MovieInfo>`; one that
matches TV shows must implement
`IRemoteMetadataProvider<Series, SeriesInfo>`. There's no
common base class that covers both, so we declare the
plugin as implementing all three interfaces (movie, show,
episode) and provide the same logic for each.

This is the same pattern used by Jellyfin's built-in
`TmdbClient` and `AniDbImageProvider`.

## Error handling

The plugin treats every failure as "no metadata
available" and lets Jellyfin fall back to the next
provider in the chain. Concretely:

- **Service unreachable** (`HttpRequestException`):
  the plugin logs a warning and returns an empty
  `MetadataResult`. Jellyfin will try the next agent.
- **Service timeout**: same.
- **Service returns 5xx**: same.
- **Service returns malformed JSON**: same.
- **Service returns empty `MediaContainer`**: same.

There is **no retry inside the plugin**. The service is
expected to be healthy; if it isn't, the user should see
the warning and fix the service.

## Why stdlib `http.server` on the Python side

The Python service uses `ThreadingHTTPServer` from the
standard library. Alternatives considered:

| Option         | Why rejected                                                |
|----------------|-------------------------------------------------------------|
| FastAPI + uvicorn | Extra runtime deps; an HTTP daemon that does JSON I/O doesn't need an ASGI framework. |
| aiohttp        | Async is nice but the matching work is CPU-bound (Levenshtein, soundex) and the service is already I/O bound at the source level. |
| Flask          | Extra dep, not in stdlib.                                   |
| **stdlib `http.server`** | Chosen. Zero new deps. One thread per request is fine for the load profile. |

If load grows (100+ concurrent scans), the right fix is
to run multiple service instances behind a reverse
proxy, not to add a framework.

## Versioning

- **Jellyfin 10.11.10** (May 2026) is the current target.
  The package targets **.NET 9.0** to match Jellyfin's runtime.
- Older Jellyfin versions (10.9, 10.10) used a slightly
  different metadata API surface. The plugin does not ship
  compat shims for them; users on 10.9 or earlier should
  either upgrade Jellyfin or stay on plugin v0.1.0.
- A future plugin v0.3.0 will track Jellyfin 10.12 / .NET 10
  when those become the current stable releases.

## Phase 5 plans

- **Episode-level result matching (TVDB).** The TVDB source
  now enriches episode queries by fetching the per-episode
  title from ``/series/{id}/extended``. When the query has
  ``season`` + ``episode``, the candidate's ``episode_title``
  is compared with the parsed filename title as a scoring
  signal. This pushes episode accuracy from show-level toward
  episode-level.
- **TVDB cross-validation.** With TMDB + TVDB both
  configured, the scoring engine gets two independent TV
  sources. The cross-source bonus (+0.03 per confirmation,
  capped at +0.10) makes matches more reliable when both
  sources agree.
- **MusicBrainz source.** A MusicBrainz source client ships
  in-tree. It adds ``ARTIST``/``ALBUM``/``TRACK`` media types
  and searches the MusicBrainz API. Music filename parsing
  (converting raw filenames into structured artist/album
  queries) is not yet implemented — users need to construct
  queries programmatically or through the HTTP service's
  ``/match`` endpoint.
- **Image URL passthrough.** When the service starts
  returning image URLs, map them to Jellyfin's image
  refresh hooks.
- **Caching.** The plugin could cache responses by
  `title+year+filename-hash` to avoid re-hitting the
  service for items the user re-scans. The Python service
  doesn't cache yet, so this is plugin-side.

## See also

- [`jellyfin-plugin/README.md`](../jellyfin-plugin/README.md) —
  build + install instructions for end users.
- [`docs/SERVICE.md`](SERVICE.md) — the Python service this
  plugin talks to.
- [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) §11 —
  Phase 4 design (the HTTP service + thin C# plugin).
- [Plex Custom Metadata Provider API](https://github.com/plexinc/tmdb-example-provider) —
  the upstream wire contract this plugin emulates.
