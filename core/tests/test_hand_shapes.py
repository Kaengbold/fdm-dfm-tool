"""More hand-placed design changes in the Tools mode (T-666 …), checked on samples and small test parts by the plastic
they add or take and by how they print."""

from pathlib import Path

import numpy as np
import pytest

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
