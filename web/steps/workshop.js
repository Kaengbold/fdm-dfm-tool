// The Tools mode's step (T-661): feedback on a design made for another process (often injection moulding) so it prints
// well and holds. Design changes only, placed by hand; nothing here touches slicer settings. The part is checked lying
// the way it will print ("Which way up?" turns the part itself first, T-729; else as it lies in the file), for the
// printer and material picked at the top (the ones from before, else a common printer and PLA): its problems with
// their design fixes, and the rounds and chamfers worth adding. The tools open from cards
// (Tolerances & fits as its own step; the hand tools here in the panel: handtools.js, T-662 / T-663, and handmore.js,
// T-666 …), grouped by what they're for. Every change waits in one batch, shown as ghosts on the part,
// until Apply changes makes it real (web/geometry.js, the same safety checks as Problems); then the next tool works on
// the changed part. Undo goes back one apply at a time. The part downloads as STL, and as STEP when it came as STEP
// (the edits written into the original, stepwrite.js).
import { h, download } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { Select } from "../ui/select.js";
import { FindingRow } from "../ui/finding.js";
import { Disclosure } from "../ui/disclosure.js";
import { openModal } from "../ui/overlay.js";
import { registerStep } from "../shell.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { TOOLS_UP, designedSupportsOf, orderedMaterials, toolsPrinter, toolsProfile } from "./args.js";
import { trianglesOf } from "./part.js";
import * as F from "./fixes.js";
import { HAND_TOOLS } from "./handtools.js";
import { MORE_TOOLS } from "./handmore.js";
import { splitTool } from "./tools/split.js";
import { stepNoteLines } from "./done.js";
import { ghostLabels, toolDemo, toolIcon, toolPicture } from "./problemanim.js";
import { IDENTITY, QUICK_TURNS, faceDown, isIdentity, mul, tidy, transpose, turnSoup } from "./tools/turn.js";
import { openRotateGizmo } from "../viewport/rotategizmo.js";

const f32 = (b) => new Float32Array(new Uint8Array(b).slice().buffer);

const TOOLS = { ...HAND_TOOLS, ...MORE_TOOLS, split: splitTool };
/** The tools, one card each, in groups by what they're for: ``open(go)`` takes the user to a step, ``hand`` opens a
 * tool in this panel. ``inside`` marks tools whose edits sit inside the part and therefore open in See-through (T-681). */
export const TOOL_CARDS = [
  { id: "edge", group: "strong", hand: "edge" },
  { id: "gaps", group: "strong", hand: "gaps", inside: true },
  { id: "gussets", group: "strong", hand: "gussets" },
  { id: "thicken", group: "strong", hand: "thicken" },
  { id: "hollow", group: "strong", hand: "hollow", inside: true },
  { id: "ledge", group: "print", hand: "ledge" },
  { id: "roof", group: "print", hand: "roof", inside: true },
  { id: "ears", group: "print", hand: "ears" },
  { id: "footchamfer", group: "print", hand: "footchamfer" },
  { id: "bridge", group: "print", hand: "bridge", inside: true },
  { id: "sidebrace", group: "print", hand: "sidebrace" },
  { id: "supportwalls", group: "print", hand: "supportwalls" },
  { id: "bedanchor", group: "print", hand: "bedanchor" },
  { id: "pillar", group: "print", hand: "pillar" },
  { id: "holeplug", group: "print", hand: "holeplug", inside: true },
  { id: "vent", group: "print", hand: "vent", inside: true },
  { id: "tolerances", group: "fit", open: (go) => go("tolerances") },
  { id: "hole", group: "fit", hand: "hole", inside: true },
  { id: "nutslot", group: "fit", hand: "nutslot", inside: true },
  { id: "boss", group: "fit", hand: "boss" },
  { id: "magnet", group: "fit", hand: "magnet", inside: true },
  { id: "footrecess", group: "fit", hand: "footrecess", inside: true },
  { id: "keyhole", group: "fit", hand: "keyhole", inside: true },
  { id: "ziptie", group: "fit", hand: "ziptie", inside: true },
  { id: "cable", group: "fit", hand: "cable", inside: true },
  { id: "pressfit", group: "fit", hand: "pressfit", inside: true },
  { id: "alignpeg", group: "fit", hand: "alignpeg", inside: true },
  { id: "dovetail", group: "fit", hand: "dovetail", inside: true },
  { id: "thread", group: "fit", hand: "thread", inside: true },
  { id: "clip", group: "fit", hand: "clip" },
  { id: "hinge", group: "fit", hand: "hinge", inside: true },
  { id: "piphinge", group: "fit", hand: "piphinge", inside: true },
  { id: "split", group: "fit", hand: "split" },
  { id: "text", group: "label", hand: "text" },
  { id: "labelplate", group: "label", hand: "labelplate" },
  { id: "knurl", group: "label", hand: "knurl" },
];
const GROUPS = ["strong", "print", "fit", "label"];
const isInsideTool = (id) => Boolean(TOOL_CARDS.find((c) => c.hand === id)?.inside);
let active = null; // the hand tool open in the panel (TOOLS key)
let demoId = null; // the tool whose example plays above the tool list (T-728); kept across re-renders
let wired = false;
let settingView = false;
let lastPick = null; // {point, normal} of the last surface pick for the open tool (Cut view anchor, T-682)
let cutAnchorKey = null;

