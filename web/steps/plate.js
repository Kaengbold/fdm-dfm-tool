// Several parts on one plate (T-777): drop some files, give all of them one goal or each its own, and get one file per
// plate. The engine holds one part at a time, so the parts are planned one after the other, each exactly like Quick print
// does it (api.quick_print, then our checks and their safe slicer fixes); api.plate_put keeps each one as it prints and
// plate_arrange lays them out. One printer, filament and nozzle for the whole plate. The parts live here, not in the
// store: that is about one part, and nothing here can be undone or reopened later.
import { h, download, uid } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { ChoiceCards, SegmentedControl } from "../ui/choice.js";
import { ProgressCard } from "../ui/progress.js";
import { Select } from "../ui/select.js";
import { registerStep } from "../shell.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { thumbnail } from "../viewport/stage.js";
import { optimizeArgs, printShells } from "./args.js";
import { fineLayers, minutes, settingRows } from "./done.js";
import { simProfile } from "./simulate.js";
import { trianglesOf } from "./part.js";
import { confirmPrinter, GOALS, helpOpen, setupFields, setupOf } from "./quick.js";
import { hideLayers, layersBar } from "./printlayers.js";
import { toPrinter } from "./toprinter.js";
import { gcodeMinutes, liesKey, rememberSetup, stoppers } from "./quicklogic.js";

export const MAX_PARTS = 24;
const START_MIN = 3; // heating and homing, in every part's estimate (checks.START_MIN) but only once per plate
const TYPES = /\.(stl|3mf|step|stp)$/i;

let parts = []; // {id, name, bytes, faceIds, size, hint, goal: own goal or null, thumb, shape: triangles as they print, plan}
let layout = null; // {plates: [[{key, x, y, turned}]], refused: [ids]}
let shownPlate = 0;
let reading = null; // {n, total, name} while files are read
let run = null; // {n, total, name, card, started, timer} while the parts are planned
let editing = true; // the choices (else the result)
let messages = []; // files that couldn't be used, as message texts
let slices = new Map(); // plate as text -> {state: waiting | slicing | ready | fallback, gcode, minutes}
let saving = false;
let sliceRun = 0; // a newer plan stops the older one's slicing
let drawn = null; // what the 3D view shows, so a re-render doesn't rebuild it
let shared = null; // {store, go, services}, for the buttons in the panel's foot

export const plateParts = () => parts.length;
const goalOf = (s, p) => p.goal ?? (GOALS.includes(s.goal) ? s.goal : "strong");
const profileOf = (s) => {
  const { constant_load: _c, repeated_load: _r, uses: _u, ...conditions } = optimizeArgs({ ...s, noLoads: true }).profile;
  return { ...conditions, ...setupOf(s) };
};
const engineProfile = (s) => { const p = profileOf(s); return p.printer ? p : { ...p, printer: "bambu_p1s" }; }; // only to lay out the first look
const planKey = (s, p) => JSON.stringify([goalOf(s, p), profileOf(s)]);
const f32 = (bytes) => new Float32Array(new Uint8Array(bytes).slice().buffer);
const planned = (s) => parts.length > 0 && !editing && layout && parts.every((p) => p.plan?.key === planKey(s, p));

/** Start a plate with ``files`` [{name, bytes, faceIds?}], or add them to the one that is open. */
export async function openPlate(files, { store, go, services, add = false }) {
  shared = { store, go, services };
  if (reading || run) return;
  if (!add) { parts = []; layout = null; }
  messages = [];
  editing = true;
  sliceRun += 1;
  // The engine is about to hold other parts: the single one leaves, or its results would be shown for the wrong part.
  if (store.get().part) { store.newPart({ part: null }); services.setPart(null); }
  drawn = null;
  reading = { n: 0, total: files.length, name: "" };
  go("plate");
  try {
    for (const f of files) {
      reading = { n: reading.n + 1, total: files.length, name: f.name };
      services.rerender();
      try {
        await read(f, store, services);
      } catch (e) {
        if (e instanceof Cancelled) throw e;
        messages.push(t("plate.badFile", { name: f.name, reason: e.message }));
      }
    }
    await arrange(store, services);
  } catch (e) {
    if (e instanceof Cancelled) await lost(store, services);
    else messages.push(e.message);
  } finally {
    reading = null;
    services.rerender();
  }
}

