"""Local 2D frame, outline and snap targets for a planar face clicked in Tools mode (T-685).

Given a click ``point`` on the part and build direction ``up``, finds the connected planar face under the click and
returns a right-handed frame ``(origin, u, v, normal)`` lying on the face plane, its simplified 2D outline (and any
interior rings), the face centre, straight-edge midpoints and the axes of existing holes on that face. Pure numpy /
shapely (no scipy) so the browser drags and snaps in JavaScript while each tool still receives one exact 3D ``point``.
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import Point, Polygon

from .mesh import Mesh

CLICK_TOL_MM = 0.5  # clicks this close to the part surface pick a face
PLANE_TOL_MM = 0.05  # triangles within this distance of the face plane belong to it
COPLANAR_COS = 0.998  # ~3.6°: triangles facing the same way as the clicked face
MIN_FACE_AREA_MM2 = 0.5  # smaller slivers aren't a usable flat face
MIN_FACE_SPAN_MM = 0.5
SIMPLIFY_MM = 0.005  # merges collinear mesh edges without flattening curves
MIN_EDGE_SNAP_MM = 1.5  # shortest straight edge given a midpoint snap target
EDGE_TURN_DEG = 12.0  # corner turn distinguishing a straight edge from a curved arc chord
HOLE_DEDUP_MM = 0.25


def _pick_face_seed(mesh: Mesh, p: np.ndarray, tol: float = CLICK_TOL_MM) -> tuple[np.ndarray, np.ndarray] | None:
    """Outward unit normal and a point on the clicked face, preferring the larger flat face when ``p`` sits on an edge."""
    from .strength import _distance_to_triangles

    t = mesh.triangles
    near = np.flatnonzero(np.all((p >= t.min(axis=1) - tol) & (p <= t.max(axis=1) + tol), axis=1))
    if not len(near):
        return None
    d = _distance_to_triangles(t[near], p)
    best = float(d.min())
    if best > tol:
        return None
    normals, areas = mesh.normals_and_areas()
    centroids = t.mean(axis=1)
    hits = near[d <= best + 1e-3]
    n0 = normals[hits[0]]
    if np.all(normals[hits] @ n0 > COPLANAR_COS):
        w = (normals[hits] * areas[hits, None]).sum(axis=0)
        length = float(np.linalg.norm(w))
        if length < 1e-9:
            return None
        return w / length, centroids[hits[0]]
    # Click landed on an edge between faces: pick the face whose coplanar patch has more area.
    best_area, best_n, best_c = -1.0, None, None
    for idx in hits:
        ni, ci = normals[idx], centroids[idx]
        mask = (normals @ ni > COPLANAR_COS) & (np.abs((centroids - ci) @ ni) < PLANE_TOL_MM)
        a = float(areas[mask].sum())
        if a > best_area:
            best_area, best_n, best_c = a, ni, ci
    if best_n is None:
        return None
    return best_n / float(np.linalg.norm(best_n)), best_c


def _clean_ring(ring, tol: float = SIMPLIFY_MM, ccw: bool = True) -> np.ndarray:
    """Open 2D ring (N, 2) with collinear mesh vertices (including at the start/end seam) removed."""
    pts = np.asarray(ring.coords, float)[:-1, :2]
    if len(pts) < 3:
        return pts
    # Drop collinear vertices in a closed loop, catching the seam vertex Shapely's simplify keeps fixed.
    keep = pts.tolist()
    changed = True
    while changed and len(keep) > 3:
        changed = False
        nxt = []
        m = len(keep)
        for i in range(m):
            a = np.asarray(keep[(i - 1) % m])
            b = np.asarray(keep[i])
            c = np.asarray(keep[(i + 1) % m])
            ac = c - a
            L = float(np.linalg.norm(ac))
            if L < 1e-9:
                changed = True
                continue
            ab = b - a
            perp = abs(ab[0] * ac[1] - ab[1] * ac[0]) / L
            along = float(ab @ ac) / (L * L)
            if perp < tol and -1e-6 <= along <= 1.0 + 1e-6:
                changed = True
                continue
            nxt.append(keep[i])
        if len(nxt) >= 3:
            keep = nxt
        else:
            break
    arr = np.asarray(keep, float)
    area2 = float(np.dot(arr[:, 0], np.roll(arr[:, 1], -1)) - np.dot(arr[:, 1], np.roll(arr[:, 0], -1)))
    if (ccw and area2 < 0) or (not ccw and area2 > 0):
        arr = arr[::-1]
    return arr


def _dominant_edge_rotation(ring: np.ndarray, width: float, height: float) -> tuple[float, float]:
    """2D unit vector (cx, cy) of the face's dominant straight edge, snapped to the 90° multiple closest to +u."""
    n = len(ring)
    if n < 3:
        return 1.0, 0.0
    nxt = np.roll(ring, -1, axis=0)
    diffs = nxt - ring
    lens = np.linalg.norm(diffs, axis=1)
    best_idx = int(np.argmax(lens))
    best_len = float(lens[best_idx])
    if best_len < max(MIN_EDGE_SNAP_MM, 0.2 * max(width, height)):
        return 1.0, 0.0
    dx, dy = float(diffs[best_idx, 0] / best_len), float(diffs[best_idx, 1] / best_len)
    cands = ((dx, dy), (-dx, -dy), (-dy, dx), (dy, -dx))
    cx, cy = max(cands, key=lambda v: v[0])
    if abs(cy) < 1e-4:
        return 1.0, 0.0
    return cx, cy


