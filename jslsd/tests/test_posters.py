"""Tests for poster generation — cache hits, placeholder fallback, file output."""

from __future__ import annotations

import io
import os
import time
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
import respx
from PIL import Image

from jslsd.models import PendingItem
from jslsd.posters import MAX_POSTER_AGE_SECONDS, PosterGenerator, safe_filename_id
from jslsd.texts import STATUS, details, headline, human_eta


def item(item_id: str = "radarr-1", status: str = "downloading", **kw) -> PendingItem:  # noqa: ANN003
    return PendingItem(**{
        "id": item_id, "source": item_id.split("-")[0], "type": "movie", "title": "Testfilm",
        "status": status, "poster_url": f"/api/poster/{item_id}.png", **kw,
    })


@pytest.fixture
def cache_dir(tmp_path: Path) -> Path:
    return tmp_path / "posters"


@pytest.fixture
def fake_poster_bytes() -> bytes:
    img = Image.new("RGB", (300, 450), color=(80, 50, 120))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@respx.mock
async def test_generate_with_remote_art(
    cache_dir: Path, fake_poster_bytes: bytes
) -> None:
    respx.get("http://art.example/p.jpg").mock(
        return_value=httpx.Response(200, content=fake_poster_bytes)
    )

    gen = PosterGenerator(cache_dir=cache_dir)
    pending = item(progress_percent=42.0, eta_seconds=900)
    out_path = await gen.get_or_generate(pending, "http://art.example/p.jpg")

    assert out_path.stat().st_size > 0
    assert "p040" in out_path.name  # progress bucket: 42 → 40
    assert "downloading" in out_path.name

    # Re-call should hit cache (no new HTTP request)
    assert await gen.get_or_generate(pending, "http://art.example/p.jpg") == out_path
    await gen.aclose()


@pytest.mark.parametrize("status", list(STATUS))
async def test_every_status_renders_without_art(cache_dir: Path, status: str) -> None:
    gen = PosterGenerator(cache_dir=cache_dir)
    pending = item(status=status, title="Ein sehr langer Titel " * 8, requested_by="Pet " * 30)
    out_path = await gen.get_or_generate(pending, None)
    assert Image.open(out_path).size == (600, 900)
    await gen.aclose()


async def test_generate_info_tile(cache_dir: Path) -> None:
    gen = PosterGenerator(cache_dir=cache_dir)
    out_path = await gen.generate_info_tile(
        item_id="sonarr-12345",
        kind="eta",
        label="ETA",
        value="12m",
    )
    assert out_path.exists()
    assert out_path.stat().st_size > 0
    img = Image.open(out_path)
    assert img.size == (600, 900)

    out_path2 = await gen.generate_info_tile(
        item_id="sonarr-12345",
        kind="eta",
        label="ETA",
        value="12m",
    )
    assert out_path == out_path2  # cache hit
    await gen.aclose()


def test_safe_id_handles_special_chars() -> None:
    safe = safe_filename_id("sonarr-12/3:45")
    assert "/" not in safe
    assert ":" not in safe


def test_human_eta_formats() -> None:
    assert human_eta(20) == "gleich fertig"
    assert human_eta(840) == "noch 14 Min."
    assert human_eta(7330) == "noch 2 Std."
    assert human_eta(3 * 86400) == "noch 3 Tage"


def test_wording_per_state() -> None:
    season = item("sonarr-1-S02", progress_percent=62, season=2, episodes=list(range(1, 14)),
                  size_total_bytes=18 * 1024**3, requested_by="Pia")
    assert headline(season) == "62 %"
    assert details(season) == ["Staffel 2 · E01–E13", "18,0 GB · für Pia"]

    asked = datetime(2026, 9, 15, 12, tzinfo=UTC)
    missing = item("seerr-req-1", "not_found", requested_by="Chris", requested_at=asked)
    assert headline(missing) == "Bisher nicht gefunden"
    assert details(missing) == ["Wir suchen weiter", "Für Chris seit 15.09."]

    dated = item("seerr-req-2", "upcoming", available_from=date(2026, 12, 29))
    assert headline(dated) == "Ab 29.12.2026"
    assert headline(item("seerr-req-3", "upcoming")) == "Noch nicht erschienen"


def test_prune_removes_only_old_posters(cache_dir: Path) -> None:
    gen = PosterGenerator(cache_dir=cache_dir)
    old, fresh = cache_dir / "old.png", cache_dir / "fresh.png"
    old.touch()
    fresh.touch()
    expired = time.time() - MAX_POSTER_AGE_SECONDS - 60
    os.utime(old, (expired, expired))

    assert gen.prune() == 1
    assert [p.name for p in cache_dir.iterdir()] == ["fresh.png"]
