// 2D layer-by-layer cross-section preview for print tricks (T-684): strength gaps, closed magnet pocket, and
// counterbore/pocket bridges. Fetches real slices from api.hand_layer_view (slicer.section) for the ~5 layers that
// matter and draws solid plastic, real inset perimeter walls, and the pending feature with a scrubber.
import { h } from "../ui/dom.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";

const SVG = "http://www.w3.org/2000/svg";
const SIZE = 220;
const PAD = 10;

function svgEl(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  for (const c of children) if (c) el.append(c);
  return el;
}

function toBytes(mesh) {
  if (!mesh) return null;
  if (mesh instanceof Uint8Array) return mesh;
  if (ArrayBuffer.isView(mesh)) return new Uint8Array(mesh.buffer, mesh.byteOffset, mesh.byteLength);
  return new Uint8Array(mesh);
}

/** Build an SVG path string (with fill-rule="evenodd" holes) mapped into [PAD, SIZE - PAD] with +Y up. */
function polysPath(polys, mapPt) {
  let d = "";
  for (const poly of polys ?? []) {
    const rings = [poly.ext, ...(poly.holes ?? [])];
    for (const ring of rings) {
      if (!ring?.length) continue;
      for (let i = 0; i < ring.length; i++) {
        const [x, y] = mapPt(ring[i]);
        d += `${i === 0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
      }
      d += "Z";
    }
  }
  return d;
}

function linesPath(lines, mapPt) {
  let d = "";
  for (const line of lines ?? []) {
    if (!line || line.length < 2) continue;
    for (let i = 0; i < line.length; i++) {
      const [x, y] = mapPt(line[i]);
      d += `${i === 0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
    }
  }
  return d;
}

function scaleBarMm(spanMm) {
  for (const v of [1, 2, 5, 10, 20, 50]) {
    if (v >= spanMm * 0.16 && v <= spanMm * 0.45) return v;
  }
  return Math.max(1, Math.round(spanMm * 0.25));
}

function drawSlice(data, layer) {
  const [x0, y0, x1, y1] = data.view_box;
  const span = Math.max(1e-3, Math.max(x1 - x0, y1 - y0));
  const scale = (SIZE - 2 * PAD) / span;
  const mapPt = ([x, y]) => [PAD + (x - x0) * scale, SIZE - PAD - (y - y0) * scale];

  const solidD = polysPath(layer.solid, mapPt);
  const editD = polysPath(layer.edit, mapPt);
  const ghostD = polysPath(layer.ghost, mapPt);
  const wallsD = linesPath(layer.walls, mapPt);

  const barMm = scaleBarMm(span);
  const barPx = barMm * scale;
  const bx1 = SIZE - PAD - 4;
  const bx0 = bx1 - barPx;
  const by = SIZE - PAD - 6;

  return svgEl(
    "svg",
    { viewBox: `0 0 ${SIZE} ${SIZE}`, class: "lv-svg", role: "img", "aria-label": t("hand.layers.diagram", { layer: layer.layer }) },
    svgEl("rect", { x: 0, y: 0, width: SIZE, height: SIZE, class: "lv-bg" }),
    solidD ? svgEl("path", { d: solidD, "fill-rule": "evenodd", class: "lv-solid" }) : null,
    wallsD ? svgEl("path", { d: wallsD, class: "lv-walls" }) : null,
    editD ? svgEl("path", { d: editD, "fill-rule": "evenodd", class: data.op === "add" ? "lv-edit-add" : "lv-edit-cut" }) : null,
    ghostD ? svgEl("path", { d: ghostD, "fill-rule": "evenodd", class: "lv-ghost" }) : null,
    svgEl("line", { x1: bx0.toFixed(1), y1: by, x2: bx1.toFixed(1), y2: by, class: "lv-scale-line" }),
    svgEl("text", { x: ((bx0 + bx1) / 2).toFixed(1), y: by - 4, class: "lv-scale-text", "text-anchor": "middle" }, `${barMm} mm`),
  );
}

/**
 * Attach a 2D engine-sliced layer viewer to ``tool`` (from handtools.makeTool).
 * Automatically fetches ``api.hand_layer_view`` when a preview edit is active and cleans up on ``tool.reset``.
 */
export function createLayerView(tool, kind, { enabled = () => true, meta = () => ({}) } = {}) {
  const st = {
    key: null,
    data: null,
    index: 0,
    busy: false,
    error: null,
    gen: 0,
  };

  function clear() {
    st.gen += 1;
    st.key = null;
    st.data = null;
    st.index = 0;
    st.busy = false;
    st.error = null;
  }

  const baseReset = tool.reset.bind(tool);
  tool.reset = (services) => {
    clear();
    baseReset(services);
  };

  async function load(key, edit, store, services, gen) {
    const bytes = toBytes(edit.mesh);
    if (!bytes?.length) return;
    st.key = key;
    st.busy = true;
    st.error = null;
    st.data = null;
    try {
      const data = await services.engine.call(
        "hand_layer_view",
        {
          up: TOOLS_UP,
          kind,
          op: edit.op ?? "cut",
          pieces: edit.pieces ?? null,
          profile: toolsProfile(store.get()),
          meta: meta(edit, tool.state) ?? {},
        },
        bytes,
      );
      if (gen !== st.gen || tool.state.edit?.id !== edit.id) return;
      st.data = data;
      st.index = Math.max(0, Math.min((data.layers?.length ?? 1) - 1, data.default_index ?? 0));
    } catch (e) {
      if (gen !== st.gen || e instanceof Cancelled) return;
      st.error = e.message;
    } finally {
      if (gen === st.gen) {
        st.busy = false;
        services.rerender();
      }
    }
  }

  function render({ body, store, services }) {
    const edit = tool.state.edit;
    if (!edit || !enabled(tool.state, edit)) {
      if (st.key !== null || st.data !== null) clear();
      return;
    }
    const prof = toolsProfile(store.get());
    const key = `${edit.id}|${prof.printer ?? ""}|${prof.nozzle ?? ""}|${prof.layer_height ?? ""}`;
    if (st.key !== key) {
      st.gen += 1;
      const gen = st.gen;
      load(key, edit, store, services, gen);
    }

    const box = h("section", { class: "layer-view", dataset: { role: "layer-view", kind } });
    if (st.busy && !st.data) {
      box.append(h("div", { class: "lv-head" }, h("b", {}, t("hand.layers.title"))),
        h("p", { class: "ui-hint" }, t("hand.layers.loading")));
      body.append(box);
      return;
    }
    if (st.error) {
      box.append(h("div", { class: "lv-head" }, h("b", {}, t("hand.layers.title"))),
        h("p", { class: "ui-hint" }, st.error));
      body.append(box);
      return;
    }
    if (!st.data?.layers?.length) return;

    const layers = st.data.layers;
    const idx = Math.max(0, Math.min(layers.length - 1, st.index));
    const cur = layers[idx];
    box.dataset.layer = String(cur.layer);
    box.dataset.pause = cur.pause ? "true" : "false";
    if (st.data.pause_layer != null) box.dataset.pauseLayer = String(st.data.pause_layer);

    const head = h("div", { class: "lv-head" },
      h("b", {}, t("hand.layers.title")),
      h("span", { class: "lv-meta num", dataset: { role: "layer-num" } },
        t("hand.layers.at", { layer: cur.layer, z: cur.z_mm.toFixed(2) })));

    const badge = cur.pause
      ? h("div", { class: "lv-pause", dataset: { role: "layer-pause-badge" } },
          t("hand.layers.pauseBadge", { layer: cur.layer }))
      : null;

    const art = drawSlice(st.data, cur);

    const scrubber = h("input", {
      type: "range",
      class: "lv-slider",
      min: "0",
      max: String(layers.length - 1),
      step: "1",
      value: String(idx),
      "aria-label": t("hand.layers.scrub"),
      dataset: { role: "layer-scrubber", focusKey: `layer-scrubber-${kind}` },
    });
    scrubber.addEventListener("input", () => {
      st.index = Number(scrubber.value);
      services.rerender();
    });

    const ticks = h("div", { class: "lv-ticks", role: "group", "aria-label": t("hand.layers.scrub") },
      layers.map((L, i) => h("button", {
        type: "button",
        class: ["lv-tick", i === idx ? "is-on" : "", L.pause ? "is-pause" : ""].filter(Boolean).join(" "),
        dataset: { role: "layer-tick", layer: String(L.layer) },
        "aria-pressed": String(i === idx),
        onclick: () => { st.index = i; services.rerender(); },
      }, `L${L.layer}`)));

    const caption = h("p", { class: "lv-cap", dataset: { role: "layer-caption" } },
      t(`hand.layers.role.${cur.role}`, { layer: cur.layer, z: cur.z_mm.toFixed(2) }));

    box.append(head, badge, art, scrubber, ticks, caption);
    body.append(box);
  }

  return { render, clear, state: st };
}
