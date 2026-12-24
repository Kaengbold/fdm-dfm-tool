"""Quick print in the app (T-773) and a new part's clean slate (T-758): the rules without a page, under Node. The step
itself runs in tools/e2e_smoke.py."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def run_js(body: str):
    if not NODE:
        pytest.skip("node not installed")
    with tempfile.TemporaryDirectory() as d:
        uris = {}
        for name, src in (("S", "state.js"), ("F", "flow.js"), ("Q", "steps/quicklogic.js")):
            out = Path(d) / f"{name}.mjs"  # .mjs: web/ has no package.json, Node would read .js as CommonJS
            out.write_text((ROOT / "web" / src).read_text(encoding="utf-8"), encoding="utf-8")
            uris[name] = out.as_uri()
        script = "".join(f'import * as {n} from "{u}";\n' for n, u in uris.items()) + f"console.log(JSON.stringify((() => {{ {body} }})()));"
        proc = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_quick_flow_is_two_steps():
    out = run_js("""
      const ids = (mode) => F.visibleSteps({ ...S.initialState(), mode }).map((x) => x.id);
      return { quick: ids("quick"), optimize: ids("optimize").includes("quick"), tools: ids("tools"), next: F.nextStep("part", { ...S.initialState(), mode: "quick" }) };
    """)
    assert out == {"quick": ["part", "quick"], "optimize": False, "tools": ["part", "workshop"], "next": "quick"}


def test_a_new_part_starts_clean():
    """T-758: nothing of the last part stays (marks, option, results, Undo); the user's own setup does."""
    out = run_js("""
      const s = S.createStore();
      s.set({ goal: "strong", profile: { printer: "bambu_p1s", material: "petg", nozzle: "", nozzles: [] }, noLoads: true, quickHold: { guess: 1 } });
      s.set({ holds: [{ region: 3 }] });
      s.set({ loads: [{ region: 5 }], option: { up: [0, 0, 1] }, optimized: 1, constraints: { walls: 4 }, exportOff: ["x"], copies: 3, pauses: [2],
        visited: ["part", "setup", "done"] });
      s.setResult("optimize", 1, s.deps("model"));
      const before = s.revisions().model;
      let told = [];
      s.subscribe((_, changed) => { told = changed; });
      s.newPart({ part: { name: "b.stl" } });
      const st = s.get();
      return { st, result: s.result("optimize") ?? null, undo: s.canUndo(), bumped: s.revisions().model > before, told: ["part", "option", "holds"].every((k) => told.includes(k)) };
    """)
    st = out["st"]
    assert st["part"]["name"] == "b.stl" and st["goal"] == "strong" and st["profile"]["material"] == "petg"
    assert (st["holds"], st["loads"], st["noLoads"], st["option"], st["quickHold"]) == ([], [], False, None, None)
    assert (st["constraints"], st["exportOff"], st["copies"], st["pauses"], st["visited"]) == ({}, [], 1, [], ["part"])
    assert out["result"] is None and out["undo"] is False and out["bumped"] and out["told"]


def test_what_stops_a_quick_print():
    out = run_js("""
      const f = (rule, severity, short_title = rule) => ({ rule, severity, short_title });
      return { fine: Q.stoppers([f("warping", "warn"), f("support_marks", "problem")]),
        thin: Q.stoppers([f("too_thin_to_print", "problem", "Too thin"), f("too_thin_to_print", "problem", "Too thin")]),
        loose: Q.stoppers([f("print_may_fail", "warn")]), big: Q.stoppers([f("exceeds_build_volume", "problem")]).noFile };
    """)
    assert out["fine"] == {"list": [], "noFile": False}
    assert out["thin"] == {"list": ["Too thin"], "noFile": False}
    assert out["loose"]["list"] == ["print_may_fail"] and out["big"] is True


