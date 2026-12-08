"""T-686: placement patterns (row, grid, four corners, circle of N) producing one edit with N exact shapes."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api, faceframe, mcp_server

ROOT = Path(__file__).resolve().parents[2]
MUSHROOM = ROOT / "web" / "samples" / "mushroom.stl"
L_BRACKET = ROOT / "web" / "samples" / "l_bracket.stl"


def test_pattern_points_row_grid_corners_circle():
    api.load(MUSHROOM.read_bytes(), "mushroom.stl")
    fr = api.face_frame([0.0, 0.0, 26.0], [0, 0, 1])
    assert fr["size"][0] == pytest.approx(40.0, abs=0.1)
    assert fr["size"][1] == pytest.approx(40.0, abs=0.1)

    # Row of 3 centred along U
    pts_row, s_row = faceframe.pattern_points(fr, {"kind": "row", "count": 3, "spacing": 10.0, "axis": "u"})
    assert len(pts_row) == 3 and s_row["kind"] == "row"
    assert pts_row == [[10.0, 20.0], [20.0, 20.0], [30.0, 20.0]]

    # Grid 2 x 3 centred
    pts_grid, s_grid = faceframe.pattern_points(fr, {"kind": "grid", "cols": 2, "rows": 3, "spacing_u": 12.0, "spacing_v": 8.0})
    assert len(pts_grid) == 6 and s_grid["cols"] == 2 and s_grid["rows"] == 3
    assert min(p[0] for p in pts_grid) == pytest.approx(14.0, abs=0.05)
    assert max(p[0] for p in pts_grid) == pytest.approx(26.0, abs=0.05)
    assert min(p[1] for p in pts_grid) == pytest.approx(12.0, abs=0.05)
    assert max(p[1] for p in pts_grid) == pytest.approx(28.0, abs=0.05)

    # Four corners with the exact same inset from all 4 edges
    pts_c, s_c = faceframe.pattern_points(fr, {"kind": "corners", "inset": 6.0})
    assert len(pts_c) == 4 and s_c["inset"] == 6.0
    assert pts_c == [[6.0, 6.0], [34.0, 6.0], [34.0, 34.0], [6.0, 34.0]]

    # Circle of 6 at R = 12 mm
    pts_cir, s_cir = faceframe.pattern_points(fr, {"kind": "circle", "count": 6, "radius": 12.0, "angle": 0.0})
    assert len(pts_cir) == 6 and s_cir["radius"] == 12.0
    for pu, pv in pts_cir:
        assert np.hypot(pu - 20.0, pv - 20.0) == pytest.approx(12.0, abs=1e-3)

    # Out-of-bounds refusals in plain language
    with pytest.raises(ValueError, match="too big"):
        faceframe.pattern_points(fr, {"kind": "corners", "inset": 25.0})
    with pytest.raises(ValueError, match="outside this face"):
        faceframe.pattern_points(fr, {"kind": "circle", "count": 6, "radius": 25.0})
    with pytest.raises(ValueError, match="outside this face"):
        faceframe.pattern_points(fr, {"kind": "row", "count": 5, "spacing": 15.0})


def test_four_corner_holes_and_circle_of_six_magnets_on_mushroom():
    api.load(MUSHROOM.read_bytes(), "mushroom.stl")
    prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}

    # 4 corner M3 bolt holes, 6 mm inset from each edge of the 40x40 mm top cap -> one edit with 4 exact CAD cylinders
    holes = api.hand_hole([0.0, 0.0, 26.0], [0, 0, 1], size="M3", kind="bolt", profile=prof,
                          pattern={"kind": "corners", "inset": 6.0})
    assert holes["title"] == "4 × M3 bolt hole"
    assert len(holes["pieces"]) == 4
    assert len(holes["intent"]["shapes"]) == 4
    assert holes["pattern"]["kind"] == "corners" and holes["pattern"]["count"] == 4
    assert len(holes["pattern_points"]) == 4
    xs = sorted(round(p[0], 2) for p in holes["pattern_points"])
    ys = sorted(round(p[1], 2) for p in holes["pattern_points"])
    assert xs == [-14.0, -14.0, 14.0, 14.0]
    assert ys == [-14.0, -14.0, 14.0, 14.0]

    # Circle of 6 open magnets (Ø6 x 2 mm, R = 12 mm) -> one edit with 6 exact CAD cylinders
    mags = api.hand_magnet([0.0, 0.0, 26.0], [0, 0, 1], diameter=6.0, height=2.0, kind="open", profile=prof,
                           pattern={"kind": "circle", "count": 6, "radius": 12.0})
    assert mags["title"] == "6 × Open magnet pocket (Ø6 × 2 mm)"
    assert len(mags["pieces"]) == 6
    assert len(mags["intent"]["shapes"]) == 6
    for pt in mags["pattern_points"]:
        assert np.hypot(pt[0], pt[1]) == pytest.approx(12.0, abs=0.05)

    # Closed magnet circle preserves pause_layer
    mags_closed = api.hand_magnet([0.0, 0.0, 26.0], [0, 0, 1], diameter=6.0, height=2.0, kind="closed", profile=prof,
                                  pattern={"kind": "circle", "count": 6, "radius": 12.0})
    assert len(mags_closed["intent"]["shapes"]) == 6
    assert mags_closed["pause_layer"] >= 100  # near top of 26 mm mushroom cap

    # Mixed add+cut tool (mounting boss with bore) in 4 corners keeps piece_ops aligned with pieces
    bosses = api.hand_boss([0.0, 0.0, 26.0], [0, 0, 1], size="M3", kind="insert", height=8.0, profile=prof,
                           pattern={"kind": "corners", "inset": 8.0})
    assert bosses["title"].startswith("4 × ")
    assert len(bosses["piece_ops"]) == len(bosses["pieces"])
    assert "add" in bosses["piece_ops"] and "cut" in bosses["piece_ops"]

    # 4 corner rubber foot recesses on mushroom top (pairs with T-704)
    feet = api.hand_foot_recess([0.0, 0.0, 26.0], [0, 0, 1], diameter=8.0, depth=1.5, profile=prof,
                                pattern={"kind": "corners", "inset": 7.0})
    assert feet["title"].startswith("4 × ") and len(feet["intent"]["shapes"]) == 4


def test_mcp_pattern_fastener_holes_and_magnets(tmp_path):
    pytest.importorskip("manifold3d")
    api.load(MUSHROOM.read_bytes(), "mushroom.stl")
    vol0 = api._require().mesh.volume()

    out_holes = tmp_path / "mushroom_4holes.stl"
    res1 = mcp_server.add_fastener_hole(
        [0.0, 0.0, 26.0], str(out_holes), [0, 0, 1],
        size="M3", kind="bolt", pattern={"kind": "corners", "inset": 6.0},
    )
    assert out_holes.exists() and res1["made"] == "4 × M3 bolt hole"
    assert len(res1["pattern_points"]) == 4
    vol1 = api._require().mesh.volume()
    # 4 × π × 1.7² × 6 mm ≈ 217.9 mm³
    assert 195 < (vol0 - vol1) < 245, vol0 - vol1

    out_mags = tmp_path / "mushroom_6mags.stl"
    res2 = mcp_server.add_magnet_pocket(
        [0.0, 0.0, 26.0], str(out_mags), [0, 0, 1],
        diameter=6.0, height=2.0, kind="open", pattern={"kind": "circle", "count": 6, "radius": 12.0},
    )
    assert out_mags.exists() and res2["made"] == "6 × Open magnet pocket (Ø6 × 2 mm)"
    assert len(res2["pattern_points"]) == 6
    vol2 = api._require().mesh.volume()
    # 6 × π × 3.1² × 2.1 mm ≈ 380.4 mm³
    assert 350 < (vol1 - vol2) < 410, vol1 - vol2


def test_browser_pattern_math_matches_python():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to check JS pattern math parity")
    api.load(MUSHROOM.read_bytes(), "mushroom.stl")
    fr = api.face_frame([0.0, 0.0, 26.0], [0, 0, 1])

    cases = [
        {"kind": "row", "count": 3, "spacing": 10.0, "axis": "u"},
        {"kind": "grid", "cols": 2, "rows": 2, "spacing_u": 14.0, "spacing_v": 10.0},
        {"kind": "corners", "inset": 6.0},
        {"kind": "circle", "count": 6, "radius": 12.0, "angle": 30.0},
    ]
    py_pts = [faceframe.pattern_points(fr, c)[0] for c in cases]

    src = (ROOT / "web" / "viewport" / "faceplace.js").read_text(encoding="utf-8")
    # Strip the three.js import and 3D overlay section so the pure math top half runs directly under Node.
    pure = src.split("// ---------- 3D stage overlay ----------")[0].replace('import * as THREE from "three";', "")
    script = """
      import fs from 'node:fs';
      const url = (s) => 'data:text/javascript;base64,' + Buffer.from(s).toString('base64');
      const { frame, cases, pure } = JSON.parse(fs.readFileSync(0, 'utf8'));
      const mod = await import(url(pure));
      const out = cases.map((c) => mod.patternPoints2d(frame, frame.point, c));
      process.stdout.write(JSON.stringify(out));
    """
    res = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps({"frame": fr, "cases": cases, "pure": pure}),
        text=True, encoding="utf-8", capture_output=True, check=True, timeout=30,
    )
    js_out = json.loads(res.stdout)
    for py_list, js_list in zip(py_pts, js_out):
        assert len(js_list) == len(py_list)
        for p, j in zip(py_list, js_list):
            assert j["inside"] is True
            assert np.allclose(p, j["uv"], atol=1e-3)
