"""Design edits that add material: 45° chamfers under ledges, sacrificial bridge layers over
holes that start in mid-air, and thicker walls.

All functions take the part in print orientation (lowest point at z = 0) and return
closed triangle meshes in print coordinates; features.py moves them back into part
coordinates. Each edit is a list of closed *pieces* (prisms) that may overlap: the
app unions them one by one, so no piece has to be merged with another here.
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon

from .checks import QUAD, Tracker, _bridge_span, _opening, _safe_diff, _safe_overlay, _strip_width
from .mesh import Mesh
from .profile import Profile, load_data
from .slicer import parts, section, slice_mesh

CEILING_NZ = -0.985  # down-facing faces within ~10° of flat
OVERLAP = 0.2  # mm an added piece reaches into the part, so the union joins them
SLAB_OVERLAP = 0.02  # mm each slab of a thickened wall reaches into the next (far below a layer)
MAX_SACRIFICIAL_D = 25.0  # bigger openings aren't holes for screws or pins


# ---------------------------------------------------------------- geometry helpers


def extrude(poly: Polygon, z0: float, z1: float) -> np.ndarray | None:
    """Closed prism of a 2D polygon (holes allowed) between two heights, outward wound.
    None when the polygon can't be triangulated cleanly."""
    poly = shapely.geometry.polygon.orient(poly, 1.0)  # exterior CCW, holes CW
    caps = _triangulate(poly)
    if caps is None:
        return None
    bot = np.concatenate([caps[:, ::-1], np.full((len(caps), 3, 1), z0)], axis=2)
    top = np.concatenate([caps, np.full((len(caps), 3, 1), z1)], axis=2)
    walls = []
    for ring in [poly.exterior, *poly.interiors]:
        c = np.asarray(ring.coords)[:, :2]
        a, b = c[:-1], c[1:]
        a0, b0 = np.column_stack([a, np.full(len(a), z0)]), np.column_stack([b, np.full(len(b), z0)])
        a1, b1 = np.column_stack([a, np.full(len(a), z1)]), np.column_stack([b, np.full(len(b), z1)])
        walls += [np.stack([a0, b0, b1], axis=1), np.stack([a0, b1, a1], axis=1)]
    return np.concatenate([bot, top, *walls])


def _triangulate(poly: Polygon) -> np.ndarray | None:
    """CCW triangles (k, 3, 2) covering the polygon, using only its ring vertices.

    Delaunay of the vertices, keeping triangles inside the polygon. That only covers the
    polygon exactly when every outline edge is a Delaunay edge; the area check catches the
    rest (constrained triangulation needs shapely ≥ 2.1, which Pyodide doesn't ship)."""
    coords = shapely.get_coordinates(poly)
    if len(coords) < 4:
        return None
    tris = shapely.get_parts(shapely.delaunay_triangles(MultiPoint(coords)))
    if len(tris) == 0:
        return None
    shapely.prepare(poly)
    tris = tris[shapely.contains_properly(poly, shapely.centroid(tris))]
    if abs(shapely.area(tris).sum() - poly.area) > 1e-6 * poly.area + 1e-6:
        return None
    t = shapely.get_coordinates(tris).reshape(-1, 4, 2)[:, :3]
    cross = (t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1]) - (t[:, 1, 1] - t[:, 0, 1]) * (t[:, 2, 0] - t[:, 0, 0])
    return np.where((cross < 0)[:, None, None], t[:, ::-1], t)


