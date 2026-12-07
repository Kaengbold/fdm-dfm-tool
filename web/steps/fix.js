// "Fix your broken prints" workflow (T-694): three screens —
// 1. What went wrong (picture grid, printer/material/nozzle, optional file)
// 2. Tell us a little more (1–3 narrowing questions)
// 3. Why it likely happened and what to do (ranked causes, plain confidence, slicer settings,
//    test prints, and "Copy summary for your AI chat").
// Reachable from Start (works with no file) and from Done (carries part, orientation, settings and findings).

import { h, download } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { Select } from "../ui/select.js";
import { Disclosure } from "../ui/disclosure.js";
import { openModal, showToast } from "../ui/overlay.js";
import { registerScreen } from "../shell.js";
import { t } from "../i18n.js";
import { trianglesOf } from "./part.js";

const fixState = {
  screen: "pick", // pick | questions | results
  from: "start", // start | done
  printer: "bambu_p1s",
  material: "pla",
  nozzle: "0.4",
  group: "all",
  symptom: null,
  answers: {},
  catalog: null, // {symptoms, groups} from api.diagnose()
  presets: null, // {printers, materials, nozzles}
  partContext: null, // {name, up, findings, settings, fromDone}
  gcodeAudit: null, // {name, bytes, slicer, layers, nozzle_temp_c, bed_temp_c, flags, ...}
  spot: null, // result of api.inspect_spot
  spotHeight: null, // desired slider height while inspect_spot runs
  spotBusy: false,
  diagnosis: null,
  busy: null,
  error: null,
};

let loadToken = 0;
let spotToken = 0;
let unsubPick = null;
let stageHostEl = null;
let regionsLoadedFor = null;

function currentProfile() {
  return {
    printer: fixState.printer || "bambu_p1s",
    material: fixState.material || "pla",
    nozzle: String(fixState.nozzle || "0.4"),
  };
}

function defaultFromStore(store) {
  const s = store.get();
  const cat = s.catalog;
  const firstOwned = cat?.owned?.printers?.[0];
  const printer = s.option?.printer || s.profile?.printer || firstOwned || "bambu_p1s";
  const material = s.option?.material || s.profile?.material || "pla";
  const nozzle = String(s.option?.nozzle || s.profile?.nozzle || "0.4");
  return { printer, material, nozzle };
}

/** Open the Fix screen from Start or Done, carrying optional part context. */
export function openFix({ store, openRoute, services, from = "start", partContext = null }) {
  const defs = defaultFromStore(store);
  fixState.from = from;
  fixState.screen = "pick";
  fixState.group = "all";
  fixState.symptom = null;
  fixState.answers = {};
  fixState.diagnosis = null;
  fixState.gcodeAudit = null;
  fixState.spot = null;
  fixState.spotHeight = null;
  fixState.spotBusy = false;
  fixState.error = null;
  fixState.printer = partContext?.profile?.printer || defs.printer;
  fixState.material = partContext?.profile?.material || defs.material;
  fixState.nozzle = String(partContext?.profile?.nozzle || defs.nozzle);
  fixState.partContext = partContext
    ? {
        name: partContext.name,
        up: partContext.up ?? [0, 0, 1],
        findings: partContext.findings ?? null,
        settings: partContext.settings ?? {},
        fromDone: from === "done",
      }
    : null;
  openRoute("fix");
  if (fixState.partContext && fixState.partContext.findings == null && services?.engine) {
    loadFindingsForPart(services);
  }
}

