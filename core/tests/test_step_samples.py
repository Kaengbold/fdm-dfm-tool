"""STEP versions of the sample parts for the Tools mode (T-664, tools/make_step_samples.mjs)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_every_sample_has_a_step_version():
    """Each sample the Part step lists has a STEP file beside its STL: one solid body, in millimetres."""
    listed = re.findall(r'\["([\w.]+)\.stl", "sample\.', (ROOT / "web" / "steps" / "part.js").read_text(encoding="utf-8"))
    assert len(listed) == 8, listed
    for name in listed:
        step = (ROOT / "web" / "samples" / f"{name}.step").read_text(encoding="utf-8", errors="replace")
        assert step.startswith("ISO-10303-21;"), name
        assert step.count("MANIFOLD_SOLID_BREP") == 1, name
        assert "SI_UNIT(.MILLI.,.METRE.)" in step.replace(" ", ""), name
