// More hand tools for the Tools mode (T-666 …), on handtools.js's pattern: click the part, the engine builds the
// change (api/design.py → handshapes.py) and it shows as a ghost; Add to my changes puts it in the Tools step's batch.
// 45° fill (T-666): click the underside of a ledge; it is filled with a slope the printer can build without support.
// Screw hole (T-667): a screw, heat-set insert, bolt or nut hole at the clicked spot, sized from the fastener table.
// Teardrop (T-668): click a sideways round hole; its top becomes a 90° point or a flat roof, so it doesn't sag.
// Gussets (T-669): click an inside corner; triangles spread along it tie the two faces together.
// Mouse ears (T-670): thin pads on the bed at a corner you click, or at every sharp corner.
// Counterbore bridge (T-671): click a downward-facing stepped hole; add two bridge step layers or a one-layer cover.
// Magnet pocket (T-672): click a flat face; an open pocket, a closed pause-drop pocket, or a snap-in side slot.
// Snap-fit clip (T-676): click a side face; a cantilever clip flat along the bed (layers along the arm) or its catch.
// Hollow solid (T-677): on STEP parts, click a face to open (or keep closed) and shell to even 1.5–2.5 mm walls.
// Living hinge (T-678): click the fold line on a part flat on the bed (PETG / nylon / TPU only); leaves a 2-layer strip.
import { h } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";
import { call, makeTool, status } from "./handtools.js";
import { createPlacement } from "./placeface.js";
import { createLayerView } from "./layerview.js";

/** A tool that asks again with the same click when a number changes. */
const again = (tool, store, services) => { if (tool.state.point) tool.ask(store, services); };
const pickAt = (tool) => (hit, store, services) => { tool.state.point = hit.point; tool.ask(store, services); };

// ---------- 45° fill under a ledge ----------

