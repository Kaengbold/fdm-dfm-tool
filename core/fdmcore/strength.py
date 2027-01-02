"""Strength check for a printed part under user-defined loads.

Loads are given on regions (see regions.py), or around a point on the surface (an edge, a
corner, a spot on a big face — part coordinates, ``radius`` mm, default 3):
  {"region": 3, "kind": "fixed"}                      # clamped or glued: can't move at all
  {"region": 3, "kind": "fixed", "hold": "resting"}   # resting on a surface: only pushes back, can lift off
  {"region": 5, "kind": "fixed", "hold": "screw"}     # a screw or bolt in this hole: bears on the hole wall
  {"region": 7, "kind": "force", "kg": 5, "direction": "push" | "pull" | "down" | [x, y, z], "case": 2}
  {"point": [10, 0, 5], "radius": 2, "kind": "force", "kg": 1}
  {"points": [[10, 0, 5], [12, 0, 5]], "radius": 2.5, "kind": "fixed"}   # an area painted with a brush
``down`` means -Z in the part's own (as-modelled) coordinates, like a hanging weight.
Forces with different ``case`` numbers are separate situations (e.g. "hanging" and "being
pulled sideways"); fixed faces hold in every case and the weakest case decides.

The model: voxels with an anisotropic material whose weak axis is the build
direction. Within a layer it is the same in every direction, except at the detailed level: there
the sliced G-code gives the plastic in each spot and which way its lines run (``Printed``). How the slicer fills the part (``Shells``) is modelled by
depth: walls on the sides (walls × line width), solid top and bottom layers on surfaces facing
up and down (layers × layer height), and the much softer infill inside. Cubes on the surface
count with the share of them that is part (``VoxelGrid.fill``), so thin walls and ribs keep their
real thickness instead of a whole cube or none.
Results are indications — "fine / borderline / likely to break" and why.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .corners import Concentration, corner_concentration
from .surface import read_surface, round_holes
from .fea import (VOIGT, Material, Model, buckling_load_factor, build_model, element_stress,
                  large_deflection, lowest_mode, rotate_stiffness, solve, surface_stress, voigt_tensor)
from .messages import format_message
from .mesh import Mesh
from .orientation import rotation_to_z
from .profile import Profile, load_data
from .service import heat_factor, required_safety
from .voxel import VoxelGrid, depth, voxelize

G = 9.81
POINT_RADIUS = 3.0  # mm around a picked point that carries the load
# Element rings around supports and loads left out of the verdict: a rigid clamp or a load on a few
# voxels gives stress peaks that grow as the grid gets finer (a singularity), as in any FEA. At least
# SINGULAR_RINGS cubes, and around held faces and spot loads at least SINGULAR_MM: a band of fixed width keeps the answer from drifting as
# the cubes shrink (T-718: with 2 rings only, a 60 mm bar went ×0.92 → ×0.64 from 12 000 to 100 000
# cubes and an L-bracket ×1.59 → ×0.73; with 3 mm both settle, within ~10 % from about one line width).
SINGULAR_RINGS = 2
SINGULAR_MM = 3.0
NEAR_SUPPORT_VOXELS = 4  # weakest spot this close to a held face: say the clamp may spread the load
E_Z_RATIO = 0.85  # layer-direction stiffness vs. in-plane (stiffness drops far less than strength)
INFILL_EXPONENT = 1.5  # Gibson–Ashby-style scaling for stiffness and strength of sparse infill
# Interlayer bonding factor vs. layer_height / nozzle_diameter (r), relative to standard 0.5 × nozzle = 1.0.
# Capped at 1.0 (no bonus beyond standard datasheet calibration without material-specific test data):
# - Very thin layers (r < 0.5) carry less thermal mass and add more layer interfaces, giving slightly
#   lower or equal upright strength (Chacón et al. 2017, doi:10.1016/j.matdes.2017.03.065; CNC Kitchen 2019,
#   https://www.cnckitchen.com/blog/the-influence-of-layer-height-on-the-strength-of-fdm-3d-prints;
#   Shokrollahi et al. 2026, doi:10.1108/RPJ-01-2026-0029).
# - Optimal window around 0.50–0.60 × nozzle stays capped at 1.0.
# - Above ~0.70 × nozzle, beads round out and wetted bond width shrinks sharply:
#   Kuznetsov et al. 2018 (doi:10.3390/polym10030313, Table 1 normalized to h/D = 0.50:
#   0.58 -> 0.99, 0.67 -> 0.78, 0.75 -> 0.51–0.76, 0.85 -> 0.40–0.50, 1.00 -> 0.34–0.36)
#   and CNC Kitchen 2019 (0.75 -> ~0.50).
LAYER_BOND_CAP = 1.0
LAYER_BOND_CURVE: tuple[tuple[float, float], ...] = (
    (0.15, 0.90),
    (0.25, 0.94),
    (0.40, 0.98),
    (0.50, 1.00),
    (0.60, 1.00),
    (0.70, 0.90),
    (0.75, 0.65),
    (0.85, 0.45),
    (1.00, 0.35),
    (1.20, 0.25),
)
# Resting faces and screw holes: springs along the surface normal that only push (released where the
# part pulls away, re-solved), much stiffer than the part next to them, plus a little friction sideways
# (which also keeps a part that only rests from sliding away in the solve).
CONTACT_STIFFNESS = 10.0  # × E·h per node
FRICTION = 0.02  # sideways spring vs. the normal one
CONTACT_ROUNDS = 8
HOLDS = ("clamped", "resting", "screw")
MIN_SCALE = 0.01
 # empty cubes inside a hollow print: soft, but not zero (the solver needs some stiffness)
GEOMETRY_MAX_CELLS = 20_000
LARGE_MOTION_SHARE = 0.12
BUCKLING_SLENDERNESS = 8


@dataclass(frozen=True)
class Zone:
    """A box printed with more walls and infill than the rest (never fewer): a slicer modifier volume.
    Corners in the build frame (``rotation_to_z(up) @ part``), so it stands upright on the bed.
    ``void``: a hidden gap instead (a negative volume inside the part): empty, and the slicer prints
    walls all round it, so the plastic next to it is solid. ``shape``: "box", "cylinder" (upright, in
    the box) or "ball" (in the box): round zones fit round things like a boss or a hole's wall."""

    lo: tuple[float, float, float]
    hi: tuple[float, float, float]
    walls: int
    infill: float
    void: bool = False
    shape: str = "box"

    def gap(self, q: np.ndarray) -> np.ndarray:
        """How far (mm) each build-frame point is outside the zone (0 inside). Round shapes use the
        distance scaled by the shortest half-size: exact for circles and spheres, close for ellipses."""
        lo, hi = np.asarray(self.lo), np.asarray(self.hi)
        if self.shape == "box":
            return np.linalg.norm(np.maximum(np.maximum(lo - q, q - hi), 0.0), axis=1)
        c, r = (lo + hi) / 2, np.maximum((hi - lo) / 2, 1e-9)
        if self.shape == "ball":
            return np.maximum(np.linalg.norm((q - c) / r, axis=1) - 1, 0) * r.min()
        side = np.maximum(np.linalg.norm((q[:, :2] - c[:2]) / r[:2], axis=1) - 1, 0) * r[:2].min()
        return np.hypot(side, np.maximum(np.maximum(lo[2] - q[:, 2], q[:, 2] - hi[2]), 0.0))


ZONE_SHAPES = ("box", "cylinder", "ball")


@dataclass(frozen=True)
class Shells:
    """How the slicer fills the part: wall lines, solid top/bottom layers, infill fraction, and
    zones that are printed differently (``Zone``, later ones win where they overlap)."""

    walls: int = 2
    infill: float = 0.15
    top: int = 4
    bottom: int = 3
    zones: tuple = ()


@dataclass
class Printed:
    """What the sliced G-code really puts in each analysis cube (the detailed level, see gcode.py)."""

    scale: np.ndarray  # (E,) stiffness/strength fraction, like element_scale
    fill: np.ndarray  # (E,) share of the cube filled with plastic
    lines: np.ndarray  # (E, 3) main line direction, part frame
    aligned: np.ndarray  # (E,) 1 = all lines one way (walls), 0 = crossing (grid infill, alternating solid layers)
    first_s: np.ndarray  # (E,) when the cube was first printed (s since start)
    bond: np.ndarray | None = None  # (E,) strength of the weakest modeled joint crossing each cube; 1 or None: usual
    seam: np.ndarray | None = None  # (E,) share of the cube's wall lines that start or end there (a loop's seam)
    side_bond: np.ndarray | None = None  # (E,) like ``bond``, for the joints between lines in a layer (T-727)