async function ensureLoaded(store, services) {
  const tok = ++loadToken;
  const needsPresets = !fixState.presets;
  const needsCatalog = !fixState.catalog;
  if (!needsPresets && !needsCatalog) return;
  fixState.busy = t("fix.loading");
  fixState.error = null;
  services.rerender();
  try {
    const storeCat = store.get().catalog;
    if (needsPresets) {
      fixState.presets = storeCat?.printers && storeCat?.materials
        ? storeCat
        : await services.engine.call("presets", {});
    }
    if (fixState.presets?.printers && !fixState.presets.printers[fixState.printer]) {
      fixState.printer = Object.keys(fixState.presets.printers)[0] || "bambu_p1s";
    }
    if (fixState.presets?.materials && !fixState.presets.materials[fixState.material]) {
      fixState.material = Object.keys(fixState.presets.materials)[0] || "pla";
    }
    if (fixState.presets?.nozzles && !fixState.presets.nozzles[fixState.nozzle]) {
      fixState.nozzle = "0.4";
    }
    const diagArgs = { profile: currentProfile() };
    if (fixState.partContext?.findings) diagArgs.findings = fixState.partContext.findings;
    if (fixState.gcodeAudit?.flags) diagArgs.gcode_flags = fixState.gcodeAudit.flags;
    fixState.catalog = await services.engine.call("diagnose", diagArgs);
  } catch (err) {
    if (tok === loadToken) fixState.error = err?.message || String(err);
  } finally {
    if (tok === loadToken) {
      fixState.busy = null;
      services.rerender();
    }
  }
}

async function refreshCatalog(services) {
  try {
    const diagArgs = { profile: currentProfile() };
    if (fixState.partContext?.findings) diagArgs.findings = fixState.partContext.findings;
    if (fixState.gcodeAudit?.flags) diagArgs.gcode_flags = fixState.gcodeAudit.flags;
    fixState.catalog = await services.engine.call("diagnose", diagArgs);
    services.rerender();
  } catch { /* ignore background refresh errors */ }
}

async function auditGcodeFile(name, bytes, services) {
  fixState.busy = t("fix.loadingGcode");
  fixState.error = null;
  services.rerender();
  try {
    const res = await services.engine.call("audit_gcode", { profile: currentProfile() }, bytes);
    fixState.gcodeAudit = { name, bytes, ...res };
    await refreshCatalog(services);
  } catch (err) {
    fixState.error = err?.message || String(err);
  } finally {
    fixState.busy = null;
    services.rerender();
  }
}

async function loadFindingsForPart(services) {
  const ctx = fixState.partContext;
  if (!ctx) return;
  fixState.busy = t("fix.loadingPart");
  services.rerender();
  try {
    const res = await services.engine.call("check", { up: ctx.up || [0, 0, 1], profile: currentProfile() });
    if (fixState.partContext === ctx) {
      ctx.findings = res.findings || [];
      await refreshCatalog(services);
    }
  } catch (err) {
    fixState.error = err?.message || String(err);
  } finally {
    fixState.busy = null;
    services.rerender();
  }
}

async function loadOptionalFile(file, services) {
  if (!file) return;
  const buf = new Uint8Array(await file.arrayBuffer());
  if (/\.(gcode|bgcode)$/i.test(file.name) || /\.gcode\.3mf$/i.test(file.name)) {
    return auditGcodeFile(file.name, buf, services);
  }
  fixState.busy = t("fix.loadingPart");
  fixState.error = null;
  services.rerender();
  try {
    let data = buf;
    let faceIds;
    if (/\.(step|stp)$/i.test(file.name)) {
      const stepMod = await import("../step.js");
      const { stlBytes } = await import("../geometry.js");
      const bodies = await stepMod.readStep(buf);
      if (!bodies.length) throw new Error(t("part.noSolid"));
      data = stlBytes(bodies[0].soup);
      faceIds = Array.from(bodies[0].faceIds);
      stepMod.disposeStepReader?.();
    }
    const info = await services.engine.call("load", { name: file.name, face_ids: faceIds }, data);
    if (info?.triangles && services.stage) {
      services.stage.showPart(trianglesOf(info));
      services.picker?.clearData?.();
      regionsLoadedFor = null;
    }
    const check = await services.engine.call("check", { up: [0, 0, 1], profile: currentProfile() });
    fixState.partContext = {
      name: file.name,
      up: [0, 0, 1],
      findings: check.findings || [],
      settings: {},
      fromDone: false,
    };
    fixState.spot = null;
    await refreshCatalog(services);
  } catch (err) {
    fixState.error = err?.message || String(err);
  } finally {
    fixState.busy = null;
    services.rerender();
  }
}

