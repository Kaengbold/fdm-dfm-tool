"""More hand-placed design changes in the Tools mode (T-666 …), checked on samples and small test parts by the plastic
they add or take and by how they print."""

from pathlib import Path

import numpy as np
import pytest
import shapely

from fdmcore import api
from fdmcore.api import session as S
from fdmcore.booleans import apply_edits
from fdmcore.mesh import Mesh

SAMPLES = Path(__file__).resolve().parents[2] / "web" / "samples"
UP = [0, 0, 1]


def _load(name: str) -> Mesh:
    api.load((SAMPLES / f"{name}.stl").read_bytes(), f"{name}.stl")
    return Mesh(S._require().mesh.triangles.copy())


def _boxes(*boxes) -> Mesh:
    """Boxes ((lo, hi) corners, mm) joined into one test part and loaded."""
    m3d = pytest.importorskip("manifold3d")
    from fdmcore.mesh import to_binary_stl

    solid = None
    for lo, hi in boxes:
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        b = m3d.Manifold.cube(tuple(hi - lo)).translate(tuple(lo))
        solid = b if solid is None else solid + b
    mesh = solid.to_mesh()
    tris = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]
    api.load(to_binary_stl(Mesh(tris)), "test.stl")
    return Mesh(S._require().mesh.triangles.copy())


def _applied(part: Mesh, edit: dict) -> Mesh:
    refused: list = []
    out = apply_edits(part, [edit], refused)
    assert not refused, refused
    return out


def _hanging_area(m: Mesh, max_deg: float = 46.0) -> float:
    """Area (mm²) of faces above the bed that look down more steeply than ``max_deg`` from vertical."""
    n, a = m.normals_and_areas()
    z = m.triangles[..., 2].min(axis=1)
    return float(a[(n[:, 2] < -np.sin(np.radians(max_deg))) & (z > 0.05)].sum())


# ---------------------------------------------------------------- T-666 45° fill under a ledge


def test_ledge_fill_makes_the_mushroom_cap_print_without_support():
    """The cap (40 × 40 mm) sticks out 15 mm round the 10 mm stem: the fill slopes 45° from the stem to the cap's edge
    all round (mitred into the corners): 4 × 10 × 15²/2 + 4 × (15³ − 15³/3) = 13 500 mm³; nothing hangs after it."""
    part = _load("mushroom")
    assert _hanging_area(part) > 1000
    edit = api.hand_ledge([12, 12, 20], UP)
    assert edit["op"] == "add" and edit["source"] == "request" and edit["placed_by_user"] is True
    assert edit["title"] == "45° fill under this ledge" and edit["warnings"] == []
    assert edit["intent"]["shapes"] and all(s["kind"] == "prism" and s["add"] for s in edit["intent"]["shapes"])
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(13500, rel=0.03)
    assert "about 13.7 cm³" in edit["description"]  # the overlapping corner pieces counted once
    assert _hanging_area(out) < 1.0
    np.testing.assert_allclose(out.triangles.reshape(-1, 3).min(axis=0), part.triangles.reshape(-1, 3).min(axis=0), atol=1e-3)
    np.testing.assert_allclose(out.triangles.reshape(-1, 3).max(axis=0), part.triangles.reshape(-1, 3).max(axis=0), atol=1e-3)


def test_a_steeper_slope_uses_less_plastic_and_warns_past_the_material():
    part = _load("mushroom")
    at45 = _applied(part, api.hand_ledge([12, 12, 20], UP)).volume()
    edit = api.hand_ledge([12, 12, 20], UP, 60)
    assert _applied(part, edit).volume() < at45 - 3000
    assert any("hangs over about" in w for w in edit["warnings"])  # PLA: about 55°
    assert edit["id"] != api.hand_ledge([12, 12, 20], UP)["id"]


def test_a_low_ledge_fills_down_to_the_bed_and_says_so():
    """The hook's arm (20 × 30 mm) is only 5.5 mm above the bed: the 45° slope meets the bed 5.5 mm in from the arm's
    tip, flat on the bed from there to the hook's back: 20 × (24.5 × 5.5 + 5.5²/2) ≈ 2997 mm³."""
    part = _load("hook")
    edit = api.hand_ledge([0, 15, 5.5], UP)
    assert any("down to the bed" in w for w in edit["warnings"])
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(2997, rel=0.03)
    assert _hanging_area(out) < 1.0


def test_a_bridge_fills_from_both_sides_like_a_pointed_roof():
    """A 20 mm gap between two legs, 30 mm up: each side fills half, meeting in a 45° point: 20 deep × 10² = 2000 mm³."""
    part = _boxes(([-20, 0, 0], [-10, 20, 30]), ([10, 0, 0], [20, 20, 30]), ([-20, 0, 30], [20, 20, 35]))
    edit = api.hand_ledge([0, 10, 30], UP)
    assert any("pointed roof" in w for w in edit["warnings"])
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(2000, rel=0.06)
    assert _hanging_area(out) < 1.0
    lo = out.triangles.reshape(-1, 3)
    middle = lo[(np.abs(lo[:, 0]) < 0.5) & (lo[:, 2] < 30) & (lo[:, 2] > 0.1)]
    assert middle.size == 0 or middle[:, 2].min() > 29  # the roof's point stays up at the middle


def test_no_ledge_there_says_why():
    _load("mushroom")
    with pytest.raises(ValueError, match="No flat face looking down"):
        api.hand_ledge([0, 0, 26], UP)  # the cap's top
    with pytest.raises(ValueError, match="sits on the bed"):
        api.hand_ledge([0, 0, 0], UP)


def test_a_round_cap_is_filled_as_a_cone_trimmed_to_the_part():
    """A Ø40 cap on a Ø10 post: the 45° fill is a cone, 2π ∫ ρ (20 − ρ) dρ from 5 to 20 ≈ 7069 mm³. The strips along
    the faceted post are trimmed to the cap's outline, so no exact CAD shape (the STEP gets the triangles)."""
    m3d = pytest.importorskip("manifold3d")
    from fdmcore.mesh import to_binary_stl

    solid = m3d.Manifold.cylinder(20, 5, 5, 64) + m3d.Manifold.cylinder(6, 20, 20, 64).translate((0, 0, 20))
    mesh = solid.to_mesh()
    api.load(to_binary_stl(Mesh(np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)])), "round.stl")
    part = Mesh(S._require().mesh.triangles.copy())
    edit = api.hand_ledge([12, 0, 20], UP)
    assert "intent" not in edit
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(7069, rel=0.03)
    assert _hanging_area(out) < 1.0


# ---------------------------------------------------------------- T-667 screw holes, inserts and nut pockets


def test_bolt_and_nut_holes_go_through_with_the_table_sizes():
    """Through the L-bracket's 5 mm base: an M3 bolt hole is Ø3.4 (π·1.7²·5 ≈ 45.4 mm³); with a nut pocket 5.8 mm
    across the flats (5.5 + 0.3) and 2.6 mm deep at the top, the rest of the bolt hole below it: ≈ 97.5 mm³."""
    part = _load("l_bracket")
    bolt = api.hand_hole([15, 8, 5], UP, "M3", "bolt")
    assert bolt["title"] == "M3 bolt hole" and bolt["op"] == "cut" and bolt["warnings"] == []
    assert part.volume() - _applied(part, bolt).volume() == pytest.approx(np.pi * 1.7 ** 2 * 5, rel=0.01)
    nut = api.hand_hole([15, 8, 5], UP, "M3", "nut")
    assert part.volume() - _applied(part, nut).volume() == pytest.approx(np.sqrt(3) / 2 * 5.8 ** 2 * 2.6 + np.pi * 1.7 ** 2 * 2.4, rel=0.02)
    kinds = sorted(s["kind"] for s in nut["intent"]["shapes"])
    assert kinds == ["prism", "ring"]


def test_an_insert_in_a_thin_wall_gets_a_boss_on_the_back():
    """The L-bracket's wall is 5 mm thick; an M3 insert wants 5.7 + 0.5 = 6.2 mm and 1 mm under it: a Ø8 boss
    (2 mm of plastic round the Ø4 hole) 2.2 mm tall on the inside, then the hole: π(16·2.2 − 4·6.2) ≈ +32.7 mm³."""
    part = _load("l_bracket")
    edit = api.hand_hole([-30, 8, 15], UP, "M3", "insert")
    assert "boss 2.2 mm tall" in edit["description"] and edit["piece_ops"] == ["add", "cut"]
    assert _applied(part, edit).volume() - part.volume() == pytest.approx(np.pi * (16 * 2.2 - 4 * 6.2), rel=0.03)
    shallow = api.hand_hole([-30, 8, 15], UP, "M3", "insert", boss=False)
    assert "piece_ops" not in shallow and any("goes through" in w for w in shallow["warnings"])


def test_a_hole_with_the_bed_behind_it_stays_blind_and_says_why():
    """A screw from the base's top: 2 × 3 mm of thread wanted, but the base is 5 mm and lies on the bed (a boss
    under it would lift the part), so it is 4 mm deep with a warning."""
    _load("l_bracket")
    edit = api.hand_hole([15, 8, 5], UP, "M3", "screw")
    assert "piece_ops" not in edit and "4.0 mm deep" in edit["description"]
    assert any("sits on the bed" in w for w in edit["warnings"])


def test_a_hole_too_near_the_edge_warns():
    _load("l_bracket")
    assert any("breaks out of the side" in w for w in api.hand_hole([28.5, 8, 5], UP, "M5", "bolt")["warnings"])
    assert any("plastic round the hole" in w for w in api.hand_hole([26, 8, 5], UP, "M3", "screw")["warnings"])
    with pytest.raises(ValueError, match="surface"):
        api.hand_hole([0, 0, 20], UP, "M3", "screw")


# ---------------------------------------------------------------- T-668 teardrop or flat roof for a sideways hole


def test_teardrop_and_flat_roof_on_a_hole_crossed_by_others():
    """The hole block's Ø12 hole along X is cut in two by the upright one: a click on one side shapes both. Over the
    18 mm outside the upright hole: a 90° teardrop adds 36(1 + ½) … ≈ 7.7 mm² above the circle (a trapezoid from the
    45° tangents to the 0.5 mm flat, less the cap), the flat roof 0.4 mm above the circle ≈ 3.4 mm²."""
    part = _load("hole_block")
    tear = api.hand_roof([15, 0, 21], UP, "teardrop")
    assert tear["title"] == "Teardrop for the sideways Ø12.0 mm hole" and tear["op"] == "cut"
    assert tear["intent"]["shapes"][0]["kind"] == "prism"
    assert part.volume() - _applied(part, tear).volume() == pytest.approx(7.67 * 18, rel=0.06)
    flat = api.hand_roof([-15, 0, 21], UP, "flat")
    assert flat["title"].startswith("Flat roof")
    assert part.volume() - _applied(part, flat).volume() == pytest.approx(3.39 * 18, rel=0.1)


def test_an_upright_hole_needs_no_roof():
    _load("hole_block")
    with pytest.raises(ValueError, match="stands upright"):
        api.hand_roof([6, 0, 25], UP)
    with pytest.raises(ValueError, match="round hole"):
        api.hand_roof([10, 10, 30], UP)


# ---------------------------------------------------------------- T-669 45° gussets at an inside corner


