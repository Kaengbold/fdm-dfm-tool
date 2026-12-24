"""Failed-print diagnosis tests: symptom schema, SVGs, evidence-based ranking and AI brief (T-693)."""

from pathlib import Path

import pytest
import yaml

from fdmcore import api
from fdmcore.messages import load_messages
from fdmcore.profile import DATA, load_data

ROOT = Path(__file__).resolve().parents[2]
SVG_DIR = ROOT / "web" / "img" / "symptoms"
SAMPLES = ROOT / "web" / "samples"
CORPUS = Path(__file__).resolve().parent / "corpus"


def test_symptoms_schema_svgs_rules_and_calibrations():
    raw = yaml.safe_load((DATA / "symptoms.yaml").read_text(encoding="utf-8"))
    symptoms = raw["symptoms"]
    group_ids = {g["id"] for g in raw["groups"]}
    rules = set(load_data("rules")["rules"])
    calibrations = set(api.CALIBRATION)

    assert len(symptoms) >= 18
    for expected in (
        "layer_shift",
        "under_extrusion",
        "poor_first_layer",
        "top_gaps_pillowing",
        "ghosting_ringing",
        "clog_heat_creep",
        "support_scarring",
    ):
        assert expected in symptoms

    for key, s in symptoms.items():
        assert s["label"] and s["why"] and s["looks_like"] and s["sources"], key
        assert s["group"] in group_ids, key
        svg_path = SVG_DIR / s["svg"]
        assert svg_path.is_file() and "<svg" in svg_path.read_text(encoding="utf-8"), (key, svg_path)
        assert set(s["rules"]) <= rules, (key, set(s["rules"]) - rules)
        assert set(s.get("calibration") or []) <= calibrations, key
        assert {f["domain"] for f in s["fixes"]} <= {"slicer", "process", "geometry"}, key
        assert {f["domain"] for f in s["fixes"]} & {"slicer", "process"}, key

        questions = s.get("questions") or []
        assert 1 <= len(questions) <= 3, key
        qids = set()
        for q in questions:
            assert q["id"] and q["prompt"] and len(q["options"]) >= 2, (key, q)
            qids.add(q["id"])

        causes = s.get("causes") or []
        assert len(causes) >= 2, key
        for c in causes:
            assert c["id"] and c["title"] and c["why"], (key, c)
            assert 0 < float(c["base_weight"]) <= 1.0, (key, c["id"])
            assert {f["domain"] for f in c["fixes"]} <= {"slicer", "process", "geometry"}, (key, c["id"])
            assert {f["domain"] for f in c["fixes"]} & {"slicer", "process"}, (key, c["id"])
            assert set(c.get("calibration") or []) <= calibrations, (key, c["id"])
            sig = c.get("signals") or {}
            assert set(sig.get("rules") or []) <= rules, (key, c["id"])
            assert set((sig.get("answers") or {}).keys()) <= qids, (key, c["id"])


def test_list_symptoms_backward_compatible_and_grouped():
    res = api.diagnose()
    assert len(res["symptoms"]) >= 18
    assert res["groups"]
    for item in res["symptoms"]:
        assert item["id"] and item["label"] and item["group"] and item["svg"]


def test_ranking_open_printer_with_abs_warping_and_splitting():
    open_abs = {"printer": "prusa_mk4s", "material": "abs"}
    warp = api.diagnose("warped_corner", profile=open_abs, findings=[])
    assert warp["ranked_causes"][0]["id"] == "shrinkage_no_enclosure"
    assert warp["ranked_causes"][0]["confidence"] == "likely_for_setup"
    assert any("no enclosure" in r.lower() for r in warp["ranked_causes"][0]["reasons"])

    split = api.diagnose("layer_split", profile=open_abs, findings=[])
    assert split["ranked_causes"][0]["id"] == "open_air_shrinkage"


def test_ranking_enclosed_printer_pla_heat_creep_vs_open_printer():
    enclosed_pla = {"printer": "bambu_p1s", "material": "pla"}
    open_pla = {"printer": "bambu_a1", "material": "pla"}

    res_enc = api.diagnose("clog_heat_creep", profile=enclosed_pla, findings=[], answers={"enclosure_door": "closed"})
    assert res_enc["ranked_causes"][0]["id"] == "pla_heat_creep_enclosure"
    assert any("softens" in r.lower() for r in res_enc["ranked_causes"][0]["reasons"])

    res_open = api.diagnose("clog_heat_creep", profile=open_pla, findings=[], answers={"enclosure_door": "open"})
    assert res_open["ranked_causes"][0]["id"] != "pla_heat_creep_enclosure"


def test_ranking_enclosed_aux_fan_one_sided_warping():
    p1s_pla = {"printer": "bambu_p1s", "material": "pla"}
    res = api.diagnose("warped_corner", profile=p1s_pla, findings=[], answers={"where_lifted": "one_side"})
    assert res["ranked_causes"][0]["id"] == "aux_fan_or_early_cooling"


