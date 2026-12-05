"""More design changes placed by hand in the Tools mode (T-666 …): shapes added to or cut from the part where the
user clicks. Each returns one design edit (features._edit) in part coordinates, with exact CAD shapes (``intent``)
for the STEP write-back where the shape is a plain prism or cylinder. Pure numpy / shapely; api/design.py wraps them.

Work happens in the print frame (``PrintFrame``: the part as it lies on the bed for the chosen build direction), where
"down", "45°" and "the bed" mean what they mean on the printer.
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import Point, Polygon

from .checks import QUAD, _safe_overlay, orient
from .mesh import Mesh
from .orientation import rotation_to_z

OUT_MM = 0.2  # added pieces reach this far into the part, so the union joins them
CLICK_MM = 0.5  # a click this close to a face picks it


class PrintFrame:
    """The part as it lies on the bed for build direction ``up`` (checks.orient: centred, lowest point at z 0), with
    points and directions moved between part and print coordinates."""

    def __init__(self, mesh: Mesh, up):
        self.r = rotation_to_z(up)
        self.mesh = orient(mesh, self.r)
        pts = mesh.triangles.reshape(-1, 3) @ self.r.T
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        self.shift = np.array([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])

    def to_print(self, p) -> np.ndarray:
        return np.asarray(p, float) @ self.r.T + self.shift

    def to_part(self, p) -> np.ndarray:
        p = np.asarray(p, float)
        return ((p.reshape(-1, 3) - self.shift) @ self.r).reshape(p.shape)

    def dir_to_part(self, v) -> np.ndarray:
        return np.asarray(v, float) @ self.r


# ---------------------------------------------------------------- T-666 45° fill under a ledge

LEDGE_ANGLE_RANGE = (30.0, 60.0)  # degrees from vertical the fill's slope may lean
LEDGE_MAX_MM = 80.0  # a ledge wider than this is a floor, not a ledge: left as it is
MEET_MM = 0.3  # where fills from two sides meet (a bridge, a pocket's roof) they overlap this much


def _ceiling_at(m: Mesh, p: np.ndarray, layer_height: float):
    """The flat face looking down at the clicked point ``p`` (print frame): (height, outline) or None."""
    from .additions import ceilings

    hits = [(abs(z - p[2]), z, poly) for z, poly in ceilings(m, layer_height)
            if abs(z - p[2]) < CLICK_MM and poly.buffer(CLICK_MM).covers(Point(p[:2]))]
    return min(hits, key=lambda h: h[0])[1:] if hits else None


def _profile(v_wall: float, d: float, zc: float, z_top: float, drop: float, z_lo: float) -> list[tuple[float, float]]:
    """The fill's cross-section as (distance from the wall, height) points: flat on top, the slope rising ``drop`` mm
    per mm from the wall to the ledge's far edge at ``d``, cut off flat where it would go below the bed (``z_lo``)."""
    z_wall = zc - (d - v_wall) * drop
    if z_wall >= z_lo:
        return [(v_wall, z_top), (d, z_top), (d, zc), (v_wall, z_wall)]
    v_bed = d - (zc - z_lo) / drop
    return [(v_wall, z_top), (d, z_top), (d, zc), (v_bed, z_lo), (v_wall, z_lo)]


def _reach(ceiling: Polygon, p: np.ndarray, n: np.ndarray, anchor) -> tuple[float, bool]:
    """How far the ledge reaches from ``p`` in direction ``n`` (up to LEDGE_MAX_MM + 1), and whether the far side
    rests on the part too (a bridge or a pocket's roof: then each side fills half)."""
    from .additions import _reach as reach

    w = reach(ceiling, p, n, LEDGE_MAX_MM)
    far = Point(p + n * (w + 0.15))
    return w, w > 0 and anchor.buffer(0.3).covers(far)


def _sloped_piece(poly: Polygon, a: np.ndarray, n: np.ndarray, prof: list[tuple[float, float]], z_top: float) -> list[np.ndarray]:
    """The fill over footprint ``poly`` (trimmed to the part's outline) with its bottom following ``prof``. Split where
    the slope meets the bed, so each piece's bottom is one plane: a flat prism on the bed and the sloped piece."""
    from .additions import extrude

    vs, zs = _bottom_line(prof)
    if len(vs) == 3:  # (wall, bed), (slope foot, bed), (edge, ceiling): flat on the bed up to the slope's foot
        v_bed, t, big = vs[1], np.array([-n[1], n[0]]), LEDGE_MAX_MM * 4
        band = lambda v0, v1: Polygon([a + n * v0 - t * big, a + n * v1 - t * big, a + n * v1 + t * big, a + n * v0 + t * big])
        out = [q for g in _parts(_safe_overlay(shapely.intersection, poly, band(vs[0] - 1, v_bed + 0.05)))
               if (q := extrude(g, zs[0], z_top)) is not None]
        for g in _parts(_safe_overlay(shapely.intersection, poly, band(v_bed, vs[-1] + 1))):
            out += _under(g, lambda xy: np.interp((xy - a) @ n, vs[1:], zs[1:]), z_top)
        return out
    return _under(poly, lambda xy: np.interp((xy - a) @ n, vs, zs), z_top)