/** One file into parts: every body in it is a part of its own. */
async function read(file, store, services) {
  const { engine } = services;
  if (!TYPES.test(file.name)) throw new Error(t("plate.wrongType"));
  const { stlBytes } = await import("../geometry.js");
  const base = file.name.replace(TYPES, "");
  let bodies;
  if (/\.(step|stp)$/i.test(file.name)) {
    const step = await import("../step.js");
    const found = await step.readStep(file.bytes);
    if (!found.length) throw new Error(t("part.noSolid"));
    bodies = found.map((b) => ({ name: b.name, bytes: stlBytes(b.soup), faceIds: Array.from(b.faceIds) }));
  } else {
    const info = await engine.call("load", { name: file.name, face_ids: file.faceIds }, file.bytes);
    bodies = [{ bytes: file.bytes, faceIds: file.faceIds }];
    if (info.bodies.length > 1) {
      bodies = [];
      for (let index = 0; index < Math.min(info.bodies.length, MAX_PARTS); index++) {
        bodies.push({ name: info.bodies[index].name, bytes: stlBytes(trianglesOf(await engine.call("select_body", { index }))) });
      }
    }
  }
  for (const [i, b] of bodies.entries()) {
    if (parts.length >= MAX_PARTS) { messages.push(t("plate.tooMany", { count: MAX_PARTS })); return; }
    const part = { id: uid("plate"), name: bodies.length > 1 ? `${base} ${b.name && b.name !== base ? b.name : i + 1}` : base, bytes: b.bytes, faceIds: b.faceIds, goal: null, plan: null };
    await put(part, store, services);
    parts.push(part);
  }
}

/** The part into the engine and onto the plate as it lies in its file, for the first look. */
async function put(part, store, services) {
  const info = await services.engine.call("load", { name: part.name, face_ids: part.faceIds, keep_together: true }, part.bytes);
  Object.assign(part, { size: info.size_mm, hint: info.unit_hint ?? null, plan: null });
  part.thumb ??= thumbnail(trianglesOf(info), 96);
  const r = await services.engine.call("plate_put", { key: part.id, up: [0, 0, 1], profile: engineProfile(store.get()) });
  Object.assign(part, { shape: f32(r.triangles) });
}

const usable = (p) => !p.plan?.failed && !p.plan?.stop.noFile; // the engine keeps only these for the plate
async function arrange(store, services, use = parts.filter(usable)) {
  layout = await services.engine.call("plate_arrange", { keys: use.map((p) => p.id), profile: engineProfile(store.get()) });
  shownPlate = Math.min(shownPlate, Math.max(0, layout.plates.length - 1));
}

/** Cancel ends the engine and what it kept: put the parts back the way they came. */
async function lost(store, services) {
  layout = null;
  try {
    for (const p of parts) await put(p, store, services);
    await arrange(store, services);
  } catch { layout = null; }
}

/** Another size for a file that came in inches or metres. */
async function rescale(part, factor, store, services) {
  const { stlBytes } = await import("../geometry.js");
  await services.engine.call("load", { name: part.name, face_ids: part.faceIds, keep_together: true }, part.bytes);
  part.bytes = stlBytes(trianglesOf(await services.engine.call("scale", { factor })));
  part.faceIds = undefined;
  await put(part, store, services);
  part.hint = null;
  await arrange(store, services);
  services.rerender();
}