def sweep(profile: list[np.ndarray], start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """Closed prism: convex 3D ``profile`` (given at ``start``) swept to ``end``. Outward wound."""
    bot = [q for q in profile]
    top = [q + (end - start) for q in profile]
    n = len(profile)
    tris = []
    for i in range(1, n - 1):
        tris.append([bot[0], bot[i + 1], bot[i]])
        tris.append([top[0], top[i], top[i + 1]])
    for i in range(n):
        j = (i + 1) % n
        tris += [[bot[i], bot[j], top[j]], [bot[i], top[j], top[i]]]
    t = np.array(tris)
    return t if Mesh(t).volume() > 0 else t[:, ::-1]


def ceilings(mesh: Mesh, min_z: float) -> list[tuple[float, Polygon]]:
    """Flat down-facing faces above ``min_z``, merged per height: (z, outline in XY)."""
    n, a = mesh.normals_and_areas()
    t = mesh.triangles
    z = t[..., 2].mean(axis=1)
    sel = (n[:, 2] < CEILING_NZ) & (a > 1e-6) & (z > min_z)
    if not sel.any():
        return []
    t, z = t[sel], z[sel]
    level = np.round(z / 0.05).astype(int)
    out = []
    for lv in np.unique(level):
        pick = level == lv
        flat = shapely.union_all(shapely.polygons(t[pick][..., :2]))
        flat = flat.simplify(0.01)
        if not flat.is_valid:
            flat = shapely.union_all(parts(shapely.make_valid(flat)))
        out += [(float(z[pick].mean()), p) for p in parts(flat, 1.0)]
    return out


def _below(mesh: Mesh, z: float):
    """Cross-section just under height z."""
    t = mesh.triangles
    zmin, zmax = t[..., 2].min(axis=1), t[..., 2].max(axis=1)
    return section(t[(zmin < z) & (zmax > z)], z)


# ---------------------------------------------------------------- T-040 chamfers under ledges


def ledge_chamfers(mesh: Mesh, profile: Profile, max_width: float, *, ceiling_list: list | None = None) -> list[dict]:
    """A flat ledge sticking out from a wall needs support. Filling the corner under it at 45°
    (a gusset as wide as the ledge) makes the whole underside print without support.
    Each wedge is clipped to the outline of the layers it joins and the part's Z span, so
    adding it never grows the part's outer bounding box."""
    lw, lh = profile.line_width, profile.layer_height
    max_bridge = profile.material["max_bridge_mm"]
    z_lo = float(mesh.triangles[..., 2].min())
    z_hi = float(mesh.triangles[..., 2].max())
    out = []
    for zc, ceiling in (ceilings(mesh, 2 * lh) if ceiling_list is None else ceiling_list):
        below = _below(mesh, zc - 0.05)
        if below.is_empty:
            continue
        anchor = below.buffer(0.1, quad_segs=QUAD)
        span, anchors = _bridge_span(ceiling, below.buffer(lw, quad_segs=QUAD))
        if anchors >= 2 and span <= max_bridge:
            continue  # a bridge the material spans fine
        if ceiling.exterior.intersection(anchor).length > 0.9 * ceiling.exterior.length:
            continue  # roof of a pocket or counterbore: walls all around, filling it changes the pocket
        above = _below(mesh, zc + 0.05)
        outline = below
        for g in (above, ceiling):
            if not g.is_empty:
                outline = _safe_overlay(shapely.union, outline, g)
        wedges, widths = [], []
        for line in _lines(ceiling.boundary.intersection(anchor)):
            for prism, w in _line_wedges(line, ceiling, zc, max_width, outline, z_lo, z_hi):
                wedges.append(prism)
                widths.append(w)
        if wedges:
            out.append({"z": zc, "pieces": wedges, "width": max(widths), "bbox": ceiling.bounds})
    return out


def _lines(geom) -> list[np.ndarray]:
    """Coordinates of the merged, simplified lines in a (multi)line geometry."""
    if geom.is_empty:
        return []
    lines = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type in ("LineString", "LinearRing")]
    if not lines:
        return []
    merged = shapely.line_merge(shapely.multilinestrings(lines)) if len(lines) > 1 else lines[0]
    return [np.asarray(g.simplify(0.05).coords) for g in getattr(merged, "geoms", [merged]) if g.length > 0.5]


