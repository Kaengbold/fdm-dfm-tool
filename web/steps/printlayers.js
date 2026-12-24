// The layer preview (T-780): the print as it will be laid down, line by line, with a slider through the layers. Real
// lines from the browser slicer's G-code when there is some, else the engine's own drawing of the plan (print_lines).
import * as THREE from "three";
import { h } from "../ui/dom.js";
import { SegmentedControl } from "../ui/choice.js";
import { Cancelled } from "../engine.js";
import { t } from "../i18n.js";
import { HeatView } from "../viewport/heatview.js";
import { gcodeLines, KINDS } from "./gcodelines.js";

let view = null; // the bead view, one for the page
let on = false; // stays on from part to part
let data = null; // {key, lines | null while loading, source: gcode | ours, error}
let shown = null; // the key of what the 3D view holds
let upto = null; // the layer the slider is on; null: the whole print

const COLORS = { outer_wall: "--ov-hold", inner_wall: "--ov-hover", solid: "--text-3", infill: "--line-strong", support: "--heat-warm", brim: "--ov-added" };
const colorOf = (kind) => new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(COLORS[kind]).trim());

/** Back to the plain part (another step, new choices, a new part). */
export function hideLayers(services) {
  if (!shown) return;
  shown = null;
  view.clear();
  if (services.stage.part) services.stage.part.group.visible = true;
  services.stage.render();
}

async function load(key, { services, up, profile, settings, gcode, lines }) {
  data = { key, lines: null };
  const mine = data;
  try {
    if (gcode) {
      await new Promise((r) => setTimeout(r)); // the "loading" line first: a long print takes a second to read
      Object.assign(mine, { lines: gcodeLines(gcode), source: "gcode" });
    }
    if (!mine.lines?.kind.length) {
      const r = await (lines ? lines() : services.engine.call("print_lines", { up, profile, settings }));
      const as = (Type, b) => new Type(new Uint8Array(b).slice().buffer);
      Object.assign(mine, { source: "ours", lines: { ...r, segments: as(Float32Array, r.segments), kind: as(Uint8Array, r.kind), layer: as(Int32Array, r.layer),
        width: as(Float32Array, r.width), height: as(Float32Array, r.height) } });
    }
  } catch (e) {
    if (e instanceof Cancelled) { if (data === mine) data = null; } else mine.error = e.message;
  }
  if (data === mine || !data) services.rerender();
}

function draw(services, key, lines) {
  view ??= new HeatView(services.stage);
  if (shown !== key) {
    view.setPaths(lines.segments, lines.width, lines.height, lines.layer, new Int32Array(lines.layer.length).fill(-1));
    const colors = KINDS.map(colorOf);
    view.colorPaths((i) => colors[lines.kind[i]]);
    shown = key;
  }
  services.stage.part.group.visible = false;
  view.upTo(upto ?? Infinity);
}

/**
 * Put the "Model | Layers" switch on the stage, and with Layers on the slider and what the colours mean. ``plan``:
 * {key: changes with the plan, up, profile, settings: slicer settings, gcode: text, bytes or null, waiting: the G-code is
 * still being made, lines: another way to get the engine's drawing (a plate of several parts)}.
 */
export function layersBar({ stage, services }, plan) {
  const sw = SegmentedControl({ label: t("layers.view"), size: "small", value: on ? "layers" : "model",
    options: [{ value: "model", label: t("layers.model") }, { value: "layers", label: t("layers.layers") }],
    onChange: (v) => { on = v === "layers"; upto = null; services.rerender(); } });
  sw.dataset.role = "layers-switch";
  stage.append(h("div", { class: "sim-views" }, sw));
  const theme = document.documentElement.dataset.theme ?? "";
  const key = `${plan.key}|${plan.gcode ? "gcode" : "ours"}|${theme}`;
  if (!on || !services.stage.part) { hideLayers(services); return; }
  if (plan.waiting) { hideLayers(services); stage.append(h("div", { class: "layers-bar" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("layers.waiting")))); return; }
  if (data?.key !== key) { hideLayers(services); upto = null; load(key, { services, ...plan }); }
  if (data.error) { stage.append(h("div", { class: "layers-bar", role: "alert" }, t("layers.failed"))); return; }
  if (!data.lines) { stage.append(h("div", { class: "layers-bar", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", {}, t("layers.loading")))); return; }

  const lines = data.lines, last = lines.layer_no.length - 1;
  if (last < 0) return;
  draw(services, key, lines);
  const at = (i) => t("layers.at", { layer: lines.layer_no[i], total: lines.total_layers, z: lines.z_mm[i] });
  const label = h("b", { class: "num", dataset: { role: "layers-at" } }, at(upto ?? last));
  const slider = h("input", { type: "range", min: "0", max: String(last), step: "1", value: String(upto ?? last), "aria-label": t("layers.slider"),
    dataset: { role: "layers-slider", focusKey: "layers-slider" },
    oninput: () => { upto = Number(slider.value); label.textContent = at(upto); view.upTo(upto); } });
  const used = new Set(lines.kind);
  stage.append(h("div", { class: "layers-bar", dataset: { source: data.source } }, h("div", { class: "layers-bar__row" }, label, slider),
    h("ul", { class: "layers-key" }, KINDS.map((k, i) => used.has(i) && h("li", {}, h("span", { style: `background: var(${COLORS[k]})`, "aria-hidden": "true" }), t(`layers.kind.${k}`)))),
    data.source === "ours" ? h("p", { class: "ui-hint" }, t("layers.ours")) : null));
}
