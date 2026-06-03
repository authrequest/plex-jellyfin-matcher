// SPDX-License-Identifier: AGPL-3.0-or-later
//
// PlexMatcherApiClient.cs — HTTP client for the plex-matcher service.
//
// Thin wrapper around HttpClient. Translates Jellyfin's item info
// (filename, parsed title/year) into the Plex-shaped request body
// and converts the service's response back into a structure the
// provider can use.
//
// Wire contract (from the Python service, docs/SERVICE.md):
//
//   POST /library/metadata/matches
//   {
//       "type": 1,          // 1=movie, 2=show, 3=season, 4=episode
//       "title": "The Dark Knight",
//       "year": 2008,
//       "filename": "The.Dark.Knight.2008.1080p.BluRay.x264-YIFY.mkv",
//       // Episode-only fields:
//       "season": 1,
//       "episode": 5,
//       "episodeTitle": "The Episode Name"
//   }
//
//   → 200
//   {
//       "MediaContainer": {
//           "size": 1,
//           "Metadata": [{
//               "title": "The Dark Knight",
//               "year": 2008,
//               "guid": "tv.plex.agents.movie://tmdb/155",
//               "score": 95,
//               "source": "tmdb",
//               "sourceId": "155",
//               "duration": 9120000,         // ms
//               "summary": "...",
//               "Genre": [{"tag": "Action"}, ...],
//               "Role": [{"tag": "Christian Bale"}, ...],
//               "Director": [{"tag": "Christopher Nolan"}],
//               "Collection": [{"tag": "The Dark Knight Trilogy"}]
//           }]
//       }
//   }

using System;
using System.Collections.Generic;
using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.PlexMatcher;

internal sealed class PlexMatcherApiClient : IDisposable
{
    private readonly HttpClient _http;
    private readonly ILogger _logger;
    private bool _disposed;

    public PlexMatcherApiClient(string baseUrl, TimeSpan timeout, ILogger logger)
    {
        _logger = logger;
        _http = new HttpClient
        {
            BaseAddress = new Uri(baseUrl.TrimEnd('/') + "/"),
            Timeout = timeout,
        };
        _http.DefaultRequestHeaders.Accept.Add(
            new MediaTypeWithQualityHeaderValue("application/json"));
    }

    /// <summary>
    /// Call the Plex-compatible <c>/library/metadata/matches</c>
    /// endpoint. Returns the response body, or null on a hard
    /// failure (HTTP 5xx, network error, malformed JSON).
    /// </summary>
    public async Task<PlexMatchResponse?> MatchAsync(
        PlexMatchRequest request, CancellationToken cancellationToken)
    {
        var json = JsonSerializer.Serialize(request, PlexJsonContext.Default.PlexMatchRequest);
        using var content = new StringContent(json, Encoding.UTF8, "application/json");

        try
        {
            using var response = await _http.PostAsync(
                "library/metadata/matches", content, cancellationToken).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
            {
                _logger.LogWarning(
                    "plex-matcher returned HTTP {Status}", (int)response.StatusCode);
                return null;
            }
            var body = await response.Content.ReadAsStringAsync(cancellationToken)
                .ConfigureAwait(false);
            return JsonSerializer.Deserialize(
                body, PlexJsonContext.Default.PlexMatchResponse);
        }
        catch (HttpRequestException ex)
        {
            _logger.LogWarning(ex, "plex-matcher HTTP request failed");
            return null;
        }
        catch (TaskCanceledException)
        {
            _logger.LogWarning("plex-matcher request timed out");
            return null;
        }
    }

    public void Dispose()
    {
        if (_disposed)
        {
            return;
        }
        _http.Dispose();
        _disposed = true;
    }
}

// --- Wire types ---------------------------------------------------------

internal sealed class PlexMatchRequest
{
    [JsonPropertyName("type")]
    public int Type { get; set; }

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("year")]
    public int? Year { get; set; }

    [JsonPropertyName("filename")]
    public string? Filename { get; set; }

    /// <summary>Episode-only: season number.</summary>
    [JsonPropertyName("season")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? Season { get; set; }

    /// <summary>Episode-only: episode number within the season.</summary>
    [JsonPropertyName("episode")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? Episode { get; set; }

    /// <summary>Episode-only: per-episode title from Jellyfin's
    /// <c>EpisodeInfo.Name</c>. Used by the service as a
    /// confirmation signal and surfaced in the response.</summary>
    [JsonPropertyName("episodeTitle")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? EpisodeTitle { get; set; }
}

internal sealed class PlexMatchResponse
{
    [JsonPropertyName("MediaContainer")]
    public PlexMediaContainer? MediaContainer { get; set; }
}

internal sealed class PlexMediaContainer
{
    [JsonPropertyName("size")]
    public int Size { get; set; }

    [JsonPropertyName("Metadata")]
    public List<PlexMetadata> Metadata { get; set; } = new();
}

internal sealed class PlexMetadata
{
    [JsonPropertyName("title")]
    public string? Title { get; set; }

    [JsonPropertyName("year")]
    public int? Year { get; set; }

    [JsonPropertyName("guid")]
    public string? Guid { get; set; }

    [JsonPropertyName("score")]
    public int? Score { get; set; }

    [JsonPropertyName("source")]
    public string? Source { get; set; }

    [JsonPropertyName("sourceId")]
    public string? SourceId { get; set; }

    [JsonPropertyName("duration")]
    public long? Duration { get; set; }  // ms

    [JsonPropertyName("summary")]
    public string? Summary { get; set; }

    [JsonPropertyName("Genre")]
    public List<PlexTag>? Genres { get; set; }

    [JsonPropertyName("Role")]
    public List<PlexTag>? Cast { get; set; }

    [JsonPropertyName("Director")]
    public List<PlexTag>? Directors { get; set; }

    [JsonPropertyName("Collection")]
    public List<PlexTag>? Collections { get; set; }

    // Episode-only: echoed back from the parsed query so the
    // plugin can confirm the season/episode/title at a glance.
    // Match itself is still at the show level (we don't have
    // episode-level candidates).
    [JsonPropertyName("season")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? Season { get; set; }

    [JsonPropertyName("episode")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? Episode { get; set; }

    [JsonPropertyName("episodeTitle")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? EpisodeTitle { get; set; }
}

internal sealed class PlexTag
{
    [JsonPropertyName("tag")]
    public string Tag { get; set; } = string.Empty;
}

// --- System.Text.Json source generator context ------------------------
//
// Source generation keeps plugin startup fast and trims well with
// the AOT/trimmed-build path Jellyfin is moving toward. The
// alternative is reflection-based serialization, which is slower
// at startup and harder to trim.
[JsonSerializable(typeof(PlexMatchRequest))]
[JsonSerializable(typeof(PlexMatchResponse))]
[JsonSerializable(typeof(PlexMediaContainer))]
[JsonSerializable(typeof(PlexMetadata))]
[JsonSerializable(typeof(PlexTag))]
internal sealed partial class PlexJsonContext : JsonSerializerContext
{
}
