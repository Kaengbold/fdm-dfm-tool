// Times gcode.deposit in Pyodide under Node on a recorded G-code (T-720): what the detailed strength level's
// "plastic per cube" step costs in the browser. Uses the engine files of this checkout.
//
//   npm install --no-save --prefix tools pyodide@0.27.8     (once)
//   node tools/time_deposit_pyodide.mjs [sample] [voxels,...]   (default: l_bracket, 12000,40000)
import { loadPyodide } from "pyodide";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const name = process.argv[2] || "l_bracket";
const voxels = (process.argv[3] || "12000,40000").split(",").map(Number);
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
console.log(py.runPython(`
from time import perf_counter
import numpy as np
from fdmcore import api, gcode
from fdmcore.voxel import voxelize

api.load(open('/home/pyodide/part.stl', 'rb').read(), '${name}')
prof = {"printer": "bambu_p1s", "material": "pla", "nozzle": "0.4"}
up = api.orientations(prof)["orientations"][0]["up"]
api.load_gcode(open('/home/pyodide/part.gcode', 'rb').read(), up)
g = api._session.gcode
to_part = lambda x, d: (x @ g["q"].T) @ g["rot"] if d else (x @ g["q"].T + g["shift"]) @ g["rot"]
out = []
for n in ${JSON.stringify(voxels)}:
    grid = voxelize(api._session.mesh, n, partial=True)
    elems = np.argwhere(grid.solid)
    t = perf_counter()
    dep = gcode.deposit(g["toolpath"], grid, elems, to_part)
    out.append(f"${name}: {len(elems)} cubes (h {grid.h:.2f} mm), {int(g['toolpath'].part().sum())} lines: deposit {perf_counter() - t:.2f} s")
"\\n".join(out)
`));
