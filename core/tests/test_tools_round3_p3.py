"""Tests for Tools mode round 3 P3 tools (T-711 .. T-716)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api, handshapes
from fdmcore.mesh import Mesh, load_stl

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "web" / "samples"
FIXTURES = ROOT / "tools" / "fixtures"


def _box(sx: float = 40.0, sy: float = 30.0, sz: float = 10.0) -> Mesh:
    x0, x1 = -sx / 2, sx / 2
    y0, y1 = -sy / 2, sy / 2
    z0, z1 = 0.0, sz
    v = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], float)
    f = np.array([
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6],
        [3, 0, 4], [3, 4, 7],
    ], np.int32)
    return Mesh(v[f])


def _run_brep_step(step_path: Path, edits: list[dict], tmp_path: Path) -> dict:
    node = shutil.which("node")
    if not node or not (ROOT / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("Node + replicad-opencascadejs needed for STEP write-back check")
    payload = []
    for e in edits:
        mesh_arr = np.frombuffer(e["mesh"], "<f4") if isinstance(e["mesh"], (bytes, bytearray)) else np.asarray(e["mesh"], "<f4")
        payload.append({**e, "mesh": mesh_arr.tolist()})
    ed_file = tmp_path / "edits.json"
    ed_file.write_text(json.dumps(payload), encoding="utf-8")
    out = subprocess.run(
        [node, str(ROOT / "tools" / "check_brep_edits.mjs"), str(step_path), str(ed_file)],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=180,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- T-711 label plate


def test_label_plate_raised_multiline_and_swap_layer(tmp_path):
    from fdmcore.booleans import apply_edits

    m = _box(50.0, 40.0, 10.0)
    edit = handshapes.label_plate_edit(
        m, [0.0, 0.0, 10.0], "BOX 1\nM3", [0, 0, 1],
        style="raised", align="center", height=5.0, plate_height=1.2, depth=0.6,
        margin=2.0, border=True, layer_height=0.2,
    )
    assert edit["op"] == "add"
    assert edit["lines"] == 2
    assert edit["style"] == "raised"
    assert edit["size_mm"][0] > 15.0 and edit["size_mm"][1] > 12.0
    # Top face z=10.0 + pad 1.2 = 11.2 mm -> 56 layers done -> swap before layer 57 (z=11.4 mm)
    assert edit["swap_layer"] == 57
    assert edit["swap_z_mm"] == pytest.approx(11.4, abs=0.02)
    assert not edit["warnings"]
    assert all(s["kind"] == "prism" and s["add"] is True for s in edit["intent"]["shapes"])

    edit["placed_by_user"] = True
    refused = []
    out = apply_edits(m, [edit], refused)
    assert not refused
    assert out.volume() > m.volume() + 150.0

    # Left and right alignment shift the shorter line horizontally without changing plate width
    left = handshapes.label_plate_edit(m, [0.0, 0.0, 10.0], "TOOLS\nM3", [0, 0, 1], align="left", height=5.0)
    right = handshapes.label_plate_edit(m, [0.0, 0.0, 10.0], "TOOLS\nM3", [0, 0, 1], align="right", height=5.0)
    assert left["size_mm"] == right["size_mm"]


def test_label_plate_recessed_and_side_bevel(tmp_path):
    from fdmcore.booleans import apply_edits

    m = _box(50.0, 40.0, 10.0)
    rec = handshapes.label_plate_edit(
        m, [0.0, 0.0, 10.0], "OK\nV2", [0, 0, 1],
        style="recessed", height=5.0, plate_height=0.8, depth=0.8, margin=2.0, layer_height=0.2,
    )
    assert rec["op"] == "cut"
    assert rec["style"] == "recessed"
    # Floor at z = 10.0 - 0.8 = 9.2 mm -> swap before layer 47 (9.4 mm)
    assert rec["swap_layer"] == 47
    assert not rec["warnings"]
    rec["placed_by_user"] = True
    refused = []
    out = apply_edits(m, [rec], refused)
    assert not refused
    assert out.volume() < m.volume() - 80.0

    # Thin wall refusal on recessed badge
    thin = _box(50.0, 40.0, 1.0)
    with pytest.raises(ValueError, match="thick"):
        handshapes.label_plate_edit(thin, [0.0, 0.0, 1.0], "HI", [0, 0, 1], style="recessed", plate_height=0.8)

    # Vertical side wall gets a 45° underside bevel and no colour-swap layer
    tall = _box(50.0, 20.0, 30.0)
    side = handshapes.label_plate_edit(tall, [0.0, -10.0, 15.0], "SIDE", [0, 0, 1], style="raised", height=5.0)
    assert side["side_bevel"] is True
    assert side["swap_layer"] is None
    assert any("side face" in w.lower() for w in side["warnings"])
    side["placed_by_user"] = True
    refused = []
    out_side = apply_edits(tall, [side], refused)
    assert not refused
    assert out_side.volume() > tall.volume() + 100.0


def test_label_plate_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp

    mcp.load_part(str(SAMPLES / "l_bracket.stl"))
    out_stl = tmp_path / "labeled.stl"
    r = mcp.add_label_plate([5.0, 0.0, 5.0], "L1\nPLA", str(out_stl), [0, 0, 1], style="raised", height=4.0)
    assert r["lines"] == 2 and r["swap_layer"] is not None
    assert load_stl(out_stl.read_bytes()).face_count > 0


def test_label_plate_step_exact(tmp_path):
    solid_box = _box(40.0, 30.0, 20.0)
    raised = handshapes.label_plate_edit(
        solid_box, [0.0, 0.0, 20.0], "A1\nB2", [0, 0, 1],
        style="raised", height=4.0, plate_height=1.0, depth=0.6, margin=2.0, border=True, edit_id="lp-raised",
    )
    recessed = handshapes.label_plate_edit(
        solid_box, [0.0, 0.0, 0.0], "OK", [0, 0, 1],
        style="recessed", height=4.0, plate_height=0.8, depth=0.8, margin=2.0, edit_id="lp-rec",
    )
    res = _run_brep_step(FIXTURES / "solid_block.step", [raised, recessed], tmp_path)
    assert res["edits"]["lp-raised"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["lp-raised"]["exact"]["valid"] and res["edits"]["lp-raised"]["exact"]["dV"] > 100.0
    assert res["edits"]["lp-rec"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["lp-rec"]["exact"]["valid"] and res["edits"]["lp-rec"]["exact"]["dV"] < -20.0
    assert res["written"]["valid"]
