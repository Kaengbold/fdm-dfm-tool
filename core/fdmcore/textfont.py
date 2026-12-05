"""A small single-stroke font for engraved and embossed text (T-663), made for this project (AGPL like the rest).

Capitals A–Z, digits and the signs labels need; lowercase prints as capitals. Each glyph is strokes (polylines) on a
grid with the capitals 10 units tall and the baseline at 0; ``layout`` turns a line of text into strokes in mm, centred
on the origin. Thickened to the stroke width (api: handedits.text_edit), single strokes print far better at the sizes
FDM can make than outline fonts, whose thin parts vanish.
"""

from __future__ import annotations

import numpy as np

CAP = 10.0  # units: the height of a capital
GAP = 2.0  # units between letters
SPACE = 5.0  # units: the width of a space


def _arc(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, steps: int | None = None) -> list[tuple[float, float]]:
    """An elliptic arc from angle ``a0`` to ``a1`` (degrees; a1 < a0 runs clockwise)."""
    n = steps or max(4, int(abs(a1 - a0) / 15))
    return [(cx + rx * np.cos(np.radians(a)), cy + ry * np.sin(np.radians(a))) for a in np.linspace(a0, a1, n + 1)]


def _ring(cx: float, cy: float, rx: float, ry: float) -> list[tuple[float, float]]:
    return _arc(cx, cy, rx, ry, 90, 450, 24)


