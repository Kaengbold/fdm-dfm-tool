"""T-684: 2D engine-sliced layer view for strength gaps, closed magnet pocket, and counterbore bridge."""

import struct
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api, handedits, handshapes, layerview
from fdmcore.mesh import Mesh
from fdmcore.profile import Profile
from fdmcore.regions import find_regions

ROOT = Path(__file__).resolve().parents[2]
L_BRACKET = ROOT / "web" / "samples" / "l_bracket.stl"


def _box(sx: float = 40.0, sy: float = 40.0, sz: float = 10.0) -> Mesh:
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


def _mesh_to_stl(m: Mesh) -> bytes:
    tris = m.triangles.astype("<f4")
    out = bytearray(84 + len(tris) * 50)
    struct.pack_into("<I", out, 80, len(tris))
    off = 84
    for tri in tris:
        struct.pack_into("<12fH", out, off, 0.0, 0.0, 0.0, *tri.reshape(-1), 0)
        off += 50
    return bytes(out)


def _counterbore_mesh() -> Mesh:
    """Block 30x30x12 mm with a downward-opening Ø8 mm × 4 mm counterbore + Ø4 mm through hole."""
    import manifold3d as m3d

    blk = m3d.Manifold.cube([30.0, 30.0, 12.0], center=True).translate([0.0, 0.0, 6.0])
    wide = m3d.Manifold.cylinder(4.2, 4.0, 4.0, 48).translate([0.0, 0.0, -0.2])
    narrow = m3d.Manifold.cylinder(14.0, 2.0, 2.0, 48).translate([0.0, 0.0, -1.0])
    res = (blk - wide - narrow).to_mesh()
    v = np.asarray(res.vert_properties, float)[:, :3]
    f = np.asarray(res.tri_verts, np.int32)
    return Mesh(v[f])


def test_layer_view_closed_magnet_matches_engine_pause_layer():
    m = _box(40.0, 40.0, 6.0)
    up = [0.0, 0.0, 1.0]
    edit = handshapes.magnet_edit(m, [0.0, 0.0, 6.0], up, diameter=6.0, height=2.0, kind="closed", layer_height=0.2)
    tris = np.frombuffer(edit["mesh"], dtype="<f4").reshape(-1, 3, 3)

    lv = layerview.layer_preview(
        m, up, "magnet", tris, op=edit["op"],
        layer_height=0.2, line_width=0.42, wall_loops=3,
        pieces=edit["pieces"],
        meta={"pause_layer": edit["pause_layer"], "pause_z_mm": edit["pause_z_mm"], "top_z_mm": edit["top_z_mm"]},
    )
    assert lv["pause_layer"] == edit["pause_layer"]
    assert lv["pause_z_mm"] == pytest.approx(edit["pause_z_mm"], abs=0.02)
    layers = lv["layers"]
    assert 3 <= len(layers) <= 5
    pause_entry = layers[lv["default_index"]]
    assert pause_entry["pause"] is True
    assert pause_entry["layer"] == edit["pause_layer"]
    # On the pause layer, roof closes over the pocket (no cavity hole in solid, magnet silhouette shown as ghost).
    assert pause_entry["solid"] and not pause_entry["solid"][0]["holes"]
    assert pause_entry.get("ghost")
    # The layer right before the pause has the open circular pocket cut out of solid.
    open_layer = layers[lv["default_index"] - 1]
    assert open_layer["layer"] == edit["pause_layer"] - 1
    assert open_layer["pause"] is False
    assert open_layer["edit"] and open_layer["solid"] and open_layer["solid"][0]["holes"]


def test_layer_view_strength_gaps_wraps_walls_around_void():
    m = _box(40.0, 40.0, 10.0)
    up = [0.0, 0.0, 1.0]
    edit = handedits.gap_pins(m, up, [[0.0, 0.0, 10.0]], size=0.6)
    tris = np.frombuffer(edit["mesh"], dtype="<f4").reshape(-1, 3, 3)

    lv = layerview.layer_preview(
        m, up, "gaps", tris, op=edit["op"],
        layer_height=0.2, line_width=0.42, wall_loops=3,
        pieces=edit["pieces"],
    )
    layers = lv["layers"]
    assert len(layers) == 5
    below, mid, above = layers[0], layers[lv["default_index"]], layers[-1]
    assert below["role"] == "gap_below" and not below["edit"]
    assert mid["role"] == "gap_mid" and mid["edit"]
    assert mid["solid"] and mid["solid"][0]["holes"]
    # Real inset perimeter loops wrap tightly around the gap void on the mid layer.
    assert len(mid["walls"]) >= 3
    assert above["role"] == "gap_above" and not above["edit"]


def test_layer_view_counterbore_bridge_shows_two_crossing_steps():
    pytest.importorskip("manifold3d")
    m = _counterbore_mesh()
    up = [0.0, 0.0, 1.0]
    regs = find_regions(m)
    from fdmcore.features import detect_features

    feats = detect_features(m, regs)
    edit = handshapes.bridge_edit(m, [4.0, 0.0, 2.0], up, kind="steps", layer_height=0.2, features=feats)
    tris = np.frombuffer(edit["mesh"], dtype="<f4").reshape(-1, 3, 3)

    lv = layerview.layer_preview(
        m, up, "bridge", tris, op=edit["op"],
        layer_height=0.2, line_width=0.42, wall_loops=3,
        pieces=edit["pieces"], meta={"kind": "steps"},
    )
    roles = [L["role"] for L in lv["layers"]]
    assert roles == ["bridge_wide", "bridge_step1", "bridge_step2", "bridge_hole", "bridge_above"]
    step1 = lv["layers"][1]
    step2 = lv["layers"][2]
    assert step1["edit"] and step2["edit"]
    # Step 1 and step 2 bridge in perpendicular directions, so their edit bounding boxes differ.
    p1 = np.array([pt for poly in step1["edit"] for pt in poly["ext"]])
    p2 = np.array([pt for poly in step2["edit"] for pt in poly["ext"]])
    assert not np.allclose(np.ptp(p1, axis=0), np.ptp(p2, axis=0), atol=0.3) or len(step1["edit"]) != len(step2["edit"])


def test_api_hand_layer_view_roundtrip_on_l_bracket():
    api.load(L_BRACKET.read_bytes(), "l_bracket.stl")
    prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}
    edit = api.hand_magnet([22.0, -7.0, 5.0], [0, 0, 1], diameter=6.0, height=2.0, kind="closed", profile=prof)
    res = api.dispatch(
        "hand_layer_view",
        '{"up":[0,0,1],"kind":"magnet","op":"cut","pieces":'
        + str(edit["pieces"])
        + ',"profile":{"printer":"bambu_p1s","material":"pla","nozzle":"0.4"},'
        + f'"meta":{{"pause_layer":{edit["pause_layer"]},"pause_z_mm":{edit["pause_z_mm"]},"top_z_mm":{edit["top_z_mm"]}}}}}',
        data=edit["mesh"],
    )
    assert res["pause_layer"] == edit["pause_layer"] == 23
    assert any(L["pause"] and L["layer"] == 23 for L in res["layers"])
