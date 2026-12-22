"""Quick print (T-773): one good enough way to print from the shape alone, and when it has to ask."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from fdmcore import api, optimizer, quick
from fdmcore.profile import Profile

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "web" / "samples"
CORPUS = Path(__file__).resolve().parent / "corpus"
P1S = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}


def load(path: Path) -> None:
    api.load(path.read_bytes(), path.stem)


def test_strong_lays_a_hook_on_its_side():
    load(SAMPLES / "hook.stl")
    r = api.quick_print("strong", "unsure", P1S)
    o = r["option"]
    assert not r["ask"] and abs(o["up"][0]) > 0.98, o["orientation"]  # layers along the hook, not across its neck
    assert o["safety"] is None and r["strength"]["kept"] > 0.8  # no load was checked: never a safety number
    assert (o["material"], o["nozzle"]) == ("pla", "0.4")
    light = api.quick_print("strong", "light", P1S)["option"]
    assert light["walls"] < o["walls"] <= quick.MAX_WALLS["unsure"] and light["total_g"] < o["total_g"]


def test_asks_only_when_the_answer_changes_the_direction():
    load(CORPUS / "drawer_handle.stl")
    r = api.quick_print("strong", "unsure", P1S)
    assert r["ask"] and "option" not in r and len(r["guesses"]) >= 2
    assert all(len(g["point"]) == 3 and g["regions"] for g in r["guesses"])
    ups = [api.quick_print("strong", "unsure", P1S, {"guess": g["id"]})["option"]["up"] for g in r["guesses"]]
    assert min(np.dot(a, b) for a in ups for b in ups) < 0.5  # it was worth asking
    assert not api.quick_print("strong", "unsure", P1S, {"any": True})["ask"]  # "not sure" is an answer
    picked = api.quick_print("strong", "unsure", P1S, {"regions": r["guesses"][-1]["regions"]})
    assert picked["strength"]["hold"]["kind"] == "picked" and np.allclose(picked["option"]["up"], ups[-1])


def test_other_goals_look_at_strength_only_for_something_heavy():
    assert [quick.uses_strength(g, "unsure") for g in ("strong", "fast", "light", "quality")] == [True, False, False, False]
    assert quick.uses_strength("fast", "heavy") and not quick.uses_strength("strong", "nothing")
    load(SAMPLES / "hook.stl")
    fast = api.quick_print("fast", "unsure", P1S)
    assert fast["strength"] is None and not fast["ask"]
    with pytest.raises(ValueError, match="Unknown carry"):
        api.quick_print("fast", "tons", P1S)


def test_a_shape_without_a_flat_face_still_gets_a_plan():
    load(CORPUS / "bumpy_blob_20k.stl")
    r = api.quick_print("strong", "unsure", P1S)
    assert not r["ask"] and r["strength"]["kept"] is None and r["option"]["walls"] >= 2


def test_screw_holes_are_the_likeliest_hold():
    from fdmcore.features import accepted, detect_features
    from fdmcore.regions import find_regions, region_info

    load(SAMPLES / "enclosure.stl")
    mesh = api._require().mesh
    region = find_regions(mesh)
    guesses = quick.hold_guesses(mesh, region, region_info(mesh, region, accepted(detect_features(mesh, region))))
    assert guesses[0]["kind"] == "holes" and guesses[0]["sure"] and len(guesses[0]["regions"]) == 4
    assert len(guesses) <= quick.MAX_GUESSES and not any(g["sure"] for g in guesses[1:])


def test_push_strength_agrees_with_the_strength_check():
    """The all-directions shortcut gives what strength.orientation_safety gives for the same push."""
    from fdmcore.corners import corner_concentration
    from fdmcore.fea import build_model
    from fdmcore.regions import find_regions
    from fdmcore.strength import orientation_safety
    from fdmcore.voxel import voxelize

    load(SAMPLES / "hook.stl")
    mesh = api._require().mesh
    region = find_regions(mesh)
    normals, areas = mesh.normals_and_areas()
    back = int(np.argmax(np.bincount(region, np.where(normals[:, 1] < -0.99, areas, 0))))
    model = build_model(voxelize(mesh, 2_000, partial=True))
    cases = quick._pushes(mesh, region, [back], model, corner_concentration(mesh, region, model))
    p = Profile.from_dict(P1S)
    shells = optimizer._plan_shells(p, "strong")
    ups = np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0], [0.6, 0, 0.8]])
    got = quick._push_strength(cases, ups, p, shells)
    assert len(got) == 2 * len(cases) == 12
    want = np.array([orientation_safety(c, ups, p, shells) for c in cases])
    assert np.allclose(got[::2], want, rtol=0.02)


def test_kept_strength_is_the_worst_push_that_matters():
    strength = np.array([[2.0, 1.0], [1.0, 1.5], [100.0, 10.0]])  # the last push never breaks it: it doesn't count
    assert np.allclose(quick.kept_strength(strength), [1 / 1.5, 0.5])


def test_no_stronger_badge_without_a_strength_check():
    """T-761: without loads no option has a safety number, so none is "Stronger"."""
    a = {"minutes": 10, "total_g": 10, "support_g": 0, "safety": None, "material": "pla", "cost": 1}
    assert optimizer._runner_up_badge({**a, "total_g": 10.1}, a) != "Stronger"
    assert optimizer._runner_up_badge({**a, "safety": 4.0}, {**a, "safety": 2.0}) == "Stronger"
