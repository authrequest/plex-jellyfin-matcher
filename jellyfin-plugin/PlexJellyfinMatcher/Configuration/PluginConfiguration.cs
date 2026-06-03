// SPDX-License-Identifier: AGPL-3.0-or-later
//
// PluginConfiguration.cs — User-facing settings (the page the user
// sees in the Jellyfin admin dashboard under "Plugins > Plex Matcher").
//
// Jellyfin serializes/deserializes this class to JSON in
// config/plugins/PlexMatcher.xml (or similar). The [DisplayName] / [Description]
// attributes drive the UI labels.

using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.PlexMatcher.Configuration;

public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>
    /// Base URL of the running plex-matcher HTTP service. The Python
    /// service binds to 127.0.0.1:8765 by default. If the service
    /// runs on a different host, change this to e.g.
    /// <c>http://matcher.local:8765</c>.
    /// </summary>
    public string ServiceUrl { get; set; } = "http://127.0.0.1:8765";

    /// <summary>
    /// Request timeout in seconds. Match operations can take 5-15s
    /// when sources are slow or timing out. 30s is a safe default.
    /// </summary>
    public int TimeoutSeconds { get; set; } = 30;

    /// <summary>
    /// If true, send a request for every library scan, not just
    /// user-triggered refreshes. Off by default to avoid hammering
    /// the service on a 1000-item scan.
    /// </summary>
    public bool RunOnLibraryScan { get; set; } = false;

    /// <summary>
    /// If true, the plugin logs every match attempt (and the score)
    /// to the Jellyfin log. Useful for tuning; noisy in production.
    /// </summary>
    public bool VerboseLogging { get; set; } = false;
}