const ledgeState = { angle: 45, point: null, edit: null, error: null, busy: false };
export const ledgeTool = makeTool("ledge", ledgeState,
  (s, services) => call(services, "hand_ledge", { point: ledgeState.point, up: TOOLS_UP, angle: ledgeState.angle, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    body.append(h("p", { class: "ui-hint" }, t("hand.ledge.how")),
      NumberField({ label: t("hand.ledge.angle"), value: st.angle, min: 30, max: 60, units: [{ value: "deg", label: "°" }],
        onChange: (v) => { if (v != null && v !== st.angle) { st.angle = v; again(tool, store, services); } } }),
      h("p", { class: "ui-hint" }, t("hand.ledge.angleHint")));
    status(tool, body, store, services, st.point ? null : t("hand.ledge.pick"));
  });
ledgeTool.fresh = () => ({ point: null });
ledgeTool.onPick = pickAt(ledgeTool);

// ---------- Screw holes, inserts and nut pockets ----------

const holeState = { size: "M3", kind: "insert", depth: null, boss: true, point: null, edit: null, error: null, busy: false };
export const holeTool = makeTool("hole", holeState,
  (s, services) => call(services, "hand_hole", { point: holeState.point, up: TOOLS_UP, size: holeState.size, kind: holeState.kind,
    depth: holeState.depth, boss: holeState.boss, profile: toolsProfile(s), pattern: holePlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const blind = st.kind === "screw" || st.kind === "insert";
    body.append(h("p", { class: "ui-hint" }, t("hand.hole.how")),
      SegmentedControl({ label: t("hand.hole.kind"), size: "small", value: st.kind, options: ["insert", "screw", "bolt", "nut"].map((v) => ({ value: v, label: t(`hand.hole.${v}`) })),
        onChange: (v) => set({ kind: v, depth: null }) }),
      h("p", { class: "ui-hint" }, t(`hand.hole.${st.kind}.line`)),
      SegmentedControl({ label: t("hand.hole.size"), size: "small", value: st.size, options: ["M2", "M2.5", "M3", "M4", "M5", "M6"].map((v) => ({ value: v, label: v })),
        onChange: (v) => set({ size: v }) }));
    if (blind) {
      body.append(NumberField({ label: t("hand.hole.depth"), value: st.depth ?? "", min: 1, max: 60, units: [{ value: "mm", label: "mm" }],
          onChange: (v) => { if (v !== st.depth && !(v == null && st.depth == null)) set({ depth: v }); } }),
        h("p", { class: "ui-hint" }, t("hand.hole.depthHint")),
        SegmentedControl({ label: t("hand.hole.thin"), size: "small", value: st.boss ? "boss" : "shallow", options: ["boss", "shallow"].map((v) => ({ value: v, label: t(`hand.hole.${v}`) })),
          onChange: (v) => set({ boss: v === "boss" }) }));
    }
    holePlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.hole.pick"));
  });
const holePlace = createPlacement(holeTool, { pattern: true });
holeTool.fresh = () => ({ point: null });
holeTool.onPick = (hit, store, services) => holePlace.pick(hit, store, services);

// ---------- Teardrop or flat roof for a sideways hole ----------

const roofState = { shape: "teardrop", point: null, edit: null, error: null, busy: false };
export const roofTool = makeTool("roof", roofState,
  (s, services) => call(services, "hand_roof", { point: roofState.point, up: TOOLS_UP, shape: roofState.shape }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    body.append(h("p", { class: "ui-hint" }, t("hand.roof.how")),
      SegmentedControl({ label: t("hand.roof.shape"), size: "small", value: st.shape, options: ["teardrop", "flat"].map((v) => ({ value: v, label: t(`hand.roof.${v}`) })),
        onChange: (v) => { st.shape = v; again(tool, store, services); services.rerender(); } }),
      h("p", { class: "ui-hint" }, t(`hand.roof.${st.shape}.line`)));
    status(tool, body, store, services, st.point ? null : t("hand.roof.pick"));
  });
roofTool.fresh = () => ({ point: null });
roofTool.onPick = pickAt(roofTool);

// ---------- Gussets at an inside corner ----------

const gussetState = { size: 8, thickness: null, count: 3, point: null, edit: null, error: null, busy: false };
export const gussetTool = makeTool("gussets", gussetState,
  (s, services) => call(services, "hand_gussets", { point: gussetState.point, up: TOOLS_UP, size: gussetState.size, thickness: gussetState.thickness,
    count: gussetState.count, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const num = (key, label, opts) => NumberField({ label, value: st[key] ?? "", ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null) && (v != null || key === "thickness")) { st[key] = v; again(tool, store, services); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.gussets.how")),
      h("div", { class: "shop-fields" }, num("count", t("hand.gussets.count"), { min: 1, max: 20 }),
        num("size", t("hand.gussets.size"), { min: 2, max: 60, units: [{ value: "mm", label: "mm" }] }),
        num("thickness", t("hand.gussets.thickness"), { min: 0.4, max: 20, units: [{ value: "mm", label: "mm" }] })),
      h("p", { class: "ui-hint" }, t("hand.gussets.auto")));
    status(tool, body, store, services, st.point ? null : t("hand.gussets.pick"));
  });
gussetTool.fresh = () => ({ point: null });
gussetTool.onPick = pickAt(gussetTool);

// ---------- Mouse ears at the corners on the bed ----------

const earState = { where: "corner", diameter: 10, layers: 1, point: null, edit: null, error: null, busy: false };
const earsReady = () => earState.where === "all" || earState.point;
export const earTool = makeTool("ears", earState,
  (s, services) => call(services, "hand_ears", { point: earState.point ?? [0, 0, 0], up: TOOLS_UP, diameter: earState.diameter,
    layers: earState.layers, every: earState.where === "all", profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const ask = () => { if (earsReady()) tool.ask(store, services); };
    const num = (key, label, opts) => NumberField({ label, value: st[key], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) { st[key] = v; ask(); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.ears.how")),
      SegmentedControl({ label: t("hand.ears.where"), size: "small", value: st.where, options: ["corner", "all"].map((v) => ({ value: v, label: t(`hand.ears.${v}`) })),
        onChange: (v) => { st.where = v; st.edit = null; ask(); services.rerender(); } }),
      h("div", { class: "shop-fields" }, num("diameter", t("hand.ears.diameter"), { min: 4, max: 30, units: [{ value: "mm", label: "mm" }] }),
        num("layers", t("hand.ears.layers"), { min: 1, max: 3 })),
      h("p", { class: "ui-hint" }, t("hand.ears.layersHint")));
    status(tool, body, store, services, earsReady() ? null : t("hand.ears.pick"));
  });
earTool.fresh = () => ({ point: null, where: "corner" });
earTool.onPick = (hit, store, services) => { earState.where = "corner"; earState.point = hit.point; earTool.ask(store, services); };

// ---------- Counterbore bridge trick ----------

const bridgeState = { kind: "steps", point: null, edit: null, error: null, busy: false };
export const bridgeTool = makeTool("bridge", bridgeState,
  (s, services) => call(services, "hand_bridge", { point: bridgeState.point, up: TOOLS_UP, kind: bridgeState.kind, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    body.append(h("p", { class: "ui-hint" }, t("hand.bridge.how")),
      SegmentedControl({ label: t("hand.bridge.kind"), size: "small", value: st.kind, options: ["steps", "cover"].map((v) => ({ value: v, label: t(`hand.bridge.${v}`) })),
        onChange: (v) => { st.kind = v; again(tool, store, services); services.rerender(); } }),
      h("p", { class: "ui-hint" }, t(`hand.bridge.${st.kind}.line`)));
    status(tool, body, store, services, st.point ? null : t("hand.bridge.pick"));
    bridgeLayers.render({ body, store, services });
  });
const bridgeLayers = createLayerView(bridgeTool, "bridge", {
  meta: (edit, st) => ({ kind: edit.intent?.params?.kind ?? st.kind }),
});
bridgeTool.fresh = () => ({ point: null });
bridgeTool.onPick = pickAt(bridgeTool);

// ---------- Magnet pocket ----------

const magnetState = { kind: "open", diameter: 6, height: 2, point: null, edit: null, error: null, busy: false };
export const magnetTool = makeTool("magnet", magnetState,
  (s, services) => call(services, "hand_magnet", { point: magnetState.point, up: TOOLS_UP, diameter: magnetState.diameter,
    height: magnetState.height, kind: magnetState.kind, profile: toolsProfile(s), pattern: magnetPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const num = (key, label, opts) => NumberField({ label, value: st[key], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) { st[key] = v; again(tool, store, services); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.magnet.how")),
      SegmentedControl({ label: t("hand.magnet.kind"), size: "small", value: st.kind, options: ["open", "closed", "slot"].map((v) => ({ value: v, label: t(`hand.magnet.${v}`) })),
        onChange: (v) => { st.kind = v; again(tool, store, services); services.rerender(); } }),
      h("p", { class: "ui-hint" }, t(`hand.magnet.${st.kind}.line`)),
      h("div", { class: "shop-fields" }, num("diameter", t("hand.magnet.diameter"), { min: 2, max: 50, units: [{ value: "mm", label: "mm" }] }),
        num("height", t("hand.magnet.height"), { min: 0.5, max: 25, units: [{ value: "mm", label: "mm" }] })));
    magnetPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.magnet.pick"));
    magnetLayers.render({ body, store, services });
  });
const magnetPlace = createPlacement(magnetTool, { pattern: true });
const magnetLayers = createLayerView(magnetTool, "magnet", {
  enabled: (st, edit) => (edit?.intent?.params?.kind ?? st.kind) === "closed",
  meta: (edit) => ({
    pause_layer: edit.pause_layer,
    pause_z_mm: edit.pause_z_mm,
    top_z_mm: edit.top_z_mm,
  }),
});
magnetTool.fresh = () => ({ point: null });
magnetTool.onPick = (hit, store, services) => magnetPlace.pick(hit, store, services);

// ---------- Snap-fit clip ----------

const clipState = { kind: "clip", length: 12, thickness: 1.5, width: 6, point: null, edit: null, error: null, busy: false };
export const clipTool = makeTool("clip", clipState,
  (s, services) => call(services, "hand_clip", { point: clipState.point, up: TOOLS_UP, kind: clipState.kind,
    length: clipState.length, thickness: clipState.thickness, width: clipState.width, profile: toolsProfile(s), pattern: clipPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const num = (key, label, opts) => NumberField({ label, value: st[key], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) { st[key] = v; again(tool, store, services); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.clip.how")),
      SegmentedControl({ label: t("hand.clip.kind"), size: "small", value: st.kind, options: ["clip", "catch"].map((v) => ({ value: v, label: t(`hand.clip.${v}`) })),
        onChange: (v) => { st.kind = v; again(tool, store, services); services.rerender(); } }),
      h("p", { class: "ui-hint" }, t(`hand.clip.${st.kind}.line`)),
      h("div", { class: "shop-fields" },
        ...(st.kind === "clip" ? [num("length", t("hand.clip.length"), { min: 5, max: 40, units: [{ value: "mm", label: "mm" }] }),
          num("thickness", t("hand.clip.thickness"), { min: 1, max: 5, units: [{ value: "mm", label: "mm" }] })] : []),
        num("width", t("hand.clip.width"), { min: 3, max: 30, units: [{ value: "mm", label: "mm" }] })));
    clipPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.clip.pick"));
  });
const clipPlace = createPlacement(clipTool, { pattern: true });
clipTool.fresh = () => ({ point: null });
clipTool.onPick = (hit, store, services) => clipPlace.pick(hit, store, services);

// ---------- Hollow out a solid block (STEP parts) ----------

const hollowState = { mode: "open", wall: 2, point: null, edit: null, error: null, busy: false };
const hollowReady = () => hollowState.mode === "closed" || Boolean(hollowState.point);
export const hollowTool = makeTool("hollow", hollowState,
  async (_s, services) => {
    const src = services.getPart?.();
    if (!src?.stepBytes) throw new Error(t("hand.hollow.needStep"));
    const { stepHollowPreview } = await import("../stepwrite.js");
    const open = hollowState.mode === "open";
    const wall = Math.min(2.5, Math.max(1.5, Number(hollowState.wall) || 2));
    const hollow = { wall, open, point: open ? hollowState.point : null };
    const r = await stepHollowPreview(src.stepBytes, src.stepVolume, src.stepEdits ?? [], hollow);
    const cm3 = (r.removedVolume / 1000).toFixed(1);
    const id = `hand-hollow-${open ? "open" : "closed"}-${wall.toFixed(1)}` +
      (open && hollowState.point ? `-${hollowState.point.map((v) => Math.round(v * 10)).join("_")}` : "");
    return {
      id,
      rule: "hand_hollow",
      title: open ? t("hand.hollow.titleOpen", { wall }) : t("hand.hollow.titleClosed", { wall }),
      description: open ? t("hand.hollow.descOpen", { wall, cm3 }) : t("hand.hollow.descClosed", { wall, cm3 }),
      op: "cut",
      mesh: r.cavitySoup,
      pieces: r.cavitySoup.length ? [r.cavitySoup.length / 9] : [],
      warnings: open ? [] : [t("hand.hollow.closedWarn")],
      intent: { op: "hollow", params: { wall_mm: wall, open }, refs: open ? { point: hollowState.point } : {} },
    };
  },
  (tool, { body, store, services }) => {
    const st = tool.state;
    const src = services.getPart?.();
    if (!src?.stepBytes) {
      body.append(h("p", { class: "ui-hint", dataset: { role: "hollow-need-step" } }, t("hand.hollow.needStep")));
      return;
    }
    const ask = () => { if (hollowReady()) tool.ask(store, services); };
    body.append(h("p", { class: "ui-hint" }, t("hand.hollow.how")),
      SegmentedControl({ label: t("hand.hollow.mode"), size: "small", value: st.mode,
        options: ["open", "closed"].map((v) => ({ value: v, label: t(`hand.hollow.${v}`) })),
        onChange: (v) => { st.mode = v; st.edit = null; ask(); services.rerender(); } }),
      h("p", { class: "ui-hint" }, t(`hand.hollow.${st.mode}.line`)),
      NumberField({ label: t("hand.hollow.wall"), value: st.wall, min: 1.5, max: 2.5, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.wall) { st.wall = v; ask(); } } }),
      h("p", { class: "ui-hint" }, t("hand.hollow.wallHint")));
    status(tool, body, store, services, hollowReady() ? null : t("hand.hollow.pick"));
  });
hollowTool.fresh = () => ({ point: null, mode: "open" });
hollowTool.onPick = (hit, store, services) => {
  if (!services.getPart?.()?.stepBytes) return;
  hollowState.point = hit.point;
  hollowTool.ask(store, services);
};

// ---------- Living hinge ----------

const HINGE_OK_BASES = new Set(["petg", "pa_cf", "tpu_95a"]);
function hingeMaterial(s) {
  const id = toolsProfile(s).material || "pla";
  const m = s.catalog?.materials?.[id];
  const base = (m?.based_on ?? id).toLowerCase();
  const label = m?.name ?? id;
  const low = label.toLowerCase();
  const isPla = base === "pla" || base === "pla_plus" || low.includes("pla");
  const ok = HINGE_OK_BASES.has(base) || (!isPla && /(petg|nylon|tpu)/.test(low));
  return { ok, isPla, label };
}

const hingeState = { gap: 1.5, direction: "auto", point: null, edit: null, error: null, busy: false };
export const hingeTool = makeTool("hinge", hingeState,
  (s, services) => call(services, "hand_hinge", { point: hingeState.point, up: TOOLS_UP, gap: hingeState.gap,
    direction: hingeState.direction, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const mat = hingeMaterial(store.get());
    if (!mat.ok) {
      body.append(h("p", { class: "is-warn", dataset: { role: "hinge-no-material" } },
        mat.isPla ? t("hand.hinge.noPla") : t("hand.hinge.noMaterial", { material: mat.label })));
      return;
    }
    body.append(h("p", { class: "ui-hint" }, t("hand.hinge.how")),
      SegmentedControl({ label: t("hand.hinge.direction"), size: "small", value: st.direction,
        options: ["auto", "x", "y"].map((v) => ({ value: v, label: t(`hand.hinge.dir.${v}`) })),
        onChange: (v) => { st.direction = v; again(tool, store, services); services.rerender(); } }),
      NumberField({ label: t("hand.hinge.gap"), value: st.gap, min: 1, max: 4, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.gap) { st.gap = v; again(tool, store, services); } } }));
    hingePlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.hinge.pick"));
  });
const hingePlace = createPlacement(hingeTool);
hingeTool.fresh = () => ({ point: null });
hingeTool.onPick = (hit, store, services) => {
  if (!hingeMaterial(store.get()).ok) return;
  hingePlace.pick(hit, store, services);
};

// ---------- Side nut slot (T-700) ----------

const nutSlotState = { size: "M3", depth: null, point: null, edit: null, error: null, busy: false };
export const nutSlotTool = makeTool("nutslot", nutSlotState,
  (s, services) => call(services, "hand_nut_slot", { point: nutSlotState.point, up: TOOLS_UP, size: nutSlotState.size,
    depth: nutSlotState.depth, profile: toolsProfile(s), pattern: nutSlotPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    body.append(h("p", { class: "ui-hint" }, t("hand.nutslot.how")),
      SegmentedControl({ label: t("hand.nutslot.size"), size: "small", value: st.size,
        options: ["M2", "M2.5", "M3", "M4", "M5", "M6"].map((v) => ({ value: v, label: v })),
        onChange: (v) => set({ size: v }) }),
      NumberField({ label: t("hand.nutslot.depth"), value: st.depth ?? "", min: 0.8, max: 60, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v !== st.depth && !(v == null && st.depth == null)) set({ depth: v }); } }),
      h("p", { class: "ui-hint" }, t("hand.nutslot.depthHint")));
    nutSlotPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.nutslot.pick"));
  });
const nutSlotPlace = createPlacement(nutSlotTool, { pattern: true });
nutSlotTool.fresh = () => ({ point: null });
nutSlotTool.onPick = (hit, store, services) => nutSlotPlace.pick(hit, store, services);

// ---------- Elephant-foot chamfer on all bottom edges (T-701) ----------

const footChamferState = { size: 0.5, holes: true, edit: null, error: null, busy: false };
export const footChamferTool = makeTool("footchamfer", footChamferState,
  (s, services) => call(services, "hand_foot_chamfer", { up: TOOLS_UP, size: footChamferState.size,
    holes: footChamferState.holes, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); tool.ask(store, services); };
    body.append(h("p", { class: "ui-hint" }, t("hand.footchamfer.how")),
      NumberField({ label: t("hand.footchamfer.size"), value: st.size, min: 0.2, max: 1.5, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.size) set({ size: v }); } }),
      h("p", { class: "ui-hint" }, t("hand.footchamfer.sizeHint")),
      SegmentedControl({ label: t("hand.footchamfer.edges"), size: "small", value: st.holes ? "all" : "outer",
        options: ["all", "outer"].map((v) => ({ value: v, label: t(`hand.footchamfer.${v}`) })),
        onChange: (v) => set({ holes: v === "all" }) }));
    if (!st.edit && !st.busy) {
      body.append(Button({ label: t("hand.footchamfer.preview"), size: "small", variant: "secondary",
        onClick: () => tool.ask(store, services) }));
    }
    status(tool, body, store, services, null);
  });
footChamferTool.onOpen = (store, services) => footChamferTool.ask(store, services);
footChamferTool.onPick = (_hit, store, services) => footChamferTool.ask(store, services);

// ---------- Mounting boss / PCB standoff (T-703) ----------

const bossState = { kind: "insert", size: "M3", height: 10, diameter: null, base: "foot", point: null, edit: null, error: null, busy: false };
export const bossTool = makeTool("boss", bossState,
  (s, services) => call(services, "hand_boss", { point: bossState.point, up: TOOLS_UP, size: bossState.size,
    kind: bossState.kind, height: bossState.height, diameter: bossState.diameter,
    foot: bossState.base !== "none", ribs: bossState.base === "ribs", profile: toolsProfile(s), pattern: bossPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null) && (v != null || key === "diameter")) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.boss.how")),
      SegmentedControl({ label: t("hand.boss.kind"), size: "small", value: st.kind,
        options: ["insert", "screw", "plain"].map((v) => ({ value: v, label: t(`hand.boss.${v}`) })),
        onChange: (v) => set({ kind: v, diameter: null }) }),
      SegmentedControl({ label: t("hand.boss.size"), size: "small", value: st.size,
        options: ["M2", "M2.5", "M3", "M4", "M5", "M6"].map((v) => ({ value: v, label: v })),
        onChange: (v) => set({ size: v, diameter: null }) }),
      h("div", { class: "shop-fields" },
        num("height", t("hand.boss.height"), { min: 3, max: 60 }),
        num("diameter", t("hand.boss.diameter"), { min: 3, max: 40 })),
      h("p", { class: "ui-hint" }, t("hand.boss.diameterHint")),
      SegmentedControl({ label: t("hand.boss.base"), size: "small", value: st.base,
        options: ["foot", "ribs", "none"].map((v) => ({ value: v, label: t(`hand.boss.base.${v}`) })),
        onChange: (v) => set({ base: v }) }));
    bossPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.boss.pick"));
  });
const bossPlace = createPlacement(bossTool, { pattern: true });
bossTool.fresh = () => ({ point: null });
bossTool.onPick = (hit, store, services) => bossPlace.pick(hit, store, services);

// ---------- Rubber foot / bumper recess (T-704) ----------

const footRecessState = { diameter: 10, depth: 1.5, point: null, edit: null, error: null, busy: false };
export const footRecessTool = makeTool("footrecess", footRecessState,
  (s, services) => call(services, "hand_foot_recess", { point: footRecessState.point, up: TOOLS_UP,
    diameter: footRecessState.diameter, depth: footRecessState.depth, profile: toolsProfile(s), pattern: footRecessPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const num = (key, label, opts) => NumberField({ label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) { st[key] = v; again(tool, store, services); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.footrecess.how")),
      h("div", { class: "shop-fields" },
        num("diameter", t("hand.footrecess.diameter"), { min: 4, max: 40 }),
        num("depth", t("hand.footrecess.depth"), { min: 0.4, max: 10 })),
      h("p", { class: "ui-hint" }, t("hand.footrecess.depthHint")));
    footRecessPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.footrecess.pick"));
  });
const footRecessPlace = createPlacement(footRecessTool, { pattern: true });
footRecessTool.fresh = () => ({ point: null });
footRecessTool.onPick = (hit, store, services) => footRecessPlace.pick(hit, store, services);

// ---------- Keyhole wall-mount slot (T-705) ----------

const keyholeState = { size: "M4", length: 10, wall: 2, angle: 0, point: null, edit: null, error: null, busy: false };
export const keyholeTool = makeTool("keyhole", keyholeState,
  (s, services) => call(services, "hand_keyhole", { point: keyholeState.point, up: TOOLS_UP, size: keyholeState.size,
    length: keyholeState.length, wall: keyholeState.wall, angle: keyholeState.angle, profile: toolsProfile(s), pattern: keyholePlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({ label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.keyhole.how")),
      SegmentedControl({ label: t("hand.keyhole.size"), size: "small", value: st.size,
        options: ["M3", "M4", "M5"].map((v) => ({ value: v, label: v })),
        onChange: (v) => set({ size: v }) }),
      h("div", { class: "shop-fields" },
        num("length", t("hand.keyhole.length"), { min: 6, max: 30 }),
        num("wall", t("hand.keyhole.wall"), { min: 1.2, max: 6 })),
      SegmentedControl({ label: t("hand.keyhole.angle"), size: "small", value: String(st.angle),
        options: ["0", "90", "180", "270"].map((v) => ({ value: v, label: `${v}°` })),
        onChange: (v) => set({ angle: Number(v) }) }));
    keyholePlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.keyhole.pick"));
  });
const keyholePlace = createPlacement(keyholeTool, { pattern: true });
keyholeTool.fresh = () => ({ point: null });
keyholeTool.onPick = (hit, store, services) => keyholePlace.pick(hit, store, services);

// ---------- Zip-tie slot & anchor bridge (T-706) ----------

const ziptieState = { kind: "through", size: "standard", bridge: 5, angle: 0, point: null, edit: null, error: null, busy: false };
export const ziptieTool = makeTool("ziptie", ziptieState,
  (s, services) => call(services, "hand_ziptie", { point: ziptieState.point, up: TOOLS_UP, kind: ziptieState.kind,
    size: ziptieState.size, bridge: ziptieState.bridge, angle: ziptieState.angle, profile: toolsProfile(s), pattern: ziptiePlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    body.append(h("p", { class: "ui-hint" }, t("hand.ziptie.how")),
      SegmentedControl({ label: t("hand.ziptie.kind"), size: "small", value: st.kind,
        options: ["through", "bridge"].map((v) => ({ value: v, label: t(`hand.ziptie.${v}`) })),
        onChange: (v) => set({ kind: v }) }),
      h("p", { class: "ui-hint" }, t(`hand.ziptie.${st.kind}.line`)),
      SegmentedControl({ label: t("hand.ziptie.size"), size: "small", value: st.size,
        options: ["small", "standard", "heavy"].map((v) => ({ value: v, label: t(`hand.ziptie.size.${v}`) })),
        onChange: (v) => set({ size: v }) }));
    if (st.kind === "bridge") {
      body.append(NumberField({ label: t("hand.ziptie.bridgeLen"), value: st.bridge, min: 3, max: 15, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.bridge) set({ bridge: v }); } }));
    }
    body.append(SegmentedControl({ label: t("hand.ziptie.angle"), size: "small", value: String(st.angle),
      options: ["0", "90"].map((v) => ({ value: v, label: `${v}°` })),
      onChange: (v) => set({ angle: Number(v) }) }));
    ziptiePlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.ziptie.pick"));
  });
const ziptiePlace = createPlacement(ziptieTool, { pattern: true });
ziptieTool.fresh = () => ({ point: null });
ziptieTool.onPick = (hit, store, services) => ziptiePlace.pick(hit, store, services);

// ---------- Press-fit pin & crush-rib hole (T-707) ----------

const pressFitState = { kind: "hole", diameter: 6, length: 8, ribs: null, point: null, edit: null, error: null, busy: false };
export const pressFitTool = makeTool("pressfit", pressFitState,
  (s, services) => call(services, "hand_press_fit", { point: pressFitState.point, up: TOOLS_UP, kind: pressFitState.kind,
    diameter: pressFitState.diameter, length: pressFitState.length, ribs: pressFitState.ribs, profile: toolsProfile(s), pattern: pressFitPlace.pattern() }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({ label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); } });
    const ribOpts = st.kind === "hole"
      ? [{ value: "auto", label: t("hand.pressfit.ribs.auto") }, { value: "3", label: "3" }, { value: "4", label: "4" }, { value: "6", label: "6" }]
      : [{ value: "0", label: t("hand.pressfit.ribs.none") }, { value: "3", label: "3" }, { value: "4", label: "4" }, { value: "6", label: "6" }];
    const ribVal = st.ribs == null ? (st.kind === "hole" ? "auto" : "0") : String(st.ribs);
    body.append(h("p", { class: "ui-hint" }, t("hand.pressfit.how")),
      SegmentedControl({ label: t("hand.pressfit.kind"), size: "small", value: st.kind,
        options: ["hole", "pin"].map((v) => ({ value: v, label: t(`hand.pressfit.${v}`) })),
        onChange: (v) => set({ kind: v, ribs: null }) }),
      h("p", { class: "ui-hint" }, t(`hand.pressfit.${st.kind}.line`)),
      h("div", { class: "shop-fields" },
        num("diameter", t("hand.pressfit.diameter"), { min: 3, max: 50 }),
        num("length", st.kind === "hole" ? t("hand.pressfit.depth") : t("hand.pressfit.height"), { min: 2, max: 60 })),
      SegmentedControl({ label: t("hand.pressfit.ribs"), size: "small", value: ribVal, options: ribOpts,
        onChange: (v) => set({ ribs: v === "auto" ? null : Number(v) }) }));
    pressFitPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.pressfit.pick"));
  });
const pressFitPlace = createPlacement(pressFitTool, { pattern: true });
pressFitTool.fresh = () => ({ point: null });
pressFitTool.onPick = (hit, store, services) => pressFitPlace.pick(hit, store, services);

// ---------- Support-free vent grille (T-708) ----------

const ventState = { style: "hex", width: 24, height: 18, slot: 4, wall: 1.5, point: null, edit: null, error: null, busy: false };
export const ventTool = makeTool("vent", ventState,
  (s, services) => call(services, "hand_vent", { point: ventState.point, up: TOOLS_UP, style: ventState.style,
    width: ventState.width, height: ventState.height, slot: ventState.slot, wall: ventState.wall, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({ label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.vent.how")),
      SegmentedControl({ label: t("hand.vent.style"), size: "small", value: st.style,
        options: ["hex", "louvre"].map((v) => ({ value: v, label: t(`hand.vent.${v}`) })),
        onChange: (v) => set({ style: v }) }),
      h("p", { class: "ui-hint" }, t(`hand.vent.${st.style}.line`)),
      h("div", { class: "shop-fields" },
        num("width", t("hand.vent.width"), { min: 6, max: 120 }),
        num("height", t("hand.vent.height"), { min: 6, max: 120 })),
      h("div", { class: "shop-fields" },
        num("slot", t("hand.vent.slot"), { min: 1.5, max: 15 }),
        num("wall", t("hand.vent.wall"), { min: 0.8, max: 10 })));
    ventPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.vent.pick"));
  });
const ventPlace = createPlacement(ventTool);
ventTool.fresh = () => ({ point: null });
ventTool.onPick = (hit, store, services) => ventPlace.pick(hit, store, services);

// ---------- Thicken a thin wall where you click (T-709) ----------

const thickenState = { lines: 3, thickness: null, side: "both", point: null, edit: null, error: null, busy: false };
export const thickenTool = makeTool("thicken", thickenState,
  (s, services) => call(services, "hand_thicken_wall", { point: thickenState.point, up: TOOLS_UP, lines: thickenState.lines,
    thickness: thickenState.thickness, side: thickenState.side, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    body.append(h("p", { class: "ui-hint" }, t("hand.thicken.how")),
      SegmentedControl({ label: t("hand.thicken.lines"), size: "small", value: String(st.lines),
        options: ["2", "3", "4"].map((v) => ({ value: v, label: t("hand.thicken.linesOpt", { count: Number(v) }) })),
        onChange: (v) => set({ lines: Number(v), thickness: null }) }),
      NumberField({ label: t("hand.thicken.thickness"), value: st.thickness ?? "", min: 0.8, max: 10, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v !== st.thickness && !(v == null && st.thickness == null)) set({ thickness: v }); } }),
      h("p", { class: "ui-hint" }, t("hand.thicken.thicknessHint")),
      SegmentedControl({ label: t("hand.thicken.side"), size: "small", value: st.side,
        options: ["both", "this"].map((v) => ({ value: v, label: t(`hand.thicken.side.${v}`) })),
        onChange: (v) => set({ side: v }) }));
    status(tool, body, store, services, st.point ? null : t("hand.thicken.pick"));
  });
thickenTool.fresh = () => ({ point: null });
thickenTool.onPick = pickAt(thickenTool);

// ---------- Print-in-place hinge with 45° cone pins (T-710) ----------

const pipHingeState = { knuckles: 3, diameter: null, clearance: null, coneGap: null, direction: "auto", point: null, edit: null, error: null, busy: false };
export const pipHingeTool = makeTool("piphinge", pipHingeState,
  (s, services) => call(services, "hand_pip_hinge", { point: pipHingeState.point, up: TOOLS_UP,
    knuckles: pipHingeState.knuckles, diameter: pipHingeState.diameter, clearance: pipHingeState.clearance,
    cone_gap: pipHingeState.coneGap, direction: pipHingeState.direction, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.piphinge.how")),
      SegmentedControl({ label: t("hand.piphinge.direction"), size: "small", value: st.direction,
        options: ["auto", "x", "y"].map((v) => ({ value: v, label: t(`hand.hinge.dir.${v}`) })),
        onChange: (v) => set({ direction: v }) }),
      SegmentedControl({ label: t("hand.piphinge.knuckles"), size: "small", value: String(st.knuckles),
        options: ["3", "5", "7"].map((v) => ({ value: v, label: v })),
        onChange: (v) => set({ knuckles: Number(v) }) }),
      optNum("diameter", t("hand.piphinge.diameter"), { min: 4, max: 20 }),
      h("p", { class: "ui-hint" }, t("hand.piphinge.diameterHint")),
      h("div", { class: "shop-fields" },
        optNum("clearance", t("hand.piphinge.clearance"), { min: 0.2, max: 1.5 }),
        optNum("coneGap", t("hand.piphinge.coneGap"), { min: 0.2, max: 1.2 })),
      h("p", { class: "ui-hint" }, t("hand.piphinge.gapHint")));
    pipHingePlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.piphinge.pick"));
  });
const pipHingePlace = createPlacement(pipHingeTool);
pipHingeTool.fresh = () => ({ point: null });
pipHingeTool.onPick = (hit, store, services) => pipHingePlace.pick(hit, store, services);

// ---------- Breakaway side brace (T-688) ----------

const sideBraceState = { thickness: null, reach: null, xyGap: null, spacing: 5, topOnly: false, bothSides: false, point: null, edit: null, error: null, busy: false };
export const sideBraceTool = makeTool("sidebrace", sideBraceState,
  (s, services) => call(services, "hand_side_brace", { point: sideBraceState.point, up: TOOLS_UP,
    thickness: sideBraceState.thickness, reach: sideBraceState.reach, xy_gap: sideBraceState.xyGap,
    tine_spacing: sideBraceState.spacing, top_only: sideBraceState.topOnly, both_sides: sideBraceState.bothSides,
    profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.sidebrace.how")),
      h("div", { class: "shop-fields" },
        optNum("reach", t("hand.sidebrace.reach"), { min: 6, max: 40 }),
        optNum("thickness", t("hand.sidebrace.thickness"), { min: 0.8, max: 4 }),
        optNum("xyGap", t("hand.sidebrace.gap"), { min: 0.15, max: 0.6 })),
      h("p", { class: "ui-hint" }, t("hand.sidebrace.autoHint")),
      SegmentedControl({ label: t("hand.sidebrace.tabs"), size: "small", value: st.topOnly ? "top" : "every",
        options: [{ value: "every", label: t("hand.sidebrace.tabsEvery") }, { value: "top", label: t("hand.sidebrace.tabsTop") }],
        onChange: (v) => set({ topOnly: v === "top" }) }),
      !st.topOnly ? NumberField({ label: t("hand.sidebrace.spacing"), value: st.spacing, min: 2.5, max: 15, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.spacing) set({ spacing: v }); } }) : null,
      SegmentedControl({ label: t("hand.sidebrace.sides"), size: "small", value: st.bothSides ? "both" : "one",
        options: [{ value: "one", label: t("hand.sidebrace.oneSide") }, { value: "both", label: t("hand.sidebrace.bothSides") }],
        onChange: (v) => set({ bothSides: v === "both" }) }));
    status(tool, body, store, services, st.point ? null : t("hand.sidebrace.pick"));
  });
sideBraceTool.fresh = () => ({ point: null });
sideBraceTool.onPick = pickAt(sideBraceTool);

// ---------- Breakaway support walls under an overhang (T-689) ----------

const supportWallsState = { zGap: null, spacing: null, thickness: null, xyGap: null, connectBase: true, point: null, edit: null, error: null, busy: false };
export const supportWallsTool = makeTool("supportwalls", supportWallsState,
  (s, services) => call(services, "hand_support_walls", { point: supportWallsState.point, up: TOOLS_UP,
    z_gap: supportWallsState.zGap, spacing: supportWallsState.spacing, thickness: supportWallsState.thickness,
    xy_gap: supportWallsState.xyGap, connect_base: supportWallsState.connectBase, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.supportwalls.how")),
      h("div", { class: "shop-fields" },
        optNum("zGap", t("hand.supportwalls.zGap"), { min: 0.15, max: 0.6 }),
        optNum("spacing", t("hand.supportwalls.spacing"), { min: 4, max: 16 })),
      h("div", { class: "shop-fields" },
        optNum("thickness", t("hand.supportwalls.thickness"), { min: 0.8, max: 2.5 }),
        optNum("xyGap", t("hand.supportwalls.xyGap"), { min: 0.3, max: 1.5 })),
      h("p", { class: "ui-hint" }, t("hand.supportwalls.autoHint")),
      SegmentedControl({ label: t("hand.supportwalls.base"), size: "small", value: st.connectBase ? "on" : "off",
        options: [{ value: "on", label: t("hand.supportwalls.baseOn") }, { value: "off", label: t("hand.supportwalls.baseOff") }],
        onChange: (v) => set({ connectBase: v === "on" }) }));
    status(tool, body, store, services, st.point ? null : t("hand.supportwalls.pick"));
  });
supportWallsTool.fresh = () => ({ point: null });
supportWallsTool.onPick = pickAt(supportWallsTool);

// ---------- Snap-off bed anchor (T-690) ----------

const bedAnchorState = { where: "edge", diameter: 14, padLayers: 2, gap: 1.2, tabWidth: 1.2, count: 3, point: null, edit: null, error: null, busy: false };
const bedAnchorReady = () => bedAnchorState.where === "around" || bedAnchorState.point;
export const bedAnchorTool = makeTool("bedanchor", bedAnchorState,
  (s, services) => call(services, "hand_bed_anchor", { point: bedAnchorState.point ?? [0, 0, 0], up: TOOLS_UP,
    diameter: bedAnchorState.diameter, pad_layers: bedAnchorState.padLayers, gap: bedAnchorState.gap,
    tab_width: bedAnchorState.tabWidth, around: bedAnchorState.where === "around", count: bedAnchorState.count,
    profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const ask = () => { if (bedAnchorReady()) tool.ask(store, services); };
    const num = (key, label, opts) => NumberField({ label, value: st[key], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) { st[key] = v; ask(); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.bedanchor.how")),
      SegmentedControl({ label: t("hand.bedanchor.where"), size: "small", value: st.where,
        options: ["edge", "around"].map((v) => ({ value: v, label: t(`hand.bedanchor.${v}`) })),
        onChange: (v) => { st.where = v; st.edit = null; ask(); services.rerender(); } }),
      st.where === "around" ? NumberField({ label: t("hand.bedanchor.count"), value: st.count, min: 2, max: 6,
        onChange: (v) => { if (v != null && v !== st.count) { st.count = v; ask(); } } }) : null,
      h("div", { class: "shop-fields" },
        num("diameter", t("hand.bedanchor.diameter"), { min: 8, max: 25, units: [{ value: "mm", label: "mm" }] }),
        num("padLayers", t("hand.bedanchor.padLayers"), { min: 1, max: 3 })),
      h("div", { class: "shop-fields" },
        num("gap", t("hand.bedanchor.gap"), { min: 0.8, max: 2.5, units: [{ value: "mm", label: "mm" }] }),
        num("tabWidth", t("hand.bedanchor.tabWidth"), { min: 0.8, max: 2.5, units: [{ value: "mm", label: "mm" }] })));
    status(tool, body, store, services, bedAnchorReady() ? null : t("hand.bedanchor.pick"));
  });
bedAnchorTool.fresh = () => ({ point: null, where: "edge" });
bedAnchorTool.onPick = (hit, store, services) => { bedAnchorState.where = "edge"; bedAnchorState.point = hit.point; bedAnchorTool.ask(store, services); };

// ---------- Breakaway support pillar (T-691) ----------

const pillarState = { diameter: 3.5, zGap: null, tip: 1.2, foot: null, point: null, edit: null, error: null, busy: false };
export const pillarTool = makeTool("pillar", pillarState,
  (s, services) => call(services, "hand_support_pillar", { point: pillarState.point, up: TOOLS_UP,
    diameter: pillarState.diameter, z_gap: pillarState.zGap, tip: pillarState.tip, foot: pillarState.foot,
    profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.pillar.how")),
      h("div", { class: "shop-fields" },
        optNum("diameter", t("hand.pillar.diameter"), { min: 2, max: 8 }),
        optNum("tip", t("hand.pillar.tip"), { min: 0.8, max: 3 })),
      h("div", { class: "shop-fields" },
        optNum("zGap", t("hand.pillar.zGap"), { min: 0.15, max: 0.6 }),
        optNum("foot", t("hand.pillar.foot"), { min: 3, max: 18 })),
      h("p", { class: "ui-hint" }, t("hand.pillar.autoHint")));
    status(tool, body, store, services, st.point ? null : t("hand.pillar.pick"));
  });
pillarTool.fresh = () => ({ point: null });
pillarTool.onPick = pickAt(pillarTool);

// ---------- Pull-out plug for sideways holes (T-692) ----------

const holePlugState = { zGap: null, xyGap: null, thickness: null, pullTab: 4, point: null, edit: null, error: null, busy: false };
export const holePlugTool = makeTool("holeplug", holePlugState,
  (s, services) => call(services, "hand_hole_plug", { point: holePlugState.point, up: TOOLS_UP,
    z_gap: holePlugState.zGap, xy_gap: holePlugState.xyGap, thickness: holePlugState.thickness,
    pull_tab: holePlugState.pullTab, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); } });
    body.append(h("p", { class: "ui-hint" }, t("hand.holeplug.how")),
      h("div", { class: "shop-fields" },
        optNum("zGap", t("hand.holeplug.zGap"), { min: 0.15, max: 0.6 }),
        optNum("pullTab", t("hand.holeplug.pullTab"), { min: 0, max: 10 })),
      h("div", { class: "shop-fields" },
        optNum("thickness", t("hand.holeplug.thickness"), { min: 0.8, max: 2 }),
        optNum("xyGap", t("hand.holeplug.xyGap"), { min: 0.3, max: 1 })),
      h("p", { class: "ui-hint" }, t("hand.holeplug.autoHint")));
    status(tool, body, store, services, st.point ? null : t("hand.holeplug.pick"));
  });
