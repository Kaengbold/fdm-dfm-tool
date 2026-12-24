// Quick print (T-773): a model in, a goal, one optional question, a file out. The engine (api.quick_print) picks one
// good enough way to print; for strength it tries likely loads instead of asking for them, and only when the answer
// depends on where the part is held it asks that one thing. Then our checks run: their safe slicer fixes (supports,
// brim, slower bridges) go in by themselves, and what they can't fix stops the flow with "needs a closer look".
// Nothing here is a strength check, so no safety number is shown. "Fine-tune" goes on in the detailed check with
// everything filled in. With "Small changes are OK" (T-776) small cuts the check asks for go into the model by themselves,
// and bigger ones (a rib in the weak corner) are shown and asked about (api.quick_design, quickedits.js).
import * as THREE from "three";
import { h, uid } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { ChoiceCards, SegmentedControl } from "../ui/choice.js";
import { ToggleChip } from "../ui/chip.js";
import { Disclosure } from "../ui/disclosure.js";
import { ProgressCard } from "../ui/progress.js";
import { Select } from "../ui/select.js";
import { openModal } from "../ui/overlay.js";
import { registerStep } from "../shell.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { defaultNozzles, facesArg, optimizeArgs, orderedMaterials, printerNozzles } from "./args.js";
import { DEPENDS as ANALYSE_DEPENDS } from "./analyse.js";
import { currentCheck, downloadGcode, export3mf, minutes, prepareGcode, settingRows } from "./done.js";
import { describe } from "./holds.js";
import { simProfile } from "./simulate.js";
import { formatLayerHeight } from "./format.js";
import { answered, environmentOf, QUESTIONS, suggestMaterial } from "./materialhelp.js";
import { putEdits, restoreBase } from "./quickedits.js";
import { hideLayers, layersBar } from "./printlayers.js";
import { toPrinter } from "./toprinter.js";
import { changeRows, gcodeMinutes, lastSetup, liesKey, rememberSetup, safeFixes, stoppers, whyBetter, whyLine } from "./quicklogic.js";

export const DEPENDS = ["model", "profile", "goal", "environment", "quick"];
export const GOALS = ["strong", "quality", "light", "fast"];
const UNKNOWN = "?"; // the material list's "I don't know"
const CARRY = ["unsure", "nothing", "light", "heavy"];
// The engine's progress texts → the card's stages.
const STAGES = ["loads", "walls", "settings", "check", "design"];
const STAGE_OF = [["Finding likely loads", "loads"], ["Trying likely loads", "loads"], ["Trying walls", "walls"], ["Finding orientations", "settings"],
  ["Measuring support", "settings"], ["Picking options", "settings"]];

let run = null; // {started, done, share, stages, card, timer} while the engine works
let ask = null; // {key, guesses} while the user has to say where the part is held
let editing = false; // the choices again although a result is there
let error = null;
let gcode = null; // {key, state: slicing | ready | fallback, reason, minutes} for the shown result
let saving = null; // the text while a file is being made
let confirmed = null; // the printer, nozzle and filament the user said yes to
let wired = false;
let markers = [];
let help = null; // {answers, have}: the material questions while they are open (T-775)
let moreOpen = false; // "More choices" stays open across re-renders
let shownOffer = null; // the offered change that shows on the part now
let detailsOpen = false; // "Show details" stays open across re-renders
let compared = null; // {key, rows | null while working, error}: the goals side by side for these choices
let shared = null; // the page's services, for the button in the panel's foot

const depsKey = (store) => JSON.stringify(store.deps(...DEPENDS));
const fresh = (store) => {
  const r = store.result("quick");
  // Another option chosen in the detailed check: the numbers here would no longer be the file's.
  return r && !store.isStale("quick") && JSON.stringify(r.option) === JSON.stringify(store.get().option) ? r : null;
};
const asking = (store) => Boolean(ask && ask.key === depsKey(store) && !run);

/** What Quick print prints with: the user's picks, else what was used last time, else PLA and the usual nozzle. */
export function setupOf(s) {
  const last = lastSetup(s.catalog);
  const printer = s.profile?.printer || last.printer || null;
  const sizes = printerNozzles(s.catalog, printer);
  const usual = defaultNozzles(s.catalog, printer)[0] ?? "0.4";
  const want = String(s.profile?.nozzle || (printer === last.printer && last.nozzle) || usual);
  return { printer, material: s.profile?.material || last.material || "pla", nozzle: sizes.includes(want) ? want : usual };
}
const nameOf = (s, kind, id) => s.catalog?.[kind]?.[id]?.name ?? id;