/** Plan every part that has no plan for these choices yet, then lay them all out and slice in the background. */
async function make(store, services) {
  if (run || reading) return;
  const setup = setupOf(store.get());
  store.set({ profile: { ...store.get().profile, ...setup, nozzles: store.get().profile?.nozzles ?? [] }, goal: goalOf(store.get(), {}) }, { undoable: false });
  rememberSetup(setup);
  const s = store.get();
  const todo = parts.filter((p) => p.plan?.key !== planKey(s, p));
  const me = run = { n: 0, total: todo.length, name: "", started: performance.now(), sub: 0 };
  messages = [];
  slices = new Map();
  sliceRun += 1;
  me.show = () => me.card?.set({ done: me.placing ? 1 : 0, share: me.placing ? 0.97 : (Math.max(me.n - 1, 0) + me.sub) / Math.max(me.total, 1) * 0.95, elapsed: (performance.now() - me.started) / 1000 });
  me.timer = setInterval(me.show, 500);
  services.onProgress = (fraction) => { if (run === me) { me.sub = Math.max(me.sub, 0.9 * (fraction ?? 0)); me.show(); } };
  try {
    for (const p of todo) {
      Object.assign(me, { n: me.n + 1, name: p.name, sub: 0 });
      services.rerender();
      try {
        await plan(p, s, services);
      } catch (e) {
        if (e instanceof Cancelled) throw e;
        p.plan = { key: planKey(s, p), failed: e.message };
      }
    }
    me.placing = true;
    services.rerender();
    await arrange(store, services);
    shownPlate = 0;
    editing = false;
  } catch (e) {
    if (e instanceof Cancelled) await lost(store, services);
    else messages.push(t("quick.failed", { reason: e.message }));
  } finally {
    clearInterval(me.timer);
    run = null;
    services.onProgress = null;
    services.rerender();
  }
  if (!editing) sliceAll(store, services);
}

/** One part, the way Quick print does it. Where it is held isn't asked on a plate: the plan has to do for every likely hold. */
async function plan(p, s, services) {
  const { engine } = services;
  const goal = goalOf(s, p);
  await engine.call("load", { name: p.name, face_ids: p.faceIds, keep_together: true }, p.bytes);
  const r = await engine.call("quick_print", { goal, carry: "unsure", hold: { any: true }, profile: profileOf(s) });
  const mine = { ...s, goal, option: r.option, boxes: [] };
  const profile = simProfile(mine, r.option);
  const check = await engine.call("check", { up: r.option.up, profile, ...printShells(mine) });
  const settings = Object.fromEntries(settingRows(mine, check).filter((x) => x.key !== "fine_layers").map((x) => [x.key, x.value]));
  const put = await engine.call("plate_put", { key: p.id, up: r.option.up, profile, settings, fine_layers: fineLayers(check) });
  p.shape = f32(put.triangles);
  p.plan = { key: planKey(s, p), goal, option: r.option, settings, stop: stoppers(check.findings) };
}

const plateKey = (plate) => JSON.stringify(plate.map((q) => [q, parts.find((p) => p.id === q.key)?.plan?.settings]));

/** Every plate through the browser slicer, one after the other: real times, and the download is instant. */
async function sliceAll(store, services) {
  const mine = ++sliceRun;
  const s = store.get();
  const mod = await import("../slicer-worker.js");
  for (const plate of layout.plates) slices.set(plateKey(plate), { state: "waiting" });
  for (const plate of layout.plates) {
    const entry = slices.get(plateKey(plate));
    entry.state = "slicing";
    services.rerender();
    let res = null;
    try {
      const objects = plate.map((q) => { const p = parts.find((x) => x.id === q.key); return { name: p.name, mesh: placed(q), settings: p.plan.settings }; });
      const first = parts.find((p) => p.id === plate[0].key).plan.option;
      res = await mod.sliceInBrowser({ objects, name: "plate", printer: s.catalog.printers[s.profile.printer]?.name ?? s.profile.printer,
        nozzle: String(s.profile.nozzle), material: s.profile.material, layerHeight: first.layer_height, settings: {} });
    } catch { /* the 3MF stays */ }
    if (mine !== sliceRun) return;
    Object.assign(entry, res?.ok ? { state: "ready", gcode: res.gcode, minutes: gcodeMinutes(res.gcode) } : { state: "fallback" });
    services.rerender();
  }
}

