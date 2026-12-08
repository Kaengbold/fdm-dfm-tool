// The Tools mode's hand-placed tools (T-662), shown inside the Tools step (workshop.js) one at a time.
// Round / chamfer: click an edge; the engine (api.hand_edge) picks the edge line nearest the click and builds a round
// or chamfer of the chosen size (inside corners get plastic, outside edges are cut back, a round that would hang over
// becomes a chamfer). Strength gaps: click spots, or two spots for a row; api.hand_gaps puts a thin hidden pin hole
// inside the wall at each, where the slicer then prints walls (Slant 3D's trick). Text (T-663): type it, click a flat
// face; api.hand_text engraves or embosses it in a single-stroke font, sized from the nozzle, with warnings when it
// would print badly. Each shows as a ghost first; Add to my changes puts it in the Tools step's batch.
import { h } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { showToast } from "../ui/overlay.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";
import { createPlacement } from "./placeface.js";
import { createLayerView } from "./layerview.js";

const f32 = (b) => new Float32Array(new Uint8Array(b).slice().buffer);

/** A design edit from the engine as a batch item (its mesh as the stage's Float32Array). */
export function handItem(edit) {
  const e = { ...edit, mesh: edit.mesh instanceof Float32Array ? edit.mesh : f32(edit.mesh) };
  return { id: `hand:${e.id}`, kind: "design", findingId: null, title: e.title, editIds: [e.id], edits: [e] };
}

export function makeTool(id, state, request, body) {
  let req = 0;
  const tool = {
    id,
    state,
    /** The edit shown as a ghost, or null. */
    preview: () => state.edit,
    reset() { req += 1; Object.assign(state, { edit: null, error: null, busy: false }, tool.fresh?.() ?? {}); },
    async ask(store, services) {
      const seq = ++req;
      state.busy = true;
      state.error = null;
      services.rerender();
      try {
        const edit = await request(store.get(), services);
        if (seq !== req) return;
        state.edit = edit;
      } catch (e) {
        if (seq !== req) return;
        state.edit = null;
        if (!(e instanceof Cancelled)) state.error = e.message;
      } finally {
        if (seq === req) {
          state.busy = false;
          services.rerender();
        }
      }
    },
    add(store, services) {
      if (!state.edit) return;
      const item = handItem(state.edit);
      store.set({ pending: [...store.get().pending.filter((p) => p.id !== item.id), item] });
      showToast({ message: t("hand.added", { title: item.title }) });
      tool.reset(services);
      services.rerender();
    },
    render(ctx) { body(tool, ctx); },
  };
  return tool;
}

export const call = (services, name, args) => services.engine.call(name, args);

// ---------- Round / chamfer ----------