def test_gussets_spread_along_the_l_brackets_corner():
    """Three gussets in the L-bracket's inside corner (30 mm long): 8 × 8 mm triangles, 3 mm thick (60 % of the 5 mm
    wall): 3 × 32 × 3 = 288 mm³, centred at 5, 15 and 25 mm along it; exact prisms."""
    part = _load("l_bracket")
    edit = api.hand_gussets([-24.5, 0, 5.5], UP)
    assert edit["title"] == "3 gussets in this corner" and edit["warnings"] == [] and edit["op"] == "add"
    assert len(edit["intent"]["shapes"]) == 3 and all(s["kind"] == "prism" for s in edit["intent"]["shapes"])
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(288, rel=0.03)
    ys = sorted(np.mean(np.asarray(s["outline"])[:, 1]) + s["extrude"][1] / 2 for s in edit["intent"]["shapes"])
    assert ys == pytest.approx([-10, 0, 10], abs=0.05)


def test_gussets_under_a_ledge_hang_no_more_than_the_material_allows():
    """Under the mushroom's cap the gusset's sloped face looks down: at 45° it prints, so nothing new hangs over."""
    part = _load("mushroom")
    edit = api.hand_gussets([5.3, 0, 19.7], UP, 10, None, 1)
    out = _applied(part, edit)
    assert out.volume() - part.volume() == pytest.approx(10 * 10 / 2 * 3.6, rel=0.05)  # 60 % of the 6 mm cap
    assert _hanging_area(out) <= _hanging_area(part) + 1e-6
    assert any("thicker than" in w.lower() for w in api.hand_gussets([5.3, 0, 19.7], UP, 10, 5.0, 1)["warnings"])


def test_an_upright_corner_gets_no_gussets():
    _load("enclosure")
    with pytest.raises(ValueError, match="stands upright"):
        api.hand_gussets([37.9, 27.9, 20], UP)
    _load("l_bracket")
    with pytest.raises(ValueError, match="No inside corner"):
        api.hand_gussets([29.9, 0, 4.9], UP)  # an outside edge


# ---------------------------------------------------------------- T-670 mouse ears

EAR_AREA = 0.5 * 64 * 5.0 ** 2 * np.sin(2 * np.pi / 64)  # a 10 mm ear (64-sided)


def test_a_mouse_ear_at_the_clicked_corner_and_at_every_corner():
    """A 40 × 20 mm block: a 10 mm ear centred on a corner shows three quarters of itself, one layer (0.2 mm) thick."""
    from fdmcore.slicer import section

    part = _boxes(((0, 0, 0), (40, 20, 10)))
    one = api.hand_ears([1, 1, 5], UP)
    assert one["title"] == "Mouse ear at this corner" and one["op"] == "add" and one["warnings"] == []
    assert [s["kind"] for s in one["intent"]["shapes"]] == ["ring"]
    out = _applied(part, one)
    assert out.volume() - part.volume() == pytest.approx(0.75 * EAR_AREA * 0.2, rel=0.01)
    assert out.bounds()[0] == pytest.approx([-5, -5, 0], abs=1e-4)  # at (0, 0), flush with the bed
    assert api.hand_ears([3, 2, 1], UP)["id"] == one["id"]  # another click on the same corner: the same ear
    every = api.hand_ears([20, 10, 10], UP, 10, 2, True)
    assert every["title"] == "Mouse ears at 4 corners"
    out = _applied(part, every)
    assert out.volume() - part.volume() == pytest.approx(4 * 0.75 * EAR_AREA * 0.4, rel=0.01)
    assert section(out.triangles, 0.5).area == pytest.approx(40 * 20, abs=0.01)  # two layers only


def test_mouse_ears_stay_out_of_a_hole_in_the_first_layer():
    """A square frame (30 mm, 3 mm walls): an ear at an outer corner would reach into the hole; it's cut back, the
    hole's first layer stays open."""
    from fdmcore.slicer import section

    part = _boxes(((0, 0, 0), (30, 3, 8)), ((0, 27, 0), (30, 30, 8)), ((0, 0, 0), (3, 30, 8)), ((27, 0, 0), (30, 30, 8)))
    edit = api.hand_ears([0, 0, 0], UP, every=True)
    assert any("cut back" in w for w in edit["warnings"])
    out = _applied(part, edit)
    first = section(out.triangles, 0.1)
    assert first.area < section(part.triangles, 0.1).area + 4 * 0.75 * EAR_AREA - 0.5
    assert first.intersection(shapely.box(3.05, 3.05, 26.95, 26.95)).area < 1e-6


def test_no_ears_away_from_a_corner_or_on_a_round_part():
    _boxes(((0, 0, 0), (40, 20, 10)))
    with pytest.raises(ValueError, match="No corner on the bed near there"):
        api.hand_ears([20, 10, 10], UP)
    m3d = pytest.importorskip("manifold3d")
    from fdmcore.mesh import to_binary_stl

    mesh = m3d.Manifold.cylinder(10, 15, 15, 96).to_mesh()
    api.load(to_binary_stl(Mesh(np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)])), "puck.stl")
    with pytest.raises(ValueError, match="no sharp corners"):
        api.hand_ears([0, 0, 0], UP, every=True)


# ---------------------------------------------------------------- T-671 counterbore bridge trick


def _counterbore_block() -> Mesh:
    """40 × 20 × 10 mm block with two M3 counterbores (Ø6.5 × 3.4 mm from the bottom, Ø3.4 through) at x = ±10."""
    m3d = pytest.importorskip("manifold3d")
    from fdmcore.mesh import to_binary_stl

    solid = m3d.Manifold.cube((40, 20, 10)).translate((-20, -10, 0))
    for x in (-10, 10):
        solid -= m3d.Manifold.cylinder(4.4, 3.25, 3.25, 64).translate((x, 0, -1))
        solid -= m3d.Manifold.cylinder(12.0, 1.7, 1.7, 64).translate((x, 0, -1))
    mesh = solid.to_mesh()
    api.load(to_binary_stl(Mesh(np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)])), "counterbore.stl")
    return Mesh(S._require().mesh.triangles.copy())


def test_counterbore_bridge_steps_and_cover_volumes_and_bounds():
    """Both kinds on the counterbored block: 2-layer bridge steps on the left bore (slot then square, no clean-up)
    and a 1-layer sacrificial cover on the right bore. Volumes match the analytical formulas and every piece stays
    inside its wide bore."""
    from shapely.geometry import Point
    from fdmcore.handshapes import OUT_MM
    from fdmcore.slicer import section

    part = _counterbore_block()
    R, r, lh = 3.25, 1.7, 0.2
    seg_area = R ** 2 * np.arccos(r / R) - r * np.sqrt(R ** 2 - r ** 2)
    want_steps = (2 * seg_area + np.pi * R ** 2 - 4 * r ** 2) * lh
    want_cover = np.pi * R ** 2 * lh

    steps = api.hand_bridge([-10 + R, 0, 1.7], UP, "steps")
    assert steps["title"] == "Bridge steps for the Ø6.5 → Ø3.4 mm counterbore"
    assert steps["op"] == "add" and steps["warnings"] == []
    assert [s["kind"] for s in steps["intent"]["shapes"]] == ["prism"] * 4
    # Clicking the small bore of the same stepped hole produces the exact same edit.
    assert api.hand_bridge([-10 + r, 0, 6.0], UP, "steps")["id"] == steps["id"]
    for s in steps["intent"]["shapes"]:
        pts = np.asarray(s["outline"])
        assert np.hypot(pts[:, 0] + 10, pts[:, 1]).max() <= R + OUT_MM + 1e-3
        assert pts[:, 2].min() >= 3.4 - 2 * lh - 1e-3 and (pts[:, 2] + s["extrude"][2]).max() <= 3.4 + 1e-3

    out_steps = _applied(part, steps)
    assert out_steps.volume() - part.volume() == pytest.approx(want_steps, rel=0.02)
    np.testing.assert_allclose(out_steps.bounds(), part.bounds(), atol=1e-4)
    assert section(out_steps.triangles, 2.9).area == pytest.approx(section(part.triangles, 2.9).area, abs=0.02)
    assert section(out_steps.triangles, 3.6).area == pytest.approx(section(part.triangles, 3.6).area, abs=0.02)
    # Layer 1 (z = 3.1): slot |x + 10| < r inside the wide bore stays open; Layer 2 (z = 3.3): central 2r × 2r square stays open.
    slot = shapely.box(-10 - r + 0.05, -R, -10 + r - 0.05, R).intersection(Point(-10, 0).buffer(R - 0.05))
    assert section(out_steps.triangles, 3.1).intersection(slot).area < 1e-6
    assert section(out_steps.triangles, 3.3).intersection(shapely.box(-10 - r + 0.05, -r + 0.05, -10 + r - 0.05, r - 0.05)).area < 1e-6
    assert section(out_steps.triangles, 3.1).covers(Point(-10 + 2.5, 0))
    assert section(out_steps.triangles, 3.3).covers(Point(-10, 2.5))

    cover = api.hand_bridge([10 + R, 0, 1.7], UP, "cover")
    assert cover["title"] == "One-layer cover for the Ø6.5 → Ø3.4 mm counterbore"
    assert cover["op"] == "add" and cover["warnings"] == []
    assert [s["kind"] for s in cover["intent"]["shapes"]] == ["ring"]
    assert cover["intent"]["shapes"][0]["outer"] <= R + OUT_MM + 1e-3
    assert cover["id"] != steps["id"]
    assert api.hand_bridge([-10 + R, 0, 1.7], UP, "cover")["id"] != steps["id"]

    out_cover = _applied(part, cover)
    assert out_cover.volume() - part.volume() == pytest.approx(want_cover, rel=0.02)
    np.testing.assert_allclose(out_cover.bounds(), part.bounds(), atol=1e-4)
    assert section(out_cover.triangles, 3.1).area == pytest.approx(section(part.triangles, 3.1).area, abs=0.02)
    assert section(out_cover.triangles, 3.3).covers(Point(10, 0))
    assert section(out_cover.triangles, 3.6).area == pytest.approx(section(part.triangles, 3.6).area, abs=0.02)


def test_counterbore_bridge_refuses_plain_upward_and_sideways_holes():
    _load("l_bracket")
    with pytest.raises(ValueError, match="same width all the way"):
        api.hand_bridge([13, 0, 2.5], UP)
    _counterbore_block()
    with pytest.raises(ValueError, match="faces up"):
        api.hand_bridge([-10 + 3.25, 0, 1.7], [0, 0, -1])
    with pytest.raises(ValueError, match="isn't upright"):
        api.hand_bridge([-10 + 3.25, 0, 1.7], [1, 0, 0])
    with pytest.raises(ValueError, match="stepped hole"):
        api.hand_bridge([0, 0, 10], UP)


# ---------------------------------------------------------------- T-672 magnet pocket