let res = null; // {key, check, design} for the part as it is now
let work = null; // text while checking, applying or undoing
let checking = false; // the check runs (a tool opened now stops it, T-730)
let error = null;
let openId = null;
let refused = []; // what the last apply couldn't make: [{title, reason}]
const undos = []; // one entry per apply: {soup, source, part, design}
let ownPart = null; // partKey of what the last apply or undo made (another part loaded empties the undo list)
/** The store clones what it's given, so parts are compared by name and volume. */
const partKey = (p) => (p ? `${p.name}|${p.volume}` : "");
let ghostKey = null;
let framed = false;
let stepNotes = null; // {count, lines}: what the last STEP download couldn't make exactly, for that many changes
let turnPick = false; // "Put a face on the bed" waits for a click on a flat face (T-729)
let turnNote = null; // why the last such click didn't turn the part
let turnOpts = null; // {key, list}: the engine's best ways up for this part, printer and material
let rotating = null; // the rotation rings while "Rotate" is on (T-756)

const keyOf = (store) => JSON.stringify([store.deps("model", "profile"), toolsProfile(store.get())]);
const designItems = (s) => s.pending.filter((p) => p.kind === "design");
const editsOf = (p) => p.edits ?? (p.editIds ?? []).map((id) => res?.design?.edits.find((e) => e.id === id)).filter(Boolean);

async function runCheck(store, services) {
  const key = keyOf(store);
  const profile = toolsProfile(store.get());
  work = t("workshop.checking");
  checking = true;
  error = null;
  services.rerender();
  try {
    // The part's faces first (seconds): the tools need them for every hover and click, and behind the check they'd
    // wait for all of it, minutes on a big part (T-730).
    await services.regionsReady?.();
    const check = await services.engine.call("check", { up: TOOLS_UP, profile });
    const design = await services.engine.call("design", { up: TOOLS_UP, profile, findings: check.findings });
    res = { key, check, design: { edits: (design.edits ?? []).map((e) => ({ ...e, mesh: f32(e.mesh) })), advice: design.advice ?? [] } };
  } catch (e) {
    if (!(e instanceof Cancelled)) error = e.message;
  } finally {
    checking = false;
    work = null;
    services.rerender();
  }
}

/** Put the changed triangles in the engine, the part holder and on the stage; the store's part as a patch. */
async function loadSoup(soup, name, source, s, services, design = s.design) {
  const { stlBytes } = await import("../geometry.js");
  const bytes = stlBytes(soup);
  const load = { keep_together: true, designed_supports: designedSupportsOf(design) };
  const info = await services.engine.call("load", { name, ...load }, bytes);
  // The file's face ids only while they still fit the triangles (a STEP hollow gives new ones; other changes don't):
  // an engine restart or a later visit loads the part again with them (T-730).
  const faceIds = source.faceIds?.length === soup.length / 9 ? source.faceIds : undefined;
  services.setPart?.({ ...source, name, bytes, kind: "stl", faceIds, load });
  services.stage.showPart(trianglesOf(info));
  return { ...s.part, name, kind: "stl", original: s.part.original ?? s.part.name, size: info.size_mm, faces: info.faces, volume: info.volume_mm3 };
}

/** Apply changes: every design change in the batch goes into the part; the ones that can't be made are listed. */
async function apply(store, services) {
  const s = store.get();
  const items = designItems(s);
  const edits = items.flatMap(editsOf);
  if (!edits.length || work) return;
  const undo = { soup: services.stage.partTriangles(), source: services.getPart?.(), part: s.part, design: s.design };
  work = t("workshop.applying");
  error = null;
  refused = [];
  services.rerender();
  let loaded = false;
  try {
    const src = undo.source ?? {};
    let out;
    let nextFaceIds = src.faceIds;
    if (edits.some((e) => e.intent?.op === "hollow")) {
      if (!src.stepBytes) throw new Error(t("hand.hollow.needStep"));
      const { stepWithEdits } = await import("../stepwrite.js");
      const r = await stepWithEdits(src.stepBytes, src.stepVolume, [...(src.stepEdits ?? []), ...edits]);
      const batchIds = new Set(edits.map((e) => e.id));
      out = {
        soup: r.soup,
        refused: (r.notes ?? []).filter((n) => batchIds.has(n.id) && n.how === "skipped")
          .map((n) => ({ id: n.id, title: n.title, reason: n.why ?? t("hand.hollow.failed") })),
      };
      nextFaceIds = r.faceIds;
    } else {
      const { applyEdits } = await import("../geometry.js");
      out = await applyEdits(undo.soup, edits);
    }
    refused = out.refused.map((r) => ({ title: r.title, reason: r.reason }));
    const made = edits.filter((e) => !out.refused.some((r) => r.id === e.id));
    const patch = { pending: s.pending.filter((p) => !items.includes(p)) };
    if (made.length) {
      const original = s.part.original ?? s.part.name;
      const name = `${original.replace(/\.(stl|3mf|step|stp)$/i, "")}_dfm.stl`;
      // A STEP part keeps its original file and every edit so far, tagged by apply batch so later adds inside
      // earlier cuts (e.g. bridge steps in a nut pocket/slot) replay in order in OpenCascade (T-637, T-702).
      const nextBatch = (src.stepEdits?.at(-1)?.batch ?? 0) + 1;
      const step = src.stepBytes ? { stepBytes: src.stepBytes, stepVolume: src.stepVolume, stepEdits: [...(src.stepEdits ?? []), ...made.map((e) => ({ ...e, batch: nextBatch }))] } : {};
      loaded = true;
      patch.design = [...s.design, ...items.filter((p) => editsOf(p).some((e) => made.includes(e))).map((p) => {
        const madeEdits = editsOf(p).filter((e) => made.includes(e));
        const supports = madeEdits.filter((e) => e.role === "designed_support" && e.support).map((e) => e.support);
        return {
          id: p.id, title: p.title, findingId: p.findingId ?? null,
          ...(supports.length ? { role: "designed_support", supports } : {}),
        };
      })];
      patch.part = await loadSoup(out.soup, name, { ...src, ...step, faceIds: nextFaceIds }, s, services, patch.design);
      undos.push(undo);
    }
    if (patch.part) ownPart = partKey(patch.part); // before the store re-renders the step (it checks ownPart)
    store.set(patch, { undoable: false });
  } catch (e) {
    // The last good version stays.
    if (loaded) await restore(undo, store, services).catch(() => {});
    if (!(e instanceof Cancelled)) error = t("problems.applyFailed", { reason: e.message });
  } finally {
    work = null;
    services.rerender();
  }
}

