// Times the whole detailed strength check in Pyodide under Node on a recorded G-code (T-718): how many
// cubes the browser can solve in reasonable time (the cap `detailed_voxels`). Uses the engine files of this checkout.
//
//   npm install --no-save --prefix tools pyodide@0.27.8     (once)
//   node tools/time_detailed_pyodide.mjs [sample] [cubes,...]   (default: l_bracket, 40000,100000)
//   node tools/time_detailed_pyodide.mjs [sample] quick          the quick check without and with zoom boxes (T-719)
import { loadPyodide } from "pyodide";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const name = process.argv[2] || "l_bracket";
const quick = process.argv[3] === "quick";
const cubes = quick ? [] : (process.argv[3] || "40000,100000").split(",").map(Number);
const py = await loadPyodide();
await py.loadPackage(["numpy", "shapely", "pyyaml", "scipy"]);
const manifest = JSON.parse(fs.readFileSync(`${root}/core/fdmcore/manifest.json`, "utf8"));
for (const file of Array.isArray(manifest) ? manifest : Object.keys(manifest)) {
  const to = `/home/pyodide/fdmcore/${file}`;
  py.FS.mkdirTree(to.slice(0, to.lastIndexOf("/")));
  py.FS.writeFile(to, fs.readFileSync(`${root}/core/fdmcore/${file}`, "utf8"));
}
py.FS.writeFile("/home/pyodide/part.stl", fs.readFileSync(`${root}/web/samples/${name}.stl`));
py.FS.writeFile("/home/pyodide/part.gcode", zlib.gunzipSync(fs.readFileSync(`${root}/core/tests/gcode/quick_vs_gcode_${name}_w3.gcode.gz`)));
py.runPython("import sys; sys.path.insert(0, '/home/pyodide')");
if (quick) {
  for (const zoom of ["False", "True", "False"]) {  // the first run also loads and warms up
    console.log(py.runPython(`
from time import perf_counter
from fdmcore import api

api.load(open('/home/pyodide/part.stl', 'rb').read(), '${name}')
prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}
loads = [{"region": 1, "kind": "fixed"}, {"region": 4, "kind": "force", "kg": 10, "direction": "down"}]
t = perf_counter()
r = api.strength([0.0, -1.0, 0.0], loads, prof, zoom=${zoom})
f"${name}: quick check, zoom ${zoom}: {perf_counter() - t:.1f} s, safety x{r['safety_factor']:.2f}"
`));
  }
}
for (const n of cubes) {
  console.log(py.runPython(`
from time import perf_counter
from fdmcore import api
from fdmcore.api import session

api.load(open('/home/pyodide/part.stl', 'rb').read(), '${name}')
prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}
up = [0.0, -1.0, 0.0]  # how the recorded G-code was sliced (core/tests/test_gcode.py)
api.load_gcode(open('/home/pyodide/part.gcode', 'rb').read(), up)
session._analysis["detailed_voxels"] = ${n}
loads = [{"region": 1, "kind": "fixed"}, {"region": 4, "kind": "force", "kg": 10, "direction": "down"}]
t = perf_counter()
r = api.strength(up, loads, prof, detailed=True, heat=False)
f"${name}: {r['mesh']['voxels']} cubes ({r['mesh']['voxel_mm']:.2f} mm): detailed check {perf_counter() - t:.1f} s, safety x{r['safety_factor']:.2f}"
`));
}