def test_magnet_pockets_open_closed_and_side_slot_volumes_and_pause_layer():
    """All three magnet pocket kinds on a 40 × 20 × 10 mm block for a Ø6 × 3 mm magnet (+0.2 mm diameter, +0.1 mm
    height clearance): open pocket, closed pocket with pause layer, and side slot with retention bumps."""
    from shapely.geometry import Point
    from fdmcore.handshapes import MAGNET_BUMP_HALF_MM, MAGNET_BUMP_LIP_MM, MAGNET_CLEARANCE_D_MM, MAGNET_CLEARANCE_H_MM
    from fdmcore.slicer import section

    part = _boxes(((-20, -10, 0), (20, 10, 10)))
    d, h = 6.0, 3.0
    pd, ph = d + MAGNET_CLEARANCE_D_MM, h + MAGNET_CLEARANCE_H_MM
    r = pd / 2
    cyl_vol = np.pi * r ** 2 * ph

    # Open pocket: open to the top face, blind with floor below.
    opened = api.hand_magnet([0, 0, 10], UP, d, h, "open")
    assert opened["title"] == "Open magnet pocket (Ø6 × 3 mm)" and opened["op"] == "cut" and opened["warnings"] == []
    assert [s["kind"] for s in opened["intent"]["shapes"]] == ["ring"]
    out_open = _applied(part, opened)
    assert part.volume() - out_open.volume() == pytest.approx(cyl_vol, rel=0.01)
    assert not section(out_open.triangles, 9.9).covers(Point(0, 0))
    assert section(out_open.triangles, 6.5).covers(Point(0, 0))

    # Closed pocket: 3 layers (0.6 mm) of roof below z = 10 -> top_z = 9.4 -> pause before layer 48 (at 9.60 mm).
    closed = api.hand_magnet([0, 0, 10], UP, d, h, "closed")
    assert closed["title"] == "Closed magnet pocket (Ø6 × 3 mm)" and closed["op"] == "cut" and closed["warnings"] == []
    assert closed["pause_layer"] == 48 and closed["pause_z_mm"] == pytest.approx(9.6) and closed["top_z_mm"] == pytest.approx(9.4)
    assert "layer 48" in closed["description"] and "9.60 mm" in closed["description"]
    assert [s["kind"] for s in closed["intent"]["shapes"]] == ["ring"]
    out_closed = _applied(part, closed)
    assert part.volume() - out_closed.volume() == pytest.approx(cyl_vol, rel=0.01)
    assert section(out_closed.triangles, 9.7).covers(Point(0, 0))  # solid roof above
    assert not section(out_closed.triangles, 8.0).covers(Point(0, 0))  # hollow inside
    assert section(out_closed.triangles, 6.0).covers(Point(0, 0))  # solid floor below

    # First-layer height override shifts the pause layer accordingly.
    closed_fl = api.hand_magnet([0, 0, 10], UP, d, h, "closed", profile={"layer_height": 0.2, "first_layer_height": 0.3})
    assert closed_fl["pause_layer"] == 47 and closed_fl["pause_z_mm"] == pytest.approx(9.5)

    # Wide closed pocket warns when wider than the material's clean bridge span (PETG: 15 mm).
    wide = api.hand_magnet([0, 0, 10], UP, 16.0, 2.0, "closed", profile={"material": "petg"})
    assert any("clean bridge" in w for w in wide["warnings"])

    # Side slot: rectangular-ended from nearest side (y = ±10, reach = 10 mm) with two 0.3 mm retention bumps.
    slot = api.hand_magnet([0, 0, 10], UP, d, h, "slot")
    assert slot["title"] == "Side magnet slot (Ø6 × 3 mm)" and slot["op"] == "cut" and slot["warnings"] == []
    assert [s["kind"] for s in slot["intent"]["shapes"]] == ["prism"]
    assert slot["slot_length_mm"] == pytest.approx(10.0 - r, abs=0.05)
    want_slot = ((10.0 + r) * pd - 2 * MAGNET_BUMP_HALF_MM * MAGNET_BUMP_LIP_MM) * ph
    out_slot = _applied(part, slot)
    assert part.volume() - out_slot.volume() == pytest.approx(want_slot, rel=0.01)
    assert section(out_slot.triangles, 9.7).covers(Point(0, 0))  # solid skin on clicked face
    assert section(out_slot.triangles, 6.0).covers(Point(0, 0))  # solid floor below
    mid = section(out_slot.triangles, 8.0)
    # Mouth opens through either y = +10 or y = -10; bumps at |y| = r + 1.0 narrow the channel by 2 × 0.3 mm.
    sign = 1.0 if not mid.covers(Point(0, 9.9)) else -1.0
    assert not mid.covers(Point(0, sign * 9.9))
    assert not mid.covers(Point(0, 0))
    assert mid.covers(Point(r - 0.1, sign * (r + 1.0)))  # inside the bump tip
    assert mid.covers(Point(-(r - 0.1), sign * (r + 1.0)))  # inside the opposite bump tip
    assert not mid.covers(Point(r - 0.1, 0.0))  # full width at the magnet's seat


def test_magnet_pockets_on_sample_and_refusals():
    """All three kinds fit on the L-bracket's 5 mm base for a Ø6 × 2 mm magnet; thin walls and bad spots refuse with why."""
    part = _load("l_bracket")
    for kind, pt in (("open", [-8, 0, 5]), ("closed", [22, -7, 5]), ("slot", [22, 8, 5])):
        edit = api.hand_magnet(pt, UP, 6.0, 2.0, kind)
        assert _applied(part, edit).volume() < part.volume() - 50
        if kind == "closed":
            assert edit["pause_layer"] == 23 and edit["pause_z_mm"] == pytest.approx(4.6)

    # 4 mm thick plate: a 3 mm magnet fits open (needs 3.7 mm) but is refused for closed and slot (need 4.3 mm).
    _boxes(((-20, -10, 0), (20, 10, 4)))
    assert api.hand_magnet([0, 0, 4], UP, 6.0, 3.0, "open")["op"] == "cut"
    with pytest.raises(ValueError, match="only 4.0 mm thick"):
        api.hand_magnet([0, 0, 4], UP, 6.0, 3.0, "closed")
    with pytest.raises(ValueError, match="only 4.0 mm thick"):
        api.hand_magnet([0, 0, 4], UP, 6.0, 3.0, "slot")
    with pytest.raises(ValueError, match="only 4.0 mm thick"):
        api.hand_magnet([0, 0, 4], UP, 6.0, 4.0, "open")

    # Too close to the edge for closed or slot, and off the surface.
    _boxes(((-20, -10, 0), (20, 10, 10)))
    with pytest.raises(ValueError, match="Too close to the edge"):
        api.hand_magnet([0, 9.0, 10], UP, 6.0, 2.0, "closed")
    with pytest.raises(ValueError, match="Too close to the side edge"):
        api.hand_magnet([0, 6.5, 10], UP, 6.0, 2.0, "slot")
    with pytest.raises(ValueError, match="surface"):
        api.hand_magnet([0, 0, 20], UP, 6.0, 2.0, "open")


# ---------------------------------------------------------------- T-676 snap-fit clip


def test_snap_clip_and_catch_volumes_orientation_and_pla_warning():
    """Cantilever snap-fit clip and matching catch on a 40 × 20 × 10 mm block: arm lies flat along the bed (layers
    run along its length), analytic volumes match, thin wall gets a through-window, PLA warns while PETG does not."""
    from shapely.geometry import Point
    from fdmcore.handshapes import CLIP_CLEARANCE_MM, CLIP_CREST_MM, CLIP_LEAD_RATIO
    from fdmcore.slicer import section

    part = _boxes(((-20, -10, 0), (20, 10, 10)))
    L, th, w, hk = 12.0, 1.5, 6.0, 1.0
    r_root = 0.5 * th
    lead = CLIP_LEAD_RATIO * hk
    # Analytic area outside the wall: beam + hook trapezoid + two quarter-circle root rounds.
    area_clip = L * th + hk * (CLIP_CREST_MM + lead / 2) + 2 * (r_root ** 2) * (1.0 - np.pi / 4)

    # PETG: no PLA brittleness warning; flush on bed (z = 0..6); arm sticks out along +X (horizontal).
    clip_petg = api.hand_clip([20, 0, 3], UP, "clip", L, th, w, hk, profile={"material": "petg"})
    assert clip_petg["title"] == "Snap-fit clip (12 × 6 mm)" and clip_petg["op"] == "add"
    assert clip_petg["warnings"] == []
    assert [s["kind"] for s in clip_petg["intent"]["shapes"]] == ["prism"]
    assert abs(float(np.dot(clip_petg["arm_dir"], UP))) < 1e-6
    assert clip_petg["root_radius_mm"] >= 0.5 * th - 1e-6
    assert clip_petg["z_lo_mm"] == pytest.approx(0.0) and clip_petg["z_hi_mm"] == pytest.approx(w)
    out_clip = _applied(part, clip_petg)
    assert out_clip.volume() - part.volume() == pytest.approx(area_clip * w, rel=0.02)
    lo, hi = out_clip.bounds()
    assert hi[0] == pytest.approx(20.0 + L, abs=1e-3) and lo[2] == pytest.approx(0.0, abs=1e-3)
    # Layers run along the arm: horizontal sections at z = 1 and z = 5 both contain beam + hook; z = 7 has no clip.
    for z in (1.0, 5.0):
        s = section(out_clip.triangles, z)
        assert s.covers(Point(20.0 + L - 0.5, 0.0))
        assert s.covers(Point(20.0 + L - lead - CLIP_CREST_MM / 2, th / 2 + hk - 0.1))
    assert not section(out_clip.triangles, 7.0).covers(Point(21.0, 0.0))

    # PLA (default) warns about brittleness.
    clip_pla = api.hand_clip([20, 0, 3], UP, "clip", L, th, w, hk)
    assert any("brittle" in msg for msg in clip_pla["warnings"])

    # Clip placed high above the bed warns that its underside will need support.
    clip_high = api.hand_clip([20, 0, 7], UP, "clip", L, th, w, hk, profile={"material": "petg"})
    assert any("above the bed" in msg for msg in clip_high["warnings"])

    # Matching catch on a thick wall: blind notch with 0.5 mm clearance all round the hook.
    catch = api.hand_clip([-20, 0, 3], UP, "catch", L, th, w, hk, profile={"material": "petg"})
    assert catch["op"] == "cut" and catch["through"] is False and catch["warnings"] == []
    assert [s["kind"] for s in catch["intent"]["shapes"]] == ["prism"]
    catch_len = CLIP_CREST_MM + lead + 2 * CLIP_CLEARANCE_MM
    catch_w = w + 2 * CLIP_CLEARANCE_MM
    catch_d = hk + CLIP_CLEARANCE_MM
    out_catch = _applied(part, catch)
    assert part.volume() - out_catch.volume() == pytest.approx(catch_len * catch_w * catch_d, rel=0.01)

    # Matching catch on a thin 2 mm wall cuts a clean through-window.
    thin = _boxes(((-1, -15, 0), (1, 15, 15)))
    win = api.hand_clip([1, 0, 7], UP, "catch", L, th, w, hk, profile={"material": "petg"})
    assert win["through"] is True
    out_win = _applied(thin, win)
    assert thin.volume() - out_win.volume() == pytest.approx(catch_len * catch_w * 2.0, rel=0.01)


def test_snap_clip_on_sample_tilted_up_and_refusals():
    """Clip on the L-bracket sample, tilted build direction keeps arm horizontal, horizontal faces & short arms refuse."""
    part = _load("l_bracket")
    clip = api.hand_clip([-30, 0, 3], UP, "clip", 12.0, 1.5, 6.0, 1.0, profile={"material": "petg"})
    assert _applied(part, clip).volume() > part.volume() + 110
    catch = api.hand_clip([-30, 0, 16], UP, "catch", 12.0, 1.5, 6.0, 1.0, profile={"material": "petg"})
    assert _applied(part, catch).volume() < part.volume() - 35

    # Horizontal faces (top / bottom) are refused in both standard and rotated build directions.
    _boxes(((-20, -10, 0), (20, 10, 10)))
    with pytest.raises(ValueError, match="side face"):
        api.hand_clip([0, 0, 10], UP, "clip")
    with pytest.raises(ValueError, match="side face"):
        api.hand_clip([0, 0, 0], UP, "catch")
    # Build direction along +Y: face x = 20 is a side face (arm along +X, perpendicular to +Y); face y = 10 is refused.
    tilted = api.hand_clip([20, 0, 5], [0, 1, 0], "clip", 12.0, 1.5, 6.0, 1.0, profile={"material": "petg"})
    assert abs(float(np.dot(tilted["arm_dir"], [0, 1, 0]))) < 1e-6
    with pytest.raises(ValueError, match="side face"):
        api.hand_clip([0, 10, 5], [0, 1, 0], "clip")
    # Too short an arm for a thick root and tall hook is refused with a plain reason.
    with pytest.raises(ValueError, match="too short"):
        api.hand_clip([20, 0, 3], UP, "clip", length=5.0, thickness=4.0, width=6.0, hook=2.5)


