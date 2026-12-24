"""The force field on Loads (T-764) and the one strength number everything shows (T-762), under Node."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"
NODE = shutil.which("node")


def run_js(body: str):
    if not NODE:
        pytest.skip("node not installed")
    with tempfile.TemporaryDirectory() as d:
        head = ""
        for name, src in (("P", "steps/force.js"), ("S", "state.js"), ("G", "steps/strengthsummary.js"), ("X", "steps/fixes.js")):
            out = Path(d) / f"{name}.mjs"
            out.write_text((WEB / src).read_text(encoding="utf-8"), encoding="utf-8")
            head += f'import * as {name} from "{out.as_uri()}";\n'
        proc = subprocess.run([NODE, "--input-type=module", "-e", f"{head}console.log(JSON.stringify((() => {{ {body} }})()));"],
                              capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_editing_and_switching_units_keeps_the_newtons():
    out = run_js("""
      const area = 999.88, n = 0.05 * area;
      const f = P.forceEntry(n, area);
      const mpa = f.show('MPa'), kept = f.newtons(mpa, 'MPa');
      const asN = f.show('N', mpa, 'MPa'), keptN = f.newtons(asN, 'N');
      const back = f.show('MPa', asN, 'N');
      const typed = P.forceEntry(null, 200);
      return { mpa, kept: kept === n, keptN: keptN === n, back, backN: f.newtons(back, 'MPa') === n, retyped: f.newtons('0.1', 'MPa'),
        fresh: [typed.show('N'), typed.show('MPa', '50', 'N'), typed.newtons('0.25', 'MPa')] };
    """)
    assert out["mpa"] == "0.05" and out["back"] == "0.05" and out["kept"] and out["keptN"] and out["backN"]
    assert out["retyped"] == pytest.approx(99.988)
    assert out["fresh"] == ["", "0.25", 50]


def test_forces_that_make_no_sense_are_refused():
    out = run_js("const f = P.forceEntry(null, 100); return ['0', '-3', '50', '99999999', '1e100', 'abc', ''].map((x) => f.problem(x, 'N'));")
    assert out == ["zero", "zero", None, "big", "big", None, None]


def test_the_detailed_strength_wins_while_it_belongs_to_the_part():
    out = run_js("""
      const st = S.createStore();
      st.set({ option: { safety: 3.4, safety_range: [2.0, 4.1], target: 3, meets_target: true } });
      const quick = G.strengthSummary(st);
      const extra = [{ name: 'strength', value: { result: { safety_factor: 1.8 } } }];
      st.setResult('simulate', { extra, strengthDeps: st.deps('loads', 'profile') }, st.deps('model', 'option'));
      const detailed = G.strengthSummary(st);
      st.set({ loads: [{ id: 'l1' }] });
      const otherLoads = G.strengthSummary(st);
      return { quick, tone: G.strengthTone(quick), detailed, otherLoads: otherLoads.kind,
        tones: [G.strengthTone({ safety: 3.4, range: [3.1, 4], target: 3 }), G.strengthTone({ safety: 2.2, range: [2, 4], target: 3 })] };
    """)
    assert out["quick"]["kind"] == "quick" and not out["quick"]["below"] and out["tone"] == "maybe"
    assert out["detailed"] == {"kind": "detailed", "safety": 1.8, "range": None, "target": 3, "below": True}
    assert out["otherLoads"] == "quick" and out["tones"] == ["ok", "low"]


def test_a_setting_is_only_fixed_once_a_simulation_says_so():
    out = run_js("""
      const o = { fixed: ['w', 'x'], settings: { brim_width: '5' } };
      const s = (f, warpBad) => X.statusOf(f, { option: o, warpBad });
      const w = { finding_id: 'w', rule: 'warping' }, x = { finding_id: 'x', rule: 'hole' };
      return { w: [s(w, null), s(w, true), s(w, false)], x: [s(x, null), s(x, false)],
        again: [X.settingIn({ settings: { brim_width: 5 } }, o), X.settingIn({ settings: { brim_width: 8 } }, o)] };
    """)
    assert out == {"w": ["added", "open", "fixed"], "x": ["added", "added"], "again": [True, False]}
