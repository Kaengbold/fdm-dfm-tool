// Done step (T-562, plan §15.1, §16.9): "Your part is ready." A summary of the chosen option, the slicer changes with
// a tick per row (unticked ones stay with the user's own slicer profile), Export 3MF for the remembered slicer, the
// changed model as STL when design changes went in, Save project, Share report and Copy CAD checklist; then the extras
// (Tuned settings & G-code with Download G-code from the browser OrcaSlicer; Tolerances and Make it lighter come with
// T-570 / T-571) and More tools. The header's Export 3MF uses the same export at any step and says what goes out.
import { h, download } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { Disclosure } from "../ui/disclosure.js";
import { SegmentedControl } from "../ui/choice.js";
import { openModal, showToast } from "../ui/overlay.js";
import { registerStep } from "../shell.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { thumbnail } from "../viewport/stage.js";
import { designedSupportsOf, holdToEngine, loadToEngine, markedFaces, optimizeArgs, printShells, SLICERS, SLICER_KEY, targetSlicer } from "./args.js";
import { optionGcode, setupLine, simProfile } from "./simulate.js";
import { openTool } from "./tools.js";
import { openFix } from "./fix.js";
import { exportZones } from "./tools/zones.js";
import { formatLayerHeight, formatSafety, formatSafetyRange } from "./format.js";
import { strengthSummary } from "./strengthsummary.js";
import { openProblems } from "./fixes.js";
import { simWarpBad } from "./problems.js";

const CURA_GLOBAL_LABELS = {
  layer_height: "Layer Height",
  support_type: "Support Structure",
  brim_type: "Build Plate Adhesion Type",
  brim_width: "Brim Width",
  raft_layers: "Build Plate Adhesion Type (Raft)",
  slow_down_for_layer_cooling: "Minimum Layer Time",
};
let busy = null; // {what, text} while an export runs
let error = null;
let stepNotes = null; // {count, notes}: how the last changed STEP came out, for the design changes it was made for
let checked = null; // {key, check, design} when Done had to run the check itself
let gcodeProfiles = null; // {key, machine, process, filament}: the OrcaSlicer profiles the last G-code was sliced with
let slicerAvail = null; // null | true | false: whether the browser OrcaSlicer WASM is available
let slicerChecking = false;
let moreOpen = false; // More tools stays open across re-renders (slicer changes and checks arrive later)

function checkSlicer(services) {
  if (slicerAvail !== null || slicerChecking) return;
  slicerChecking = true;
  import("../slicer-worker.js")
    .then((m) => m.checkAvailable())
    .then((r) => { slicerAvail = Boolean(r?.available); services.rerender(); })
    .catch(() => { slicerAvail = false; services.rerender(); })
    .finally(() => { slicerChecking = false; });
}

function setTargetSlicer(v) {
  try { localStorage.setItem(SLICER_KEY, v); } catch { /* storage blocked: this visit only */ }
}

const upOf = (s) => s.option?.up ?? [0, 0, 1];
const profileOf = (s) => (s.option ? simProfile(s, s.option) : optimizeArgs(s).profile);
const baseName = (s) => (s.part?.name ?? "part").replace(/\.(stl|3mf|step|stp)$/i, "");

/** The check (and design advice) for what goes out: Problems' when it's for this part and option, else run here. */
export async function currentCheck(store, services) {
  if (store.result("check") && !store.isStale("check")) return store.result("check");
  const sim = store.isStale("simulate") ? null : store.result("simulate");
  const key = JSON.stringify(store.deps("model", "option", "profile"));
  if (checked?.key === key) return checked;
  const s = store.get();
  const check = sim?.check ?? await services.engine.call("check", { up: upOf(s), profile: profileOf(s), ...printShells(s) });
  checked = { key, check, design: null };
  return checked;
}

const LABELS = { wall_loops: "done.key.walls", sparse_infill_density: "done.key.infill", top_shell_layers: "done.key.top",
  bottom_shell_layers: "done.key.bottom", layer_height: "done.key.layer" };