def _under(poly: Polygon, z_of, z_top: float) -> list[np.ndarray]:
    """A closed piece over ``poly``: flat top at ``z_top``, bottom at ``z_of(xy)`` (one plane), walls round it."""
    from .additions import _triangulate

    poly = shapely.geometry.polygon.orient(poly, 1.0)
    caps = _triangulate(poly)
    if caps is None:
        return []  # leave this bit unfilled rather than add a broken piece
    zf = lambda xy: np.minimum(z_of(xy), z_top)
    top = np.concatenate([caps, np.full((len(caps), 3, 1), z_top)], axis=2)
    bot_xy = caps[:, ::-1]
    bot = np.concatenate([bot_xy, zf(bot_xy)[..., None]], axis=2)
    walls = []
    for ring in [poly.exterior, *poly.interiors]:
        c = np.asarray(ring.coords)[:, :2]
        zb = zf(c)
        for i in range(len(c) - 1):
            p, q = c[i], c[i + 1]
            pt, qt, pb, qb = np.array([*p, z_top]), np.array([*q, z_top]), np.array([*p, zb[i]]), np.array([*q, zb[i + 1]])
            hp, hq = z_top - zb[i] > 1e-6, z_top - zb[i + 1] > 1e-6
            if hp and hq:
                walls += [[pb, qb, qt], [pb, qt, pt]]
            elif hp:
                walls.append([pb, qt, pt])
            elif hq:
                walls.append([pt, qb, qt])
    t = np.concatenate([bot, top, np.array(walls)]) if walls else np.concatenate([bot, top])
    vol = Mesh(t).volume()
    if abs(vol) < 1e-6:
        return []
    return [t if vol > 0 else t[:, ::-1]]


def _bottom_line(prof: list[tuple[float, float]]) -> tuple[list[float], list[float]]:
    """The bottom of a fill's cross-section as increasing distances and their heights (for np.interp)."""
    z_top = max(z for _, z in prof)
    pts = sorted({(v, z) for v, z in prof if z < z_top})
    vs, zs = [p[0] for p in pts], [p[1] for p in pts]
    return vs, zs


def _parts(geom) -> list[Polygon]:
    from .slicer import parts

    return [g for g in parts(geom, 0.01)] if not geom.is_empty else []


def _fill_volume(ceiling: Polygon, zc: float, spans) -> float:
    """The plastic (mm³) the fills add under ``ceiling`` together. Each is flat on top and its bottom follows its
    profile, so where they overlap (mitred corners, the two halves of a roof) the lowest bottom counts: summed on a
    grid of points under the ledge instead of adding up overlapping pieces."""
    lo_x, lo_y, hi_x, hi_y = ceiling.bounds
    cell = max(0.2, np.sqrt(ceiling.area) / 200)
    x, y = np.meshgrid(np.arange(lo_x + cell / 2, hi_x, cell), np.arange(lo_y + cell / 2, hi_y, cell))
    x, y = x.ravel(), y.ravel()
    shapely.prepare(ceiling)
    keep = shapely.contains_xy(ceiling, x, y)
    x, y = x[keep], y[keep]
    xy = np.column_stack([x, y])
    height = np.zeros(len(x))
    for rect, a, n, prof in spans:
        shapely.prepare(rect)
        inside = shapely.contains_xy(rect, x, y)
        vs, zs = _bottom_line(prof)
        height[inside] = np.maximum(height[inside], zc - np.interp((xy[inside] - a) @ n, vs, zs))
    return float(np.clip(height, 0.0, None).sum() * cell * cell)


