"""Quick print (T-773): a good enough orientation and wall count from the shape alone.

Nobody said where the part is held or what pulls on it, so nothing here is a safety number. Instead:

1. guess where the part is held (screw holes first, then the biggest flat outer faces);
2. push on the places furthest from there, along every axis and both ways;
3. for each build direction ask how much of the strength it could have had it keeps, in the push where it does
   worst: the direction with the least bad worst case wins, weighed against how easily it prints;
4. add walls until one more costs much plastic for little strength.

``sure``: whether the answer depends on the guess. When the likely holds all lead to (nearly) the same direction
it doesn't matter which is right; when they don't and none stands out, the app asks the user.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from . import progress
from .mesh import Mesh
from .profile import Profile

CARRIES = ("unsure", "nothing", "light", "heavy")
GRID_VOXELS = 4_000  # only compares directions with each other: a coarse grid is enough
WORST_CUBES = 1_500  # the most stressed cubes decide where it breaks: the rest needn't be turned every way
MAX_GUESSES = 3
FLAT_SHARE = 0.04  # a flat face smaller than this share of the surface isn't what a part is mounted on
SCREW_MM = (2.0, 9.0)  # holes a screw goes through
KEEP_SHARE = 0.8  # a direction that keeps this share of the best one's strength is as good
RARE_PUSH = 6.0  # a push the part takes this many times better than its worst one doesn't decide anything
RATIO_WEIGHT = {"strong": 1.5, "balanced": 1.0, "quality": 0.4, "fast": 0.4, "light": 0.4}  # as api STRENGTH_RATIO_WEIGHT
# One more wall must bring at least this much strength per plastic (both as shares), by what the part carries.
WALL_GAIN = {"light": 1.0, "unsure": 0.7, "heavy": 0.45}
# A part whose worst push breaks it above this doesn't need a rib. Tried on nine parts: below it a rib gained 13 to 74 %
# in that push, above it (tray, drawer handle, pegboard hook) next to nothing.
WEAK_KG = 30.0
MAX_WALLS = {"light": 4, "unsure": 6, "heavy": 8}


def uses_strength(goal: str, carry: str) -> bool:
    """Strong always looks at strength (that is what was asked for); the others only for something heavy."""
    return (goal == "strong" and carry != "nothing") or carry == "heavy"


def hold_guesses(mesh: Mesh, region: np.ndarray, infos: list[dict]) -> list[dict]:
    """Where the part is probably held, the likeliest first: [{id, kind: holes | face, regions, sure}].
    Two or more screw holes side by side are what a part is screwed on with: that one is ``sure``."""
    from .regions import outer_regions

    out = []
    holes = [r for r in infos if r["kind"] == "hole" and SCREW_MM[0] <= r["hole_diameter"] <= SCREW_MM[1]]
    groups: list[list[dict]] = []
    for r in sorted(holes, key=lambda r: r["id"]):
        axis = _hole_axis(mesh, region, r["id"])
        for g in groups:
            if abs(np.dot(g[0]["axis"], axis)) > 0.98 and abs(g[0]["hole_diameter"] / r["hole_diameter"] - 1) < 0.15:
                g.append({**r, "axis": axis})
                break
        else:
            groups.append([{**r, "axis": axis}])
    # A long row of equal holes is a grid or a vent, not a mount.
    groups = [g for g in groups if len(g) <= 8]
    for g in sorted(groups, key=lambda g: -len(g))[:2]:
        out.append({"kind": "holes", "regions": [r["id"] for r in g], "sure": len(g) >= 2 and len(groups) == 1})

    outer = set(outer_regions(mesh, region).tolist())
    total = sum(r["area_mm2"] for r in infos)
    flats = [r for r in infos if r["kind"] == "flat" and r["id"] in outer and r["area_mm2"] >= FLAT_SHARE * total]
    flats.sort(key=lambda r: -r["area_mm2"])
    out += [{"kind": "face", "regions": [r["id"]], "sure": False} for r in flats[: MAX_GUESSES]]
    out = out[:MAX_GUESSES]
    for i, g in enumerate(out):
        g["id"] = i
    return out


def _hole_axis(mesh: Mesh, region: np.ndarray, rid: int) -> np.ndarray:
    """The direction a hole runs: the one its wall's normals never point along."""
    normals, areas = mesh.normals_and_areas()
    sel = region == rid
    n = normals[sel]
    return np.linalg.eigh((n * areas[sel, None]).T @ n)[1][:, 0]


def _far_spots(mesh: Mesh, region: np.ndarray, held: list[int]) -> list[np.ndarray]:
    """Two places to push: the surface furthest from the hold, and the one furthest from both."""
    tris = mesh.triangles
    pts = np.unique(np.round(np.vstack([tris.reshape(-1, 3), tris.mean(axis=1)]), 3), axis=0)
    if len(pts) > 20_000:
        pts = pts[np.linspace(0, len(pts) - 1, 20_000).astype(int)]
    sel = np.isin(region, held)
    hold = tris[sel].reshape(-1, 3).mean(axis=0)
    d = np.linalg.norm(pts - hold, axis=1)
    first = pts[int(np.argmax(d))]
    second = pts[int(np.argmax(np.minimum(d, np.linalg.norm(pts - first, axis=1))))]
    return [first, second]


