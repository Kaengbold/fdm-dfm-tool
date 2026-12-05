// Split the part (T-564, More tools; T-674 Tools mode; T-675 user-placed cut plane; also the fix under
// "Too big for your printer" in Problems). The engine (api.split, split.py) picks flat cuts: into pieces that
// fit the bed, or, for a part that fits, so each piece needs much less support, or along a plane the user places
// (across X, Y or Z, or turned 45°); joined with alignment pins or a sliding dovetail, the cut kept off the weak spot.
// Each piece is the part with the rest cut away (web/geometry.js, no safety checks: cutting it apart is the point),
// shown pulled apart in its own colour, then downloaded as STLs with the pin. Your slicer's cut tool can do this too.
import { h, download } from "../../ui/dom.js";
import { Button } from "../../ui/button.js";
import { SegmentedControl } from "../../ui/choice.js";
import { NumberField } from "../../ui/numberfield.js";
import { t } from "../../i18n.js";
import { simProfile } from "../simulate.js";
import { toolsProfile } from "../args.js";
import { baseName, busyLine, f32, run } from "./common.js";

const ui = { purpose: "fit", joint: "pins", axis: 0, angle: 0, at: null, point: null, busy: null, error: null };
let plan = null; // {key, plan, soups}
let lastModel = null;
let boundsCache = null; // {key, bounds}
let lastPlane = null; // {id, mesh, pieces, op} for the cut-plane preview ghost

const profileOf = (s) => (s.option ? simProfile(s, s.option) : toolsProfile(s));
const keyOf = (store) => JSON.stringify([
  store.deps("model", "option", "profile"), profileOf(store.get()), ui.purpose, ui.joint,
  ...(ui.purpose === "placed" ? [ui.axis, ui.angle, ui.at] : []),
]);

/** Orthonormal frame {n, u, v} matching core/fdmcore/split.py _plane_rotation(axis, angle). */
function planeFrame(axis, angle) {
  const k = Number(axis) || 0;
  const i1 = (k + 1) % 3, i2 = (k + 2) % 3;
  const rad = (Number(angle) || 0) * Math.PI / 180;
  const c = Math.cos(rad), s = Math.sin(rad);
  const n = [0, 0, 0], u = [0, 0, 0], v = [0, 0, 0];
  n[k] = c; n[i1] = s;
  u[k] = -s; u[i1] = c;
  v[i2] = 1;
  return { n, u, v };
}

const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const round1 = (x) => Math.round(x * 10) / 10;

/** Extent of the current part along the cut plane's (n, u, v) axes, cached per model / axis / angle. */
function boundsOf(store, services, axis, angle) {
  const key = JSON.stringify([store.deps("model"), axis, angle]);
  if (boundsCache?.key === key) return boundsCache.bounds;
  const tris = services.stage.partTriangles();
  if (!tris?.length) return null;
  const { n, u, v } = planeFrame(axis, angle);
  let nMin = Infinity, nMax = -Infinity, uMin = Infinity, uMax = -Infinity, vMin = Infinity, vMax = -Infinity;
  for (let i = 0; i < tris.length; i += 3) {
    const x = tris[i], y = tris[i + 1], z = tris[i + 2];
    const pn = x * n[0] + y * n[1] + z * n[2];
    const pu = x * u[0] + y * u[1] + z * u[2];
    const pv = x * v[0] + y * v[1] + z * v[2];
    if (pn < nMin) nMin = pn;
    if (pn > nMax) nMax = pn;
    if (pu < uMin) uMin = pu;
    if (pu > uMax) uMax = pu;
    if (pv < vMin) vMin = pv;
    if (pv > vMax) vMax = pv;
  }
  const bounds = { nMin, nMax, uMin, uMax, vMin, vMax };
  boundsCache = { key, bounds };
  return bounds;
}

function limitsOf(b) {
  const margin = Math.min(0.5, (b.nMax - b.nMin) * 0.1);
  return [round1(b.nMin + margin), round1(b.nMax - margin)];
}

function clampAt(val, b) {
  const [lo, hi] = limitsOf(b);
  return round1(Math.min(hi, Math.max(lo, val)));
}

const defaultAt = (b) => round1((b.nMin + b.nMax) / 2);

/** A translucent rectangle (2 triangles in part coordinates) representing the placed cut plane. */
function planeSoup(axis, angle, at, b) {
  const { n, u, v } = planeFrame(axis, angle);
  const pad = Math.max(4, 0.12 * Math.max(b.uMax - b.uMin, b.vMax - b.vMin));
  const u0 = b.uMin - pad, u1 = b.uMax + pad, v0 = b.vMin - pad, v1 = b.vMax + pad;
  const pt = (pu, pv) => [at * n[0] + pu * u[0] + pv * v[0], at * n[1] + pu * u[1] + pv * v[1], at * n[2] + pu * u[2] + pv * v[2]];
  const c00 = pt(u0, v0), c10 = pt(u1, v0), c11 = pt(u1, v1), c01 = pt(u0, v1);
  return new Float32Array([...c00, ...c10, ...c11, ...c00, ...c11, ...c01]);
}

