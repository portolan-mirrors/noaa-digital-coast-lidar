#!/usr/bin/env python3
"""Draw the catalog icon as a 64 px PNG: a lidar point cloud over a coast,
the points coloured by height above a sea line.

No NOAA logo: NOAA's terms on the Registry of Open Data on AWS bar implying
endorsement. stac-js rejects SVG icons, hence PNG.

    uv run --no-project --with pillow==12.1.0 python tools/icon.py

Pillow is not in requirements.txt: only this one-off script needs it, and
the output is byte-identical with that version.
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "catalog" / "_assets" / "icon.png"
S = 256  # drawn at 4x, saved at 64 px
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=48, fill="#0d2b45")
# Sea: two wave bands at the bottom.
d.rectangle([12, 196, S - 13, 244], fill="#1d5c8c")
for y0, col in [(190, "#4cc9f0"), (212, "#90e0ef")]:
    pts = [(x, y0 + 7 * math.sin(x / 18)) for x in range(14, S - 13, 4)]
    d.line(pts, fill=col, width=7)
# The scanned land: rows of points whose height follows a dune and a bluff,
# coloured from low (teal) to high (amber).
ramp = ["#2a9d8f", "#8ab17d", "#e9c46a", "#f4a261", "#e76f51"]
for row in range(6):
    for col in range(11):
        x = 30 + col * 20 + (10 if row % 2 else 0)
        if x > S - 30:
            continue
        ground = 176 - 70 * math.exp(-((x - 160) / 46) ** 2) - 24 * math.exp(-((x - 64) / 30) ** 2)
        y = ground + row * 13 - 40
        if y > 182 or y < 34:
            continue
        h = (182 - y) / 148
        c = ramp[min(len(ramp) - 1, int(h * len(ramp)))]
        d.ellipse([x - 7, y - 7, x + 7, y + 7], fill=c)
OUT.parent.mkdir(parents=True, exist_ok=True)
img.resize((64, 64), Image.LANCZOS).save(OUT)
print(OUT)
