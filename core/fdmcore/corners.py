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
that range: smaller radii go on from r/d = 0.03 by theory (``corner_kt``), larger ones take r/d = 0.3 (a rounder
corner still helps, but the data stop there). A "sharp" corner as printed is rounded by the line itself: about half a line width
(``SHARP_RADIUS_MM``). ``d`` is the thinner wall across it (on the grid); the step is how far the corner's
other face runs on from the corner (on the mesh: the grid would turn a fine staircase into coarse steps),
and ``D`` = ``d`` + 2 × step, at most 3 × ``d`` (the charts' widest shoulder).

That chart is for bending with the step on both sides of the wall. How much a corner really concentrates also
depends on how the wall is loaded and what it meets (T-785): in CalculiX a 4 mm wall with a 0.2 mm corner has Kt 2.5 in
bending, 3.1 when the step is on one side only (a shelf on a back plate), 4.1 when the other wall carries the bending
on (a free L) and 3.4 when it is pulled. The grid tells which it is: the stress in the middle of the wall, and on the
other wall (``Concentration.factor``).

The charts are for a square step. A gentler bend concentrates less, but not by much: in CalculiX a corner of θ = 60 / 45
/ 30° keeps about 0.96 / 0.87 / 0.67 of a square one's Kt − 1, bent or pulled: √(sin θ) (T-785; scaling Kt by the strength
of Williams' singularity, as before, gave less than half at 30°). Sharper than the charts go, the stress grows as
r^(λ−1), with λ from Williams, "Stress singularities resulting from various boundary conditions in angular corners of
plates in extension", J. Appl. Mech. 19 (1952) 526–528 (λ = 0.5445 for a square inside corner, 1 for a flat face).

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
NEAR, FAR, MIDDLE, OTHER_NEAR, OTHER_FAR = range(5)  # the readings of a corner (``Concentration``)
# How much of Pilkey's Kt − 1 a corner really has, by how its wall is loaded: fits to CalculiX runs of sharp and rounded
# steps (r/d 0.03–0.3, D/d 1.5–3; research/calculix_check.md), which Pilkey's bending chart matches within 15 %.
BOTH_BENT = 1.1  # a step on both sides of the wall, as in the chart
FLUSH_BENT = 1.6  # on one side, the back runs on flat: a shelf on a back plate
TURNED = 2.1  # the other wall carries the same bending on, as in a free L
BOTH_PULLED = 1.75
FLUSH_PULLED = 1.0
# A narrow post on a base that is wider all round (a pin, a stem), round or square: the stress spreads out two ways.
POST_BENT = 1.0
POST_PULLED = 1.15
POST_WIDTH = 1.25  # as wide as this many times its thickness at most
SHORT_BENT = 1.15  # a neck too short for two readings: its middle has less bending than its root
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
    c4 = np.where(low, -0.405 + 0.249 * s + 0.200 * x, -2.558 + 3.046 * s - 0.701 * x)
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


def corner_kt(d, big, r, bend_deg=90.0):
    """``shoulder_kt`` for a bend of ``bend_deg``, also for sharper corners than the charts cover (r/d under 0.03:
    0.2 mm on a wall over 7 mm thick), see the module docstring."""
    square = shoulder_kt(d, big, r) - 1
    share = np.sqrt(np.sin(np.radians(np.clip(bend_deg, 0.0, 90.0))))
    sharper = np.maximum(R_OVER_D[0] * np.asarray(d, float) / np.maximum(r, 1e-9), 1.0)
    out = np.where(square > 0, (1 + square * share) * sharper ** (1 - williams_lambda(bend_deg)), 1.0)
    return float(out) if out.ndim == 0 else out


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
    Kt × the wall's nominal stress at the corner. Pilkey's nominal is the beam stress 6M/(t·d²) at the
    root; near the corner the stress isn't beam-like yet (on a 4 mm L the surface a cube from the corner
    reads 0.7 × it), so it is read on the wall's surface one and two wall thicknesses out (``NEAR``,
    ``FAR``; closer on a short neck, always twice as far for ``FAR``) and carried back to the corner in a
    straight line, as the bending moment runs along a wall. The readings in the wall's ``MIDDLE`` and on the
    corner's ``OTHER`` wall say how it is loaded, which decides how much Kt is (``factor``, T-785)."""
    target: np.ndarray  # (k,)
    cubes: np.ndarray  # (k, 5, m) the cubes each reading (NEAR … OTHER_FAR) is the mean of
    kt: np.ndarray  # Pilkey's, for bending with a step on both sides
    both: np.ndarray  # does the step run past the wall's back too?
    slack: np.ndarray  # the share of its surface stress a wall in pure bending shows in its middle cubes
    meets: np.ndarray  # does the other wall run on far enough to read its own stress?
    short: np.ndarray  # a neck with room for one reading only
    post: np.ndarray  # a narrow post on a wider base, not a wall
    # Zoom boxes: where each reading should be taken, flagged where the box has no cube there (it ends close
    # to the corner), the reading a coarser run gives there instead (NaN: read the grid after all), and the
    # factor as that run sees it.
    at: np.ndarray | None = None  # (k, 5, 3)
    off: np.ndarray | None = None  # (k, 5)
    value: np.ndarray | None = None
    fixed_factor: np.ndarray | None = None

    def _nominal(self, read: np.ndarray, near: int = 0) -> np.ndarray:
        return np.maximum(2 * read[:, near] - read[:, near + 1], read[:, near])

    def factor(self, read: np.ndarray) -> np.ndarray:
        """Kt for the way each wall is loaded, from the ``material`` readings (k, 5): see ``BOTH_BENT`` …"""
        nominal = np.maximum(self._nominal(read), 1e-12)
        pulled = np.clip((read[:, MIDDLE] / nominal - self.slack) / (1 - self.slack), 0, 1)
        other = np.where(self.meets, np.clip(self._nominal(read, OTHER_NEAR) / nominal, 0, 1), 0.0) ** 2
        bent = np.where(self.post, POST_BENT, np.where(self.both, BOTH_BENT, FLUSH_BENT))
        bent = bent + (TURNED - bent) * other
        pull = np.where(self.post, POST_PULLED, np.where(self.both, BOTH_PULLED, FLUSH_PULLED))
        root = np.where(self.short, SHORT_BENT, 1.0)
        return (1 + (self.kt - 1) * bent) * root * (1 - pulled) + (1 + (self.kt - 1) * pull) * pulled

    def apply(self, fi: np.ndarray, material: np.ndarray, replace: bool = False) -> np.ndarray:
        """``fi`` with the corners raised; the grid's own corner reading stays where it is higher already.
        ``material``: the failure index for the plastic itself (von Mises), which says how the walls are loaded.
        ``replace``: the corner cubes take Kt × nominal whatever they read themselves (zoom boxes: in small
        cubes a sharp corner's own reading keeps rising as the cubes shrink, Williams' singularity)."""
        out = fi.copy()
        read = fi[self.cubes].mean(axis=2)
        if self.value is not None:
            read = np.where(np.isnan(self.value), read, self.value)
        factor = self.fixed_factor if self.fixed_factor is not None else self.factor(material[self.cubes].mean(axis=2))
        if replace:
            out[self.target] = 0.0
        np.maximum.at(out, self.target, factor * self._nominal(read))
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
    targets, found = [], []
    for p1, p2, n1, n2, t1, t2, radius, bend, steps in corners:
        off = (1.5 * g.h + radius)[:, None]
        sides = ((p1, n1, t1, p2, n2), (p2, n2, t2, p1, n1))

        def readings(pa, na, ta):
            """A wall's thickness and where to read its stress: near, far, in its middle; is there room?"""
            d = _extent(model, pa + ta * off - na * inside, na, most)
            # Beside the corner of a slanted wall the line across runs on into the part it stands on: a little
            # further along it doesn't.
            for further in (0.25, 0.5):
                there = _extent(model, pa + ta * (off + further * d[:, None]) - na * inside, na, most)
                d = np.where(there > 0, np.minimum(d, there), d)
            # The nominal stress (see Concentration): the wall's surface one and two thicknesses out, or
            # closer where the wall ends sooner.
            wall = np.maximum(d, g.h)
            run = _wall_run(whole or g, pa, ta, na, (FAR_WALLS + END_WALLS) * wall)
            reach_far = np.minimum(FAR_WALLS * wall, run - END_WALLS * wall)
            # Closer to a corner than half the wall's thickness a reading holds the corner's own peak: on a
            # neck without room for two readings further out, one in its middle.
            short = reach_far < 2 * NEAR_WALLS * wall
            reach_near = np.where(short, np.maximum(run / 2, NEAR_WALLS * wall), reach_far / 2)
            # On the surface itself: the nearest cube is then the outermost, where bending is highest. On a
            # slanted wall that is a staircase, whose notches read high and tips low: the mean of a stretch.
            near = pa + ta * reach_near[:, None]
            far = pa + ta * np.where(short, reach_near, reach_far)[:, None]
            return d, np.stack([near, far, near - na * (wall / 2)[:, None]], axis=1), short

        read = [readings(*side[:3]) for side in sides]
        # Each wall's own cubes at the corner take its own factor times its own nominal stress: d across the
        # wall a little way along it, the step how far the corner's other face runs on (or, for a fillet, D
        # across the same way inside the other wall). The wall that bends has the stress; the other's
        # reading stays small.
        for side, (pa, na, ta, pb, nb) in enumerate(sides):
            d, points, short = read[side]
            _, others, ends_soon = read[1 - side]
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
            both = _solid_at(whole or g, pa - na * (d + g.h)[:, None] - ta * inside)
            at = np.concatenate([points, others[:, :2]], axis=1)[hit]
            along = np.concatenate([np.repeat(ta[:, None], 3, axis=1), np.repeat(sides[1 - side][2][:, None], 2, axis=1)], axis=1)[hit]
            _, mid = tree.query(at)
            gone = np.linalg.norm(centres[mid] - at, axis=2) > g.h
            away, cubes = tree.query(at[:, :, None] + along[:, :, None] * (SPREAD_CUBES * g.h)[None, None, :, None])
            cubes = np.where(away > g.h, mid[:, :, None], cubes)
            for a, b in ((FAR, NEAR), (OTHER_FAR, OTHER_NEAR)):
                cubes[:, a] = np.where(gone[:, a, None], cubes[:, b], cubes[:, a])
            edge = np.cross(ta, na)[hit]
            width = _extent(model, (pa + ta * off - na * inside)[hit], edge, most)
            base = _extent(model, (pa - ta * inside - na * inside)[hit], edge, most)
            post = both[hit] & (width <= POST_WIDTH * d[hit]) & (base > width + 2 * g.h)
            slack = np.minimum(g.h / np.maximum(d[hit], g.h), 0.5)
            reach = np.maximum(g.h, radius[hit] + 0.5 * g.h)
            for k, near in enumerate(tree.query_ball_point(pa[hit], reach)):
                near = np.asarray(near, dtype=int)
                near = near[(centres[near] - pa[hit[k]]) @ ta[hit[k]] >= -0.5 * g.h]  # this wall's side of the corner
                targets.append(near)
                found.extend([(cubes[k], kt[hit[k]], both[hit[k]], slack[k], not ends_soon[hit[k]], short[hit[k]], post[k], at[k], gone[k])] * len(near))
    if not found:
        return None
    cubes, kt, both, slack, meets, short, post, at, gone = (np.array(x) for x in zip(*found))
    return Concentration(np.concatenate(targets), cubes, kt, both, slack, meets, short, post, *((at, gone) if whole is not None else ()))
