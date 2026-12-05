"""Split a part that is too big for the printer into pieces that fit, with alignment pins (T-321); or one
that fits into two that need much less support (support_cut) or that each print their strong way (strength_cut).

The cut is flat, across one of the part's own axes (where CAD parts are usually flat), placed so
every piece fits the bed and, when a strength check ran, away from the weak spot. Each piece is the
part with everything beyond its cuts cut away: design edits (op "cut") that the app applies with
manifold-3d, or booleans.py locally. The pieces are joined with round pins in matching holes on both
faces of each cut (printed separately, standing up, so they come out round, and glued in), or with a
sliding dovetail: the piece below each cut keeps a flared tongue of its own plastic, the piece above
gets the matching groove. Both are flat outlines pushed straight across the part, so cutting away
is all it takes. Each piece also says how to turn it to print (lying low).
"""

from __future__ import annotations

import itertools

import numpy as np
from shapely.geometry import Point, Polygon, box

from .additions import extrude
from .features import _edit
from .mesh import Mesh
from .messages import story
from .profile import load_data
from .slicer import section

PIN_D = 4.0  # mm: stiff enough to line the pieces up, small enough for thin walls
PIN_DEPTH = 6.0  # into each piece
PIN_WALL = 2.0  # plastic left round a pin hole
OVERSHOOT = 1.0  # cutting boxes reach this far past the part
DOVETAIL_DEG = 15.0  # flare of each side from straight: holds the pieces together, prints without support
DOVETAIL_WALL = 3.0  # plastic left on each side of the groove
DOVETAIL_MAX_W = 24.0  # widest part of the tongue (mm)
DOVETAIL_MIN_W = 8.0  # narrower than this, a dovetail is too weak: pins instead


def _fits(size, bed) -> bool:
    """Fits the bed in some turn on the bed or standing on any side (sizes sorted against each other)."""
    return bool(np.all(np.sort(size) <= np.sort(bed) + 1e-6))