def test_fixes_why_and_times():
    out = run_js("""
      const rows = [["enable_support", "1"], ["brim_type", "no_brim"], ["bridge_speed", "25"]].map(([key, value]) => ({ key, value }));
      return { fixes: Q.safeFixes(rows),
        why: [Q.whyLine("strong", { kept: 0.9 }), Q.whyLine("strong", { kept: 0.6 }), Q.whyLine("strong", { kept: null }), Q.whyLine("strong", null), Q.whyLine("fast", null)],
        bambu: Q.gcodeMinutes("; model printing time: 23m 45s; total estimated time: 1h 29m 30s\\nG1"),
        prusa: Q.gcodeMinutes(new TextEncoder().encode("G1\\n; estimated printing time (normal mode) = 1d 2h 3m 0s\\n")), none: Q.gcodeMinutes("G1"), empty: Q.gcodeMinutes(null) };
    """)
    assert out["fixes"] == ["quick.fix.supports", "quick.fix.bridges"]
    assert out["why"] == ["quick.why.strong", "quick.why.compromise", "quick.why.unknown", "quick.why.noStrength", "quick.why.fast"]
    assert out["bambu"] == 89.5 and out["prusa"] == 1563 and out["none"] is None and out["empty"] is None


def test_design_changes_read_as_a_few_plain_rows():
    out = run_js("""
      const e = (id, rule, title) => ({ id, rule, title, description: "why" });
      return { rows: Q.changeRows([e("c1", "sharp_bed_corners", "Round 1"), e("c2", "sharp_bed_corners", "Round 2"), e("r", "quick_rib", "Add a rib")]),
        none: Q.changeRows(null), lies: [[0, 0, 1], [0, 0, -1], [0, -1, 0], [1, 1, 0]].map(Q.liesKey) };
    """)
    assert [(r["text"], r["title"], r["ids"]) for r in out["rows"]] == [
        ("quick.change.corners", "Round 1", ["c1", "c2"]), (None, "Add a rib", ["r"])]
    assert out["none"] == [] and out["lies"] == ["quick.lies.loaded", "quick.lies.flipped", "quick.lies.side", "quick.lies.tilted"]


def test_last_setup_only_brings_back_what_still_exists():
    out = run_js("""
      const mem = new Map(); const storage = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) };
      const none = Q.lastSetup({ printers: {}, materials: {} }, storage);
      Q.rememberSetup({ printer: "my_old", material: "pla", nozzle: "0.6" }, storage);
      const some = Q.lastSetup({ printers: { p1s: {} }, materials: { pla: {} } }, storage);
      mem.set("fdm-last-setup", "not json");
      return { none, some, broken: Q.lastSetup({}, storage) };
    """)
    empty = {"printer": None, "material": None, "nozzle": None}
    assert out == {"none": empty, "some": {"printer": None, "material": "pla", "nozzle": "0.6"}, "broken": empty}


def test_texts_exist_and_promise_no_strength():
    """Every key the step uses is in the table, and no Quick print text gives a safety number or a weight."""
    text = (ROOT / "web" / "messages" / "en.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'^\s*"([\w.]+)":', text, re.M))
    src = "".join((ROOT / "web" / "steps" / f).read_text(encoding="utf-8") for f in ("quick.js", "quicklogic.js"))
    used = set(re.findall(r'"((?:quick|setup|done|step|holds)\.[\w.]+)"', src))
    assert used <= keys, used - keys
    for goal in ("strong", "quality", "light", "fast"):
        assert {f"quick.goal.{goal}.line", f"setup.goal.{goal}"} <= keys
    for part in ("carry.unsure", "carry.nothing", "carry.light", "carry.heavy", "stage.loads", "stage.walls", "stage.settings", "stage.check", "stage.design",
                 "change.slicer", "change.both", "change.slicer.line", "change.both.line", "more.slicer", "more.both",
                 "why.balanced", "why.fast", "why.light", "why.quality", "noGcode.too_big", "noGcode.no_profile", "noGcode.failed"):
        assert f"quick.{part}" in keys
    mine = re.findall(r'^\s*"quick\.[\w.]+": (.*)$', text, re.M)
    assert mine and not any(re.search(r"×|\bkg\b", line) for line in mine)
