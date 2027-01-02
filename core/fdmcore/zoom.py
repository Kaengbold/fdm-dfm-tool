"""Zoom boxes (T-719): after the strength run over the whole part, a fine solve in a small box around each
weak spot, its sides moved as the whole-part run says (submodelling, the usual way FEA looks closer at a
hot spot without solving the whole part fine).

The coarse run's cubes blur what a weak spot depends on: a 3-wall shell is one or two cubes, the
sparse infill behind it shares a cube with it, and a surface cube's stress is an average over its
depth. The box re-cuts just that region in cubes of about a line width (or finer), works out the
plastic in them the same way the whole-part run did (shells or the G-code), holds the box's sides
where the coarse run moved them and solves again. Cubes near the sides only carry the coarse
answer in (``MARGIN_CUBES``); the box reports what is inside.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Callable

import numpy as np

from .corners import Concentration, corner_concentration
from .surface import read_surface
from .fea import Model, build_model, element_stress, rotate_stiffness, solve, stiffness, surface_stress
from .mesh import Mesh
from .orientation import rotation_to_z
from .profile import Profile
from .strength import (G, SINGULAR_MM, SINGULAR_RINGS, LoadCase, Printed, _element_nodes, _load_faces, _loose_nodes, count_corners, left_out, load_direction,
                       load_elements, material_for, on_spots, point_indices, sample_nodes)
from .voxel import FILL_MIN, VoxelGrid, _fill, _solid, depth

HALF_MM = 3.0  # the reported box reaches at least this far each way from the weak spot
HALF_COARSE = 3  # ... and at least this many coarse cubes (a coarse cube's blur reaches that far)
MARGIN_CUBES = 2  # coarse cubes between the reported box and its sides moved by the coarse run
SPOTS = 3  # boxes at most
SPOT_SHARE = 0.7  # other weak spots get a box when the coarse run gives them this share of the worst index

# What the material is in each cube of a model: (scale, Printed or None, released strain or None),
# worked out the same way as for the whole-part run (shells or the G-code).
MaterialFn = Callable[[Model], tuple[np.ndarray, Printed | None, np.ndarray | None]]


@dataclass
class Box:
    case: LoadCase  # the box's cubes; ``fixed`` = sides moved by the coarse run, held faces
    inner: np.ndarray  # (E,) cubes in the reported box
    pick: np.ndarray  # (E,) index of each cube in ``material`` (whose grid reaches further, see ``make_box``)
    material: Model  # the box plus room around it, so walls and infill aren't cut off at the box's sides
    moved: np.ndarray  # (n_nodes, 3) displacement each node starts from: the coarse run's (0 where held)
    corners: Concentration | None = None  # inside corners in the box (corners.py), read as Kt × nominal


def spots(case: LoadCase, fi: np.ndarray, half: float, count: int = SPOTS, share: float = SPOT_SHARE) -> list[np.ndarray]:
    """Centres of the weakest places, at least two box sizes apart: the worst cube, then the next worst
    outside the boxes so far while it uses ``share`` of the worst one's strength."""
    grid = case.model.grid
    centres = grid.centers(case.model.elems)
    left = np.where(case.ignore, 0.0, fi)
    worst = left.max(initial=0)
    out = []
    while len(out) < count and worst > 0:
        i = int(np.argmax(left))
        if left[i] < share * worst:
            break
        out.append(centres[i])
        left[np.max(np.abs(centres - centres[i]), axis=1) <= 2 * half] = 0.0
    return out


