"""The layer preview (T-780): lines out of real slicer G-code, the engine's own drawing, and Quick print's comparisons."""

import gzip
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pytest

from fdmcore import api

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
P1S = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}


def load(name: str) -> None:
    api.load((ROOT / "web" / "samples" / f"{name}.stl").read_bytes(), name)


def run_js(module: str, body: str, *args: str):
    if not NODE:
        pytest.skip("node not installed")
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "m.mjs"  # .mjs: web/ has no package.json, Node would read .js as CommonJS
        source = (ROOT / "web" / module).read_text(encoding="utf-8")
        out.write_text("\n".join(x for x in source.splitlines() if not x.startswith("import ")), encoding="utf-8")
        script = f'import * as M from "{out.as_uri()}"; import fs from "node:fs"; import zlib from "node:zlib"; console.log(JSON.stringify(await (async () => {{ {body} }})()));'
        proc = subprocess.run([NODE, "--input-type=module", "-e", script, *args], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("name,height", [("orca", 10.0), ("prusa", 9.95), ("quick_vs_gcode_l_bracket_w3", 30.0)])
def test_reads_the_lines_of_real_gcode(name, height):
    r = run_js("steps/gcodelines.js", """
      const r = M.gcodeLines(new Uint8Array(zlib.gunzipSync(fs.readFileSync(process.argv[1]))));
      const few = M.gcodeLines(new Uint8Array(zlib.gunzipSync(fs.readFileSync(process.argv[1]))), 2000);
      const kinds = [0, 0, 0, 0, 0, 0]; r.kind.forEach((k) => { kinds[k] += 1; });
      const xs = [...r.segments].filter((_, i) => i % 3 === 0 && r.kind[Math.floor(i / 6)] < 4);
      return { kinds, layers: r.total_layers, top: r.z_mm.at(-1), mid: Math.max(...xs) + Math.min(...xs), few: few.kind.length, fewTop: few.z_mm.at(-1),
        solid: few.layer_no.length < r.layer_no.length };
    """, str(ROOT / "core" / "tests" / "gcode" / f"{name}.gcode.gz"))
    assert all(n > 0 for n in r["kinds"][:4]), "outside, inside, solid and infill lines"
    assert r["top"] == r["fewTop"] == pytest.approx(height) and abs(r["mid"]) < 0.02
    assert r["few"] < 4000


def test_draws_supports_and_brim_only_when_they_are_on():
    load("mushroom")
    on = {"wall_loops": "2", "sparse_infill_density": "15%", "enable_support": "1", "brim_type": "outer_only", "brim_width": "5"}
    for settings, kinds in ((on, {0, 1, 2, 3, 4, 5}), ({"wall_loops": "1"}, {0, 2, 3})):
        r = api.print_lines([0, 0, 1], P1S, settings)
        kind = np.frombuffer(r["kind"], np.uint8)
        seg = np.frombuffer(r["segments"], np.float32).reshape(-1, 6)
        assert set(kind.tolist()) == kinds
        assert len(seg) == len(kind) == len(np.frombuffer(r["layer"], np.int32)) == len(np.frombuffer(r["height"], np.float32))
        assert len(r["layer_no"]) == len(r["z_mm"]) <= 120 and r["layer_no"][-1] <= r["total_layers"]
        model = seg[kind < 4]
        size = api._S._require().mesh.size if hasattr(api, "_S") else None
        assert size is None or np.all(np.abs(np.ptp(model[:, :2], axis=0)) <= size[:2] + 0.1)


def test_hatch_stays_inside_and_skips_holes():
    from shapely.geometry import LineString, Point, box

    from fdmcore.layerview import _hatch

    shape = box(0, 0, 20, 10).difference(Point(10, 5).buffer(3))
    lines = _hatch(shape, 0.5, 45)
    assert len(lines) > 30
    assert all(shape.buffer(1e-6).covers(LineString(x.reshape(2, 2))) for x in lines)
    total = sum(np.hypot(*(x[2:] - x[:2])) for x in lines) * 0.5
    assert total == pytest.approx(shape.area, rel=0.03)


def test_the_goals_differ_and_turning_shows_what_it_brings():
    """Quality and Fast used to give the same file."""
    load("l_bracket")
    r = api.quick_compare(P1S)
    goals = r["goals"]
    assert set(goals) == {"strong", "quality", "light", "fast"} and r["as_it_came"]["up"] == [0.0, 0.0, 1.0]
    assert goals["quality"]["layer_height"] < goals["light"]["layer_height"] < goals["fast"]["layer_height"]
    assert goals["fast"]["minutes"] < goals["quality"]["minutes"] and goals["strong"]["walls"] > goals["fast"]["walls"]
    assert api.quick_compare(P1S, goals=[])["goals"] == {}
    assert api.quick_print("strong", "unsure", P1S, {"any": True})["strength"]["gain"] > 1.3


def test_says_only_what_is_really_better():
    r = run_js("steps/quicklogic.js", """
      const came = { minutes: 60, total_g: 40, support_g: 12 };
      const side = { up: [1, 0, 0], minutes: 40, total_g: 26, support_g: 0 };
      const same = { up: [0, 0, 1], minutes: 60, total_g: 40, support_g: 12 };
      const worse = { up: [1, 0, 0], minutes: 90, total_g: 60, support_g: 12 };
      const keys = (o, s) => M.whyBetter(o, came, s).map((m) => m.key.split(".").pop());
      return [keys(side, { gain: 1.8 }), keys(side, null), keys(same, { gain: 1 }), keys(worse, { gain: 1.1 }), M.whyBetter(side, null, null)];
    """)
    assert r == [["strong", "support"], ["support", "time"], ["same"], [], []]


def test_sending_to_a_klipper_printer():
    r = run_js("steps/toprinter.js", """
      const calls = [];
      await M.sendToKlipper("http://10.0.0.5", "part.gcode", "G28", async (url, o) => { calls.push([url, o.method, o.body.get("file").name, o.body.get("print")]); return { ok: true }; });
      const refused = await M.sendToKlipper("http://10.0.0.5", "a", "b", async () => ({ ok: false, status: 401 })).catch((e) => e.message);
      return { calls, refused, at: ["192.168.1.20", " http://voron.local:7125/x ", "", "not an address"].map(M.printerOrigin),
        way: ["bambu_a1", "prusa_mini", "elegoo_centauri_carbon"].map(M.wayFor) };
    """)
    assert r["calls"] == [["http://10.0.0.5/server/files/upload", "POST", "part.gcode", None]], "uploaded, never started"
    assert r["refused"] == "401" and r["at"] == ["http://192.168.1.20", "http://voron.local:7125", None, None]
    assert r["way"] == ["bambu", "prusa", "klipper"]