def test_ranking_bed_slinger_with_small_base_and_ringing():
    a1_pla = {"printer": "bambu_a1", "material": "pla"}
    findings = [
        {"rule": "small_bed_contact", "severity": "warn", "title": "Small base on the bed", "detail": "Only 18 mm² touches the bed"},
        {"rule": "tipping_risk", "severity": "warn", "title": "Tall on a narrow base", "detail": "Height/base ratio 5:1"},
    ]
    loose = api.diagnose("came_loose", profile=a1_pla, findings=findings)
    top = loose["ranked_causes"][0]
    assert top["id"] == "tiny_footprint_or_tall"
    assert top["confidence"] == "flagged_on_print"
    assert "small_bed_contact" in top["matched_rules"]
    assert any("bed-slinger" in r.lower() for r in top["reasons"])

    ring = api.diagnose("ghosting_ringing", profile=a1_pla, findings=[], answers={"axis_seen": "front_back"})
    assert ring["ranked_causes"][0]["id"] == "bed_slinger_vibration"


def test_ranking_wet_hygroscopic_material_vs_dry_pla_stringing():
    petg = {"printer": "bambu_p1s", "material": "petg"}
    wet_res = api.diagnose("stringing", profile=petg, findings=[], answers={"spool_age": "wet_or_old"})
    assert wet_res["ranked_causes"][0]["id"] == "wet_filament"
    assert any("moisture" in r.lower() for r in wet_res["ranked_causes"][0]["reasons"])

    dry_pla = {"printer": "bambu_p1s", "material": "pla"}
    dry_res = api.diagnose(
        "stringing",
        profile=dry_pla,
        findings=[],
        answers={"spool_age": "freshly_dried", "string_type": "thick_branches"},
    )
    assert dry_res["ranked_causes"][0]["id"] == "temp_too_high_ooze"


def test_ranking_abrasive_filament_on_non_hardened_nozzle():
    p1s_pacf = {"printer": "bambu_p1s", "material": "pa_cf"}
    res = api.diagnose("under_extrusion", profile=p1s_pacf, findings=[])
    assert res["ranked_causes"][0]["id"] == "partial_clog_or_cold_nozzle"
    assert any("abrasive" in r.lower() for r in res["ranked_causes"][0]["reasons"])


def test_gcode_and_spot_signals_promote_causes_to_flagged_on_print():
    gcode_flags = [{"id": "crossing_infill_pattern", "severity": "warn", "detail": "Grid infill crosses itself on each layer"}]
    res = api.diagnose("came_loose", profile={"printer": "bambu_p1s", "material": "pla"}, findings=[], gcode_flags=gcode_flags)
    assert res["ranked_causes"][0]["id"] == "grid_infill_collision"
    assert res["ranked_causes"][0]["confidence"] == "flagged_on_print"
    assert "crossing_infill_pattern" in res["ranked_causes"][0]["matched_gcode"]

    spot = {"z_mm": 0.4, "layer_index": 2, "signals": [{"id": "warp_corner", "detail": "Predicted peel corner on the bed"}]}
    res_spot = api.diagnose("warped_corner", profile={"printer": "bambu_p1s", "material": "pla"}, findings=[], spot=spot)
    assert res_spot["ranked_causes"][0]["id"] == "shrinkage_no_enclosure"
    assert res_spot["ranked_causes"][0]["confidence"] == "flagged_on_print"
    assert "warp_corner" in res_spot["ranked_causes"][0]["matched_spot"]


def test_ai_brief_and_message_keys():
    en = load_messages("en")
    api.load((SAMPLES / "hook.stl").read_bytes(), "hook.stl")
    res = api.diagnose(
        "layer_split",
        [0, 0, 1],
        {"material": "abs", "printer": "bambu_a1"},
        answers={"how_split": "on_printer"},
    )
    brief = res["ai_brief"]
    assert "photo attached" in brief
    assert "Bambu Lab A1" in brief
    assert "ABS" in brief
    assert "hook.stl" in brief
    assert "Top candidate causes" in brief
    assert res["on_your_part"]
    for c in res["ranked_causes"]:
        assert c["confidence_message"]["key"] in en
        for m in c["reason_messages"]:
            assert m["key"] in en


def test_unknown_symptom_raises():
    with pytest.raises(ValueError):
        api.diagnose("not_a_real_symptom")


