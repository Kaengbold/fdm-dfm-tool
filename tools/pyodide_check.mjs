// Runs the engine in Pyodide under Node: loads samples, ranks orientations, checks each one and
// suggests design edits for the best one.
// Catches crashes that only happen in Pyodide (older GEOS; a GEOS error there aborts the engine).
//
//   npm install --no-save --prefix tools pyodide@0.27.2     (once)
//   node tools/pyodide_check.mjs [sample,sample,...]   (or paths to .stl/.3mf files, e.g. to time big parts)
import { loadPyodide } from "pyodide";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const arg = process.argv[2] || fs.readdirSync(`${root}/web/samples`).filter((f) => f.endsWith(".stl")).map((f) => f.slice(0, -4)).join(",");
const files = arg.split(",").map((s) => (/\.(stl|3mf)$/i.test(s) ? s : `${root}/web/samples/${s}.stl`));
const py = await loadPyodide();
await py.loadPackage(["numpy", "shapely", "pyyaml", "scipy"]);
const manifest = JSON.parse(fs.readFileSync(`${root}/core/fdmcore/manifest.json`, "utf8"));
for (const name of Array.isArray(manifest) ? manifest : Object.keys(manifest)) {
  const file = `/home/pyodide/fdmcore/${name}`;
  py.FS.mkdirTree(file.slice(0, file.lastIndexOf("/")));
  py.FS.writeFile(file, fs.readFileSync(`${root}/core/fdmcore/${name}`, "utf8"));
}
py.runPython("import sys; sys.path.insert(0, '/home/pyodide')");
const dispatch = py.pyimport("fdmcore.api").dispatch;
const call = (method, args = {}, data = null) => {
  const out = dispatch(method, JSON.stringify(args), data);
  if (!out?.toJs) return out;
  const r = out.toJs({ dict_converter: Object.fromEntries });
  out.destroy();
  return r;
};
const secs = (t) => ((performance.now() - t) / 1000).toFixed(1);
// A small cantilever checks the extra sparse solves, including ARPACK, on the browser runtime.
console.log(py.runPython(`
from time import perf_counter
import numpy as np
from fdmcore.fea import Material, build_model, solve, element_stress, buckling_load_factor, large_deflection
from fdmcore.voxel import VoxelGrid

def check_strength_geometry():
    model = build_model(VoxelGrid(np.ones((40, 4, 4), bool), np.zeros(3), 1.0))
    fixed = np.zeros(model.n_nodes, bool)
    fixed[model.node_index[0].ravel()] = True
    tip = model.node_index[-1].ravel()
    force = np.zeros((model.n_nodes, 3))
    scale = np.ones(len(model.elems))
    c = Material(1000, 1000, 0.3, 0.3).stiffness_print_frame()
    force[tip, 0] = -20 / len(tip)
    u, info = solve(model, c, scale, force, fixed, rtol=1e-7)
    assert info == 0
    t = perf_counter()
    critical, _ = buckling_load_factor(model, c, scale, fixed, element_stress(model, c, scale, u))
    buckling_s = perf_counter() - t
    assert abs(20 * critical / 32.89868133696 - 1) < 0.04
    force[tip, 0], force[tip, 2] = 0, -20 / len(tip)
    u, info = solve(model, c, scale, force, fixed, rtol=1e-7)
    assert info == 0
    t = perf_counter()
    curved, _ = large_deflection(model, c, scale, force, fixed, u)
    bending_s = perf_counter() - t
    assert abs(-curved[tip, 2].mean() / 16.4382350008 - 1) < 0.04
    assert curved[tip, 2].mean() / u[tip, 2].mean() < 0.85
    return f"ok strength geometry: buckling {20 * critical:.2f} N in {buckling_s:.2f} s, bend {-curved[tip, 2].mean():.2f} mm in {bending_s:.2f} s"

check_strength_geometry()
`));
for (const file of files) {
  const name = path.basename(file);
  let t = performance.now();
  const info = call("load", { name }, new Uint8Array(fs.readFileSync(file)));
  const load = secs(t);
  t = performance.now();
  const reg = call("regions", {});
  const faceRegions = new Uint32Array(
    reg.face_regions.buffer ?? reg.face_regions,
    reg.face_regions.byteOffset ?? 0,
    reg.face_regions.byteLength / 4,
  );
  if (faceRegions.length !== info.faces) throw new Error(`${name}: face_regions ${faceRegions.length} != ${info.faces}`);
  for (const key of ["feature_edges", "concave_edges"]) {
    const g = reg[key];
    const pts = new Float32Array(g.points.buffer ?? g.points, g.points.byteOffset ?? 0, g.points.byteLength / 4);
    const offs = new Uint32Array(g.offsets.buffer ?? g.offsets, g.offsets.byteOffset ?? 0, g.offsets.byteLength / 4);
    if (offs.length !== g.meta.length + 1 || offs[offs.length - 1] * 3 !== pts.length) {
      throw new Error(`${name}: bad ${key} packing`);
    }
  }
  const regionsSec = secs(t);
  t = performance.now();
  const { orientations } = call("orientations", { profile: {} });
  const orient = secs(t);
  t = performance.now();
  const counts = orientations.map((o) => call("check", { up: o.up, profile: {}, mode: "both" }).findings.length);
  const check = (secs(t) / orientations.length).toFixed(1);
  t = performance.now();
  const { edits } = call("design", { up: orientations[0].up, profile: { material: "abs" } });
  const design = secs(t);
  // Problems runs the check and then the design suggestions for the same setup; the second reuses the first's work.
  call("check", { up: orientations[0].up, profile: { material: "abs" } });
  t = performance.now();
  const again = call("design", { up: orientations[0].up, profile: { material: "abs" } }).edits.length;
  const designAfter = secs(t);
  if (again !== edits.length) throw new Error(`design after its check: ${again} edits, alone ${edits.length}`);
  t = performance.now();
  const lost = call("compare_nozzles", { up: orientations[0].up, profile: {} }).map((r) => r.lost_mm3);
  const nozzles = secs(t);
  t = performance.now();
  const tri = new Float32Array(info.triangles.buffer ?? info.triangles, info.triangles.byteOffset ?? 0, 9);
  const c = [0, 1, 2].map((i) => (tri[i] + tri[i + 3] + tri[i + 6]) / 3); // a spot on the surface
  let gap;
  try { gap = call("volume_at", { up: orientations[0].up, kind: "void", point: c, profile: {} }).notes.length; } catch (e) { gap = String(e.message).trim().split(String.fromCharCode(10)).at(-1); }
  const boxes = secs(t);
  // The optimizer (T-522): Quality runs no strength solve; the hook also gets a loaded Fast run on a coarse grid.
  t = performance.now();
  const q = call("optimize", { goal: "quality", depth: "fast", profile: {} });
  if (!q.options.length) throw new Error(`${name}: optimize (quality) gave no options`);
  let opt = `${q.options.length} quality options`;
  if (name === "hook.stl") {
    const back = reg.regions.reduce((a, r) => (r.normal[1] < a.normal[1] ? r : a)).id;
    const top = reg.regions.filter((r) => r.normal[2] > 0.99).reduce((a, r) => (r.area_mm2 > a.area_mm2 ? r : a)).id;
    call("set_expert", { values: { "analysis.strength_voxels": 2500 } });
    const b = call("optimize", { goal: "balanced", depth: "fast", profile: {},
      loads: [{ region: back, kind: "fixed" }, { region: top, kind: "force", kg: 5, direction: "down" }] });
    call("set_expert", { values: {} });
    if (!b.options.length) throw new Error(`${name}: optimize (balanced) gave no options`);
    opt += `, balanced ×${b.options[0].safety} (target ×${b.target})`;
  }
  const optSec = secs(t);
  // The Tools mode's hand tools (T-662 …) on the hook: their shapely work runs on Pyodide's older GEOS.
  if (name === "hook.stl") {
    t = performance.now();
    const up = [0, 0, 1];
    const hand = [
      ["hand_edge", { point: [0, 2.3, 10.8], up, size: 2, shape: "round" }],
      ["hand_gaps", { points: [[0, 15, 10.5]], up, normals: [[0, 0, 1]] }],
      ["hand_gaps", { points: [[0, 15, 10.5]], up, normals: [[0, 0, 1]], size: 0.2 }],
      ["hand_gaps", { points: [[-5, 10, 10.5], [5, 25, 10.5]], up, normals: [[0, 0, 1], [0, 0, 1]], row: true, size: 0.2, shape: "slots" }],
      ["hand_text", { point: [0, -2, 30], up, text: "AB 8", mode: "engrave", height: 8 }],
      ["hand_ledge", { point: [0, 15, 5.5], up, angle: 45 }],
      ["hand_hole", { point: [0, 20, 10.5], up, size: "M3", kind: "nut" }],
      ["hand_hole", { point: [0, -2, 30], up, size: "M5", kind: "bolt" }],
      ["hand_gussets", { point: [0, 2.3, 10.8], up, count: 2 }],
      ["hand_ears", { point: [0, 0, 0], up, every: true }],
      ["hand_magnet", { point: [0, 20, 10.5], up, diameter: 6, height: 2, kind: "open" }],
      ["hand_magnet", { point: [0, 20, 10.5], up, diameter: 6, height: 2, kind: "closed" }],
      ["hand_magnet", { point: [0, 20, 10.5], up, diameter: 6, height: 2, kind: "slot" }],
      ["hand_clip", { point: [0, -2, 3], up, kind: "clip", length: 12, thickness: 1.5, width: 6, profile: { material: "petg" } }],
      ["hand_clip", { point: [0, -2, 20], up, kind: "catch", width: 6, profile: { material: "petg" } }],
      ["hand_hinge", { point: [0, 0, 50], up, gap: 1.5, profile: { material: "petg" } }],
    ];
    const made = hand.map(([m, a]) => call(m, a).title);
    console.log(`ok ${name}: hand tools ${made.join(" / ")} in ${secs(t)} s`);
    const syms = call("diagnose", {});
    const diag = call("diagnose", { symptom: "layer_split", up, profile: { material: "abs", printer: "bambu_a1" }, answers: { how_split: "on_printer" } });
    if (syms.symptoms.length < 18 || !diag.ranked_causes.length || !diag.ai_brief) {
      throw new Error(`${name}: unexpected diagnose result (${syms.symptoms.length}, ${diag.ranked_causes.length})`);
    }
    console.log(`ok ${name}: diagnose ${syms.symptoms.length} symptoms, top=${diag.ranked_causes[0].id}`);
    const badGc = "; generated by OrcaSlicer 2.2.0\nM83\nM140 S55\nM104 S215\nM106 S255\n; FEATURE: Outer wall\nG0 X0 Y0 Z0.2 F6000\nG1 X20 Y0 E1.0 F4200\nG1 X20 Y20 E1.0 F4200\nG0 X0 Y0 Z0.4 F6000\nG1 X20 Y0 E1.0 F3000\n; sparse_infill_pattern = grid\n";
    const audited = call("audit_gcode", { profile: { printer: "bambu_p1s", material: "pla" } }, new TextEncoder().encode(badGc));
    const flagIds = audited.flags.map((f) => f.id);
    if (!flagIds.includes("fan_on_first_layers") || !flagIds.includes("crossing_infill_pattern")) {
      throw new Error(`${name}: unexpected audit_gcode flags: ${flagIds.join(",")}`);
    }
    console.log(`ok ${name}: audit_gcode ${audited.slicer}, flags=${flagIds.join(",")}`);
    const spot = call("inspect_spot", { up, z_mm: 0.4, profile: { printer: "bambu_p1s", material: "pla" } });
    if (!spot.layer_index || !spot.signals.some((s) => s.id === "on_bed")) {
      throw new Error(`${name}: unexpected inspect_spot result: ${JSON.stringify(spot.signals)}`);
    }
    console.log(`ok ${name}: inspect_spot layer ${spot.layer_index}/${spot.layer_total} signals=${spot.signals.map((s) => s.id).join(",")}`);
  }
  // Placed split (T-675): axis-aligned and turned 45° cuts with pins and dovetail on Pyodide's older GEOS.
  if (name === "dumbbell.stl") {
    t = performance.now();
    const s0 = call("split", { profile: {}, joint: "pins", purpose: "placed", plane: { axis: 0, at: 0, angle: 0 } });
    const s45 = call("split", { profile: {}, joint: "pins", purpose: "placed", plane: { axis: 0, at: 0, angle: 45 } });
    const dt45 = call("split", { profile: {}, joint: "dovetail", purpose: "placed", plane: { axis: 1, angle: 45 } });
    if (s0.pin.count !== 2 || s45.pin.count !== 2 || dt45.joint !== "dovetail") {
      throw new Error(`${name}: unexpected placed split result (${s0.pin.count}, ${s45.pin.count}, ${dt45.joint})`);
    }
    console.log(`ok ${name}: placed split 0° (${s0.pin.count} pins) / 45° (${s45.pin.count} pins) / 45° ${dt45.joint} in ${secs(t)} s`);
  }
  console.log(`ok ${name}: ${opt} in ${optSec} s`);
  console.log(`ok ${name}: ${info.faces} faces, ${reg.regions.length} regions (${reg.feature_edges.meta.length} feat/${reg.concave_edges.meta.length} conc edges), ` +
    `${orientations.length} orientations, findings ${counts.join("/")}, ${edits.length} edits, ` +
    `lost detail ${lost.join("/")} mm³, gap notes ${gap} | load ${load} s, regions ${regionsSec} s, orient ${orient} s, check ${check} s each, design ${design} s (after its check ${designAfter} s), nozzles ${nozzles} s, box ${boxes} s`);
}
// Counterbore bridge (T-671): none of the STL samples has a counterbore, so check both kinds on a small revolved one.
{
  const t = performance.now();
  const stl = py.runPython(`
import numpy as np
from fdmcore.mesh import Mesh, to_binary_stl
prof = [(1.7, 10.0), (10.0, 10.0), (10.0, 0.0), (3.25, 0.0), (3.25, 3.4), (1.7, 3.4)]
ang = np.linspace(0, 2 * np.pi, 33)
tris = []
for (r0, z0), (r1, z1) in zip(prof, prof[1:] + prof[:1]):
    for a0, a1 in zip(ang[:-1], ang[1:]):
        p00, p01 = [r0 * np.cos(a0), r0 * np.sin(a0), z0], [r0 * np.cos(a1), r0 * np.sin(a1), z0]
        p10, p11 = [r1 * np.cos(a0), r1 * np.sin(a0), z1], [r1 * np.cos(a1), r1 * np.sin(a1), z1]
        tris += [[p00, p10, p11], [p00, p11, p01]]
to_binary_stl(Mesh(np.array(tris)))
`).toJs();
  call("load", { name: "counterbore.stl" }, stl);
  const made = ["steps", "cover"].map((kind) => call("hand_bridge", { point: [3.25, 0, 1.7], up: [0, 0, 1], kind }).title);
  console.log(`ok counterbore.stl: hand_bridge ${made.join(" / ")} in ${secs(t)} s`);
}