async function runDiagnosis(services) {
  if (!fixState.symptom) return;
  fixState.busy = t("fix.checking");
  fixState.error = null;
  services.rerender();
  try {
    const args = {
      symptom: fixState.symptom,
      profile: currentProfile(),
      answers: fixState.answers,
      findings: fixState.partContext?.findings ?? [],
      gcode_flags: fixState.gcodeAudit?.flags ?? [],
      spot: fixState.spot || null,
    };
    if (fixState.partContext && fixState.partContext.findings == null) {
      delete args.findings;
      args.up = fixState.partContext.up || [0, 0, 1];
    }
    fixState.diagnosis = await services.engine.call("diagnose", args);
    fixState.screen = "results";
  } catch (err) {
    fixState.error = err?.message || String(err);
  } finally {
    fixState.busy = null;
    services.rerender();
  }
}

async function downloadCalibration(kind, services) {
  fixState.busy = t("fix.downloading");
  fixState.error = null;
  services.rerender();
  try {
    const res = await services.engine.call("calibration_part", { kind, profile: currentProfile() });
    if (res["3mf"]) {
      download(res["3mf"], res.name_3mf || `${kind}_test.3mf`, "model/3mf");
    } else {
      download(res.stl, res.name || `${kind}_test.stl`, "model/stl");
    }
    showToast({ message: res.how || t("fix.downloadTest", { name: calLabel(kind) }) });
  } catch (err) {
    fixState.error = err?.message || String(err);
  } finally {
    fixState.busy = null;
    services.rerender();
  }
}

function calLabel(kind) {
  const key = `fix.cal.${kind}`;
  const out = t(key);
  return out === key ? kind.replace(/_/g, " ") : out;
}

async function copyBrief(text) {
  try {
    await navigator.clipboard.writeText(text);
    showToast({ message: t("fix.copiedBrief") });
  } catch {
    openModal({
      title: t("fix.aiTitle"),
      body: h("pre", { class: "fix-brief" }, text),
      actions: [{ label: t("ui.close"), variant: "primary" }],
    });
  }
}

function cleanupFixStage(services) {
  if (unsubPick) {
    unsubPick();
    unsubPick = null;
  }
  services?.picker?.enable?.(false);
  services?.stage?.clearMarker?.();
}

function partHeightMm(services) {
  const bb = services?.stage?.part?.geo?.boundingBox;
  if (!bb) return 40;
  return Math.max(1, Math.round((bb.max.z - bb.min.z) * 5) / 5);
}

function showSpotVisual(services, spot) {
  const stage = services?.stage;
  if (!stage?.part || !spot) {
    stage?.clearMarker?.();
    return;
  }
  if (spot.point_part) {
    const [x, y, z] = spot.point_part;
    stage.showMarker([[x - 2, y - 2, z - 2], [x + 2, y + 2, z + 2]], "bad");
    return;
  }
  const bb = stage.part.geo.boundingBox;
  const off = stage.part.offset;
  if (bb && off) {
    const zPart = spot.z_mm - off.z;
    stage.showMarker([
      [bb.min.x - off.x, bb.min.y - off.y, zPart - 0.2],
      [bb.max.x - off.x, bb.max.y - off.y, zPart + 0.2],
    ], "info");
  }
}

async function ensureFixRegions(services) {
  const partRef = services?.stage?.part;
  if (!partRef || !services?.picker) return;
  if (services.picker.data && regionsLoadedFor === partRef) return;
  regionsLoadedFor = partRef;
  try {
    const data = await services.engine.call("regions", {});
    if (services.stage.part !== partRef) return;
    services.picker.setData(data);
  } catch { /* ignore if part has no regions */ }
}

