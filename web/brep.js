// B-rep helpers for design edits on STEP parts (T-527, research/cad_engine.md): the link between what the engine
// knows (a CAD face id per triangle from the STEP importer, web/step-worker.js) and OpenCascade's shapes, which the
// edit worker changes. Every function takes the OpenCascade module ``oc`` (replicad's build, as stepwrite-worker.js
// loads it), so the same code runs in the worker and under Node (tools/check_step_faces.mjs).
//
// Face ids: occt-import-js numbers the faces of each body in OpenCascade's own TopExp_Explorer order, from 0 per
// body; the bodies come in the file's order, one per solid. Checked by check_step_faces.mjs on every test STEP.

const FACE = (oc) => oc.TopAbs_ShapeEnum.TopAbs_FACE;
const EDGE = (oc) => oc.TopAbs_ShapeEnum.TopAbs_EDGE;
const SHAPE = (oc) => oc.TopAbs_ShapeEnum.TopAbs_SHAPE;

function collect(oc, shape, kind, cast) {
  const out = [];
  for (const ex = new oc.TopExp_Explorer(shape, kind, SHAPE(oc)); ex.More(); ex.Next()) out.push(cast(ex.Current()));
  return out;
}

/** The solids of a shape (a STEP file's bodies), in the file's order. */
export const solids = (oc, shape) => collect(oc, shape, oc.TopAbs_ShapeEnum.TopAbs_SOLID, (s) => oc.TopoDS.Solid(s));

/** The faces of a solid; index = the importer's face id for that body. */
export const faces = (oc, solid) => collect(oc, solid, FACE(oc), (s) => oc.TopoDS.Face(s));

/** A face's area (mm²) and centre, to tell faces apart. */
export function faceSignature(oc, face) {
  const p = new oc.GProp_GProps();
  oc.BRepGProp.SurfaceProperties(face, p, false, false);
  const c = p.CentreOfMass();
  const out = { area: p.Mass(), centre: [c.X(), c.Y(), c.Z()] };
  p.delete();
  return out;
}

/** The same per face id from triangles: ``soup`` (9 floats per triangle) and ``faceIds`` (one per triangle). */
export function meshSignatures(soup, faceIds) {
  const n = faceIds.reduce((m, f) => Math.max(m, f + 1), 0);
  const out = Array.from({ length: n }, () => ({ area: 0, centre: [0, 0, 0] }));
  for (let t = 0; t < faceIds.length; t++) {
    const o = t * 9;
    const u = [soup[o + 3] - soup[o], soup[o + 4] - soup[o + 1], soup[o + 5] - soup[o + 2]];
    const w = [soup[o + 6] - soup[o], soup[o + 7] - soup[o + 1], soup[o + 8] - soup[o + 2]];
    const a = Math.hypot(u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]) / 2;
    const f = out[faceIds[t]];
    f.area += a;
    for (let i = 0; i < 3; i++) f.centre[i] += (a * (soup[o + i] + soup[o + 3 + i] + soup[o + 6 + i])) / 3;
  }
  for (const f of out) if (f.area > 0) f.centre = f.centre.map((v) => v / f.area);
  return out;
}

/**
 * Do the importer's face ids name the same faces as OpenCascade's order on ``solid``? Each face is compared by area
 * and centre. The triangles only approximate curved faces, so a face passes when it is close (``areaTol`` relative;
 * the centre within ``mm`` or ``share`` of the face's size) and no other face of the solid fits it better. Returns
 * {ok, faces, worst: {id, area, mm}, misfit}; an edit worker falls back to the mesh edit when it isn't ok.
 */
