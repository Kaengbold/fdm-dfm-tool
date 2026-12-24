"""Quick print's material helper (T-775): the answers become the usual rules, and the easiest fitting material wins."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from fdmcore.profile import presets

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
INSIDE = {"place": "inside", "heat": "room", "bend": "stiff"}


def helper(cases: list[tuple], owned=()):
    """suggestMaterial for each (printer, answers, have) with the real presets."""
    if not NODE:
        pytest.skip("node not installed")
    data = presets()
    catalog = {"printers": data["printers"], "materials": data["materials"], "owned": list(owned)}
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "package.json").write_text('{"type": "module"}', encoding="utf-8")
        for f in ("materialhelp.js", "args.js"):
            shutil.copy(ROOT / "web" / "steps" / f, d)
        (Path(d) / "run.js").write_text(
            'import { suggestMaterial, environmentOf, answered } from "./materialhelp.js";\n'
            f"const catalog = {json.dumps(catalog)}, cases = {json.dumps(cases)};\n"
            "console.log(JSON.stringify(cases.map(([p, a, have]) => ({ r: suggestMaterial(catalog, p, a, have), env: environmentOf(a), ok: answered(a) }))));",
            encoding="utf-8")
        proc = subprocess.run([NODE, str(Path(d) / "run.js")], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_easiest_material_that_fits_wins():
    out = helper([
        ("bambu_a1", INSIDE, []),
        ("bambu_a1", {**INSIDE, "place": "outside"}, []),
        ("bambu_a1", {**INSIDE, "heat": "hot"}, []),
        ("bambu_a1", {**INSIDE, "bend": "rubber"}, []),
    ])
    assert [c["r"]["best"]["id"] for c in out] == ["pla", "petg", "petg", "tpu_95a"]
    assert [c["r"]["best"]["reasons"] for c in out] == [["easy"], ["sun"], ["heat"], ["flex"]]
    assert out[0]["r"]["second"]["id"] == "petg"  # another kind of plastic, not PLA+
    assert out[3]["r"]["second"] is None and all(c["ok"] for c in out)


def test_filaments_at_home_come_first_when_they_fit():
    out = helper([
        ("bambu_p1s", INSIDE, ["petg"]),
        ("bambu_p1s", {**INSIDE, "place": "outside"}, ["pla", "asa"]),
        ("bambu_p1s", {**INSIDE, "place": "outside"}, ["pla"]),
    ])
    assert [(c["r"]["best"]["id"], c["r"]["mustBuy"]) for c in out] == [("petg", False), ("asa", False), ("petg", True)]


def test_an_open_printer_is_warned_about_warping():
    (a1, p1s) = helper([(p, {**INSIDE, "place": "outside"}, ["asa"]) for p in ("bambu_a1", "bambu_p1s")])
    assert a1["r"]["best"]["warps"] and not p1s["r"]["best"]["warps"]


def test_the_checks_get_the_same_answers():
    out = helper([("bambu_a1", a, []) for a in (INSIDE, {**INSIDE, "heat": "warm"}, {**INSIDE, "place": "outside"},
                                               {**INSIDE, "place": "outside", "heat": "hot"}, {"place": "inside", "heat": "room"})])
    assert [(c["env"]["temp"], c["env"]["tempC"], c["env"]["touches"]) for c in out[:4]] == [
        ("indoors", 20, []), ("warm", 40, []), ("sun", 50, ["outdoors"]), ("custom", 70, ["outdoors"])]
    assert out[4]["ok"] is False  # one question still open


def test_every_text_exists():
    table = (ROOT / "web" / "messages" / "en.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'^\s*"([\w.]+)":', table, re.M))
    src = (ROOT / "web" / "steps" / "materialhelp.js").read_text(encoding="utf-8")
    questions = {"place": ["inside", "outside"], "heat": ["room", "warm", "hot"], "bend": ["stiff", "rubber"]}
    for q, answers in questions.items():
        assert f"{q}: {json.dumps(answers)}" in src
        assert {f"quick.help.{q}", *(f"quick.help.{q}.{a}" for a in answers)} <= keys
    assert {f"quick.help.why.{r}" for r in ("flex", "sun", "heat", "easy")} <= keys
