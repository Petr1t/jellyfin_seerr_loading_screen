using System;
using System.Collections.Generic;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using MediaBrowser.Controller.Channels;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Channels;
using MediaBrowser.Model.Dto;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.MediaInfo;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.SeerrLoadingScreen;

/// <summary>Surfaces the jslsd daemon's queue as a Jellyfin channel.
///
/// Also serves as the base for <see cref="NotFoundChannel"/>: everything except
/// the channel name and the <see cref="Includes"/> filter is shared.</summary>
public class SeerrLoadingScreenChannel : IChannel, IHasCacheKey
{
    private protected readonly DaemonClient _daemon;
    private protected readonly ILogger _log;
    // Reset on every plugin reload so Jellyfin's channel cache is forced to
    // re-fetch at least once after a restart (the per-poll hash takes over
    // from there).
    private string _lastDataVersion = "boot-" + DateTime.UtcNow.Ticks.ToString();

    public SeerrLoadingScreenChannel(DaemonClient daemon, ILogger<SeerrLoadingScreenChannel> log)
        : this(daemon, (ILogger)log)
    {
    }

    // Subclasses pass their own ILogger<T> so log lines carry their category.
    private protected SeerrLoadingScreenChannel(DaemonClient daemon, ILogger log)
    {
        _daemon = daemon;
        _log = log;
    }

    public virtual string Name =>
        Plugin.Instance?.Configuration.VirtualLibraryName ?? "Demnächst";

    public virtual string Description => "Angefragte Titel, die gerade laden, gesucht werden oder noch erscheinen.";

    /// <summary>Embedded artwork for the library tile.</summary>
    protected virtual string ImageName => "coming.png";

    /// <summary>Card shown instead of an empty page: daemon note id and card title.</summary>
    protected virtual (string Kind, string Name) EmptyNote => ("coming", "Gerade lädt nichts");

    /// <summary>Which daemon items belong in this channel. Requests that were
    /// never found live in their own channel, so they are excluded here.</summary>
    protected virtual bool Includes(PendingItem p) => p.Status != "not_found";

    public string DataVersion => _lastDataVersion;

    public string HomePageUrl => "https://github.com/Petr1t/jellyfin_seerr_loading_screen";

    public ChannelParentalRating ParentalRating => ChannelParentalRating.GeneralAudience;

    public InternalChannelFeatures GetChannelFeatures() => new()
    {
        // Declare Movie+Episode content types so Jellyfin keeps the channel
        // visible in the user's library list. The per-item Type=Folder below
        // is what suppresses the play button.
        ContentTypes = new List<ChannelMediaContentType>
        {
            ChannelMediaContentType.Movie,
            ChannelMediaContentType.Episode,
        },
        MediaTypes = new List<ChannelMediaType> { ChannelMediaType.Video },
        SupportsContentDownloading = false,
    };

    public bool IsEnabledFor(string userId) => true;

    public Task<DynamicImageResponse> GetChannelImage(ImageType type, CancellationToken ct) =>
        Task.FromResult(new DynamicImageResponse
        {
            HasImage = true,
            Format = MediaBrowser.Model.Drawing.ImageFormat.Png,
            Stream = typeof(Plugin).Assembly.GetManifestResourceStream(
                $"{typeof(Plugin).Namespace}.Images.{ImageName}"),
        });

    public IEnumerable<ImageType> GetSupportedChannelImages() => new[] { ImageType.Primary };

    /// <summary>
    /// Returns the cache key for this user's view. We hash the current item set —
    /// when the queue or progress meaningfully changes, the key changes and Jellyfin
    /// re-fetches. When nothing changed, we return the same key and Jellyfin serves
    /// from its own cache.
    /// </summary>
    public string GetCacheKey(string? userId) => _lastDataVersion;

    /// <summary>
    /// Refresh <see cref="_lastDataVersion"/> from the daemon without rendering items.
    /// Called by <see cref="CacheKeyRefreshService"/> on a timer so the cache key
    /// changes even when no client has requested the channel since the last empty
    /// listing — which otherwise locks the channel into a permanent
    /// "0 items, empty hash" state. Returns true when the key changed.
    /// </summary>
    internal async Task<bool> RefreshCacheVersionAsync(CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(5));