def make_box(mesh: Mesh, region: np.ndarray, loads: list[dict], coarse: LoadCase, coarse_u: np.ndarray,
             centre: np.ndarray, half: float, h: float, room: float) -> Box | None:
    """A box of ``h`` mm cubes reaching ``half`` (+ the margin) each way from ``centre``. ``room``: how far
    past it the material is worked out (the deepest shell), so the box's sides don't look like surfaces."""
    lo_mesh, hi_mesh = mesh.bounds()
    margin = MARGIN_CUBES * coarse.model.grid.h
    lo = np.maximum(centre - half - margin, lo_mesh - h)
    hi = np.minimum(centre + half + margin, hi_mesh + h)
    # Room for the shells and for the band left out around a support just outside the box.
    pad = int(np.ceil(max(room, SINGULAR_MM + (SINGULAR_RINGS + 1) * h) / h)) + 1
    origin = lo - pad * h
    inner_shape = np.maximum(np.ceil((hi - lo) / h).astype(int), 1)
    shape = inner_shape + 2 * pad
    fill = _fill(mesh, origin, h, shape)
    solid = _solid(mesh, origin, h, shape) | (fill >= FILL_MIN)
    material = build_model(VoxelGrid(solid, origin, h, np.where(solid, fill, 0.0)))
    cut = tuple(slice(pad, pad + n) for n in inner_shape)
    grid = VoxelGrid(solid[cut], origin + pad * h, h, np.where(solid, fill, 0.0)[cut])
    if not grid.solid.any():
        return None
    model = build_model(grid)
    ids = np.full(solid.shape, -1)
    ids[tuple(material.elems.T)] = np.arange(len(material.elems))
    pick = ids[tuple((model.elems + pad).T)]

    nodes_at = np.argwhere(model.node_index >= 0)  # node ids follow this order
    pos = grid.origin + nodes_at * h
    side = ((nodes_at == 0) | (nodes_at == np.array(model.node_index.shape) - 1)).any(axis=1)
    fixed = side.copy()
    held = np.zeros(model.n_nodes, bool)
    forces = np.zeros((model.n_nodes, 3))
    normals, areas = mesh.normals_and_areas()
    elem_id = np.full(grid.solid.shape, -1)
    elem_id[tuple(model.elems.T)] = np.arange(len(model.elems))
    surface = (depth(grid.solid)[tuple(model.elems.T)] == 1) & ~_on_sides(model)  # cut sides aren't surface
    for load in loads:
        sel = _load_faces(mesh, region, load, h)
        elems = load_elements(mesh, _near(mesh, sel, grid), load, model, normals, elem_id, surface)
        if not len(elems):
            continue  # the load's faces are outside this box
        nodes = np.unique(_element_nodes(model, elems))
        if load["kind"] == "fixed":
            held[nodes] = True  # resting faces and screws as clamps: the box is small, the coarse run did the contact
        else:  # the same force per area as the whole load: each surface node stands for about h² of it
            area = float(areas[sel].sum())
            forces[nodes] += load_direction(mesh, sel, load) * float(load["kg"]) * G * min(h * h / max(area, 1e-9), 1 / len(nodes))
    fixed |= held
    fixed |= _loose_nodes(model, fixed)  # bits the box cut off from everything that holds them
    moved = sample_nodes(coarse.model, coarse_u, pos)
    moved[held] = 0.0
    ignore, near_peaked = (k[pick] for k in _left_out_around(mesh, region, loads, material, normals))
    centres = grid.centers(model.elems)
    inner = np.all(np.abs(centres - centre) <= half, axis=1)
    corners = corner_concentration(mesh, region, model, whole=coarse.model.grid)
    model.holes = coarse.model.holes
    case = LoadCase(model, forces, fixed, count_corners(ignore, near_peaked, corners))
    return Box(case, inner, pick, material, moved, corners)


def _coarse_readings(k: Concentration, coarse: LoadCase, fi: np.ndarray, material: np.ndarray) -> Concentration:
    """The box's corners with the coarse run's reading (``fi``, its cubes) wherever the box ends before the
    point a wall's nominal stress is read (one or two wall thicknesses out): only near the box's corner
    itself are the box's own cubes better, the nominal stress further along a wall is a coarse run's too."""
    from scipy.spatial import cKDTree

    g = coarse.model.grid
    centres = g.centers(coarse.model.elems)
    tree = cKDTree(centres)

    d, i = tree.query(k.at)
    return replace(k, value=np.where(k.off & (d <= g.h), fi[i], np.nan), fixed_factor=k.factor(material[i]))


