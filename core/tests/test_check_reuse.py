"""check() keeps its slow half (slicing and the checks) for the next call with the same setup (T-645): Run simulations
checks once inside warping for the brim and again from the page."""
import importlib

from shapely.geometry import box

from fdmcore import api
from fdmcore.additions import extrude
from fdmcore.mesh import Mesh, to_binary_stl

checkmod = importlib.import_module("fdmcore.api.check")
ABS = {"material": "abs", "printer": "prusa_mk4s"}


def _counting(monkeypatch) -> list:
    calls = []
    real = checkmod.run_checks

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(checkmod, "run_checks", counted)
    return calls


def _load_bar():
    api.load(to_binary_stl(Mesh(extrude(box(0, 0, 60, 10), 0, 3.0))), "bar")


def test_the_page_check_after_warping_reuses_the_slicing_and_matches_a_fresh_check(monkeypatch):
    _load_bar()
    calls = _counting(monkeypatch)
    api.warping([0, 0, 1], ABS)
    assert len(calls) == 1  # the brim recommendation
    reused = api.check([0, 0, 1], ABS)
    assert len(calls) == 1
    importlib.import_module("fdmcore.api.session")._require().checked = None
    fresh = api.check([0, 0, 1], ABS)
    assert len(calls) == 2
    for key in ("findings", "stats", "settings", "print_risk"):
        assert reused[key] == fresh[key], key


def test_another_setup_or_part_checks_again_and_edits_to_a_result_dont_leak(monkeypatch):
    _load_bar()
    calls = _counting(monkeypatch)
    first = api.check([0, 0, 1], ABS)
    first["findings"].append({"rule": "made_up"})
    first["stats"]["filament_g"] = -1
    again = api.check([0, 0, 1], ABS)
    assert len(calls) == 1
    assert all(f["rule"] != "made_up" for f in again["findings"]) and again["stats"]["filament_g"] > 0
    api.check([0, 0, 1], {**ABS, "material": "petg"})
    api.check([1, 0, 0], ABS)
    assert len(calls) == 3
    _load_bar()
    api.check([0, 0, 1], ABS)
    assert len(calls) == 4