/** Work it out: orientation and settings, then the checks, then the G-code in the background. */
async function make(store, services) {
  if (run) return;
  const s0 = store.get();
  const setup = setupOf(s0);
  if (!setup.printer) return;
  store.set({ profile: { ...s0.profile, ...setup, nozzles: s0.profile?.nozzles ?? [] } }, { undoable: false });
  rememberSetup(setup);
  const s = store.get();
  const change = s.change !== "slicer";
  const strength = (s.goal === "strong" && s.carry !== "nothing") || s.carry === "heavy";
  const me = { started: performance.now(), done: 0, share: 0, stages: STAGES.filter((k) => (strength || !["loads", "walls"].includes(k)) && (change || k !== "design")), card: null };
  run = me;
  ask = null;
  error = null;
  editing = false;
  gcode = null;
  shownOffer = null;
  const show = () => me.card?.set({ done: me.done, share: me.share, elapsed: (performance.now() - me.started) / 1000 });
  me.show = show;
  me.timer = setInterval(show, 500);
  const at = (stage) => { me.done = Math.max(me.done, me.stages.indexOf(stage)); };
  services.onProgress = (fraction, text) => {
    if (run !== me) return;
    const hit = STAGE_OF.find(([prefix]) => text?.startsWith(prefix));
    if (hit) at(hit[1]);
    if (me.done < me.stages.length - 1) me.share = Math.max(me.share, 0.85 * (fraction ?? 0));
    show();
  };
  services.preparePicker?.();
  services.rerender();
  try {
    await restoreBase(store, services); // changes made for the last choices go first
    if (run !== me) return;
    const { constant_load: _c, repeated_load: _r, uses: _u, ...conditions } = optimizeArgs({ ...s, noLoads: true }).profile;
    const r = await services.engine.call("quick_print", { goal: s.goal, carry: s.carry, hold: s.quickHold, faces: facesArg(s),
      profile: { ...conditions, ...setup } });
    if (run !== me) return;
    if (r.ask) {
      ask = { key: depsKey(store), guesses: r.guesses };
      return;
    }
    at("check");
    me.share = 0.9;
    show();
    // Only the slicer settings of this plan: leftovers of an earlier look at this part would change the file.
    store.set({ option: r.option, exportOff: [], pauses: [], boxes: [], copies: 1, pending: [], accepted: [] }, { undoable: false });
    const { check } = await currentCheck(store, services);
    if (run !== me) return;
    const { as_it_came: came } = await services.engine.call("quick_compare", { profile: { ...conditions, ...setup }, goals: [] });
    if (run !== me) return;
    let out = { option: r.option, strength: r.strength, result: r.result, check, came, changes: null, on: [], refused: [] };
    if (change) {
      at("design");
      show();
      const d = await services.engine.call("quick_design", { up: r.option.up, profile: simProfile(store.get(), r.option), findings: check.findings, weak: r.strength?.weak ?? null });
      if (run !== me) return;
      const slim = (list) => list.map((e) => ({ ...e, mesh: new Float32Array(new Uint8Array(e.mesh).slice().buffer) }));
      out = { ...out, changes: { small: slim(d.small), offers: slim(d.offers), hold: r.strength?.hold?.regions ?? [] } };
      out = await withChanges(store, services, out, d.small.map((e) => e.id));
      // A change nobody asked for must never leave the part worse off: then the part stays as it was.
      if (stoppers(out.check.findings).list.length > stoppers(check.findings).list.length) out = await withChanges(store, services, out, []);
      if (run !== me) return;
    }
    store.setResult("quick", out, store.deps(...DEPENDS));
  } catch (e) {
    if (run === me && !(e instanceof Cancelled)) error = e.message;
  } finally {
    clearInterval(me.timer);
    if (run === me) {
      run = null;
      services.onProgress = null;
      services.preparePicker?.();
      services.rerender();
    }
  }
  if (fresh(store)) slice(store, services);
}

/** ``r`` with exactly the design changes ``ids`` on the part, checked again. */
async function withChanges(store, services, r, ids) {
  const all = [...r.changes.small, ...r.changes.offers];
  const put = await putEdits(store, services, all.filter((e) => ids.includes(e.id)), r.changes.hold);
  if (put.regions) regionInfo = put.regions;
  const { check } = await currentCheck(store, services);
  const strength = r.strength?.hold ? { ...r.strength, hold: { ...r.strength.hold, regions: put.hold } } : r.strength;
  return { ...r, strength, check, on: put.made, refused: ids.filter((id) => !put.made.includes(id)) };
}

/** The user adds or takes back a design change on the finished plan. */
function setChanges(store, services, ids) {
  const r = fresh(store);
  if (!r || saving) return;
  shownOffer = null;
  services.stage.clearGhosts();
  gcode = null;
  save(t("quick.changes.working"), async () => {
    const out = await withChanges(store, services, r, ids);
    store.setResult("quick", out, store.deps(...DEPENDS));
  }, services).then(() => { if (fresh(store)) slice(store, services); });
}

