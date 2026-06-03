// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Plugin.cs — Plugin entry point for Jellyfin.
//
// Every Jellyfin plugin has a single class implementing IPlugin that
// describes it (id, name, version) and gives the server an instance
// of its configuration. Jellyfin discovers the plugin by looking for
// a class with `[PluginAttributes]` or that implements `IPlugin` in
// the assembly.

using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;

namespace Jellyfin.Plugin.PlexMatcher;

/// <summary>
/// The main plugin class. Jellyfin discovers this via reflection
/// (the assembly attribute below).
/// </summary>
public class Plugin : BasePlugin<PluginConfiguration>
{
    /// <summary>
    /// Stable plugin identifier. Must match the id in meta.json
    /// and the directory name under config/plugins/ in Jellyfin.
    /// </summary>
    public override string Name => "Plex Matcher";

    public override Guid Id => Guid.Parse("11111111-1111-1111-1111-111111111111");

    /// <summary>
    /// This is informational only; Jellyfin pulls the real version
    /// from meta.json at install time.
    /// </summary>
    public override string Version => "0.2.0";

    public Plugin(IApplicationPaths applicationPaths, IXmlSerializer xmlSerializer)
        : base(applicationPaths, xmlSerializer)
    {
        // Instance is constructed by Jellyfin's plugin host. We don't
        // do any eager work here — the provider is constructed on
        // demand when Jellyfin calls GetMetadataProviders.
    }
}
