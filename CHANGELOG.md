# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Daemon

#### Fixed
- A film that only had its (festival) premiere was listed as `not_found` after 120 days; it now stays `upcoming` for a year.

## [0.4.0] — 2026-12-24

### Daemon

#### Added
- `upcoming` status with `available_from`: requested titles that are not out yet show their release date instead of ending up as `not_found`. Dates come from Seerr (TMDB); a film without a home release date counts as unreleased for 120 days after its cinema start.
- Requests whose files are already on disk according to Sonarr/Radarr are no longer listed, even if Seerr still says "processing".
- `GET /api/note/{kind}.png`, shown by the plugin in place of an empty channel.
- Seerr requests without a queue entry now surface as synthetic items: `searching` while inside the grace window (`searching_grace_days`, default 3), `not_found` afterwards (dropped after `not_found_retention_days`, default 30). Detection logic mirrors approved-but-unavailable filtering (series with `PARTIALLY_AVAILABLE` excluded); queue items win via tmdb/tvdb dedupe. Kill switch `show_missing_requests`.
- Posters for `not_found`: grayscale + darkened, "Leider nicht gefunden" with request age and requester; `searching` shows "Suche läuft…" instead of a progress bar.

#### Changed
- Poster redesign: one status block in plain German at the bottom, slim progress bar, bundled Plus Jakarta Sans (OFL). The title is only drawn when there is no artwork, since Jellyfin prints it below the card.
- Sonarr queue fetch asks for `includeSeries`, replacing one `GET /series/{id}` per queue record and poll.

#### Fixed
- Poster cache grew without bound; posters older than 7 days are now pruned once a day.

### Plugin

#### Fixed
- Cards were square and cropped the status block on nearly every visit: Jellyfin only knows a poster's size after downloading it, and every progress step is a new item. Posters are now stored as soon as the queue changes.

#### Changed
- Default channel names are "Demnächst" and "Nicht gefunden"; both have artwork. Detail tiles in German, without the download client.

#### Added
- Second channel (default **🔍 Leider nicht gefunden**, configurable via `NotFoundLibraryName`) showing only `not_found` items; **📥 Coming Soon** filters them out and keeps `searching`.

## [0.3.0] — 2026-09-10

### Plugin

#### Changed
- **Retargeted to Jellyfin 12** (.NET 10, `targetAbi` `12.0.0.0`): `TargetFramework` bumped to `net10.0`, `Jellyfin.Controller`/`Jellyfin.Model` package refs bumped to `12.0.0`, plugin `AssemblyVersion`/`FileVersion` bumped to `0.3.0.0`. No source changes were needed — `IChannel`, `IHasCacheKey`, `IPluginServiceRegistrator`, `IHasWebPages`, `BasePlugin<T>`, and the channel/config model types used by this plugin are unchanged in the Jellyfin 12 API surface; build is clean with 0 warnings/0 errors. Old `10.11.0.0` build kept in `manifest.json` alongside the new entry. Not yet smoke-tested against a running Jellyfin 12 server.

## [0.2.4] — 2026-05-16

### Plugin

#### Fixed
- **Empty-channel cache lock.** When the daemon's queue went to 0 items (e.g. user blocklisted the only pending item), `GetCacheKey` kept returning the SHA1-of-empty hash and Jellyfin's per-channel cache short-circuited every subsequent request before `GetChannelItems` could run. The channel then stayed empty forever even as new downloads were added to Sonarr/Radarr — only a Jellyfin restart or plugin reload broke the lock. Now a `CacheKeyRefreshService` (`IHostedService`) polls the daemon on the user-configured `RefreshIntervalSeconds` cadence and updates `_lastDataVersion` directly, so Jellyfin's cache invalidates as soon as the daemon sees new pending items.

#### Changed
- `SeerrLoadingScreenChannel` is now registered as a singleton in its own right and forwarded as `IChannel`, so the hosted refresh service can inject the concrete instance and share `_lastDataVersion` with the channel Jellyfin uses.

## [0.2.3] — 2026-05-16

### Plugin

