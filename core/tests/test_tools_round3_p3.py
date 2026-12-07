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


# ---------------------------------------------------------------- T-712 alignment pegs & sockets


def test_align_peg_socket_oval_and_calibrated_fit():
    from fdmcore.booleans import apply_edits
    from fdmcore.profile import Profile

    m = _box(50.0, 40.0, 12.0)

    # 1. Peg with tip & foot chamfers
    peg = handshapes.align_peg_edit(m, [-10.0, 0.0, 12.0], [0, 0, 1], kind="peg", diameter=4.0, length=5.0)
    assert peg["op"] == "add"
    assert peg["diameter_mm"] == 4.0 and peg["length_mm"] == 5.0
    assert not peg["warnings"]
    peg["placed_by_user"] = True
    refused = []
    out_p = apply_edits(m, [peg], refused)
    assert not refused
    # Cylinder Ø4 × 5 ≈ 62.8 mm³, minus tip chamfer + foot collar -> ~60..70 mm³
    assert 55.0 < out_p.volume() - m.volume() < 75.0

    # Tall upright peg warns about layer-line shear
    tall_peg = handshapes.align_peg_edit(m, [0.0, 0.0, 12.0], [0, 0, 1], kind="peg", diameter=3.0, length=10.0)
    assert any("layer lines" in w.lower() for w in tall_peg["warnings"])

    # 2. Round socket using default snug gap (0.2 mm -> Ø4.20) + 0.5 mm bottom clearance (5.5 mm deep)
    sock = handshapes.align_peg_edit(m, [0.0, 0.0, 12.0], [0, 0, 1], kind="socket", diameter=4.0, length=5.0, fit="snug")
    assert sock["op"] == "cut"
    assert sock["bore_mm"] == pytest.approx(4.2, abs=0.02)
    assert sock["gap_mm"] == pytest.approx(0.2, abs=0.02)
    assert sock["depth_mm"] == pytest.approx(5.5, abs=0.02)
    assert sock["wall_left_mm"] > 15.0
    sock["placed_by_user"] = True
    refused = []
    out_s = apply_edits(m, [sock], refused)
    assert not refused
    assert 70.0 < m.volume() - out_s.volume() < 90.0

    # 3. Calibrated user fit_gap_mm overrides default thresholds.yaml gap
    api.custom_presets(materials={"cal_pla": {"based_on": "pla", "fit_gap_mm": {"snug": 0.32}}})
    try:
        cal_prof = Profile.from_dict({"material": "my_cal_pla"})
        sock_cal = handshapes.align_peg_edit(
            m, [0.0, 0.0, 12.0], [0, 0, 1], kind="socket", diameter=4.0, length=5.0, fit="snug", profile=cal_prof,
        )
        assert sock_cal["bore_mm"] == pytest.approx(4.32, abs=0.02)
        assert sock_cal["gap_mm"] == pytest.approx(0.32, abs=0.02)
    finally:
        api.custom_presets()

    # 4. Oval anti-bind socket (width = bore, length = bore + slot_extra)
    oval = handshapes.align_peg_edit(
        m, [10.0, 0.0, 12.0], [0, 0, 1], kind="oval", diameter=4.0, length=5.0, fit="snug", slot_extra=2.0,
    )
    assert oval["op"] == "cut"
    assert oval["bore_mm"] == pytest.approx(4.2, abs=0.02)
    assert oval["slot_length_mm"] == pytest.approx(6.2, abs=0.02)
    oval["placed_by_user"] = True
    refused = []
    out_o = apply_edits(m, [oval], refused)
    assert not refused
    # Stadium area = pi*r^2 + 2*r*extra = 13.85 + 8.40 = 22.25 mm² × 5.5 mm = 122.4 mm³
    assert 112.0 < m.volume() - out_o.volume() < 132.0


