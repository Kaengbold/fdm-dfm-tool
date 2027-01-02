"""Check the quick strength result against CalculiX, an independent FEA solver (T-784).

Both get the same part, loads and material values, so a difference comes from our maths, not from the
material data:

  same    the app's own cubes, materials and node forces solved by CalculiX: is our solver right?
  smooth  a fine mesh of the real outline (second-order prisms): what do the cubes, the corner
          factor and the way loads are applied cost?

    python tools/ccx_check.py [smooth|same|self] [shape ...]      # no shape: all of them

"self" checks the reference itself against textbook cases. Needs gmsh (pip) and CalculiX: set CCX to the
ccx program. Only for checking: neither is part of the app. Inside corners drawn sharp get the 0.2 mm
rounding the app assumes, since a perfectly sharp corner has no finite stress to compare.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.polygon import orient

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "core"), str(ROOT / "core" / "tests")]

from fdmcore import api, strength as st  # noqa: E402
from fdmcore.fea import solve, element_stress, rotate_stiffness  # noqa: E402
from fdmcore.mesh import to_binary_stl  # noqa: E402
from test_wall_advice import extrude_poly  # noqa: E402

CCX = os.environ.get("CCX", "ccx")
SOLVER = os.environ.get("CCX_SOLVER", "SPOOLES")  # PARDISO is several times faster, but needs Intel's MKL beside ccx
G = 9.81
MAX_PRISMS = 40_000  # about 120 000 nodes, 2 GB in CalculiX
DRAWN_SHARP = 0.2  # mm, the rounding the app assumes at a sharp inside corner
NEAR_CLAMP = 3.0  # mm (strength.SINGULAR_MM): a rigid clamp peaks at its rim in any FEA, so neither side counts it
PROFILE = {"printer": "bambu_a1", "material": "pla", "nozzle": "0.4"}


@dataclass
class Shape:
    """An outline in x/y pulled up to ``thick`` along z. ``hold`` / ``load``: a point on the face."""
    poly: Polygon
    thick: float
    hold: tuple
    load: tuple
    direction: tuple
    kg: float
    up: tuple = (0, 0, 1)  # build direction
    rounding: float = DRAWN_SHARP


def l_bracket(r: float) -> Shape:
    s = box(0, 0, 60, 5).union(box(0, 0, 5, 40))
    if r:
        s = s.union(box(5, 5, 5 + r, 5 + r).difference(Point(5 + r, 5 + r).buffer(r, 32)))
    return Shape(s, 30, (0, 20), (40, 5), (0, -1, 0), 10, rounding=0 if r else DRAWN_SHARP)


def beam(extra: float, up) -> Shape:
    """Tensile bar like the user's: wide ends, rounded shoulders, a thin middle ``extra`` mm longer."""
    half, end, r = 5.0, 8.0, 3.0
    h = 2 * end + 8 + extra
    s = box(-10, 0, 10, end).union(box(-10, h - end, 10, h)).union(box(-half, 1, half, h - 1))
    s = s.buffer(r, 32).buffer(-r, 32)
    return Shape(s, 5, (0, 0), (0, h), (0, 1, 0), 50, up, 0)


def neck(ratio: float, bend: bool) -> Shape:
    """A short 4 mm section between two thick ends."""
    h = 20 + 4 * ratio
    s = box(-6, 0, 6, 10).union(box(-2, 9, 2, h - 9)).union(box(-6, h - 10, 6, h))
    return Shape(s, 10, (0, 0), (0, h), (1, 0, 0) if bend else (0, 1, 0), 5 if bend else 40)


def c_hook(up=(0, 0, 1)) -> Shape:
    """Half a ring with straight ends: bends like a hook, and no side of it lies along the cubes."""
    ring = Point(0, 0).buffer(18, 64).difference(Point(0, 0).buffer(10, 64)).intersection(box(0, -20, 20, 20))
    return Shape(ring.union(box(-10, 10, 0.01, 18)).union(box(-10, -18, 0.01, -10)).buffer(0), 10,
                 (-10, 14), (-10, -14), (0, -1, 0), 10, up, 0)


