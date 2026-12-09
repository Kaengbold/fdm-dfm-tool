import numpy as np
import pytest

from fdmcore import api, gcode
from fdmcore.mesh import Mesh, to_binary_stl

LH, W = 0.2, 0.45
FIL_AREA = np.pi * 1.75**2 / 4


def box_mesh(sx, sy, sz) -> Mesh:
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * [sx, sy, sz]
    f = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]
    return Mesh(v[np.array(f)])


def slice_box(sx, sy, sz, walls=2, infill=0.2, along=None, at=(100.0, 100.0), seam=None) -> str:
    """A tiny slicer for a box (OrcaSlicer-style comments): ``walls`` loops, then infill lines
    alternating along x / y each layer (``along`` "x" or "y": all layers the same way). ``seam``
    (x from the box's left end, "front" (y min) or "back"): every loop starts and ends there
    (aligned seams); else at the front left corner."""
    out = ["; generated for tests", "M83", "G90"]
    x0, y0 = at[0] - sx / 2, at[1] - sy / 2

    def line(ax, ay, bx, by, z):
        e = np.hypot(bx - ax, by - ay) * W * LH / FIL_AREA
        out.append(f"G0 X{ax:.3f} Y{ay:.3f} Z{z:.3f}")
        out.append(f"G1 X{bx:.3f} Y{by:.3f} E{e:.5f} F3000")

    for k in range(int(round(sz / LH))):
        z = (k + 1) * LH
        out += [";LAYER_CHANGE", f";Z:{z:.3f}"]
        for i in range(walls):
            d = (i + 0.5) * W
            out.append(f"; FEATURE: {'Outer' if i == 0 else 'Inner'} wall")
            c = [(x0 + d, y0 + d), (x0 + sx - d, y0 + d), (x0 + sx - d, y0 + sy - d), (x0 + d, y0 + sy - d), (x0 + d, y0 + d)]
            if seam is not None:
                sx_at, side = seam
                if side == "front":
                    c = [(x0 + sx_at, y0 + d), *c[1:4], (x0 + d, y0 + d), (x0 + sx_at, y0 + d)]
                else:
                    p = (x0 + sx_at, y0 + sy - d)
                    c = [p, (x0 + d, y0 + sy - d), (x0 + d, y0 + d), (x0 + sx - d, y0 + d), (x0 + sx - d, y0 + sy - d), p]
            for a, b in zip(c, c[1:]):
                line(*a, *b, z)
        if infill <= 0:
            continue
        out.append("; FEATURE: Sparse infill" if infill < 1 else "; FEATURE: Internal solid infill")
        d = walls * W
        way = along or ("x" if k % 2 == 0 else "y")
        span = (sy if way == "x" else sx) - 2 * d
        for t in np.arange(W / 2, span, W / infill):
            if way == "x":
                line(x0 + d, y0 + d + t, x0 + sx - d, y0 + d + t, z)
            else:
                line(x0 + d + t, y0 + d, x0 + d + t, y0 + sy - d, z)
    return "\n".join(out)


def test_parse_kinds_layers_and_plastic():
    tp = gcode.parse(slice_box(20, 10, 4, walls=2, infill=0.2))
    assert len(tp.layer_z) == 20
    assert np.allclose(tp.layer_height, LH)
    walls = tp.volume[tp.kind == gcode.WALL].sum()
    loops = sum(2 * ((20 - 2 * (i + 0.5) * W) + (10 - 2 * (i + 0.5) * W)) for i in range(2))
    assert walls == pytest.approx(loops * W * LH * 20, rel=1e-3)
    assert tp.volume[tp.kind == gcode.SPARSE].sum() > 0
    assert set(np.unique(tp.kind)) == {gcode.WALL, gcode.SPARSE}


def test_feature_names_of_all_slicers():
    assert gcode.kind_of("Outer wall") == gcode.kind_of("External perimeter") == gcode.kind_of("WALL-OUTER") == gcode.WALL
    assert gcode.kind_of("Overhang perimeter") == gcode.WALL
    assert gcode.kind_of("Sparse infill") == gcode.kind_of("Internal infill") == gcode.kind_of("FILL") == gcode.SPARSE
    assert gcode.kind_of("Internal solid infill") == gcode.kind_of("Top solid infill") == gcode.kind_of("Bridge") == gcode.SOLID
    assert gcode.kind_of("Support interface") == gcode.kind_of("Support material") == gcode.SUPPORT
    assert gcode.kind_of("Skirt/Brim") == gcode.kind_of("Prime tower") == gcode.OTHER