const edgeState = { shape: "round", size: 1, point: null, edit: null, error: null, busy: false };
export const edgeTool = makeTool("edge", edgeState,
  (s, services) => call(services, "hand_edge", { point: edgeState.point, up: TOOLS_UP, size: edgeState.size, shape: edgeState.shape, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const again = () => { if (st.point) tool.ask(store, services); };
    body.append(h("p", { class: "ui-hint" }, t("hand.edge.how")),
      SegmentedControl({ label: t("hand.edge.shape"), size: "small", value: st.shape, options: ["round", "chamfer"].map((v) => ({ value: v, label: t(`hand.edge.${v}`) })),
        onChange: (v) => { st.shape = v; again(); } }),
      NumberField({ label: t(st.shape === "round" ? "hand.edge.radius" : "hand.edge.leg"), value: st.size, min: 0.2, max: 10, units: [{ value: "mm", label: "mm" }],
        onChange: (v) => { if (v != null && v !== st.size) { st.size = v; again(); } } }));
    status(tool, body, store, services, st.point ? null : t("hand.edge.pick"));
  });
edgeTool.onPick = (hit, store, services) => {
  edgeState.point = hit.point;
  edgeTool.ask(store, services);
};

// ---------- Strength gaps ----------

const gapState = { row: false, shape: "pins", size: 0.6, points: [], edit: null, error: null, busy: false };
const gapsRow = () => gapState.shape === "slots" || gapState.row;
const gapsReady = () => (gapsRow() ? gapState.points.length === 2 : gapState.points.length > 0);
export const gapTool = makeTool("gaps", gapState,
  (s, services) => call(services, "hand_gaps", { points: gapState.points, up: TOOLS_UP, profile: toolsProfile(s),
    row: gapsRow(), size: gapState.size, shape: gapState.shape }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const isRow = gapsRow();
    const againOrClear = () => {
      if (gapsReady()) tool.ask(store, services);
      else { st.edit = null; st.error = null; services.rerender(); }
    };
    body.append(h("p", { class: "ui-hint" }, t("hand.gaps.how")),
      SegmentedControl({ label: t("hand.gaps.shape"), size: "small", value: st.shape,
        options: ["pins", "slots"].map((v) => ({ value: v, label: t(`hand.gaps.${v}`) })),
        onChange: (v) => {
          st.shape = v;
          if (v === "slots" && st.points.length !== 2) { st.points = []; gapPlace.clear(); }
          againOrClear();
        } }),
      SegmentedControl({ label: t("hand.gaps.size"), size: "small", value: String(st.size),
        options: [{ value: "0.6", label: t("hand.gaps.size06") }, { value: "0.2", label: t("hand.gaps.size02") }],
        onChange: (v) => { st.size = Number(v); againOrClear(); } }),
      h("p", { class: "ui-hint" }, t(st.size <= 0.3 ? "hand.gaps.size02.line" : "hand.gaps.size06.line")));
    if (st.shape === "pins") {
      body.append(SegmentedControl({ label: t("hand.gaps.mode"), size: "small", value: st.row ? "row" : "spots",
        options: ["spots", "row"].map((v) => ({ value: v, label: t(`hand.gaps.${v}`) })),
        onChange: (v) => { st.row = v === "row"; st.points = []; st.edit = null; st.error = null; gapPlace.clear(); services.rerender(); } }));
    }
    gapPlace.render({ body, store, services });
    const pick = isRow ? t(st.points.length ? "hand.gaps.pickEnd" : "hand.gaps.pickStart") : t("hand.gaps.pickSpot");
    status(tool, body, store, services, st.edit && !isRow ? t("hand.gaps.more") : st.edit ? null : pick);
    gapLayers.render({ body, store, services });
    if (st.edit?.refused?.length) body.append(h("p", { class: "is-warn" }, t("hand.gaps.left", { count: st.edit.refused.length, reason: st.edit.refused[0].reason })));
    if (st.points.length) body.append(Button({ label: t("hand.gaps.clear"), size: "small", variant: "ghost", onClick: () => { tool.reset(services); services.rerender(); } }));
  });
const gapPlace = createPlacement(gapTool, {
  getPoint: (st) => st.points.at(-1) ?? null,
  setPoint: (st, pt) => { if (st.points.length) st.points = [...st.points.slice(0, -1), pt]; },
  ready: gapsReady,
});
const gapLayers = createLayerView(gapTool, "gaps", {
  meta: (edit) => ({ shape: edit.intent?.params?.shape ?? "pins" }),
});
gapTool.fresh = () => ({ points: [] });
gapTool.onPick = (hit, store, services) => {
  const st = gapState;
  const isRow = gapsRow();
  if (isRow && st.points.length >= 2) st.points = [];
  st.points = [...st.points, hit.point];
  gapPlace.pick(hit, store, services);
};

// ---------- Text ----------

const textState = { text: "", mode: "engrave", height: 8, depth: null, stroke: null, angle: 0, point: null, edit: null, error: null, busy: false };
export const textTool = makeTool("text", textState,
  (s, services) => call(services, "hand_text", { point: textState.point, up: TOOLS_UP, text: textState.text, mode: textState.mode, height: textState.height,
    depth: textState.depth, stroke: textState.stroke, angle: textState.angle, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    const again = () => { if (st.point && st.text.trim()) tool.ask(store, services); else services.rerender(); };
    const id = "hand-text-input";
    const input = h("input", { id, type: "text", class: "ui-num__input", value: st.text, maxlength: 40, autocomplete: "off", dataset: { role: "hand-text-input" },
      placeholder: t("hand.text.placeholder") });
    input.addEventListener("change", () => { st.text = input.value; again(); });
    // A number that changed for real asks again (NumberField reports its value once when it is built).
    const num = (key, label, opts) => NumberField({ label, value: st[key] ?? "", units: [{ value: "mm", label: "mm" }], ...opts,
      onChange: (v) => { if (v !== st[key] && !(v == null && st[key] == null)) { st[key] = v; again(); } } });
    body.append(h("p", { class: "ui-hint" }, t("hand.text.how")),
      h("div", { class: "ui-num" }, h("label", { class: "ui-label", for: id }, t("hand.text.text")), h("div", { class: "ui-num__row" }, input)),
      SegmentedControl({ label: t("hand.text.mode"), size: "small", value: st.mode, options: ["engrave", "emboss"].map((v) => ({ value: v, label: t(`hand.text.${v}`) })),
        onChange: (v) => { st.mode = v; again(); } }),
      h("div", { class: "shop-fields" }, num("height", t("hand.text.height"), { min: 1, max: 200 }),
        num("depth", t(st.mode === "engrave" ? "hand.text.depth" : "hand.text.raise"), { min: 0.1, max: 10 }),
        num("stroke", t("hand.text.stroke"), { min: 0.2, max: 10 })),
      h("p", { class: "ui-hint" }, t("hand.text.auto")),
      SegmentedControl({ label: t("hand.text.turn"), size: "small", value: String(st.angle), options: [0, 90, 180, 270].map((v) => ({ value: String(v), label: `${v}°` })),
        onChange: (v) => { st.angle = Number(v); again(); } }));
    textPlace.render({ body, store, services });
    const prompt = !st.text.trim() ? t("hand.text.type") : st.point ? null : t("hand.text.pick");
    status(tool, body, store, services, prompt);
  });
const textPlace = createPlacement(textTool, { ready: (st) => Boolean(st.text.trim()) });
textTool.fresh = () => ({ point: null });
textTool.onPick = (hit, store, services) => {
  if (!textState.text.trim()) {
    textState.error = t("hand.text.type");
    textPlace.pick(hit, store, services, { ask: false });
    return;
  }
  textPlace.pick(hit, store, services);
};

/** The busy line, the error, what to click, and the ghost's title with Add. */
export function status(tool, body, store, services, prompt) {
  const st = tool.state;
  if (st.busy) body.append(h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("hand.working"))));
  if (st.error) body.append(h("p", { class: "drop-error", role: "alert" }, st.error));
  if (prompt) body.append(h("p", { class: "shop-pick" }, prompt));
  if (st.edit) {
    body.append(h("div", { class: "tol-card", dataset: { role: "hand-preview" } }, h("b", {}, st.edit.title), h("p", { class: "ui-hint" }, st.edit.description),
      (st.edit.warnings ?? []).map((w) => h("p", { class: "is-warn", dataset: { role: "hand-warning" } }, w)),
      h("div", { class: "row" }, Button({ label: t("tol.add"), variant: "primary", size: "small", disabled: st.busy, onClick: () => tool.add(store, services) }),
        Button({ label: t("ui.cancel"), variant: "ghost", size: "small", onClick: () => { tool.reset(services); services.rerender(); } }))));
  }
}

export const HAND_TOOLS = { edge: edgeTool, gaps: gapTool, text: textTool };
