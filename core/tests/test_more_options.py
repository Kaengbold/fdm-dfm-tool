"""More options' filters (T-658, web/steps/morefilter.js) under Node."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def run_js(body: str, data):
    if not NODE:
        pytest.skip("node not installed")
    tmp = Path(tempfile.mkdtemp())
    (tmp / "m.mjs").write_text((ROOT / "web" / "steps" / "morefilter.js").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp / "d.json").write_text(json.dumps(data), encoding="utf-8")
    script = (f'import * as M from "{(tmp / "m.mjs").as_uri()}";\nimport {{ readFileSync }} from "node:fs";\n'
              f'const D = JSON.parse(readFileSync({json.dumps(str(tmp / "d.json"))}, "utf8"));\n'
              f"console.log(JSON.stringify((() => {{ {body} }})()));")
    proc = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True)
    shutil.rmtree(tmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def row(i, material="pla", nozzle="0.4", safety=4.0, minutes=60, grams=20, ok=True, cost=0.4, design=False):
    return {"i": i, "material": material, "material_name": material.upper(), "nozzle": nozzle, "safety": safety,
            "minutes": minutes, "total_g": grams, "meets_target": ok, "cost": cost,
            "reinforcements": [{"label": "round"}] if design else []}


ROWS = [row(0), row(1, "petg", minutes=50, cost=0.6), row(2, nozzle="0.6", minutes=40, safety=3.2),
        row(3, safety=9, minutes=90, grams=35, design=True), row(4, safety=2, ok=False, minutes=30)]


def ids(out):
    return [r["i"] for r in out]


def test_filters_fix_what_the_user_chose():
    out = run_js("""const f = (x) => M.filterMore(D, { ...M.NO_FILTERS, ...x });
      return { all: f({}), below: f({ below: true }), pla: f({ material: "pla" }), noz: f({ nozzle: "0.6" }),
        strong: f({ minSafety: 4 }), quick: f({ maxMinutes: 55 }), light: f({ maxGrams: 25 }), withD: f({ design: "with" }),
        withoutD: f({ design: "without" }), byTime: f({ sort: "time", below: true }), byStrength: f({ sort: "strength" }),
        byCost: f({ sort: "cost" }), choices: M.moreChoices(D) };""", ROWS)
    assert ids(out["all"]) == [0, 1, 2, 3]  # the engine's order; below the target hidden
    assert ids(out["below"]) == [0, 1, 2, 3, 4]
    assert ids(out["pla"]) == [0, 2, 3]
    assert ids(out["noz"]) == [2]
    assert ids(out["strong"]) == [0, 1, 3]
    assert ids(out["quick"]) == [1, 2]
    assert ids(out["light"]) == [0, 1, 2]
    assert ids(out["withD"]) == [3] and ids(out["withoutD"]) == [0, 1, 2]
    assert ids(out["byTime"]) == [4, 2, 1, 0, 3]
    assert ids(out["byStrength"])[0] == 3
    assert ids(out["byCost"])[-1] == 1
    assert out["choices"] == {"materials": [{"id": "pla", "name": "PLA"}, {"id": "petg", "name": "PETG"}],
                              "nozzles": ["0.4", "0.6"], "design": True}