def printed_from(dep: dict, model: Model, inside: np.ndarray) -> Printed:
    """``Printed`` from gcode.deposit and the share of each voxel inside the part (grid-shaped).

    Walls and solid layers count with their plastic share of the room in the cube (a surface cube is
    only partly part); sparse infill like the simple level (fraction^1.5), its density smoothed over
    the available non-dense cavity space (at least ~4 mm wide so sparse infill cells don't leave
    fake pinholes and adjacent solid walls don't dilute the cavity density).
    Side-by-side line alignment only applies to dense welded plastic (walls and solid layers, not
    sparse cellular infill); solid-layer tensors are smoothed over 3×3×3 cubes so alternating ±45°
    top/bottom skins aren't split across voxel boundaries into single-layer unidirectional cubes."""
    inside = inside[tuple(model.elems.T)]
    h = model.grid.h
    shape = model.grid.solid.shape
    room = np.maximum(inside, 0.05) * h**3
    dense = np.clip(dep["volume"][:, :2].sum(axis=1) / room, 0.0, 1.0)
    rest = np.maximum(1.0 - dense, 0.0)
    k_sparse = min(max(3, int(round(4.0 / h)) | 1), 7)
    infill = np.clip(_smooth_ratio(model.elems, shape, dep["volume"][:, 2], rest * room, size=k_sparse), 0.0, 1.0)
    eff = dense + rest * infill**INFILL_EXPONENT
    scale = eff * _fill(model)  # of the room, then of the cube
    if "wall_tensor" in dep and "solid_tensor" in dep:
        solid_t = _smooth_tensor(model.elems, shape, dep["solid_tensor"], dep["volume"][:, 1])
        t = voigt_tensor(dep["wall_tensor"] + solid_t)
    else:
        t = voigt_tensor(dep["tensor"])
    w, v = np.linalg.eigh(t)  # ascending; lines are horizontal, so the smallest is ~0 (the build direction)
    lines = v[:, :, 2]
    dense_share = np.where(eff > 1e-12, dense / np.maximum(eff, 1e-12), 0.0)
    aligned = dense_share * np.where(w[:, 2] > 0, (w[:, 2] - w[:, 1]) / np.maximum(w[:, 2] + w[:, 1], 1e-12), 0.0)
    seam = None
    if "seam_area" in dep:  # each seam interrupts its loop's cross-section (bead width × layer height) for the
        # wall lines running through the cube, whose cross-section across them is about their plastic / h
        seam = np.clip(dep["seam_area"] * h / np.maximum(dep["volume"][:, 0], 1e-9), 0.0, 1.0) * (dep["volume"][:, 0] > 0)
    return Printed(scale=np.maximum(scale, MIN_SCALE), fill=np.clip(dense + rest * infill, 0, 1), lines=lines,
                   aligned=aligned, first_s=dep["first_s"], seam=seam)


def _smooth_ratio(elems: np.ndarray, shape, num_vals: np.ndarray, den_vals: np.ndarray, size: int = 3) -> np.ndarray:
    """Ratio of two voxel sums averaged over a ``size``³ box (e.g. sparse plastic / available cavity)."""
    from scipy.ndimage import uniform_filter

    num, den = np.zeros(shape), np.zeros(shape)
    num[tuple(elems.T)] = num_vals
    den[tuple(elems.T)] = den_vals
    num, den = uniform_filter(num, size, mode="constant"), uniform_filter(den, size, mode="constant")
    return num[tuple(elems.T)] / np.maximum(den[tuple(elems.T)], 1e-12)


def _smooth_tensor(elems: np.ndarray, shape, tensor: np.ndarray, volume: np.ndarray, size: int = 3) -> np.ndarray:
    """Smooth a 6-component line-direction tensor over a ``size``³ box, scaled back to each cube's own ``volume``."""
    from scipy.ndimage import uniform_filter

    out = np.zeros_like(tensor)
    idx = tuple(elems.T)
    for k in range(6):
        buf = np.zeros(shape)
        buf[idx] = tensor[:, k]
        out[:, k] = uniform_filter(buf, size, mode="constant")[idx]
    trace = out[:, 0] + out[:, 1] + out[:, 2]
    return np.where(trace[:, None] > 1e-12, out * (volume / np.maximum(trace, 1e-12))[:, None], 0.0)


@dataclass
class LoadCase:
    model: Model
    forces: np.ndarray  # (n_nodes, 3) N
    fixed: np.ndarray  # (n_nodes,) bool
    ignore: np.ndarray  # (E,) bool — elements at load/support points (stress singularities)
    number: int = 1  # load case number (see module docstring)
    contact: tuple | None = None  # (nodes, outward normals): resting faces and screw holes, push-only
    concentration: Concentration | None = None  # inside corners the grid can't see (corners.py, T-723)

    def held(self) -> np.ndarray:
        """Nodes held in any way (clamped, resting, screw)."""
        out = self.fixed.copy()
        if self.contact is not None:
            out[self.contact[0]] = True
        return out


def prepare_cases(mesh: Mesh, region: np.ndarray, loads: list[dict], target_voxels: int = 12_000,
                  *, grid: VoxelGrid | None = None) -> list[LoadCase]:
    """One LoadCase per case number, all on the same voxel model."""
    fixed = [l for l in loads if l["kind"] == "fixed"]
    forces = [l for l in loads if l["kind"] != "fixed"]
    numbers = sorted({int(l.get("case", 1)) for l in forces}) or [1]
    model = build_model(grid if grid is not None else voxelize(mesh, target_voxels, partial=True))
    concentration = corner_concentration(mesh, region, model)
    out = []
    for n in numbers:
        case = prepare(mesh, region, fixed + [l for l in forces if int(l.get("case", 1)) == n], model=model,
                       concentration=concentration)
        case.number = n
        out.append(case)
    return out


THIN_GRID_CELLS = 3
AUTO_GRID_TARGET = 18_000
AUTO_GRID_MAX_SOLID = 20_000
AUTO_GRID_MAX_BOX = 200_000  # partial voxelization allocates arrays over the entire box


def thin_grid_cells(model: Model) -> np.ndarray:
    """Cubes with at most three contiguous cells between opposite faces along a grid axis.

    Looking in both directions keeps a single free face, edge or corner of a thick block
    from looking like a thin wall. There is no need to look farther than three cells.
    """
    solid, elems = model.grid.solid, model.elems
    padded = np.pad(solid, THIN_GRID_CELLS)
    xyz = elems.T + THIN_GRID_CELLS
    thin = np.zeros(len(elems), dtype=bool)
    for axis in range(3):
        span = np.ones(len(elems), dtype=np.int8)
        for direction in (-1, 1):
            indices = list(xyz)
            inside = np.ones(len(elems), dtype=bool)
            for step in range(1, THIN_GRID_CELLS + 1):
                indices[axis] = xyz[axis] + direction * step
                inside &= padded[tuple(indices)]
                span += inside
        thin |= span <= THIN_GRID_CELLS
    return thin


def finer_grid(mesh: Mesh, coarse: Model, target_voxels: int) -> VoxelGrid | None:
    """At most one finer grid, with limits on both voxelization and the solve."""
    lo, hi = mesh.bounds()
    size = hi - lo
    target = min(2 * target_voxels, AUTO_GRID_TARGET)
    h = max((abs(mesh.volume()) / target) ** (1 / 3), float(size.max()) / 300)
    if h >= 0.95 * coarse.grid.h or np.prod(np.maximum(np.ceil(size / h), 1)) > AUTO_GRID_MAX_BOX:
        return None
    grid = voxelize(mesh, h=h, partial=True)
    count = np.count_nonzero(grid.solid)
    return grid if 0 < count <= min(AUTO_GRID_MAX_SOLID, 2 * len(coarse.elems)) else None


def prepare(mesh: Mesh, region: np.ndarray, loads: list[dict], target_voxels: int = 12_000, model: Model | None = None,
            concentration: Concentration | None | bool = True) -> LoadCase:
    """``concentration``: the inside corners on ``model`` (True: work them out here)."""
    model = model or build_model(voxelize(mesh, target_voxels, partial=True))
    if model.holes is None:
        model.holes = round_holes(mesh, region)
    if concentration is True:
        concentration = corner_concentration(mesh, region, model)
    grid = model.grid
    normals, _ = mesh.normals_and_areas()
    forces = np.zeros((model.n_nodes, 3))
    fixed = np.zeros(model.n_nodes, dtype=bool)
    elem_id = np.full(grid.solid.shape, -1)
    elem_id[tuple(model.elems.T)] = np.arange(len(model.elems))
    ignore = np.zeros(len(model.elems), dtype=bool)
    peaked = np.zeros(len(model.elems), dtype=bool)  # at held faces and spot loads (see SINGULAR_MM)
    surface = None
    contact_nodes, contact_normals = [], []

    for load in loads:
        sel = _load_faces(mesh, region, load, grid.h)
        if on_spots(load) and surface is None:
            surface = depth(grid.solid)[tuple(model.elems.T)] == 1
        elems = load_elements(mesh, sel, load, model, normals, elem_id, surface)
        if len(elems) == 0:
            raise ValueError(f"{_where(load)} is too small for the analysis grid")
        ignore[elems] = True
        if load["kind"] == "fixed" or on_spots(load):
            peaked[elems] = True
        nodes = np.unique(_element_nodes(model, elems))
        if load["kind"] == "fixed":
            hold = load.get("hold", "clamped")
            if hold not in HOLDS:
                raise ValueError(f"hold must be one of {HOLDS}")
            if hold == "clamped":
                fixed[nodes] = True
            else:
                contact_nodes.append(nodes)
                contact_normals.append(_node_normals(model, nodes, mesh.triangles[sel], normals[sel]))
        else:
            forces[nodes] += load_direction(mesh, sel, load) * float(load["kg"]) * G / len(nodes)
    contact = None
    if contact_nodes:
        nodes, first = np.unique(np.concatenate(contact_nodes), return_index=True)
        keep = ~fixed[nodes]  # clamped wins where both touch
        contact = (nodes[keep], np.concatenate(contact_normals)[first][keep])
    held = fixed.copy()
    if contact is not None:
        held[contact[0]] = True
    if not held.any():
        raise ValueError("Mark at least one face as fixed (where the part is held)")
    if not forces.any():
        raise ValueError("Add at least one load")
    loose = _loose_nodes(model, held)
    if loose.any():
        if not np.abs(forces[~loose]).sum():
            raise ValueError("The load isn't connected to a held face (at the analysis resolution, thin links are lost)")
        fixed |= loose
        forces[loose] = 0.0
    ignore = count_corners(*left_out(model, ignore, peaked, elem_id, surface), concentration)
    if contact is not None:
        contact = (contact[0][~loose[contact[0]]], contact[1][~loose[contact[0]]])
    return LoadCase(model, forces, fixed, ignore, contact=contact, concentration=concentration)