function updatePlanePreview(store, services, fresh) {
  if (ui.purpose !== "placed" || fresh || ui.at == null) { lastPlane = null; return; }
  const b = boundsOf(store, services, ui.axis, ui.angle);
  if (!b) { lastPlane = null; return; }
  const modelKey = JSON.stringify(store.deps("model"));
  lastPlane = { id: `split-plane:${modelKey}:${ui.axis}:${ui.angle}:${ui.at}`, mesh: planeSoup(ui.axis, ui.angle, ui.at, b), pieces: [2], op: "cut" };
}

function shiftAt(newAt) {
  if (ui.point && ui.at != null) {
    const { n } = planeFrame(ui.axis, ui.angle);
    const d = newAt - ui.at;
    ui.point = [ui.point[0] + d * n[0], ui.point[1] + d * n[1], ui.point[2] + d * n[2]];
  }
  ui.at = newAt;
}

async function cut(store, services) {
  const s = store.get();
  const key = keyOf(store);
  const args = { profile: profileOf(s), joint: ui.joint, purpose: ui.purpose };
  if (ui.purpose === "placed") args.plane = { axis: ui.axis, at: ui.at, angle: ui.angle };
  const p = await services.engine.call("split", args);
  const { applyEdits } = await import("../../geometry.js");
  const whole = services.stage.partTriangles();
  const soups = [];
  for (const piece of p.pieces) {
    const edits = piece.edits.map((e) => ({ ...e, mesh: f32(e.mesh) }));
    soups.push((await applyEdits(whole, edits, { check: false })).soup);
  }
  plan = { key, plan: p, soups };
}

/** The pieces pulled apart along the cut normal (or axis index), each in its own colour band (Stage.showField). */
export function exploded(soups, axisOrNormal, gap) {
  const dir = Array.isArray(axisOrNormal) ? axisOrNormal : [0, 1, 2].map((i) => (i === axisOrNormal ? 1 : 0));
  const total = soups.reduce((n, s) => n + s.length, 0);
  const triangles = new Float32Array(total);
  const values = new Float32Array(total / 3);
  let at = 0;
  soups.forEach((soup, i) => {
    triangles.set(soup, at);
    const shift = (i - (soups.length - 1) / 2) * gap;
    for (let k = at; k < at + soup.length; k += 3) {
      triangles[k] += shift * dir[0];
      triangles[k + 1] += shift * dir[1];
      triangles[k + 2] += shift * dir[2];
    }
    values.fill(soups.length > 1 ? i / (soups.length - 1) : 0, at / 3, (at + soup.length) / 3);
    at += soup.length;
  });
  return { triangles, values, max: 1 };
}

export function show(store, services) {
  const fresh = plan?.key === keyOf(store);
  if (fresh) {
    if (store.get().step === "tools") services.stage.clearGhosts();
    const size = store.get().part?.size ?? [100, 100, 100];
    services.stage.showField(exploded(plan.soups, plan.plan.normal ?? plan.plan.axis, Math.max(...size) * 0.15));
    return;
  }
  services.stage.hideField();
  if (store.get().step === "tools") {
    if (lastPlane) services.stage.showGhosts([{ mesh: lastPlane.mesh, op: "cut" }]);
    else services.stage.clearGhosts();
  }
}

export function hide(services) {
  services.stage.hideField();
  services.stage.clearGhosts();
}

export function onPick(hit, store, services) {
  if (!hit?.point || ui.busy) return;
  ui.purpose = "placed";
  ui.point = hit.point;
  const { n } = planeFrame(ui.axis, ui.angle);
  const b = boundsOf(store, services, ui.axis, ui.angle);
  const raw = dot3(n, hit.point);
  ui.at = b ? clampAt(raw, b) : round1(raw);
  ui.error = null;
  plan = null;
  services.stage.hideField();
  services.rerender();
}

