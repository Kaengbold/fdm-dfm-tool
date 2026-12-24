"""Quick print's design changes (T-776): small cuts by themselves, anything that adds plastic only offered, and ribs only
where a part is really weak."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from fdmcore import api, quickdesign

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "web" / "samples"
CORPUS = Path(__file__).resolve().parent / "corpus"
P1S = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}


def changes(path: Path, goal: str = "strong") -> dict:
    api.load(path.read_bytes(), path.stem)
    r = api.quick_print(goal, "unsure", P1S)
    if r["ask"]:
        r = api.quick_print(goal, "unsure", P1S, {"guess": 0})
    return api.quick_design(r["option"]["up"], P1S, None, (r["strength"] or {}).get("weak"))


def points(e: dict) -> np.ndarray:
    return np.frombuffer(e["mesh"], "<f4").reshape(-1, 3)


def test_the_bracket_gets_roofs_and_is_asked_about_its_corner():
    d = changes(SAMPLES / "l_bracket.stl")
    assert {e["rule"] for e in d["small"]} == {"short_bridge"} and all(e["op"] == "cut" for e in d["small"])
    (fill,) = [e for e in d["offers"] if e["rule"] == "quick_rib"]
    assert fill["op"] == "add"
    assert np.allclose(points(fill).min(axis=0)[[0, 2]], [-25, 5], atol=0.5)  # in the inside corner, not on the back


def test_no_rib_without_a_look_at_strength_or_on_a_sturdy_part():
    assert not [e for e in changes(SAMPLES / "l_bracket.stl", "fast")["offers"] if e["rule"] == "quick_rib"]
    api.load((CORPUS / "tray.stl").read_bytes(), "tray")
    assert api.quick_print("strong", "unsure", P1S, {"guess": 0})["strength"]["weak"] is None
    assert not [e for e in changes(SAMPLES / "enclosure.stl")["offers"] if e["rule"] == "quick_rib"]  # a slot's corner


def test_ribs_keep_clear_of_a_screw():
    prism = lambda y: np.array([[[0, y, 0], [8, y, 0], [0, y, 8]], [[0, y + 2, 0], [8, y + 2, 0], [0, y + 2, 8]]], "<f4")
    ribs = {"id": "quick-rib", "mesh": np.concatenate([prism(0), prism(30)]).tobytes(), "pieces": [2, 2], "title": "", "description": ""}
    hole = {"type": "hole", "center": [4.0, 1.0, -3.0], "axis": [0, 0, 1.0], "diameter": 4.0}
    kept = quickdesign._clear_of_holes(dict(ribs), [hole])
    assert kept["pieces"] == [2] and points(kept)[:, 1].min() == 30 and kept["title"] == "Add a rib in the weak corner"
    assert quickdesign._clear_of_holes(dict(ribs), [hole, {**hole, "center": [4.0, 31.0, -3.0]}]) is None
    assert quickdesign._clear_of_holes(dict(ribs), [{**hole, "tag": "none"}])["pieces"] == [2, 2]  # not a hole, says the user


def test_a_figure_gets_no_ribs():
    api.load((CORPUS / "bumpy_blob_20k.stl").read_bytes(), "blob")
    assert not api.quick_design([0, 0, 1], P1S, None, {"point": [0, 0, 0], "voxel_mm": 2.0})["offers"]
