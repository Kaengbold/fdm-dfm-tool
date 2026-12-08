"""Tests for T-687 (checks, booleans, recommendations and 3MF export aware of designed supports)
and designed-support hand tools (T-688..T-692)."""

from __future__ import annotations

import io
import zipfile

import numpy as np
import pytest
from shapely.geometry import box

from fdmcore import api
from fdmcore.additions import extrude
from fdmcore.booleans import apply_edits, inspect_mesh
from fdmcore.checks import run_checks
from fdmcore.features import _edit
from fdmcore.mesh import Mesh, to_binary_stl
from fdmcore.profile import Profile


def _box_tris(x0: float, y0: float, x1: float, y1: float, z0: float, z1: float) -> np.ndarray:
    return extrude(box(x0, y0, x1, y1), z0, z1)


def _overhang_shelf_mesh() -> Mesh:
    """An L-shaped shelf with a flat unsupported overhang at z = 12..16 mm over x = 10..30 mm."""
    stem = _box_tris(0.0, 0.0, 10.0, 20.0, 0.0, 16.0)
    shelf = _box_tris(10.0, 0.0, 30.0, 20.0, 12.0, 16.0)
    # Union via manifold so the test part is one clean watertight solid.
    base = Mesh(stem)
    add = _edit("shelf", "design_change", "Shelf", "", [shelf], op="add")
    add["placed_by_user"] = True
    return apply_edits(base, [add])


def _two_overhang_t_mesh() -> Mesh:
    """A T-shaped part with two opposite overhangs (left x = -20..0 and right x = 10..30 at z = 12..16)."""
    stem = _box_tris(0.0, 0.0, 10.0, 20.0, 0.0, 16.0)
    top = _box_tris(-20.0, 0.0, 30.0, 20.0, 12.0, 16.0)
    add = _edit("top", "design_change", "Top", "", [top], op="add")
    add["placed_by_user"] = True
    return apply_edits(Mesh(stem), [add])


def test_edit_role_designed_support_metadata():
    wall = _box_tris(12.0, 2.0, 13.0, 18.0, 0.0, 11.8)
    e = _edit("ds-1", "support_marks", "Test support", "desc", [wall], op="add",
              role="designed_support", support_meta={"kind": "support_walls", "xy_pad_mm": 0.8})
    assert e["role"] == "designed_support"
    assert e["support"]["role"] == "designed_support"
    assert e["support"]["kind"] == "support_walls"
    assert e["support"]["xy_pad_mm"] == 0.8
    assert np.allclose(e["support"]["bbox"], [[12.0, 2.0, 0.0], [13.0, 18.0, 11.8]], atol=1e-3)
    assert len(e["support"]["boxes"]) == 1


