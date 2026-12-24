"""German wording for posters and tiles. One place, so both always agree."""

from __future__ import annotations

from datetime import datetime

from .models import PendingItem

# status → (headline, accent colour)
STATUS: dict[str, tuple[str, tuple[int, int, int]]] = {
    "downloading": ("Lädt", (255, 0, 212)),
    "queued": ("Wartet auf Download", (150, 155, 165)),
    "completed": ("Gleich da", (70, 200, 130)),
    "failed": ("Download gescheitert", (235, 80, 75)),
    "paused": ("Download hängt", (235, 170, 60)),
    "searching": ("Wird gesucht", (110, 160, 230)),
    "upcoming": ("Noch nicht erschienen", (110, 160, 230)),
    "not_found": ("Bisher nicht gefunden", (150, 155, 165)),
}


def accent(status: str) -> tuple[int, int, int]:
    return STATUS.get(status, STATUS["queued"])[1]


def headline(item: PendingItem) -> str:
    if item.status == "downloading":
        return f"{item.progress_percent:.0f} %"
    if item.status == "upcoming" and item.available_from:
        return f"Ab {item.available_from:%d.%m.%Y}"
    return STATUS.get(item.status, STATUS["queued"])[0]


def details(item: PendingItem) -> list[str]:
    """At most two short lines below the headline."""
    lines: list[str] = []
    if item.source == "seerr":
        if item.status == "upcoming":
            lines.append("Noch nicht erschienen" if item.available_from else "Noch kein Termin")
        elif item.status == "not_found":
            lines.append("Wir suchen weiter")
        if who := request_line(item.requested_by, item.requested_at):
            lines.append(who)
        return lines

    parts = [f"Staffel {item.season}"] if item.season is not None else []
    if episodes := format_episode_list(item.episodes).partition(" (")[0]:
        parts.append(episodes)
    if parts:
        lines.append(" · ".join(parts))
    size = human_size(item.size_total_bytes)
    who = f"für {item.requested_by}" if item.requested_by else None
    if last := " · ".join(p for p in (size, who) if p):
        lines.append(last)
    return lines


def request_line(who: str | None, when: datetime | None) -> str | None:
    since = f"seit {when.astimezone():%d.%m.}" if when else ""
    return (f"Für {who} {since}" if who else since.capitalize()).strip() or None


def human_eta(seconds: int) -> str:
    """Rough on purpose: a poster stays up for a whole 5 % step."""
    minutes = round(seconds / 60)
    if minutes < 1:
        return "gleich fertig"
    if minutes < 60:
        return f"noch {minutes} Min."
    hours = round(minutes / 60)
    if hours < 48:
        return f"noch {hours} Std."
    return f"noch {round(hours / 24)} Tage"


def human_size(size_bytes: int) -> str | None:
    gb = size_bytes / 1024**3
    return f"{gb:.1f} GB".replace(".", ",") if gb >= 0.1 else None


def format_episode_list(episodes: list[int]) -> str:
    """'E04' / 'E04+E05+E06' / 'E04–E10 (7 Folgen)' depending on count.

    The dense compact ranges keep the poster legible even for full-season packs."""
    if not episodes:
        return ""
    if len(episodes) == 1:
        return f"E{episodes[0]:02d}"
    if len(episodes) <= 4:
        return "+".join(f"E{e:02d}" for e in episodes)
    return f"E{episodes[0]:02d}–E{episodes[-1]:02d} ({len(episodes)} Folgen)"