def test_inspect_spot_overhang_on_corpus_pegboard_hook():
    en = load_messages("en")
    api.load((CORPUS / "pegboard_hook.stl").read_bytes(), "pegboard_hook.stl")
    chk = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla"})
    oh = next(f for f in chk["findings"] if f["rule"] in ("support_marks", "bridge_sag"))
    z_mid = (oh["bbox"][0][2] + oh["bbox"][1][2]) / 2.0
    spot = api.inspect_spot([0, 0, 1], z_mm=z_mid, profile={"printer": "bambu_p1s", "material": "pla"}, findings=chk["findings"])
    sig_ids = {s["id"] for s in spot["signals"]}
    assert sig_ids & {"steep_overhang", "bridge"}
    assert spot["layer_index"] >= 2
    assert spot["summary_message"]["key"] in en
    for s in spot["signals"]:
        assert s["message"]["key"] in en

    diag = api.diagnose("rough_overhang", [0, 0, 1], {"printer": "bambu_p1s", "material": "pla"}, findings=[], spot=spot)
    assert diag["ranked_causes"][0]["id"] == "overhang_too_steep"
    assert diag["ranked_causes"][0]["confidence"] == "flagged_on_print"


def test_inspect_spot_base_corner_and_area_jump_on_corpus_parts():
    # Base corner on corpus tray.stl
    api.load((CORPUS / "tray.stl").read_bytes(), "tray.stl")
    info = api.check([0, 0, 1], {"printer": "prusa_mk4s", "material": "abs"})
    # tray.stl sits from x=-60..60, y=-40..40, z=0..20 in part coords -> (-59.5, -39.5, 0.2) is a sharp 90 deg bed corner
    spot_corner = api.inspect_spot(
        [0, 0, 1],
        point=[-59.5, -39.5, 0.2],
        profile={"printer": "prusa_mk4s", "material": "abs"},
        findings=info["findings"],
    )
    sig_ids = {s["id"] for s in spot_corner["signals"]}
    assert "on_bed" in sig_ids
    assert "base_corner" in sig_ids
    assert spot_corner["layer_index"] <= 2

    # Floor-to-wall sudden area jump on corpus ribbed_housing.stl
    api.load((CORPUS / "ribbed_housing.stl").read_bytes(), "ribbed_housing.stl")
    rh = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla"})
    fsl = next(f for f in rh["findings"] if f["rule"] == "floor_shrink_line")
    z_jump = (fsl["bbox"][0][2] + fsl["bbox"][1][2]) / 2.0
    spot_jump = api.inspect_spot([0, 0, 1], z_mm=z_jump, profile={"printer": "bambu_p1s", "material": "pla"}, findings=rh["findings"])
    assert "area_jump" in {s["id"] for s in spot_jump["signals"]}


def test_inspect_spot_sideways_hole_on_l_bracket():
    api.load((SAMPLES / "l_bracket.stl").read_bytes(), "l_bracket.stl")
    chk = api.check([0, 0, 1], {"printer": "bambu_p1s", "material": "pla"})
    hole = next(f for f in chk["findings"] if f["rule"] == "sideways_hole_oval")
    z_hole = (hole["bbox"][0][2] + hole["bbox"][1][2]) / 2.0
    spot = api.inspect_spot([0, 0, 1], z_mm=z_hole, profile={"printer": "bambu_p1s", "material": "pla"}, findings=chk["findings"])
    assert "sideways_hole" in {s["id"] for s in spot["signals"]}

    diag = api.diagnose("sagging_hole", [0, 0, 1], {"printer": "bambu_p1s", "material": "pla"}, findings=[], spot=spot)
    assert diag["ranked_causes"][0]["id"] == "sideways_hole_roof"
    assert diag["ranked_causes"][0]["confidence"] == "flagged_on_print"


def test_retraction_calibration_part():
    from fdmcore.mesh import load_stl

    r = api.calibration_part("retraction")
    assert r["name"] == "retraction_test.stl"
    assert "towers" in r["how"].lower()
    mesh = load_stl(r["stl"])
    assert mesh.face_count > 40 and mesh.volume() > 1500


def test_advice_fits_the_material_and_the_printer():
    """PLA on an open printer gets no enclosure advice meant for ABS; ABS still does (T-766)."""
    def texts(symptom, material, printer="bambu_a1"):
        r = api.diagnose(symptom, profile={"printer": printer, "material": material}, findings=[])
        fixes = [*r["fixes"], *(f for c in r["ranked_causes"] for f in c["fixes"])]
        assert not any("for" in f for f in fixes)
        return " ".join([r["why"], *(f["text"] for f in fixes), *(c["title"] + c["why"] for c in r["ranked_causes"])])

    for symptom in ("warped_corner", "came_loose", "layer_split"):
        pla, abs_ = texts(symptom, "pla"), texts(symptom, "abs")
        assert not any(w in pla for w in ("ABS", "ASA", "enclosure", "glue")), pla
        assert "closed enclosure" in abs_
        assert "drafts" in pla
    assert "side fan" in texts("warped_corner", "pla", "bambu_p1s")