def test_arcs_and_absolute_extrusion():
    r = 5.0
    e = 2 * np.pi * r * W * LH / FIL_AREA
    text = "\n".join(["M82", "G92 E0", "; FEATURE: Outer wall", f"G0 X{10 + r} Y10 Z0.2", f"G2 X{10 + r} Y10 I{-r} J0 E{e:.5f} F1200"])
    tp = gcode.parse(text)
    assert tp.volume.sum() == pytest.approx(2 * np.pi * r * W * LH, rel=1e-6)
    assert np.linalg.norm(tp.p1[:, :2] - [10, 10], axis=1) == pytest.approx(r)
    assert tp.t1.max() - tp.t0.min() == pytest.approx(2 * np.pi * r / 20, rel=0.02)  # 1200 mm/min


def test_wrong_part_is_refused():
    api.load(to_binary_stl(box_mesh(20, 10, 4)), "box")
    with pytest.raises(ValueError, match="same part"):
        api.load_gcode(slice_box(30, 10, 4), [0, 0, 1])


def test_finds_part_turned_on_the_bed():
    api.load(to_binary_stl(box_mesh(20, 10, 4)), "box")
    turned = slice_box(10, 20, 4, at=(80, 120))  # the slicer turned it a quarter
    assert api.load_gcode(turned, [0, 0, 1])["turned_deg"] in (90, 270)


def test_detailed_strength_close_to_simple_for_the_same_print():
    api.load(to_binary_stl(box_mesh(40, 10, 6)), "bar")
    loads = [{"point": [0, 5, 3], "radius": 4, "kind": "fixed"}, {"point": [40, 5, 3], "radius": 4, "kind": "force", "kg": 10, "direction": "down"}]
    api.load_gcode(slice_box(40, 10, 6, walls=2, infill=0.2), [0, 0, 1])
    simple = api.strength([0, 0, 1], loads, walls=2, infill=0.2, top=0, bottom=0)["safety_factor"]
    detailed = api.strength([0, 0, 1], loads, detailed=True)
    assert detailed["detailed"]["missed_pct"] < 1
    shared = 1 / max(detailed["fi_layers_max"], detailed["fi_material_max"])  # without "lines": only the detailed level has it
    assert shared == pytest.approx(simple, rel=0.35)
    assert detailed["safety_factor"] <= shared


def test_lines_pulled_apart_sideways_are_weak():
    """A solid plate pulled along y: lines along y carry it, lines along x get pulled apart."""
    api.load(to_binary_stl(box_mesh(10, 30, 4)), "plate")
    loads = [{"point": [5, 0, 2], "radius": 5, "kind": "fixed"}, {"point": [5, 30, 2], "radius": 5, "kind": "force", "kg": 50, "direction": "pull"}]
    out = {}
    for way in ("x", "y"):
        api.load_gcode(slice_box(10, 30, 4, walls=0, infill=1.0, along=way), [0, 0, 1])
        out[way] = api.strength([0, 0, 1], loads, detailed=True)
    assert out["x"]["mode"] == "lines"
    assert out["x"]["safety_factor"] < 0.8 * out["y"]["safety_factor"]
    assert "pulled apart" in out["x"]["explanation"]


def test_seams_are_found_where_each_wall_loop_starts():
    tp = gcode.parse(slice_box(40, 8, 1, walls=2, infill=0.2, seam=(12, "front")))
    at, cut = gcode.seams(tp)
    assert len(at) == 2 * 5  # two loops a layer, five layers
    assert np.allclose(at[:, 0], 100 - 20 + 12) and np.allclose(at[:, 1], [100 - 4 + (i + 0.5) * W for i in (0, 1)] * 5)
    assert cut == pytest.approx(W * LH, rel=1e-3)
    assert len(gcode.seams(gcode.parse(slice_box(40, 8, 1, walls=0, infill=0.2)))[0]) == 0  # infill lines aren't loops


def test_a_seam_on_the_stretched_side_is_the_weak_spot():
    """T-722: bend a bar of wall loops sideways; with every loop starting and ending on the stretched side
    the walls there hold only about the layer bond along their lines, on the squeezed side they don't care."""
    api.load(to_binary_stl(box_mesh(40, 8, 4)), "bar")
    loads = [{"point": [0, 4, 2], "radius": 3, "kind": "fixed"}, {"point": [40, 4, 2], "radius": 3, "kind": "force", "kg": 5, "direction": [0, 1, 0]}]
    out = {}
    for side in ("front", "back"):  # pushed towards +y at the tip: the front (y = 0) is stretched
        api.load_gcode(slice_box(40, 8, 4, walls=2, infill=0.2, seam=(12, side)), [0, 0, 1])
        out[side] = api.strength([0, 0, 1], loads, detailed=True, zoom=False)
    assert out["front"]["mode"] == "seam" and abs(out["front"]["critical_point"][0] - 12) < 2
    assert out["front"]["safety_factor"] < 0.85 * out["back"]["safety_factor"]
    assert "seam" in out["front"]["explanation"]