export function checkFaceOrder(oc, solid, soup, faceIds, { areaTol = 0.05, mm = 0.25, share = 0.02 } = {}) {
  const ref = faces(oc, solid).map((f) => faceSignature(oc, f));
  const got = meshSignatures(soup, faceIds);
  const worst = { id: -1, area: 0, mm: 0 }; // the largest misfits (relative area, centre distance) and the worst face
  const fit = (g, r) => [Math.abs(g.area - r.area) / Math.max(r.area, 1e-9), Math.hypot(...g.centre.map((v, i) => v - r.centre[i]))];
  let ok = ref.length === got.length, score = 0, misfit = null;
  got.forEach((g, id) => {
    if (!ref[id]) { ok = false; return; }
    const [area, dist] = fit(g, ref[id]);
    worst.area = Math.max(worst.area, area);
    worst.mm = Math.max(worst.mm, dist);
    const s = Math.max(area / areaTol, dist / Math.max(mm, share * Math.sqrt(ref[id].area)));
    if (s > score) { score = s; worst.id = id; }
    const mine = area + dist / Math.sqrt(ref[id].area);
    const other = ref.findIndex((r, j) => j !== id && (([a, d]) => a + d / Math.sqrt(r.area))(fit(g, r)) < mine * 0.5);
    if (other >= 0 && misfit === null) misfit = { id, fits: other };
  });
  return { ok: ok && score <= 1 && misfit === null, faces: ref.length, worst, misfit };
}

/** The B-rep edges two faces share (an inside corner between faces ``a`` and ``b`` of ``solid``); [] if they don't
 * touch. A curved corner can be split into several edges. */
export function sharedEdges(oc, solid, a, b) {
  const all = faces(oc, solid);
  if (!all[a] || !all[b] || a === b) return [];
  const mine = collect(oc, all[a], EDGE(oc), (s) => oc.TopoDS.Edge(s));
  const theirs = collect(oc, all[b], EDGE(oc), (s) => oc.TopoDS.Edge(s));
  const out = [];
  for (const e of mine) if (theirs.some((f) => f.IsSame(e)) && !out.some((f) => f.IsSame(e))) out.push(e);
  return out;
}

/**
 * The B-rep edges of ``solid`` through ``points`` (part coordinates, within ``tol`` mm). A round or chamfer placed in
 * the Tools mode after an earlier change names its edge by place only: the engine's faces are the changed mesh's, not
 * the STEP's (T-662). A point near two edges (at a corner) decides nothing.
 */
export function edgesThrough(oc, solid, points, tol = 0.1) {
  const edges = [];
  for (const e of collect(oc, solid, EDGE(oc), (s) => oc.TopoDS.Edge(s))) if (!edges.some((f) => f.IsSame(e))) edges.push(e);
  const dist = new oc.BRepExtrema_DistShapeShape();
  const hit = new Set();
  for (const p of points) {
    dist.LoadS1(new oc.BRepBuilderAPI_MakeVertex(pnt(oc, p)).Vertex());
    const near = [];
    for (const [i, e] of edges.entries()) {
      dist.LoadS2(e);
      if (dist.Perform(progress(oc)) && dist.IsDone() && dist.Value() <= tol) near.push(i);
    }
    if (near.length === 1) hit.add(near[0]);
  }
  dist.delete?.();
  return [...hit].map((i) => edges[i]);
}

/** The B-rep face of ``solid`` closest to ``point`` (part coordinates, within ``tol`` mm): {face, index}. */
export function faceAt(oc, solid, point, tol = 0.5) {
  const all = faces(oc, solid);
  const dist = new oc.BRepExtrema_DistShapeShape();
  dist.LoadS1(new oc.BRepBuilderAPI_MakeVertex(pnt(oc, point)).Vertex());
  let best = -1, bestD = tol;
  for (const [i, f] of all.entries()) {
    dist.LoadS2(f);
    if (dist.Perform(progress(oc)) && dist.IsDone() && dist.Value() <= bestD) {
      bestD = dist.Value();
      best = i;
    }
  }
  dist.delete?.();
  if (best < 0) throw new Error("Click a face on the part to open");
  return { face: all[best], index: best };
}

/** What kind of surface each face is ("plane", "cylinder", "torus", …), with the radius of cylinders. */
export function surfaces(oc, shape) {
  const names = Object.fromEntries(Object.entries(oc.GeomAbs_SurfaceType).map(([k, v]) => [v, k.replace("GeomAbs_", "").toLowerCase()]));
  return faces(oc, shape).map((f) => {
    const a = new oc.BRepAdaptor_Surface(f, true);
    const kind = names[a.GetType()] ?? "other";
    return kind === "cylinder" ? { kind, radius: a.Cylinder().Radius() } : { kind };
  });
}

