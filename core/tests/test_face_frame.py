"""Face-local frame, edge-distance placement and browser snapping math (T-685)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api
from fdmcore.api import session as S
from fdmcore.booleans import apply_edits
from fdmcore.mesh import Mesh, to_binary_stl

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "web" / "samples"
NODE = shutil.which("node")
UP = [0.0, 0.0, 1.0]


def _load(name: str) -> Mesh:
    api.load((SAMPLES / f"{name}.stl").read_bytes(), f"{name}.stl")
    return Mesh(S._require().mesh.triangles.copy())


def _to_part(frame: dict, uv: tuple[float, float]) -> list[float]:
    o = np.asarray(frame["origin"], float)
    u = np.asarray(frame["u"], float)
    v = np.asarray(frame["v"], float)
    return (o + uv[0] * u + uv[1] * v).tolist()


def _boxes(*boxes, rot_z_deg: float = 0.0) -> Mesh:
    m3d = pytest.importorskip("manifold3d")
    solid = None
    for lo, hi in boxes:
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        b = m3d.Manifold.cube(tuple(hi - lo)).translate(tuple(lo))
        solid = b if solid is None else solid + b
    if rot_z_deg:
        solid = solid.rotate((0.0, 0.0, rot_z_deg))
    mesh = solid.to_mesh()
    tris = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]
    api.load(to_binary_stl(Mesh(tris)), "test.stl")
    return Mesh(S._require().mesh.triangles.copy())


def test_face_frame_on_l_bracket_base_returns_outline_frame_and_hole_snap():
    """The L-bracket's horizontal base top face is 55 × 30 mm (x ∈ [-25, 30], y ∈ [-15, 15], z = 5) with a Ø6 hole at
    (10, 0) → (35, 15) in face-local coords."""
    _load("l_bracket")
    frame = api.face_frame([0, 0, 5], UP)
    # JSON-friendly round trip through dispatch.
    dumped = json.dumps(api.dispatch("face_frame", json.dumps({"point": [0, 0, 5], "up": UP})))
    assert json.loads(dumped)["size"] == frame["size"]

    u, v, n = np.asarray(frame["u"]), np.asarray(frame["v"]), np.asarray(frame["normal"])
    np.testing.assert_allclose(n, [0, 0, 1], atol=1e-6)
    np.testing.assert_allclose(u, [1, 0, 0], atol=1e-6)
    np.testing.assert_allclose(v, [0, 1, 0], atol=1e-6)
    np.testing.assert_allclose(np.cross(u, v), n, atol=1e-6)
    np.testing.assert_allclose(frame["origin"], [-25.0, -15.0, 5.0], atol=1e-3)
    assert frame["size"] == pytest.approx([55.0, 30.0], abs=0.05)
    assert len(frame["outline"]) == 4
    assert frame["center"] == pytest.approx([27.5, 15.0], abs=0.05)
    assert frame["point"] == pytest.approx([25.0, 15.0], abs=0.05)

    kinds = [s["kind"] for s in frame["snaps"]]
    assert kinds.count("center") == 1
    assert kinds.count("midpoint") == 4
    holes = [s for s in frame["snaps"] if s["kind"] == "hole"]
    assert len(holes) == 1
    assert holes[0]["point"] == pytest.approx([35.0, 15.0], abs=0.05)
    assert holes[0]["diameter"] == pytest.approx(6.0, abs=0.1)


def test_face_frame_on_vertical_wall_uses_build_up_as_v():
    _load("l_bracket")
    frame = api.face_frame([-30, 0, 15], UP)
    np.testing.assert_allclose(frame["normal"], [-1, 0, 0], atol=1e-6)
    np.testing.assert_allclose(frame["v"], [0, 0, 1], atol=1e-6)
    np.testing.assert_allclose(np.cross(frame["u"], frame["v"]), frame["normal"], atol=1e-6)
    assert frame["size"][0] == pytest.approx(30.0, abs=0.05)
    assert frame["size"][1] >= 20.0


def test_face_frame_isolates_one_connected_face_from_coplanar_islands():
    """U-shaped part with two coplanar tower tops at z = 20: clicking the left tower returns only its 20 × 20 face."""
    _boxes(([0, 0, 0], [60, 20, 5]), ([0, 0, 0], [20, 20, 20]), ([40, 0, 0], [60, 20, 20]))
    frame = api.face_frame([10, 10, 20], UP)
    assert frame["size"] == pytest.approx([20.0, 20.0], abs=0.05)
    assert frame["center"] == pytest.approx([10.0, 10.0], abs=0.05)
    np.testing.assert_allclose(_to_part(frame, frame["center"]), [10.0, 10.0, 20.0], atol=0.02)


def test_face_frame_aligns_axes_to_rotated_plate_edges():
    """A 60 × 30 mm plate turned 30° around Z gets u/v aligned with its edges so size stays 60 × 30 mm."""
    _boxes(([0, 0, 0], [60, 30, 6]), rot_z_deg=30.0)
    # Center of rotated plate in part coords.
    rad = np.radians(30.0)
    cx = 30.0 * np.cos(rad) - 15.0 * np.sin(rad)
    cy = 30.0 * np.sin(rad) + 15.0 * np.cos(rad)
    frame = api.face_frame([cx, cy, 6.0], UP)
    assert sorted(frame["size"]) == pytest.approx([30.0, 60.0], abs=0.05)
    np.testing.assert_allclose(_to_part(frame, frame["center"]), [cx, cy, 6.0], atol=0.05)


def test_face_frame_on_l_shaped_face_has_six_edges_and_inside_center():
    _boxes(([0, 0, 0], [50, 12, 8]), ([0, 0, 0], [12, 40, 8]))
    frame = api.face_frame([6, 25, 8], UP)
    assert len(frame["outline"]) == 6
    assert frame["size"] == pytest.approx([50.0, 40.0], abs=0.05)
    assert sum(1 for s in frame["snaps"] if s["kind"] == "midpoint") == 6


def test_face_frame_rejects_off_part_and_curved_clicks():
    _load("l_bracket")
    with pytest.raises(ValueError, match="flat face"):
        api.face_frame([200, 200, 200], UP)
    # Curved cylinder side (64-segment Ø20 post): each strip is < 0.5 mm wide? Make a fine cylinder.
    m3d = pytest.importorskip("manifold3d")
    cyl = m3d.Manifold.cylinder(20, 5, 5, 96).to_mesh()
    tris = np.asarray(cyl.vert_properties)[:, :3][np.asarray(cyl.tri_verts)]
    api.load(to_binary_stl(Mesh(tris)), "cyl.stl")
    with pytest.raises(ValueError, match="flat face"):
        api.face_frame([5.0, 0.0, 10.0], UP)


def test_round_trip_hole_placed_at_10_and_15_mm_from_edges_lands_within_005_mm():
    """T-685 acceptance: a hole typed at 10 mm / 15 mm from two edges of a sample's face lands within 0.05 mm."""
    part = _load("l_bracket")
    frame = api.face_frame([0, 0, 5], UP)
    # 10 mm from the -u edge (x = -25) and 15 mm from the -v edge (y = -15) -> (-15, 0, 5).
    pt = _to_part(frame, (10.0, 15.0))
    edit = api.hand_hole(pt, UP, size="M3", kind="bolt")
    shape = edit["intent"]["shapes"][0]
    center = np.asarray(shape["center"], float)
    expected = np.array([-15.0, 0.0, 5.0])
    assert float(np.linalg.norm(center - expected)) < 0.05, (center, expected)
    # Distance to the two edges of the base top face (x = -25, y = -15):
    assert abs((center[0] - (-25.0)) - 10.0) < 0.05
    assert abs((center[1] - (-15.0)) - 15.0) < 0.05
    # Verify the boolean cut actually removes the M3 bolt hole at that exact spot.
    refused: list = []
    out = apply_edits(part, [edit], refused)
    assert not refused
    assert part.volume() - out.volume() == pytest.approx(np.pi * 1.7 ** 2 * 5.0, rel=0.02)

    # Opposite edge on mushroom cap top (40 × 40 mm, x ∈ [-20, 20], y ∈ [-20, 20], z = 26):
    # 10 mm from +u edge (x = 20 → 10) and 15 mm from +v edge (y = 20 → 5).
    _load("mushroom")
    mf = api.face_frame([0, 0, 26], UP)
    pt2 = _to_part(mf, (mf["size"][0] - 10.0, mf["size"][1] - 15.0))
    edit2 = api.hand_hole(pt2, UP, size="M3", kind="bolt")
    c2 = np.asarray(edit2["intent"]["shapes"][0]["center"], float)
    assert float(np.linalg.norm(c2 - np.array([10.0, 5.0, 26.0]))) < 0.05