/** The G-code early, in the background: its real print time shows, and the download is instant. */
async function slice(store, services) {
  const mine = { key: depsKey(store), state: "slicing" };
  gcode = mine;
  services.rerender();
  try {
    const res = await prepareGcode(store, services);
    if (gcode !== mine) return;
    Object.assign(mine, res?.state === "ready" ? { state: "ready", minutes: gcodeMinutes(res.gcode), text: res.gcode } : { state: "fallback", reason: res?.reason });
  } catch {
    if (gcode === mine) Object.assign(mine, { state: "fallback", reason: "failed" });
  }
  services.rerender();
}

async function save(text, fn, services) {
  if (saving) return;
  saving = text;
  error = null;
  services.rerender();
  try {
    await fn();
  } catch (e) {
    if (!(e instanceof Cancelled)) error = t("done.failed", { reason: e.message });
  } finally {
    saving = null;
    services.rerender();
  }
}

/** ``yes`` after one look at what the G-code is for: G-code for another printer can crash it. ``no``: change it. */
export function confirmPrinter(store, yes, no) {
  const s = store.get();
  const p = s.profile;
  const what = JSON.stringify([p.printer, p.nozzle, p.material]);
  const go = () => { confirmed = what; yes(); };
  if (confirmed === what) { go(); return; }
  openModal({ title: t("quick.confirm.title"),
    body: h("div", { class: "quick-confirm" },
      h("dl", {}, h("dt", {}, t("setup.printer")), h("dd", {}, nameOf(s, "printers", p.printer)),
        h("dt", {}, t("setup.nozzle")), h("dd", {}, t("setup.nozzleMm", { size: p.nozzle })),
        h("dt", {}, t("setup.material")), h("dd", {}, nameOf(s, "materials", p.material))),
      h("p", {}, t("quick.confirm.text"))),
    actions: [{ label: t("quick.confirm.no"), variant: "ghost", onClick: no },
      { label: t("quick.confirm.yes"), variant: "primary", onClick: go }] });
}

/** On in the detailed check: this plan as its option, the hold when we know it, and the loads still to say. */
function fineTune(store, go) {
  const s = store.get();
  const r = store.result("quick");
  const strong = s.goal === "strong";
  const hold = r.strength?.hold;
  const holds = strong && hold && (hold.kind === "picked" || hold.sure || s.quickHold?.guess != null)
    ? hold.regions.map((region) => {
      const info = regionInfo?.[region];
      const { name, size } = info ? describe({ kind: "face", info }) : { name: t("holds.sideFace"), size: "" };
      return { id: uid("hold"), region, edge: null, edgeKind: null, kind: hold.kind === "holes" ? "hole" : "face",
        type: hold.kind === "holes" ? "screw" : "clamped", name, size, point: info?.centroid ?? null, area: info?.area_mm2 ?? 0 };
    }) : [];
  store.set({ mode: "optimize", holds: s.holds.length ? s.holds : holds, visited: ["part", "quick", "setup", "analyse", "options"] }, { undoable: false });
  store.setResult("optimize", r.result, store.deps(...ANALYSE_DEPENDS));
  store.set({ optimized: Date.now() }, { undoable: false });
  go("setup");
}
let regionInfo = null; // the picker's face list, kept from the moment the user was asked

// ---------- the three faces of the panel ----------

