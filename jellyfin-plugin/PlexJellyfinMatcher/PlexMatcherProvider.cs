// SPDX-License-Identifier: AGPL-3.0-or-later
//
// PlexMatcherProvider.cs — The actual metadata provider that
// Jellyfin invokes when refreshing a movie/show/episode.
//
// Flow:
//   1. Jellyfin creates a new PlexMatcherProvider for each item
//      it refreshes (constructors run per-request).
//   2. Jellyfin calls RefreshAsync(item, options, cancellationToken).
//   3. We build a PlexMatchRequest from the item's title, year,
//      and filename (the path the user dropped on disk).
//   4. We POST it to the service. The service fans out to TMDB,
//      OMDb, etc., scores candidates, and returns the winner.
//   5. We wrap the response in a Jellyfin MetadataResult and let
//      Jellyfin's other plugins (metadata refresh, image fetchers,
//      subtitle fetchers) take it from there.
//
// Why this is thin: the actual matching/scoring lives in the
// Python service. The plugin is just a transport adapter.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.PlexMatcher.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Entities.TV;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.PlexMatcher;

public sealed class PlexMatcherProvider : IRemoteMetadataProvider<Movie, MovieInfo>,
                                          IRemoteMetadataProvider<Series, SeriesInfo>,
                                          IRemoteMetadataProvider<Episode, EpisodeInfo>
{
    private readonly PlexMatcherApiClient _client;
    private readonly ILogger _logger;
    private readonly PluginConfiguration _config;

    public PlexMatcherProvider(
        PlexMatcherApiClient client,
        ILogger logger)
    {
        _client = client;
        _logger = logger;
        _config = Plugin.Instance!.Configuration;
    }

    // --- Movie --------------------------------------------------------

    public string Name => "Plex Matcher";

    public async Task<MetadataResult<Movie>> GetMetadata(
        MovieInfo info, CancellationToken cancellationToken)
    {
        var result = new MetadataResult<Movie>();

        var request = new PlexMatchRequest
        {
            Type = 1,                                  // 1 = movie (Plex convention)
            Title = info.Name,
            Year = info.Year,
            Filename = info.Path,
        };
        var response = await _client.MatchAsync(request, cancellationToken)
            .ConfigureAwait(false);
        var hit = response?.MediaContainer?.Metadata?.FirstOrDefault();
        if (hit is null)
        {
            if (_config.VerboseLogging)
            {
                _logger.LogInformation("plex-matcher: no match for {Title}", info.Name);
            }
            return result;
        }

        result.HasMetadata = true;
        result.Item = new Movie
        {
            Name = hit.Title ?? info.Name,
            Overview = hit.Summary,
            ProductionYear = hit.Year ?? info.Year,
            // Jellyfin's RunTimeTicks is in 100-ns units. Plex sends ms.
            RunTimeTicks = hit.Duration.HasValue
                ? TimeSpan.FromMilliseconds(hit.Duration.Value).Ticks
                : null,
        };
        if (!string.IsNullOrEmpty(hit.Guid))
        {
            result.Item.ProviderIds["PlexMatcher"] = hit.Guid;
        }
        ApplyGenres(result.Item, hit.Genres);
        ApplyPeople(result.Item, hit.Cast, hit.Directors);
        return result;
    }

    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(
        MovieInfo searchInfo, CancellationToken cancellationToken)
    {
        var request = new PlexMatchRequest
        {
            Type = 1,
            Title = searchInfo.Name,
            Year = searchInfo.Year,
            Filename = searchInfo.Path,
        };
        var response = await _client.MatchAsync(request, cancellationToken)
            .ConfigureAwait(false);
        var hits = response?.MediaContainer?.Metadata;
        if (hits is null)
        {
            return Array.Empty<RemoteSearchResult>();
        }
        return hits.Select(hit => new RemoteSearchResult
        {
            Name = hit.Title ?? searchInfo.Name,
            ProductionYear = hit.Year ?? searchInfo.Year,
            ProviderIds = string.IsNullOrEmpty(hit.Guid)
                ? new Dictionary<string, string>()
                : new Dictionary<string, string> { { "PlexMatcher", hit.Guid } },
            SearchProviderName = Name,
        });
    }

    // --- Series -------------------------------------------------------

    public async Task<MetadataResult<Series>> GetMetadata(
        SeriesInfo info, CancellationToken cancellationToken)
    {
        var result = new MetadataResult<Series>();

        var request = new PlexMatchRequest
        {
            Type = 2,                                  // 2 = show
            Title = info.Name,
            Year = info.Year,
            Filename = info.Path,
        };
        var response = await _client.MatchAsync(request, cancellationToken)
            .ConfigureAwait(false);
        var hit = response?.MediaContainer?.Metadata?.FirstOrDefault();
        if (hit is null)
        {
            return result;
        }

        result.HasMetadata = true;
        result.Item = new Series
        {
            Name = hit.Title ?? info.Name,
            Overview = hit.Summary,
            ProductionYear = hit.Year ?? info.Year,
        };
        if (!string.IsNullOrEmpty(hit.Guid))
        {
            result.Item.ProviderIds["PlexMatcher"] = hit.Guid;
        }
        ApplyGenres(result.Item, hit.Genres);
        return result;
    }

    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(
        SeriesInfo searchInfo, CancellationToken cancellationToken)
    {
        var request = new PlexMatchRequest
        {
            Type = 2,
            Title = searchInfo.Name,
            Year = searchInfo.Year,
            Filename = searchInfo.Path,
        };
        var response = await _client.MatchAsync(request, cancellationToken)
            .ConfigureAwait(false);
        var hits = response?.MediaContainer?.Metadata;
        if (hits is null)
        {
            return Array.Empty<RemoteSearchResult>();
        }
        return hits.Select(hit => new RemoteSearchResult
        {
            Name = hit.Title ?? searchInfo.Name,
            ProductionYear = hit.Year ?? searchInfo.Year,
            ProviderIds = string.IsNullOrEmpty(hit.Guid)
                ? new Dictionary<string, string>()
                : new Dictionary<string, string> { { "PlexMatcher", hit.Guid } },
            SearchProviderName = Name,
        });
    }

    // --- Episode ------------------------------------------------------

    public async Task<MetadataResult<Episode>> GetMetadata(
        EpisodeInfo info, CancellationToken cancellationToken)
    {
        // Episode matching: the service matches at the *show* level
        // (it has no episode-level candidates from TMDB/OMDb). We
        // send the series name as Title so the show is matched
        // correctly, plus the season/episode/title for the plugin's
        // own bookkeeping.
        var result = new MetadataResult<Episode>();

        // Prefer the explicit series name; fall back to the parent
        // series path stem (Jellyfin sometimes leaves SeriesName
        // empty when the library scan is mid-refresh).
        var showTitle = !string.IsNullOrEmpty(info.SeriesName)
            ? info.SeriesName
            : System.IO.Path.GetFileName(
                System.IO.Path.GetDirectoryName(info.Path) ?? string.Empty);

        var request = new PlexMatchRequest
        {
            Type = 4,                                  // 4 = episode
            Title = showTitle,
            Year = info.Year,
            Filename = info.Path,
            Season = info.ParentIndexNumber,
            Episode = info.IndexNumber,
            EpisodeTitle = info.Name,
        };
        var response = await _client.MatchAsync(request, cancellationToken)
            .ConfigureAwait(false);
        var hit = response?.MediaContainer?.Metadata?.FirstOrDefault();
        if (hit is null)
        {
            return result;
        }

        result.HasMetadata = true;
        result.Item = new Episode
        {
            // The service may not return an episode title (it
            // matches the show, not the episode). Prefer the
            // episode title from Jellyfin; fall back to whatever
            // the service returned.
            Name = info.Name,
            Overview = hit.Summary,
        };
        if (!string.IsNullOrEmpty(hit.Guid))
        {
            result.Item.ProviderIds["PlexMatcher"] = hit.Guid;
        }
        return result;
    }

    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(
        EpisodeInfo searchInfo, CancellationToken cancellationToken)
    {
        return Array.Empty<RemoteSearchResult>();
    }

    // --- Helpers ------------------------------------------------------

    private static void ApplyGenres(BaseItem item, List<PlexTag>? tags)
    {
        if (tags is null)
        {
            return;
        }
        foreach (var t in tags)
        {
            if (!string.IsNullOrEmpty(t.Tag))
            {
                item.AddGenre(t.Tag);
            }
        }
    }

    private static void ApplyPeople(BaseItem item, List<PlexTag>? cast, List<PlexTag>? directors)
    {
        if (directors is not null)
        {
            foreach (var d in directors)
            {
                if (!string.IsNullOrEmpty(d.Tag))
                {
                    item.AddPerson(new PersonInfo
                    {
                        Name = d.Tag,
                        Type = PersonType.Director,
                    });
                }
            }
        }
        if (cast is not null)
        {
            foreach (var c in cast)
            {
                if (!string.IsNullOrEmpty(c.Tag))
                {
                    item.AddPerson(new PersonInfo
                    {
                        Name = c.Tag,
                        Type = PersonType.Actor,
                    });
                }
            }
        }
    }
}