def test_detailed_needs_the_same_orientation():
    api.load(to_binary_stl(box_mesh(20, 10, 4)), "box")
    api.load_gcode(slice_box(20, 10, 4), [0, 0, 1])
    loads = [{"point": [0, 5, 2], "radius": 3, "kind": "fixed"}, {"point": [20, 5, 2], "radius": 3, "kind": "force", "kg": 1}]
    with pytest.raises(ValueError, match="another orientation"):
        api.strength([1, 0, 0], loads, detailed=True)


def test_heat_uses_the_real_layer_times():
    """A thin pin printed alone gets a few seconds per layer and stays soft; with long layers
    (e.g. other parts on the plate printed in between) the G-code says it cools in time."""
    from shapely.geometry import Point

    from fdmcore.additions import extrude
    from fdmcore.checks import run_checks
    from fdmcore.profile import Profile

    prof = Profile.from_dict({"material": "pla", "printer": "bambu_p1s"})
    pin = Mesh(extrude(Point(0, 0).buffer(1.5, 32), 0, 20))
    z = np.arange(1, 101) * LH
    area = np.pi * 1.5**2

    def soft(seconds):
        sliced = {"z": z, "layer_height": np.full(100, LH), "volume": np.full(100, area * LH), "seconds": np.full(100, seconds)}
        return [f for f in run_checks(pin, prof, sliced=sliced)["findings"] if f["rule"] == "small_layers_cooling"]

    assert soft(2.0)
    assert not soft(40.0)


def test_layer_times_from_gcode():
    tp = gcode.parse(slice_box(20, 10, 1, walls=2, infill=0.2))
    lt = gcode.layer_times(tp)
    assert len(lt["z"]) == 5 and np.allclose(lt["layer_height"], LH)
    assert lt["seconds"].sum() == pytest.approx(tp.t1.max() - tp.t0.min(), rel=1e-6)
    assert lt["volume"].sum() == pytest.approx(tp.volume.sum())


def test_spot_heat_line_by_line():
    from fdmcore.profile import Profile

    p = Profile.from_dict({"material": "pla", "printer": "bambu_p1s"})
    tiny = gcode.spot_heat(gcode.parse(slice_box(4, 4, 4)), lambda x: x, p)
    big = gcode.spot_heat(gcode.parse(slice_box(60, 60, 2)), lambda x: x, p)
    assert tiny["seconds"].max() < 2 and tiny["temp_c"].min() > 150  # covered again within a second: still hot
    assert np.median(big["seconds"]) > 30 and big["temp_c"].max() < 60
    assert len(tiny["xy"]) == len(tiny["z"]) == len(tiny["temp_c"])


def test_detailed_check_colours_spots_and_flags_heat():
    api.load(to_binary_stl(box_mesh(4, 4, 6)), "pin")
    api.load_gcode(slice_box(4, 4, 6, walls=2, infill=0.2), [0, 0, 1])
    simple = api.check([0, 0, 1])
    detailed = api.check([0, 0, 1], detailed=True)
    assert detailed["stats"]["heat_from_gcode"]
    assert any(f["rule"] == "small_layers_cooling" for f in detailed["findings"])
    assert np.frombuffer(detailed["face_temp"], np.uint8).max() > 0
    assert len(detailed["face_temp"]) == len(simple["face_temp"])


def test_warping_with_the_gcode_layer_times():
    api.load(to_binary_stl(box_mesh(90, 10, 3)), "bar")
    api.load_gcode(slice_box(90, 10, 3, walls=2, infill=0.2), [0, 0, 1])
    prof = {"material": "abs", "printer": "prusa_mk4s"}
    simple = api.warping([0, 0, 1], prof)
    detailed = api.warping([0, 0, 1], prof, detailed=True)
    assert detailed["from_gcode"] and not simple["from_gcode"]
    assert detailed["curl_mm"] <= simple["curl_mm"] * 1.001


