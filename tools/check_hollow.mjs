// Verifies OpenCascade hollowing (web/brep.js hollowSolid / applyEdits, T-677) on tools/fixtures/solid_block.step
// (40 × 30 × 20 mm): analytic open & closed shell volumes, even wall thickness across every inner face, STEP
// write/read round-trip, tessellated mesh volume, and refusal when the walls are thicker than the part.
// Dev-only:
//   npm install --no-save --prefix tools replicad-opencascadejs@1.1.0
//   node tools/check_hollow.mjs
import Module from "replicad-opencascadejs";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, "..");
// web/ has no package.json, so Node would read brep.js as CommonJS: load a copy as a module.
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "brep-hollow-"));
const copy = path.join(tmp, "brep.mjs");
fs.copyFileSync(path.join(root, "web", "brep.js"), copy);
const B = await import(pathToFileURL(copy).href);
const oc = await Module();

const progress = () => new oc.Message_ProgressRange();
const readStep = (bytes) => {
  oc.FS.writeFile("/in.step", bytes);
  const reader = new oc.STEPControl_Reader();
  assert.equal(reader.ReadFile("/in.step"), oc.IFSelect_ReturnStatus.IFSelect_RetDone);
  reader.TransferRoots(progress());
  const all = B.solids(oc, reader.OneShape());
  oc.FS.unlink("/in.step");
  assert.equal(all.length, 1);
  return all[0];
};
const writeStep = (shape) => {
  const writer = new oc.STEPControl_Writer();
  writer.Transfer(shape, oc.STEPControl_StepModelType.STEPControl_AsIs, true, progress());
  assert.equal(writer.Write("/out.step"), oc.IFSelect_ReturnStatus.IFSelect_RetDone);
  const bytes = oc.FS.readFile("/out.step");
  oc.FS.unlink("/out.step");
  return bytes;
};
const meshVolume = (soup) => {
  let v = 0;
  for (let i = 0; i < soup.length; i += 9) {
    v += soup[i] * (soup[i + 4] * soup[i + 8] - soup[i + 5] * soup[i + 7])
      - soup[i + 1] * (soup[i + 3] * soup[i + 8] - soup[i + 5] * soup[i + 6])
      + soup[i + 2] * (soup[i + 3] * soup[i + 7] - soup[i + 4] * soup[i + 6]);
  }
  return v / 6;
};
const approx = (got, want, tol = 1e-2, msg = "") => {
  assert.ok(Math.abs(got - want) <= tol, `${msg}: got ${got}, want ${want} (±${tol})`);
};

const blockBytes = new Uint8Array(fs.readFileSync(path.join(here, "fixtures", "solid_block.step")));
const solid = readStep(blockBytes);
const outerVol = 40 * 30 * 20;
approx(B.volume(oc, solid), outerVol, 1e-2, "initial solid volume");

// 1. Open top face (z = 20), 2.0 mm walls: volume = 40×30×20 − 36×26×18 = 7152 mm³.
const openEdit = {
  id: "hand-hollow-open-2.0",
  title: "Hollow out (2 mm walls, open face)",
  op: "cut",
  mesh: new Float32Array(0),
  pieces: [],
  intent: { op: "hollow", params: { wall_mm: 2.0, open: true }, refs: { point: [0, 0, 20] } },
};
const openRes = B.applyEdits(oc, solid, [openEdit]);
assert.deepEqual(openRes.notes.map((n) => n.how), ["exact"]);
const wantOpen2 = outerVol - (40 - 4) * (30 - 4) * (20 - 2);
approx(B.volume(oc, openRes.shape), wantOpen2, 1e-2, "open 2 mm B-rep volume");
const openTess = B.tessellate(oc, openRes.shape);
approx(meshVolume(openTess.soup), wantOpen2, 1e-1, "open 2 mm mesh volume");

// Check every wall is even (exact 2.0 mm offset from outer faces x = ±20, y = ±15, z = 0).
const sigs = B.faces(oc, openRes.shape).map((f) => B.faceSignature(oc, f));
const innerFaces = [
  { name: "bottom z=2", match: (s) => Math.abs(s.centre[2] - 2) < 1e-3 && Math.abs(s.area - 36 * 26) < 1e-1 },
  { name: "inner x=-18", match: (s) => Math.abs(s.centre[0] + 18) < 1e-3 && Math.abs(s.area - 26 * 18) < 1e-1 },
  { name: "inner x=+18", match: (s) => Math.abs(s.centre[0] - 18) < 1e-3 && Math.abs(s.area - 26 * 18) < 1e-1 },
  { name: "inner y=-13", match: (s) => Math.abs(s.centre[1] + 13) < 1e-3 && Math.abs(s.area - 36 * 18) < 1e-1 },
  { name: "inner y=+13", match: (s) => Math.abs(s.centre[1] - 13) < 1e-3 && Math.abs(s.area - 36 * 18) < 1e-1 },
];
for (const { name, match } of innerFaces) {
  assert.ok(sigs.some(match), `missing even inner wall ${name}`);
}

// Cavity mesh for preview equals outer − inner = 16848 mm³.
const cav = B.hollowCavity(oc, solid, openRes.shape);
approx(B.volume(oc, cav), outerVol - wantOpen2, 1e-2, "open 2 mm cavity volume");

// Round-trip through STEP write + read keeps exact volume.
const stepOut = writeStep(openRes.shape);
assert.ok(Buffer.from(stepOut.slice(0, 12)).toString("ascii").startsWith("ISO-10303-21"));
approx(B.volume(oc, readStep(stepOut)), wantOpen2, 1e-2, "STEP round-trip volume");

// 2. Open top face with 2.5 mm walls: 40×30×20 − 35×25×17.5 = 8687.5 mm³.
const open25 = B.hollowSolid(oc, solid, { wall: 2.5, open: true, point: [0, 0, 20] });
approx(B.volume(oc, open25), outerVol - 35 * 25 * 17.5, 1e-2, "open 2.5 mm volume");

// 3. Keep closed with 1.5 mm walls: 40×30×20 − 37×27×17 = 7017 mm³.
const closedEdit = {
  id: "hand-hollow-closed-1.5",
  title: "Hollow out (1.5 mm walls, closed)",
  op: "cut",
  mesh: new Float32Array(0),
  pieces: [],
  intent: { op: "hollow", params: { wall_mm: 1.5, open: false }, refs: {} },
};
const closedRes = B.applyEdits(oc, solid, [closedEdit]);
assert.deepEqual(closedRes.notes.map((n) => n.how), ["exact"]);
const wantClosed = outerVol - 37 * 27 * 17;
approx(B.volume(oc, closedRes.shape), wantClosed, 1e-2, "closed 1.5 mm B-rep volume");
approx(meshVolume(B.tessellate(oc, closedRes.shape).soup), wantClosed, 1e-1, "closed 1.5 mm mesh volume");

// 4. Thin plate (3 mm tall) cannot be hollowed closed with 2.0 mm walls -> plain error.
const thin = new oc.BRepPrimAPI_MakeBox(new oc.gp_Pnt(-20, -15, 0), 40, 30, 3).Shape();
assert.throws(() => B.hollowSolid(oc, thin, { wall: 2.0, open: false }), /too thin or complex/);

fs.rmSync(tmp, { recursive: true, force: true });
console.log(`ok solid_block.step: open 2 mm (${wantOpen2} mm³, 5 even inner walls, STEP round-trip) / open 2.5 mm (8687.5 mm³) / closed 1.5 mm (${wantClosed} mm³) / thin refusal`);