SHAPES = {
    "cantilever": lambda: Shape(box(0, 0, 80, 8), 12, (0, 4), (80, 4), (0, -1, 0), 4),
    "cantilever standing": lambda: Shape(box(0, 0, 80, 8), 12, (0, 4), (80, 4), (0, -1, 0), 4, (1, 0, 0)),
    "hole plate": lambda: Shape(box(-15, 0, 15, 70).difference(Point(0, 35).buffer(4, 32)), 5, (0, 0), (0, 70),
                                (0, 1, 0), 50, rounding=0),
    "beam flat": lambda: beam(0, (0, 0, 1)),
    "beam standing": lambda: beam(0, (0, 1, 0)),
    "beam standing +30": lambda: beam(30, (0, 1, 0)),
    "bracket sharp": lambda: l_bracket(0),
    "bracket r3": lambda: l_bracket(3),
    "neck 1 pull": lambda: neck(1, False),
    "neck 1 bend": lambda: neck(1, True),
    "neck 3 pull": lambda: neck(3, False),
    "neck 3 bend": lambda: neck(3, True),
    # Never used to tune the corner factors or surface readings (T-785, T-786): a blind check of them.
    "wall hook": lambda: Shape(box(0, 0, 6, 60).union(box(5, 10, 40, 18)).union(box(34, 17, 40, 28)), 15,
                               (0, 30), (25, 18), (0, -1, 0), 12),
    "free L standing": lambda: Shape(box(0, 0, 40, 4).union(box(0, 0, 4, 45)), 20, (40, 2), (2, 45), (1, 0, 0), 1.5, (0, 1, 0)),
    "gusset": lambda: Shape(Polygon([(0, 0), (50, 0), (50, 4), (14, 4), (4, 14), (4, 50), (0, 50)]), 20,
                            (0, 25), (35, 4), (0, -1, 0), 8),
    "slanted arm": lambda: Shape(box(0, 0, 8, 50).union(Polygon([(7, 12), (47, 32), (44, 38), (7, 19.5)])), 12,
                                 (0, 25), (45.5, 35), (0, -1, 0), 5),
    "strap with hole": lambda: Shape(Polygon([(0, 0), (16, 0), (16, 60), (0, 60)]).difference(Point(8, 30).buffer(3.2, 32)), 4,
                                     (8, 0), (8, 60), (1, 0, 0), 1, rounding=0),
    "c-hook": c_hook,
    "c-hook standing": lambda: c_hook((0, 1, 0)),
}


# ---- the reference -------------------------------------------------------------------------------------------

def engineering_constants(mat, up) -> str:
    """CalculiX's own orthotropic input, so a slip in our stiffness matrix would show."""
    k = int(np.argmax(np.abs(up)))  # build axis; only axis-aligned ones are used here
    e = np.full(3, mat.e_xy)
    e[k] = mat.e_z
    g_plane, g_layer = mat.e_xy / (2 * (1 + mat.nu_xy)), mat.e_z / (2 * (1 + mat.nu_zx))

    def nu(i, j):  # contraction along j when pulled along i
        return mat.nu_xy if k not in (i, j) else mat.nu_zx * e[i] / mat.e_z

    def g(i, j):
        return g_layer if k in (i, j) else g_plane

    v = [*e, nu(0, 1), nu(0, 2), nu(1, 2), g(0, 1), g(0, 2), g(1, 2)]
    return ",".join(f"{x:.8g}" for x in v[:8]) + f",\n{v[8]:.8g},293."