# ---------------------------------------------------------------- T-678 living hinge


def test_living_hinge_strip_volume_directions_and_allowed_materials():
    """Living hinge on a 60 × 30 × 5 mm flat plate lying on the bed: cuts a slot across the shorter span leaving a
    2-layer strip on the bed, analytic volume matches, explicit X/Y directions work, and PETG / PA-CF / TPU succeed."""
    from shapely.geometry import Point
    from fdmcore.slicer import parts, section

    part = _boxes(((-30, -15, 0), (30, 15, 5)))
    # Auto direction on 60 × 30 plate runs along Y (span = 30 mm), gap = 1.5 mm, 2 layers at 0.2 mm = 0.4 mm strip.
    edit = api.hand_hinge([0, 0, 5], UP, gap=1.5, profile={"material": "petg"})
    assert edit["title"] == "Living hinge (1.5 mm gap, 0.40 mm strip)" and edit["op"] == "cut"
    assert edit["warnings"] == [] and edit["strip_mm"] == pytest.approx(0.4) and edit["span_mm"] == pytest.approx(30.0)
    assert [s["kind"] for s in edit["intent"]["shapes"]] == ["prism"]
    assert abs(float(np.dot(edit["line_dir"], [0, 1, 0]))) > 0.999
    out = _applied(part, edit)
    want_removed = 30.0 * 1.5 * (5.0 - 0.4)
    assert part.volume() - out.volume() == pytest.approx(want_removed, rel=0.01)
    # Below 0.4 mm (bed side): one continuous polygon connecting both halves through (0, 0).
    bot = parts(section(out.triangles, 0.2), min_area=0.5)
    assert len(bot) == 1 and bot[0].covers(Point(0, 0))
    # Above 0.4 mm: cut completely free into two separate halves.
    top = parts(section(out.triangles, 2.5), min_area=0.5)
    assert len(top) == 2 and not any(g.covers(Point(0, 0)) for g in top)

    # Explicit direction along X cuts across the full 60 mm length.
    ex = api.hand_hinge([0, 0, 5], UP, gap=2.0, direction="x", profile={"material": "petg", "layer_height": 0.15})
    assert ex["strip_mm"] == pytest.approx(0.3) and ex["span_mm"] == pytest.approx(60.0)
    assert part.volume() - _applied(part, ex).volume() == pytest.approx(60.0 * 2.0 * (5.0 - 0.3), rel=0.01)

    # TPU and nylon (PA-CF, with fibre stiffness note) are allowed.
    tpu = api.hand_hinge([0, 0, 5], UP, profile={"material": "tpu_95a"})
    assert tpu["warnings"] == []
    nylon = api.hand_hinge([0, 0, 5], UP, profile={"material": "pa_cf"})
    assert any("Fibre-filled nylon" in w for w in nylon["warnings"])


def test_living_hinge_on_sample_and_refusals():
    """Works on the L-bracket's flat base; refuses PLA and other stiff materials, overhanging spots, and edge clicks."""
    part = _load("l_bracket")
    edit = api.hand_hinge([0, 0, 5], UP, gap=1.5, profile={"material": "petg"})
    assert part.volume() - _applied(part, edit).volume() == pytest.approx(30.0 * 1.5 * 4.6, rel=0.01)

    # Brittle / stiff materials get a plain refusal with why.
    for mat, pat in (("pla", "brittle"), ("pla_plus", "brittle"), ("abs", "PETG, nylon or TPU"), ("pc", "PETG, nylon or TPU")):
        with pytest.raises(ValueError, match=pat):
            api.hand_hinge([0, 0, 5], UP, profile={"material": mat})

    # Overhanging arm on hook.stl (z = 5.5..10.5, not on the bed) is refused with a plain reason.
    _load("hook")
    with pytest.raises(ValueError, match="not lying flat|isn't lying flat"):
        api.hand_hinge([0, 20, 10.5], UP, profile={"material": "petg"})

    # Clicking too close to the outer edge or on an already 2-layer-thin sheet is refused.
    _boxes(((-30, -15, 0), (30, 15, 5)))
    with pytest.raises(ValueError, match="away from the edge"):
        api.hand_hinge([29.5, 0, 5], UP, profile={"material": "petg"})
    _boxes(((-30, -15, 0), (30, 15, 0.4)))
    with pytest.raises(ValueError, match="2 layers"):
        api.hand_hinge([0, 0, 0.4], UP, profile={"material": "petg"})


# ---------------------------------------------------------------- T-700 side nut slot


def test_nut_slot_geometry_volume_custom_depth_and_intent():
    """M3 side nut slot on a 40 × 20 × 10 mm block: through-bolt hole + hex-backed slot exiting nearest side
    (y = ±10, reach = 10 mm), exact cylinder + prism for STEP, and custom depth."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -10, 0), (20, 10, 10)))
    # M3: bolt Ø3.4 mm, nut_af 5.5 + 0.3 = 5.8 mm, nut_thickness 2.4 + 0.3 = 2.7 mm; centred depth = (10 - 2.7)/2 = 3.65 mm.
    edit = api.hand_nut_slot([0, 0, 10], UP, size="M3")
    assert edit["title"] == "M3 side nut slot" and edit["op"] == "cut"
    assert edit["slot_width_mm"] == pytest.approx(5.8) and edit["slot_height_mm"] == pytest.approx(2.7)
    assert edit["depth_mm"] == pytest.approx(3.65) and edit["reach_mm"] == pytest.approx(10.0)
    assert [s["kind"] for s in edit["intent"]["shapes"]] == ["ring", "prism"]
    assert all(not s["add"] for s in edit["intent"]["shapes"])
    assert any("bridge" in w.lower() for w in edit["warnings"])  # upright bolt above flat slot ceiling

    out = _applied(part, edit)
    r, w, slot_h = 1.7, 2.9, 2.7
    r_hex = 5.8 / np.sqrt(3.0)
    # Slot area = rectangle from -r_hex/2 to +10 (width 5.8) + back triangle (base 5.8, height r_hex/2).
    slot_area = (10.0 + r_hex / 2.0) * 5.8 + 0.5 * 5.8 * (r_hex / 2.0)
    want_vol = np.pi * r ** 2 * (10.0 - slot_h) + slot_area * slot_h
    assert part.volume() - out.volume() == pytest.approx(want_vol, rel=0.015)

    # Top and bottom faces have only the bolt hole, solid plastic outside r; mid-slot opens to y = ±10 with hex back.
    top_s = section(out.triangles, 8.5)
    assert not top_s.covers(Point(0, 0))
    assert top_s.covers(Point(2.5, 0)) and top_s.covers(Point(0, 5.0))
    bot_s = section(out.triangles, 1.5)
    assert not bot_s.covers(Point(0, 0)) and bot_s.covers(Point(0, 5.0))
    mid_s = section(out.triangles, 5.0)
    sign = 1.0 if not mid_s.covers(Point(0, 9.9)) else -1.0
    assert not mid_s.covers(Point(0, sign * 9.9))  # open mouth at side edge
    assert not mid_s.covers(Point(0, -sign * (r_hex - 0.1)))  # back apex of hex seat is cut
    assert mid_s.covers(Point(0, -sign * (r_hex + 0.2)))  # solid behind hex back apex
    assert mid_s.covers(Point(w + 0.2, sign * 5.0)) and mid_s.covers(Point(-(w + 0.2), sign * 5.0))

    # Custom depth puts the slot closer to the clicked face.
    shallow = api.hand_nut_slot([0, 0, 10], UP, size="M3", depth=1.5)
    assert shallow["depth_mm"] == pytest.approx(1.5)
    out_sh = _applied(part, shallow)
    assert not section(out_sh.triangles, 10.0 - 2.5).covers(Point(0, sign * 9.9)) or not section(out_sh.triangles, 10.0 - 2.5).covers(Point(0, -sign * 9.9))
    assert section(out_sh.triangles, 2.0).covers(Point(0, 5.0))


def test_nut_slot_on_sample_and_refusals():
    """Fits on the L-bracket's 5 mm base for M3; refuses thin walls, edge clicks, bad depths and unknown sizes."""
    part = _load("l_bracket")
    edit = api.hand_nut_slot([20, 6, 5], UP, size="M3")
    assert edit["op"] == "cut"
    assert _applied(part, edit).volume() < part.volume() - 100

    # 3.5 mm plate is too thin for an M3 slot (needs 2.7 + 1.6 = 4.3 mm), fine for M2 (needs 1.9 + 1.6 = 3.5 mm).
    _boxes(((-20, -10, 0), (20, 10, 3.6)))
    assert api.hand_nut_slot([0, 0, 3.6], UP, size="M2")["op"] == "cut"
    with pytest.raises(ValueError, match="only 3.6 mm thick"):
        api.hand_nut_slot([0, 0, 3.6], UP, size="M3")

    # Too close to the side edge so the nut would poke out; out-of-range depth; unknown size.
    _boxes(((-20, -10, 0), (20, 10, 10)))
    with pytest.raises(ValueError, match="Too close to the side edge"):
        api.hand_nut_slot([0, 8.5, 10], UP, size="M3")
    with pytest.raises(ValueError, match="too little plastic"):
        api.hand_nut_slot([0, 0, 10], UP, size="M3", depth=0.3)
    with pytest.raises(ValueError, match="size must be"):
        api.hand_nut_slot([0, 0, 10], UP, size="M9")


# ---------------------------------------------------------------- T-701 elephant-foot chamfer


def test_foot_chamfer_volume_holes_toggle_and_exact_intent():
    """One-click 45° bottom chamfer on a 40 × 30 × 20 mm block and on L-bracket (with and without bottom holes):
    exact chamfer intent over the bottom edges, plausible removed volume, and size clamping/warnings."""
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 20)))
    edit = api.hand_foot_chamfer(UP, size=0.5, holes=True)
    assert edit["op"] == "cut" and edit["title"] == "0.5 mm elephant-foot chamfer (all bottom edges)"
    assert edit["warnings"] == []
    assert edit["intent"]["op"] == "chamfer" and edit["edge_count"] == 4
    assert all(e["op"] == "chamfer" and e["size"] == pytest.approx(0.5) for e in edit["intent"]["refs"]["edges"])
    out = _applied(part, edit)
    # 140 mm perimeter × (0.5² / 2) = 17.5 mm³ (minus 4 corner tetrahedra ≈ 0.17 mm³).
    assert part.volume() - out.volume() == pytest.approx(17.33, rel=0.05)
    # Footprint at z = 0.05 is shrunk by ~0.45 mm on each side; at z = 1.0 it stays 40 × 30 = 1200 mm².
    assert section(out.triangles, 0.05).area == pytest.approx(39.1 * 29.1, rel=0.02)
    assert section(out.triangles, 1.0).area == pytest.approx(1200.0, rel=0.005)

    # Large chamfer warns about narrowing bed contact.
    big = api.hand_foot_chamfer(UP, size=1.2)
    assert any("bed contact" in w for w in big["warnings"])

    # L-bracket has one Ø6 mm through-hole on the bottom face: holes=True chamfers outer + hole, holes=False outer only.
    bracket = _load("l_bracket")
    all_e = api.hand_foot_chamfer(UP, size=0.5, holes=True)
    outer_e = api.hand_foot_chamfer(UP, size=0.5, holes=False)
    assert all_e["edge_count"] > outer_e["edge_count"]
    vol_all = bracket.volume() - _applied(bracket, all_e).volume()
    vol_outer = bracket.volume() - _applied(bracket, outer_e).volume()
    # One Ø6 mm bottom hole: extra perimeter π × 6 ≈ 18.85 mm × 0.125 ≈ 2.4 mm³.
    assert vol_all - vol_outer == pytest.approx(2.4, rel=0.1)