def test_align_peg_step_exact_and_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp

    mcp.load_part(str(SAMPLES / "l_bracket.stl"))
    out_stl = tmp_path / "pegs.stl"
    r = mcp.add_align_peg(
        [0.0, 0.0, 5.0], str(out_stl), [0, 0, 1], kind="peg", diameter=4.0, length=5.0,
        pattern={"kind": "row", "count": 2, "spacing": 14.0, "axis": "u"},
    )
    assert "2 ×" in r["made"]
    assert load_stl(out_stl.read_bytes()).face_count > 0

    solid_box = _box(40.0, 30.0, 20.0)
    peg = handshapes.align_peg_edit(solid_box, [-10.0, 0.0, 20.0], [0, 0, 1], kind="peg", diameter=4.0, length=5.0, edit_id="ap-peg")
    sock = handshapes.align_peg_edit(solid_box, [0.0, 0.0, 20.0], [0, 0, 1], kind="socket", diameter=4.0, length=5.0, edit_id="ap-sock")
    oval = handshapes.align_peg_edit(solid_box, [10.0, 0.0, 20.0], [0, 0, 1], kind="oval", diameter=4.0, length=5.0, slot_extra=1.5, edit_id="ap-oval")
    res = _run_brep_step(FIXTURES / "solid_block.step", [peg, sock, oval], tmp_path)
    for eid in ("ap-peg", "ap-sock", "ap-oval"):
        assert res["edits"][eid]["exact"]["notes"][0]["how"] == "exact", eid
        assert res["edits"][eid]["exact"]["valid"], eid
    assert res["edits"]["ap-peg"]["exact"]["dV"] > 55.0
    assert res["edits"]["ap-sock"]["exact"]["dV"] < -70.0
    assert res["edits"]["ap-oval"]["exact"]["dV"] < -100.0
    assert res["written"]["valid"]


# ---------------------------------------------------------------- T-713 sliding dovetail rail & slot


def test_dovetail_rail_slot_clearance_and_warnings():
    from fdmcore.booleans import apply_edits

    m = _box(60.0, 50.0, 15.0)
    # 1. Male rail (16 wide, 4.5 tall, 24 long, 45° flanks -> neck = 16 - 9 = 7.0 mm)
    rail = handshapes.dovetail_edit(m, [0.0, 0.0, 15.0], [0, 0, 1], kind="rail", width=16.0, length=24.0, depth=4.5, flank_deg=45.0)
    assert rail["op"] == "add"
    assert rail["neck_mm"] == pytest.approx(7.0, abs=0.05)
    assert not rail["warnings"]
    rail["placed_by_user"] = True
    refused = []
    out_r = apply_edits(m, [rail], refused)
    assert not refused
    # Cross-section area = (7 + 16)/2 * 4.5 = 51.75 mm² × 24 mm = 1242 mm³
    assert abs((out_r.volume() - m.volume()) - 1242.0) < 15.0

    # 2. Matching female slot with 0.25 mm clearance + inner-corner reliefs + end stop
    slot = handshapes.dovetail_edit(
        m, [0.0, 0.0, 15.0], [0, 0, 1], kind="slot", width=16.0, length=24.0, depth=4.5,
        flank_deg=45.0, clearance=0.25, end_stop=True,
    )
    assert slot["op"] == "cut"
    assert slot["clearance_mm"] == 0.25
    assert slot["depth_mm"] == pytest.approx(4.75, abs=0.02)
    assert slot["wall_left_mm"] > 8.0
    assert not slot["warnings"]
    slot["placed_by_user"] = True
    refused = []
    out_s = apply_edits(m, [slot], refused)
    assert not refused
    assert m.volume() - out_s.volume() > 1100.0

    # Thin wall refusal for female slot
    thin = _box(50.0, 40.0, 4.0)
    with pytest.raises(ValueError, match="thick"):
        handshapes.dovetail_edit(thin, [0.0, 0.0, 4.0], [0, 0, 1], kind="slot", width=16.0, depth=4.5)

    # Too deep for narrow width refuses cleanly
    with pytest.raises(ValueError, match="neck"):
        handshapes.dovetail_edit(m, [0.0, 0.0, 15.0], [0, 0, 1], kind="rail", width=8.0, depth=5.0, flank_deg=45.0)