#### Added
- Clickable detail view: tapping a channel item now opens a tile grid (Status / Fortschritt / ETA / Größe / Download via / Angefragt von) instead of a blank folder.
- Action tile **Blocklisten + neu suchen** appears in detail view for items stuck in `paused`/`failed`. Click → daemon dispatches `DELETE /queue/{id}?removeFromClient=true&blocklist=true` against every underlying Sonarr/Radarr queue record and Sonarr re-searches on the next cycle.
- Versioned channel-item Ids (`{base}__v__p{bucket}__{status}`) so Jellyfin's image cache invalidates when state changes. Fixes posters staying at the first cached % forever.

#### Changed
- Episode-level titles in aggregated season items: `Series — S01E05` (1 episode), `Series — S01 · E01+E04+E05` (2–4), `Series — S01 · E01–E13 (13 Folgen)` (5+).
- Sonarr/Radarr `warning` status (stalled torrents, import-blocked) now maps to `paused` (yellow) instead of `failed` (red) — the download isn't given up on, it just needs attention.

### Daemon

#### Added
- `POST /api/items/{item_id}/blocklist` — fans the action out across every queue row the item aggregates.
- `GET /api/poster/{item_id}/tile/{kind}.png` — per-tile info renderer (status/progress/eta/size/client/requester/blocklist).
- `Poller._queue_ids_by_item` mapping so action endpoints can dispatch without re-fetching the queue.
- `includeEpisode=true` on Sonarr queue fetch + `PendingItem.episodes: list[int]`.

#### Changed
- Default poster size 400×600 → **600×900**, ETA 18pt → **44pt**, percent 22pt → **72pt**. Readable at thumbnail size.
- Subtitle on aggregated TV items shows the explicit episode list when small enough, falls back to a count for full-season packs.

## [0.2.0] — 2026-05-09

### Plugin (.NET 9, Jellyfin 10.11)

#### Added
- `Plugin.cs` extending `BasePlugin<PluginConfiguration>` with stable GUID `4f2c0e3a-9b4d-4f7c-9a31-2d6e8f1b5c0a`.
- `SeerrLoadingScreenChannel` implementing `IChannel` — Jellyfin's stable plugin pattern for browseable virtual content.
- `DaemonClient` typed-HttpClient for the jslsd API.
- `PluginConfiguration` with daemon URL / refresh interval / multi-user toggle / virtual library name / hide-completed.
- HTML configuration page wired into Jellyfin admin UI.
- Build script (`build-zip.sh`) producing a Jellyfin-installable `.zip`.
- Hosted manifest at `https://raw.githubusercontent.com/Petr1t/jellyfin_seerr_loading_screen/main/manifest.json` for one-click install via Jellyfin admin → Plugins → Repositories.

#### Why IChannel
- Stable across Jellyfin versions (BaseItem injection is internal API and changes per release).
- Native iOS / Android / tvOS support via baked PNG posters.
- Cache invalidation via `IHasCacheKey` is built-in — the channel re-fetches when the queue changes.

### Daemon (`jslsd`)

#### Added
- Side-car Python daemon polling Sonarr + Radarr `/api/v3/queue`.
- Optional Jellyseerr enrichment to attach the requesting user.
- `PendingItem` Pydantic model with stable lifecycle (queued → downloading → completed/failed → eviction).
- PIL-based poster overlay with progress bar, status badge, ETA.
- FastAPI HTTP API: `GET /api/coming-soon`, `GET /api/poster/{id}.png`, `GET /healthz`.
- YAML config + `JSLSD_*` env-var overrides.
- systemd-user-unit + interactive `install-daemon.sh`.
- 15 unit tests (arr_client, posters, config) — all passing.
- Verified against real Sonarr 4.0.17 + Radarr.

### CI

- Python workflow: lint (ruff) + test (pytest) + build wheel on Python 3.11 + 3.12.
- .NET workflow: build + package against Jellyfin.Controller 10.11 / .NET 9.

[0.2.0]: https://github.com/Petr1t/jellyfin_seerr_loading_screen/releases/tag/v0.2.0