async function inspectFailureSpot({ point = null, z_mm = null }, services) {
  const ctx = fixState.partContext;
  if (!ctx || !services?.engine) return;
  const tok = ++spotToken;
  if (z_mm != null) fixState.spotHeight = Number(z_mm);
  fixState.spotBusy = true;
  fixState.error = null;
  services.rerender();
  try {
    const res = await services.engine.call("inspect_spot", {
      up: ctx.up || [0, 0, 1],
      point,
      z_mm,
      profile: currentProfile(),
      findings: ctx.findings ?? null,
    });
    if (tok !== spotToken) return;
    fixState.spot = res;
    fixState.spotHeight = res.z_mm;
    showSpotVisual(services, res);
  } catch (err) {
    if (tok === spotToken) fixState.error = err?.message || String(err);
  } finally {
    if (tok === spotToken) {
      fixState.spotBusy = false;
      services.rerender();
    }
  }
}

function topBar({ go, openRoute, services }) {
  const leave = () => {
    cleanupFixStage(services);
    if (fixState.from === "done") go("done");
    else openRoute("start");
  };
  const backAction = () => {
    if (fixState.screen === "results") {
      fixState.screen = "questions";
      services.rerender();
    } else if (fixState.screen === "questions") {
      fixState.screen = "pick";
      services.rerender();
    } else {
      leave();
    }
  };
  const backLabel = fixState.screen === "pick"
    ? t(fixState.from === "done" ? "fix.backDone" : "fix.backStart")
    : t("fix.back");

  const stepPill = (id, labelKey, enabled) => h("button", {
    type: "button",
    class: "fix-step-pill",
    "aria-current": fixState.screen === id ? "step" : null,
    disabled: !enabled,
    onclick: () => {
      if (!enabled) return;
      fixState.screen = id;
      services.rerender();
    },
  }, t(labelKey));

  return h("div", { class: "fix-topbar" },
    Button({ label: backLabel, variant: "ghost", size: "small", onClick: backAction }),
    h("nav", { class: "fix-steps", "aria-label": t("fix.title") },
      stepPill("pick", "fix.step.pick", true),
      stepPill("questions", "fix.step.questions", Boolean(fixState.symptom)),
      stepPill("results", "fix.step.results", Boolean(fixState.diagnosis))));
}