/** A part's triangles where it stands on the plate (mm from the bed's centre). */
function placed({ key, x, y, turned }) {
  const from = parts.find((p) => p.id === key).shape;
  const out = new Float32Array(from.length);
  for (let i = 0; i < from.length; i += 3) {
    out[i] = (turned ? -from[i + 1] : from[i]) + x;
    out[i + 1] = (turned ? from[i] : from[i + 1]) + y;
    out[i + 2] = from[i + 2];
  }
  return out;
}

/** The shown plate in the 3D view. */
function draw(store, services) {
  const plate = layout?.plates[shownPlate];
  const s = store.get();
  const bed = s.catalog?.printers?.[setupOf(s).printer]?.bed;
  const key = plate ? JSON.stringify([plate, plate.map((q) => parts.find((p) => p.id === q.key)?.plan?.key), bed]) : "";
  if (drawn === key) return;
  drawn = key;
  if (bed) services.stage.setBed(bed);
  if (!plate) {
    if (services.stage.part) services.stage.part.group.visible = false;
    services.stage.render();
    return;
  }
  const all = plate.filter((q) => parts.some((p) => p.id === q.key)).map(placed);
  const soup = new Float32Array(all.reduce((n, a) => n + a.length, 0));
  all.reduce((at, a) => { soup.set(a, at); return at + a.length; }, 0);
  services.stage.showPart(soup);
}

// ---------- the panel ----------

const picture = (p) => h("img", { src: p.thumb, alt: "", width: 40, height: 40 });
const sizeText = (p) => t("plate.size", { x: Math.round(p.size[0]), y: Math.round(p.size[1]), z: Math.round(p.size[2]) });

function choices({ body, store, services }) {
  const s = store.get();
  const same = parts.every((p) => goalOf(s, p) === goalOf(s, parts[0]));
  const cards = ChoiceCards({ label: t("plate.goal"), columns: 2, value: same && (GOALS.includes(s.goal) || parts[0]?.goal) ? goalOf(s, parts[0]) : null,
    options: GOALS.map((g) => ({ value: g, title: t(`setup.goal.${g}`), line: t(`quick.goal.${g}.line`) })),
    onChange: (g) => { parts.forEach((p) => { p.goal = null; }); store.set({ goal: g }, { undoable: false }); services.rerender(); } });
  cards.classList.add("step-goal-cards");
  cards.querySelectorAll("[role=radio]").forEach((el) => { el.dataset.focusKey = `plate-goal-${el.dataset.value}`; });
  const row = (p) => {
    const goal = Select({ label: t("plate.goalOf", { name: p.name }), value: goalOf(s, p), searchable: false,
      options: GOALS.map((g) => ({ value: g, label: t(`setup.goal.${g}`) })), onChange: (g) => { p.goal = g; services.rerender(); } });
    goal.dataset.role = "plate-part-goal";
    goal.querySelector(".ui-select__button")?.setAttribute("data-focus-key", `plate-goal-of-${p.id}`);
    const off = Button({ label: "×", title: t("plate.remove", { name: p.name }), variant: "ghost", size: "small", onClick: () => remove(p, store, services) });
    off.dataset.role = "plate-remove";
    const hints = p.hint ? [p.hint, ...(p.hint.also ? [p.hint.also] : [])] : [];
    return h("li", { dataset: { role: "plate-part" } }, picture(p), h("div", { class: "plate-part__name" }, h("b", { title: p.name }, p.name), h("span", { class: "num" }, sizeText(p)),
      hints.map((x) => h("button", { type: "button", class: "ui-link", onclick: () => rescale(p, x.factor, store, services) }, t("part.scaleBy", { unit: x.unit, factor: x.factor })))), goal, off);
  };
  const input = h("input", { type: "file", multiple: true, accept: ".stl,.3mf,.step,.stp", class: "visually-hidden", tabindex: "-1", "aria-hidden": "true",
    onchange: () => addFiles(input.files) });
  const add = Button({ label: t("plate.add"), variant: "secondary", size: "small", disabled: parts.length >= MAX_PARTS, onClick: () => input.click() });
  add.dataset.role = "plate-add";
  body.append(notes() ?? "",
    h("div", { class: "step-group" }, h("div", { class: "ui-label" }, t("plate.goal")), cards),
    h("div", { class: "step-group" }, h("div", { class: "ui-label" }, t("plate.parts", { count: parts.length })),
      h("ul", { class: "plate-parts" }, parts.map(row)), h("div", { class: "row" }, add, input)),
    setupFields({ store, services }, (p) => store.set(p, { undoable: false }), t("plate.with")));
}

