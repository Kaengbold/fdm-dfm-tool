"""Several different parts on one plate (T-777): packing without overlap, and one file with settings per part."""

import io
import zipfile
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.affinity import rotate, translate

from fdmcore import api
from fdmcore.placement import BED_CORNER_MM, BRIM_GAP_MM, PART_GAP_MM, arrange_plates

SAMPLES = Path(__file__).resolve().parents[2] / "web" / "samples"
PROFILE = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}


def _hull(points) -> np.ndarray:
    g = shapely.geometry.polygon.orient(shapely.multipoints(points).convex_hull)
    c = np.asarray(g.exterior.coords)[:-1]
    return c - (c.min(axis=0) + c.max(axis=0)) / 2


def _part(key, points, reach=0.0, keep=False):
    return {"key": key, "outline": _hull(points), "reach": reach, "keep": keep}


def _box(key, w, d, reach=0.0):
    return _part(key, [(0, 0), (w, 0), (w, d), (0, d)], reach)


def _check(parts, plates, bed):
    """Nothing overlaps (brims included), all on the bed and off its front corners."""
    by_key = {p["key"]: p for p in parts}
    for plate in plates:
        shapes, brims = [], []
        for q in plate:
            g = shapely.Polygon(by_key[q["key"]]["outline"])
            g = translate(rotate(g, 90, origin=(0, 0)) if q["turned"] else g, q["x"], q["y"])
            shapes.append(g)
            g = g.buffer(by_key[q["key"]]["reach"])
            brims.append(g)
            x0, y0, x1, y1 = g.bounds
            assert max(-x0, x1) <= bed[0] / 2 + 1e-6 and max(-y0, y1) <= bed[1] / 2 + 1e-6, (q, g.bounds)
            for side in (-1, 1):
                corner = shapely.box(min(side * bed[0] / 2, side * (bed[0] / 2 - BED_CORNER_MM[0])), -bed[1] / 2,
                                     max(side * bed[0] / 2, side * (bed[0] / 2 - BED_CORNER_MM[0])), -bed[1] / 2 + BED_CORNER_MM[1])
                assert not g.intersects(corner.buffer(-1.5)), q
        for group, gap in ((shapes, PART_GAP_MM), (brims, BRIM_GAP_MM)):
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    assert a.distance(b) >= gap - 1e-6, (a.bounds, b.bounds)


def test_random_parts_never_overlap():
    rng = np.random.default_rng(1)
    for bed in ((180, 180, 180), (256, 256, 256), (220, 250, 250)):
        parts = [_part(k, rng.uniform(0, rng.uniform(15, 90), (8, 2)), reach=float(rng.choice([0, 5, 8]))) for k in range(14)]
        plates, refused = arrange_plates(parts, bed)
        assert refused == [] and sorted(q["key"] for p in plates for q in p) == list(range(14))
        _check(parts, plates, bed)


def test_as_few_plates_as_needed_and_close_together():
    small = [_box(k, 30, 20) for k in range(6)]
    plates, _ = arrange_plates(small, (256, 256, 256))
    assert len(plates) == 1
    xs, ys = [q["x"] for q in plates[0]], [q["y"] for q in plates[0]]
    assert max(xs) - min(xs) < 90 and max(ys) - min(ys) < 90  # one group in the middle, not spread out
    halves = [_box(k, 230, 100) for k in range(4)]
    plates, _ = arrange_plates(halves, (256, 256, 256))
    assert [len(p) for p in plates] == [2, 2]
    _check(halves, plates, (256, 256, 256))
    boxes = [_box(k, 80, 60, reach=8) for k in range(3)]  # wide brims on a small bed: still one plate
    plates, _ = arrange_plates(boxes, (180, 180, 180))
    assert len(plates) == 1
    _check(boxes, plates, (180, 180, 180))


def test_big_parts():
    plates, refused = arrange_plates([_box("fits tightly", 255, 250), _box("small", 20, 20), _box("too big", 300, 20)], (256, 256, 256))
    assert refused == ["too big"]
    assert sorted(len(p) for p in plates) == [1, 1]
    long = _box("long", 20, 200)
    plates, refused = arrange_plates([long], (250, 120, 200))  # only fits turned
    assert not refused and plates[0][0]["turned"]
    assert arrange_plates([{**long, "keep": True}], (250, 120, 200))[1] == ["long"]


@pytest.fixture
def two_parts():
    for key, name, up, settings, fine in (
        ("a", "hook.stl", [0, 0, 1], {"layer_height": "0.2", "wall_loops": "5", "brim_type": "outer_only", "brim_width": "5"}, []),
        ("b", "mushroom.stl", [0, 0, -1], {"layer_height": "0.16", "wall_loops": "2"}, [{"z0": 2.0, "z1": 4.0, "layer_height": 0.08}]),
    ):
        api.load((SAMPLES / name).read_bytes(), name)
        got = api.plate_put(key, up, PROFILE, settings, fine)
        assert got["fits"]
        tri = np.frombuffer(got["triangles"], np.float32).reshape(-1, 3)
        assert abs(tri[:, 2].min()) < 1e-4 and np.allclose(tri[:, :2].min(axis=0), -tri[:, :2].max(axis=0), atol=1e-3)
    return api.plate_arrange(["a", "b"], PROFILE)


def test_one_file_with_settings_per_part(two_parts):
    assert two_parts["refused"] == [] and len(two_parts["plates"]) == 1
    data = api.plate_export(two_parts["plates"][0], PROFILE)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        model = z.read("3D/3dmodel.model").decode()
        orca = z.read("Metadata/model_settings.config").decode()
        ranges = z.read("Metadata/layer_config_ranges.xml").decode()
    order = [q["key"] for q in two_parts["plates"][0]]
    a, b = orca.split("<object id=")[1:] if order == ["a", "b"] else reversed(orca.split("<object id=")[1:])
    assert 'key="wall_loops" value="5"' in a and 'key="wall_loops" value="2"' in b and 'value="0.16"' in b
    assert ranges.count("<object id=") == 1 and f'<object id="{order.index("b") + 1}">' in ranges
    assert model.count("<object id=") == 2 and "xmlns:cura" in model
    api.load(data, "plate.3mf")  # a valid 3MF: we read it back


def test_layers_of_the_whole_plate(two_parts):
    r = api.plate_lines(two_parts["plates"][0], PROFILE)
    layer = np.frombuffer(r["layer"], np.int32)
    n = len(r["kind"])
    assert len(layer) == n and len(r["segments"]) == n * 24 and layer.max() < len(r["z_mm"])
    top = np.frombuffer(r["segments"], np.float32).reshape(-1, 6)[:, 2]
    assert np.allclose(top, np.array(r["z_mm"])[layer], atol=0.01)


def test_forgets_parts_taken_off(two_parts):
    api.plate_arrange(["a"], PROFILE)
    with pytest.raises(KeyError):
        api.plate_export([{"key": "b", "x": 0, "y": 0, "turned": False}], PROFILE)