/** The material questions, and the answer as soon as they are all answered: it goes into the choice right away. */
function materialHelp({ store, services }, setup, patch) {
  const s = store.get();
  const suggest = () => (answered(help.answers) ? suggestMaterial(s.catalog, setup.printer, help.answers, help.have) : null);
  const use = (id) => patch({ profile: { ...s.profile, printer: setup.printer, material: id }, environment: environmentOf(help.answers) });
  const changed = () => { const r = suggest(); if (r) use(r.best.id); else services.rerender(); };
  const question = (q) => {
    const el = SegmentedControl({ label: t(`quick.help.${q}`), value: help.answers[q], options: QUESTIONS[q].map((a) => ({ value: a, label: t(`quick.help.${q}.${a}`) })),
      onChange: (a) => { help.answers[q] = a; changed(); } });
    el.querySelectorAll("[role=radio]").forEach((x) => { x.dataset.focusKey = `quick-help-${q}-${x.dataset.value}`; });
    return h("div", { class: "step-field" }, h("div", { class: "step-sub" }, t(`quick.help.${q}`)), el, q === "heat" ? h("p", { class: "ui-hint" }, t("quick.help.heat.hint")) : null);
  };
  const chips = h("div", { class: "step-chips" }, orderedMaterials(s.catalog).map((m) => {
    const el = ToggleChip({ label: m.name ?? m.id, pressed: help.have.includes(m.id),
      onChange: (on) => { help.have = on ? [...help.have, m.id] : help.have.filter((id) => id !== m.id); changed(); } });
    el.dataset.focusKey = `quick-help-have-${m.id}`;
    return el;
  }));
  const r = suggest();
  const picked = r && [r.best, r.second].find((m) => m?.id === setup.material);
  const other = picked && [r.best, r.second].find((m) => m && m !== picked);
  const answer = picked ? h("div", { class: "quick-verdict is-ok", role: "status", dataset: { role: "quick-help-answer" } },
    h("b", {}, t("quick.help.pick", { material: picked.name })),
    h("p", {}, [...picked.reasons.map((k) => t(`quick.help.why.${k}`)), picked.warps && t("quick.help.warps"),
      r.mustBuy && t("quick.help.mustBuy")].filter(Boolean).join(" ")),
    other ? h("button", { type: "button", class: "ui-link", onclick: () => use(other.id) }, t("quick.help.second", { material: other.name })) : null)
    : answered(help.answers) && !r ? h("div", { class: "quick-verdict is-warn", role: "status" }, h("p", {}, t("quick.help.none"))) : null;
  return h("div", { class: "quick-help", dataset: { role: "quick-help" } }, h("b", {}, t("quick.help.title")), Object.keys(QUESTIONS).map(question),
    h("div", { class: "step-field" }, h("div", { class: "step-sub" }, t("quick.help.have")), chips), answer,
    h("button", { type: "button", class: "ui-link", onclick: () => { help = null; services.rerender(); } }, t("quick.help.close")));
}
export const helpOpen = (s) => Boolean(help && !(answered(help.answers) && suggestMaterial(s.catalog, setupOf(s).printer, help.answers, help.have)));

/** "Print it with": printer, filament (with the questions for "I don't know") and nozzle, also for a plate of parts. */
export function setupFields({ store, services }, patch, title = t("quick.with")) {
  const s = store.get();
  const catalog = s.catalog;
  const setup = setupOf(s);
  const printer = Select({ label: t("setup.printer"), placeholder: t("setup.pickPrinter"), value: setup.printer ?? "", decideLater: false, clearable: false, searchable: true,
    options: Object.entries(catalog.printers).map(([id, p]) => ({ value: id, label: p.name ?? id })),
    onChange: (id) => patch({ profile: { ...s.profile, printer: id, nozzle: "", nozzles: defaultNozzles(catalog, id) } }) });
  const material = Select({ label: t("setup.material"), value: setup.material, decideLater: false, clearable: false, searchable: true,
    options: [{ value: UNKNOWN, label: t("quick.help.open") }, ...orderedMaterials(catalog).map((m) => ({ value: m.id, label: m.name ?? m.id, badge: m.owned ? t("setup.owned") : null }))],
    onChange: (id) => {
      if (id !== UNKNOWN) { help = null; patch({ profile: { ...s.profile, printer: setup.printer, material: id } }); return; }
      help = { answers: {}, have: [...(catalog.owned ?? [])] };
      services.rerender();
    } });
  if (helpOpen(s)) material.value = UNKNOWN;
  const nozzle = Select({ label: t("setup.nozzle"), value: setup.nozzle, decideLater: false, clearable: false, searchable: false,
    options: printerNozzles(catalog, setup.printer).map((size) => ({ value: size, label: t("setup.nozzleMm", { size }) })),
    onChange: (size) => patch({ profile: { ...s.profile, printer: setup.printer, nozzle: size } }) });
  for (const [el, key] of [[printer, "printer"], [material, "material"], [nozzle, "nozzle"]]) {
    el.dataset.role = `quick-${key}`;
    el.querySelector(".ui-select__button")?.setAttribute("data-focus-key", `quick-${key}`);
  }
  const field = (label, el) => h("div", { class: "step-field" }, h("div", { class: "step-sub" }, label), el);
  return h("div", { class: "step-group" }, h("div", { class: "ui-label" }, title),
    field(t("setup.printer"), printer),
    h("div", { class: "step-row-two" }, field(t("setup.material"), material), field(t("setup.nozzle"), nozzle)),
    help ? materialHelp({ store, services }, setup, patch) : null);
}