function setupBar(services) {
  const presets = fixState.presets || { printers: {}, materials: {}, nozzles: {} };
  const printerOpts = Object.entries(presets.printers || {}).map(([value, p]) => ({ value, label: p.name || value }));
  const matOpts = Object.entries(presets.materials || {}).map(([value, m]) => ({ value, label: m.name || value }));
  const nozzleOpts = Object.keys(presets.nozzles || { "0.4": {} })
    .sort((a, b) => Number(a) - Number(b))
    .map((value) => ({ value, label: `${value} mm` }));

  const onProfileChange = () => {
    if (fixState.gcodeAudit?.bytes) {
      auditGcodeFile(fixState.gcodeAudit.name, fixState.gcodeAudit.bytes, services);
    }
    if (fixState.partContext && !fixState.partContext.fromDone) {
      loadFindingsForPart(services);
    } else {
      refreshCatalog(services);
    }
    services.rerender();
  };

  const fileInput = h("input", {
    type: "file",
    class: "fix-file-input",
    dataset: { role: "fix-part-input" },
    accept: ".stl,.3mf,.step,.stp,.gcode,.bgcode",
    onchange: (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (f) loadOptionalFile(f, services);
    },
  });

  const gcodeInput = h("input", {
    type: "file",
    class: "fix-file-input",
    dataset: { role: "fix-gcode-input" },
    accept: ".gcode,.bgcode,.3mf",
    onchange: (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (f) f.arrayBuffer().then((ab) => auditGcodeFile(f.name, new Uint8Array(ab), services));
    },
  });

  const ctx = fixState.partContext;
  const partBar = h("div", { class: ["fix-part-bar", ctx && "has-part"], dataset: { role: "fix-part-bar" } },
    h("div", { class: "fix-part-info" },
      ctx
        ? [
            h("b", {}, t("fix.partActive", { name: ctx.name })),
            h("span", {}, ctx.findings?.length
              ? t("fix.partFindings", { count: ctx.findings.length })
              : t("fix.partNone")),
          ]
        : [
            h("b", {}, t("fix.dropFile")),
            h("span", {}, t("fix.dropHint")),
          ]),
    h("div", { class: "fix-part-actions" },
      fileInput,
      Button({ label: t("fix.dropFile"), variant: "secondary", size: "small", onClick: () => fileInput.click() }),
      ctx && Button({
        label: t("fix.clearPart"),
        variant: "ghost",
        size: "small",
        onClick: () => {
          fixState.partContext = null;
          refreshCatalog(services);
          services.rerender();
        },
      })));

  const gc = fixState.gcodeAudit;
  const tempParts = [];
  if (gc?.nozzle_temp_c != null) tempParts.push(`${Math.round(gc.nozzle_temp_c)} °C nozzle`);
  if (gc?.bed_temp_c != null) tempParts.push(`${Math.round(gc.bed_temp_c)} °C bed`);
  const gcodeBar = h("div", { class: ["fix-part-bar", gc && "has-part"], dataset: { role: "fix-gcode-bar" } },
    h("div", { class: "fix-part-info" },
      gc
        ? [
            h("b", {}, t("fix.gcodeActive", { name: gc.name })),
            h("span", {}, `${t("fix.gcodeMeta", { slicer: gc.slicer || "G-code", layers: gc.layers || 0, temps: tempParts.length ? ` · ${tempParts.join(" / ")}` : "" })} — ${gc.flags?.length ? t("fix.gcodeClues", { count: gc.flags.length }) : t("fix.gcodeNone")}`),
          ]
        : [
            h("b", {}, t("fix.dropGcode")),
            h("span", {}, t("fix.dropGcodeHint")),
          ]),
    h("div", { class: "fix-part-actions" },
      gcodeInput,
      Button({ label: t("fix.dropGcode"), variant: "secondary", size: "small", onClick: () => gcodeInput.click() }),
      gc && Button({
        label: t("fix.clearGcode"),
        variant: "ghost",
        size: "small",
        onClick: () => {
          fixState.gcodeAudit = null;
          refreshCatalog(services);
          services.rerender();
        },
      })));

  return h("section", { class: "fix-context" },
    h("div", { class: "fix-setup-row" },
      h("div", { class: "fix-field" },
        h("label", {}, t("fix.printer")),
        Select({
          label: t("fix.printer"),
          options: printerOpts,
          value: fixState.printer,
          onChange: (v) => { fixState.printer = v; onProfileChange(); },
        })),
      h("div", { class: "fix-field" },
        h("label", {}, t("fix.material")),
        Select({
          label: t("fix.material"),
          options: matOpts,
          value: fixState.material,
          onChange: (v) => { fixState.material = v; onProfileChange(); },
        })),
      h("div", { class: "fix-field" },
        h("label", {}, t("fix.nozzle")),
        Select({
          label: t("fix.nozzle"),
          options: nozzleOpts,
          value: fixState.nozzle,
          searchable: false,
          onChange: (v) => { fixState.nozzle = v; onProfileChange(); },
        }))),
    partBar,
    gcodeBar);
}

function renderPick(services) {
  const cat = fixState.catalog;
  if (!cat) {
    return h("div", { class: "fix-head" },
      h("h1", {}, t("fix.pickTitle")),
      h("p", {}, t("fix.loading")));
  }
  const groups = [{ id: "all", label: t("fix.group.all") }, ...(cat.groups || [])];
  const groupBar = h("div", { class: "fix-groups", role: "group", "aria-label": t("fix.pickTitle") },
    groups.map((g) => h("button", {
      type: "button",
      class: "fix-group-chip",
      dataset: { group: g.id },
      "aria-pressed": String(fixState.group === g.id),
      onclick: () => { fixState.group = g.id; services.rerender(); },
    }, g.label)));

  const shown = (cat.symptoms || []).filter((s) => fixState.group === "all" || s.group === fixState.group);
  const grid = h("div", { class: "fix-grid" }, shown.map((sym) => {
    const matched = (sym.matched_findings || 0) > 0 || (sym.matched_gcode || 0) > 0;
    return h("button", {
      type: "button",
      class: ["fix-symptom-card", matched && "is-match"],
      dataset: { symptom: sym.id },
      onclick: () => {
        if (fixState.symptom !== sym.id) {
          fixState.symptom = sym.id;
          fixState.answers = {};
          fixState.diagnosis = null;
        }
        fixState.screen = "questions";
        services.rerender();
      },
    },
    h("div", { class: "fix-symptom-thumb" },
      h("img", { src: `img/symptoms/${sym.svg}`, alt: "" }),
      matched && h("span", { class: "fix-match-badge" }, t((sym.matched_gcode || 0) > 0 ? "fix.matchesGcode" : "fix.matchesPart"))),
    h("span", { class: "fix-symptom-title" }, sym.label),
    h("span", { class: "fix-symptom-desc" }, sym.looks_like));
  }));

  return [
    h("div", { class: "fix-head" },
      h("h1", {}, t("fix.pickTitle")),
      h("p", {}, t("fix.pickHint"))),
    setupBar(services),
    groupBar,
    grid,
  ];
}

