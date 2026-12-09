"""Design edits made on the STEP part's B-rep with exact CAD tools (T-529): the engine's edits for the L-bracket
fixture (with their intents, T-528) go through web/brep.js applyEdits under Node (tools/check_brep_edits.mjs), as
the write-back worker runs them. Exact edits keep the face count near the original (a resized hole stays one
cylinder), the same edit forced onto the mesh path comes out faceted, and one that can't be made exactly falls back
to its pieces. Needs Node and tools/node_modules (see tools/check_step_faces.mjs); skipped without them."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api
from fdmcore.features import _intent, _prism, _prism_shape
from test_edit_intents import UP, load_bracket

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "tools" / "node_modules"
STEP = ROOT / "tools" / "fixtures" / "l_bracket.step"


def plain(e: dict) -> dict:
    return {k: (np.frombuffer(v, "<f4").tolist() if k == "mesh" else v) for k, v in e.items() if not k.startswith("_")}


def gusset() -> dict:
    """A rib in the bracket's inside corner, as an edit the user placed: a triangle 10 mm each way, 2 mm thick."""
    outline = [np.array(p, float) for p in ((-25.3, 0, 4.7), (-15, 0, 4.7), (-25.3, 0, 15))]
    half = np.array([0, 1.0, 0])
    return {"id": "rib", "rule": "design_change", "title": "Rib in the corner", "op": "add", "param": None,
            "mesh": _prism(outline, half).astype("<f4").tobytes(), "pieces": [8],
            "intent": _intent("rib", {"thickness_mm": 2.0}, [_prism_shape([p - half for p in outline], 2 * half, add=True)])}