def ledge_fill(mesh: Mesh, point, up, angle_deg: float = 45.0, layer_height: float = 0.2, max_overhang_deg: float = 45.0,
               edit_id: str = "hand-ledge") -> dict:
    """Fill under the flat face looking down at ``point`` (part coordinates; a ledge, an undercut's lip, a roof) with
    a slope leaning ``angle_deg`` from vertical, from the wall it sticks out of up to its edge, so it prints without
    support. Where the ledge rests on the part on both sides (a bridge, a pocket's roof) each side fills half, meeting
    in a point like a roof. A ledge too low for the whole slope gets it cut off flat on the bed. One design edit (adds
    plastic) with exact prisms for STEP when no piece had to be trimmed to the part's outline; ``warnings`` in plain
    words. Raises ValueError with the reason when there's no ledge there."""
    from .additions import _below, _lines, sweep
    from .features import _edit, _intent, _prism_shape

    frame = PrintFrame(mesh, up)
    m = frame.mesh
    p = frame.to_print(point)
    angle = float(np.clip(angle_deg, *LEDGE_ANGLE_RANGE))
    drop = 1.0 / np.tan(np.radians(angle))  # mm down per mm out
    hit = _ceiling_at(m, p, layer_height)
    if hit is None:
        if p[2] < CLICK_MM:
            raise ValueError("That face sits on the bed: click the underside of a ledge or overhang")
        raise ValueError("No flat face looking down there: click the underside of a ledge or overhang")
    zc, ceiling = hit
    below = _below(m, zc - 0.05)
    if below.is_empty:
        raise ValueError("Nothing under this ledge to fill from: it hangs free")
    anchor = below.buffer(0.1, quad_segs=QUAD)
    lines = _lines(ceiling.boundary.intersection(anchor))
    if not lines:
        raise ValueError("This ledge doesn't stick out of a wall below it: nothing to fill from")
    above = _below(m, zc + 0.05)
    outline = below
    for g in (above, ceiling):
        if not g.is_empty:
            outline = _safe_overlay(shapely.union, outline, g)
    z_lo, z_top = 0.0, zc + OUT_MM
    pieces, shapes, exact, too_wide, roofs, to_bed = [], [], True, 0.0, False, False
    spans = []  # (footprint, a, n, profile) per fill, to measure the plastic the overlapping pieces add together
    for c in lines:
        closed = np.allclose(c[0], c[-1])
        segs = []
        for a, b in zip(c[:-1], c[1:]):
            L = float(np.linalg.norm(b - a))
            if L < 0.2:
                segs.append(None)
                continue
            t = (b - a) / L
            n = np.array([-t[1], t[0]])
            mid = (a + b) / 2
            if not ceiling.contains(Point(mid + 0.3 * n)):
                n = -n
                if not ceiling.contains(Point(mid + 0.3 * n)):
                    segs.append(None)
                    continue
            reach = [_reach(ceiling, a + (b - a) * f, n, anchor) for f in (0.1, 0.5, 0.9)]
            w = min(r[0] for r in reach)
            if w > LEDGE_MAX_MM or w < 0.3:
                too_wide = max(too_wide, w) if w > LEDGE_MAX_MM else too_wide
                segs.append(None)
                continue
            both = all(r[1] for r in reach)
            roofs |= both
            d = w / 2 + MEET_MM if both else w
            segs.append((a, b, t, n, d))
        for i, s in enumerate(segs):
            if s is None:
                continue
            a, b, t, n, d = s
            ext = []  # at a corner turning away from the ledge, lengthen both fills into the gap (mitred)
            for j, sign in ((i - 1, -1), (i + 1, 1)):
                o = segs[j % len(segs)] if (closed or 0 <= j < len(segs)) else None
                if o is None or (o[3] @ t) * sign <= 0:
                    ext.append(0.0)
                    continue
                turn = np.arccos(np.clip(o[2] @ t, -1, 1))
                ext.append(d * np.tan(min(turn, np.radians(120)) / 2))
            a2, b2 = a - t * ext[0], b + t * ext[1]
            prof = _profile(-OUT_MM, d, zc, z_top, drop, z_lo)
            to_bed |= len(prof) == 5
            rect = Polygon([a2 - n * OUT_MM, b2 - n * OUT_MM, b2 + n * d, a2 + n * d])
            p3 = lambda v, z, base=a2, nn=n: np.array([*(base + nn * v), z])
            spans.append((rect, a2, n, prof))
            if outline.covers(rect):
                section = [p3(v, z) for v, z in prof]
                pieces.append(sweep(section, p3(0, 0), np.array([*b2, 0.0])))
                shapes.append(_prism_shape(frame.to_part(np.array(section)), frame.dir_to_part([*(b2 - a2), 0.0])))
            else:
                exact = False
                for g in _parts(_safe_overlay(shapely.intersection, rect, outline)):
                    pieces += _sloped_piece(g, a2, n, prof, z_top)
    if not pieces:
        raise ValueError(f"This ledge is wider than {LEDGE_MAX_MM:.0f} mm: too big to fill" if too_wide else
                         "No room to fill under this ledge")
    added = _fill_volume(ceiling, zc, spans)
    warnings = []
    if angle > max_overhang_deg + 1e-6:
        warnings.append(f"Your material hangs over about {max_overhang_deg:.0f}° cleanly: a {angle:.0f}° slope may droop or need support")
    if to_bed:
        warnings.append("The ledge is too low for the whole slope: the fill goes down to the bed. Check that nothing needs the space under it")
    if too_wide:
        warnings.append(f"Part of this ledge is wider than {LEDGE_MAX_MM:.0f} mm and stays as it is")
    if roofs:
        warnings.append("This ledge rests on the part on both sides: it gets a pointed roof from each side, which fills part of the space under it")
    title = f"{angle:.0f}° fill under this ledge"
    desc = (f"Fills under the overhang with a {angle:.0f}° slope, so it prints without support (and without support marks). "
            f"Adds about {added / 1000:.1f} cm³ of plastic.")
    pieces = [frame.to_part(q) for q in pieces]
    edit = _edit(edit_id, "hand_ledge", title, desc, pieces, op="add", param=None,
                 intent=_intent("slab", {"angle_deg": angle}, shapes) if exact else None)
    edit["warnings"] = warnings
    return edit
