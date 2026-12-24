using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.SeerrLoadingScreen;

/// <summary>
/// Second channel, next to the main one: approved Jellyseerr requests for which
/// Sonarr/Radarr never found a release. They get their own shelf because they are
/// a different kind of thing — nothing is coming, the user has to act.
///
/// Everything but the name and the status filter is inherited from
/// <see cref="SeerrLoadingScreenChannel"/>; both instances keep their own
/// cache key, so they refresh independently.
/// </summary>
public class NotFoundChannel : SeerrLoadingScreenChannel
{
    public NotFoundChannel(DaemonClient daemon, ILogger<NotFoundChannel> log)
        : base(daemon, log)
    {
    }

    public override string Name =>
        Plugin.Instance?.Configuration.NotFoundLibraryName ?? "Nicht gefunden";

    public override string Description =>
        "Angefragte Titel, zu denen es bisher keine Quelle gibt.";

    protected override string ImageName => "not_found.png";

    protected override (string Kind, string Name) EmptyNote => ("not_found", "Alles gefunden");

    protected override bool Includes(PendingItem p) => p.Status == "not_found";
}
