// Shared edge-distance placement controller for Tools-mode hand tools (T-685).
// After a click on a flat face, fetches api.face_frame once, opens the 3D dashed-line / drag overlay
// (viewport/faceplace.js) and renders two exact distance fields, "Other edge" flip buttons and a "Centre" button.
// Dragging and snapping run entirely in the browser; each hand tool still receives one exact 3D ``point``.
import { h, uid } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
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
  pattern = false,
} = {}) {
  const defaultPat = () => ({
    kind: "single",
    count: 3,
    spacing: 12,
    axis: "u",
    cols: 2,
    rows: 2,
    spacing_u: 12,
    spacing_v: 12,
    inset: 6,
    circleCount: 6,
    radius: 10,
    angle: 0,
    sized: false,
  });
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
    patOpen: false,
    pat: defaultPat(),
  };

  function patternSpec() {
    if (!pattern) return null;
    const p = st.pat;
    if (!p || p.kind === "single") return null;
    if (p.kind === "row") return { kind: "row", count: p.count, spacing: p.spacing, axis: p.axis };
    if (p.kind === "grid") return { kind: "grid", cols: p.cols, rows: p.rows, spacing_u: p.spacing_u, spacing_v: p.spacing_v };
    if (p.kind === "corners") return { kind: "corners", inset: p.inset };
    if (p.kind === "circle") return { kind: "circle", count: p.circleCount, radius: p.radius, angle: p.angle };
    return null;
  }

  function cancelTimer() {
    if (st.timer != null) { clearTimeout(st.timer); st.timer = null; }
  }

  function clear({ resetPattern = false } = {}) {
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
    if (resetPattern) {
      st.patOpen = false;
      st.pat = defaultPat();
    }
  }

  // Always clean up the viewport overlay when the tool resets (Cancel, Add, All tools, Back, Leave step).
  const baseReset = tool.reset.bind(tool);
  tool.reset = (services) => {
    clear({ resetPattern: true });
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
      pattern: patternSpec(),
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
      if (pattern && !st.pat.sized && frame.size?.length === 2) {
        const minSide = Math.min(frame.size[0], frame.size[1]);
        st.pat.inset = Math.max(2, Math.min(8, Math.floor(minSide * 0.2)));
        st.pat.radius = Math.max(4, Math.min(12, Math.floor(minSide * 0.3)));
        st.pat.sized = true;
      }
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
    else st.overlay.update(st.uv, st.sides, patternSpec());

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
        st.overlay?.update(st.uv, st.sides, patternSpec());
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
          st.overlay?.update(st.uv, st.sides, patternSpec());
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
        st.overlay?.update(st.uv, st.sides, patternSpec());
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

    if (pattern) {
      const p = st.pat;
      const summaryText = p.kind === "single"
        ? t("place.pattern.off")
        : p.kind === "row" ? t("place.pattern.sumRow", { count: p.count })
        : p.kind === "grid" ? t("place.pattern.sumGrid", { cols: p.cols, rows: p.rows })
        : p.kind === "corners" ? t("place.pattern.sumCorners", { mm: fmtDist(p.inset) })
        : t("place.pattern.sumCircle", { count: p.circleCount });
      const details = h("details", { class: "place-pat", open: st.patOpen, dataset: { role: "place-pattern" } },
        h("summary", { class: "place-pat__sum", dataset: { role: "place-pattern-toggle" } },
          h("span", {}, t("place.pattern.title")),
          h("span", { class: "place-pat__badge" }, summaryText)));
      details.addEventListener("toggle", () => { st.patOpen = details.open; });

      const patBody = h("div", { class: "place-pat__body" });
      const kindCtrl = SegmentedControl({
        label: t("place.pattern.kind"),
        size: "small",
        value: p.kind,
        options: ["single", "row", "grid", "corners", "circle"].map((k) => ({ value: k, label: t(`place.pattern.${k}`) })),
        onChange: (k) => {
          p.kind = k;
          st.overlay?.update(st.uv, st.sides, patternSpec());
          commitNow(store, services);
        },
      });
      kindCtrl.dataset.role = "place-pattern-kind";
      patBody.append(kindCtrl);

      const patNum = (key, label, opts, role) => {
        const nf = NumberField({
          label,
          value: p[key],
          ...opts,
          onChange: (v) => {
            if (v == null || v === p[key]) return;
            p[key] = opts.integer ? Math.round(v) : v;
            st.overlay?.update(st.uv, st.sides, patternSpec());
            scheduleCommit(store, services, 200);
          },
          onCommit: (v) => {
            if (v != null) p[key] = opts.integer ? Math.round(v) : v;
            st.overlay?.update(st.uv, st.sides, patternSpec());
            commitNow(store, services);
          },
        });
        nf.input.dataset.role = role;
        nf.input.dataset.focusKey = role;
        return nf;
      };

      if (p.kind === "row") {
        const axisCtrl = SegmentedControl({
          label: t("place.pattern.axis"),
          size: "small",
          value: p.axis,
          options: [{ value: "u", label: t("place.edge1") }, { value: "v", label: t("place.edge2") }],
          onChange: (v) => {
            p.axis = v;
            st.overlay?.update(st.uv, st.sides, patternSpec());
            commitNow(store, services);
          },
        });
        axisCtrl.dataset.role = "place-pat-axis";
        patBody.append(
          h("div", { class: "place-pat__fields" },
            patNum("count", t("place.pattern.count"), { min: 2, max: 32, integer: true }, "place-pat-count"),
            patNum("spacing", t("place.pattern.spacing"), { min: 1, max: 200, units: [{ value: "mm", label: "mm" }] }, "place-pat-spacing")),
          axisCtrl,
        );
      } else if (p.kind === "grid") {
        patBody.append(
          h("div", { class: "place-pat__fields" },
            patNum("cols", t("place.pattern.cols"), { min: 1, max: 16, integer: true }, "place-pat-cols"),
            patNum("rows", t("place.pattern.rows"), { min: 1, max: 16, integer: true }, "place-pat-rows")),
          h("div", { class: "place-pat__fields" },
            patNum("spacing_u", t("place.pattern.spacingU"), { min: 1, max: 200, units: [{ value: "mm", label: "mm" }] }, "place-pat-spacing-u"),
            patNum("spacing_v", t("place.pattern.spacingV"), { min: 1, max: 200, units: [{ value: "mm", label: "mm" }] }, "place-pat-spacing-v")),
        );
      } else if (p.kind === "corners") {
        const maxInset = Math.max(1, Math.floor((Math.min(st.frame.size[0], st.frame.size[1]) / 2 - 0.1) * 10) / 10);
        patBody.append(
          patNum("inset", t("place.pattern.inset"), { min: 0.5, max: maxInset, units: [{ value: "mm", label: "mm" }] }, "place-pat-inset"),
          h("p", { class: "ui-hint" }, t("place.pattern.cornersHint")),
        );
      } else if (p.kind === "circle") {
        const angCtrl = SegmentedControl({
          label: t("place.pattern.startAngle"),
          size: "small",
          value: String(p.angle),
          options: ["0", "30", "45", "90"].map((a) => ({ value: a, label: `${a}°` })),
          onChange: (v) => {
            p.angle = Number(v);
            st.overlay?.update(st.uv, st.sides, patternSpec());
            commitNow(store, services);
          },
        });
        patBody.append(
          h("div", { class: "place-pat__fields" },
            patNum("circleCount", t("place.pattern.count"), { min: 2, max: 36, integer: true }, "place-pat-circle-count"),
            patNum("radius", t("place.pattern.radius"), { min: 1, max: 200, units: [{ value: "mm", label: "mm" }] }, "place-pat-radius")),
          angCtrl,
        );
      }
      details.append(patBody);
      box.append(details);
    }

    st.inputs = inputs;
    body.append(box);
  }

  return { pick, render, clear, pattern: patternSpec, state: st };
}
