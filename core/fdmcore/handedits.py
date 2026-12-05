"""Design changes placed by hand in the Tools mode (T-662).

Round or chamfer the edge the user clicked: inside corners get plastic added (a round, or a 45° chamfer where a round
would overhang), outside edges get cut back (a chamfer; a round only where it prints without support, since a round
on a bottom edge would hang over). Hidden strength gaps: thin upright pin holes inside the wall at the spots clicked;
the slicer prints walls round each, so the part gets solid "ribs" where it needs them (Slant 3D's trick, the same
pins the optimizer places by itself, T-657). Pure numpy geometry on the part; api/design.py wraps it for the app.
"""

from __future__ import annotations

import numpy as np

from .mesh import Mesh

EDGE_REACH_MM = 3.0  # a click this close to a sharp edge picks it
EDGE_ANGLE_DEG = 30.0  # faces meeting at more than this are an edge worth rounding
CHAIN_TURN_DEG = 35.0  # segments of one edge turn less than this where they meet (a hole's rim is one edge, a box corner ends it)
MAX_EDGE_SEGMENTS = 400  # pieces per change: a very fine mesh edge is cut short rather than made huge
OUT_MM = 0.15  # cut pieces reach this far outside the part, added ones this far into it, so the boolean leaves no skin
ROUND_STEPS = 6
SIZE_RANGE = (0.2, 10.0)  # mm, round radius or chamfer leg
GAP_SPACING_MM = 3.0  # pins in a row: this far apart (at least 4 line widths)
GAP_SIDES = 16  # the sides of a pin hole in the mesh (an exact cylinder in STEP)
MAX_GAPS = 40


def sharp_edges(mesh: Mesh, min_angle_deg: float = EDGE_ANGLE_DEG) -> list[dict]:
    """Every sharp edge segment, inside and outside: end points a, b; vertex ids va, vb; face normals n1, n2; t1, t2
    the directions along each face away from the edge; faces f1, f2; ``concave`` for an inside corner."""
    from .regions import sharp_edge_segments

    verts, a, b, f1, f2, n1, n2, concave = sharp_edge_segments(mesh, min_angle_deg)
    if len(a) == 0:
        return []
    centroids = mesh.triangles.mean(axis=1)
    pa, pb = verts[a], verts[b]
    d = (pb - pa) / np.linalg.norm(pb - pa, axis=1, keepdims=True)
    t1, t2 = np.cross(n1, d), np.cross(n2, d)
    t1 *= np.where(np.einsum("ij,ij->i", centroids[f1] - pa, t1) > 0, 1.0, -1.0)[:, None]
    t2 *= np.where(np.einsum("ij,ij->i", centroids[f2] - pa, t2) > 0, 1.0, -1.0)[:, None]
    return [{"a": pa[i], "b": pb[i], "va": int(a[i]), "vb": int(b[i]), "n1": n1[i], "n2": n2[i], "t1": t1[i], "t2": t2[i],
             "f1": int(f1[i]), "f2": int(f2[i]), "concave": bool(concave[i])} for i in range(len(a))]


def nearest_edge(edges: list[dict], point, reach: float = EDGE_REACH_MM) -> int | None:
    """The segment nearest ``point`` (part coordinates), or None when none is within ``reach`` mm."""
    if not edges:
        return None
    from .features import edge_distances

    dist = edge_distances(edges, np.asarray(point, float))
    k = int(np.argmin(dist))
    return k if dist[k] <= reach else None