/**
 * The slicer changes that go into the 3MF: the check's recommendations, overridden by the option's settings (which
 * carry the fixes confirmed in Problems), plus the thin-layer height ranges for shallow slopes. [{key, value, label, reason}].
 */
export function settingRows(state, check) {
  const rows = new Map();
  for (const r of check?.settings ?? []) rows.set(r.key, { key: r.key, value: String(r.value), label: r.label ?? r.key, reason: r.reason ?? "" });
  for (const [key, value] of Object.entries(state.option?.settings ?? {})) {
    if (key === "nozzle_diameter") continue; // the printer profile's, not a per-part setting
    const was = rows.get(key);
    rows.set(key, { key, value: String(value), label: was?.label ?? (LABELS[key] ? t(LABELS[key]) : key.replace(/_/g, " ")),
      reason: was && String(was.value) === String(value) ? was.reason : t("done.fromOption") });
  }
  const fine = fineLayers(check);
  if (fine.length) {
    rows.set("fine_layers", { key: "fine_layers", value: fine.map((f) => `${f.z0}–${f.z1} mm`).join(", "), label: t("done.key.fine"),
      reason: t("done.fineWhy", { height: formatLayerHeight(fine[0].layer_height) ?? fine[0].layer_height }) });
  }
  return [...rows.values()];
}

/** Thin layers over just the shallow slopes (shallow_slope_stairs findings' heights). */
export function fineLayers(check) {
  return (check?.findings ?? []).filter((f) => f.rule === "shallow_slope_stairs" && f.metrics?.z0 != null)
    .map((f) => ({ z0: f.metrics.z0, z1: f.metrics.z1, layer_height: f.metrics.layer_height }));
}

async function run(what, text, fn, services) {
  if (busy) return;
  busy = { what, text };
  error = null;
  services.rerender();
  try {
    await fn();
  } catch (e) {
    if (!(e instanceof Cancelled)) error = t("done.failed", { reason: e.message });
  } finally {
    busy = null;
    services.rerender();
  }
}

/** Export the 3MF for ``slicer`` with the ticked slicer changes (§15.1). */
export async function export3mf(store, services, slicer = targetSlicer()) {
  const s = store.get();
  const { check } = await currentCheck(store, services);
  const off = new Set(s.exportOff ?? []);
  const rows = settingRows(s, check);
  const on = rows.filter((r) => !off.has(r.key));
  const settings = Object.fromEntries(on.filter((r) => r.key !== "fine_layers").map((r) => [r.key, r.value]));
  const bytes = await services.engine.call("export", {
    up: upOf(s), profile: profileOf(s), settings, excluded_settings: rows.filter((r) => off.has(r.key) && r.key !== "fine_layers").map((r) => r.key),
    slicer: slicer === "prusa" ? "prusa" : slicer === "cura" ? "cura" : "orca", fine_layers: off.has("fine_layers") ? [] : fineLayers(check),
    faces: markedFaces(s), // Quality's show faces: the slicer keeps the seam off them
    // stronger zones from Make it lighter, and the zones and hidden gaps from More tools (for this orientation)
    zones: [...(s.option?.zones ?? []), ...exportZones(s)],
    copies: s.copies ?? 1, pauses: s.pauses ?? [],
    cooling: s.option?.cooling ?? null, // slower hot heights from Tuned settings
    designed_supports: designedSupportsOf(s.design),
  });
  // The below-target warning travels with the export (§16.2): in the file name, too.
  const warn = strengthSummary(store).below ? "_below_target" : "";
  download(bytes, `${baseName(s)}${warn}.3mf`, "model/3mf");
}

/** What the header's Export 3MF sends out right now, in one line (§15.1). */
export function exportSummary(store) {
  const s = store.get();
  if (!s.option) return t("done.what.noOption");
  const parts = [t("done.what.option", { setup: setupLine(s.option, s.catalog) })];
  if (s.design?.length) parts.push(t("done.what.design", { count: s.design.length }));
  if (s.pending?.length) parts.push(t("done.what.pending", { count: s.pending.length }));
  parts.push(...extrasInUse(s));
  if (store.isStale("optimize")) parts.push(t("done.what.stale"));
  if (strengthSummary(store).below) parts.push(t("done.what.below"));
  return parts.join(" ");
}