function choices({ body, store, services, openRoute, go }) {
  const s = store.get();
  const patch = (p) => { editing = editing || Boolean(fresh(store)); store.set(p, { undoable: false }); };
  const goal = GOALS.includes(s.goal) ? s.goal : null;
  const cards = ChoiceCards({ label: t("setup.goal"), columns: 2, value: goal,
    options: GOALS.map((g) => ({ value: g, title: t(`setup.goal.${g}`), line: t(`quick.goal.${g}.line`) })),
    onChange: (g) => patch({ goal: g, quickHold: null }) });
  cards.classList.add("step-goal-cards");
  cards.querySelectorAll("[role=radio]").forEach((el) => { el.dataset.focusKey = `quick-goal-${el.dataset.value}`; });
  const strong = s.goal === "strong";
  const carry = SegmentedControl({ label: t("quick.carry"), value: s.carry, options: CARRY.map((c) => ({ value: c, label: t(`quick.carry.${c}`) })),
    onChange: (c) => patch({ carry: c, quickHold: null }) });
  carry.querySelectorAll("[role=radio]").forEach((el) => { el.dataset.focusKey = `quick-carry-${el.dataset.value}`; });

  const mayChange = s.change === "slicer" ? "slicer" : "both";
  const change = SegmentedControl({ label: t("quick.change.ask"), value: mayChange, options: ["slicer", "both"].map((c) => ({ value: c, label: t(`quick.change.${c}`) })),
    onChange: (c) => patch({ change: c }) });
  change.dataset.role = "quick-may-change";
  change.querySelectorAll("[role=radio]").forEach((el) => { el.dataset.focusKey = `quick-change-${el.dataset.value}`; });
  const more = Disclosure({ label: t("quick.more"), summary: t(`quick.more.${mayChange}`), open: moreOpen, onToggle: (on) => { moreOpen = on; },
    content: h("div", { class: "step-group" }, h("div", { class: "ui-label" }, t("quick.change.ask")), change, h("p", { class: "ui-hint" }, t(`quick.change.${mayChange}.line`)),
      strong ? null : [h("div", { class: "ui-label" }, t("quick.carry")), carry],
      h("p", { class: "ui-hint" }, t("quick.unlisted"), " ", h("button", { type: "button", class: "ui-link", onclick: () => openRoute("settings") }, t("quick.toSettings")))) });
  more.dataset.role = "quick-more";

  body.append(
    h("div", { class: "step-group" }, h("div", { class: "ui-label" }, t("setup.goal")), cards),
    ...(strong ? [h("div", { class: "step-group" }, h("div", { class: "ui-label" }, t("quick.carry")), carry)] : []), // only Strong turns on it
    setupFields({ store, services }, patch),
    h("p", { class: "ui-hint" }, h("button", { type: "button", class: "ui-link", dataset: { role: "quick-more-parts" }, onclick: () => pickMore({ store, go, services }) }, t("quick.moreParts"))), more);
  if (error) body.append(h("p", { class: "drop-error", role: "alert" }, t("quick.failed", { reason: error })));
}

/** More files beside this part: on to a plate of several (plate.js). */
function pickMore({ store, go, services }) {
  const input = h("input", { type: "file", multiple: true, accept: ".stl,.3mf,.step,.stp" });
  input.addEventListener("change", async () => {
    const more = await Promise.all([...input.files].map(async (f) => ({ name: f.name, bytes: new Uint8Array(await f.arrayBuffer()) })));
    const { name, bytes, faceIds } = services.getPart();
    const { openPlate } = await import("./plate.js");
    if (more.length) openPlate([{ name: name.replace(/\.[^.]+$/, ".stl"), bytes, faceIds }, ...more], { store, go, services });
  });
  input.click();
}

function holdQuestion({ body, stage, store, services }) {
  const answer = (hold) => { store.set({ quickHold: hold }, { undoable: false }); make(store, services); };
  regionInfo = services.picker.data?.regions ?? regionInfo;
  const blue = new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue("--ov-hold").trim() || "#2563EB");
  const guessed = new Set(ask.guesses.flatMap((g) => g.regions));
  if (services.picker.data) services.picker.setRegionColors((r) => (guessed.has(r) ? blue : null));
  stage.append(h("div", { class: "stage-pill" }, t("quick.ask.pill")));
  markers = ask.guesses.map((g, i) => {
    const el = h("button", { type: "button", class: "hold-marker quick-marker", "aria-label": t("quick.ask.spot", { n: i + 1 }), onclick: () => answer({ guess: g.id }) }, String(i + 1));
    stage.append(el);
    return { el, point: g.point };
  });
  requestAnimationFrame(() => placeMarkers(services));
  const list = h("div", { class: "quick-holds" }, ask.guesses.map((g, i) => {
    const info = services.picker.data?.regions[g.regions[0]];
    const what = g.kind === "holes" ? t("quick.ask.holes", { count: g.regions.length }) : info ? describe({ kind: "face", info }).name : t("quick.ask.face");
    const el = Button({ label: t("quick.ask.option", { n: i + 1, what }), variant: "secondary", onClick: () => answer({ guess: g.id }) });
    el.addEventListener("mouseenter", () => services.picker.showFeature(info ? { kind: "face", region: g.regions[0], info, point: info.centroid } : null));
    el.addEventListener("mouseleave", () => services.picker.showFeature(null));
    return el;
  }));
  body.append(h("div", { class: "step-group", dataset: { role: "quick-ask" } }, h("h2", { class: "quick-title" }, t("quick.ask.title")),
    h("p", {}, t("quick.ask.why")), list,
    Button({ label: t("quick.ask.unknown"), variant: "ghost", onClick: () => answer({ any: true }) })),
    h("p", { class: "ui-hint" }, h("button", { type: "button", class: "ui-link", onclick: () => { ask = null; services.preparePicker?.(); services.rerender(); } }, t("quick.back"))));
}

