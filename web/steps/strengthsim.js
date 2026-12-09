// The detailed strength check in the Simulation step (T-721), joined to Run simulations through registerSimulation
// (web/steps/simulate.js). The Options step only shows the quick estimate: the part's grid with the usual walls and
// infill. With the run's G-code, api.strength(detailed) solves on cubes about a line width across, with the plastic
// really in each spot and the way its lines run, then zooms into the weakest spots (T-719). With heat, the complete
// check: how this print cools changes the safety only once the material's heat model is tuned (the sag and snap
// tests); until then the panel says why not and names the coldest joint as advice. Both numbers stand side by side,
// so the user sees how far the quick estimate was off for this print. The Bending view (T-724) plays the load from 0 to
// 100 % with the solve's displacement, exaggerated with an honest "shown ×N", the weak spot boxed. Tough plastics
// (T-726) are followed past yield: the view plays the load up, then lets go, and the part stays bent.
import { h } from "../ui/dom.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { optimizeArgs, printShells } from "./args.js";
import { formatSafety } from "./format.js";
import { registerSimulation } from "./simulate.js";

const TONE = { fine: "ok", borderline: "warn", "likely to break": "warn" };
const fmtMm = (mm) => (mm < 0.1 ? mm.toFixed(2) : mm.toFixed(1));
const f32 = (b) => new Float32Array(new Uint8Array(b).slice().buffer);
const SHOWN_SHARE = 0.08; // the biggest movement is drawn this share of the part's size: big enough to see the shape
const RISE_MS = 1600; // the load goes from 0 to 100 % in this time, stays a moment, and starts again
const HOLD_MS = 900;
let playing = null; // {frame, stage} while the Bending view plays

/** Run simulations, last: the strength of the part as sliced. Nothing to run without loads (the panel says where
 * to set them) or without a G-code (our own slicer stood in: the quick estimate is all there is). */
async function runStrength({ engine, up, profile, detailed, state, gcode }) {
  const loads = optimizeArgs(state).loads;
  const quick = state.option?.safety ?? null;
  const label = t("strength.sim.status");
  if (!loads) return { skipped: "noLoads", quick };
  if (!detailed || !gcode) return { skipped: "needsGcode", quick, status: { label, value: t("strength.sim.statusNoGcode"), tone: "warn" } };
  try {
    const r = await engine.call("strength", { up, loads, profile, detailed: true, heat: true, yielding: true, ...printShells(state) });
    const sf = r.safety_factor;
    const value = Number.isFinite(sf) ? t("strength.sim.statusValue", { sf: formatSafety(sf), quick: formatSafety(quick) ?? "—" })
      : t("strength.sim.statusUnstressed");
    return { result: r, quick, status: { label, value, tone: TONE[r.verdict] ?? "ok" } };
  } catch (err) {
    if (err instanceof Cancelled) throw err;
    return { error: err?.message ?? String(err), quick, status: { label, value: t("strength.sim.statusFailed"), tone: "warn" } };
  }
}

/** One number in the comparison: its name, the safety and a short line on what it is. */
function cell(name, sf, note) {
  return h("div", { class: "strength-sim__cell" }, h("span", {}, name), h("b", {}, formatSafety(sf) ?? "—"), h("small", {}, note));
}

/** The panel section: quick against detailed (and complete), where it gives way and why, the heat note. */
function panel({ body, value }) {
  if (!value) return;
  const box = h("section", { class: "strength-sim", "aria-label": t("strength.sim.title") }, h("h3", {}, t("strength.sim.title")));
  body.append(box);
  if (value.skipped) {
    box.append(h("p", { class: "ui-hint" }, t(`strength.sim.${value.skipped}`)));
    return;
  }
  if (value.error) {
    box.append(h("p", { class: "drop-error", role: "alert" }, t("strength.sim.failed", { reason: value.error })));
    return;
  }
  const r = value.result;
  const heat = r.heat ?? {};
  const complete = heat.applied;
  const cells = [cell(t("strength.sim.quick"), value.quick, t("strength.sim.quickNote"))];
  cells.push(cell(t("strength.sim.detailed"), complete ? heat.usual_safety_factor : r.safety_factor, t("strength.sim.detailedNote")));
  if (complete) cells.push(cell(t("strength.sim.complete"), r.safety_factor, t("strength.sim.completeNote")));
  box.append(h("div", { class: "strength-sim__row" }, ...cells));
  if (r.explanation) box.append(h("p", {}, r.explanation));
  const y = yieldText(r);
  if (y) box.append(h("p", {}, y));
  if (!complete && heat.text) box.append(h("p", { class: "ui-hint" }, heat.text));
  if (value.quick != null && Number.isFinite(r.safety_factor)) {
    const gap = r.safety_factor / value.quick - 1;
    if (Math.abs(gap) >= 0.15) box.append(h("p", { class: "ui-hint" }, t(gap < 0 ? "strength.sim.lower" : "strength.sim.higher", { percent: Math.round(Math.abs(gap) * 100) })));
  }
}

/** What yielding (T-726) adds: where the plastic starts to stretch for good, and whether it then holds or breaks. */
function yieldText(r) {
  const y = r.yielding;
  if (!y || (!y.yields && !(y.yield_share <= 3))) return null; // far from yielding: nothing worth saying
  const params = { material: r.material, percent: Math.round(y.yield_share * 100) };
  if (!y.yields) return t("strength.yield.springy", params);
  if (y.breaks) return t("strength.yield.breaks", params);
  return t("strength.yield.holds", { ...params, mm: fmtMm(y.set_mm) });
}