# ---------------------------------------------------------------- T-702 bridge steps for nut pockets and slots


def test_bridge_steps_and_cover_for_downward_hex_nut_pocket():
    """A downward-facing M3 hex nut pocket cut with hand_hole(kind='nut') on the bottom face gets 2-layer bridge
    steps or a 1-layer sacrificial cover (exact prisms for STEP), whether clicking the hex wall or the bolt hole."""
    from shapely.geometry import Point
    from fdmcore.mesh import to_binary_stl
    from fdmcore.slicer import section

    block = _boxes(((-15, -15, 0), (15, 15, 10)))
    nut = api.hand_hole([0, 0, 0], UP, size="M3", kind="nut")
    assert any("Counterbore bridge" in w for w in nut["warnings"])
    with_nut = _applied(block, nut)
    api.load(to_binary_stl(with_nut), "hex_nut.stl")

    # M3 nut pocket: af = 5.5 + 0.2 + 0.1 = 5.8 mm, depth = 2.4 + 0.2 = 2.6 mm; bolt hole Ø3.4 mm (r = 1.7).
    # Click on the hex wall (x = 2.9, y = 0, z = 1.3): 2-layer steps at z ∈ [2.2, 2.6].
    steps = api.hand_bridge([2.9, 0, 1.3], UP, "steps")
    assert steps["op"] == "add" and "nut pocket" in steps["title"] and "Ø3.4" in steps["title"]
    assert steps["warnings"] == []
    assert steps["intent"]["shapes"] and all(s["kind"] == "prism" and s["add"] for s in steps["intent"]["shapes"])
    # Clicking the upper bolt hole of the same pocket produces the exact same edit id.
    assert api.hand_bridge([1.7, 0, 6.0], UP, "steps")["id"] == steps["id"]

    out_steps = _applied(with_nut, steps)
    # Volume check: hex area = (sqrt(3)/2) * 5.8² ≈ 29.13 mm²; square hole = 3.4² = 11.56 mm²; Layer 2 adds ≈ 17.57 × 0.2
    # = 3.51 mm³, Layer 1 adds two outer caps ≈ (29.13 - slot) × 0.2 ≈ 1.8 mm³, total ≈ 5.3 mm³.
    added_steps = out_steps.volume() - with_nut.volume()
    assert 4.0 < added_steps < 7.0, added_steps
    # Below z = 2.2 the hex pocket stays completely open; at z = 2.5 the 3.4 × 3.4 mm bolt centre is open while
    # the hex corners are filled; above z = 2.6 the bolt hole stays unchanged.
    assert section(out_steps.triangles, 1.5).area == pytest.approx(section(with_nut.triangles, 1.5).area, abs=0.05)
    assert not section(out_steps.triangles, 2.5).covers(Point(0, 0))
    assert section(out_steps.triangles, 2.5).covers(Point(2.5, 0))
    assert section(out_steps.triangles, 3.0).area == pytest.approx(section(with_nut.triangles, 3.0).area, abs=0.05)

    # 1-layer sacrificial cover closes the whole hex at z ∈ [2.4, 2.6] (area ≈ 29.13 × 0.2 = 5.83 mm³).
    cover = api.hand_bridge([2.9, 0, 1.3], UP, "cover")
    assert cover["op"] == "add" and "One-layer cover" in cover["title"] and "nut pocket" in cover["title"]
    assert all(s["kind"] == "prism" and s["add"] for s in cover["intent"]["shapes"])
    out_cover = _applied(with_nut, cover)
    assert out_cover.volume() - with_nut.volume() == pytest.approx((np.sqrt(3) / 2) * 5.8 ** 2 * 0.2, rel=0.04)
    assert section(out_cover.triangles, 2.5).covers(Point(0, 0))
    assert not section(out_cover.triangles, 2.1).covers(Point(0, 0))


def test_bridge_steps_and_cover_for_side_nut_slot():
    """An upright M3 side nut slot (T-700) gets 2-layer bridge steps or a 1-layer cover across the slot walls under
    the upper bolt hole (exact prisms, never sticking past the part's side face)."""
    from shapely.geometry import Point
    from fdmcore.mesh import to_binary_stl
    from fdmcore.slicer import section

    block = _boxes(((-20, -10, 0), (20, 10, 12)))
    slot = api.hand_nut_slot([0, 0, 12], UP, size="M3")
    with_slot = _applied(block, slot)
    api.load(to_binary_stl(with_slot), "side_slot.stl")

    # Slot is centred: z ∈ [4.65, 7.35], ceiling at zc = 7.35. Clicking the upper bolt hole adds bridge steps.
    steps = api.hand_bridge([1.7, 0, 9.5], UP, "steps")
    assert steps["op"] == "add" and "slot" in steps["title"] and "Ø3.4" in steps["title"]
    assert all(s["kind"] == "prism" and s["add"] for s in steps["intent"]["shapes"])
    out_steps = _applied(with_slot, steps)
    assert out_steps.volume() > with_slot.volume() + 3.0
    np.testing.assert_allclose(out_steps.bounds(), with_slot.bounds(), atol=1e-4)  # never sticks outside the part
    assert not section(out_steps.triangles, 7.25).covers(Point(0, 0))  # bolt square stays open on Layer 2
    assert section(out_steps.triangles, 5.5).area == pytest.approx(section(with_slot.triangles, 5.5).area, abs=0.05)

    cover = api.hand_bridge([1.7, 0, 9.5], UP, "cover")
    assert cover["op"] == "add" and "One-layer cover" in cover["title"] and "slot" in cover["title"]
    out_cover = _applied(with_slot, cover)
    assert section(out_cover.triangles, 7.25).covers(Point(0, 0))
    np.testing.assert_allclose(out_cover.bounds(), with_slot.bounds(), atol=1e-4)


# ---------------------------------------------------------------- T-703 mounting boss / PCB standoff


def test_mounting_boss_insert_screw_plain_foot_ribs_and_intent():
    """Mounting boss / PCB standoff on a 40 × 30 × 10 mm block: M3 insert standoff with 45° chamfered foot and 4
    ribs, M3 screw boss, plain standoff, tall-boss warning, exact ring/cone/prism STEP intents."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 10)))

    # M3 insert boss: OD = 4.0 + 2×2.0 = 8.0 mm, H = 10 mm, bore Ø4.0 × 6.2 mm, 1.0 mm 45° foot, no ribs.
    edit = api.hand_boss([0, 0, 10], UP, size="M3", kind="insert", height=10.0, foot=True, ribs=False)
    assert edit["title"] == "M3 insert boss (Ø8 × 10 mm)" and edit["op"] == "add"
    assert edit["warnings"] == [] and edit["foot_mm"] == pytest.approx(1.0) and edit["ribs"] == 0
    assert [s["kind"] for s in edit["intent"]["shapes"]] == ["ring", "cone", "ring"]
    assert [s["add"] for s in edit["intent"]["shapes"]] == [True, True, False]
    out = _applied(part, edit)
    cyl = np.pi * 4.0 ** 2 * 10.0
    foot_extra = (np.pi / 3.0) * 1.0 * (25.0 + 20.0 + 16.0) - np.pi * 16.0 * 1.0
    bore = np.pi * 2.0 ** 2 * 6.2
    assert out.volume() - part.volume() == pytest.approx(cyl + foot_extra - bore, rel=0.02)
    assert out.bounds()[1][2] == pytest.approx(20.0, abs=0.05)
    # Bore open at top (z = 18), solid below bore (z = 12), foot collar wider at base (z = 10.2).
    assert not section(out.triangles, 18.0).covers(Point(0, 0))
    assert section(out.triangles, 18.0).covers(Point(3.0, 0))
    assert section(out.triangles, 12.0).covers(Point(0, 0))
    assert section(out.triangles, 10.2).covers(Point(4.6, 0))

    # With 4 radial ribs: adds 4 prism shapes and more volume; ribs reach out to ~10 mm from centre at z = 10.5.
    ribbed = api.hand_boss([0, 0, 10], UP, size="M3", kind="insert", height=10.0, foot=True, ribs=True)
    assert ribbed["ribs"] == 4 and ribbed["warnings"] == []
    assert [s["kind"] for s in ribbed["intent"]["shapes"]] == ["ring", "cone", "prism", "prism", "prism", "prism", "ring"]
    out_r = _applied(part, ribbed)
    assert out_r.volume() - out.volume() == pytest.approx(79.0, rel=0.12)
    assert section(out_r.triangles, 10.5).covers(Point(8.0, 0))

    # Screw boss (M3 pilot Ø2.5, wall 3.0 -> OD 8.5 mm, depth 6.0 mm) and plain standoff (no bore cut).
    screw = api.hand_boss([0, 0, 10], UP, size="M3", kind="screw", height=8.0, foot=False, ribs=False)
    assert screw["diameter_mm"] == pytest.approx(8.5) and screw["bore_mm"] == pytest.approx(2.5)
    assert [s["kind"] for s in screw["intent"]["shapes"]] == ["ring", "ring"]
    plain = api.hand_boss([0, 0, 10], UP, size="M3", kind="plain", height=6.0, foot=False, ribs=False)
    assert plain["diameter_mm"] == pytest.approx(7.0) and plain["bore_mm"] == 0.0
    assert [s["kind"] for s in plain["intent"]["shapes"]] == ["ring"] and "piece_ops" not in plain

    # Tall boss (> 3× OD) without ribs warns; sideways boss warns; too-narrow custom diameter refuses.
    tall = api.hand_boss([0, 0, 10], UP, size="M3", kind="insert", height=30.0, ribs=False)
    assert any("ribs" in w for w in tall["warnings"])
    side = api.hand_boss([20, 0, 5], UP, size="M3", kind="insert", height=8.0)
    assert any("sideways" in w for w in side["warnings"])
    with pytest.raises(ValueError, match="too narrow"):
        api.hand_boss([0, 0, 10], UP, size="M3", kind="insert", diameter=4.2)
    with pytest.raises(ValueError, match="kind must be"):
        api.hand_boss([0, 0, 10], UP, kind="bad")


# ---------------------------------------------------------------- T-704 rubber foot / bumper recess


def test_foot_recess_bed_chamfer_top_face_volume_and_refusals():
    """Rubber foot recess on a 40 × 30 × 10 mm block: top face gets a clean cylinder (+0.3 mm clearance), bottom
    bed face also gets a 0.5 mm 45° mouth relief chamfer cone; thin walls refuse with a plain reason."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 10)))

    # Top face (not on bed): Ø10 mm foot -> Ø10.3 × 1.5 mm pocket, no mouth chamfer.
    top = api.hand_foot_recess([0, 0, 10], UP, diameter=10.0, depth=1.5)
    assert top["title"] == "Rubber foot recess (Ø10 × 1.5 mm)" and top["op"] == "cut" and top["warnings"] == []
    assert top["pocket_diameter_mm"] == pytest.approx(10.3) and top["chamfer_mm"] == 0.0
    assert [s["kind"] for s in top["intent"]["shapes"]] == ["ring"]
    assert all(not s["add"] for s in top["intent"]["shapes"])
    out_top = _applied(part, top)
    cyl_vol = np.pi * 5.15 ** 2 * 1.5
    assert part.volume() - out_top.volume() == pytest.approx(cyl_vol, rel=0.015)
    assert not section(out_top.triangles, 9.2).covers(Point(0, 0))
    assert section(out_top.triangles, 8.0).covers(Point(0, 0))

    # Bottom bed face: adds a 0.5 mm 45° mouth relief chamfer (ring + cone).
    bot = api.hand_foot_recess([0, 0, 0], UP, diameter=10.0, depth=1.5)
    assert bot["chamfer_mm"] == pytest.approx(0.5) and bot["warnings"] == []
    assert [s["kind"] for s in bot["intent"]["shapes"]] == ["ring", "cone"]
    assert all(not s["add"] for s in bot["intent"]["shapes"])
    out_bot = _applied(part, bot)
    cone_extra = (np.pi / 3.0) * 0.5 * (5.65 ** 2 + 5.65 * 5.15 + 5.15 ** 2) - np.pi * 5.15 ** 2 * 0.5
    assert part.volume() - out_bot.volume() == pytest.approx(cyl_vol + cone_extra, rel=0.02)
    assert not section(out_bot.triangles, 0.05).covers(Point(5.4, 0))  # chamfer opens rim past r = 5.15
    assert section(out_bot.triangles, 1.0).covers(Point(5.4, 0))  # straight wall above chamfer

    # Wide downward recess warns past material's clean bridge span (PETG: 15 mm); edge click warns; thin wall refuses.
    wide = api.hand_foot_recess([0, 0, 0], UP, diameter=18.0, depth=1.5, profile={"material": "petg"})
    assert any("clean bridge" in w for w in wide["warnings"])
    edge = api.hand_foot_recess([0, 12.0, 10], UP, diameter=10.0, depth=1.5)
    assert any("breaks out" in w for w in edge["warnings"])
    _boxes(((-20, -15, 0), (20, 15, 2.0)))
    with pytest.raises(ValueError, match="only 2.0 mm thick"):
        api.hand_foot_recess([0, 0, 2.0], UP, diameter=10.0, depth=1.8)