# glyph: (width in units, [stroke, …]); a stroke is a list of (x, y).
GLYPHS: dict[str, tuple[float, list[list[tuple[float, float]]]]] = {
    "A": (6, [[(0, 0), (3, 10), (6, 0)], [(1.1, 3.6), (4.9, 3.6)]]),
    "B": (6, [[(0, 10), *_arc(3.8, 7.6, 2.2, 2.4, 90, -90), (0, 5.2)], [(0, 10), (0, 0)], [(0, 5.2), *_arc(4, 2.6, 2, 2.6, 90, -90), (0, 0)]]),
    "C": (6, [_arc(3.2, 5, 3.2, 5, 40, 320)]),
    "D": (6, [[(0, 0), (0, 10), (2.4, 10), *_arc(2.4, 5, 3.6, 5, 90, -90)[1:-1], (2.4, 0), (0, 0)]]),
    "E": (5.5, [[(5.5, 10), (0, 10), (0, 0), (5.5, 0)], [(0, 5.2), (4.2, 5.2)]]),
    "F": (5.5, [[(5.5, 10), (0, 10), (0, 0)], [(0, 5.2), (4.2, 5.2)]]),
    "G": (6.4, [[*_arc(3.2, 5, 3.2, 5, 40, 345), (6.3, 4.4), (3.6, 4.4)]]),
    "H": (6, [[(0, 0), (0, 10)], [(6, 0), (6, 10)], [(0, 5.2), (6, 5.2)]]),
    "I": (3, [[(1.5, 0), (1.5, 10)], [(0, 10), (3, 10)], [(0, 0), (3, 0)]]),
    "J": (5, [[(5, 10), (5, 2.5), *_arc(2.5, 2.5, 2.5, 2.5, 0, -180)[1:]]]),
    "K": (6, [[(0, 0), (0, 10)], [(6, 10), (0, 3.6)], [(2.2, 6), (6, 0)]]),
    "L": (5.5, [[(0, 10), (0, 0), (5.5, 0)]]),
    "M": (7, [[(0, 0), (0, 10), (3.5, 3.2), (7, 10), (7, 0)]]),
    "N": (6, [[(0, 0), (0, 10), (6, 0), (6, 10)]]),
    "O": (6.4, [_ring(3.2, 5, 3.2, 5)]),
    "P": (6, [[(0, 0), (0, 10), (3.6, 10), *_arc(3.6, 7.5, 2.4, 2.5, 90, -90)[1:-1], (3.6, 5), (0, 5)]]),
    "Q": (6.4, [_ring(3.2, 5, 3.2, 5), [(3.8, 2.4), (6.4, -0.6)]]),
    "R": (6, [[(0, 0), (0, 10), (3.6, 10), *_arc(3.6, 7.5, 2.4, 2.5, 90, -90)[1:-1], (3.6, 5), (0, 5)], [(3.2, 5), (6, 0)]]),
    "S": (6, [[*_arc(3, 7.5, 2.8, 2.5, 25, 270), *_arc(3, 2.5, 3, 2.5, 90, -155)[1:]]]),
    "T": (6, [[(0, 10), (6, 10)], [(3, 10), (3, 0)]]),
    "U": (6, [[(0, 10), (0, 3), *_arc(3, 3, 3, 3, 180, 360)[1:-1], (6, 3), (6, 10)]]),
    "V": (6, [[(0, 10), (3, 0), (6, 10)]]),
    "W": (8, [[(0, 10), (2, 0), (4, 7), (6, 0), (8, 10)]]),
    "X": (6, [[(0, 10), (6, 0)], [(0, 0), (6, 10)]]),
    "Y": (6, [[(0, 10), (3, 5), (6, 10)], [(3, 5), (3, 0)]]),
    "Z": (6, [[(0, 10), (6, 10), (0, 0), (6, 0)]]),
    "0": (6, [_ring(3, 5, 3, 5)]),
    "1": (5, [[(0.8, 7.8), (3, 10), (3, 0)], [(0.8, 0), (5, 0)]]),
    "2": (6, [[*_arc(3, 7.2, 3, 2.8, 160, -35), (0, 0), (6, 0)]]),
    "3": (6, [_arc(3, 7.6, 2.8, 2.4, 150, -90), _arc(3, 2.6, 3, 2.6, 90, -150)]),
    "4": (6, [[(4.6, 0), (4.6, 10), (0, 3), (6, 3)]]),
    "5": (6, [[(5.6, 10), (0.6, 10), (0.2, 5.6), *_arc(3, 3.1, 3, 3.1, 125, -150)]]),
    "6": (6, [_ring(3, 3.1, 3, 3.1), [(0.05, 3.4), (0.4, 6.2), (1.4, 8.5), (3, 9.8), (5, 10)]]),
    "7": (6, [[(0, 10), (6, 10), (2, 0)]]),
    "8": (6, [_ring(3, 7.6, 2.6, 2.4), _ring(3, 2.6, 3, 2.6)]),
    "9": (6, [_ring(3, 6.9, 3, 3.1), [(5.95, 6.6), (5.6, 3.8), (4.6, 1.5), (3, 0.2), (1, 0)]]),
    ".": (1, [[(0.5, 0), (0.5, 0.3)]]),
    ",": (1.5, [[(1, 0.6), (0, -1.6)]]),
    "-": (4.5, [[(0.5, 5), (4, 5)]]),
    "+": (5, [[(0, 5), (5, 5)], [(2.5, 2.5), (2.5, 7.5)]]),
    "=": (5, [[(0, 3.5), (5, 3.5)], [(0, 6.5), (5, 6.5)]]),
    ":": (1, [[(0.5, 0), (0.5, 0.3)], [(0.5, 6), (0.5, 6.3)]]),
    "/": (5, [[(0, 0), (5, 10)]]),
    "(": (3, [_arc(4.5, 5, 4.5, 6, 125, 235)]),
    ")": (3, [_arc(-1.5, 5, 4.5, 6, 55, -55)]),
    "#": (6, [[(1.6, 0), (2.6, 10)], [(3.6, 0), (4.6, 10)], [(0, 3.3), (6, 3.3)], [(0, 6.7), (6, 6.7)]]),
    "%": (6, [_ring(1.3, 8.6, 1.3, 1.4), _ring(4.7, 1.4, 1.3, 1.4), [(0, 0), (6, 10)]]),
    "!": (1, [[(0.5, 10), (0.5, 3)], [(0.5, 0), (0.5, 0.3)]]),
    "?": (6, [[*_arc(3, 7.4, 2.9, 2.6, 160, -60), (3, 3.6), (3, 2.8)], [(3, 0), (3, 0.3)]]),
    "'": (1, [[(0.5, 10), (0.5, 7)]]),
    '"': (3, [[(0.5, 10), (0.5, 7)], [(2.5, 10), (2.5, 7)]]),
    "°": (3, [_ring(1.5, 8.5, 1.5, 1.5)]),
    "×": (5, [[(0, 2.5), (5, 7.5)], [(0, 7.5), (5, 2.5)]]),
    "Ø": (7, [_ring(3.5, 5, 3, 5), [(0, -0.3), (7, 10.3)]]),
    "<": (5, [[(5, 8), (0, 5), (5, 2)]]),
    ">": (5, [[(0, 8), (5, 5), (0, 2)]]),
}
GLYPHS["Ø".lower()] = GLYPHS["Ø"]


def unsupported(text: str) -> list[str]:
    """The characters of ``text`` the font doesn't have (spaces are fine; lowercase is made as capitals)."""
    return sorted({c for c in text if c != " " and c.upper() not in GLYPHS and c not in GLYPHS})


def layout(text: str, height: float, min_gap_mm: float = 0.0) -> tuple[list[np.ndarray], float]:
    """Strokes (each an (n, 2) array, mm) for one line of ``text`` with capitals ``height`` mm tall, centred on the
    origin (middle of the capitals); and the line's width in mm. The space between letters is at least
    ``min_gap_mm`` (with thick strokes on small text the letters would run together). Unknown characters are skipped."""
    unit = height / CAP
    gap = max(GAP, min_gap_mm / unit)
    strokes, x = [], 0.0
    for c in text:
        if c == " ":
            x += max(SPACE, gap * 2)
            continue
        glyph = GLYPHS.get(c) or GLYPHS.get(c.upper())
        if glyph is None:
            continue
        width, lines = glyph
        strokes += [np.asarray(s, float) + [x, 0.0] for s in lines]
        x += width + gap
    total = max(x - gap, 0.0)
    return [(s - [total / 2, CAP / 2]) * unit for s in strokes], total * unit