async function restore(u, store, services) {
  const { stlBytes } = await import("../geometry.js");
  const info = await services.engine.call("load", { name: u.part.name, keep_together: true, designed_supports: designedSupportsOf(u.design) }, stlBytes(u.soup));
  if (u.source) services.setPart?.(u.source);
  services.stage.showPart(trianglesOf(info));
  ownPart = partKey(u.part);
  store.set({ part: u.part, design: u.design }, { undoable: false });
}

async function undoLast(store, services) {
  const u = undos.at(-1);
  if (!u || work) return;
  work = t("workshop.undoing");
  services.rerender();
  try {
    await restore(u, store, services);
    undos.pop();
    refused = [];
  } catch (e) {
    if (!(e instanceof Cancelled)) error = e.message;
  } finally {
    work = null;
    services.rerender();
  }
}

/** Add a design fix to the batch, with its edits (they outlive this check). */
function addFix(fix, finding, store) {
  if (fix.steps) {
    openModal({ title: fix.cad ? t("problems.cadTitle") : t("problems.stepsTitle"), body: h("p", {}, fix.text), actions: [{ label: t("ui.close"), variant: "primary" }] });
    return;
  }
  const s = store.get();
  const item = { ...F.pendingItem(fix, finding, null), edits: (fix.editIds ?? []).map((id) => res.design.edits.find((e) => e.id === id)).filter(Boolean) };
  store.set({ pending: [...s.pending.filter((p) => p.id !== item.id), item] });
}

function editPieces(edits) {
  return edits.flatMap((e) => {
    let start = 0;
    return e.pieces.map((n, i) => {
      const piece = { mesh: e.mesh.subarray(start * 9, (start + n) * 9), op: e.piece_ops?.[i] ?? e.op };
      start += n;
      return piece;
    });
  });
}

function showGhosts(store, services, hoverFix = null) {
  const s = store.get();
  const hoverIds = hoverFix?.editIds ?? [];
  const preview = active ? TOOLS[active].preview() : null;
  const key = JSON.stringify([active, designItems(s).map((p) => p.id), hoverIds, store.deps("model"), preview?.id ?? null]);
  if (key === ghostKey) return;
  ghostKey = key;
  const pending = designItems(s).flatMap(editsOf);
  const hover = hoverIds.map((id) => res?.design?.edits.find((e) => e.id === id)).filter((e) => e && !pending.includes(e));
  const shown = preview ? [{ ...preview, mesh: preview.mesh instanceof Float32Array ? preview.mesh : f32(preview.mesh) }] : [];
  services.stage.showGhosts(editPieces([...pending, ...hover, ...shown]));
  if (active && preview && shown[0]?.mesh?.length) {
    const labels = ghostLabels(active, preview, t);
    const anchor = meshTopCenter(shown[0].mesh) ?? lastPick?.point ?? null;
    services.stage.showGhostLabels(anchor, labels);
  } else {
    services.stage.clearGhostLabels();
  }
}

/** Turning is for the part before it's changed: applied and waiting changes are placed in the coordinates they were
 * made in (and a STEP part's edits replay on its turned solid), so they'd land in the wrong place after a turn. */
function canTurn(s, services) {
  const src = services.getPart?.();
  return !s.design.length && !designItems(s).length && !(src?.stepEdits ?? []).some((e) => e.op !== "turn");
}

/** Turn the part itself by ``rotation`` (T-729): the turned triangles go in the engine and on the stage like an applied
 * change, so the check, the tools and every pick see the part as it prints, with up = +Z as before. The total turn
 * from the file rides on the part (``turn``); a STEP part carries it as a first ``turn`` edit for the write-back. */