def _edge_midpoints(ring: np.ndarray) -> list[list[float]]:
    """Midpoints of straight exterior edges (ignoring tiny tessellated arc chords)."""
    n = len(ring)
    if n < 3:
        return []
    nxt = np.roll(ring, -1, axis=0)
    diffs = nxt - ring
    lens = np.linalg.norm(diffs, axis=1)
    perim = float(lens.sum())
    dirs = diffs / np.maximum(lens[:, None], 1e-12)
    cos_turn = np.cos(np.radians(EDGE_TURN_DEG))
    out = []
    for i in range(n):
        L = float(lens[i])
        if L < MIN_EDGE_SNAP_MM:
            continue
        turn_a = float(dirs[(i - 1) % n] @ dirs[i]) < cos_turn
        turn_b = float(dirs[i] @ dirs[(i + 1) % n]) < cos_turn
        if (turn_a and turn_b) or L >= 0.05 * perim:
            mid = (ring[i] + nxt[i]) / 2
            out.append([round(float(mid[0]), 4), round(float(mid[1]), 4)])
    return out


def _fit_ring_hole(ring: np.ndarray) -> tuple[float, float, float] | None:
    """Centre (cx, cy) and diameter of a circular (or regular-polygon) interior cutout, or None."""
    if len(ring) < 6:
        return None
    if len(ring) >= 8:
        # Algebraic Kåsa circle fit handles unevenly tessellated circles cleanly.
        A = np.column_stack([2.0 * ring[:, 0], 2.0 * ring[:, 1], np.ones(len(ring))])
        b = ring[:, 0] ** 2 + ring[:, 1] ** 2
        sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
        cx, cy = float(sol[0]), float(sol[1])
        r2 = cx * cx + cy * cy + float(sol[2])
        if r2 <= 0:
            return None
        r = float(np.sqrt(r2))
    else:
        c = Polygon(ring).centroid
        cx, cy = float(c.x), float(c.y)
        r = float(np.linalg.norm(ring - np.array([cx, cy]), axis=1).mean())
    if r < 0.3:
        return None
    dists = np.linalg.norm(ring - np.array([cx, cy]), axis=1)
    if float(np.max(np.abs(dists - r))) / r > 0.06:
        return None
    return cx, cy, 2.0 * r


def _rotate_2d(pts: np.ndarray, cx: float, cy: float) -> np.ndarray:
    """Rotate 2D points (..., 2) into the basis where (cx, cy) is +u."""
    return np.stack([pts[..., 0] * cx + pts[..., 1] * cy, -pts[..., 0] * cy + pts[..., 1] * cx], axis=-1)


