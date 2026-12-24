"""Poster generation: fetch base art, overlay progress bar + text, cache to disk.

Cache key is (item_id, progress_bucket, status) where bucket = floor(progress / 5) * 5.
That gives at most 21 PNGs per download (0, 5, 10, ..., 100), which is fine.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import time
from functools import lru_cache
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from .models import PendingItem
from .texts import accent, details, headline, human_eta

log = logging.getLogger(__name__)

_FONT_PATH = Path(__file__).parent / "fonts" / "PlusJakartaSans.ttf"

# Every progress step and request age is a new file. Posters still in use are
# re-rendered on the next poll, so anything older can go.
MAX_POSTER_AGE_SECONDS = 7 * 86400


class PosterGenerator:
    """Generates progress-overlaid posters and caches them on disk."""

    def __init__(
        self,
        cache_dir: Path,
        size: tuple[int, int] = (600, 900),
        client: httpx.AsyncClient | None = None,
        accent_color: str = "#ff00d4",
        surface_color: str = "#101820",
    ) -> None:
        self.cache_dir = cache_dir
        self.size = size
        self.accent_rgb = _hex_to_rgb(accent_color)
        self.surface_rgb = _hex_to_rgb(surface_color)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = client or httpx.AsyncClient(timeout=15.0, follow_redirects=True)
        self._owns_client = client is None
        self._art_cache: dict[str, bytes] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def prune(self) -> int:
        """Delete posters older than MAX_POSTER_AGE_SECONDS. Returns the count."""
        cutoff = time.time() - MAX_POSTER_AGE_SECONDS
        stale = [p for p in self.cache_dir.glob("*.png*") if p.stat().st_mtime < cutoff]
        for path in stale:
            path.unlink(missing_ok=True)
        return len(stale)

    async def get_or_generate(self, item: PendingItem, art_url: str | None) -> Path:
        out_path = self.cache_dir / poster_cache_key(item)
        if out_path.exists() and out_path.stat().st_size > 0:
            return out_path
        base = await self._load_base_art(item.id, art_url)
        _save_atomic(self._render(base, item), out_path)
        return out_path

    async def _load_base_art(self, item_id: str, art_url: str | None) -> Image.Image | None:
        """Fetch base poster art, None if there is none.

        Art is cached by URL so multiple items pointing at the same series
        poster only trigger one upstream fetch.
        """
        if art_url:
            cached = self._art_cache.get(art_url)
            if not cached:
                try:
                    r = await self._client.get(art_url)
                    r.raise_for_status()
                    cached = r.content
                    self._art_cache[art_url] = cached
                except httpx.HTTPError as e:
                    log.warning("Art fetch failed for %s (%s): %s", item_id, art_url, e)

            if cached:
                try:
                    img = Image.open(io.BytesIO(cached)).convert("RGB")
                    return img.resize(self.size, Image.Resampling.LANCZOS)
                except Exception as e:  # noqa: BLE001 — Pillow can throw various
                    log.warning("Art decode failed for %s: %s", item_id, e)

        return None

    def _render(self, base: Image.Image | None, item: PendingItem) -> Image.Image:
        """Artwork on top, one status block at the bottom.

        Jellyfin prints the title below every card, so it only goes onto the
        poster when there is no artwork to recognise the item by.
        """
        w, h = self.size
        unit = min(w, h) / 600.0
        pad = int(40 * unit)
        img = base or Image.new("RGB", self.size, color=self.surface_rgb)
        if item.status == "not_found":
            grey = ImageOps.grayscale(img).convert("RGB")
            img = ImageEnhance.Brightness(grey).enhance(0.6)
        img = img.convert("RGB")
        self._scrim(img)
        d = ImageDraw.Draw(img)

        if base is None:
            f_title = _font(52 * unit, 700)
            for i, line in enumerate(_wrap_title(item.title, f_title, w - 2 * pad, d, 4)):
                d.text((pad, pad + i * int(66 * unit)), line, fill=(255, 255, 255), font=f_title)

        # Bottom-up: details, headline, then bar or colour mark above it.
        y = h - pad
        f_detail = _font(33 * unit, 500)
        for line in reversed(details(item)):
            y -= int(44 * unit)
            text = _wrap_title(line, f_detail, w - 2 * pad, d, 1)[0]
            d.text((pad, y), text, fill=(200, 203, 212), font=f_detail)

        accent_rgb = self.accent_rgb if item.status == "downloading" else accent(item.status)
        text = headline(item)
        size = (76 if item.status == "downloading" else 50) * unit
        while _font(size, 700).getlength(text) > w - 2 * pad:
            size -= 2
        f_head = _font(size, 700)
        y -= int(20 * unit)
        d.text((pad, y), text, fill=(255, 255, 255), font=f_head, anchor="ls")
        if item.status == "downloading" and item.eta_seconds is not None:
            d.text((w - pad, y), human_eta(item.eta_seconds), fill=(230, 232, 238),
                   font=_font(38 * unit, 600), anchor="rs")
        y -= int(size * 0.76) + int(26 * unit)

        bar_h = int(12 * unit)
        if item.status == "downloading":
            box = [pad, y - bar_h, w - pad, y]
            d.rounded_rectangle(box, radius=bar_h // 2, fill=(70, 74, 84))
            filled = int((w - 2 * pad) * min(item.progress_percent, 100) / 100)
            if filled >= bar_h:
                box[2] = pad + filled
                d.rounded_rectangle(box, radius=bar_h // 2, fill=accent_rgb)
        else:
            d.rounded_rectangle([pad, y - bar_h, pad + int(64 * unit), y],
                                radius=bar_h // 2, fill=accent_rgb)
        return img

    def _scrim(self, img: Image.Image) -> None:
        """Darken the bottom half so the status block is readable on any artwork."""
        w, h = img.size
        scrim_h = int(h * 0.55)
        mask = Image.new("L", (1, scrim_h))
        mask.putdata([int(250 * min(1.0, (y / scrim_h) * 1.45) ** 1.3) for y in range(scrim_h)])
        img.paste(Image.new("RGB", (w, scrim_h), self.surface_rgb), (0, h - scrim_h),
                  mask.resize((w, scrim_h)))

    async def generate_info_tile(
        self,
        item_id: str,
        kind: str,
        label: str,
        value: str,
        accent: tuple[int, int, int] | None = None,
    ) -> Path:
        """Render a text tile (small label + large value): detail view and
        the note shown in an empty channel."""
        digest = hashlib.sha1(f"{label}|{value}".encode(), usedforsecurity=False).hexdigest()[:10]
        out_path = self.cache_dir / f"{safe_filename_id(item_id)}__v2__tile_{kind}_{digest}.png"
        if out_path.exists() and out_path.stat().st_size > 0:
            return out_path

        w, h = self.size
        unit = min(w, h) / 600.0
        pad = int(48 * unit)
        img = Image.new("RGB", (w, h), color=self.surface_rgb)
        d = ImageDraw.Draw(img)

        size = 84 * unit
        while True:
            f_value = _font(size, 700)
            lines = _wrap_title(value, f_value, w - 2 * pad, d, 5)
            fits = not lines[-1].endswith("…") and all(
                f_value.getlength(line) <= w - 2 * pad for line in lines
            )
            if fits or size <= 40 * unit:
                break
            size -= 4
        line_h = int(size * 1.22)
        y = (h - len(lines) * line_h) // 2
        d.rounded_rectangle(
            [pad, y - int(96 * unit), pad + int(64 * unit), y - int(84 * unit)],
            radius=int(6 * unit), fill=accent or self.accent_rgb,
        )
        d.text((pad, y - int(58 * unit)), label, fill=(170, 175, 186), font=_font(32 * unit, 500))
        for i, line in enumerate(lines):
            d.text((pad, y + i * line_h), line, fill=(255, 255, 255), font=f_value)

        _save_atomic(img, out_path)
        return out_path


def _save_atomic(img: Image.Image, out_path: Path) -> None:
    """Render to a temp file in the same dir, then rename. Prevents a
    half-written PNG from being served if the process dies mid-save (the
    >0 size check would happily return a truncated file otherwise)."""
    tmp_path = out_path.with_suffix(out_path.suffix + f".tmp.{os.getpid()}")
    try:
        img.save(tmp_path, format="PNG", optimize=True)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def poster_cache_key(item: PendingItem) -> str:
    """Cache filename for one poster state. 'v2' is the design generation: bump
    it (and the one in the plugin's VersionedId) when the layout changes."""
    bucket = int(item.progress_percent // 5) * 5
    date = f"__{item.available_from:%Y%m%d}" if item.available_from else ""
    return f"{safe_filename_id(item.id)}__v2__p{bucket:03d}__{item.status}{date}.png"


def safe_filename_id(item_id: str) -> str:
    """Sanitise item_id for safe use in a filename."""
    h = hashlib.sha1(item_id.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    return f"{item_id.replace('/', '_').replace(':', '_')[:50]}__{h}"


# Back-compat alias for tests
_safe_id = safe_filename_id


@lru_cache(maxsize=64)
def _font(size: float, weight: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(_FONT_PATH, size=round(size))
    font.set_variation_by_axes([weight])
    return font


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    s = hex_color.lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _wrap_title(
    text: str, font: ImageFont.FreeTypeFont, max_width: int, d: ImageDraw.ImageDraw, max_lines: int
) -> list[str]:
    """Word-wrap to at most max_lines; the last one ends in '…' if text is left over."""
    words = text.split()
    lines = [words.pop(0) if words else ""]
    while words:
        candidate = f"{lines[-1]} {words[0]}"
        if d.textlength(candidate, font=font) <= max_width:
            lines[-1] = candidate
        elif len(lines) < max_lines:
            lines.append(words[0])
        else:
            break
        words.pop(0)
    last = lines[-1]
    if words or d.textlength(last, font=font) > max_width:
        while last and d.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines
