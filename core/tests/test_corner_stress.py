"""Inside corners concentrate stress (T-723): Pilkey's shoulder-fillet factor on the whole-part grid."""
import numpy as np
import pytest
from shapely.geometry import Point, box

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


def test_gentler_bends_concentrate_less():
    """Williams (1952): λ = 0.5445 for a square inside corner; a 45° bend takes a smaller power of Kt."""
    assert williams_lambda(90) == pytest.approx(0.5445, abs=1e-3)
    assert williams_lambda(45) == pytest.approx(0.6736, abs=1e-3)
    kt = shoulder_kt(4, 12, 0.2)
    assert corner_kt(4, 12, 0.2, 90) == pytest.approx(kt)
    assert 1 < corner_kt(4, 12, 0.2, 45) < kt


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