def test_scarf_seam_ramps_make_no_layers_of_their_own():
    """A scarf seam climbs from the layer below to its own while it prints (OrcaSlicer's default on Bambu
    printers): its steps are not layers, the ramp belongs to the layer it climbs to (T-652)."""
    out = ["; generated by OrcaSlicer", "M83", "G90"]
    e = 10 * W * LH / FIL_AREA
    for k in range(10):
        z = (k + 1) * LH
        out += [";LAYER_CHANGE", f";Z:{z:.3f}", "; FEATURE: Outer wall", f"G0 X100 Y100 Z{z - LH:.3f}"]
        out += [f"G1 X{100 + 2 * (i + 1):.3f} Y100 Z{z - LH + LH * (i + 1) / 5:.3f} E{e / 5:.5f} F3000" for i in range(5)]
        out += [f"G1 X110 Y110 E{e:.5f}", f"G1 X100 Y110 E{e:.5f}", f"G1 X100 Y100 E{e:.5f}"]
    tp = gcode.parse("\n".join(out))
    assert np.allclose(tp.layer_z, np.arange(1, 11) * LH)
    ramp = ~np.isclose(tp.p0[:, 2], tp.p1[:, 2])
    assert ramp.sum() == 50
    assert np.allclose(tp.layer_z[tp.layer[ramp]], np.ceil(np.round(tp.p1[ramp, 2] / LH, 3)) * LH)


@pytest.fixture
def same_grid(monkeypatch):
    """Detailed on the quick level's grid: the bands below measure what the G-code changes, not the finer
    cubes the detailed level normally uses (T-718; that difference is measured in T-679)."""
    from fdmcore.api import session

    monkeypatch.setitem(session._analysis, "detailed_voxels", session._grid("strength_voxels"))


def test_quick_vs_recorded_orcaslicer_gcode_stays_within_band(same_grid):
    """Recorded OrcaSlicer G-code (Bambu P1S, PLA, 0.4 mm, 15 % infill, 4 top / 3 bottom) stays
    inside the measured quick-vs-toolpath band, and adding a wall on the L-bracket never lowers
    detailed strength (T-656 regression)."""
    import base64
    import gzip
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    fixtures = Path(__file__).resolve().parent / "gcode"
    samples = root / "web" / "samples"
    prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}

    proj = json.loads((samples / "loaded_hook.json").read_text(encoding="utf-8"))
    parts = [
        ("bar", to_binary_stl(box_mesh(60, 12, 8)), None, [0.0, 0.0, 1.0],
         [{"point": [0, 6, 4], "radius": 4, "kind": "fixed"},
          {"point": [60, 6, 4], "radius": 4, "kind": "force", "kg": 5, "direction": "down"}],
         2, "quick_vs_gcode_bar_w2.gcode.gz"),
        ("hook", base64.b64decode(proj["part"]["stl"]), proj["part"].get("face_ids"), [1.0, 0.0, 0.0],
         proj["loads"], 2, "quick_vs_gcode_hook_w2.gcode.gz"),
        ("l_bracket", (samples / "l_bracket.stl").read_bytes(), None, [0.0, -1.0, 0.0],
         [{"region": 1, "kind": "fixed"}, {"region": 4, "kind": "force", "kg": 10, "direction": "down"}],
         2, "quick_vs_gcode_l_bracket_w2.gcode.gz"),
        ("l_bracket", (samples / "l_bracket.stl").read_bytes(), None, [0.0, -1.0, 0.0],
         [{"region": 1, "kind": "fixed"}, {"region": 4, "kind": "force", "kg": 10, "direction": "down"}],
         3, "quick_vs_gcode_l_bracket_w3.gcode.gz"),
    ]

    detailed_sf = {}
    for name, stl, face_ids, up, loads, walls, gz_name in parts:
        api.load(stl, name, face_ids)
        quick = api.strength(up, loads, prof, walls=walls, infill=0.15, top=4, bottom=3, heat=False)
        text = gzip.decompress((fixtures / gz_name).read_bytes()).decode("utf-8")
        api.load_gcode(text, up)
        detailed = api.strength(up, loads, prof, detailed=True, heat=False, zoom=False)  # same grid: what the G-code changes
        q_sf, d_sf = quick["safety_factor"], detailed["safety_factor"]
        assert d_sf >= quick["range"][0], f"{name} w={walls}: detailed {d_sf:.2f} below quick range low {quick['range'][0]:.2f}"
        assert 0.70 * q_sf <= d_sf <= 1.60 * q_sf, f"{name} w={walls}: quick {q_sf:.2f} vs detailed {d_sf:.2f}"
        detailed_sf[(name, walls)] = d_sf

    # L-bracket anomaly regression: 3 walls must not be weaker than 2 walls on real OrcaSlicer G-code.
    assert detailed_sf[("l_bracket", 3)] >= detailed_sf[("l_bracket", 2)]