async function turnPart(rotation, name, store, services) {
  const s = store.get();
  if (work || !canTurn(s, services)) return;
  turnPick = false;
  turnNote = null;
  stopRotate(services);
  work = t("workshop.turn.turning");
  error = null;
  services.rerender();
  try {
    const src = services.getPart?.() ?? {};
    const turn = tidy(mul(rotation, s.part.turn ?? IDENTITY));
    const turned = !isIdentity(turn);
    const step = src.stepBytes ? { stepEdits: turned ? [{ id: "turn", op: "turn", title: "turn", rotation: turn }] : [] } : {};
    const fileName = /\.stl$/i.test(s.part.name) ? s.part.name : `${(s.part.original ?? s.part.name).replace(/\.(stl|3mf|step|stp)$/i, "")}.stl`;
    const part = await loadSoup(turnSoup(services.stage.partTriangles(), rotation), fileName, { ...src, ...step }, s, services);
    Object.assign(part, { turn: turned ? turn : null, turnName: turned ? name : null });
    ownPart = partKey(part);
    turnOpts = null;
    store.set({ part }, { undoable: false });
  } catch (e) {
    if (!(e instanceof Cancelled)) error = e.message;
  } finally {
    work = null;
    services.rerender();
  }
}

/** "Rotate" (T-756): OrcaSlicer-style rings on the part, turned by dragging (no numbers). The shown part turns while
 * dragging; "Apply turn" turns the real part once, like the other turns. */
function startRotate(store, services) {
  turnPick = false;
  turnNote = null;
  services.stage.orient(null);
  rotating = openRotateGizmo(services.stage, {
    onChange: () => services.rerender(),
    onCancel: () => { rotating = null; services.rerender(); },
  });
  services.rerender();
}

function stopRotate(services, keep = false) {
  if (!rotating) return null;
  const r = keep ? rotating.apply() : (rotating.cancel(), null);
  rotating = null;
  services.rerender?.();
  return r;
}

function applyRotate(store, services) {
  const r = stopRotate(services, true);
  if (r) turnPart(r, null, store, services);
}

/** A click while "Put a face on the bed" waits: a flat face goes down onto the bed. */
function pickBedFace(hit, store, services) {
  const normal = hit.kind === "face" && hit.info?.kind === "flat" ? hit.info.normal : null;
  if (!normal) {
    turnNote = t("workshop.turn.notFlat");
    services.rerender();
    return;
  }
  turnPart(faceDown(normal), null, store, services);
}

async function suggestTurns(store, services) {
  if (work) return;
  const key = keyOf(store);
  work = t("workshop.turn.finding");
  error = null;
  services.rerender();
  try {
    const r = await services.engine.call("orientations", { profile: toolsProfile(store.get()), top: 3 });
    turnOpts = { key, list: (r.orientations ?? []).map((o) => ({ name: o.label, up: o.up, rotation: o.rotation, support: o.support_summary })) };
  } catch (e) {
    if (!(e instanceof Cancelled)) error = e.message;
  } finally {
    work = null;
    services.rerender();
  }
}

/** "Which way up?" (T-729): turn the part the way it prints before using the tools, by a face to put on the bed, a
 * quarter turn, or one of the engine's best ways up (shown on the bed while pointed at). */
function turnBox(store, services) {
  const s = store.get();
  const now = s.part.turnName ? t("workshop.turn.nowNamed", { name: s.part.turnName }) : t(s.part.turn ? "workshop.turn.nowTurned" : "workshop.turn.nowFile");
  const sec = h("section", { class: "shop-sec shop-turn", dataset: { role: "shop-turn" } }, h("h3", {}, t("workshop.turn.title")),
    h("p", { class: "ui-hint" }, t("workshop.turn.hint")), h("p", { class: "shop-turn__now", dataset: { role: "shop-turn-now" } }, now));
  if (!canTurn(s, services)) {
    sec.append(h("p", { class: "ui-hint", dataset: { role: "shop-turn-locked" } }, t("workshop.turn.locked")));
    return sec;
  }
  const busy = Boolean(work);
  const button = (role, label, onClick, variant = "secondary") => {
    const b = Button({ label, size: "small", variant, disabled: busy, onClick });
    b.dataset.role = role;
    b.dataset.focusKey = role;
    return b;
  };
  if (rotating) {
    sec.append(h("p", { class: "ui-hint", role: "status", dataset: { role: "shop-turn-rotating" } }, t("workshop.turn.rotateHint")),
      h("div", { class: "shop-turn__buttons" },
        button("shop-turn-apply", t("workshop.turn.rotateApply"), () => applyRotate(store, services), "primary"),
        button("shop-turn-cancel", t("ui.cancel"), () => stopRotate(services), "ghost")));
    if (!rotating.turned()) sec.querySelector('[data-role="shop-turn-apply"]').disabled = true;
    return sec;
  }
  const quick = (k) => button(`shop-turn-${k}`, t(`workshop.turn.${k}`), () => turnPart(QUICK_TURNS[k], null, store, services));
  sec.append(h("div", { class: "shop-turn__buttons" },
    button("shop-turn-rotate", t("workshop.turn.rotate"), () => startRotate(store, services), "primary"),
    button("shop-turn-face", t(turnPick ? "workshop.turn.stopFace" : "workshop.turn.face"), () => { turnPick = !turnPick; turnNote = null; services.rerender(); }, turnPick ? "primary" : "secondary"),
    quick("forward"), quick("side"), quick("flip")));
  if (turnPick) sec.append(h("p", { class: turnNote ? "is-warn" : "ui-hint", role: "status", dataset: { role: "shop-turn-pick" } }, turnNote ?? t("workshop.turn.faceHint")));
  const opts = turnOpts?.key === keyOf(store) ? turnOpts.list : null;
  if (opts?.length) {
    sec.append(h("p", { class: "ui-hint" }, t("workshop.turn.optionsHint")), h("div", { class: "shop-turn__opts", dataset: { role: "shop-turn-options" } }, opts.map((o) => {
      const b = button("shop-turn-option", o.support ? t("workshop.turn.option", { name: o.name, support: o.support }) : o.name, () => turnPart(o.rotation, o.name, store, services));
      b.addEventListener("mouseenter", () => services.stage.orient(o.up));
      b.addEventListener("focus", () => services.stage.orient(o.up));
      b.addEventListener("mouseleave", () => services.stage.orient(null));
      b.addEventListener("blur", () => services.stage.orient(null));
      return b;
    })));
  } else {
    sec.append(h("div", { class: "shop-turn__buttons" }, button("shop-turn-best", t("workshop.turn.best"), () => suggestTurns(store, services), "ghost")));
  }
  if (s.part.turn) sec.append(h("div", { class: "shop-turn__buttons" }, button("shop-turn-reset", t("workshop.turn.reset"), () => turnPart(transpose(s.part.turn), null, store, services), "ghost")));
  return sec;
}

