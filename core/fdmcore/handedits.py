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
GAP_SIZE_RANGE = (0.15, 2.0)  # mm: 0.6 mm default pins, 0.2 mm Slant 3D slits/pins
GAP_SHAPES = ("pins", "slots")
GAP_SLOT_STEP_MM = 0.5  # sampling step along a slot row to check wall cover and height jumps
GAP_SLOT_MIN_LEN_MM = 0.5  # shortest slit segment worth keeping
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


def gap_pins(mesh: Mesh, up, points, normals=None, line_width: float = 0.42, edit_id: str = "hand-gaps",
             size: float | None = None) -> dict:
    """Hidden strength gaps at ``points`` (part coordinates; each a click on the surface, ``normals`` its face's
    outward normal): an upright pin hole of diameter ``size`` (default 0.6 mm; 0.2 mm for Slant 3D's fused-wall pins)
    per spot, inside the wall with plastic left all round, as one design edit (cuts) with exact cylinders for the STEP
    write-back. Spots where the part is too thin are left out and listed in ``refused`` (index, reason)."""
    from .api.zones import VOID_COVER_MM, VOID_MM, _inside_test, _solid_run, _surface_normal, _unit_shape
    from .features import _edit, _intent, _ring_shape
    from .placement import rotation_to_z

    r0 = rotation_to_z(up)
    inside = _inside_test(mesh, r0)
    zs = (mesh.triangles.reshape(-1, 3) @ r0.T)[:, 2]
    diameter = float(np.clip(VOID_MM if size is None else size, *GAP_SIZE_RANGE))
    rad = diameter / 2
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
    suffix = "" if abs(diameter - VOID_MM) < 1e-6 else f" ({diameter:g} mm)"
    title = f"{count} hidden strength gap{'s' if count > 1 else ''}{suffix}"
    desc = (f"Thin {diameter:g} mm hidden pin holes inside the part: the slicer prints solid walls round each one that "
            "fuse right together, making the part stronger without showing outside."
            if diameter <= 0.3 else
            "Thin hidden holes inside the part: the slicer prints solid walls round each one, so the part is "
            "stronger there without looking any different.")
    edit = _edit(edit_id, "hand_gap", title, desc, pieces, op="cut", param=None,
                 intent=_intent("void", {"diameter_mm": diameter, "count": count, "shape": "pins"}, shapes))
    edit["refused"] = refused
    edit["gap_points"] = [[round(float(v), 3) for v in r0.T @ q] for q in placed]
    return edit


