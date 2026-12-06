// Shared edge-distance placement controller for Tools-mode hand tools (T-685).
// After a click on a flat face, fetches api.face_frame once, opens the 3D dashed-line / drag overlay
// (viewport/faceplace.js) and renders two exact distance fields, "Other edge" flip buttons and a "Centre" button.
// Dragging and snapping run entirely in the browser; each hand tool still receives one exact 3D ``point``.
import { h, uid } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { TOOLS_UP } from "./args.js";
import { edgeMeasures, fmtDist, moveByEdgeDistance, openFaceOverlay, toPart } from "../viewport/faceplace.js";

function parseNumber(str) {
  const s = String(str).trim().replace(",", ".").replace(/\s/g, "");
  if (!s) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/**
 * Attach edge-distance placement to ``tool`` (from handtools.makeTool).
 * Options:
 *   - ``getPoint(state)``: current 3D point being placed (default ``state.point``)
 *   - ``setPoint(state, pt)``: write the updated 3D point back to state (default ``state.point = pt``)
 *   - ``ready(state)``: whether ``tool.ask`` can run right now (default ``true``)
 * Returns ``{ pick(hit, store, services), render({ body, store, services }), clear(), state }``.
 */
export function createPlacement(tool, {
  getPoint = (st) => st.point,
  setPoint = (st, pt) => { st.point = pt; },
  ready = () => true,
} = {}) {
  const st = {
    frame: null,
    uv: null,
    sides: null,
    overlay: null,
    partRef: null,
    inputs: [null, null],
    dirty: false,
    timer: null,
    gen: 0,
  };

  function cancelTimer() {
    if (st.timer != null) { clearTimeout(st.timer); st.timer = null; }
  }

  function clear() {
    cancelTimer();
    st.gen += 1;
    st.overlay?.close();
    st.overlay = null;
    st.frame = null;
    st.uv = null;
    st.sides = null;
    st.partRef = null;
    st.inputs = [null, null];
    st.dirty = false;
  }

  // Always clean up the viewport overlay when the tool resets (Cancel, Add, All tools, Back, Leave step).
  const baseReset = tool.reset.bind(tool);
  tool.reset = (services) => {
    clear();
    baseReset(services);
  };

  function snapLabels() {
    return {
      center: t("place.snap.center"),
      midpoint: t("place.snap.midpoint"),
      hole: t("place.snap.hole"),
      grid: t("place.snap.grid"),
      free: t("place.snap.free"),
    };
  }

  function syncInputs() {
    if (!st.frame || !st.uv || !st.sides) return;
    const m = edgeMeasures(st.frame, st.uv, st.sides);
    for (let a = 0; a < 2; a++) {
      const inp = st.inputs[a];
      if (inp && document.activeElement !== inp) inp.value = fmtDist(m.dist[a]);
    }
  }

  function commitNow(store, services) {
    cancelTimer();
    st.dirty = false;
    if (!getPoint(tool.state)) return;
    if (ready(tool.state)) tool.ask(store, services);
    else services.rerender();
  }

  function scheduleCommit(store, services, delayMs) {
    cancelTimer();
    st.dirty = true;
    st.timer = setTimeout(() => {
      st.timer = null;
      if (st.dirty) commitNow(store, services);
    }, delayMs);
  }

  function openOverlay(store, services) {
    st.overlay?.close();
    if (!st.frame || !st.uv || !st.sides || !services.stage?.part) { st.overlay = null; return; }
    st.overlay = openFaceOverlay(services.stage, {
      frame: st.frame,
      uv: st.uv,
      sides: st.sides,
      labels: snapLabels(),
      onMove(newUv, newPt) {
        st.uv = newUv;
        setPoint(tool.state, newPt);
        syncInputs();
      },
      onCommit(newUv, newPt) {
        st.uv = newUv;
        setPoint(tool.state, newPt);
        syncInputs();
        commitNow(store, services);
      },
    });
  }

  async function loadFrame(point, store, services, gen) {
    try {
      const frame = await services.engine.call("face_frame", { point, up: TOOLS_UP });
      if (gen !== st.gen || !getPoint(tool.state)) return;
      st.frame = frame;
      st.uv = [...frame.point];
      st.sides = edgeMeasures(frame, st.uv).sides;
      st.partRef = services.stage?.part ?? null;
      openOverlay(store, services);
      services.rerender();
    } catch (e) {
      if (e instanceof Cancelled) return;
      // Non-flat click: leave edge controls hidden; the tool's own call reports any plain-language error.
    }
  }

  function pick(hit, store, services, { ask = true } = {}) {
    clear();
    const gen = st.gen;
    const pt = hit.point;
    setPoint(tool.state, pt);
    // Queue face_frame before the tool's edit so the distance fields and dashed lines are ready with the preview.
    loadFrame(pt, store, services, gen);
    if (ask && ready(tool.state)) tool.ask(store, services);
    else services.rerender();
  }

  function render({ body, store, services }) {
    if (st.frame && services.stage?.part !== st.partRef) {
      clear();
      return;
    }
    if (!st.frame || !st.uv || !st.sides) return;
    if (!st.overlay) openOverlay(store, services);
    else st.overlay.update(st.uv, st.sides);

    const m = edgeMeasures(st.frame, st.uv, st.sides);
    const axisNames = ["u", "v"];
    const inputs = [null, null];

    const fieldRow = (axis) => {
      const key = axisNames[axis];
      const id = uid(`place-${key}`);
      const hintId = uid(`place-${key}-hint`);
      const maxMm = m.max[axis];
      const input = h("input", {
        id,
        type: "text",
        inputmode: "decimal",
        class: "ui-num__input num",
        value: fmtDist(m.dist[axis]),
        autocomplete: "off",
        "aria-describedby": hintId,
        dataset: { role: `place-dist-${key}`, focusKey: `place-dist-${key}` },
      });
      inputs[axis] = input;
      const hint = h("div", { id: hintId, class: "ui-num__hint", "aria-live": "polite" });
      const wrap = h("div", { class: "place-axis" });

      const validate = () => {
        const n = parseNumber(input.value);
        if (n == null) return { n: null, err: input.value.trim() ? t("ui.typeNumber") : "" };
        if (n < 0) return { n, err: t("ui.atLeast", { min: 0 }) };
        if (n > maxMm + 0.01) return { n, err: t("ui.atMost", { max: fmtDist(maxMm) }) };
        return { n: Math.min(n, maxMm), err: "" };
      };

      const applyInput = (delayMs) => {
        const { n, err } = validate();
        wrap.classList.toggle("is-error", Boolean(err));
        input.setAttribute("aria-invalid", String(Boolean(err)));
        hint.textContent = err;
        if (err || n == null) return;
        const nextUv = moveByEdgeDistance(st.frame, st.uv, st.sides, axis, n);
        st.uv = nextUv;
        setPoint(tool.state, toPart(st.frame, nextUv));
        st.overlay?.update(st.uv, st.sides);
        // On a sloped or curved face, changing one coordinate can change the other axis's chord span.
        const other = 1 - axis;
        const m2 = edgeMeasures(st.frame, st.uv, st.sides);
        if (inputs[other] && document.activeElement !== inputs[other]) {
          inputs[other].value = fmtDist(m2.dist[other]);
        }
        if (delayMs === 0) commitNow(store, services);
        else scheduleCommit(store, services, delayMs);
      };

      input.addEventListener("input", () => applyInput(180));
      input.addEventListener("change", () => { if (st.dirty) applyInput(50); });
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); applyInput(0); }
      });

      const flipBtn = Button({
        label: t("place.otherEdge"),
        size: "small",
        variant: "ghost",
        onClick: () => {
          st.sides[axis] = -st.sides[axis];
          st.overlay?.update(st.uv, st.sides);
          services.rerender();
        },
      });
      flipBtn.dataset.role = `place-flip-${key}`;

      wrap.append(
        h("label", { class: "ui-label place-axis__label", for: id },
          h("span", { class: `place-dot place-dot--${key}`, "aria-hidden": "true" }),
          t(axis === 0 ? "place.edge1" : "place.edge2")),
        h("div", { class: "place-axis__row" },
          h("div", { class: "ui-num__row place-axis__input" }, input, h("span", { class: "ui-num__unit" }, "mm")),
          flipBtn),
        hint,
      );
      return wrap;
    };

    const centreBtn = Button({
      label: t("place.centre"),
      size: "small",
      variant: "ghost",
      onClick: () => {
        st.uv = [...st.frame.center];
        st.sides = edgeMeasures(st.frame, st.uv).sides;
        setPoint(tool.state, toPart(st.frame, st.uv));
        st.overlay?.update(st.uv, st.sides);
        commitNow(store, services);
      },
    });
    centreBtn.dataset.role = "place-centre";

    const box = h("div", { class: "place-box", dataset: { role: "place-edges" } },
      h("div", { class: "place-head" }, h("b", {}, t("place.title")), centreBtn),
      fieldRow(0),
      fieldRow(1),
      h("p", { class: "ui-hint" }, t("place.dragHint")),
    );
    st.inputs = inputs;
    body.append(box);
  }

  return { pick, render, clear, state: st };
}