/** The More tools and Problems extras that go into the 3MF, one short phrase each. */
export function extrasInUse(s) {
  const out = [];
  const zones = exportZones(s).length;
  if (zones) out.push(t("done.what.zones", { count: zones }));
  if ((s.copies ?? 1) > 1) out.push(t("done.what.copies", { count: s.copies }));
  if (s.pauses?.length) out.push(t("done.what.pauses", { heights: s.pauses.map((z) => `${z} mm`).join(", ") }));
  const ds = designedSupportsOf(s.design).length;
  if (ds) out.push(t("done.what.designedSupports", { count: ds }));
  return out;
}

/** The header's Export 3MF: what goes out, the slicer, and the button (§15.1). */
export function openExport(store, services) {
  let slicer = targetSlicer();
  const body = h("div", { class: "done-export" },
    h("p", {}, exportSummary(store)),
    SegmentedControl({ label: t("done.slicer"), size: "small", value: slicer, options: SLICERS.map((v) => ({ value: v, label: t(`done.slicer.${v}`) })),
      onChange: (v) => { slicer = v; setTargetSlicer(v); } }));
  openModal({ title: t("done.exportTitle"), body, actions: [
    { label: t("ui.cancel"), variant: "ghost" },
    { label: t("done.export"), variant: "primary", onClick: () => { run("3mf", t("done.exporting"), () => export3mf(store, services, slicer), services); } }] });
}

/** The original STEP with the design changes made by OpenCascade (stepwrite.js, T-045 / T-529); STL stays the fallback. */
async function downloadStep(store, services) {
  const s = store.get();
  const src = services.getPart();
  const { stepWithEdits } = await import("../stepwrite.js");
  const r = await stepWithEdits(src.stepBytes, src.stepVolume, src.stepEdits);
  download(r.out, `${baseName(s)}.step`, "model/step");
  stepNotes = { count: s.design.length, notes: r.notes ?? [] };
}

/** What the last changed STEP couldn't make exactly, in words (stepfile.* messages). */
export function stepNoteLines(notes) {
  const titles = (pick) => notes.filter(pick).map((n) => n.title.replace(/ \(.*\)$/, ""));
  return [["stepfile.skipped", titles((n) => n.how === "skipped")], ["stepfile.faceted", titles((n) => n.how === "mesh")],
    ["stepfile.smaller", titles((n) => n.how !== "skipped" && n.scale != null && n.scale < 1)]]
    .filter(([, list]) => list.length).map(([key, list]) => t(key, { list }));
}

/** The part as it is now, as binary STL (the shown triangles in part coordinates). */
async function partStl(services) {
  const { stlBytes } = await import("../geometry.js");
  return stlBytes(services.stage.partTriangles());
}

/** The project file (project.js, the format agents read too): the part as it is now, its setup, loads and settings. */
async function projectText(store, services) {
  const s = store.get();
  const { writeProject, stateToProject } = await import("../project.js");
  const { check } = await currentCheck(store, services);
  const off = new Set(s.exportOff ?? []);
  const rows = settingRows(s, check).filter((r) => r.key !== "fine_layers");
  const loads = s.noLoads || s.goal === "quality" ? [] : [...s.holds.map(holdToEngine), ...s.loads.map(loadToEngine)];
  return writeProject({
    name: `${baseName(s)}.stl`, stl: await partStl(services), faceIds: s.design?.length ? null : services.getPart?.()?.faceIds,
    ...stateToProject(s, {
      profile: profileOf(s), up: upOf(s), loads, faces: markedFaces(s),
      settings: Object.fromEntries(rows.filter((r) => !off.has(r.key)).map((r) => [r.key, r.value])),
      zones: exportZones(s),
    }),
  });
}

