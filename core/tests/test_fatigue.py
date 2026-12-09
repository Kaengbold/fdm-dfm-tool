"""Repeated loads tire printed plastic (T-725): a higher target from PLA's fatigue design curve."""
from pathlib import Path

import pytest

from fdmcore import api
from fdmcore.profile import Profile
from fdmcore.service import REPEATED_USES, fatigue_share, required_safety


SAMPLES = Path(__file__).resolve().parents[2] / "web" / "samples"


@pytest.fixture(scope="module")
def hook():
    """The hook held at its back and pulled down at the top, on a coarse grid."""
    api.set_expert({"analysis.strength_voxels": 2500})
    api.load((SAMPLES / "hook.stl").read_bytes(), "hook")
    info = api.regions()["regions"]
    back = min(info, key=lambda i: i["normal"][1])["id"]
    top = max([i for i in info if i["normal"][2] > 0.99], key=lambda i: i["area_mm2"])["id"]
    yield [{"region": back, "kind": "fixed"}, {"region": top, "kind": "force", "kg": 5, "direction": "down"}]
    api.set_expert({})


def test_the_design_curve():
    """Ezeh & Susmel 2019: 10 % of the tensile strength at 2 million times, inverse slope 5.5, capped at 1."""
    assert fatigue_share(2_000_000) == pytest.approx(0.1)
    assert fatigue_share(20_000) == pytest.approx(0.1 * 100 ** (1 / 5.5))
    assert fatigue_share(1) == 1.0 and fatigue_share(10) < 1.0
    assert fatigue_share(10_000) == pytest.approx(0.262, abs=0.002)


def test_the_target_rises_only_for_many_uses():
    assert required_safety(Profile.from_dict({})) == 2.0
    assert required_safety(Profile.from_dict({"repeated_load": False})) == 2.0
    assert required_safety(Profile.from_dict({"repeated_load": True, "uses": 50})) == 2.0  # the usual margin covers it
    often = required_safety(Profile.from_dict({"repeated_load": True}))
    assert often == pytest.approx(1 / fatigue_share(REPEATED_USES))
    assert required_safety(Profile.from_dict({"repeated_load": True, "uses": 2_000_000})) == pytest.approx(10.0)
    # Steady and repeated: the stricter of the two.
    assert required_safety(Profile.from_dict({"constant_load": True, "uses": 100_000})) == pytest.approx(1 / fatigue_share(100_000))
    with pytest.raises(ValueError):
        Profile.from_dict({"uses": 0})


def test_the_strength_check_says_why(hook):
    """The explanation names the tiring and the target; the verdict uses it."""
    prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}
    once = api.strength([1, 0, 0], hook, prof, zoom=False)
    shaken = api.strength([1, 0, 0], hook, {**prof, "repeated_load": True, "uses": 2_000_000}, zoom=False)
    assert shaken["safety_factor"] == pytest.approx(once["safety_factor"])
    assert shaken["required_safety"] == pytest.approx(10.0)
    assert "tires" in shaken["explanation"] and "×10" in shaken["explanation"]
    assert "tires" not in once["explanation"]