/** The movement at ``share`` of the way through a past-yield loop (T-726): the springy field ``springy`` up to the
 * yield share ``at``, then on to the yielded field ``moved`` at full load; letting go (``share`` from 2 down to 1)
 * springs back by the springy part only, to the bend that stays (``left``). Written into ``out``. */
export function yieldedShape(share, at, springy, moved, left, out) {
  if (share > 1) {
    const s = 2 - share; // the load on the way down
    for (let i = 0; i < out.length; i++) out[i] = left[i] + s * springy[i];
  } else if (share <= at) {
    for (let i = 0; i < out.length; i++) out[i] = share * springy[i];
  } else {
    const w = (share - at) / Math.max(1 - at, 1e-9);
    for (let i = 0; i < out.length; i++) out[i] = (1 - w) * at * springy[i] + w * moved[i];
  }
  return out;
}

/** The load in a past-yield loop at ``ms``: 0 → 1 (up), held, then 1 → 2 (letting go), held. */
export function yieldLoop(ms) {
  const span = RISE_MS + HOLD_MS;
  const k = ms % (2 * span);
  return k < span ? loadShare(k) : 1 + loadShare(k - span);
}

/** How many times bigger than true size the bending is drawn: the biggest movement at SHOWN_SHARE of the part's size,
 * rounded to a plain number; never smaller than true size. */
export function exaggeration(maxMm, partSize) {
  if (!(maxMm > 0) || !(partSize > 0)) return 1;
  const raw = (SHOWN_SHARE * partSize) / maxMm;
  if (raw <= 1) return 1;
  const step = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * step).reverse().find((v) => v <= raw) ?? step;
}

/** The load's share at ``ms`` into the loop: eased up from 0 to 1, then held. */
export function loadShare(ms) {
  const t = (ms % (RISE_MS + HOLD_MS)) / RISE_MS;
  return t >= 1 ? 1 : t * t * (3 - 2 * t);
}

function stopBending(services) {
  if (!playing) return;
  cancelAnimationFrame(playing.frame);
  services.stage?.clearMarker();
  playing = null;
}

/** The Bending view: the part coloured by how much of its strength each spot uses, bending as the load grows. */
function showBending({ services, value, legend, first }) {
  const r = value.result;
  const stage = services.stage;
  const y = r.yielding?.vertex_set ? r.yielding : null; // yields and holds: play past yield and letting go
  const disp = f32(y ? y.vertex_disp : r.vertex_disp);
  const springy = y && f32(r.vertex_disp);
  const left = y && f32(y.vertex_set);
  const shape = y && new Float32Array(disp.length);
  let most = 0;
  for (let i = 0; i < disp.length; i += 3) most = Math.max(most, Math.hypot(disp[i], disp[i + 1], disp[i + 2]));
  const times = exaggeration(most, 2 * (stage.part?.geo?.boundingSphere?.radius ?? 0));
  if (first) {
    stopBending(services);
    stage.showField({ triangles: f32(r.field_triangles), values: f32(r.vertex_fi), disp: y ? shape : disp, max: 100 });
    const h_ = Math.max(r.elements?.size_mm ?? 0, 2.5); // a box you can see, even round half-line cubes
    const c = r.critical_point;
    if (c) stage.showMarker([[c[0] - h_, c[1] - h_, c[2] - h_], [c[0] + h_, c[1] + h_, c[2] + h_]], r.verdict === "fine" ? "info" : "bad");
    const still = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
    const start = performance.now();
    const me = { frame: 0 };
    playing = me;
    const tick = (now) => {
      if (playing !== me) return;
      const share = still ? 1 : y ? yieldLoop(now - start) : loadShare(now - start);
      if (y) yieldedShape(share, y.yield_share, springy, disp, left, shape);
      stage.setDeformation(y ? times : times * share);
      const out = document.querySelector(".strength-bend__load");
      if (out) out.textContent = share > 1.999 ? t("strength.bend.letGo", { mm: fmtMm(y.set_mm) })
        : t("strength.bend.load", { percent: Math.round((share > 1 ? 2 - share : share) * 100) });
      if (!still) me.frame = requestAnimationFrame(tick);
    };
    me.frame = requestAnimationFrame(tick);
  }
  legend.append(h("b", {}, times > 1 ? t("strength.bend.shown", { times }) : t("strength.bend.trueSize")),
    h("span", { class: "strength-bend__load" }, t("strength.bend.load", { percent: 100 })),
    h("span", {}, t("strength.bend.note", { mm: fmtMm(most) })),
    h("span", { class: "sim-legend__note" }, y ? t("strength.bend.yieldAccuracy", { percent: Math.round(y.yield_share * 100) }) : t("strength.bend.accuracy")));
}

registerSimulation({
  name: "strength", stage: "strength", run: runStrength, panel,
  view: {
    value: "bend",
    label: () => t("sim.view.bend"),
    available: (value) => Boolean(value?.result?.vertex_disp && value.result.field_triangles),
    show: showBending,
    clear: stopBending,
  },
});
