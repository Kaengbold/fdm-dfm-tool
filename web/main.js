// Entry of the app (web/index.html, T-530/T-531, the only UI since T-580): the engine, the 3D stage and the shell,
// plus the steps. The theme follows the saved switch (light by default, §16.6). sw.js keeps it working offline.
import { startShell } from "./shell.js";
import "./steps/setup.js";
import "./steps/environment.js";
import { autosave, createStore } from "./state.js";
import { Cancelled, createEngine } from "./engine.js";
import { Stage, cameraBar, thumbnail } from "./viewport/stage.js";
import { t } from "./i18n.js";
import { Picker } from "./viewport/picker.js";
import { attachKeyboard } from "./viewport/featurelist.js";
import { loadPart, trianglesOf } from "./steps/part.js";
import "./steps/start.js";
import "./steps/fix.js";
import "./steps/options.js";
import { start as startAnalysis } from "./steps/analyse.js";
import { optimizeArgs } from "./steps/args.js";
import "./steps/loads.js";
import "./steps/details.js";
import "./steps/holds.js";
import { runSimulations } from "./steps/simulate.js";
import "./steps/heat.js";
import "./steps/strengthsim.js";
import { openExport } from "./steps/done.js";
import "./steps/tolerances.js";
import "./steps/tools.js";
import "./steps/lighter.js";
import "./steps/tuned.js";
import "./steps/workshop.js";
import "./steps/quick.js";
import { liesKey } from "./steps/quicklogic.js";
import "./steps/problems.js";
import { openGizmo } from "./viewport/gizmo.js";
import { initSettings, openSettingsTab, restoreSettingsToEngine } from "./steps/settings.js";

try {
  if (localStorage.getItem("fdm-theme") === "dark") document.documentElement.dataset.theme = "dark";
} catch { /* storage blocked: light */ }

const store = createStore();
const saving = autosave(store);
let source = null; // the part's file: {name, bytes (STL/3MF for the engine), stepBytes?, faceIds, kind, load?: extra load args}
const engine = createEngine({ onProgress: ({ fraction, text }) => services.onProgress?.(fraction, text),
  onPartial: ({ result }) => services.onPartial?.(result) });
engine.onRestore(async (post) => {
  await restoreSettingsToEngine(post);
  // The same load the part had (the Tools mode keeps its pieces together and its designed supports, T-730).
  if (source) await post("load", { name: source.name, face_ids: source.faceIds, ...source.load }, source.bytes);
});
const stageHost = document.createElement("section");
const services = {
  engine,
  stage: new Stage(stageHost),
  setPart(part) {
    source = part;
    saving.putExtra("part", part);
    saving.putExtra("thumb", null);
  },
  getPart: () => source,
  // Versions (T-755): a kept version's model file lives beside the autosave, so it can be shown again.
  keepModel: (id) => (source ? saving.putExtra(`version:${id}`, source) : Promise.resolve(false)),
  dropModel: (id) => saving.putExtra(`version:${id}`, null),
  async showModel(id) {
    const part = await saving.getExtra(`version:${id}`);
    if (!part) return false;
    const info = await engine.call("load", { name: part.name, face_ids: part.faceIds, keep_together: true, ...part.load }, part.bytes);
    services.setPart(part);
    services.stage.showPart(trianglesOf(info));
    return true;
  },
  openExport: () => openExport(store, services),
  restoreLast: async () => {
    const last = await saving.restore();
    if (!last?.state?.part) return null;
    return { ...last, thumb: await saving.getExtra("thumb") };
  },
  async continueLast(last) {
    const part = await saving.getExtra("part");
    if (!part) return app.go("part");
    store.load({ ...last.state, catalog: store.get().catalog });
    const info = await engine.call("load", { name: part.name, face_ids: part.faceIds, keep_together: true, ...part.load }, part.bytes);
    source = part;
    services.stage.showPart(trianglesOf(info));
    app.go(last.state.step);
  },
  cameraBar: () => {
    const bar = cameraBar(services.stage, { title: t("camera.title"), iso: t("camera.iso"), top: t("camera.top"), front: t("camera.front"), fit: t("camera.fit") });
    const note = turnedNote(store.get());
    if (note) bar.append(note);
    return bar;
  },
  // Direction gizmo for a load at ``point`` with face ``normal`` (part coordinates). The Loads step (T-543) uses it;
  // until then it is the dev hook for trying it out.
  openGizmo: (point, normal, options = {}) => openGizmo(services.stage, { point, normal, ...options,
    labels: { push: t("gizmo.push"), pull: t("gizmo.pull"), title: t("gizmo.title") } }),
  loadPart: (name, bytes) => loadPart({ name, bytes, store, go: app.go, services, rerender: () => services.rerender() }),
  openSettings: (tab) => {
    openSettingsTab(tab);
    app.openRoute("settings");
  },
  // Re-run stale optimization / simulations and return to where the user came from (T-610).
  async rerunAll({ store: st, go, services: svc, returnStep }) {
    const needsSim = ["sim", "problems", "done"].includes(returnStep);
    if (st.isStale("optimize")) {
      go("analyse");
      const ok = await startAnalysis(svc, st, go, optimizeArgs(st.get()), { goAfter: false });
      if (!ok) return;
      if (needsSim) {
        const best = st.result("optimize")?.options?.[0];
        // Below its target (or nothing found): the user has to see that and choose, as on Options (T-759).
        if (!best || best.meets_target === false || best.below_target) { go("options"); return; }
        st.set({ option: best }, { undoable: false });
      }
    }
    if (needsSim && st.get().option && (st.isStale("simulate") || !st.result("simulate"))) {
      go("sim");
      const ok = await runSimulations(st, svc);
      if (!ok) return;
    }
    go(returnStep);
  },
};
// What the picker's badge says for a hovered face, edge or inside corner (§7).
const pickLabel = (hit) => {
  const i = hit.info ?? {};
  const mm = (v) => (Math.round(v * 10) / 10).toString();
  if (hit.kind === "edge") return t("picker.edge", { length: mm(i.length_mm) });
  if (hit.kind === "corner") return t("picker.corner", { length: mm(i.length_mm) });
  if (i.kind === "hole") return t("picker.hole", { d: mm(i.hole_diameter) });
  if (i.kind === "cylinder") return t("picker.cylinder", { d: mm(i.diameter) });
  if (i.kind === "curved") return t("picker.curved", { area: Math.round(i.area_mm2) });
  return t("picker.flat", { area: Math.round(i.area_mm2) });
};
services.picker = new Picker(services.stage, { label: pickLabel });
attachKeyboard(services.stage, services.picker, { label: pickLabel, placeholder: t("picker.search"), title: t("picker.title") });
// Picking happens on Holds and Loads (T-541, T-543); the face regions come once per part.
const PICK_STEPS = new Set(["holds", "loads"]);
// Steps after Options that show the part turned the way it prints.
const TURNED = new Set(["sim", "problems", "done", "lighter", "tuned"]);
const turned = (s) => TURNED.has(s.step) || (s.step === "quick" && Boolean(services.quick?.ready()));
// Quality marks its show faces on Analyse (T-563).
const picks = (s) => PICK_STEPS.has(s.step) || s.step === "tolerances" || s.step === "tools" || s.step === "workshop" || (s.step === "quick" && Boolean(services.quick?.asking())) || (s.step === "analyse" && s.goal === "quality");
let regionsFor = null;
let regionsWait = null; // the face regions on their way to the picker: the Tools check waits for them (T-730)
/** Resolves once the face regions asked for now have arrived (or failed): a long check queued first would hold back
 * every hover and click on the part until it ends (T-730). */
