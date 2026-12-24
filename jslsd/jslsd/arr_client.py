"""Async clients for Sonarr and Radarr REST APIs."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from .config import ArrConfig

log = logging.getLogger(__name__)

# Sonarr/Radarr "timeleft" format: optionally days dot-separated, then HH:MM:SS
_TIMELEFT_RE = re.compile(r"^(?:(\d+)\.)?(\d+):(\d+):(\d+)$")


@dataclass
class QueueRecord:
    """One queue item from Sonarr/Radarr, plus optional series/movie detail."""

    queue_id: int
    source: str
    raw: dict[str, Any]
    media: dict[str, Any] | None = None

    @property
    def progress_percent(self) -> float:
        size = self.raw.get("size") or 0
        size_left = self.raw.get("sizeleft") or 0
        if size <= 0:
            return 0.0
        return round((1 - size_left / size) * 100, 1)

    @property
    def status(self) -> str:
        st = (self.raw.get("status") or "").lower()
        return {
            "completed": "completed",
            "imported": "completed",
            "paused": "paused",
            "failed": "failed",
            # 'warning' covers stalled torrents and import-blocked items —
            # Sonarr hasn't given up, the download just needs attention. Map
            # to 'paused' (yellow) so the UI signals "stuck" not "dead".
            "warning": "paused",
            "downloading": "downloading",
        }.get(st, "queued")

    @property
    def eta_seconds(self) -> int | None:
        m = _TIMELEFT_RE.match(self.raw.get("timeleft") or "")
        if not m:
            return None
        d, h, mn, s = (int(g) if g else 0 for g in m.groups())
        return d * 86400 + h * 3600 + mn * 60 + s


class ArrClient:
    """Shared Sonarr/Radarr base. Subclasses override `_fetch_media`."""

    source_name: str = ""

    def __init__(self, config: ArrConfig, client: httpx.AsyncClient) -> None:
        self.base_url = str(config.url).rstrip("/")
        self.api_key = config.api_key
        self._client = client

    async def health(self) -> bool:
        try:
            r = await self._get("/api/v3/system/status")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def queue(self) -> list[QueueRecord]:
        try:
            r = await self._get(
                "/api/v3/queue",
                params={
                    "pageSize": 200,
                    "includeUnknownMovieItems": "false",
                    "includeMovie": "true",
                    "includeSeries": "true",
                    "includeEpisode": "true",
                },
            )
            r.raise_for_status()
            records = r.json().get("records", [])
        except (httpx.HTTPError, ValueError) as e:
            log.warning("%s queue fetch failed: %s", self.source_name, e)
            return []
        out: list[QueueRecord] = []
        for raw in records:
            media = await self._fetch_media(raw)
            out.append(
                QueueRecord(
                    queue_id=raw["id"], source=self.source_name, raw=raw, media=media
                )
            )
        return out

    async def _fetch_media(self, queue_record: dict[str, Any]) -> dict[str, Any] | None:
        return None

    async def _lookup(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Library entries for an external id; empty when unknown or unreachable."""
        try:
            r = await self._get(path, params=params)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            log.warning("%s lookup %s failed: %s", self.source_name, params, e)
            return []

    async def blocklist_queue(self, queue_id: int) -> None:
        """Remove a queue item and blocklist its release so Arr re-searches.
        Raises httpx.HTTPError on failure."""
        url = f"{self.base_url}/api/v3/queue/{queue_id}"
        r = await self._client.delete(
            url,
            params={"removeFromClient": "true", "blocklist": "true"},
            headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
        )
        r.raise_for_status()

    async def _get(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self._client.get(
            f"{self.base_url}{path}",
            headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
            **kwargs,
        )


class SonarrClient(ArrClient):
    source_name = "sonarr"

    async def has_seasons(self, tvdb_id: int, seasons: list[int]) -> bool:
        """True when every aired episode of these seasons is on disk."""
        found = await self._lookup("/api/v3/series", {"tvdbId": tvdb_id})
        stats = {
            s["seasonNumber"]: s.get("statistics") or {}
            for series in found
            for s in series.get("seasons", [])
        }
        return bool(seasons) and all(
            0 < stats.get(n, {}).get("episodeCount", 0) <= stats[n].get("episodeFileCount", 0)
            for n in seasons
        )

    async def _fetch_media(self, queue_record: dict[str, Any]) -> dict[str, Any] | None:
        if queue_record.get("series"):
            return queue_record["series"]
        series_id = queue_record.get("seriesId")
        if not series_id:
            return None
        try:
            r = await self._get(f"/api/v3/series/{series_id}")
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as e:
            log.warning("Failed to fetch series %s: %s", series_id, e)
            return None


class RadarrClient(ArrClient):
    source_name = "radarr"

    async def has_movie(self, tmdb_id: int) -> bool:
        found = await self._lookup("/api/v3/movie", {"tmdbId": tmdb_id})
        return any(m.get("hasFile") for m in found)

    async def _fetch_media(self, queue_record: dict[str, Any]) -> dict[str, Any] | None:
        if "movie" in queue_record and queue_record["movie"]:
            return queue_record["movie"]
        movie_id = queue_record.get("movieId")
        if not movie_id:
            return None
        try:
            r = await self._get(f"/api/v3/movie/{movie_id}")
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as e:
            log.warning("Failed to fetch movie %s: %s", movie_id, e)
            return None