function frameFinding(f, services) {
  const stage = services.stage;
  const rotation = res?.check?.rotation;
  if (!f.bbox || !rotation || !stage.part) { stage.clearMarker(); return; }
  const [lo, hi] = F.turnedBounds(stage.partTriangles(), rotation);
  const corners = F.boxToPart(f.bbox, rotation, lo, hi);
  stage.showMarker(corners, F.severityOf(f));
  stage.frameBox(corners);
  framed = true;
}

function setupRow(store) {
  const s = store.get();
  const catalog = s.catalog;
  const printer = toolsPrinter(s);
  const profile = s.profile ?? {};
  const printerSelect = Select({ label: t("setup.printer"), searchable: true, clearable: false, decideLater: false, value: printer,
    options: Object.entries(catalog.printers).map(([id, p]) => ({ value: id, label: p.name ?? id })),
    onChange: (id) => store.set({ profile: { ...profile, printer: id, nozzle: "" } }) });
  const materialSelect = Select({ label: t("setup.material"), searchable: true, clearable: false, decideLater: false, value: profile.material || "pla",
    options: orderedMaterials(catalog).map((m) => ({ value: m.id, label: m.name ?? m.id, badge: m.owned ? t("setup.owned") : null })),
    onChange: (id) => store.set({ profile: { ...profile, material: id } }) });
  return h("div", { class: "shop-setup" },
    h("div", {}, h("div", { class: "ui-label" }, t("setup.printer")), printerSelect),
    h("div", {}, h("div", { class: "ui-label" }, t("setup.material")), materialSelect));
}

function setStageView(services, mode) {
  settingView = true;
  try { services.stage.setViewMode(mode); } finally { settingView = false; }
}