def face_frame(mesh: Mesh, point, up, features: list[dict] | None = None) -> dict:
    """Local 2D coordinate frame, outline and snap targets for the planar face under ``point`` (part coordinates).

    Returns a JSON-friendly dict:
      - ``origin``, ``u``, ``v``, ``normal``: right-handed face frame in part coordinates (lists of 3 floats);
        any 2D point ``[pu, pv]`` maps back to 3D as ``origin + pu * u + pv * v``.
      - ``point``: clicked point in 2D face coordinates ``[pu, pv]`` (mm).
      - ``size``: ``[width, height]`` bounding extent of the face along ``u`` and ``v`` (mm).
      - ``outline``: simplified exterior polygon ring ``[[u, v], ...]`` (open CCW ring, mm).
      - ``holes``: interior cutout rings ``[[[u, v], ...], ...]`` (open rings, mm).
      - ``center``: face centre ``[cu, cv]`` (mm).
      - ``snaps``: snap targets ``[{kind: "center"|"midpoint"|"hole", point: [u, v], diameter?: float}, ...]``.

    Raises ValueError in plain language when ``point`` is not on a flat face of the part.
    """
    from .handedits import _face_frame
    from .slicer import parts

    p = np.asarray(point, float)
    seed = _pick_face_seed(mesh, p)
    if seed is None:
        raise ValueError("Click on a flat face of the part")
    n, p_ref = seed
    normals, areas = mesh.normals_and_areas()
    centroids = mesh.triangles.mean(axis=1)
    coplanar = (normals @ n > COPLANAR_COS) & (np.abs((centroids - p_ref) @ n) < PLANE_TOL_MM)
    if not coplanar.any():
        raise ValueError("Click on a flat face of the part")

    # Snap reference point onto the exact area-weighted plane of the face triangles.
    plane_d = float(((centroids[coplanar] @ n) * areas[coplanar]).sum() / areas[coplanar].sum())
    p0 = p + (plane_d - float(p @ n)) * n
    u0, v0 = _face_frame(n, up, 0.0)

    rel = mesh.triangles[coplanar] - p0
    pts2d = np.stack([rel @ u0, rel @ v0], axis=-1)
    polys = shapely.polygons(pts2d)
    valid = polys[shapely.area(polys) > 1e-9]
    if not len(valid):
        raise ValueError("Click on a flat face of the part")
    merged = shapely.union_all(shapely.make_valid(valid), grid_size=1e-4)
    pieces = parts(merged, 0.01)
    if not pieces:
        raise ValueError("Click on a flat face of the part")

    click_pt = Point(0.0, 0.0)
    containing = [g for g in pieces if g.covers(click_pt)]
    if containing:
        face = max(containing, key=lambda g: g.area)
    else:
        face = min(pieces, key=lambda g: g.distance(click_pt))
        if face.distance(click_pt) > CLICK_TOL_MM:
            raise ValueError("Click on a flat face of the part")
    if face.area < MIN_FACE_AREA_MM2:
        raise ValueError("Click on a flat face of the part")

    simp = face.simplify(SIMPLIFY_MM, preserve_topology=True)
    if isinstance(simp, Polygon) and not simp.is_empty and simp.area >= MIN_FACE_AREA_MM2:
        face = simp

    ext0 = _clean_ring(face.exterior, ccw=True)
    lo0, hi0 = ext0.min(axis=0), ext0.max(axis=0)
    cx, cy = _dominant_edge_rotation(ext0, float(hi0[0] - lo0[0]), float(hi0[1] - lo0[1]))
    u = cx * u0 + cy * v0
    v = -cy * u0 + cx * v0
    u /= float(np.linalg.norm(u))
    v = np.cross(n, u)
    v /= float(np.linalg.norm(v))

    ext = _rotate_2d(ext0, cx, cy)
    lo, hi = ext.min(axis=0), ext.max(axis=0)
    width, height = float(hi[0] - lo[0]), float(hi[1] - lo[1])
    if min(width, height) < MIN_FACE_SPAN_MM:
        raise ValueError("Click on a flat face of the part")

    origin = p0 + float(lo[0]) * u + float(lo[1]) * v
    ext_shifted = ext - lo
    pt_uv = -lo

    hole_rings = []
    for interior in face.interiors:
        hr = _clean_ring(interior, ccw=False)
        if len(hr) >= 3:
            hole_rings.append(_rotate_2d(hr, cx, cy) - lo)

    ext_poly = Polygon(ext_shifted)
    c = ext_poly.centroid
    if not ext_poly.covers(c):
        c = ext_poly.representative_point()
    center = [round(float(c.x), 4), round(float(c.y), 4)]

    snaps: list[dict] = [{"kind": "center", "point": center}]
    for mid in _edge_midpoints(ext_shifted):
        snaps.append({"kind": "midpoint", "point": mid})

    hole_pts: list[np.ndarray] = []
    for hr in hole_rings:
        fit = _fit_ring_hole(hr)
        if fit is not None:
            hx, hy, hd = fit
            hole_pts.append(np.array([hx, hy]))
            snaps.append({"kind": "hole", "point": [round(hx, 4), round(hy, 4)], "diameter": round(hd, 2)})

    # Also include coaxial holes already detected on this session (catches blind holes from the other side).
    for feat in features or ():
        if feat.get("type") != "hole" or feat.get("tag") == "none":
            continue
        axis = np.asarray(feat["axis"], float)
        if abs(float(axis @ n)) < 0.98:
            continue
        fc = np.asarray(feat["center"], float) - origin
        hu, hv = float(fc @ u), float(fc @ v)
        if not ext_poly.buffer(0.1).covers(Point(hu, hv)):
            continue
        hp = np.array([hu, hv])
        if any(float(np.linalg.norm(hp - prev)) < HOLE_DEDUP_MM for prev in hole_pts):
            continue
        hole_pts.append(hp)
        snaps.append({"kind": "hole", "point": [round(hu, 4), round(hv, 4)], "diameter": round(float(feat["diameter"]), 2)})

    return {
        "origin": [float(x) for x in origin],
        "u": [float(x) for x in u],
        "v": [float(x) for x in v],
        "normal": [float(x) for x in n],
        "point": [round(float(pt_uv[0]), 4), round(float(pt_uv[1]), 4)],
        "size": [round(width, 4), round(height, 4)],
        "outline": [[round(float(x), 4), round(float(y), 4)] for x, y in ext_shifted],
        "holes": [[[round(float(x), 4), round(float(y), 4)] for x, y in hr] for hr in hole_rings],
        "center": center,
        "snaps": snaps,
    }


