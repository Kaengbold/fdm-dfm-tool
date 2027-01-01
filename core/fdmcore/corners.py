"""Stress concentration at inside corners for the whole-part grid (T-723).

Where a thinner wall meets a thicker one, bending stress peaks in the inside corner: the sharper the
corner, the higher. The voxel grid can't see that. On a T-shaped shoulder (4 mm wall on a 12 mm base,
bent at its root) the grid reads 0.9–1.0 × the plain beam stress at 0.5–0.6 mm cubes and 0.9–1.2 × at
0.4 mm, whether the corner is sharp or rounded with r = 0.5…3 mm (research/quick_vs_gcode_strength.md,
"Inside corners"). So the grid reads about the nominal stress: the corner's factor is missing, not
counted twice (up to about a fifth on the finest grids).

The factor is the elastic stress concentration of a stepped flat bar with shoulder fillets in bending,
Pilkey, *Formulas for Stress, Strain, and Structural Matrices*, 2nd ed. (Wiley 2005): the curve fit to
Peterson's charts (photoelastic data of Leven and Hartman, 1951; r/d 0.03–0.3). It is only used inside
that range: smaller radii take r/d = 0.03, larger ones r/d = 0.3 (a rounder corner still helps, but the
data stop there). A "sharp" corner as printed is rounded by the line itself: about half a line width
(``SHARP_RADIUS_MM``). ``d`` is the thinner wall across it (on the grid); the step is how far the corner's
other face runs on from the corner (on the mesh: the grid would turn a fine staircase into coarse steps),
and ``D`` = ``d`` + 2 × step, at most 3 × ``d`` (the charts' widest shoulder).

The charts are for a square step. A gentler bend concentrates less: near a corner the stress grows as
r^(λ−1), with λ from Williams, "Stress singularities resulting from various boundary conditions in angular
corners of plates in extension", J. Appl. Mech. 19 (1952) 526–528 (λ = 0.5445 for a square inside corner,
1 for a flat face). So a bend of θ takes Kt^((1−λ(θ))/(1−λ(90°))).

Steps no taller than a printed line are left out: printed test bars carry the same layer and line steps
on every face, so the measured strengths already include them, and slopes in design changes are built
from 0.5 mm slabs (``features.THICKEN_STEP_MM``) that print as that same staircase.

Zoom boxes (T-719) use it too, and there the corner cubes take Kt × nominal whatever they read: at a sharp
corner the elastic stress is singular (Williams), so in smaller cubes their own reading keeps rising and
never settles (a sharp L read 4.4 / 3.9 / 3.4 × safe at 0.5 / 0.33 / 0.25 mm cubes without it; with it 2.35–2.45,
a whole-part run on 0.5 mm cubes 2.21). A box ends close to its corner, so the wall's nominal stress one or two
wall thicknesses out comes from the coarse run where the box has no cube there (zoom._coarse_readings). It applies to every way to break, as the stress itself is higher there; elsewhere it is 1.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .fea import Model
from .mesh import Mesh
from .voxel import VoxelGrid

SHARP_RADIUS_MM = 0.2  # an inside corner as printed: half of a 0.4 mm line
R_OVER_D = (0.03, 0.3)  # the range of the photoelastic data behind the fit
MAX_STEP = 3.0  # D/d of the widest shoulder in the charts
H_OVER_R = 20.0  # the tallest step the fit covers, in fillet radii
MIN_ANGLE_DEG = 30.0  # sharper bends than this are inside corners (features.concave_edges)
MIN_STEP_MM = 0.6  # smaller steps are the surface's own texture (see above)
FAR_WALLS = 2.0  # the nominal stress is read this many wall thicknesses out, and half as far ...
NEAR_WALLS = 0.5  # no reading closer to the corner than this
END_WALLS = 0.5  # ... but this far short of where the wall ends (see ``_wall_run``)
SPREAD_CUBES = np.linspace(-1.5, 1.5, 7)  # each reading is the mean over this stretch of wall, in cubes


def shoulder_kt(d, big, r):
    """Elastic stress concentration of a stepped flat bar with shoulder fillets in bending (Pilkey 2005):
    thinner part ``d``, thicker ``big`` (D), fillet radius ``r``, nominal stress 6M/(t·d²). Numbers or arrays."""
    d, big, r = np.broadcast_arrays(*(np.asarray(v, float) for v in (d, big, r)))
    ok = (d > 0) & (big > d)
    d_ = np.where(ok, d, 1.0)
    big = np.minimum(np.where(ok, big, 2.0), MAX_STEP * d_)
    r = np.clip(r, R_OVER_D[0] * d_, R_OVER_D[1] * d_)
    # The fit holds for h/r up to 20. A taller step is taken as that tall (D = d + 40 r), not h/r alone
    # clipped: that left 2h/D outside the fit's pairs, and a neck made wider read a higher factor (T-751).
    h = np.minimum((big - d_) / 2, H_OVER_R * r)
    big = d_ + 2 * h
    x = np.maximum(h / r, 0.1)
    s = np.sqrt(x)
    low = x <= 2.0
    c1 = np.where(low, 1.006 + 0.967 * s + 0.013 * x, 1.058 + 1.002 * s - 0.038 * x)
    c2 = np.where(low, -0.270 - 2.372 * s + 0.708 * x, -3.652 + 1.639 * s - 0.436 * x)
    c3 = np.where(low, 0.662 + 1.157 * s - 0.908 * x, 6.170 - 5.687 * s + 1.175 * x)
    c4 = np.where(low, -0.405 + 0.249 * s - 0.200 * x, -2.558 + 3.046 * s - 0.701 * x)
    q = 2 * h / big
    kt = np.where(ok, np.maximum(1.0, c1 + c2 * q + c3 * q * q + c4 * q ** 3), 1.0)
    return float(kt) if kt.ndim == 0 else kt


def williams_lambda(bend_deg):
    """Williams' (1952) symmetric eigenvalue for an inside corner of the given bend (90°: a square step):
    the root in (0.5, 1) of λ·sin 2α + sin 2αλ = 0, with 2α the angle through the material. Numbers or arrays."""
    a2 = np.radians(180.0 + np.clip(np.asarray(bend_deg, float), 1.0, 179.0))
    f = lambda lam: lam * np.sin(a2) + np.sin(a2 * lam)  # noqa: E731
    lo, hi = np.full(a2.shape, 0.5), np.full(a2.shape, 0.9999)
    flo = f(lo)
    for _ in range(50):  # bisection: f changes sign once in the range
        mid = (lo + hi) / 2
        same = np.sign(f(mid)) == np.sign(flo)
        lo, hi = np.where(same, mid, lo), np.where(same, hi, mid)
    lam = (lo + hi) / 2
    return float(lam) if lam.ndim == 0 else lam


LAMBDA_SQUARE = williams_lambda(90.0)


def corner_kt(d, big, r, bend_deg=90.0):
    """``shoulder_kt`` for a bend of ``bend_deg`` (Williams' exponent, see the module docstring)."""
    return shoulder_kt(d, big, r) ** ((1 - williams_lambda(bend_deg)) / (1 - LAMBDA_SQUARE))


def _solid_at(g: VoxelGrid, pts: np.ndarray) -> np.ndarray:
    """Whether each point (…, 3) lies in a cube of the part."""
    idx = np.floor((pts - g.origin) / g.h).astype(int)
    ok = np.all((idx >= 0) & (idx < np.array(g.solid.shape)), axis=-1)
    out = np.zeros(ok.shape, dtype=bool)
    out[ok] = g.solid[tuple(idx[ok].T)]
    return out


def _extent(model: Model, point: np.ndarray, axis: np.ndarray, most: float) -> np.ndarray:
    """How far the part reaches through each ``point`` along ±``axis`` (0 where the point is outside)."""
    g = model.grid
    step = g.h / 2
    n = int(np.ceil(most / step))
    t = np.arange(1, n + 1) * step
    total = np.zeros(len(point))
    for sign in (1, -1):
        run = np.cumprod(_solid_at(g, point[:, None, :] + sign * axis[:, None, :] * t[None, :, None]), axis=1)
        total += run.sum(axis=1) * step
    return np.where(_solid_at(g, point), total + step, 0.0)


def _wall_run(g: VoxelGrid, at: np.ndarray, along: np.ndarray, normal: np.ndarray, most: np.ndarray) -> np.ndarray:
    """How far the wall's surface runs on from ``at`` in direction ``along``, up to ``most`` (per point):
    plastic just below it and air above it. It ends at a free end, and where a short neck meets the next
    thick part (T-782): a reading there is inside that part, not on the wall."""
    step = g.h / 2
    t = np.arange(1, int(np.ceil(float(most.max(initial=0)) / step)) + 1) * step
    line = at[:, None, :] + along[:, None, :] * t[None, :, None]
    # A cube the surface runs through reaches up to one cube above it, its corner further on a slanted wall.
    cube = (np.abs(normal).sum(axis=1)[:, None] * normal)[:, None, :] * g.h
    wall = _solid_at(g, line - 0.5 * cube) & ~_solid_at(g, line + 1.25 * cube)
    wall[:, t <= 1.01 * g.h] = True  # the corner's own cube is shared with the other face
    return np.minimum(np.cumprod(wall, axis=1).sum(axis=1) * step, most)


def _run(mesh: Mesh, region: np.ndarray | None, tri: np.ndarray, at: np.ndarray, along: np.ndarray) -> np.ndarray:
    """How far the flat face holding triangle ``tri`` runs on from ``at`` in direction ``along`` (the step of
    a corner on that face; with no regions, the triangle alone)."""
    out = np.zeros(len(tri))
    if region is None:
        verts = mesh.triangles[tri]
        return np.maximum(np.einsum("kvc,kc->k", verts - at[:, None], along), 0.0)
    ids = region[tri]
    for rid in np.unique(ids):
        k = np.flatnonzero(ids == rid)
        verts = mesh.triangles[region == rid].reshape(-1, 3)
        out[k] = np.maximum((verts[None] - at[k, None]) @ along[k][..., None], 0.0)[..., 0].max(axis=1) if len(k) * len(verts) < 4e6             else [float(np.max((verts - at[i]) @ along[i], initial=0.0)) for i in k]
    return out


def _corners(mesh: Mesh, region: np.ndarray | None, spacing: float) -> list[tuple]:
    """Inside corners, a tuple of arrays per kind: the corner on face 1 and on face 2 (the same point when
    sharp; a fillet's two ends), the face normals n1, n2, the directions t1, t2 along each face away from
    the corner, the radius, the bend in degrees and the step on face 2 and face 1 (None: measure on the grid).
    Points lie about ``spacing`` apart along each corner."""
    from .features import concave_edges, detect_features

    out = []
    edges = concave_edges(mesh, MIN_ANGLE_DEG)
    if edges:
        a, b = np.array([e["a"] for e in edges]), np.array([e["b"] for e in edges])
        count = np.maximum(np.ceil(np.linalg.norm(b - a, axis=1) / spacing), 1).astype(int)
        of = np.repeat(np.arange(len(edges)), count)  # each edge cut into pieces about ``spacing`` long
        share = (np.arange(len(of)) - np.repeat(np.cumsum(count) - count, count) + 0.5) / count[of]
        mid = a[of] + (b - a)[of] * share[:, None]
        get = lambda key: np.array([e[key] for e in edges])[of]  # noqa: E731
        n1, n2 = get("n1"), get("n2")
        bend = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", n1, n2), -1, 1)))
        t1, t2 = get("t1"), get("t2")
        steps = (_run(mesh, region, get("f2"), mid, t2), _run(mesh, region, get("f1"), mid, t1))
        out.append((mid, mid, n1, n2, t1, t2, np.full(len(mid), SHARP_RADIUS_MM), bend, steps))
    if region is None:
        return out
    normals, _ = mesh.normals_and_areas()
    centroids = mesh.triangles.mean(axis=1)
    for f in detect_features(mesh, region):
        if f["type"] != "rounded_edge":
            continue
        sel = np.flatnonzero(region == f["region"])
        axis = np.asarray(f["axis"], float)
        n, c = normals[sel], centroids[sel]
        # The arc's two ends, where it meets the two walls: its outermost facets around the axis.
        ref = n[0] - (n[0] @ axis) * axis
        ref /= max(np.linalg.norm(ref), 1e-12)
        ang = np.arctan2(n @ np.cross(axis, ref), n @ ref)
        i, j = int(np.argmin(ang)), int(np.argmax(ang))
        n1, n2 = n[i], n[j]
        t1, t2 = np.cross(axis, n1), np.cross(axis, n2)
        t1 = t1 * (np.sign((c[i] - c[j]) @ t1) or 1.0)  # along each wall, away from the corner
        t2 = t2 * (np.sign((c[j] - c[i]) @ t2) or 1.0)
        # An end facet leans half a facet away from the wall it meets: a few degrees, which over two wall
        # thicknesses lead a line along the wall out of its surface.
        facets = np.unique(np.round(ang, 4))
        if len(facets) > 1:
            lean = float(np.median(np.diff(facets))) / 2
            turn = lambda v, a: v * np.cos(a) + np.cross(axis, v) * np.sin(a)  # noqa: E731
            n1, t1, n2, t2 = turn(n1, -lean), turn(t1, -lean), turn(n2, lean), turn(t2, lean)
        bend = float(np.degrees(np.arccos(np.clip(n1 @ n2, -1, 1))))
        # Points along the first end, the whole length of the fillet, each with the other end beside it.
        reach = mesh.triangles[sel].reshape(-1, 3) @ axis
        along = np.arange(reach.min() + spacing / 2, reach.max(), spacing)
        p1 = c[i] + np.outer(along - c[i] @ axis, axis)
        chord = (c[j] - c[i]) - ((c[j] - c[i]) @ axis) * axis
        p2 = p1 + chord
        k = len(p1)
        rows = lambda v: np.repeat(np.asarray(v, float)[None], k, axis=0)  # noqa: E731
        out.append((p1, p2, rows(n1), rows(n2), rows(t1), rows(t2), np.full(k, float(f["radius"])), np.full(k, bend), None))
    return out


@dataclass(frozen=True)
class Concentration:
    """Inside corners on a grid: each ``target`` cube (in the corner, on its wall's side) reads at least
    ``kt`` × the wall's nominal stress at the corner. Pilkey's nominal is the beam stress 6M/(t·d²) at the
    root; near the corner the stress isn't beam-like yet (on a 4 mm L the surface a cube from the corner
    reads 0.7 × it), so it is read on the wall's surface one and two wall thicknesses out (``near``,
    ``far``; closer on a short neck, always twice as far for ``far``) and carried back to the corner in a
    straight line, as the bending moment runs along a wall."""
    target: np.ndarray  # (k,)
    near: np.ndarray  # (k, m) the cubes each reading is the mean of
    far: np.ndarray
    kt: np.ndarray
    # Zoom boxes: where each reading should be taken, flagged where the box has no cube there (it ends close
    # to the corner), and the reading a coarser run gives there instead (NaN: read the grid after all).
    near_at: np.ndarray | None = None
    far_at: np.ndarray | None = None
    near_off: np.ndarray | None = None
    far_off: np.ndarray | None = None
    near_value: np.ndarray | None = None
    far_value: np.ndarray | None = None

    def apply(self, fi: np.ndarray, replace: bool = False) -> np.ndarray:
        """``fi`` with the corners raised; the grid's own corner reading stays where it is higher already.
        ``replace``: the corner cubes take Kt × nominal whatever they read themselves (zoom boxes: in small
        cubes a sharp corner's own reading keeps rising as the cubes shrink, Williams' singularity)."""
        out = fi.copy()
        near, far = fi[self.near].mean(axis=1), fi[self.far].mean(axis=1)
        if self.near_value is not None:
            near = np.where(np.isnan(self.near_value), near, self.near_value)
        if self.far_value is not None:
            far = np.where(np.isnan(self.far_value), far, self.far_value)
        nominal = np.maximum(2 * near - far, near)
        if replace:
            out[self.target] = 0.0
        np.maximum.at(out, self.target, self.kt * nominal)
        return out


def corner_concentration(mesh: Mesh, region: np.ndarray | None, model: Model, whole: VoxelGrid | None = None) -> Concentration | None:
    """The inside corners of ``mesh`` on ``model``'s grid, or None without any that concentrate stress.
    ``whole`` (for a zoom box, which ends close to its corners: the whole part's coarser grid): also where
    each reading should be taken and whether the box has a cube there (``Concentration.near_at`` …), for
    the coarser run to fill in."""
    corners = _corners(mesh, region, model.grid.h / 2)
    if not corners:
        return None
    from scipy.spatial import cKDTree

    g = model.grid
    lo, hi = mesh.bounds()
    most = float(np.max(hi - lo))
    centres = g.centers(model.elems)
    tree = cKDTree(centres)
    inside = 0.75 * g.h
    targets, nears, fars, factors, where = [], [], [], [], []
    for p1, p2, n1, n2, t1, t2, radius, bend, steps in corners:
        off = (1.5 * g.h + radius)[:, None]
        # Each wall's own cubes at the corner take its own factor times its own nominal stress: d across the
        # wall a little way along it, the step how far the corner's other face runs on (or, for a fillet, D
        # across the same way inside the other wall). The wall that bends has the stress; the other's
        # reading stays small.
        for side, ((pa, na, ta), (pb, nb)) in enumerate((((p1, n1, t1), (p2, n2)), ((p2, n2, t2), (p1, n1)))):
            d = _extent(model, pa + ta * off - na * inside, na, most)
            if steps is None:
                big = _extent(model, pb - nb * inside - na * inside, na, most)
                step = (np.minimum(big, MAX_STEP * d) - d) / 2
            else:
                step = np.minimum(steps[side], (MAX_STEP - 1) / 2 * d)
                big = d + 2 * step
            kt = np.where((d > 0) & (step > MIN_STEP_MM), corner_kt(d, big, radius, bend), 1.0)
            hit = np.flatnonzero(kt > 1.0)
            if not len(hit):
                continue
            at, along, normal = pa[hit], ta[hit], na[hit]
            reach = np.maximum(g.h, radius[hit] + 0.5 * g.h)
            # The nominal stress (see Concentration): the wall's surface one and two thicknesses out, or
            # closer where the wall ends sooner.
            wall = np.maximum(d[hit], g.h)
            run = _wall_run(whole or g, at, along, normal, (FAR_WALLS + END_WALLS) * wall)
            reach_far = np.minimum(FAR_WALLS * wall, run - END_WALLS * wall)
            # Closer to a corner than half the wall's thickness a reading holds the corner's own peak: on a
            # neck without room for two readings further out, one in its middle.
            short = reach_far < 2 * NEAR_WALLS * wall
            reach_near = np.where(short, np.maximum(run / 2, NEAR_WALLS * wall), reach_far / 2)
            # On the surface itself: the nearest cube is then the outermost, where bending is highest. On a
            # slanted wall that is a staircase, whose notches read high and tips low: the mean of a stretch.
            near_at = at + along * reach_near[:, None]
            far_at = at + along * np.where(short, reach_near, reach_far)[:, None]
            stretch = along[:, None, :] * (SPREAD_CUBES * g.h)[None, :, None]

            def read(points):
                """The cubes around each point, and whether the grid has none there (they are then the point's own)."""
                _, mid = tree.query(points)
                off = np.linalg.norm(centres[mid] - points, axis=1) > g.h
                away, cubes = tree.query(points[:, None, :] + stretch)
                return np.where(away > g.h, mid[:, None], cubes), off

            near_cube, near_off = read(near_at)
            far_cube, gone = read(far_at)
            far_cube = np.where(gone[:, None], near_cube, far_cube)
            for k, near in enumerate(tree.query_ball_point(at, reach)):
                near = np.asarray(near, dtype=int)
                near = near[(centres[near] - at[k]) @ along[k] >= -0.5 * g.h]  # this wall's side of the corner
                targets.append(near)
                nears.append(np.repeat(near_cube[k][None], len(near), axis=0))
                fars.append(np.repeat(far_cube[k][None], len(near), axis=0))
                factors.append(np.full(len(near), kt[hit[k]]))
                if whole is not None:
                    where.append(np.repeat([[*near_at[k], *far_at[k], near_off[k], gone[k]]], len(near), axis=0))
    if not targets or not sum(len(t) for t in targets):
        return None
    out = Concentration(*(np.concatenate(x) for x in (targets, nears, fars, factors)))
    if whole is None:
        return out
    w = np.concatenate(where)
    return replace(out, near_at=w[:, :3], far_at=w[:, 3:6], near_off=w[:, 6] > 0, far_off=w[:, 7] > 0)