def _clipped_wedge(poly: Polygon, a: np.ndarray, n: np.ndarray, d: float, z_bot: float, z_top: float) -> np.ndarray | None:
    """Closed wedge prism over 2D footprint ``poly``: flat top at ``z_top`` and sloped bottom
    from ``z_bot`` (at offset -OVERLAP along ``n``) up to ``z_top`` (at offset ``d``)."""
    poly = shapely.geometry.polygon.orient(poly, 1.0)
    caps = _triangulate(poly)
    if caps is None:
        return None  # leave this stretch unfilled rather than add a broken piece

    def z_of(xy: np.ndarray) -> np.ndarray:
        v = np.clip((xy - a) @ n, -OVERLAP, d)
        z = z_bot + (v + OVERLAP) * (z_top - z_bot) / (d + OVERLAP)
        return np.where(z_top - z <= 1e-6, z_top, z)

    top = np.concatenate([caps, np.full((len(caps), 3, 1), z_top)], axis=2)
    bot_xy = caps[:, ::-1]
    bot = np.concatenate([bot_xy, z_of(bot_xy)[..., None]], axis=2)
    walls = []
    for ring in [poly.exterior, *poly.interiors]:
        c = np.asarray(ring.coords)[:, :2]
        zb = z_of(c)
        for i in range(len(c) - 1):
            p, q = c[i], c[i + 1]
            hp, hq = z_top - zb[i], z_top - zb[i + 1]
            if hp <= 1e-6 and hq <= 1e-6:
                continue
            pt, qt = np.array([p[0], p[1], z_top]), np.array([q[0], q[1], z_top])
            pb, qb = np.array([p[0], p[1], zb[i]]), np.array([q[0], q[1], zb[i + 1]])
            if hp <= 1e-6:
                walls.append([pt, qb, qt])
            elif hq <= 1e-6:
                walls.append([pb, qt, pt])
            else:
                walls += [[pb, qb, qt], [pb, qt, pt]]
    t = np.concatenate([bot, top, np.array(walls)]) if walls else np.concatenate([bot, top])
    vol = Mesh(t).volume()
    if abs(vol) < 1e-6:
        return None
    return t if vol > 0 else t[:, ::-1]


def _line_wedges(c: np.ndarray, ceiling: Polygon, zc: float, max_width: float,
                 outline=None, z_lo: float = 0.0, z_hi: float = np.inf):
    """Triangular prisms along each segment of the wall–ledge line ``c``, clipped to ``outline``
    in XY and ``[z_lo, z_hi]`` in Z."""
    closed = np.allclose(c[0], c[-1])
    segs = []
    for a, b in zip(c[:-1], c[1:]):
        L = float(np.linalg.norm(b - a))
        if L < 0.2:
            continue
        t = (b - a) / L
        n = np.array([-t[1], t[0]])
        mid = (a + b) / 2
        if not ceiling.contains(Point(mid + 0.3 * n)):
            n = -n
            if not ceiling.contains(Point(mid + 0.3 * n)):
                continue
        w = min(_reach(ceiling, a + (b - a) * f, n, max_width) for f in (0.1, 0.5, 0.9))
        d = min(w * 0.98, zc - z_lo - 0.05)
        if w > max_width or d < 0.5:
            segs.append(None)
            continue
        segs.append((a, b, t, n, d))
    out = []
    for i, s in enumerate(segs):
        if s is None:
            continue
        a, b, t, n, d = s
        # At a corner that turns away from the ledge, neighbouring wedges leave a gap: lengthen
        # both into it (by d·tan(half the turn)) so they overlap like a mitred corner.
        ext = []
        for j, sign in ((i - 1, -1), (i + 1, 1)):
            if not closed and not 0 <= j < len(segs):
                ext.append(0.0)
                continue
            o = segs[j % len(segs)]
            if o is None or (o[3] @ t) * sign <= 0:
                ext.append(0.0)
                continue
            turn = np.arccos(np.clip(o[2] @ t, -1, 1))
            ext.append(d * np.tan(min(turn, np.radians(120)) / 2))
        a2, b2 = a - t * ext[0], b + t * ext[1]
        z_top = min(zc + OVERLAP, z_hi)
        z_bot = max(z_lo, zc - d - OVERLAP)
        if z_top <= zc or z_top - z_bot < 0.2:
            continue
        rect = Polygon([a2 - n * OVERLAP, b2 - n * OVERLAP, b2 + n * d, a2 + n * d])
        if outline is None or outline.covers(rect):
            p3 = lambda p, z: np.array([p[0], p[1], z])
            prof = [p3(a2 - n * OVERLAP, z_top), p3(a2 + n * d, z_top), p3(a2 - n * OVERLAP, z_bot)]
            out.append((sweep(prof, p3(a2, 0), p3(b2, 0)), d))
        else:
            clipped = _safe_overlay(shapely.intersection, rect, outline)
            for poly in parts(clipped, 0.01):
                prism = _clipped_wedge(poly, a, n, d, z_bot, z_top)
                if prism is not None:
                    out.append((prism, d))
    return out


