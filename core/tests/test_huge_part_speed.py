"""Speed-ups for huge parts (T-004) give the same answers: the flat-face merge in the relief checks, the shared
connectivity cache, and the slicer's hashed point ids."""
import importlib

import numpy as np
import shapely
from shapely.geometry import Point, box

from fdmcore import api, checks, slicer
from fdmcore.additions import extrude
from fdmcore.mesh import Mesh, to_binary_stl

regions = importlib.import_module("fdmcore.regions")


def _plate_top(quad_segs=64) -> np.ndarray:
    """The up-facing triangles of a plate with round holes: long fans, as CAD exports fill such faces."""
    plate = box(0, 0, 60, 40).difference(Point(15, 20).buffer(6, quad_segs=quad_segs)).difference(
        Point(42, 20).buffer(4, quad_segs=quad_segs))
    t = extrude(plate, 0, 3.0)
    return t[Mesh(t).normals_and_areas()[0][:, 2] > 0.99][..., :2]


def _union(tri: np.ndarray):
    return shapely.union_all(shapely.polygons(tri))


def _fallbacks(monkeypatch) -> list:
    """Counts the slow path (shapely's make_valid + union of every triangle)."""
    calls = []
    real = shapely.make_valid

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(checks.shapely, "make_valid", counted)
    return calls


def test_flat_merge_matches_the_union_without_it(monkeypatch):
    tri = _plate_top()
    calls = _fallbacks(monkeypatch)
    merged = checks._merge_flat(tri)
    assert not calls  # the edge path
    want = _union(tri)
    assert merged.is_valid and len(merged.interiors) == 2
    assert abs(merged.area - want.area) < 1e-9 and merged.symmetric_difference(want).area < 1e-9


def test_flat_merge_falls_back_on_overlaps_and_t_junctions(monkeypatch):
    square = np.array([[[0, 0], [10, 0], [10, 10]], [[0, 0], [10, 10], [0, 10]]], float)
    overlap = np.concatenate([square, square[:1] + [2, 0]])
    t_junction = np.array([[[0, 0], [10, 0], [10, 10]], [[0, 0], [5, 5], [0, 10]], [[5, 5], [10, 10], [0, 10]]], float)
    clockwise = square[:, ::-1]
    calls = _fallbacks(monkeypatch)
    for tri, fallback in ((overlap, True), (t_junction, True), (clockwise, False)):
        before = len(calls)
        merged = checks._merge_flat(tri)
        assert (len(calls) > before) == fallback
        want = _union(tri)
        assert abs(merged.area - want.area) < 1e-6 and merged.symmetric_difference(want).area < 1e-6


def test_turned_copies_share_one_weld(monkeypatch):
    welds = []
    real = regions.weld
    monkeypatch.setattr(regions, "weld", lambda *a, **k: welds.append(1) or real(*a, **k))
    plate = Mesh(extrude(box(0, 0, 60, 40).difference(Point(20, 20).buffer(5, quad_segs=16)), 0, 3.0))
    api.load(to_binary_stl(plate), "plate")
    checked = api.check([0, 0, 1], {})
    api.design([0, 0, 1], {}, findings=checked["findings"])
    api.check([1, 0, 0], {})
    assert len(welds) == 1
    turned = checks.orient(plate, np.eye(3)[[1, 2, 0]])
    assert regions.edge_neighbours(turned) is regions.edge_neighbours(plate)


def test_slices_survive_a_point_id_collision(monkeypatch):
    """Two points sharing an id make one point start two segments: the slower merge takes over, same outline."""
    mesh = checks.orient(Mesh(extrude(box(0, 0, 30, 20).difference(Point(10, 10).buffer(4)), 0, 5.0)), np.eye(3))
    want = slicer.slice_mesh(mesh, 0.2, 5)
    real = slicer._point_ids
    monkeypatch.setattr(slicer, "_point_ids", lambda pts: np.minimum(real(pts), 3))
    got = slicer.slice_mesh(mesh, 0.2, 5)
    for a, b in zip(want, got):
        assert a.geom.symmetric_difference(b.geom).area < 0.05 * a.geom.area