/** An edge's length (mm) and centre, for checks and notes. */
export function edgeSignature(oc, edge) {
  const p = new oc.GProp_GProps();
  oc.BRepGProp.LinearProperties(edge, p, false, false);
  const c = p.CentreOfMass();
  const out = { length: p.Mass(), centre: [c.X(), c.Y(), c.Z()] };
  p.delete();
  return out;
}

// ---- B-rep design edits (T-529) ----
// Edits come from the engine with an ``intent`` (features.py, T-528): exact shapes (flat outlines pushed along a
// vector, rings round an axis) or rounds / chamfers on the edge between two B-rep faces. Each is made with exact
// OpenCascade tools and checked (BRepCheck_Analyzer). One that fails falls back to its triangle pieces sewn into a
// solid (the old path: right shape, faceted); one that fails that way too is left out. A note says which.

const progress = (oc) => new oc.Message_ProgressRange();
const pnt = (oc, p) => new oc.gp_Pnt(p[0], p[1], p[2]);

export function volume(oc, shape) {
  const props = new oc.GProp_GProps();
  oc.BRepGProp.VolumeProperties(shape, props, false, false, false);
  const v = props.Mass();
  props.delete();
  return v;
}

export const isValid = (oc, shape) => Boolean(shape) && !shape.IsNull() && new oc.BRepCheck_Analyzer(shape, true, false).IsValid();

/** A closed triangle soup (Float32Array, 9 floats per triangle) as an OpenCascade solid. */
export function soupToSolid(oc, soup) {
  const sew = new oc.BRepBuilderAPI_Sewing(1e-4, true, true, true, false);
  const P = (i) => new oc.gp_Pnt(soup[i], soup[i + 1], soup[i + 2]);
  for (let t = 0; t < soup.length; t += 9) {
    const [a, b, c] = [P(t), P(t + 3), P(t + 6)];
    if (a.Distance(b) < 1e-6 || b.Distance(c) < 1e-6 || c.Distance(a) < 1e-6) continue;
    const edge = (p, q) => new oc.BRepBuilderAPI_MakeEdge(p, q).Edge();
    const wire = new oc.BRepBuilderAPI_MakeWire(edge(a, b), edge(b, c), edge(c, a)).Wire();
    sew.Add(new oc.BRepBuilderAPI_MakeFace(wire, true).Face());
  }
  sew.Perform(progress(oc));
  let solid = new oc.BRepBuilderAPI_MakeSolid(oc.TopoDS.Shell(sew.SewedShape())).Solid();
  if (volume(oc, solid) < 0) solid = oc.TopoDS.Solid(solid.Reversed());
  sew.delete();
  return solid;
}

function polygonWire(oc, pts) {
  const w = new oc.BRepBuilderAPI_MakeWire();
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    if (Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) > 1e-6) w.Add(new oc.BRepBuilderAPI_MakeEdge(pnt(oc, a), pnt(oc, b)).Edge());
  }
  if (!w.IsDone()) throw new Error("open outline");
  return w.Wire();
}

/**
 * A nearly flat outline (and its holes) moved onto one plane. The engine rounds its coordinates to 0.1 µm, so an
 * outline across a tilted axis (a hole fitted from a STEP part's triangles is a hair off straight) comes a hair off
 * flat, and OpenCascade won't make a face of it (T-668). Points more than ``tol`` mm off are left as they are.
 */
export function flattened(outline, holes = [], tol = 0.01) {
  const pts = [outline, ...holes].flat();
  const n = [0, 0, 0]; // Newell's normal of the outline
  outline.forEach((a, i) => {
    const b = outline[(i + 1) % outline.length];
    n[0] += (a[1] - b[1]) * (a[2] + b[2]);
    n[1] += (a[2] - b[2]) * (a[0] + b[0]);
    n[2] += (a[0] - b[0]) * (a[1] + b[1]);
  });
  const len = Math.hypot(...n);
  if (!len) return { outline, holes };
  const u = n.map((v) => v / len);
  const c = [0, 1, 2].map((k) => pts.reduce((sum, p) => sum + p[k], 0) / pts.length);
  const off = (p) => (p[0] - c[0]) * u[0] + (p[1] - c[1]) * u[1] + (p[2] - c[2]) * u[2];
  if (pts.some((p) => Math.abs(off(p)) > tol)) return { outline, holes };
  const onto = (p) => { const d = off(p); return p.map((v, k) => v - d * u[k]); };
  return { outline: outline.map(onto), holes: holes.map((h) => h.map(onto)) };
}

