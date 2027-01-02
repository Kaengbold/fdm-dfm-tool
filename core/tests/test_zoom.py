"""Zoom boxes (T-719): a fine solve around a weak spot, its sides moved as the whole-part run says."""

import numpy as np
import pytest

from fdmcore import api, zoom
from fdmcore.api import session
from fdmcore.mesh import Mesh, to_binary_stl
from fdmcore.profile import Profile
from fdmcore.regions import find_regions
from fdmcore.strength import Shells, element_scale, evaluate_cases, prepare_cases


def box_mesh(sx, sy, sz) -> Mesh:
    v = np.array([[x, y, z] for x in (0, sx) for y in (0, sy) for z in (0, sz)], float)
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return Mesh(v[np.array(faces)])


def cantilever():
    """A 40 × 10 × 6 bar held by one end face, 2 kg pushing down on the other end."""
    mesh = box_mesh(40, 10, 6)
    region = find_regions(mesh)
    normals, _ = mesh.normals_and_areas()
    end = int(region[np.argmin(normals[:, 0])])
    tip = int(region[np.argmax(normals[:, 0])])
    loads = [{"region": end, "kind": "fixed"}, {"region": tip, "kind": "force", "kg": 2, "direction": "down"}]
    return mesh, region, loads


def run(mesh, region, loads, h, p, sh):
    from fdmcore.voxel import voxelize

    cases = prepare_cases(mesh, region, loads, grid=voxelize(mesh, h=h, partial=True))
    return cases[0], evaluate_cases(cases, [0, 0, 1], p, sh, geometry_checks=False)


def zoomed(mesh, region, loads, case, r, p, sh, h):
    material = lambda m: (element_scale(m, [0, 0, 1], sh, p), None, None)  # noqa: E731
    room = sh.walls * p.line_width + max(sh.top, sh.bottom) * p.layer_height + 1.0
    return zoom.zoom(mesh, region, loads, case, r["_u_all"][0], r["fi"], r["fi_plastic"], [0, 0, 1], p, material, h, room)


def test_a_box_on_the_same_cubes_finds_what_the_whole_part_run_found():
    """Fed a run already on the box's cube size, the box must give back the same answer: what the box
    adds is only finer cubes, its sides and supports must not change it."""
    mesh, region, loads = cantilever()
    p, sh = Profile.from_dict({"material": "pla"}), Shells(walls=3, infill=0.15, top=4, bottom=3)
    case, r = run(mesh, region, loads, 0.5, p, sh)
    z = zoomed(mesh, region, loads, case, r, p, sh, 0.5)
    assert z is not None and z["boxes"]
    assert z["worst"]["safety_factor"] == pytest.approx(r["safety_factor"], rel=0.08)


def test_a_box_brings_a_coarse_run_closer_to_a_fine_one():
    """The coarse grid (three cubes across the 6 mm bar) blurs the shell; the boxes in line-width cubes
    stay close to a whole-part run on those cubes and never move away from it."""
    mesh, region, loads = cantilever()
    p, sh = Profile.from_dict({"material": "pla"}), Shells(walls=3, infill=0.15, top=4, bottom=3)
    coarse_case, coarse = run(mesh, region, loads, 2.0, p, sh)
    _, fine = run(mesh, region, loads, 0.5, p, sh)
    z = zoomed(mesh, region, loads, coarse_case, coarse, p, sh, 0.5)
    before = abs(coarse["safety_factor"] / fine["safety_factor"] - 1)
    after = abs(z["safety_factor"] / fine["safety_factor"] - 1)
    assert after <= before + 1e-6 and after < 0.15


def test_strength_zooms_on_request_and_for_the_accuracy_check(monkeypatch):
    """The plain quick check stays on the optimiser's grid (they must agree); the accuracy check and an
    explicit ``zoom`` look closer, and say so."""
    mesh, region, loads = cantilever()
    api.load(to_binary_stl(mesh), "bar")
    loads = [{**l, "region": int(l["region"])} for l in loads]
    plain = api.strength([0, 0, 1], loads, {"material": "pla"})
    assert "zoom" not in plain
    on = api.strength([0, 0, 1], loads, {"material": "pla"}, zoom=True)
    assert on["safety_factor"] == on["zoom"]["safety_factor"] and on["zoom"]["boxes"]
    assert on["zoom"]["coarse_safety_factor"] == pytest.approx(plain["safety_factor"])
    assert "closer look at the weakest spot" in on["explanation"]
    accurate = api.strength([0, 0, 1], loads, {"material": "pla"}, fine=True)
    assert "zoom" in accurate or accurate["mesh"]["voxel_mm"] < 0.45 / 0.8  # nothing to add: cubes as small already
    monkeypatch.setitem(session._analysis, "zoom_boxes", 0)
    assert "zoom" not in api.strength([0, 0, 1], loads, {"material": "pla"}, zoom=True)


def test_a_box_at_a_sharp_inside_corner_settles():
    """A sharp inside corner's elastic stress never settles as the cubes shrink (Williams' singularity: an L
    read 4.4 / 3.9 / 3.4 × safe at 0.5 / 0.33 / 0.25 mm). The boxes read it as Kt × nominal, as the
    whole-part grid does (T-723), the nominal from the coarse run where the box ends before it, so the
    answer stays put and near a whole-part run on the box's cubes (2.35–2.45 vs 2.21)."""
    from test_corner_stress import _l_bracket

    mesh = _l_bracket(0.0)
    region = find_regions(mesh)
    n, _ = mesh.normals_and_areas()
    c = mesh.triangles.mean(axis=1)
    held = int(region[np.flatnonzero(n[:, 1] < -0.99)[0]])
    top = int(region[np.flatnonzero((n[:, 1] > 0.99) & (c[:, 1] > 10))[0]])
    loads = [{"region": held, "kind": "fixed"}, {"region": top, "kind": "force", "kg": 1, "direction": [1, 0, 0]}]
    p, sh = Profile.from_dict({"material": "pla"}), Shells(walls=3, infill=1.0, top=4, bottom=3)
    case, r = run(mesh, region, loads, 1.0, p, sh)
    a, b = (zoomed(mesh, region, loads, case, r, p, sh, h)["worst"]["safety_factor"] for h in (0.5, 0.25))
    assert b == pytest.approx(a, rel=0.05)
    assert a == pytest.approx(run(mesh, region, loads, 0.5, p, sh)[1]["safety_factor"], rel=0.12)