def _frame(k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Unit vectors (u, v, axis) with the cut across model axis ``k``."""
    e = np.eye(3)
    u, v = [e[i] for i in range(3) if i != k]
    return u, v, e[k]


def _box(lo, hi) -> np.ndarray:
    """Closed box (12 triangles, outward) from corner ``lo`` to ``hi``."""
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    f = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6],
         [3, 0, 4], [3, 4, 7]]
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    return (lo + c * (hi - lo))[f]


def _place(tris: np.ndarray, x, y, z) -> np.ndarray:
    """Local triangles (x, y, z columns) laid along the axes ``x``, ``y``, ``z``, still wound outward
    (a mirrored set of axes would turn the solid inside out: a hole would then add plastic)."""
    out = tris[..., :1] * np.asarray(x, float) + tris[..., 1:2] * np.asarray(y, float) + tris[..., 2:] * np.asarray(z, float)
    return out[:, ::-1] if np.linalg.det(np.stack([x, y, z]).astype(float)) < 0 else out


def _section(mesh: Mesh, k: int, at: float):
    """The part cut across axis ``k`` at ``at`` (2D, in u / v coordinates)."""
    u, v, a = _frame(k)
    return section(mesh.triangles @ np.stack([u, v, a]).T, at)


def _pin_spots(geom, gap: float) -> list[tuple[float, float]]:
    """Up to two pin centres inside the cut face, far apart (two pins also stop the pieces turning)."""
    inner = geom.buffer(-(PIN_D / 2 + gap / 2 + PIN_WALL)) if not geom.is_empty else geom
    if inner.is_empty:
        return []
    pts = [p for g in getattr(inner, "geoms", [inner]) for p in np.asarray(g.exterior.coords)[:-1]]
    if len(pts) < 2:
        return [tuple(inner.representative_point().coords[0])]
    pts = np.asarray(pts)
    d = np.linalg.norm(pts[:, None] - pts[None], axis=2)
    i, j = np.unravel_index(np.argmax(d), d.shape)
    if d[i, j] < PIN_D * 3:
        return [tuple(inner.representative_point().coords[0])]
    # Pull both a little inwards along the line between them: the eroded outline's corners are on its edge.
    a, b = pts[i], pts[j]
    a, b = a + (b - a) * 0.1, b + (a - b) * 0.1
    return [tuple(p) for p in (a, b) if inner.buffer(1e-6).contains(Point(p))] or [tuple(inner.representative_point().coords[0])]


def _dovetail(geom, k: int):
    """A sliding dovetail for the cut face ``geom`` (2D in the u / v of ``_frame(k)``): it runs along the
    face's shorter side (a short slide to put together) and sits in the middle of the longer one.
    Returns (run axis, across axis, centre across, widest W, narrowest w, height h) or None when the face
    hasn't room for one."""
    if geom.is_empty:
        return None
    u, v, _ = _frame(k)
    u0, v0, u1, v1 = geom.bounds
    run, across, (r0, r1), (a0, a1) = (u, v, (u0, u1), (v0, v1)) if u1 - u0 <= v1 - v0 else (v, u, (v0, v1), (u0, u1))
    width = min(0.6 * (a1 - a0 - 2 * DOVETAIL_WALL), DOVETAIL_MAX_W)
    if width < DOVETAIL_MIN_W:
        return None
    h = float(np.clip(width / 2, 3.0, 8.0))
    narrow = width - 2 * h * np.tan(np.radians(DOVETAIL_DEG))
    mid = (a0 + a1) / 2
    lo, hi = mid - width / 2 - DOVETAIL_WALL, mid + width / 2 + DOVETAIL_WALL
    strip = box(r0, lo, r1, hi) if run is u else box(lo, r0, hi, r1)
    if geom.intersection(strip).area < 0.6 * strip.area:  # mostly empty there (a ring, an L): no hold
        return None
    return run, across, mid, width, narrow, h


def _dovetail_cutters(d, c: float, a, gap: float, far_lo, far_hi) -> tuple[np.ndarray, np.ndarray]:
    """The two cutting solids for a dovetail at cut height ``c`` along axis ``a``: (for the piece below:
    everything above the cut except the tongue, for the piece above: everything below plus the groove,
    ``gap`` wider)."""
    run, across, mid, width, narrow, h = d
    al, ah = float(far_lo @ across), float(far_hi @ across)
    zl, zh = float(far_lo @ a), float(far_hi @ a)
    rl, rh = float(far_lo @ run), float(far_hi @ run)
    tongue = Polygon([(mid - narrow / 2, c - 1.0), (mid + narrow / 2, c - 1.0), (mid + narrow / 2, c), (mid + width / 2, c + h),
                      (mid - width / 2, c + h), (mid - narrow / 2, c)])
    above = box(al, c, ah, zh).difference(tongue)
    below = box(al, zl, ah, c).union(tongue.buffer(gap / 2, join_style=2))
    return (_place(extrude(above, rl, rh), across, a, run), _place(extrude(below, rl, rh), across, a, run))


ROTATIONS = [np.array(m, float) for p in itertools.permutations(range(3)) for s in itertools.product((1, -1), repeat=3)
             if np.isclose(np.linalg.det(m := np.eye(3)[list(p)] * np.array(s)[:, None]), 1)]


def _print_turn(size, bed, run=None) -> list[list[float]]:
    """How to turn a piece (model sizes ``size``) to print it: fitting the bed and lying as low as it goes
    (steady, quick); of equally low ways, the one with the dovetail's ``run`` axis upright, so its flared
    sides are printed as straight walls."""
    best = None
    for r in ROTATIONS:
        turned = np.abs(r @ size)
        if np.all(turned <= np.asarray(bed, float) + 1e-6):
            key = (round(float(turned[2]), 1), run is None or abs(r[2] @ run) < 0.5)
            if best is None or key < best[0]:
                best = (key, r)
    return (best[1] if best is not None else np.eye(3)).tolist()


SUPPORT_CUT_SAVING = 0.5  # pieces must need at most this share of the whole part's support
SUPPORT_CUT_MIN_MM3 = 200.0  # less support than this on the whole part: not worth cutting it
SUPPORT_CUT_MIN_SHARE = 0.1  # ... or less than this share of the part's own volume
CUT_POSITIONS = 13  # positions tried along each axis (between 15 % and 85 % of its length)


def _half(mesh: Mesh, k: int, c: float, below: bool) -> Mesh:
    """The part on one side of a flat cut across axis ``k`` at ``c``, closed with the cut face (for scoring
    how it prints; the real pieces are made with cut edits)."""
    from .additions import _triangulate

    t = mesh.triangles
    s = (t[..., k] - c) * (1 if below else -1)  # <= 0: kept
    keep = np.all(s <= 0, axis=1)
    out = [t[keep]]
    for tri, d in zip(t[~keep & np.any(s < 0, axis=1)], s[~keep & np.any(s < 0, axis=1)]):
        poly = []
        for i in range(3):  # clip the triangle against the plane (Sutherland-Hodgman, one edge)
            a, b, da, db = tri[i], tri[(i + 1) % 3], d[i], d[(i + 1) % 3]
            if da <= 0:
                poly.append(a)
            if (da < 0) != (db < 0) and da != db:
                poly.append(a + (b - a) * (da / (da - db)))
        out += [np.array([poly[0], poly[j], poly[j + 1]]) [None] for j in range(1, len(poly) - 1)]
    geom = _section(mesh, k, c)
    u, v, a = _frame(k)
    for poly in getattr(geom, "geoms", [geom]) if not geom.is_empty else []:
        cap = _triangulate(poly)
        if cap is None:
            cap = _triangulate(poly.segmentize(1.0))
        if cap is None:
            continue
        flat = np.concatenate([cap, np.full((len(cap), 3, 1), c)], axis=2)  # CCW seen from +a: faces +a
        tris = _place(flat, u, v, a)
        out.append(tris if below else tris[:, ::-1])
    return Mesh(np.concatenate(out))


def _least_support(mesh: Mesh, settings, profile=None) -> tuple[float, list[float]]:
    """Support (mm³) of the best-placed way to print ``mesh``, and that up. The orientation search's estimate
    counts every overhang, bridges too; with ``profile`` each candidate is measured layer by layer as the check
    does (refine.support_stats: bridges and gentle slopes need none)."""
    from .checks import orient
    from .orientation import find_orientations, rotation_to_z
    from .refine import support_stats

    found = [r for r in find_orientations(mesh, settings, top=5) if r.bed_area > 0] or find_orientations(mesh, settings, top=1)
    if profile is None:
        best = min(found, key=lambda r: r.support_volume)
        return float(best.support_volume), best.up.tolist()
    sliced = [(support_stats(orient(mesh, rotation_to_z(r.up)), profile)["support_volume"], r.up.tolist()) for r in found]
    return min(sliced, key=lambda x: x[0])


def support_cut(mesh: Mesh, settings, profile=None) -> dict | None:
    """A flat cut across one of the part's axes after which both pieces, each turned its own best way, need
    much less support than the whole part (``SUPPORT_CUT_SAVING``). Tries the narrowest sections (where a part
    usually has a natural joint). None when no cut helps enough. With ``profile`` the whole part and the
    chosen pieces are measured layer by layer (so a part whose overhangs are all bridges isn't cut); the
    search between cuts uses the quicker estimate."""
    whole, _ = _least_support(mesh, settings, profile)
    if whole < max(SUPPORT_CUT_MIN_MM3, SUPPORT_CUT_MIN_SHARE * abs(mesh.volume())):
        return None
    pts = mesh.triangles.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    tries = []
    for k in range(3):
        at = lo[k] + (hi[k] - lo[k]) * np.linspace(0.15, 0.85, CUT_POSITIONS)
        area = np.array([_section(mesh, k, c).area for c in at])
        if not (area > 0).any():
            continue
        # The middle of the narrowest stretch along this axis (a post between two plates: half way up the post,
        # so the pin holes stay inside both pieces).
        narrow = np.flatnonzero((area > 0) & (area <= 1.05 * area[area > 0].min()))
        tries.append((k, float(at[narrow[len(narrow) // 2]])))
    best = None
    for k, c in tries:
        low, up_low = _least_support(_half(mesh, k, c, True), settings)
        high, up_high = _least_support(_half(mesh, k, c, False), settings)
        if best is None or low + high < best["pieces_mm3"]:
            best = {"axis": k, "cut": c, "pieces_mm3": low + high, "ups": [up_low, up_high]}
    if best is not None and profile is not None:
        low, up_low = _least_support(_half(mesh, best["axis"], best["cut"], True), settings, profile)
        high, up_high = _least_support(_half(mesh, best["axis"], best["cut"], False), settings, profile)
        best.update(pieces_mm3=low + high, ups=[up_low, up_high])
    if best is None or best["pieces_mm3"] > SUPPORT_CUT_SAVING * whole:
        return None
    return {**best, "whole_mm3": whole}


STRENGTH_CUT_GAIN = 1.25  # the two pieces, each printed its strong way, must hold at least this much more
SQUARE_UPS = np.vstack([np.eye(3), -np.eye(3)])


def strength_cut(mesh: Mesh, cases, profile, shells) -> dict | None:
    """A flat cut across one of the part's axes after which each piece, printed its own strongest square way,
    holds at least ``STRENGTH_CUT_GAIN`` × what the whole part holds in its strongest way (T-347): a part loaded
    in two directions (an L-bracket) is weak across the layers whichever way it lies, but each leg alone is
    strong when its layers run along its own load. The glued joint counts like a layer boundary (glue on a
    printed face holds about as well as the layers do), so the cut goes where little load crosses it.

    One isotropic solve per load case gives the stresses (strength.orientation_safety: anisotropy shifts the
    load paths only a little); the build direction only changes how they are judged. Returns the axis, the cut,
    each piece's up, and the safety of the whole part, the pieces and the joint; None when no cut helps enough."""
    from .strength import Material, _solve, element_scale, element_stress, failure_indices, material_for

    mat = material_for(profile)
    iso = Material(mat.e_xy, mat.e_xy, mat.nu_xy, mat.nu_xy)
    c = iso.stiffness_print_frame()
    model = cases[0].model
    centers = model.grid.centers(model.elems)
    h = model.grid.h
    fi_up = np.zeros((len(SQUARE_UPS), len(model.elems)))  # worst over the cases, per build direction and cube
    fi_glue = np.zeros((3, len(model.elems)))  # a glued face across each axis, judged like a layer boundary
    ignore = np.zeros(len(model.elems), dtype=bool)
    for case in cases:
        scale = element_scale(case.model, None, shells, profile)
        u, _ = _solve(case, c, scale, mat.e_xy)
        stress = element_stress(case.model, c, scale, u)
        for j, up in enumerate(SQUARE_UPS):
            fl, fp = failure_indices(stress, up, mat, scale)
            fi_up[j] = np.maximum(fi_up[j], np.maximum(fl, fp))
        for k in range(3):
            fi_glue[k] = np.maximum(fi_glue[k], failure_indices(stress, np.eye(3)[k], mat, np.ones(len(scale)))[0])
        ignore |= case.ignore
    ok = ~ignore

    def safety(fi, sel) -> float:
        worst = fi[sel & ok].max(initial=0)
        return float(1 / worst) if worst > 0 else float("inf")

    whole = max(safety(fi_up[j], np.ones(len(ok), bool)) for j in range(len(SQUARE_UPS)))
    pts = mesh.triangles.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    best = None
    for k in range(3):
        for at in lo[k] + (hi[k] - lo[k]) * np.linspace(0.15, 0.85, CUT_POSITIONS):
            geom = _section(mesh, k, at)
            if geom.is_empty or len(getattr(geom, "geoms", [geom])) > 1:  # one face to glue, not two loose bits
                continue
            below = centers[:, k] < at
            pieces = []
            for side in (below, ~below):
                j = max(range(len(SQUARE_UPS)), key=lambda j: safety(fi_up[j], side))
                pieces.append((safety(fi_up[j], side), SQUARE_UPS[j].tolist()))
            joint = safety(fi_glue[k], np.abs(centers[:, k] - at) <= h)
            held = min(pieces[0][0], pieces[1][0], joint)
            if best is None or held > best["safety"]:
                best = {"axis": k, "cut": float(at), "ups": [pieces[0][1], pieces[1][1]], "safety": held,
                        "pieces_safety": [pieces[0][0], pieces[1][0]], "joint_safety": joint}
    if best is None or not best["safety"] >= STRENGTH_CUT_GAIN * whole:
        return None
    return {**best, "whole_safety": whole}


def _plane_rotation(k: int, angle_deg: float) -> np.ndarray:
    """Right-handed rotation ``R`` (det +1) turning a plane angled ``angle_deg`` from axis ``k``
    into an axis-aligned plane across ``k``: ``(p @ R.T)[k] == n · p`` where ``n = R[k]`` is the plane normal."""
    r = np.eye(3)
    if abs(angle_deg) < 1e-9:
        return r
    rad = np.radians(float(angle_deg))
    c, s = float(np.cos(rad)), float(np.sin(rad))
    i1 = (k + 1) % 3
    r[k, k], r[k, i1] = c, s
    r[i1, k], r[i1, i1] = -s, c
    return r


def _axis_index(axis) -> int:
    """Accept 0/1/2 or 'x'/'y'/'z' for a cut axis."""
    if isinstance(axis, str):
        s = axis.strip().lower()
        if s in ("x", "y", "z"):
            return "xyz".index(s)
    elif isinstance(axis, (int, np.integer)) and not isinstance(axis, bool) and int(axis) in (0, 1, 2):
        return int(axis)
    raise ValueError('axis must be 0, 1, 2 (or "x", "y", "z")')


def split_plan(mesh: Mesh, bed, weak_spot=None, fit_gap_mm: float | None = None, joint: str = "pins",
               force: tuple[int, list[float]] | None = None, check_bed: bool = True) -> dict:
    """Where to cut and what each piece is. ``bed`` [x, y, z] mm; ``weak_spot`` (part coordinates)
    keeps cuts away from where the part is weakest; ``joint`` "pins" or "dovetail" (pins where a cut
    face has no room for one). Returns axis, cut positions, ``joint``, each piece's edits, size and print
    ``rotation`` (part → printer, as checks.orient), the pin (STL, count, sizes) and a plain explanation;
    raises if the part already fits or no flat cut across its axes makes the pieces fit. ``force`` (axis, cut
    positions): cut there instead (a part that fits, cut for another reason; see support_cut and placed_split).
    ``check_bed``: when False (a hand-placed cut), a dovetail is kept even if the piece is longer than the bed."""
    pts = mesh.triangles.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    size = hi - lo
    bed = np.asarray(bed, float)
    if force is None and _fits(size, bed):
        raise ValueError("The part already fits this printer: no need to split it")
    gap = fit_gap_mm if fit_gap_mm is not None else load_data("thresholds")["fits"]["gap_mm"]["snug"]
    best = (_axis_index(force[0]), [float(c) for c in force[1]]) if force else None
    if best is not None:
        fk, fcuts = best
        if not fcuts or any(not (lo[fk] + 1e-3 < c < hi[fk] - 1e-3) or _section(mesh, fk, c).is_empty for c in fcuts):
            raise ValueError("The cut plane misses the part: move it onto the part")
    for k in [] if force else np.argsort(-size):  # longest axis first
        for n in range(2, 7):
            length = size[k] / n
            piece = size.copy()
            piece[k] = length
            if not _fits(piece, bed):
                continue
            # Evenly spaced cuts, nudged (up to a quarter piece) away from the weak spot and onto one-piece sections.
            slack = 0.25 * length
            cuts = []
            for i in range(1, n):
                base = lo[k] + i * length
                options = base + np.linspace(-slack, slack, 9) * (1 if n == 2 else 0.5)
                scored = []
                for c in options:
                    geom = _section(mesh, k, c)
                    if geom.is_empty:
                        continue
                    parts = len(getattr(geom, "geoms", [geom]))
                    weak = 0.0
                    if weak_spot is not None:
                        weak = max(0.0, 1 - abs(float(np.asarray(weak_spot)[k]) - c) / max(length, 1e-9))
                    scored.append((parts > 1, weak, abs(c - base), float(c)))
                if not scored:
                    break
                cuts.append(min(scored)[3])
            if len(cuts) != n - 1:
                continue
            edges = [lo[k] - OVERSHOOT, *cuts, hi[k] + OVERSHOOT]
            if not all(_fits(np.where(np.arange(3) == k, b - a, size), bed) for a, b in zip(edges, edges[1:])):
                continue
            best = (int(k), cuts)
            break
        if best:
            break
    if best is None:
        raise ValueError("No straight cut across the part's sides makes the pieces fit this printer")
    k, cuts = best
    u, v, a = _frame(k)
    far_lo, far_hi = lo - OVERSHOOT, hi + OVERSHOOT
    edges = [None, *cuts, None]
    spans = [(edges[i] if edges[i] is not None else lo[k], edges[i + 1] if edges[i + 1] is not None else hi[k]) for i in range(len(cuts) + 1)]
    told = []
    tails = [_dovetail(_section(mesh, k, c), k) for c in cuts] if joint == "dovetail" else []
    if tails and not all(tails):
        told, tails = [{"key": "split.note.no_dovetail_room", "params": {}}], []
    if tails and check_bed:  # each piece below a cut is longer by its tongue: it must still fit
        grown = [np.where(np.arange(3) == k, s1 - s0 + (tails[i][5] if i < len(cuts) else 0), size) for i, (s0, s1) in enumerate(spans)]
        if not all(_fits(g, bed) for g in grown):
            told, tails = [{"key": "split.note.dovetail_too_big", "params": {}}], []
    holes, spots_per_cut = [], []
    for c in [] if tails else cuts:
        spots = _pin_spots(_section(mesh, k, c), gap)
        spots_per_cut.append(len(spots))
        for x, y in spots:
            cyl = extrude(Point(0, 0).buffer((PIN_D + gap) / 2, 32), -PIN_DEPTH, PIN_DEPTH)
            holes.append(x * u + y * v + c * a + _place(cyl, u, v, a))
    pieces = []
    for i, (s0, s1) in enumerate(spans):
        cutters = []
        if edges[i] is not None:  # everything below this piece's lower cut (and the groove for the tongue below)
            top = np.where(np.arange(3) == k, edges[i], far_hi)
            cutters.append(_dovetail_cutters(tails[i - 1], edges[i], a, gap, far_lo, far_hi)[1] if tails else _box(far_lo, top))
        if edges[i + 1] is not None:  # everything above its upper cut (but its tongue)
            bottom = np.where(np.arange(3) == k, edges[i + 1], far_lo)
            cutters.append(_dovetail_cutters(tails[i], edges[i + 1], a, gap, far_lo, far_hi)[0] if tails else _box(bottom, far_hi))
        edits = [_edit(f"split-{i}", "split", f"Piece {i + 1}", "Cut away the rest of the part.", cutters)]
        if holes:
            edits.append(_edit(f"split-pins-{i}", "split", "Pin holes", "Holes for the alignment pins.", holes))
        length = s1 - s0 + (tails[i][5] if tails and i < len(cuts) else 0.0)
        piece_size = np.where(np.arange(3) == k, length, size)
        pieces.append({"edits": edits, "size_mm": piece_size.round(1).tolist(), "rotation": _print_turn(piece_size, bed, tails[0][0] if tails else None)})
    pin_len = 2 * PIN_DEPTH - 1.0  # a little shorter than both holes: glue has room and the faces meet
    pin = extrude(Point(0, 0).buffer(PIN_D / 2, 32), 0, pin_len)
    count = sum(spots_per_cut)
    name = "xyz"[k]
    # Whole sentences (T-643): split(purpose=...) swaps the "split.cut" one for why it cuts.
    told.append({"key": "split.cut", "params": {"count": len(cuts), "axis": name, "at": [round(c) for c in cuts], "pieces": len(pieces)}})
    if tails:
        told.append({"key": "split.dovetail", "params": {"axis": "xyz"[int(np.argmax(np.abs(tails[0][0])))], "gap": round(gap, 2)}})
    elif count:
        told.append({"key": "split.pins", "params": {"count": count, "d": PIN_D, "length": pin_len, "hole": round(PIN_D + gap, 2),
                                                     "depth": PIN_DEPTH}})
    else:
        told.append({"key": "split.glue_flat", "params": {}})
    return {"axis": k, "angle": 0.0, "normal": np.eye(3)[k].tolist(), "cuts": [round(c, 2) for c in cuts],
            "joint": "dovetail" if tails else "pins", "pieces": pieces, "explanation": story(told),
            "explanation_messages": told,
            "pin": {"stl_triangles": pin.astype("<f4").tobytes(), "count": count, "diameter_mm": PIN_D, "length_mm": pin_len,
                    "hole_mm": round(PIN_D + gap, 2)}}


def placed_split(mesh: Mesh, bed, axis=0, at: float | None = None, point=None, angle: float = 0.0,
                 fit_gap_mm: float | None = None, joint: str = "pins") -> dict:
    """Split ``mesh`` along a user-placed flat plane (T-675): across ``axis`` (0/1/2 or 'x'/'y'/'z'),
    optionally turned by ``angle`` degrees (e.g. 45°), passing through ``point`` (part coordinates) or at
    signed distance ``at`` mm along the plane normal (default: the part's midpoint along that normal).
    For a turned plane, rotates the mesh so the plane is axis-aligned, runs ``split_plan(..., force=...)``,
    and rotates the cutter edits and piece print rotations back to part coordinates."""
    k = _axis_index(axis)
    ang = float(angle)
    if not np.isfinite(ang) or abs(ang) > 89.0:
        raise ValueError("angle must be between -89° and 89°")
    r = _plane_rotation(k, ang)
    n = r[k]
    turned = abs(ang) >= 1e-9
    rot_mesh = Mesh(mesh.triangles @ r.T) if turned else mesh
    pts = rot_mesh.triangles.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    if at is not None:
        c = float(at)
    elif point is not None:
        c = float(np.dot(n, np.asarray(point, float)))
    else:
        c = float((lo[k] + hi[k]) / 2.0)
    # A plane grazing mesh vertices/edges identically (e.g. a 45° diagonal through cube corners)
    # can miss in section() and leave float32 edge slivers in the boolean; nudge by 0.01 mm off the edge.
    if lo[k] + 1e-3 < c < hi[k] - 1e-3 and _section(rot_mesh, k, c).is_empty:
        for eps in (0.01, -0.01):
            if lo[k] + 1e-3 < c + eps < hi[k] - 1e-3 and not _section(rot_mesh, k, c + eps).is_empty:
                c += eps
                break
    plan = split_plan(rot_mesh, bed, None, fit_gap_mm, joint, force=(k, [c]), check_bed=False)
    if turned:
        for piece in plan["pieces"]:
            for e in piece["edits"]:
                tris = np.frombuffer(e["mesh"], "<f4").reshape(-1, 3, 3) @ r
                e["mesh"] = tris.astype("<f4").tobytes()
            piece["rotation"] = (np.asarray(piece["rotation"], float) @ r).tolist()
    name = "xyz"[k]
    cut_msg = ({"key": "split.placed_turned", "params": {"axis": name, "angle": round(ang), "at": round(c, 1)}}
               if turned else {"key": "split.placed", "params": {"axis": name, "at": round(c, 1)}})
    msgs = []
    for m in plan["explanation_messages"]:
        if m["key"] == "split.cut":
            msgs.append(cut_msg)
        elif turned and m["key"] == "split.dovetail":
            # Check if the dovetail slide axis in part coordinates is still axis-aligned; if tilted, say "along the cut".
            run_rot = np.eye(3)["xyz".index(m["params"]["axis"])]
            run_part = run_rot @ r
            if float(np.max(np.abs(run_part))) > 0.999:
                msgs.append({"key": "split.dovetail", "params": {"axis": "xyz"[int(np.argmax(np.abs(run_part)))], "gap": m["params"]["gap"]}})
            else:
                msgs.append({"key": "split.dovetail_turned", "params": {"gap": m["params"]["gap"]}})
        else:
            msgs.append(m)
    plan["angle"] = round(ang, 1)
    plan["normal"] = [round(float(x), 6) for x in n]
    plan["explanation_messages"] = msgs
    plan["explanation"] = story(msgs)
    return plan
