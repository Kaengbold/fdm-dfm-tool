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


# ---------------------------------------------------------------- helpers for tools placed on a clicked face


def ray_hits(mesh: Mesh, origin, direction) -> list[tuple[float, bool]]:
    """Where a ray from ``origin`` along ``direction`` (unit) crosses the part's surface: (distance, leaving the solid)
    pairs, nearest first (Möller–Trumbore over every triangle)."""
    t = mesh.triangles
    o, d = np.asarray(origin, float), np.asarray(direction, float)
    e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-12
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = o - t[:, 0]
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ d) * inv
    dist = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (dist > 1e-6)
    leaving = np.cross(e1, e2) @ d > 0  # the outward normal points along the ray
    k = np.flatnonzero(hit)
    k = k[np.argsort(dist[k])]
    return [(float(dist[i]), bool(leaving[i])) for i in k]


def thickness_at(mesh: Mesh, point, inward) -> float:
    """How far the part goes from the surface ``point`` along ``inward`` before the ray leaves it (mm)."""
    start = np.asarray(point, float) + np.asarray(inward, float) * 0.01
    for dist, leaving in ray_hits(mesh, start, inward):
        if leaving:
            return dist + 0.01
    return 0.0


def clicked_face(mesh: Mesh, point, what: str) -> tuple[np.ndarray, np.ndarray]:
    """The clicked spot (part coordinates) and its face's outward normal; ValueError in plain words if it's not on the
    part."""
    from .api.zones import _surface_normal

    p = np.asarray(point, float)
    n = _surface_normal(mesh, p, tol=0.2)
    if n is None:
        raise ValueError(f"Click on the part's surface where the {what} should go")
    return p, n


def _wall_round(mesh: Mesh, f: dict, z: float, r: float) -> float | None:
    """The plastic left round a hole of radius ``r`` on axis ``f`` (centre, axis) at depth ``z`` from its centre: the
    distance from the axis to the part's nearest outline there, less ``r``. None when the axis isn't in the part."""
    from .features import _frame
    from .slicer import section

    c, u, s, axis = _frame(f)
    geom = section((mesh.triangles - (c + axis * z)) @ np.stack([u, s, axis]).T, 0.0)
    centre = Point(0, 0)
    for piece in getattr(geom, "geoms", [geom]):
        if piece.is_empty or piece.geom_type != "Polygon" or not piece.contains(centre):
            continue
        return float(min(g.distance(centre) for g in [piece.exterior, *piece.interiors]) - r)
    return None


# ---------------------------------------------------------------- T-667 screw holes, inserts and nut pockets

HOLE_KINDS = ("screw", "insert", "bolt", "nut")
HOLE_FLOOR_MM = 1.0  # plastic left under a blind hole
HOLE_SIDES = 64


def hole_edit(mesh: Mesh, point, up, size: str = "M3", kind: str = "insert", depth: float | None = None,
              boss: bool = True, line_width: float = 0.42, edit_id: str = "hand-hole") -> dict:
    """A hole for a fastener at the clicked spot on a flat face, straight into the part: ``kind`` "screw" (a pilot hole
    the screw cuts its thread in, 2 × its diameter deep), "insert" (a heat-set insert's hole, its length + 0.5 mm),
    "bolt" (a clearance hole through) or "nut" (a bolt hole through with a hexagonal pocket at this face). Sizes from
    thresholds.yaml (fasteners). Where the part is too thin for a blind hole, ``boss`` adds a round boss on the back
    so the hole has its depth. ``warnings``: too little plastic round it, a sideways hole that will sag, a pocket
    whose roof bridges. Exact cylinders and the hexagon as a prism for STEP."""
    from .features import _axis_prism, _edit, _frame, _hexagon, _intent, _prism_shape, _ring_shape
    from .profile import load_data

    F = load_data("thresholds")["fasteners"]
    if not isinstance(F.get(size), dict):
        raise ValueError(f"size must be one of {[k for k, v in F.items() if isinstance(v, dict)]}")
    if kind not in HOLE_KINDS:
        raise ValueError(f"kind must be one of {HOLE_KINDS}")
    spec = F[size]
    p, n = clicked_face(mesh, point, "hole")
    axis = -n
    f = {"center": p, "axis": axis, "radius": 0.0}
    t = thickness_at(mesh, p, axis)
    if t < 0.3:
        raise ValueError("The part is too thin there for a hole")
    hole_d = {"screw": spec["pilot_mm"], "insert": spec["insert_hole_mm"]}.get(kind, spec["clearance_normal_mm"])
    r = hole_d / 2
    through = kind in ("bolt", "nut")
    need = {"screw": F["engage_d"] * spec["d"], "insert": spec["insert_length_mm"] + F["insert_extra_depth_mm"]}.get(kind)
    hole_depth = t + OUT_MM if through else float(depth) if depth else need
    need_wall = {"screw": spec["d"], "insert": 2.0}.get(kind, 2 * line_width)
    pieces, ops, shapes, warnings = [], [], [], []
    boss_len = 0.0
    up = np.asarray(up, float) / np.linalg.norm(up)
    on_bed = axis @ up < -0.7 and (p + axis * t) @ up - (mesh.triangles.reshape(-1, 3) @ up).min() < 0.05
    if not through and hole_depth + HOLE_FLOOR_MM > t:
        if boss and on_bed:  # a boss there would stand under the part and lift it off the bed
            hole_depth = max(t - HOLE_FLOOR_MM, 0.5)
            warnings.append(f"The part is only {t:.1f} mm thick here and sits on the bed behind it, so the hole is {hole_depth:.1f} mm deep "
                            f"instead of {need or depth:.1f} mm" + (": the insert would stick out. Use a shorter insert or a thicker spot" if kind == "insert" else
                                                                      ": the screw holds less. A thicker spot holds better"))
        elif boss:
            boss_len = hole_depth + HOLE_FLOOR_MM - t
            R = r + need_wall
            pieces.append(_axis_prism(f, Point(0, 0).buffer(R, HOLE_SIDES), t - OUT_MM, t + boss_len))
            ops.append("add")
            shapes.append(_ring_shape(f, 0.0, R, t - OUT_MM, t + boss_len, True))
        else:
            hole_depth = min(hole_depth, t + OUT_MM)
            warnings.append(f"The part is only {t:.1f} mm thick here: the hole goes through" if hole_depth > t else
                            f"Only {t - hole_depth:.1f} mm of plastic left under the hole")
    pieces.append(_axis_prism(f, Point(0, 0).buffer(r, HOLE_SIDES), -OUT_MM, hole_depth))
    ops.append("cut")
    shapes.append(_ring_shape(f, 0.0, r, -OUT_MM, hole_depth, False))
    pocket = None
    if kind == "nut":
        af, depth_n = spec["nut_af_mm"] + F["nut_clearance_mm"] + 0.1, spec["nut_thickness_mm"] + 0.2
        _, u, s, _ = _frame(f)
        side_up = np.array([up @ u, up @ s])
        point_up = side_up / np.linalg.norm(side_up) if np.linalg.norm(side_up) > 0.3 else None
        hexa = _hexagon(af, point_up)
        pieces.append(_axis_prism(f, hexa, -OUT_MM, depth_n))
        ops.append("cut")
        c, u, s, a = _frame(f)
        ring = np.asarray(hexa.exterior.coords)[:-1]
        shapes.append(_prism_shape(c + ring[:, :1] * u + ring[:, 1:2] * s - a * OUT_MM, a * (depth_n + OUT_MM), add=False))
        pocket = (af, depth_n)
        if depth_n + 0.6 > t:
            warnings.append(f"The part is only {t:.1f} mm thick here: the nut pocket leaves almost nothing under it")
        if n @ up < -0.7:
            warnings.append("The pocket opens downward, so its roof has to bridge round the bolt hole: the Counterbore bridge tool fixes that")
    wall = _wall_round(mesh, f, min(hole_depth, t) / 2, (pocket[0] / np.sqrt(3) if pocket else r))
    if wall is not None and wall <= 0.05:
        warnings.append("The hole breaks out of the side here: move it away from the edge")
    elif wall is not None and wall < need_wall - 1e-6:
        warnings.append(f"Only {max(wall, 0):.1f} mm of plastic round the hole: {size} {('screws' if kind == 'screw' else 'inserts' if kind == 'insert' else 'bolts')} "
                        f"want {need_wall:.1f} mm, or the side can split. Move it away from the edge")
    if abs(axis @ up) < 0.3 and hole_d >= 5.0:
        warnings.append("A sideways hole this big sags at its top: give it a teardrop top with the Teardrop tool")
    what = {"screw": f"{size} screw hole (Ø{hole_d:g} mm pilot, {hole_depth:.1f} mm deep: the screw cuts its own thread)",
            "insert": f"{size} heat-set insert hole (Ø{hole_d:g} mm, {hole_depth:.1f} mm deep)",
            "bolt": f"{size} bolt hole (Ø{hole_d:g} mm, through)",
            "nut": f"{size} bolt hole with a nut pocket ({pocket[0]:.1f} mm across the flats, {pocket[1]:.1f} mm deep)" if pocket else ""}[kind]
    title = {"screw": f"{size} screw hole", "insert": f"{size} heat-set insert hole", "bolt": f"{size} bolt hole",
             "nut": f"{size} bolt hole with nut pocket"}[kind]
    desc = what[0].upper() + what[1:] + "."
    if boss_len:
        desc += f" The part is only {t:.1f} mm thick here, so a round boss {boss_len:.1f} mm tall on the back gives the hole its depth."
    edit = _edit(edit_id, "hand_hole", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", {"diameter_mm": hole_d, "depth_mm": hole_depth}, shapes))
    if "add" in ops:
        edit["piece_ops"] = ops
    if wall is not None:
        edit["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    edit["warnings"] = warnings
    return edit


# ---------------------------------------------------------------- T-668 teardrop or flat roof for a sideways hole

ROOF_GAP_MM = 0.4  # a flat roof sits this far above the circle (Rahix, research/tools_mode_research.md)
ROOF_SHAPES = ("teardrop", "flat")
HOLE_REACH_MM = 2.0  # a click this close to a hole's wall picks the hole


def picked_hole(features: list[dict], point, what: str = "hole") -> dict:
    """The round hole whose wall is nearest the clicked ``point`` (within HOLE_REACH_MM, inside its length)."""
    from .features import accepted

    p = np.asarray(point, float)
    best, best_d = None, HOLE_REACH_MM
    for f in accepted(features):
        if f["type"] != "hole":
            continue
        c, a = np.asarray(f["center"], float), np.asarray(f["axis"], float)
        along = (p - c) @ a
        if abs(along) > f["length"] / 2 + 1.0:
            continue
        d = abs(np.linalg.norm((p - c) - along * a) - f["radius"])
        if d < best_d:
            best, best_d = f, d
    if best is None:
        raise ValueError(f"Click inside a round {what}")
    return _whole_hole(best, features)


def _whole_hole(f: dict, features: list[dict]) -> dict:
    """The hole ``f`` and every other piece of it on the same axis with the same size (a hole crossed by another
    comes in pieces) as one hole from its first end to its last."""
    from .features import accepted

    c, a, r = np.asarray(f["center"], float), np.asarray(f["axis"], float), f["radius"]
    ends = []
    for g in accepted(features):
        gc, ga = np.asarray(g["center"], float), np.asarray(g["axis"], float)
        off = (gc - c) - ((gc - c) @ a) * a
        if g["type"] == "hole" and abs(ga @ a) > 0.999 and np.linalg.norm(off) < 0.05 and abs(g["radius"] - r) < 0.05:
            mid = (gc - c) @ a
            ends += [mid - g["length"] / 2, mid + g["length"] / 2]
    lo, hi = min(ends), max(ends)
    return {**f, "center": (c + a * (lo + hi) / 2).tolist(), "length": hi - lo}


def roof_edit(mesh: Mesh, features: list[dict], point, up, shape: str = "teardrop", edit_id: str = "hand-roof") -> dict:
    """A sideways round hole (the one clicked) given a top that prints without support: ``shape`` "teardrop" (a 90°
    point, ending in a short flat a line wide, as the automatic teardrops) or "flat" (the same sides, cut off flat
    ROOF_GAP_MM above the circle: a short bridge instead of a point, keeps the hole lower). One design edit (a cut) with
    the exact prism for STEP."""
    from .features import OFF_CORNER, _edit, _intent, _prism, _prism_shape, _teardrop_profile

    if shape not in ROOF_SHAPES:
        raise ValueError(f"shape must be one of {ROOF_SHAPES}")
    f = picked_hole(features, point)
    up = np.asarray(up, float) / np.linalg.norm(up)
    axis = np.asarray(f["axis"], float)
    if abs(axis @ up) > 0.5:
        raise ValueError("This hole stands upright: it prints round without help")
    kite, half = _teardrop_profile(f, up, 45.0)
    if shape == "flat":
        c, r = np.asarray(f["center"], float), f["radius"]
        u = up - (up @ axis) * axis
        u /= np.linalg.norm(u)
        s = np.cross(axis, u)
        rt = r + OFF_CORNER
        side_k = up_k = rt / np.sqrt(2)
        apex, roof = r * np.sqrt(2), r + ROOF_GAP_MM
        w = side_k * (apex - roof) / (apex - up_k)  # where the 45° sides reach the roof's height
        kite = [c - 0.5 * r * u, c + side_k * s + up_k * u, c + w * s + roof * u, c - w * s + roof * u, c - side_k * s + up_k * u]
    d = 2 * f["radius"]
    title = f"{'Teardrop' if shape == 'teardrop' else 'Flat roof'} for the sideways Ø{d:.1f} mm hole"
    desc = ("Makes the top of the hole a 90° point, so it prints without sagging or support." if shape == "teardrop" else
            f"Gives the hole a flat top {ROOF_GAP_MM:g} mm above the circle with 45° sides: a short bridge the printer spans "
            "cleanly, and the hole stays nearly round.")
    edit = _edit(edit_id, "hand_roof", title, desc, [_prism(kite, half)], op="cut", param=None,
                 intent=_intent("teardrop", {"diameter_mm": d, "shape": shape},
                                [_prism_shape([q - half for q in kite], 2 * half, add=False)], regions=[f["region"]]))
    edit["warnings"] = ["This hole is small enough to print fine as it is"] if d < 3.0 else []
    return edit


# ---------------------------------------------------------------- T-669 45° gussets at an inside corner

GUSSET_SIZE_RANGE = (2.0, 60.0)  # mm, how far each gusset reaches along the faces
GUSSET_WALL_SHARE = 0.6  # moulding rule: ribs and gussets at most 60 % of the wall (Protolabs, research note)
MAX_GUSSETS = 20


def _on_face(mesh: Mesh, p: np.ndarray, n: np.ndarray) -> bool:
    """Is ``p`` on the part's surface, on a face looking along ``n``?"""
    from .api.zones import _surface_normal

    m = _surface_normal(mesh, p, tol=0.15)
    return m is not None and m @ n > 0.95


def _leg(mesh: Mesh, base: np.ndarray, t: np.ndarray, n: np.ndarray, want: float) -> float:
    """How far a gusset can reach from the corner along a face (direction ``t``, normal ``n``) and stay on it."""
    for k in np.linspace(1.0, 0.2, 17):
        if _on_face(mesh, base + t * want * k, n):
            return want * k
    return 0.0


def gusset_edit(mesh: Mesh, point, up, size: float = 8.0, thickness: float | None = None, count: int = 3,
                line_width: float = 0.42, max_overhang_deg: float = 45.0, edit_id: str = "hand-gussets") -> dict:
    """Triangular gussets in the inside corner nearest ``point``: ``count`` of them spread along the corner, each
    reaching ``size`` mm along both faces, ``thickness`` mm thick (default 60 % of the thinner wall, at least 2 lines).
    The sloped face is kept within ``max_overhang_deg`` of upright in build direction ``up`` (a leg is lengthened when
    it would hang over more), so they print without support. Exact prisms for STEP."""
    from .features import _edit, _intent, _prism, _prism_shape
    from .handedits import edge_chain, nearest_edge, sharp_edges

    up = np.asarray(up, float) / np.linalg.norm(up)
    size = float(np.clip(size, *GUSSET_SIZE_RANGE))
    count = int(np.clip(count, 1, MAX_GUSSETS))
    edges = sharp_edges(mesh)
    seed = nearest_edge(edges, point)
    if seed is None or not edges[seed]["concave"]:
        raise ValueError("No inside corner there: click where two faces meet inside, like a wall on a base")
    ks = edge_chain(edges, seed)
    segs = [edges[k] for k in ks]
    lengths = np.array([np.linalg.norm(e["b"] - e["a"]) for e in segs])
    d0 = (segs[0]["b"] - segs[0]["a"]) / lengths[0]
    if abs(d0 @ up) > 0.7:
        raise ValueError("This corner stands upright: gussets across it would be flat plates hanging in the air. "
                         "Use Round or chamfer an edge here instead")
    e0 = segs[0]
    walls = [thickness_at(mesh, e0["a"] * 0.5 + e0["b"] * 0.5 + e0[t] * min(size, 3.0), -e0[n]) for t, n in (("t1", "n1"), ("t2", "n2"))]
    wall = min(w for w in walls if w > 0) if any(w > 0 for w in walls) else 2 * line_width
    th = float(thickness) if thickness else max(2 * line_width, round(GUSSET_WALL_SHARE * wall, 1))
    # Spread along the corner by length: a gusset every L / count, half a gap in from the ends.
    total = float(lengths.sum())
    at = (np.arange(count) + 0.5) * total / count
    starts = np.concatenate([[0.0], np.cumsum(lengths)[:-1]])
    pieces, shapes, short, steep = [], [], False, False
    sin_max = np.sin(np.radians(max_overhang_deg))
    for s_at in at:
        i = int(np.clip(np.searchsorted(starts, s_at, side="right") - 1, 0, len(segs) - 1))
        e = segs[i]
        d = (e["b"] - e["a"]) / lengths[i]
        base = e["a"] + d * (s_at - starts[i])
        a, b = size, size
        for _ in range(12):  # lengthen the more upright leg until the sloped face hangs over no more than the material can
            p1, p2 = base + e["t1"] * a, base + e["t2"] * b
            hyp = p2 - p1
            nh = np.cross(hyp, d)
            nh /= np.linalg.norm(nh)
            if nh @ ((p1 + p2) / 2 - base) < 0:
                nh = -nh
            if nh @ up >= -sin_max - 1e-6:
                break
            if abs(e["t1"] @ up) > abs(e["t2"] @ up):
                a *= 1.15
            else:
                b *= 1.15
        else:
            steep = True
        a2, b2 = _leg(mesh, base, e["t1"], e["n1"], a), _leg(mesh, base, e["t2"], e["n2"], b)
        if a2 < 1.0 or b2 < 1.0:
            short = True
            continue
        short |= a2 < a - 1e-6 or b2 < b - 1e-6
        # Each leg reaches OUT_MM into its face and as much further along it, so a2 / b2 show on the outside.
        prof = [base - (e["n1"] + e["n2"]) * OUT_MM, base + e["t1"] * (a2 + OUT_MM) - e["n1"] * OUT_MM,
                base + e["t2"] * (b2 + OUT_MM) - e["n2"] * OUT_MM]
        half = d * th / 2
        pieces.append(_prism(prof, half))
        shapes.append(_prism_shape([q - half for q in prof], 2 * half, add=True))
    if not pieces:
        raise ValueError("The faces at this corner are too small for a gusset")
    warnings = []
    if short:
        warnings.append("Some gussets are smaller where a face ends")
    if steep:
        warnings.append("These gussets' sloped face still hangs over a lot: they may need support")
    if thickness and thickness > GUSSET_WALL_SHARE * wall + 1e-6:
        warnings.append(f"Thicker than {GUSSET_WALL_SHARE:.0%} of the {wall:.1f} mm wall: thick gussets add weight and can leave sink marks")
    if th < 2 * line_width - 1e-6:
        warnings.append(f"Thinner than 2 lines of your nozzle ({2 * line_width:.2f} mm): they may not print solid")
    count_made = len(pieces)
    title = f"{count_made} gusset{'s' if count_made > 1 else ''} in this corner"
    desc = (f"Triangles {size:.0f} mm along each face and {th:.1f} mm thick tie the two faces together: the corner bends "
            "much less and breaks far later. Their sloped face prints without support.")
    edit = _edit(edit_id, "hand_gusset", title, desc, pieces, op="add", param=None,
                 intent=_intent("rib", {"thickness_mm": th, "count": count_made}, shapes))
    edit["warnings"] = warnings
    return edit


# ---------------------------------------------------------------- T-670 mouse ears at the corners on the bed

EAR_DIAMETER_RANGE = (4.0, 30.0)  # mm
EAR_LAYERS = (1, 3)  # 1–2 layers is usual: thin enough to snap off, a third for a big part in ABS
EAR_MAX_ANGLE = 125.0  # a corner this sharp or sharper (inside angle, degrees) gets an ear, OrcaSlicer's brim-ear default
EAR_REACH_MM = 15.0  # a click this close (seen from above) to a corner on the bed picks it
EAR_SIDES = 64


def bed_corners(outline: Polygon, max_angle: float = EAR_MAX_ANGLE, detail: float = 1.0) -> np.ndarray:
    """The outside corners of a first-layer outline with an inside angle of ``max_angle`` or less: where warping
    starts. The outline is simplified by ``detail`` mm first, so a curve's many small turns are no corners."""
    ring = shapely.geometry.polygon.orient(outline, 1.0).exterior
    simple = ring.simplify(detail, preserve_topology=False)
    xy = np.asarray((simple if len(simple.coords) > 4 else ring).coords)[:-1]
    a, b = xy - np.roll(xy, 1, axis=0), np.roll(xy, -1, axis=0) - xy
    turn = np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], (a * b).sum(axis=1))  # counter-clockwise: left turns convex
    return xy[turn >= np.radians(180.0 - max_angle) - 1e-9]


def ears_edit(mesh: Mesh, point, up, diameter: float = 10.0, layers: int = 1, layer_height: float = 0.2,
              every: bool = False, edit_id: str = "hand-ears") -> dict:
    """Mouse ears: thin round pads ``diameter`` mm across and ``layers`` layers thick on the bed, centred on the sharp
    corner of the first layer nearest ``point`` (``every``: on all of them), for build direction ``up``. They hold the
    corners down where warping starts and snap off after printing. Exact cylinders for STEP; a pad that would fill a
    hole in the first layer is trimmed to stay out of it."""
    from .additions import extrude
    from .features import _axis_prism, _edit, _intent, _polygon_prism, _ring_shape
    from .slicer import parts, section

    up = np.asarray(up, float) / np.linalg.norm(up)
    d = float(np.clip(diameter, *EAR_DIAMETER_RANGE))
    n_layers = int(np.clip(layers, *EAR_LAYERS))
    h = n_layers * float(layer_height)
    fr = PrintFrame(mesh, up)
    base = parts(section(fr.mesh.triangles, min(0.5 * float(layer_height), 0.1)), min_area=0.5)
    if not base:
        raise ValueError("Nothing of the part sits on the bed in this build direction")
    corners = np.concatenate([bed_corners(p) for p in base] or [np.empty((0, 2))])
    if not len(corners):
        raise ValueError("The part has no sharp corners on the bed: its outline is round, where ears help little. "
                         "A brim in the slicer holds it all round")
    if not every:
        c = fr.to_print(point)[:2]
        dist = np.linalg.norm(corners - c, axis=1)
        if dist.min() > EAR_REACH_MM:
            raise ValueError("No corner on the bed near there: click close to a corner where the part stands on the bed")
        corners = corners[[int(dist.argmin())]]
    footprint = shapely.union_all(base)
    holes = shapely.union_all([Polygon(r) for p in base for r in p.interiors])
    holes = shapely.difference(holes, footprint) if not holes.is_empty else holes
    pieces, shapes, trimmed = [], [], 0
    for cx, cy in corners:
        disc = Point(cx, cy).buffer(d / 2, EAR_SIDES // 4)
        if not holes.is_empty and disc.intersects(holes):
            pad = shapely.difference(disc, holes)
            trimmed += 1
            for q in _parts(pad):
                prism = extrude(q, 0.0, h)
                if prism is None:
                    continue
                pieces.append(fr.to_part(prism))
                shapes.append(_polygon_prism(q, fr.to_part, 0.0, h, add=True))
            continue
        f = {"center": fr.to_part([cx, cy, 0.0]), "axis": up}
        pieces.append(_axis_prism(f, Point(0, 0).buffer(d / 2, EAR_SIDES // 4), 0.0, h))
        shapes.append(_ring_shape(f, 0.0, d / 2, 0.0, h, True))
    k = len(corners)
    warnings = []
    if trimmed:
        warnings.append("Ears near a hole are cut back so they don't cover it")
    if h > 0.6:
        warnings.append(f"{h:.1f} mm is thick for ears: they hold well but are harder to snap off cleanly")
    title = f"Mouse ear{'s' if k > 1 else ''} at {k} corner{'s' if k > 1 else ''}" if every else "Mouse ear at this corner"
    size = f"{d:g} mm across and {n_layers} layer{'s' if n_layers > 1 else ''} ({h:.2f} mm) thick on the bed"
    desc = (f"Thin round pads {size} hold the corners down" if k > 1 else f"A thin round pad {size} holds the corner down") +         f", where the part starts to lift when it cools (warping). Snap or cut {'them' if k > 1 else 'it'} off after printing."
    edit = _edit(edit_id, "hand_ears", title, desc, pieces, op="add", param=None,
                 intent=_intent("slab", {"diameter_mm": d, "height_mm": h, "count": k}, shapes))
    edit["warnings"] = warnings
    return edit


# ---------------------------------------------------------------- T-671 counterbore bridge trick

BRIDGE_KINDS = ("steps", "cover")
BRIDGE_SIDES = 64
BRIDGE_STEP_GAP_MM = 0.5  # max axial gap between the wide and narrow bores at the step
BRIDGE_MIN_STEP_MM = 0.2  # wide bore must be at least this much wider in radius than the small hole
BRIDGE_MAX_SPAN_MM = 25.0  # wider than this: warn that the bridge may still sag a little


def _pick_hole_feature(features: list[dict], point) -> dict:
    """The round hole feature nearest ``point`` (wall within HOLE_REACH_MM, or on the step ring at an end)."""
    from .features import accepted

    p = np.asarray(point, float)
    best, best_d = None, HOLE_REACH_MM
    holes = [f for f in accepted(features) if f["type"] == "hole"]
    for f in holes:
        c, a = np.asarray(f["center"], float), np.asarray(f["axis"], float)
        along = (p - c) @ a
        if abs(along) > f["length"] / 2 + 1.0:
            continue
        d = abs(np.linalg.norm((p - c) - along * a) - f["radius"])
        if d < best_d:
            best, best_d = f, d
    if best is None:
        # Clicking the middle of a wide step ring can be farther than HOLE_REACH_MM from both cylinder walls.
        best_end = CLICK_MM
        for f in holes:
            c, a = np.asarray(f["center"], float), np.asarray(f["axis"], float)
            along = (p - c) @ a
            radial = float(np.linalg.norm((p - c) - along * a))
            end_d = abs(abs(along) - f["length"] / 2)
            if radial <= f["radius"] + 0.5 and end_d < best_end:
                best, best_end = f, end_d
    if best is None:
        raise ValueError("Click inside a stepped hole (counterbore)")
    return best


def _coaxial_bores(features: list[dict], c0: np.ndarray, a: np.ndarray) -> list[dict]:
    """Every round hole on the same axis ``a`` through ``c0``, with touching same-radius pieces merged (unlike
    ``_whole_hole``, counterbores on opposite ends of a through-hole stay separate)."""
    from .features import accepted

    raw = []
    for g in accepted(features):
        if g["type"] != "hole":
            continue
        ga, gc = np.asarray(g["axis"], float), np.asarray(g["center"], float)
        if abs(ga @ a) <= 0.99:
            continue
        mid = float((gc - c0) @ a)
        xy = gc - mid * a
        if np.linalg.norm(xy - c0) >= 0.15:
            continue
        raw.append({"r": float(g["radius"]), "lo": mid - g["length"] / 2, "hi": mid + g["length"] / 2,
                    "xy": xy, "regions": [int(g["region"])]})
    raw.sort(key=lambda b: b["lo"])
    merged: list[dict] = []
    for b in raw:
        hit = next((m for m in merged if abs(m["r"] - b["r"]) < 0.05 and b["lo"] <= m["hi"] + 0.1 and m["lo"] <= b["hi"] + 0.1), None)
        if hit is None:
            merged.append(b)
            continue
        n = len(hit["regions"])
        hit["r"] = (hit["r"] * n + b["r"]) / (n + 1)
        hit["xy"] = (hit["xy"] * n + b["xy"]) / (n + 1)
        hit["lo"] = min(hit["lo"], b["lo"])
        hit["hi"] = max(hit["hi"], b["hi"])
        hit["regions"] += b["regions"]
    return merged


def _bridge_segment(cx: float, cy: float, r_outer: float, r_cut: float, angle_rad: float, n: int) -> Polygon:
    """Convex circular segment of radius ``r_outer`` past distance ``r_cut`` along ``angle_rad`` (CCW)."""
    th = float(np.arccos(r_cut / r_outer))
    ang = angle_rad + np.linspace(-th, th, n + 1)
    return Polygon(np.column_stack([cx + r_outer * np.cos(ang), cy + r_outer * np.sin(ang)]))


def _pocket_axes(pocket: Polygon, cx: float, cy: float, open_side: np.ndarray | None) -> tuple[np.ndarray, np.ndarray]:
    """Orthonormal 2D axes ``(u, v)`` for a pocket's bridge steps: ``u`` along the pocket's long / open axis so Layer 1
    bridges across the shorter wall-to-wall span ``v``."""
    rect = pocket.minimum_rotated_rectangle
    coords = np.asarray(rect.exterior.coords)[:4, :2]
    e0, e1 = coords[1] - coords[0], coords[2] - coords[1]
    l0, l1 = float(np.linalg.norm(e0)), float(np.linalg.norm(e1))
    if l0 < 1e-6 and l1 < 1e-6:
        return np.array([1.0, 0.0]), np.array([0.0, 1.0])
    u = (e0 / l0) if l0 >= l1 else (e1 / l1)
    if open_side is not None and float(u @ (open_side - np.array([cx, cy]))) < 0:
        u = -u
    return u, np.array([-u[1], u[0]])


def _pocket_depth_below(mesh_pr: Mesh, ceil_poly: Polygon, zc: float) -> float:
    """How far open space extends below the pocket ceiling ``zc`` (print frame): casts downward rays from interior
    points of ``ceil_poly`` and returns the distance to the floor (or ``zc`` when open to the bed)."""
    pts = [ceil_poly.representative_point()]
    eroded = ceil_poly.buffer(-0.2)
    if not eroded.is_empty:
        for g in _parts(eroded):
            pts.append(g.representative_point())
    down = np.array([0.0, 0.0, -1.0])
    depths = []
    for pt in pts[:6]:
        hits = [d for d, leaving in ray_hits(mesh_pr, np.array([pt.x, pt.y, zc - 0.02]), down) if not leaving and d > 0.05]
        depths.append(hits[0] + 0.02 if hits else zc)
    return float(min(depths)) if depths else float(zc)


def _pocket_bridge_edit(mesh: Mesh, features: list[dict], point, up: np.ndarray, kind: str, lh: float,
                        edit_id: str) -> dict | None:
    """Bridge steps or a 1-layer cover for a downward-facing non-round pocket (hex nut trap, rectangular pocket or
    side nut slot) whose flat ceiling opens into a smaller upright round hole above it (T-702). Returns None when no
    matching pocket sits at ``point``."""
    from .additions import extrude
    from .features import accepted, _edit, _intent, _polygon_prism
    from .slicer import parts, section

    fr = PrintFrame(mesh, up)
    p_pr = fr.to_print(point)
    # Collect upright round holes, merging touching same-radius pieces per axis (split pieces around a slot stay separate).
    seen_axes: list[tuple[np.ndarray, float]] = []
    holes: list[dict] = []
    for f in accepted(features):
        if f["type"] != "hole":
            continue
        a = np.asarray(f["axis"], float)
        a = a / np.linalg.norm(a)
        if a @ up < 0:
            a = -a
        if a @ up < 0.95:
            continue
        c0 = np.asarray(f["center"], float)
        xy = fr.to_print(c0)[:2]
        if any(np.linalg.norm(xy - prev_xy) < 0.2 and abs(f["radius"] - prev_r) < 0.05 for prev_xy, prev_r in seen_axes):
            continue
        seen_axes.append((xy, float(f["radius"])))
        for b in _coaxial_bores(features, c0, a):
            lo_z = float(fr.to_print(b["xy"] + a * b["lo"])[2])
            hi_z = float(fr.to_print(b["xy"] + a * b["hi"])[2])
            c_xy = fr.to_print(b["xy"] + a * b["lo"])[:2]
            holes.append({"cx": float(c_xy[0]), "cy": float(c_xy[1]), "r": b["r"],
                          "lo": min(lo_z, hi_z), "hi": max(lo_z, hi_z), "regions": b["regions"]})

    # Inspect candidate upright holes whose bottom sits above the bed near the click.
    cands = []
    z_eps = min(0.5 * lh, 0.1)
    for h in holes:
        if h["lo"] < 0.15:
            continue
        lat = float(np.hypot(p_pr[0] - h["cx"], p_pr[1] - h["cy"]))
        if lat > 25.0 or p_pr[2] > h["hi"] + 1.0:
            continue
        zc = h["lo"]
        above_parts = parts(section(fr.mesh.triangles, zc + z_eps), min_area=0.1)
        if not above_parts:
            continue
        solid_above = shapely.union_all(above_parts)
        below_parts = parts(section(fr.mesh.triangles, zc - z_eps), min_area=0.1)
        solid_below = shapely.union_all(below_parts) if below_parts else Polygon()
        centre_pt = Point(h["cx"], h["cy"])
        if not solid_below.is_empty and solid_below.covers(centre_pt):
            continue
        hole_disc = centre_pt.buffer(h["r"] + 0.08, 16)
        ceiling = _safe_overlay(shapely.difference, solid_above, solid_below) if not solid_below.is_empty else solid_above
        touching = [g for g in _parts(ceiling) if g.area > 0.2 and g.buffer(0.15).intersects(hole_disc)]
        if not touching:
            continue
        ceil_poly = shapely.union_all(touching)
        pocket_all = _safe_overlay(shapely.union, ceil_poly, hole_disc)
        pocket = next((g for g in _parts(pocket_all) if g.covers(centre_pt)), None)
        if pocket is None or ceil_poly.area < 0.5:
            continue
        # Must be bounded by walls below (not a free-hanging exterior ledge).
        if solid_below.is_empty:
            continue
        wall_touch = pocket.boundary.intersection(solid_below.buffer(0.15))
        if wall_touch.is_empty or wall_touch.length < 0.4 * pocket.boundary.length:
            continue
        depth = _pocket_depth_below(fr.mesh, ceil_poly, zc)
        z_floor = max(0.0, zc - depth)
        # Click must be on this pocket, its ceiling, or its coaxial bolt hole (above or below).
        in_pocket = pocket.buffer(HOLE_REACH_MM).covers(Point(p_pr[0], p_pr[1])) and z_floor - 0.5 <= p_pr[2] <= zc + 0.5
        in_hole = lat <= h["r"] + HOLE_REACH_MM and -0.5 <= p_pr[2] <= h["hi"] + 0.5
        if not (in_pocket or in_hole):
            continue
        dist_score = abs(p_pr[2] - zc) + 0.5 * lat
        cands.append((dist_score, h, pocket, ceil_poly, solid_above, solid_below, hole_disc, depth))

    if not cands:
        return None
    _, h, pocket, _ceil_poly, solid_above, solid_below, hole_disc, pocket_depth = min(cands, key=lambda x: x[0])
    cx, cy, r, zc = h["cx"], h["cy"], h["r"], h["lo"]
    n_layers = 1 if kind == "cover" else 2
    need = n_layers * lh
    if pocket_depth < need - 1e-6:
        if kind == "steps" and pocket_depth >= lh - 1e-6:
            raise ValueError(f"The pocket is only {pocket_depth:.2f} mm deep, shallower than two layers ({need:.2f} mm): "
                             "try the one-layer cover instead")
        raise ValueError(f"The pocket is only {pocket_depth:.2f} mm deep, shallower than the bridge layer ({need:.2f} mm)")

    # Classify the pocket: open to the outside (side slot) vs closed interior pocket (hex nut pocket or pocket).
    open_boundary = pocket.boundary.difference(solid_below.buffer(0.2))
    is_slot = not open_boundary.is_empty and open_boundary.length > 1.0
    open_mid = np.array([open_boundary.centroid.x, open_boundary.centroid.y]) if is_slot else None
    u, v = _pocket_axes(pocket, cx, cy, open_mid)
    simple_n = len(pocket.simplify(0.08, preserve_topology=False).exterior.coords) - 1
    is_hex = (not is_slot) and simple_n == 6
    pocket_kind = "slot" if is_slot else ("nut pocket" if is_hex else "pocket")

    # Anchor into the pocket's walls without ever protruding outside the part's footprint at zc.
    part_bound = _safe_overlay(shapely.union, solid_above, hole_disc)
    pocket_grown = _safe_overlay(shapely.intersection, pocket.buffer(OUT_MM, join_style="mitre"), part_bound)
    origin = np.array([cx, cy])
    big = float(np.hypot(pocket.bounds[2] - pocket.bounds[0], pocket.bounds[3] - pocket.bounds[1])) * 2.0 + 10.0

    def half_box(u0: float, u1: float, v0: float, v1: float) -> Polygon:
        return Polygon([
            origin + u * u0 + v * v0, origin + u * u1 + v * v0,
            origin + u * u1 + v * v1, origin + u * u0 + v * v1,
        ])

    # On an open side slot, keep the bridge local around the bolt hole (+2 mm toward the mouth) so it anchors into
    # the two side walls without unnecessarily filling a long entrance tunnel.
    if is_slot:
        pts_p = np.asarray(pocket.exterior.coords)[:, :2]
        u_max = float(((pts_p - origin) @ u).max())
        u_cap = min(u_max + OUT_MM, r + 2.0) if u_max > r + 2.2 else u_max + OUT_MM
        work_poly = _safe_overlay(shapely.intersection, pocket_grown, half_box(-big, u_cap, -big, big))
    else:
        work_poly = pocket_grown

    pieces, shapes = [], []
    if kind == "cover":
        for g in _parts(work_poly):
            prism = extrude(g, zc - lh, zc)
            if prism is None:
                continue
            pieces.append(fr.to_part(prism))
            shapes.append(_polygon_prism(g, fr.to_part, zc - lh, zc, add=True))
    else:
        strips = [
            (_safe_overlay(shapely.intersection, work_poly, half_box(-big, -r, -big, big)), zc - 2 * lh),
            (_safe_overlay(shapely.intersection, work_poly, half_box(r, big, -big, big)), zc - 2 * lh),
            (_safe_overlay(shapely.intersection, work_poly, half_box(-big, big, -big, -r)), zc - lh),
            (_safe_overlay(shapely.intersection, work_poly, half_box(-big, big, r, big)), zc - lh),
        ]
        for geom, z0 in strips:
            for g in _parts(geom):
                if g.area < 0.05:
                    continue
                prism = extrude(g, z0, zc)
                if prism is None:
                    continue
                pieces.append(fr.to_part(prism))
                shapes.append(_polygon_prism(g, fr.to_part, z0, zc, add=True))

    if not pieces:
        raise ValueError("This pocket is too narrow around the bolt hole to fit bridge steps")

    # Measure the bridge span across the pocket (along the shorter axis v).
    pts_p = np.asarray(pocket.exterior.coords)[:, :2]
    v_vals = (pts_p - origin) @ v
    span_mm = float(v_vals.max() - v_vals.min())
    d = 2.0 * r
    warnings = []
    if span_mm > BRIDGE_MAX_SPAN_MM:
        warnings.append(f"The {pocket_kind} is {span_mm:.0f} mm across, wider than a clean bridge: it may still sag a little")
    if pocket_depth - need < 0.5:
        warnings.append(f"Only {max(pocket_depth - need, 0.0):.1f} mm of the {pocket_kind}'s depth stays open: check that the nut still fits")

    if kind == "steps":
        title = f"Bridge steps for the {span_mm:.1f} mm {pocket_kind} → Ø{d:.1f} mm hole"
        desc = (f"Adds two {lh:g} mm bridge layers ({need:g} mm total) at the top of the {span_mm:.1f} mm {pocket_kind}, "
                f"narrowing it to a slot and then a square around the Ø{d:.1f} mm hole so the ceiling prints cleanly "
                f"with no clean-up. Takes {need:g} mm from the {pocket_kind}'s depth.")
    else:
        title = f"One-layer cover for the {span_mm:.1f} mm {pocket_kind} → Ø{d:.1f} mm hole"
        desc = (f"Adds a {lh:g} mm sacrificial layer across the top of the {span_mm:.1f} mm {pocket_kind} so the ceiling "
                f"bridges straight across instead of printing in mid-air. Drill or punch through the Ø{d:.1f} mm hole "
                f"after printing. Takes {lh:g} mm from the {pocket_kind}'s depth.")
    edit = _edit(edit_id, "hand_bridge", title, desc, pieces, op="add", param=None,
                 intent=_intent("slab", {"kind": kind, "pocket": pocket_kind, "span_mm": round(span_mm, 2),
                                         "narrow_mm": round(d, 2), "layer_height_mm": lh},
                                shapes, regions=sorted(h["regions"])))
    edit["warnings"] = warnings
    return edit


def bridge_edit(mesh: Mesh, point, up, kind: str = "steps", layer_height: float = 0.2,
                edit_id: str = "hand-bridge", features: list[dict] | None = None) -> dict:
    """Counterbore, nut-pocket and slot bridge trick (T-671, T-702) for an upright stepped hole or downward-facing
    hex/rectangular pocket or side slot whose wide cavity opens below a smaller round hole in build direction ``up``:
    ``kind`` "steps" adds two perpendicular 1-layer bridge strips just below the ceiling (narrowing it to a slot,
    then a square around the small hole: no clean-up), "cover" adds a single-layer sacrificial layer across the top
    of the pocket (drill or punch through after printing). Exact cylinder or prisms for STEP; refuses plain holes and
    stepped holes that face up."""
    from .additions import extrude
    from .features import _axis_prism, _edit, _intent, _polygon_prism, _ring_shape, detect_features
    from .regions import find_regions

    if kind not in BRIDGE_KINDS:
        raise ValueError(f"kind must be one of {BRIDGE_KINDS}")
    if features is None:
        features = detect_features(mesh, find_regions(mesh))
    up = np.asarray(up, float) / np.linalg.norm(up)
    lh = float(layer_height)

    best = None
    try:
        best = _pick_hole_feature(features, point)
    except ValueError:
        best = None

    if best is None:
        pocket_edit = _pocket_bridge_edit(mesh, features, point, up, kind, lh, edit_id)
        if pocket_edit is not None:
            return pocket_edit
        raise ValueError("Click inside a stepped hole (counterbore), downward nut pocket or slot")

    a = np.asarray(best["axis"], float)
    a = a / np.linalg.norm(a)
    if a @ up < 0:
        a = -a
    if a @ up < 0.95:
        raise ValueError("This hole isn't upright: the bridge trick is for an upright stepped hole whose wide part faces down")
    c0 = np.asarray(best["center"], float)
    bores = _coaxial_bores(features, c0, a)
    clicked = next((b for b in bores if int(best["region"]) in b["regions"]), None)
    down_steps, up_steps = [], []
    for w in bores:
        for n in bores:
            if w["r"] <= n["r"] + BRIDGE_MIN_STEP_MM:
                continue
            if abs(w["hi"] - n["lo"]) <= BRIDGE_STEP_GAP_MM:
                down_steps.append((w, n, 0.5 * (w["hi"] + n["lo"])))
            if abs(n["hi"] - w["lo"]) <= BRIDGE_STEP_GAP_MM:
                up_steps.append((w, n, 0.5 * (n["hi"] + w["lo"])))
    if not down_steps:
        pocket_edit = _pocket_bridge_edit(mesh, features, point, up, kind, lh, edit_id)
        if pocket_edit is not None:
            return pocket_edit
    if not down_steps and not up_steps:
        raise ValueError("This hole is the same width all the way: click a stepped hole (counterbore), downward nut pocket or slot")
    clicked_up_only = clicked is not None and any(clicked is s[0] for s in up_steps) and not any(clicked in (s[0], s[1]) for s in down_steps)
    if not down_steps or clicked_up_only:
        raise ValueError("The wide part of this hole faces up, so the step sits on solid plastic and prints fine as it is")
    cand = [s for s in down_steps if clicked in (s[0], s[1])] or down_steps
    p_along = float((np.asarray(point, float) - c0) @ a)
    wide, narrow, z_step = min(cand, key=lambda s: abs(s[2] - p_along))
    n_layers = 1 if kind == "cover" else 2
    need = n_layers * lh
    wide_depth = wide["hi"] - wide["lo"]
    if wide_depth < need - 1e-6:
        if kind == "steps" and wide_depth >= lh - 1e-6:
            raise ValueError(f"The wide part is only {wide_depth:.2f} mm deep, shallower than two layers ({need:.2f} mm): "
                             "try the one-layer cover instead")
        raise ValueError(f"The wide part is only {wide_depth:.2f} mm deep, shallower than the bridge layer ({need:.2f} mm)")
    fr = PrintFrame(mesh, up)
    cx, cy, zc = fr.to_print(wide["xy"] + a * z_step)
    R, r = wide["r"], narrow["r"]
    r_outer = R + OUT_MM  # reaches into the wide bore wall so the union joins cleanly and STEP trims to the exact cylinder
    pieces, shapes = [], []
    if kind == "cover":
        f = {"center": fr.to_part([cx, cy, zc]), "axis": up}
        pieces.append(_axis_prism(f, Point(0, 0).buffer(r_outer, BRIDGE_SIDES // 4), -lh, 0.0))
        shapes.append(_ring_shape(f, 0.0, r_outer, -lh, 0.0, True))
    else:
        th = float(np.arccos(r / r_outer))
        n_arc = max(16, int(np.ceil(2 * th / np.arccos(R / r_outer))) + 2)
        for ang, z0 in ((0.0, zc - 2 * lh), (np.pi, zc - 2 * lh), (np.pi / 2, zc - lh), (-np.pi / 2, zc - lh)):
            poly = _bridge_segment(cx, cy, r_outer, r, ang, n_arc)
            prism = extrude(poly, z0, zc)
            if prism is None:
                continue
            pieces.append(fr.to_part(prism))
            shapes.append(_polygon_prism(poly, fr.to_part, z0, zc, add=True))
    D, d = 2 * R, 2 * r
    warnings = []
    if D > BRIDGE_MAX_SPAN_MM:
        warnings.append(f"The wide bore is {D:.0f} mm across, wider than a clean bridge: it may still sag a little")
    if wide_depth - need < 0.5:
        warnings.append(f"Only {max(wide_depth - need, 0.0):.1f} mm of the counterbore's depth stays open: check that the screw head still fits")
    if kind == "steps":
        title = f"Bridge steps for the Ø{D:.1f} → Ø{d:.1f} mm counterbore"
        desc = (f"Adds two {lh:g} mm bridge layers ({need:g} mm total) at the top of the Ø{D:.1f} mm bore, narrowing it "
                f"to a slot and then a square around the Ø{d:.1f} mm hole so the step prints cleanly with no clean-up. "
                f"Takes {need:g} mm from the counterbore's depth.")
    else:
        title = f"One-layer cover for the Ø{D:.1f} → Ø{d:.1f} mm counterbore"
        desc = (f"Adds a {lh:g} mm sacrificial disc across the top of the Ø{D:.1f} mm bore so the step bridges straight "
                f"across instead of printing in mid-air. Drill or punch through the Ø{d:.1f} mm hole after printing. "
                f"Takes {lh:g} mm from the counterbore's depth.")
    edit = _edit(edit_id, "hand_bridge", title, desc, pieces, op="add", param=None,
                 intent=_intent("slab", {"kind": kind, "wide_mm": D, "narrow_mm": d, "layer_height_mm": lh},
                                shapes, regions=sorted(wide["regions"] + narrow["regions"])))
    edit["warnings"] = warnings
    return edit


# ---------------------------------------------------------------- T-672 magnet pocket

MAGNET_KINDS = ("open", "closed", "slot")
MAGNET_DIAMETER_RANGE = (2.0, 50.0)  # mm
MAGNET_HEIGHT_RANGE = (0.5, 25.0)  # mm
MAGNET_CLEARANCE_D_MM = 0.2  # press-fit clearance added to the magnet's diameter
MAGNET_CLEARANCE_H_MM = 0.1  # press-fit clearance added to the magnet's height
MAGNET_ROOF_LAYERS = 3  # layers covering a closed pocket or side slot
MAGNET_MIN_SKIN_MM = 0.6  # minimum roof / skin thickness over a covered magnet (mm)
MAGNET_FLOOR_MM = 0.6  # minimum plastic left behind a pocket (mm)
MAGNET_BUMP_LIP_MM = 0.3  # each side-slot bump reaches this far into the channel (thresholds.yaml magnet_slots)
MAGNET_BUMP_HALF_MM = 0.6  # half-length of each ramped bump along the slot (mm)
MAGNET_BUMP_FROM_POCKET_MM = 1.0  # distance from the magnet's front edge to the bump peak when room allows (mm)
MAGNET_SLOT_MIN_LENGTH_MM = 0.8  # minimum wall between the magnet's seat and the side mouth for bumps to fit (mm)
MAGNET_SLOT_LONG_MM = 15.0  # warn past this: a long tunnel to push the magnet down (thresholds.yaml magnet_slots)
MAGNET_SIDES = 64


def _pause_layer(top_z: float, layer_height: float, first_layer: float | None = None) -> tuple[int, float]:
    """1-based layer number and height (mm) of the first layer printed over a closed pocket whose ceiling sits at
    ``top_z`` (print frame), using ``first_layer`` for layer 1 and ``layer_height`` for every layer above it."""
    lh = float(layer_height)
    fl = float(first_layer) if first_layer else lh
    if top_z < fl - 1e-6:
        return 1, fl
    layer = int(np.floor((top_z - fl) / lh + 1e-6)) + 2
    return layer, fl + (layer - 1) * lh


def _face_section(mesh: Mesh, f: dict, depth: float) -> Polygon | None:
    """The 2D solid polygon containing the origin in the plane parallel to the clicked face at ``depth`` along axis."""
    from .features import _frame
    from .slicer import section

    c, u, s, axis = _frame(f)
    geom = section((mesh.triangles - (c + axis * depth)) @ np.stack([u, s, axis]).T, 0.0)
    centre = Point(0, 0)
    for piece in getattr(geom, "geoms", [geom]):
        if not piece.is_empty and piece.geom_type == "Polygon" and piece.contains(centre):
            return piece
    return None


def _slot_exit(poly: Polygon, w: float, min_length: float = MAGNET_SLOT_MIN_LENGTH_MM,
               what: str = "magnet slot") -> tuple[np.ndarray, float, float, bool]:
    """Nearest outer side direction ``d`` (unit 2D) from ``(0, 0)`` out of ``poly`` for a slot of half-width ``w``:
    returns ``(d, reach_min, reach_max, clear)`` where ``clear`` says the channel stays inside ``poly`` (no hole or
    corner cuts into it)."""
    from shapely.geometry import LineString

    coords = np.asarray(poly.exterior.coords)[:, :2]
    cands = []
    for a, b in zip(coords[:-1], coords[1:]):
        ab = b - a
        L2 = float(ab @ ab)
        if L2 < 1e-12:
            continue
        t = float(np.clip(-(a @ ab) / L2, 0.0, 1.0))
        q = a + t * ab
        dist = float(np.linalg.norm(q))
        if dist > 1e-6:
            cands.append((dist, q / dist))
    cands.sort(key=lambda item: item[0])
    dirs: list[np.ndarray] = []
    for _, d in cands:
        if not any(float(d @ prev) > 0.995 for prev in dirs):
            dirs.append(d)
    lo_x, lo_y, hi_x, hi_y = poly.bounds
    big = float(np.hypot(hi_x - lo_x, hi_y - lo_y)) * 2.0 + 10.0
    fallback = None
    for d in dirs:
        side = np.array([-d[1], d[0]])
        hits = []
        for off in (-w * 0.99, 0.0, w * 0.99):
            start = side * off
            inter = LineString([start, start + d * big]).intersection(poly.exterior)
            if inter.is_empty:
                continue
            pts = shapely.get_coordinates(inter)
            projs = (pts - start) @ d
            pos = projs[projs > 1e-4]
            if len(pos):
                hits.append(float(pos.min()))
        if len(hits) < 3:
            continue
        r_min, r_max = min(hits), max(hits)
        if r_max - r_min > 2 * w + 2.0:
            continue
        clear = False
        if r_min > w + 0.1:
            end_in = r_min - 0.05
            chan = Polygon([
                -d * w - side * w, d * end_in - side * w,
                d * end_in + side * w, -d * w + side * w,
            ])
            clear = chan.difference(poly).area < 1e-2
        item = (d, r_min, r_max, clear)
        if fallback is None:
            fallback = item
        if min_length > 0 and r_min - w < min_length - 1e-6:
            return item  # nearest side is too close (don't tunnel across the whole part instead)
        if clear:
            return item
    if fallback is None:
        raise ValueError(f"No side face found near there for a {what}")
    return fallback


def magnet_edit(mesh: Mesh, point, up, diameter: float = 6.0, height: float = 2.0, kind: str = "open",
                layer_height: float = 0.2, first_layer: float | None = None, line_width: float = 0.42,
                max_bridge_mm: float = 35.0, edit_id: str = "hand-magnet") -> dict:
    """Magnet pocket at the clicked face ``point`` (part coordinates) for a disc magnet of ``diameter`` × ``height``
    mm (adds press-fit clearance ``MAGNET_CLEARANCE_D_MM`` / ``MAGNET_CLEARANCE_H_MM``).
    ``kind``:
    - "open": cylinder open to the clicked face so the magnet presses in flush after printing.
    - "closed": hidden cylinder inside the part below the clicked face with a few layers of roof; reports the 1-based
      ``pause_layer`` and ``pause_z_mm`` where to pause and drop the magnet in, and warns when wider than a clean bridge.
    - "slot": rectangular-ended slot entering from the nearest side face parallel to the clicked face, with two small
      retention bumps (~0.3 mm) near the pocket's mouth that the magnet clicks past.
    Refuses with a plain why when the wall is too thin for the chosen kind. Exact cylinder or prism for STEP."""
    from .features import _axis_prism, _edit, _frame, _intent, _polygon_prism, _ring_shape
    from .handedits import _ear_clip, _ring_prism

    if kind not in MAGNET_KINDS:
        raise ValueError(f"kind must be one of {MAGNET_KINDS}")
    d = float(np.clip(diameter, *MAGNET_DIAMETER_RANGE))
    h = float(np.clip(height, *MAGNET_HEIGHT_RANGE))
    pocket_d = d + MAGNET_CLEARANCE_D_MM
    pocket_r = pocket_d / 2
    pocket_h = h + MAGNET_CLEARANCE_H_MM
    lh = float(layer_height)
    fl = float(first_layer) if first_layer else lh
    roof_layers = max(MAGNET_ROOF_LAYERS, int(np.ceil(MAGNET_MIN_SKIN_MM / lh - 1e-9)))
    skin = round(roof_layers * lh, 4)

    p, n = clicked_face(mesh, point, "magnet pocket")
    axis = -n
    f = {"center": p, "axis": axis, "radius": 0.0}
    t = thickness_at(mesh, p, axis)
    up = np.asarray(up, float) / np.linalg.norm(up)
    warnings: list[str] = []
    extra: dict = {}

    if kind == "open":
        need = pocket_h + MAGNET_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: an open pocket for a {h:g} mm magnet needs at least "
                             f"{need:.1f} mm ({pocket_h:.1f} mm deep plus {MAGNET_FLOOR_MM:.1f} mm behind it)")
        pieces = [_axis_prism(f, Point(0, 0).buffer(pocket_r, MAGNET_SIDES // 4), -OUT_MM, pocket_h)]
        shapes = [_ring_shape(f, 0.0, pocket_r, -OUT_MM, pocket_h, False)]
        wall = _wall_round(mesh, f, pocket_h / 2, pocket_r)
        if wall is not None and wall <= 0.05:
            warnings.append("The pocket breaks out of the side here: move it away from the edge")
        elif wall is not None and wall < 2 * line_width - 1e-6:
            warnings.append(f"Only {max(wall, 0):.1f} mm of plastic round the pocket: at least {2 * line_width:.1f} mm holds better")
        if n @ up < -0.7:
            if pocket_d > max_bridge_mm:
                warnings.append(f"This pocket opens downward and is {pocket_d:.1f} mm wide, wider than a clean bridge "
                                f"({max_bridge_mm:g} mm): its ceiling may sag")
            else:
                warnings.append("This pocket opens downward, so its flat ceiling prints as a bridge")
        elif abs(n @ up) < 0.3 and pocket_d >= 5.0:
            warnings.append("This pocket lies on its side, so its round top may sag slightly without support")
        title = f"Open magnet pocket (Ø{d:g} × {h:g} mm)"
        desc = (f"Cuts an open Ø{pocket_d:.1f} × {pocket_h:.1f} mm pocket into this face "
                f"(+{MAGNET_CLEARANCE_D_MM:g} mm diameter, +{MAGNET_CLEARANCE_H_MM:g} mm height press-fit clearance) "
                "so the magnet presses in flush after printing.")
        if wall is not None:
            extra["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    elif kind == "closed":
        need = skin + pocket_h + MAGNET_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: a closed pocket for a {h:g} mm magnet needs at least "
                             f"{need:.1f} mm ({pocket_h:.1f} mm cavity plus {skin:.1f} mm roof and {MAGNET_FLOOR_MM:.1f} mm behind it)")
        wall = _wall_round(mesh, f, skin + pocket_h / 2, pocket_r)
        if wall is None or wall <= 0.05:
            raise ValueError("Too close to the edge for a closed pocket: it would break out of the side. Move it inward or use a side slot")
        if wall < 2 * line_width - 1e-6:
            warnings.append(f"Only {wall:.1f} mm of plastic round the pocket: at least {2 * line_width:.1f} mm holds better")
        pieces = [_axis_prism(f, Point(0, 0).buffer(pocket_r, MAGNET_SIDES // 4), skin, skin + pocket_h)]
        shapes = [_ring_shape(f, 0.0, pocket_r, skin, skin + pocket_h, False)]
        fr = PrintFrame(mesh, up)
        z0 = float(fr.to_print(p + axis * skin)[2])
        z1 = float(fr.to_print(p + axis * (skin + pocket_h))[2])
        sin_a = float(np.sqrt(max(0.0, 1.0 - float(axis @ up) ** 2)))
        top_z = max(z0, z1) + pocket_r * sin_a
        pause_layer, pause_z = _pause_layer(top_z, lh, fl)
        if abs(n @ up) < 0.7:
            warnings.append("This face is on the side, so the closed pocket lies on its side and narrows at the top: "
                            "print this face up or use a side slot")
        if pocket_d > max_bridge_mm:
            warnings.append(f"The pocket is {pocket_d:.1f} mm wide, wider than a clean bridge for this material "
                            f"({max_bridge_mm:g} mm): the roof may sag onto the magnet")
        title = f"Closed magnet pocket (Ø{d:g} × {h:g} mm)"
        desc = (f"Cuts a hidden Ø{pocket_d:.1f} × {pocket_h:.1f} mm pocket {skin:.1f} mm ({roof_layers} layers) below this face "
                f"(+{MAGNET_CLEARANCE_D_MM:g} mm diameter, +{MAGNET_CLEARANCE_H_MM:g} mm height clearance). "
                f"Pause the print before layer {pause_layer} (at {pause_z:.2f} mm) to drop the magnet in, then carry on.")
        extra = {"pause_layer": int(pause_layer), "pause_z_mm": round(float(pause_z), 2),
                 "top_z_mm": round(float(top_z), 3), "roof_mm": round(float(skin), 2),
                 "wall_left_mm": round(max(0.0, float(wall)), 2)}
    else:  # side slot
        need = skin + pocket_h + MAGNET_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: a side slot for a {h:g} mm magnet needs at least "
                             f"{need:.1f} mm ({pocket_h:.1f} mm tall plus {skin:.1f} mm on this side and {MAGNET_FLOOR_MM:.1f} mm behind it)")
        poly = _face_section(mesh, f, skin + pocket_h / 2)
        if poly is None:
            raise ValueError("Click on a solid part of the face where the magnet slot should go")
        d2, reach_min, reach_max, clear = _slot_exit(poly, pocket_r)
        length = reach_min - pocket_r
        if length < MAGNET_SLOT_MIN_LENGTH_MM - 1e-6:
            raise ValueError(f"Too close to the side edge ({max(length, 0.0):.1f} mm left past the magnet): "
                             f"move the click at least {pocket_r + MAGNET_SLOT_MIN_LENGTH_MM:.1f} mm in from the edge so the retention bumps fit")
        c, u, s, ax = _frame(f)
        side2 = np.array([-d2[1], d2[0]])
        d3 = d2[0] * u + d2[1] * s
        side3 = side2[0] * u + side2[1] * s
        w = pocket_r
        lip = min(MAGNET_BUMP_LIP_MM, w * 0.25)
        bh = min(MAGNET_BUMP_HALF_MM, length * 0.35)
        bx = min(max(w + bh + 0.15, w + min(MAGNET_BUMP_FROM_POCKET_MM, length / 2)), reach_min - bh - 0.1)
        x_out = reach_max + OUT_MM
        ring2d = np.array([
            [-w, -w], [bx - bh, -w], [bx, -w + lip], [bx + bh, -w], [x_out, -w],
            [x_out, w], [bx + bh, w], [bx, w - lip], [bx - bh, w], [-w, w],
        ], float)
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the magnet slot shape there")
        to_part = lambda pts: c + pts[..., :1] * d3 + pts[..., 1:2] * side3 + pts[..., 2:3] * ax
        pieces = [to_part(_ring_prism(ring2d, caps, skin, skin + pocket_h))]
        shapes = [_polygon_prism(Polygon(ring2d), to_part, skin, skin + pocket_h, add=False)]
        if not clear:
            warnings.append("The slot runs close to another edge or hole: check that enough plastic stays round it")
        if length > MAGNET_SLOT_LONG_MM:
            warnings.append(f"The nearest side is {length:.0f} mm away: a long slot to push the magnet down")
        if abs(n @ up) > 0.7 and pocket_d > max_bridge_mm:
            warnings.append(f"The slot is {pocket_d:.1f} mm wide, wider than a clean bridge for this material "
                            f"({max_bridge_mm:g} mm): its roof may sag")
        elif abs(n @ up) <= 0.7 and abs(d3 @ up) < 0.7 and pocket_h > max_bridge_mm:
            warnings.append(f"The slot is {pocket_h:.1f} mm wide across the top, wider than a clean bridge ({max_bridge_mm:g} mm)")
        title = f"Side magnet slot (Ø{d:g} × {h:g} mm)"
        desc = (f"Cuts a {pocket_d:.1f} × {pocket_h:.1f} mm slot {skin:.1f} mm below this face, entering from the nearest side "
                f"({length:.1f} mm away), with two {lip:g} mm bumps near the mouth that the magnet clicks past — no pause or glue needed.")
        extra = {"slot_length_mm": round(float(length), 2), "bump_lip_mm": round(float(lip), 2),
                 "roof_mm": round(float(skin), 2)}

    edit = _edit(edit_id, "hand_magnet", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole" if kind != "closed" else "void",
                                {"kind": kind, "diameter_mm": pocket_d, "height_mm": pocket_h}, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-676 snap-fit clip

CLIP_KINDS = ("clip", "catch")
CLIP_LENGTH_RANGE = (5.0, 40.0)  # mm, cantilever arm length
CLIP_THICKNESS_RANGE = (1.0, 5.0)  # mm, cantilever base >= 1 mm (Hubs)
CLIP_WIDTH_RANGE = (3.0, 30.0)  # mm, arm width along the build direction
CLIP_HOOK_RANGE = (1.0, 3.0)  # mm, hook overhang >= 1 mm (Hubs)
CLIP_CLEARANCE_MM = 0.5  # mm, FDM snap-fit clearance (Hubs)
CLIP_CREST_MM = 0.6  # mm, flat land at the top of the hook
CLIP_LEAD_RATIO = 2.0  # lead-in ramp length = 2 × hook (~27° lead-in slope)
CLIP_FILLET_SEGS = 5  # polygon segments per quarter-circle root round
CLIP_CATCH_BACK_MM = 0.6  # minimum plastic behind a blind catch; thinner walls get a through-window


def _is_pla(material_id: str, material_name: str = "", based_on: str | None = None) -> bool:
    """True when the chosen filament is PLA / PLA+ (brittle for flex parts like snap clips and living hinges)."""
    base = (based_on or material_id or "").lower()
    name = (material_name or "").lower()
    return base in ("pla", "pla_plus") or "pla" in name


def clip_edit(mesh: Mesh, point, up, kind: str = "clip", length: float = 12.0, thickness: float = 1.5,
              width: float = 6.0, hook: float = 1.0, line_width: float = 0.42, material_id: str = "pla",
              material_name: str = "PLA", based_on: str | None = None, edit_id: str = "hand-clip") -> dict:
    """Snap-fit cantilever clip or its matching catch on a clicked vertical side face (T-676).
    The clip's profile lies flat in the build plate's XY plane (extruded along ``up`` by ``width``) so every layer
    runs continuously along the arm and hook with zero overhangs. Base thickness >= 1 mm, hook >= 1 mm with a lead-in
    slope, root fillet radius >= half the base thickness (Hubs). ``kind="catch"`` cuts the matching rectangular
    window or notch with 0.5 mm clearance all round the hook into the clicked side face. Refuses horizontal faces
    (where a clip would print upright and snap between layers) and warns for brittle PLA. Exact prism for STEP."""
    from .features import _edit, _intent, _polygon_prism
    from .handedits import _ear_clip, _ring_prism

    if kind not in CLIP_KINDS:
        raise ValueError(f"kind must be one of {CLIP_KINDS}")
    L = float(np.clip(length, *CLIP_LENGTH_RANGE))
    th = float(np.clip(thickness, *CLIP_THICKNESS_RANGE))
    w = float(np.clip(width, *CLIP_WIDTH_RANGE))
    hk = float(np.clip(hook, *CLIP_HOOK_RANGE))
    r_root = max(0.5 * th, 0.5)
    lead = CLIP_LEAD_RATIO * hk
    crest = CLIP_CREST_MM

    p, n = clicked_face(mesh, point, "snap-fit clip" if kind == "clip" else "snap-fit catch")
    frame = PrintFrame(mesh, up)
    p_pr = frame.to_print(p)
    n_pr = n @ frame.r.T
    if abs(n_pr[2]) > 0.3:
        if kind == "clip":
            raise ValueError("Click a side face so the clip sticks out flat along the bed: printing a clip upright "
                             "makes it snap between layers")
        raise ValueError("Click a side face where the clip locks in: the catch matches a clip printed flat along the bed")
    d_arm = np.array([n_pr[0], n_pr[1], 0.0], float)
    d_arm /= np.linalg.norm(d_arm)
    flex = np.array([-d_arm[1], d_arm[0], 0.0], float)
    z_axis = np.array([0.0, 0.0, 1.0], float)
    o_xy = np.array([p_pr[0], p_pr[1], 0.0], float)
    to_part = lambda pts: frame.to_part(o_xy + pts[..., :1] * d_arm + pts[..., 1:2] * flex + pts[..., 2:3] * z_axis)
    t_wall = thickness_at(mesh, p, -n)
    warnings: list[str] = []
    if _is_pla(material_id, material_name, based_on):
        warnings.append("PLA is brittle and tends to snap or lose its spring after a few bends: PETG, ABS or nylon "
                        "holds up much better for snap-fit clips")

    if kind == "clip":
        if t_wall < 0.5:
            raise ValueError("The wall is too thin here to anchor a snap-fit clip")
        u_lock = L - lead - crest
        if u_lock < r_root + 0.5 - 1e-6:
            min_l = r_root + lead + crest + 0.5
            raise ValueError(f"A {L:g} mm arm is too short for a {th:g} mm root and {hk:g} mm hook: "
                             f"make it at least {min_l:.1f} mm long")
        z_lo = p_pr[2] - w / 2
        if z_lo < 0.5:
            z_lo = 0.0
        z_hi = z_lo + w
        # Counter-clockwise 2D profile in (u along d_arm, v along flex): root rounds on both sides, beam, hook.
        pts = [[-OUT_MM, -(th / 2 + r_root)], [0.0, -(th / 2 + r_root)]]
        for k in range(1, CLIP_FILLET_SEGS + 1):
            ang = np.pi - (np.pi / 2) * (k / CLIP_FILLET_SEGS)
            pts.append([r_root + r_root * np.cos(ang), -(th / 2 + r_root) + r_root * np.sin(ang)])
        pts += [[L, -th / 2], [L, th / 2], [L - lead, th / 2 + hk], [u_lock, th / 2 + hk], [u_lock, th / 2], [r_root, th / 2]]
        for k in range(1, CLIP_FILLET_SEGS + 1):
            ang = -np.pi / 2 - (np.pi / 2) * (k / CLIP_FILLET_SEGS)
            pts.append([r_root + r_root * np.cos(ang), (th / 2 + r_root) + r_root * np.sin(ang)])
        pts.append([-OUT_MM, th / 2 + r_root])
        ring2d = np.array(pts, float)
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the snap-fit clip shape there")
        pieces = [to_part(_ring_prism(ring2d, caps, z_lo, z_hi))]
        shapes = [_polygon_prism(Polygon(ring2d), to_part, z_lo, z_hi, add=True)]
        if z_lo > 0.2:
            warnings.append(f"The clip starts {z_lo:.1f} mm above the bed, so its underside will need support: "
                            "click lower near the bed to print it flat on the plate")
        if z_hi > frame.mesh.bounds()[1][2] + 0.1:
            warnings.append("The clip is taller than this wall: reduce its width or click a taller side face")
        if th < 2 * line_width - 1e-6:
            warnings.append(f"Thinner than 2 nozzle lines ({2 * line_width:.2f} mm): the arm may print weak or hollow")
        strain = 1.5 * th * hk / (u_lock ** 2)
        if strain > 0.045:
            warnings.append("This arm is short and thick for its hook: it may feel very stiff or snap when clipped. "
                            "Make the arm longer or thinner")
        hits = ray_hits(frame.mesh, np.array([p_pr[0], p_pr[1], (z_lo + z_hi) / 2]) + d_arm * 0.1, d_arm)
        if hits and hits[0][0] < L:
            warnings.append("Another part of the model sits in front of this clip: check that the arm has room to flex")
        title = f"Snap-fit clip ({L:g} × {w:g} mm)"
        desc = (f"Adds a {L:g} mm cantilever clip ({th:g} mm thick, {w:g} mm wide, {hk:g} mm hook with lead-in slope "
                f"and {r_root:g} mm root rounds) flat along the bed so the layers run along the arm.")
        op = "add"
        params = {"kind": "clip", "length_mm": L, "thickness_mm": th, "width_mm": w, "hook_mm": hk, "root_radius_mm": r_root}
        extra = {"arm_dir": frame.dir_to_part(d_arm).tolist(), "root_radius_mm": round(float(r_root), 3),
                 "z_lo_mm": round(float(z_lo), 3), "z_hi_mm": round(float(z_hi), 3)}
    else:
        if t_wall < 0.8:
            raise ValueError("The wall is too thin here for a snap-fit catch")
        head_len = crest + lead
        catch_len = head_len + 2 * CLIP_CLEARANCE_MM
        catch_w = w + 2 * CLIP_CLEARANCE_MM
        need_depth = hk + CLIP_CLEARANCE_MM
        through = t_wall <= need_depth + CLIP_CATCH_BACK_MM + 1e-6
        cut_depth = t_wall + OUT_MM if through else need_depth
        z_lo = p_pr[2] - catch_w / 2
        if z_lo < 0.5:
            z_lo = 0.0
        z_hi = z_lo + catch_w
        ring2d = np.array([
            [-cut_depth, -catch_len / 2], [OUT_MM, -catch_len / 2],
            [OUT_MM, catch_len / 2], [-cut_depth, catch_len / 2],
        ], float)
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the snap-fit catch shape there")
        pieces = [to_part(_ring_prism(ring2d, caps, z_lo, z_hi))]
        shapes = [_polygon_prism(Polygon(ring2d), to_part, z_lo, z_hi, add=False)]
        title = f"Snap-fit catch ({catch_len:.1f} × {catch_w:.1f} mm)"
        kind_word = "window through this wall" if through else f"{need_depth:.1f} mm deep notch into this face"
        desc = (f"Cuts a matching {catch_len:.1f} × {catch_w:.1f} mm {kind_word} "
                f"(+{CLIP_CLEARANCE_MM:g} mm clearance all round the {hk:g} mm hook).")
        op = "cut"
        params = {"kind": "catch", "catch_length_mm": catch_len, "catch_width_mm": catch_w,
                  "depth_mm": need_depth, "through": through}
        extra = {"through": through, "depth_mm": round(float(t_wall if through else need_depth), 3)}

    edit = _edit(edit_id, "hand_clip", title, desc, pieces, op=op, param=None,
                 intent=_intent("slab" if op == "add" else "hole", params, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-678 living hinge

HINGE_DIRECTIONS = ("auto", "x", "y")
HINGE_GAP_RANGE = (1.0, 4.0)  # mm, fold slot width
HINGE_LAYERS = 2  # bottom strip thickness in layers (lies flat on the bed)
HINGE_ALLOWED_MATERIALS = ("petg", "pa_cf", "tpu_95a")


def _hinge_material_ok(material_id: str, material_name: str = "", based_on: str | None = None) -> bool:
    """True when the filament is flexible enough for a living hinge (PETG, nylon, or TPU)."""
    base = (based_on or material_id or "").lower()
    name = (material_name or "").lower()
    if base in HINGE_ALLOWED_MATERIALS:
        return True
    if _is_pla(material_id, material_name, based_on):
        return False
    return any(tok in name for tok in ("petg", "nylon", "tpu"))


def _segment_through(poly: Polygon, origin_xy: np.ndarray, direction_xy: np.ndarray) -> tuple[float, float] | None:
    """Contiguous interval ``(s_lo, s_hi)`` along ``origin_xy + s * direction_xy`` inside ``poly`` containing ``s = 0``."""
    from shapely.geometry import LineString

    lo_x, lo_y, hi_x, hi_y = poly.bounds
    big = float(np.hypot(hi_x - lo_x, hi_y - lo_y)) * 2.0 + 10.0
    line = LineString([origin_xy - direction_xy * big, origin_xy + direction_xy * big])
    inter = poly.intersection(line)
    if inter.is_empty:
        return None
    segs = [g for g in getattr(inter, "geoms", [inter]) if g.geom_type == "LineString" and g.length > 1e-4]
    if not segs:
        return None
    best = min(segs, key=lambda g: g.distance(Point(origin_xy)))
    if best.distance(Point(origin_xy)) > 0.6:
        return None
    pts = np.asarray(best.coords)[:, :2]
    projs = (pts - origin_xy) @ direction_xy
    return float(projs.min()), float(projs.max())


def hinge_edit(mesh: Mesh, point, up, gap: float = 1.5, direction: str = "auto", layer_height: float = 0.2,
               first_layer: float | None = None, material_id: str = "petg", material_name: str = "PETG",
               based_on: str | None = None, fibre_kind: str | None = None, edit_id: str = "hand-hinge") -> dict:
    """Living hinge across a flat part lying on the bed (T-678): cuts a ``gap`` mm wide slot along the fold line
    through ``point`` (part coordinates) across the part's full extent, leaving a flat 2-layer strip on the bed
    (``2 × layer_height``) joining the two halves. Only offered for PETG, nylon or TPU (PLA and other brittle
    materials are refused with a plain explanation). Refuses spots not lying flat on the bed. Exact prism for STEP."""
    from .features import _edit, _intent, _polygon_prism
    from .handedits import _ear_clip, _ring_prism
    from .slicer import parts, section

    if direction not in HINGE_DIRECTIONS:
        raise ValueError(f"direction must be one of {HINGE_DIRECTIONS}")
    if not _hinge_material_ok(material_id, material_name, based_on):
        if _is_pla(material_id, material_name, based_on):
            raise ValueError("A living hinge won't last in PLA: PLA is brittle and cracks after a few bends. "
                             "Switch to PETG, nylon or TPU, or use the Print-in-place hinge tool instead")
        raise ValueError(f"A living hinge is only offered for PETG, nylon or TPU ({material_name} is too stiff "
                         "and cracks when folded repeatedly). Switch material at the top of Tools, or use the "
                         "Print-in-place hinge tool instead")
    w_gap = float(np.clip(gap, *HINGE_GAP_RANGE))
    lh = float(layer_height)
    fl = float(first_layer) if first_layer else lh
    hinge_h = round(fl + (HINGE_LAYERS - 1) * lh, 4)

    p, _n = clicked_face(mesh, point, "living hinge")
    frame = PrintFrame(mesh, up)
    p_pr = frame.to_print(p)
    bed_z = min(0.5 * lh, 0.1)
    base_polys = parts(section(frame.mesh.triangles, bed_z), min_area=0.5)
    pt2 = Point(p_pr[0], p_pr[1])
    base_poly = next((g for g in base_polys if g.buffer(0.5).covers(pt2)), None)
    if base_poly is None:
        raise ValueError("This spot isn't lying flat on the bed: a living hinge must sit flat on the print bed so "
                         "the 2-layer strip prints continuously across the fold")

    # Verify solid material rises above the 2-layer hinge strip at this spot.
    above_polys = parts(section(frame.mesh.triangles, hinge_h + 0.15), min_area=0.1)
    if not any(g.buffer(0.5).covers(pt2) for g in above_polys):
        raise ValueError(f"The part is already only {hinge_h:.2f} mm thick (2 layers) here: nothing above the hinge "
                         "strip to cut free")

    # Choose the fold line direction in print-frame XY: explicit X/Y, or auto across the shorter span so a lid folds.
    origin_xy = p_pr[:2].copy()
    if direction == "x":
        d2 = np.array([1.0, 0.0])
    elif direction == "y":
        d2 = np.array([0.0, 1.0])
    else:
        seg_x = _segment_through(base_poly, origin_xy, np.array([1.0, 0.0]))
        seg_y = _segment_through(base_poly, origin_xy, np.array([0.0, 1.0]))
        len_x = (seg_x[1] - seg_x[0]) if seg_x else float("inf")
        len_y = (seg_y[1] - seg_y[0]) if seg_y else float("inf")
        d2 = np.array([1.0, 0.0]) if len_x < len_y - 1e-3 else np.array([0.0, 1.0])

    seg = _segment_through(base_poly, origin_xy, d2)
    if seg is None or seg[1] - seg[0] < 2.0:
        raise ValueError("The part is too narrow along this line for a living hinge")
    s_lo, s_hi = seg
    perp2 = np.array([-d2[1], d2[0]])
    half_gap = w_gap / 2.0
    if not (base_poly.covers(Point(origin_xy + perp2 * (half_gap + 0.5)))
            and base_poly.covers(Point(origin_xy - perp2 * (half_gap + 0.5)))):
        raise ValueError("Click inside the flat part away from the edge so plastic stays on both sides of the fold line")

    # Local plate thickness at the clicked spot (for helpful warnings) and top of the cut slot.
    hits_up = ray_hits(frame.mesh, np.array([p_pr[0], p_pr[1], bed_z]), np.array([0.0, 0.0, 1.0]))
    local_h = (bed_z + hits_up[0][0]) if hits_up else float(frame.mesh.bounds()[1][2])
    z_top = float(frame.mesh.bounds()[1][2]) + OUT_MM

    line_dir = np.array([d2[0], d2[1], 0.0], float)
    perp = np.array([perp2[0], perp2[1], 0.0], float)
    z_axis = np.array([0.0, 0.0, 1.0], float)
    o_xy = np.array([p_pr[0], p_pr[1], 0.0], float)
    to_part = lambda pts: frame.to_part(o_xy + pts[..., :1] * line_dir + pts[..., 1:2] * perp + pts[..., 2:3] * z_axis)

    ring2d = np.array([
        [s_lo - OUT_MM, -half_gap], [s_hi + OUT_MM, -half_gap],
        [s_hi + OUT_MM, half_gap], [s_lo - OUT_MM, half_gap],
    ], float)
    caps = _ear_clip(ring2d)
    if caps is None:
        raise ValueError("Could not build the living hinge slot shape there")
    pieces = [to_part(_ring_prism(ring2d, caps, hinge_h, z_top))]
    shapes = [_polygon_prism(Polygon(ring2d), to_part, hinge_h, z_top, add=False)]

    warnings: list[str] = []
    if fibre_kind:
        warnings.append("Fibre-filled nylon is stiffer than plain nylon and fatigues sooner: plain nylon (PA12), "
                        "PETG or TPU lasts for many more folds")
    if hinge_h > 0.5:
        warnings.append(f"Two layers at this layer height is {hinge_h:.2f} mm thick: a 0.2 mm layer height makes a "
                        "thinner, easier-folding hinge")
    if local_h > 10.0:
        warnings.append(f"The part is {local_h:.1f} mm thick here: fold the hinge open away from the slot, or widen "
                        "the gap if the top edges need to fold toward each other")

    span_mm = s_hi - s_lo
    title = f"Living hinge ({w_gap:g} mm gap, {hinge_h:.2f} mm strip)"
    desc = (f"Cuts a {w_gap:g} mm wide fold slot across {span_mm:.1f} mm of the part, leaving a {HINGE_LAYERS}-layer "
            f"({hinge_h:.2f} mm) flat strip on the bed so the lid bends cleanly.")
    edit = _edit(edit_id, "hand_hinge", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", {"gap_mm": w_gap, "strip_mm": hinge_h, "span_mm": span_mm}, shapes))
    edit["warnings"] = warnings
    edit.update({"strip_mm": hinge_h, "span_mm": round(float(span_mm), 2), "gap_mm": w_gap,
                 "line_dir": frame.dir_to_part(line_dir).tolist()})
    return edit


# ---------------------------------------------------------------- T-700 captive hex nut slot from the side

NUT_SLOT_MIN_COVER_MM = 0.8  # minimum plastic on each side of the slot along the bolt (4 layers at 0.2 mm)
NUT_SLOT_WARN_COVER_MM = 1.2  # thinner cover over a pulled nut gets a plain warning


def nut_slot_edit(mesh: Mesh, point, up, size: str = "M3", depth: float | None = None,
                  line_width: float = 0.42, max_bridge_mm: float = 35.0,
                  edit_id: str = "hand-nut-slot") -> dict:
    """Captive hex nut slot entering from the nearest side edge (T-700): cuts a bolt clearance through-hole at
    ``point`` (part coordinates, on a flat face) and a horizontal hex-backed slot partway down the bolt axis
    (``depth`` mm from the clicked face, or centred in the wall when None), reusing ``_slot_exit``. Sizes come
    from ``thresholds.yaml["fasteners"]`` (ISO 273 medium clearance, ISO 4032 hex nuts + ``nut_slot_extra_mm``
    0.3 mm from Voron Design). Exact cylinder + prism for STEP."""
    from .features import _axis_prism, _edit, _frame, _intent, _polygon_prism, _ring_shape
    from .handedits import _ear_clip, _ring_prism
    from .profile import load_data

    F = load_data("thresholds")["fasteners"]
    if not isinstance(F.get(size), dict):
        raise ValueError(f"size must be one of {[k for k, v in F.items() if isinstance(v, dict)]}")
    spec = F[size]
    extra_mm = float(F["nut_slot_extra_mm"])
    bolt_d = float(spec["clearance_normal_mm"])
    r = bolt_d / 2.0
    slot_w = float(spec["nut_af_mm"]) + extra_mm
    slot_h = float(spec["nut_thickness_mm"]) + extra_mm
    w = slot_w / 2.0
    r_hex = slot_w / np.sqrt(3.0)  # centre-to-corner radius of the hex nut seat

    p, n = clicked_face(mesh, point, "nut slot")
    axis = -n
    f = {"center": p, "axis": axis, "radius": 0.0}
    t = thickness_at(mesh, p, axis)
    need = slot_h + 2.0 * NUT_SLOT_MIN_COVER_MM
    if t < need - 1e-6:
        raise ValueError(f"The wall is only {t:.1f} mm thick here: a {size} side nut slot needs at least "
                         f"{need:.1f} mm ({slot_h:.1f} mm slot plus {NUT_SLOT_MIN_COVER_MM:.1f} mm of plastic on each side)")
    max_depth = t - slot_h - NUT_SLOT_MIN_COVER_MM
    if depth is None:
        slot_z0 = round((t - slot_h) / 2.0, 3)
    else:
        slot_z0 = float(depth)
        if slot_z0 < NUT_SLOT_MIN_COVER_MM - 1e-6 or slot_z0 > max_depth + 1e-6:
            raise ValueError(f"Depth {slot_z0:.1f} mm leaves too little plastic on one side of the {size} nut: "
                             f"use between {NUT_SLOT_MIN_COVER_MM:.1f} and {max_depth:.1f} mm here")
    slot_z1 = slot_z0 + slot_h

    poly = _face_section(mesh, f, slot_z0 + slot_h / 2.0)
    if poly is None:
        raise ValueError("Click on a solid part of the face where the nut slot should go")
    d2, reach_min, reach_max, clear = _slot_exit(poly, w, min_length=0.0, what="nut slot")
    if reach_min < r_hex - 1e-6:
        raise ValueError(f"Too close to the side edge ({reach_min:.1f} mm from the edge): move the click at least "
                         f"{r_hex:.1f} mm in so the {size} nut sits fully inside the part")

    c, u, s, ax = _frame(f)
    side2 = np.array([-d2[1], d2[0]])
    d3 = d2[0] * u + d2[1] * s
    side3 = side2[0] * u + side2[1] * s
    x_out = reach_max + OUT_MM
    # Hex-backed channel (CCW): two flats along ±w stop the nut spinning, back two angled flats stop it on the bolt axis.
    ring2d = np.array([
        [-r_hex, 0.0], [-r_hex / 2.0, -w], [x_out, -w], [x_out, w], [-r_hex / 2.0, w],
    ], float)
    caps = _ear_clip(ring2d)
    if caps is None:
        raise ValueError("Could not build the nut slot shape there")
    to_part = lambda pts: c + pts[..., :1] * d3 + pts[..., 1:2] * side3 + pts[..., 2:3] * ax

    pieces = [
        _axis_prism(f, Point(0, 0).buffer(r, HOLE_SIDES), -OUT_MM, t + OUT_MM),
        to_part(_ring_prism(ring2d, caps, slot_z0, slot_z1)),
    ]
    shapes = [
        _ring_shape(f, 0.0, r, -OUT_MM, t + OUT_MM, False),
        _polygon_prism(Polygon(ring2d), to_part, slot_z0, slot_z1, add=False),
    ]

    up = np.asarray(up, float) / np.linalg.norm(up)
    warnings: list[str] = []
    if not poly.contains(Point(-d2 * (r_hex + 0.05))):
        warnings.append("The back of the nut slot breaks out of the edge here: move the click further from the edge")
    elif not poly.contains(Point(-d2 * (r_hex + 2.0 * line_width))):
        warnings.append(f"Less than {2.0 * line_width:.1f} mm of plastic behind the nut seat: move it away from the edge")
    if not clear:
        warnings.append("The slot runs close to another edge or hole: check that enough plastic stays round it")
    slot_len = reach_min - r_hex
    if slot_len > MAGNET_SLOT_LONG_MM:
        warnings.append(f"The nearest side is {reach_min:.0f} mm away: a long slot to push the nut down")
    cover_min = min(slot_z0, t - slot_z1)
    if cover_min < NUT_SLOT_WARN_COVER_MM - 1e-6:
        warnings.append(f"Only {cover_min:.1f} mm of plastic over the nut slot: a thicker wall holds bolt pull better")
    if abs(axis @ up) > 0.7:
        warnings.append("The bolt hole starts above the slot's flat ceiling: add bridge steps with the Counterbore bridge tool so it prints cleanly")
        if slot_w > max_bridge_mm:
            warnings.append(f"The slot is {slot_w:.1f} mm wide, wider than a clean bridge ({max_bridge_mm:g} mm): its ceiling may sag")
    elif abs(axis @ up) < 0.3 and bolt_d >= 5.0:
        warnings.append("A sideways bolt hole this big sags at its top: give it a teardrop top with the Teardrop tool")

    title = f"{size} side nut slot"
    desc = (f"Cuts a Ø{bolt_d:g} mm bolt hole through and a {slot_w:.1f} × {slot_h:.1f} mm hex nut slot {slot_z0:.1f} mm "
            f"below this face, entering from the nearest side ({reach_min:.1f} mm away) so the nut slides in and can't turn.")
    edit = _edit(edit_id, "hand_nut_slot", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", {"size": size, "diameter_mm": bolt_d, "slot_width_mm": slot_w,
                                         "slot_height_mm": slot_h, "depth_mm": slot_z0}, shapes))
    edit["warnings"] = warnings
    edit.update({"slot_width_mm": round(slot_w, 2), "slot_height_mm": round(slot_h, 2),
                 "depth_mm": round(slot_z0, 2), "reach_mm": round(float(reach_min), 2)})
    return edit


# ---------------------------------------------------------------- T-701 elephant-foot chamfer on all bottom edges

FOOT_CHAMFER_RANGE = (0.2, 1.5)  # mm, matches features.PARAMS["foot_chamfer_mm"]


def foot_chamfer_edit(mesh: Mesh, up, size: float = 0.5, holes: bool = True, profile=None,
                      region: np.ndarray | None = None, edit_id: str = "hand-foot-chamfer") -> dict:
    """One-click 45° elephant-foot chamfer along all bottom edges on the bed in build direction ``up`` (T-701).
    Reuses ``features._foot_chamfer`` for the mesh cutters (default 0.5 mm, range 0.2–1.5 mm, matching
    ``features.PARAMS['foot_chamfer_mm']``; ``holes=False`` chamfers only the outer perimeter) and builds an exact
    ``chamfer`` intent over the matching bottom CAD edges so STEP write-back applies ``BRepFilletAPI_MakeChamfer``."""
    from shapely.geometry import LineString

    from .features import _foot_chamfer
    from .handedits import _edge_intent, sharp_edges
    from .profile import Profile
    from .slicer import parts, section

    sz = float(np.clip(size, *FOOT_CHAMFER_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up_v)
    base = parts(section(fr.mesh.triangles, min(0.5 * float(prof.layer_height), 0.1)), min_area=0.5)
    if not base:
        raise ValueError("Nothing of the part sits flat on the bed in this build direction")

    skipped: list[str] = []
    made = _foot_chamfer(fr.mesh, fr.to_part, prof, sz, skipped=skipped, include_holes=bool(holes))
    if not made:
        raise ValueError("No bottom edges on the bed could be chamfered cleanly here: the outline is too fine or narrow "
                         f"for a {sz:g} mm chamfer")
    edit = made[0]

    # Match the chamfered bottom edges on the mesh so OpenCascade can apply an exact B-rep chamfer in STEP.
    edges = sharp_edges(mesh)
    allowed_rings = [LineString(p.exterior.coords) for p in base]
    if holes:
        allowed_rings += [LineString(r.coords) for p in base for r in p.interiors]
    ring_union = shapely.union_all(allowed_rings) if allowed_rings else None
    ks = []
    for k, e in enumerate(edges):
        if e["concave"]:
            continue
        if e["n1"] @ up_v > -0.9 and e["n2"] @ up_v > -0.9:
            continue
        pa, pb = fr.to_print(e["a"]), fr.to_print(e["b"])
        if pa[2] > 0.05 or pb[2] > 0.05:
            continue
        mid2 = Point(0.5 * (pa[:2] + pb[:2]))
        if ring_union is not None and ring_union.distance(mid2) > 0.25:
            continue
        ks.append(k)
    intent = _edge_intent(edges, ks, sz, "chamfer", region) if ks else None
    if intent is not None:
        intent["params"]["holes"] = bool(holes)

    where = "all bottom edges" if holes else "outer bottom edges"
    title = f"{sz:g} mm elephant-foot chamfer ({where})"
    desc = (f"Cuts a {sz:g} mm 45° chamfer along {where} on the bed so first-layer squish doesn't flare the rim"
            + (" or shrink bottom holes." if holes else " (leaving bottom holes sharp)."))
    warnings: list[str] = []
    if skipped:
        warnings.append("Fine working details on the bed were left sharp so the chamfer doesn't clip them")
    if sz >= 1.0:
        warnings.append(f"A {sz:g} mm bottom chamfer narrows the bed contact area: check that thin walls still sit firmly")
    edit["id"] = edit_id
    edit["rule"] = "hand_foot_chamfer"
    edit["title"] = title
    edit["description"] = desc
    edit["param"] = None
    edit["warnings"] = warnings
    edit["edge_count"] = len(intent["refs"]["edges"]) if intent else 0
    if intent is not None:
        edit["intent"] = intent
    return edit


# ---------------------------------------------------------------- T-703 mounting boss / PCB standoff

BOSS_KINDS = ("insert", "screw", "plain")
BOSS_HEIGHT_RANGE = (3.0, 60.0)  # mm
BOSS_DIAMETER_RANGE = (3.0, 40.0)  # mm


def _cone_mesh(f: dict, r1: float, r2: float, z0: float, z1: float, sides: int = HOLE_SIDES) -> np.ndarray:
    """Closed frustum (truncated cone) along axis ``f`` from ``z0`` (radius ``r1``) to ``z1`` (radius ``r2``)."""
    from .features import _frame

    c, u, s, a = _frame(f)
    ang = np.linspace(0.0, 2.0 * np.pi, sides, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)
    p0 = c + a * z0
    p1 = c + a * z1
    ring0 = p0 + (ca[:, None] * u + sa[:, None] * s) * r1
    ring1 = p1 + (ca[:, None] * u + sa[:, None] * s) * r2
    tris = []
    for i in range(sides):
        j = (i + 1) % sides
        tris.append([ring0[i], ring0[j], ring1[j]])
        tris.append([ring0[i], ring1[j], ring1[i]])
        if r1 > 1e-6:
            tris.append([p0, ring0[j], ring0[i]])
        if r2 > 1e-6:
            tris.append([p1, ring1[i], ring1[j]])
    t = np.asarray(tris, float)
    return t if Mesh(t).volume() > 0 else t[:, ::-1]


def _cone_shape(f: dict, r1: float, r2: float, z0: float, z1: float, add: bool = True) -> dict:
    """Exact CAD frustum (``BRepPrimAPI_MakeCone`` in web/brep.js) along ``f['axis']`` from ``z0`` to ``z1``."""
    from .features import _r

    return {"kind": "cone", "center": _r(f["center"]), "axis": _r(f["axis"]),
            "r1": _r(r1), "r2": _r(r2), "from": _r(z0), "to": _r(z1), "add": bool(add)}


def boss_edit(mesh: Mesh, point, up, size: str = "M3", kind: str = "insert", height: float = 10.0,
              diameter: float | None = None, foot: bool = True, ribs: bool = False,
              line_width: float = 0.42, edit_id: str = "hand-boss") -> dict:
    """Standalone mounting boss / PCB standoff on the clicked flat face ``point`` (part coordinates, T-703):
    adds a cylinder rising ``height`` mm along the face's outward normal, sized from ``thresholds.yaml["fasteners"]``
    (``kind``: "insert" heat-set insert with 2 mm wall, "screw" pilot hole with 1×d wall, or "plain" peg at ISO 7089
    washer OD), with an optional 45° chamfered foot collar (size from ``thresholds.yaml["fillets"]["foot_radius_mm"]``
    = 1.0 mm) and optional 4 radial 45° support ribs (matching ``features._boss_ribs``). Exact cylinders, cone and
    prisms for STEP."""
    from .additions import extrude
    from .features import (BOSS_RIB_HEIGHT, BOSS_RIB_MM, BOSS_TALL_RATIO, _axis_prism, _edit, _frame, _intent,
                           _polygon_prism, _ring_shape)
    from .profile import load_data

    if kind not in BOSS_KINDS:
        raise ValueError(f"kind must be one of {BOSS_KINDS}")
    T = load_data("thresholds")
    F = T["fasteners"]
    if not isinstance(F.get(size), dict):
        raise ValueError(f"size must be one of {[k for k, v in F.items() if isinstance(v, dict)]}")
    spec = F[size]
    H = float(np.clip(height, *BOSS_HEIGHT_RANGE))
    bore_d = {"insert": float(spec["insert_hole_mm"]), "screw": float(spec["pilot_mm"]), "plain": 0.0}[kind]
    need_wall = {"insert": 2.0, "screw": float(spec["d"]), "plain": 0.0}[kind]
    auto_d = float(spec["washer_od_mm"]) if kind == "plain" else round(bore_d + 2.0 * need_wall, 2)
    outer_d = auto_d if diameter is None else float(np.clip(diameter, *BOSS_DIAMETER_RANGE))
    if bore_d > 0 and outer_d < bore_d + 2.0 * line_width - 1e-6:
        raise ValueError(f"A Ø{outer_d:g} mm boss is too narrow for a {size} {kind} hole (Ø{bore_d:g} mm): "
                         f"make the outer diameter at least {bore_d + 2.0 * line_width:.1f} mm")
    R = outer_d / 2.0
    r_bore = bore_d / 2.0

    p, n = clicked_face(mesh, point, "mounting boss")
    t = thickness_at(mesh, p, -n)
    if t < 0.4:
        raise ValueError("The face is too thin here to anchor a mounting boss")
    f = {"center": p, "axis": n, "radius": R}
    _, u, s, _ = _frame(f)
    up_v = np.asarray(up, float) / np.linalg.norm(up)

    pieces: list[np.ndarray] = []
    ops: list[str] = []
    shapes: list[dict] = []
    warnings: list[str] = []

    # 1. Main cylindrical boss (reaches OUT_MM into the base face so the union joins cleanly).
    pieces.append(_axis_prism(f, Point(0, 0).buffer(R, HOLE_SIDES // 4), -OUT_MM, H))
    ops.append("add")
    shapes.append(_ring_shape(f, 0.0, R, -OUT_MM, H, True))

    # 2. Optional 45° chamfered foot collar (fillets.foot_radius_mm = 1.0 mm, clamped to 40 % of height).
    foot_mm = 0.0
    if foot:
        foot_mm = min(float(T["fillets"]["foot_radius_mm"]), round(H * 0.4, 2))
        if foot_mm >= 0.3:
            pieces.append(_cone_mesh(f, R + foot_mm + OUT_MM, R, -OUT_MM, foot_mm))
            ops.append("add")
            shapes.append(_cone_shape(f, R + foot_mm + OUT_MM, R, -OUT_MM, foot_mm, True))

    # 3. Optional 4 radial 45° gusset ribs round the foot (trimmed to stay on the clicked face).
    ribs_made = 0
    if ribs:
        rib_th = max(BOSS_RIB_MM, round(2.0 * line_width, 2))
        rib_h = min(BOSS_RIB_HEIGHT * H, H - 0.5)
        r_in = max(r_bore + 0.2, R - 0.3) if r_bore > 0 else max(0.1, R - 0.3)
        if rib_h >= 1.5 and r_in < R:
            for k in range(4):
                w = u * np.cos(k * np.pi / 2.0) + s * np.sin(k * np.pi / 2.0)
                reach = _leg(mesh, p + w * R, w, n, rib_h)
                if reach < 1.0:
                    continue
                rib = Polygon([(r_in, -OUT_MM), (R + reach, -OUT_MM), (R + reach, 0.0), (r_in, rib_h)])
                tri = extrude(rib, -rib_th / 2.0, rib_th / 2.0)
                if tri is None:
                    continue
                v = np.cross(w, n)
                frame_fn = lambda pts, w=w, v=v: p + pts[..., :1] * w + pts[..., 1:2] * n + pts[..., 2:] * v
                placed = frame_fn(tri)
                pieces.append(placed if np.linalg.det(np.stack([w, n, v])) > 0 else placed[:, ::-1])
                ops.append("add")
                shapes.append(_polygon_prism(rib, frame_fn, -rib_th / 2.0, rib_th / 2.0, add=True))
                ribs_made += 1
        if ribs_made == 0:
            warnings.append("Not enough flat face around the boss for ribs: placed the boss without ribs")
        elif ribs_made < 4:
            warnings.append(f"Only {ribs_made} of 4 ribs fit on this face near the edge")

    # 4. Screw pilot or heat-set insert bore from the top of the boss down (continues into base plate if boss is short).
    hole_depth = 0.0
    if kind in ("insert", "screw"):
        want = float(spec["insert_length_mm"] + F["insert_extra_depth_mm"]) if kind == "insert" else float(F["engage_d"] * spec["d"])
        max_d = H + t - HOLE_FLOOR_MM
        if want <= max_d + 1e-6:
            hole_depth = want
        else:
            hole_depth = max(0.5, max_d)
            warnings.append(f"Only {hole_depth:.1f} mm of depth fits before breaking through the back wall "
                            f"(a {size} {kind} wants {want:.1f} mm): make the standoff taller or use a shorter fastener")
        pieces.append(_axis_prism(f, Point(0, 0).buffer(r_bore, HOLE_SIDES // 4), H - hole_depth, H + OUT_MM))
        ops.append("cut")
        shapes.append(_ring_shape(f, 0.0, r_bore, H - hole_depth, H + OUT_MM, False))

    # Plain-language printability and strength warnings.
    check_r = R + foot_mm
    edge_ok = all(_on_face(mesh, p + (u * np.cos(a) + s * np.sin(a)) * (check_r - 0.05), n)
                  for a in np.linspace(0.0, 2.0 * np.pi, 8, endpoint=False))
    if not edge_ok:
        warnings.append("Part of the boss base reaches past the edge of this face: move it inward or make it smaller")
    if bore_d > 0 and (outer_d - bore_d) / 2.0 < need_wall - 1e-6:
        warnings.append(f"Only {(outer_d - bore_d) / 2.0:.1f} mm of wall around the {size} {kind} hole: "
                        f"at least {need_wall:.1f} mm stops the boss splitting")
    if H > BOSS_TALL_RATIO * outer_d + 1e-6 and ribs_made == 0:
        warnings.append(f"This standoff is {H / outer_d:.1f} × taller than it is wide: add ribs so it doesn't snap along layer lines")
    if n @ up_v < 0.7:
        warnings.append("This boss sticks out sideways or downward: print it pointing up if you can, or it will need support and be weaker")

    kind_word = {"insert": f"{size} insert boss", "screw": f"{size} screw boss", "plain": f"{size} standoff"}[kind]
    title = f"{kind_word} (Ø{outer_d:g} × {H:g} mm)"
    parts_desc = [f"Adds a Ø{outer_d:g} mm × {H:g} mm mounting boss on this face"]
    if kind == "insert":
        parts_desc.append(f"with a Ø{bore_d:g} × {hole_depth:.1f} mm heat-set insert hole")
    elif kind == "screw":
        parts_desc.append(f"with a Ø{bore_d:g} × {hole_depth:.1f} mm screw pilot hole")
    extras = []
    if foot_mm >= 0.3:
        extras.append(f"{foot_mm:g} mm 45° foot")
    if ribs_made:
        extras.append(f"{ribs_made} ribs")
    if extras:
        parts_desc.append("and " + " + ".join(extras))
    desc = " ".join(parts_desc) + "."
    edit = _edit(edit_id, "hand_boss", title, desc, pieces, op="add", param=None,
                 intent=_intent("boss", {"size": size, "kind": kind, "diameter_mm": outer_d, "height_mm": H,
                                         "bore_mm": bore_d, "hole_depth_mm": round(hole_depth, 2),
                                         "foot_mm": foot_mm, "ribs": ribs_made}, shapes))
    if "cut" in ops:
        edit["piece_ops"] = ops
    edit["warnings"] = warnings
    edit.update({"diameter_mm": outer_d, "height_mm": H, "bore_mm": bore_d, "hole_depth_mm": round(hole_depth, 2),
                 "foot_mm": foot_mm, "ribs": ribs_made})
    return edit


# ---------------------------------------------------------------- T-704 rubber foot / bumper recess

FOOT_RECESS_DIAMETER_RANGE = (4.0, 40.0)  # mm
FOOT_RECESS_DEPTH_RANGE = (0.4, 10.0)  # mm
FOOT_RECESS_CLEARANCE_MM = 0.3  # printed small-hole undersize upper bound (thresholds.yaml holes.typical_undersize_mm)
FOOT_RECESS_FLOOR_MM = 0.6  # minimum solid plastic left behind the recess (same as MAGNET_FLOOR_MM)
FOOT_RECESS_CHAMFER_MM = 0.5  # 45° mouth relief chamfer on bed faces (matches features.PARAMS["foot_chamfer_mm"])


def foot_recess_edit(mesh: Mesh, point, up, diameter: float = 10.0, depth: float = 1.5,
                     line_width: float = 0.42, max_bridge_mm: float = 35.0,
                     edit_id: str = "hand-foot-recess") -> dict:
    """Shallow circular recess for a self-adhesive rubber foot or silicone bumper at the clicked flat face ``point``
    (part coordinates, T-704): adds ``FOOT_RECESS_CLEARANCE_MM`` (+0.3 mm) diameter clearance so the foot seats
    without binding, and adds a 0.5 mm 45° relief chamfer at the mouth when placed on a bottom face sitting on the
    bed (swallows first-layer elephant foot). Exact cylinder (+ cone on bed) for STEP."""
    from .features import _axis_prism, _edit, _intent, _ring_shape

    d = float(np.clip(diameter, *FOOT_RECESS_DIAMETER_RANGE))
    dep = float(np.clip(depth, *FOOT_RECESS_DEPTH_RANGE))
    pocket_d = d + FOOT_RECESS_CLEARANCE_MM
    pocket_r = pocket_d / 2.0

    p, n = clicked_face(mesh, point, "rubber foot recess")
    axis = -n
    f = {"center": p, "axis": axis, "radius": 0.0}
    t = thickness_at(mesh, p, axis)
    need = dep + FOOT_RECESS_FLOOR_MM
    if t < need - 1e-6:
        raise ValueError(f"The wall is only {t:.1f} mm thick here: a {dep:g} mm foot recess needs at least "
                         f"{need:.1f} mm ({dep:g} mm deep plus {FOOT_RECESS_FLOOR_MM:.1f} mm behind it)")

    up_v = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up_v)
    on_bed = bool(n @ up_v < -0.7 and fr.to_print(p)[2] < 0.2)
    chamfer = min(FOOT_RECESS_CHAMFER_MM, round(dep * 0.5, 2)) if on_bed else 0.0
    if chamfer < 0.2:
        chamfer = 0.0

    pieces = [_axis_prism(f, Point(0, 0).buffer(pocket_r, HOLE_SIDES // 4), -OUT_MM, dep)]
    shapes = [_ring_shape(f, 0.0, pocket_r, -OUT_MM, dep, False)]
    if chamfer > 0.0:
        pieces.append(_cone_mesh(f, pocket_r + chamfer + OUT_MM, pocket_r, -OUT_MM, chamfer))
        shapes.append(_cone_shape(f, pocket_r + chamfer + OUT_MM, pocket_r, -OUT_MM, chamfer, False))

    warnings: list[str] = []
    wall = _wall_round(mesh, f, dep / 2.0, pocket_r + chamfer)
    if wall is not None and wall <= 0.05:
        warnings.append("The recess breaks out of the side here: move it away from the edge")
    elif wall is not None and wall < 2.0 * line_width - 1e-6:
        warnings.append(f"Only {max(wall, 0.0):.1f} mm of rim left round the recess: at least {2.0 * line_width:.1f} mm holds better")
    if n @ up_v < -0.7 and pocket_d > max_bridge_mm:
        warnings.append(f"This recess opens downward and is {pocket_d:.1f} mm wide, wider than a clean bridge "
                        f"({max_bridge_mm:g} mm): its ceiling may sag")
    elif abs(n @ up_v) < 0.3 and pocket_d >= 5.0:
        warnings.append("This recess lies on its side, so its round top may sag slightly without support")

    title = f"Rubber foot recess (Ø{d:g} × {dep:g} mm)"
    desc = (f"Cuts a Ø{pocket_d:.1f} × {dep:g} mm flat-bottomed recess into this face "
            f"(+{FOOT_RECESS_CLEARANCE_MM:g} mm clearance for a Ø{d:g} mm rubber foot)"
            + (f" with a {chamfer:g} mm 45° rim chamfer to swallow elephant foot." if chamfer > 0 else "."))
    edit = _edit(edit_id, "hand_foot_recess", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", {"diameter_mm": round(pocket_d, 2), "depth_mm": dep, "chamfer_mm": chamfer}, shapes))
    edit["warnings"] = warnings
    edit.update({"pocket_diameter_mm": round(pocket_d, 2), "depth_mm": dep, "chamfer_mm": chamfer})
    if wall is not None:
        edit["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    return edit


# ---------------------------------------------------------------- T-705 keyhole wall-mount slot

# Pan-head screw head diameter & height from ISO 7045 (DIN 7985) max values (mm); shank slot width comes from
# thresholds.yaml["fasteners"][size]["clearance_normal_mm"] (ISO 273 medium). Clearances use fits.gap_mm.loose
# (0.5 mm per side -> +1.0 mm on head diameter, +0.5 mm on head depth).
KEYHOLE_HEADS = {
    "M3": (6.0, 2.4),
    "M4": (8.0, 3.1),
    "M5": (10.0, 3.7),
}
KEYHOLE_LENGTH_RANGE = (6.0, 30.0)  # mm, centre-to-centre travel from entry hole to slot top
KEYHOLE_WALL_RANGE = (1.2, 6.0)  # mm, front lip thickness (default 2.0 mm >= wall_advice.load_bearing_min_mm 1.6)
KEYHOLE_FLOOR_MM = 0.8  # minimum solid plastic left behind the rear pocket (4 layers at 0.2 mm)
KEYHOLE_FLAT_HALF_MM = 0.25  # half-width of the 45° roof peak flat (matches features.TEARDROP_FLAT_MM / 2)


def _capsule_2d(s0: float, s1: float, radius: float, arc_segs: int = 16) -> np.ndarray:
    """Counter-clockwise 2D stadium/capsule in (side, along) coordinates from ``s0`` to ``s1`` with half-width ``radius``."""
    top = np.linspace(0.0, np.pi, arc_segs + 1)
    bot = np.linspace(np.pi, 2.0 * np.pi, arc_segs + 1)
    pts = np.vstack([
        np.column_stack([radius * np.cos(top), s1 + radius * np.sin(top)]),
        np.column_stack([radius * np.cos(bot), s0 + radius * np.sin(bot)]),
    ])
    return pts


def _peaked_capsule_2d(s0: float, s1: float, radius: float, peak_at_hi: bool = True, arc_segs: int = 16) -> np.ndarray:
    """2D slot of half-width ``radius`` from ``s0`` to ``s1`` with a semicircular bottom and a 45° peaked top
    (``peak_at_hi`` puts the 45° peak at ``s1``; False puts it at ``s0`` in the negative direction)."""
    wf = min(KEYHOLE_FLAT_HALF_MM, radius * 0.4)
    if peak_at_hi:
        bot = np.linspace(np.pi, 2.0 * np.pi, arc_segs + 1)
        arc = np.column_stack([radius * np.cos(bot), s0 + radius * np.sin(bot)])
        top = np.array([[radius, s1], [wf, s1 + (radius - wf)], [-wf, s1 + (radius - wf)], [-radius, s1]], float)
        return np.vstack([arc, top])
    top = np.linspace(0.0, np.pi, arc_segs + 1)
    arc = np.column_stack([radius * np.cos(top), s1 + radius * np.sin(top)])
    bot = np.array([[-radius, s0], [-wf, s0 - (radius - wf)], [wf, s0 - (radius - wf)], [radius, s0]], float)
    return np.vstack([arc, bot])


def _vertical_keyhole_front_2d(s0: float, s1: float, r_head: float, r_slot: float, peak_at_hi: bool = True,
                               arc_segs: int = 24) -> np.ndarray:
    """Front keyhole 2D profile on a vertical face with 45° self-supporting transitions relative to print-up:
    - ``peak_at_hi=True``: entry circle at ``s0`` narrows at 45° shoulders into the shank slot up to ``s1``,
      ending in a 45° teardrop peak at ``s1``.
    - ``peak_at_hi=False``: shank slot starts with a semicircular bottom at ``s1``, widens into the entry circle
      at ``s0``, and closes with a 45° peak at ``s0`` in the negative direction."""
    wf = min(KEYHOLE_FLAT_HALF_MM, r_slot * 0.4)
    if peak_at_hi:
        ang = np.linspace(0.75 * np.pi, 2.25 * np.pi, arc_segs + 1)
        arc = np.column_stack([r_head * np.cos(ang), s0 + r_head * np.sin(ang)])
        s_neck = s0 + r_head * np.sqrt(2.0) - r_slot
        rest = np.array([
            [r_slot, s_neck], [r_slot, s1],
            [wf, s1 + (r_slot - wf)], [-wf, s1 + (r_slot - wf)],
            [-r_slot, s1], [-r_slot, s_neck],
        ], float)
        return np.vstack([arc, rest])
    wf_h = min(KEYHOLE_FLAT_HALF_MM, r_head * 0.4)
    # Semicircle at s1 (bottom when hanging upside-down), vertical slot to entry circle, 45° peak at s0.
    s_meet = s0 + np.sqrt(max(r_head ** 2 - r_slot ** 2, 0.01))
    a_meet = float(np.arcsin(np.clip(r_slot / r_head, -1.0, 1.0)))  # from +s axis
    top_slot = np.linspace(0.0, np.pi, max(arc_segs // 2, 10) + 1)
    arc_slot = np.column_stack([r_slot * np.cos(top_slot), s1 + r_slot * np.sin(top_slot)])
    arc_l = np.linspace(0.5 * np.pi + a_meet, np.pi, max(arc_segs // 3, 6) + 1)
    arc_r = np.linspace(0.0, 0.5 * np.pi - a_meet, max(arc_segs // 3, 6) + 1)
    pts_l = np.column_stack([r_head * np.cos(arc_l), s0 + r_head * np.sin(arc_l)])
    pts_r = np.column_stack([r_head * np.cos(arc_r), s0 + r_head * np.sin(arc_r)])
    peak = np.array([[-wf_h, s0 - (r_head - wf_h)], [wf_h, s0 - (r_head - wf_h)]], float)
    return np.vstack([arc_slot, [[-r_slot, s_meet]], pts_l[1:], peak, pts_r[:-1], [[r_slot, s_meet]]])


def keyhole_edit(mesh: Mesh, point, up, size: str = "M4", length: float = 10.0, wall: float = 2.0,
                 angle: float = 0.0, line_width: float = 0.42, max_bridge_mm: float = 35.0,
                 edit_id: str = "hand-keyhole") -> dict:
    """Keyhole hanger slot on the clicked flat face ``point`` (part coordinates, T-705): a round entry hole +
    narrow shank slot with an undercut rear pocket for the screw head and an orientation-aware 45° roof so it
    prints without support in build direction ``up``:
    - Vertical face: 45° entry shoulders and 45° teardrop peaks oriented along print-up on both front and rear cuts.
    - Face pointing up: 45° bevelled undercut roof tapering from the rear pocket width up to the narrow front slot.
    - Face pointing down (on the bed): rear pocket gets a 45° pitched roof above it when back-wall room allows.
    Centred on ``point`` (entry at ``-L/2``, slot rest at ``+L/2`` along the hang direction). Exact cylinders,
    cones and prisms for STEP."""
    from .features import _axis_prism, _edit, _intent, _polygon_prism, _ring_shape
    from .handedits import _ear_clip, _ring_prism
    from .profile import load_data

    T = load_data("thresholds")
    F, FITS = T["fasteners"], T["fits"]
    if size not in KEYHOLE_HEADS:
        raise ValueError(f"size must be one of {tuple(KEYHOLE_HEADS)}")
    spec = F[size]
    loose = float(FITS["gap_mm"]["loose"])  # 0.5 mm per side
    head_nom, head_h = KEYHOLE_HEADS[size]
    head_d = round(head_nom + 2.0 * loose, 2)
    slot_w = float(spec["clearance_normal_mm"])
    pocket_d = round(head_h + loose, 2)
    R = head_d / 2.0
    r = slot_w / 2.0
    wall_mm = float(np.clip(wall, *KEYHOLE_WALL_RANGE))
    min_len = round(R * np.sqrt(2.0) - r + 1.5, 1)
    L = float(np.clip(max(float(length), min_len), *KEYHOLE_LENGTH_RANGE))

    p, n = clicked_face(mesh, point, "keyhole slot")
    axis = -n
    t = thickness_at(mesh, p, axis)
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    dot_up = float(n @ up_v)

    # Local 2D frame on the face: ``hang`` points from entry hole toward narrow slot, ``side = hang × axis``
    # so (side, hang, axis) is right-handed (det = +1).
    if abs(dot_up) <= 0.7:
        base_hang = up_v - dot_up * n
        base_hang /= np.linalg.norm(base_hang)
    else:
        fr = PrintFrame(mesh, up_v)
        y_part = fr.dir_to_part([0.0, 1.0, 0.0])
        base_hang = y_part - float(y_part @ n) * n
        bn = float(np.linalg.norm(base_hang))
        base_hang = base_hang / bn if bn > 1e-6 else np.array([1.0, 0.0, 0.0])
    ang = np.radians(float(angle))
    perp0 = np.cross(n, base_hang)
    hang = np.cos(ang) * base_hang + np.sin(ang) * perp0
    hang /= np.linalg.norm(hang)
    side = np.cross(hang, axis)
    side /= np.linalg.norm(side)

    s0, s1 = -L / 2.0, L / 2.0
    to_part = lambda pts: p + pts[..., :1] * side + pts[..., 1:2] * hang + pts[..., 2:3] * axis

    def add_prism(ring2d: np.ndarray, d0: float, d1: float, mapper=to_part) -> None:
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the keyhole slot shape there")
        tri = mapper(_ring_prism(ring2d, caps, d0, d1))
        pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
        shapes.append(_polygon_prism(Polygon(ring2d), mapper, d0, d1, add=False))

    pieces: list[np.ndarray] = []
    shapes: list[dict] = []
    warnings: list[str] = []
    bevel = R - r

    if dot_up > 0.7:
        # Face pointing up: undercut lip faces down -> 45° bevelled undercut roof between front slot and rear pocket.
        d_rear0 = wall_mm + bevel
        total_d = d_rear0 + pocket_d
        need = total_d + KEYHOLE_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: an upward-facing {size} keyhole with a 45° "
                             f"undercut roof needs at least {need:.1f} mm ({wall_mm:g} mm front lip + {bevel:.1f} mm "
                             f"45° roof + {pocket_d:.1f} mm head pocket + {KEYHOLE_FLOOR_MM:.1f} mm back)")
        f_entry = {"center": p + hang * s0, "axis": axis, "radius": R}
        f_tip = {"center": p + hang * s1, "axis": axis, "radius": r}
        pieces.append(_axis_prism(f_entry, Point(0, 0).buffer(R, HOLE_SIDES // 4), -OUT_MM, total_d))
        shapes.append(_ring_shape(f_entry, 0.0, R, -OUT_MM, total_d, False))
        add_prism(_capsule_2d(s0, s1, r), -OUT_MM, wall_mm + 0.05)
        # 45° bevel prism along the slot shank (s ∈ [s0, s1]): cross-section in (axis, side) extruded along hang.
        bevel_prof = np.array([[wall_mm, -r], [d_rear0, -R], [d_rear0, R], [wall_mm, r]], float)
        to_part_bevel = lambda pts: p + pts[..., :1] * axis + pts[..., 1:2] * side + pts[..., 2:3] * hang
        add_prism(bevel_prof, s0, s1, to_part_bevel)
        # 45° frustum cone rounding the tip of the undercut roof at s = s1.
        pieces.append(_cone_mesh(f_tip, r, R, wall_mm, d_rear0))
        shapes.append(_cone_shape(f_tip, r, R, wall_mm, d_rear0, False))
        add_prism(_capsule_2d(s0, s1, R), d_rear0 - 0.05, total_d)
        roof_style = "undercut_45"
        roof_note = "a 45° bevelled roof under the front lip"
    elif dot_up < -0.7:
        # Face pointing down (on the bed): front lip builds straight on the bed; give the rear pocket ceiling a 45° roof.
        base_d = wall_mm + pocket_d
        need = base_d + KEYHOLE_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: a {size} keyhole needs at least {need:.1f} mm "
                             f"({wall_mm:g} mm front lip + {pocket_d:.1f} mm head pocket + {KEYHOLE_FLOOR_MM:.1f} mm back)")
        f_entry = {"center": p + hang * s0, "axis": axis, "radius": R}
        f_tip = {"center": p + hang * s1, "axis": axis, "radius": R}
        pieces.append(_axis_prism(f_entry, Point(0, 0).buffer(R, HOLE_SIDES // 4), -OUT_MM, base_d))
        shapes.append(_ring_shape(f_entry, 0.0, R, -OUT_MM, base_d, False))
        add_prism(_capsule_2d(s0, s1, r), -OUT_MM, wall_mm + 0.05)
        add_prism(_capsule_2d(s0, s1, R), wall_mm, base_d)
        avail_roof = t - KEYHOLE_FLOOR_MM - base_d
        roof_h = min(avail_roof, R - KEYHOLE_FLAT_HALF_MM) if avail_roof >= 0.6 else 0.0
        total_d = base_d + roof_h
        if roof_h >= 0.6:
            r_top = max(R - roof_h, KEYHOLE_FLAT_HALF_MM)
            d_r0 = base_d - 0.05
            roof_prof = np.array([[d_r0, -R], [total_d, -r_top], [total_d, r_top], [d_r0, R]], float)
            to_part_roof = lambda pts: p + pts[..., :1] * axis + pts[..., 1:2] * side + pts[..., 2:3] * hang
            add_prism(roof_prof, s0, s1, to_part_roof)
            for f_end in (f_entry, f_tip):
                pieces.append(_cone_mesh(f_end, R, r_top, d_r0, total_d))
                shapes.append(_cone_shape(f_end, R, r_top, d_r0, total_d, False))
            roof_style = "pitched_45"
            roof_note = "a 45° pitched ceiling above the rear pocket"
        else:
            roof_style = "bridge"
            roof_note = f"a flat bridged ceiling ({head_d:.1f} mm span)"
            if head_d > max_bridge_mm:
                warnings.append(f"The rear pocket is {head_d:.1f} mm wide, wider than a clean bridge ({max_bridge_mm:g} mm): "
                                "its ceiling may sag")
    else:
        # Vertical side face: 45° teardrop peaks oriented along print-up on both the front slot and rear pocket.
        total_d = wall_mm + pocket_d
        need = total_d + KEYHOLE_FLOOR_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: a {size} keyhole needs at least {need:.1f} mm "
                             f"({wall_mm:g} mm front lip + {pocket_d:.1f} mm head pocket + {KEYHOLE_FLOOR_MM:.1f} mm back)")
        u_up = up_v - dot_up * n
        u_up /= np.linalg.norm(u_up)
        align = float(hang @ u_up)
        if align >= 0.7:
            front_ring = _vertical_keyhole_front_2d(s0, s1, R, r, peak_at_hi=True)
            rear_ring = _peaked_capsule_2d(s0, s1, R, peak_at_hi=True)
            roof_style = "teardrop_45"
            roof_note = "45° peaked roofs pointing up"
        elif align <= -0.7:
            front_ring = _vertical_keyhole_front_2d(s0, s1, R, r, peak_at_hi=False)
            rear_ring = _peaked_capsule_2d(s0, s1, R, peak_at_hi=False)
            roof_style = "teardrop_45"
            roof_note = "45° peaked roofs pointing up"
        else:
            # Sideways slot on a vertical wall: bridge roof across the slot depth, plus 45° peak on the entry circle.
            front_ring = _capsule_2d(s0, s1, r)
            rear_ring = _capsule_2d(s0, s1, R)
            f_entry = {"center": p + hang * s0, "axis": axis, "radius": R}
            pieces.append(_axis_prism(f_entry, Point(0, 0).buffer(R, HOLE_SIDES // 4), -OUT_MM, wall_mm + 0.05))
            shapes.append(_ring_shape(f_entry, 0.0, R, -OUT_MM, wall_mm + 0.05, False))
            # Add a 45° roof prism pointing along u_up over the rear pocket so it prints cleanly too.
            s_side = np.cross(u_up, axis)
            wf = min(KEYHOLE_FLAT_HALF_MM, R * 0.4)
            peak_u = np.array([[-R, 0.0], [R, 0.0], [wf, R - wf], [-wf, R - wf]], float)
            to_part_u = lambda pts: p + hang * s0 + pts[..., :1] * s_side + pts[..., 1:2] * u_up + pts[..., 2:3] * axis
            add_prism(peak_u, -OUT_MM, total_d, to_part_u)
            roof_style = "sideways_45"
            roof_note = "a 45° entry peak"
            warnings.append("This keyhole runs horizontally on an upright face: the upper edge of the horizontal slot "
                            "bridges across the wall")
        add_prism(front_ring, -OUT_MM, wall_mm + 0.05)
        add_prism(rear_ring, wall_mm, total_d)
        if abs(hang @ up_v) > 0.7:
            warnings.append("Printed upright, the screw pulls across the layer lines: printing the back face flat on "
                            "the bed makes the hanger much stronger")

    # Edge-clearance check at the rear pocket depth.
    f_sec = {"center": p, "axis": axis, "radius": 0.0}
    poly = _face_section(mesh, f_sec, min(wall_mm + pocket_d / 2.0, t / 2.0))
    if poly is not None:
        from .features import _frame as _feat_frame

        _, u_s, v_s, _ = _feat_frame(f_sec)
        sample_pts = [
            p + hang * (s0 - R), p + hang * (s1 + R),
            p + hang * s0 + side * R, p + hang * s0 - side * R,
            p + hang * s1 + side * R, p + hang * s1 - side * R,
        ]
        min_d = min(float(poly.boundary.distance(Point(float((q - p) @ u_s), float((q - p) @ v_s))))
                    if poly.contains(Point(float((q - p) @ u_s), float((q - p) @ v_s))) else -1.0
                    for q in sample_pts)
        if min_d < 0.05:
            warnings.append("The keyhole pocket breaks out of the side here: move it further from the edge")
        elif min_d < 2.0 * line_width - 1e-6:
            warnings.append(f"Only {min_d:.1f} mm of plastic left around the keyhole pocket: at least "
                            f"{2.0 * line_width:.1f} mm holds better")

    if wall_mm < float(T["wall_advice"]["load_bearing_min_mm"]) - 1e-6:
        warnings.append(f"A {wall_mm:g} mm front lip is thin for hanging weight: 2 mm or more holds better")

    title = f"{size} keyhole slot (Ø{head_d:g} / {slot_w:g} mm)"
    desc = (f"Cuts a {size} keyhole hanger slot (Ø{head_d:g} mm entry hole, {slot_w:g} mm shank slot, {L:g} mm travel) "
            f"with a {pocket_d:g} mm rear head pocket behind a {wall_mm:g} mm lip and {roof_note} so it prints without support.")
    edit = _edit(edit_id, "hand_keyhole", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", {"size": size, "head_mm": head_d, "slot_mm": slot_w, "length_mm": L,
                                         "wall_mm": wall_mm, "pocket_depth_mm": pocket_d, "roof": roof_style}, shapes))
    edit["warnings"] = warnings
    edit.update({"head_diameter_mm": head_d, "slot_width_mm": slot_w, "pocket_depth_mm": pocket_d,
                 "total_depth_mm": round(float(total_d), 2), "roof_style": roof_style})
    return edit


# ---------------------------------------------------------------- T-706 zip-tie slot & anchor bridge

# Standard nylon cable tie widths and strap thicknesses (UL 62275 / IEC 62275: miniature 2.5, intermediate 3.6,
# standard 4.8 mm). Clearances add 2 × 0.3 mm = 0.6 mm (thresholds.yaml holes.typical_undersize_mm[1] / gaps.open_to_mm)
# so the strap threads smoothly without binding.
ZIPTIE_SIZES = {
    "small": (2.5, 1.2),
    "standard": (3.6, 1.3),
    "heavy": (4.8, 1.4),
}
ZIPTIE_KINDS = ("through", "bridge")
ZIPTIE_CLEARANCE_MM = 0.6  # +0.3 mm per side (gaps.open_to_mm = 0.3 mm)
ZIPTIE_BRIDGE_RANGE = (3.0, 15.0)  # mm, solid strap length between the two anchor slots
ZIPTIE_STRAP_THICK_MM = 2.5  # mm, solid strap thickness (>= 6 lines at 0.42 mm and > load_bearing_min_mm 1.6 mm)
ZIPTIE_BACK_MM = 0.8  # minimum solid plastic left behind a blind anchor bridge tunnel


def ziptie_edit(mesh: Mesh, point, up, kind: str = "through", size: str = "standard", bridge: float = 5.0,
                angle: float = 0.0, line_width: float = 0.42, max_bridge_mm: float = 35.0,
                edit_id: str = "hand-ziptie") -> dict:
    """Zip-tie pass-through slot or flush anchor bridge on the clicked flat face ``point`` (part coordinates, T-706).
    - ``kind="through"``: cuts a rectangular pass-through slot sized for ``size`` ("small" 2.5, "standard" 3.6, or
      "heavy" 4.8 mm nylon cable tie + 0.6 mm clearance) straight through the wall; adds a 45° peaked roof when on a
      vertical face and wider than ``thresholds.yaml["bridges"]["sag_from_mm"]`` (4.0 mm).
    - ``kind="bridge"``: cuts two short entry slots connected by a recessed tunnel under a flush solid strap
      (``bridge`` mm wide, at least 2.5 mm thick) with 45° bend guides so the tie loops cleanly with no back access.
    Exact prism for STEP."""
    from .features import _edit, _intent, _polygon_prism
    from .handedits import _ear_clip, _ring_prism
    from .profile import load_data

    if kind not in ZIPTIE_KINDS:
        raise ValueError(f"kind must be one of {ZIPTIE_KINDS}")
    if size not in ZIPTIE_SIZES:
        raise ValueError(f"size must be one of {tuple(ZIPTIE_SIZES)}")
    T = load_data("thresholds")
    nom_w, nom_t = ZIPTIE_SIZES[size]
    slot_w = round(nom_w + ZIPTIE_CLEARANCE_MM, 2)
    slot_h = round(nom_t + ZIPTIE_CLEARANCE_MM, 2)
    bridge_len = float(np.clip(bridge, *ZIPTIE_BRIDGE_RANGE))
    strap_t = max(ZIPTIE_STRAP_THICK_MM, round(6.0 * line_width, 2))

    p, n = clicked_face(mesh, point, "zip-tie slot" if kind == "through" else "zip-tie anchor bridge")
    axis = -n
    t = thickness_at(mesh, p, axis)
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    dot_up = float(n @ up_v)

    # Local orthonormal face axes (u_dir, v_dir, axis) right-handed (det = +1).
    if abs(dot_up) <= 0.7:
        v0 = up_v - dot_up * n
        v0 /= np.linalg.norm(v0)
    else:
        fr = PrintFrame(mesh, up_v)
        y_part = fr.dir_to_part([0.0, 1.0, 0.0])
        v0 = y_part - float(y_part @ n) * n
        vn = float(np.linalg.norm(v0))
        v0 = v0 / vn if vn > 1e-6 else np.array([1.0, 0.0, 0.0])
    ang = np.radians(float(angle))
    perp0 = np.cross(n, v0)
    v_dir = np.cos(ang) * v0 + np.sin(ang) * perp0
    v_dir /= np.linalg.norm(v_dir)
    u_dir = np.cross(v_dir, axis)
    u_dir /= np.linalg.norm(u_dir)

    warnings: list[str] = []
    if kind == "through":
        if t < 0.8:
            raise ValueError("The wall is too thin here for a zip-tie slot")
        hw, hh = slot_w / 2.0, slot_h / 2.0
        # On a vertical face, give the slot a 45° peaked roof in print-up if its horizontal span exceeds sag_from_mm.
        sag_from = float(T["bridges"]["sag_from_mm"])
        peaked = False
        if abs(dot_up) <= 0.7:
            u_up = up_v - dot_up * n
            u_up /= np.linalg.norm(u_up)
            # Express rectangle aligned with (u_dir, v_dir), then check which axis is horizontal vs vertical.
            if abs(v_dir @ u_up) >= 0.7 and slot_w > sag_from:
                sign = 1.0 if float(v_dir @ u_up) > 0 else -1.0
                wf = min(KEYHOLE_FLAT_HALF_MM, hw * 0.4)
                peak = hh + (hw - wf)
                ring2d = np.array([
                    [-hw, -hh], [hw, -hh], [hw, hh], [wf, peak], [-wf, peak], [-hw, hh],
                ], float) if sign > 0 else np.array([
                    [-hw, -hh], [-wf, -peak], [wf, -peak], [hw, -hh], [hw, hh], [-hw, hh],
                ], float)
                peaked = True
            elif abs(u_dir @ u_up) >= 0.7 and slot_h > sag_from:
                sign = 1.0 if float(u_dir @ u_up) > 0 else -1.0
                wf = min(KEYHOLE_FLAT_HALF_MM, hh * 0.4)
                peak = hw + (hh - wf)
                ring2d = np.array([
                    [-hw, -hh], [hw, -hh], [peak, -wf], [peak, wf], [hw, hh], [-hw, hh],
                ], float) if sign > 0 else np.array([
                    [-peak, -wf], [-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh], [-peak, wf],
                ], float)
                peaked = True
            else:
                ring2d = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], float)
        else:
            ring2d = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], float)
        to_part = lambda pts: p + pts[..., :1] * u_dir + pts[..., 1:2] * v_dir + pts[..., 2:3] * axis
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the zip-tie slot shape there")
        tri = to_part(_ring_prism(ring2d, caps, -OUT_MM, t + OUT_MM))
        pieces = [tri if Mesh(tri).volume() > 0 else tri[:, ::-1]]
        shapes = [_polygon_prism(Polygon(ring2d), to_part, -OUT_MM, t + OUT_MM, add=False)]
        if t > 20.0:
            warnings.append(f"This wall is {t:.0f} mm thick: a long slot to thread a zip tie through")
        f_sec = {"center": p, "axis": axis, "radius": 0.0}
        poly = _face_section(mesh, f_sec, t / 2.0)
        if poly is not None:
            from .features import _frame as _feat_frame

            _, u_s, v_s, _ = _feat_frame(f_sec)
            corners = [p + u_dir * sx * hw + v_dir * sy * hh for sx in (-1.0, 1.0) for sy in (-1.0, 1.0)]
            min_d = min(float(poly.boundary.distance(Point(float((q - p) @ u_s), float((q - p) @ v_s))))
                        if poly.contains(Point(float((q - p) @ u_s), float((q - p) @ v_s))) else -1.0
                        for q in corners)
            if min_d < 0.05:
                warnings.append("The zip-tie slot breaks out of the edge here: move it further inward")
            elif min_d < 2.0 * line_width - 1e-6:
                warnings.append(f"Only {min_d:.1f} mm of plastic left beside the slot: at least "
                                f"{2.0 * line_width:.1f} mm holds tie tension better")
        title = f"Zip-tie slot ({nom_w:g} mm tie, through)"
        desc = (f"Cuts a {slot_w:g} × {slot_h:g} mm slot straight through this {t:.1f} mm wall for a {nom_w:g} mm "
                f"zip tie" + (" with a 45° peaked top so it prints without sagging." if peaked else "."))
        extra = {"kind": kind, "tie_width_mm": nom_w, "slot_width_mm": slot_w, "slot_height_mm": slot_h,
                 "depth_mm": round(float(t), 2), "peaked_roof": peaked}
    else:
        # Flush anchor bridge: U-shaped channel in (v_dir, axis) extruded across u_dir ∈ [-slot_w/2, +slot_w/2].
        d_bot = strap_t + slot_h
        need = d_bot + ZIPTIE_BACK_MM
        if t < need - 1e-6:
            raise ValueError(f"The wall is only {t:.1f} mm thick here: a flush anchor bridge for a {nom_w:g} mm tie "
                             f"needs at least {need:.1f} mm ({strap_t:.1f} mm strap + {slot_h:.1f} mm tunnel + "
                             f"{ZIPTIE_BACK_MM:.1f} mm back). Use a Through-wall slot on thin walls")
        half_b = bridge_len / 2.0
        entry_len = round(max(slot_h + 0.8, 2.8), 2)
        s_out = half_b + entry_len
        c45 = round(min(slot_h, entry_len * 0.6), 2)
        # Counter-clockwise U-channel in (v_dir, axis) extruded along u_dir (det([v_dir, axis, u_dir]) = +1).
        ring_sd = np.array([
            [-half_b, -OUT_MM], [-half_b, strap_t], [half_b, strap_t], [half_b, -OUT_MM],
            [s_out, -OUT_MM], [s_out, d_bot - c45], [s_out - c45, d_bot],
            [-s_out + c45, d_bot], [-s_out, d_bot - c45], [-s_out, -OUT_MM],
        ], float)
        to_part_u = lambda pts: p + pts[..., :1] * v_dir + pts[..., 1:2] * axis + pts[..., 2:3] * u_dir
        caps = _ear_clip(ring_sd)
        if caps is None:
            raise ValueError("Could not build the zip-tie anchor bridge shape there")
        tri = to_part_u(_ring_prism(ring_sd, caps, -slot_w / 2.0, slot_w / 2.0))
        pieces = [tri if Mesh(tri).volume() > 0 else tri[:, ::-1]]
        shapes = [_polygon_prism(Polygon(ring_sd), to_part_u, -slot_w / 2.0, slot_w / 2.0, add=False)]

        f_sec = {"center": p, "axis": axis, "radius": 0.0}
        poly = _face_section(mesh, f_sec, strap_t / 2.0)
        if poly is not None:
            from .features import _frame as _feat_frame

            _, u_s, v_s, _ = _feat_frame(f_sec)
            corners = [p + u_dir * sx * (slot_w / 2.0) + v_dir * sy * s_out for sx in (-1.0, 1.0) for sy in (-1.0, 1.0)]
            min_d = min(float(poly.boundary.distance(Point(float((q - p) @ u_s), float((q - p) @ v_s))))
                        if poly.contains(Point(float((q - p) @ u_s), float((q - p) @ v_s))) else -1.0
                        for q in corners)
            if min_d < 0.05:
                warnings.append("The anchor bridge breaks out of the edge here: move it further inward")
            elif min_d < 2.0 * line_width - 1e-6:
                warnings.append(f"Only {min_d:.1f} mm of plastic left beside the anchor slots: at least "
                                f"{2.0 * line_width:.1f} mm holds better")
        if slot_w > max_bridge_mm:
            warnings.append(f"The tunnel is {slot_w:.1f} mm wide, wider than a clean bridge ({max_bridge_mm:g} mm)")
        title = f"Zip-tie anchor bridge ({nom_w:g} mm tie, {bridge_len:g} mm strap)"
        desc = (f"Cuts two {slot_w:g} × {entry_len:g} mm entry slots joined by a {slot_h:g} mm tunnel (with 45° bend "
                f"ramps) under a flush {bridge_len:g} × {strap_t:g} mm strap for a {nom_w:g} mm zip tie.")
        extra = {"kind": kind, "tie_width_mm": nom_w, "slot_width_mm": slot_w, "slot_height_mm": slot_h,
                 "bridge_length_mm": bridge_len, "strap_thickness_mm": strap_t, "depth_mm": round(float(d_bot), 2)}

    edit = _edit(edit_id, "hand_ziptie", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", extra, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-707 press-fit pin & crush-rib hole

PRESS_FIT_KINDS = ("hole", "pin")
PRESS_FIT_DIAMETER_RANGE = (3.0, 50.0)  # mm, nominal mating diameter (shaft, dowel, bearing, pin)
PRESS_FIT_LENGTH_RANGE = (2.0, 60.0)  # mm, hole depth or pin length
PRESS_FIT_RIB_COUNTS = (0, 3, 4, 6)
# Crush-rib radial/diametral interference matches Rahix (-0.2 mm tip diameter on a rigid press fit) and
# thresholds.yaml["grip_fins"]["interference_mm"] = 0.2 mm; bore relief comes from features.fit_size_messages.
PRESS_FIT_CRUSH_MM = 0.20
PRESS_FIT_MIN_RIB_H_MM = 0.25  # minimum radial rib height so crush ribs stay printable and distinct
PRESS_FIT_CHAMFER_MM = 0.5  # 45° lead-in chamfer at hole mouth / pin tip (matches FOOT_RECESS_CHAMFER_MM)


def _crush_hole_ring(r_bore: float, r_tip: float, n_ribs: int, line_width: float) -> np.ndarray:
    """Counter-clockwise 2D cut outline for a crush-ribbed hole of relief radius ``r_bore`` with ``n_ribs``
    inward-projecting triangular/trapezoidal crush ribs whose tips lie on the inscribed circle ``r_tip``."""
    base_w = min(max(2.0 * line_width, 0.9), 2.0 * np.pi * r_bore / (3.0 * n_ribs))
    a_base = base_w / (2.0 * r_bore)
    tip_w = min(0.30, base_w * 0.35)
    a_tip = min(tip_w / (2.0 * r_tip), a_base * 0.65)
    arc_segs = max(8, 48 // n_ribs)
    pts: list[list[float]] = []
    for k in range(n_ribs):
        phi = 2.0 * np.pi * k / n_ribs
        nxt = 2.0 * np.pi * (k + 1) / n_ribs
        pts.append([r_bore * np.cos(phi - a_base), r_bore * np.sin(phi - a_base)])
        pts.append([r_tip * np.cos(phi - a_tip), r_tip * np.sin(phi - a_tip)])
        pts.append([r_tip * np.cos(phi + a_tip), r_tip * np.sin(phi + a_tip)])
        pts.append([r_bore * np.cos(phi + a_base), r_bore * np.sin(phi + a_base)])
        for a in np.linspace(phi + a_base, nxt - a_base, arc_segs + 1)[1:-1]:
            pts.append([r_bore * np.cos(a), r_bore * np.sin(a)])
    return np.asarray(pts, float)


def press_fit_edit(mesh: Mesh, point, up, kind: str = "hole", diameter: float = 6.0, length: float = 8.0,
                   ribs: int | None = None, profile=None, edit_id: str = "hand-press-fit") -> dict:
    """Press-fit pin or matching crush-ribbed hole on the clicked flat face ``point`` (part coordinates, T-707).
    Sizes are driven by ``features.fit_size_messages`` and ``thresholds.yaml["fits"]`` (so sideways orientation and
    the user's calibrated ``fit_gap_mm`` adjust both bore relief and crush-rib tip diameter automatically):
    - ``kind="hole"``: oversized relief bore (``loose`` fit) lined with ``ribs`` (default from
      ``grip_fins.count_by_diameter``: 3 / 4 / 6) inward crush ribs reaching ``press - 0.2 mm`` so the narrow rib
      crests deform cleanly when a pin, dowel or bearing is pressed in, plus a 0.5 mm 45° mouth lead-in chamfer.
    - ``kind="pin"``: press-fit pin rising along the face normal with a 45° tip lead-in chamfer and 45° foot collar
      (``fillets.foot_radius_mm``); ``ribs=0`` (default) makes a plain chamfered pin to mate with a crush-rib hole,
      while ``ribs=3/4/6`` puts crush ribs on the pin itself for pressing into a plain hole.
    Exact prism/rings/cones for STEP."""
    from .features import _axis_prism, _edit, _frame, _intent, _polygon_prism, _ring_shape, fit_size_messages
    from .handedits import _ear_clip, _ring_prism
    from .profile import Profile, load_data

    if kind not in PRESS_FIT_KINDS:
        raise ValueError(f"kind must be one of {PRESS_FIT_KINDS}")
    D = float(np.clip(diameter, *PRESS_FIT_DIAMETER_RANGE))
    L = float(np.clip(length, *PRESS_FIT_LENGTH_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    T = load_data("thresholds")
    auto_ribs = int(next(n_c for d_lim, n_c in T["grip_fins"]["count_by_diameter"] if D <= d_lim))
    if ribs is None:
        n_ribs = auto_ribs if kind == "hole" else 0
    else:
        n_ribs = int(ribs)
        if n_ribs not in PRESS_FIT_RIB_COUNTS:
            raise ValueError(f"ribs must be one of {PRESS_FIT_RIB_COUNTS}")

    p, n = clicked_face(mesh, point, "press-fit hole" if kind == "hole" else "press-fit pin")
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    warnings: list[str] = []

    if kind == "hole":
        axis = -n
        t = thickness_at(mesh, p, axis)
        if t < 0.6:
            raise ValueError("The wall is too thin here for a press-fit hole")
        f = {"center": p, "axis": axis, "radius": D / 2.0}
        feat_h = {"type": "hole", "axis": axis, "diameter": D}
        d_press, _ = fit_size_messages(feat_h, D, "press", up_v, prof)
        d_loose, _ = fit_size_messages(feat_h, D, "loose", up_v, prof)
        through = t <= L + HOLE_FLOOR_MM + 1e-6
        cut_d = t + OUT_MM if through else L
        actual_d = t if through else L
        chamfer = min(PRESS_FIT_CHAMFER_MM, round(actual_d * 0.25, 2))
        if chamfer < 0.2:
            chamfer = 0.0

        pieces: list[np.ndarray] = []
        shapes: list[dict] = []
        if n_ribs > 0:
            tip_d = round(max(d_press - PRESS_FIT_CRUSH_MM, 1.0), 2)
            bore_d = round(max(d_loose, tip_d + 2.0 * PRESS_FIT_MIN_RIB_H_MM), 2)
            r_bore, r_tip = bore_d / 2.0, tip_d / 2.0
            ring2d = _crush_hole_ring(r_bore, r_tip, n_ribs, lw)
            caps = _ear_clip(ring2d)
            if caps is None:
                raise ValueError("Could not build the crush-rib hole shape there")
            c, u, s, ax = _frame(f)
            to_part = lambda pts: c + pts[..., :1] * u + pts[..., 1:2] * s + pts[..., 2:3] * ax
            tri = to_part(_ring_prism(ring2d, caps, -OUT_MM, cut_d))
            pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
            shapes.append(_polygon_prism(Polygon(ring2d), to_part, -OUT_MM, cut_d, add=False))
        else:
            bore_d = round(d_press, 2)
            tip_d = bore_d
            r_bore = bore_d / 2.0
            pieces.append(_axis_prism(f, Point(0, 0).buffer(r_bore, HOLE_SIDES // 4), -OUT_MM, cut_d))
            shapes.append(_ring_shape(f, 0.0, r_bore, -OUT_MM, cut_d, False))
        if chamfer > 0.0:
            pieces.append(_cone_mesh(f, r_bore + chamfer + OUT_MM, r_bore, -OUT_MM, chamfer))
            shapes.append(_cone_shape(f, r_bore + chamfer + OUT_MM, r_bore, -OUT_MM, chamfer, False))

        wall = _wall_round(mesh, f, actual_d / 2.0, r_bore)
        if wall is not None and wall <= 0.05:
            warnings.append("The hole breaks out of the side here: move it further from the edge")
        elif wall is not None and wall < max(1.2, 3.0 * lw) - 1e-6:
            warnings.append(f"Only {max(wall, 0.0):.1f} mm of wall left round the press-fit hole: "
                            f"at least {max(1.2, 3.0 * lw):.1f} mm keeps press-fit force from splitting it")
        if abs(axis @ up_v) < 0.3 and bore_d >= 5.0:
            warnings.append("This press-fit hole lies on its side: its top may sag slightly without a teardrop")
        title = (f"Crush-rib press-fit hole (Ø{D:g} mm, {n_ribs} ribs)" if n_ribs
                 else f"Press-fit hole (Ø{D:g} mm)")
        depth_word = "through" if through else f"{L:g} mm deep"
        desc = (f"Cuts a Ø{bore_d:.2f} mm relief bore ({depth_word}) with {n_ribs} crush ribs narrowing to "
                f"Ø{tip_d:.2f} mm so a Ø{D:g} mm pin or bearing presses in cleanly across printer differences."
                if n_ribs else f"Cuts a Ø{bore_d:.2f} mm press-fit hole ({depth_word}) for a Ø{D:g} mm partner.")
        op = "cut"
        extra = {"kind": "hole", "partner_mm": D, "bore_diameter_mm": bore_d, "tip_diameter_mm": tip_d,
                 "depth_mm": round(float(actual_d), 2), "through": through, "ribs": n_ribs, "chamfer_mm": chamfer}
        if wall is not None:
            extra["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    else:
        t = thickness_at(mesh, p, -n)
        if t < 0.4:
            raise ValueError("The face is too thin here to anchor a press-fit pin")
        axis = n
        f = {"center": p, "axis": axis, "radius": D / 2.0}
        feat_p = {"type": "boss", "axis": axis, "diameter": D}
        d_press, _ = fit_size_messages(feat_p, D, "press", up_v, prof)
        d_loose, _ = fit_size_messages(feat_p, D, "loose", up_v, prof)
        tip_c = min(PRESS_FIT_CHAMFER_MM, round(D * 0.12, 2), round(L * 0.25, 2))
        foot_c = min(float(T["fillets"]["foot_radius_mm"]), round(L * 0.25, 2))
        if foot_c < 0.2:
            foot_c = 0.0
        if tip_c < 0.2:
            tip_c = 0.0

        pieces = []
        shapes = []
        if n_ribs > 0:
            tip_d = round(d_press + PRESS_FIT_CRUSH_MM, 2)
            core_d = round(max(min(d_loose, tip_d - 2.0 * PRESS_FIT_MIN_RIB_H_MM), 1.5), 2)
            r_core, r_tip = core_d / 2.0, tip_d / 2.0
        else:
            core_d = round(max(d_press, 1.5), 2)
            tip_d = core_d
            r_core, r_tip = core_d / 2.0, core_d / 2.0

        z_body_hi = L - tip_c
        pieces.append(_axis_prism(f, Point(0, 0).buffer(r_core, HOLE_SIDES // 4), -OUT_MM, z_body_hi))
        shapes.append(_ring_shape(f, 0.0, r_core, -OUT_MM, z_body_hi, True))
        if tip_c > 0.0:
            r_end = max(r_core - tip_c, 0.2)
            pieces.append(_cone_mesh(f, r_core, r_end, z_body_hi - 0.02, L))
            shapes.append(_cone_shape(f, r_core, r_end, z_body_hi - 0.02, L, True))
        if foot_c > 0.0:
            pieces.append(_cone_mesh(f, r_core + foot_c + OUT_MM, r_core, -OUT_MM, foot_c))
            shapes.append(_cone_shape(f, r_core + foot_c + OUT_MM, r_core, -OUT_MM, foot_c, True))
        if n_ribs > 0:
            c, u, s, ax = _frame(f)
            to_part = lambda pts: c + pts[..., :1] * u + pts[..., 1:2] * s + pts[..., 2:3] * ax
            r_in = max(r_core - 0.2, r_core * 0.6)
            base_w = min(max(2.0 * lw, 0.8), 2.0 * np.pi * r_core / (3.0 * n_ribs))
            tip_w = min(0.30, base_w * 0.35)
            z_rib_lo = foot_c if foot_c > 0.0 else -OUT_MM
            for k in range(n_ribs):
                phi = 2.0 * np.pi * k / n_ribs
                ca, sa = np.cos(phi), np.sin(phi)
                rx, ry = ca, sa
                tx, ty = -sa, ca
                hb, ht = base_w / 2.0, tip_w / 2.0
                # CCW trapezoidal crush rib from r_in out to r_tip.
                rib2d = np.array([
                    [r_in * rx - hb * tx, r_in * ry - hb * ty],
                    [r_tip * rx - ht * tx, r_tip * ry - ht * ty],
                    [r_tip * rx + ht * tx, r_tip * ry + ht * ty],
                    [r_in * rx + hb * tx, r_in * ry + hb * ty],
                ], float)
                caps = _ear_clip(rib2d)
                if caps is None:
                    continue
                tri = to_part(_ring_prism(rib2d, caps, z_rib_lo, z_body_hi))
                pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
                shapes.append(_polygon_prism(Polygon(rib2d), to_part, z_rib_lo, z_body_hi, add=True))

        _, u, s, _ = _frame(f)
        check_r = r_core + foot_c
        edge_ok = all(_on_face(mesh, p + (u * np.cos(a) + s * np.sin(a)) * (check_r - 0.05), n)
                      for a in np.linspace(0.0, 2.0 * np.pi, 8, endpoint=False))
        if not edge_ok:
            warnings.append("Part of the pin base reaches past the edge of this face: move it inward or make it smaller")
        if n @ up_v > 0.7 and D < float(T["pins"]["max_width_mm"]) and L >= float(T["pins"]["min_aspect"]) * D:
            warnings.append(f"This Ø{D:g} × {L:g} mm upright pin is slender and can snap along layer lines: "
                            "make it shorter, wider, or print it on its side if it takes side load")
        elif n @ up_v < 0.7:
            warnings.append("This pin sticks out sideways or downward: it will need support or print slightly oval")
        title = (f"Crush-rib press-fit pin (Ø{D:g} × {L:g} mm, {n_ribs} ribs)" if n_ribs
                 else f"Press-fit pin (Ø{D:g} × {L:g} mm)")
        desc = (f"Adds a Ø{core_d:.2f} × {L:g} mm pin with {n_ribs} crush ribs reaching Ø{tip_d:.2f} mm, a "
                f"{tip_c:g} mm tip lead-in chamfer and {foot_c:g} mm foot so it presses cleanly into a Ø{D:g} mm hole."
                if n_ribs else
                f"Adds a Ø{core_d:.2f} × {L:g} mm chamfered press-fit pin (sized for a Ø{D:g} mm mating hole).")
        op = "add"
        extra = {"kind": "pin", "partner_mm": D, "core_diameter_mm": core_d, "tip_diameter_mm": tip_d,
                 "length_mm": L, "ribs": n_ribs, "chamfer_mm": tip_c, "foot_mm": foot_c}

    edit = _edit(edit_id, "hand_press_fit", title, desc, pieces, op=op, param=None,
                 intent=_intent("hole" if op == "cut" else "boss", extra, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-708 support-free vent grille

VENT_STYLES = ("hex", "louvre")
VENT_AREA_RANGE = (6.0, 120.0)  # mm, grille width / height
VENT_SLOT_RANGE = (1.5, 15.0)  # mm, hex across-flats or perpendicular louvre opening
VENT_WALL_RANGE = (0.8, 10.0)  # mm, rib wall between openings (default 1.5 mm >= 3 × 0.42 mm lines)
VENT_MAX_CELLS = 60  # caps STEP B-rep boolean complexity on huge grilles


def _plane_section_at(mesh: Mesh, origin: np.ndarray, u: np.ndarray, v: np.ndarray, axis: np.ndarray,
                      depth: float) -> Polygon | None:
    """2D solid polygon covering ``(0, 0)`` in the ``(u, v, axis)`` plane at ``origin + axis * depth``."""
    from .slicer import section

    geom = section((mesh.triangles - (origin + axis * depth)) @ np.stack([u, v, axis]).T, 0.0)
    centre = Point(0.0, 0.0)
    for piece in getattr(geom, "geoms", [geom]):
        if not piece.is_empty and piece.geom_type == "Polygon" and piece.contains(centre):
            return piece
    return None


def vent_edit(mesh: Mesh, point, up, style: str = "hex", width: float = 24.0, height: float = 18.0,
              slot: float = 4.0, wall: float = 1.5, line_width: float = 0.42,
              edit_id: str = "hand-vent") -> dict:
    """Support-free ventilation grille on the clicked flat face ``point`` (part coordinates, T-708):
    - ``style="hex"``: honeycomb array of point-up regular hexagons (across-flats ``slot`` mm, rib wall ``wall`` mm),
      oriented with peaks pointing along print-up on vertical walls.
    - ``style="louvre"``: array of 45° angled louvre slots (perpendicular opening ``slot`` mm, blade wall ``wall`` mm)
      extruded through the wall at 45° relative to print-up so every blade and ceiling prints self-supported.
    Automatically skips cells that would break out of the face or run into a perpendicular flange behind the wall.
    Exact prisms for STEP."""
    from .features import _edit, _intent, _polygon_prism
    from .handedits import _ear_clip, _ring_prism

    if style not in VENT_STYLES:
        raise ValueError(f"style must be one of {VENT_STYLES}")
    W = float(np.clip(width, *VENT_AREA_RANGE))
    H = float(np.clip(height, *VENT_AREA_RANGE))
    slot_mm = float(np.clip(slot, *VENT_SLOT_RANGE))
    wall_mm = float(np.clip(wall, *VENT_WALL_RANGE))

    p, n = clicked_face(mesh, point, "vent grille")
    axis = -n
    t = thickness_at(mesh, p, axis)
    if t < 0.5:
        raise ValueError("The wall is too thin here for a vent grille")
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    dot_up = float(n @ up_v)

    # Right-handed face frame (u_dir, v_dir, axis) with v_dir aligned to print-up on vertical walls.
    if abs(dot_up) <= 0.7:
        v_dir = up_v - dot_up * n
        v_dir /= np.linalg.norm(v_dir)
    else:
        fr = PrintFrame(mesh, up_v)
        y_part = fr.dir_to_part([0.0, 1.0, 0.0])
        v_dir = y_part - float(y_part @ n) * n
        vn = float(np.linalg.norm(v_dir))
        v_dir = v_dir / vn if vn > 1e-6 else np.array([1.0, 0.0, 0.0])
    u_dir = np.cross(v_dir, axis)
    u_dir /= np.linalg.norm(u_dir)

    d_sec = min(t * 0.5, 0.5)
    face_poly = _plane_section_at(mesh, p, u_dir, v_dir, axis, d_sec)
    if face_poly is None:
        raise ValueError("Click on a solid flat wall where the vent grille should go")
    border = max(1.2, wall_mm)
    safe = face_poly.buffer(-border)
    if safe.is_empty:
        safe = face_poly.buffer(-0.5)
    if safe.is_empty:
        raise ValueError("This face is too small to fit a vent grille with a solid rim around it")

    pieces: list[np.ndarray] = []
    shapes: list[dict] = []
    warnings: list[str] = []
    capped = False

    if style == "hex":
        r_hex = slot_mm / np.sqrt(3.0)  # centre-to-vertex radius (across-flats = slot_mm)
        pitch_u = slot_mm + wall_mm
        pitch_v = pitch_u * np.sqrt(3.0) / 2.0
        # Point-up hexagon: vertices at 90°, 150°, 210°, 270°, 330°, 30° (peaks along ±v_dir).
        ang = np.pi / 2.0 + np.arange(6) * (np.pi / 3.0)
        hex_unit = np.column_stack([r_hex * np.cos(ang), r_hex * np.sin(ang)])
        max_rows = int(np.floor(max(H / 2.0 - r_hex, 0.0) / pitch_v)) + 1
        max_cols = int(np.floor(max(W / 2.0 - slot_mm / 2.0, 0.0) / pitch_u)) + 1
        cands: list[tuple[float, float, float]] = []
        for row in range(-max_rows, max_rows + 1):
            cv = row * pitch_v
            if abs(cv) + r_hex > H / 2.0 + 1e-6:
                continue
            off = (pitch_u / 2.0) if (row % 2) else 0.0
            for col in range(-max_cols - 1, max_cols + 2):
                cu = col * pitch_u + off
                if abs(cu) + slot_mm / 2.0 > W / 2.0 + 1e-6:
                    continue
                ring = hex_unit + np.array([cu, cv])
                cell_poly = Polygon(ring)
                if not safe.covers(cell_poly):
                    continue
                # Skip cells backed by a perpendicular flange/wall thicker than this wall.
                c3 = p + cu * u_dir + cv * v_dir
                if thickness_at(mesh, c3, axis) > t + 0.5:
                    continue
                cands.append((cu * cu + cv * cv, cu, cv))
        cands.sort(key=lambda x: x[0])
        if len(cands) > VENT_MAX_CELLS:
            cands = cands[:VENT_MAX_CELLS]
            capped = True
        to_part = lambda pts: p + pts[..., :1] * u_dir + pts[..., 1:2] * v_dir + pts[..., 2:3] * axis
        for _, cu, cv in cands:
            ring = hex_unit + np.array([cu, cv])
            caps = _ear_clip(ring)
            if caps is None:
                continue
            tri = to_part(_ring_prism(ring, caps, -OUT_MM, t + OUT_MM))
            pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
            shapes.append(_polygon_prism(Polygon(ring), to_part, -OUT_MM, t + OUT_MM, add=False))
        if abs(dot_up) <= 0.7 and slot_mm > 8.0:
            warnings.append(f"{slot_mm:g} mm hexagons on an upright wall have long angled top edges that may droop "
                            "slightly: use 4–6 mm hexes or 45° louvres for larger vents")
        open_area_mm2 = len(pieces) * (0.5 * np.sqrt(3.0) * slot_mm ** 2)
    else:
        # 45° louvre slats: perpendicular gap = slot_mm, perpendicular blade thickness = wall_mm.
        h_v = slot_mm * np.sqrt(2.0)
        w_v = wall_mm * np.sqrt(2.0)
        pitch_v = h_v + w_v
        back_poly = _plane_section_at(mesh, p, u_dir, v_dir, axis, max(t - d_sec, d_sec))
        safe_back = back_poly.buffer(-border) if back_poly is not None else safe
        if safe_back.is_empty:
            safe_back = back_poly.buffer(-0.5) if back_poly is not None else safe
        n_rows = max(1, int(np.floor((H + w_v) / pitch_v)))
        if n_rows > VENT_MAX_CELLS:
            n_rows = VENT_MAX_CELLS
            capped = True
        row_centers = [(i - (n_rows - 1) / 2.0) * pitch_v for i in range(n_rows)]
        to_part_u = lambda pts: p + pts[..., :1] * v_dir + pts[..., 1:2] * axis + pts[..., 2:3] * u_dir
        slat_area = 0.0
        for v_mid in row_centers:
            vf_lo, vf_hi = v_mid - t / 2.0 - h_v / 2.0, v_mid - t / 2.0 + h_v / 2.0
            vb_lo, vb_hi = v_mid + t / 2.0 - h_v / 2.0, v_mid + t / 2.0 + h_v / 2.0
            # Clip horizontal slat extent inside [-W/2, W/2], safe front wall, and safe back wall.
            u_lo, u_hi = -W / 2.0, W / 2.0
            front_box = Polygon([(u_lo, vf_lo), (u_hi, vf_lo), (u_hi, vf_hi), (u_lo, vf_hi)])
            back_box = Polygon([(u_lo, vb_lo), (u_hi, vb_lo), (u_hi, vb_hi), (u_lo, vb_hi)])
            if not safe.covers(front_box) or not safe_back.covers(back_box):
                # Try shrinking horizontal extent to the intersection of safe front & back strips.
                f_int = safe.intersection(front_box)
                b_int = safe_back.intersection(back_box)
                if f_int.is_empty or b_int.is_empty:
                    continue
                u_lo = max(f_int.bounds[0], b_int.bounds[0])
                u_hi = min(f_int.bounds[2], b_int.bounds[2])
                if u_hi - u_lo < max(slot_mm, 3.0):
                    continue
                f2 = Polygon([(u_lo, vf_lo), (u_hi, vf_lo), (u_hi, vf_hi), (u_lo, vf_hi)])
                b2 = Polygon([(u_lo, vb_lo), (u_hi, vb_lo), (u_hi, vb_hi), (u_lo, vb_hi)])
                if not safe.covers(f2) or not safe_back.covers(b2):
                    continue
            # Also check the slat doesn't run into a perpendicular flange behind its ends.
            u_mid = 0.5 * (u_lo + u_hi)
            if thickness_at(mesh, p + u_mid * u_dir + (v_mid - t / 2.0) * v_dir, axis) > t + 0.5:
                continue
            # CCW 45° parallelogram in (v_dir, axis) extruded along u_dir (det([v_dir, axis, u_dir]) = +1).
            ring_va = np.array([
                [vf_lo - OUT_MM, -OUT_MM], [vf_hi - OUT_MM, -OUT_MM],
                [vb_hi + OUT_MM, t + OUT_MM], [vb_lo + OUT_MM, t + OUT_MM],
            ], float)
            caps = _ear_clip(ring_va)
            if caps is None:
                continue
            tri = to_part_u(_ring_prism(ring_va, caps, u_lo, u_hi))
            pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
            shapes.append(_polygon_prism(Polygon(ring_va), to_part_u, u_lo, u_hi, add=False))
            slat_area += (u_hi - u_lo) * slot_mm
        if t > 12.0:
            warnings.append(f"This wall is {t:.1f} mm thick: 45° louvres shift {t:.0f} mm across the back face "
                            "(best on walls 1.5–6 mm thick)")
        open_area_mm2 = slat_area

    if not pieces:
        raise ValueError("No vent openings fit inside this area on this face: make the grille area larger, "
                         "shrink the openings, or move away from the edge")
    if wall_mm < 2.0 * line_width - 1e-6:
        warnings.append(f"Walls between openings ({wall_mm:g} mm) are thinner than 2 nozzle lines "
                        f"({2.0 * line_width:.2f} mm): they may print weak or stringy")
    elif wall_mm < 3.0 * line_width - 1e-6:
        warnings.append(f"Walls between openings ({wall_mm:g} mm) are under 3 nozzle lines ({3.0 * line_width:.2f} mm): "
                        "1.5 mm or more prints more cleanly")
    if capped:
        warnings.append(f"Capped at {VENT_MAX_CELLS} vent openings to keep the CAD file fast: use larger openings to "
                        "cover a bigger area")

    count = len(pieces)
    kind_word = "point-up hex vent grille" if style == "hex" else "45° louvre vent grille"
    title = f"{kind_word.capitalize()} ({count} {'cells' if style == 'hex' else 'slots'})"
    desc = (f"Cuts {count} {'point-up hexagon' if style == 'hex' else '45° angled louvre'} vent openings "
            f"({slot_mm:g} mm opening, {wall_mm:g} mm wall between, ~{open_area_mm2 / 100:.1f} cm² airflow) "
            f"through this {t:.1f} mm wall — prints without support.")
    extra = {"style": style, "width_mm": W, "height_mm": H, "slot_mm": slot_mm, "wall_mm": wall_mm,
             "count": count, "open_area_mm2": round(float(open_area_mm2), 1)}
    edit = _edit(edit_id, "hand_vent", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hole", extra, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-709 local thin-wall thickener

THICKEN_SIDES = ("both", "this")
THICKEN_LINES_RANGE = (2.0, 6.0)  # printed lines; auto thicken_walls (features.PARAMS["wall_lines"]) is 2–4
THICKEN_MM_RANGE = (0.8, 10.0)  # mm, optional explicit target wall thickness


def thicken_wall_edit(mesh: Mesh, point, up, lines: float = 3.0, thickness: float | None = None,
                      side: str = "both", profile=None, edit_id: str = "hand-thicken") -> dict:
    """Thicken the thin wall clicked at ``point`` (part coordinates, T-709): the hand-placed local version of
    ``additions.thicken_walls``. Grows the clicked wall to ``thickness`` mm (or ``lines`` printed lines when
    ``thickness`` is None) on ``"both"`` sides or ``"this"`` clicked face only, staying clear of nearby walls so
    no gap fuses shut. Handles both upright walls (reusing ``additions.thicken_wall_at`` / ``_slabs``) and thin
    horizontal plates/floors (via ``face_frame``). Exact prisms for STEP."""
    from .additions import extrude, thicken_wall_at
    from .faceframe import face_frame as build_frame
    from .features import _edit, _intent, _polygon_prism
    from .profile import Profile

    if side not in THICKEN_SIDES:
        raise ValueError(f"side must be one of {THICKEN_SIDES}")
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    if thickness is not None:
        target_mm = round(float(np.clip(thickness, *THICKEN_MM_RANGE)), 2)
        n_lines = round(target_mm / lw, 1)
    else:
        n_lines = float(np.clip(lines, *THICKEN_LINES_RANGE))
        target_mm = round(n_lines * lw, 2)

    p, n = clicked_face(mesh, point, "thin wall")
    t = thickness_at(mesh, p, -n)
    if t < 0.1:
        raise ValueError("Could not measure a wall thickness there: click a flat wall face")
    if t >= target_mm - 0.05:
        raise ValueError(f"This wall is already {t:.2f} mm thick (at least {target_mm:.2f} mm): "
                         "pick a thicker target or click a thinner wall")

    up_v = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up_v)
    p_pr = fr.to_print(p)
    n_pr = n @ fr.r.T
    warnings: list[str] = []

    if abs(n_pr[2]) <= 0.7:
        w = thicken_wall_at(fr.mesh, p_pr, n_pr, prof, target_mm, side=side, wall_mm=t)
        if w is None:
            raise ValueError(f"No wall thinner than {target_mm:.2f} mm found at that spot: "
                             "try a thicker target or click the side of the thin wall")
        pieces = [fr.to_part(piece) for piece in w["pieces"]]
        shapes = [_polygon_prism(poly, fr.to_part, z0, z1, add=True) for poly, z0, z1 in w["prisms"]]
        from_mm = round(float(w["width"]), 2)
        if w.get("clipped"):
            warnings.append("Growth was trimmed near a neighbouring wall so the gap between them won't fuse shut")
        if w["z0"] > 0.2:
            warnings.append("This thickened wall starts above the bed: check that any stepped underside prints cleanly")
    else:
        # Thin horizontal floor / lid / plate: thicken along the clicked face normal using its exact 2D outline.
        ff = build_frame(mesh, p, up_v)
        origin = np.asarray(ff["origin"], float)
        u_f = np.asarray(ff["u"], float)
        v_f = np.asarray(ff["v"], float)
        n_f = np.asarray(ff["normal"], float)
        face_poly = Polygon(ff["outline"], ff["holes"])
        if face_poly.is_empty or face_poly.area < 0.5:
            raise ValueError("Click on a flat face of the thin wall to thicken it")
        delta = target_mm - t
        to_part_f = lambda pts: origin + pts[..., :1] * u_f + pts[..., 1:2] * v_f + pts[..., 2:3] * n_f
        pieces, shapes = [], []
        back_z = float(fr.to_print(p - n_f * t)[2])
        if side == "both" and not (n_pr[2] > 0.7 and back_z < 0.15) and not (n_pr[2] < -0.7 and p_pr[2] < 0.15):
            half_d = delta / 2.0
            for d0, d1 in ((-OUT_MM, half_d), (-t - half_d, -t + OUT_MM)):
                tri = extrude(face_poly, d0, d1)
                if tri is None:
                    continue
                placed = to_part_f(tri)
                pieces.append(placed if Mesh(placed).volume() > 0 else placed[:, ::-1])
                shapes.append(_polygon_prism(face_poly, to_part_f, d0, d1, add=True))
        else:
            if side == "both" and ((n_pr[2] > 0.7 and back_z < 0.15) or (n_pr[2] < -0.7 and p_pr[2] < 0.15)):
                warnings.append("The opposite side sits on the bed, so all added thickness went onto the top face")
                d0, d1 = (-OUT_MM, delta) if n_pr[2] > 0.7 else (-t - delta, -t + OUT_MM)
            else:
                if n_pr[2] < -0.7 and p_pr[2] < 0.15:
                    warnings.append("This face sits on the bed: growing outward extends below the original base")
                d0, d1 = -OUT_MM, delta
            tri = extrude(face_poly, d0, d1)
            if tri is None:
                raise ValueError("Could not build the thickened plate shape on this face")
            placed = to_part_f(tri)
            pieces.append(placed if Mesh(placed).volume() > 0 else placed[:, ::-1])
            shapes.append(_polygon_prism(face_poly, to_part_f, d0, d1, add=True))
        from_mm = round(float(t), 2)

    if not pieces:
        raise ValueError("Could not build the thickened wall there")
    if side == "both":
        warnings.append("Grows on both sides of the wall: check that nothing needs to fit tightly beside it")
    title = f"Thicken {from_mm:.2f} mm wall to {target_mm:.2f} mm"
    side_word = "both sides" if side == "both" else "this side only"
    lines_note = f" (~{n_lines:g} lines)" if thickness is None else ""
    desc = (f"Grows this {from_mm:.2f} mm wall to {target_mm:.2f} mm{lines_note} on {side_word}, "
            "staying clear of nearby walls so gaps don't fuse shut.")
    extra = {"from_mm": from_mm, "to_mm": target_mm, "lines": round(float(n_lines), 2), "side": side}
    edit = _edit(edit_id, "hand_thicken_wall", title, desc, pieces, op="add", param=None,
                 intent=_intent("slab", extra, shapes))
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-710 print-in-place hinge with 45° cone pins

PIP_HINGE_DIRECTIONS = ("auto", "x", "y")
PIP_HINGE_KNUCKLES_RANGE = (3, 9)  # odd counts (3, 5, 7) are symmetric; accepts 3..9
PIP_HINGE_DIAMETER_RANGE = (4.0, 20.0)  # mm, knuckle barrel outer diameter
PIP_HINGE_AUTO_DIAM_RANGE = (6.0, 10.0)  # mm, auto barrel diameter clamped from local plate thickness
PIP_HINGE_CLEARANCE_RANGE = (0.2, 1.5)  # mm, radial & axial clearance between the two halves
PIP_HINGE_CONE_GAP_RANGE = (0.2, 1.2)  # mm, perpendicular clearance between 45° male & female cones
PIP_HINGE_MIN_KNUCKLE_MM = 3.0  # minimum solid knuckle length along the hinge axis
PIP_HINGE_MIN_CONE_R_MM = 0.8  # minimum male/female cone radius so the pivot holds cleanly
PIP_HINGE_FLAT_TOL = 0.985  # |n_pr · up| >= cos(10°): clicked face must be parallel to the bed
PIP_HINGE_BED_FLAT_SHARE = 0.08  # barrel sits slightly into the bed (<= 0.25 mm) for flat bed contact, no tangency
PIP_HINGE_BED_FLAT_MAX_MM = 0.25


def _revol_mesh(f: dict, profile_rz: list[tuple[float, float]], sides: int = HOLE_SIDES) -> np.ndarray:
    """Closed solid of revolution around ``f['axis']`` through ``f['center']`` for a simple closed 2D ``(r, s)``
    profile touching the axis (``r == 0``) at its first and last vertices and ``r > 0`` in between."""
    from .features import _frame

    c, u, s_vec, a = _frame(f)
    ang = np.linspace(0.0, 2.0 * np.pi, sides, endpoint=False)
    radial_dirs = np.cos(ang)[:, None] * u + np.sin(ang)[:, None] * s_vec
    rings = [c + a * z if r <= 1e-9 else (c + a * z) + radial_dirs * r for r, z in profile_rz]
    tris = []
    n_pts = len(profile_rz)
    for k in range(n_pts - 1):
        r0, _ = profile_rz[k]
        r1, _ = profile_rz[k + 1]
        p0, p1 = rings[k], rings[k + 1]
        if r0 <= 1e-9 and r1 <= 1e-9:
            continue
        if r0 <= 1e-9:
            for i in range(sides):
                tris.append([p0, p1[(i + 1) % sides], p1[i]])
        elif r1 <= 1e-9:
            for i in range(sides):
                tris.append([p0[i], p0[(i + 1) % sides], p1])
        else:
            for i in range(sides):
                j = (i + 1) % sides
                tris.append([p0[i], p0[j], p1[j]])
                tris.append([p0[i], p1[j], p1[i]])
    t = np.asarray(tris, float)
    return t if Mesh(t).volume() > 0 else t[:, ::-1]


def _revol_shape(f: dict, profile_rz: list[tuple[float, float]], add: bool = False) -> dict:
    """Exact CAD solid of revolution (``BRepPrimAPI_MakeRevol`` in web/brep.js) around ``f['axis']``."""
    from .features import _r

    return {"kind": "revol", "center": _r(f["center"]), "axis": _r(f["axis"]),
            "profile": [[_r(r), _r(z)] for r, z in profile_rz], "add": bool(add)}


def _diff_shape(base: dict, cut: dict, add: bool = False) -> dict:
    """Exact CAD boolean difference ``base \\ cut`` (``BRepAlgoAPI_Cut`` in web/brep.js)."""
    return {"kind": "diff", "base": base, "cut": cut, "add": bool(add)}


def _pip_knuckle_prism_2d(R: float, c: float, z_axis: float, z_bot: float, z_hi_cut: float,
                          side_sign: float) -> np.ndarray:
    """CCW 2D ``(x, z)`` outer clearance prism for one knuckle before subtracting the barrel cylinder ``r = R``.
    ``side_sign = +1`` cuts the ``+x`` half free (knuckle stays attached to ``x < 0``); ``-1`` mirrors across ``x = 0``.
    Above the barrel centre the outer wall tapers inward at 45° (tangent to ``r = R + c``) so thick parts print
    without support."""
    rc = R + c
    s2 = np.sqrt(2.0)
    z_45 = z_axis + rc * (s2 - 1.0)
    z_join = z_axis + rc * s2 - c / 2.0
    z_top = max(z_hi_cut, z_join + 0.5)
    pts = [
        [0.0, z_bot],
        [rc, z_bot],
        [rc, z_45],
        [c / 2.0, z_join],
        [c / 2.0, z_top],
        [-c / 2.0, z_top],
        [-c / 2.0, z_axis],
        [0.0, z_axis],
    ]
    if side_sign < 0:
        pts = [[-x, z] for x, z in reversed(pts)]
    return np.asarray(pts, float)


def pip_hinge_edit(mesh: Mesh, point, up, knuckles: int = 3, diameter: float | None = None,
                   clearance: float | None = None, cone_gap: float | None = None, direction: str = "auto",
                   profile=None, edit_id: str = "hand-pip-hinge") -> dict:
    """Print-in-place knuckle hinge with 45° self-supporting cone pins (T-710): splits the part along a plane
    perpendicular to the clicked flat face at ``point`` (part coordinates) for build direction ``up``, creating
    ``knuckles`` interleaved round barrels alternating between the two halves with 45° male/female cone pivots
    between neighbours and at least ``clearance`` (and ``cone_gap`` on the cones) everywhere between the two
    halves. Works in PLA, PETG, ABS and other rigid filaments (unlike ``hinge_edit``'s living hinge). Refuses
    when the clicked face / hinge axis does not lie flat (parallel to the bed). Exact CAD solids (``ring``,
    ``prism``, ``revol``, ``diff``) for STEP write-back."""
    from .features import _edit, _intent, _polygon_prism, _ring_shape
    from .handedits import _ear_clip, _ring_prism
    from .profile import Profile, load_data
    from .slicer import parts, section

    if direction not in PIP_HINGE_DIRECTIONS:
        raise ValueError(f"direction must be one of {PIP_HINGE_DIRECTIONS}")
    n_k = int(np.clip(int(knuckles), *PIP_HINGE_KNUCKLES_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    T = load_data("thresholds")
    measured = (prof.material.get("fit_gap_mm") or {})
    # Default clearance from thresholds.yaml fits.gap_mm["loose"] (0.5 mm, Maker's Muse clearance gauge & Prusa KB),
    # or the user's calibrated loose fit gap when set. Default cone_gap matches clearance so gap >= clearance holds
    # everywhere between the two halves unless the user deliberately tightens the cone gap.
    default_clear = float(measured.get("loose", T["fits"]["gap_mm"]["loose"]))
    c = float(np.clip(default_clear if clearance is None else float(clearance), *PIP_HINGE_CLEARANCE_RANGE))
    g = float(np.clip(c if cone_gap is None else float(cone_gap), *PIP_HINGE_CONE_GAP_RANGE))

    p, n = clicked_face(mesh, point, "print-in-place hinge")
    up_v = np.asarray(up, float) / np.linalg.norm(up)
    frame = PrintFrame(mesh, up_v)
    p_pr = frame.to_print(p)
    n_pr = n @ frame.r.T
    if abs(float(n_pr[2])) < PIP_HINGE_FLAT_TOL:
        raise ValueError("A print-in-place hinge's axis must lie flat (parallel to the print bed) so its 45° cone "
                         "pins print without support. Click a flat top or bottom face, or lay the part flat on the bed")

    # Measure local plate thickness [z_lo, z_hi] through the clicked spot.
    if n_pr[2] > 0:
        z_hi = float(p_pr[2])
        t_local = thickness_at(frame.mesh, p_pr, np.array([0.0, 0.0, -1.0]))
        z_lo = z_hi - t_local
    else:
        z_lo = float(p_pr[2])
        t_local = thickness_at(frame.mesh, p_pr, np.array([0.0, 0.0, 1.0]))
        z_hi = z_lo + t_local
    if t_local < 1.5:
        raise ValueError(f"The part is only {t_local:.1f} mm thick here: a print-in-place hinge needs at least "
                         "1.5 mm of thickness")

    D = (round(float(np.clip(t_local, *PIP_HINGE_AUTO_DIAM_RANGE)), 1) if diameter is None
         else float(np.clip(float(diameter), *PIP_HINGE_DIAMETER_RANGE)))
    R = D / 2.0

    sec_z = z_lo + min(t_local * 0.5, 1.0)
    slice_polys = parts(section(frame.mesh.triangles, sec_z), min_area=0.5)
    pt2 = Point(p_pr[0], p_pr[1])
    slice_poly = next((poly for poly in slice_polys if poly.buffer(0.5).covers(pt2)), None)
    if slice_poly is None:
        raise ValueError("Click on a solid flat area of the part where the hinge should go")

    origin_xy = p_pr[:2].copy()
    if direction == "x":
        d2 = np.array([1.0, 0.0])
    elif direction == "y":
        d2 = np.array([0.0, 1.0])
    else:
        seg_x = _segment_through(slice_poly, origin_xy, np.array([1.0, 0.0]))
        seg_y = _segment_through(slice_poly, origin_xy, np.array([0.0, 1.0]))
        len_x = (seg_x[1] - seg_x[0]) if seg_x else float("inf")
        len_y = (seg_y[1] - seg_y[0]) if seg_y else float("inf")
        d2 = np.array([1.0, 0.0]) if len_x < len_y - 1e-3 else np.array([0.0, 1.0])

    seg = _segment_through(slice_poly, origin_xy, d2)
    if seg is None:
        raise ValueError("Could not find a solid hinge line across the part here")
    s_lo, s_hi = seg
    span_mm = float(s_hi - s_lo)

    # Right-handed frame (x_dir, z_dir, s_dir) in print coordinates: x_dir across the hinge, z_dir up, s_dir along axis.
    s_dir = np.array([d2[0], d2[1], 0.0], float)
    z_dir = np.array([0.0, 0.0, 1.0], float)
    x_dir = np.cross(z_dir, s_dir)
    need_side = R + c + 0.8
    if not (slice_poly.covers(Point(origin_xy + x_dir[:2] * need_side))
            and slice_poly.covers(Point(origin_xy - x_dir[:2] * need_side))):
        raise ValueError("Click further inside the part away from the edge so solid plastic stays on both sides "
                         "of the hinge")

    pitch = span_mm / n_k
    knuckle_solid = pitch - c
    if knuckle_solid < PIP_HINGE_MIN_KNUCKLE_MM - 1e-6:
        raise ValueError(f"Only {span_mm:.1f} mm along this hinge line is too short for {n_k} knuckles "
                         f"({knuckle_solid:.1f} mm each): use fewer knuckles or click along a longer span")

    # Barrel sits slightly into z_lo for a clean flat bed-adhesion strip and zero tangency with z_lo or z_hi.
    bed_flat = min(PIP_HINGE_BED_FLAT_MAX_MM, round(PIP_HINGE_BED_FLAT_SHARE * R, 3))
    z_axis = z_lo + R - bed_flat
    if abs((z_axis + R) - z_hi) < 0.08:
        bed_flat = min(round(bed_flat + 0.1, 3), round(0.15 * R, 3))
        z_axis = z_lo + R - bed_flat

    # 45° cone pin & socket sizing: wall >= max(0.85, 2 lines), depth <= 40% of solid knuckle so double-female
    # inner knuckles keep a solid core between their two sockets.
    min_wall = max(0.85, 2.0 * lw)
    r_cap = min(R - min_wall, 0.70 * R, 0.40 * knuckle_solid)
    delta_r = g * np.sqrt(2.0) - c  # r_female - r_male for exact 45° cones separated by perpendicular gap g
    if delta_r >= 0:
        r_f = r_cap
        r_m = r_f - delta_r
    else:
        r_m = r_cap
        r_f = r_m + delta_r
    if r_m < PIP_HINGE_MIN_CONE_R_MM - 1e-6 or r_f < PIP_HINGE_MIN_CONE_R_MM - 1e-6:
        raise ValueError(f"A Ø{D:g} mm knuckle is too small for {c:g} mm clearance and {g:g} mm cone gap: "
                         "increase the knuckle diameter or reduce the clearance")

    o_xy = np.array([p_pr[0], p_pr[1], 0.0], float)
    to_part_xzs = lambda pts: frame.to_part(o_xy + pts[..., :1] * x_dir + pts[..., 1:2] * z_dir + pts[..., 2:3] * s_dir)
    axis_part = frame.dir_to_part(s_dir)
    axis_part = axis_part / np.linalg.norm(axis_part)
    axis_center = frame.to_part(o_xy + z_dir * z_axis)
    f_axis = {"center": axis_center, "axis": axis_part, "radius": R}

    z_top_part = float(frame.mesh.bounds()[1][2]) + OUT_MM
    z_bot_cut = z_lo - min(bed_flat * 0.5, 0.1)

    pieces: list[np.ndarray] = []
    ops: list[str] = []
    shapes: list[dict] = []

    # Add the flat-bottomed barrel cylinder only when the barrel rises above (or extends outside) the local plate.
    barrel_inside = (z_axis + R <= z_hi - 0.05) and all(
        slice_poly.covers(Point(origin_xy + x_dir[:2] * dx + s_dir[:2] * ds))
        for dx in (-R + 0.05, R - 0.05) for ds in (s_lo + 0.1, 0.5 * (s_lo + s_hi), s_hi - 0.1)
    )
    if not barrel_inside:
        disc = Point(0.0, z_axis).buffer(R, HOLE_SIDES // 4)
        clip_box = Polygon([(-R - 1.0, z_lo), (R + 1.0, z_lo), (R + 1.0, z_axis + R + 1.0), (-R - 1.0, z_axis + R + 1.0)])
        barrel_2d = shapely.geometry.polygon.orient(disc.intersection(clip_box), 1.0)
        b_ring = np.asarray(barrel_2d.exterior.coords)[:-1]
        b_caps = _ear_clip(b_ring)
        if b_caps is None:
            raise ValueError("Could not build the hinge barrel shape here")
        placed_b = to_part_xzs(_ring_prism(b_ring, b_caps, s_lo, s_hi))
        pieces.append(placed_b if Mesh(placed_b).volume() > 0 else placed_b[:, ::-1])
        ops.append("add")
        below_2d = Polygon([(-R - 1.0, z_axis - R - 1.0), (R + 1.0, z_axis - R - 1.0),
                            (R + 1.0, z_lo), (-R - 1.0, z_lo)])
        shapes.append(_diff_shape(
            _ring_shape(f_axis, 0.0, R, s_lo, s_hi, True),
            _polygon_prism(below_2d, to_part_xzs, s_lo - 1.0, s_hi + 1.0, add=False),
            add=True,
        ))

    # Cut clearance around each knuckle, alternating sides (even knuckles attach to x < 0, odd to x > 0).
    cuts = [s_lo + i * pitch for i in range(n_k + 1)]
    disc_cyl = Point(0.0, z_axis).buffer(R, HOLE_SIDES // 4)
    for k in range(n_k):
        side_sign = 1.0 if (k % 2 == 0) else -1.0
        sa = (s_lo - OUT_MM) if k == 0 else (cuts[k] - c / 2.0)
        sb = (s_hi + OUT_MM) if k == n_k - 1 else (cuts[k + 1] + c / 2.0)
        prism_2d = _pip_knuckle_prism_2d(R, c, z_axis, z_bot_cut, z_top_part, side_sign)
        prism_poly = Polygon(prism_2d)
        cut_poly = prism_poly.difference(disc_cyl)
        for sub in _parts(cut_poly):
            sub = shapely.geometry.polygon.orient(sub, 1.0)
            ring = np.asarray(sub.exterior.coords)[:-1]
            caps = _ear_clip(ring)
            if caps is None:
                raise ValueError("Could not build the hinge clearance cut shape here")
            placed = to_part_xzs(_ring_prism(ring, caps, sa, sb))
            pieces.append(placed if Mesh(placed).volume() > 0 else placed[:, ::-1])
            ops.append("cut")
        shapes.append(_diff_shape(
            _polygon_prism(prism_poly, to_part_xzs, sa, sb, add=False),
            _ring_shape(f_axis, 0.0, R, sa - 0.5, sb + 0.5, False),
            add=False,
        ))

    # Cut the N - 1 revolved 45° conical gaps between neighbouring knuckles (symmetric: even knuckles carry the male
    # cones pointing into odd knuckles' female sockets so the two halves lock axially from both ends).
    r_cut = R + min(c * 0.5, 0.2)
    dy_cone = g * np.sqrt(2.0)
    for j in range(n_k - 1):
        s_mid = cuts[j + 1]
        s_a = s_mid - c / 2.0
        s_b = s_mid + c / 2.0
        if j % 2 == 0:
            # Male cone on knuckle j (-s) pointing +s into female socket on knuckle j + 1 (+s).
            prof_rz = [
                (0.0, s_a + r_m),
                (r_m, s_a),
                (r_cut, s_a),
                (r_cut, s_b),
                (r_f, s_b),
                (0.0, s_a + r_m + dy_cone),
            ]
        else:
            # Male cone on knuckle j + 1 (+s) pointing -s into female socket on knuckle j (-s).
            prof_rz = [
                (0.0, s_b - r_m - dy_cone),
                (r_f, s_a),
                (r_cut, s_a),
                (r_cut, s_b),
                (r_m, s_b),
                (0.0, s_b - r_m),
            ]
        pieces.append(_revol_mesh(f_axis, prof_rz, sides=HOLE_SIDES))
        ops.append("cut")
        shapes.append(_revol_shape(f_axis, prof_rz, add=False))

    warnings: list[str] = []
    if z_lo > 0.2:
        warnings.append(f"This hinge sits {z_lo:.1f} mm above the print bed: its knuckles will need support "
                        "underneath, or orient the hinged face flat on the bed")
    if D - bed_flat > t_local + 0.1:
        warnings.append(f"The Ø{D:g} mm hinge barrel stands {D - bed_flat - t_local:.1f} mm proud above this "
                        f"{t_local:.1f} mm thick part")
    min_open = float(T["gaps"]["open_to_mm"])
    if c < min_open - 1e-6 or g < min_open - 1e-6:
        warnings.append(f"Clearance under {min_open:g} mm can fuse shut on many printers: check your fit test or "
                        "use 0.35–0.5 mm")
    cone_overlap = float(r_m - c)
    if cone_overlap < 0.8:
        warnings.append(f"The 45° cone pins only reach {max(cone_overlap, 0.0):.1f} mm into each knuckle: "
                        "use a larger diameter or fewer knuckles for a stronger hinge")

    title = f"Print-in-place hinge ({n_k} knuckles, Ø{D:g} mm)"
    desc = (f"Splits the part along a {span_mm:.1f} mm line into {n_k} interleaved Ø{D:g} mm knuckles with "
            f"self-supporting 45° cone pins ({c:g} mm clearance, {g:g} mm cone gap) — prints assembled in one piece "
            "without support in PLA, PETG or ABS.")
    extra = {
        "knuckles": n_k,
        "diameter_mm": round(D, 2),
        "clearance_mm": round(c, 3),
        "cone_gap_mm": round(g, 3),
        "span_mm": round(span_mm, 2),
        "cone_angle_deg": 45.0,
        "cone_radius_mm": round(float(r_m), 3),
        "axis": [round(float(v), 6) for v in axis_part],
        "axis_center": [round(float(v), 4) for v in axis_center],
    }
    edit = _edit(edit_id, "hand_pip_hinge", title, desc, pieces, op="cut", param=None,
                 intent=_intent("hinge", extra, shapes))
    if "add" in ops:
        edit["piece_ops"] = ops
    edit["warnings"] = warnings
    edit.update(extra)
    return edit


# ---------------------------------------------------------------- T-686 pattern combiner


def apply_pattern(mesh: Mesh, point, up, pattern: dict | None, builder, edit_id: str) -> dict:
    """Run single-point tool ``builder(pt, sub_id)`` over every position of ``pattern`` (row, grid, 4 corners or
    circle of N; T-686) and return one combined design edit with all N exact CAD shapes, so Undo removes the lot and
    the STEP write-back applies every shape exactly. Passes straight through when ``pattern`` is empty or "single"."""
    from .faceframe import pattern_points_3d

    if not pattern or pattern.get("kind") in (None, "", "single", "none"):
        return builder([float(v) for v in point], edit_id)

    pts3d, summary = pattern_points_3d(mesh, point, up, pattern)
    edits = [builder(pt, f"{edit_id}-{i}") for i, pt in enumerate(pts3d)]
    if len(edits) == 1:
        return edits[0]

    first = edits[0]
    mesh_bytes = b"".join(e["mesh"] for e in edits)
    pieces = [int(n) for e in edits for n in e["pieces"]]
    mixed_ops = any("piece_ops" in e for e in edits) or len({e["op"] for e in edits}) > 1
    piece_ops = (
        [op for e in edits for op in (e.get("piece_ops") or [e["op"]] * len(e["pieces"]))]
        if mixed_ops else None
    )

    intent = None
    if first.get("intent"):
        shapes = [sh for e in edits for sh in (e.get("intent") or {}).get("shapes", [])]
        params = {**(first["intent"].get("params") or {}), "pattern": summary["kind"], "count": len(edits)}
        intent = {**first["intent"], "params": params, "shapes": shapes}

    warnings: list[str] = []
    for e in edits:
        for w in e.get("warnings") or ():
            if w not in warnings:
                warnings.append(w)

    out = dict(first)
    out["id"] = edit_id
    out["title"] = f"{len(edits)} × {first['title']}"
    out["description"] = f"{first['description']} Placed as {summary['label']}."
    out["mesh"] = mesh_bytes
    out["pieces"] = pieces
    if piece_ops is not None:
        out["piece_ops"] = piece_ops
    else:
        out.pop("piece_ops", None)
    out["intent"] = intent
    out["warnings"] = warnings
    out["pattern"] = summary
    out["pattern_points"] = [[round(float(v), 4) for v in pt] for pt in pts3d]

    walls = [float(e["wall_left_mm"]) for e in edits if e.get("wall_left_mm") is not None]
    if walls:
        out["wall_left_mm"] = round(min(walls), 2)
    grows = [float(e["grows_mm"]) for e in edits if e.get("grows_mm") is not None]
    if grows:
        out["grows_mm"] = round(max(grows), 3)
    pauses = [int(e["pause_layer"]) for e in edits if e.get("pause_layer") is not None]
    if pauses:
        out["pause_layer"] = min(pauses)
        if len(set(pauses)) > 1:
            warnings.append(f"This face is tilted, so the pockets close across layers {min(pauses)}–{max(pauses)}")

    return out


# ---------------------------------------------------------------- Designed supports helpers (T-688..T-692)


def _ds_thresholds() -> dict:
    from .profile import load_data

    return load_data("thresholds")["designed_supports"]


def _ds_mat_key(profile) -> str:
    if profile is None:
        return "pla"
    return str(profile.material.get("based_on", profile.material_id)).lower()


def _is_tpu(profile) -> bool:
    if profile is None:
        return False
    mat = _ds_mat_key(profile)
    name = str(profile.material.get("name", "")).lower()
    return "tpu" in mat or "tpe" in mat or "flex" in mat or "tpu" in name or "flex" in name


def _snap_layers(mm: float, layer_height: float, min_layers: int = 1) -> float:
    """Snap a vertical gap or thickness to whole multiples of ``layer_height`` (slicers quantize Z to layers)."""
    lh = max(float(layer_height), 0.04)
    return round(max(int(min_layers), int(round(float(mm) / lh))) * lh, 4)


def _ds_z_gap(profile, override: float | None = None) -> tuple[float, int]:
    """Snapped Z gap (mm) and layer count for a designed support from thresholds.yaml (research/designed_supports.md §2.2)."""
    DS = _ds_thresholds()["z_gap_mm"]
    lh = float(profile.layer_height) if profile else 0.2
    raw = float(override) if override is not None else float(DS.get(_ds_mat_key(profile), DS["default"]))
    raw = float(np.clip(raw, lh, max(0.60, 3.0 * lh)))
    n_layers = max(1, int(np.floor(raw / lh + 0.5 + 1e-6)))  # round half-up so 0.30 mm @ 0.20 mm layers -> 2 layers
    return round(n_layers * lh, 4), n_layers


def _ds_xy_gap(profile, table_key: str, override: float | None = None, lo: float = 0.15, hi: float = 1.5) -> float:
    table = _ds_thresholds()[table_key]
    raw = float(override) if override is not None else float(table.get(_ds_mat_key(profile), table["default"]))
    return round(float(np.clip(raw, lo, hi)), 4)


def _rect_box_piece(fr: PrintFrame, origin_xy: np.ndarray, d: np.ndarray, t: np.ndarray,
                    s0: float, s1: float, t0: float, t1: float, z0: float, z1: float) -> tuple[np.ndarray, dict]:
    """Closed axis-aligned prism in local (s along d, t perpendicular, z up) print coordinates -> (part tris, STEP prism)."""
    from .additions import extrude
    from .features import _polygon_prism

    d2, t2 = d[:2], t[:2]
    corners = [
        origin_xy + d2 * s0 + t2 * t0,
        origin_xy + d2 * s1 + t2 * t0,
        origin_xy + d2 * s1 + t2 * t1,
        origin_xy + d2 * s0 + t2 * t1,
    ]
    poly = shapely.geometry.polygon.orient(Polygon(corners), 1.0)
    tris = extrude(poly, float(z0), float(z1))
    return fr.to_part(tris), _polygon_prism(poly, fr.to_part, float(z0), float(z1), add=True)


# ---------------------------------------------------------------- T-688 breakaway side brace


SIDE_BRACE_THICK_RANGE = (0.8, 4.0)
SIDE_BRACE_REACH_RANGE = (6.0, 40.0)
SIDE_BRACE_GAP_RANGE = (0.15, 0.60)
SIDE_BRACE_SPACING_RANGE = (2.5, 15.0)
SIDE_BRACE_OVERLAP_MM = 0.25  # tines overlap this far into both the part wall and the fin so they fuse cleanly


def side_brace_edit(mesh: Mesh, point, up, thickness: float | None = None, reach: float | None = None,
                    xy_gap: float | None = None, tine_spacing: float = 5.0, top_only: bool = False,
                    both_sides: bool = False, profile=None, edit_id: str = "hand-side-brace") -> dict:
    """Breakaway side brace (T-688, research/designed_supports.md §5 Rank 1): a thin triangular/trapezoid fin
    rising from the bed beside a tall thin wall or tilted face, separated by a small XY air gap and held on by
    tiny breakaway tabs every few mm so the nozzle can't wobble or tip the part over. Snaps off by hand.
    All pieces are exact CAD prisms for STEP write-back and tagged ``role: "designed_support"``."""
    from .features import _edit, _intent, _prism, _prism_shape

    up = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up)
    p = fr.to_print(point)
    _, n = clicked_face(fr.mesh, p, "a side brace")
    if abs(n[2]) > 0.85:
        raise ValueError("Click a side wall or tilted face, not a flat top or bottom face")

    DS = _ds_thresholds()["side_brace"]
    nozzle = float(profile.nozzle) if profile else 0.4
    lh = float(profile.layer_height) if profile else 0.2
    scale = nozzle / 0.4
    thick = round(float(np.clip(thickness if thickness is not None else DS["thickness_mm"] * scale, *SIDE_BRACE_THICK_RANGE)), 2)
    gap = _ds_xy_gap(profile, "xy_gap_fin_mm", xy_gap, *SIDE_BRACE_GAP_RANGE)
    spacing = round(float(np.clip(tine_spacing, *SIDE_BRACE_SPACING_RANGE)), 2)
    tine_w = round(max(0.45, DS["tine_width_nozzle"] * nozzle), 3)
    tine_h = _snap_layers(DS["tine_layers"] * lh, lh, min_layers=1)
    pad_h = _snap_layers(DS["foot_pad_layers"] * lh, lh, min_layers=1)
    pad_extra = float(DS["foot_pad_extra_mm"])
    z_gap, _ = _ds_z_gap(profile)
    _, hi_mesh = fr.mesh.bounds()
    part_hi_z = float(hi_mesh[2])

    d_horiz = np.array([n[0], n[1], 0.0], float)
    n_h = float(np.linalg.norm(d_horiz))
    d_horiz /= n_h
    tilt_slope = -float(n[2]) / n_h  # ds / dz along the clicked face plane

    def _build_side(p_face: np.ndarray, d_out: np.ndarray, slope: float) -> tuple[list, list, dict]:
        t_lat = np.array([-d_out[1], d_out[0], 0.0], float)
        # Find top of this wall along +Z from just inside the clicked surface.
        p_in = p_face - 0.2 * d_out
        up_hits = [dist for dist, _ in ray_hits(fr.mesh, p_in, np.array([0.0, 0.0, 1.0])) if dist > 0.05]
        z_top = min(part_hi_z, p_face[2] + max(up_hits)) if up_hits else part_hi_z
        z_top = max(z_top, min(part_hi_z, p_face[2] + 2.0))

        # Check whether space beside the wall reaches the bed or lands on a lower shelf.
        floor_z = 0.0
        for s_probe in (gap + 0.6, gap + 3.0, gap + 6.0):
            probe = np.array([p_face[0] + d_out[0] * s_probe, p_face[1] + d_out[1] * s_probe, max(p_face[2], z_top - 1.0)])
            dn_hits = [probe[2] - dist for dist, _ in ray_hits(fr.mesh, probe, np.array([0.0, 0.0, -1.0])) if dist > 0.05]
            above_bed = [zh for zh in dn_hits if zh > 0.25 and zh < p_face[2] + 0.5]
            if above_bed:
                floor_z = max(floor_z, max(above_bed))
        on_bed = floor_z <= 0.25
        z_bot = 0.0 if on_bed else round(floor_z + z_gap, 4)
        z_fin_top = max(z_bot + 1.0, z_top - 0.3)
        height = z_fin_top - z_bot
        if height < max(3.0, 2.0 * tine_h):
            raise ValueError("This wall is too short for a breakaway side brace")

        want_reach = float(reach) if reach is not None else max(float(DS["base_min_mm"]), float(DS["base_height_ratio"]) * height)
        want_reach = float(np.clip(want_reach, *SIDE_BRACE_REACH_RANGE))

        # Clip reach against any obstacle wall along d_out.
        clipped = False
        for frac in (0.15, 0.35, 0.55, 0.75, 0.9):
            z_q = z_bot + frac * height
            s_w = (z_q - p_face[2]) * slope
            origin = np.array([p_face[0] + d_out[0] * (s_w + 0.08), p_face[1] + d_out[1] * (s_w + 0.08), z_q])
            hits = [dist for dist, _ in ray_hits(fr.mesh, origin, d_out) if dist > 0.08]
            if hits and hits[0] - gap - 0.5 < want_reach:
                want_reach = min(want_reach, hits[0] - gap - 0.5)
                clipped = True
        if want_reach < 4.0:
            raise ValueError("Not enough open room beside this face for a side brace")

        s_wall = lambda z_val: (z_val - p_face[2]) * slope
        s_in_bot = s_wall(z_bot) + gap
        s_in_top = s_wall(z_fin_top) + gap
        top_w = max(2.0, thick)
        s_out_top = s_in_top + top_w
        s_out_bot = max(s_in_bot + want_reach, s_out_top + 1.0)
        actual_reach = s_out_bot - s_in_bot

        # Fin trapezoid in (s, z) plane, extruded along t_lat by thick.
        def pt3(s_val: float, z_val: float, t_off: float = 0.0) -> np.ndarray:
            return np.array([
                p_face[0] + d_out[0] * s_val + t_lat[0] * t_off,
                p_face[1] + d_out[1] * s_val + t_lat[1] * t_off,
                z_val,
            ])

        mid_pts = [fr.to_part(pt3(s_v, z_v)) for s_v, z_v in (
            (s_in_bot, z_bot), (s_out_bot, z_bot), (s_out_top, z_fin_top), (s_in_top, z_fin_top),
        )]
        half_t = fr.dir_to_part(t_lat * (thick / 2.0))
        side_pieces = [_prism(mid_pts, half_t)]
        side_shapes = [_prism_shape([q - half_t for q in mid_pts], 2.0 * half_t, add=True)]

        # Flared bed pad when sitting on the build plate (keeps the thin fin anchored).
        if on_bed:
            pad_tri, pad_sh = _rect_box_piece(
                fr, p_face[:2], d_out, t_lat,
                s_in_bot, s_out_bot, -(thick / 2.0 + pad_extra), thick / 2.0 + pad_extra,
                0.0, pad_h,
            )
            side_pieces.append(pad_tri)
            side_shapes.append(pad_sh)

        # Breakaway teeth (tines) bridging the XY gap every ``spacing`` mm (or one near top).
        z_hi_tine = max(z_bot + 0.5, z_fin_top - max(1.0, tine_h))
        if top_only:
            tine_zs = [z_hi_tine]
        else:
            z_lo_tine = z_bot + max(2.0 if on_bed else 1.0, min(spacing, height * 0.25))
            tine_zs = []
            z_cur = z_lo_tine
            while z_cur < z_hi_tine - 0.5 * spacing:
                tine_zs.append(z_cur)
                z_cur += spacing
            tine_zs.append(z_hi_tine)

        placed_tines = 0
        for zt in tine_zs:
            zm = zt + tine_h / 2.0
            sw = s_wall(zm)
            # Confirm the part wall is present behind this height (automatically skips sideways holes).
            probe_start = pt3(sw + gap + 0.5, zm)
            back_hits = [dist for dist, _ in ray_hits(fr.mesh, probe_start, -d_out) if 0.05 < dist <= gap + 1.2]
            if not back_hits:
                continue
            wall_s = (sw + gap + 0.5) - back_hits[0]
            tine_tri, tine_sh = _rect_box_piece(
                fr, p_face[:2], d_out, t_lat,
                wall_s - SIDE_BRACE_OVERLAP_MM, sw + gap + SIDE_BRACE_OVERLAP_MM,
                -tine_w / 2.0, tine_w / 2.0,
                zt, zt + tine_h,
            )
            side_pieces.append(tine_tri)
            side_shapes.append(tine_sh)
            placed_tines += 1

        if placed_tines == 0:
            zt = float(np.clip(p_face[2] - tine_h / 2.0, z_bot + 0.2, z_fin_top - tine_h))
            sw = s_wall(zt + tine_h / 2.0)
            tine_tri, tine_sh = _rect_box_piece(
                fr, p_face[:2], d_out, t_lat,
                sw - SIDE_BRACE_OVERLAP_MM, sw + gap + SIDE_BRACE_OVERLAP_MM,
                -tine_w / 2.0, tine_w / 2.0,
                zt, zt + tine_h,
            )
            side_pieces.append(tine_tri)
            side_shapes.append(tine_sh)
            placed_tines = 1

        return side_pieces, side_shapes, {
            "reach_mm": round(actual_reach, 2),
            "height_mm": round(height, 2),
            "on_bed": on_bed,
            "clipped": clipped,
            "tines": placed_tines,
        }

    pieces, shapes, info1 = _build_side(p, d_horiz, tilt_slope)
    warnings: list[str] = []
    sides_made = 1
    total_tines = info1["tines"]
    if both_sides:
        wall_t = thickness_at(fr.mesh, p, -d_horiz)
        if 0.5 < wall_t < 25.0:
            p_other = p - d_horiz * wall_t
            try:
                p2, s2, info2 = _build_side(p_other, -d_horiz, -tilt_slope)
                pieces += p2
                shapes += s2
                sides_made = 2
                total_tines += info2["tines"]
            except ValueError:
                warnings.append("No room on the opposite side for a second brace — kept one side only")
        else:
            warnings.append("Opposite face is too far away for a mirrored brace — kept one side only")

    if _is_tpu(profile):
        warnings.append("Flexible filament stretches instead of snapping — plan to snip the break-off tabs with flush cutters")
    if not info1["on_bed"]:
        warnings.append("This brace rests above a lower face of the part with a one-layer gap underneath")
    if info1["clipped"]:
        warnings.append(f"Trimmed the brace reach to {info1['reach_mm']:.1f} mm so it stays clear of a nearby wall")
    if info1["height_mm"] < 15.0:
        warnings.append("This wall is quite short — it likely prints fine without a side brace")

    title = (f"Breakaway side brace ({sides_made} sides, {info1['reach_mm']:.0f} mm)"
             if sides_made > 1 else f"Breakaway side brace ({info1['reach_mm']:.0f} mm)")
    desc = (f"Adds {'two thin fins' if sides_made > 1 else 'a thin fin'} ({thick:g} mm thick, {info1['reach_mm']:.0f} mm "
            f"wide on the bed) {gap:.2f} mm beside this wall, joined by {total_tines} tiny snap-off "
            f"tab{'s' if total_tines != 1 else ''} ({tine_w:.2f} × {tine_h:.2f} mm) so the nozzle can't push the part "
            "over. Slice with supports off and Arachne walls on, then snap off by hand.")
    edit = _edit(
        edit_id, "hand_side_brace", title, desc, pieces, op="add", param=None,
        intent=_intent("rib", {
            "thickness_mm": thick, "reach_mm": info1["reach_mm"], "height_mm": info1["height_mm"],
            "xy_gap_mm": gap, "tines": total_tines, "tine_width_mm": tine_w, "tine_height_mm": tine_h,
            "both_sides": sides_made > 1,
        }, shapes),
        role="designed_support",
        support_meta={"kind": "side_brace", "xy_gap_mm": gap, "tines": total_tines},
    )
    edit.update(
        thickness_mm=thick, reach_mm=info1["reach_mm"], height_mm=info1["height_mm"],
        xy_gap_mm=gap, tines=total_tines, sides=sides_made, warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-689 breakaway support walls


SUPPORT_WALL_THICK_RANGE = (0.8, 2.5)
SUPPORT_WALL_SPACING_RANGE = (4.0, 16.0)
SUPPORT_WALL_XY_RANGE = (0.3, 1.5)


def _is_closed_cavity_under(fr: PrintFrame, ceiling: Polygon, zc: float, lh: float) -> bool:
    """True when the void under ``ceiling`` is enclosed on all sides by the part down to a floor (trapped support)."""
    from .slicer import parts, section

    if ceiling.area < 1.0:
        return False
    zs = np.linspace(max(0.1, zc - max(0.3, lh)), max(0.05, lh / 2), max(4, min(20, int(zc / max(lh, 0.2)))))
    for z in zs:
        g = section(fr.mesh.triangles, float(z))
        if g.is_empty:
            return False  # opens to the bed
        void = _safe_overlay(shapely.difference, ceiling, g)
        if void.area < 0.05 * ceiling.area:
            return True  # reached a floor while staying enclosed
        filled = shapely.union_all([Polygon(p.exterior) for p in parts(g)])
        if _safe_overlay(shapely.difference, void, filled).area > 0.05 * void.area:
            return False  # opens to the outside
    return False  # reaches the bed


def support_walls_edit(mesh: Mesh, point, up, z_gap: float | None = None, spacing: float | None = None,
                       thickness: float | None = None, xy_gap: float | None = None, connect_base: bool = True,
                       profile=None, edit_id: str = "hand-support-walls") -> dict:
    """Breakaway support walls under a flat overhang (T-689, research/designed_supports.md §5 Rank 2):
    places a comb of thin parallel vertical walls under the clicked downward face with a snapped 1–2 layer
    Z gap at the top (wider for PETG), XY clearance from adjacent walls, and an optional 2-layer connecting
    pad on the bed. Tagged ``role: "designed_support"``; exact STEP prisms."""
    from .additions import extrude
    from .features import _edit, _intent, _polygon_prism
    from .slicer import section

    up = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up)
    p = fr.to_print(point)
    lh = float(profile.layer_height) if profile else 0.2
    nozzle = float(profile.nozzle) if profile else 0.4
    max_bridge = float(profile.material["max_bridge_mm"]) if profile else 15.0
    DS = _ds_thresholds()["support_walls"]

    hit = _ceiling_at(fr.mesh, p, lh)
    if hit is None:
        raise ValueError("Click a flat downward-facing overhang or bridge underside")
    zc, ceiling = hit
    if zc <= 2.0 * lh + 0.1:
        raise ValueError("This underside sits right on the bed and needs no support walls")
    if _is_closed_cavity_under(fr, ceiling, zc, lh):
        raise ValueError("This overhang sits inside a closed cavity — breakaway walls printed there couldn't be removed")

    gap_z, gap_layers = _ds_z_gap(profile, z_gap)
    gap_xy = _ds_xy_gap(profile, "xy_gap_wall_mm", xy_gap, *SUPPORT_WALL_XY_RANGE)
    thick = round(float(np.clip(thickness if thickness is not None else DS["thickness_mm"] * (nozzle / 0.4),
                                *SUPPORT_WALL_THICK_RANGE)), 2)
    default_space = min(float(DS["spacing_mm"]), max(4.0, 0.5 * max_bridge))
    space = round(float(np.clip(spacing if spacing is not None else default_space, *SUPPORT_WALL_SPACING_RANGE)), 2)
    pad_h = _snap_layers(DS["base_pad_layers"] * lh, lh, min_layers=1)

    z_top = round(zc - gap_z, 4)
    if z_top < max(0.6, 2.0 * lh):
        raise ValueError("This overhang is too low above the bed for breakaway support walls")

    # Stay gap_xy clear of any solid wall immediately below the overhang.
    below = section(fr.mesh.triangles, max(0.05, zc - max(0.25, gap_z)))
    ceil_trim = ceiling.buffer(-0.15, quad_segs=QUAD)
    if ceil_trim.is_empty or ceil_trim.area < 1.0:
        ceil_trim = ceiling
    zone = _safe_overlay(shapely.difference, ceil_trim, below.buffer(gap_xy, quad_segs=QUAD)) if not below.is_empty else ceil_trim
    if zone.is_empty or zone.area < 2.0:
        raise ValueError("Not enough clear space under this overhang for breakaway support walls")

    # Pick strip axes from ceiling's minimum rotated rectangle: walls run parallel to v, spaced along u.
    rect = ceiling.minimum_rotated_rectangle
    rc = np.asarray(rect.exterior.coords)[:4]
    e0, e1 = rc[1] - rc[0], rc[2] - rc[1]
    l0, l1 = float(np.linalg.norm(e0)), float(np.linalg.norm(e1))
    if l0 < 1e-6 or l1 < 1e-6:
        u_dir, v_dir = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    elif l0 >= l1:
        u_dir, v_dir = e0 / l0, e1 / l1
    else:
        u_dir, v_dir = e1 / l1, e0 / l0
    if u_dir[0] * v_dir[1] - u_dir[1] * v_dir[0] < 0:
        v_dir = -v_dir

    pts_z = shapely.get_coordinates(zone)
    us, vs = pts_z @ u_dir, pts_z @ v_dir
    u0, u1 = float(us.min()), float(us.max())
    v0, v1 = float(vs.min()), float(vs.max())
    span_u = u1 - u0
    n_walls = max(2, int(np.ceil(max(span_u - thick, 0.0) / space)) + 1) if span_u > thick + 1.5 else 1
    u_centers = ([0.5 * (u0 + u1)] if n_walls == 1
                 else np.linspace(u0 + thick / 2.0, u1 - thick / 2.0, n_walls).tolist())

    pieces, shapes = [], []
    wall_count = 0
    on_part_count = 0
    bed_wall_strips = []
    min_z_bot = z_top

    for uc in u_centers:
        band = Polygon([
            u_dir * (uc - thick / 2.0) + v_dir * (v0 - 1.0),
            u_dir * (uc + thick / 2.0) + v_dir * (v0 - 1.0),
            u_dir * (uc + thick / 2.0) + v_dir * (v1 + 1.0),
            u_dir * (uc - thick / 2.0) + v_dir * (v1 + 1.0),
        ])
        cut = _safe_overlay(shapely.intersection, zone, band)
        for strip in _parts(cut):
            if strip.area < 0.4:
                continue
            strip = shapely.geometry.polygon.orient(strip.simplify(0.05, preserve_topology=True), 1.0)
            if strip.is_empty or not strip.is_valid or strip.area < 0.4:
                continue
            # Check whether this strip reaches the bed or lands on a lower shelf of the part.
            coords = np.asarray(strip.exterior.coords)[:-1]
            rp = strip.representative_point()
            probes = [np.array([rp.x, rp.y])]
            if len(coords) >= 2:
                probes.append(coords[0] * 0.8 + np.array([rp.x, rp.y]) * 0.2)
                probes.append(coords[len(coords) // 2] * 0.8 + np.array([rp.x, rp.y]) * 0.2)
            floor_z = 0.0
            for qxy in probes:
                dn = [z_top - 0.05 - dist for dist, _ in ray_hits(fr.mesh, np.array([qxy[0], qxy[1], z_top - 0.05]),
                                                                  np.array([0.0, 0.0, -1.0])) if dist > 0.02]
                above = [zh for zh in dn if 0.25 < zh < z_top - 0.2]
                if above:
                    floor_z = max(floor_z, max(above))
            if floor_z > 0.25:
                z_bot = round(floor_z + gap_z, 4)
                on_part_count += 1
            else:
                z_bot = 0.0
                bed_wall_strips.append(strip)
            if z_top - z_bot < max(0.6, 2.0 * lh):
                continue
            tris = extrude(strip, z_bot, z_top)
            if tris is None or not len(tris):
                continue
            pieces.append(fr.to_part(tris))
            shapes.append(_polygon_prism(strip, fr.to_part, z_bot, z_top, add=True))
            wall_count += 1
            min_z_bot = min(min_z_bot, z_bot)

    if wall_count == 0:
        raise ValueError("Not enough vertical room under this overhang for breakaway support walls")

    # Optional 2-layer connecting pad on the bed so all walls stand together and peel off as one comb.
    connected = False
    if connect_base and bed_wall_strips:
        first_layer = section(fr.mesh.triangles, min(0.5 * lh, 0.1))
        bed_clear = (_safe_overlay(shapely.difference, ceil_trim, first_layer.buffer(gap_xy, quad_segs=QUAD))
                     if not first_layer.is_empty else ceil_trim)
        if not bed_clear.is_empty:
            for pad_poly in _parts(bed_clear):
                if pad_poly.area < 2.0:
                    continue
                if not any(pad_poly.intersects(s) for s in bed_wall_strips):
                    continue
                pad_poly = shapely.geometry.polygon.orient(pad_poly.simplify(0.05, preserve_topology=True), 1.0)
                if pad_poly.is_empty or not pad_poly.is_valid:
                    continue
                tris = extrude(pad_poly, 0.0, pad_h)
                if tris is None or not len(tris):
                    continue
                pieces.append(fr.to_part(tris))
                shapes.append(_polygon_prism(pad_poly, fr.to_part, 0.0, pad_h, add=True))
                connected = True

    # Support coverage box in part coords: spans the ceiling's XY footprint from min_z_bot to z_top so the
    # short bridges between walls count as supported on re-check (T-687).
    bx0, by0, bx1, by1 = ceiling.bounds
    cov_corners = np.array([
        fr.to_part([x, y, z])
        for x in (bx0, bx1) for y in (by0, by1) for z in (min_z_bot, z_top)
    ])
    cov_box = [cov_corners.min(axis=0).round(4).tolist(), cov_corners.max(axis=0).round(4).tolist()]

    warnings: list[str] = []
    if _is_tpu(profile):
        warnings.append("Flexible filament welds strongly — plan to cut these walls away with flush cutters instead of snapping")
    if on_part_count:
        warnings.append(f"{on_part_count} wall{'s' if on_part_count != 1 else ''} rest above a lower face of the part with a {gap_z:.2f} mm gap underneath too")
    warnings.append(f"Top gap is baked to {gap_z:.2f} mm ({gap_layers} layer{'s' if gap_layers != 1 else ''} at {lh:g} mm layers) — slice at {lh:g} mm with supports off")

    title = f"Breakaway support walls ({wall_count} walls, {gap_z:.2f} mm gap)"
    desc = (f"Places {wall_count} thin parallel wall{'s' if wall_count != 1 else ''} ({thick:g} mm thick, ~{space:g} mm apart) "
            f"under the overhang at {zc:.1f} mm, stopping {gap_z:.2f} mm ({gap_layers} layer{'s' if gap_layers != 1 else ''}) short "
            f"of the underside and {gap_xy:.2f} mm clear of side walls"
            + (", tied together on a thin bed pad." if connected else ".")
            + " Slice with supports turned off and snap the comb out by hand.")
    edit = _edit(
        edit_id, "hand_support_walls", title, desc, pieces, op="add", param=None,
        intent=_intent("rib", {
            "wall_count": wall_count, "z_gap_mm": gap_z, "gap_layers": gap_layers,
            "spacing_mm": space, "thickness_mm": thick, "xy_gap_mm": gap_xy,
            "connect_base": connected, "ceiling_z_mm": round(zc, 2),
        }, shapes),
        role="designed_support",
        support_meta={"kind": "support_walls", "boxes": [cov_box], "z_gap_mm": gap_z, "xy_pad_mm": max(0.8, gap_xy + 0.3)},
    )
    edit.update(
        wall_count=wall_count, z_gap_mm=gap_z, gap_layers=gap_layers, spacing_mm=space,
        thickness_mm=thick, xy_gap_mm=gap_xy, connect_base=connected, ceiling_z_mm=round(zc, 2),
        warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-690 snap-off bed anchor (lily-pad tab)


BED_ANCHOR_DIAM_RANGE = (8.0, 25.0)
BED_ANCHOR_PAD_LAYERS = (1, 3)
BED_ANCHOR_GAP_RANGE = (0.8, 2.5)
BED_ANCHOR_TAB_WIDTH_RANGE = (0.8, 2.5)
BED_ANCHOR_COUNT_RANGE = (2, 6)
BED_ANCHOR_SIDES = 48
BED_ANCHOR_REACH_MM = 15.0


def _ring_outward_at(ring, s_dist: float, footprint) -> tuple[np.ndarray, np.ndarray]:
    """Point and outward unit 2D normal at arc distance ``s_dist`` along a CCW polygon exterior ring."""
    L = max(ring.length, 1e-6)
    eps = min(0.25, L / 20.0)
    pt = ring.interpolate(s_dist % L)
    p0 = ring.interpolate((s_dist - eps) % L)
    p1 = ring.interpolate((s_dist + eps) % L)
    edge = np.array([pt.x, pt.y], float)
    tang = np.array([p1.x - p0.x, p1.y - p0.y], float)
    tn = float(np.linalg.norm(tang))
    if tn < 1e-9:
        c = footprint.centroid
        n_out = edge - np.array([c.x, c.y], float)
        n_out /= max(float(np.linalg.norm(n_out)), 1e-9)
        return edge, n_out
    tang /= tn
    n_out = np.array([tang[1], -tang[0]], float)
    # Confirm n_out points out of the footprint (flip if numerical degeneracy inverted it).
    if footprint.contains(Point(edge + 0.15 * n_out)) and not footprint.contains(Point(edge - 0.15 * n_out)):
        n_out = -n_out
    return edge, n_out


def bed_anchor_edit(mesh: Mesh, point, up, diameter: float | None = None, pad_layers: int | None = None,
                    gap: float | None = None, tab_width: float | None = None, around: bool = False,
                    count: int = 3, profile=None, edit_id: str = "hand-bed-anchor") -> dict:
    """Snap-off bed anchor / lily-pad tab (T-690, research/designed_supports.md §5 Rank 3): places a flat
    round hold-down pad on the bed outside a curved or narrow base edge, linked by a 1-layer breakaway tab
    that twists off cleanly by hand — works on round or tiny bases where corner mouse ears refuse.
    Exact ``ring`` + ``prism`` shapes for STEP write-back; tagged ``role: "designed_support"``."""
    from .features import _axis_prism, _edit, _intent, _ring_shape
    from .slicer import parts, section

    up = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up)
    lh = float(profile.layer_height) if profile else 0.2
    DS = _ds_thresholds()["bed_anchor"]

    d = round(float(np.clip(diameter if diameter is not None else DS["diameter_mm"], *BED_ANCHOR_DIAM_RANGE)), 2)
    r = d / 2.0
    n_pad = int(np.clip(pad_layers if pad_layers is not None else DS["pad_layers"], *BED_ANCHOR_PAD_LAYERS))
    pad_h = round(n_pad * lh, 4)
    tab_h = _snap_layers(DS["tab_layers"] * lh, lh, min_layers=1)
    g = round(float(np.clip(gap if gap is not None else DS["gap_mm"], *BED_ANCHOR_GAP_RANGE)), 2)
    tw = round(float(np.clip(tab_width if tab_width is not None else DS["tab_width_mm"], *BED_ANCHOR_TAB_WIDTH_RANGE)), 2)
    want_count = int(np.clip(count, *BED_ANCHOR_COUNT_RANGE))

    base = parts(section(fr.mesh.triangles, min(0.5 * lh, 0.1)), min_area=0.2)
    if not base:
        raise ValueError("Nothing of the part sits on the bed in this build direction")
    footprint = shapely.union_all(base)
    bed_check = section(fr.mesh.triangles, min(pad_h + 0.1, max(0.3, pad_h)))
    obstacle = shapely.union_all([footprint, bed_check]) if not bed_check.is_empty else footprint

    sites: list[tuple[np.ndarray, np.ndarray]] = []
    if around:
        main = shapely.geometry.polygon.orient(max(base, key=lambda poly: poly.area), 1.0)
        ring = main.exterior
        s0 = ring.project(Point(fr.to_print(point)[:2])) if point is not None else 0.0
        L = ring.length
        for i in range(want_count):
            sites.append(_ring_outward_at(ring, s0 + i * L / want_count, footprint))
    else:
        p = fr.to_print(point)
        p2 = Point(p[0], p[1])
        best = None
        for poly in base:
            ring = shapely.geometry.polygon.orient(poly, 1.0).exterior
            s_proj = ring.project(p2)
            dist = ring.interpolate(s_proj).distance(p2)
            if best is None or dist < best[0]:
                best = (dist, ring, s_proj)
        if best is None or best[0] > BED_ANCHOR_REACH_MM:
            raise ValueError("Click near a bottom edge touching the bed to place a snap-off bed anchor")
        sites.append(_ring_outward_at(best[1], best[2], footprint))

    pieces, shapes = [], []
    placed = 0
    for edge_pt, n_out in sites:
        center_xy = edge_pt + n_out * (g + r)
        pad_disc = Point(center_xy).buffer(max(r - 0.05, 0.5), 16)
        if pad_disc.intersects(obstacle):
            continue
        f = {"center": fr.to_part([center_xy[0], center_xy[1], 0.0]), "axis": up}
        pieces.append(_axis_prism(f, Point(0, 0).buffer(r, BED_ANCHOR_SIDES // 4), 0.0, pad_h))
        shapes.append(_ring_shape(f, 0.0, r, 0.0, pad_h, True))

        d3 = np.array([n_out[0], n_out[1], 0.0], float)
        t3 = np.array([-n_out[1], n_out[0], 0.0], float)
        tab_tri, tab_sh = _rect_box_piece(
            fr, edge_pt, d3, t3,
            -0.35, g + min(0.6, r * 0.5),
            -tw / 2.0, tw / 2.0,
            0.0, tab_h,
        )
        pieces.append(tab_tri)
        shapes.append(tab_sh)
        placed += 1

    if placed == 0:
        raise ValueError("Not enough open space outside this bottom edge for the bed anchor pad")

    warnings: list[str] = []
    if _is_tpu(profile):
        warnings.append("Flexible filament stretches instead of snapping — plan to snip the tab off with flush cutters")
    if around and placed < want_count:
        warnings.append(f"Only {placed} of {want_count} anchors had clear room around the base")

    title = (f"Snap-off bed anchor ({placed} pads, Ø{d:g} mm)" if placed > 1
             else f"Snap-off bed anchor (Ø{d:g} mm)")
    desc = (f"Adds {'flat hold-down pads' if placed > 1 else 'a flat hold-down pad'} (Ø{d:g} mm, {n_pad} layer"
            f"{'s' if n_pad != 1 else ''} / {pad_h:.2f} mm thick) {g:g} mm outside the base, linked by a 1-layer "
            f"({tab_h:.2f} × {tw:g} mm) tab you can twist off cleanly by hand.")
    edit = _edit(
        edit_id, "hand_bed_anchor", title, desc, pieces, op="add", param=None,
        intent=_intent("slab", {
            "diameter_mm": d, "pad_height_mm": pad_h, "gap_mm": g,
            "tab_width_mm": tw, "tab_height_mm": tab_h, "count": placed,
        }, shapes),
        role="designed_support",
        support_meta={"kind": "bed_anchor", "count": placed, "gap_mm": g, "tab_height_mm": tab_h},
    )
    edit.update(
        diameter_mm=d, pad_height_mm=pad_h, gap_mm=g, tab_width_mm=tw, tab_height_mm=tab_h,
        count=placed, warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-691 breakaway support pillar


PILLAR_DIAM_RANGE = (2.0, 8.0)
PILLAR_TIP_RANGE = (0.8, 3.0)
PILLAR_FOOT_RANGE = (3.0, 18.0)
PILLAR_SIDES = 36
PILLAR_OVERLAP_MM = 0.05  # narrower cylinder overlaps into wider cylinder so OpenCascade fuses cleanly


def _point_in_closed_cavity(fr: PrintFrame, p: np.ndarray, lh: float) -> bool:
    """True if point ``p`` sits under a roof inside a closed cavity down to a floor with no open side."""
    from .slicer import parts, section

    if p[2] <= 2.0 * lh:
        return False
    pt = Point(p[0], p[1])
    zs = np.linspace(max(0.1, p[2] - max(0.3, lh)), max(0.05, lh / 2), max(4, min(16, int(p[2] / max(lh, 0.2)))))
    enclosed_layers = 0
    for z in zs:
        g = section(fr.mesh.triangles, float(z))
        if g.is_empty:
            return False  # opens to the bed
        if g.contains(pt):
            return enclosed_layers > 0  # reached a floor while enclosed on all sides
        filled = shapely.union_all([Polygon(poly.exterior) for poly in parts(g)])
        if not filled.contains(pt):
            return False  # opens to the outside
        enclosed_layers += 1
    return False


def support_pillar_edit(mesh: Mesh, point, up, diameter: float | None = None, z_gap: float | None = None,
                        tip: float | None = None, foot: float | None = None, profile=None,
                        edit_id: str = "hand-support-pillar") -> dict:
    """Breakaway support pillar under a small overhang (T-691, research/designed_supports.md §5 Rank 4):
    places a single post (wide bed foot, solid shaft, small top contact tip) under the clicked downward spot
    with a snapped 1–2 layer Z gap at the top (and a small bottom breakaway tip + Z gap if landing on a lower
    face of the part). Built from stacked exact ``ring`` cylinders for STEP write-back; tagged
    ``role: "designed_support"``."""
    from .features import _axis_prism, _edit, _intent, _ring_shape
    from .slicer import section

    up = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up)
    p = fr.to_print(point)
    lh = float(profile.layer_height) if profile else 0.2
    DS = _ds_thresholds()["pillar"]

    _, n = clicked_face(fr.mesh, p, "a support pillar")
    if n[2] >= -0.3:
        raise ValueError("Click a downward-facing overhang or hanging tip")
    if p[2] <= 2.0 * lh + 0.1:
        raise ValueError("This spot already sits right on the bed and needs no pillar")
    if _point_in_closed_cavity(fr, p, lh):
        raise ValueError("This overhang sits inside a closed cavity — a support pillar printed there couldn't be removed")

    gap_z, gap_layers = _ds_z_gap(profile, z_gap)
    d = round(float(np.clip(diameter if diameter is not None else DS["diameter_mm"], *PILLAR_DIAM_RANGE)), 2)
    tip_d = round(float(np.clip(tip if tip is not None else DS["tip_mm"], PILLAR_TIP_RANGE[0], min(PILLAR_TIP_RANGE[1], d))), 2)
    default_foot = max(float(DS["foot_min_mm"]), float(DS["foot_ratio"]) * d)
    foot_d = round(float(np.clip(foot if foot is not None else default_foot, d, PILLAR_FOOT_RANGE[1])), 2)

    # Find where the pillar lands: bed (z = 0) or a lower part face (with bottom z_gap).
    dn_hits = [p[2] - 0.05 - dist for dist, _ in ray_hits(fr.mesh, np.array([p[0], p[1], p[2] - 0.05]),
                                                          np.array([0.0, 0.0, -1.0])) if dist > 0.02]
    above_bed = [zh for zh in dn_hits if 0.25 < zh < p[2] - 0.1]
    if above_bed:
        on_bed = False
        floor_z = max(above_bed)
        z_bot = round(floor_z + gap_z, 4)
    else:
        on_bed = True
        z_bot = 0.0

    z_top = round(p[2] - gap_z, 4)
    height = round(z_top - z_bot, 4)
    if height < max(0.8, 2.0 * lh):
        raise ValueError("Not enough vertical room under this spot for a support pillar")

    r_shaft, r_tip, r_foot = d / 2.0, tip_d / 2.0, foot_d / 2.0
    tip_h = min(float(DS["tip_height_mm"]), max(2.0 * lh, 0.30 * height))
    foot_h = (_snap_layers(DS["foot_layers"] * lh, lh, min_layers=1) if on_bed
              else min(float(DS["tip_height_mm"]), max(2.0 * lh, 0.25 * height)))

    # Check if the pillar shaft touches a nearby side wall.
    side_touch = False
    mid_lo = z_bot + foot_h + 0.1
    mid_hi = z_top - tip_h - 0.1
    if mid_hi > mid_lo:
        probe_disc = Point(p[0], p[1]).buffer(max(r_shaft - 0.05, 0.3), 16)
        for z_q in np.linspace(mid_lo, mid_hi, 4):
            g = section(fr.mesh.triangles, float(z_q))
            if not g.is_empty and g.intersects(probe_disc):
                side_touch = True
                break

    f = {"center": fr.to_part([p[0], p[1], 0.0]), "axis": up}
    pieces, shapes = [], []

    def add_cyl(radius: float, z0: float, z1: float):
        if z1 - z0 <= 1e-4:
            return
        pieces.append(_axis_prism(f, Point(0, 0).buffer(radius, PILLAR_SIDES // 4), float(z0), float(z1)))
        shapes.append(_ring_shape(f, 0.0, float(radius), float(z0), float(z1), True))

    if height <= foot_h + tip_h + 0.25:
        z_mid = round(z_bot + 0.5 * height, 4)
        if on_bed:
            add_cyl(r_foot, z_bot, z_mid)
            add_cyl(r_tip, max(z_bot, z_mid - PILLAR_OVERLAP_MM), z_top)
        else:
            add_cyl(r_tip, z_bot, z_top)
    elif on_bed:
        if r_foot > r_shaft + 1e-3:
            add_cyl(r_foot, z_bot, z_bot + foot_h)
            shaft_z0 = max(z_bot, z_bot + foot_h - PILLAR_OVERLAP_MM)
        else:
            shaft_z0 = z_bot
        shaft_z1 = round(z_top - tip_h, 4)
        add_cyl(r_shaft, shaft_z0, shaft_z1)
        if r_tip < r_shaft - 1e-3:
            add_cyl(r_tip, max(shaft_z0, shaft_z1 - PILLAR_OVERLAP_MM), z_top)
        else:
            pieces.pop()
            shapes.pop()
            add_cyl(r_shaft, shaft_z0, z_top)
    else:
        # Part-to-part pillar: narrow breakaway tip at both bottom and top, wider shaft in the middle.
        shaft_z0 = round(z_bot + foot_h, 4)
        shaft_z1 = round(z_top - tip_h, 4)
        if r_tip < r_shaft - 1e-3:
            add_cyl(r_tip, z_bot, min(shaft_z1, shaft_z0 + PILLAR_OVERLAP_MM))
            add_cyl(r_shaft, shaft_z0, shaft_z1)
            add_cyl(r_tip, max(shaft_z0, shaft_z1 - PILLAR_OVERLAP_MM), z_top)
        else:
            add_cyl(r_shaft, z_bot, z_top)

    warnings: list[str] = []
    aspect = height / max(d, 0.1)
    if aspect > float(DS["max_aspect"]):
        warnings.append(f"Tall thin pillar ({height:.0f} mm tall, Ø{d:g} mm) may wobble — widen it or use a side brace")
    if side_touch:
        warnings.append("Pillar shaft touches a nearby side wall — click slightly further out or use a narrower shaft")
    if not on_bed:
        warnings.append(f"Pillar lands on a lower face of the part with a {gap_z:.2f} mm breakaway gap at the bottom too")
    if _is_tpu(profile):
        warnings.append("Flexible filament stretches instead of snapping — plan to snip the tip off with flush cutters")

    title = f"Support pillar (Ø{d:g} × {height:.1f} mm)"
    desc = (f"Places a snap-off post (Ø{d:g} mm shaft, Ø{tip_d:g} mm tip"
            + (f", Ø{foot_d:g} mm bed foot" if on_bed else ", narrow breakaway foot")
            + f") stopping {gap_z:.2f} mm ({gap_layers} layer{'s' if gap_layers != 1 else ''}) below this overhang. "
            "Slice with supports turned off and snap the post away by hand.")
    edit = _edit(
        edit_id, "hand_support_pillar", title, desc, pieces, op="add", param=None,
        intent=_intent("rib", {
            "diameter_mm": d, "tip_mm": tip_d, "foot_mm": foot_d if on_bed else tip_d,
            "height_mm": round(height, 2), "z_gap_mm": gap_z, "gap_layers": gap_layers, "on_bed": on_bed,
        }, shapes),
        role="designed_support",
        support_meta={"kind": "pillar", "z_gap_mm": gap_z, "xy_pad_mm": float(DS["overhang_reach_mm"])},
    )
    edit.update(
        diameter_mm=d, tip_mm=tip_d, foot_mm=foot_d if on_bed else tip_d,
        height_mm=round(height, 2), z_gap_mm=gap_z, gap_layers=gap_layers, on_bed=on_bed,
        warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-692 pull-out plug for sideways holes


HOLE_PLUG_THICK_RANGE = (0.8, 2.0)
HOLE_PLUG_XY_RANGE = (0.3, 1.0)
HOLE_PLUG_TAB_RANGE = (0.0, 10.0)


def hole_plug_edit(mesh: Mesh, features: list[dict], point, up, z_gap: float | None = None,
                   xy_gap: float | None = None, thickness: float | None = None,
                   pull_tab: float | None = None, profile=None,
                   edit_id: str = "hand-hole-plug") -> dict:
    """Pull-out support plug for big sideways holes (T-692, research/designed_supports.md §5 Rank 5):
    adds a slim vertical blade inside the clicked horizontal round hole (Ø6 mm+, ideal for ≥ 8 mm holes
    that must stay truly round instead of using a teardrop) with a snapped 1–2 layer Z gap under the crown
    and over the bore floor, XY clearance from the side walls, and a 45° self-supporting pull tab sticking
    out an open mouth so it pulls straight out with pliers. Tagged ``role: "designed_support"``; single
    exact STEP prism."""
    from .features import _edit, _intent, _prism, _prism_shape

    up = np.asarray(up, float) / np.linalg.norm(up)
    fr = PrintFrame(mesh, up)
    f = picked_hole(features, point, "a pull-out hole plug")
    a_part = np.asarray(f["axis"], float)
    a_part /= max(float(np.linalg.norm(a_part)), 1e-9)
    a = fr.r @ a_part
    a /= max(float(np.linalg.norm(a)), 1e-9)
    if abs(a[2]) > 0.5:
        raise ValueError("This hole stands upright — it prints round without a support plug")

    DS = _ds_thresholds()["hole_plug"]
    lh = float(profile.layer_height) if profile else 0.2
    nozzle = float(profile.nozzle) if profile else 0.4
    R = float(f["radius"])
    d = 2.0 * R
    if d < float(DS["min_diameter_mm"]) - 0.05:
        raise ValueError(f"This Ø{d:.1f} mm hole is smaller than {DS['min_diameter_mm']:g} mm — use Teardrop / flat roof instead")

    gap_z, gap_layers = _ds_z_gap(profile, z_gap)
    gap_xy = _ds_xy_gap(profile, "xy_gap_wall_mm", xy_gap, *HOLE_PLUG_XY_RANGE)
    thick = round(float(np.clip(thickness if thickness is not None else DS["blade_thickness_mm"] * (nozzle / 0.4),
                                *HOLE_PLUG_THICK_RANGE)), 2)
    tab = round(float(np.clip(pull_tab if pull_tab is not None else DS["pull_tab_mm"], *HOLE_PLUG_TAB_RANGE)), 2)

    c = fr.to_print(f["center"])
    p = fr.to_print(point)
    L = max(float(f["length"]), 1.0)
    half_L = L / 2.0

    # Check which ends along ±a are open mouths vs blind walls.
    pos_hits = [dist for dist, _ in ray_hits(fr.mesh, c, a) if dist > 0.2]
    neg_hits = [dist for dist, _ in ray_hits(fr.mesh, c, -a) if dist > 0.2]
    pos_open = not pos_hits or pos_hits[0] > half_L + 1.0
    neg_open = not neg_hits or neg_hits[0] > half_L + 1.0
    if not pos_open and not neg_open:
        raise ValueError("Both ends of this hole are closed — a support plug inside couldn't be pulled out")
    if (not pos_open or not neg_open) and L > float(DS["max_blind_ratio"]) * d:
        raise ValueError(f"This blind hole is {L:.0f} mm deep (over {DS['max_blind_ratio']:g}× its diameter) — a plug inside couldn't be reached to pull out")

    # Pick which open mouth gets the pull tab (prefer the clicked side; flip if blocked nearby).
    click_s = float((p - c) @ a)
    if pos_open and neg_open:
        tab_dir = 1.0 if click_s >= 0.0 else -1.0
        tab_hits = pos_hits if tab_dir > 0 else neg_hits
        other_hits = neg_hits if tab_dir > 0 else pos_hits
        if tab_hits and tab_hits[0] < half_L + tab + 0.5 and (not other_hits or other_hits[0] > half_L + tab + 0.5):
            tab_dir = -tab_dir
    else:
        tab_dir = 1.0 if pos_open else -1.0

    # Orient axis ``ax`` so the pull tab sticks out on the +ax end.
    ax = a * tab_dir
    ax_hits = [dist for dist, _ in ray_hits(fr.mesh, c, ax) if dist > 0.2]
    far_open = neg_open if tab_dir > 0 else pos_open
    if ax_hits and ax_hits[0] < half_L + tab + 0.5:
        tab = round(max(0.0, ax_hits[0] - half_L - 0.5), 2)

    s_back = -half_L if far_open else -(half_L - gap_xy)
    s_mouth = half_L
    if s_mouth - s_back < 1.0:
        raise ValueError("This hole is too shallow for a support plug")

    # Build vertical blade in the (ax, u_up) plane, extruded across side axis ``s_side`` by ``thick``.
    u_up = np.array([0.0, 0.0, 1.0], float) - float(ax[2]) * ax
    u_up /= max(float(np.linalg.norm(u_up)), 1e-9)
    s_side = np.cross(ax, u_up)
    s_side /= max(float(np.linalg.norm(s_side)), 1e-9)

    # Keep blade width safely clear of the curved bore walls at z_top and z_bot.
    z_top_rel = R - gap_z
    z_bot_rel = -(R - gap_z)
    if z_top_rel - z_bot_rel < max(1.0, 3.0 * lh):
        raise ValueError("Not enough vertical room inside this hole for a support plug")
    max_half_w = np.sqrt(max(0.04, (R - min(gap_z * 0.6, 0.12)) ** 2 - z_top_rel ** 2))
    eff_thick = round(min(thick, max(0.6, 2.0 * min(R - gap_xy, max_half_w))), 2)

    # Single polygon in (s_along_ax, z_rel): flat rectangle inside the bore + 45° self-supporting pull tab outside.
    if tab >= 0.5:
        z_tab_bot = min(z_bot_rel + tab, z_top_rel - max(1.2, 2.0 * lh))
        poly_2d = [
            (s_back, z_bot_rel),
            (s_mouth, z_bot_rel),
            (s_mouth + tab, z_tab_bot),
            (s_mouth + tab, z_top_rel),
            (s_back, z_top_rel),
        ]
    else:
        poly_2d = [
            (s_back, z_bot_rel),
            (s_mouth, z_bot_rel),
            (s_mouth, z_top_rel),
            (s_back, z_top_rel),
        ]

    mid_pts = [fr.to_part(c + ax * sa + u_up * zr) for sa, zr in poly_2d]
    half_side = fr.dir_to_part(s_side * (eff_thick / 2.0))
    pieces = [_prism(mid_pts, half_side)]
    shapes = [_prism_shape([q - half_side for q in mid_pts], 2.0 * half_side, add=True)]

    warnings: list[str] = []
    if d < float(DS["suggest_diameter_mm"]):
        warnings.append(f"For a Ø{d:.1f} mm hole, Teardrop / flat roof usually prints cleanly with no plug to remove")
    if _is_tpu(profile):
        warnings.append("Flexible filament grips tightly inside a bore — use pliers carefully or prefer a teardrop roof")
    warnings.append(f"Top gap is baked to {gap_z:.2f} mm ({gap_layers} layer{'s' if gap_layers != 1 else ''} at {lh:g} mm layers) — slice with supports off")

    title = f"Pull-out plug for the sideways Ø{d:.1f} mm hole"
    desc = (f"Adds a slim {eff_thick:g} mm vertical blade inside the Ø{d:.1f} mm hole, stopping {gap_z:.2f} mm "
            f"({gap_layers} layer{'s' if gap_layers != 1 else ''}) below the top arch so it stays round"
            + (f", with a {tab:g} mm self-supporting tab sticking out to pull it free with pliers." if tab >= 0.5 else ".")
            + " Slice with supports turned off.")
    edit = _edit(
        edit_id, "hand_hole_plug", title, desc, pieces, op="add", param=None,
        intent=_intent("rib", {
            "diameter_mm": round(d, 2), "thickness_mm": eff_thick, "z_gap_mm": gap_z,
            "gap_layers": gap_layers, "xy_gap_mm": gap_xy, "pull_tab_mm": tab,
            "length_mm": round(s_mouth - s_back, 2),
        }, shapes, regions=[f["region"]]),
        role="designed_support",
        support_meta={"kind": "hole_plug", "z_gap_mm": gap_z, "hole_diameter_mm": round(d, 2)},
    )
    edit.update(
        diameter_mm=round(d, 2), thickness_mm=eff_thick, z_gap_mm=gap_z, gap_layers=gap_layers,
        xy_gap_mm=gap_xy, pull_tab_mm=tab, warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-711 label plate (raised / recessed multi-line badge)

LABEL_STYLES = ("raised", "recessed")
LABEL_ALIGNS = ("left", "center", "right")
LABEL_MAX_LINES = 5
LABEL_MAX_CHARS = 80
LABEL_LINE_STEP = 1.45  # line-to-line pitch as a multiple of capital height (unverified layout rule, research/tools_round3.md §C.10)
LABEL_DEFAULT_RAISED_MM = 1.2  # raised pad height (~6 layers at 0.2 mm; unverified, research/tools_round3.md §C.10)
LABEL_DEFAULT_RECESSED_MM = 0.8  # recessed plaque depth (~4 layers at 0.2 mm; unverified, research/tools_round3.md §C.10)
LABEL_DEFAULT_MARGIN_MM = 2.5  # clear margin round text inside badge (unverified, research/tools_round3.md §C.10)
LABEL_CORNER_CHAMFER_MM = 1.5  # 45° corner clip on the badge outline


def _chamfered_rect(hw: float, hh: float, chamfer: float) -> Polygon:
    """Counter-clockwise rectangle [-hw, hw] × [-hh, hh] with 45° chamfered corners."""
    c = float(min(max(chamfer, 0.0), hw * 0.4, hh * 0.4))
    if c < 0.05:
        return Polygon([(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)])
    return Polygon([
        (-hw + c, -hh), (hw - c, -hh),
        (hw, -hh + c), (hw, hh - c),
        (hw - c, hh), (-hw + c, hh),
        (-hw, hh - c), (-hw, -hh + c),
    ])


def label_plate_edit(
    mesh: Mesh,
    point,
    text: str,
    up,
    style: str = "raised",
    align: str = "center",
    height: float = 6.0,
    plate_height: float | None = None,
    depth: float | None = None,
    margin: float = LABEL_DEFAULT_MARGIN_MM,
    border: bool = True,
    angle: float = 0.0,
    line_width: float = 0.42,
    layer_height: float = 0.2,
    first_layer: float | None = None,
    edit_id: str = "hand-labelplate",
) -> dict:
    """Multi-line label plate (T-711) on a flat face: a ``"raised"`` nameplate pad with raised letters (and optional
    raised border rim) or a ``"recessed"`` plaque pocket with raised letters inside it. Reuses ``textfont`` and
    ``handedits`` letter triangulation; reports the 1-based filament colour-swap layer (``swap_layer`` / ``swap_z_mm``)
    when the badge faces up. Exact prisms for the STEP write-back."""
    from shapely.geometry import LineString
    from shapely.geometry.polygon import orient as poly_orient
    from shapely.ops import unary_union

    from .features import _edit, _intent, _polygon_prism, _prism, _prism_shape
    from .handedits import (
        TEXT_DEFAULT_DEPTH,
        TEXT_DEPTH_LAYERS,
        TEXT_MIN_STROKES,
        _face_frame,
        _on_face,
        letter_pieces,
    )
    from .textfont import layout, unsupported

    if style not in LABEL_STYLES:
        raise ValueError(f"style must be one of {LABEL_STYLES}")
    if align not in LABEL_ALIGNS:
        raise ValueError(f"align must be one of {LABEL_ALIGNS}")

    raw_lines = [
        " ".join(ln.split())
        for ln in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    lines = [ln for ln in raw_lines if ln][:LABEL_MAX_LINES]
    joined = "\n".join(lines)
    if len(joined) > LABEL_MAX_CHARS:
        # Trim the last line(s) cleanly rather than crashing on long pastes.
        trimmed, budget = [], LABEL_MAX_CHARS
        for ln in lines:
            if budget <= 0:
                break
            trimmed.append(ln[:budget].rstrip())
            budget -= len(trimmed[-1]) + 1
        lines = [ln for ln in trimmed if ln]
    if not lines:
        raise ValueError("Type at least one line of text first")

    p, n = clicked_face(mesh, point, "label plate")
    up_n = np.asarray(up, float)
    up_n = up_n / max(float(np.linalg.norm(up_n)), 1e-12)
    lh = float(max(layer_height, 0.05))
    fl = float(first_layer) if first_layer else lh
    lw = float(max(line_width, 0.1))

    height = float(np.clip(height, 1.5, 100.0))
    stroke = max(2.0 * lw, height / 8.0)
    depth_val = float(depth) if depth not in (None, "") else max(TEXT_DEFAULT_DEPTH, TEXT_DEPTH_LAYERS * lh)
    depth_val = float(np.clip(depth_val, 0.2, 4.0))
    if plate_height in (None, ""):
        plate_h = LABEL_DEFAULT_RAISED_MM if style == "raised" else max(LABEL_DEFAULT_RECESSED_MM, depth_val)
    else:
        plate_h = float(np.clip(plate_height, 0.4, 5.0))
    if style == "recessed" and plate_h < depth_val:
        plate_h = depth_val
    margin = float(np.clip(margin, 1.0, 15.0))

    missing = unsupported(" ".join(lines))
    laid = [layout(ln, height, min_gap_mm=stroke * 1.6) for ln in lines]
    max_w = max((w for _, w in laid), default=0.0)
    line_step = height * LABEL_LINE_STEP
    all_geoms = []
    n_lines = len(lines)
    for i, (strokes, w) in enumerate(laid):
        y_off = ((n_lines - 1) / 2.0 - i) * line_step
        x_off = 0.0 if align == "center" else (-(max_w - w) / 2.0 if align == "left" else (max_w - w) / 2.0)
        for st in strokes:
            pts = st + np.array([x_off, y_off], float)
            g = LineString(pts) if len(pts) > 1 else Point(pts[0])
            all_geoms.append(shapely.buffer(g, stroke / 2.0, quad_segs=3))
    if not all_geoms:
        raise ValueError("No letters to make — try capitals, digits or common signs")

    text_shape = unary_union(all_geoms)
    text_polys = [
        poly_orient(g, 1.0)
        for g in getattr(text_shape, "geoms", [text_shape])
        if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4
    ]
    if not text_polys:
        raise ValueError("No letters to make")

    tx0, ty0, tx1, ty1 = text_shape.bounds
    rim_w = max(2.0 * lw, 0.8) if (style == "raised" and border) else 0.0
    hw = max(abs(tx0), abs(tx1)) + margin + rim_w
    hh = max(abs(ty0), abs(ty1)) + margin + rim_w
    plate_poly = poly_orient(_chamfered_rect(hw, hh, min(LABEL_CORNER_CHAMFER_MM, margin * 0.6)), 1.0)
    plate_w, plate_h_2d = round(2.0 * hw, 2), round(2.0 * hh, 2)

    u, v = _face_frame(n, up_n, float(angle))
    to_part = lambda pts: p + pts[:, :1] * u + pts[:, 1:2] * v + pts[:, 2:3] * n

    pieces: list[np.ndarray] = []
    shapes: list[dict] = []
    warnings: list[str] = []
    facing_dot = float(n @ up_n)
    side_bevel = False

    if style == "raised":
        # 1. Flat raised nameplate pad
        for q in letter_pieces(plate_poly, -OUT_MM, plate_h):
            pieces.append(to_part(q.reshape(-1, 3)).reshape(-1, 3, 3))
        shapes.append(_polygon_prism(plate_poly, to_part, -OUT_MM, plate_h, add=True))

        # 2. On vertical side faces, add a 45° self-supporting bevel wedge under the pad's bottom edge
        if abs(facing_dot) < 0.7:
            v_up = up_n - n * facing_dot
            v_len = float(np.linalg.norm(v_up))
            if v_len > 0.3:
                v_up = v_up / v_len
                u_side = np.cross(v_up, n)
                u_side /= max(float(np.linalg.norm(u_side)), 1e-12)
                ring_xy = np.asarray(plate_poly.exterior.coords)[:-1, :2]
                ring_3d = p + ring_xy[:, :1] * u + ring_xy[:, 1:2] * v
                rel = ring_3d - p
                us = rel @ u_side
                vs = rel @ v_up
                v_bot = float(vs.min())
                bot_u = us[vs <= v_bot + 0.05]
                if len(bot_u) >= 2 and float(bot_u.max() - bot_u.min()) > 1.0:
                    s0, s1 = float(bot_u.min()), float(bot_u.max())
                    mid_s = 0.5 * (s0 + s1)
                    half_s = 0.5 * (s1 - s0)
                    # Cross-section in (n, v_up): 45° slope from (n=-OUT_MM, v=v_bot-plate_h) to (n=plate_h, v=v_bot)
                    tri_2d = [
                        (-OUT_MM, v_bot + 0.05),
                        (plate_h, v_bot + 0.05),
                        (-OUT_MM, v_bot - plate_h),
                    ]
                    tri_mid = [p + u_side * mid_s + n * dn + v_up * dv for dn, dv in tri_2d]
                    half_vec = u_side * half_s
                    pieces.append(_prism(tri_mid, half_vec))
                    shapes.append(_prism_shape([q - half_vec for q in tri_mid], 2.0 * half_vec, add=True))
                    side_bevel = True

        # 3. Optional raised border rim at the same height as the letters (takes the second colour cleanly)
        if border and rim_w > 0:
            inner = plate_poly.buffer(-rim_w, join_style="mitre")
            if isinstance(inner, Polygon) and not inner.is_empty and inner.area > 1.0:
                rim_geom = plate_poly.difference(inner)
                for g in getattr(rim_geom, "geoms", [rim_geom]):
                    if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4:
                        gp = poly_orient(g, 1.0)
                        for q in letter_pieces(gp, plate_h - OUT_MM, plate_h + depth_val):
                            pieces.append(to_part(q.reshape(-1, 3)).reshape(-1, 3, 3))
                        shapes.append(_polygon_prism(gp, to_part, plate_h - OUT_MM, plate_h + depth_val, add=True))

        # 4. Raised letters on top of the pad
        for poly in text_polys:
            for q in letter_pieces(poly, plate_h - OUT_MM, plate_h + depth_val):
                pieces.append(to_part(q.reshape(-1, 3)).reshape(-1, 3, 3))
            shapes.append(_polygon_prism(poly, to_part, plate_h - OUT_MM, plate_h + depth_val, add=True))
        op = "add"
    else:
        # Recessed plaque: verify enough solid wall behind the clicked face first.
        min_back = max(2.0 * lw, 0.8)
        wall_t = thickness_at(mesh, p, -n)
        if wall_t < plate_h + min_back - 1e-6:
            raise ValueError(
                f"The wall is only {wall_t:.1f} mm thick here: a {plate_h:.1f} mm recessed badge needs at least "
                f"{plate_h + min_back:.1f} mm of plastic behind it — make it shallower or use a raised badge"
            )
        # Cut cavity around the letters so the letters stand raised inside the recess (pure cut: works cleanly in STEP).
        shave = max(0.0, plate_h - depth_val)
        cav_z1 = (-shave + 0.05) if shave > 1e-3 else OUT_MM
        cavity = plate_poly.difference(text_shape)
        cav_polys = [
            poly_orient(g, 1.0)
            for g in getattr(cavity, "geoms", [cavity])
            if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4
        ]
        if not cav_polys:
            raise ValueError("The text fills the whole badge — make the margin larger or the letters smaller")
        for poly in cav_polys:
            for q in letter_pieces(poly, -plate_h, cav_z1):
                pieces.append(to_part(q.reshape(-1, 3)).reshape(-1, 3, 3))
            shapes.append(_polygon_prism(poly, to_part, -plate_h, cav_z1, add=False))
        if shave > 1e-3:
            for q in letter_pieces(plate_poly, -shave, OUT_MM):
                pieces.append(to_part(q.reshape(-1, 3)).reshape(-1, 3, 3))
            shapes.append(_polygon_prism(plate_poly, to_part, -shave, OUT_MM, add=False))
        op = "cut"

    # Filament colour-swap layer (only meaningful when the badge lies flat facing up).
    swap_layer = None
    swap_z = None
    if facing_dot > 0.7:
        fr = PrintFrame(mesh, up_n)
        base_pt = p + n * plate_h if style == "raised" else p - n * plate_h
        base_z = float(fr.to_print(base_pt)[2])
        swap_layer, swap_z = _pause_layer(base_z, lh, fl)

    if missing:
        warnings.append(f"Left out what this font doesn't have: {' '.join(missing)}")
    if stroke < 2.0 * lw - 1e-6:
        warnings.append(f"The strokes are thinner than 2 lines of your nozzle ({2.0 * lw:.2f} mm): they may not print")
    if depth_val < TEXT_DEPTH_LAYERS * lh - 1e-6:
        warnings.append(f"Less than {TEXT_DEPTH_LAYERS} layers of relief: the letters will hardly show")
    if height < TEXT_MIN_STROKES * stroke - 1e-6:
        warnings.append(f"Too small for strokes this wide: make the letters at least {TEXT_MIN_STROKES * stroke:.1f} mm tall "
                        "or the holes in A, B, 8 close up")
    if not _on_face(mesh, p, n, u, v, plate_poly):
        warnings.append("The label plate runs past the edge of this face — shrink the text or move it inward")
    if facing_dot < -0.7:
        warnings.append("This face looks down toward the bed, so the badge overhangs in mid-air: place it on a top face or turn the part")
    elif facing_dot <= 0.7:
        if style == "raised" and depth_val > 0.8:
            # thresholds.yaml relief.side_max_depth_mm = 0.8
            warnings.append(f"Letters sticking {depth_val:.1f} mm out of a side wall can droop — keep relief at 0.8 mm or less on side faces")
        warnings.append("This badge is on a side face, so a mid-print filament colour swap can't colour just the letters — place it facing up for two-colour printing")

    label_summary = lines[0] if n_lines == 1 else f"{lines[0]} (+{n_lines - 1} more)"
    kind_word = "Raised" if style == "raised" else "Recessed"
    title = f'{kind_word} label plate "{label_summary}"'
    if style == "raised":
        desc = (f"{plate_w:.1f} × {plate_h_2d:.1f} mm raised badge ({plate_h:.1f} mm pad + {depth_val:.1f} mm letters"
                f"{', framed border' if border else ''}{', 45° underside bevel' if side_bevel else ''}).")
        if swap_layer is not None:
            desc += f" Swap filament before layer {swap_layer} (at {swap_z:.2f} mm) to print the letters{' and border' if border else ''} in a second colour."
    else:
        desc = (f"{plate_w:.1f} × {plate_h_2d:.1f} mm recessed badge ({plate_h:.1f} mm deep, {depth_val:.1f} mm raised letters inside).")
        if swap_layer is not None:
            desc += f" Swap filament before layer {swap_layer} (at {swap_z:.2f} mm) to colour the raised letters and top rim."

    edit = _edit(
        edit_id,
        "hand_label_plate",
        title,
        desc,
        pieces,
        op=op,
        param=None,
        intent=_intent(
            "label_plate",
            {
                "style": style,
                "align": align,
                "lines": n_lines,
                "height_mm": round(height, 2),
                "plate_height_mm": round(plate_h, 2),
                "depth_mm": round(depth_val, 2),
                "margin_mm": round(margin, 2),
                "width_mm": plate_w,
                "plate_span_mm": plate_h_2d,
                "border": bool(border and style == "raised"),
            },
            shapes,
        ),
    )
    edit.update(
        warnings=warnings,
        size_mm=[plate_w, plate_h_2d],
        lines=n_lines,
        style=style,
        swap_layer=int(swap_layer) if swap_layer is not None else None,
        swap_z_mm=round(float(swap_z), 2) if swap_z is not None else None,
        side_bevel=side_bevel,
    )
    return edit


# ---------------------------------------------------------------- T-712 alignment pegs and matching sockets

ALIGN_KINDS = ("peg", "socket", "oval")
ALIGN_FITS = ("press", "snug", "sliding", "loose")
ALIGN_DIAMETER_RANGE = (2.0, 16.0)
ALIGN_LENGTH_RANGE = (1.5, 30.0)
ALIGN_SLOT_EXTRA_RANGE = (0.5, 8.0)
ALIGN_TIP_CHAMFER_MM = 0.5  # 45° lead-in chamfer on peg tip and socket mouth (research/tools_round3.md §C.16, unverified)
ALIGN_FOOT_CHAMFER_MM = 0.6  # 45° root chamfer at peg base so it doesn't snap off flush
ALIGN_BOTTOM_CLEAR_MM = 0.5  # extra socket depth so the mating peg never bottoms out (research/tools_round3.md §C.16, unverified)
ALIGN_STADIUM_ARC_PTS = 16


def _stadium_ring(half_span: float, r: float, arc_pts: int = ALIGN_STADIUM_ARC_PTS) -> np.ndarray:
    """Counter-clockwise 2D stadium (slot) outline centred at origin, elongated along +X/-X by ``half_span`` each way."""
    a_right = np.linspace(-np.pi / 2, np.pi / 2, arc_pts + 1)
    a_left = np.linspace(np.pi / 2, 3 * np.pi / 2, arc_pts + 1)
    right = np.column_stack([half_span + r * np.cos(a_right), r * np.sin(a_right)])
    left = np.column_stack([-half_span + r * np.cos(a_left), r * np.sin(a_left)])
    return np.vstack([right, left])


def align_peg_edit(
    mesh: Mesh,
    point,
    up,
    kind: str = "peg",
    diameter: float = 4.0,
    length: float = 5.0,
    fit: str = "snug",
    slot_extra: float = 1.5,
    angle: float = 0.0,
    profile=None,
    edit_id: str = "hand-align-peg",
) -> dict:
    """Alignment peg or matching socket (round or anti-bind oval slot) on a clicked flat face (T-712) for joining
    two-part boxes and lids. Fit clearance comes from ``features.fit_size_messages`` / ``thresholds.yaml["fits"]``
    (honouring the user's calibrated ``fit_gap_mm`` and sideways hole extra clearance).
    - ``kind="peg"``: chamfered pin with 45° tip lead-in and 45° root chamfer collar (exact ring + cones in STEP).
    - ``kind="socket"``: matching round socket with calibrated clearance, +0.5 mm bottom clearance and 45° mouth
      lead-in chamfer (exact ring + cone in STEP).
    - ``kind="oval"``: elongated anti-bind stadium socket (width = bore, length = bore + ``slot_extra``) so the
      second peg on a wide box never binds from cooling shrinkage (exact prism in STEP)."""
    from shapely.geometry.polygon import orient as poly_orient

    from .features import _axis_prism, _edit, _intent, _polygon_prism, _ring_shape, fit_size_messages
    from .handedits import _ear_clip, _face_frame, _ring_prism
    from .profile import Profile

    if kind not in ALIGN_KINDS:
        raise ValueError(f"kind must be one of {ALIGN_KINDS}")
    if fit not in ALIGN_FITS:
        raise ValueError(f"fit must be one of {ALIGN_FITS}")

    D = float(np.clip(diameter, *ALIGN_DIAMETER_RANGE))
    L = float(np.clip(length, *ALIGN_LENGTH_RANGE))
    extra_slot = float(np.clip(slot_extra, *ALIGN_SLOT_EXTRA_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)

    p, n = clicked_face(mesh, point, "alignment peg" if kind == "peg" else "alignment socket")
    up_v = np.asarray(up, float)
    up_v = up_v / max(float(np.linalg.norm(up_v)), 1e-12)
    warnings: list[str] = []

    if kind == "peg":
        t = thickness_at(mesh, p, -n)
        if t < 0.4:
            raise ValueError("The face is too thin here to anchor an alignment peg")
        axis = n
        f = {"center": p, "axis": axis, "radius": D / 2.0}
        r = D / 2.0
        tip_c = min(ALIGN_TIP_CHAMFER_MM, round(D * 0.2, 2), round(L * 0.25, 2))
        foot_c = min(ALIGN_FOOT_CHAMFER_MM, round(L * 0.25, 2))
        cyl_top = L - tip_c if tip_c >= 0.15 else L
        pieces: list[np.ndarray] = [_axis_prism(f, Point(0, 0).buffer(r, HOLE_SIDES // 4), -OUT_MM, cyl_top)]
        shapes: list[dict] = [_ring_shape(f, 0.0, r, -OUT_MM, cyl_top, True)]
        if tip_c >= 0.15:
            pieces.append(_cone_mesh(f, r, max(r - tip_c, 0.2), cyl_top - 0.02, L))
            shapes.append(_cone_shape(f, r, max(r - tip_c, 0.2), cyl_top - 0.02, L, True))
        if foot_c >= 0.15:
            pieces.append(_cone_mesh(f, r + foot_c, r, -OUT_MM, foot_c))
            shapes.append(_cone_shape(f, r + foot_c, r, -OUT_MM, foot_c, True))

        if abs(float(n @ up_v)) > 0.7 and L > 2.0 * D + 1e-6:
            warnings.append(f"This upright peg is {L:.1f} mm tall (> 2× Ø{D:g} mm): tall upright pins break along layer lines under side load")
        if float(n @ up_v) < -0.7:
            warnings.append("This peg points down into mid-air and would need support: put pegs on the upward face or print the lid flipped")
        if abs(float(n @ up_v)) < 0.3 and L > 4.0:
            warnings.append("This peg sticks out sideways: its underside may droop slightly — keep it short or add a matching socket instead")

        title = f"Alignment peg (Ø{D:g} × {L:g} mm)"
        desc = (f"Adds a Ø{D:g} × {L:g} mm alignment peg with a {tip_c:.1f} mm 45° self-guiding tip chamfer "
                f"and a {foot_c:.1f} mm base chamfer. Place a matching round socket on the mating part (and an oval socket "
                f"for the second peg on wide boxes so it never binds).")
        edit = _edit(
            edit_id, "hand_align_peg", title, desc, pieces, op="add", param=None,
            intent=_intent("align_peg", {
                "kind": "peg", "diameter_mm": round(D, 2), "length_mm": round(L, 2),
                "fit": fit, "tip_chamfer_mm": tip_c, "foot_chamfer_mm": foot_c,
            }, shapes),
        )
        edit.update(kind="peg", diameter_mm=round(D, 2), length_mm=round(L, 2), fit=fit,
                    gap_mm=0.0, warnings=warnings)
        return edit

    # Socket (round or oval anti-bind)
    axis = -n
    t = thickness_at(mesh, p, axis)
    if t < 0.8:
        raise ValueError("The wall is too thin here for an alignment socket")
    feat_h = {"type": "hole", "axis": axis, "diameter": D}
    bore_d, _ = fit_size_messages(feat_h, D, fit, up_v, prof)
    bore_d = round(float(bore_d), 2)
    gap_mm = round(bore_d - D, 2)
    r_bore = bore_d / 2.0

    want_d = round(L + ALIGN_BOTTOM_CLEAR_MM, 2)
    through = t <= want_d + HOLE_FLOOR_MM + 1e-6
    cut_d = t + OUT_MM if through else want_d
    actual_d = round(t if through else want_d, 2)
    f = {"center": p, "axis": axis, "radius": r_bore}

    if kind == "socket":
        chamfer = min(ALIGN_TIP_CHAMFER_MM, round(actual_d * 0.25, 2))
        if chamfer < 0.2:
            chamfer = 0.0
        pieces = [_axis_prism(f, Point(0, 0).buffer(r_bore, HOLE_SIDES // 4), -OUT_MM, cut_d)]
        shapes = [_ring_shape(f, 0.0, r_bore, -OUT_MM, cut_d, False)]
        if chamfer > 0.0:
            pieces.append(_cone_mesh(f, r_bore + chamfer + OUT_MM, r_bore, -OUT_MM, chamfer))
            shapes.append(_cone_shape(f, r_bore + chamfer + OUT_MM, r_bore, -OUT_MM, chamfer, False))
        wall = _wall_round(mesh, f, actual_d / 2.0, r_bore)
        if wall is not None and wall <= 0.05:
            warnings.append("The socket breaks out of the side here: move it further inward")
        elif wall is not None and wall < max(1.2, 3.0 * lw) - 1e-6:
            warnings.append(f"Only {max(wall, 0.0):.1f} mm of wall left round the socket: at least {max(1.2, 3.0 * lw):.1f} mm holds better")
        if abs(float(axis @ up_v)) < 0.3 and bore_d >= 5.0:
            warnings.append("This socket lies on its side: its top may droop slightly (extra sideways clearance was added)")
        depth_word = "through" if through else f"{actual_d:g} mm deep"
        title = f"Alignment socket (Ø{D:g} mm, {fit})"
        desc = (f"Cuts a Ø{bore_d:.2f} mm round socket ({depth_word}, +{gap_mm:.2f} mm {fit} clearance and "
                f"+{ALIGN_BOTTOM_CLEAR_MM:g} mm bottom clearance) with a lead-in chamfer for a Ø{D:g} mm peg. "
                f"On wide two-part boxes, make the second socket an oval slot so cooling shrinkage never binds.")
        edit = _edit(
            edit_id, "hand_align_peg", title, desc, pieces, op="cut", param=None,
            intent=_intent("align_peg", {
                "kind": "socket", "diameter_mm": round(D, 2), "bore_mm": bore_d,
                "depth_mm": actual_d, "fit": fit, "gap_mm": gap_mm, "chamfer_mm": chamfer,
            }, shapes),
        )
        edit.update(kind="socket", diameter_mm=round(D, 2), bore_mm=bore_d, depth_mm=actual_d,
                    length_mm=actual_d, fit=fit, gap_mm=gap_mm, through=through, warnings=warnings)
        if wall is not None:
            edit["wall_left_mm"] = round(max(0.0, float(wall)), 2)
        return edit

    # Oval anti-bind socket (stadium slot along face frame u rotated by angle)
    u, v = _face_frame(n, up_v, float(angle))
    # to_part maps (x_slot, y_slot, z_inward) -> part coords
    to_part = lambda pts: p + pts[..., :1] * u + pts[..., 1:2] * v + pts[..., 2:3] * axis
    half_span = extra_slot / 2.0
    ring2d = _stadium_ring(half_span, r_bore)
    caps = _ear_clip(ring2d)
    if caps is None:
        raise ValueError("Could not build the oval socket shape there")
    tri = to_part(_ring_prism(ring2d, caps, -OUT_MM, cut_d))
    pieces = [tri if Mesh(tri).volume() > 0 else tri[:, ::-1]]
    poly = poly_orient(Polygon(ring2d), 1.0)
    shapes = [_polygon_prism(poly, to_part, -OUT_MM, cut_d, add=False)]

    # Check remaining wall around both ends of the oval slot
    walls = []
    for sign in (-1.0, 0.0, 1.0):
        f_end = {"center": p + u * (sign * half_span), "axis": axis, "radius": r_bore}
        w_e = _wall_round(mesh, f_end, actual_d / 2.0, r_bore)
        if w_e is not None:
            walls.append(w_e)
    wall = min(walls) if walls else None
    if wall is not None and wall <= 0.05:
        warnings.append("The oval socket breaks out of the side here: move it further inward or shorten the slot")
    elif wall is not None and wall < max(1.2, 3.0 * lw) - 1e-6:
        warnings.append(f"Only {max(wall, 0.0):.1f} mm of wall left round the oval socket: at least {max(1.2, 3.0 * lw):.1f} mm holds better")
    if abs(float(axis @ up_v)) < 0.3 and bore_d >= 5.0:
        warnings.append("This oval socket lies on its side: its top may droop slightly (extra sideways clearance was added)")

    slot_len = round(bore_d + extra_slot, 2)
    depth_word = "through" if through else f"{actual_d:g} mm deep"
    title = f"Oval alignment socket (Ø{D:g} mm, {slot_len:g} mm slot)"
    desc = (f"Cuts an elongated {bore_d:.2f} × {slot_len:.2f} mm anti-bind oval socket ({depth_word}, "
            f"+{gap_mm:.2f} mm {fit} clearance across and +{extra_slot:g} mm play along the slot) so a second "
            f"Ø{D:g} mm alignment peg never binds across wide box spans.")
    edit = _edit(
        edit_id, "hand_align_peg", title, desc, pieces, op="cut", param=None,
        intent=_intent("align_peg", {
            "kind": "oval", "diameter_mm": round(D, 2), "bore_mm": bore_d,
            "slot_length_mm": slot_len, "slot_extra_mm": round(extra_slot, 2),
            "depth_mm": actual_d, "fit": fit, "gap_mm": gap_mm, "angle_deg": round(float(angle), 1),
        }, shapes),
    )
    edit.update(kind="oval", diameter_mm=round(D, 2), bore_mm=bore_d, slot_length_mm=slot_len,
                depth_mm=actual_d, length_mm=actual_d, fit=fit, gap_mm=gap_mm, through=through, warnings=warnings)
    if wall is not None:
        edit["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    return edit


# ---------------------------------------------------------------- T-713 sliding dovetail rail and slot

DOVETAIL_KINDS = ("rail", "slot")
DOVETAIL_WIDTH_RANGE = (8.0, 60.0)
DOVETAIL_LENGTH_RANGE = (6.0, 150.0)
DOVETAIL_DEPTH_RANGE = (2.5, 15.0)
DOVETAIL_ANGLE_RANGE = (45.0, 65.0)  # flank angle from face plane: 45°–65° keeps overhang ≤ 45° from vertical
DOVETAIL_CLEARANCE_RANGE = (0.1, 0.6)  # per-face sliding clearance (mm)
DOVETAIL_DEFAULT_CLEARANCE_MM = 0.25  # per-face sliding clearance (research/tools_round3.md §C.17, unverified)
DOVETAIL_RELIEF_MM = 0.4  # inner-corner relief pocket depth so nozzle corner rounding never jams the male rail


def dovetail_edit(
    mesh: Mesh,
    point,
    up,
    kind: str = "rail",
    width: float = 16.0,
    length: float = 24.0,
    depth: float = 4.5,
    flank_deg: float = 45.0,
    clearance: float | None = None,
    end_stop: bool = False,
    angle: float = 0.0,
    profile=None,
    edit_id: str = "hand-dovetail",
) -> dict:
    """Sliding dovetail mount on a clicked flat face (T-713):
    - ``kind="rail"``: adds a male trapezoidal dovetail rail (wide top ``width``, height ``depth``, printable
      ``flank_deg`` flanks from 45°–65° so overhang stays ≤ 45°) with optional positive end stop.
    - ``kind="slot"``: cuts a matching female dovetail groove with ``clearance`` mm per-face sliding gap (default
      from calibrated sliding fit or 0.25 mm), inner-corner relief pockets so nozzle corner rounding never jams,
      and optional closed end stop.
    Exact prisms for the STEP write-back."""
    from .features import _edit, _intent, _prism, _prism_shape
    from .handedits import _ear_clip, _face_frame, _ring_prism
    from .profile import Profile, load_data

    if kind not in DOVETAIL_KINDS:
        raise ValueError(f"kind must be one of {DOVETAIL_KINDS}")
    W = float(np.clip(width, *DOVETAIL_WIDTH_RANGE))
    L = float(np.clip(length, *DOVETAIL_LENGTH_RANGE))
    H = float(np.clip(depth, *DOVETAIL_DEPTH_RANGE))
    flank = float(np.clip(flank_deg, *DOVETAIL_ANGLE_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    max_oh = float(prof.material.get("max_overhang_deg", 45.0))

    if clearance in (None, ""):
        # Derive per-face sliding clearance from calibrated sliding fit when set, else 0.25 mm (research/tools_round3.md §C.17).
        user_gaps = prof.material.get("fit_gap_mm") or {}
        if "sliding" in user_gaps:
            clr = float(np.clip(float(user_gaps["sliding"]) * 0.65, *DOVETAIL_CLEARANCE_RANGE))
        else:
            clr = DOVETAIL_DEFAULT_CLEARANCE_MM
    else:
        clr = float(np.clip(float(clearance), *DOVETAIL_CLEARANCE_RANGE))
    clr = round(clr, 2)

    rad_f = np.radians(flank)
    w_neck = W - 2.0 * H / float(np.tan(rad_f))
    if w_neck < 3.0:
        max_h = round((W - 3.0) * float(np.tan(rad_f)) / 2.0, 1)
        raise ValueError(
            f"A {H:g} mm deep {flank:g}° dovetail leaves almost no neck on a {W:g} mm width: "
            f"use depth ≤ {max_h:g} mm or make it wider"
        )

    p, n = clicked_face(mesh, point, "dovetail rail" if kind == "rail" else "dovetail slot")
    up_v = np.asarray(up, float)
    up_v = up_v / max(float(np.linalg.norm(up_v)), 1e-12)
    u, v = _face_frame(n, up_v, float(angle))
    # Cross-section lies in (v, n); slide axis is u.
    stop_t = round(max(2.0, 4.0 * lw), 2)
    warnings: list[str] = []

    if kind == "rail":
        t_back = thickness_at(mesh, p, -n)
        if t_back < 0.6:
            raise ValueError("The wall is too thin here to anchor a dovetail rail")
        ring2d = np.array([
            [-w_neck / 2.0, -OUT_MM],
            [w_neck / 2.0, -OUT_MM],
            [w_neck / 2.0, 0.0],
            [W / 2.0, H],
            [-W / 2.0, H],
            [-w_neck / 2.0, 0.0],
        ], float)
        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the dovetail rail profile")
        to_part = lambda pts: p + pts[..., :1] * v + pts[..., 1:2] * n + pts[..., 2:3] * u
        tri = to_part(_ring_prism(ring2d, caps, -L / 2.0, L / 2.0))
        pieces: list[np.ndarray] = [tri if Mesh(tri).volume() > 0 else tri[:, ::-1]]
        bot_pts = [p + v * q[0] + n * q[1] - u * (L / 2.0) for q in ring2d]
        shapes: list[dict] = [_prism_shape(bot_pts, u * L, add=True)]

        if end_stop:
            stop_ring = np.array([
                [-W / 2.0, -OUT_MM],
                [W / 2.0, -OUT_MM],
                [W / 2.0, H],
                [-W / 2.0, H],
            ], float)
            scaps = _ear_clip(stop_ring)
            s_lo, s_hi = -L / 2.0 - stop_t, -L / 2.0 + 0.1
            stri = to_part(_ring_prism(stop_ring, scaps, s_lo, s_hi))
            pieces.append(stri if Mesh(stri).volume() > 0 else stri[:, ::-1])
            sbot = [p + v * q[0] + n * q[1] + u * s_lo for q in stop_ring]
            shapes.append(_prism_shape(sbot, u * (s_hi - s_lo), add=True))

        # Printability orientation warnings
        overhang_from_v = 90.0 - flank
        nd = float(n @ up_v)
        if nd < -0.7:
            warnings.append("This dovetail rail faces down toward the bed and will overhang in mid-air: put it on a top or side face")
        elif nd > 0.7 and overhang_from_v > max_oh + 1.0:
            warnings.append(f"The {flank:g}° flanks overhang {overhang_from_v:.0f}° from vertical (above {max_oh:g}° for this material): raise the flank angle")
        elif abs(nd) <= 0.7 and abs(float(u @ up_v)) < 0.5:
            # Sliding horizontally along a vertical wall: the lower flank overhangs at flank_deg from vertical.
            if flank > max_oh + 1.0:
                warnings.append(f"Sliding horizontally on a side wall puts a {flank:g}° overhang under the rail: turn it 90° to slide vertically for zero overhang")

        title = f"Dovetail rail ({W:g} × {L:g} mm, {flank:g}°)"
        desc = (f"Adds a male {W:g} mm wide × {H:g} mm tall × {L:g} mm long sliding dovetail rail ({w_neck:.1f} mm neck, "
                f"{flank:g}° flanks{', with end stop' if end_stop else ''}). Pair with a matching {W:g} × {H:g} mm "
                f"dovetail slot on the mating part.")
        edit = _edit(
            edit_id, "hand_dovetail", title, desc, pieces, op="add", param=None,
            intent=_intent("dovetail", {
                "kind": "rail", "width_mm": round(W, 2), "neck_mm": round(w_neck, 2),
                "length_mm": round(L, 2), "depth_mm": round(H, 2), "flank_deg": round(flank, 1),
                "clearance_mm": clr, "end_stop": bool(end_stop), "angle_deg": round(float(angle), 1),
            }, shapes),
        )
        edit.update(kind="rail", width_mm=round(W, 2), neck_mm=round(w_neck, 2), length_mm=round(L, 2),
                    depth_mm=round(H, 2), flank_deg=round(flank, 1), clearance_mm=clr, end_stop=bool(end_stop),
                    warnings=warnings)
        return edit

    # Female dovetail slot (op="cut")
    axis = -n
    t_back = thickness_at(mesh, p, axis)
    slot_d = round(H + clr, 2)
    relief = DOVETAIL_RELIEF_MM
    min_back = max(1.2, 3.0 * lw)
    if t_back < slot_d + relief + min_back - 1e-6:
        raise ValueError(
            f"The wall is only {t_back:.1f} mm thick here: a {H:g} mm dovetail slot needs at least "
            f"{slot_d + relief + min_back:.1f} mm of plastic behind it — make it shallower or pick a thicker face"
        )
    # Perpendicular clearance offset along the angled flanks: horizontal shift = clr / sin(flank).
    off_v = clr / float(np.sin(rad_f))
    hw_mouth = w_neck / 2.0 + off_v
    hw_floor = W / 2.0 + off_v
    rel_w = min(0.8, hw_floor * 0.25)

    # 12-point CCW cross-section in (v, z_in): trapezoid + twin corner relief notches at the acute floor corners.
    ring2d = np.array([
        [-hw_mouth, -OUT_MM],
        [hw_mouth, -OUT_MM],
        [hw_mouth, 0.0],
        [hw_floor, slot_d],
        [hw_floor, slot_d + relief],
        [hw_floor - rel_w, slot_d + relief],
        [hw_floor - rel_w, slot_d],
        [-hw_floor + rel_w, slot_d],
        [-hw_floor + rel_w, slot_d + relief],
        [-hw_floor, slot_d + relief],
        [-hw_floor, slot_d],
        [-hw_mouth, 0.0],
    ], float)
    caps = _ear_clip(ring2d)
    if caps is None:
        raise ValueError("Could not build the dovetail slot profile")
    s_lo = (-L / 2.0 + stop_t) if end_stop else (-L / 2.0)
    s_hi = L / 2.0
    if s_hi - s_lo < 2.0:
        raise ValueError("The dovetail slot is too short for an end stop: increase its length")

    to_part = lambda pts: p + pts[..., :1] * v + pts[..., 1:2] * axis + pts[..., 2:3] * u
    tri = to_part(_ring_prism(ring2d, caps, s_lo, s_hi))
    pieces = [tri if Mesh(tri).volume() > 0 else tri[:, ::-1]]
    bot_pts = [p + v * q[0] + axis * q[1] + u * s_lo for q in ring2d]
    shapes = [_prism_shape(bot_pts, u * (s_hi - s_lo), add=False)]

    # Printability & thickness checks
    wall_behind = round(t_back - (slot_d + relief), 2)
    overhang_from_v = 90.0 - flank
    nd = float(n @ up_v)
    if nd < -0.7:
        warnings.append("This dovetail slot opens downward: its wide floor bridges across the opening — print it facing up or vertically")
    elif nd > 0.7 and overhang_from_v > max_oh + 1.0:
        warnings.append(f"The {flank:g}° slot walls lean {overhang_from_v:.0f}° from vertical (above {max_oh:g}° for this material): raise the flank angle")
    elif abs(nd) <= 0.7 and abs(float(u @ up_v)) < 0.5:
        if flank > max_oh + 1.0:
            warnings.append(f"A horizontal dovetail slot on a side wall has a {flank:g}° ceiling overhang: turn it 90° to slide vertically for zero overhang")

    title = f"Dovetail slot ({W:g} × {L:g} mm, {clr:g} mm gap)"
    desc = (f"Cuts a female {W:g} × {H:g} mm sliding dovetail groove ({slot_d:g} mm deep with {clr:g} mm per-face "
            f"sliding clearance, {flank:g}° printable flanks, {relief:g} mm inner-corner relief pockets"
            f"{', closed end stop' if end_stop else ''}).")
    edit = _edit(
        edit_id, "hand_dovetail", title, desc, pieces, op="cut", param=None,
        intent=_intent("dovetail", {
            "kind": "slot", "width_mm": round(W, 2), "neck_mm": round(w_neck, 2),
            "length_mm": round(L, 2), "depth_mm": slot_d, "flank_deg": round(flank, 1),
            "clearance_mm": clr, "end_stop": bool(end_stop), "angle_deg": round(float(angle), 1),
        }, shapes),
    )
    edit.update(kind="slot", width_mm=round(W, 2), neck_mm=round(w_neck, 2), length_mm=round(L, 2),
                depth_mm=slot_d, flank_deg=round(flank, 1), clearance_mm=clr, end_stop=bool(end_stop),
                wall_left_mm=wall_behind, warnings=warnings)
    return edit


# ---------------------------------------------------------------- T-714 cable channel / snap-in wire groove

CABLE_PROFILES = ("snap", "open")
CABLE_DIAMETER_RANGE = (1.5, 15.0)
CABLE_MAX_POINTS = 12
CABLE_CLEARANCE_FACTOR = 1.12  # +12% clearance over cable OD (research/tools_round3.md §C.8, unverified)
CABLE_SNAP_MOUTH_RATIO = 0.84  # mouth opening ~84% of cable OD for snap retention (research/tools_round3.md §C.8, unverified)


def _cable_profile_2d(half_rz: list[tuple[float, float]]) -> np.ndarray:
    """Mirror a half-profile ``[(0, z0), (r1, z1), ..., (0, z_end)]`` into a full CCW cross-section ``(v, z)``."""
    right = [(r, z) for r, z in half_rz if r > 1e-9]
    left = [(-r, z) for r, z in reversed(right)]
    ring = np.array(right + left, float)
    from .handedits import _signed_area
    return ring if _signed_area(ring) > 0 else ring[::-1]


def cable_channel_edit(
    mesh: Mesh,
    points,
    up,
    diameter: float = 4.0,
    profile_kind: str = "snap",
    depth: float | None = None,
    profile=None,
    edit_id: str = "hand-cable-channel",
) -> dict:
    """Cable routing channel or snap-in wire groove along a multi-point path on a flat face (T-714).
    - ``profile_kind="snap"``: groove with 45° printable snap-in retention lips (narrowed mouth ~84% of cable OD,
      45° lead-in chamfer and 45° internal flare so it prints without support when facing up).
    - ``profile_kind="open"``: open chamfered U-trough (+12% cable clearance), automatically adding a 45° roof
      slope on horizontal segments cut into vertical walls.
    Interior path bends use revolved solid joints (``revol``) matching the straight ``prism`` segments for exact
    STEP write-back."""
    from .features import _edit, _intent, _prism_shape
    from .handedits import _ear_clip, _ring_prism, _signed_area
    from .profile import Profile

    if profile_kind not in CABLE_PROFILES:
        raise ValueError(f"profile_kind must be one of {CABLE_PROFILES}")
    raw_pts = [np.asarray(pt, float) for pt in (points or [])][:CABLE_MAX_POINTS]
    if len(raw_pts) < 2:
        raise ValueError("Click at least two points on a flat face to trace the cable channel")

    D = float(np.clip(diameter, *CABLE_DIAMETER_RANGE))
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    p0, n = clicked_face(mesh, raw_pts[0], "cable channel")
    axis = -n
    up_v = np.asarray(up, float)
    up_v = up_v / max(float(np.linalg.norm(up_v)), 1e-12)

    # Project all clicks onto the first face plane and deduplicate closely spaced points.
    path: list[np.ndarray] = [p0]
    for pt in raw_pts[1:]:
        off = float((pt - p0) @ n)
        if abs(off) > 0.8:
            raise ValueError("Click every point of the cable path on the same flat face")
        proj = pt - off * n
        if float(np.linalg.norm(proj - path[-1])) >= 0.5:
            path.append(proj)
    if len(path) < 2:
        raise ValueError("Pick points at least 1 mm apart along the face for the cable channel")
    total_len = sum(float(np.linalg.norm(b - a)) for a, b in zip(path[:-1], path[1:]))
    if total_len < 1.5:
        raise ValueError("Trace a cable path at least 1.5 mm long")

    W = round(max(D * CABLE_CLEARANCE_FACTOR, D + 0.3), 2)
    r_ch = W / 2.0
    if profile_kind == "snap":
        w_mouth = round(max(min(D * CABLE_SNAP_MOUTH_RATIO, W - 0.5), max(1.0, D - 1.2)), 2)
        r_mouth = w_mouth / 2.0
        lip_h = round(max(r_ch - r_mouth, 0.2), 2)
        lead = round(min(0.4, lip_h * 0.8), 2)
        throat = 0.4
        min_dep = round(lead + throat + lip_h + 0.65 * W, 2)
        dep = round(lead + throat + lip_h + 0.75 * W, 2) if depth in (None, "") else round(float(np.clip(depth, min_dep, 25.0)), 2)
        half_rz = [
            (0.0, -OUT_MM),
            (r_mouth + lead + OUT_MM, -OUT_MM),
            (r_mouth + lead, 0.0),
            (r_mouth, lead),
            (r_mouth, lead + throat),
            (r_ch, lead + throat + lip_h),
            (r_ch, dep),
            (0.0, dep),
        ]
    else:
        w_mouth = W
        dep = round(W, 2) if depth in (None, "") else round(float(np.clip(depth, max(1.5, 0.75 * W), 25.0)), 2)
        cham = round(min(0.25 * W, dep * 0.35), 2)
        half_rz = [
            (0.0, -OUT_MM),
            (r_ch, -OUT_MM),
            (r_ch, dep - cham),
            (r_ch - cham, dep),
            (0.0, dep),
        ]

    # Check wall thickness along every vertex and segment midpoint.
    samples = list(path) + [0.5 * (a + b) for a, b in zip(path[:-1], path[1:])]
    min_back = max(1.0, 2.0 * lw)
    thicks = [thickness_at(mesh, q, axis) for q in samples]
    min_t = min(thicks) if thicks else 0.0
    if min_t < dep + min_back - 1e-6:
        raise ValueError(
            f"The wall is only {min_t:.1f} mm thick along this path: a {dep:.1f} mm deep channel needs at least "
            f"{dep + min_back:.1f} mm of plastic — pick a thicker face or a smaller cable size"
        )

    sym_ring = _cable_profile_2d(half_rz)
    pieces: list[np.ndarray] = []
    shapes: list[dict] = []
    nd = float(n @ up_v)
    side_roof_added = False

    for a, b in zip(path[:-1], path[1:]):
        seg = b - a
        seg_len = float(np.linalg.norm(seg))
        if seg_len < 1e-3:
            continue
        t_dir = seg / seg_len
        v_dir = np.cross(axis, t_dir)
        v_len = float(np.linalg.norm(v_dir))
        if v_len < 1e-9:
            continue
        v_dir /= v_len

        ring2d = sym_ring
        # On a vertical side wall with an open horizontal segment, add a 45° upper roof so the ceiling doesn't droop.
        if profile_kind == "open" and abs(nd) < 0.3 and abs(float(t_dir @ up_v)) < 0.5:
            up_sign = 1.0 if float(v_dir @ up_v) >= 0.0 else -1.0
            cham = round(min(0.25 * W, dep * 0.35), 2)
            # Upper roof slopes outward from (r_ch, dep) to (r_ch + dep, 0) at 45° so it prints support-free.
            if up_sign > 0:
                roof_pts = [
                    (r_ch + dep + OUT_MM, -OUT_MM),
                    (r_ch + dep, 0.0),
                    (r_ch, dep),
                    (-r_ch + cham, dep),
                    (-r_ch, dep - cham),
                    (-r_ch, -OUT_MM),
                ]
            else:
                roof_pts = [
                    (r_ch, -OUT_MM),
                    (r_ch, dep - cham),
                    (r_ch - cham, dep),
                    (-r_ch, dep),
                    (-(r_ch + dep), 0.0),
                    (-(r_ch + dep + OUT_MM), -OUT_MM),
                ]
            cand = np.array(roof_pts, float)
            ring2d = cand if _signed_area(cand) > 0 else cand[::-1]
            side_roof_added = True

        caps = _ear_clip(ring2d)
        if caps is None:
            raise ValueError("Could not build the cable channel cross-section")
        to_part = lambda pts, a0=a, vd=v_dir, td=t_dir: a0 + pts[..., :1] * vd + pts[..., 1:2] * axis + pts[..., 2:3] * td
        tri = to_part(_ring_prism(ring2d, caps, 0.0, seg_len))
        pieces.append(tri if Mesh(tri).volume() > 0 else tri[:, ::-1])
        bot_pts = [a + v_dir * q[0] + axis * q[1] for q in ring2d]
        shapes.append(_prism_shape(bot_pts, t_dir * seg_len, add=False))

    # Revolved smooth corner joint at every interior path vertex so turns join cleanly with no wedge gap.
    for mid_pt in path[1:-1]:
        f_bend = {"center": mid_pt, "axis": axis, "radius": r_ch}
        pieces.append(_revol_mesh(f_bend, half_rz, sides=32))
        shapes.append(_revol_shape(f_bend, half_rz, add=False))

    warnings: list[str] = []
    mat_id = prof.material_id
    base_mat = prof.material.get("based_on") or mat_id
    if profile_kind == "snap" and (mat_id in ("pla", "pla_plus", "pa_cf") or base_mat in ("pla", "pla_plus", "pa_cf")):
        warnings.append("PLA is stiff and brittle, so tight snap-in lips can crack or wear fast: PETG or TPU flexes better, or switch to an open channel")
    if nd < -0.7:
        warnings.append("This channel opens downward toward the bed: its floor bridges across the opening — print it facing up if possible")
    if profile_kind == "snap" and abs(nd) <= 0.7:
        warnings.append("Snap-in lips on a side wall have overhangs inside the groove — place them on a top face or use an open channel on side walls")

    segs = len(path) - 1
    kind_word = "Snap-in cable groove" if profile_kind == "snap" else "Open cable channel"
    title = f"{kind_word} (Ø{D:g} mm, {total_len:.0f} mm)"
    desc = (f"Cuts a {W:.1f} × {dep:.1f} mm {'snap-in wire groove' if profile_kind == 'snap' else 'cable channel'} "
            f"along {segs} segment{'s' if segs != 1 else ''} ({total_len:.1f} mm total) for a Ø{D:g} mm cable"
            + (f", with {w_mouth:.1f} mm 45° support-free snap lips." if profile_kind == "snap"
               else (", with a 45° printable roof on the vertical wall." if side_roof_added else ".")))
    edit = _edit(
        edit_id, "hand_cable_channel", title, desc, pieces, op="cut", param=None,
        intent=_intent("cable_channel", {
            "profile_kind": profile_kind, "cable_mm": round(D, 2), "width_mm": W,
            "mouth_mm": w_mouth, "depth_mm": dep, "length_mm": round(total_len, 1),
            "segments": segs,
        }, shapes),
    )
    edit.update(
        profile_kind=profile_kind, cable_mm=round(D, 2), width_mm=W, mouth_mm=w_mouth,
        depth_mm=dep, length_mm=round(total_len, 1), segments=segs,
        wall_left_mm=round(max(0.0, float(min_t - dep)), 2),
        side_roof=side_roof_added, warnings=warnings,
    )
    return edit


# ---------------------------------------------------------------- T-715 modelled coarse 45°-flank threads

THREAD_KINDS = ("external", "internal")
THREAD_MIN_DIAMETER_MM = 8.0  # below M8, heat-set inserts / captive nuts beat printed threads (TASKS.md T-715)
THREAD_DIAMETER_RANGE = (8.0, 80.0)
THREAD_PITCH_RANGE = (1.25, 5.0)
THREAD_LENGTH_RANGE = (4.0, 60.0)
THREAD_CLEARANCE_RANGE = (0.15, 0.6)
THREAD_PRESETS = {
    "M8": (8.0, 1.5),
    "M10": (10.0, 2.0),
    "M12": (12.0, 2.0),
    "M16": (16.0, 2.5),
    "Cap 24": (24.0, 3.0),
}
THREAD_SEGS_PER_TURN = 36


def _helix_mesh(f: dict, r_in: float, r_crest: float, pitch: float, z_start: float, z_end: float,
                crest_flat: float, base_half: float, segs_per_turn: int = THREAD_SEGS_PER_TURN) -> np.ndarray:
    """Watertight, outward-wound helical 45°-flank trapezoidal thread coil mesh around ``f['axis']``."""
    from .features import _frame

    c, u, s_vec, axis = _frame(f)
    turns = (z_end - z_start) / pitch
    n_steps = max(12, int(np.ceil(turns * segs_per_turn)))
    thetas = np.linspace(0.0, 2.0 * np.pi * turns, n_steps + 1)
    zs = z_start + (z_end - z_start) * (np.arange(n_steps + 1) / n_steps)
    rad = np.cos(thetas)[:, None] * u + np.sin(thetas)[:, None] * s_vec  # (N+1, 3)

    # 4-vertex cross-section ring at each angular step: (r_in, z-bh), (r_crest, z-cf/2), (r_crest, z+cf/2), (r_in, z+bh)
    cf2 = crest_flat / 2.0
    v0 = c + rad * r_in + (zs - base_half)[:, None] * axis
    v1 = c + rad * r_crest + (zs - cf2)[:, None] * axis
    v2 = c + rad * r_crest + (zs + cf2)[:, None] * axis
    v3 = c + rad * r_in + (zs + base_half)[:, None] * axis
    rings = np.stack([v0, v1, v2, v3], axis=1)  # (N+1, 4, 3)

    tris = []
    for k in range(n_steps):
        a, b = rings[k], rings[k + 1]
        for j in range(4):
            jn = (j + 1) % 4
            tris.append([a[j], b[j], b[jn]])
            tris.append([a[j], b[jn], a[jn]])
    # End caps: match opposite edge orientation of tube sides (a0: j->jn, a1: jn->j) so mesh is strictly manifold.
    a0, a1 = rings[0], rings[-1]
    tris += [[a0[0], a0[1], a0[2]], [a0[0], a0[2], a0[3]]]
    tris += [[a1[0], a1[2], a1[1]], [a1[0], a1[3], a1[2]]]
    t = np.asarray(tris, float)
    return t if Mesh(t).volume() > 0 else t[:, ::-1]


def _helix_shape(f: dict, r_in: float, r_core: float, r_crest: float, pitch: float, z_start: float, z_end: float,
                 crest_flat: float, base_half: float, add: bool) -> dict:
    """Exact CAD helical thread coil (``BRepOffsetAPI_MakePipeShell`` in web/brep.js)."""
    from .features import _r

    return {
        "kind": "helix",
        "center": _r(f["center"]),
        "axis": _r(f["axis"]),
        "r_in": _r(r_in),
        "r_core": _r(r_core),
        "r_crest": _r(r_crest),
        "pitch": _r(pitch),
        "z_start": _r(z_start),
        "z_end": _r(z_end),
        "crest_flat": _r(crest_flat),
        "base_half": _r(base_half),
        "add": bool(add),
    }


def thread_edit(
    mesh: Mesh,
    point,
    up,
    kind: str = "external",
    diameter: float = 10.0,
    pitch: float | None = None,
    length: float = 10.0,
    clearance: float | None = None,
    profile=None,
    edit_id: str = "hand-thread",
) -> dict:
    """Modelled coarse 45°-flank FDM thread on a flat face (T-715): external threaded stud/neck (``kind="external"``)
    or internal threaded hole (``kind="internal"``) from M8 (Ø8 mm) upwards for large fasteners, knobs and caps.
    Refuses below 8 mm and recommends the Screw hole / heat-set insert tool instead. Uses 45° flanks (90° included)
    with blunted crests so upright threads print without support, and sweeps an exact helical B-rep solid in STEP
    (``kind: "helix"`` in web/brep.js)."""
    from .features import _axis_prism, _edit, _intent, _ring_shape
    from .profile import Profile, load_data

    if kind not in THREAD_KINDS:
        raise ValueError(f"kind must be one of {THREAD_KINDS}")
    raw_d = float(diameter)
    if raw_d < THREAD_MIN_DIAMETER_MM - 1e-6:
        raise ValueError(
            f"Modelled threads smaller than M8 (8 mm) print rough and bind on FDM printers: "
            f"for Ø{raw_d:g} mm, use the Screw hole, insert or nut tool (heat-set inserts or captive nuts hold far better)"
        )
    D = round(float(np.clip(raw_d, *THREAD_DIAMETER_RANGE)), 2)
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    lh = float(prof.layer_height)
    T = load_data("thresholds")
    th_cfg = T["threads"]

    if pitch in (None, ""):
        # Default coarse printable pitch (≥ 5 layers, matching standard coarse FDM cap/stud pitches).
        auto_p = round(max(1.5, min(3.5, D * 0.16)), 2)
        P = float(np.clip(max(auto_p, 5.0 * lh), *THREAD_PITCH_RANGE))
    else:
        P = float(np.clip(float(pitch), *THREAD_PITCH_RANGE))
    P = round(P, 2)

    if clearance in (None, ""):
        # thresholds.yaml threads.clearance_mm (0.3 mm, Prusa KB), or user's calibrated sliding fit gap when set.
        user_gaps = prof.material.get("fit_gap_mm") or {}
        clr = float(user_gaps.get("sliding", th_cfg["clearance_mm"]))
    else:
        clr = float(clearance)
    clr = round(float(np.clip(clr, *THREAD_CLEARANCE_RANGE)), 2)

    L = round(float(np.clip(length, *THREAD_LENGTH_RANGE)), 2)
    if L < 1.8 * P - 1e-6:
        raise ValueError(f"Make the thread at least {1.8 * P:.1f} mm long so at least one full turn fits at {P:g} mm pitch")

    # 45°-flank trapezoidal tooth profile with blunted crest and non-overlapping root gap so every coil is support-free.
    crest_flat = round(max(0.25, 0.18 * P), 3)
    root_gap = round(max(0.18, 0.14 * P), 3)
    tooth_h = round(0.5 * (P - root_gap - crest_flat), 3)
    base_half = round(crest_flat / 2.0 + tooth_h, 3)

    p, n = clicked_face(mesh, point, "threaded stud" if kind == "external" else "threaded hole")
    up_v = np.asarray(up, float)
    up_v = up_v / max(float(np.linalg.norm(up_v)), 1e-12)
    warnings: list[str] = []

    if P / max(lh, 0.05) < float(th_cfg["min_layers_per_pitch"]) + 1.0 - 1e-6:
        warnings.append(f"At {lh:g} mm layers, a {P:g} mm pitch has only {P / lh:.1f} layers per turn: use thinner layers or a coarser pitch for crisp threads")

    if kind == "external":
        t_back = thickness_at(mesh, p, -n)
        if t_back < 0.6:
            raise ValueError("The face is too thin here to anchor a threaded stud")
        axis = n
        r_crest = round(D / 2.0 - clr / 4.0, 3)  # half diametral clearance on stud -> mating pair gets full clr
        r_core = round(r_crest - tooth_h, 3)
        if r_core < 2.0:
            raise ValueError("Pitch is too coarse for this diameter — choose a larger diameter or finer pitch")
        f = {"center": p, "axis": axis, "radius": r_crest}
        z_start = round(P * 0.5, 3)
        z_end = round(L - P * 0.5, 3)
        tip_c = round(min(tooth_h, 0.6, L * 0.15), 3)
        cyl_top = round(L - tip_c, 3) if tip_c >= 0.2 else L

        pieces: list[np.ndarray] = [_axis_prism(f, Point(0, 0).buffer(r_core, HOLE_SIDES // 4), -OUT_MM, cyl_top)]
        shapes: list[dict] = [_ring_shape(f, 0.0, r_core, -OUT_MM, cyl_top, True)]
        if tip_c >= 0.2:
            pieces.append(_cone_mesh(f, r_core, max(r_core - tip_c, 0.5), cyl_top - 0.02, L))
            shapes.append(_cone_shape(f, r_core, max(r_core - tip_c, 0.5), cyl_top - 0.02, L, True))

        r_in = round(max(0.5, r_core - 0.15), 3)
        pieces.append(_helix_mesh(f, r_in, r_crest, P, z_start, z_end, crest_flat, base_half))
        shapes.append(_helix_shape(f, r_in, r_core, r_crest, P, z_start, z_end, crest_flat, base_half, True))

        if abs(float(axis @ up_v)) < 0.94:  # tilted > ~20° from upright
            warnings.append("This threaded stud is not upright: sideways or tilted threads print with stair-stepped flanks and bind — print the thread axis vertical")
        if float(axis @ up_v) < -0.7:
            warnings.append("This stud points downward into mid-air and needs support — put it on an upward face")

        turns = round((z_end - z_start) / P, 1)
        title = f"External thread (Ø{D:g} × {P:g} mm, {L:g} mm)"
        desc = (f"Adds a Ø{D:g} mm coarse 45°-flank threaded stud ({P:g} mm pitch, ~{turns:g} turns, {L:g} mm long, "
                f"major Ø{2 * r_crest:.2f} mm, {clr:g} mm mating clearance) that prints upright without support.")
        edit = _edit(
            edit_id, "hand_thread", title, desc, pieces, op="add", param=None,
            intent=_intent("thread", {
                "kind": "external", "diameter_mm": D, "pitch_mm": P, "length_mm": L,
                "clearance_mm": clr, "major_mm": round(2 * r_crest, 2), "minor_mm": round(2 * r_core, 2),
                "turns": turns,
            }, shapes),
        )
        edit.update(kind="external", diameter_mm=D, pitch_mm=P, length_mm=L, clearance_mm=clr,
                    major_mm=round(2 * r_crest, 2), minor_mm=round(2 * r_core, 2), turns=turns, warnings=warnings)
        return edit

    # Internal threaded hole (op="cut")
    axis = -n
    t_back = thickness_at(mesh, p, axis)
    if t_back < 1.8 * P + 0.4:
        raise ValueError(f"The wall is only {t_back:.1f} mm thick here: a {P:g} mm pitch internal thread needs at least {1.8 * P + 0.4:.1f} mm")
    through = t_back <= L + HOLE_FLOOR_MM + 1e-6
    cut_d = t_back + OUT_MM if through else L
    actual_d = round(t_back if through else L, 2)
    if actual_d < 1.8 * P - 1e-6:
        raise ValueError(f"Only {actual_d:.1f} mm of thread depth fits here: need at least {1.8 * P:.1f} mm for a {P:g} mm pitch")

    r_crest = round(D / 2.0 + clr / 4.0, 3)  # half diametral clearance on hole -> total mating clearance = clr
    r_core = round(r_crest - tooth_h, 3)
    if r_core < 2.0:
        raise ValueError("Pitch is too coarse for this diameter — choose a larger diameter or finer pitch")
    f = {"center": p, "axis": axis, "radius": r_crest}
    z_start = round(P * 0.5, 3)
    z_end = round(actual_d - P * 0.5, 3)
    cham = round(min(tooth_h + 0.2, actual_d * 0.2), 3)

    pieces = [_axis_prism(f, Point(0, 0).buffer(r_core, HOLE_SIDES // 4), -OUT_MM, cut_d)]
    shapes = [_ring_shape(f, 0.0, r_core, -OUT_MM, cut_d, False)]
    if cham >= 0.2:
        pieces.append(_cone_mesh(f, r_core + cham + OUT_MM, r_core, -OUT_MM, cham))
        shapes.append(_cone_shape(f, r_core + cham + OUT_MM, r_core, -OUT_MM, cham, False))

    r_in = round(max(0.5, r_core - 0.15), 3)
    pieces.append(_helix_mesh(f, r_in, r_crest, P, z_start, z_end, crest_flat, base_half))
    shapes.append(_helix_shape(f, r_in, r_core, r_crest, P, z_start, z_end, crest_flat, base_half, False))

    wall = _wall_round(mesh, f, actual_d / 2.0, r_crest)
    if wall is not None and wall <= 0.05:
        warnings.append("The threaded hole breaks out of the side here: move it further inward")
    elif wall is not None and wall < max(2.0, 4.0 * lw) - 1e-6:
        warnings.append(f"Only {max(wall, 0.0):.1f} mm of wall left outside the thread root: at least {max(2.0, 4.0 * lw):.1f} mm keeps it from splitting")
    if abs(float(axis @ up_v)) < 0.94:
        warnings.append("This threaded hole is not upright: sideways or tilted threads print with stair-stepped flanks and bind — print the thread axis vertical")

    turns = round((z_end - z_start) / P, 1)
    depth_word = "through" if through else f"{actual_d:g} mm deep"
    title = f"Internal thread (Ø{D:g} × {P:g} mm, {depth_word})"
    desc = (f"Cuts a Ø{D:g} mm coarse 45°-flank internal thread ({P:g} mm pitch, ~{turns:g} turns, {depth_word}, "
            f"root Ø{2 * r_crest:.2f} mm, {clr:g} mm mating clearance) with a mouth lead-in chamfer.")
    edit = _edit(
        edit_id, "hand_thread", title, desc, pieces, op="cut", param=None,
        intent=_intent("thread", {
            "kind": "internal", "diameter_mm": D, "pitch_mm": P, "length_mm": actual_d,
            "clearance_mm": clr, "major_mm": round(2 * r_crest, 2), "minor_mm": round(2 * r_core, 2),
            "turns": turns,
        }, shapes),
    )
    edit.update(kind="internal", diameter_mm=D, pitch_mm=P, length_mm=actual_d, depth_mm=actual_d,
                clearance_mm=clr, major_mm=round(2 * r_crest, 2), minor_mm=round(2 * r_core, 2),
                turns=turns, through=through, warnings=warnings)
    if wall is not None:
        edit["wall_left_mm"] = round(max(0.0, float(wall)), 2)
    return edit


# ---------------------------------------------------------------- T-716 diamond knurling & vertical grip flutes

KNURL_PATTERNS = ("diamond", "flutes")
KNURL_PITCH_RANGE = (1.5, 8.0)  # circumferential tooth pitch (mm; research/tools_round3.md §C.18, unverified)
KNURL_DEPTH_RANGE = (0.3, 1.8)  # groove depth (mm; ≥ 0.6 mm recommended for crisp FDM grip, research/tools_round3.md §C.18)
KNURL_MARGIN_RANGE = (0.0, 5.0)
KNURL_MIN_DIAMETER_MM = 6.0


def _pick_outer_cylinder(mesh: Mesh, features: list[dict], point, up_v: np.ndarray) -> dict | None:
    """Find the outer cylindrical face clicked at ``point``: first from detected ``boss`` features, then via
    horizontal cross-section circle fitting (so coarse faceted STLs whose strips split across regions still work)."""
    from .slicer import section

    p = np.asarray(point, float)
    best = None
    best_dist = 1.5
    for f in features or ():
        if f.get("type") != "boss" or float(f.get("coverage", 1.0)) < 0.6:
            continue
        c = np.asarray(f["center"], float)
        ax = np.asarray(f["axis"], float)
        ax /= max(float(np.linalg.norm(ax)), 1e-12)
        rel = p - c
        s = float(rel @ ax)
        half_l = float(f["length"]) / 2.0
        if abs(s) > half_l + 1.5:
            continue
        r_perp = float(np.linalg.norm(rel - s * ax))
        d_rad = abs(r_perp - float(f["radius"]))
        if d_rad < best_dist:
            best_dist = d_rad
            best = {
                "center": c, "axis": ax, "radius": float(f["radius"]),
                "diameter": float(f["diameter"]), "length": float(f["length"]),
                "region": f.get("region"),
            }
    if best is not None:
        return best

    # Fallback: slice in print frame around the click and test whether the clicked outer loop is circular.
    fr = PrintFrame(mesh, up_v)
    pp = fr.to_print(p)
    geom = section(fr.mesh.triangles, float(pp[2]))
    pt2 = Point(float(pp[0]), float(pp[1]))
    poly = None
    for g in getattr(geom, "geoms", [geom]):
        if isinstance(g, Polygon) and not g.is_empty and g.exterior.distance(pt2) <= 1.2:
            poly = g
            break
    if poly is None or poly.length <= 1e-6:
        return None
    circ = float(4.0 * np.pi * poly.area / (poly.length ** 2))
    if circ < 0.85:
        return None
    coords = np.asarray(poly.exterior.coords)[:-1, :2]
    A = np.column_stack([coords, np.ones(len(coords))])
    sol, *_ = np.linalg.lstsq(A, -(coords ** 2).sum(axis=1), rcond=None)
    cx, cy = float(-sol[0] / 2.0), float(-sol[1] / 2.0)
    R = float(np.sqrt(max(cx * cx + cy * cy - float(sol[2]), 0.0)))
    if R < 2.0:
        return None
    resid = np.abs(np.linalg.norm(coords - [cx, cy], axis=1) - R)
    if float(resid.max()) > 0.08 * R + 0.15:
        return None

    # Scan up & down in print-Z to find the full constant-radius cylindrical band.
    zs = fr.mesh.triangles[:, :, 2]
    z_min, z_max = float(zs.min()), float(zs.max())
    z0 = float(pp[2])

    def _matches(z_q: float) -> bool:
        if z_q <= z_min + 0.05 or z_q >= z_max - 0.05:
            return False
        gq = section(fr.mesh.triangles, z_q)
        c_pt = Point(cx, cy)
        for gp in getattr(gq, "geoms", [gq]):
            if isinstance(gp, Polygon) and not gp.is_empty and gp.contains(c_pt):
                pts_q = np.asarray(gp.exterior.coords)[:-1, :2]
                rs = np.linalg.norm(pts_q - [cx, cy], axis=1)
                return abs(float(rs.mean()) - R) < 0.25 and float(np.abs(rs - R).max()) < 0.1 * R + 0.2
        return False

    step = 0.5
    z_lo = z0
    while z_lo - step > z_min and _matches(z_lo - step):
        z_lo -= step
    if z_lo - z_min <= step + 0.15 and _matches(z_min + 0.1):
        z_lo = z_min
    z_hi = z0
    while z_hi + step < z_max and _matches(z_hi + step):
        z_hi += step
    if z_max - z_hi <= step + 0.15 and _matches(z_max - 0.1):
        z_hi = z_max

    length = z_hi - z_lo
    if length < 2.0:
        return None
    center_part = fr.to_part(np.array([cx, cy, 0.5 * (z_lo + z_hi)]))
    axis_part = fr.dir_to_part(np.array([0.0, 0.0, 1.0]))
    axis_part /= max(float(np.linalg.norm(axis_part)), 1e-12)
    return {
        "center": center_part, "axis": axis_part, "radius": R,
        "diameter": 2.0 * R, "length": float(length), "region": None,
    }


def _diamond_knurl_collar_mesh(f: dict, R: float, depth: float, n_teeth: int, s_lo: float, s_hi: float) -> np.ndarray:
    """Strictly watertight hollow cutting collar whose inner wall carries a 45° crossed diamond-knurl lattice
    fading smoothly into ``R + 0.02`` at ``s_lo`` and ``s_hi`` (so every diamond pyramid and lead-in/lead-out slope
    stays ≤ 45° and prints without support)."""
    from .features import _frame

    c, u, s_vec, axis = _frame(f)
    n_t = 2 * n_teeth
    pitch_eff = 2.0 * np.pi * R / n_teeth
    band_h = s_hi - s_lo
    n_z = max(2, int(round(band_h / (pitch_eff / 2.0))))
    zs = np.linspace(s_lo, s_hi, n_z + 1)
    thetas = np.linspace(0.0, 2.0 * np.pi, n_t, endpoint=False)
    rad = np.cos(thetas)[:, None] * u + np.sin(thetas)[:, None] * s_vec  # (n_t, 3)

    r_peak = R + 0.02
    r_valley = R - depth
    r_out = R + OUT_MM

    # Inner modulated rings: (n_z + 1, n_t, 3)
    in_rings = np.empty((n_z + 1, n_t, 3), float)
    for j in range(n_z + 1):
        if j == 0 or j == n_z:
            radii = np.full(n_t, r_peak)
        else:
            idx = np.arange(n_t)
            radii = np.where((idx + j) % 2 == 0, r_valley, r_peak)
        in_rings[j] = c + axis * zs[j] + rad * radii[:, None]

    out_bot = c + axis * s_lo + rad * r_out
    out_top = c + axis * s_hi + rad * r_out

    tris = []
    # 1. Inner modulated wall (normal pointing inward toward axis = outward from cutting collar)
    for j in range(n_z):
        row0, row1 = in_rings[j], in_rings[j + 1]
        for i in range(n_t):
            inext = (i + 1) % n_t
            p00, p10 = row0[i], row0[inext]
            p01, p11 = row1[i], row1[inext]
            # Split along the valley-to-valley diagonal so +45°/-45° grooves stay sharp continuous V-trenches.
            if (i + j) % 2 == 0:
                tris.append([p00, p01, p11])
                tris.append([p00, p11, p10])
            else:
                tris.append([p00, p01, p10])
                tris.append([p10, p01, p11])

    # 2. Outer smooth cylinder wall + bottom & top annular caps
    for i in range(n_t):
        inext = (i + 1) % n_t
        ob0, ob1 = out_bot[i], out_bot[inext]
        ot0, ot1 = out_top[i], out_top[inext]
        ib0, ib1 = in_rings[0, i], in_rings[0, inext]
        it0, it1 = in_rings[n_z, i], in_rings[n_z, inext]
        # Outer wall (+r)
        tris.append([ob0, ob1, ot1])
        tris.append([ob0, ot1, ot0])
        # Bottom cap (-axis)
        tris.append([ib0, ib1, ob1])
        tris.append([ib0, ob1, ob0])
        # Top cap (+axis)
        tris.append([ot0, ot1, it1])
        tris.append([ot0, it1, it0])

    t = np.asarray(tris, float)
    return t if Mesh(t).volume() > 0 else t[:, ::-1]


def knurl_edit(
    mesh: Mesh,
    features: list[dict],
    point,
    up,
    pattern: str = "diamond",
    pitch: float = 2.5,
    depth: float = 0.7,
    margin: float | None = None,
    profile=None,
    edit_id: str = "hand-knurl",
) -> dict:
    """Grip texture around a clicked upright cylindrical face (T-716: knobs, caps, handles):
    - ``pattern="diamond"``: 45° crossed V-groove diamond knurling that prints completely without support on upright
      cylinders (caps depth at ≤ 45° overhang automatically). Mesh-only (exports cleanly as STL/3MF; too many small
      diamond facets for exact STEP — clearly stated to the user).
    - ``pattern="flutes"``: vertical V-groove grip flutes along the cylinder axis, printable without support AND
      exact in STEP (single hollow star-polygon prism)."""
    from shapely.geometry.polygon import orient as poly_orient

    from .features import _edit, _frame, _intent, _polygon_prism
    from .handedits import letter_pieces
    from .profile import Profile

    if pattern not in KNURL_PATTERNS:
        raise ValueError(f"pattern must be one of {KNURL_PATTERNS}")
    pitch = round(float(np.clip(pitch, *KNURL_PITCH_RANGE)), 2)
    req_depth = round(float(np.clip(depth, *KNURL_DEPTH_RANGE)), 2)
    prof = profile if profile is not None else Profile.from_dict(None)
    lw = float(prof.line_width)
    up_v = np.asarray(up, float)
    up_v = up_v / max(float(np.linalg.norm(up_v)), 1e-12)

    cyl = _pick_outer_cylinder(mesh, features, point, up_v)
    if cyl is None:
        raise ValueError("Click on the curved outer side of an upright round knob or cylinder")

    ax = np.asarray(cyl["axis"], float)
    ax /= max(float(np.linalg.norm(ax)), 1e-12)
    if float(ax @ up_v) < 0.0:
        ax = -ax
    if abs(float(ax @ up_v)) < 0.94:
        raise ValueError(
            "Knurling only prints cleanly on an upright cylinder: on a sideways cylinder the grooves overhang and smear "
            "together. Turn the knob upright first."
        )
    D = round(float(cyl["diameter"]), 2)
    R = float(cyl["radius"])
    L = float(cyl["length"])
    if D < KNURL_MIN_DIAMETER_MM - 1e-6:
        raise ValueError(f"This cylinder is only Ø{D:g} mm: knurling needs at least Ø{KNURL_MIN_DIAMETER_MM:g} mm to stay crisp")
    if L < 3.0 - 1e-6:
        raise ValueError(f"This cylindrical face is only {L:.1f} mm tall: need at least 3 mm height for a grip band")

    n_teeth = max(8, min(64, int(round(2.0 * np.pi * R / pitch))))
    pitch_eff = round(2.0 * np.pi * R / n_teeth, 2)

    warnings: list[str] = []
    eff_depth = req_depth
    if pattern == "diamond":
        max_45_depth = round(0.48 * pitch_eff, 2)
        if eff_depth > max_45_depth:
            eff_depth = max(0.3, max_45_depth)
            warnings.append(f"Capped diamond depth to {eff_depth:g} mm so every diamond face stays within 45° and prints without support")
    if eff_depth < 1.5 * lw - 1e-6:
        warnings.append(f"Groove depth {eff_depth:.2f} mm is shallower than 1.5 nozzle lines ({1.5 * lw:.2f} mm): it may feel faint")
    if eff_depth > R * 0.25:
        eff_depth = round(R * 0.25, 2)

    default_margin = 0.8 if pattern == "diamond" else 0.0
    m_val = default_margin if margin in (None, "") else float(np.clip(margin, *KNURL_MARGIN_RANGE))
    m_eff = min(m_val, max(0.0, (L - 2.0) / 2.0))
    s_lo = -L / 2.0 + m_eff
    s_hi = L / 2.0 - m_eff
    if pattern == "flutes" and m_eff <= 0.05:
        s_lo -= OUT_MM
        s_hi += OUT_MM
    band_h = round(min(L, s_hi - s_lo), 2)
    f = {"center": np.asarray(cyl["center"], float), "axis": ax, "radius": R}

    if pattern == "diamond":
        collar = _diamond_knurl_collar_mesh(f, R, eff_depth, n_teeth, s_lo, s_hi)
        pieces = [collar]
        warnings.append("Diamond knurling is mesh-only (exports cleanly as STL/3MF, skipped in exact STEP because of the many small facets — pick Vertical flutes for exact STEP)")
        title = f"Diamond knurling (Ø{D:g} mm, {n_teeth} teeth)"
        desc = (f"Cuts a support-free 45° diamond knurl around the Ø{D:g} mm cylinder ({n_teeth} teeth, "
                f"{pitch_eff:g} mm pitch, {eff_depth:g} mm deep over {band_h:g} mm height). Exports cleanly as STL/3MF (mesh-only).")
        edit = _edit(edit_id, "hand_knurl", title, desc, pieces, op="cut", param=None, intent=None)
        edit.update(
            pattern="diamond", diameter_mm=D, teeth=n_teeth, pitch_mm=pitch_eff, depth_mm=eff_depth,
            band_mm=band_h, mesh_only=True, warnings=warnings,
        )
        return edit

    # Vertical flutes (op="cut", single hollow star-polygon prism -> 100% exact in STEP!)
    c, u, s_vec, axis = _frame(f)
    to_part = lambda pts: c + pts[..., :1] * u + pts[..., 1:2] * s_vec + pts[..., 2:3] * axis
    n_t = 2 * n_teeth
    thetas = np.linspace(0.0, 2.0 * np.pi, n_t, endpoint=False)
    r_out = R + OUT_MM
    r_inner = np.where(np.arange(n_t) % 2 == 0, R - eff_depth, R + 0.02)
    outer_ring = np.column_stack([r_out * np.cos(thetas), r_out * np.sin(thetas)])
    inner_ring = np.column_stack([r_inner * np.cos(thetas), r_inner * np.sin(thetas)])
    collar_poly = poly_orient(Polygon(outer_ring, [inner_ring]), 1.0)
    pieces = [to_part(q.reshape(-1, 3)).reshape(-1, 3, 3) for q in letter_pieces(collar_poly, s_lo, s_hi)]
    shapes = [_polygon_prism(collar_poly, to_part, s_lo, s_hi, add=False)]

    title = f"Vertical grip flutes (Ø{D:g} mm, {n_teeth} ribs)"
    desc = (f"Cuts {n_teeth} vertical V-flutes around the Ø{D:g} mm cylinder ({pitch_eff:g} mm pitch, "
            f"{eff_depth:g} mm deep over {band_h:g} mm height), support-free and exact in STEP.")
    edit = _edit(
        edit_id, "hand_knurl", title, desc, pieces, op="cut", param=None,
        intent=_intent("knurl", {
            "pattern": "flutes", "diameter_mm": D, "teeth": n_teeth,
            "pitch_mm": pitch_eff, "depth_mm": eff_depth, "band_mm": band_h,
        }, shapes, regions=[cyl["region"]] if cyl.get("region") is not None else None),
    )
    edit.update(
        pattern="flutes", diameter_mm=D, teeth=n_teeth, pitch_mm=pitch_eff, depth_mm=eff_depth,
        band_mm=band_h, mesh_only=False, warnings=warnings,
    )
    return edit