services.regionsReady = () => (regionsWait ?? Promise.resolve()).catch(() => {});
async function preparePicker() {
  const s = store.get();
  if (regionsFor && regionsFor !== s.part) {
    regionsFor = null;
    services.picker.clearData();
  }
  const on = Boolean(s.part) && picks(s) && app.route === "flow";
  if (on && regionsFor !== s.part) {
    const part = s.part;
    regionsFor = part;
    const call = engine.call("regions");
    regionsWait = call;
    let data;
    try {
      data = await call;
    } catch (e) {
      // The engine restarted (Cancel, or a crash) while this waited: ask again once it has the part back, or no face
      // would ever light up or take a click for this part (T-730). Another failure asks again on the next change.
      if (regionsFor === part) regionsFor = null;
      if (e instanceof Cancelled && store.get().part === part) preparePicker();
      else if (!(e instanceof Cancelled)) console.warn("Face regions failed:", e);
      return;
    } finally {
      if (regionsWait === call) regionsWait = null;
    }
    if (store.get().part !== part) return;
    services.picker.setData(data);
    services.rerender(); // steps tint their faces once the regions are there
  }
  services.picker.enable(on);
  // Once an option is chosen the part stands the way it prints (T-585); picking maps points as loaded, so not there.
  const up = !on && turned(s) ? s.option?.up ?? null : null;
  services.stage.printUp = up;
  if (s.step !== "options" && JSON.stringify(services.stage.oriented ?? null) !== JSON.stringify(up)) {
    services.stage.orient(up);
    services.stage.view("fit"); // the turned part reaches elsewhere than the loaded one: keep all of it in view
  }
}
services.preparePicker = preparePicker;
/** The note beside the camera bar while the part is turned to print: how it is turned. */
function turnedNote(s) {
  if (!turned(s) || !s.option?.up || picks(s)) return null;
  const note = document.createElement("span");
  note.className = "stage-turned";
  if (liesKey(s.option.up) === "quick.lies.loaded") note.textContent = t("camera.asLoaded");
  else note.textContent = t("camera.turned", { orientation: s.step === "quick" ? t(liesKey(s.option.up)) : s.option.orientation ?? t("sim.custom") });
  return note;
}
const app = startShell(document.getElementById("app"), { store, saving, services });
// Load persisted settings, populate store.catalog (printers + nozzles + owned materials), and push to the engine once ready.
initSettings({ store, saving, engine, services });
const deferIdle = globalThis.requestIdleCallback ?? ((fn) => setTimeout(fn, 0));
let thumbGen = 0;
store.subscribe((_, changed) => {
  if (!changed.includes("part") || !services.stage.part) return;
  const gen = ++thumbGen;
  const partRef = services.stage.part;
  deferIdle(() => {
    if (gen !== thumbGen || services.stage.part !== partRef) return;
    const url = services.stage.snapshot(112) ?? thumbnail(partRef.geo.attributes.position.array);
    if (url) saving.putExtra("thumb", url);
  });
});
store.subscribe((_, changed) => { if (["step", "part", "goal", "option"].some((k) => changed.includes(k))) preparePicker(); });
globalThis.fdmUI = app; // for the browser tests and for agents driving the page
document.body.dataset.ready = "1";
if ("serviceWorker" in navigator && location.protocol.startsWith("http")) navigator.serviceWorker.register("sw.js");