def edge_chain(edges: list[dict], seed: int, max_turn_deg: float = CHAIN_TURN_DEG) -> list[int]:
    """The segments of the one edge ``seed`` belongs to: linked through shared vertices while the line turns less
    than ``max_turn_deg`` and stays the same kind (inside / outside). A round hole's rim comes whole; a box's corner
    ends it, so a click rounds one edge, not the whole part."""
    by_vertex: dict = {}
    for k, e in enumerate(edges):
        by_vertex.setdefault(e["va"], []).append(k)
        by_vertex.setdefault(e["vb"], []).append(k)
    cos_turn = np.cos(np.radians(max_turn_deg))
    direction = lambda e: (e["b"] - e["a"]) / max(np.linalg.norm(e["b"] - e["a"]), 1e-12)
    seen, todo = {seed}, [seed]
    while todo and len(seen) < MAX_EDGE_SEGMENTS:
        k = todo.pop()
        e = edges[k]
        for v in (e["va"], e["vb"]):
            for j in by_vertex[v]:
                if j in seen or edges[j]["concave"] != e["concave"]:
                    continue
                if abs(direction(edges[j]) @ direction(e)) >= cos_turn:
                    seen.add(j)
                    todo.append(j)
    return sorted(seen)


def _prints_round(e: dict, up, max_overhang_deg: float) -> bool:
    """A round's surface turns from n1 to n2; it prints when nowhere in between it faces down more than the
    material can overhang (features._round_prints, for inside and outside edges alike)."""
    from .features import _round_prints

    return up is None or _round_prints(e, up, max_overhang_deg)


def _outside_piece(e: dict, size: float, rounded: bool) -> np.ndarray:
    """The cut that takes an outside edge back: a 45°-ish chamfer (leg ``size`` on both faces) or a round of radius
    ``size``. The profile is star-shaped from its point outside the edge, so the prism's fan triangulation holds."""
    from .features import _prism

    mid, half = (e["a"] + e["b"]) / 2, (e["b"] - e["a"]) / 2 * 1.002
    t1, t2, n1, n2 = e["t1"], e["t2"], e["n1"], e["n2"]
    out = n1 + n2
    apex = mid + out / max(np.linalg.norm(out), 1e-12) * OUT_MM * 2
    if not rounded:  # the chamfer face's ends, pushed on along that face so it stays exactly where it belongs
        p1, p2 = mid + t1 * size, mid + t2 * size
        along = (p1 - p2) / max(np.linalg.norm(p1 - p2), 1e-12) * OUT_MM
        return _prism([apex, p1 + along, p2 - along], half)
    theta = np.arccos(np.clip(t1 @ t2, -1.0, 1.0))  # the angle inside the material between the two faces
    bis = (t1 + t2) / max(np.linalg.norm(t1 + t2), 1e-12)
    centre = mid + bis * size / np.sin(theta / 2)
    reach = size / np.tan(theta / 2)
    u1, u2 = n1, n2  # from the centre to where the round meets each face: that face's normal
    omega = np.arccos(np.clip(u1 @ u2, -1.0, 1.0))
    arc = []
    for k in np.linspace(0.0, 1.0, ROUND_STEPS + 1):
        u = (np.sin((1 - k) * omega) * u1 + np.sin(k * omega) * u2) / max(np.sin(omega), 1e-12)
        arc.append(centre + u * size)
    return _prism([apex, mid + t1 * reach + n1 * OUT_MM, *arc, mid + t2 * reach + n2 * OUT_MM], half)


