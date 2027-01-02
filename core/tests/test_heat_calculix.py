"""The heat network against CalculiX (T-788): an independent solver printed the same G-code on a fine mesh, with the
same constants. Its numbers are recorded here; tools/ccx_heat.py makes them again."""

import sys
from pathlib import Path

import numpy as np
import pytest

from fdmcore import gcode, kinematics, thermal
from fdmcore.profile import Profile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import ccx_heat  # noqa: E402

CALCULIX = {  # mean over the middle layers: temperature when covered, joint 4 s after it formed (C)
    "pin": (85.6, 89.8),
    "pin no fan": (146.7, 148.3),
    "wall shifted": (82.2, 86.5),
    "petg wall": (105.2, 117.3),
    "abs pin": (151.7, 162.9),
}


@pytest.mark.parametrize("name", CALCULIX)
@pytest.mark.parametrize("tier", ["quick", "fine"])
def test_temperatures_match_an_independent_solver(name, tier):
    h = ccx_heat.app(ccx_heat.SHAPES[name](), tier)[0]
    use = (h.layer >= 2) & (h.layer < h.layer.max() - 2)
    ours = [np.average(v[use], weights=h.volume[use]) for v in (h.cover_c, h.joint_c[:, thermal.DELAYS_S.index(4.0)])]
    # Walls read up to 5 C low when covered: a whole cell is covered at once, real lines warm the next one's place.
    assert ours[0] == pytest.approx(CALCULIX[name][0], abs=5.5)  # 9 before T-788
    assert ours[1] == pytest.approx(CALCULIX[name][1], abs=2.5)  # 5 before


def loop(points) -> list[str]:
    e = 0.45 * 0.2 / (np.pi * 1.75**2 / 4)
    out = ["; FEATURE: Outer wall", f"G1 X{points[0][0]} Y{points[0][1]} F9000"]
    for p, q in zip(points, points[1:] + points[:1]):
        out.append(f"G1 X{q[0]} Y{q[1]} E{np.hypot(q[0] - p[0], q[1] - p[1]) * e:.6f} F1800")
    return out


def test_the_skin_is_the_edge_of_the_line_not_its_middle():
    square = lambda a, b: [(a, a), (b, a), (b, b), (a, b)]
    text = "\n".join(["M83", ";LAYER_CHANGE", "G1 Z0.2 F600", *loop(square(10, 30)), *loop(square(17, 23)), *loop(square(40, 43))])
    tp = gcode.parse(text)
    lines = np.flatnonzero(np.isin(tp.kind, gcode.PART_KINDS))
    scale = thermal._skin_scale(tp, lines, np.full(len(lines), 0.45))
    more = np.pi * 0.45
    assert scale[[0, 4, 8]] == pytest.approx([1 + more / 80, 1 - more / 24, 1 + more / 12])  # outside, hole in it, pin beside it


def test_solid_plastic_fills_every_cell_evenly():
    tp = ccx_heat.app(ccx_heat.SHAPES["block"]())[1]
    profile = Profile.from_dict({"material": "pla"})
    d = thermal._deposits(tp, kinematics.timing(tp), 2.0, thermal.constants(profile), profile)
    fill = d["volume"] / (4 * d["lh"])
    inside = (np.abs(d["ix"] - np.median(d["ix"])) <= 1) & (np.abs(d["iy"] - np.median(d["iy"])) <= 1)
    assert fill[inside] == pytest.approx(1.0, abs=0.03)
    assert d["volume"].sum() == pytest.approx(tp.volume[np.isin(tp.kind, gcode.PART_KINDS)].sum())


def test_tiny_time_steps_change_little(monkeypatch):
    monkeypatch.setitem(thermal.TIERS, "tiny", {**thermal.TIERS["quick"], "dt_min": 0.03, "dt_max": 0.06, "steps_per_layer": 300})
    now, tiny = (ccx_heat.app(ccx_heat.SHAPES["pin"](), tier)[0] for tier in ("quick", "tiny"))
    use = (now.layer >= 2) & (now.layer < now.layer.max() - 2)
    for a, b in ((now.cover_c, tiny.cover_c), (now.joint_c[:, 1], tiny.joint_c[:, 1])):
        assert np.mean(a[use] - b[use]) == pytest.approx(0, abs=0.5)  # 1.5 C before T-788