def test_dovetail_step_exact_and_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp

    mcp.load_part(str(SAMPLES / "l_bracket.stl"))
    out_stl = tmp_path / "dovetail.stl"
    r = mcp.add_dovetail([5.0, 0.0, 5.0], str(out_stl), [0, 0, 1], kind="rail", width=12.0, length=18.0, depth=3.5, end_stop=True)
    assert "Dovetail rail" in r["made"]
    assert load_stl(out_stl.read_bytes()).face_count > 0

    solid_box = _box(40.0, 30.0, 20.0)
    rail = handshapes.dovetail_edit(
        solid_box, [0.0, 0.0, 20.0], [0, 0, 1], kind="rail", width=14.0, length=20.0, depth=4.0,
        flank_deg=45.0, end_stop=True, edit_id="dt-rail",
    )
    slot = handshapes.dovetail_edit(
        solid_box, [0.0, 0.0, 0.0], [0, 0, 1], kind="slot", width=14.0, length=20.0, depth=4.0,
        flank_deg=45.0, clearance=0.25, end_stop=True, edit_id="dt-slot",
    )
    res = _run_brep_step(FIXTURES / "solid_block.step", [rail, slot], tmp_path)
    assert res["edits"]["dt-rail"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["dt-rail"]["exact"]["valid"] and res["edits"]["dt-rail"]["exact"]["dV"] > 700.0
    assert res["edits"]["dt-slot"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["dt-slot"]["exact"]["valid"] and res["edits"]["dt-slot"]["exact"]["dV"] < -700.0
    assert res["written"]["valid"]


# ---------------------------------------------------------------- T-714 cable channel / snap-in wire groove


def test_cable_channel_snap_open_bend_and_warnings():
    from fdmcore.booleans import apply_edits
    from fdmcore.profile import Profile

    m = _box(60.0, 50.0, 15.0)
    # 1. 3-point L-bend snap-in wire groove for Ø4 mm cable on top face (PLA warns; PETG clean)
    pts = [[-15.0, -8.0, 15.0], [5.0, -8.0, 15.0], [5.0, 10.0, 15.0]]
    snap_pla = handshapes.cable_channel_edit(m, pts, [0, 0, 1], diameter=4.0, profile_kind="snap")
    assert snap_pla["op"] == "cut"
    assert snap_pla["segments"] == 2
    assert snap_pla["mouth_mm"] < 4.0 < snap_pla["width_mm"]
    assert snap_pla["length_mm"] == pytest.approx(38.0, abs=0.2)
    assert any("pla" in w.lower() for w in snap_pla["warnings"])
    # 2 straight prisms + 1 revolved corner joint
    kinds = [s["kind"] for s in snap_pla["intent"]["shapes"]]
    assert kinds == ["prism", "prism", "revol"]
    snap_pla["placed_by_user"] = True
    refused = []
    out_s = apply_edits(m, [snap_pla], refused)
    assert not refused
    assert m.volume() - out_s.volume() > 500.0

    # PETG gets no brittle-PLA warning
    petg = Profile.from_dict({"material": "petg"})
    snap_petg = handshapes.cable_channel_edit(m, pts, [0, 0, 1], diameter=4.0, profile_kind="snap", profile=petg)
    assert not snap_petg["warnings"]

    # 2. Horizontal open trough on a vertical side wall adds 45° support-free roof automatically
    tall = _box(50.0, 20.0, 30.0)
    side_open = handshapes.cable_channel_edit(
        tall, [[-15.0, -10.0, 15.0], [15.0, -10.0, 15.0]], [0, 0, 1], diameter=4.0, profile_kind="open",
    )
    assert side_open["side_roof"] is True
    side_open["placed_by_user"] = True
    refused = []
    out_side = apply_edits(tall, [side_open], refused)
    assert not refused
    assert tall.volume() - out_side.volume() > 500.0

    # 3. Thin wall refusal and off-face point refusal
    thin = _box(50.0, 40.0, 3.0)
    with pytest.raises(ValueError, match="thick"):
        handshapes.cable_channel_edit(thin, [[-10.0, 0.0, 3.0], [10.0, 0.0, 3.0]], [0, 0, 1], diameter=4.0)
    with pytest.raises(ValueError, match="same flat face"):
        handshapes.cable_channel_edit(m, [[-10.0, 0.0, 15.0], [10.0, 0.0, 10.0]], [0, 0, 1], diameter=4.0)


def test_cable_channel_step_exact_and_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp

    mcp.load_part(str(SAMPLES / "hole_block.stl"))
    out_stl = tmp_path / "cable.stl"
    # hole_block is 40x40x40 (z=0..40) or similar; test on solid_block via box / load_part on l_bracket.stl?
    # l_bracket base is 5 mm thick -> Ø2.5 mm open trough (depth 2.8 mm + 1.0 back = 3.8 <= 5.0)
    mcp.load_part(str(SAMPLES / "l_bracket.stl"))
    r = mcp.add_cable_channel([[-5.0, -8.0, 5.0], [15.0, -8.0, 5.0], [15.0, 6.0, 5.0]], str(out_stl), [0, 0, 1],
                              diameter=2.5, profile_kind="open")
    assert r["segments"] == 2 and r["length_mm"] > 30.0
    assert load_stl(out_stl.read_bytes()).face_count > 0

    solid_box = _box(40.0, 30.0, 20.0)
    snap = handshapes.cable_channel_edit(
        solid_box, [[-14.0, -6.0, 20.0], [4.0, -6.0, 20.0], [4.0, 8.0, 20.0]], [0, 0, 1],
        diameter=4.0, profile_kind="snap", edit_id="cc-snap",
    )
    open_ch = handshapes.cable_channel_edit(
        solid_box, [[-14.0, 0.0, 0.0], [14.0, 0.0, 0.0]], [0, 0, 1],
        diameter=4.0, profile_kind="open", edit_id="cc-open",
    )
    res = _run_brep_step(FIXTURES / "solid_block.step", [snap, open_ch], tmp_path)
    assert res["edits"]["cc-snap"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["cc-snap"]["exact"]["valid"] and res["edits"]["cc-snap"]["exact"]["dV"] < -450.0
    assert res["edits"]["cc-open"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["cc-open"]["exact"]["valid"] and res["edits"]["cc-open"]["exact"]["dV"] < -450.0
    assert res["written"]["valid"]


# ---------------------------------------------------------------- T-715 modelled coarse 45°-flank threads


def test_thread_external_internal_m8_refusal_and_warnings():
    from fdmcore.booleans import apply_edits

    m = _box(50.0, 40.0, 20.0)
    # Refuses below M8 and points to heat-set inserts / captive nuts
    with pytest.raises(ValueError, match="M8"):
        handshapes.thread_edit(m, [0.0, 0.0, 20.0], [0, 0, 1], kind="external", diameter=6.0)

    # External M10 × 2.0 mm coarse 45°-flank stud (10 mm long)
    ext = handshapes.thread_edit(m, [-10.0, 0.0, 20.0], [0, 0, 1], kind="external", diameter=10.0, pitch=2.0, length=10.0)
    assert ext["op"] == "add"
    assert ext["diameter_mm"] == 10.0 and ext["pitch_mm"] == 2.0 and ext["clearance_mm"] == 0.3
    assert ext["major_mm"] == pytest.approx(9.85, abs=0.02)
    assert not ext["warnings"]
    assert any(s["kind"] == "helix" and s["add"] is True for s in ext["intent"]["shapes"])
    ext["placed_by_user"] = True
    refused = []
    out_e = apply_edits(m, [ext], refused)
    assert not refused
    assert 550.0 < out_e.volume() - m.volume() < 750.0

    # Internal M10 × 2.0 mm threaded hole (10 mm deep, clearance 0.3 mm -> root Ø10.15 mm)
    hole = handshapes.thread_edit(m, [10.0, 0.0, 20.0], [0, 0, 1], kind="internal", diameter=10.0, pitch=2.0, length=10.0)
    assert hole["op"] == "cut"
    assert hole["major_mm"] == pytest.approx(10.15, abs=0.02)
    assert hole["major_mm"] - ext["major_mm"] == pytest.approx(0.3, abs=0.02)
    assert hole["wall_left_mm"] > 8.0
    assert not hole["warnings"]
    assert any(s["kind"] == "helix" and s["add"] is False for s in hole["intent"]["shapes"])
    hole["placed_by_user"] = True
    refused = []
    out_h = apply_edits(m, [hole], refused)
    assert not refused
    assert 600.0 < m.volume() - out_h.volume() < 800.0

    # Sideways thread warns strongly to print upright
    side = handshapes.thread_edit(m, [25.0, 0.0, 10.0], [0, 0, 1], kind="external", diameter=10.0, pitch=2.0, length=8.0)
    assert any("upright" in w.lower() for w in side["warnings"])


def test_thread_step_exact_and_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp

    mcp.load_part(str(SAMPLES / "l_bracket.stl"))
    out_stl = tmp_path / "threaded.stl"
    r = mcp.add_thread([5.0, 0.0, 5.0], str(out_stl), [0, 0, 1], kind="external", diameter=10.0, pitch=2.0, length=10.0)
    assert "External thread" in r["made"] and r["turns"] >= 3.0 and "left_out" not in r
    assert load_stl(out_stl.read_bytes()).face_count > 0

    solid_box = _box(40.0, 30.0, 20.0)
    ext = handshapes.thread_edit(solid_box, [-8.0, 0.0, 20.0], [0, 0, 1], kind="external", diameter=10.0, pitch=2.0, length=10.0, edit_id="th-ext")
    hole = handshapes.thread_edit(solid_box, [8.0, 0.0, 20.0], [0, 0, 1], kind="internal", diameter=10.0, pitch=2.0, length=10.0, edit_id="th-int")
    res = _run_brep_step(FIXTURES / "solid_block.step", [ext, hole], tmp_path)
    assert res["edits"]["th-ext"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["th-ext"]["exact"]["valid"] and 550.0 < res["edits"]["th-ext"]["exact"]["dV"] < 750.0
    assert res["edits"]["th-int"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["th-int"]["exact"]["valid"] and -800.0 < res["edits"]["th-int"]["exact"]["dV"] < -600.0
    assert res["written"]["valid"]


# ---------------------------------------------------------------- T-716 diamond knurling & vertical flutes


def _cylinder(radius: float = 12.0, height: float = 14.0, sides: int = 48) -> Mesh:
    ang = np.linspace(0.0, 2.0 * np.pi, sides, endpoint=False)
    bot = np.column_stack([radius * np.cos(ang), radius * np.sin(ang), np.zeros(sides)])
    top = np.column_stack([radius * np.cos(ang), radius * np.sin(ang), np.full(sides, height)])
    c0, c1 = np.array([0.0, 0.0, 0.0]), np.array([0.0, 0.0, height])
    tris = []
    for i in range(sides):
        j = (i + 1) % sides
        tris.append([c0, bot[j], bot[i]])
        tris.append([c1, top[i], top[j]])
        tris.append([bot[i], bot[j], top[j]])
        tris.append([bot[i], top[j], top[i]])
    return Mesh(np.asarray(tris, float))


def test_knurl_diamond_flutes_overhang_cap_and_sideways_refusal():
    from fdmcore.booleans import apply_edits
    from fdmcore.features import detect_features
    from fdmcore.regions import find_regions

    knob = _cylinder(12.0, 14.0, sides=48)
    feats = detect_features(knob, find_regions(knob))

    # 1. 45° diamond knurling on upright Ø24 × 14 mm knob (mesh-only, watertight cut, support-free)
    dia = handshapes.knurl_edit(knob, feats, [12.0, 0.0, 7.0], [0, 0, 1], pattern="diamond", pitch=2.5, depth=0.7)
    assert dia["op"] == "cut"
    assert dia["pattern"] == "diamond" and dia["mesh_only"] is True
    assert dia.get("intent") is None
    assert dia["teeth"] >= 24 and dia["depth_mm"] == pytest.approx(0.7, abs=0.02)
    assert any("mesh-only" in w.lower() for w in dia["warnings"])
    dia["placed_by_user"] = True
    refused = []
    out_d = apply_edits(knob, [dia], refused)
    assert not refused
    # Cuts ~200–450 mm³ of 45° V-grooves out of the Ø24 × 12.4 mm band
    assert 150.0 < knob.volume() - out_d.volume() < 550.0

    # Deep request caps at 45° overhang limit so diamond faces print without support
    capped = handshapes.knurl_edit(knob, feats, [12.0, 0.0, 7.0], [0, 0, 1], pattern="diamond", pitch=2.0, depth=1.6)
    assert capped["depth_mm"] <= 0.5 * capped["pitch_mm"] + 0.02
    assert any("45°" in w for w in capped["warnings"])

    # 2. Vertical flutes (support-free AND exact in STEP)
    fl = handshapes.knurl_edit(knob, feats, [12.0, 0.0, 7.0], [0, 0, 1], pattern="flutes", pitch=2.5, depth=0.7)
    assert fl["op"] == "cut" and fl["mesh_only"] is False and fl["intent"] is not None
    fl["placed_by_user"] = True
    refused = []
    out_f = apply_edits(knob, [fl], refused)
    assert not refused
    assert 200.0 < knob.volume() - out_f.volume() < 600.0

    # 3. Sideways cylinder is refused with plain reason
    with pytest.raises(ValueError, match="upright"):
        handshapes.knurl_edit(knob, feats, [12.0, 0.0, 7.0], [1, 0, 0], pattern="diamond")

    # 4. Flat box refuses with plain reason
    with pytest.raises(ValueError, match="cylinder|knob"):
        handshapes.knurl_edit(_box(30.0, 30.0, 15.0), [], [15.0, 0.0, 7.0], [0, 0, 1], pattern="diamond")


def test_knurl_step_exact_flutes_and_mcp(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("manifold3d")
    from fdmcore import mcp_server as mcp
    from fdmcore.features import detect_features
    from fdmcore.regions import find_regions

    # MCP diamond knurling round-trip on slot_plate_peg.stl (upright Ø8.2 × 20 mm cylinder centred at [12, 15, 5])
    mcp.load_part(str(FIXTURES / "slot_plate_peg.stl"))
    out_stl = tmp_path / "knurled.stl"
    r = mcp.add_knurling([16.1, 15.0, 5.0], str(out_stl), [0, 0, 1], pattern="diamond", pitch=2.0, depth=0.5)
    assert r["pattern"] == "diamond" and r["mesh_only"] is True and "left_out" not in r
    assert load_stl(out_stl.read_bytes()).face_count > 0

    # OpenCascade STEP check on tools/fixtures/knob.step: vertical flutes are exact in STEP!
    knob = _cylinder(12.0, 14.0, sides=48)
    feats = detect_features(knob, find_regions(knob))
    fl = handshapes.knurl_edit(knob, feats, [12.0, 0.0, 7.0], [0, 0, 1], pattern="flutes", pitch=3.0, depth=0.7, edit_id="kn-flutes")
    res = _run_brep_step(FIXTURES / "knob.step", [fl], tmp_path)
    assert res["edits"]["kn-flutes"]["exact"]["notes"][0]["how"] == "exact"
    assert res["edits"]["kn-flutes"]["exact"]["valid"] and res["edits"]["kn-flutes"]["exact"]["dV"] < -200.0
    assert res["written"]["valid"]