async function shareReport(store, services) {
  const s = store.get();
  const o = s.option;
  const { reportHtml } = await import("../report.js");
  const res = await currentCheck(store, services);
  const problems = problemsLeft(store, res.check);
  const strength = strengthSummary(store);
  const off = new Set(s.exportOff ?? []);
  const sim = store.isStale("simulate") ? null : store.result("simulate");
  const project = await projectText(store, services);
  const html = reportHtml({
    title: t("done.report.title", { name: s.part.name }),
    date: new Date().toLocaleDateString(),
    setup: o ? setupLine(o, s.catalog) : s.catalog?.printers?.[s.profile.printer]?.name ?? "",
    verdict: problems.length
      ? { kind: problems.some((f) => f.severity === "problem") ? "bad" : "warn", head: t("done.report.watch", { count: problems.length }), text: t("done.report.watchText") }
      : { kind: "ok", head: t("done.ready"), text: t("done.report.okText") },
    overview: thumbnail(services.stage.partTriangles(), 480),
    orientation: { label: o?.orientation ?? t("sim.custom"), reasons: o?.reasons ?? [] },
    stats: o ? t("done.report.stats", { time: minutes(printMinutes(store)), grams: Math.round(o.total_g ?? o.part_g ?? 0) }) : "",
    problems: problems.map((f) => ({ title: f.title ?? f.short_title, severity: f.severity, picture: null, details: [f.one_liner ?? f.detail], why: f.why ?? "",
      fixes: (f.fixes ?? []).map((x) => ({ kind: t(`ui.tag.${x.domain === "geometry" ? "design" : x.domain}`), text: x.text })) })),
    strength: strength.safety != null ? { kind: strength.below ? "bad" : "ok", head: strength.below ? t("done.report.below") : t("done.report.strong"),
      safety: strength.safety, need: strength.target ?? 2, lines: [safetyLine(strength)], picture: null } : null,
    warp: sim?.warp ? { kind: sim.warp.verdict === "fine" ? "ok" : "warn", head: t(`sim.verdict.${sim.warp.verdict.replace(/ /g, "_")}`), lines: [], picture: null } : null,
    design: s.design?.length || res.design?.advice?.length
      ? { items: (s.design ?? []).map((d) => ({ title: d.title, description: "" })), advice: res.design?.advice ?? [] } : null,
    settings: settingRows(s, res.check).filter((r) => !off.has(r.key)),
    project,
    appUrl: location.href.split(/[?#]/)[0],
  });
  download(html, `${baseName(s)}_report.html`, "text/html");
}

async function cadChecklist(store, services) {
  const s = store.get();
  const res = await currentCheck(store, services);
  let advice = res.design?.advice;
  if (!advice) advice = (await services.engine.call("design", { up: upOf(s), profile: profileOf(s), findings: res.check.findings })).advice ?? [];
  const lines = advice.map((a) => `- [ ] ${a.text}`);
  const text = lines.length ? [t("done.cad.head", { name: s.part.name }), ...lines].join("\n") : t("done.cad.none");
  try {
    await navigator.clipboard.writeText(text);
    showToast({ message: lines.length ? t("done.cad.copied", { count: lines.length }) : t("done.cad.none") });
  } catch {
    openModal({ title: t("done.cad.title"), body: h("pre", { class: "done-pre" }, text), actions: [{ label: t("ui.close"), variant: "primary" }] });
  }
}

/** The slicer changes for the G-code: the same ticked ones as the 3MF (T-756), so the G-code is OrcaSlicer's stock
 * profile for this printer plus exactly the changes listed on Done. Thin layers per height can't go into a mesh slice. */
async function gcodeSettings(store, services) {
  const s = store.get();
  const { check } = await currentCheck(store, services);
  const off = new Set(s.exportOff ?? []);
  return Object.fromEntries(settingRows(s, check).filter((r) => !off.has(r.key) && r.key !== "fine_layers").map((r) => [r.key, r.value]));
}

const gcodeKey = (store) => JSON.stringify([store.deps("model", "option"), store.get().exportOff ?? []]);

/** Slice the G-code for what Done lists, without saving it yet (Quick print starts it early). */
export const prepareGcode = async (store, services) => optionGcode(store, services, await gcodeSettings(store, services));

export async function downloadGcode(store, services, cooled = false) {
  const s = store.get();
  const res = await prepareGcode(store, services);
  if (res?.state !== "ready") throw new Error(t(`sim.slice.fallback.${["too_big", "no_profile", "unavailable"].includes(res?.reason) ? res.reason : "failed"}`));
  gcodeProfiles = res.profiles ? { key: gcodeKey(store), ...res.profiles } : null;
  const warn = strengthSummary(store).below ? "_below_target" : "";
  if (!cooled) {
    download(res.gcode, `${baseName(s)}${warn}.gcode`, "text/x.gcode");
    return;
  }
  const o = s.option;
  const profile = { ...profileOf(s), goal: s.goal || "balanced" };
  const data = typeof res.gcode === "string" ? new TextEncoder().encode(res.gcode) : res.gcode;
  await services.engine.call("load_gcode", { up: o.up, profile }, data);
  const opt = await services.engine.call("optimize_gcode", { up: o.up, profile, loads: optimizeArgs(s).loads }, data);
  if (!opt?.ok) throw new Error((opt?.problems ?? []).join(" · ") || t("heat.fixRefused"));
  download(opt.data, `${baseName(s)}${warn}_cooled.gcode`, "text/x.gcode");
}

export const minutes = (m) => {
  if (m == null) return "—";
  const total = Math.round(m);
  return total >= 60 ? t("done.hours", { h: Math.floor(total / 60), m: total % 60 }) : t("done.minutes", { m: total });
};

/** Simulation's real G-code print time when fresh, else the chosen option's estimate (T-621). */
function printMinutes(store) {
  const sim = store.isStale("simulate") ? null : store.result("simulate");
  return sim?.detailed && sim.gcode?.print_time_min != null ? sim.gcode.print_time_min : store.get().option?.minutes;
}

/** Problems the user still has to look at: a fix in place or an accepted one doesn't count. */
const problemsLeft = (store, check) => openProblems(check.findings, { option: store.get().option, accepted: store.get().accepted ?? [], warpBad: simWarpBad(store) });

/** The strength in one line with which check it comes from: "×3.3 (target ×3), quick estimate". */
function safetyLine(sum) {
  if (sum.safety == null) return t("done.sum.noStrength");
  const nominal = t("done.sum.safetyValue", { sf: formatSafety(sum.safety), target: sum.target ?? "—" });
  const range = formatSafetyRange(sum.range);
  return t("done.sum.safetyFrom", { safety: range ? t("ranges.safety", { nominal, ...range }) : nominal, kind: { key: `strength.kind.${sum.kind}` } });
}

/** Were the printer, goal, loads or the part changed since the options were worked out? A design change that Problems
 * already checked again (and the holds it moved along) doesn't count. */
function outOfDate(store) {
  const changed = store.staleInputs("optimize").filter((k) => k !== "depth");
  const checkedAgain = changed.includes("model") && store.result("check") && !store.isStale("check");
  return changed.some((k) => !checkedAgain || !["model", "loads"].includes(k));
}

/** One honest headline (T-763): out of date, problems left, too weak, or ready. ``check``: null while it still runs. */
function verdict(store, services, go, check) {
  const sum = strengthSummary(store);
  const left = check ? problemsLeft(store, check).length : 0;
  const state = outOfDate(store) ? "stale" : !check ? "checking" : left ? "problems" : sum.below ? "weak" : "ready";
  const link = (label, onclick) => h("button", { type: "button", class: "ui-link", onclick }, label);
  const more = {
    stale: () => link(t("done.verdict.recalculate"), () => services.rerunAll?.({ store, go, services, returnStep: "done" })),
    problems: () => link(t("done.toProblems"), () => go("problems")),
  }[state]?.();
  const text = { weak: t("done.verdict.weakText", { sf: formatSafety(sum.safety), target: sum.target, kind: { key: `strength.kind.${sum.kind}` } }),
    stale: t("done.verdict.staleText"), problems: sum.below ? t("done.verdict.alsoWeak", { sf: formatSafety(sum.safety), target: sum.target }) : "" }[state];
  return h("div", { class: ["done-verdict", `is-${state}`], role: "status", dataset: { role: "done-verdict", state } },
    h("b", {}, t(`done.verdict.${state}`, { count: left })), text ? h("span", {}, text) : null, more);
}

function summaryGrid(store) {
  const s = store.get();
  const o = s.option;
  const safetyText = safetyLine(strengthSummary(store));
  const cell = (label, value) => h("div", { class: "done-cell" }, h("span", {}, label), h("b", {}, value));
  return h("div", { class: "done-grid" },
    cell(t("done.sum.material"), o.material_name ?? s.catalog?.materials?.[o.material]?.name ?? o.material),
    cell(t("done.sum.nozzle"), t("done.sum.nozzleValue", { nozzle: o.nozzle, layer: formatLayerHeight(o.layer_height) ?? "—" })),
    cell(t("done.sum.walls"), t("done.sum.wallsValue", { walls: o.walls, infill: Math.round((o.infill ?? 0) * 100) })),
    cell(t("done.sum.time"), minutes(printMinutes(store))),
    cell(t("done.sum.plastic"), o.support_g ? t("done.sum.plasticSupport", { g: Math.round(o.part_g ?? o.total_g), s: Math.round(o.support_g) }) : `${Math.round(o.total_g ?? o.part_g ?? 0)} g`),
    cell(t("done.sum.safety"), safetyText));
}

function settingsList(store, rows) {
  const s = store.get();
  const off = new Set(s.exportOff ?? []);
  const list = h("ul", { class: "done-settings" }, rows.map((r) => h("li", {},
    h("label", {}, h("input", { type: "checkbox", checked: !off.has(r.key), onchange: (e) => {
      const next = new Set(store.get().exportOff ?? []);
      if (e.target.checked) next.delete(r.key); else next.add(r.key);
      store.set({ exportOff: [...next] });
    } }), h("span", { class: "done-settings__label" }, r.label), h("b", { class: "num" }, r.value)),
    r.reason && h("small", {}, r.reason))));
  return Disclosure({ label: t("done.changes", { count: rows.filter((r) => !off.has(r.key)).length }), summary: t("done.changesNote"), content: list });
}

/** The print file (T-756, owner 2026-12-10): G-code for this printer sliced by OrcaSlicer with its stock profiles and
 * our changes, a 3MF for the user's own slicer, or the bare part as STL, turned the way it prints. */
function fileCards(store, services) {
  const s = store.get();
  const o = s.option;
  const printer = s.catalog?.printers?.[s.profile?.printer]?.name ?? s.profile?.printer ?? "";
  const material = o.material_name ?? s.catalog?.materials?.[o.material]?.name ?? o.material;
  const noSlicer = slicerAvail === false;
  const card = (role, title, text, ...rest) => h("div", { class: "done-file", dataset: { role } }, h("b", {}, title), text ? h("span", {}, text) : null, ...rest);
  const used = gcodeProfiles?.key === gcodeKey(store) ? gcodeProfiles : null;
  const gcode = card("done-file-gcode", t(noSlicer ? "done.file.gcode.titleNone" : "done.file.gcode.title", { printer }), noSlicer ? null : t("done.file.gcode.text", { material, nozzle: o.nozzle }),
    h("div", { class: "done-gcode" },
      Button({ label: t("done.gcode"), variant: "primary", disabled: Boolean(busy) || noSlicer, title: noSlicer ? t("done.gcodeUnavailable") : null,
        onClick: () => run("gcode", t("done.slicing"), () => downloadGcode(store, services), services) }),
      used ? h("small", { class: "ui-hint", dataset: { role: "done-gcode-profiles" } }, t("done.file.gcode.profiles", used)) : null,
      h("small", { class: "ui-hint" }, t(noSlicer ? "done.gcodeUnavailable" : "done.gcodeSafety"))));
  const slicer = targetSlicer();
  const mf = card("done-file-3mf", t("done.file.3mf.title"), t("done.file.3mf.text"),
    h("div", { class: "done-export-row" },
      SegmentedControl({ label: t("done.slicer"), size: "small", value: slicer, options: SLICERS.map((v) => ({ value: v, label: t(`done.slicer.${v}`) })),
        onChange: (v) => { setTargetSlicer(v); services.rerender(); } }),
      Button({ label: t("done.export"), variant: noSlicer ? "primary" : "secondary", disabled: Boolean(busy),
        onClick: () => run("3mf", t("done.exporting"), () => export3mf(store, services, slicer), services) })),
    slicer === "cura" ? h("small", { class: "ui-hint" }, t("done.curaNote", { settings: Object.values(CURA_GLOBAL_LABELS).join(", ") })) : null);
  return h("section", { class: "done-files", dataset: { role: "done-files" } }, h("h3", { class: "done-h" }, t("done.files.title")), ...(noSlicer ? [mf, gcode] : [gcode, mf]),
    modelCard(store, services, card));
}

/** The changed model, only after design changes (owner, 2026-12-10): STL, and STEP when the part came as STEP (the
 * changes written into the original CAD solid, stepwrite.js), both as they lie in the file, for going back to CAD. */
function modelCard(store, services, card) {
  const s = store.get();
  if (!s.design?.length) return null;
  const src = services.getPart?.();
  const canStep = Boolean(src?.stepBytes && src.stepEdits?.length);
  const fromStep = /\.(step|stp)$/i.test(s.part.original ?? s.part.name);
  const lines = canStep && stepNotes?.count === s.design.length ? stepNoteLines(stepNotes.notes) : [];
  return card("done-file-model", t("done.file.model.title"), t(canStep ? "done.file.model.textStep" : "done.file.model.text"),
    h("div", { class: "row" },
      canStep ? Button({ label: t("done.step"), disabled: Boolean(busy), onClick: () => run("step", t("done.stepWorking"), () => downloadStep(store, services), services) }) : null,
      Button({ label: t("done.stl"), disabled: Boolean(busy),
        onClick: () => run("stl", t("done.exporting"), async () => download(await partStl(services), `${baseName(s)}.stl`, "model/stl"), services) })),
    canStep ? h("small", { class: "ui-hint" }, t("done.stepFirst")) : fromStep ? h("small", { class: "ui-hint" }, t("done.stepNote")) : null,
    ...lines.map((line) => h("small", { class: "ui-hint" }, line)));
}

registerStep("done", {
  render({ body, store, go, openRoute, services }) {
    const s = store.get();
    const o = s.option;
    if (!o) {
      body.append(h("p", { class: "ui-hint" }, t("sim.noOption")), Button({ label: t("sim.toOptions"), onClick: () => go("options") }));
      return;
    }
    checkSlicer(services);
    const head = h("div", {}, verdict(store, services, go, null));
    body.append(head, fileCards(store, services), summaryGrid(store));
    if (formatSafetyRange(strengthSummary(store).range)) body.append(h("p", { class: "ui-hint" }, t("ranges.strengthHint")));
    if (s.pending?.length) body.append(h("p", { class: "analyse-stale" }, t("done.pendingLeft", { count: s.pending.length }), " ",
      h("button", { type: "button", class: "ui-link", onclick: () => go("problems") }, t("done.toProblems"))));
    if (designedSupportsOf(s.design).length) {
      body.append(h("p", { class: "ui-hint", dataset: { role: "done-designed-supports" } }, t("done.designedSupportNote")));
    }

    const rowsHost = h("div", { class: "done-rows" }, h("span", { class: "ui-hint" }, t("done.loadingChanges")));
    body.append(rowsHost);
    currentCheck(store, services).then(({ check }) => {
      head.replaceChildren(verdict(store, services, go, check));
      rowsHost.replaceChildren(settingsList(store, settingRows(store.get(), check)));
    })
      .catch((e) => rowsHost.replaceChildren(h("p", { class: "drop-error" }, e.message)));

    const actions = h("div", { class: "done-actions" });
    actions.append(
      Button({ label: t("done.save"), variant: "secondary", disabled: Boolean(busy), onClick: () => run("project", t("done.saving"), async () => download(await projectText(store, services), `${baseName(s)}.fdmcheck.json`, "application/json"), services) }),
      Button({ label: t("done.share"), variant: "secondary", disabled: Boolean(busy), onClick: () => run("report", t("done.reporting"), () => shareReport(store, services), services) }),
      Button({ label: t("done.cad"), variant: "ghost", disabled: Boolean(busy), onClick: () => run("cad", t("done.cadWorking"), () => cadChecklist(store, services), services) }));
    body.append(actions);
    if (busy) body.append(h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, busy.text)));
    if (error) body.append(h("p", { class: "drop-error", role: "alert" }, error));

    // Extras (§15.1): Tuned settings, Tolerances, Make it lighter; then More tools.
    const card = (title, text, action) => h("div", { class: "done-card" }, h("b", {}, title), h("span", {}, text), action);
    const noSlicer = slicerAvail === false;
    const extras = h("div", { class: "done-cards" },
      card(t("done.tuned.title"), o.cooling ? t("done.tuned.on") : t("done.tuned.text"), h("div", { class: "row" },
        noSlicer ? null : Button({ label: t("done.gcodeDownloadCooled"), size: "small", disabled: Boolean(busy),
          onClick: () => run("gcode", t("done.slicingCooled"), () => downloadGcode(store, services, true), services) }),
        Button({ label: t("done.tuned.open"), size: "small", variant: "ghost", onClick: () => go("tuned") }))),
      card(t("done.tol.title"), t("done.tol.text"), Button({ label: t("done.tol.open"), size: "small", onClick: () => go("tolerances") })),
      s.goal === "quality" ? null : card(t("done.lighter.title"), o.lighter ? t("done.lighter.on") : t("done.lighter.text"),
        Button({ label: t("done.lighter.open"), size: "small", onClick: () => go("lighter") })));
    body.append(h("h3", { class: "done-h" }, t("done.extras")), extras);
    const tools = ["zones", "split", "copies", "box", "versions"].map((k) => h("li", {},
      h("div", {}, h("b", {}, t(`done.tool.${k}`)), " ", h("span", {}, t(`done.tool.${k}.text`))),
      Button({ label: t("done.tool.open"), size: "small", variant: "ghost", onClick: () => openTool(k, go) })));
    const inUse = extrasInUse(s);
    body.append(Disclosure({ label: t("done.more"), summary: inUse.length ? inUse.join(" · ") : null, open: moreOpen || inUse.length > 0,
      content: h("ul", { class: "done-tools" }, tools), onToggle: (v) => { moreOpen = v; } }));
    if (s.pauses?.length) {
      body.append(h("p", { class: "ui-hint" }, t("done.pauses", { heights: s.pauses.map((z) => `${z} mm`).join(", ") }), " ",
        h("button", { type: "button", class: "ui-link", onclick: () => store.set({ pauses: [] }) }, t("done.pausesOff"))));
    }
    const failBtn = Button({
      label: t("done.failedOpen"),
      variant: "secondary",
      size: "small",
      onClick: () => {
        const cur = store.get();
        const cachedCheck = (!store.isStale("check") && store.result("check")?.check)
          || (!store.isStale("simulate") && store.result("simulate")?.check)
          || (checked?.check ?? null);
        openFix({
          store,
          openRoute,
          services,
          from: "done",
          partContext: {
            name: cur.part?.name || "part",
            up: upOf(cur),
            profile: profileOf(cur),
            settings: cur.option?.settings ?? {},
            findings: cachedCheck?.findings ?? null,
          },
        });
      },
    });
    failBtn.dataset.role = "done-fix";
    body.append(h("div", { class: "done-failed-card" },
      h("b", {}, t("done.failedTitle")),
      h("span", {}, t("done.failedText")),
      failBtn));
  },
});