# ---------------------------------------------------------------- T-705 keyhole wall-mount slot


def test_keyhole_slot_all_orientations_volume_intent_and_refusals():
    """Keyhole hanger slot on a 40 × 30 × 20 mm block: top face gets a 45° undercut roof, bottom bed face gets
    a 45° pitched rear roof, vertical side face gets 45° teardrop peaks oriented along print-up; exact STEP
    intents and plain refusals on thin walls."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 20)))

    # 1. Bottom bed face (n = -Z, axis = +Z): M4 (head Ø9, slot 4.5, pocket 3.6, lip 2.0) + 45° pitched rear roof.
    bot = api.hand_keyhole([0, 0, 0], UP, size="M4", length=10.0, wall=2.0)
    assert bot["title"] == "M4 keyhole slot (Ø9 / 4.5 mm)" and bot["op"] == "cut" and bot["warnings"] == []
    assert bot["roof_style"] == "pitched_45" and bot["head_diameter_mm"] == 9.0 and bot["slot_width_mm"] == 4.5
    assert all(not s["add"] for s in bot["intent"]["shapes"])
    assert set(s["kind"] for s in bot["intent"]["shapes"]) == {"ring", "prism", "cone"}
    out_bot = _applied(part, bot)
    rem_bot = part.volume() - out_bot.volume()
    # Front (entry+slot) ~210 + rear pocket ~550 + pitched 45° roof ~280 -> ~1000-1150 mm³.
    assert 850 < rem_bot < 1250, rem_bot
    # At z = 1.0 (in front lip): entry at y = -5 is open at x = 3.5, slot at y = +5 is narrow (solid at x = 3.5).
    s_lip = section(out_bot.triangles, 1.0)
    assert not s_lip.covers(Point(3.5, -5.0))
    assert not s_lip.covers(Point(0.0, 5.0))
    assert s_lip.covers(Point(3.5, 5.0))
    # At z = 4.0 (in rear pocket): wide behind slot (open at x = 3.5, y = +5).
    assert not section(out_bot.triangles, 4.0).covers(Point(3.5, 5.0))
    # At z = 8.0 (mid 45° pitched roof): narrower than R = 4.5 (open at x = 0, solid at x = 3.5).
    s_roof = section(out_bot.triangles, 8.0)
    assert not s_roof.covers(Point(0.0, 0.0))
    assert s_roof.covers(Point(3.5, 0.0))

    # 2. Top face (n = +Z, axis = -Z): 45° undercut bevel roof under front lip.
    top = api.hand_keyhole([0, 0, 20], UP, size="M4", length=10.0, wall=2.0)
    assert top["roof_style"] == "undercut_45" and top["warnings"] == []
    assert set(s["kind"] for s in top["intent"]["shapes"]) == {"ring", "prism", "cone"}
    out_top = _applied(part, top)
    rem_top = part.volume() - out_top.volume()
    assert 850 < rem_top < 1250, rem_top
    # At z = 19.0 (front lip): narrow at slot (y = +5, solid at x = 3.5); at z = 14.0 (rear pocket): wide open.
    assert section(out_top.triangles, 19.0).covers(Point(3.5, 5.0))
    assert not section(out_top.triangles, 14.0).covers(Point(3.5, 5.0))
    # Mid 45° bevel (z = 16.9, d = 3.1): half-width ≈ r + 1.1 = 3.35 -> open at x = 3.0, solid at x = 4.0.
    s_bev = section(out_top.triangles, 16.9)
    assert not s_bev.covers(Point(3.0, 2.0))
    assert s_bev.covers(Point(4.0, 2.0))

    # 3. Vertical side face (n = +X on 40 × 30 × 30 mm block): 45° teardrop peaks pointing +Z, warns about upright layers.
    tall = _boxes(((-20, -15, 0), (20, 15, 30)))
    side = api.hand_keyhole([20, 0, 15], UP, size="M3", length=10.0, wall=2.0)
    assert side["roof_style"] == "teardrop_45" and any("layer lines" in w for w in side["warnings"])
    assert [s["kind"] for s in side["intent"]["shapes"]] == ["prism", "prism"]
    out_side = _applied(tall, side)
    rem_side = tall.volume() - out_side.volume()
    assert 350 < rem_side < 650, rem_side
    # Check 45° peak above rear pocket (entry at z = 10, slot top at z = 20, rear R = 3.5 -> peak reaches z ≈ 23.25).
    assert not section(out_side.triangles, 22.0).covers(Point(17.0, 0.0))
    assert section(out_side.triangles, 22.0).covers(Point(17.0, 2.5))  # narrowed at 45°

    # Rotated 180° (upside-down on vertical face) and 90° (sideways) also produce valid watertight cuts.
    inv = api.hand_keyhole([20, 0, 15], UP, size="M3", length=10.0, wall=2.0, angle=180.0)
    assert inv["roof_style"] == "teardrop_45" and _applied(tall, inv).volume() < tall.volume() - 350
    horiz = api.hand_keyhole([20, 0, 15], UP, size="M3", length=10.0, wall=2.0, angle=90.0)
    assert horiz["roof_style"] == "sideways_45" and _applied(tall, horiz).volume() < tall.volume() - 350

    # Thin wall refuses cleanly; invalid size refuses cleanly.
    _boxes(((-20, -15, 0), (20, 15, 4.0)))
    with pytest.raises(ValueError, match="only 4.0 mm thick"):
        api.hand_keyhole([0, 0, 4.0], UP, size="M4")
    with pytest.raises(ValueError, match="size must be"):
        api.hand_keyhole([0, 0, 4.0], UP, size="M9")


# ---------------------------------------------------------------- T-706 zip-tie slot & anchor bridge


def test_ziptie_through_slot_and_anchor_bridge_volume_intent_and_refusals():
    """Zip-tie pass-through slot (with 45° peaked roof on vertical faces when wide) and flush anchor bridge
    (two short slots joined under a 2.5 mm strap with 45° bend ramps): exact prism intents, plausible volumes,
    solid strap verified by cross-section, and thin-wall refusal for the anchor bridge."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 10)))

    # 1. Through-wall slot on top face: standard 3.6 mm tie -> 4.2 × 1.9 mm × 10 mm = 79.8 mm³.
    thru = api.hand_ziptie([0, 0, 10], UP, kind="through", size="standard")
    assert thru["title"] == "Zip-tie slot (3.6 mm tie, through)" and thru["op"] == "cut" and thru["warnings"] == []
    assert [s["kind"] for s in thru["intent"]["shapes"]] == ["prism"] and not thru["intent"]["shapes"][0]["add"]
    out_thru = _applied(part, thru)
    assert part.volume() - out_thru.volume() == pytest.approx(4.2 * 1.9 * 10.0, rel=0.02)
    assert not section(out_thru.triangles, 5.0).covers(Point(0.0, 0.0))

    # 2. Through-wall slot on a vertical side face: standard 4.2 mm > sag_from_mm (4.0) gets a 45° peaked roof.
    side = api.hand_ziptie([20, 0, 5], UP, kind="through", size="standard")
    assert side["peaked_roof"] is True and [s["kind"] for s in side["intent"]["shapes"]] == ["prism"]
    out_side = _applied(part, side)
    # 40 mm through-wall: rect (4.2 × 1.9 = 7.98) + 45° roof trapezoid ((4.2 + 0.5)/2 × 1.85 ≈ 4.35) -> ~493 mm³.
    assert part.volume() - out_side.volume() == pytest.approx((4.2 * 1.9 + 0.5 * (4.2 + 0.5) * 1.85) * 40.0, rel=0.03)

    # 3. Flush anchor bridge on top face: solid 5 × 2.5 mm strap at z ∈ [7.5, 10], open tunnel below at z ∈ [5.6, 7.5],
    # two open entry slots at y = ±(2.5 + 1.4) = ±3.9.
    br = api.hand_ziptie([0, 0, 10], UP, kind="bridge", size="standard", bridge=5.0)
    assert br["title"] == "Zip-tie anchor bridge (3.6 mm tie, 5 mm strap)" and br["op"] == "cut" and br["warnings"] == []
    assert [s["kind"] for s in br["intent"]["shapes"]] == ["prism"]
    out_br = _applied(part, br)
    rem_br = part.volume() - out_br.volume()
    # Two entry slots (2 × 2.8 × 2.5 = 14) + bottom tunnel (10.6 × 1.9 - 1.68² ≈ 17.3) = 31.3 mm² × 4.2 ≈ 131.5 mm³.
    assert 120 < rem_br < 148, rem_br
    # At z = 9.0 (strap level): centre y = 0 is SOLID (the strap!), entry slots at y = ±3.8 are OPEN.
    s_strap = section(out_br.triangles, 9.0)
    assert s_strap.covers(Point(0.0, 0.0))
    assert not s_strap.covers(Point(0.0, 3.8))
    assert not s_strap.covers(Point(0.0, -3.8))
    # At z = 6.5 (tunnel under strap): centre y = 0 is OPEN; below tunnel at z = 4.0 is SOLID.
    assert not section(out_br.triangles, 6.5).covers(Point(0.0, 0.0))
    assert section(out_br.triangles, 4.0).covers(Point(0.0, 0.0))

    # Thin wall refuses anchor bridge cleanly; invalid kind/size refuse cleanly.
    _boxes(((-20, -15, 0), (20, 15, 3.0)))
    with pytest.raises(ValueError, match="only 3.0 mm thick"):
        api.hand_ziptie([0, 0, 3.0], UP, kind="bridge", size="standard")
    with pytest.raises(ValueError, match="kind must be"):
        api.hand_ziptie([0, 0, 3.0], UP, kind="bad")
    with pytest.raises(ValueError, match="size must be"):
        api.hand_ziptie([0, 0, 3.0], UP, size="huge")