async function addFiles(files) {
  const list = await Promise.all([...files].map(async (f) => ({ name: f.name, bytes: new Uint8Array(await f.arrayBuffer()) })));
  if (list.length) openPlate(list, { ...shared, add: true });
}

async function remove(p, store, services) {
  parts = parts.filter((x) => x !== p);
  if (!parts.length) { layout = null; shared.go("part"); return; }
  if (layout) layout = { ...layout, plates: layout.plates.map((x) => x.filter((q) => q.key !== p.id)).filter((x) => x.length) };
  services.rerender();
  await arrange(store, services).catch(() => {});
  services.rerender();
}

const notes = () => (messages.length ? h("div", { class: "drop-error", role: "alert" }, messages.map((m) => h("p", {}, m))) : null);

function result({ body, stage, store, services }) {
  const s = store.get();
  const left = parts.filter((p) => !usable(p) || layout.refused.includes(p.id));
  const look = parts.filter((p) => !left.includes(p) && p.plan.stop.list.length);
  const on = parts.length - left.length;
  const why = (p) => (p.plan.failed ? t("plate.failed", { name: p.name, reason: p.plan.failed })
    : p.plan.stop.list.length ? t("plate.problem", { name: p.name, list: p.plan.stop.list }) : t("plate.tooBig", { name: p.name }));
  body.append(h("div", { class: ["quick-verdict", left.length || look.length ? "is-warn" : "is-ok"], role: "status", dataset: { role: "plate-verdict" } },
    h("h2", { class: "quick-title" }, on ? t(layout.plates.length > 1 ? "plate.onPlates" : "plate.onOne", { count: on, plates: layout.plates.length }) : t("plate.none")),
    left.length ? [h("p", {}, t("plate.left")), h("ul", {}, left.map((p) => h("li", {}, why(p))))] : null,
    look.length ? [h("p", {}, t("plate.look")), h("ul", {}, look.map((p) => h("li", {}, why(p))))] : null,
    on ? h("p", {}, t("plate.why")) : null));
  if (!on) return;
  if (layout.plates.length > 1) {
    const tabs = SegmentedControl({ label: t("plate.which"), value: String(shownPlate), options: layout.plates.map((_, i) => ({ value: String(i), label: t("plate.n", { n: i + 1 }) })),
      onChange: (v) => { shownPlate = Number(v); services.rerender(); } });
    tabs.dataset.role = "plate-tabs";
    body.append(tabs);
  }
  const plate = layout.plates[shownPlate];
  const here = plate.map((q) => parts.find((p) => p.id === q.key));
  const slice = slices.get(plateKey(plate));
  const ready = slice?.state === "ready" ? slice : null;
  const waiting = slice?.state === "waiting" || slice?.state === "slicing";
  const sum = (k) => here.reduce((n, p) => n + (p.plan.option[k] ?? 0), 0);
  const cell = (label, value, role) => h("div", { class: "done-cell", dataset: { role } }, h("span", {}, label), h("b", {}, value));
  body.append(h("div", { class: "done-grid quick-grid" },
    cell(t("done.sum.time"), ready?.minutes != null ? minutes(ready.minutes) : t("quick.about", { time: minutes(sum("minutes") - START_MIN * (here.length - 1)) }), "plate-time"),
    cell(t("done.sum.plastic"), t("quick.grams", { g: Math.max(1, Math.round(sum("total_g"))) }), "plate-plastic"),
    cell(t("plate.count"), String(here.length), "plate-count")));

  const name = layout.plates.length > 1 ? `plate_${shownPlate + 1}` : "plate";
  const actions = h("div", { class: "quick-actions" });
  if (slice?.state !== "fallback") {
    const get = Button({ label: t(waiting || !slice ? "quick.slicing" : "done.gcode"), variant: "primary", disabled: !ready,
      onClick: () => confirmPrinter(store, () => download(ready.gcode, `${name}.gcode`, "text/x.gcode"), () => { editing = true; services.rerender(); }) });
    get.dataset.role = "plate-gcode";
    actions.append(get);
  }
  const mf = Button({ label: t("quick.3mf"), variant: slice?.state === "fallback" ? "primary" : "secondary", disabled: saving, onClick: async () => {
    saving = true;
    services.rerender();
    try {
      download(await services.engine.call("plate_export", { items: plate, profile: engineProfile(s) }), `${name}.3mf`, "model/3mf");
    } catch (e) {
      if (!(e instanceof Cancelled)) messages = [t("done.failed", { reason: e.message })];
    }
    saving = false;
    services.rerender();
  } });
  mf.dataset.role = "plate-3mf";
  actions.append(mf);
  body.append(actions, notes() ?? "", slice?.state === "fallback" ? h("p", { class: "ui-hint", dataset: { role: "plate-no-gcode" } }, t("quick.noGcode.failed")) : "",
    toPrinter({ store, services, gcode: ready?.gcode ?? null, waiting, name }),
    h("ul", { class: "plate-parts", dataset: { role: "plate-list" } }, here.map((p) => h("li", {}, picture(p),
      h("div", { class: "plate-part__name" }, h("b", { title: p.name }, p.name),
        h("span", {}, t("plate.line", { goal: t(`setup.goal.${p.plan.goal}`), lies: t(liesKey(p.plan.option.up)), g: Math.max(1, Math.round(p.plan.option.total_g)) })))))),
    h("div", { class: "row" }, Button({ label: t("plate.change"), variant: "ghost", onClick: () => { editing = true; services.rerender(); } })));
  layersBar({ stage, services }, { key: `plate|${plateKey(plate)}`, gcode: ready?.gcode ?? null, waiting,
    lines: () => services.engine.call("plate_lines", { items: plate, profile: engineProfile(s) }) });
}

