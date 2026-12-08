// Applies design edits to a STEP part with OpenCascade the way the write-back worker does (web/brep.js applyEdits,
// T-529, T-687), once with their exact intents and once forced onto the faceted mesh path, and reports per edit how it
// was made, the face count, the volume change and whether the solid is valid. core/tests/test_brep_edits.py makes the
// edits with the engine and runs this with arguments. Called with no arguments, runs the T-687 designed-supports check
// (separate support bodies under a 1-layer Z gap surviving BRepAlgoAPI_Fuse, ShapeUpgrade_UnifySameDomain, tessellate,
// STEP write-back and re-import via OpenCascade and occt-import-js).
// Dev-only (same packages as check_step_faces.mjs):
//   node tools/check_brep_edits.mjs [PART.step EDITS.json]
// EDITS.json: [{id, title, op, mesh: [floats], pieces, piece_ops?, intent?}].
import Module from "replicad-opencascadejs";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { performance } from "node:perf_hooks";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "brep-"));
const copy = path.join(tmpDir, "brep.mjs");
fs.copyFileSync(path.join(here, "..", "web", "brep.js"), copy); // web/ has no package.json: load it as a module
const B = await import(pathToFileURL(copy).href);

const oc = await Module();
const progress = () => new oc.Message_ProgressRange();

function readStep(bytes) {
  oc.FS.writeFile("/in.step", bytes);
  try {
    const reader = new oc.STEPControl_Reader();
    if (reader.ReadFile("/in.step") !== oc.IFSelect_ReturnStatus.IFSelect_RetDone) throw new Error("STEPControl_Reader.ReadFile failed");
    reader.TransferRoots(progress());
    return reader.OneShape();
  } finally {
    try { oc.FS.unlink("/in.step"); } catch {}
  }
}

function writeStep(shape) {
  const writer = new oc.STEPControl_Writer();
  writer.Transfer(shape, oc.STEPControl_StepModelType.STEPControl_AsIs, true, progress());
  if (writer.Write("/out.step") !== oc.IFSelect_ReturnStatus.IFSelect_RetDone) throw new Error("STEPControl_Writer.Write failed");
  const out = new Uint8Array(oc.FS.readFile("/out.step"));
  try { oc.FS.unlink("/out.step"); } catch {}
  return out;
}

function meshVolume(t) {
  let v = 0;
  for (let i = 0; i < t.length; i += 9) {
    v += t[i] * (t[i + 4] * t[i + 8] - t[i + 5] * t[i + 7])
       - t[i + 1] * (t[i + 3] * t[i + 8] - t[i + 5] * t[i + 6])
       + t[i + 2] * (t[i + 3] * t[i + 7] - t[i + 4] * t[i + 6]);
  }
  return v / 6;
}

const [stepFile, editsFile] = process.argv.slice(2);