function renderSpotPanel(services) {
  if (!fixState.partContext || !services?.stage?.part) return null;
  if (!stageHostEl) stageHostEl = h("div", { class: "fix-stage-host", dataset: { role: "fix-stage" } });
  const maxZ = partHeightMm(services);
  const curZ = fixState.spotHeight ?? fixState.spot?.z_mm ?? Math.round((maxZ / 2) * 5) / 5;
  const valLabel = h("span", { class: "fix-height-val" }, t("fix.spotHeightValue", { z: curZ.toFixed(1) }));
  const slider = h("input", {
    type: "range",
    min: "0",
    max: String(maxZ),
    step: "0.2",
    value: String(Math.min(maxZ, Math.max(0, curZ))),
    dataset: { role: "fix-height-slider", focusKey: "fix-height-slider" },
    "aria-label": t("fix.spotHeight"),
    oninput: (e) => {
      valLabel.textContent = t("fix.spotHeightValue", { z: Number(e.target.value).toFixed(1) });
    },
    onchange: (e) => {
      inspectFailureSpot({ z_mm: Number(e.target.value) }, services);
    },
  });

  const sp = fixState.spot;
  const cluesBox = (sp || fixState.spotBusy) && h("div", { class: "fix-spot-clues", dataset: { role: "fix-spot-clues" } },
    h("div", { class: "fix-spot-clues__head" },
      h("b", {}, fixState.spotBusy ? t("fix.spotChecking") : sp.summary),
      sp && Button({
        label: t("fix.spotClear"),
        variant: "ghost",
        size: "small",
        onClick: () => {
          fixState.spot = null;
          services.stage?.clearMarker?.();
          services.rerender();
        },
      })),
    sp && (sp.signals?.length
      ? h("ul", {}, sp.signals.map((s) => h("li", {}, s.detail)))
      : h("span", {}, t("fix.spotNone"))));

  return h("section", { class: "fix-spot-card", dataset: { role: "fix-spot-card" } },
    h("h2", {}, t("fix.spotTitle")),
    h("p", {}, t("fix.spotHint")),
    stageHostEl,
    h("div", { class: "fix-height-row" },
      h("label", {}, t("fix.spotHeight")),
      slider,
      valLabel),
    cluesBox);
}