PATTERN_KINDS = ("row", "grid", "corners", "circle")


def pattern_points(frame: dict, pattern: dict | None, uv: list[float] | None = None) -> tuple[list[list[float]], dict]:
    """Expand ``pattern`` on a planar ``frame`` (from ``face_frame``) into 2D UV points ``[[u, v], ...]`` plus a
    normalised summary dict (T-686). Supported kinds:
      - ``"row"``: ``count`` (2–32), ``spacing`` mm, ``axis`` ("u"|"v") or ``angle`` deg, ``centered`` (default True)
      - ``"grid"``: ``cols`` × ``rows`` (2–64 total), ``spacing_u`` / ``spacing_v`` mm, ``centered`` (default True)
      - ``"corners"``: four corners with the same ``inset`` mm from each edge of the face
      - ``"circle"``: ``count`` (2–36) points at ``radius`` mm around ``uv``, starting at ``angle`` deg
    Raises ValueError in plain language when parameters don't fit on the face.
    """
    base = [float(uv[0]), float(uv[1])] if uv is not None else [float(frame["point"][0]), float(frame["point"][1])]
    if not pattern or pattern.get("kind") in (None, "", "single", "none"):
        return [base], {"kind": "single", "count": 1, "label": "1 spot"}

    kind = str(pattern.get("kind")).lower()
    if kind not in PATTERN_KINDS:
        raise ValueError(f"Pattern kind must be one of {PATTERN_KINDS}")

    W, H = float(frame["size"][0]), float(frame["size"][1])
    u0, v0 = base

    if kind == "row":
        count = int(pattern.get("count", 3))
        if count < 2 or count > 32:
            raise ValueError("A row pattern needs between 2 and 32 copies")
        spacing = float(pattern.get("spacing", 12.0))
        if spacing < 0.5:
            raise ValueError("Row spacing must be at least 0.5 mm")
        axis = str(pattern.get("axis", "u")).lower()
        ang_deg = float(pattern["angle"]) if pattern.get("angle") is not None else (90.0 if axis == "v" else 0.0)
        rad = np.radians(ang_deg)
        du, dv = float(np.cos(rad)), float(np.sin(rad))
        centered = bool(pattern.get("centered", True))
        pts = []
        for k in range(count):
            off = (k - (count - 1) / 2.0) * spacing if centered else k * spacing
            pts.append([u0 + off * du, v0 + off * dv])
        summary = {"kind": "row", "count": count, "spacing": round(spacing, 2), "axis": axis,
                   "label": f"a row of {count} ({spacing:g} mm apart)"}
    elif kind == "grid":
        cols = int(pattern.get("cols", 2))
        rows = int(pattern.get("rows", 2))
        if cols < 1 or rows < 1 or cols * rows < 2 or cols * rows > 64:
            raise ValueError("A grid pattern needs between 2 and 64 copies")
        su = float(pattern.get("spacing_u", pattern.get("spacing", 12.0)))
        sv = float(pattern.get("spacing_v", pattern.get("spacing", su)))
        if su < 0.5 or sv < 0.5:
            raise ValueError("Grid spacing must be at least 0.5 mm")
        centered = bool(pattern.get("centered", True))
        pts = []
        for r in range(rows):
            ov = (r - (rows - 1) / 2.0) * sv if centered else r * sv
            for c in range(cols):
                ou = (c - (cols - 1) / 2.0) * su if centered else c * su
                pts.append([u0 + ou, v0 + ov])
        summary = {"kind": "grid", "count": cols * rows, "cols": cols, "rows": rows,
                   "spacing_u": round(su, 2), "spacing_v": round(sv, 2),
                   "label": f"a {cols} × {rows} grid ({su:g} × {sv:g} mm)"}
    elif kind == "corners":
        inset = float(pattern.get("inset", min(6.0, min(W, H) * 0.2)))
        if inset <= 0.0 or 2.0 * inset >= min(W, H) - 1e-6:
            raise ValueError(f"Inset {inset:g} mm is too big for a {W:.1f} × {H:.1f} mm face: "
                             f"use less than {min(W, H) / 2:.1f} mm")
        pts = [[inset, inset], [W - inset, inset], [W - inset, H - inset], [inset, H - inset]]
        summary = {"kind": "corners", "count": 4, "inset": round(inset, 2),
                   "label": f"4 corners ({inset:g} mm from each edge)"}
    else:  # circle
        count = int(pattern.get("count", 6))
        if count < 2 or count > 36:
            raise ValueError("A circle pattern needs between 2 and 36 copies")
        radius = float(pattern.get("radius", 10.0))
        if radius < 0.5:
            raise ValueError("Circle radius must be at least 0.5 mm")
        ang0 = float(pattern.get("angle", 0.0))
        pts = []
        for k in range(count):
            rad = np.radians(ang0) + 2.0 * np.pi * k / count
            pts.append([u0 + radius * float(np.cos(rad)), v0 + radius * float(np.sin(rad))])
        summary = {"kind": "circle", "count": count, "radius": round(radius, 2), "angle": round(ang0, 1),
                   "label": f"a circle of {count} (R {radius:g} mm)"}

    outline = frame.get("outline")
    if outline and len(outline) >= 3:
        face_poly = Polygon(outline).buffer(0.05)
        outside = sum(1 for pt in pts if not face_poly.covers(Point(pt[0], pt[1])))
        if outside:
            if kind == "corners":
                raise ValueError(f"{outside} of the 4 corners fall outside this face: "
                                 "try a smaller or larger inset on a flat rectangular face")
            if kind == "circle":
                raise ValueError(f"{outside} of the {len(pts)} positions fall outside this face: "
                                 "reduce the radius or move the centre inward")
            raise ValueError(f"{outside} of the {len(pts)} positions fall outside this face: "
                             "reduce the spacing or count, or move closer to the centre")

    return [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in pts], summary


def pattern_points_3d(mesh: Mesh, point, up, pattern: dict | None) -> tuple[list[list[float]], dict]:
    """Expand ``pattern`` on the flat face clicked at ``point`` (part coordinates) into 3D part coordinates."""
    if not pattern or pattern.get("kind") in (None, "", "single", "none"):
        return [[float(v) for v in point]], {"kind": "single", "count": 1, "label": "1 spot"}
    fr = face_frame(mesh, point, up)
    pts2d, summary = pattern_points(fr, pattern)
    origin = np.asarray(fr["origin"], float)
    u = np.asarray(fr["u"], float)
    v = np.asarray(fr["v"], float)
    pts3d = [(origin + pu * u + pv * v).tolist() for pu, pv in pts2d]
    return pts3d, summary
