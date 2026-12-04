"""The support gap test print (T-170): one table per gap, each with its own gap in the 3MF; the gap measured with it
goes into the slicer settings whenever a part needs supports."""

from __future__ import annotations

import io
import re
import zipfile

import pytest

from fdmcore import api
from fdmcore.mesh import load_stl


def test_each_table_gets_its_own_gap_in_the_3mf():
    r = api.calibration_part("support_gap")
    assert r["gaps"] == [0.1, 0.15, 0.2, 0.25, 0.3] and r["name_3mf"] == "support_gap_test.3mf"
    z = zipfile.ZipFile(io.BytesIO(r["3mf"]))
    model = z.read("3D/3dmodel.model").decode()
    assert model.count("<object ") == 5 and model.count("<item ") == 5
    orca = z.read("Metadata/model_settings.config").decode()
    assert re.findall(r'key="support_top_z_distance" value="([\d.]+)"', orca) == ["0.1", "0.15", "0.2", "0.25", "0.3"]
    assert orca.count('key="enable_support" value="1"') == 5
    prusa = z.read("Metadata/Slic3r_PE_model.config").decode()
    assert re.findall(r'key="support_material_contact_distance" value="([\d.]+)"', prusa) == ["0.1", "0.15", "0.2", "0.25", "0.3"]
    tables = load_stl(r["stl"])
    lo, hi = tables.bounds()
    assert hi[2] == pytest.approx(7 + 0.6 - 0.2 + 0.2, abs=0.01)  # 7 mm tables, the gaps written on top
    assert lo[2] == pytest.approx(0) and hi[0] - lo[0] < 150  # side by side, fits a 180 mm bed


def test_the_tables_need_support_under_their_wings():
    api.load(api.calibration_part("support_gap")["stl"], "support_gap_test.stl")
    s = {x["key"]: x["value"] for x in api.check([0, 0, 1], {"printer": "bambu_p1s"})["settings"]}
    assert s["enable_support"] == "1" and "support_top_z_distance" not in s  # the slicer's own gap until measured


def test_the_measured_gap_goes_into_the_settings():
    api.load(api.calibration_part("support_gap")["stl"], "support_gap_test.stl")
    try:
        api.custom_presets(materials={"petg_mine": {"based_on": "petg", "support_gap_mm": 0.25}})
        rows = {x["key"]: x for x in api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "my_petg_mine"})["settings"]}
        assert rows["support_top_z_distance"]["value"] == "0.25" and "support gap test" in rows["support_top_z_distance"]["reason"]
        # A second filament for the supports may touch the part: the measured gap is for one material.
        multi = {x["key"] for x in api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "my_petg_mine", "multi_material": True})["settings"]}
        assert "support_top_z_distance" not in multi
        with pytest.raises(ValueError, match="support_gap_mm"):
            api.custom_presets(materials={"bad": {"based_on": "pla", "support_gap_mm": 2}})
    finally:
        api.custom_presets()