def gap_slots(mesh: Mesh, up, start, end, normals=None, size: float | None = None,
              edit_id: str = "hand-gaps") -> dict:
    """Thin upright hidden strength slot(s) of width ``size`` (default 0.6 mm; 0.2 mm for Slant 3D's wall slits)
    running along the line from ``start`` to ``end`` (part coordinates), keeping ``VOID_COVER_MM`` of solid plastic
    above, below, and all round the sides and ends. Automatically trims away from edges and splits around holes or
    height steps. One design edit (cuts) with exact rectangular prisms for STEP."""
    from .api.zones import VOID_COVER_MM, VOID_MM, _inside_test, _solid_run, _surface_normal
    from .features import _edit, _intent, _prism_shape
    from .placement import rotation_to_z

    r0 = rotation_to_z(up)
    inside = _inside_test(mesh, r0)
    zs = (mesh.triangles.reshape(-1, 3) @ r0.T)[:, 2]
    zmin, zmax = float(zs.min()), float(zs.max())
    width = float(np.clip(VOID_MM if size is None else size, *GAP_SIZE_RANGE))
    half_w = width / 2
    cover = VOID_COVER_MM + half_w
    ring = np.array([[np.cos(a), np.sin(a), 0.0] for a in np.arange(8) * np.pi / 4])

    ends_built = []
    on_surf = []
    for i, pt in enumerate((np.asarray(start, float), np.asarray(end, float))):
        built = r0 @ pt
        n = _surface_normal(mesh, pt)
        if n is None and normals is not None and i < len(normals) and normals[i] is not None:
            n = np.asarray(normals[i], float)
        if n is not None:
            nb = r0 @ n
            side = float(np.hypot(nb[0], nb[1]))
            if side > 0.3:
                built = built - np.array([nb[0] / side * cover, nb[1] / side * cover, 0.0])
        ends_built.append(built)
        on_surf.append(n is not None)
    p0, p1 = ends_built
    dv = p1[:2] - p0[:2]
    total_span = float(np.linalg.norm(dv))
    if total_span < max(width * 2, 1.0):
        raise ValueError("Pick two spots spread across the part for a strength slot (at least 1 mm apart sideways)")
    t = dv / total_span
    perp = np.array([-t[1], t[0]])
    n_samples = max(5, int(np.ceil(total_span / GAP_SLOT_STEP_MM)) + 1)
    ss = np.linspace(0.0, total_span, n_samples)
    runs: list[list[tuple[float, float, float]]] = []
    cur: list[tuple[float, float, float]] = []
    reasons: set[str] = set()
    any_surface = any(on_surf)
    for s_val in ss:
        frac = s_val / total_span
        xy = p0[:2] + t * s_val
        z_est = p0[2] + (p1[2] - p0[2]) * frac
        try:
            lo, hi = _solid_run(inside, np.array([xy[0], xy[1], z_est]), zmin, zmax, on_surface=any_surface)
        except ValueError as err:
            reasons.add(str(err))
            if cur:
                runs.append(cur)
                cur = []
            continue
        checks = [np.array([xy[0], xy[1], z]) + ring * cover for z in (lo, (lo + hi) / 2, hi)]
        if not all(inside(c).all() for c in checks):
            reasons.add("too close to the surface: the gap would show")
            if cur:
                runs.append(cur)
                cur = []
            continue
        if cur and (abs(lo - cur[-1][1]) > 1.0 or abs(hi - cur[-1][2]) > 1.0):
            runs.append(cur)
            cur = []
        cur.append((float(s_val), float(lo), float(hi)))
    if cur:
        runs.append(cur)

    pieces, shapes, mids, segs = [], [], [], []
    for run in runs:
        s_a, s_b = run[0][0], run[-1][0]
        seg_len = s_b - s_a
        lo = max(r[1] for r in run)
        hi = min(r[2] for r in run)
        if seg_len < max(width, GAP_SLOT_MIN_LEN_MM) or hi - lo < 0.2:
            continue
        q0, q1 = p0[:2] + t * s_a, p0[:2] + t * s_b
        rect = np.array([q0 - perp * half_w, q1 - perp * half_w, q1 + perp * half_w, q0 + perp * half_w], float)
        caps = np.array([[rect[0], rect[1], rect[2]], [rect[0], rect[2], rect[3]]], float)
        pieces.append(_ring_prism(rect, caps, lo, hi) @ r0)
        bottom = np.column_stack([rect, np.full(4, lo)]) @ r0
        extrude = np.array([0.0, 0.0, hi - lo]) @ r0
        shapes.append(_prism_shape(bottom, extrude, add=False))
        mid = np.array([(q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2, (lo + hi) / 2])
        mids.append([round(float(v), 3) for v in r0.T @ mid])
        segs.append({"length_mm": round(float(seg_len), 2), "height_mm": round(float(hi - lo), 2)})
    count = len(pieces)
    if not count:
        why = "; ".join(sorted(reasons)) or "the wall is too thin or too narrow there"
        raise ValueError(f"No strength slot fits along that line: {why}")
    total_len = sum(sg["length_mm"] for sg in segs)
    title = f"{count} hidden strength slot{'s' if count > 1 else ''} ({width:g} mm)"
    desc = (f"Thin {width:g} mm hidden slit{'s' if count > 1 else ''} inside the part ({total_len:.1f} mm long) with "
            f"{VOID_COVER_MM:g} mm of plastic kept all round: the slicer prints continuous solid walls along "
            f"{'them' if count > 1 else 'it'}, creating an internal rib without showing outside.")
    edit = _edit(edit_id, "hand_gap", title, desc, pieces, op="cut", param=None,
                 intent=_intent("void", {"width_mm": width, "count": count, "shape": "slots"}, shapes))
    edit["refused"] = []
    edit["gap_points"] = mids
    edit["slot_segments"] = segs
    return edit


def row_points(a, b, spacing: float = GAP_SPACING_MM) -> list[list[float]]:
    """Spots from ``a`` to ``b`` (part coordinates) every ``spacing`` mm, both ends included."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = max(1, int(np.floor(np.linalg.norm(b - a) / spacing)))
    return [(a + (b - a) * k / n).tolist() for k in range(min(n, MAX_GAPS - 1) + 1)]


TEXT_MIN_STROKES = 5  # capitals at least this many stroke widths tall, or their holes (A, B, 8…) close up
TEXT_DEPTH_LAYERS = 2  # engraved / embossed at least this many layers deep, or it doesn't show
TEXT_DEFAULT_DEPTH = 0.6  # mm
TEXT_MAX_CHARS = 40


def _face_frame(n: np.ndarray, up, angle_deg: float) -> tuple[np.ndarray, np.ndarray]:
    """Reading directions on a face with outward normal ``n``: (right, text-up). Text stands upright on a side face
    (its up is the build direction's), reads along +X on a face looking up or down; ``angle_deg`` turns it."""
    up = np.asarray(up, float) / np.linalg.norm(up)
    v = up - n * (up @ n)
    if np.linalg.norm(v) < 0.3:  # a face looking up or down: text up is the part's +Y (seen from outside)
        y = np.array([0.0, 1.0, 0.0])
        v = y - n * (y @ n)
    v /= np.linalg.norm(v)
    u = np.cross(v, n)
    a = np.radians(angle_deg)
    return np.cos(a) * u + np.sin(a) * v, -np.sin(a) * u + np.cos(a) * v


def text_edit(mesh: Mesh, point, text: str, mode: str, up, height: float = 8.0, depth: float | None = None,
              stroke: float | None = None, angle: float = 0.0, line_width: float = 0.42, layer_height: float = 0.2,
              edit_id: str = "hand-text") -> dict:
    """Engraved (``mode`` "engrave": cut in) or embossed ("emboss": standing out) ``text`` centred at ``point`` on a
    flat face, capitals ``height`` mm tall, ``depth`` mm deep, strokes ``stroke`` mm wide (default: about 2 line widths
    or an eighth of the height, whichever is more). ``warnings`` says, in plain words, what will print badly: too thin,
    too shallow, too small, or running over the face's edge. Exact prisms for the STEP write-back."""
    import shapely
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import unary_union

    from .api.zones import _surface_normal
    from .features import _edit, _intent, _polygon_prism
    from .textfont import layout, unsupported

    if mode not in ("engrave", "emboss"):
        raise ValueError("mode must be engrave or emboss")
    text = " ".join(str(text).split())[:TEXT_MAX_CHARS]
    if not text:
        raise ValueError("Type the text first")
    missing = unsupported(text)
    point = np.asarray(point, float)
    n = _surface_normal(mesh, point, tol=0.2)
    if n is None:
        raise ValueError("Click on the part's surface")
    height = float(np.clip(height, 1.0, 200.0))
    stroke = float(stroke) if stroke else max(2 * line_width, height / 8)
    depth = float(depth) if depth else max(TEXT_DEFAULT_DEPTH, TEXT_DEPTH_LAYERS * layer_height)
    strokes, width = layout(text, height, min_gap_mm=stroke * 1.6)
    lines = [LineString(s) if len(s) > 1 else Point(s[0]) for s in strokes]
    shape = unary_union([shapely.buffer(g, stroke / 2, quad_segs=3) for g in lines])
    polys = [p for p in getattr(shape, "geoms", [shape]) if isinstance(p, Polygon) and not p.is_empty]
    if not polys:
        raise ValueError("No letters to make")
    u, v = _face_frame(n, up, angle)
    to_part = lambda pts: point + pts[:, :1] * u + pts[:, 1:2] * v + pts[:, 2:3] * n
    z0, z1 = (-OUT_MM, depth) if mode == "emboss" else (-depth, OUT_MM)
    pieces, shapes = [], []
    for poly in polys:
        made = [to_part(q.reshape(-1, 3)).reshape(-1, 3, 3) for q in letter_pieces(poly, z0, z1)]
        if not made:
            continue
        pieces += made
        shapes.append(_polygon_prism(poly, to_part, z0, z1, add=mode == "emboss"))
    warnings = []
    if missing:
        warnings.append(f"Left out what this font doesn't have: {' '.join(missing)}")
    if stroke < 2 * line_width - 1e-6:
        warnings.append(f"The strokes are thinner than 2 lines of your nozzle ({2 * line_width:.2f} mm): they may not print")
    if depth < TEXT_DEPTH_LAYERS * layer_height - 1e-6:
        warnings.append(f"Less than {TEXT_DEPTH_LAYERS} layers deep: the letters will hardly show")
    if height < TEXT_MIN_STROKES * stroke - 1e-6:
        warnings.append(f"Too small for strokes this wide: make the letters at least {TEXT_MIN_STROKES * stroke:.1f} mm tall "
                        "or the holes in A, B, 8 close up")
    if not _on_face(mesh, point, n, u, v, shape):
        warnings.append("The text runs over the edge of this face")
    if mode == "engrave" and n @ (np.asarray(up, float) / np.linalg.norm(up)) < -0.7:
        warnings.append("Engraved into a face that looks down, the letters' tops hang in the air: emboss it or put it on top")
    verb = "Engrave" if mode == "engrave" else "Emboss"
    edit = _edit(edit_id, "hand_text", f'{verb} "{text}"',
                 f"{height:.0f} mm letters, {depth:.1f} mm {'deep' if mode == 'engrave' else 'high'}, strokes {stroke:.2f} mm wide.",
                 pieces, op="add" if mode == "emboss" else "cut", param=None,
                 intent=_intent("text", {"height_mm": height, "depth_mm": depth}, shapes))
    edit["warnings"] = warnings
    edit["size_mm"] = [round(width + stroke, 2), round(height + stroke, 2)]
    return edit


def _on_face(mesh: Mesh, point: np.ndarray, n: np.ndarray, u: np.ndarray, v: np.ndarray, shape) -> bool:
    """Does the text's outline lie on the flat face at ``point`` (the triangles in its plane, facing the same way)?"""
    import shapely
    from shapely.ops import unary_union

    normals, _ = mesh.normals_and_areas()
    tris = mesh.triangles
    flat = (normals @ n > 0.999) & (np.abs((tris.mean(axis=1) - point) @ n) < 0.05)
    if not flat.any():
        return False
    rel = tris[flat] - point
    flat2d = np.stack([rel @ u, rel @ v], axis=-1)
    face = unary_union(shapely.polygons(np.concatenate([flat2d, flat2d[:, :1]], axis=1))).buffer(0.01)
    return bool(face.contains(shape))


def letter_pieces(poly, z0: float, z1: float) -> list[np.ndarray]:
    """Closed prisms (triangles) of a letter's outline from height ``z0`` to ``z1``. A Delaunay cap doesn't follow a
    thin curved outline exactly (T-junctions the mesh booleans refuse), so: letters with holes are cut into hole-free
    parts that overlap a hair (the booleans join them), and each part's cap is ear-clipped on its own outline."""
    out = []
    for part in _without_holes(poly):
        ring = np.asarray(part.simplify(0.002).exterior.coords)[:-1, :2]
        if len(ring) < 3:
            continue
        if _signed_area(ring) < 0:
            ring = ring[::-1]
        caps = _ear_clip(ring)
        if caps is None:
            continue
        out.append(_ring_prism(ring, caps, z0, z1))
    return out


def _without_holes(poly, overlap: float = 0.01) -> list:
    """``poly`` cut through each hole by an upright line into parts with no holes (each part a hair wider)."""
    from shapely.geometry import Polygon, box

    if poly.is_empty or poly.area < 1e-6:
        return []
    if not poly.interiors:
        return [poly]
    x = Polygon(poly.interiors[0]).centroid.x
    lo_x, lo_y, hi_x, hi_y = poly.bounds
    out = []
    for half in (box(lo_x - 1, lo_y - 1, x + overlap, hi_y + 1), box(x - overlap, lo_y - 1, hi_x + 1, hi_y + 1)):
        cut = poly.intersection(half)
        for g in getattr(cut, "geoms", [cut]):
            if isinstance(g, Polygon):
                out += _without_holes(g, overlap)
    return out


def _signed_area(ring: np.ndarray) -> float:
    x, y = ring[:, 0], ring[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _ear_clip(ring: np.ndarray) -> np.ndarray | None:
    """Triangles (k, 3, 2), counter-clockwise, covering a simple counter-clockwise polygon, using only its corners.
    Only reflex corners can sit inside an ear, so each candidate is tested against those alone. None if it gets stuck
    (a self-touching outline)."""
    idx = list(range(len(ring)))
    tris = []
    while len(idx) > 3:
        p = ring[idx]
        prev, nxt = np.roll(p, 1, axis=0), np.roll(p, -1, axis=0)
        turn = (p[:, 0] - prev[:, 0]) * (nxt[:, 1] - p[:, 1]) - (p[:, 1] - prev[:, 1]) * (nxt[:, 0] - p[:, 0])
        reflex = np.flatnonzero(turn <= 1e-12)
        m = len(idx)
        for k in np.flatnonzero(turn > 1e-12):
            a, b, c = prev[k], p[k], nxt[k]
            others = reflex[(reflex != (k - 1) % m) & (reflex != k) & (reflex != (k + 1) % m)]
            if len(others) and _in_triangle(p[others], a, b, c).any():
                continue
            tris.append([a, b, c])
            idx.pop(int(k))
            break
        else:
            return None
    tris.append(list(ring[idx]))
    return np.asarray(tris, float)


def _in_triangle(pts: np.ndarray, a, b, c) -> np.ndarray:
    """Which ``pts`` lie inside or on triangle abc (counter-clockwise), apart from its corners."""
    def side(p, q, r):
        return (q[0] - p[0]) * (r[:, 1] - p[1]) - (q[1] - p[1]) * (r[:, 0] - p[0])
    eps = 1e-12
    inside = (side(a, b, pts) >= -eps) & (side(b, c, pts) >= -eps) & (side(c, a, pts) >= -eps)
    corner = np.zeros(len(pts), bool)
    for q in (a, b, c):
        corner |= np.all(np.abs(pts - q) < 1e-9, axis=1)
    return inside & ~corner


def _ring_prism(ring: np.ndarray, caps: np.ndarray, z0: float, z1: float) -> np.ndarray:
    """Closed, outward-wound prism of a counter-clockwise ``ring`` with its cap triangles, from z0 to z1."""
    lift = lambda xy, z: np.concatenate([xy, np.full((*xy.shape[:-1], 1), z)], axis=-1)
    bottom, top = lift(caps[:, ::-1], z0), lift(caps, z1)
    a, b = ring, np.roll(ring, -1, axis=0)
    walls = [np.stack([lift(a, z0), lift(b, z0), lift(b, z1)], axis=1), np.stack([lift(a, z0), lift(b, z1), lift(a, z1)], axis=1)]
    return np.concatenate([bottom, top, *walls])