        IReadOnlyList<PendingItem>? pending;
        try
        {
            pending = await _daemon.ListAsync(cts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            return false;
        }

        if (pending is null)
        {
            return false; // daemon down: keep what Jellyfin has
        }

        // Hash the raw daemon response, not a per-user filtered subset:
        // - covers ShowAllUsers=true (the common case) exactly
        // - for ShowAllUsers=false, may trigger a re-fetch when a different
        //   user's items change, which costs one extra GetChannelItems call
        //   but is correct (a per-user-filtered hash here would need a userId
        //   we don't have outside a request).
        var newVersion = HashPending(pending.Where(Includes));
        if (!string.Equals(_lastDataVersion, newVersion, StringComparison.Ordinal))
        {
            _log.LogDebug("Cache key refresh: {Old} -> {New} ({Count} items)",
                _lastDataVersion, newVersion, pending.Count);
            _lastDataVersion = newVersion;
            return true;
        }

        return false;
    }

    public async Task<ChannelItemResult> GetChannelItems(
        InternalChannelItemQuery query,
        CancellationToken ct)
    {
        // Action tile clicked → dispatch the action to the daemon and return
        // a single confirmation tile. Must be checked BEFORE the generic
        // "sonarr-/radarr-" prefix branch since the action id contains the
        // base item id as part of its suffix.
        if (!string.IsNullOrEmpty(query.FolderId)
            && query.FolderId.StartsWith("action-blocklist-", StringComparison.Ordinal))
        {
            return await ExecuteBlocklistAsync(query.FolderId, ct).ConfigureAwait(false);
        }

        // Sub-folder request: Jellyfin echoes our item id back as FolderId. We
        // return a grid of info tiles so the user lands on a useful detail
        // view instead of a blank page.
        if (!string.IsNullOrEmpty(query.FolderId)
            && (query.FolderId.StartsWith("sonarr-", StringComparison.Ordinal)
                || query.FolderId.StartsWith("radarr-", StringComparison.Ordinal)
                || query.FolderId.StartsWith("seerr-", StringComparison.Ordinal)))
        {
            return await BuildDetailViewAsync(query.FolderId, ct).ConfigureAwait(false);
        }

        // Detail tile clicked → terminal, no further children. Without this we
        // would re-list the whole channel inside an info tile.
        if (!string.IsNullOrEmpty(query.FolderId)
            && (query.FolderId.StartsWith("detail-", StringComparison.Ordinal)
                || query.FolderId.StartsWith("done-", StringComparison.Ordinal)))
        {
            return new ChannelItemResult
            {
                Items = Array.Empty<ChannelItemInfo>(),
                TotalRecordCount = 0,
            };
        }

        // Bound the daemon call so a slow/down daemon never hangs the channel render.
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(5));

        IReadOnlyList<PendingItem>? answer = null;
        try
        {
            answer = await _daemon.ListAsync(cts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            _log.LogWarning("Daemon fetch timed out — returning empty channel");
        }

        var pending = answer ?? Array.Empty<PendingItem>();

        var config = Plugin.Instance?.Configuration ?? new PluginConfiguration();

        var filtered = pending
            .Where(Includes)
            .Where(p => !(config.HideCompleted && p.Status == "completed"))
            .Where(p => config.ShowAllUsers
                        || string.IsNullOrEmpty(p.RequestedBy)
                        || string.Equals(
                            p.RequestedBy,
                            query.UserId.ToString(),
                            StringComparison.OrdinalIgnoreCase))
            .ToList();

        var items = filtered.Select(ToChannelItem).ToList();
        // Only claim "nothing there" when the daemon actually said so.
        if (items.Count == 0 && answer is not null)
        {
            items.Add(new ChannelItemInfo
            {
                Id = $"done-note-{EmptyNote.Kind}__v2",
                Name = EmptyNote.Name,
                Type = ChannelItemType.Folder,
                ImageUrl = _daemon.NoteUrlFor(EmptyNote.Kind),
                DateCreated = DateTime.UtcNow,
            });
        }

        // Update cache key based on the underlying queue state: id, status,
        // and 5%-bucket progress. Hashing only ids meant size/progress
        // changes never invalidated Jellyfin's channel cache.
        _lastDataVersion = HashPending(filtered);
        _log.LogDebug("Channel listing: {Count} item(s), version={Version}",
            items.Count, _lastDataVersion);

        return new ChannelItemResult
        {
            Items = items,
            TotalRecordCount = items.Count,
        };
    }

