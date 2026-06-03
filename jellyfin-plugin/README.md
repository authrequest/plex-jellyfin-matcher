# Plex Matcher — Jellyfin Plugin

A Jellyfin metadata provider that calls the
[`plex-jellyfin-matcher`](../) Python service to get Plex-grade
matches for movies, shows, and episodes.

## What this plugin does

```
┌────────────┐    HTTP    ┌────────────────────┐    HTTP    ┌────────┐
│  Jellyfin  │ ─────────► │ PlexMatcherProvider │ ─────────► │ TMDB   │
│  (scan)    │            │  (this C# plugin)   │            │ OMDb   │
└────────────┘            └────────────────────┘            └────────┘
                                  ▲
                                  │ GET /library/metadata/matches
                                  │
                          ┌───────────────┐
                          │ Python service │  ← runs on same host
                          │ (Phase 4)      │
                          └───────────────┘
```

This plugin is intentionally thin. The actual matching, scoring,
and source fan-out happens in the Python service. The plugin just
adapts Jellyfin's metadata refresh hook to the service's HTTP
contract.

## Prerequisites

1. **Python service running.** Install and start
   `plex-jellyfin-matcher` (see [docs/SERVICE.md](../docs/SERVICE.md))
   and verify it answers `GET /health` on the configured URL.

2. **Jellyfin 10.11.10 or later.** This plugin targets the
   current Jellyfin stable (May 2026), which is built on
   .NET 9.0. The metadata provider API
   (`IRemoteMetadataProvider<TItemType, TItemInfo>`) used here
   is stable since 10.9 but the project doesn't ship
   backwards-compat shims.

3. **(Optional) API keys for the upstream metadata sources.** If
   you want the service to call TMDB/OMDb directly, set the
   `PLEX_MATCHER_TMDB_API_KEY` and `PLEX_MATCHER_OMDB_API_KEY`
   environment variables (or pass `--tmdb-api-key` / `--omdb-api-key`
   to `python -m plex_matcher.service_main`).

## Build

The project targets .NET 9.0 (matching Jellyfin 10.11's runtime).
Build from the plugin directory:

```bash
cd jellyfin-plugin/PlexJellyfinMatcher
dotnet build -c Release
```

The output DLL and `meta.json` will be in
`bin/Release/net9.0/`.

## Install

### Option A: Manual install

1. Stop Jellyfin.
2. Copy the contents of `bin/Release/net9.0/` (the DLL plus
   `meta.json`) into Jellyfin's plugins directory:
   - Linux: `/var/lib/jellyfin/plugins/PlexMatcher/`
   - Docker: typically `/config/plugins/PlexMatcher/` (mount
     this from your container)
   - Windows: `%AppData%\Jellyfin\plugins\PlexMatcher\`
3. Restart Jellyfin.
4. Open the Jellyfin admin dashboard → **Plugins**. The plugin
   should appear as "Plex Matcher" with a **Settings** link.

### Option B: Build a `.zip` for the Jellyfin plugin repo

```bash
cd jellyfin-plugin/PlexJellyfinMatcher/bin/Release/net9.0
zip -r ../../../../PlexMatcher_0.2.0.zip .
```

Then in Jellyfin: **Dashboard → Plugins → Catalog → ➕** and
paste the path or URL to the zip. (This is the format Jellyfin
expects for a third-party manifest.)

## Configure

After install, in **Dashboard → Plugins → Plex Matcher → Settings**:

- **Service URL**: base URL of the Python service. Default
  `http://127.0.0.1:8765`. Change if the service runs on a
  different host.
- **Timeout seconds**: HTTP timeout for a single match call.
  Default `30`.
- **Run on library scan**: if enabled, the plugin will run for
  every library scan (off by default to keep large libraries
  fast).
- **Verbose logging**: logs every match attempt to the Jellyfin
  log. Useful for tuning; noisy in production.

## Verify

After install, run a library refresh on a single item. In the
Jellyfin log you should see something like:

```
[Plex Matcher] plex-matcher returned 1 candidate for "The Dark Knight" (2008)
```

If the service is unreachable, you'll see:

```
[WRN] plex-matcher HTTP request failed: Connection refused
```

Check that the service is running (`curl http://127.0.0.1:8765/health`)
and that the `ServiceUrl` in the plugin settings matches.

## How matching works

The plugin sends a request like:

```json
{
  "type": 1,
  "title": "The Dark Knight",
  "year": 2008,
  "filename": "The.Dark.Knight.2008.1080p.BluRay.x264-YIFY.mkv"
}
```

The service parses the filename, fans out to TMDB + OMDb,
scores candidates, and returns the best match. The plugin
applies the response (title, year, overview, genres, people)
to the Jellyfin item. The wire contract is the same as
[Plex's Custom Metadata Provider API][plex-provider-doc]
so any service that speaks it can be plugged in here.

[plex-provider-doc]: https://github.com/plexinc/tmdb-example-provider

## Limitations

This is a Phase 4 scaffold. Out of scope:

- **Image fetching.** The plugin applies metadata but doesn't
  fetch posters/backdrops. The Python service doesn't return
  image URLs yet. Planned for a later phase.
- **Episode-level matching.** TV episode matching is
  a stub: it sends the episode title without season/episode
  numbers. The service's parser handles episode filenames
  (`S01E03`) but the plugin doesn't yet pass the parsed
  season/episode separately.
- **Tuners / Music.** Only movies, shows, and episodes are
  wired. Music is Phase 5.

## License

AGPL-3.0-or-later. See [LICENSE](../LICENSE).