def test_quick_vs_live_orcaslicer_petg_within_band(same_grid):
    """Live OrcaSlicer check in PETG (skipped on machines without OrcaSlicer, e.g. CI)."""
    from fdmcore import mcp_server, slicer_cli

    if slicer_cli.find_orca() is None:
        pytest.skip("OrcaSlicer is not installed")
    api.load(to_binary_stl(box_mesh(60, 12, 8)), "bar_petg")
    prof = {"printer": "bambu_p1s", "material": "petg", "nozzle": "0.4"}
    up = [0.0, 0.0, 1.0]
    loads = [
        {"point": [0, 6, 4], "radius": 4, "kind": "fixed"},
        {"point": [60, 6, 4], "radius": 4, "kind": "force", "kg": 5, "direction": "down"},
    ]
    quick = api.strength(up, loads, prof, walls=2, infill=0.15, top=4, bottom=3, heat=False)
    sl = mcp_server._slice(
        up, "bambu_p1s", "petg", "0.4",
        {"wall_loops": "2", "sparse_infill_density": "15%", "top_shell_layers": "4", "bottom_shell_layers": "3"},
        keep_gcode=True,
    )
    api.load_gcode(sl["orcaslicer"]["gcode"], up)
    detailed = api.strength(up, loads, prof, detailed=True, heat=False, zoom=False)
    assert detailed["safety_factor"] >= quick["range"][0]
    assert 0.70 * quick["safety_factor"] <= detailed["safety_factor"] <= 1.30 * quick["safety_factor"]


def test_detailed_cubes_are_about_a_line_width():
    """T-718: the detailed level aims at one line width per cube, never coarser than the normal grid and at
    most the Expert cap; above the cap the cubes grow with the part again."""
    from fdmcore.api import session
    from fdmcore.api.strength import detailed_voxels

    w = 0.45
    assert detailed_voxels(1406, w) == 15_429  # the cable clip: 0.45 mm cubes
    assert detailed_voxels(5760, w) == 63_209  # the 60 × 12 × 8 bar
    assert detailed_voxels(13_858, w) == session._grid("detailed_voxels")  # the L-bracket (152 000) hits the cap
    assert detailed_voxels(500, w) == session._grid("strength_voxels")  # a tiny part keeps the normal grid
    api.load(to_binary_stl(box_mesh(60, 12, 8)), "bar")
    from fdmcore.api.strength import _grid_voxels
    from fdmcore.profile import Profile

    p = Profile.from_dict({"nozzle": "0.6"})
    assert _grid_voxels(p, False, True) == int(5760 / p.line_width**3)
    assert _grid_voxels(p, True, True) == max(2 * int(5760 / p.line_width**3), session._grid("fine_voxels"))
    assert _grid_voxels(p, False, False) is None


def test_a_line_across_a_cube_edge_splits_its_plastic_by_overlap():
    """A bead lying across the boundary between two cubes puts plastic in both, in proportion to how much
    of it lies in each (T-720), not all in the cube its centre falls in."""
    from fdmcore.voxel import VoxelGrid

    def line(ax, ay, bx, by, z):
        e = np.hypot(bx - ax, by - ay) * W * LH / FIL_AREA
        return [f"G0 X{ax} Y{ay} Z{z}", f"G1 X{bx} Y{by} E{e:.5f} F3000"]

    text = "\n".join(["; generated for tests", "M83", "G90", ";LAYER_CHANGE", ";Z:0.2", "; FEATURE: Outer wall",
                      *line(9.1, 2.5, 9.9, 2.5, 0.2),  # a first layer, so the test line's layer is 0.2 high
                      ";LAYER_CHANGE", ";Z:0.4", "; FEATURE: Outer wall", *line(0.5, 1.1, 8.5, 1.1, 0.4)])
    tp = gcode.parse(text)
    grid = VoxelGrid(np.ones((10, 3, 3), bool), np.zeros(3), 1.0)
    elems = np.argwhere(grid.solid)
    dep = gcode.deposit(tp, grid, elems, lambda x, is_dir: x)
    plastic = dep["volume"].sum(axis=1)
    test = elems[:, 0] < 9
    per_y = np.array([plastic[test & (elems[:, 1] == j)].sum() for j in range(3)])
    # The bead (0.45 wide, centre y = 1.1) spans y 0.875 … 1.325: 0.125 / 0.45 of it below y = 1.
    assert per_y / per_y.sum() == pytest.approx([0.125 / W, 1 - 0.125 / W, 0], abs=0.02)
    assert dep["missed"] == pytest.approx(0, abs=1e-9) and plastic.sum() == pytest.approx(tp.volume.sum())
