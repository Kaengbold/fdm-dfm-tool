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


def test_design_after_the_check_reuses_its_checks_and_slicing(monkeypatch):
    """Problems runs the check, then the design suggestions: the second slicing and run_checks were ~30 s natively on
    a 400k-face part (T-004). Same edits as design on its own."""
    from fdmcore import slicer

    _load_bar()
    alone = api.design([0, 0, 1], ABS)
    _load_bar()
    calls = _counting(monkeypatch)
    sliced = []
    real = slicer._slice
    monkeypatch.setattr(slicer, "_slice", lambda *a: sliced.append(a[2]) or real(*a))
    api.check([0, 0, 1], ABS)
    assert len(calls) == 1 and sorted(sliced) == [40, 160]  # the checks' layers, the support estimate's
    after = api.design([0, 0, 1], ABS)
    assert len(calls) == 1 and sorted(sliced) == [2, 40, 160]  # only the foot chamfer's first two layers are new
    assert after == alone


def test_kept_slicings_are_the_same_layers_and_lazy_ones_match():
    from fdmcore import slicer

    tris = extrude(box(0, 0, 30, 20).difference(box(10, 5, 20, 15)), 0, 6.0)
    mesh = Mesh(tris)
    first = slicer.slice_mesh(mesh, 0.2, 40)
    again = slicer.slice_mesh(mesh.moved(tris.copy()), 0.2, 40)  # a turned copy with the same triangles
    assert again == first and again is not first
    lazy = slicer.LazyLayers(tris, 0.2, 40)
    assert len(lazy) == len(first) and lazy[-1] == first[-1] and list(lazy) == first
    assert slicer.slice_mesh(mesh, 0.2, 20) != first  # other settings slice again
