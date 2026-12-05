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
import { h } from "../ui/dom.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";
import { call, makeTool, status } from "./handtools.js";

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
    depth: holeState.depth, boss: holeState.boss, profile: toolsProfile(s) }),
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
    status(tool, body, store, services, st.point ? null : t("hand.hole.pick"));
  });
holeTool.fresh = () => ({ point: null });
holeTool.onPick = pickAt(holeTool);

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
  });
bridgeTool.fresh = () => ({ point: null });
bridgeTool.onPick = pickAt(bridgeTool);

// ---------- Magnet pocket ----------

const magnetState = { kind: "open", diameter: 6, height: 2, point: null, edit: null, error: null, busy: false };
export const magnetTool = makeTool("magnet", magnetState,
  (s, services) => call(services, "hand_magnet", { point: magnetState.point, up: TOOLS_UP, diameter: magnetState.diameter,
    height: magnetState.height, kind: magnetState.kind, profile: toolsProfile(s) }),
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
    status(tool, body, store, services, st.point ? null : t("hand.magnet.pick"));
  });
magnetTool.fresh = () => ({ point: null });
magnetTool.onPick = pickAt(magnetTool);

// ---------- Snap-fit clip ----------

const clipState = { kind: "clip", length: 12, thickness: 1.5, width: 6, point: null, edit: null, error: null, busy: false };
export const clipTool = makeTool("clip", clipState,
  (s, services) => call(services, "hand_clip", { point: clipState.point, up: TOOLS_UP, kind: clipState.kind,
    length: clipState.length, thickness: clipState.thickness, width: clipState.width, profile: toolsProfile(s) }),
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
    status(tool, body, store, services, st.point ? null : t("hand.clip.pick"));
  });
clipTool.fresh = () => ({ point: null });
clipTool.onPick = pickAt(clipTool);

export const MORE_TOOLS = { ledge: ledgeTool, hole: holeTool, roof: roofTool, gussets: gussetTool, ears: earTool, bridge: bridgeTool, magnet: magnetTool, clip: clipTool };