/** What was changed on the model, each with Undo, and the bigger changes to say yes or no to. */
function changesView(store, services, r) {
  if (!r.changes) return [];
  const busy = Boolean(saving);
  const isOn = (row) => row.ids.some((id) => r.on.includes(id));
  const toggle = (row, on) => setChanges(store, services, on ? [...r.on, ...row.ids] : r.on.filter((id) => !row.ids.includes(id)));
  const small = changeRows(r.changes.small).filter((row) => !row.ids.every((id) => r.refused.includes(id)));
  const offers = changeRows(r.changes.offers);
  const button = (label, onClick, role) => { const el = Button({ label, variant: "secondary", size: "small", disabled: busy, onClick }); el.dataset.role = role; return el; };
  const show = (row) => {
    shownOffer = shownOffer === row.key ? null : row.key;
    services.stage.clearGhosts();
    if (shownOffer) services.stage.showGhosts(r.changes.offers.filter((e) => row.ids.includes(e.id)));
    services.rerender();
  };
  const out = [];
  if (small.length) out.push(h("section", { class: "quick-changes", dataset: { role: "quick-small" } }, h("h2", { class: "quick-title" }, t("quick.changes.title")),
    small.map((row) => h("div", { class: ["quick-row", !isOn(row) && "is-off"] }, h("span", {}, t(row.text)),
      button(t(isOn(row) ? "quick.changes.undo" : "quick.changes.redo"), () => toggle(row, !isOn(row)), "quick-small-toggle")))));
  for (const row of offers) {
    const on = isOn(row);
    const failed = row.ids.every((id) => r.refused.includes(id));
    out.push(h("section", { class: ["quick-offer", on && "is-on"], dataset: { role: "quick-offer" } }, h("h2", { class: "quick-title" }, row.title),
      h("p", {}, failed ? t("quick.offer.failed") : on ? t("quick.offer.added") : row.line),
      failed ? null : h("div", { class: "row" },
        on ? button(t("quick.offer.remove"), () => toggle(row, false), "quick-offer-remove")
          : [button(t(shownOffer === row.key ? "quick.offer.hide" : "quick.offer.show"), () => show(row), "quick-offer-show"), button(t("quick.offer.add"), () => toggle(row, true), "quick-offer-add")])));
  }
  return out;
}

/** The four goals next to each other, worked out when the user asks: time and plastic decide between them. */
function compareView({ store, services }, r) {
  const s = store.get();
  const p = s.profile;
  const key = JSON.stringify([store.deps("model", "profile", "environment"), s.carry, s.quickHold]);
  const mine = compared?.key === key ? compared : null;
  const start = async () => {
    const me = compared = { key, rows: null, error: null };
    services.rerender();
    try {
      const { constant_load: _c, repeated_load: _r, uses: _u, ...conditions } = optimizeArgs({ ...s, noLoads: true }).profile;
      me.rows = (await services.engine.call("quick_compare", { profile: { ...conditions, printer: p.printer, material: p.material, nozzle: p.nozzle },
        carry: s.carry, hold: s.quickHold, faces: facesArg(s), goals: GOALS.filter((g) => g !== s.goal) })).goals;
    } catch (e) {
      if (e instanceof Cancelled) { if (compared === me) compared = null; } else me.error = e.message;
    }
    services.rerender();
  };
  if (!mine) {
    const el = Button({ label: t("quick.compare.open"), variant: "ghost", size: "small", disabled: Boolean(saving), onClick: start });
    el.dataset.role = "quick-compare";
    return el;
  }
  if (mine.error) return h("p", { class: "drop-error", role: "alert" }, t("quick.failed", { reason: mine.error }));
  if (!mine.rows) return h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("quick.compare.working")));
  const rows = { ...mine.rows, [s.goal]: r.option };
  const cells = (o) => [h("td", { class: "num" }, minutes(o.minutes)), h("td", { class: "num" }, t("quick.grams", { g: Math.max(1, Math.round(o.total_g)) }))];
  const use = (g) => { store.set({ goal: g, quickHold: null }, { undoable: false }); make(store, services); };
  return h("table", { class: "quick-table", dataset: { role: "quick-compare-table" } }, h("caption", { class: "ui-label" }, t("quick.compare.title")),
    h("thead", {}, h("tr", {}, h("th", {}), h("th", { scope: "col" }, t("done.sum.time")), h("th", { scope: "col" }, t("done.sum.plastic")), h("th", {}))),
    h("tbody", {}, GOALS.map((g) => h("tr", { class: g === s.goal && "is-on" }, h("th", { scope: "row" }, t(`setup.goal.${g}`)), cells(rows[g]),
      h("td", {}, g === s.goal ? t("quick.compare.yours") : h("button", { type: "button", class: "ui-link", "aria-label": t("quick.compare.useOf", { goal: t(`setup.goal.${g}`) }), onclick: () => use(g) }, t("quick.compare.use"))))),
      r.came ? h("tr", { class: "is-came" }, h("th", { scope: "row" }, t("quick.compare.came")), cells(r.came), h("td", {})) : null));
}