def run_ccx(text: str) -> tuple[np.ndarray, np.ndarray]:
    """(displacements (N, 3), stress (N, 6) xx yy zz yz xz xy) at the nodes, in node order."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "job.inp").write_text(text)
        env = {"OMP_NUM_THREADS": "3", **os.environ}
        p = subprocess.run([CCX, "-i", "job"], cwd=d, env=env, capture_output=True, text=True, errors="replace")
        frd = Path(d, "job.frd")
        if p.returncode or not frd.exists() or "*ERROR" in p.stdout:
            raise RuntimeError(p.stdout[-1500:])
        out, block = {}, None
        for line in frd.read_text(errors="replace").splitlines():
            if line.startswith(" -4"):
                block = line.split()[1] if line.split()[1] in ("DISP", "STRESS") else None
                out.setdefault(block, [])
            elif line.startswith(" -1") and block:
                n = 3 if block == "DISP" else 6
                out[block].append([float(line[3:13])] + [float(line[13 + 12 * i:25 + 12 * i]) for i in range(n)])
            elif line.startswith(" -3"):
                block = None
    u, s = (np.array(out[k]) for k in ("DISP", "STRESS"))
    u, s = u[np.argsort(u[:, 0]), 1:], s[np.argsort(s[:, 0]), 1:]
    return u, s[:, [0, 1, 2, 4, 5, 3]]  # CalculiX writes xx yy zz xy yz zx


def deck(nodes, elements, materials, fixed, forces) -> str:
    """``elements``: [(type, node ids (E, k) from 0, material name)]; ``materials``: {name: elastic lines}."""
    out = ["*NODE,NSET=ALL"]
    out += [f"{i + 1},{x:.9g},{y:.9g},{z:.9g}" for i, (x, y, z) in enumerate(nodes)]
    n = 0
    for kind, conn, name in elements:
        out.append(f"*ELEMENT,TYPE={kind},ELSET=S{name}")
        for row in conn + 1:
            n += 1
            ids = [str(n), *map(str, row)]
            out.append(",".join(ids[:12]) + ("," if len(ids) > 12 else ""))
            if len(ids) > 12:
                out.append(",".join(ids[12:]))
    for name, lines in materials.items():
        out += [f"*MATERIAL,NAME=M{name}", "*ELASTIC,TYPE=ENGINEERING CONSTANTS", lines,
                f"*SOLID SECTION,ELSET=S{name},MATERIAL=M{name}"]
    out += ["*BOUNDARY"] + [f"{i + 1},1,3" for i in fixed]
    out += ["*STEP", f"*STATIC,SOLVER={SOLVER}", "*CLOAD"]
    out += [f"{i + 1},{a + 1},{forces[i, a]:.9g}" for i, a in np.argwhere(forces != 0)]
    return "\n".join(out + ["*NODE FILE", "U", "*EL FILE", "S", "*END STEP", ""])


def outline_mesh(poly: Polygon, fine: float, coarse: float):
    """Second-order triangles of an outline: small where it bends (holes, rounded corners), larger elsewhere."""
    import gmsh

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    loops, bends = [], []
    for ring in (orient(poly).exterior, *orient(poly).interiors):
        xy = np.asarray(ring.coords)[:-1]
        size = np.minimum(np.linalg.norm(xy - np.roll(xy, 1, 0), axis=1), np.linalg.norm(xy - np.roll(xy, -1, 0), axis=1))
        pts = [gmsh.model.geo.addPoint(x, y, 0) for x, y in xy]
        bends += [p for p, s in zip(pts, size) if s < 1.0]
        lines = [gmsh.model.geo.addLine(a, b) for a, b in zip(pts, pts[1:] + pts[:1])]
        loops.append(gmsh.model.geo.addCurveLoop(lines))
    gmsh.model.geo.addPlaneSurface(loops)
    gmsh.model.geo.synchronize()
    if bends:
        f = gmsh.model.mesh.field
        d, t = f.add("Distance"), f.add("Threshold")
        f.setNumbers(d, "PointsList", bends)
        for k, v in (("InField", d), ("SizeMin", fine), ("SizeMax", coarse), ("DistMin", fine * 2), ("DistMax", fine * 2 + 4 * coarse)):
            f.setNumber(t, k, v)
        f.setAsBackgroundMesh(t)
    for k in ("MeshSizeExtendFromBoundary", "MeshSizeFromPoints"):
        gmsh.option.setNumber(f"Mesh.{k}", 0)
    gmsh.option.setNumber("Mesh.MeshSizeMax", coarse)
    gmsh.model.mesh.generate(2)
    gmsh.model.mesh.setOrder(2)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    _, tri = gmsh.model.mesh.getElementsByType(9)
    gmsh.finalize()
    used, inv = np.unique(tri, return_inverse=True)
    order = np.argsort(tags)
    xy = xyz.reshape(-1, 3)[order[np.searchsorted(tags, used, sorter=order)], :2]
    tri = inv.reshape(-1, 6)
    a, b, c = (xy[tri[:, i]] for i in range(3))
    flip = (b - a)[:, 0] * (c - a)[:, 1] < (b - a)[:, 1] * (c - a)[:, 0]
    tri[flip] = tri[flip][:, [0, 2, 1, 5, 4, 3]]
    return xy, tri


def face_of(poly: Polygon, point) -> tuple[np.ndarray, np.ndarray]:
    """The straight side of the outline a point sits on, as its two ends."""
    ring = np.asarray(orient(poly.simplify(0)).exterior.coords)
    i = min(range(len(ring) - 1), key=lambda k: LineString(ring[k:k + 2]).distance(Point(point)))
    return ring[i], ring[i + 1]


def smooth(s: Shape, mat, fine: float = 0.0, layers: int = 5):
    """(nodes, displacement, stress) of the real outline in CalculiX."""
    poly = s.poly
    if s.rounding:
        # Only the plastic added inside corners: rounding and back leaves tiny edges on the outer ones.
        extra = poly.buffer(s.rounding, 16).buffer(-s.rounding, 16).difference(poly)
        extra = [g for g in shapely.get_parts(extra) if g.area > 1e-4 * s.rounding**2]
        poly = shapely.union_all([poly, *(g.buffer(1e-4, join_style="mitre") for g in extra)]).simplify(2e-4)
    size = np.sqrt(poly.area)
    xy, tri = outline_mesh(poly, fine or (s.rounding / 5 if s.rounding else 0.3), size / 22)
    n = len(xy)
    z = s.thick * (1 - np.cos(np.linspace(0, np.pi, layers + 1))) / 2  # closer together at the sides
    z = np.sort(np.concatenate([z, (z[1:] + z[:-1]) / 2]))
    nodes = np.column_stack([np.tile(xy, (len(z), 1)), np.repeat(z, n)])
    if len(tri) * layers > MAX_PRISMS:
        raise ValueError(f"{len(tri) * layers} prisms: too many, raise ``fine`` or the coarse size")
    conn = []
    for k in range(layers):
        b, m, t = 2 * k * n, (2 * k + 1) * n, (2 * k + 2) * n
        conn.append(np.hstack([tri[:, :3] + b, tri[:, :3] + t, tri[:, 3:] + b, tri[:, 3:] + t, tri[:, :3] + m]))
    conn = np.concatenate(conn)

    def on(point):
        a, b = face_of(s.poly, point)
        d = (b - a) / np.linalg.norm(b - a)
        q = xy - a
        return (np.abs(q[:, 0] * d[1] - q[:, 1] * d[0]) < 1e-6) & (q @ d > -1e-6) & (q @ d < np.linalg.norm(b - a) + 1e-6)

    held, pushed = on(s.hold), on(s.load)
    fixed = np.flatnonzero(np.tile(held, len(z)) & np.isin(np.arange(len(nodes)), conn))
    # An even pull over the loaded face: each second-order side patch takes -1/12 of its load at its
    # corners and 1/3 at its middles.
    forces, area = np.zeros(len(nodes)), 0.0
    for i, j, m in ((0, 1, 3), (1, 2, 4), (2, 0, 5)):
        e = tri[pushed[tri[:, i]] & pushed[tri[:, j]] & pushed[tri[:, m]]]
        length = np.linalg.norm(xy[e[:, i]] - xy[e[:, j]], axis=1)
        for k in range(layers):
            b, mid, t = 2 * k * n, (2 * k + 1) * n, (2 * k + 2) * n
            f = length * (z[2 * k + 2] - z[2 * k])
            area += f.sum()
            for ids, w in ((e[:, i] + b, -1), (e[:, j] + b, -1), (e[:, i] + t, -1), (e[:, j] + t, -1),
                           (e[:, m] + b, 4), (e[:, m] + t, 4), (e[:, i] + mid, 4), (e[:, j] + mid, 4)):
                np.add.at(forces, ids, f * w / 12)
    d = np.asarray(s.direction, float)
    forces = forces[:, None] / area * s.kg * G * d / np.linalg.norm(d)
    # Renumber: the middle sheets have no nodes at the triangles' mid-sides.
    used, inv = np.unique(conn, return_inverse=True)
    new = np.full(len(nodes), -1)
    new[used] = np.arange(len(used))
    u, stress = run_ccx(deck(nodes[used], [("C3D15", inv.reshape(conn.shape), "1")],
                             {"1": engineering_constants(mat, s.up)}, new[fixed], forces[used]))
    return nodes[used], u, stress


def reference(s: Shape, mat, **kw) -> dict:
    nodes, u, stress = smooth(s, mat, **kw)
    layer, plane = st.failure_indices(stress, np.asarray(s.up, float), mat, np.ones(len(nodes)))
    fi = np.maximum(layer, plane)
    a, b = face_of(s.poly, s.hold)
    d = (b - a) / np.linalg.norm(b - a)
    away = np.abs((nodes[:, :2] - a) @ [d[1], -d[0]])
    fi = np.where(away < NEAR_CLAMP, 0, fi)
    i = int(fi.argmax())
    return {"safety": 1 / fi[i], "mm": np.linalg.norm(u, axis=1).max(), "at": nodes[i],
            "mode": "layers" if layer[i] >= plane[i] else "material", "nodes": len(nodes), "stress": stress, "xyz": nodes}


# ---- the app -------------------------------------------------------------------------------------------------

def app(s: Shape, **kw) -> dict:
    """The app's answer, in the shape's own coordinates; ``case`` is the voxel model it solved."""
    mesh = extrude_poly(s.poly, s.thick)
    lo, hi = (np.append(v, z) for v, z in zip(np.reshape(s.poly.bounds, (2, 2)), (0, s.thick)))
    api.load(to_binary_stl(mesh), "part")
    m_lo, m_hi = api._session.mesh.bounds()
    shift = (lo + hi) / 2 - (m_lo + m_hi) / 2
    regions = api.regions()["regions"]

    def region(point):
        a, b = face_of(s.poly, point)
        d = (b - a) / np.linalg.norm(b - a)
        out = np.array([d[1], -d[0], 0])  # the outline runs with the part on its left
        mid = np.append((a + b) / 2, s.thick / 2) - shift
        same = [r for r in regions if np.dot(r["normal"], out) > 0.99]
        return min(same, key=lambda r: np.linalg.norm(np.subtract(r["centroid"], mid)))["id"]

    loads = [{"region": region(s.hold), "kind": "fixed"},
             {"region": region(s.load), "kind": "force", "kg": s.kg, "direction": list(s.direction)}]
    seen = {}
    solve_case = st._solve

    def spy(case, c, scale, e, **k):
        u, info = solve_case(case, c, scale, e, **k)
        seen.update(case=case, c=c, scale=scale, u=u)
        return u, info

    st._solve = spy
    try:
        r = api.strength(list(s.up), loads, PROFILE, walls=99, infill=1.0, top=99, bottom=99, heat=False, **kw)
    finally:
        st._solve = solve_case
    return {"safety": r["safety_factor"], "mm": r["max_displacement_mm"], "at": np.add(r["critical_point"], shift),
            "mode": r["mode"], "cube": r["mesh"]["voxel_mm"], **seen}


def material():
    from fdmcore.profile import Profile

    return st.material_for(Profile.from_dict(PROFILE))


# ---- the comparisons -----------------------------------------------------------------------------------------

def compare_same(s: Shape) -> str:
    """Our cubes, our node forces, CalculiX's solver."""
    mat, a = material(), app(s)
    case, model = a["case"], a["case"].model
    share = np.round(a["scale"], 3)
    conn = model.edof[:, ::3] // 3
    conn = conn[:, [0, 1, 3, 2, 4, 5, 7, 6]]  # ours run x first; CalculiX goes round each side
    nodes = model.grid.origin + np.argwhere(model.node_index >= 0) * model.grid.h
    elements, materials = [], {}
    for i, v in enumerate(np.unique(share)):
        m = type(mat)(**{**mat.__dict__, "e_xy": mat.e_xy * v, "e_z": mat.e_z * v})
        elements.append(("C3D8", conn[share == v], str(i)))
        materials[str(i)] = engineering_constants(m, s.up)
    u, _ = run_ccx(deck(nodes, elements, materials, np.flatnonzero(case.fixed), case.forces))
    ours, info = solve(model, a["c"], share, case.forces, case.fixed, 1e-8)
    worst = np.linalg.norm(u - ours, axis=1).max() / np.linalg.norm(u, axis=1).max()
    se, so = (element_stress(model, a["c"], share, x) for x in (u, ours))
    gap = np.abs(se - so).max() / np.abs(se).max()
    quick = np.linalg.norm(a["u"] - ours, axis=1).max() / np.linalg.norm(ours, axis=1).max()
    return (f"{len(conn):6d} cubes  largest movement {np.linalg.norm(u, axis=1).max():.4f} / {np.linalg.norm(ours, axis=1).max():.4f} mm"
            f"  worst node off {worst:.2%}  worst stress off {gap:.2%}  (app's early stop adds {quick:.2%})")