holePlugTool.fresh = () => ({ point: null });
holePlugTool.onPick = pickAt(holePlugTool);

// ---------- Label plate (T-711) ----------

const labelPlateState = { text: "", style: "raised", align: "center", height: 6, plateHeight: null, depth: null, margin: 2.5, border: true, angle: 0, point: null, edit: null, error: null, busy: false };
export const labelPlateTool = makeTool("labelplate", labelPlateState,
  (s, services) => call(services, "hand_label_plate", {
    point: labelPlateState.point, up: TOOLS_UP, text: labelPlateState.text, style: labelPlateState.style,
    align: labelPlateState.align, height: labelPlateState.height, plate_height: labelPlateState.plateHeight,
    depth: labelPlateState.depth, margin: labelPlateState.margin, border: labelPlateState.border,
    angle: labelPlateState.angle, profile: toolsProfile(s),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const refresh = () => { if (st.point && st.text.trim()) tool.ask(store, services); else services.rerender(); };
    const id = "hand-labelplate-input";
    const area = h("textarea", {
      id, rows: 3, class: "ui-num__input", maxlength: 80, autocomplete: "off",
      dataset: { role: "hand-labelplate-input" },
      placeholder: t("hand.labelplate.placeholder"),
    }, st.text);
    area.value = st.text;
    area.addEventListener("input", () => { st.text = area.value; });
    area.addEventListener("change", () => {
      st.text = area.value;
      queueMicrotask(() => { if (area.isConnected) refresh(); });
    });
    const optNum = (key, label, opts) => NumberField({
      label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) { st[key] = v; refresh(); } },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.labelplate.how")),
      h("div", { class: "ui-num" }, h("label", { class: "ui-label", for: id }, t("hand.labelplate.text")), area),
      SegmentedControl({
        label: t("hand.labelplate.style"), size: "small", value: st.style,
        options: ["raised", "recessed"].map((v) => ({ value: v, label: t(`hand.labelplate.${v}`) })),
        onChange: (v) => { st.style = v; refresh(); },
      }),
      h("p", { class: "ui-hint" }, t(`hand.labelplate.${st.style}.line`)),
      SegmentedControl({
        label: t("hand.labelplate.align"), size: "small", value: st.align,
        options: ["left", "center", "right"].map((v) => ({ value: v, label: t(`hand.labelplate.align.${v}`) })),
        onChange: (v) => { st.align = v; refresh(); },
      }),
      ...(st.style === "raised" ? [SegmentedControl({
        label: t("hand.labelplate.border"), size: "small", value: st.border ? "on" : "off",
        options: [{ value: "on", label: t("hand.labelplate.borderOn") }, { value: "off", label: t("hand.labelplate.borderOff") }],
        onChange: (v) => { st.border = v === "on"; refresh(); },
      })] : []),
      h("div", { class: "shop-fields" },
        NumberField({
          label: t("hand.labelplate.height"), value: st.height, min: 1.5, max: 100, units: [{ value: "mm", label: "mm" }],
          onChange: (v) => { if (v != null && v !== st.height) { st.height = v; refresh(); } },
        }),
        optNum("plateHeight", t(st.style === "raised" ? "hand.labelplate.padHeight" : "hand.labelplate.recessDepth"), { min: 0.4, max: 5 }),
        optNum("depth", t("hand.labelplate.letterDepth"), { min: 0.2, max: 4 })),
      h("p", { class: "ui-hint" }, t("hand.labelplate.auto")),
      SegmentedControl({
        label: t("hand.text.turn"), size: "small", value: String(st.angle),
        options: [0, 90, 180, 270].map((v) => ({ value: String(v), label: `${v}°` })),
        onChange: (v) => { st.angle = Number(v); refresh(); },
      }),
    );
    labelPlatePlace.render({ body, store, services });
    const prompt = !st.text.trim() ? t("hand.labelplate.type") : st.point ? null : t("hand.labelplate.pick");
    status(tool, body, store, services, prompt);
  });