def _reach(poly: Polygon, p: np.ndarray, n: np.ndarray, limit: float) -> float:
    """How far the polygon extends from ``p`` in direction ``n`` (≥ limit + 1 when farther)."""
    ray = LineString([p, p + n * (limit + 1)]).intersection(poly)
    if ray.is_empty:
        return 0.0
    pieces = [g for g in getattr(ray, "geoms", [ray]) if g.geom_type == "LineString"]
    first = min(pieces, key=lambda g: g.distance(Point(p)), default=None)
    return float(first.length) if first is not None else 0.0


# ---------------------------------------------------------------- T-042 sacrificial layers


def sacrificial_layers(mesh: Mesh, profile: Profile, *, ceiling_list: list | None = None) -> list[dict]:
    """A hole that starts at a ceiling (counterbore printed head-down, a hole above a pocket)
    leaves the slicer a ring to bridge, which it can't anchor. One thin layer across the hole
    turns the ring into a plain bridge; the hole is opened again with a drill or a pin."""
    lh = profile.layer_height
    out = []
    for zc, ceiling in (ceilings(mesh, 2 * lh) if ceiling_list is None else ceiling_list):
        if not ceiling.interiors:
            continue
        above, below = _below(mesh, zc + 0.05), _below(mesh, zc - 0.05)
        for ring in ceiling.interiors:
            hole = Polygon(ring)
            d = 2 * np.sqrt(hole.area / np.pi)
            if d > MAX_SACRIFICIAL_D or d < 1.0:
                continue
            probe = hole.representative_point()
            if above.contains(probe) or below.contains(probe):
                continue  # solid continues there (a post under the ledge), not a hole
            disc = extrude(hole.buffer(OVERLAP, quad_segs=4), zc, zc + lh)
            if disc is not None:
                out.append({"z": zc, "diameter": d, "pieces": [disc], "bbox": hole.bounds})
    return out


# ---------------------------------------------------------------- T-336 side slots for magnets


