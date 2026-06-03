// SPDX-License-Identifier: AGPL-3.0-or-later
//
// PlexMatcherApiClientTests.cs — Wire-level unit tests for the
// HTTP client. Spins up a tiny `HttpListener` on an ephemeral
// port, hands its URL to the client, and verifies the request
// shape + response parsing.
//
// These tests don't touch Jellyfin. The provider is a thin
// adapter and the wire types are the only thing with logic
// worth testing in isolation.

using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace Jellyfin.Plugin.PlexMatcher.Tests;

public class PlexMatcherApiClientTests
{
    [Fact]
    public async Task MatchAsync_Builds_Request_Body_And_Parses_Response()
    {
        // Arrange: a fake server that records the request and
        // returns a canned Plex-shaped response.
        string? capturedBody = null;
        var port = FreeTcpPort();
        var listener = new HttpListener();
        listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        listener.Start();

        var serverTask = Task.Run(async () =>
        {
            var ctx = await listener.GetContextAsync().ConfigureAwait(false);
            using var reader = new StreamReader(ctx.Request.InputStream, Encoding.UTF8);
            capturedBody = await reader.ReadToEndAsync().ConfigureAwait(false);
            var response = "{\"MediaContainer\":{\"size\":1,\"Metadata\":[{\"title\":\"The Dark Knight\",\"year\":2008,\"guid\":\"tv.plex.agents.movie://tmdb/155\",\"score\":95,\"source\":\"tmdb\",\"sourceId\":\"155\",\"duration\":9120000}]}}";
            var bytes = Encoding.UTF8.GetBytes(response);
            ctx.Response.StatusCode = 200;
            ctx.Response.ContentType = "application/json";
            await ctx.Response.OutputStream.WriteAsync(bytes).ConfigureAwait(false);
            ctx.Response.Close();
            listener.Stop();
        });

        // Act
        using var client = new PlexMatcherApiClient(
            $"http://127.0.0.1:{port}",
            TimeSpan.FromSeconds(5),
            NullLogger.Instance);
        var result = await client.MatchAsync(
            new PlexMatchRequest
            {
                Type = 1,
                Title = "The Dark Knight",
                Year = 2008,
                Filename = "The.Dark.Knight.2008.mkv",
            },
            CancellationToken.None).ConfigureAwait(false);

        await serverTask.ConfigureAwait(false);

        // Assert: request body
        Assert.NotNull(capturedBody);
        Assert.Contains("\"type\":1", capturedBody);
        Assert.Contains("\"title\":\"The Dark Knight\"", capturedBody);
        Assert.Contains("\"year\":2008", capturedBody);
        Assert.Contains("The.Dark.Knight.2008.mkv", capturedBody);

        // Assert: response parsed
        Assert.NotNull(result);
        Assert.NotNull(result!.MediaContainer);
        Assert.Equal(1, result.MediaContainer!.Size);
        var hit = Assert.Single(result.MediaContainer.Metadata);
        Assert.Equal("The Dark Knight", hit.Title);
        Assert.Equal(2008, hit.Year);
        Assert.Equal("tv.plex.agents.movie://tmdb/155", hit.Guid);
        Assert.Equal(95, hit.Score);
        Assert.Equal("tmdb", hit.Source);
        Assert.Equal("155", hit.SourceId);
        Assert.Equal(9120000, hit.Duration);
    }

    [Fact]
    public async Task MatchAsync_Returns_Null_On_5xx()
    {
        var port = FreeTcpPort();
        var listener = new HttpListener();
        listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        listener.Start();
        _ = Task.Run(async () =>
        {
            var ctx = await listener.GetContextAsync().ConfigureAwait(false);
            ctx.Response.StatusCode = 503;
            ctx.Response.Close();
            listener.Stop();
            return Task.CompletedTask;
        });

        using var client = new PlexMatcherApiClient(
            $"http://127.0.0.1:{port}",
            TimeSpan.FromSeconds(5),
            NullLogger.Instance);
        var result = await client.MatchAsync(
            new PlexMatchRequest { Type = 1, Title = "x" },
            CancellationToken.None).ConfigureAwait(false);

        Assert.Null(result);
    }

    [Fact]
    public async Task MatchAsync_Returns_Null_On_Connection_Refused()
    {
        // Pick a port and immediately close the listener so the
        // next connect attempt fails.
        var port = FreeTcpPort();

        using var client = new PlexMatcherApiClient(
            $"http://127.0.0.1:{port}",
            TimeSpan.FromMilliseconds(500),
            NullLogger.Instance);
        var result = await client.MatchAsync(
            new PlexMatchRequest { Type = 1, Title = "x" },
            CancellationToken.None).ConfigureAwait(false);

        Assert.Null(result);
    }

    [Fact]
    public async Task MatchAsync_Returns_Empty_Container_As_NotNull()
    {
        // Plex convention: empty MediaContainer is a valid
        // "no match" response (size 0). The client should
        // not return null in this case.
        var port = FreeTcpPort();
        var listener = new HttpListener();
        listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        listener.Start();
        _ = Task.Run(async () =>
        {
            var ctx = await listener.GetContextAsync().ConfigureAwait(false);
            var bytes = Encoding.UTF8.GetBytes(
                "{\"MediaContainer\":{\"size\":0,\"Metadata\":[]}}");
            ctx.Response.StatusCode = 200;
            ctx.Response.ContentType = "application/json";
            await ctx.Response.OutputStream.WriteAsync(bytes).ConfigureAwait(false);
            ctx.Response.Close();
            listener.Stop();
            return Task.CompletedTask;
        });

        using var client = new PlexMatcherApiClient(
            $"http://127.0.0.1:{port}",
            TimeSpan.FromSeconds(5),
            NullLogger.Instance);
        var result = await client.MatchAsync(
            new PlexMatchRequest { Type = 1, Title = "x" },
            CancellationToken.None).ConfigureAwait(false);

        Assert.NotNull(result);
        Assert.NotNull(result!.MediaContainer);
        Assert.Equal(0, result.MediaContainer!.Size);
        Assert.Empty(result.MediaContainer.Metadata);
    }

    private static int FreeTcpPort()
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return port;
    }
}

// Minimal TCP listener helper (no extra dep).
file sealed class TcpListener : System.Net.Sockets.TcpListener
{
    public TcpListener(IPEndPoint endpoint) : base(endpoint) { }
    public TcpListener(IPAddress address, int port) : base(address, port) { }
}