def left_out(model: Model, seeds: np.ndarray, peaked: np.ndarray, elem_id: np.ndarray,
             surface: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Cubes whose stress doesn't count: the cubes loads and supports act on (``seeds``) and two rings
    around them, where rigid clamps and point loads make an artefact; around the rim of held faces and
    spot loads (``peaked``) a band of at least ``SINGULAR_MM``. Second: those of them left out because of a
    held face or a spot load, not only a load spread over a face (``count_corners``)."""
    ignore, near_peaked = seeds.copy(), peaked.copy()
    for _ in range(SINGULAR_RINGS):
        ignore, near_peaked = _grow(ignore, model, elem_id), _grow(near_peaked, model, elem_id)
    # Held faces and loads on a spot peak without limit at their rim, where they meet free surface; a load
    # spread over a whole face doesn't, and the weak spot often sits just past either (a post's root on a
    # held plate), so only those rims get the band of fixed width.
    if peaked.any():
        if surface is None:
            surface = depth(model.grid.solid)[tuple(model.elems.T)] == 1
        free = surface & ~seeds
        peaked = peaked & _grow(free, model, elem_id)
        for _ in range(singular_rings(model.grid.h)):
            peaked = _grow(peaked, model, elem_id)
        ignore |= peaked
        near_peaked |= peaked
    return ignore, near_peaked


def count_corners(ignore: np.ndarray, near_peaked: np.ndarray, concentration: Concentration | None) -> np.ndarray:
    """``ignore`` without the inside corners beside a face with a spread load (T-782). Such a load makes no
    artefact there, and the corner at a loaded shelf's root is often the weakest place of the part."""
    if concentration is None:
        return ignore
    out = ignore.copy()
    out[concentration.target] = near_peaked[concentration.target]
    return out


def load_direction(mesh: Mesh, sel: np.ndarray, load: dict) -> np.ndarray:
    """Unit vector a load pushes along: ``push`` / ``pull`` against / along its faces' (``sel``) outward
    normal, ``down``, or the given vector."""
    d = load.get("direction", "push")
    if isinstance(d, str) and d in ("push", "pull"):
        normals, areas = mesh.normals_and_areas()
        n = (normals[sel] * areas[sel, None]).sum(axis=0)
        norm = float(np.linalg.norm(n))
        if norm <= 1e-12:
            raise ValueError(f"{_where(load)} has no single outward direction; pass an explicit direction vector")
        vec = -n / norm if d == "push" else n / norm
    elif isinstance(d, str) and d == "down":
        vec = np.array([0.0, 0.0, -1.0])
    else:
        vec = np.asarray(d, float)
    return vec / np.linalg.norm(vec)


def load_elements(mesh: Mesh, sel: np.ndarray, load: dict, model: Model, normals: np.ndarray, elem_id: np.ndarray,
                  surface: np.ndarray | None) -> np.ndarray:
    """Cubes a load acts on (its triangles ``sel``): the outer cubes near its spots (a big triangle
    reaches far past a spot; ``surface`` marks the outer cubes), else the cubes just inside its faces."""
    grid = model.grid
    if on_spots(load):
        near = _distance_to_points(grid.centers(model.elems), _spots(load)) <= _radius(load, grid.h) + 0.5 * grid.h
        return np.flatnonzero(near & surface)
    return _surface_elements(mesh.triangles[sel], normals[sel], grid, elem_id)


def _node_normals(model: Model, nodes: np.ndarray, tris: np.ndarray, normals: np.ndarray) -> np.ndarray:
    """Outward surface normal at each node: that of the nearest point sampled on the faces (a screw
    hole's wall turns, so one normal per face isn't enough)."""
    from scipy.spatial import cKDTree

    fine, src = _refine_with_source(tris, model.grid.h / 2)
    pos = model.grid.origin + np.argwhere(model.node_index >= 0)[nodes] * model.grid.h  # node ids follow this order
    _, i = cKDTree(fine.mean(axis=1)).query(pos)
    return normals[src[i]]


def _solve(case: LoadCase, c: np.ndarray, scale: np.ndarray, e: float, x0: np.ndarray | None = None, rtol: float = 1e-4,
           precond_cache: dict | None = None):
    """``solve`` with the case's supports. Resting faces and screw holes only push: springs where the
    part pulls away are released and the solve repeated until nothing changes. ``x0`` / ``rtol`` as in solve."""
    if case.contact is None or not len(case.contact[0]):
        return solve(case.model, c, scale, case.forces, case.fixed, rtol, x0=x0, precond_cache=precond_cache)
    nodes, n = case.contact
    k = CONTACT_STIFFNESS * e * case.model.grid.h
    active = np.ones(len(nodes), dtype=bool)
    for _ in range(CONTACT_ROUNDS):
        m = int(active.sum())
        if m == 0:
            if case.fixed.any():  # lifts off the rest, the clamp alone holds it
                return solve(case.model, c, scale, case.forces, case.fixed, rtol, x0=x0, precond_cache=precond_cache)
            raise ValueError("The part lifts off everywhere it rests: hold it somewhere too (clamped or a screw)")
        sel = nodes[active]
        springs = (np.concatenate([sel] + [sel] * 3), np.concatenate([n[active]] + [np.tile(np.eye(3)[i], (m, 1)) for i in range(3)]),
                   np.concatenate([np.full(m, k * (1 - FRICTION))] + [np.full(m, k * FRICTION)] * 3))
        u, info = solve(case.model, c, scale, case.forces, case.fixed, rtol, springs=springs, x0=x0)
        x0 = u
        pressed = np.einsum("ij,ij->i", u[nodes], n) >= 0  # moving into the support: it pushes back
        if np.array_equal(pressed, active):
            break
        active = pressed
    return u, info


def _loose_nodes(model: Model, fixed: np.ndarray) -> np.ndarray:
    """Nodes of voxel islands with no held node: pieces that voxelising cut off (or a part made of
    several bodies). Left free they make the stiffness matrix singular; holding them changes nothing
    that is connected to the support."""
    from scipy.ndimage import label

    islands, _ = label(model.grid.solid)  # face-connected voxels
    elem_island = islands[tuple(model.elems.T)]
    nodes = _element_nodes(model, np.arange(len(model.elems)))  # (E, 8)
    held = np.unique(elem_island[fixed[nodes].any(axis=1)])
    anchored = np.isin(elem_island, held)
    loose = np.ones(model.n_nodes, dtype=bool)
    loose[nodes[anchored].ravel()] = False
    return loose


def _load_faces(mesh: Mesh, region: np.ndarray, load: dict, h: float) -> np.ndarray:
    """Triangles a load acts on: its region, or the surface within ``radius`` of its point
    (at least ~1.5 voxels, so a small spot still reaches the grid)."""
    if on_spots(load):
        r = _radius(load, h)
        pts = _spots(load)
        t = mesh.triangles
        lo, hi = pts.min(axis=0) - r, pts.max(axis=0) + r
        cand = np.flatnonzero(
            (t[:, :, 0].max(axis=1) >= lo[0]) & (t[:, :, 0].min(axis=1) <= hi[0])
            & (t[:, :, 1].max(axis=1) >= lo[1]) & (t[:, :, 1].min(axis=1) <= hi[1])
            & (t[:, :, 2].max(axis=1) >= lo[2]) & (t[:, :, 2].min(axis=1) <= hi[2])
        )
        sel = np.zeros(len(t), dtype=bool)
        if len(cand):
            sub = t[cand]
            hit = np.zeros(len(cand), dtype=bool)
            for p in pts:
                hit |= _distance_to_triangles(sub, p) <= r
            sel[cand] = hit
        if not sel.any():
            raise ValueError(f"No surface within {r:.1f} mm of {_where(load).lower()}")
        return sel
    sel = region == load["region"]
    if not sel.any():
        raise ValueError(f"Unknown region {load['region']}")
    return sel


def on_spots(load: dict) -> bool:
    """Does the load sit on spots (a point, or an area painted with a brush) rather than a region?"""
    return bool(load.get("points")) or load.get("point") is not None


def _spots(load: dict) -> np.ndarray:
    """The load's spots: the painted ``points``, else its one ``point`` ((n, 3), part coordinates)."""
    return np.asarray(load["points"] if load.get("points") else [load["point"]], float).reshape(-1, 3)


def _distance_to_points(xyz: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Distance from each of ``xyz`` to the nearest of ``points``."""
    if len(points) > 16:
        from scipy.spatial import cKDTree

        return cKDTree(points).query(xyz)[0]
    best = np.full(len(xyz), np.inf)
    for p in points:
        best = np.minimum(best, np.linalg.norm(xyz - p, axis=1))
    return best


def _radius(load: dict, h: float) -> float:
    return max(float(load.get("radius", POINT_RADIUS)), 1.5 * h)


def _distance_to_triangles(tris: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Distance from point p to each triangle: to its plane where p projects inside, else to its edges."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    n = np.cross(b - a, c - a)
    nn = np.einsum("ij,ij->i", n, n)
    ok = nn > 1e-18
    plane = np.where(ok, np.einsum("ij,ij->i", p - a, n) / np.sqrt(np.where(ok, nn, 1)), np.inf)
    q = p - plane[:, None] * n / np.sqrt(np.where(ok, nn, 1))[:, None]  # projection onto the plane
    inside = ok.copy()
    for u, v in ((a, b), (b, c), (c, a)):
        inside &= np.einsum("ij,ij->i", np.cross(v - u, q - u), n) >= 0
    edge = np.full(len(tris), np.inf)
    for u, v in ((a, b), (b, c), (c, a)):
        d = v - u
        t = np.clip(np.einsum("ij,ij->i", p - u, d) / np.maximum(np.einsum("ij,ij->i", d, d), 1e-18), 0, 1)
        edge = np.minimum(edge, np.linalg.norm(u + t[:, None] * d - p, axis=1))
    return np.where(inside, np.abs(plane), edge)


def _where(load: dict) -> str:
    if not on_spots(load):
        return f"Region {load['region']}"
    spots = _spots(load)
    return f"The spot at {np.round(spots[0], 1).tolist()}" if len(spots) == 1 else f"The painted area at {np.round(spots.mean(axis=0), 1).tolist()}"


def layer_bond_factor(layer_height: float, nozzle: float | str) -> float:
    """Interlayer bond multiplier vs. standard 0.5 × nozzle layer height (``LAYER_BOND_CURVE``).

    Rises slightly from very thin layers to the 0.5–0.6 × nozzle window, stays capped at
    ``LAYER_BOND_CAP`` (1.0, no unsupported bonus), and drops sharply above ~0.7 × nozzle
    where rounded beads lose contact width (Kuznetsov et al. 2018; CNC Kitchen 2019).
    """
    if isinstance(layer_height, bool) or isinstance(nozzle, bool):
        raise ValueError("layer_height and nozzle must be positive numbers")
    lh, d = float(layer_height), float(nozzle)
    if not (math.isfinite(lh) and math.isfinite(d) and lh > 0 and d > 0):
        raise ValueError(f"layer_height and nozzle must be positive numbers, got {layer_height!r}, {nozzle!r}")
    xs, ks = zip(*LAYER_BOND_CURVE)
    return float(min(LAYER_BOND_CAP, float(np.interp(lh / d, xs, ks))))


def material_for(profile: Profile) -> Material:
    m = profile.material
    k = heat_factor(profile)
    bond = layer_bond_factor(profile.layer_height, profile.nozzle)
    return Material(
        e_xy=m["modulus_xy_mpa"] * k,
        e_z=m["modulus_xy_mpa"] * E_Z_RATIO * k,
        strength_xy=m["tensile_xy_mpa"] * k,
        strength_z=m["tensile_xy_mpa"] * profile.z_strength_factor * bond * k,
    )


def safety_range(case_fi, profile: Profile, safety: float, *, layer_scale: float = 1.0,
                 material_scale: float = 1.0, toolpath: bool = True) -> list[float] | None:
    """Recheck every load's failure limits, not its stresses: Z strength changes layer failure but
    not stiffness, and on quick runs the voxel shell model differs from real sliced toolpaths within
    ``quick_vs_gcode_range`` (measured in research/quick_vs_gcode_strength.md; buckling stays unscaled
    so it still caps the upper bound)."""
    if not np.isfinite(safety):
        return None
    z_strength = profile.z_strength_factor
    unc = load_data("thresholds")["strength_uncertainty"]
    values = [safety]
    for factor in unc["z_strength_factor_range"]:
        layer = layer_scale / min(factor, 1 / z_strength)
        worst = max(failure_index(fi, layer, material_scale, 1.0) for fi in case_fi)
        if worst > 0:
            values.append(float(1 / worst))
    if toolpath:
        for factor in unc.get("quick_vs_gcode_range", ()):
            worst = max(failure_index(fi, layer_scale / factor, material_scale / factor, 1.0) for fi in case_fi)
            if worst > 0:
                values.append(float(1 / worst))
    return [min(values), max(values)]


def failure_index(fi, layer_scale: float, material_scale: float, buckling_scale: float) -> float:
    """Combine failure limits from one load case, with a buckling index when it was checked."""
    layers, material, *buckling = fi
    return max(layers * layer_scale, material * material_scale, max(buckling, default=0) * buckling_scale)


def wall_depth(walls: int, profile: Profile) -> float:
    """How deep (mm) ``walls`` wall lines reach into the part, counted as solid plastic. Neighbouring lines are laid
    closer than their width: a line's sides are rounded, so slicers space them width - layer height x (1 - pi/4)
    apart (Slic3r's flow model, which PrusaSlicer, Bambu Studio and OrcaSlicer share; Prusa's knowledge base
    "Extrusion width"). With 0.45 mm lines and 0.2 mm layers that's 0.407 mm a line, and OrcaSlicer's G-code
    lays down about as much (T-679, research/quick_vs_gcode_strength.md); a whole line width counted ~10 % too much
    wall on thin parts."""
    return walls * max(profile.line_width - profile.layer_height * (1 - np.pi / 4), 0.5 * profile.line_width)


def solid_fraction(model: Model, up, shells: Shells, profile: Profile) -> np.ndarray:
    """Fraction of each element that is solid shell (walls, top or bottom layers) for build
    direction ``up``; ``up=None`` treats every surface as a wall (direction-free, for one shared solve).
    Shells from opposite sides add up: a plate thinner than a cube has its top and bottom layers in
    the same cube."""
    h = model.grid.h
    pts = model.grid.centers(model.elems)
    wall = wall_depth(shells.walls, profile)
    span = h * np.maximum(_fill(model), 1e-3)  # depth range the plastic in each cube covers

    def frac(dirs, shell):  # (len(dirs), E)
        if shell <= 0:
            return np.zeros((len(dirs), len(pts)))
        d = _depth_along(model.grid, pts, dirs, shell + h)
        return np.clip((shell - d) / span, 0.0, 1.0)  # the cube's plastic lies at depths d … d + span

    def both_sides(f):  # directions i and i + n/2 are opposite
        n = len(f) // 2
        return np.minimum(f[:n] + f[n:], 1.0).max(axis=0)

    if up is None:
        return both_sides(frac(np.vstack([np.eye(3), -np.eye(3)]), wall))
    up = np.asarray(up, float) / np.linalg.norm(up)
    a = np.cross(up, [1.0, 0, 0] if abs(up[0]) < 0.9 else [0, 1.0, 0])
    a /= np.linalg.norm(a)
    b = np.cross(up, a)
    sideways = np.array([np.cos(t) * a + np.sin(t) * b for t in np.arange(8) * np.pi / 4])
    lh = profile.layer_height
    top_bottom = np.minimum(frac(up[None], shells.top * lh)[0] + frac(-up[None], shells.bottom * lh)[0], 1.0)
    return np.maximum(both_sides(frac(sideways, wall)), top_bottom)


def element_scale(model: Model, up, shells: Shells, profile: Profile) -> np.ndarray:
    """Effective stiffness/strength fraction per element: solid shells, sparse infill inside.
    At least ``MIN_SCALE``: a hollow part (0 % infill) would leave cubes without stiffness."""
    solid, infill = _zoned(model, up, shells, profile)
    return np.maximum((solid + (1 - solid) * infill**INFILL_EXPONENT) * _fill(model), MIN_SCALE)


def material_volume(model: Model, up, shells: Shells, profile: Profile) -> float:
    """Plastic in the part (mm³) with these shells: what more walls or infill cost."""
    return sum(material_split(model, up, shells, profile))


def material_split(model: Model, up, shells: Shells, profile: Profile) -> tuple[float, float]:
    """Plastic (mm³) in the solid shell (walls, top / bottom layers) and in the infill: they print at
    different speeds, so the print time of a change depends on where the plastic goes."""
    solid, infill = _zoned(model, up, shells, profile)
    fill, v = _fill(model), model.grid.h**3
    return float((solid * fill).sum() * v), float(((1 - solid) * infill * fill).sum() * v)


def _fill(model: Model) -> np.ndarray | float:
    """Share of each element inside the part (1 where the grid has no partial voxels)."""
    return 1.0 if model.grid.fill is None else model.grid.fill[tuple(model.elems.T)]


def _zoned(model: Model, up, shells: Shells, profile: Profile) -> tuple[np.ndarray, np.ndarray]:
    """Solid-shell fraction and infill per element, with each zone's own walls and infill inside it.
    Shell fractions are cached on the model: the optimiser asks for the same walls many times."""
    cache = model.__dict__.setdefault("_solid_cache", {})

    def solid(walls):
        key = (None if up is None else tuple(np.round(np.asarray(up, float), 6)), walls, shells.top, shells.bottom,
               profile.line_width, profile.layer_height)
        if key not in cache:
            cache[key] = solid_fraction(model, up, Shells(walls, shells.infill, shells.top, shells.bottom), profile)
        return cache[key]

    out = solid(shells.walls).copy()
    infill = np.full(len(out), shells.infill)
    if shells.zones and up is not None:
        q = model.grid.centers(model.elems) @ rotation_to_z(up).T
        for z in shells.zones:
            if z.void:
                continue
            inside = z.gap(q) == 0
            out[inside] = solid(max(z.walls, shells.walls))[inside]  # a zone only ever adds strength
            infill[inside] = max(z.infill, shells.infill)
        wall = wall_depth(shells.walls, profile)
        for z in shells.zones:  # gaps last: their walls are printed whatever the zone says
            if not z.void:
                continue
            gap = z.gap(q)
            ring = gap <= wall + model.grid.h / 2  # the cube reaches into the gap's walls
            out[ring] = 1.0
            out[gap == 0] = infill[gap == 0] = 0.0
    return out, infill


ZONE_SHARE = 0.5  # cubes using at least this share of the worst cube's strength make a zone
ZONE_PAD_MM = 2.0  # zones reach this far past the stressed cubes
MAX_ZONES = 3


def find_zones(model: Model, fi: np.ndarray, ignore: np.ndarray, up, walls: int, infill: float) -> list[Zone]:
    """Boxes around the most stressed places (up to ``MAX_ZONES``, the most loaded first), upright in
    the build frame and inside the part's height, starting with the given walls and infill."""
    from scipy.ndimage import label

    worst = fi[~ignore].max(initial=0)
    if worst <= 0:
        return []
    hot = np.zeros(model.grid.solid.shape, dtype=bool)
    hot[tuple(model.elems.T)] = fi >= ZONE_SHARE * worst
    groups, n = label(hot, structure=np.ones((3, 3, 3)))
    if n == 0:
        return []
    ids = groups[tuple(model.elems.T)]
    load = np.bincount(ids, np.where(ids > 0, fi, 0), minlength=n + 1)[1:]
    r = rotation_to_z(up)
    q = model.grid.centers(model.elems) @ r.T
    part_lo, part_hi = q.min(axis=0) - model.grid.h / 2, q.max(axis=0) + model.grid.h / 2
    pad = model.grid.h / 2 + ZONE_PAD_MM
    out = []
    for g in np.argsort(-load)[:MAX_ZONES] + 1:
        pts = q[ids == g]
        lo = np.maximum(pts.min(axis=0) - pad, part_lo)
        hi = np.minimum(pts.max(axis=0) + pad, part_hi)
        out.append(Zone(tuple(np.round(lo, 2).tolist()), tuple(np.round(hi, 2).tolist()), walls, infill))
    return out


def _depth_along(grid: VoxelGrid, pts: np.ndarray, dirs: np.ndarray, cap: float) -> np.ndarray:
    """How deep (mm) the cube at each centre point starts below the surface along each of ``dirs``
    (len(dirs), len(pts)), up to ``cap``: the plastic passed on the way out, in steps of h/3 (three per cube when
    axis-aligned). Partly filled cubes count with their fill, so a mostly empty cube kept for a thin
    edge doesn't push the surface out and the walls into the cube behind it."""
    step = grid.h / 3
    shape = np.array(grid.solid.shape)
    fill = grid.solid.astype(float) if grid.fill is None else grid.fill
    own = grid.index_of(pts)
    out = np.full((len(dirs), len(pts)), cap)
    for i, d in enumerate(dirs):
        passed = np.zeros(len(pts))
        going = np.ones(len(pts), dtype=bool)
        for k in range(1, int(np.ceil(cap / step)) + 1):
            idx = grid.index_of(pts + d * k * step)
            ok = np.all((idx >= 0) & (idx < shape), axis=1)
            f = np.zeros(len(pts))
            f[ok] = fill[tuple(idx[ok].T)]
            out[i] = np.where(going & (f == 0), passed, out[i])  # reached the outside
            going &= f > 0
            passed += np.where(going & np.any(idx != own, axis=1), f * step, 0.0)
    return out


@dataclass(frozen=True, eq=False)
class ReleasedStrain:
    """Elastic strain from the warp grid after release, in the print frame."""

    model: Model
    turn: np.ndarray
    elastic: np.ndarray  # (E, 6), engineering shear in Voigt order

    def on_grid(self, model: Model) -> np.ndarray | None:
        """Transfer strain to nearby solid cubes and rotate it into the part frame."""
        from scipy.spatial import cKDTree

        source = self.model.grid
        centers = model.grid.centers(model.elems) @ self.turn.T
        # A source cube's half diagonal covers points within the cube and tolerates
        # small differences at the boundary of the two discretizations.
        distance, idx = cKDTree(source.centers(self.model.elems)).query(
            centers, distance_upper_bound=np.sqrt(3) * source.h / 2 + 1e-9)
        found = np.isfinite(distance)
        if not found.any():
            return None
        elastic = self.elastic[idx[found]]
        elastic[:, 3:] *= 0.5  # engineering shear -> tensor shear
        tensor = self.turn.T @ voigt_tensor(elastic) @ self.turn
        i, j = np.asarray(VOIGT).T
        mapped = np.zeros((len(centers), 6))
        mapped[found] = tensor[:, i, j] * np.array([1, 1, 1, 2, 2, 2])
        return mapped


def evaluate(case: LoadCase, up, profile: Profile, shells: Shells = Shells(), printed: Printed | None = None,
             x0: np.ndarray | None = None, rtol: float = 1e-4, precond_cache: dict | None = None, *,
             large_rotations: bool = True, geometry_checks: bool = True,
             residual_strain: np.ndarray | None = None) -> dict:
    """Solve with the anisotropic material for build direction ``up``. With ``printed`` (from the
    G-code) the plastic in each cube and the line directions replace the shells model.
    ``residual_strain`` is the released elastic strain already mapped into part coordinates."""
    mat = material_for(profile)
    r = rotation_to_z(up)
    c = rotate_stiffness(mat.stiffness_print_frame(), r)
    scale = element_scale(case.model, up, shells, profile) if printed is None else printed.scale
    u, info = _solve(case, c, scale, mat.e_xy, x0=x0, rtol=rtol, precond_cache=precond_cache)
    stress = element_stress(case.model, c, scale, u)
    model = case.model
    need = required_safety(profile)
    do_bending = geometry_checks and large_rotations and info == 0 and large_motion(case, u)
    can_solve = (len(model.elems) <= GEOMETRY_MAX_CELLS and
                 (case.contact is None or len(case.contact[0]) == 0))
    # The warp solve already let the part deform freely. Use the mapped stress as an estimate of
    # that equilibrium state; supports, buckling and bending act on the load alone.
    locked = None if residual_strain is None else scale[:, None] * (residual_strain @ c.T)

    def indices(points: list[np.ndarray], with_locked: bool = True) -> dict:
        fis = point_indices(points, up, mat, scale, printed, locked if with_locked else None)
        k = case.concentration
        return fis if k is None else {mode: k.apply(fi, fis["material"]) for mode, fi in fis.items()}

    def summarize():
        return _summary(case, indices(points), u, info)

    points = read_surface(model, [stress, *surface_stress(model, c, scale, u)], scale)
    out = summarize()
    buckling = None
    checks = {}
    relevant = min(need, out["safety_factor"])
    if geometry_checks and info == 0 and _compression_needs_check(case, stress, scale, min(mat.e_xy, mat.e_z), relevant):
        if can_solve:
            try:
                buckling = buckling_load_factor(model, c, scale, case.fixed, stress)
            except (ArithmeticError, MemoryError, np.linalg.LinAlgError):
                pass  # An optional solve must leave the linear strength result available.
        checks["buckling"] = {"status": "solved", "load_factor": buckling[0]} if buckling else {
            "status": "unavailable", **_geometry_message("buckling_unavailable")}
    if do_bending:
        checks["bending"] = {"status": "unavailable", **_geometry_message("bending_unavailable")}
        if buckling is not None and buckling[0] <= 1:
            checks["bending"] = {"status": "unstable"}
        elif can_solve and out["safety_factor"] >= 0.25:
            try:
                solution = large_deflection(model, c, scale, case.forces, case.fixed, u)
            except (ArithmeticError, MemoryError, np.linalg.LinAlgError):
                solution = None
            if solution is not None:
                linear_mm = out["max_displacement_mm"]
                u, stress = solution
                points = read_surface(model, [stress, *surface_stress(model, c, scale, u, finite=True)], scale)
                out = summarize()
                checks["bending"] = {
                    "status": "solved", "linear_displacement_mm": linear_mm,
                    "displacement_mm": out["max_displacement_mm"],
                    **_geometry_message("large_deflection", rule="large_deflection",
                                        linear=round(linear_mm, 2), curved=round(out["max_displacement_mm"], 2)),
                }
    without = None
    if locked is not None:
        worst = max(fi[~case.ignore].max(initial=0) for fi in indices(points, with_locked=False).values())
        without = float(1 / worst) if worst > 0 else None
    if buckling is not None:
        factor, shape = buckling
        if factor <= need or factor < out["safety_factor"]:
            checks["buckling"].update(_geometry_message("buckling", rule="compression_buckling", factor=round(factor, 2)))
        if factor < out["safety_factor"]:
            movement = np.linalg.norm(shape[model.edof[:, ::3] // 3], axis=2).mean(axis=1)
            usable = ~case.ignore
            crit = np.argmax(np.where(usable, movement, -1) if usable.any() else movement)
            out.update(safety_factor=factor, mode="buckling", near_support=False,
                       critical_point=model.grid.centers(model.elems[crit]).tolist())
        if without is not None:
            without = min(without, factor)
    if locked is not None:
        grid = model.grid
        near = np.max(np.abs(grid.centers(model.elems) - out["critical_point"]), axis=1) <= grid.h * (1 + 1e-6)
        out["residual_stress"] = {"included": True,
                                  "peak_near_weak_spot_mpa": float(von_mises(locked[near]).max(initial=0)),
                                  "safety_factor_without": without}
        stress = stress + locked
    if checks:
        out["geometry_checks"] = checks
    out["verdict"] = verdict(out["safety_factor"], need)
    out["vm"] = von_mises(stress)
    out["u"] = u
    return out


def _geometry_message(key: str, *, rule: str | None = None, **params) -> dict:
    message = {"key": f"strength.geometry.{key}", "params": params}
    out = {"message": message, "detail": format_message(message)}
    if rule is not None:
        spec = load_data("rules")["rules"][rule]
        out.update(rule=rule, fixes=spec["fixes"])
    return out


def large_motion(case: LoadCase, u: np.ndarray) -> bool:
    """Compare peak movement with the span from its nearest support, even on a small tab."""
    distance = np.linalg.norm(u, axis=1)
    h = case.model.grid.h
    if distance.max() < 2 * h * LARGE_MOTION_SHARE:
        return False
    nodes = np.argwhere(case.model.node_index >= 0)
    held = case.held()
    moving = ~held & (distance >= 2 * h * LARGE_MOTION_SHARE)
    if not moving.any():
        return False
    from scipy.spatial import cKDTree

    span = cKDTree(nodes[held]).query(nodes[moving])[0] * h
    return bool(np.any(distance[moving] > LARGE_MOTION_SHARE * np.maximum(span, 2 * h)))


def _wall_runs(model: Model) -> tuple[np.ndarray, list]:
    """Contiguous occupied runs along each grid axis, and their lengths per cell."""
    cached = model.__dict__.get("_wall_runs")
    if cached is not None:
        return cached
    elems = model.elems
    spans = np.empty_like(elems)
    runs = []
    for axis in range(3):
        sides = [i for i in range(3) if i != axis]
        order = np.lexsort((elems[:, axis], elems[:, sides[0]], elems[:, sides[1]]))
        step = np.diff(elems[order], axis=0)
        ends = np.r_[0, np.flatnonzero((step[:, axis] != 1) | (step[:, sides] != 0).any(axis=1)) + 1, len(elems)]
        lengths = np.diff(ends)
        spans[order, axis] = np.repeat(lengths, lengths)
        runs.append((order, ends[:-1], lengths))
    model.__dict__["_wall_runs"] = (spans, runs)
    return spans, runs


def _compression_needs_check(case: LoadCase, stress: np.ndarray, scale: np.ndarray, e: float, relevant: float) -> bool:
    """Screen for a slender compressed load path with an Euler-order load.

    Use a permissive fraction of the cantilever value pi²/48 for a rectangular strip. Skip
    stress singularities and look through the wall, across the compressed axis. This is only a
    screen. Only buckling near the required margin or earlier than material failure matters.
    The eigenproblem uses the actual supports, full stress tensor and voxel geometry.
    """
    span = np.ptp(case.model.elems, axis=0) + 1
    if span.max() < BUCKLING_SLENDERNESS:
        return False
    strain = -stress[:, :3] / (e * scale[:, None])
    strain[case.ignore] = 0
    threshold = 0.03 / max(relevant, 1e-12)
    if np.max(strain * span**2) < threshold:
        return False
    sizes, runs = _wall_runs(case.model)
    for thin, (order, starts, lengths) in enumerate(runs):
        other = [axis for axis in range(3) if axis != thin]
        slenderness = sizes[:, other] / sizes[:, thin, None]
        possible = (slenderness >= BUCKLING_SLENDERNESS) & (strain[:, other] * slenderness**2 >= threshold)
        if not possible.any():
            continue
        # Compression through the wall thickness matters for buckling. A bent wall often has
        # matching tension on its other face, so one compressed face is insufficient evidence.
        force = np.add.reduceat(stress[order][:, other], starts, axis=0)
        stiffness = np.add.reduceat(scale[order], starts)
        average = np.empty((len(sizes), 2))
        average[order] = np.repeat(-force / (e * stiffness[:, None]), lengths, axis=0)
        if np.any(possible & (average * slenderness**2 >= threshold)):
            return True
    return False


def vibration(case: LoadCase, up, profile: Profile, shells: Shells = Shells(), extra_kg: float = 0.0) -> tuple[float, np.ndarray]:
    """Lowest natural frequency (Hz) of the part as it is held, and how it swings (mode shape).
    The plastic's own mass (walls, infill) plus ``extra_kg`` spread over the loaded nodes (something
    mounted on it). Resting faces and screw holes hold like springs here (they don't let go)."""
    mat = material_for(profile)
    c = rotate_stiffness(mat.stiffness_print_frame(), rotation_to_z(up))
    scale = element_scale(case.model, up, shells, profile)
    solid, infill = _zoned(case.model, up, shells, profile)
    kg = (solid + (1 - solid) * infill) * _fill(case.model) * case.model.grid.h**3 * 1e-6 * profile.material["density_g_cm3"]  # mm³ · g/cm³ -> kg
    nodes = (case.model.edof[:, 0::3] // 3).ravel()
    mass = np.bincount(nodes, np.repeat(kg / 8, 8), minlength=case.model.n_nodes)
    loaded = np.linalg.norm(case.forces, axis=1) > 0
    if extra_kg > 0 and loaded.any():
        mass[loaded] += extra_kg / loaded.sum()
    springs = None
    if case.contact is not None and len(case.contact[0]):
        nodes_c, n = case.contact
        k = CONTACT_STIFFNESS * mat.e_xy * case.model.grid.h
        springs = (nodes_c, n, np.full(len(nodes_c), k))
    return lowest_mode(case.model, c, scale, np.maximum(mass, 1e-12), case.fixed, springs)


def impact_factor(drop_mm: float, deflection_mm: float) -> float:
    """How many times its weight a load hits with when it falls ``drop_mm`` onto the part, which bends
    ``deflection_mm`` under the same load held still: 1 + √(1 + 2h/δ) (energy method, e.g. Hibbeler,
    Mechanics of Materials, impact loading). A load set down gently (h = 0) still counts double."""
    return 1 + float(np.sqrt(1 + 2 * max(drop_mm, 0.0) / max(deflection_mm, 1e-6)))


def evaluate_cases(cases: list[LoadCase], up, profile: Profile, shells: Shells = Shells(), printed: Printed | None = None,
                   x0: list[np.ndarray | None] | None = None, rtol: float = 1e-4,
                   precond_cache: dict | None = None, *, large_rotations: bool = True, geometry_checks: bool = True,
                   released: ReleasedStrain | None = None) -> dict:
    """``evaluate`` for every case; the weakest one is returned, with all safety factors in ``cases``."""
    starts = x0 if x0 is not None else [None] * len(cases)
    residual = None if released is None else released.on_grid(cases[0].model)
    results = [evaluate(c, up, profile, shells, printed, x0=s, rtol=rtol, precond_cache=precond_cache,
                        large_rotations=large_rotations, geometry_checks=geometry_checks, residual_strain=residual)
               for c, s in zip(cases, starts)]
    k = int(np.argmin([r["safety_factor"] for r in results]))
    worst = results[k]
    worst["case"] = cases[k].number
    worst["cases"] = [{"case": c.number, "safety_factor": r["safety_factor"], "verdict": r["verdict"]} for c, r in zip(cases, results)]
    for brief, result in zip(worst["cases"], results):
        if "geometry_checks" in result:
            brief["geometry_checks"] = result["geometry_checks"]
    worst["case_fi"] = []
    for result in results:
        limits = (result["fi_layers_max"], result["fi_material_max"])
        buckling = result.get("geometry_checks", {}).get("buckling", {}).get("load_factor")
        worst["case_fi"].append(limits if buckling is None else (*limits, 1 / buckling))
    worst["_cases_converged"] = all(r["solver_converged"] for r in results)
    worst["_u_all"] = [r["u"] for r in results]
    if residual is not None:
        report = worst["residual_stress"]
        baseline = min((r["residual_stress"]["safety_factor_without"] for r in results
                        if r["residual_stress"]["safety_factor_without"] is not None), default=None)
        report["safety_factor_without"] = baseline
        safety = worst["safety_factor"]
        report["safety_factor_change"] = float(safety - baseline) if baseline is not None and np.isfinite(safety) else None
    return worst


def _carried_concentration(case: LoadCase, new_model: Model, pad: np.ndarray, is_new: np.ndarray) -> Concentration | None:
    """The corners on the grown grid: kept where the part is unchanged; a corner the new plastic touches
    (a fillet or rib there) is no longer the same corner, and the grid sees the added plastic itself."""
    k = case.concentration
    if k is None:
        return None
    from scipy.ndimage import binary_dilation

    index = np.full(new_model.grid.solid.shape, -1)
    index[tuple(new_model.elems.T)] = np.arange(len(new_model.elems))
    old = index[tuple((case.model.elems + pad).T)]  # old cube -> new cube
    added = np.zeros(new_model.grid.solid.shape, dtype=bool)
    added[tuple(new_model.elems[is_new].T)] = True
    touched = binary_dilation(added, np.ones((3, 3, 3)))[tuple(new_model.elems.T)]  # a round fills a corner diagonally
    target, cubes = old[k.target], old[k.cubes]
    # A corner's cubes go together (they share their readings): the ones a cube deeper, which the new plastic
    # doesn't touch, would stay as sharp as before (T-782).
    _, corner = np.unique(cubes[:, :2].reshape(len(cubes), -1), axis=0, return_inverse=True)
    corner = corner.ravel()
    changed = np.bincount(corner, weights=touched[target]) > 0
    keep = ~changed[corner] & ~touched[cubes[:, :2]].any(axis=(1, 2))
    if not keep.any():
        return None
    return Concentration(target[keep], cubes[keep], k.kt[keep], k.both[keep], k.slack[keep], k.meets[keep], k.short[keep], k.post[keep])


def augment_cases(cases: list[LoadCase], new_solid: np.ndarray, new_fill: np.ndarray | None,
                  pad_lo: tuple[int, int, int] = (0, 0, 0)) -> tuple[list[LoadCase], np.ndarray]:
    """Map ``cases`` onto an expanded voxel grid (``new_solid`` must be a superset of the shifted
    original grid) without re-voxelising or calling mesh booleans. Returns ``(new_cases, node_map)``
    where ``node_map[old_node_id] = new_node_id`` (usable to warm-start CG)."""
    old_model = cases[0].model
    old_grid = old_model.grid
    pad = np.asarray(pad_lo, dtype=int)
    new_origin = old_grid.origin - pad * old_grid.h
    new_grid = VoxelGrid(new_solid, new_origin, old_grid.h, new_fill)
    new_model = build_model(new_grid)
    new_model.holes = old_model.holes

    old_coords = np.argwhere(old_model.node_index >= 0)
    old_ids = old_model.node_index[tuple(old_coords.T)]
    new_ids = new_model.node_index[tuple((old_coords + pad).T)]
    node_map = np.empty(old_model.n_nodes, dtype=np.int64)
    node_map[old_ids] = new_ids

    new_shape = new_solid.shape
    old_mask = np.zeros(new_shape, dtype=bool)
    old_elems_shifted = old_model.elems + pad
    old_mask[tuple(old_elems_shifted.T)] = True
    is_new_elem = ~old_mask[tuple(new_model.elems.T)]
    elem_corners = _element_nodes(new_model, np.arange(len(new_model.elems)))

    out = []
    for case in cases:
        forces = np.zeros((new_model.n_nodes, 3))
        forces[node_map] = case.forces
        fixed = np.zeros(new_model.n_nodes, dtype=bool)
        fixed[node_map] = case.fixed
        contact = None if case.contact is None else (node_map[case.contact[0]], case.contact[1].copy())
        ign_grid = np.zeros(new_shape, dtype=bool)
        ign_elems = old_model.elems[case.ignore] + pad
        ign_grid[tuple(ign_elems.T)] = True
        ignore = ign_grid[tuple(new_model.elems.T)]
        bc_nodes = fixed | (np.abs(forces).sum(axis=1) > 0)
        if contact is not None:
            bc_nodes[contact[0]] = True
        ignore = ignore | (is_new_elem & bc_nodes[elem_corners].any(axis=1))
        out.append(LoadCase(new_model, forces, fixed, ignore, number=case.number, contact=contact,
                            concentration=_carried_concentration(case, new_model, pad, is_new_elem)))
    return out, node_map


def map_displacement(n_new_nodes: int, node_map: np.ndarray, u_old: np.ndarray | None) -> np.ndarray | None:
    """Transfer nodal displacements from the original model to an augmented model for CG warm start."""
    if u_old is None:
        return None
    u_new = np.zeros((n_new_nodes, 3))
    u_new[node_map] = u_old
    return u_new


def rasterize_edit_onto_grid(old_grid: VoxelGrid, pieces: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray, tuple[int, int, int], float]:
    """Union closed addition triangle ``pieces`` onto ``old_grid`` in voxel space (no mesh booleans).
    Each piece is rasterised over its own local sub-box so overlapping prisms never cancel out.
    Returns ``(new_solid, new_fill, pad_lo, added_mm3)``."""
    from . import voxel

    valid = [p for p in pieces if len(p) > 0 and np.isfinite(p).all()]
    if not valid:
        fill = old_grid.solid.astype(float) if old_grid.fill is None else old_grid.fill.copy()
        return old_grid.solid.copy(), fill, (0, 0, 0), 0.0
    h = old_grid.h
    all_pts = np.concatenate([p.reshape(-1, 3) for p in valid])
    lo, hi = all_pts.min(axis=0), all_pts.max(axis=0)
    old_shape = np.array(old_grid.solid.shape, dtype=int)
    old_lo = old_grid.origin
    old_hi = old_grid.origin + old_shape * h
    pad_lo = np.maximum(np.ceil((old_lo - lo) / h).astype(int), 0)
    pad_hi = np.maximum(np.ceil((hi - old_hi) / h).astype(int), 0)
    new_shape = old_shape + pad_lo + pad_hi
    new_origin = old_lo - pad_lo * h

    old_fill = old_grid.solid.astype(float) if old_grid.fill is None else old_grid.fill
    new_solid = np.zeros(tuple(new_shape), dtype=bool)
    new_fill = np.zeros(tuple(new_shape), dtype=float)
    sl_old = tuple(slice(int(pad_lo[k]), int(pad_lo[k] + old_shape[k])) for k in range(3))
    new_solid[sl_old] = old_grid.solid
    new_fill[sl_old] = old_fill
    before_vol = float(new_fill.sum())

    for piece in valid:
        pm = Mesh(piece)
        plo, phi = piece.reshape(-1, 3).min(axis=0), piece.reshape(-1, 3).max(axis=0)
        i0 = np.maximum(np.floor((plo - new_origin) / h).astype(int), 0)
        i1 = np.minimum(np.ceil((phi - new_origin) / h).astype(int), new_shape)
        sub_shape = i1 - i0
        if np.any(sub_shape <= 0):
            continue
        sub_origin = new_origin + i0 * h
        pf = voxel._fill(pm, sub_origin, h, sub_shape)
        ps = voxel._solid(pm, sub_origin, h, sub_shape) | (pf >= voxel.FILL_MIN)
        sl = tuple(slice(int(i0[k]), int(i1[k])) for k in range(3))
        new_fill[sl] = np.maximum(new_fill[sl], np.where(ps, np.maximum(pf, voxel.FILL_MIN), 0.0))
        new_solid[sl] |= ps

    added_mm3 = max(0.0, float(new_fill.sum()) - before_vol) * h**3
    return new_solid, new_fill, (int(pad_lo[0]), int(pad_lo[1]), int(pad_lo[2])), added_mm3


def cases_safety(cases: list[LoadCase], ups: np.ndarray, profile: Profile, shells: Shells = Shells()) -> np.ndarray:
    """Worst-case ``orientation_safety`` over all cases."""
    return np.min([orientation_safety(c, ups, profile, shells) for c in cases], axis=0)


def orientation_safety(case: LoadCase, ups: np.ndarray, profile: Profile, shells: Shells = Shells()) -> np.ndarray:
    """Safety factor for many build directions from ONE isotropic solve.

    Rotating the stress field is much cheaper than re-solving; anisotropy shifts the
    load paths only a little, which is fine for ranking orientations.
    """
    mat = material_for(profile)
    iso = Material(mat.e_xy, mat.e_xy, mat.nu_xy, mat.nu_xy)
    c = iso.stiffness_print_frame()
    scale = element_scale(case.model, None, shells, profile)
    u, _ = _solve(case, c, scale, mat.e_xy)
    stress = element_stress(case.model, c, scale, u)
    out = []
    for up in ups:
        # Shells as walls all round: where the top/bottom layers sit changes the load paths only a little.
        fl, fp = failure_indices(stress, np.asarray(up, float), mat, scale)
        worst = max(fl[~case.ignore].max(initial=0), fp[~case.ignore].max(initial=0))
        out.append(1 / worst if worst > 0 else np.inf)
    return np.array(out)


def point_indices(points: list[np.ndarray], up, mat: Material, scale: np.ndarray, printed: Printed | None = None,
                  locked: np.ndarray | None = None) -> dict[str, np.ndarray]:
    """Failure index per cube for each way to break (``MODES``: layers, material, and from the G-code lines
    and seams), each at its worst over the stresses read at the cube's centre and its sides on the surface
    (``points``, see ``fea.surface_stress``; T-750)."""
    up = np.asarray(up, float)
    out: dict[str, np.ndarray] = {}
    for s in points:
        s = s if locked is None else s + locked
        fi_layer, fi_plane = failure_indices(s, up, mat, scale, None if printed is None else printed.bond)
        each = {"layers": fi_layer, "material": fi_plane}
        if printed is not None:
            each["lines"] = lines_index(s, up, mat, printed)
            if printed.seam is not None:
                each["seam"] = seam_index(s, mat, printed)
        out = {k: v if k not in out else np.maximum(out[k], v) for k, v in each.items()}
    return out


def seam_index(stress: np.ndarray, mat: Material, printed: Printed) -> np.ndarray:
    """Failure index for a wall loop pulled apart along its lines where it starts and ends (T-722). The
    loop's end is laid against its start, which has cooled: the same weld as between layers, so that
    share of the cube's walls holds only the layer bond along the lines (until calibrated, like
    ``lines_index``; with the heat model, as far as the joint beside it healed: ``Printed.side_bond``, T-727);
    the rest holds the plastic's own strength. Only tension along the lines counts."""
    s = printed.seam
    along = np.einsum("ei,eij,ej->e", printed.lines, voigt_tensor(stress), printed.lines)
    bond = mat.strength_z if printed.side_bond is None else mat.strength_z * printed.side_bond
    strength = (1 - s) * mat.strength_xy + s * bond
    return np.where(s > 0, np.maximum(along, 0) / strength / np.maximum(printed.scale, 1e-3), 0.0)


def failure_indices(stress: np.ndarray, up: np.ndarray, mat: Material, scale: np.ndarray, bond: np.ndarray | None = None):
    """(layer, in-plane) failure index per element; ≥ 1 means expected to break.

    Layer: tension across layers and shear along them vs. interlayer strength, times ``bond`` per
    element where the heat model says the layers fused better or worse than usual.
    In-plane: von Mises vs. in-plane strength. Sparse infill is weaker by ``scale``.
    """
    up = up / np.linalg.norm(up)
    s = voigt_tensor(stress)
    traction = s @ up
    normal = traction @ up
    shear = np.linalg.norm(traction - normal[:, None] * up, axis=1)
    allow = np.maximum(scale, 1e-3)
    layer_strength = mat.strength_z if bond is None else mat.strength_z * bond
    fi_layer = np.hypot(np.maximum(normal, 0), shear) / (allow * layer_strength)
    sx, sy, sz, syz, sxz, sxy = stress.T
    vm = np.sqrt(0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3 * (syz**2 + sxz**2 + sxy**2))
    fi_plane = vm / mat.strength_xy / allow
    return fi_layer, fi_plane


def layer_index(cases: list[LoadCase], up, profile: Profile, shells: Shells = Shells()) -> np.ndarray:
    """Per cube, the largest share of the layer bond's strength any load case uses (the "Layer" index of
    ``failure_indices``): where the layers must hold, so the heat window can ask for a better bond there
    (importance.py). Cubes right at loads and supports are capped at the highest value elsewhere: their
    stress only grows as the grid gets finer, and it shouldn't outrank a real weak spot."""
    mat = material_for(profile)
    c = rotate_stiffness(mat.stiffness_print_frame(), rotation_to_z(up))
    out = np.zeros(len(cases[0].model.elems))
    for case in cases:
        scale = element_scale(case.model, up, shells, profile)
        u, _ = _solve(case, c, scale, mat.e_xy)
        fl = failure_indices(element_stress(case.model, c, scale, u), np.asarray(up, float), mat, scale)[0]
        out = np.maximum(out, np.minimum(fl, fl[~case.ignore].max(initial=0)))
    return out


def lines_index(stress: np.ndarray, up: np.ndarray, mat: Material, printed: Printed) -> np.ndarray:
    """Failure index for printed lines pulled or slid apart sideways (a bolt tearing out through
    the walls). Neighbouring lines in a layer are welded like layers are, so their bond is taken as
    the layer bond (until calibrated), scaled with the heat model by how far that joint healed
    (``Printed.side_bond``, T-727). Counts only as far as the lines in a cube run one way: where
    they cross (grid infill, alternating solid layers) the other lines carry the load."""
    up = up / np.linalg.norm(up)
    across = np.cross(up, printed.lines)
    across /= np.maximum(np.linalg.norm(across, axis=1, keepdims=True), 1e-12)
    traction = np.einsum("eij,ej->ei", voigt_tensor(stress), across)
    normal = np.einsum("ei,ei->e", traction, across)
    shear = np.linalg.norm(traction - normal[:, None] * across, axis=1)
    strength = mat.strength_z if printed.side_bond is None else mat.strength_z * printed.side_bond
    return printed.aligned * np.hypot(np.maximum(normal, 0), shear) / strength / np.maximum(printed.scale, 1e-3)


def von_mises(stress: np.ndarray) -> np.ndarray:
    """Von Mises stress (MPa) per element, the usual colour of FEA results."""
    sx, sy, sz, syz, sxz, sxy = stress.T
    return np.sqrt(0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3 * (syz**2 + sxz**2 + sxy**2))


def refine(tris: np.ndarray, max_edge: float, max_tris: int = 120_000) -> np.ndarray:
    """Split triangles into four until their edges are at most ``max_edge``: a display mesh fine
    enough to show the stress field (CAD exports often have huge flat triangles)."""
    return _refine_with_source(tris, max_edge, max_tris)[0]


def surface_values(model: Model, values: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Element values at every triangle corner, from the element just inside the surface there
    (the true element results, so the colours match the reported peak; nodal averaging smooths it away).
    Corners whose inside point misses the voxels get the node-averaged value."""
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    corners = tris.reshape(-1, 3)
    inward = corners - np.repeat(n, 3, axis=0) * model.grid.h * 0.5
    elem_id = np.full(model.grid.solid.shape, -1)
    elem_id[tuple(model.elems.T)] = np.arange(len(model.elems))
    ids = _lookup(inward, model.grid, elem_id)
    smooth = sample_nodes(model, node_average(model, values), corners)
    return np.where(ids >= 0, values[np.maximum(ids, 0)], smooth)


def node_average(model: Model, values: np.ndarray) -> np.ndarray:
    """Element values averaged onto the nodes around them (smooth colours, like FEA post-processing)."""
    nodes = (model.edof[:, 0::3] // 3).ravel()
    total = np.bincount(nodes, np.repeat(values, 8), minlength=model.n_nodes)
    return total / np.maximum(np.bincount(nodes, minlength=model.n_nodes), 1)


def sample_nodes(model: Model, node_values: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Trilinear interpolation of node values (n,) or (n, k) at points; corners without a node are left out."""
    grid = model.grid
    shape = np.array(model.node_index.shape)
    g = (pts - grid.origin) / grid.h
    i0 = np.clip(np.floor(g).astype(int), 0, shape - 2)
    f = np.clip(g - i0, 0.0, 1.0)
    vals = node_values.reshape(len(node_values), -1)
    acc = np.zeros((len(pts), vals.shape[1]))
    wsum = np.zeros(len(pts))
    for corner in np.ndindex(2, 2, 2):
        d = np.array(corner)
        idx = model.node_index[tuple((i0 + d).T)]
        w = np.prod(np.where(d == 1, f, 1 - f), axis=1) * (idx >= 0)
        acc += w[:, None] * vals[np.maximum(idx, 0)]
        wsum += w
    out = acc / np.maximum(wsum, 1e-12)[:, None]
    return out[:, 0] if node_values.ndim == 1 else out


def verdict(sf: float, need: float = 2.0) -> str:
    return "fine" if sf >= need else "borderline" if sf >= 1 else "likely to break"


def _summary(case: LoadCase, fis: dict[str, np.ndarray], u, info) -> dict:
    """``fis``: failure index per cube for each way to break (see ``point_indices``)."""
    ok = ~case.ignore
    masked = {k: np.where(ok, v, 0) for k, v in fis.items()}
    peak = {k: float(v.max(initial=0)) for k, v in masked.items()}
    worst = max(peak.values())
    # On a tie the layers decide, then the plastic itself, then the G-code's lines and seams.
    mode = next(k for k in ("layers", "material", "lines", "seam") if k in peak and peak[k] >= worst)
    worst_layer, worst_plane = peak["layers"], peak["material"]
    crit = int(np.argmax(masked[mode]))
    sf = float(1 / worst) if worst > 0 else float("inf")
    grid = case.model.grid
    held = grid.origin + np.argwhere(case.model.node_index >= 0)[case.held()] * grid.h  # node ids follow this order
    centre = grid.centers(case.model.elems[crit])
    near = bool(len(held)) and float(np.linalg.norm(held - centre, axis=1).min()) <= NEAR_SUPPORT_VOXELS * grid.h
    return {
        "fi_layers_max": float(worst_layer),  # what the layer bond uses of its strength (for material swaps)
        "fi_material_max": float(worst_plane),
        "near_support": near,
        "safety_factor": sf,
        "verdict": verdict(sf),
        # "layers": layers pull/shear apart; "material": the plastic itself yields; detailed level only:
        # "lines": neighbouring lines in a layer pull apart, "seam": a wall loop opens where it starts and ends
        "mode": mode,
        "critical_point": case.model.grid.centers(case.model.elems[crit]).tolist(),
        "max_displacement_mm": float(np.linalg.norm(u, axis=1).max()),
        "solver_converged": info == 0,
        "fi": np.maximum.reduce(list(fis.values())),
        "fi_plastic": fis["material"],  # the plastic itself alone: how each wall is loaded (corners.py, zoom boxes)
    }


def face_values(mesh: Mesh, grid: VoxelGrid, model: Model, values: np.ndarray) -> np.ndarray:
    """Element values mapped to triangles (via the voxel just inside each triangle)."""
    normals, _ = mesh.normals_and_areas()
    elem_id = np.full(grid.solid.shape, -1)
    elem_id[tuple(model.elems.T)] = np.arange(len(model.elems))
    pts = mesh.triangles.mean(axis=1) - normals * grid.h * 0.5
    ids = _lookup(pts, grid, elem_id)
    return np.where(ids >= 0, values[np.maximum(ids, 0)], 0.0)


def _surface_elements(tris, normals, grid: VoxelGrid, elem_id) -> np.ndarray:
    """Voxels just inside a face: sampled every h/2 over each triangle (CAD faces are often two
    huge triangles; sampling only their corners held or loaded the part at a few points)."""
    lo, hi = grid.origin - grid.h, grid.origin + (np.array(grid.solid.shape) + 1) * grid.h
    fine, src = _refine_with_source(tris, grid.h / 2, box=(lo, hi))
    n = normals[src]
    pts = np.concatenate([fine.mean(axis=1), fine.reshape(-1, 3)])
    inward = np.concatenate([n, np.repeat(n, 3, axis=0)])
    ids = _lookup(pts - inward * grid.h * 0.5, grid, elem_id)
    return np.unique(ids[ids >= 0])


def _refine_with_source(tris: np.ndarray, max_edge: float, max_tris: int = 2_000_000,
                        box: tuple[np.ndarray, np.ndarray] | None = None) -> tuple[np.ndarray, np.ndarray]:
    """``refine`` that also says which input triangle each small one came from. ``box`` (lo, hi): pieces
    entirely outside it are dropped as they are cut (a zoom box needs only its part of a big face)."""
    src = np.arange(len(tris))
    while True:
        if box is not None:
            keep = np.all(tris.max(axis=1) >= box[0], axis=1) & np.all(tris.min(axis=1) <= box[1], axis=1)
            tris, src = tris[keep], src[keep]
        edges = np.linalg.norm(tris - np.roll(tris, 1, axis=1), axis=2).max(axis=1)
        long = edges > max_edge
        if not long.any() or len(tris) + 3 * long.sum() > max_tris:
            return tris, src
        a, b, c = tris[long, 0], tris[long, 1], tris[long, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        split = np.stack([np.stack(t, axis=1) for t in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))], axis=1).reshape(-1, 3, 3)
        tris = np.concatenate([tris[~long], split])
        src = np.concatenate([src[~long], np.repeat(src[long], 4)])


def _lookup(pts, grid: VoxelGrid, elem_id) -> np.ndarray:
    idx = grid.index_of(pts)
    inside = np.all((idx >= 0) & (idx < np.array(grid.solid.shape)), axis=1)
    out = np.full(len(pts), -1)
    out[inside] = elem_id[tuple(idx[inside].T)]
    return out


def _element_nodes(model: Model, elems: np.ndarray) -> np.ndarray:
    return model.edof[elems][:, 0::3] // 3


def singular_rings(h: float) -> int:
    """Cube rings left out around loads and supports on a grid of ``h`` mm cubes (see SINGULAR_MM)."""
    return max(SINGULAR_RINGS, int(np.ceil(SINGULAR_MM / h - 1e-6)))


def _grow(mask: np.ndarray, model: Model, elem_id) -> np.ndarray:
    """Add face neighbours of masked elements (stresses next to point loads are not meaningful)."""
    idx = model.elems[mask]
    out = mask.copy()
    shape = np.array(model.grid.solid.shape)
    for d in np.vstack([np.eye(3, dtype=int), -np.eye(3, dtype=int)]):
        n = idx + d
        ok = np.all((n >= 0) & (n < shape), axis=1)
        ids = elem_id[tuple(n[ok].T)]
        out[ids[ids >= 0]] = True
    return out