def magnet_slots(mesh: Mesh, profile: Profile) -> list[dict]:
    """For each closed pocket (checks.insert_pockets): a slot as wide and tall as the pocket out to the nearest
    side of the part, so the magnet (or nut) slides in after printing instead of at a pause, and two small
    bumps on the slot's walls just outside the pocket that it clicks past and that keep it in
    (``magnet_slots`` in thresholds.yaml). Each: {"pieces" (bumps first, then the slot), "ops", "bumps",
    "direction", "length_mm", "pocket"}. None where the nearest side is too far."""
    from .checks import insert_pockets

    S = load_data("thresholds")["magnet_slots"]
    out = []
    for p in insert_pockets(mesh, profile):
        lo, hi = np.array(p["lo"]), np.array(p["hi"])
        centre = (lo[:2] + hi[:2]) / 2
        half = (hi[:2] - lo[:2]) / 2
        cut = section(mesh.triangles, float((lo[2] + hi[2]) / 2))
        outline = shapely.union_all([Polygon(g.exterior) for g in getattr(cut, "geoms", [cut]) if g.geom_type == "Polygon"])
        best = None
        for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            d = np.array(d, float)
            k = 0 if d[0] else 1  # axis the slot runs along
            ray = LineString([centre, centre + d * 1000])
            hits = ray.intersection(outline.boundary)
            pts = [np.array(g.coords[0]) for g in getattr(hits, "geoms", [hits]) if not g.is_empty]
            if not pts:
                continue
            reach = min(float((q - centre) @ d) for q in pts)  # the first way out
            length = reach - half[k]
            if length > 0 and (best is None or length < best[1]):
                best = (d, length, reach, k)
        if best is None or best[1] > S["max_length_mm"]:
            continue
        d, length, reach, k = best
        side = np.array([-d[1], d[0]])
        w = half[1 - k]  # half the slot's width: the pocket's, across the slot
        slot = Polygon([centre - side * w, centre + d * (reach + 1.0) - side * w,
                        centre + d * (reach + 1.0) + side * w, centre + side * w])
        at = centre + d * (half[k] + min(S["bump_from_pocket_mm"], length / 2))
        r = S["bump_radius_mm"]
        bumps = [Point(at + s * side * (w + r - S["lip_mm"])).buffer(r, quad_segs=8) for s in (-1, 1)]
        pocket_pieces = [extrude(b, lo[2], hi[2]) for b in bumps]
        hollow = slot.difference(shapely.union_all(bumps))
        cuts = [extrude(g, lo[2], hi[2]) for g in getattr(hollow, "geoms", [hollow])]
        pieces = [x for x in pocket_pieces + cuts if x is not None]
        if len(pieces) != len(pocket_pieces) + len(cuts):
            continue
        out.append({"pieces": pieces, "ops": ["add"] * len(bumps) + ["cut"] * len(cuts), "direction": d.tolist(),
                    "length_mm": round(float(length), 1), "pocket": p, "size": (hi - lo).tolist()})
    return out


# ---------------------------------------------------------------- T-041 thicker walls


def thicken_walls(mesh: Mesh, profile: Profile, lines: float, max_layers: int = 160,
                  *, layers: list | None = None, coarse: bool = False) -> list[dict]:
    """Walls thinner than ``lines`` printed lines grow to that width (both sides), staying clear
    of other material so no gap fuses shut."""
    T = load_data("thresholds")
    lw, lh = profile.line_width, profile.layer_height
    target = lines * lw
    fuse = T["gaps"]["fuse_below_mm"]
    min_height = T["features"]["single_wall_min_height_mm"]
    if layers is None:
        layers = slice_mesh(mesh, lh, min(max_layers, 80) if coarse else max_layers)
    elif coarse and len(layers) > 80:
        layers = layers[::2]
    tracker = Tracker(link=2 * lw)
    pieces: dict[int, list] = {}
    for idx, layer in enumerate(layers):
        g = layer.geom
        if g.is_empty:
            continue
        opened = _opening(g, target / 2)
        if opened.covers(g):
            continue
        thin = _safe_diff(g, opened)
        for piece in parts(thin, max(lw * 1.5, 0.5)):
            w = _strip_width(piece)
            if w >= target * 0.95:
                continue
            region = tracker.add("thin", piece, layer, min_width=w)
            pieces.setdefault(id(region), []).append((idx, piece, w))
    height = float(mesh.triangles[..., 2].max())
    verts = np.unique(mesh.triangles.reshape(-1, 3), axis=0)
    out = []
    for region in tracker.of("thin"):
        if region.z1 - region.z0 < min_height:
            continue
        stack = []
        for i, piece, w in pieces[id(region)]:
            g = layers[i].geom
            grown = piece.buffer((target - w) / 2 + 0.02, quad_segs=QUAD, join_style="mitre", mitre_limit=2.0)
            other = _safe_diff(g, piece.buffer(0.05, quad_segs=QUAD))
            if not other.is_empty:
                grown = _safe_diff(grown, other.buffer(fuse + lw / 2, quad_segs=QUAD))
            stack.append((i, grown))
        slabs, prisms = _slabs(stack, layers, region, verts, height)
        if slabs:
            out.append({"z0": region.z0, "z1": region.z1, "width": region.metrics["min_width"], "target": target,
                        "pieces": slabs, "prisms": prisms, "bbox": region.bounds})
    return out