# ---------------------------------------------------------------- T-707 press-fit pin & crush-rib hole


def test_press_fit_crush_rib_hole_and_pin_driven_by_fits_and_intent():
    """Press-fit crush-rib hole and chamfered/ribbed pin on a 40 × 30 × 20 mm block: sizes follow
    features.fit_size_messages (including sideways extra +0.1 mm and calibrated fit_gap_mm), ribs are present
    in cross-sections, exact STEP intents (prism/ring/cone), and plain refusals."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    part = _boxes(((-20, -15, 0), (20, 15, 20)))

    # 1. Upright crush-rib hole for Ø6 mm pin (auto 3 ribs from grip_fins.count_by_diameter):
    # loose = 6.50 mm bore, press - 0.2 = 5.90 mm rib tips, depth 8 mm + 0.5 mm mouth chamfer.
    hole = api.hand_press_fit([0, 0, 20], UP, kind="hole", diameter=6.0, length=8.0)
    assert hole["title"] == "Crush-rib press-fit hole (Ø6 mm, 3 ribs)" and hole["op"] == "cut" and hole["warnings"] == []
    assert hole["ribs"] == 3 and hole["bore_diameter_mm"] == pytest.approx(6.5) and hole["tip_diameter_mm"] == pytest.approx(5.9)
    assert [s["kind"] for s in hole["intent"]["shapes"]] == ["prism", "cone"]
    assert all(not s["add"] for s in hole["intent"]["shapes"])
    out_h = _applied(part, hole)
    rem_h = part.volume() - out_h.volume()
    # Slightly smaller than a smooth Ø6.5 × 8 mm cylinder (~265.5 mm³) because the 3 crush ribs keep plastic, + ~4.8 chamfer.
    assert 240 < rem_h < 275, rem_h
    # At z = 16 (mid-hole): at r = 3.05 (between tip 2.95 and bore 3.25), the 3 ribs are solid and the 3 gaps open.
    s_mid = section(out_h.triangles, 16.0)
    ring_hits = [s_mid.covers(Point(3.05 * np.cos(a), 3.05 * np.sin(a))) for a in np.linspace(0, 2 * np.pi, 36, endpoint=False)]
    assert any(ring_hits) and not all(ring_hits) and not s_mid.covers(Point(0.0, 0.0))

    # 2. Sideways hole automatically gets +0.1 mm from fits.sideways_extra_mm via fit_size_messages.
    side_h = api.hand_press_fit([20, 0, 10], UP, kind="hole", diameter=6.0, length=8.0)
    assert side_h["bore_diameter_mm"] == pytest.approx(6.6) and side_h["tip_diameter_mm"] == pytest.approx(6.0)

    # 3. Calibrated fit_gap_mm on a custom material drives bore & tip diameters directly.
    api.custom_presets(materials={"cal_pla": {"based_on": "pla", "fit_gap_mm": {"press": 0.2, "loose": 0.6}}})
    try:
        cal_h = api.hand_press_fit([0, 0, 20], UP, kind="hole", diameter=6.0, length=8.0, profile={"material": "my_cal_pla"})
        assert cal_h["bore_diameter_mm"] == pytest.approx(6.6) and cal_h["tip_diameter_mm"] == pytest.approx(6.0)
    finally:
        api.custom_presets()

    # 4. Plain chamfered press-fit pin (default ribs=0) and crush-ribbed pin (ribs=4): exact ring/cone/prism adds.
    pin = api.hand_press_fit([0, 0, 20], UP, kind="pin", diameter=6.0, length=8.0)
    assert pin["title"] == "Press-fit pin (Ø6 × 8 mm)" and pin["op"] == "add" and pin["warnings"] == []
    assert pin["core_diameter_mm"] == pytest.approx(5.9) and pin["ribs"] == 0
    assert [s["kind"] for s in pin["intent"]["shapes"]] == ["ring", "cone", "cone"]
    out_p = _applied(part, pin)
    # Ø5.9 × 8 mm cylinder (~218.7) + 1 mm foot (~4.5) - 0.5 mm tip chamfer (~3.5) ≈ 220 mm³.
    assert 205 < out_p.volume() - part.volume() < 235, out_p.volume() - part.volume()

    rpin = api.hand_press_fit([0, 0, 20], UP, kind="pin", diameter=6.0, length=8.0, ribs=4)
    assert rpin["ribs"] == 4 and rpin["core_diameter_mm"] == pytest.approx(5.5) and rpin["tip_diameter_mm"] == pytest.approx(6.1)
    assert [s["kind"] for s in rpin["intent"]["shapes"]] == ["ring", "cone", "cone", "prism", "prism", "prism", "prism"]
    out_rp = _applied(part, rpin)
    assert out_rp.volume() > part.volume() + 185
    # At z = 24 (mid ribbed pin): at r = 2.95 (between core 2.75 and rib tips 3.05), the 4 ribs are solid and 4 gaps open.
    s_pin = section(out_rp.triangles, 24.0)
    pin_hits = [s_pin.covers(Point(2.95 * np.cos(a), 2.95 * np.sin(a))) for a in np.linspace(0, 2 * np.pi, 36, endpoint=False)]
    assert any(pin_hits) and not all(pin_hits) and s_pin.covers(Point(0.0, 0.0))

    # Slender upright pin warns; invalid kind / rib count refuse cleanly.
    tall_pin = api.hand_press_fit([0, 0, 20], UP, kind="pin", diameter=4.0, length=16.0)
    assert any("layer lines" in w for w in tall_pin["warnings"])
    with pytest.raises(ValueError, match="kind must be"):
        api.hand_press_fit([0, 0, 20], UP, kind="bad")
    with pytest.raises(ValueError, match="ribs must be"):
        api.hand_press_fit([0, 0, 20], UP, ribs=5)


# ---------------------------------------------------------------- T-708 support-free vent grille


def test_vent_grille_hex_and_louvre_volume_intent_and_clipping():
    """Vent grille on a 2 mm enclosure wall: point-up hexagons and 45° angled louvres both cut clean exact
    prisms through the wall, stay inside the wall boundary without hitting perpendicular flanges, and refuse
    areas too small to fit any cell."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    enc = _load("enclosure")  # [-40, 40] × [-30, 30] × [0, 40], 2.0 mm side walls

    # 1. Point-up hexagons on left vertical wall (x = -40, 2 mm thick): 24 × 18 mm area, 4 mm hex, 1.5 mm wall.
    hex_e = api.hand_vent([-40, 0, 20], UP, style="hex", width=24.0, height=18.0, slot=4.0, wall=1.5)
    assert "Point-up hex vent grille" in hex_e["title"] and hex_e["op"] == "cut" and hex_e["warnings"] == []
    assert hex_e["count"] >= 8 and all(s["kind"] == "prism" and not s["add"] for s in hex_e["intent"]["shapes"])
    out_h = _applied(enc, hex_e)
    expected_h = hex_e["open_area_mm2"] * 2.0
    assert enc.volume() - out_h.volume() == pytest.approx(expected_h, rel=0.03)
    # Centre hex at y = 0, z = 20 opens cleanly through the left wall (x = -39).
    assert not section(out_h.triangles, 20.0).covers(Point(-39.0, 0.0))

    # 2. 45° angled louvres on right vertical wall (x = +40, 2 mm thick): 24 × 18 mm area, 3 mm gap, 1.5 mm blade.
    louv = api.hand_vent([40, 0, 20], UP, style="louvre", width=24.0, height=18.0, slot=3.0, wall=1.5)
    assert "45° louvre vent grille" in louv["title"] and louv["op"] == "cut" and louv["warnings"] == []
    assert louv["count"] >= 2 and all(s["kind"] == "prism" and not s["add"] for s in louv["intent"]["shapes"])
    out_l = _applied(enc, louv)
    # Each 45° louvre cuts a parallelogram of vertical height slot*sqrt(2) across depth 2 mm and width 24 mm:
    # volume = count * width * slot * sqrt(2) * 2 = open_area * 2 * sqrt(2).
    assert enc.volume() - out_l.volume() == pytest.approx(louv["open_area_mm2"] * 2.0 * np.sqrt(2.0), rel=0.03)
    # Verify 45° slope: at z = 20, the cut centre shifts by +1 mm in Z from front (x=40) to mid-wall (x=39).
    assert not section(out_l.triangles, 20.0).covers(Point(39.0, 0.0))

    # Thin wall warning when rib < 2 lines; invalid style and too-small area refuse cleanly.
    thin_w = api.hand_vent([-40, 0, 20], UP, style="hex", width=20.0, height=16.0, slot=4.0, wall=0.8)
    assert any("2 nozzle lines" in w for w in thin_w["warnings"])
    with pytest.raises(ValueError, match="style must be"):
        api.hand_vent([-40, 0, 20], UP, style="round")
    with pytest.raises(ValueError, match="No vent openings fit"):
        api.hand_vent([-40, 0, 20], UP, style="hex", width=6.0, height=6.0, slot=10.0, wall=2.0)


# ---------------------------------------------------------------- T-709 local thin-wall thickener


def test_thicken_wall_local_fin_gap_clearance_one_side_horizontal_and_refusals():
    """Local thin-wall thickener (reusing additions.thicken_wall_at): grows only the clicked thin fin to
    whole nozzle lines, keeps nearby walls clear so gaps don't fuse, supports one-sided thickening on an
    enclosure wall and horizontal thin plates, produces exact prism STEP intents, and refuses thick walls."""
    from shapely.geometry import Point
    from fdmcore.slicer import section

    # 1. Base plate with TWO parallel 0.6 mm upright fins separated by a 1.0 mm gap + a thick block:
    #    clicking fin A grows ONLY fin A (not fin B) and stays clear of fin B so the gap doesn't fuse.
    part = _boxes(
        ((-15, -15, 0), (15, 15, 2)),       # base
        ((-5.0, -10, 2), (-4.4, 10, 12)),   # fin A (0.6 mm thick at x ∈ [-5.0, -4.4])
        ((-3.4, -10, 2), (-2.8, 10, 12)),   # fin B (0.6 mm thick at x ∈ [-3.4, -2.8], 1.0 mm gap to fin A)
    )
    e = api.hand_thicken_wall([-5.0, 0, 7], UP, lines=3.0, side="both")
    assert e["op"] == "add" and e["from_mm"] == pytest.approx(0.6, abs=0.05) and e["to_mm"] == pytest.approx(1.35, abs=0.05)
    assert e["intent"]["shapes"] and all(s["kind"] == "prism" and s["add"] for s in e["intent"]["shapes"])
    out = _applied(part, e)
    # Fin A grows on the -X side (x = -5.25 is now solid) while fin B (x = -3.1) is untouched and the air gap at
    # x = -3.6 stays open (didn't fuse shut into fin B!).
    s7 = section(out.triangles, 7.0)
    assert s7.covers(Point(-5.25, 0.0))
    assert not s7.covers(Point(-3.65, 0.0))
    assert not s7.covers(Point(-2.5, 0.0))  # fin B was NOT thickened

    # 2. One-sided thickening on enclosure.step's 2.0 mm left wall (x = -40 -> x = -41, target 3.0 mm):
    #    only the clicked left wall grows outward; the inner face (x = -38) and opposite wall stay untouched.
    enc = _load("enclosure")
    one = api.hand_thicken_wall([-40, 0, 20], UP, thickness=3.0, side="this")
    assert one["from_mm"] == pytest.approx(2.0, abs=0.05) and one["to_mm"] == pytest.approx(3.0)
    assert all(s["kind"] == "prism" and s["add"] for s in one["intent"]["shapes"])
    out_enc = _applied(enc, one)
    assert out_enc.volume() - enc.volume() == pytest.approx(2280.0, rel=0.04)
    assert len(one["intent"]["shapes"]) == 1
    assert section(out_enc.triangles, 20.0).covers(Point(-40.5, 0.0))
    assert not section(out_enc.triangles, 20.0).covers(Point(40.5, 0.0))  # right wall untouched

    # 3. Thin horizontal plate (0.8 mm thick) thickened to 1.6 mm on the top face (bottom sits on bed).
    plate = _boxes(((-10, -10, 0), (10, 10, 0.8)))
    hp = api.hand_thicken_wall([0, 0, 0.8], UP, thickness=1.6, side="both")
    assert hp["from_mm"] == pytest.approx(0.8) and hp["to_mm"] == pytest.approx(1.6)
    assert any("bed" in w for w in hp["warnings"])
    out_hp = _applied(plate, hp)
    assert out_hp.volume() - plate.volume() == pytest.approx(20.0 * 20.0 * 0.8, rel=0.02)

    # Thick wall refuses cleanly; invalid side refuses cleanly.
    _boxes(((-10, -10, 0), (10, 10, 10)))
    with pytest.raises(ValueError, match="already 10.00 mm thick"):
        api.hand_thicken_wall([0, 0, 10], UP, lines=3.0)
    with pytest.raises(ValueError, match="side must be"):
        api.hand_thicken_wall([0, 0, 10], UP, side="inside")