@pytest.mark.parametrize("z_gap", [0.20, 0.40])
def test_designed_support_clears_overhang_and_skips_deliberate_gaps_and_thin_walls(z_gap: float):
    """A thin separate support wall 1 or 2 layers below an overhang counts as supported,
    keeps its separate body through booleans, and suppresses deliberate thin-wall / gap findings."""
    profile = Profile.from_dict({"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    shelf = _overhang_shelf_mesh()

    # Without designed support, the shelf overhang is flagged.
    api.load(to_binary_stl(shelf), name="shelf.stl")
    before = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert any(f["rule"] == "support_marks" for f in before["findings"])
    assert before["stats"]["needs_support"] is True

    # Build a separate designed support comb under the shelf: thin 0.5 mm walls (would normally trigger
    # fine_detail_rough / single_line_wall / first_layer_detail), 0.2 mm XY gap next to the stem (gap_fuses),
    # and a 1- or 2-layer Z gap at the top (flat_gap_fuses).
    top_z = 12.0 - z_gap
    pieces = [
        _box_tris(10.2, 0.5, 10.7, 19.5, 0.0, top_z),
        _box_tris(19.5, 0.5, 20.0, 19.5, 0.0, top_z),
        _box_tris(29.0, 0.5, 29.5, 19.5, 0.0, top_z),
        _box_tris(10.2, 0.5, 29.5, 19.5, 0.0, 0.4),
    ]
    sup_edit = _edit("ds-test", "support_marks", "Test breakaway walls", "", pieces, op="add",
                     role="designed_support", support_meta={"kind": "support_walls"})
    # Overall bbox covers the whole comb under x=10.2..29.5 so the bridged strips between walls are supported.
    sup_edit["support"]["boxes"] = [sup_edit["support"]["bbox"]]

    refused: list[dict] = []
    combined = apply_edits(shelf, [sup_edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 2  # separate support body survived _drop_loose

    # Re-load keeping multi-shell together and pass designed_supports metadata.
    api.load(to_binary_stl(combined), name="shelf_ds.stl", keep_together=True, designed_supports=[sup_edit["support"]])
    after = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    rules_after = {f["rule"] for f in after["findings"]}
    assert "support_marks" not in rules_after
    assert "flat_gap_fuses" not in rules_after
    assert "gap_fuses" not in rules_after
    assert "too_thin_to_print" not in rules_after
    assert "fine_detail_rough" not in rules_after
    assert "single_line_wall" not in rules_after
    assert "first_layer_detail" not in rules_after
    assert after["stats"]["needs_support"] is False
    assert after["stats"]["designed_supports"] == 1

    # Slicer settings recommend supports OFF (citing designed supports) and Arachne walls.
    by_key = {s["key"]: s for s in after["settings"]}
    assert by_key["enable_support"]["value"] == "0"
    assert "designed support" in by_key["enable_support"]["reason"].lower()
    assert by_key["wall_generator"]["value"] == "arachne"


def test_designed_support_three_layers_below_does_not_support_overhang():
    """A support stopping 3 layers (0.60 mm) short is too far to support the overhang above."""
    shelf = _overhang_shelf_mesh()
    sup = _box_tris(10.5, 0.5, 29.5, 19.5, 0.0, 11.4)  # 0.60 mm = 3 layers below z = 12
    e = _edit("ds-far", "support_marks", "Too low", "", [sup], op="add", role="designed_support")
    combined = apply_edits(shelf, [e])
    api.load(to_binary_stl(combined), name="shelf_far.stl", keep_together=True, designed_supports=[e["support"]])
    res = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert any(f["rule"] == "support_marks" for f in res["findings"])


def test_unrelated_thin_wall_still_flagged_with_designed_support():
    """Skipping thin-wall findings inside a designed support must not hide real thin walls elsewhere."""
    shelf = _overhang_shelf_mesh()
    # Add a real 0.45 mm thin wall sticking out on the OTHER side of the stem (x = -5..-4.55).
    real_thin = _edit("real-thin", "design_change", "Thin tab", "",
                      [_box_tris(-5.0, 5.0, 0.2, 5.45, 0.0, 10.0)], op="add")
    real_thin["placed_by_user"] = True
    part = apply_edits(shelf, [real_thin])

    sup = _box_tris(10.5, 0.5, 29.5, 19.5, 0.0, 11.8)
    ds = _edit("ds-1", "support_marks", "Support", "", [sup], op="add", role="designed_support")
    combined = apply_edits(part, [ds])

    api.load(to_binary_stl(combined), name="shelf_thin.stl", keep_together=True, designed_supports=[ds["support"]])
    res = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    rules = {f["rule"] for f in res["findings"]}
    assert "support_marks" not in rules
    assert rules & {"fine_detail_rough", "single_line_wall", "too_thin_to_print"}


def test_export_3mf_designed_supports_settings_and_blocker():
    """3MF export sets Arachne + supports off when all overhangs are covered, and adds support-blocker
    volumes over designed supports when another overhang still needs slicer supports."""
    # Case 1: single overhang fully supported by designed support -> enable_support=0, wall_generator=arachne.
    shelf = _overhang_shelf_mesh()
    sup = _box_tris(10.5, 0.5, 29.5, 19.5, 0.0, 11.8)
    ds = _edit("ds-1", "support_marks", "Support", "", [sup], op="add", role="designed_support")
    combined = apply_edits(shelf, [ds])
    api.load(to_binary_stl(combined), name="shelf_ds.stl", keep_together=True, designed_supports=[ds["support"]])

    data = api.export([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        cfg = zf.read("Metadata/model_settings.config").decode()
        assert 'key="enable_support" value="0"' in cfg
        assert 'key="wall_generator" value="arachne"' in cfg
        assert "support_blocker" not in cfg

    # Case 2: T-shape with two overhangs, designed support only under the right wing -> slicer supports still on
    # for the left wing, AND a support_blocker volume covers the right wing's designed support.
    t_part = _two_overhang_t_mesh()
    combined_t = apply_edits(t_part, [ds])
    api.load(to_binary_stl(combined_t), name="t_ds.stl", keep_together=True, designed_supports=[ds["support"]])
    check_t = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert check_t["stats"]["needs_support"] is True
    data_t = api.export([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    with zipfile.ZipFile(io.BytesIO(data_t)) as zf:
        cfg_t = zf.read("Metadata/model_settings.config").decode()
        assert 'key="enable_support" value="1"' in cfg_t
        assert 'key="wall_generator" value="arachne"' in cfg_t
        assert "support_blocker" in cfg_t


def test_session_state_persists_designed_supports():
    shelf = _overhang_shelf_mesh()
    sup = _box_tris(10.5, 0.5, 29.5, 19.5, 0.0, 11.8)
    ds = _edit("ds-1", "support_marks", "Support", "", [sup], op="add", role="designed_support")
    api.load(to_binary_stl(shelf), name="shelf.stl", designed_supports=[ds["support"]])
    saved = api.session_state()
    assert len(saved["designed_supports"]) == 1
    api.load(to_binary_stl(shelf), name="shelf.stl")
    assert api.session_state()["designed_supports"] == []
    api.restore_state(saved)
    assert len(api.session_state()["designed_supports"]) == 1


# ---------------------------------------------------------------- T-688 breakaway side brace


def test_side_brace_drops_tipping_on_hook(tmp_path):
    """Adding a breakaway side brace to hook.stl widens its bed footprint, drops tipping_risk,
    stays a single closed solid, and adds no false gap or thin-wall findings."""
    from pathlib import Path
    from fdmcore import mcp_server

    hook = Path(__file__).resolve().parents[2] / "web" / "samples" / "hook.stl"
    api.load(hook.read_bytes(), name="hook.stl")
    before = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert any(f["rule"] == "tipping_risk" for f in before["findings"])

    edit = api.hand_side_brace([0.0, -2.0, 25.0], [0, 0, 1], profile={"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert edit["role"] == "designed_support"
    assert edit["support"]["kind"] == "side_brace"
    assert edit["intent"]["shapes"] and all(s["kind"] == "prism" for s in edit["intent"]["shapes"])
    assert edit["tines"] >= 5 and edit["reach_mm"] >= 15.0

    refused: list[dict] = []
    combined = apply_edits(api._require().mesh, [edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 1  # tines fuse fin and hook into 1 clean solid

    api.load(to_binary_stl(combined), name="hook_braced.stl", keep_together=True, designed_supports=[edit["support"]])
    after = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    rules_after = {f["rule"] for f in after["findings"]}
    assert "tipping_risk" not in rules_after
    assert "gap_fuses" not in rules_after
    assert "fine_detail_rough" not in rules_after
    assert "single_line_wall" not in rules_after
    assert "first_layer_detail" not in rules_after

    # Also verify via MCP tool add_side_brace.
    api.load(hook.read_bytes(), name="hook.stl")
    out_path = str(tmp_path / "hook_mcp_braced.stl")
    mcp_res = mcp_server.add_side_brace([0.0, -2.0, 25.0], out_path, [0, 0, 1])
    assert mcp_res["tines"] >= 5 and mcp_res["sides"] == 1
    recheck = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert not any(f["rule"] == "tipping_risk" for f in recheck["findings"])


def test_side_brace_gap_tines_both_sides_and_refusals():
    """Verify clean XY air gap between tines, connection at tine height, both_sides, top_only, obstacle clipping and refusals."""
    from fdmcore.slicer import parts, section

    # Tall thin upright wall: 4 x 20 x 40 mm.
    wall = Mesh(_box_tris(-2.0, -10.0, 2.0, 10.0, 0.0, 40.0))
    api.load(to_binary_stl(wall), name="wall.stl")
    edit = api.hand_side_brace([2.0, 0.0, 20.0], [0, 0, 1], xy_gap=0.25, tine_spacing=6.0)
    combined = apply_edits(wall, [edit])
    assert inspect_mesh(combined)["pieces"] == 1

    # Between tines (e.g. z = 10.0 or 12.0 where no tine sits), the wall and fin are 2 separate polygons with ~0.25 mm air gap.
    gap_slice = None
    for z_try in np.linspace(4.0, 34.0, 61):
        ps = parts(section(combined.triangles, float(z_try)), min_area=0.5)
        if len(ps) == 2:
            gap_slice = ps
            break
    assert gap_slice is not None, "Expected a clean air gap between tines"
    assert abs(gap_slice[0].distance(gap_slice[1]) - 0.25) < 0.05

    # Both sides on thin wall adds 2 fins; top_only adds 1 tine.
    both = api.hand_side_brace([2.0, 0.0, 20.0], [0, 0, 1], both_sides=True, top_only=True)
    assert both["sides"] == 2 and both["tines"] == 2
    assert inspect_mesh(apply_edits(wall, [both]))["pieces"] == 1

    # TPU warning.
    tpu = api.hand_side_brace([2.0, 0.0, 20.0], [0, 0, 1], profile={"printer": "bambu_p1s", "material": "tpu_95a", "nozzle": "0.4"})
    assert any("flush cutters" in w.lower() for w in tpu["warnings"])

    # Flat top face refused.
    with pytest.raises(ValueError, match="side wall"):
        api.hand_side_brace([0.0, 0.0, 40.0], [0, 0, 1])

    # Obstacle wall (U-channel with a second wall at x = 10..14) clips reach.
    obs = _edit("obs", "design_change", "Obstacle", "",
                [_box_tris(-2.0, -10.0, 14.0, 10.0, 0.0, 2.0), _box_tris(10.0, -10.0, 14.0, 10.0, 0.0, 40.0)], op="add")
    obs["placed_by_user"] = True
    two_walls = apply_edits(wall, [obs])
    api.load(to_binary_stl(two_walls), name="two_walls.stl", keep_together=True)
    clipped = api.hand_side_brace([2.0, 0.0, 20.0], [0, 0, 1], reach=20.0)
    assert clipped["reach_mm"] <= 8.0 and any("trimmed" in w.lower() for w in clipped["warnings"])


def test_side_brace_exact_in_step(tmp_path):
    """Side brace edit on hook.step applies with exact faces and stays 1 valid solid in OpenCascade."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("needs node and replicad-opencascadejs")
    api.load((root / "web" / "samples" / "hook.stl").read_bytes(), name="hook.stl")
    edit = api.hand_side_brace([0.0, -2.0, 25.0], [0, 0, 1])
    plain = {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in edit.items() if not k.startswith("_")}
    epath = tmp_path / "brace.json"
    epath.write_text(json.dumps([plain]))
    proc = subprocess.run([node, str(root / "tools" / "check_brep_edits.mjs"),
                           str(root / "web" / "samples" / "hook.step"), str(epath)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    r = out["edits"][edit["id"]]["exact"]
    assert r["valid"] and r["solids"] == 1 and [n["how"] for n in r["notes"]] == ["exact"]
    assert out["written"]["valid"] and out["written"]["solids"] == 1


# ---------------------------------------------------------------- T-689 breakaway support walls


def test_support_walls_supports_mushroom_overhang(tmp_path):
    """Breakaway support walls under mushroom.stl's cap leave an exact 1-layer gap (wider for PETG),
    stay a separate valid body, and clear support_marks on re-check."""
    from pathlib import Path
    from fdmcore import mcp_server

    mush = Path(__file__).resolve().parents[2] / "web" / "samples" / "mushroom.stl"
    api.load(mush.read_bytes(), name="mushroom.stl")
    before = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert any(f["rule"] == "support_marks" for f in before["findings"])

    edit = api.hand_support_walls([12.0, 12.0, 20.0], [0, 0, 1],
                                  profile={"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert edit["role"] == "designed_support"
    assert edit["support"]["kind"] == "support_walls"
    assert edit["z_gap_mm"] == pytest.approx(0.20, abs=1e-3)
    assert edit["wall_count"] >= 4 and edit["connect_base"] is True
    assert all(s["kind"] == "prism" for s in edit["intent"]["shapes"])
    # Top of every generated piece is exactly z_gap below ceiling (20.0 mm).
    tris = np.frombuffer(edit["mesh"], "<f4").reshape(-1, 3, 3)
    assert float(tris[..., 2].max()) == pytest.approx(20.0 - 0.20, abs=1e-3)

    refused: list[dict] = []
    combined = apply_edits(api._require().mesh, [edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 2  # mushroom + separate support comb

    api.load(to_binary_stl(combined), name="mush_sup.stl", keep_together=True, designed_supports=[edit["support"]])
    after = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    rules = {f["rule"] for f in after["findings"]}
    assert "support_marks" not in rules
    assert "flat_gap_fuses" not in rules
    assert "gap_fuses" not in rules
    assert "fine_detail_rough" not in rules
    assert "single_line_wall" not in rules
    assert after["stats"]["needs_support"] is False
    by_key = {s["key"]: s for s in after["settings"]}
    assert by_key["enable_support"]["value"] == "0"
    assert by_key["wall_generator"]["value"] == "arachne"

    # PETG gets a wider snapped gap (2 layers = 0.40 mm at 0.20 mm layers) and still resolves the overhang.
    api.load(mush.read_bytes(), name="mushroom.stl")
    petg_edit = api.hand_support_walls([12.0, 12.0, 20.0], [0, 0, 1],
                                       profile={"printer": "bambu_p1s", "material": "petg", "nozzle": "0.4"})
    assert petg_edit["z_gap_mm"] > edit["z_gap_mm"]
    assert petg_edit["z_gap_mm"] == pytest.approx(0.40, abs=1e-3)
    comb_petg = apply_edits(api._require().mesh, [petg_edit])
    api.load(to_binary_stl(comb_petg), name="mush_petg.stl", keep_together=True, designed_supports=[petg_edit["support"]])
    after_petg = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "petg", "nozzle": "0.4"})
    assert not any(f["rule"] == "support_marks" for f in after_petg["findings"])

    # MCP add_support_walls works end-to-end.
    api.load(mush.read_bytes(), name="mushroom.stl")
    out_path = str(tmp_path / "mush_mcp.stl")
    res = mcp_server.add_support_walls([12.0, 12.0, 20.0], out_path, [0, 0, 1])
    assert res["wall_count"] >= 4
    assert not any(f["rule"] == "support_marks" for f in api.check([0, 0, 1])["findings"])


def test_support_walls_lower_shelf_and_closed_cavity_refusal():
    """Walls landing on a lower part shelf also get a bottom z_gap; closed cavities are refused."""
    # C-shaped bracket: base z=0..4, spine x=0..6 z=0..18, upper shelf z=14..18 x=0..26.
    c_mesh = apply_edits(
        Mesh(_box_tris(0.0, 0.0, 26.0, 20.0, 0.0, 4.0)),
        [dict(_edit("c", "design_change", "C", "",
                    [_box_tris(0.0, 0.0, 6.0, 20.0, 0.0, 18.0), _box_tris(0.0, 0.0, 26.0, 20.0, 14.0, 18.0)], op="add"),
              placed_by_user=True)],
    )
    api.load(to_binary_stl(c_mesh), name="c_bracket.stl")
    edit = api.hand_support_walls([16.0, 10.0, 14.0], [0, 0, 1])
    tris = np.frombuffer(edit["mesh"], "<f4").reshape(-1, 3, 3)
    assert float(tris[..., 2].min()) == pytest.approx(4.0 + 0.20, abs=1e-3)
    assert float(tris[..., 2].max()) == pytest.approx(14.0 - 0.20, abs=1e-3)
    assert any("lower face" in w.lower() for w in edit["warnings"])

    # Closed hollow box: roof at z=16 above an enclosed cavity z=4..16 must be refused.
    outer = Mesh(_box_tris(0.0, 0.0, 30.0, 30.0, 0.0, 20.0))
    cav = dict(_edit("cav", "design_change", "Cav", "", [_box_tris(4.0, 4.0, 26.0, 26.0, 4.0, 16.0)], op="cut"),
               placed_by_user=True)
    hollow = apply_edits(outer, [cav])
    api.load(to_binary_stl(hollow), name="hollow.stl")
    with pytest.raises(ValueError, match="closed cavity"):
        api.hand_support_walls([15.0, 15.0, 16.0], [0, 0, 1])


def test_support_walls_exact_in_step(tmp_path):
    """Support walls on mushroom.step produce 2 valid exact solids in OpenCascade STEP write-back."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("needs node and replicad-opencascadejs")
    api.load((root / "web" / "samples" / "mushroom.stl").read_bytes(), name="mushroom.stl")
    edit = api.hand_support_walls([12.0, 12.0, 20.0], [0, 0, 1])
    plain = {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in edit.items() if not k.startswith("_")}
    epath = tmp_path / "walls.json"
    epath.write_text(json.dumps([plain]))
    proc = subprocess.run([node, str(root / "tools" / "check_brep_edits.mjs"),
                           str(root / "web" / "samples" / "mushroom.step"), str(epath)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    r = out["edits"][edit["id"]]["exact"]
    assert r["valid"] and r["solids"] == 2 and [n["how"] for n in r["notes"]] == ["exact"]
    assert out["written"]["valid"] and out["written"]["solids"] == 2


# ---------------------------------------------------------------- T-690 snap-off bed anchor


def test_bed_anchor_grows_bed_contact_on_round_base(tmp_path):
    """Snap-off bed anchor works on round dumbbell.stl (where mouse ears refuse), grows bed contact,
    clears small_bed_contact on a tiny round cylinder, and stays 1 exact solid."""
    from pathlib import Path
    from shapely.geometry import Point
    from fdmcore import mcp_server
    from fdmcore.slicer import section

    dumb = Path(__file__).resolve().parents[2] / "web" / "samples" / "dumbbell.stl"
    api.load(dumb.read_bytes(), name="dumbbell.stl")
    area_before = section(api._require().mesh.triangles, 0.1).area
    edit = api.hand_bed_anchor([15.0, 0.0, 0.5], [0, 0, 1],
                               profile={"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"})
    assert edit["role"] == "designed_support"
    assert edit["support"]["kind"] == "bed_anchor"
    assert edit["tab_height_mm"] == pytest.approx(0.20, abs=1e-3)
    assert edit["pad_height_mm"] == pytest.approx(0.40, abs=1e-3)
    assert [s["kind"] for s in edit["intent"]["shapes"]] == ["ring", "prism"]

    refused: list[dict] = []
    combined = apply_edits(api._require().mesh, [edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 1
    area_after = section(combined.triangles, 0.1).area
    assert area_after - area_before > 140.0  # Ø14 mm pad ≈ 154 mm² + tab

    # Round cylinder Ø8 x 30 mm: mouse ears refuse ("round"), small_bed_contact & tipping_risk fire -> 3 anchors clear both.
    cyl = Mesh(extrude(Point(0.0, 0.0).buffer(4.0, 32), 0.0, 30.0))
    api.load(to_binary_stl(cyl), name="tiny_cyl.stl")
    with pytest.raises(ValueError, match="round"):
        api.hand_ears([4.0, 0.0, 0.5], [0, 0, 1])
    before_cyl = api.check([0, 0, 1])
    assert any(f["rule"] == "small_bed_contact" for f in before_cyl["findings"])
    around_edit = api.hand_bed_anchor([4.0, 0.0, 0.5], [0, 0, 1], around=True, count=3)
    assert around_edit["count"] == 3
    comb_cyl = apply_edits(cyl, [around_edit])
    assert inspect_mesh(comb_cyl)["pieces"] == 1
    api.load(to_binary_stl(comb_cyl), name="tiny_cyl_anc.stl", keep_together=True,
             designed_supports=[around_edit["support"]])
    after_cyl = api.check([0, 0, 1])
    rules_cyl = {f["rule"] for f in after_cyl["findings"]}
    assert "small_bed_contact" not in rules_cyl
    assert "tipping_risk" not in rules_cyl
    assert "first_layer_detail" not in rules_cyl

    # TPU warning and MCP add_bed_anchor.
    api.load(to_binary_stl(cyl), name="tiny_cyl.stl")
    tpu = api.hand_bed_anchor([4.0, 0.0, 0.5], [0, 0, 1],
                              profile={"printer": "bambu_p1s", "material": "tpu_95a", "nozzle": "0.4"})
    assert any("flush cutters" in w.lower() for w in tpu["warnings"])

    api.load(dumb.read_bytes(), name="dumbbell.stl")
    mcp_res = mcp_server.add_bed_anchor([15.0, 0.0, 0.5], str(tmp_path / "dumb_anc.stl"), [0, 0, 1])
    assert mcp_res["count"] == 1 and mcp_res["tab_height_mm"] == pytest.approx(0.20, abs=1e-3)


def test_bed_anchor_exact_in_step(tmp_path):
    """Bed anchor on round dumbbell.step applies with exact ring + prism faces and stays 1 valid solid."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("needs node and replicad-opencascadejs")
    api.load((root / "web" / "samples" / "dumbbell.stl").read_bytes(), name="dumbbell.stl")
    edit = api.hand_bed_anchor([15.0, 0.0, 0.5], [0, 0, 1])
    plain = {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in edit.items() if not k.startswith("_")}
    epath = tmp_path / "anchor.json"
    epath.write_text(json.dumps([plain]))
    proc = subprocess.run([node, str(root / "tools" / "check_brep_edits.mjs"),
                           str(root / "web" / "samples" / "dumbbell.step"), str(epath)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    r = out["edits"][edit["id"]]["exact"]
    assert r["valid"] and r["solids"] == 1 and [n["how"] for n in r["notes"]] == ["exact"]
    assert out["written"]["valid"] and out["written"]["solids"] == 1


# ---------------------------------------------------------------- T-691 support pillar


def _small_overhang_lug_mesh(z_shelf: float = 12.0, z_top: float = 16.0, lower_floor: float = 0.0) -> Mesh:
    """Stem (10x10) with a small 10x10 hanging lug at z_shelf..z_top (optionally over a lower floor)."""
    stem = _box_tris(0.0, 0.0, 10.0, 10.0, 0.0, z_top)
    parts_add = [_box_tris(10.0, 0.0, 20.0, 10.0, z_shelf, z_top)]
    if lower_floor > 0.0:
        parts_add.append(_box_tris(0.0, 0.0, 22.0, 10.0, 0.0, lower_floor))
    add = dict(_edit("lug", "design_change", "Lug", "", parts_add, op="add"), placed_by_user=True)
    return apply_edits(Mesh(stem), [add])


def test_support_pillar_clears_small_overhang_and_part_to_part(tmp_path):
    """Support pillar under a small overhang clears support_marks with 2 valid solids, adds a bottom
    z_gap when landing on a lower shelf, warns on high aspect ratio / TPU, and refuses closed cavities."""
    from fdmcore import mcp_server

    lug = _small_overhang_lug_mesh(12.0, 16.0)
    api.load(to_binary_stl(lug), name="lug.stl")
    before = api.check([0, 0, 1])
    assert any(f["rule"] == "support_marks" for f in before["findings"])

    edit = api.hand_support_pillar([15.0, 5.0, 12.0], [0, 0, 1])
    assert edit["role"] == "designed_support"
    assert edit["support"]["kind"] == "pillar"
    assert edit["on_bed"] is True and edit["z_gap_mm"] == pytest.approx(0.20, abs=1e-3)
    assert all(s["kind"] == "ring" for s in edit["intent"]["shapes"])
    tris = np.frombuffer(edit["mesh"], "<f4").reshape(-1, 3, 3)
    assert float(tris[..., 2].min()) == pytest.approx(0.0, abs=1e-3)
    assert float(tris[..., 2].max()) == pytest.approx(11.80, abs=1e-3)

    refused: list[dict] = []
    combined = apply_edits(lug, [edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 2

    api.load(to_binary_stl(combined), name="lug_pil.stl", keep_together=True, designed_supports=[edit["support"]])
    after = api.check([0, 0, 1])
    rules = {f["rule"] for f in after["findings"]}
    assert "support_marks" not in rules
    assert "flat_gap_fuses" not in rules
    assert "tall_thin_feature" not in rules
    assert "weak_upright_pin" not in rules
    assert after["stats"]["needs_support"] is False

    # Part-to-part pillar landing on a lower shelf at z = 4.0 gets bottom z_gap = 4.20 too.
    stepped = _small_overhang_lug_mesh(14.0, 18.0, lower_floor=4.0)
    api.load(to_binary_stl(stepped), name="stepped.stl")
    p2p = api.hand_support_pillar([15.0, 5.0, 14.0], [0, 0, 1])
    assert p2p["on_bed"] is False
    p2p_tris = np.frombuffer(p2p["mesh"], "<f4").reshape(-1, 3, 3)
    assert float(p2p_tris[..., 2].min()) == pytest.approx(4.20, abs=1e-3)
    assert float(p2p_tris[..., 2].max()) == pytest.approx(13.80, abs=1e-3)
    assert any("lower face" in w.lower() for w in p2p["warnings"])

    # High aspect ratio warning + upward face refusal + TPU warning.
    tall_lug = _small_overhang_lug_mesh(34.0, 38.0)
    api.load(to_binary_stl(tall_lug), name="tall_lug.stl")
    slender = api.hand_support_pillar([15.0, 5.0, 34.0], [0, 0, 1], diameter=2.5,
                                      profile={"printer": "bambu_p1s", "material": "tpu_95a", "nozzle": "0.4"})
    assert any("wobble" in w.lower() for w in slender["warnings"])
    assert any("flush cutters" in w.lower() for w in slender["warnings"])
    with pytest.raises(ValueError, match="downward"):
        api.hand_support_pillar([15.0, 5.0, 38.0], [0, 0, 1])

    # Closed cavity refused.
    outer = Mesh(_box_tris(0.0, 0.0, 30.0, 30.0, 0.0, 20.0))
    cav = dict(_edit("cav", "design_change", "Cav", "", [_box_tris(4.0, 4.0, 26.0, 26.0, 4.0, 16.0)], op="cut"),
               placed_by_user=True)
    api.load(to_binary_stl(apply_edits(outer, [cav])), name="hollow.stl")
    with pytest.raises(ValueError, match="closed cavity"):
        api.hand_support_pillar([15.0, 15.0, 16.0], [0, 0, 1])

    # MCP add_support_pillar clears support_marks on the small lug.
    api.load(to_binary_stl(lug), name="lug.stl")
    res = mcp_server.add_support_pillar([15.0, 5.0, 12.0], str(tmp_path / "lug_mcp.stl"), [0, 0, 1])
    assert res["on_bed"] is True and res["z_gap_mm"] == pytest.approx(0.20, abs=1e-3)
    assert not any(f["rule"] == "support_marks" for f in api.check([0, 0, 1])["findings"])


def test_support_pillar_exact_in_step(tmp_path):
    """Support pillar on hook.step produces 2 valid exact solids (stacked rings) in OpenCascade."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("needs node and replicad-opencascadejs")
    api.load((root / "web" / "samples" / "hook.stl").read_bytes(), name="hook.stl")
    edit = api.hand_support_pillar([0.0, 15.0, 5.5], [0, 0, 1])
    plain = {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in edit.items() if not k.startswith("_")}
    epath = tmp_path / "pillar.json"
    epath.write_text(json.dumps([plain]))
    proc = subprocess.run([node, str(root / "tools" / "check_brep_edits.mjs"),
                           str(root / "web" / "samples" / "hook.step"), str(epath)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    r = out["edits"][edit["id"]]["exact"]
    assert r["valid"] and r["solids"] == 2 and [n["how"] for n in r["notes"]] == ["exact"]
    assert out["written"]["valid"] and out["written"]["solids"] == 2


# ---------------------------------------------------------------- T-692 pull-out hole plug


def test_hole_plug_answers_sideways_hole_and_refusals(tmp_path):
    """Pull-out plug inside l_bracket.stl's Ø8 mm sideways hole keeps exact Z gap + protruding pull tab,
    answers sideways_hole_oval on re-check with no false overhangs/gaps, and refuses upright / small / deep blind holes."""
    from pathlib import Path
    from shapely.geometry import Point
    from fdmcore import mcp_server

    lb = Path(__file__).resolve().parents[2] / "web" / "samples" / "l_bracket.stl"
    api.load(lb.read_bytes(), name="l_bracket.stl")
    before = api.check([0, 0, 1])
    assert any(f["rule"] == "sideways_hole_oval" for f in before["findings"])

    edit = api.hand_hole_plug([-27.5, 4.0, 28.0], [0, 0, 1])
    assert edit["role"] == "designed_support"
    assert edit["support"]["kind"] == "hole_plug"
    assert edit["diameter_mm"] == pytest.approx(8.0, abs=0.2)
    assert edit["z_gap_mm"] == pytest.approx(0.20, abs=1e-3)
    assert edit["pull_tab_mm"] == pytest.approx(4.0, abs=1e-2)
    assert len(edit["intent"]["shapes"]) == 1 and edit["intent"]["shapes"][0]["kind"] == "prism"
    tris = np.frombuffer(edit["mesh"], "<f4").reshape(-1, 3, 3)
    assert float(tris[..., 2].max()) == pytest.approx(32.0 - 0.20, abs=0.05)
    assert float(tris[..., 2].min()) == pytest.approx(24.0 + 0.20, abs=0.05)
    # Pull tab extends 4 mm past the open mouth (either x = -34 or x = -21).
    assert float(tris[..., 0].min()) < -33.5 or float(tris[..., 0].max()) > -21.5

    refused: list[dict] = []
    combined = apply_edits(api._require().mesh, [edit], refused=refused)
    assert not refused
    info = inspect_mesh(combined)
    assert info["closed"] and info["pieces"] == 2

    api.load(to_binary_stl(combined), name="lb_plug.stl", keep_together=True, designed_supports=[edit["support"]])
    after = api.check([0, 0, 1])
    rules = {f["rule"] for f in after["findings"]}
    assert "sideways_hole_oval" not in rules
    assert "support_marks" not in rules
    assert "flat_gap_fuses" not in rules
    assert "fine_detail_rough" not in rules
    assert "single_line_wall" not in rules

    # Vertical hole on l_bracket refused.
    api.load(lb.read_bytes(), name="l_bracket.stl")
    with pytest.raises(ValueError, match="upright"):
        api.hand_hole_plug([10.0, 3.0, 2.5], [0, 0, 1])

    # Small sideways hole (Ø4 mm < 6 mm) refused.
    blk = Mesh(_box_tris(-10.0, -10.0, 10.0, 10.0, 0.0, 20.0))
    from fdmcore.features import _axis_prism
    small_cyl = _axis_prism({"center": np.array([0.0, 0.0, 10.0]), "axis": np.array([1.0, 0.0, 0.0])},
                            Point(0, 0).buffer(2.0, 16), -12.0, 12.0)
    with_small = apply_edits(blk, [dict(_edit("sh", "design_change", "Small", "", [small_cyl], op="cut"), placed_by_user=True)])
    api.load(to_binary_stl(with_small), name="small_hole.stl")
    with pytest.raises(ValueError, match="smaller than"):
        api.hand_hole_plug([0.0, 2.0, 10.0], [0, 0, 1])

    # Deep blind sideways hole (Ø8 mm, 40 mm deep > 4 × 8 mm) refused.
    long_blk = Mesh(_box_tris(0.0, -10.0, 50.0, 10.0, 0.0, 20.0))
    blind_cyl = _axis_prism({"center": np.array([20.0, 0.0, 10.0]), "axis": np.array([1.0, 0.0, 0.0])},
                            Point(0, 0).buffer(4.0, 20), -22.0, 20.0)  # opens at x=0, blind at x=40 (depth 40 mm)
    with_blind = apply_edits(long_blk, [dict(_edit("bh", "design_change", "Blind", "", [blind_cyl], op="cut"), placed_by_user=True)])
    api.load(to_binary_stl(with_blind), name="blind_hole.stl")
    with pytest.raises(ValueError, match="blind hole"):
        api.hand_hole_plug([10.0, 4.0, 10.0], [0, 0, 1])

    # MCP add_hole_plug on hole_block.stl (Ø12 mm sideways hole) answers sideways_hole_oval for that bore.
    hb = Path(__file__).resolve().parents[2] / "web" / "samples" / "hole_block.stl"
    api.load(hb.read_bytes(), name="hole_block.stl")
    res = mcp_server.add_hole_plug([10.0, 6.0, 15.0], str(tmp_path / "hb_plug.stl"), [0, 0, 1])
    assert res["diameter_mm"] == pytest.approx(12.0, abs=0.2) and res["pull_tab_mm"] == pytest.approx(4.0, abs=0.1)


def test_hole_plug_exact_in_step(tmp_path):
    """Pull-out hole plug on l_bracket.step produces 2 valid exact solids in OpenCascade."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    if not node or not (root / "tools" / "node_modules" / "replicad-opencascadejs").exists():
        pytest.skip("needs node and replicad-opencascadejs")
    api.load((root / "web" / "samples" / "l_bracket.stl").read_bytes(), name="l_bracket.stl")
    edit = api.hand_hole_plug([-27.5, 4.0, 28.0], [0, 0, 1])
    plain = {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in edit.items() if not k.startswith("_")}
    epath = tmp_path / "plug.json"
    epath.write_text(json.dumps([plain]))
    proc = subprocess.run([node, str(root / "tools" / "check_brep_edits.mjs"),
                           str(root / "tools" / "fixtures" / "l_bracket.step"), str(epath)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    r = out["edits"][edit["id"]]["exact"]
    assert r["valid"] and r["solids"] == 2 and [n["how"] for n in r["notes"]] == ["exact"]
    assert out["written"]["valid"] and out["written"]["solids"] == 2