export function render({ body, store, services }) {
  const s = store.get();
  const modelKey = JSON.stringify(store.deps("model"));
  if (modelKey !== lastModel) {
    lastModel = modelKey;
    ui.point = null;
    ui.at = null;
    boundsCache = null;
  }
  const b = ui.purpose === "placed" ? boundsOf(store, services, ui.axis, ui.angle) : null;
  if (ui.purpose === "placed" && b && ui.at == null) ui.at = defaultAt(b);
  const fresh = plan?.key === keyOf(store) ? plan : null;
  updatePlanePreview(store, services, fresh);
  const reorientPlane = () => {
    const nb = boundsOf(store, services, ui.axis, ui.angle);
    if (!nb) return;
    const { n } = planeFrame(ui.axis, ui.angle);
    ui.at = ui.point ? clampAt(dot3(n, ui.point), nb) : defaultAt(nb);
  };
  body.append(h("p", { class: "ui-hint" }, t("tools.split.intro")),
    SegmentedControl({ label: t("tools.split.purpose"), size: "small", value: ui.purpose,
      options: ["fit", "supports", "placed"].map((v) => ({ value: v, label: t(`tools.split.purpose.${v}`) })),
      onChange: (v) => { ui.purpose = v; ui.error = null; if (v === "placed" && ui.at == null) reorientPlane(); services.rerender(); } }));
  if (ui.purpose === "placed") {
    body.append(h("p", { class: "ui-hint" }, t("tools.split.placedHint")),
      SegmentedControl({ label: t("tools.split.axis"), size: "small", value: String(ui.axis),
        options: ["X", "Y", "Z"].map((label, i) => ({ value: String(i), label })),
        onChange: (v) => { ui.axis = Number(v); reorientPlane(); services.rerender(); } }),
      SegmentedControl({ label: t("tools.split.angle"), size: "small", value: String(ui.angle),
        options: [0, 45].map((a) => ({ value: String(a), label: `${a}°` })),
        onChange: (v) => { ui.angle = Number(v); reorientPlane(); services.rerender(); } }));
    if (b && ui.at != null) {
      const [lo, hi] = limitsOf(b);
      let slider = null;
      const num = NumberField({ label: t("tools.split.position"), value: ui.at, min: lo, max: hi, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => {
          if (v == null || Math.abs(v - ui.at) <= 0.05) return;
          shiftAt(round1(v));
          if (slider) slider.value = String(ui.at);
          const hadPlan = Boolean(plan);
          plan = null;
          updatePlanePreview(store, services, null);
          if (hadPlan) { services.rerender(); return; }
          services.stage.hideField();
          if (lastPlane) services.stage.showGhosts([{ mesh: lastPlane.mesh, op: "cut" }]);
        },
        onCommit: () => services.rerender() });
      num.input.addEventListener("change", () => services.rerender());
      slider = h("input", { type: "range", class: "tools-slider", min: String(lo), max: String(hi), step: "0.5",
        value: String(ui.at), "aria-label": t("tools.split.position"), dataset: { role: "split-slider" } });
      slider.addEventListener("input", () => {
        const v = round1(Number(slider.value));
        if (!Number.isFinite(v) || Math.abs(v - ui.at) <= 0.05) return;
        shiftAt(v);
        num.input.value = String(ui.at);
        plan = null;
        updatePlanePreview(store, services, null);
        services.stage.hideField();
        if (lastPlane) services.stage.showGhosts([{ mesh: lastPlane.mesh, op: "cut" }]);
      });
      slider.addEventListener("change", () => services.rerender());
      body.append(num, slider);
    }
  }
  body.append(
    SegmentedControl({ label: t("tools.split.joint"), size: "small", value: ui.joint,
      options: ["pins", "dovetail"].map((v) => ({ value: v, label: t(`tools.split.joint.${v}`) })),
      onChange: (v) => { ui.joint = v; services.rerender(); } }),
    ...busyLine(ui, services));
  if (!fresh && !ui.busy) {
    const label = t(ui.purpose === "placed" ? "tools.split.runPlaced" : "tools.split.run");
    body.append(Button({ label, variant: "primary", onClick: () => run(ui, t("tools.split.running"), () => cut(store, services), services) }));
  }
  if (fresh) {
    const p = fresh.plan;
    body.append(h("p", {}, p.explanation),
      h("ul", { class: "tools-list" }, p.pieces.map((piece, i) => h("li", {}, h("b", {}, t("tools.split.piece", { n: i + 1 })),
        h("span", { class: "num tools-list__text" }, piece.size_mm.map((v) => Math.round(v)).join(" × ") + " mm")))),
      Button({ label: t("tools.split.download", { count: fresh.soups.length }), variant: "primary", onClick: async () => {
        const { stlBytes } = await import("../../geometry.js");
        fresh.soups.forEach((soup, i) => download(stlBytes(soup), `${baseName(s)}_piece_${i + 1}.stl`, "model/stl"));
        if (p.pin.count) download(stlBytes(f32(p.pin.stl_triangles)), `${baseName(s)}_pin.stl`, "model/stl");
      } }));
  }
  body.append(h("p", { class: "ui-hint" }, t("tools.slicerToo")));
  show(store, services);
}

/** Tools-mode wrapper (T-674, T-675): reuses the same UI and state on the current part (with changes applied so far). */
export const splitTool = {
  id: "split",
  state: ui,
  preview: () => lastPlane,
  onPick,
  reset(services) {
    ui.purpose = "fit";
    ui.axis = 0;
    ui.angle = 0;
    ui.error = null;
    ui.point = null;
    ui.at = null;
    plan = null;
    lastPlane = null;
    if (services) hide(services);
  },
  render,
};
