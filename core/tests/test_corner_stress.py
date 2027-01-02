"""Inside corners concentrate stress (T-723): Pilkey's shoulder-fillet factor on the whole-part grid."""
import numpy as np
import pytest
from shapely.affinity import rotate
from shapely.geometry import Point, Polygon, box

from fdmcore import api
from fdmcore.corners import corner_kt, shoulder_kt, williams_lambda
from fdmcore.mesh import to_binary_stl
from test_wall_advice import extrude_poly

PLA = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}


def test_shoulder_factor_follows_the_charts():
    """Pilkey's fit against Peterson's chart values for a stepped flat bar in bending, and the limits."""
    assert shoulder_kt(1, 1.5, 0.1) == pytest.approx(1.86, abs=0.03)  # chart: about 1.8–1.9
    assert shoulder_kt(1, 2, 0.1) == pytest.approx(1.95, abs=0.03)
    assert shoulder_kt(1, 3, 0.3) == pytest.approx(1.42, abs=0.03)  # chart: about 1.4
    assert shoulder_kt(1, 3, 0.01) == shoulder_kt(1, 3, 0.03)  # below the data: r/d 0.03
    assert shoulder_kt(1, 3, 2.0) == shoulder_kt(1, 3, 0.3)  # above it: r/d 0.3
    assert shoulder_kt(1, 10, 0.1) == shoulder_kt(1, 3, 0.1)  # the widest shoulder in the charts
    assert shoulder_kt(1, 1, 0.1) == 1.0
    # The fit has two halves, for steps up to and over twice the radius: they meet (a wrong sign left a gap, T-785).
    assert shoulder_kt(1, 1.4 - 1e-6, 0.1) == pytest.approx(shoulder_kt(1, 1.4 + 1e-6, 0.1), rel=0.02)


def test_gentler_bends_concentrate_less():
    """Williams (1952): λ = 0.5445 for a square inside corner. In CalculiX a 45° corner (r/d 0.05) has Kt 2.39 where a
    square one has 2.57: most of it stays (T-785)."""
    assert williams_lambda(90) == pytest.approx(0.5445, abs=1e-3)
    assert williams_lambda(45) == pytest.approx(0.6736, abs=1e-3)
    kt = shoulder_kt(4, 12, 0.2)
    assert corner_kt(4, 12, 0.2, 90) == pytest.approx(kt)
    assert corner_kt(4, 12, 0.2, 45) - 1 == pytest.approx((kt - 1) * 1.39 / 1.57, rel=0.07)
    # Thicker walls than the charts cover (T-785): on, as r^(λ−1), instead of stopping at r/d = 0.03.
    assert corner_kt(1, 3, 0.015) == pytest.approx(corner_kt(1, 3, 0.03) * 2 ** (1 - williams_lambda(90)))


def _l_bracket(radius: float):
    """An L in the xy plane, 10 mm deep: a 4 mm wall standing on a 4 mm base, the inside corner rounded."""
    shape = box(0, 0, 30, 4).union(box(0, 0, 4, 30))
    if radius > 0:
        shape = shape.union(box(4, 4, 4 + radius, 4 + radius).difference(Point(4 + radius, 4 + radius).buffer(radius, 64)))
    return extrude_poly(shape.buffer(0), 10.0)


def _bent(mesh) -> dict:
    """The base's underside held, the wall's top pushed sideways: the wall bends at the corner."""
    api.load(to_binary_stl(mesh), "l_bracket")
    info = api.regions()["regions"]
    end = next(r["id"] for r in info if np.dot(r["normal"], [0, -1, 0]) > 0.99)
    top = next(r["id"] for r in info if np.dot(r["normal"], [0, 1, 0]) > 0.99 and r["centroid"][1] > 10)
    loads = [{"region": end, "kind": "fixed"}, {"region": top, "kind": "force", "kg": 1, "direction": [1, 0, 0]}]
    return api.strength([0, 0, 1], loads, PLA, walls=99, infill=1.0, top=99, bottom=99)


def test_a_sharp_inside_corner_is_weaker_than_a_rounded_one():
    """The grid alone reads both corners about the same; with the corner factor the sharp one is the
    weaker, at the corner, and a bigger round helps more."""
    sharp, small, big = (_bent(_l_bracket(r)) for r in (0.0, 1.0, 3.0))
    assert sharp["safety_factor"] < 0.8 * small["safety_factor"]
    assert small["safety_factor"] < big["safety_factor"]
    # Loading centres the bracket in x and y (30 × 30 mm): the inside corner (4, 4) is at (-11, -11).
    assert np.linalg.norm(np.asarray(sharp["critical_point"])[:2] - [-11, -11]) < 3