function resultView({ body, stage, store, go, services }, r) {
  const s = store.get();
  const o = r.option;
  const material = s.catalog?.materials?.[o.material];
  const stop = stoppers(r.check.findings);
  const ready = gcode?.state === "ready" ? gcode : null;
  const slicing = gcode?.state === "slicing";
  const noGcode = gcode?.state === "fallback";
  const cell = (label, value, role) => h("div", { class: "done-cell", dataset: role ? { role } : {} }, h("span", {}, label), h("b", {}, value));
  body.append(h("div", { class: ["quick-verdict", stop.list.length ? "is-warn" : "is-ok"], role: "status", dataset: { role: "quick-verdict" } },
    h("h2", { class: "quick-title" }, t(stop.list.length ? "quick.look.title" : "quick.ready")),
    stop.list.length ? h("ul", {}, stop.list.map((x) => h("li", {}, x))) : null,
    whyBetter(o, r.came, r.strength).map((m) => h("p", { class: "quick-better" }, h("b", {}, t(m.key, m.params)))),
    h("p", {}, t(whyLine(s.goal, r.strength)))));

  const time = ready?.minutes ?? o.minutes;
  body.append(h("div", { class: "done-grid quick-grid" },
    cell(t("done.sum.time"), ready?.minutes != null ? minutes(time) : t("quick.about", { time: minutes(time) }), "quick-time"),
    cell(t("done.sum.plastic"), t("quick.grams", { g: Math.max(1, Math.round(o.total_g)) })),
    cell(t("quick.lies"), t(liesKey(o.up)))));
  const fixes = safeFixes(settingRows(s, r.check));
  if (fixes.length) body.append(h("p", { dataset: { role: "quick-fixes" } }, t("quick.fixes", { list: fixes.map((k) => t(k)) })));

  body.append(...changesView(store, services, r));

  const line = (label, value) => [h("dt", {}, label), h("dd", {}, value)];
  const details = Disclosure({ label: t("quick.details"), open: detailsOpen, onToggle: (yes) => { detailsOpen = yes; },
    content: h("div", { class: "step-group" }, h("dl", { class: "quick-details" },
      line(t("quick.details.layer"), t("quick.details.mm", { mm: formatLayerHeight(o.layer_height) })), line(t("quick.details.walls"), String(o.walls)),
      line(t("quick.details.infill"), t("quick.details.percent", { value: Math.round((o.infill ?? 0) * 100) })),
      line(t("setup.material"), `${material?.name ?? o.material} · ${t("setup.nozzleMm", { size: o.nozzle })}`))) });
  details.dataset.role = "quick-details";
  const again = () => { editing = true; services.preparePicker?.(); services.rerender(); };
  body.append(h("p", { class: "ui-hint" }, t((material?.heat_limit_c ?? 0) >= 80 ? "quick.material.warm" : "quick.material.cool", { material: material?.name ?? o.material, limit: Math.round(material?.heat_limit_c ?? 50) }), " ",
    h("button", { type: "button", class: "ui-link", onclick: again }, t("quick.change"))));

  const actions = h("div", { class: "quick-actions" });
  const detail = Button({ label: t(stop.list.length ? "quick.look.go" : "quick.tune"), variant: stop.list.length ? "primary" : "ghost", onClick: () => fineTune(store, go) });
  detail.dataset.role = "quick-tune";
  if (stop.list.length) actions.append(detail);
  if (!stop.noFile) {
    if (!noGcode) {
      const get = Button({ label: t(slicing ? "quick.slicing" : stop.list.length ? "quick.gcodeAnyway" : "done.gcode"), variant: stop.list.length ? "secondary" : "primary",
        disabled: slicing || Boolean(saving), onClick: () => confirmPrinter(store, () => save(t("done.slicing"), () => downloadGcode(store, services), services), () => { editing = true; services.rerender(); }) });
      get.dataset.role = "quick-gcode";
      actions.append(get);
    }
    const mf = Button({ label: t("quick.3mf"), variant: noGcode && !stop.list.length ? "primary" : "secondary", disabled: Boolean(saving),
      onClick: () => save(t("done.exporting"), () => export3mf(store, services), services) });
    mf.dataset.role = "quick-3mf";
    actions.append(mf);
  }
  if (!stop.list.length) actions.append(detail);
  body.append(actions);
  if (noGcode && !stop.noFile) body.append(h("p", { class: "ui-hint", dataset: { role: "quick-no-gcode" } }, t(`quick.noGcode.${["too_big", "no_profile"].includes(gcode.reason) ? gcode.reason : "failed"}`)));
  if (saving) body.append(h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, saving)));
  if (error) body.append(h("p", { class: "drop-error", role: "alert" }, error));
  if (!stop.noFile) body.append(toPrinter({ store, services, gcode: ready?.text ?? null, waiting: slicing }));
  body.append(details, compareView({ store, services }, r));
  const settings = Object.fromEntries(settingRows(s, r.check).map((x) => [x.key, x.value]));
  layersBar({ stage, services }, { key: `${depsKey(store)}|${JSON.stringify(settings)}|${r.on.join()}`, up: o.up, profile: simProfile(s, o), settings, gcode: ready?.text ?? null, waiting: slicing });
  body.append(h("div", { class: "row" }, Button({ label: t("quick.again"), variant: "ghost", onClick: again }),
    Button({ label: t("quick.nextPart"), variant: "ghost", onClick: () => go("part") })));
}