def _left_out_around(mesh: Mesh, region: np.ndarray, loads: list[dict], model: Model,
                     normals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The cubes the whole-part run leaves out at supports and loads, at this cube size, worked out on the
    bigger material model so a support just outside the box still gets its band. Its cut sides aren't
    surface: a held face's rim band starts only where it meets the real surface."""
    elem_id = np.full(model.grid.solid.shape, -1)
    elem_id[tuple(model.elems.T)] = np.arange(len(model.elems))
    surface = (depth(model.grid.solid)[tuple(model.elems.T)] == 1) & ~_on_sides(model)
    seeds = np.zeros(len(model.elems), bool)
    peaked = np.zeros(len(model.elems), bool)
    for load in loads:
        sel = _near(mesh, _load_faces(mesh, region, load, model.grid.h), model.grid)
        elems = load_elements(mesh, sel, load, model, normals, elem_id, surface)
        seeds[elems] = True
        if load["kind"] == "fixed" or on_spots(load):
            peaked[elems] = True
    return left_out(model, seeds, peaked, elem_id, surface)


def _near(mesh: Mesh, sel: np.ndarray, grid: VoxelGrid) -> np.ndarray:
    """Of the triangles ``sel``, those reaching into the grid's box (finding a load's cubes cuts every
    triangle into pieces: the whole face would cost far more than the box)."""
    lo = grid.origin - grid.h
    hi = grid.origin + (np.array(grid.solid.shape) + 1) * grid.h
    t = mesh.triangles
    return sel & np.all(t.max(axis=1) >= lo, axis=1) & np.all(t.min(axis=1) <= hi, axis=1)


def _on_sides(model: Model) -> np.ndarray:
    """Cubes touching the box's sides."""
    shape = np.array(model.grid.solid.shape)
    return ((model.elems == 0) | (model.elems == shape - 1)).any(axis=1)


def _crop(printed: Printed, pick: np.ndarray, n: int) -> Printed:
    """The box's cubes of a Printed worked out on the bigger material model (``n`` cubes)."""
    changes = {f.name: getattr(printed, f.name)[pick] for f in fields(printed)
               if isinstance(getattr(printed, f.name), np.ndarray) and len(getattr(printed, f.name)) == n}
    return replace(printed, **changes)


def solve_box(box: Box, up, profile: Profile, material: MaterialFn) -> dict:
    """The box's failure indices, solved with its sides held where the coarse run moved them."""
    mat = material_for(profile)
    c = rotate_stiffness(mat.stiffness_print_frame(), rotation_to_z(up))
    scale, printed, released = material(box.material)
    n = len(box.material.elems)
    scale = scale[box.pick]
    printed = None if printed is None else _crop(printed, box.pick, n)
    model, case = box.case.model, box.case
    # Solve for the change from the coarse run's displacement, which is zero at the fixed nodes.
    k = stiffness(model, c, scale)
    rhs = case.forces.ravel() - k @ box.moved.ravel()
    v, info = solve(model, c, scale, rhs.reshape(-1, 3), case.fixed, rtol=1e-6)
    u = v + box.moved
    locked = None if released is None else scale[:, None] * (released[box.pick] @ c.T)
    points = read_surface(model, [element_stress(model, c, scale, u), *surface_stress(model, c, scale, u)], scale)
    pick = point_indices(points, up, mat, scale, printed, locked)
    if box.corners is not None:  # a sharp corner's own reading never settles: Kt × nominal, as on the whole part
        pick = {k: box.corners.apply(v, pick["material"], replace=True) for k, v in pick.items()}
    ok = box.inner & ~case.ignore
    worst = {k: float(v[ok].max(initial=0)) for k, v in pick.items()}
    mode = max(worst, key=worst.get)
    fi = pick[mode]
    crit = int(np.argmax(np.where(ok, fi, -1)))
    top = worst[mode]
    return {"safety_factor": float(1 / top) if top > 0 else float("inf"), "mode": mode,
            "critical_point": model.grid.centers(model.elems[crit]).tolist(), "converged": info == 0,
            "fi_layers_max": worst["layers"], "fi_material_max": worst["material"],
            "cubes": int(len(model.elems)), "inner_cubes": int(box.inner.sum())}


def zoom(mesh: Mesh, region: np.ndarray, loads: list[dict], case: LoadCase, u: np.ndarray, fi: np.ndarray, plastic: np.ndarray, up,
         profile: Profile, material: MaterialFn, h: float, room: float) -> dict | None:
    """Boxes of ``h`` mm cubes around the weak spots of a coarse run (``case``, its displacement ``u`` and
    failure index per cube ``fi``, and ``plastic`` for the plastic itself alone). The safety is the lowest of the boxes and of the coarse cubes outside
    them. None when no box could be made (the spot sits only in cubes left out)."""
    coarse_h = case.model.grid.h
    half = max(HALF_MM, HALF_COARSE * coarse_h)
    centres = spots(case, fi, half)
    boxes = []
    covered = np.zeros(len(case.model.elems), bool)
    cubes = case.model.grid.centers(case.model.elems)
    for centre in centres:
        box = make_box(mesh, region, loads, case, u, np.asarray(centre, float), half, h, room)
        if box is not None and box.corners is not None:
            box.corners = _coarse_readings(box.corners, case, fi, plastic)
        if box is None or not (box.inner & ~box.case.ignore).any():
            continue
        result = solve_box(box, up, profile, material)
        if not (result["converged"] and np.isfinite(result["safety_factor"])):
            continue
        result.update(centre=np.asarray(centre, float).tolist(), half_mm=half, size_mm=h)
        boxes.append(result)
        covered |= np.all(np.abs(cubes - centre) <= half, axis=1)
    if not boxes:
        return None
    rest = np.where(case.ignore | covered, 0.0, fi).max(initial=0)
    outside = float(1 / rest) if rest > 0 else float("inf")
    worst = min(boxes, key=lambda b: b["safety_factor"])
    return {"boxes": boxes, "safety_factor": min(worst["safety_factor"], outside), "outside_safety_factor": outside,
            "decided_by": "box" if worst["safety_factor"] <= outside else "outside", "worst": worst}