def test_mcp_face_frame_tool():
    pytest.importorskip("mcp")
    from fdmcore import mcp_server as m

    m.load_part(str(SAMPLES / "l_bracket.stl"))
    res = m.face_frame([0.0, 0.0, 5.0], UP)
    assert res["size"] == pytest.approx([55.0, 30.0], abs=0.05)
    assert any(s["kind"] == "hole" for s in res["snaps"])


# ---------- Browser placement & snapping math (Node) ----------


def _run_js(body: str):
    if not NODE:
        pytest.skip("node not installed")
    tmp = Path(tempfile.mkdtemp())
    try:
        src = (ROOT / "web" / "viewport" / "faceplace.js").read_text(encoding="utf-8")
        src = src.replace('import * as THREE from "three";', "const THREE = {};")
        (tmp / "faceplace.mjs").write_text(src, encoding="utf-8")
        script = f'import * as F from "{(tmp / "faceplace.mjs").as_uri()}";\nconst out = (() => {{ {body} }})();\nconsole.log(JSON.stringify(out));'
        proc = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_js_edge_distances_opposite_edge_and_exact_move():
    out = _run_js("""
      const frame = {
        origin: [-25, -15, 5], u: [1, 0, 0], v: [0, 1, 0], normal: [0, 0, 1],
        size: [55, 30], outline: [[0, 0], [55, 0], [55, 30], [0, 30]],
        center: [27.5, 15], snaps: [],
      };
      const m0 = F.edgeMeasures(frame, [12, 8]);          // nearest: -u (12), -v (8)
      const mFlip = F.edgeMeasures(frame, [12, 8], [1, -1]); // opposite u edge: 55 - 12 = 43
      let uv = F.moveByEdgeDistance(frame, [12, 8], [-1, -1], 0, 10);
      uv = F.moveByEdgeDistance(frame, uv, [-1, -1], 1, 15);
      const pt = F.toPart(frame, uv);
      const uvOpp = F.moveByEdgeDistance(frame, uv, [1, -1], 0, 10);
      // L-shape: bottom leg 0..60 x 0..10, vertical leg 0..10 x 0..40.
      const lOut = [[0, 0], [60, 0], [60, 10], [10, 10], [10, 40], [0, 40]];
      const lFrame = { origin: [0, 0, 0], u: [1, 0, 0], v: [0, 1, 0], normal: [0, 0, 1], size: [60, 40], outline: lOut, center: [5, 5], snaps: [] };
      const ml = F.edgeMeasures(lFrame, [4, 25]); // vertical leg spans u=[0,10], v=[0,40]
      return { m0, mFlip, uv, pt, uvOpp, ml };
    """)
    assert out["m0"]["sides"] == [-1, -1]
    assert out["m0"]["dist"] == pytest.approx([12.0, 8.0])
    assert out["mFlip"]["dist"] == pytest.approx([43.0, 8.0])
    assert out["uv"] == pytest.approx([10.0, 15.0])
    assert out["pt"] == pytest.approx([-15.0, 0.0, 5.0])
    assert out["uvOpp"] == pytest.approx([45.0, 15.0])
    assert out["ml"]["span"][0] == pytest.approx([0.0, 10.0])
    assert out["ml"]["span"][1] == pytest.approx([0.0, 40.0])
    assert out["ml"]["dist"] == pytest.approx([4.0, 15.0])