def _pushes(mesh: Mesh, region: np.ndarray, held: list[int], model, concentration) -> list:
    """The load cases for one hold: 1 kg at each far spot along x, y and z. The other way round, and any size, follow
    by arithmetic (the solve is linear). No case when the grid can't show the hold or a spot."""
    from .strength import prepare

    radius = 0.06 * float(np.linalg.norm(np.ptp(mesh.triangles.reshape(-1, 3), axis=0)))
    # Both spots in one go (finding the cubes under the held faces is the slow part), told apart by their direction.
    loads = [{"region": r, "kind": "fixed"} for r in held]
    loads += [{"kind": "force", "kg": 1.0, "direction": d, "points": [spot.tolist()], "radius": radius}
              for spot, d in zip(_far_spots(mesh, region, held), ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]))]
    try:
        case = prepare(mesh, region, loads, model=model, concentration=concentration)
    except ValueError:  # too small for the grid, or not connected at this resolution
        return []
    if case.ignore.all():
        return []
    out = []
    for spot in range(2):
        size = case.forces[:, spot]
        if not size.any():
            continue
        for axis in range(3):
            forces = np.zeros_like(case.forces)
            forces[:, axis] = size
            out.append(replace(case, forces=forces))
    return out


def _push_strength(cases: list, ups: np.ndarray, profile: Profile, shells) -> np.ndarray:
    """How much each push may grow before the part breaks, per build direction: (pushes both ways, directions).
    Direction-free solves as in strength.orientation_safety, all on one matrix: only the forces differ."""
    import scipy.sparse.linalg as spla

    from .fea import Material, _stiffness_free, element_stress, prolongation, two_level_preconditioner, voigt_tensor
    from .strength import element_scale, material_for

    mat = material_for(profile)
    iso = Material(mat.e_xy, mat.e_xy, mat.nu_xy, mat.nu_xy)
    c = iso.stiffness_print_frame()
    model = cases[0].model
    scale = element_scale(model, None, shells, profile)
    free = np.repeat(~cases[0].fixed, 3)
    k = _stiffness_free(model, c, scale, free)
    m = two_level_preconditioner(k, prolongation(model)[free])
    use = ~cases[0].ignore
    allow = np.maximum(scale[use], 1e-3)
    rows = []
    for case in cases:
        u = np.zeros(len(free))
        u[free] = spla.cg(k, case.forces.ravel()[free], rtol=1e-3, maxiter=500, M=m)[0]
        s = voigt_tensor(element_stress(model, c, scale, u.reshape(-1, 3))[use]) / allow[:, None, None]
        # As strength.failure_indices, for every direction at once; only the layers' tension depends on the sign.
        dev = s - np.trace(s, axis1=1, axis2=2)[:, None, None] / 3 * np.eye(3)
        size = np.sqrt((s**2).sum(axis=(1, 2)))
        plane = float(np.sqrt(1.5 * (dev**2).sum(axis=(1, 2))).max(initial=0)) / mat.strength_xy
        s = s[np.argsort(-size)[:WORST_CUBES]]
        pull = s @ ups.T  # (cubes, 3, directions)
        normal = np.einsum("eid,di->ed", pull, ups)
        shear2 = np.maximum((pull**2).sum(axis=1) - normal**2, 0)
        for sign in (1.0, -1.0):
            layers = np.sqrt(np.maximum(sign * normal, 0) ** 2 + shear2).max(axis=0, initial=0) / mat.strength_z
            rows.append(1 / np.maximum(np.maximum(layers, plane), 1e-12))
    return np.array(rows)


def kept_strength(strength: np.ndarray) -> np.ndarray:
    """Per build direction, the share of the best direction's strength it keeps, in the push where it does worst.
    Pushes the part takes far better than its weakest one never break it, so they don't count."""
    best = strength.max(axis=1)
    counts = best <= RARE_PUSH * best.min()
    return (strength[counts] / best[counts, None]).min(axis=0)


