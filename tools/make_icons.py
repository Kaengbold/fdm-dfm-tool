"""Make the app icons (web/img/icon*.png, web/img/icon.svg) from the header's logo: a blue rounded square
with a darker band at the bottom (web/shell.css `.logo`, colour `--accent` in web/tokens.css).

    python tools/make_icons.py

Browsers want PNGs of 192 and 512 px to offer "Install app"; the maskable one fills the whole square, because
Android cuts it to a circle or squircle. numpy + zlib only, so no image library is needed.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parents[1] / "web" / "img"
ACCENT = (0x25, 0x63, 0xEB)  # --accent, light theme
BAND = 6 / 22  # the logo's inset shadow: 6 px of 22
SHADE = 0.18
RADIUS = 6 / 22  # --r-sm on a 22 px logo, a bit rounder so it reads at small sizes


def _png(rgba: np.ndarray) -> bytes:
    h, w, _ = rgba.shape
    raw = b"".join(b"\0" + rgba[y].tobytes() for y in range(h))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _icon(size: int, *, full_bleed: bool) -> np.ndarray:
    """4× supersampled, so the rounded corners and the band's edge are smooth."""
    n = size * 4
    c = (np.arange(n) + 0.5) / n  # 0..1
    x, y = np.meshgrid(c, c)
    if full_bleed:
        inside = np.ones((n, n), bool)
    else:
        m, r = 0.06, RADIUS * 0.88  # a small margin like other app icons; radius relative to the square
        dx = np.maximum(np.maximum(m + r - x, x - (1 - m - r)), 0)
        dy = np.maximum(np.maximum(m + r - y, y - (1 - m - r)), 0)
        inside = (x >= m) & (x <= 1 - m) & (y >= m) & (y <= 1 - m) & (dx**2 + dy**2 <= r**2)
    bottom = 1 - (0.0 if full_bleed else 0.06)
    shade = np.where(y > bottom - BAND * (bottom - (1 - bottom)), 1 - SHADE, 1.0)
    rgb = np.array(ACCENT, float)[None, None, :] * shade[..., None]
    rgba = np.dstack([rgb, inside * 255.0])
    rgba = rgba.reshape(size, 4, size, 4, 4).mean(axis=(1, 3))
    return np.round(rgba).astype(np.uint8)


def _svg() -> str:
    """Same shape for the tab (favicon): clip a full square with its band to the rounded square."""
    a = "#{:02X}{:02X}{:02X}".format(*ACCENT)
    m, s, r = 6, 88, round(RADIUS * 0.88 * 100)
    band = round(BAND * s)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            f'<clipPath id="c"><rect x="{m}" y="{m}" width="{s}" height="{s}" rx="{r}"/></clipPath>'
            f'<g clip-path="url(#c)"><rect x="{m}" y="{m}" width="{s}" height="{s}" fill="{a}"/>'
            f'<rect x="{m}" y="{m + s - band}" width="{s}" height="{band}" fill="#000" fill-opacity="{SHADE}"/></g></svg>\n')


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, size, bleed in (("icon-192.png", 192, False), ("icon-512.png", 512, False),
                              ("icon-maskable-512.png", 512, True), ("apple-touch-icon.png", 180, True)):
        (OUT / name).write_bytes(_png(_icon(size, full_bleed=bleed)))
    (OUT / "icon.svg").write_text(_svg(), encoding="utf-8", newline="\n")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
