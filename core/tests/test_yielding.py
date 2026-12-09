"""Yielding (T-726): tough plastic bends and stays bent before it breaks."""
import numpy as np
import pytest

from fdmcore import api
from fdmcore.api import session
from test_hold import box, region_facing


@pytest.fixture
def small_grid():
    session._analysis["strength_voxels"] = 4000
    yield
    session._analysis.pop("strength_voxels", None)


def _bar(kg, material="petg"):
    api.load(box(60, 10, 6), "bar")
    api.regions()
    loads = [{"region": region_facing([-1, 0, 0]), "kind": "fixed"},
             {"region": region_facing([1, 0, 0]), "kind": "force", "kg": kg, "direction": "down"}]
    return api.strength([0, 0, 1], loads, {"material": material}, walls=3, infill=1.0, zoom=False, yielding=True)["yielding"]


def test_a_solid_bar_stays_bent_then_folds_at_its_plastic_hinge(small_grid):
    """A solid rectangle carries 1.5 × the load that first yields it (the plastic hinge: Mp = 1.5 My), so a bar
    loaded a little past first yield holds and keeps a bend, and well past 1.5 × it folds."""
    first = _bar(2)
    assert not first["yields"] and first["set_mm"] == 0
    kg_yield = 2 * first["yield_share"]
    held = _bar(1.2 * kg_yield)
    assert held["yields"] and not held["breaks"] and not held["collapses"]
    assert 0 < held["set_mm"] < held["max_mm"]
    assert held["strain_pct"] < held["break_strain_pct"]
    assert len(held["vertex_set"]) == len(held["vertex_disp"]) > 0
    folded = _bar(1.9 * kg_yield)
    assert folded["breaks"] and "vertex_set" not in folded


def test_only_materials_with_a_sourced_break_strain(small_grid):
    assert _bar(2, "pla") is None
