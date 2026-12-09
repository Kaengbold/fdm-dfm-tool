// The detailed strength check in the Simulation step (T-721), joined to Run simulations through registerSimulation
// (web/steps/simulate.js). The Options step only shows the quick estimate: the part's grid with the usual walls and
// infill. With the run's G-code, api.strength(detailed) solves on cubes about a line width across, with the plastic
// really in each spot and the way its lines run, then zooms into the weakest spots (T-719). With heat, the complete
// check: how this print cools changes the safety only once the material's heat model is tuned (the sag and snap
// tests); until then the panel says why not and names the coldest joint as advice. Both numbers stand side by side,
// so the user sees how far the quick estimate was off for this print.
import { h } from "../ui/dom.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { optimizeArgs, printShells } from "./args.js";
import { formatSafety } from "./format.js";
import { registerSimulation } from "./simulate.js";

const TONE = { fine: "ok", borderline: "warn", "likely to break": "warn" };

/** Run simulations, last: the strength of the part as sliced. Nothing to run without loads (the panel says where
 * to set them) or without a G-code (our own slicer stood in: the quick estimate is all there is). */
async function runStrength({ engine, up, profile, detailed, state, gcode }) {
  const loads = optimizeArgs(state).loads;
  const quick = state.option?.safety ?? null;
  const label = t("strength.sim.status");
  if (!loads) return { skipped: "noLoads", quick };
  if (!detailed || !gcode) return { skipped: "needsGcode", quick, status: { label, value: t("strength.sim.statusNoGcode"), tone: "warn" } };
  try {
    const r = await engine.call("strength", { up, loads, profile, detailed: true, heat: true, ...printShells(state) });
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
  if (!complete && heat.text) box.append(h("p", { class: "ui-hint" }, heat.text));
  if (value.quick != null && Number.isFinite(r.safety_factor)) {
    const gap = r.safety_factor / value.quick - 1;
    if (Math.abs(gap) >= 0.15) box.append(h("p", { class: "ui-hint" }, t(gap < 0 ? "strength.sim.lower" : "strength.sim.higher", { percent: Math.round(Math.abs(gap) * 100) })));
  }
}

registerSimulation({ name: "strength", stage: "strength", run: runStrength, panel });