def thicken_wall_at(mesh: Mesh, point_pr: np.ndarray, normal_pr: np.ndarray, profile: Profile, target_mm: float,
                    side: str = "both", wall_mm: float | None = None, max_layers: int = 160) -> dict | None:
    """Hand-placed local version of ``thicken_walls`` (T-709): finds the thin vertical wall containing ``point_pr``
    (print frame) using the same opening/tracker detection as ``thicken_walls``, grows only that wall to
    ``target_mm`` (on ``"both"`` sides or ``"this"`` clicked face only along ``normal_pr``), keeps
    ``gaps.fuse_below_mm + lw / 2`` clear of other nearby walls so gaps never fuse shut, and extrudes exact
    prisms via ``_slabs``. Returns None when no thin upright wall sits at ``point_pr``."""
    T = load_data("thresholds")
    lw, lh = profile.line_width, profile.layer_height
    fuse = T["gaps"]["fuse_below_mm"]
    layers = slice_mesh(mesh, lh, max_layers)
    n2 = np.asarray(normal_pr[:2], float)
    n2_len = float(np.linalg.norm(n2))
    n2 = n2 / n2_len if n2_len > 0.1 else None
    t2 = np.array([-n2[1], n2[0]]) if n2 is not None else None
    p2 = np.asarray(point_pr[:2], float)
    big = float(np.linalg.norm(mesh.bounds()[1] - mesh.bounds()[0])) * 2.0 + 10.0

    tracker = Tracker(link=2 * lw)
    pieces: dict[int, list] = {}
    for idx, layer in enumerate(layers):
        g = layer.geom
        if g.is_empty:
            continue
        opened = _opening(g, target_mm / 2.0)
        if opened.covers(g):
            continue
        thin = _safe_diff(g, opened)
        for piece in parts(thin, max(lw * 1.5, 0.5)):
            w = _strip_width(piece)
            if w >= target_mm * 0.98:
                continue
            if side == "this" and n2 is not None and t2 is not None:
                # Isolate the clicked wall strip before tracking so cutouts on other walls don't split its height.
                band_d = (float(wall_mm) + 0.05) if wall_mm is not None else (w + 0.15)
                band = Polygon([
                    p2 - t2 * big + n2 * 0.25, p2 + t2 * big + n2 * 0.25,
                    p2 + t2 * big - n2 * band_d, p2 - t2 * big - n2 * band_d,
                ])
                local = _safe_overlay(shapely.intersection, piece, band)
                for lp in parts(local, 0.1):
                    w_lp = float(wall_mm) if wall_mm is not None else _strip_width(lp)
                    if w_lp >= target_mm * 0.98:
                        continue
                    region = tracker.add("thin", lp, layer, min_width=w_lp)
                    pieces.setdefault(id(region), []).append((idx, lp, piece, w_lp))
            else:
                region = tracker.add("thin", piece, layer, min_width=w)
                pieces.setdefault(id(region), []).append((idx, piece, piece, w))

    pt2 = Point(float(point_pr[0]), float(point_pr[1]))
    pz = float(point_pr[2])
    reach = max(1.5, target_mm)
    best = None
    best_d = reach
    for region in tracker.of("thin"):
        if region.z1 - region.z0 < lh * 0.5:
            continue
        if pz < region.z0 - lh - 0.5 or pz > region.z1 + lh + 0.5:
            continue
        reg_items = pieces[id(region)]
        near_i = min(reg_items, key=lambda item: abs(layers[item[0]].z - pz))
        d = float(near_i[1].distance(pt2))
        if d < best_d:
            best, best_d = region, d
    if best is None:
        return None

    stack = []
    clipped = False
    for i, local_piece, full_piece, w in pieces[id(best)]:
        g = layers[i].geom
        other = _safe_diff(g, full_piece.buffer(0.05, quad_segs=QUAD))
        if side == "this" and n2 is not None:
            delta = max(target_mm - w, 0.0) + 0.02
            steps = max(2, int(np.ceil(delta / max(w * 0.5, 0.2))) + 1)
            shifted = [shapely.transform(local_piece, lambda xy, d=s: xy + n2 * d) for s in np.linspace(0.0, delta, steps)]
            grown = shapely.union_all(shifted)
        else:
            grown = local_piece.buffer((target_mm - w) / 2.0 + 0.02, quad_segs=QUAD, join_style="mitre", mitre_limit=2.0)
        if not other.is_empty:
            before_a = grown.area
            grown = _safe_diff(grown, other.buffer(fuse + lw / 2.0, quad_segs=QUAD))
            if grown.area < before_a - 0.2:
                clipped = True
        if not grown.is_empty:
            stack.append((i, grown))

    if not stack:
        return None
    height = float(mesh.triangles[..., 2].max())
    verts = np.unique(mesh.triangles.reshape(-1, 3), axis=0)
    slabs, prisms = _slabs(stack, layers, best, verts, height)
    if not slabs:
        return None
    return {"z0": best.z0, "z1": best.z1, "width": best.metrics["min_width"], "target": target_mm,
            "pieces": slabs, "prisms": prisms, "bbox": best.bounds, "clipped": clipped}