/** Bounding-box centre of a triangle array in part coordinates, or null when empty. */
function meshCenter(mesh) {
  if (!mesh?.length) return null;
  let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
  for (let i = 0; i < mesh.length; i += 3) {
    const x = mesh[i], y = mesh[i + 1], z = mesh[i + 2];
    if (x < x0) x0 = x; if (x > x1) x1 = x;
    if (y < y0) y0 = y; if (y > y1) y1 = y;
    if (z < z0) z0 = z; if (z > z1) z1 = z;
  }
  return [(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2];
}

/** Top-centre anchor of a ghost mesh in part coordinates so pinned size labels sit cleanly above the feature (T-683). */
function meshTopCenter(mesh) {
  if (!mesh?.length) return null;
  let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
  for (let i = 0; i < mesh.length; i += 3) {
    const x = mesh[i], y = mesh[i + 1], z = mesh[i + 2];
    if (x < x0) x0 = x; if (x > x1) x1 = x;
    if (y < y0) y0 = y; if (y > y1) y1 = y;
    if (z < z0) z0 = z; if (z > z1) z1 = z;
  }
  return [(x0 + x1) / 2, (y0 + y1) / 2, z1];
}

/** Keep the Cut plane centred on the open tool's current feature and square to the clicked face (T-682). */
function syncCutAnchor(services) {
  const preview = active ? TOOLS[active].preview() : null;
  const key = JSON.stringify([active, preview?.id ?? null, lastPick?.point ?? null]);
  if (key === cutAnchorKey && services.stage.cutState) return;
  cutAnchorKey = key;
  const mesh = preview?.mesh ? (preview.mesh instanceof Float32Array ? preview.mesh : f32(preview.mesh)) : null;
  const center = meshCenter(mesh) ?? lastPick?.point ?? null;
  const normal = lastPick?.normal ?? [0, 0, 1];
  services.stage.setCutAnchor(center, normal);
}

function openHand(id, store, services) {
  // The engine does one thing at a time: behind a running check every click with the tool would wait for all of it
  // (minutes on a big part), so the check stops and runs again back on the tool list, where it shows (T-730).
  if (checking) services.engine.cancel();
  if (rotating) { rotating.cancel(); rotating = null; }
  if (active) TOOLS[active].reset(services);
  active = id;
  lastPick = null;
  cutAnchorKey = null;
  setStageView(services, isInsideTool(id) ? "xray" : "solid");
  if (TOOLS[id].onOpen) TOOLS[id].onOpen(store, services);
  else services.rerender();
}

/** Back to the tool list: what Back and "All tools" do while a tool is open (T-680); restores Solid view (T-681). */
function closeHand(services) {
  if (active) TOOLS[active].reset(services);
  active = null;
  lastPick = null;
  cutAnchorKey = null;
  services.stage.clearGhostLabels();
  setStageView(services, "solid");
  services.rerender();
}

const formatCutMm = (v) => t("workshop.cut.at", { mm: (Math.abs(v) < 0.05 ? 0 : v).toFixed(1) });

/** Stage overlay while a hand tool is open: Solid / See-through / Cut view switch (T-681) and Cut controls (T-682). */
function viewBar(services) {
  const mode = services.stage.viewMode ?? "solid";
  const seg = SegmentedControl({
    label: t("workshop.view.label"),
    size: "small",
    value: mode,
    options: [
      { value: "solid", label: t("workshop.view.solid") },
      { value: "xray", label: t("workshop.view.xray") },
      { value: "cut", label: t("workshop.view.cut") },
    ],
    onChange: (v) => {
      if (v === "cut") syncCutAnchor(services);
      setStageView(services, v);
      services.rerender();
    },
  });
  seg.dataset.role = "shop-view-switch";
  // Focus keys let shell.js keep keyboard focus on the chosen control across rerenders.
  for (const btn of seg.querySelectorAll("[role=radio]")) btn.dataset.focusKey = `shop-view-${btn.dataset.value}`;
  const wrap = h("div", { class: "shop-view", dataset: { role: "shop-view" } }, seg);
  if (mode === "cut" && services.stage.cutState) {
    const { range: [lo, hi], offset } = services.stage.cutState;
    const val = h("span", { class: "shop-cut__val num", dataset: { role: "shop-cut-val" } }, formatCutMm(offset));
    const slider = h("input", {
      type: "range", class: "shop-cut__slider",
      min: String(lo), max: String(hi), step: "0.1", value: String(offset),
      "aria-label": t("workshop.cut.move"),
      dataset: { role: "shop-cut-slider", focusKey: "shop-cut-slider" },
    });
    slider.addEventListener("input", () => {
      services.stage.setCutOffset(Number(slider.value));
      val.textContent = formatCutMm(services.stage.cutState.offset);
    });
    const turn = Button({
      label: t("workshop.cut.turn"), size: "small", variant: "ghost",
      onClick: () => { services.stage.turnCut90(); services.rerender(); },
    });
    turn.dataset.role = "shop-cut-turn";
    turn.dataset.focusKey = "shop-cut-turn";
    wrap.append(h("div", { class: "shop-cut", dataset: { role: "shop-cut" } }, slider, val, turn));
  }
  return wrap;
}

/** The example box above the tool list (T-728): pointing at or tabbing to a card plays that tool's worked example
 * (part, click, result) with a sentence on how it works. Updated in place, so hovering never re-renders the panel. */
function demoContent(id) {
  if (!id) return [h("p", { class: "shop-demo__hint" }, t("workshop.demo.hint"))];
  return [toolDemo(id), h("div", { class: "shop-demo__text" }, h("b", {}, t(`workshop.tool.${id}`)), h("p", {}, t(`hand.pic.${id}`)))];
}

function toolCards(go, store, services) {
  const demo = h("div", { class: "shop-demo", dataset: { role: "shop-demo", demo: demoId ?? "" }, "aria-live": "polite" }, ...demoContent(demoId));
  const showDemo = (id) => {
    if (demo.dataset.demo === id) return;
    demoId = id;
    demo.dataset.demo = id;
    demo.replaceChildren(...demoContent(id));
  };
  const card = (c) => h("button", { type: "button", class: "shop-tool", dataset: { tool: c.id },
    onclick: () => (c.hand ? openHand(c.hand, store, services) : c.open(go)),
    // A real mouse move, not mouseenter: the list scrolling under a resting mouse (when a card takes keyboard focus)
    // would otherwise swap the example for whichever card slid under it.
    onmousemove: () => showDemo(c.id), onfocus: () => showDemo(c.id) },
    h("span", { class: "shop-tool__head" }, toolIcon(c.id), h("b", {}, t(`workshop.tool.${c.id}`))),
    h("span", { class: "shop-tool__line" }, t(`workshop.tool.${c.id}.line`)));
  return h("div", { class: "shop-groups", dataset: { role: "shop-tools" } }, demo, GROUPS.map((g) => h("div", { class: "shop-group" },
    h("h4", {}, t(`workshop.group.${g}`)), h("div", { class: "shop-tools" }, TOOL_CARDS.filter((c) => c.group === g).map(card)))));
}

function problemList(store, services) {
  const s = store.get();
  const findings = res.check.findings ?? [];
  const displayFix = (fix) => ({ ...fix, added: F.inBatch(fix, s.pending) });
  const designFixes = (f) => F.fixesFor(f, res.design).filter((x) => x.tag === "design");
  const row = (f) => FindingRow({
    finding: { title: f.short_title ?? f.title, place: f.instance_label, line: f.one_liner ?? f.detail, severity: F.severityOf(f),
      state: designFixes(f).some((x) => F.inBatch(x, s.pending)) ? "pending" : null, fixes: designFixes(f).map(displayFix) },
    expanded: openId === f.finding_id,
    onFocus: () => { openId = f.finding_id; frameFinding(f, services); services.rerender(); },
    onBlur: () => { if (openId === f.finding_id) { openId = null; services.stage.clearMarker(); services.rerender(); } },
    onHoverFix: (fx) => showGhosts(store, services, fx),
    onAdd: (fx) => addFix(designFixes(f).find((x) => x.id === fx.id), f, store),
    onMore: () => openModal({ title: f.title ?? f.short_title, body: h("div", { class: "prob-more" }, f.why && h("p", {}, f.why), f.detail && h("p", { class: "ui-hint" }, f.detail)),
      actions: [{ label: t("ui.close"), variant: "primary" }] }),
  });
  const list = h("div", { class: "prob-list", dataset: { role: "shop-problems" } });
  const groups = F.groupFindings(findings);
  const worse = groups.some((g) => g.impact !== "info");
  for (const g of groups) {
    const rows = h("div", { class: "prob-rows" }, g.findings.map(row));
    const label = t(`problems.group.${g.impact}`);
    if (g.impact === "info" && worse) list.append(Disclosure({ label, summary: String(g.findings.length), content: rows }));
    else list.append(h("section", { class: "prob-group" }, h("h3", {}, label, " ", h("small", {}, String(g.findings.length))), rows));
  }
  const good = F.goodToDo(res.design);
  if (good.length) {
    list.append(h("section", { class: "prob-group prob-group--good" }, h("h3", {}, t("problems.group.good"), " ", h("small", {}, String(good.length))),
      h("div", { class: "prob-rows" }, good.map((g) => {
        const fix = displayFix(g.fix);
        return FindingRow({
          finding: { title: g.title, line: g.line, severity: "good", state: fix.added ? "pending" : null, fixes: [fix] },
          expanded: openId === g.finding_id,
          onFocus: () => { openId = g.finding_id; services.stage.clearMarker(); showGhosts(store, services, g.fix); services.rerender(); },
          onBlur: () => { if (openId === g.finding_id) { openId = null; showGhosts(store, services, null); services.rerender(); } },
          onHoverFix: (fx) => showGhosts(store, services, fx ?? (openId === g.finding_id ? g.fix : null)),
          onAdd: () => addFix(g.fix, null, store),
          onMore: () => openModal({ title: g.title, body: h("p", {}, g.line ?? ""), actions: [{ label: t("ui.close"), variant: "primary" }] }),
        });
      }))));
  }
  if (!groups.some((g) => g.impact !== "info")) list.prepend(h("div", { class: "prob-clear" }, h("b", {}, t("workshop.clear"))));
  return list;
}

function batchBox(store, services) {
  const s = store.get();
  const items = designItems(s);
  const box = h("section", { class: "shop-batch", dataset: { role: "shop-batch" } });
  if (items.length) {
    box.append(h("b", {}, t("ui.pending", { count: items.length })),
      h("ul", { class: "prob-review" }, items.map((p) => h("li", {}, h("span", { class: "prob-review__text" }, p.title),
        Button({ label: t("problems.remove"), size: "small", variant: "ghost", onClick: () => store.set({ pending: store.get().pending.filter((x) => x.id !== p.id) }) })))),
      h("div", { class: "row" },
        Button({ label: t("ui.discard"), size: "small", variant: "ghost", onClick: () => store.set({ pending: s.pending.filter((p) => !items.includes(p)) }) }),
        Button({ label: t("workshop.apply"), variant: "primary", disabled: Boolean(work), onClick: () => apply(store, services) })));
  }
  for (const r of refused) box.append(h("p", { class: "is-warn" }, t("problems.refused", { title: r.title, reason: r.reason })));
  if (s.design.length) {
    box.append(h("p", { class: "ui-hint" }, t("workshop.made", { count: s.design.length, list: s.design.map((d) => d.title) })));
    if (designedSupportsOf(s.design).length) {
      box.append(h("p", { class: "ui-hint", dataset: { role: "shop-ds-hint" } }, t("workshop.designedSupportHint")));
    }
    if (undos.length) box.append(h("div", {}, Button({ label: t("workshop.undo"), size: "small", variant: "ghost", disabled: Boolean(work), onClick: () => undoLast(store, services) })));
  }
  return box.childNodes.length ? box : null;
}

function downloads(store, services) {
  const s = store.get();
  const base = (s.part.original ?? s.part.name).replace(/\.(stl|3mf|step|stp)$/i, "") + (s.design.length ? "_dfm" : "");
  const src = services.getPart?.();
  const row = h("div", { class: "row shop-downloads" },
    Button({ label: t("workshop.stl"), variant: "secondary", disabled: Boolean(work), onClick: async () => {
      const { stlBytes } = await import("../geometry.js");
      download(stlBytes(services.stage.partTriangles()), `${base}.stl`, "model/stl");
    } }));
  if (src?.stepBytes) {
    row.append(Button({ label: t("workshop.step"), variant: "secondary", disabled: Boolean(work), onClick: async () => {
      work = t("done.stepWorking");
      services.rerender();
      try {
        const { stepWithEdits } = await import("../stepwrite.js");
        const r = await stepWithEdits(src.stepBytes, src.stepVolume, src.stepEdits);
        download(r.out, `${base}.step`, "model/step");
        stepNotes = { count: store.get().design.length, lines: stepNoteLines(r.notes ?? []) };
      } catch (e) {
        error = e.message;
      } finally {
        work = null;
        services.rerender();
      }
    } }));
  }
  return h("section", { class: "shop-sec", dataset: { role: "shop-download" } }, h("h3", {}, t("workshop.download")), row,
    src?.stepBytes ? null : h("p", { class: "ui-hint" }, t("workshop.noStep")),
    ...(src?.stepBytes && stepNotes?.count === s.design.length ? stepNotes.lines.map((line) => h("p", { class: "ui-hint" }, line)) : []));
}

/** Clicks on the part go to the open hand tool; keyboard X-ray on the stage keeps the view switch in sync. */
function wire(store, services) {
  services.stage.onViewChange = () => {
    if (!settingView && store.get().step === "workshop" && active) services.rerender();
  };
  if (wired || !services.picker) return;
  wired = true;
  services.picker.on("pick", (hit) => {
    if (store.get().step !== "workshop" || !hit?.point) return;
    if (rotating) return;
    if (!active && turnPick && !work) { pickBedFace(hit, store, services); return; }
    if (!active || TOOLS[active].state.busy) return;
    lastPick = { point: hit.point, normal: hit.info?.normal ?? services.stage.surfaceNormalAt(hit.point) };
    TOOLS[active].onPick?.(hit, store, services);
  });
}

registerStep("workshop", {
  render({ body, stage, store, go, services }) {
    const s = store.get();
    if (!s.catalog?.printers || !s.catalog?.materials) {
      body.append(h("p", { class: "hint step-loading" }, t("setup.loading")));
      return;
    }
    if (!s.part) {
      body.append(Button({ label: t("workshop.toPart"), onClick: () => go("part") }));
      return;
    }
    if (undos.length && partKey(s.part) !== ownPart) undos.length = 0;
    if (rotating && !rotating.alive()) { rotating.close(); rotating = null; } // another part came in (undo, load)
    wire(store, services);
    if (!active && !work && res?.key !== keyOf(store)) Promise.resolve().then(() => !active && !work && res?.key !== keyOf(store) && runCheck(store, services));
    const workLine = () => {
      if (work) body.append(h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, work),
        Button({ label: t("ui.cancel"), variant: "ghost", onClick: () => services.engine.cancel() })));
      if (error) body.append(h("p", { class: "drop-error", role: "alert" }, error));
    };
    if (active) {
      // One hand tool open: its controls first (the clicks on the part are for it), then the batch and download.
      workLine();
      const sec = h("section", { class: "shop-sec shop-hand", dataset: { role: `hand-${active}` } },
        h("div", { class: "shop-hand__head" }, h("h3", {}, t(`workshop.tool.${active}`)),
          Button({ label: t("workshop.allTools"), size: "small", variant: "ghost", onClick: () => closeHand(services) })),
        toolPicture(active));
      TOOLS[active].render({ body: sec, store, services });
      body.append(sec);
      const batch = batchBox(store, services);
      if (batch) body.append(batch);
      body.append(downloads(store, services));
      showGhosts(store, services);
      syncCutAnchor(services);
      stage.append(viewBar(services));
      return;
    }
    body.append(h("p", { class: "ui-hint" }, t("workshop.intro")), setupRow(store), turnBox(store, services));
    workLine();
    const batch = batchBox(store, services);
    if (batch) body.append(batch);
    body.append(h("section", { class: "shop-sec" }, h("h3", {}, t("workshop.tools")), toolCards(go, store, services)));
    if (res?.key === keyOf(store)) {
      body.append(h("section", { class: "shop-sec" }, h("h3", {}, t("workshop.problems")), h("p", { class: "ui-hint" }, t("workshop.problemsHint")),
        problemList(store, services)));
      showGhosts(store, services);
    }
    body.append(downloads(store, services));
  },
  // With a tool open, Back returns to the tool list instead of leaving for the Part step (owner, 2026-12-05).
  back({ services }) {
    return active ? () => closeHand(services) : null;
  },
  leave({ services }) {
    if (rotating) { rotating.cancel(); rotating = null; }
    if (active) TOOLS[active].reset(services);
    active = null;
    turnPick = false;
    turnNote = null;
    services.stage.orient(null);
    lastPick = null;
    cutAnchorKey = null;
    services.stage.onViewChange = null;
    setStageView(services, "solid");
    services.stage.clearGhosts();
    services.stage.clearGhostLabels();
    services.stage.clearMarker();
    services.stage.hideField();
    ghostKey = null;
    if (framed) services.stage.view("iso");
    framed = false;
  },
});