const labelPlatePlace = createPlacement(labelPlateTool, { ready: (st) => Boolean(st.text.trim()) });
labelPlateTool.fresh = () => ({ point: null });
labelPlateTool.onPick = (hit, store, services) => {
  if (!labelPlateState.text.trim()) {
    labelPlateState.error = t("hand.labelplate.type");
    labelPlatePlace.pick(hit, store, services, { ask: false });
    return;
  }
  labelPlatePlace.pick(hit, store, services);
};

// ---------- Alignment pegs & matching sockets (T-712) ----------

const alignPegState = { kind: "peg", diameter: 4, length: 5, fit: "snug", slotExtra: 1.5, angle: 0, point: null, edit: null, error: null, busy: false };
export const alignPegTool = makeTool("alignpeg", alignPegState,
  (s, services) => call(services, "hand_align_peg", {
    point: alignPegState.point, up: TOOLS_UP, kind: alignPegState.kind, diameter: alignPegState.diameter,
    length: alignPegState.length, fit: alignPegState.fit, slot_extra: alignPegState.slotExtra,
    angle: alignPegState.angle, profile: toolsProfile(s), pattern: alignPegPlace.pattern(),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({
      label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.alignpeg.how")),
      SegmentedControl({
        label: t("hand.alignpeg.kind"), size: "small", value: st.kind,
        options: ["peg", "socket", "oval"].map((v) => ({ value: v, label: t(`hand.alignpeg.${v}`) })),
        onChange: (v) => set({ kind: v }),
      }),
      h("p", { class: "ui-hint" }, t(`hand.alignpeg.${st.kind}.line`)),
      h("div", { class: "shop-fields" },
        num("diameter", t("hand.alignpeg.diameter"), { min: 2, max: 16 }),
        num("length", t(st.kind === "peg" ? "hand.alignpeg.pegHeight" : "hand.alignpeg.pegLength"), { min: 1.5, max: 30 })),
      ...(st.kind !== "peg" ? [
        SegmentedControl({
          label: t("hand.alignpeg.fit"), size: "small", value: st.fit,
          options: ["press", "snug", "sliding", "loose"].map((v) => ({ value: v, label: t(`hand.alignpeg.fit.${v}`) })),
          onChange: (v) => set({ fit: v }),
        }),
      ] : []),
      ...(st.kind === "oval" ? [
        h("div", { class: "shop-fields" },
          num("slotExtra", t("hand.alignpeg.slotExtra"), { min: 0.5, max: 8 }),
          SegmentedControl({
            label: t("hand.alignpeg.turn"), size: "small", value: String(st.angle),
            options: [0, 90].map((v) => ({ value: String(v), label: `${v}°` })),
            onChange: (v) => set({ angle: Number(v) }),
          })),
      ] : []),
    );
    alignPegPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.alignpeg.pick"));
  });
const alignPegPlace = createPlacement(alignPegTool, { pattern: true });
alignPegTool.fresh = () => ({ point: null });
alignPegTool.onPick = (hit, store, services) => alignPegPlace.pick(hit, store, services);

// ---------- Sliding dovetail rail & slot (T-713) ----------

const dovetailState = { kind: "rail", width: 16, length: 24, depth: 4.5, flankDeg: 45, clearance: null, endStop: false, angle: 0, point: null, edit: null, error: null, busy: false };
export const dovetailTool = makeTool("dovetail", dovetailState,
  (s, services) => call(services, "hand_dovetail", {
    point: dovetailState.point, up: TOOLS_UP, kind: dovetailState.kind, width: dovetailState.width,
    length: dovetailState.length, depth: dovetailState.depth, flank_deg: dovetailState.flankDeg,
    clearance: dovetailState.clearance, end_stop: dovetailState.endStop, angle: dovetailState.angle,
    profile: toolsProfile(s), pattern: dovetailPlace.pattern(),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({
      label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); },
    });
    const optNum = (key, label, opts) => NumberField({
      label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.dovetail.how")),
      SegmentedControl({
        label: t("hand.dovetail.kind"), size: "small", value: st.kind,
        options: ["rail", "slot"].map((v) => ({ value: v, label: t(`hand.dovetail.${v}`) })),
        onChange: (v) => set({ kind: v }),
      }),
      h("p", { class: "ui-hint" }, t(`hand.dovetail.${st.kind}.line`)),
      h("div", { class: "shop-fields" },
        num("width", t("hand.dovetail.width"), { min: 8, max: 60 }),
        num("length", t("hand.dovetail.length"), { min: 6, max: 150 }),
        num("depth", t("hand.dovetail.depth"), { min: 2.5, max: 15 })),
      SegmentedControl({
        label: t("hand.dovetail.angle"), size: "small", value: String(st.flankDeg),
        options: [45, 55, 60].map((v) => ({ value: String(v), label: `${v}°` })),
        onChange: (v) => set({ flankDeg: Number(v) }),
      }),
      ...(st.kind === "slot" ? [
        optNum("clearance", t("hand.dovetail.clearance"), { min: 0.1, max: 0.6 }),
        h("p", { class: "ui-hint" }, t("hand.dovetail.clearanceHint")),
      ] : []),
      SegmentedControl({
        label: t("hand.dovetail.stop"), size: "small", value: st.endStop ? "stop" : "open",
        options: [{ value: "open", label: t("hand.dovetail.open") }, { value: "stop", label: t("hand.dovetail.closed") }],
        onChange: (v) => set({ endStop: v === "stop" }),
      }),
      SegmentedControl({
        label: t("hand.dovetail.turn"), size: "small", value: String(st.angle),
        options: [0, 90].map((v) => ({ value: String(v), label: `${v}°` })),
        onChange: (v) => set({ angle: Number(v) }),
      }),
    );
    dovetailPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.dovetail.pick"));
  });
const dovetailPlace = createPlacement(dovetailTool, { pattern: true });
dovetailTool.fresh = () => ({ point: null });
dovetailTool.onPick = (hit, store, services) => dovetailPlace.pick(hit, store, services);

// ---------- Cable channel / snap-in wire groove (T-714) ----------

const cableState = { profileKind: "snap", diameter: 4, depth: null, points: [], edit: null, error: null, busy: false };
const cableReady = () => cableState.points.length >= 2;
export const cableTool = makeTool("cable", cableState,
  (s, services) => call(services, "hand_cable_channel", {
    points: cableState.points, up: TOOLS_UP, diameter: cableState.diameter,
    profile_kind: cableState.profileKind, depth: cableState.depth, profile: toolsProfile(s),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (cableReady()) tool.ask(store, services); else services.rerender(); };
    const optNum = (key, label, opts) => NumberField({
      label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.cable.how")),
      SegmentedControl({
        label: t("hand.cable.profile"), size: "small", value: st.profileKind,
        options: ["snap", "open"].map((v) => ({ value: v, label: t(`hand.cable.${v}`) })),
        onChange: (v) => set({ profileKind: v }),
      }),
      h("p", { class: "ui-hint" }, t(`hand.cable.${st.profileKind}.line`)),
      h("div", { class: "shop-fields" },
        NumberField({
          label: t("hand.cable.diameter"), value: st.diameter, min: 1.5, max: 15, units: [{ value: "mm", label: "mm" }],
          onChange: (v) => { if (v != null && v !== st.diameter) set({ diameter: v }); },
        }),
        optNum("depth", t("hand.cable.depth"), { min: 1.5, max: 25 })),
      h("p", { class: "ui-hint" }, t("hand.cable.depthHint")),
    );
    cablePlace.render({ body, store, services });
    const prompt = st.points.length === 0 ? t("hand.cable.pickStart")
      : st.points.length === 1 ? t("hand.cable.pickNext")
      : t("hand.cable.pickMore", { count: st.points.length });
    status(tool, body, store, services, prompt);
    if (st.points.length) {
      body.append(h("div", { class: "row" },
        Button({
          label: t("hand.cable.undoPoint"), size: "small", variant: "ghost",
          onClick: () => {
            st.points = st.points.slice(0, -1);
            if (cableReady()) tool.ask(store, services);
            else { st.edit = null; st.error = null; if (!st.points.length) cablePlace.clear(); services.rerender(); }
          },
        }),
        Button({
          label: t("hand.cable.clear"), size: "small", variant: "ghost",
          onClick: () => { tool.reset(services); services.rerender(); },
        })));
    }
  });
const cablePlace = createPlacement(cableTool, {
  getPoint: (st) => st.points.at(-1) ?? null,
  setPoint: (st, pt) => { if (st.points.length) st.points = [...st.points.slice(0, -1), pt]; },
  ready: cableReady,
});
cableTool.fresh = () => ({ points: [] });
cableTool.onPick = (hit, store, services) => {
  if (cableState.points.length >= 12) return;
  cableState.points = [...cableState.points, hit.point];
  cablePlace.pick(hit, store, services);
};

// ---------- Modelled coarse 45°-flank threads (T-715) ----------

const THREAD_PRESETS = {
  M8: { diameter: 8, pitch: 1.5 },
  M10: { diameter: 10, pitch: 2.0 },
  M12: { diameter: 12, pitch: 2.0 },
  M16: { diameter: 16, pitch: 2.5 },
  Cap24: { diameter: 24, pitch: 3.0 },
};
const threadState = { kind: "external", preset: "M10", diameter: 10, pitch: 2.0, length: 10, clearance: null, point: null, edit: null, error: null, busy: false };
export const threadTool = makeTool("thread", threadState,
  (s, services) => call(services, "hand_thread", {
    point: threadState.point, up: TOOLS_UP, kind: threadState.kind, diameter: threadState.diameter,
    pitch: threadState.pitch, length: threadState.length, clearance: threadState.clearance,
    profile: toolsProfile(s), pattern: threadPlace.pattern(),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({
      label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v, ...(key === "diameter" || key === "pitch" ? { preset: "custom" } : {}) }); },
    });
    const optNum = (key, label, opts) => NumberField({
      label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.thread.how")),
      SegmentedControl({
        label: t("hand.thread.kind"), size: "small", value: st.kind,
        options: ["external", "internal"].map((v) => ({ value: v, label: t(`hand.thread.${v}`) })),
        onChange: (v) => set({ kind: v }),
      }),
      h("p", { class: "ui-hint" }, t(`hand.thread.${st.kind}.line`)),
      SegmentedControl({
        label: t("hand.thread.preset"), size: "small", value: st.preset,
        options: [
          { value: "M8", label: "M8" },
          { value: "M10", label: "M10" },
          { value: "M12", label: "M12" },
          { value: "M16", label: "M16" },
          { value: "Cap24", label: t("hand.thread.cap24") },
        ],
        onChange: (v) => {
          const p = THREAD_PRESETS[v];
          if (p) set({ preset: v, diameter: p.diameter, pitch: p.pitch });
        },
      }),
      h("div", { class: "shop-fields" },
        num("diameter", t("hand.thread.diameter"), { min: 8, max: 80 }),
        num("pitch", t("hand.thread.pitch"), { min: 1.25, max: 5 }),
        num("length", t("hand.thread.length"), { min: 4, max: 60 })),
      optNum("clearance", t("hand.thread.clearance"), { min: 0.15, max: 0.6 }),
      h("p", { class: "ui-hint" }, t("hand.thread.clearanceHint")),
    );
    threadPlace.render({ body, store, services });
    status(tool, body, store, services, st.point ? null : t("hand.thread.pick"));
  });
const threadPlace = createPlacement(threadTool, { pattern: true });
threadTool.fresh = () => ({ point: null });
threadTool.onPick = (hit, store, services) => threadPlace.pick(hit, store, services);

// ---------- Diamond knurling & grip flutes (T-716) ----------

const knurlState = { pattern: "diamond", pitch: 2.5, depth: 0.7, margin: null, point: null, edit: null, error: null, busy: false };
export const knurlTool = makeTool("knurl", knurlState,
  (s, services) => call(services, "hand_knurl", {
    point: knurlState.point, up: TOOLS_UP, pattern: knurlState.pattern, pitch: knurlState.pitch,
    depth: knurlState.depth, margin: knurlState.margin, profile: toolsProfile(s),
  }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const set = (patch) => { Object.assign(st, patch); if (st.point) tool.ask(store, services); else services.rerender(); };
    const num = (key, label, opts) => NumberField({
      label, value: st[key], units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v != null && v !== st[key]) set({ [key]: v }); },
    });
    const optNum = (key, label, opts) => NumberField({
      label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) set({ [key]: v }); },
    });
    body.append(
      h("p", { class: "ui-hint" }, t("hand.knurl.how")),
      SegmentedControl({
        label: t("hand.knurl.pattern"), size: "small", value: st.pattern,
        options: ["diamond", "flutes"].map((v) => ({ value: v, label: t(`hand.knurl.${v}`) })),
        onChange: (v) => set({ pattern: v }),
      }),
      h("p", { class: "ui-hint" }, t(`hand.knurl.${st.pattern}.line`)),
      h("div", { class: "shop-fields" },
        num("pitch", t("hand.knurl.pitch"), { min: 1.5, max: 8 }),
        num("depth", t("hand.knurl.depth"), { min: 0.3, max: 1.8 }),
        optNum("margin", t("hand.knurl.margin"), { min: 0, max: 5 })),
      h("p", { class: "ui-hint" }, t("hand.knurl.marginHint")),
    );
    status(tool, body, store, services, st.point ? null : t("hand.knurl.pick"));
  });
knurlTool.fresh = () => ({ point: null });
knurlTool.onPick = pickAt(knurlTool);

export const MORE_TOOLS = { ledge: ledgeTool, hole: holeTool, roof: roofTool, gussets: gussetTool, ears: earTool, bridge: bridgeTool, sidebrace: sideBraceTool, supportwalls: supportWallsTool, bedanchor: bedAnchorTool, pillar: pillarTool, holeplug: holePlugTool, magnet: magnetTool, clip: clipTool, hollow: hollowTool, hinge: hingeTool, piphinge: pipHingeTool, nutslot: nutSlotTool, footchamfer: footChamferTool, boss: bossTool, footrecess: footRecessTool, keyhole: keyholeTool, ziptie: ziptieTool, pressfit: pressFitTool, vent: ventTool, thicken: thickenTool, labelplate: labelPlateTool, alignpeg: alignPegTool, dovetail: dovetailTool, cable: cableTool, thread: threadTool, knurl: knurlTool };