def test_a_sharp_shoulder_reads_about_pilkeys_peak():
    """A 4 mm wall on a 12 mm base, 20 N sideways 30 mm above the corner: the quick check's safety is
    within 15 % of the material's strength over Kt × the beam's bending stress 6M/(t·d²)."""
    shape = box(-6, 0, 6, 10).union(box(-2, 0, 2, 40))
    api.load(to_binary_stl(extrude_poly(shape, 10.0)), "shoulder")
    loads = [{"point": [0, -20, 5], "radius": 5, "kind": "fixed"},
             {"point": [0, 20, 5], "radius": 3, "kind": "force", "kg": 20 / 9.81, "direction": [1, 0, 0]}]
    r = api.strength([0, 0, 1], loads, PLA, walls=99, infill=1.0, top=99, bottom=99, zoom=False)
    nominal = 6 * 20 * 30 / (10 * 4**2)
    expected = 50 / (shoulder_kt(4, 12, 0.2) * nominal)  # PLA in the layer plane: 50 MPa
    assert r["safety_factor"] == pytest.approx(expected, rel=0.15)


@pytest.mark.parametrize("kind, length, turned, low, high", [
    ("pull", 2.0, 0, 0.78, 1.05), ("pull", 2.5, 0, 0.78, 1.05), ("bend", 2.0, 0, 0.88, 1.12), ("bend", 3.0, 0, 0.88, 1.12),
    ("pull", 2.5, 30, 0.72, 1.05), ("bend", 2.5, 30, 0.85, 1.15)])
def test_a_short_neck_reads_its_own_stress(kind, length, turned, low, high):
    """A 4 mm neck, ``length`` times as long, between two 12 mm ends (T-782): the safety over the real one
    (below 1: cautious). The stress one and two wall thicknesses out used to be read inside the far end, or a
    cube below the surface: pulled necks came out up to 40 % too weak, bent ones 40 % too strong. Turned
    against the grid the wall is a staircase of cubes, where a single cube's reading is off by 40 %."""
    d = 4.0
    neck = length * d
    shape = box(-6, 0, 6, 10).union(box(-2, 10, 2, 10 + neck)).union(box(-6, 10 + neck, 6, 20 + neck))
    api.load(to_binary_stl(extrude_poly(rotate(shape, turned, origin=(0, 0)), 10.0)), "neck")
    a = np.radians(turned)
    along, across = np.array([-np.sin(a), np.cos(a), 0]), np.array([np.cos(a), np.sin(a), 0])
    info = api.regions()["regions"]
    end = lambda way: max((r for r in info if np.dot(r["normal"], way) > 0.99), key=lambda r: np.dot(r["centroid"], way))["id"]  # noqa: E731
    loads = [{"region": end(-along), "kind": "fixed"},
             {"region": end(along), "kind": "force", "kg": 20 / 9.81, "direction": (along if kind == "pull" else across).tolist()}]
    r = api.strength([0, 0, 1], loads, PLA, walls=99, infill=1.0, top=99, bottom=99, zoom=False)
    nominal = 20 / (10 * d) if kind == "pull" else 6 * 20 * (neck + 10) / (10 * d**2)
    # Pulled, the corner concentrates more than in the bending chart: 3.28 in CalculiX (T-785), not 2.42.
    kt = 3.28 if kind == "pull" else shoulder_kt(d, 12, 0.2)
    assert low < r["safety_factor"] * kt * nominal / 50 < high


def test_the_corner_beside_a_loaded_shelf_counts():
    """10 kg spread over the shelf of a gusseted bracket: it breaks at the shelf's root, a corner beside the
    loaded face. The cubes on loaded faces were all left out, so only the other corner, on the held plate,
    counted (T-782): 2.2 instead of about 0.7 by hand (Kt for the 45° bend × 6M/(t·d²))."""
    shape = Polygon([(0, 0), (60, 0), (60, 5), (12, 5), (5, 12), (5, 60), (0, 60)])
    api.load(to_binary_stl(extrude_poly(shape, 20.0)), "bracket")
    info = api.regions()["regions"]
    back = next(r["id"] for r in info if r["normal"][0] < -0.99)
    shelf = max((r for r in info if r["normal"][1] > 0.99), key=lambda r: r["area_mm2"])["id"]
    loads = [{"region": back, "kind": "fixed"}, {"region": shelf, "kind": "force", "kg": 10, "direction": [0, -1, 0]}]
    r = api.strength([0, 0, 1], loads, PLA, walls=99, infill=1.0, top=99, bottom=99)
    kt = 1 + 1.6 * (corner_kt(5, 15, 0.2, 45) - 1)  # the step is on one side only
    by_hand = 50 / (kt * 6 * 10 * 9.81 * 24 / (20 * 5**2))
    assert 0.8 * by_hand < r["safety_factor"] < 1.3 * by_hand
    assert np.linalg.norm(np.asarray(r["critical_point"])[:2] - [12 - 30, 5 - 30]) < 3  # loading centres the part


