"""FastAPI app: exposes /api/coming-soon, /api/poster/<id>.png, /healthz."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from .config import Config
from .models import HealthResponse, PendingItem
from .poller import Poller
from .texts import STATUS, accent, human_eta, human_size

log = logging.getLogger(__name__)


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or Config.load()
    poller = Poller(cfg)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await poller.start()
        try:
            yield
        finally:
            await poller.stop()

    app = FastAPI(
        title="jslsd",
        description="jellyfin_seerr_loading_screen daemon",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.get("/api/coming-soon", response_model=list[PendingItem])
    async def list_coming_soon(
        source: str | None = Query(None, pattern="^(sonarr|radarr|seerr)$"),
        status: str | None = Query(
            None,
            pattern="^(queued|downloading|completed|failed|paused|searching|upcoming|not_found)$",
        ),
        requested_by: str | None = Query(None),
    ) -> list[PendingItem]:
        items = poller.items
        if source:
            items = [i for i in items if i.source == source]
        if status:
            items = [i for i in items if i.status == status]
        if requested_by:
            items = [
                i
                for i in items
                if i.requested_by and i.requested_by.lower() == requested_by.lower()
            ]
        # Stable sort: status precedence, then progress desc, then title
        status_order = {
            "downloading": 0,
            "queued": 1,
            "paused": 2,
            "completed": 3,
            "failed": 4,
            "searching": 5,
            "upcoming": 6,
            "not_found": 7,
        }
        items.sort(
            key=lambda i: (
                status_order.get(i.status, 99),
                -i.progress_percent,
                i.title.lower(),
            )
        )
        return items

    @app.get("/api/poster/{item_id}.png")
    async def get_poster(item_id: str) -> FileResponse:
        path_str = poller.get_poster_path(item_id)
        if not path_str:
            raise HTTPException(404, detail=f"item_id not in cache: {item_id}")
        path = Path(path_str)
        if not path.exists():  # noqa: ASYNC240 — sync stat is fine at our scale
            raise HTTPException(404, detail="poster not yet generated")
        return FileResponse(path, media_type="image/png")  # noqa: RET504

    @app.get("/api/poster/{item_id}/tile/{kind}.png")
    async def get_info_tile(item_id: str, kind: str) -> FileResponse:
        """Detail-view info tile (one big number/word per tile)."""
        item = poller.items_by_id.get(item_id)
        if not item:
            raise HTTPException(404, detail=f"item_id not in cache: {item_id}")
        spec = _tile_spec(kind, item)
        if spec is None:
            raise HTTPException(404, detail=f"no data for tile kind: {kind}")
        label, value, accent = spec
        path = await poller.posters.generate_info_tile(
            item_id=item_id, kind=kind, label=label, value=value, accent=accent,
        )
        return FileResponse(path, media_type="image/png")

    @app.get("/api/note/{kind}.png")
    async def get_note(kind: str) -> FileResponse:
        """Shown in place of an empty channel."""
        if kind not in _NOTES:
            raise HTTPException(404, detail=f"unknown note: {kind}")
        label, value = _NOTES[kind]
        path = await poller.posters.generate_info_tile(
            item_id="note", kind=kind, label=label, value=value
        )
        return FileResponse(path, media_type="image/png")

    @app.post("/api/items/{item_id}/blocklist")
    async def blocklist_item(item_id: str) -> JSONResponse:
        """Blocklist every queue record this item aggregates. Sonarr will then
        re-search for a different release on its next scheduled cycle."""
        result = await poller.blocklist_item(item_id)
        status_code = 200 if result.get("ok") else 207  # 207 = multi-status (partial)
        if result.get("reason") == "item not in cache":
            status_code = 404
        return JSONResponse(result, status_code=status_code)

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        data = await poller.health()
        return HealthResponse.model_validate(data)

    @app.get("/")
    async def root() -> JSONResponse:
        return JSONResponse(
            {
                "name": "jslsd",
                "version": "0.1.0",
                "endpoints": ["/api/coming-soon", "/api/poster/{id}.png", "/healthz"],
                "source": "https://github.com/Petr1t/jellyfin_seerr_loading_screen",
            }
        )

    app.state.poller = poller
    app.state.config = cfg
    return app


# Keep in step with the plugin's EmptyName values.
_NOTES: dict[str, tuple[str, str]] = {
    "coming": ("Demnächst", "Gerade lädt nichts"),
    "not_found": ("Nicht gefunden", "Alles gefunden"),
}


def _tile_spec(
    kind: str, item: PendingItem
) -> tuple[str, str, tuple[int, int, int] | None] | None:
    """Map (kind, item) → (label, value, accent_rgb)."""
    if kind == "status":
        return ("Status", STATUS[item.status][0], accent(item.status))
    if kind == "progress":
        if item.source == "seerr":
            return None
        return ("Fortschritt", f"{item.progress_percent:.0f} %", None)
    if kind == "eta":
        if item.eta_seconds is None:
            return None
        return ("Restzeit", human_eta(item.eta_seconds), None)
    if kind == "size":
        total = human_size(item.size_total_bytes)
        return ("Größe", total, None) if total else None
    if kind == "requester":
        if not item.requested_by:
            return None
        return ("Angefragt von", item.requested_by, None)
    if kind == "blocklist":
        # The plugin only offers this tile for stuck items (paused/failed).
        return ("Hängt der Download?", "Andere Quelle suchen", accent("failed"))
    return None