/** An intent shape as an exact solid: a flat outline pushed along a vector, or a ring round an axis. */
export function shapeSolid(oc, s) {
  if (s.kind === "prism") {
    const flat = flattened(s.outline, s.holes ?? []);
    const face = new oc.BRepBuilderAPI_MakeFace(polygonWire(oc, flat.outline), true);
    for (const hole of flat.holes) face.Add(polygonWire(oc, hole));
    if (!face.IsDone()) throw new Error("the outline isn't flat");
    return new oc.BRepPrimAPI_MakePrism(face.Face(), new oc.gp_Vec(...s.extrude), false, true).Shape();
  }
  if (s.kind === "ring") {
    const n = Math.hypot(...s.axis), axis = s.axis.map((v) => v / n);
    const at = new oc.gp_Ax2(pnt(oc, s.center.map((c, i) => c + axis[i] * s.from)), new oc.gp_Dir(...axis));
    const height = s.to - s.from;
    let solid = new oc.BRepPrimAPI_MakeCylinder(at, s.outer, height).Shape();
    if (s.inner > 0) solid = new oc.BRepAlgoAPI_Cut(solid, new oc.BRepPrimAPI_MakeCylinder(at, s.inner, height).Shape(), progress(oc)).Shape();
    return solid;
  }
  if (s.kind === "cone" || s.kind === "revol") {
    const n = Math.hypot(...s.axis), axis = s.axis.map((v) => v / n);
    const ref = Math.abs(axis[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    const ux = axis[1] * ref[2] - axis[2] * ref[1];
    const uy = axis[2] * ref[0] - axis[0] * ref[2];
    const uz = axis[0] * ref[1] - axis[1] * ref[0];
    const un = Math.hypot(ux, uy, uz);
    const u = [ux / un, uy / un, uz / un];
    const profile = s.kind === "cone" ? [[0, s.from], [s.r1, s.from], [s.r2, s.to], [0, s.to]] : s.profile;
    const pts = profile.map(([r, z]) => [0, 1, 2].map((i) => s.center[i] + axis[i] * z + u[i] * r));
    const face = new oc.BRepBuilderAPI_MakeFace(polygonWire(oc, pts), true);
    if (!face.IsDone()) throw new Error(`could not build the ${s.kind} profile`);
    const ax1 = new oc.gp_Ax1(pnt(oc, s.center), new oc.gp_Dir(...axis));
    let rev = new oc.BRepPrimAPI_MakeRevol(face.Face(), ax1, false).Shape();
    if (volume(oc, rev) < 0) rev = rev.Reversed();
    return rev;
  }
  if (s.kind === "diff") {
    const b = new oc.BRepAlgoAPI_Cut(shapeSolid(oc, s.base), shapeSolid(oc, s.cut), progress(oc));
    if (!b.IsDone()) throw new Error("could not build the cut shape");
    return b.Shape();
  }
  if (s.kind === "helix") {
    // Exact 45°-flank helical thread coil (T-715) swept radially via BRepOffsetAPI_MakePipeShell with axial guide.
    const n = Math.hypot(...s.axis), axis = s.axis.map((v) => v / n);
    const ref = Math.abs(axis[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    const ux = axis[1] * ref[2] - axis[2] * ref[1];
    const uy = axis[2] * ref[0] - axis[0] * ref[2];
    const uz = axis[0] * ref[1] - axis[1] * ref[0];
    const un = Math.hypot(ux, uy, uz);
    const u = [ux / un, uy / un, uz / un];
    const at = (r, z) => [0, 1, 2].map((i) => s.center[i] + axis[i] * z + u[i] * r);
    const turns = (s.z_end - s.z_start) / s.pitch;
    if (!(turns > 0.1)) throw new Error("helix too short");
    const ax3 = new oc.gp_Ax3(pnt(oc, at(0, s.z_start)), new oc.gp_Dir(...axis), new oc.gp_Dir(...u));
    const cylSurf = new oc.Geom_CylindricalSurface(ax3, s.r_core);
    const line2d = new oc.Geom2d_Line(new oc.gp_Pnt2d(0, 0), new oc.gp_Dir2d(2 * Math.PI, s.pitch));
    const uEnd = turns * Math.hypot(2 * Math.PI, s.pitch);
    const helixEdge = new oc.BRepBuilderAPI_MakeEdge(line2d, cylSurf, 0, uEnd).Edge();
    oc.BRepLib.BuildCurves3d(helixEdge);
    const spine = new oc.BRepBuilderAPI_MakeWire(helixEdge).Wire();
    const profPts = [
      at(s.r_in, s.z_start - s.base_half),
      at(s.r_crest, s.z_start - s.crest_flat / 2),
      at(s.r_crest, s.z_start + s.crest_flat / 2),
      at(s.r_in, s.z_start + s.base_half),
    ];
    const profWire = polygonWire(oc, profPts);
    const auxEdge = new oc.BRepBuilderAPI_MakeEdge(
      pnt(oc, at(0, s.z_start - s.pitch)),
      pnt(oc, at(0, s.z_end + s.pitch)),
    ).Edge();
    const auxWire = new oc.BRepBuilderAPI_MakeWire(auxEdge).Wire();
    const pipe = new oc.BRepOffsetAPI_MakePipeShell(spine);
    pipe.SetMode(auxWire, false, oc.BRepFill_TypeOfContact.BRepFill_NoContact);
    pipe.Add(profWire, false, false);
    pipe.Build(progress(oc));
    if (!pipe.IsDone() || !pipe.MakeSolid()) throw new Error("could not sweep the helical thread");
    let sh = pipe.Shape();
    if (volume(oc, sh) < 0) sh = sh.Reversed();
    return sh;
  }
  throw new Error(`unknown shape ${s.kind}`);
}

/** The B-rep edges an inside-corner intent names, on the solid as read (its face ids are the importer's), or by the
 * points along it when the faces aren't known. */
function cornerEdges(oc, solid, intent) {
  const out = { fillet: [], chamfer: [] };
  for (const item of intent.refs?.edges ?? []) {
    const edges = item.faces ? sharedEdges(oc, solid, item.faces[0], item.faces[1]) : edgesThrough(oc, solid, item.points ?? []);
    if (!edges.length) throw new Error(item.faces ? "these faces share no edge" : "this corner has no CAD edge");
    const bucket = out[item.op === "chamfer" ? "chamfer" : "fillet"];
    for (const edge of edges) if (!bucket.some((x) => x.edge.IsSame(edge))) bucket.push({ edge, size: item.size });
  }
  return out;
}

/** ``shape`` with rounds or chamfers on ``items`` ([{edge, size}]): {shape, moved} where ``moved(edge)`` is that edge
 * of ``shape`` as it is in the result (a round trims the edges next to it, so they are new edges there). */
function blend(oc, shape, kind, items, scale = 1) {
  if (!items.length) return { shape, moved: (e) => e };
  const mk = kind === "fillet" ? new oc.BRepFilletAPI_MakeFillet(shape, oc.ChFi3d_FilletShape.ChFi3d_Rational) : new oc.BRepFilletAPI_MakeChamfer(shape);
  for (const { edge, size } of items) mk.Add(size * scale, edge);
  try {
    mk.Build(progress(oc));
  } catch {
    // an OpenCascade exception: treated as not done
  }
  if (!mk.IsDone()) throw new Error(kind === "fillet" ? "OpenCascade could not make the round" : "OpenCascade could not make the chamfer");
  const moved = (e) => {
    const list = mk.Modified(e);
    return list.Size() ? oc.TopoDS.Edge(list.First()) : e;
  };
  return { shape: mk.Shape(), moved };
}

// A round or chamfer wider than the faces beside its edge can't be made; real parts often have narrow faces there
// (T-535: most failed at 3 mm, all worked at 1 mm). Try smaller before giving up, and say so.
const BLEND_SCALES = [1, 0.5, 0.25];

/** Rounds then chamfers on ``shape``, at the largest of BLEND_SCALES that gives a valid solid: {shape, scale}. */
function blendCorner(oc, shape, { fillet, chamfer }) {
  let err;
  for (const scale of BLEND_SCALES) {
    try {
      const round = blend(oc, shape, "fillet", fillet, scale);
      const next = blend(oc, round.shape, "chamfer", chamfer.map((c) => ({ ...c, edge: round.moved(c.edge) })), scale).shape;
      if (!isValid(oc, next)) throw new Error("the result wasn't a valid solid");
      return { shape: next, scale };
    } catch (e) {
      err = e;
    }
  }
  throw err;
}

function boolean(oc, shape, tool, add) {
  const b = add ? new oc.BRepAlgoAPI_Fuse(shape, tool, progress(oc)) : new oc.BRepAlgoAPI_Cut(shape, tool, progress(oc));
  if (!b.IsDone()) throw new Error("the boolean failed");
  return b.Shape();
}

/**
 * Hollow a solid to even walls of thickness ``wall`` mm (T-677): ``open: true`` removes the face at ``point`` (or
 * ``faceId``) using BRepOffsetAPI_MakeThickSolid; ``open: false`` offsets the whole solid inward with
 * BRepOffsetAPI_MakeOffsetShape and cuts out the inner cavity so the shell stays closed. Throws a plain message when
 * the part is too thin or complex to hollow cleanly.
 */
export function hollowSolid(oc, solid, { wall = 2.0, open = true, point = null, faceId = null } = {}) {
  const t = Number(wall);
  if (!Number.isFinite(t) || t < 0.5 || t > 10) throw new Error("Wall thickness must be between 0.5 and 10 mm");
  const before = volume(oc, solid);
  if (!(before > 1e-3)) throw new Error("This part has no solid volume to hollow");
  const joins = [oc.GeomAbs_JoinType.GeomAbs_Intersection, oc.GeomAbs_JoinType.GeomAbs_Arc];
  const mode = oc.BRepOffset_Mode.BRepOffset_Skin;
  let lastErr = null;
  if (open) {
    const all = faces(oc, solid);
    const face = faceId != null && all[faceId] ? all[faceId] : point ? faceAt(oc, solid, point).face : null;
    if (!face) throw new Error("Click the face on the part to open");
    for (const join of joins) {
      const list = new oc.NCollection_List_TopoDS_Shape();
      list.Append(face);
      const ts = new oc.BRepOffsetAPI_MakeThickSolid();
      try {
        ts.MakeThickSolidByJoin(solid, list, -t, 1e-3, mode, false, false, join, false, progress(oc));
        if (ts.IsDone()) {
          const shape = ts.Shape();
          const after = volume(oc, shape);
          if (isValid(oc, shape) && after > 1e-3 && after < before - 1e-3) return shape;
        }
      } catch (e) {
        lastErr = e;
      } finally {
        ts.delete?.();
        list.delete?.();
      }
    }
  } else {
    for (const join of joins) {
      const os = new oc.BRepOffsetAPI_MakeOffsetShape();
      try {
        os.PerformByJoin(solid, -t, 1e-3, mode, false, false, join, false, progress(oc));
        if (os.IsDone()) {
          const inner = os.Shape();
          if (isValid(oc, inner) && volume(oc, inner) > 1e-3) {
            const shape = boolean(oc, solid, inner, false);
            const after = volume(oc, shape);
            if (isValid(oc, shape) && after > 1e-3 && after < before - 1e-3) return shape;
          }
        }
      } catch (e) {
        lastErr = e;
      } finally {
        os.delete?.();
      }
    }
  }
  const detail = lastErr?.message ? ` (${lastErr.message})` : "";
  throw new Error(`This part is too thin or complex to hollow with ${t} mm walls: try thinner walls or a simpler solid block${detail}`);
}

/** The material removed by hollowing ``solid`` into ``hollowed``, for previewing the cavity in the viewport. */
export function hollowCavity(oc, solid, hollowed) {
  return boolean(oc, solid, hollowed, false);
}

/** The edit's triangle pieces of one kind ("add" / "cut"), each sewn into a solid. */
function pieceSolids(oc, edit, op) {
  const out = [];
  let start = 0;
  for (const [i, n] of edit.pieces.entries()) {
    const soup = edit.mesh.subarray(start * 9, (start + n) * 9);
    start += n;
    if ((edit.piece_ops?.[i] ?? edit.op) === op) out.push(soupToSolid(oc, soup));
  }
  return out;
}

const CORNER_OPS = ["fillet", "chamfer"];
// Each faceted piece is one boolean on an ever bigger solid: a round along a curved corner comes as dozens of
// pieces, took a minute and 1.8 GB on a small knob and still came out wrong (T-535). Leave such a change out instead.
const MAX_FACET_PIECES = 8;

/** ``shape`` turned about the origin by ``rotation`` (3 × 3 rows, new point = rotation · old point): the Tools mode's
 * "Which way up?" (T-729) turns the part itself, so the edits made after it are in the turned part's coordinates. */
export function turnedSolid(oc, shape, rotation) {
  const [a, b, c] = rotation;
  const trsf = new oc.gp_Trsf();
  trsf.SetValues(a[0], a[1], a[2], 0, b[0], b[1], b[2], 0, c[0], c[1], c[2], 0);
  return new oc.BRepBuilderAPI_Transform(shape, trsf, true, false).Shape();
}

/**
 * ``edits`` ([{id, title, op, mesh, pieces, piece_ops?, intent?}], part coordinates) applied to ``solid``: rounds
 * and chamfers first (they name faces of the solid as read), then every addition, then every cut. Returns
 * {shape, notes: [{id, title, how: "exact" | "mesh" | "skipped", why?, scale?}]} (``scale``: a round or chamfer made
 * smaller than planned, as a fraction). ``exact: false`` forces the mesh path. A ``{op: "turn", rotation}`` entry
 * (first, T-729) turns the solid before anything else and gets no note.
 */
export function applyEdits(oc, solid, edits, { exact = true } = {}) {
  for (const e of edits) if (e.op === "turn") solid = turnedSolid(oc, solid, e.rotation);
  edits = edits.filter((e) => e.op !== "turn");
  const notes = new Map(edits.map((e) => [e, { id: e.id, title: e.title, how: exact && e.intent ? "exact" : "mesh" }]));
  for (const e of edits) {
    if (e.mesh_only) {
      Object.assign(notes.get(e), { how: "skipped", why: e.mesh_only_reason ?? "mesh-only texture (exports cleanly as STL/3MF; too many small faces for STEP)" });
    } else if (!e.intent) {
      notes.get(e).why = "no exact description of this change";
    }
  }
  const toMesh = (e, err) => Object.assign(notes.get(e), { how: "mesh", why: err?.message ?? String(err) });
  const isFaceCorner = (e) => CORNER_OPS.includes(e.intent?.op) && Boolean(e.intent.refs?.edges?.some((x) => x.faces));
  let shape = solid;
  for (const e of edits) {
    if (notes.get(e).how !== "exact" || !isFaceCorner(e)) continue;
    try {
      const made = blendCorner(oc, shape, cornerEdges(oc, solid, e.intent));
      shape = made.shape;
      if (made.scale < 1) notes.get(e).scale = made.scale;
    } catch (err) {
      toMesh(e, err);
    }
  }
  // Group remaining edits by apply batch and around any hollow or points-only corner step so order across
  // Tools-mode applies is kept (e.g. bridge steps added inside an earlier nut pocket cut), while each batch
  // still runs additions before cuts.
  const groups = [[]];
  let curBatch = undefined;
  for (const e of edits) {
    const note = notes.get(e);
    if (note.how === "exact" && isFaceCorner(e)) continue;
    if (e.intent?.op === "hollow" || (note.how === "exact" && CORNER_OPS.includes(e.intent?.op))) {
      groups.push(e, []);
      curBatch = undefined;
    } else {
      if (groups.at(-1).length && e.batch !== curBatch) groups.push([]);
      groups.at(-1).push(e);
      curBatch = e.batch;
    }
  }
  for (let g of groups) {
    if (!Array.isArray(g)) {
      const note = notes.get(g);
      if (CORNER_OPS.includes(g.intent?.op)) {
        try {
          const made = blendCorner(oc, shape, cornerEdges(oc, shape, g.intent));
          shape = made.shape;
          if (made.scale < 1) note.scale = made.scale;
          continue;
        } catch (err) {
          toMesh(g, err);
          // Fall through to faceted mesh cut/add below via a 1-edit group.
          g = [g];
        }
      } else {
        try {
          shape = hollowSolid(oc, shape, {
            wall: g.intent.params?.wall_mm ?? 2.0,
            open: g.intent.params?.open ?? true,
            point: g.intent.refs?.point ?? null,
            faceId: g.intent.refs?.faceId ?? null,
          });
        } catch (err) {
          Object.assign(note, { how: "skipped", why: err?.message ?? String(err) });
        }
        continue;
      }
    }
    for (const op of ["add", "cut"]) {
      for (const e of g) {
        const note = notes.get(e);
        if (note.how === "exact") {
          try {
            if (!e.intent.shapes?.length) throw new Error("no exact shape for this change");
            let next = shape;
            for (const s of e.intent.shapes) if (Boolean(s.add) === (op === "add")) next = boolean(oc, next, shapeSolid(oc, s), op === "add");
            if (!isValid(oc, next)) throw new Error("the result wasn't a valid solid");
            shape = next;
            continue;
          } catch (err) {
            toMesh(e, err);
          }
        }
        if (note.how === "skipped") continue;
        try {
          const ops = e.pieces.filter((_, i) => (e.piece_ops?.[i] ?? e.op) === op).length;
          if (ops > MAX_FACET_PIECES) throw new Error("too many faceted pieces to add to the CAD part");
          let next = shape;
          for (const piece of pieceSolids(oc, e, op)) next = boolean(oc, next, piece, op === "add");
          if (!isValid(oc, next)) throw new Error("the faceted change wasn't a valid solid either");
          const before = volume(oc, shape);
          if (ops && (volume(oc, next) - before) * (op === "add" ? 1 : -1) < -1e-6 * before) throw new Error("the faceted change came out the wrong way round");
          shape = next;
        } catch (err) {
          Object.assign(note, { how: "skipped", why: [note.why, err?.message ?? String(err)].filter(Boolean).join("; ") });
        }
      }
    }
  }
  // Merge faces the edits split (a slab's top and the part's); keep the unmerged solid if merging breaks it.
  const unify = new oc.ShapeUpgrade_UnifySameDomain(shape, true, true, false);
  unify.Build();
  const merged = unify.Shape();
  return { shape: isValid(oc, merged) ? merged : shape, notes: [...notes.values()] };
}

/** Triangles of a shape with the face id (explorer order) of each, for display and the engine's re-check. */
export function tessellate(oc, shape, deflection = 0.05) {
  new oc.BRepMesh_IncrementalMesh(shape, deflection, false, 0.3, false);
  const soup = [], ids = [];
  faces(oc, shape).forEach((face, id) => {
    const loc = new oc.TopLoc_Location();
    const tri = oc.BRep_Tool.Triangulation(face, loc, 0);
    if (!tri || (tri.IsNull && tri.IsNull())) return;
    const T = tri.get ? tri.get() : tri;
    const trsf = loc.Transformation();
    const flip = face.Orientation() !== oc.TopAbs_Orientation.TopAbs_FORWARD;
    const node = (k) => { const p = T.Node(k).Transformed(trsf); return [p.X(), p.Y(), p.Z()]; };
    for (let k = 1; k <= T.NbTriangles(); k++) {
      const t = T.Triangle(k);
      const v = [t.Value(1), t.Value(2), t.Value(3)];
      if (flip) v.reverse();
      for (const i of v) soup.push(...node(i));
      ids.push(id);
    }
  });
  return { soup: new Float32Array(soup), faceIds: new Uint32Array(ids) };
}
