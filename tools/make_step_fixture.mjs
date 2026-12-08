// Writes the STEP parts the browser test loads: tools/fixtures/l_bracket.step (an L-bracket with a sideways Ø8 and
// an upright Ø6 hole), counterbore_block.step (a block with two M3 counterbores opening at the bottom) and
// solid_block.step (a 40 × 30 × 20 mm solid block for hollowing, T-677). Dev-only:
//   npm install --no-save --prefix tools replicad-opencascadejs@1.1.0
import Module from "replicad-opencascadejs";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const oc = await Module();
const range = () => new oc.Message_ProgressRange();
const box = (x, y, z, dx, dy, dz) => new oc.BRepPrimAPI_MakeBox(new oc.gp_Pnt(x, y, z), dx, dy, dz).Shape();
const cylinder = (p, dir, r, h) => new oc.BRepPrimAPI_MakeCylinder(new oc.gp_Ax2(new oc.gp_Pnt(...p), new oc.gp_Dir(...dir)), r, h).Shape();
let part = new oc.BRepAlgoAPI_Fuse(box(-30, -15, 0, 60, 30, 5), box(-30, -15, 0, 5, 30, 40), range()).Shape();
part = new oc.BRepAlgoAPI_Cut(part, cylinder([-40, 0, 28], [1, 0, 0], 4, 30), range()).Shape();
part = new oc.BRepAlgoAPI_Cut(part, cylinder([10, 0, -5], [0, 0, 1], 3, 20), range()).Shape();

/** Write ``shape`` (its same-surface faces merged) to tools/fixtures/<name>. */
function save(shape, name) {
  const unify = new oc.ShapeUpgrade_UnifySameDomain(shape, true, true, false);
  unify.Build();
  const writer = new oc.STEPControl_Writer();
  writer.Transfer(unify.Shape(), oc.STEPControl_StepModelType.STEPControl_AsIs, true, range());
  writer.Write("/out.step");
  const out = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures", name);
  fs.writeFileSync(out, oc.FS.readFile("/out.step"));
  console.log(`wrote ${out}`);
}

save(part, "l_bracket.step");

// Counterbores for M3 socket heads (Ø6.5 × 3.4 mm) with Ø3.4 holes through, printed head-down (T-671).
let block = box(-20, -10, 0, 40, 20, 10);
for (const x of [-10, 10]) {
  block = new oc.BRepAlgoAPI_Cut(block, cylinder([x, 0, -1], [0, 0, 1], 3.25, 4.4), range()).Shape();
  block = new oc.BRepAlgoAPI_Cut(block, cylinder([x, 0, -1], [0, 0, 1], 1.7, 12), range()).Shape();
}
save(block, "counterbore_block.step");

// 40 × 30 × 20 mm solid block for shelling / hollowing tests (T-677).
save(box(-20, -15, 0, 40, 30, 20), "solid_block.step");

// Ø24 × 14 mm rotary knob with Ø6 × 10 mm shaft bore for diamond knurling / flutes tests (T-716).
let knob = cylinder([0, 0, 0], [0, 0, 1], 12, 14);
knob = new oc.BRepAlgoAPI_Cut(knob, cylinder([0, 0, -1], [0, 0, 1], 3, 11), range()).Shape();
save(knob, "knob.step");