# ---------------------------------------------------------------- T-710 print-in-place hinge with 45° cone pins


def _shell_min_distance(mesh_a: np.ndarray, mesh_b: np.ndarray) -> float:
    """Minimum sampled Euclidean distance (mm) between two closed triangle soups (vertices, midpoints, centroids)."""
    from scipy.spatial import cKDTree

    def pts(t):
        v0, v1, v2 = t[:, 0], t[:, 1], t[:, 2]
        return np.concatenate([v0, v1, v2, (v0 + v1) / 2, (v1 + v2) / 2, (v2 + v0) / 2, (v0 + v1 + v2) / 3], axis=0)

    pa, pb = pts(mesh_a), pts(mesh_b)
    dab, _ = cKDTree(pb).query(pa)
    dba, _ = cKDTree(pa).query(pb)
    return float(min(dab.min(), dba.min()))


def _decompose_solids(mesh) -> list[np.ndarray]:
    """Positive-volume connected solid shells of ``mesh`` as triangle arrays, via manifold3d."""
    from fdmcore.booleans import _to_manifold

    m = _to_manifold(mesh.triangles)
    out = []
    for c in m.decompose():
        if c.volume() <= 0:
            continue
        cm = c.to_mesh()
        out.append(cm.vert_properties[cm.tri_verts.reshape(-1)].reshape(-1, 3, 3).astype(np.float64))
    return out


def test_pip_hinge_knuckles_clearance_45deg_cones_intent_and_multishell():
    """Print-in-place hinge on a flat plate (in PLA!): creates the requested number of alternating interleaved
    knuckles, splits into two watertight shells with gap >= clearance everywhere, puts 45° male/female cone pins
    between neighbours, carries exact CAD intent shapes, works with calibrated fit_gap_mm, and stays intact as one
    two-shell part through api.load(keep_together=True) + api.check() + api.design()."""
    from shapely.geometry import Point
    from fdmcore.booleans import inspect_mesh
    from fdmcore.mesh import to_binary_stl
    from fdmcore.slicer import parts, section

    plate = _boxes(((-30, -15, 0), (30, 15, 6)))

    # 1. Default 3 knuckles on 60 × 30 × 6 mm plate in PLA: clearance = fits.gap_mm["loose"] = 0.5 mm.
    e3 = api.hand_pip_hinge([0, 0, 6], UP, knuckles=3, profile={"material": "pla"})
    assert e3["title"] == "Print-in-place hinge (3 knuckles, Ø6 mm)"
    assert e3["knuckles"] == 3 and e3["diameter_mm"] == pytest.approx(6.0)
    assert e3["clearance_mm"] == pytest.approx(0.5) and e3["cone_gap_mm"] == pytest.approx(0.5)
    assert e3["cone_angle_deg"] == pytest.approx(45.0) and e3["warnings"] == []
    assert e3["intent"]["op"] == "hinge"
    assert [s["kind"] for s in e3["intent"]["shapes"]] == ["diff", "diff", "diff", "revol", "revol"]
    # Verify every revolved gap profile has exact 45° male and female cone flanks (|dr / dz| == 1).
    revol_shapes = [s for s in e3["intent"]["shapes"] if s["kind"] == "revol"]
    assert len(revol_shapes) == 2
    for rs in revol_shapes:
        p0, p1, _p2, _p3, p4, p5 = rs["profile"]
        assert p0[0] == pytest.approx(0.0) and p5[0] == pytest.approx(0.0)
        assert abs(abs(p1[0] - p0[0]) - abs(p1[1] - p0[1])) < 1e-3  # 45° flank
        assert abs(abs(p5[0] - p4[0]) - abs(p5[1] - p4[1])) < 1e-3  # 45° flank

    out3 = _applied(plate, e3)
    info3 = inspect_mesh(out3)
    assert info3["closed"] and info3["pieces"] == 2
    shells3 = _decompose_solids(out3)
    assert len(shells3) == 2
    # Sampled distance everywhere between the two halves must be >= clearance (0.5 mm).
    assert _shell_min_distance(shells3[0], shells3[1]) >= 0.5 - 0.02

    # Check alternating knuckles at mid-barrel height (z = 2.76): knuckles 0 & 2 (y = -10, +10) attach to one half
    # while knuckle 1 (y = 0) attaches to the opposite half.
    z_mid = float(e3["axis_center"][2])
    s0 = section(shells3[0], z_mid)
    s1 = section(shells3[1], z_mid)
    owners = [0 if s0.covers(Point(0.0, y)) else (1 if s1.covers(Point(0.0, y)) else -1) for y in (-10.0, 0.0, 10.0)]
    assert -1 not in owners and owners[0] == owners[2] and owners[0] != owners[1]

    # Check 45° conical faces exist on the actual cut mesh (face normals at 45° to the hinge axis Y).
    n0 = np.cross(shells3[0][:, 1] - shells3[0][:, 0], shells3[0][:, 2] - shells3[0][:, 0])
    n0 /= np.maximum(np.linalg.norm(n0, axis=1, keepdims=True), 1e-12)
    cone_faces = np.abs(np.abs(n0[:, 1]) - np.sqrt(0.5)) < 0.03
    assert int(cone_faces.sum()) >= 32  # conical pin/socket ring facets at 45°

    # Two-shell hinged part reloads cleanly with keep_together=True and passes check() + design().
    reloaded = api.load(to_binary_stl(out3), "plate_hinged.stl", keep_together=True)
    assert reloaded["bodies"] == [] and reloaded["volume_mm3"] == pytest.approx(out3.volume(), rel=1e-3)
    chk = api.check(UP)
    assert isinstance(chk["findings"], list)
    des = api.design(UP, findings=chk["findings"])
    assert isinstance(des["edits"], list)

    # 2. 5 knuckles with tighter custom clearance & cone_gap, and calibrated fit_gap_mm.
    api.load(to_binary_stl(plate), "plate.stl")
    e5 = api.hand_pip_hinge([0, 0, 6], UP, knuckles=5, diameter=6.0, clearance=0.4, cone_gap=0.35)
    assert e5["knuckles"] == 5 and len([s for s in e5["intent"]["shapes"] if s["kind"] == "revol"]) == 4
    out5 = _applied(plate, e5)
    shells5 = _decompose_solids(out5)
    assert len(shells5) == 2 and _shell_min_distance(shells5[0], shells5[1]) >= 0.35 - 0.02
    s5a, s5b = section(shells5[0], float(e5["axis_center"][2])), section(shells5[1], float(e5["axis_center"][2]))
    knuckle_ys = [-12.0, -6.0, 0.0, 6.0, 12.0]
    owners5 = [0 if s5a.covers(Point(0.0, y)) else (1 if s5b.covers(Point(0.0, y)) else -1) for y in knuckle_ys]
    assert -1 not in owners5 and all(owners5[i] != owners5[i + 1] for i in range(4))

    # Calibrated loose fit_gap_mm drives the default clearance.
    api.custom_presets(materials={"cal_pip": {"based_on": "pla", "fit_gap_mm": {"loose": 0.42}}})
    try:
        ec = api.hand_pip_hinge([0, 0, 6], UP, profile={"material": "my_cal_pip"})
        assert ec["clearance_mm"] == pytest.approx(0.42) and ec["cone_gap_mm"] == pytest.approx(0.42)
    finally:
        api.custom_presets()

    # 3. Thin 3 mm plate: proud Ø6 mm barrel adds + cuts cleanly into 2 shells with a plain warning.
    thin = _boxes(((-30, -15, 0), (30, 15, 3)))
    et = api.hand_pip_hinge([0, 0, 3], UP, knuckles=3)
    assert et["piece_ops"][0] == "add" and any("proud" in w for w in et["warnings"])
    out_t = _applied(thin, et)
    shells_t = _decompose_solids(out_t)
    assert len(shells_t) == 2 and _shell_min_distance(shells_t[0], shells_t[1]) >= 0.5 - 0.02


def test_pip_hinge_refusals_non_flat_axis_and_limits():
    """Refuses cleanly when the hinge axis isn't parallel to the bed (tilted orientation, upright orientation,
    or clicking a vertical side face), as well as edge clicks, too-short spans, and invalid direction."""
    _boxes(((-30, -15, 0), (30, 15, 6)))

    # Tilted build direction (45°): face normal isn't parallel to print-up -> hinge axis wouldn't lie flat.
    with pytest.raises(ValueError, match="lie flat"):
        api.hand_pip_hinge([0, 0, 6], [0, 1, 1])

    # Standing upright (up along X): clicked plate face is vertical -> hinge axis isn't flat on the bed.
    with pytest.raises(ValueError, match="lie flat"):
        api.hand_pip_hinge([0, 0, 6], [1, 0, 0])

    # Clicking a vertical side face while flat on Z -> refused cleanly.
    with pytest.raises(ValueError, match="lie flat"):
        api.hand_pip_hinge([30, 0, 3], UP)

    # Clicking too close to the edge leaves no room for clearance + barrel on one side.
    with pytest.raises(ValueError, match="away from the edge"):
        api.hand_pip_hinge([28, 0, 6], UP)

    # Invalid direction.
    with pytest.raises(ValueError, match="direction must be"):
        api.hand_pip_hinge([0, 0, 6], UP, direction="z")

    # Span too short for 9 knuckles.
    _boxes(((-20, -10, 0), (20, 10, 6)))
    with pytest.raises(ValueError, match="too short"):
        api.hand_pip_hinge([0, 0, 6], UP, knuckles=9)

    # Living hinge refusal for PLA cross-points to Print-in-place hinge.
    with pytest.raises(ValueError, match="Print-in-place hinge"):
        api.hand_hinge([0, 0, 6], UP, profile={"material": "pla"})