if (stepFile && editsFile) {
  const edits = JSON.parse(fs.readFileSync(editsFile, "utf8")).map((e) => ({ ...e, mesh: Float32Array.from(e.mesh) }));
  const solid = B.solids(oc, readStep(new Uint8Array(fs.readFileSync(stepFile))))[0];
  const before = { faces: B.faces(oc, solid).length, volume: B.volume(oc, solid), surfaces: B.surfaces(oc, solid) };

  function run(list, exact) {
    const t = performance.now();
    const { shape, notes } = B.applyEdits(oc, solid, list, { exact });
    const valid = B.isValid(oc, shape); // before meshing: BRepCheck can trip over the triangles it adds
    const mesh = B.tessellate(oc, shape);
    return {
      notes, ms: Math.round(performance.now() - t), valid,
      solids: B.solids(oc, shape).length,
      faces: B.faces(oc, shape).length, surfaces: B.surfaces(oc, shape),
      dV: B.volume(oc, shape) - before.volume, triangles: mesh.faceIds.length,
      meshFaces: new Set(mesh.faceIds).size,
    };
  }

  const out = { before, edits: {} };
  for (const e of edits) out.edits[e.id] = { exact: run([e], true), mesh: run([e], false) };
  out.all = run(edits, true);
  // The written file reads back as valid solid(s) with the same faces.
  const { shape } = B.applyEdits(oc, solid, edits);
  const stepOut = writeStep(shape);
  const reread = B.solids(oc, readStep(stepOut));
  out.written = {
    solids: reread.length,
    faces: reread.reduce((n, s) => n + B.faces(oc, s).length, 0),
    valid: reread.length > 0 && reread.every((s) => B.isValid(oc, s)),
  };
  fs.rmSync(tmpDir, { recursive: true, force: true });
  console.log(JSON.stringify(out));
} else {
  // Standalone T-687 check: separate and connected designed supports survive fuse, unify, tessellate, STEP write and re-import.
  const occtimport = createRequire(import.meta.url)("occt-import-js");
  const importer = await occtimport();
  const assert = (cond, msg) => { if (!cond) throw new Error(`FAIL: ${msg}`); };
  const importBodies = (bytes) => {
    const r = importer.ReadStepFile(bytes, {
      linearUnit: "millimeter", linearDeflectionType: "bounding_box_ratio",
      linearDeflection: 0.0005, angularDeflection: 0.3,
    });
    assert(r.success, "occt-import-js ReadStepFile failed");
    return r.meshes.map((m) => {
      const pos = m.attributes.position.array, idx = m.index.array;
      const soup = new Float32Array(idx.length * 3);
      for (let k = 0; k < idx.length; k++) soup.set([pos[idx[k] * 3], pos[idx[k] * 3 + 1], pos[idx[k] * 3 + 2]], k * 3);
      return { soup, volume: Math.abs(meshVolume(soup)) };
    }).filter((b) => b.soup.length > 0);
  };
  const rect = (x0, y0, x1, y1, z) => [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]];
  const baseSolid = B.solids(oc, readStep(new Uint8Array(fs.readFileSync(path.join(here, "fixtures", "l_bracket.step")))))[0];
  const origVol = B.volume(oc, baseSolid);
  assert(B.isValid(oc, baseSolid), "base l_bracket solid must be valid");

  const results = {};

  // 1. Disjoint support comb (separate body under a 0.20 mm Z gap)
  {
    const wall1 = { kind: "prism", outline: rect(-18, -8, -17, 8, 5.2), holes: [], extrude: [0, 0, 14.6], add: true };
    const wall2 = { kind: "prism", outline: rect(-10, -8, -9, 8, 5.2), holes: [], extrude: [0, 0, 14.6], add: true };
    const pad = { kind: "prism", outline: rect(-18, -8, -9, 8, 5.2), holes: [], extrude: [0, 0, 0.4], add: true };
    const expectedAdded = 9 * 16 * 0.4 + 2 * (1 * 16 * 14.2);
    const edit = {
      id: "ds-walls-1", title: "Breakaway support walls", op: "add", role: "designed_support",
      mesh: new Float32Array(0), pieces: [],
      intent: { op: "rib", params: { z_gap_mm: 0.2 }, shapes: [pad, wall1, wall2], refs: {} },
    };
    const { shape, notes } = B.applyEdits(oc, baseSolid, [edit]);
    assert(notes.length === 1 && notes[0].how === "exact", `disjoint walls note should be exact: ${JSON.stringify(notes)}`);
    assert(B.isValid(oc, shape), "disjoint walls shape must be valid");
    const afterSolids = B.solids(oc, shape);
    assert(afterSolids.length === 2, `disjoint walls should yield 2 solids, got ${afterSolids.length}`);
    const afterVol = B.volume(oc, shape);
    assert(Math.abs(afterVol - (origVol + expectedAdded)) < 0.2, `disjoint walls volume mismatch: ${afterVol}`);
    const tess = B.tessellate(oc, shape);
    assert(Math.abs(Math.abs(meshVolume(tess.soup)) - afterVol) < 2.0, "tessellated volume mismatch");

    const stepOut = writeStep(shape);
    const rereadOc = readStep(stepOut);
    const ocSolids = B.solids(oc, rereadOc);
    assert(ocSolids.length === 2 && B.isValid(oc, rereadOc), "re-imported OC shape should have 2 valid solids");
    const ocVols = ocSolids.map((s) => B.volume(oc, s)).sort((a, b) => b - a);
    assert(Math.abs(ocVols[0] - origVol) < 0.2 && Math.abs(ocVols[1] - expectedAdded) < 0.2, `re-imported OC volumes: ${ocVols}`);
    const impBodies = importBodies(stepOut);
    assert(impBodies.length === 2, `occt-import-js should read 2 bodies, got ${impBodies.length}`);
    const impVols = impBodies.map((b) => b.volume).sort((a, b) => b - a);
    assert(Math.abs(impVols[0] - origVol) < 5.0 && Math.abs(impVols[1] - expectedAdded) < 2.0, `importer volumes: ${impVols}`);
    results.disjoint_walls = { ok: true, solids: ocSolids.length, impBodies: impBodies.length, addedVol: Number((afterVol - origVol).toFixed(2)) };
  }

  // 2. Disjoint stacked-ring support pillar + follow-up cut edit on the compound
  {
    const foot = { kind: "ring", center: [5, 0, 0], axis: [0, 0, 1], inner: 0, outer: 3.0, from: 5.2, to: 5.6, add: true };
    const shaft = { kind: "ring", center: [5, 0, 0], axis: [0, 0, 1], inner: 0, outer: 1.75, from: 5.55, to: 18.8, add: true };
    const tip = { kind: "ring", center: [5, 0, 0], axis: [0, 0, 1], inner: 0, outer: 0.6, from: 18.75, to: 19.8, add: true };
    const pillarVol = Math.PI * (3.0 ** 2 * 0.4 + 1.75 ** 2 * 13.2 + 0.6 ** 2 * 1.0);
    const pillarEdit = {
      id: "ds-pillar-1", title: "Support pillar", op: "add", role: "designed_support", batch: 1,
      mesh: new Float32Array(0), pieces: [],
      intent: { op: "rib", params: { z_gap_mm: 0.2 }, shapes: [foot, shaft, tip], refs: {} },
    };
    const cutHole = {
      id: "cut-after-ds", title: "Follow-up hole", op: "cut", batch: 2,
      mesh: new Float32Array(0), pieces: [],
      intent: { op: "hole_resize", params: {}, shapes: [{ kind: "ring", center: [20, 0, 0], axis: [0, 0, 1], inner: 0, outer: 2.0, from: -1, to: 6, add: false }], refs: {} },
    };
    const cutVol = Math.PI * 2.0 ** 2 * 5.0;
    const { shape, notes } = B.applyEdits(oc, baseSolid, [pillarEdit, cutHole]);
    assert(notes.every((n) => n.how === "exact"), `pillar + cut notes: ${JSON.stringify(notes)}`);
    assert(B.isValid(oc, shape) && B.solids(oc, shape).length === 2, "pillar + cut should be 2 valid solids");
    const afterVol = B.volume(oc, shape);
    assert(Math.abs(afterVol - (origVol + pillarVol - cutVol)) < 0.3, `pillar + cut volume mismatch: ${afterVol}`);
    const impBodies = importBodies(writeStep(shape));
    assert(impBodies.length === 2, `pillar + cut re-import bodies: ${impBodies.length}`);
    results.disjoint_pillar_and_followup = { ok: true, solids: 2, impBodies: impBodies.length, netDelta: Number((afterVol - origVol).toFixed(2)) };
  }

  // 3. Connected breakaway side brace (fin + breakaway tines overlapping into upright wall)
  {
    const fin = { kind: "prism", outline: [[-24.8, -0.8, 5], [-12.8, -0.8, 5], [-24.8, -0.8, 35]], holes: [], extrude: [0, 1.6, 0], add: true };
    const tine1 = { kind: "prism", outline: rect(-25.2, -0.225, -24.6, 0.225, 15.0), holes: [], extrude: [0, 0, 0.4], add: true };
    const tine2 = { kind: "prism", outline: rect(-25.2, -0.225, -24.6, 0.225, 25.0), holes: [], extrude: [0, 0, 0.4], add: true };
    const braceEdit = {
      id: "ds-brace-1", title: "Breakaway side brace", op: "add", role: "designed_support",
      mesh: new Float32Array(0), pieces: [],
      intent: { op: "rib", params: { xy_gap_mm: 0.2 }, shapes: [fin, tine1, tine2], refs: {} },
    };
    const { shape, notes } = B.applyEdits(oc, baseSolid, [braceEdit]);
    assert(notes.length === 1 && notes[0].how === "exact", `connected brace notes: ${JSON.stringify(notes)}`);
    assert(B.isValid(oc, shape) && B.solids(oc, shape).length === 1, "connected brace should stay 1 valid solid");
    const expectedAdded = 0.5 * 12 * 30 * 1.6 + 2 * (0.2 * 0.45 * 0.4);
    const afterVol = B.volume(oc, shape);
    assert(Math.abs(afterVol - (origVol + expectedAdded)) < 0.3, `connected brace volume mismatch: ${afterVol}`);
    const impBodies = importBodies(writeStep(shape));
    assert(impBodies.length === 1, `connected brace re-import bodies: ${impBodies.length}`);
    results.connected_brace = { ok: true, solids: 1, impBodies: impBodies.length, addedVol: Number((afterVol - origVol).toFixed(2)) };
  }

  // 4. Exact 45°-flank helical thread (T-715: external stud + internal threaded bore on solid_block.step)
  {
    const blockSolid = B.solids(oc, readStep(new Uint8Array(fs.readFileSync(path.join(here, "fixtures", "solid_block.step")))))[0];
    const blockVol = B.volume(oc, blockSolid);
    const studEdit = {
      id: "th-ext-1", title: "External thread", op: "add", mesh: new Float32Array(0), pieces: [],
      intent: {
        op: "thread", params: {}, refs: {},
        shapes: [
          { kind: "ring", center: [-8, 0, 20], axis: [0, 0, 1], inner: 0, outer: 4.24, from: -0.2, to: 9.4, add: true },
          { kind: "cone", center: [-8, 0, 20], axis: [0, 0, 1], r1: 4.24, r2: 3.64, from: 9.38, to: 10.0, add: true },
          { kind: "helix", center: [-8, 0, 20], axis: [0, 0, 1], r_in: 4.09, r_core: 4.24, r_crest: 4.925, pitch: 2.0, z_start: 1.0, z_end: 9.0, crest_flat: 0.36, base_half: 0.865, add: true },
        ],
      },
    };
    const holeEdit = {
      id: "th-int-1", title: "Internal thread", op: "cut", mesh: new Float32Array(0), pieces: [],
      intent: {
        op: "thread", params: {}, refs: {},
        shapes: [
          { kind: "ring", center: [8, 0, 20], axis: [0, 0, -1], inner: 0, outer: 4.39, from: -0.2, to: 10.0, add: false },
          { kind: "helix", center: [8, 0, 20], axis: [0, 0, -1], r_in: 4.24, r_core: 4.39, r_crest: 5.075, pitch: 2.0, z_start: 1.0, z_end: 9.0, crest_flat: 0.36, base_half: 0.865, add: false },
        ],
      },
    };
    const { shape, notes } = B.applyEdits(oc, blockSolid, [studEdit, holeEdit]);
    assert(notes.every((n) => n.how === "exact"), `helix thread notes: ${JSON.stringify(notes)}`);
    assert(B.isValid(oc, shape) && B.solids(oc, shape).length === 1, "helix thread shape must be 1 valid solid");
    const stepOut = writeStep(shape);
    const reread = B.solids(oc, readStep(stepOut));
    assert(reread.length === 1 && B.isValid(oc, reread[0]), "helix STEP re-import must be valid");
    results.helix_threads = { ok: true, solids: 1, netDelta: Number((B.volume(oc, shape) - blockVol).toFixed(2)) };
  }

  fs.rmSync(tmpDir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, results }));
}