function placeMarkers(services) {
  for (const { el, point } of markers) {
    const host = el.parentElement?.getBoundingClientRect();
    if (!host || !point) continue;
    const p = services.picker.toClient(point);
    el.style.left = `${p.x - host.left}px`;
    el.style.top = `${p.y - host.top}px`;
  }
}

function wire(store, services) {
  if (wired) return;
  wired = true;
  shared = services;
  services.quick = { asking: () => asking(store), ready: () => Boolean(fresh(store)) && !editing && !run };
  services.picker.on("pick", (hit) => {
    if (store.get().step !== "quick" || !asking(store) || hit.region == null) return;
    regionInfo = services.picker.data?.regions ?? regionInfo;
    store.set({ quickHold: { regions: [hit.region] } }, { undoable: false });
    make(store, services);
  });
  services.stage.controls.addEventListener("change", () => placeMarkers(services));
}

registerStep("quick", {
  render(ctx) {
    const { body, stage, store, services } = ctx;
    const s = store.get();
    wire(store, services);
    markers = [];
    if (!s.catalog?.printers || !s.catalog?.materials) {
      body.append(h("p", { class: "hint step-loading" }, t("setup.loading")));
      return;
    }
    const waiting = asking(store);
    if (run || waiting || editing || !fresh(store)) hideLayers(services);
    if (!waiting) services.picker.setRegionColors(() => null);
    if (run) {
      run.card = ProgressCard({ title: t("quick.running"), stages: run.stages.map((k) => t(`quick.stage.${k}`)), onCancel: () => services.engine.cancel() });
      run.show?.();
      stage.append(h("div", { class: "analyse-progress" }, run.card));
      body.append(h("p", { class: "ui-hint" }, t("quick.runningNote")));
      return;
    }
    const r = fresh(store);
    if (waiting) holdQuestion(ctx);
    else if (r && !editing) resultView(ctx, r);
    else choices(ctx);
  },
  /** "Make my print file" in Next's spot, while the choices show. */
  next({ store }) {
    const s = store.get();
    if (run || asking(store) || (fresh(store) && !editing) || !s.catalog?.printers) return null;
    const needs = !setupOf(s).printer ? "step.setup.needPrinter" : !GOALS.includes(s.goal) ? "quick.needGoal" : helpOpen(s) ? "quick.help.needAnswers" : null;
    return { label: t(needs ?? "quick.make"), disabled: Boolean(needs), role: "quick-make", run: () => make(store, shared) };
  },
  leave({ services }) {
    markers = [];
    shownOffer = null;
    hideLayers(services);
    services.stage.clearGhosts();
    services.picker.setRegionColors(() => null);
  },
});