    private ChannelItemInfo ToChannelItem(PendingItem p) => new()
    {
        // Include bucket+status in the channel-item Id so Jellyfin treats each
        // version as a new BaseItem and fetches a fresh poster. Without this,
        // Jellyfin caches the very first image it saw and never re-downloads
        // even when the daemon's URL changes (Jellyfin keys image cache by
        // item id, not by URL). The detail-view routes strip the suffix back
        // to the daemon id — see StripVersionSuffix below.
        Id = VersionedId(p),
        Name = DisplayName(p),
        // Folder => Jellyfin does not show a Play button. Clicking opens the
        // detail view we build in BuildDetailViewAsync below.
        Type = ChannelItemType.Folder,
        Overview = Overview(p),
        ImageUrl = _daemon.PosterUrlFor(p),
        DateCreated = DateTime.UtcNow,
    };

    // "v2" is the poster design generation, same as in the daemon's cache key.
    private static string VersionedId(PendingItem p) =>
        $"{p.Id}__v__v2__{VersionOf(p)}";

    /// <summary>Everything that changes the poster, in 5% steps.</summary>
    internal static string VersionOf(PendingItem p) =>
        $"p{((int)(p.ProgressPercent / 5)) * 5:D3}__{p.Status}{p.AvailableFrom}";

    private static string StripVersionSuffix(string id)
    {
        var idx = id.IndexOf("__v__", StringComparison.Ordinal);
        return idx < 0 ? id : id[..idx];
    }

    private async Task<ChannelItemResult> BuildDetailViewAsync(string folderId, CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(5));

        IReadOnlyList<PendingItem> pending;
        try
        {
            pending = await _daemon.ListAsync(cts.Token).ConfigureAwait(false)
                      ?? Array.Empty<PendingItem>();
        }
        catch (OperationCanceledException)
        {
            pending = Array.Empty<PendingItem>();
        }

        var baseId = StripVersionSuffix(folderId);
        var p = pending.FirstOrDefault(x =>
            string.Equals(x.Id, baseId, StringComparison.Ordinal));
        if (p is null)
        {
            _log.LogDebug("Detail view for {FolderId}: item not in daemon cache", folderId);
            return new ChannelItemResult
            {
                Items = Array.Empty<ChannelItemInfo>(),
                TotalRecordCount = 0,
            };
        }

        var tiles = new List<ChannelItemInfo>();
        void Add(string kind, string name, string overview = "", string prefix = "detail-")
        {
            tiles.Add(new ChannelItemInfo
            {
                // The prefix routes a click: "detail-" is terminal, "action-blocklist-"
                // dispatches to the daemon. The version suffix gives each state its own
                // item id — same image-cache trick as VersionedId above.
                Id = prefix == "detail-"
                    ? $"detail-{p.Id}-{kind}__v__v2__{VersionOf(p)}"
                    : $"{prefix}{p.Id}__v__v2__{VersionOf(p)}",
                Name = name,
                Type = ChannelItemType.Folder,
                Overview = overview,
                ImageUrl = _daemon.InfoTileUrlFor(p, kind),
                DateCreated = DateTime.UtcNow,
            });
        }

        // Only stuck items get the action — no point offering it for an active
        // download. "paused" covers Sonarr's 'warning' state (stalled torrents,
        // import-blocked).
        if (p.Status is "paused" or "failed")
        {
            Add("blocklist", "Andere Quelle suchen",
                "Verwirft diesen Download und sucht den Titel in einer anderen Quelle.",
                "action-blocklist-");
        }

        Add("status", StatusLabel(p));
        if (p.Source != "seerr")
        {
            Add("progress", $"{p.ProgressPercent:F0} % geladen");
        }

