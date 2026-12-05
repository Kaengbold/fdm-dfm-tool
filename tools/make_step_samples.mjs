// Writes STEP versions of the sample parts (web/samples/*.step, T-664): the same shapes as tools/make_samples.py,
// built from exact CAD solids, so the Tools mode can be tried on STEP parts (named faces, changes written back as
// STEP). Dev-only:
//   npm install --no-save --no-package-lock --prefix tools replicad-opencascadejs@1.1.0
//   node tools/make_step_samples.mjs
import Module from "replicad-opencascadejs";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const oc = await Module();
const OUT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "web", "samples");
const range = () => new oc.Message_ProgressRange();

// trimesh's box and cylinder are centred on the origin; these take the centre, like make_samples.py's at().
const box = ([cx, cy, cz], [dx, dy, dz]) => new oc.BRepPrimAPI_MakeBox(new oc.gp_Pnt(cx - dx / 2, cy - dy / 2, cz - dz / 2), dx, dy, dz).Shape();
function cylinder([cx, cy, cz], axis, r, h) {
  const n = Math.hypot(...axis), a = axis.map((v) => v / n);
  const base = new oc.gp_Pnt(cx - (a[0] * h) / 2, cy - (a[1] * h) / 2, cz - (a[2] * h) / 2);
  return new oc.BRepPrimAPI_MakeCylinder(new oc.gp_Ax2(base, new oc.gp_Dir(...a)), r, h).Shape();
}
const fuse = (...shapes) => shapes.reduce((a, b) => new oc.BRepAlgoAPI_Fuse(a, b, range()).Shape());
const cut = (shape, ...tools) => tools.reduce((a, b) => new oc.BRepAlgoAPI_Cut(a, b, range()).Shape(), shape);

/** A flat outline (x, y points) pushed up ``h`` mm, like trimesh's extrude_polygon. */
function extrude(points, h) {
  const wire = new oc.BRepBuilderAPI_MakeWire();
  points.forEach(([x, y], i) => {
    const [u, v] = points[(i + 1) % points.length];
    wire.Add(new oc.BRepBuilderAPI_MakeEdge(new oc.gp_Pnt(x, y, 0), new oc.gp_Pnt(u, v, 0)).Edge());
  });
  const face = new oc.BRepBuilderAPI_MakeFace(wire.Wire(), true).Face();
  return new oc.BRepPrimAPI_MakePrism(face, new oc.gp_Vec(0, 0, h), false, true).Shape();
}

const SAMPLES = {
  l_bracket: () => cut(fuse(box([0, 0, 2.5], [60, 30, 5]), box([-27.5, 0, 20], [5, 30, 40])),
    cylinder([-27.5, 0, 28], [1, 0, 0], 4, 20), cylinder([10, 0, 0], [0, 0, 1], 3, 20)),
  hook: () => fuse(box([0, 0, 25], [20, 4, 50]), box([0, 17, 8], [20, 30, 5]), box([0, 30, 16], [20, 4, 12])),
  phone_stand: () => extrude([[0, 0], [90, 0], [90, 6], [30, 6], [60, 70], [54, 73], [22, 6], [14, 6], [14, 18], [8, 18], [8, 6], [0, 6]], 70),
  enclosure: () => {
    const shell = cut(box([0, 0, 20], [80, 60, 40]), box([0, 0, 22], [76, 56, 40]));
    const corners = [-1, 1].flatMap((sx) => [-1, 1].map((sy) => [sx * 32, sy * 22]));
    const part = fuse(shell, ...corners.map(([x, y]) => cylinder([x, y, 12], [0, 0, 1], 3.5, 20)));
    return cut(part, ...corners.map(([x, y]) => cylinder([x, y, 14], [0, 0, 1], 1.4, 20)),
      ...Array.from({ length: 6 }, (_, i) => box([-25 + 10 * i, -30, 25], [4, 10, 20])));
  },
  cable_clip: () => {
    const ring = cut(cylinder([0, 0, 5], [0, 0, 1], 8, 10), cylinder([0, 0, 5], [0, 0, 1], 5.5, 12), box([0, 7, 5], [6, 6, 12]));
    return fuse(ring, box([0, -10.75, 5], [8, 6.5, 10]), box([0, -7.95, 5], [3.2, 0.1, 10]));
  },
  hole_block: () => cut(box([0, 0, 15], [30, 30, 30]), ...[[1, 0, 0], [0, 1, 0], [0, 0, 1]].map((a) => cylinder([0, 0, 15], a, 6, 40))),
  dumbbell: () => fuse(box([0, 0, 7.5], [30, 30, 15]), box([0, 0, 18], [6, 6, 6]), box([0, 0, 28.5], [30, 30, 15])),
  mushroom: () => fuse(box([0, 0, 10], [10, 10, 20]), box([0, 0, 23], [40, 40, 6])),
};

for (const [name, make] of Object.entries(SAMPLES)) {
  const unify = new oc.ShapeUpgrade_UnifySameDomain(make(), true, true, false);
  unify.Build();
  const shape = unify.Shape();
  const props = new oc.GProp_GProps();
  oc.BRepGProp.VolumeProperties(shape, props, false, false, false);
  const writer = new oc.STEPControl_Writer();
  writer.Transfer(shape, oc.STEPControl_StepModelType.STEPControl_AsIs, true, range());
  writer.Write(`/${name}.step`);
  fs.writeFileSync(path.join(OUT, `${name}.step`), oc.FS.readFile(`/${name}.step`));
  console.log(`${name}.step: volume ${props.Mass().toFixed(0)} mm³`);
}
