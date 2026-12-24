#!/usr/bin/env python3
"""Library tiles of the two channels (coming.png, not_found.png). Run after design changes.

Same look as Jellyfin's own library tiles: dimmed picture, white title across the middle.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
W, H = 1280, 720


def tile(name, title, cards):
    """cards: progress 0..1, or None for a missing poster (outline only)."""
    img = Image.new("RGB", (W, H), (9, 13, 18))
    d = ImageDraw.Draw(img)
    cw, ch, gap = 300, 450, 40
    x = (W - len(cards) * cw - (len(cards) - 1) * gap) // 2
    top = (H - ch) // 2
    for progress in cards:
        box = [x, top, x + cw, top + ch]
        if progress is None:
            d.rounded_rectangle(box, 24, outline=(52, 62, 76), width=5)
        else:
            d.rounded_rectangle(box, 24, fill=(30, 40, 52))
            bar = [x + 30, top + ch - 58, x + cw - 30, top + ch - 40]
            d.rounded_rectangle(bar, 9, fill=(58, 68, 82))
            if progress:
                bar[2] = bar[0] + int((bar[2] - bar[0]) * progress)
                d.rounded_rectangle(bar, 9, fill=(200, 0, 166))
        x += cw + gap
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 132)
    d.text((W // 2, H // 2), title, fill=(255, 255, 255), font=font, anchor="mm")
    img.save(HERE / name, optimize=True)


tile("coming.png", "Demnächst", [1.0, 0.75, 0.4, 0.1, 0])
tile("not_found.png", "Nicht gefunden", [None] * 5)
