// Quick print's design changes on the model (T-776): put a set of changes on the part, or take them all off again. The
// changes are always made on the part as the user loaded it, so any of them can be taken back alone, and trying another
// goal starts from the unchanged part (a teardrop only makes sense the way up it was made for). That part travels with
// the changed one (``quickBase`` in the part's source), so it is still there after a reload.
import { trianglesOf } from "./part.js";
import { carryOver } from "./fixes.js";

/** The user's own part back in the engine, the 3D view and the store. Nothing happens when nothing was changed. */
export async function restoreBase(store, services) {
  const base = services.getPart()?.quickBase;
  if (!base) return;
  const { source, state } = base;
  const info = await services.engine.call("load", { name: source.name, face_ids: source.faceIds, keep_together: true, ...source.load }, source.bytes);
  services.setPart(source);
  store.set(state, { undoable: false });
  services.stage.showPart(trianglesOf(info));
}

/**
 * Put ``edits`` (api.quick_design's, meshes as Float32Array) on the user's own part. ``hold``: face ids to find again on
 * the changed part. Returns {made: ids that went in, hold: those faces' ids now, regions: the changed part's faces or
 * null}. A change that would damage the model is left out (geometry.js checks each one).
 */
export async function putEdits(store, services, edits, hold = []) {
  await restoreBase(store, services);
  if (!edits.length) return { made: [], hold, regions: null };
  const { engine, stage } = services;
  const s = store.get();
  const source = services.getPart();
  const { applyEdits, stlBytes } = await import("../geometry.js");
  const { soup, refused } = await applyEdits(stage.partTriangles(), edits);
  const made = edits.filter((e) => !refused.some((r) => r.id === e.id));
  if (!made.length) return { made: [], hold, regions: null };
  const marks = hold.length || s.holds.length || s.loads.length;
  const before = marks ? await engine.call("regions") : null;
  const original = s.part.original ?? s.part.name;
  const name = `${original.replace(/\.(stl|3mf|step|stp)$/i, "")}_changed.stl`;
  const bytes = stlBytes(soup);
  const info = await engine.call("load", { name, keep_together: true }, bytes);
  const step = source.stepBytes ? { stepBytes: source.stepBytes, stepVolume: source.stepVolume, stepEdits: [...(source.stepEdits ?? []), ...made] } : {};
  services.setPart({ name, bytes, kind: "stl", ...step,
    quickBase: { source, state: { part: s.part, design: s.design, holds: s.holds, loads: s.loads } } });
  const patch = { part: { ...s.part, name, kind: "stl", original, size: info.size_mm, faces: info.faces, volume: info.volume_mm3 },
    design: [...s.design, ...made.map((e) => ({ id: `quick:${e.id}`, title: e.title, findingId: null }))] };
  let after = null;
  if (marks) {
    after = await engine.call("regions");
    Object.assign(patch, { holds: carryOver(s.holds, before, after).items, loads: carryOver(s.loads, before, after).items });
  }
  store.set(patch, { undoable: false });
  stage.showPart(trianglesOf(info));
  return { made: made.map((e) => e.id), hold: after ? carryOver(hold.map((region) => ({ region })), before, after).items.map((x) => x.region) : hold,
    regions: after?.regions ?? null };
}