function renderQuestions(services) {
  const sym = (fixState.catalog?.symptoms || []).find((s) => s.id === fixState.symptom);
  if (!sym) {
    fixState.screen = "pick";
    return renderPick(services);
  }
  const banner = h("div", { class: "fix-selected-banner" },
    h("img", { src: `img/symptoms/${sym.svg}`, alt: "" }),
    h("div", { class: "fix-selected-text" },
      h("b", {}, sym.label),
      h("span", {}, sym.looks_like)),
    Button({
      label: t("fix.changeSymptom"),
      variant: "ghost",
      size: "small",
      onClick: () => { fixState.screen = "pick"; services.rerender(); },
    }));

  const qList = h("div", { class: "fix-questions" }, (sym.questions || []).map((q) =>
    h("div", { class: "fix-question", dataset: { question: q.id } },
      h("p", { class: "fix-question__prompt" }, q.prompt),
      h("div", { class: "fix-choices" }, (q.options || []).map((opt) => {
        const active = fixState.answers[q.id] === opt.id;
        return h("button", {
          type: "button",
          class: "fix-choice",
          dataset: { question: q.id, option: opt.id },
          "aria-pressed": String(active),
          onclick: () => {
            if (active) delete fixState.answers[q.id];
            else fixState.answers[q.id] = opt.id;
            services.rerender();
          },
        }, opt.label);
      })))));

  const actions = h("div", { class: "fix-actions-row" },
    Button({
      label: t("fix.showCauses"),
      variant: "primary",
      disabled: Boolean(fixState.busy),
      onClick: () => runDiagnosis(services),
    }),
    Button({
      label: t("fix.skipQuestions"),
      variant: "ghost",
      disabled: Boolean(fixState.busy),
      onClick: () => { fixState.answers = {}; runDiagnosis(services); },
    }));
  actions.firstElementChild.dataset.role = "fix-show-causes";

  return [
    h("div", { class: "fix-head" },
      h("h1", {}, t("fix.questionsTitle")),
      h("p", {}, t("fix.questionsHint"))),
    banner,
    renderSpotPanel(services),
    qList,
    actions,
  ];
}

function causeCard(cause) {
  const domainKey = (d) => `ui.tag.${d === "geometry" ? "design" : d}`;
  const fixes = h("ul", { class: "fix-fixes" }, (cause.fixes || []).map((fx) => {
    const entries = Object.entries(fx.settings || {});
    return h("li", { class: "fix-fix-item" },
      h("div", { class: "fix-fix-row" },
        h("span", { class: "fix-domain-tag" }, t(domainKey(fx.domain))),
        h("span", { class: "fix-fix-text" }, fx.text)),
      entries.length > 0 && h("div", { class: "fix-setting-chips" },
        h("span", {}, t("fix.slicerSettings")),
        ...entries.map(([k, v]) => h("code", { class: "fix-setting-chip" }, `${k}: ${v}`))));
  }));

  return h("article", {
    class: "fix-cause",
    dataset: { cause: cause.id, confidence: cause.confidence },
  },
  h("div", { class: "fix-cause__head" },
    h("h2", { class: "fix-cause__title" }, cause.title),
    h("span", { class: `fix-conf fix-conf--${cause.confidence}` }, cause.confidence_label)),
  h("p", { class: "fix-cause__why" }, cause.why),
  cause.reasons?.length > 0 && h("ul", { class: "fix-reasons" }, cause.reasons.map((r) => h("li", {}, r))),
  fixes);
}