        if (p.EtaSeconds is not null) Add("eta", "Restzeit");
        if (p.SizeTotalBytes > 100 * 1024 * 1024) Add("size", "Größe");
        if (!string.IsNullOrEmpty(p.RequestedBy)) Add("requester", $"Angefragt von {p.RequestedBy}");

        return new ChannelItemResult
        {
            Items = tiles,
            TotalRecordCount = tiles.Count,
        };
    }

    private async Task<ChannelItemResult> ExecuteBlocklistAsync(string folderId, CancellationToken ct)
    {
        // Strip the "action-blocklist-" prefix and the version suffix to recover
        // the daemon's stable item id.
        const string prefix = "action-blocklist-";
        var withoutPrefix = folderId[prefix.Length..];
        var baseId = StripVersionSuffix(withoutPrefix);

        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(10));

        var result = await _daemon.BlocklistAsync(baseId, cts.Token).ConfigureAwait(false);
        _log.LogInformation(
            "Blocklist {ItemId}: ok={Ok} succeeded={Succeeded} failed={Failed}",
            baseId, result.Ok, result.Succeeded, result.Failed);

        var confirmation = new ChannelItemInfo
        {
            // Terminal id (no "sonarr-"/"radarr-" prefix) so a click goes
            // straight to the empty branch — there is nothing further to show.
            Id = $"done-blocklist-{baseId}-{DateTime.UtcNow.Ticks}",
            Name = result.Ok ? "Andere Quelle wird gesucht" : "Das hat nicht geklappt",
            Type = ChannelItemType.Folder,
            Overview = result.Ok
                ? "Der bisherige Download ist verworfen."
                : string.Join(" | ", result.Errors ?? Array.Empty<string>()),
            DateCreated = DateTime.UtcNow,
        };
        return new ChannelItemResult
        {
            Items = new[] { confirmation },
            TotalRecordCount = 1,
        };
    }

    // Same wording as STATUS in the daemon's texts.py.
    private static string StatusLabel(PendingItem p) => p.Status switch
    {
        "downloading" => "Lädt",
        "queued" => "Wartet auf Download",
        "completed" => "Gleich da",
        "failed" => "Download gescheitert",
        "paused" => "Download hängt",
        "searching" => "Wird gesucht",
        "upcoming" when DateOnly.TryParse(p.AvailableFrom, out var day) => $"Ab {day:dd.MM.yyyy}",
        "upcoming" => "Noch nicht erschienen",
        "not_found" => "Bisher nicht gefunden",
        _ => p.Status,
    };

    private static string DisplayName(PendingItem p) =>
        p.Season is not { } s || p.SeriesTitle is null ? p.Title
        : p.Episode is { } e ? $"{p.SeriesTitle} — S{s:D2}E{e:D2}"
        : $"{p.SeriesTitle} — Staffel {s}";

    private static string Overview(PendingItem p)
    {
        var sb = new StringBuilder(StatusLabel(p));
        if (p.Status == "downloading") sb.Append($", {p.ProgressPercent:F0} %");
        if (p.Status == "not_found") sb.Append(". Wir suchen weiter.");
        if (p.RequestedAt is { } at) sb.Append($"\n\nAngefragt am {at.ToLocalTime():dd.MM.yyyy}");
        if (!string.IsNullOrEmpty(p.RequestedBy))
        {
            sb.Append(p.RequestedAt is null ? "\n\nAngefragt von " : " von ").Append(p.RequestedBy);
        }

        return sb.ToString();
    }

    /// <summary>Stable hash over (id, status, progress-bucket) — matches the
    /// daemon's poster cache buckets (5% steps), so Jellyfin re-fetches at
    /// the same granularity at which posters change.</summary>
    private static string HashPending(IEnumerable<PendingItem> items)
    {
        var sb = new StringBuilder();
        foreach (var p in items.OrderBy(x => x.Id, StringComparer.Ordinal))
        {
            sb.Append(p.Id).Append(':').Append(VersionOf(p)).Append('|');
        }
        var hash = SHA1.HashData(Encoding.UTF8.GetBytes(sb.ToString()));
        return Convert.ToHexString(hash)[..16];
    }
}