def edge_edit(mesh: Mesh, point, size: float, shape: str, up, max_overhang_deg: float = 45.0,
              region: np.ndarray | None = None, edit_id: str = "hand-edge") -> dict:
    """A round or chamfer (``shape``) of ``size`` mm on the edge nearest ``point``, as a design edit (features._edit)
    with its exact CAD shape (``intent``: fillet / chamfer on that edge) for the STEP write-back. Raises ValueError with
    a plain reason when there's no edge there."""
    from .features import _corner_intent, _edit, _fillet_pieces

    if shape not in ("round", "chamfer"):
        raise ValueError("shape must be round or chamfer")
    size = float(np.clip(size, *SIZE_RANGE))
    edges = sharp_edges(mesh)
    seed = nearest_edge(edges, point)
    if seed is None:
        raise ValueError("No sharp edge there: click closer to an edge")
    ks = edge_chain(edges, seed)
    inside = edges[seed]["concave"]
    rounds = 0
    if inside:
        if shape == "round":  # rounds, with 45° chamfers where a round would hang over (features' inside corners)
            pieces, corners, rounds, _ = _fillet_pieces(edges, ks, size, up, max_overhang_deg, scale_round=False)
            pieces += corners
        else:
            pieces = _inside_chamfers(edges, ks, size)
    else:
        pieces = []
        for k in ks:
            rounded = shape == "round" and _prints_round(edges[k], up, max_overhang_deg)
            rounds += int(rounded)
            pieces.append(_outside_piece(edges[k], size, rounded))
    every = len(ks)
    made = "round" if rounds == every and shape == "round" else "chamfer" if not rounds else "mixed"
    where = "inside corner" if inside else "edge"
    title = {"round": f"r {size:.1f} mm round on this {where}", "chamfer": f"{size:.1f} mm chamfer on this {where}",
             "mixed": f"r {size:.1f} mm round on this {where} (chamfer where it would hang over)"}[made]
    description = ("Adds plastic in the sharp inside corner: it spreads the stress there and makes the part stronger."
                   if inside else "Takes the sharp edge back: it prints cleaner, doesn't curl up and doesn't chip.")
    if shape == "round" and made != "round":
        description += " A round here would face down and hang in the air, so a 45° chamfer is used where needed: it prints without support."
    intent = _edge_intent(edges, ks, size, made, region)
    if inside and made != "chamfer":
        intent = _corner_intent(edges, ks, size, up, max_overhang_deg, False, region)
    edit = _edit(edit_id, "hand_round", title, description, pieces, op="add" if inside else "cut", param=None, intent=intent)
    edit["edge_points"] = [[round(float(v), 3) for v in (edges[k]["a"] + edges[k]["b"]) / 2] for k in ks[:: max(1, len(ks) // 40)]]
    return edit


def _inside_chamfers(edges: list[dict], ks: list[int], size: float) -> list[np.ndarray]:
    """Straight 45° chamfers in inside corners (triangular prisms reaching a little into the part)."""
    from .features import _prism

    pieces = []
    for k in ks[:MAX_EDGE_SEGMENTS]:
        e = edges[k]
        mid, half = (e["a"] + e["b"]) / 2, (e["b"] - e["a"]) / 2
        inset = -(e["n1"] + e["n2"]) * OUT_MM
        pieces.append(_prism([mid + inset, mid + e["t1"] * size - e["n1"] * OUT_MM, mid + e["t2"] * size - e["n2"] * OUT_MM], half))
    return pieces


def _edge_intent(edges: list[dict], ks: list[int], size: float, made: str, region: np.ndarray | None) -> dict:
    """The edge as CAD sees it: one fillet or chamfer entry per pair of faces, with points along it (brep.js finds the
    CAD edge through them). One CAD edge gets one kind: a chamfer when any stretch of it is one."""
    from .features import INTENT_EDGE_POINTS, _intent, _r

    groups: dict = {}
    for k in ks:
        e = edges[k]
        pair = tuple(sorted((int(region[e["f1"]]), int(region[e["f2"]])))) if region is not None else None
        groups.setdefault(pair, []).append((e["a"] + e["b"]) / 2)
    op = "fillet" if made == "round" else "chamfer"
    out = []
    for pair, pts in groups.items():
        pts = pts[:: max(1, len(pts) // INTENT_EDGE_POINTS)][:INTENT_EDGE_POINTS]
        item = {"points": _r(np.asarray(pts)), "op": op, "size": _r(size)}
        if pair is not None:
            item["regions"] = list(pair)
        out.append(item)
    return _intent(op, {"size": size}, [], edges=out)


def gap_pins(mesh: Mesh, up, points, normals=None, line_width: float = 0.42, edit_id: str = "hand-gaps") -> dict:
    """Hidden strength gaps at ``points`` (part coordinates; each a click on the surface, ``normals`` its face's
    outward normal): an upright pin hole per spot, inside the wall with plastic left all round, as one design edit
    (cuts) with exact cylinders for the STEP write-back. Spots where the part is too thin are left out and listed in
    ``refused`` (index, reason)."""
    from .api.zones import VOID_COVER_MM, VOID_MM, _inside_test, _solid_run, _surface_normal, _unit_shape
    from .features import _edit, _intent, _ring_shape
    from .placement import rotation_to_z

    r0 = rotation_to_z(up)
    inside = _inside_test(mesh, r0)
    zs = (mesh.triangles.reshape(-1, 3) @ r0.T)[:, 2]
    rad = VOID_MM / 2
    cover = VOID_COVER_MM + rad
    ring = np.array([[np.cos(a), np.sin(a), 0.0] for a in np.arange(8) * np.pi / 4])
    pieces, shapes, refused, placed = [], [], [], []
    spacing = max(GAP_SPACING_MM, 4 * line_width) * 0.8
    for i, pt in enumerate(np.asarray(points, float)[:MAX_GAPS]):
        built = r0 @ pt
        n = _surface_normal(mesh, pt)
        if n is None and normals is not None and i < len(normals) and normals[i] is not None:
            n = np.asarray(normals[i], float)
        if n is not None:  # step into the wall, away from the face that was clicked
            nb = r0 @ n
            side = float(np.hypot(nb[0], nb[1]))
            if side > 0.3:
                built = built - [*(nb[:2] / side * cover), 0.0]
        if any(np.hypot(*(built[:2] - q[:2])) < spacing for q in placed):
            refused.append({"index": i, "reason": "too close to another gap"})
            continue
        try:
            lo, hi = _solid_run(inside, built, float(zs.min()), float(zs.max()), on_surface=n is not None)
        except ValueError as err:
            refused.append({"index": i, "reason": str(err)})
            continue
        checks = [np.array([built[0], built[1], z]) + ring * cover for z in (lo, (lo + hi) / 2, hi)]
        if not all(inside(c).all() for c in checks):
            refused.append({"index": i, "reason": "too close to the surface: the gap would show"})
            continue
        placed.append(built)
        cyl = _unit_shape("cylinder", GAP_SIDES)
        box_lo, box_hi = np.array([built[0] - rad, built[1] - rad, lo]), np.array([built[0] + rad, built[1] + rad, hi])
        pieces.append((cyl * (box_hi - box_lo) / 2 + (box_lo + box_hi) / 2) @ r0)
        shapes.append(_ring_shape({"center": np.array([built[0], built[1], lo]) @ r0, "axis": r0[2]}, 0.0, rad, 0.0, hi - lo, add=False))
    count = len(pieces)
    if not count:
        reasons = sorted({r["reason"] for r in refused})
        raise ValueError(f"No gap fits there: {'; '.join(reasons) or 'no spot given'}")
    edit = _edit(edit_id, "hand_gap", f"{count} hidden strength gap{'s' if count > 1 else ''}",
                 "Thin hidden holes inside the part: the slicer prints solid walls round each one, so the part is "
                 "stronger there without looking any different.", pieces, op="cut", param=None,
                 intent=_intent("void", {"diameter_mm": VOID_MM, "count": count}, shapes))
    edit["refused"] = refused
    edit["gap_points"] = [[round(float(v), 3) for v in r0.T @ q] for q in placed]
    return edit


def row_points(a, b, spacing: float = GAP_SPACING_MM) -> list[list[float]]:
    """Spots from ``a`` to ``b`` (part coordinates) every ``spacing`` mm, both ends included."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = max(1, int(np.floor(np.linalg.norm(b - a) / spacing)))
    return [(a + (b - a) * k / n).tolist() for k in range(min(n, MAX_GAPS - 1) + 1)]