def test_js_snapping_hits_centre_midpoints_holes_grid_and_shift_free():
    out = _run_js("""
      const frame = {
        origin: [0, 0, 0], u: [1, 0, 0], v: [0, 1, 0], normal: [0, 0, 1],
        size: [60, 30], outline: [[0, 0], [60, 0], [60, 30], [0, 30]],
        center: [30, 15],
        snaps: [
          { kind: "center", point: [30, 15] },
          { kind: "midpoint", point: [30, 0] },
          { kind: "midpoint", point: [0, 15] },
          { kind: "hole", point: [10, 15], diameter: 6 },
        ],
      };
      return {
        toCenter: F.snapPoint(frame, [30.6, 14.5]),
        toMid: F.snapPoint(frame, [29.7, 0.4]),
        toHole: F.snapPoint(frame, [10.4, 15.5]),
        alignHoleV: F.snapPoint(frame, [22.3, 15.4]),
        toGrid: F.snapPoint(frame, [17.4, 8.6]),
        free: F.snapPoint(frame, [17.4, 8.6], { free: true }),
        clamped: F.snapPoint(frame, [70, 8.6], { free: true }),
      };
    """)
    assert out["toCenter"]["uv"] == pytest.approx([30.0, 15.0]) and out["toCenter"]["snapped"]["kind"] == "center"
    assert out["toMid"]["uv"] == pytest.approx([30.0, 0.0]) and out["toMid"]["snapped"]["kind"] == "midpoint"
    assert out["toHole"]["uv"] == pytest.approx([10.0, 15.0]) and out["toHole"]["snapped"]["kind"] == "hole"
    assert out["alignHoleV"]["uv"] == pytest.approx([22.0, 15.0]) and len(out["alignHoleV"]["guides"]) == 1
    assert out["toGrid"]["uv"] == pytest.approx([17.0, 9.0]) and out["toGrid"]["snapped"]["kind"] == "grid"
    assert out["free"]["uv"] == pytest.approx([17.4, 8.6]) and out["free"]["snapped"] is None
    assert out["clamped"]["uv"] == pytest.approx([60.0, 8.6])
