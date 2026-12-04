"""Simulation warps the chosen option as it will be printed (T-640): with its walls, infill and zones, the brim
check inside warping, the page's check after it and the strength check all find that warping run."""
import importlib
import inspect

from shapely.geometry import box as rect

from fdmcore import api
from fdmcore.additions import extrude
from fdmcore.mesh import Mesh, to_binary_stl

from test_hold import box, region_facing
from test_steps_setup_env import run_js

warpmod = importlib.import_module("fdmcore.api.warping")
strengthmod = importlib.import_module("fdmcore.api.strength")
ABS = {"material": "abs", "printer": "prusa_mk4s"}
OPTION = {"walls": 5, "infill": 0.55, "top": 7, "bottom": 6}  # not the goal's usual settings


def _spy(monkeypatch, module, name) -> list:
    seen = []
    real = getattr(module, name)

    def spy(*a, **k):
        out = real(*a, **k)
        seen.append((a, k, out))
        return out

    monkeypatch.setattr(module, name, spy)
    return seen


def test_the_brim_check_and_the_page_check_find_the_options_warping_run(monkeypatch):
    api.load(to_binary_stl(Mesh(extrude(rect(0, 0, 90, 10), 0, 3.0))), "bar")
    matches = _spy(monkeypatch, warpmod, "_matching_warp")
    api.warping([0, 0, 1], ABS, **OPTION)
    assert matches and all(out is not None for *_, out in matches)  # the brim recommendation saw the bare run
    checked = api.check([0, 0, 1], ABS, **OPTION)
    assert any(f["rule"] == "bed_adhesion" for f in checked["findings"])
    assert matches[-1][2] is not None
    usual = api.check([0, 0, 1], ABS)  # another print: that run doesn't describe it
    assert not any(f["rule"] == "bed_adhesion" for f in usual["findings"])


def test_strength_with_the_options_walls_uses_the_stress_left_by_warping(monkeypatch):
    api.load(box(120, 12, 12), "bar")
    loads = [{"region": region_facing([-1, 0, 0]), "kind": "fixed"},
             {"region": region_facing([1, 0, 0]), "kind": "force", "kg": 1, "direction": "down"}]
    zones = [{"lo": [0, 0, 0], "hi": [20, 12, 12], "walls": 6, "infill": 0.8}]
    api.warping([0, 0, 1], ABS, settings={"brim_type": "no_brim"}, **OPTION, zones=zones)
    evaluated = _spy(monkeypatch, strengthmod, "_evaluate")
    api.strength([0, 0, 1], loads, ABS, **OPTION, zones=zones)
    assert evaluated[-1][1]["released"] is not None
    api.strength([0, 0, 1], loads, ABS, **OPTION)  # without the zones it's another print
    assert evaluated[-1][1]["released"] is None


def test_the_page_sends_the_options_shells_to_warping_check_and_strength():
    out = run_js("""
      const option = { up: [0, 0, 1], walls: 5, infill: 0.55, top: 7, bottom: 6, zones: [{ lo: [0, 0, 0], hi: [1, 1, 1], walls: 6 }] };
      const boxes = [{ up: [0, 0, 1], box: { lo: [2, 2, 2], hi: [3, 3, 3], kind: "void" } },
                     { up: [1, 0, 0], box: { lo: [4, 4, 4], hi: [5, 5, 5], kind: "void" } }];
      return { full: A.printShells({ option, boxes }), plain: A.printShells({ option: { ...option, zones: [] } }),
               none: A.printShells({}) };""")
    assert out["full"] == {**OPTION, "zones": [{"lo": [0, 0, 0], "hi": [1, 1, 1], "walls": 6},
                                               {"lo": [2, 2, 2], "hi": [3, 3, 3], "kind": "void"}]}
    assert out["plain"] == OPTION and out["none"] == {}
    for fn in (api.warping, api.check, api.strength):
        assert set(out["full"]) <= set(inspect.signature(fn).parameters), fn.__name__


def test_the_check_still_runs_without_scipy_as_in_the_browser():
    """The browser loads scipy only for the calls in NEEDS_SCIPY (web/worker.js); check isn't one of them."""
    import subprocess
    import sys

    script = """
import sys
class NoScipy:
    def find_spec(self, name, path=None, target=None):
        if name == "scipy" or name.startswith("scipy."):
            raise ImportError("no scipy here")
sys.meta_path.insert(0, NoScipy())
from shapely.geometry import box
from fdmcore import api
from fdmcore.additions import extrude
from fdmcore.mesh import Mesh, to_binary_stl
api.load(to_binary_stl(Mesh(extrude(box(0, 0, 60, 10), 0, 3.0))), "bar")
api.check([0, 0, 1], {"material": "abs"}, walls=5, infill=0.55)
print("ok")
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert proc.stdout.strip().endswith("ok"), proc.stderr[-2000:]