def compare_smooth(s: Shape) -> str:
    mat, a = material(), app(s)
    r = reference(s, mat)
    f = lambda p: "(" + ", ".join(f"{x:.1f}" for x in p) + ")"
    return (f"safety app {a['safety']:6.2f}  CalculiX {r['safety']:6.2f}  app/CalculiX {a['safety'] / r['safety']:.2f}"
            f" | bends {a['mm']:.3f} / {r['mm']:.3f} mm = {a['mm'] / r['mm']:.2f}"
            f" | {a['mode']} {f(a['at'])} / {r['mode']} {f(r['at'])} | cube {a['cube']:.2f}, {r['nodes']} nodes")


def check_reference() -> None:
    """The reference against the textbook, with a plain material (same every way)."""
    mat = st.Material(e_xy=2000, e_z=2000, nu_xy=0.3, nu_zx=0.3, strength_xy=50, strength_z=50)
    s = SHAPES["cantilever"]()
    r = reference(s, mat)
    f, l, b, h = s.kg * G, 80, 12, 8
    i = b * h**3 / 12
    mid = (np.abs(r["xyz"][:, 0] - 40) < 1.5) & (r["xyz"][:, 1] > 8 - 1e-6)
    got = np.polyval(np.polyfit(r["xyz"][mid, 0], r["stress"][mid, 0], 1), 40)
    bend = f * l**3 / (3 * 2000 * i) + 1.2 * f * l / (2000 / 2.6 * b * h)
    print(f"cantilever: stress half way {got:.3f}, textbook {f * 40 * h / 2 / i:.3f} MPa; bends {r['mm']:.4f}, textbook {bend:.4f} mm")
    s = SHAPES["hole plate"]()
    for fine in (0.3, 0.15):
        r = reference(s, mat, fine=fine)
        d = 8 / 30
        kt = 3 - 3.14 * d + 3.667 * d**2 - 1.527 * d**3  # Peterson / Roark, on the net section
        print(f"hole plate, {fine} mm at the hole: peak {r['stress'][:, 1].max():.3f}, textbook {kt * s.kg * G / (22 * 5):.3f} MPa")


if __name__ == "__main__":
    args = sys.argv[1:]
    what = args.pop(0) if args and args[0] in ("smooth", "same", "self") else "smooth"
    if what == "self":
        check_reference()
    else:
        for name in args or SHAPES:
            print(f"{name:20s}", (compare_same if what == "same" else compare_smooth)(SHAPES[name]()), flush=True)