function renderResults(services) {
  const d = fixState.diagnosis;
  if (!d) {
    fixState.screen = "pick";
    return renderPick(services);
  }
  const ps = d.profile_summary || {};
  const setupLine = [ps.printer, ps.material, ps.nozzle && `${ps.nozzle} mm`, fixState.partContext?.name].filter(Boolean).join(" · ");

  const banner = h("div", { class: "fix-selected-banner" },
    h("img", { src: `img/symptoms/${d.svg}`, alt: "" }),
    h("div", { class: "fix-selected-text" },
      h("b", {}, d.label),
      h("span", {}, setupLine)),
    h("div", { class: "fix-part-actions" },
      Button({ label: t("fix.changeAnswers"), variant: "ghost", size: "small", onClick: () => { fixState.screen = "questions"; services.rerender(); } }),
      Button({ label: t("fix.pickAnother"), variant: "secondary", size: "small", onClick: () => { fixState.screen = "pick"; services.rerender(); } })));

  const evidence = d.on_your_part?.length > 0 && h("section", { class: "fix-evidence", dataset: { role: "fix-part-evidence" } },
    h("b", {}, t("fix.partEvidenceTitle", { name: fixState.partContext?.name || "your part" })),
    h("ul", {}, d.on_your_part.map((f) => h("li", {}, h("b", {}, f.title), f.detail ? ` — ${f.detail}` : ""))));

  const gcodeEvidence = d.gcode_clues?.length > 0 && h("section", { class: "fix-evidence", dataset: { role: "fix-gcode-evidence" } },
    h("b", {}, t("fix.gcodeEvidenceTitle", { name: fixState.gcodeAudit?.name || "your G-code" })),
    h("ul", {}, d.gcode_clues.map((fl) => h("li", {}, h("b", {}, fl.title || fl.id), fl.detail ? ` — ${fl.detail}` : ""))));

  const spotEvidence = d.spot_summary && h("section", { class: "fix-evidence", dataset: { role: "fix-spot-evidence" } },
    h("b", {}, t("fix.spotEvidenceTitle")),
    h("ul", {},
      h("li", {}, d.spot_summary.summary),
      ...(d.spot_summary.signals || []).map((s) => h("li", {}, s.detail))));

  const allCauses = d.ranked_causes || [];
  const topCauses = allCauses.slice(0, 3);
  const extraCauses = allCauses.slice(3);
  const causesEl = h("section", { class: "fix-causes", dataset: { role: "fix-causes" } },
    ...topCauses.map((c) => causeCard(c)),
    extraCauses.length > 0 && Disclosure({
      label: t("fix.otherCauses", { count: extraCauses.length }),
      content: h("div", { class: "fix-causes" }, extraCauses.map((c) => causeCard(c))),
    }));

  const calCard = d.calibration?.length > 0 && h("section", { class: "fix-section-card", dataset: { role: "fix-calibration" } },
    h("h2", {}, t("fix.testPrintsTitle")),
    h("p", {}, t("fix.testPrintsHint")),
    h("div", { class: "fix-cal-row" }, d.calibration.map((kind) =>
      Button({
        label: t("fix.downloadTest", { name: calLabel(kind) }),
        variant: "secondary",
        size: "small",
        disabled: Boolean(fixState.busy),
        onClick: () => downloadCalibration(kind, services),
      }))));

  const copyBtn = Button({
    label: t("fix.copyBrief"),
    variant: "primary",
    onClick: () => copyBrief(d.ai_brief),
  });
  copyBtn.dataset.role = "fix-copy-brief";

  const aiCard = h("section", { class: "fix-section-card", dataset: { role: "fix-ai-card" } },
    h("h2", {}, t("fix.aiTitle")),
    h("p", {}, t("fix.aiText")),
    h("div", { class: "fix-actions-row" }, copyBtn),
    Disclosure({
      label: t("fix.showBrief"),
      content: h("pre", { class: "fix-brief" }, d.ai_brief),
    }));

  return [
    h("div", { class: "fix-head" },
      h("h1", {}, t("fix.resultsTitle")),
      h("p", {}, d.why)),
    banner,
    evidence,
    gcodeEvidence,
    spotEvidence,
    causesEl,
    calCard,
    aiCard,
  ];
}

registerScreen("fix", ({ root, store, go, openRoute, services }) => {
  if (!fixState.catalog && !fixState.busy && !fixState.error) {
    ensureLoaded(store, services);
  }
  const content = fixState.screen === "results"
    ? renderResults(services)
    : fixState.screen === "questions"
      ? renderQuestions(services)
      : renderPick(services);

  const page = h("div", { class: "fix-screen", dataset: { fixScreen: fixState.screen } },
    topBar({ go, openRoute, services }),
    fixState.busy && h("div", { class: "sim-running", role: "status" },
      h("span", { class: "spinner", "aria-hidden": "true" }),
      h("span", {}, fixState.busy)),
    fixState.error && h("p", { class: "drop-error", role: "alert" }, fixState.error),
    ...(Array.isArray(content) ? content : [content]));

  root.append(page);

  if (fixState.screen === "questions" && fixState.partContext && services?.stage?.part && stageHostEl?.isConnected) {
    services.stage.attach(stageHostEl);
    services.stage.resize?.();
    services.stage.orient(null);
    ensureFixRegions(services);
    services.picker?.enable?.(true, stageHostEl);
    if (!unsubPick && services.picker) {
      unsubPick = services.picker.on("pick", (hit) => {
        if (hit?.point) inspectFailureSpot({ point: hit.point }, services);
      });
    }
    if (fixState.spot) showSpotVisual(services, fixState.spot);
  } else {
    cleanupFixStage(services);
  }
});