def _slabs(stack, layers, region, verts, height) -> tuple[list[np.ndarray], list[tuple]]:
    """Prisms for consecutive layers with the same grown outline. The first and last reach to the
    wall's real bottom and top (mesh vertices in its footprint), or one layer past it into the part.
    Also each as (polygon, z0, z1), for the exact edit (features.py, edit intents)."""
    groups: list[list] = []
    for i, g in stack:
        key = shapely.normalize(g.simplify(0.01))
        if groups and groups[-1][1] == i - 1 and key.equals_exact(groups[-1][2], 0.02):
            groups[-1][1] = i
        else:
            groups.append([i, i, key, g])
    first, last = stack[0][0], stack[-1][0]
    foot = shapely.union_all([g for _, g in stack]).buffer(0.1, quad_segs=QUAD)
    out, prisms = [], []
    for i0, i1, _, g in groups:
        z0 = (layers[i0 - 1].z + layers[i0].z) / 2 if i0 > 0 else 0.0
        z1 = (layers[i1].z + layers[i1 + 1].z) / 2 if i1 + 1 < len(layers) else height
        if i0 == first:
            z0 = _end_height(verts, foot, layers[i0 - 1].z if i0 > 0 else 0.0, layers[i0].z, low=True)
        if i1 == last:
            z1 = _end_height(verts, foot, layers[i1].z, layers[i1 + 1].z if i1 + 1 < len(layers) else height, low=False)
        else:
            z1 += SLAB_OVERLAP  # slabs that only touch, with slightly different outlines, leave broken edges in the union
        # Corners a few µm apart (from the buffer and difference above) sit right on the part's own
        # wall faces and leave zero-area triangles in the union: drop them.
        for poly in parts(g.simplify(0.02), 0.01):
            prism = extrude(poly, z0, z1)
            if prism is not None:
                out.append(prism)
                prisms.append((poly, z0, z1))
    return out, prisms


def _end_height(verts, foot, lo: float, hi: float, low: bool) -> float:
    """Where the wall really starts (low) or ends: the lowest/highest mesh vertex in its footprint
    between two slices. None found: the wall runs into solid there, so overlap it by a slice."""
    near = verts[(verts[:, 2] >= lo) & (verts[:, 2] <= hi)]
    if len(near):
        inside = near[shapely.contains_xy(foot, near[:, 0], near[:, 1])]
        if len(inside):
            return float(inside[:, 2].min() if low else inside[:, 2].max())
    return lo if low else hi