registerStep("plate", {
  render(ctx) {
    const { body, stage, store, go, services } = ctx;
    shared = { store, go, services };
    if (!store.get().catalog?.printers) { body.append(h("p", { class: "hint step-loading" }, t("setup.loading"))); return; }
    draw(store, services);
    if (!planned(store.get())) hideLayers(services);
    if (reading) {
      body.append(h("div", { class: "sim-running", role: "status", dataset: { role: "plate-reading" } }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("plate.reading", reading))));
      return;
    }
    if (run) {
      run.card = ProgressCard({ title: run.name ? t("plate.running", { n: run.n, total: run.total, name: run.name }) : t("quick.running"),
        stages: [t("plate.stage.plan"), t("plate.stage.place")], onCancel: () => services.engine.cancel() });
      run.show();
      stage.append(h("div", { class: "analyse-progress" }, run.card));
      body.append(h("p", { class: "ui-hint" }, t("plate.runningNote")));
      return;
    }
    if (!parts.length) { // the page was reloaded here, or no file could be read
      body.append(notes() ?? "", h("p", {}, t("plate.empty")), Button({ label: t("plate.pick"), variant: "primary", onClick: () => go("part") }));
      return;
    }
    if (planned(store.get())) result(ctx);
    else choices(ctx);
  },
  next({ store }) {
    const s = store.get();
    if (run || reading || !parts.length || !s.catalog?.printers || planned(s)) return null;
    const goals = GOALS.includes(s.goal) || parts.every((p) => p.goal);
    const needs = !setupOf(s).printer ? "step.setup.needPrinter" : !goals ? "quick.needGoal" : helpOpen(s) ? "quick.help.needAnswers" : null;
    return { label: t(needs ?? "plate.make"), disabled: Boolean(needs), role: "plate-make", run: () => make(store, shared.services) };
  },
  back({ store, services }) {
    if (run || reading) return null;
    return planned(store.get()) ? () => { editing = true; services.rerender(); } : () => shared.go("part");
  },
  leave({ services }) {
    drawn = null;
    hideLayers(services);
    services.stage.setBed([256, 256]); // the other steps' usual bed
  },
});