@pytest.mark.parametrize("name, calculix", [("bracket sharp", 0.68), ("free L", 1.0), ("hole plate", 4.60)])
def test_quick_level_agrees_with_calculix(name, calculix):
    """The safety an independent FEA solver gives for the same part, loads and material values
    (research/calculix_check.md; PLA, solid, printed flat)."""
    if name == "bracket sharp":  # 1.67 x too strong before T-785: a step on one side only
        shape, thick, kg, hold, load, way = box(0, 0, 60, 5).union(box(0, 0, 5, 40)), 30, 10, [-1, 0, 0], [0, 1, 0], [0, -1, 0]
    elif name == "free L":  # the other wall bends too: 1.5 x too strong before
        shape, thick, hold, load, way = box(0, 0, 26, 4).union(box(0, 0, 4, 28)), 10, [1, 0, 0], [0, 1, 0], [-1, 0, 0]
        # CalculiX: Kt 4.07 on the wall's bending stress at the corner, here 50 / 4.07 MPa for a safety of 1.
        kg = 50 / 4.07 * (10 * 4**2) / 6 / 23.8 / 9.81
    else:
        shape, thick, kg, hold, load, way = box(0, 0, 30, 70).difference(Point(15, 35).buffer(4, 32)), 5, 50, [0, -1, 0], [0, 1, 0], [0, 1, 0]
    api.load(to_binary_stl(extrude_poly(shape, thick)), name)
    info = api.regions()["regions"]
    face = lambda n: max((r for r in info if np.dot(r["normal"], n) > 0.99), key=lambda r: np.dot(r["centroid"], n))["id"]  # noqa: E731
    shelf = max((r for r in info if r["normal"][1] > 0.99), key=lambda r: r["area_mm2"])["id"]
    loads = [{"region": face(hold), "kind": "fixed"},
             {"region": shelf if name == "bracket sharp" else face(load), "kind": "force", "kg": kg, "direction": way}]
    r = api.strength([0, 0, 1], loads, PLA, walls=99, infill=1.0, top=99, bottom=99)
    assert r["safety_factor"] == pytest.approx(calculix, rel=0.2)


def test_a_curved_wall_reads_the_same_on_any_cubes():
    """A tensile bar with rounded shoulders on five cube sizes (T-786): single stair steps used to decide, and
    the safety jumped between 0.74 and 0.97 of CalculiX's."""
    from fdmcore import strength as st
    from fdmcore.profile import Profile
    from fdmcore.regions import find_regions
    from fdmcore.voxel import voxelize

    shape = box(-10, 0, 10, 8).union(box(-10, 16, 10, 24)).union(box(-5, 1, 5, 23)).buffer(3, 16).buffer(-3, 16)
    mesh = extrude_poly(shape, 5.0)
    region = find_regions(mesh)
    normals, areas = mesh.normals_and_areas()
    at = mesh.triangles.mean(axis=1)[:, 1]
    bottom, top = (region[np.argmax(areas * ((normals @ [0, s, 0] > 0.99) & (s * at > 5)))] for s in (-1, 1))
    loads = [{"region": int(bottom), "kind": "fixed"}, {"region": int(top), "kind": "force", "kg": 50, "direction": [0, 1, 0]}]
    safety = []
    for h in (0.8, 0.73, 0.67, 0.61, 0.55):
        cases = st.prepare_cases(mesh, region, loads, grid=voxelize(mesh, h=h, partial=True))
        safety.append(st.evaluate(cases[0], [0, 1, 0], Profile.from_dict(PLA), st.Shells(99, 1.0, 99, 99), geometry_checks=False)["safety_factor"])
    assert max(safety) < 1.2 * min(safety)
    assert np.mean(safety) == pytest.approx(1.54, rel=0.2)  # CalculiX


def test_a_stem_on_a_wide_base_is_not_a_wall():
    """Round or square, a narrow post spreads its stress out two ways: pulled, Kt 2.6 in CalculiX where a long
    wall has 3.4 (T-785). A wall as long as its base stays a wall."""
    from fdmcore.corners import corner_concentration
    from fdmcore.fea import build_model
    from fdmcore.mesh import Mesh
    from fdmcore.regions import find_regions
    from fdmcore.voxel import voxelize

    from shapely.geometry.polygon import orient

    manifold3d = pytest.importorskip("manifold3d")

    def post(stem, base):
        """Share of the stem's own readings (those whose near point is above the plate) taken as a post's."""
        up = lambda p, h: manifold3d.Manifold.extrude(manifold3d.CrossSection([np.asarray(orient(p).exterior.coords)[:-1]]), h)  # noqa: E731
        m = (up(base, 5.0) + up(stem, 20.0)).to_mesh()
        mesh = Mesh(m.vert_properties[m.tri_verts.reshape(-1)].reshape(-1, 3, 3).astype(float))
        model = build_model(voxelize(mesh, h=0.9, partial=True))
        k = corner_concentration(mesh, find_regions(mesh), model)
        height = model.grid.centers(model.elems)[k.cubes[:, 0]].mean(axis=1)[:, 2] - mesh.bounds()[0][2]
        return k.post[height > 6].mean()

    wide = box(-15, -15, 15, 15)
    assert post(box(-4, -4, 4, 4), wide) > 0.9
    assert post(Point(0, 0).buffer(4, 16), wide) > 0.9
    assert post(box(-4, -15, 4, 15), wide) == 0