@pytest.fixture(scope="module")
def applied(tmp_path_factory):
    node = shutil.which("node")
    if not node or not all((MODULES / p).exists() for p in ("replicad-opencascadejs", "occt-import-js")):
        pytest.skip("needs node and tools/node_modules (replicad-opencascadejs, occt-import-js)")
    load_bracket()
    hole = next(r for r in api.regions()["regions"] if r.get("hole_diameter") and abs(r["hole_diameter"] - 6) < 0.2)
    api.set_fit(hole["id"], UP, partner_mm=6.5, fit="loose")
    s = api._require()
    s.weak_spot, s.strength_verdict = ((-24.0, 0.0, 6.0), 1.0), "likely to break"
    edits = api.design(UP)["edits"]
    picked = [next(e for e in edits if e["id"].startswith(k)) for k in ("teardrop", "fit-", "stress-chamfer")]
    picked += api.volume_solid(UP, [{"kind": "add_solid", "lo": [0, -10, 5], "hi": [20, 10, 7]},
                                    {"kind": "cut_solid", "lo": [5, -5, 1], "hi": [15, 5, 3]}])
    picked.append(gusset())
    broken = dict(picked[2], id="too-big-round")  # a round far bigger than the part: OpenCascade can't make it, even smaller
    broken["intent"] = json.loads(json.dumps(picked[2]["intent"]))
    for item in broken["intent"]["refs"]["edges"]:
        item["size"] = 600.0
    picked.append(broken)
    path = tmp_path_factory.mktemp("brep") / "edits.json"
    path.write_text(json.dumps([plain(e) for e in picked]))
    proc = subprocess.run([node, str(ROOT / "tools" / "check_brep_edits.mjs"), str(STEP), str(path)],
                          capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def by_id(out: dict, prefix: str) -> dict:
    return next(v for k, v in out["edits"].items() if k.startswith(prefix))


@pytest.mark.parametrize("prefix", ["teardrop", "fit-", "solid-0", "solid-1", "rib", "stress-chamfer"])
def test_each_edit_is_made_with_exact_faces(applied, prefix):
    r = by_id(applied, prefix)
    exact, mesh = r["exact"], r["mesh"]
    assert exact["valid"] and [n["how"] for n in exact["notes"]] == ["exact"], exact["notes"]
    assert exact["faces"] <= applied["before"]["faces"] + 7, exact  # a few new faces, not facets
    assert exact["dV"] == pytest.approx(mesh["dV"], rel=0.05, abs=2.0)  # the same change of plastic either way


def test_a_resized_hole_stays_one_cylinder(applied):
    r = by_id(applied, "fit-")
    assert r["exact"]["faces"] == applied["before"]["faces"] and r["exact"]["dV"] < 0
    assert r["mesh"]["faces"] > 3 * applied["before"]["faces"]  # the faceted path: strips round the hole


def test_a_change_that_fails_exactly_falls_back_to_its_pieces(applied):
    r = applied["edits"]["too-big-round"]["exact"]
    (note,) = r["notes"]
    assert note["how"] == "mesh" and note["why"] and r["valid"] and r["dV"] > 0


def test_all_together_write_one_valid_step(applied):
    every = applied["all"]
    assert every["valid"] and {n["how"] for n in every["notes"] if n["id"] != "too-big-round"} == {"exact"}
    assert applied["written"] == {"solids": 1, "faces": every["faces"], "valid": True}
    assert every["meshFaces"] == every["faces"] and every["triangles"] > 0  # shown and re-checked with its face ids



def test_a_turn_turns_the_cad_part_first(tmp_path):
    """T-729: the Tools mode's "Which way up?" turns the part itself; for a STEP part a first ``turn`` entry in its
    edits turns the solid in OpenCascade before the edits, so the written STEP lies the same way as the part shown
    and edits made afterwards (in the turned coordinates) land where they were placed. Same faces, same volume."""
    node = shutil.which("node")
    if not node or not (MODULES / "replicad-opencascadejs").exists():
        pytest.skip("needs node and tools/node_modules (replicad-opencascadejs)")
    copy = tmp_path / "brep.mjs"
    copy.write_text((ROOT / "web" / "brep.js").read_text(encoding="utf-8"), encoding="utf-8")
    tip = [[1, 0, 0], [0, 0, -1], [0, 1, 0]]  # 90° about X: +Y goes up
    script = (f'import Module from "replicad-opencascadejs";\nimport fs from "node:fs";\n'
              f'import * as B from "{copy.as_uri()}";\n'
              "const oc = await Module();\n"
              f'oc.FS.writeFile("/in.step", fs.readFileSync({json.dumps(str(STEP))}));\n'
              "const reader = new oc.STEPControl_Reader(); reader.ReadFile('/in.step'); reader.TransferRoots(new oc.Message_ProgressRange());\n"
              "const solid = B.solids(oc, reader.OneShape())[0];\n"
              "const box = (soup) => { const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];\n"
              "  for (let i = 0; i < soup.length; i += 3) for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], soup[i + k]); hi[k] = Math.max(hi[k], soup[i + k]); }\n"
              "  return [lo, hi]; };\n"
              f"const turned = B.applyEdits(oc, solid, [{{ id: 'turn', op: 'turn', rotation: {json.dumps(tip)} }}]);\n"
              "console.log(JSON.stringify({ before: { box: box(B.tessellate(oc, solid).soup), faces: B.faces(oc, solid).length, volume: B.volume(oc, solid) },\n"
              "  after: { box: box(B.tessellate(oc, turned.shape).soup), faces: B.faces(oc, turned.shape).length, volume: B.volume(oc, turned.shape),\n"
              "    valid: B.isValid(oc, turned.shape), notes: turned.notes } }));\n")
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, cwd=ROOT / "tools",
                         timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    r = json.loads(out.stdout.strip().splitlines()[-1])
    before, after = r["before"], r["after"]
    assert after["valid"] and after["notes"] == [] and after["faces"] == before["faces"]
    assert after["volume"] == pytest.approx(before["volume"], rel=1e-6)
    lo, hi = (np.asarray(b) for b in before["box"])
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]) @ np.asarray(tip, float).T
    np.testing.assert_allclose(after["box"], [corners.min(0), corners.max(0)], atol=0.05)


def test_an_outline_a_hair_off_flat_is_made_flat(tmp_path):
    """T-668: an outline across a hole fitted from a STEP part's triangles comes 0.1 µm off flat after rounding, and
    OpenCascade refuses to make a face of it. brep.flattened moves such points onto one plane, and leaves an outline
    that is really bent alone."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    copy = tmp_path / "brep.mjs"
    copy.write_text((ROOT / "web" / "brep.js").read_text(encoding="utf-8"), encoding="utf-8")
    script = (f'import {{ flattened }} from "{copy.as_uri()}";\n'
              "const hair = [[0.0002, -15.0501, 12], [4.2499, -15.0501, 19.25], [2.09, -15.0501, 21.4], [-2.09, -15.0502, 21.4], [-4.2495, -15.0502, 19.25]];\n"
              "const bent = hair.map((p, i) => (i === 2 ? [p[0], p[1] + 0.5, p[2]] : p));\n"
              "console.log(JSON.stringify([flattened(hair).outline, flattened(bent).outline]));\n")
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=True).stdout
    flat, bent = (np.asarray(o) for o in json.loads(out))
    n = np.cross(flat[1] - flat[0], flat[2] - flat[0])
    n /= np.linalg.norm(n)
    assert np.abs((flat - flat[0]) @ n).max() < 1e-9
    assert np.abs(flat[:, 1] + 15.05015).max() < 2e-4  # moved by a hair only
    assert bent[2][1] == pytest.approx(-14.5501)  # really bent: left for OpenCascade to refuse