def plan(mesh: Mesh, region: np.ndarray, infos: list[dict], profile: Profile, settings, *, goal: str = "strong",
         carry: str = "unsure", hold: dict | None = None, shells=None, grams=None) -> dict:
    """The build direction and walls for ``goal`` when strength counts. ``hold``: what the user answered:
    {"guess": id}, {"regions": [ids]} or {"any": True} ("not sure": good for all the guesses). ``settings``: the
    OrientationSettings, ``shells``: the goal's usual recipe, ``grams(model, up, shells)``: plastic in the part.

    Returns {ask: True, guesses} when the user has to say where it's held; else {ask: False, up, walls, kept (share of
    the strongest direction's strength this one keeps), gain (how many times what it holds lying as it came), hold, weak ({point, voxel_mm}: where the worst push stresses it
    most, part coordinates; None for a part that is sturdy anyway), guesses}; ``up`` None when strength can't be compared
    (nothing flat to hold it by, or too thin for the grid)."""
    from .corners import corner_concentration
    from .fea import build_model
    from .orientation import candidate_directions, evaluate, find_orientations
    from .voxel import voxelize

    progress.report(0.0, "Finding likely loads")
    guesses = hold_guesses(mesh, region, infos)
    picked = _picked(guesses, hold)
    out = {"ask": False, "up": None, "walls": None, "kept": None, "gain": None, "hold": None, "weak": None, "guesses": guesses}
    if not picked:
        return out
    model = build_model(voxelize(mesh, GRID_VOXELS, partial=True))
    concentration = corner_concentration(mesh, region, model)

    poses = find_orientations(mesh, settings, top=8)
    n_easy = len(poses)
    # The last one is the part as it came, so the app can say what turning it brings.
    ups = np.vstack([[r.up for r in poses], candidate_directions(mesh, settings), [[0.0, 0.0, 1.0]]])
    kept, tried, held = [], [], []
    for i, g in enumerate(picked):
        progress.report(0.1 + 0.6 * i / len(picked), "Trying likely loads")
        cases = _pushes(mesh, region, g["regions"], model, concentration)
        if cases:
            strength = _push_strength(cases, ups, profile, shells)
            kept.append(kept_strength(strength))
            tried.append((cases, strength))
            held.append(g)
    if not kept:
        return out
    share = np.array(kept)  # (guesses, directions)
    loaded = share[:, -1]

    # The strongest directions join the easy ones, scored for printing the same way.
    rows = list(range(n_easy))
    for s in [*share, share.min(axis=0)]:
        rows += [int(j) for j in np.argsort(-s)[:2] if j not in rows]
    scored = {j: (poses[j] if j < n_easy else evaluate(mesh, ups[j], settings)) for j in rows}
    ease = np.array([scored[j].score for j in rows])
    share = share[:, rows]
    weight = RATIO_WEIGHT.get(goal, 1.0)

    def choose(s: np.ndarray) -> int:
        return int(np.argmin(ease + weight * np.log2(s.max() / np.maximum(s, 1e-9))))

    first = choose(share[0])
    # Does it matter which guess is right? Compare what the first answer keeps under each of the others.
    agree = all(s[first] >= KEEP_SHARE * s[choose(s)] for s in share)
    if hold is None and not agree and not held[0]["sure"]:
        return {**out, "ask": True, "guesses": held}
    all_of_them = bool(hold and hold.get("any"))
    k = choose(share.min(axis=0)) if all_of_them else first
    level = share.min(axis=0) if all_of_them else share[0]
    up = ups[rows[k]]

    progress.report(0.75, "Trying walls")
    cases, strength = tried[0]
    walls, weak = wall_count(cases, strength[:, rows[k]], up, profile, shells, carry if carry in WALL_GAIN else "unsure",
                             lambda sh: grams(model, up, sh))
    progress.report(1.0, "Trying walls")
    if strength[:, rows[k]].min() > WEAK_KG:
        weak = None
    as_loaded = loaded.min() if all_of_them else loaded[0]
    return {**out, "up": up.tolist(), "walls": walls, "kept": float(min(level[k] / max(level.max(), 1e-9), 1.0)),
            "gain": float(level[k] / max(as_loaded, 1e-9)),
            "hold": None if all_of_them else held[0], "weak": weak, "guesses": held}


def _picked(guesses: list[dict], hold: dict | None) -> list[dict]:
    """The holds to try: all the guesses, or only what the user answered."""
    if hold and hold.get("regions"):
        return [{"id": None, "kind": "picked", "regions": [int(r) for r in hold["regions"]], "sure": True}]
    if hold and hold.get("guess") is not None:
        return [g for g in guesses if g["id"] == hold["guess"]]
    return guesses


def wall_count(cases: list, strength: np.ndarray, up, profile: Profile, shells, carry: str, grams) -> tuple[int, dict]:
    """Walls from the goal's usual number up, until one more brings less strength than WALL_GAIN asks per plastic.
    Tried on the push the part takes worst this way up. Also returns where that push stresses it most."""
    from .strength import evaluate

    worst = int(np.argmin(strength))
    case, sign = cases[worst // 2], 1.0 if worst % 2 == 0 else -1.0
    case = replace(case, forces=sign * case.forces)
    cache: dict = {}
    weak = {"point": None, "voxel_mm": float(case.model.grid.h)}

    def measure(walls: int, x0=None):
        sh = replace(shells, walls=walls)
        r = evaluate(case, up, profile, sh, x0=x0, rtol=1e-3, precond_cache=cache, geometry_checks=False)
        weak["point"] = r["critical_point"]
        return r["safety_factor"], grams(sh), r["u"]

    walls = 2 if carry == "light" else shells.walls
    sf, g, u = measure(walls)
    while walls < MAX_WALLS[carry]:
        sf2, g2, u = measure(walls + 1, u)
        more = g2 / g - 1
        if more < 0.005 or (sf2 / sf - 1) / more < WALL_GAIN[carry]:  # full already, or not worth its plastic
            break
        walls, sf, g = walls + 1, sf2, g2
    return walls, weak
