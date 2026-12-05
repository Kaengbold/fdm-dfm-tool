// The Tools mode's hand-placed tools (T-662), shown inside the Tools step (workshop.js) one at a time.
// Round / chamfer: click an edge; the engine (api.hand_edge) picks the edge line nearest the click and builds a round
// or chamfer of the chosen size (inside corners get plastic, outside edges are cut back, a round that would hang over
// becomes a chamfer). Strength gaps: click spots, or two spots for a row; api.hand_gaps puts a thin hidden pin hole
// inside the wall at each, where the slicer then prints walls (Slant 3D's trick). Each shows as a ghost first; Add to
// my changes puts it in the Tools step's batch like every other change.
import { h } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { showToast } from "../ui/overlay.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";

const f32 = (b) => new Float32Array(new Uint8Array(b).slice().buffer);

/** A design edit from the engine as a batch item (its mesh as the stage's Float32Array). */
export function handItem(edit) {
  const e = { ...edit, mesh: edit.mesh instanceof Float32Array ? edit.mesh : f32(edit.mesh) };
  return { id: `hand:${e.id}`, kind: "design", findingId: null, title: e.title, editIds: [e.id], edits: [e] };
}

function makeTool(id, state, request, body) {
  const tool = {
    id,
    state,
    /** The edit shown as a ghost, or null. */
    preview: () => state.edit,
    reset() { Object.assign(state, { edit: null, error: null, busy: false }, tool.fresh?.() ?? {}); },
    async ask(store, services) {
      state.busy = true;
      state.error = null;
      services.rerender();
      try {
        state.edit = await request(store.get(), services);
      } catch (e) {
        state.edit = null;
        if (!(e instanceof Cancelled)) state.error = e.message;
      } finally {
        state.busy = false;
        services.rerender();
      }
    },
    add(store, services) {
      if (!state.edit) return;
      const item = handItem(state.edit);
      store.set({ pending: [...store.get().pending.filter((p) => p.id !== item.id), item] });
      showToast({ message: t("hand.added", { title: item.title }) });
      tool.reset();
      services.rerender();
    },
    render(ctx) { body(tool, ctx); },
  };
  return tool;
}

const call = (services, name, args) => services.engine.call(name, args);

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

const gapState = { row: false, points: [], edit: null, error: null, busy: false };
export const gapTool = makeTool("gaps", gapState,
  (s, services) => call(services, "hand_gaps", { points: gapState.points, up: TOOLS_UP, profile: toolsProfile(s), row: gapState.row }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    body.append(h("p", { class: "ui-hint" }, t("hand.gaps.how")),
      SegmentedControl({ label: t("hand.gaps.mode"), size: "small", value: st.row ? "row" : "spots", options: ["spots", "row"].map((v) => ({ value: v, label: t(`hand.gaps.${v}`) })),
        onChange: (v) => { st.row = v === "row"; st.points = []; st.edit = null; st.error = null; services.rerender(); } }));
    const pick = st.row ? t(st.points.length ? "hand.gaps.pickEnd" : "hand.gaps.pickStart") : t("hand.gaps.pickSpot");
    status(tool, body, store, services, st.edit && !st.row ? t("hand.gaps.more") : st.edit ? null : pick);
    if (st.edit?.refused?.length) body.append(h("p", { class: "is-warn" }, t("hand.gaps.left", { count: st.edit.refused.length, reason: st.edit.refused[0].reason })));
    if (st.points.length) body.append(Button({ label: t("hand.gaps.clear"), size: "small", variant: "ghost", onClick: () => { tool.reset(); services.rerender(); } }));
  });
gapTool.fresh = () => ({ points: [] });
gapTool.onPick = (hit, store, services) => {
  const st = gapState;
  if (st.row && st.points.length >= 2) st.points = [];
  st.points = [...st.points, hit.point];
  if (st.row && st.points.length < 2) { services.rerender(); return; }
  gapTool.ask(store, services);
};

/** The busy line, the error, what to click, and the ghost's title with Add. */
function status(tool, body, store, services, prompt) {
  const st = tool.state;
  if (st.busy) body.append(h("div", { class: "sim-running", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("hand.working"))));
  if (st.error) body.append(h("p", { class: "drop-error", role: "alert" }, st.error));
  if (prompt) body.append(h("p", { class: "shop-pick" }, prompt));
  if (st.edit) {
    body.append(h("div", { class: "tol-card", dataset: { role: "hand-preview" } }, h("b", {}, st.edit.title), h("p", { class: "ui-hint" }, st.edit.description),
      h("div", { class: "row" }, Button({ label: t("tol.add"), variant: "primary", size: "small", disabled: st.busy, onClick: () => tool.add(store, services) }),
        Button({ label: t("ui.cancel"), variant: "ghost", size: "small", onClick: () => { tool.reset(); services.rerender(); } }))));
  }
}

export const HAND_TOOLS = { edge: edgeTool, gaps: gapTool };
