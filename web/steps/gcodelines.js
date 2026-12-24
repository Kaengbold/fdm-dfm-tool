// The printed lines out of a slicer's G-code, for the layer preview (T-780). Reads what OrcaSlicer, Bambu Studio and
// PrusaSlicer write: moves, arcs, and their comments for what a line is and how wide it is. No DOM: runs under Node
// (core/tests/test_print_layers.py). Same shape as the engine's print_lines (core/fdmcore/layerview.py).

export const KINDS = ["outer_wall", "inner_wall", "solid", "infill", "support", "brim"];

/** A feature comment ("Outer wall", "Sparse infill", "Support interface" …) → its kind, -1 for what isn't the print
 * (the purge line, a prime tower). */
export function kindOfFeature(name) {
  const n = name.toLowerCase();
  if (/custom|prime|wipe|purge|undefined/.test(n)) return -1;
  if (/support/.test(n)) return 4;
  if (/brim|skirt/.test(n)) return 5;
  if (/outer wall|external perimeter|overhang/.test(n)) return 0;
  if (/wall|perimeter/.test(n)) return 1;
  if (/sparse|internal infill$/.test(n)) return 3;
  return 2; // top, bottom, solid infill, bridges, gap fill, ironing
}

const ARC_STEP = Math.PI / 12;

/** The lines of ``gcode`` (text or bytes): {segments, kind, layer, width, height, layer_no, z_mm, total_layers}, centred on
 * the part in x and y. More than ``limit`` lines: only every so many layers, each drawn as high as the ones it stands for. */
export function gcodeLines(gcode, limit = 160_000) {
  const text = typeof gcode === "string" ? gcode : new TextDecoder().decode(gcode);
  const seg = [], kinds = [], layers = [], widths = [];
  const tops = [];
  let x = 0, y = 0, z = 0, e = 0, relE = false, relXY = false, kind = -1, width = 0.42, layer = -1, layerZ = -1;
  const put = (nx, ny) => {
    if (z > layerZ + 1e-4) { layer += 1; layerZ = z; tops.push(z); }
    seg.push(x, y, nx, ny);
    kinds.push(kind);
    layers.push(layer);
    widths.push(width);
  };
  let at = 0;
  while (at < text.length) {
    let end = text.indexOf("\n", at);
    if (end < 0) end = text.length;
    const c = text.charCodeAt(at);
    if (c === 59) { // ;
      const line = text.slice(at + 1, Math.min(end, at + 80)).trim();
      const m = /^(TYPE|FEATURE|WIDTH|LINE_WIDTH):\s*(.+)$/.exec(line);
      if (m) {
        if (m[1] === "TYPE" || m[1] === "FEATURE") kind = kindOfFeature(m[2]);
        else width = Number(m[2]) || width;
      }
    } else if (c === 71 || c === 77) { // G, M
      let line = text.slice(at, end);
      const semi = line.indexOf(";");
      if (semi >= 0) line = line.slice(0, semi);
      const code = /^([GM]\d+)/.exec(line)?.[1];
      if (code === "M82") relE = false;
      else if (code === "M83") relE = true;
      else if (code === "G90") relXY = false;
      else if (code === "G91") relXY = true;
      else if (code === "G92" || code === "G0" || code === "G1" || code === "G2" || code === "G3") {
        const w = {};
        for (const [, k, v] of line.slice(code.length).matchAll(/([XYZEIJ])\s*(-?[\d.]+)/g)) w[k] = Number(v);
        if (code === "G92") { if (w.E != null) e = w.E; } else {
          const nx = w.X == null ? x : relXY ? x + w.X : w.X, ny = w.Y == null ? y : relXY ? y + w.Y : w.Y;
          const nz = w.Z == null ? z : relXY ? z + w.Z : w.Z;
          const push = w.E == null ? 0 : relE ? w.E : w.E - e;
          if (w.E != null) e = relE ? e + w.E : w.E;
          z = nz;
          if (push > 0 && kind >= 0 && (nx !== x || ny !== y)) {
            if (code === "G2" || code === "G3") {
              const cx = x + (w.I ?? 0), cy = y + (w.J ?? 0), r = Math.hypot(x - cx, y - cy);
              const a0 = Math.atan2(y - cy, x - cx);
              let turn = Math.atan2(ny - cy, nx - cx) - a0;
              if (code === "G2" && turn >= 0) turn -= 2 * Math.PI;
              if (code === "G3" && turn <= 0) turn += 2 * Math.PI;
              const n = Math.max(1, Math.ceil(Math.abs(turn) / ARC_STEP));
              for (let i = 1; i < n; i++) {
                const px = cx + r * Math.cos(a0 + (turn * i) / n), py = cy + r * Math.sin(a0 + (turn * i) / n);
                put(px, py);
                x = px;
                y = py;
              }
            }
            put(nx, ny);
          }
          x = nx;
          y = ny;
        }
      }
    }
    at = end + 1;
  }
  return pack(seg, kinds, layers, widths, tops, limit);
}

function pack(seg, kinds, layers, widths, tops, limit) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let i = 0; i < kinds.length; i++) {
    if (kinds[i] > 3) continue; // the brim and the supports aren't what the part is centred by
    for (const o of [i * 4, i * 4 + 2]) {
      x0 = Math.min(x0, seg[o]); x1 = Math.max(x1, seg[o]);
      y0 = Math.min(y0, seg[o + 1]); y1 = Math.max(y1, seg[o + 1]);
    }
  }
  const cx = Number.isFinite(x0) ? (x0 + x1) / 2 : 0, cy = Number.isFinite(y0) ? (y0 + y1) / 2 : 0;
  const every = Math.max(1, Math.ceil(kinds.length / limit));
  const shown = tops.map((_, k) => k).filter((k) => k % every === every - 1 || k === tops.length - 1 || k === 0);
  const index = new Map(shown.map((k, i) => [k, i]));
  const keep = [];
  for (let i = 0; i < kinds.length; i++) if (index.has(layers[i])) keep.push(i);
  const out = { segments: new Float32Array(keep.length * 6), kind: new Uint8Array(keep.length), layer: new Int32Array(keep.length),
    width: new Float32Array(keep.length), height: new Float32Array(keep.length),
    layer_no: shown.map((k) => k + 1), z_mm: shown.map((k) => Math.round(tops[k] * 100) / 100), total_layers: tops.length };
  keep.forEach((i, j) => {
    const l = index.get(layers[i]), top = tops[layers[i]];
    out.segments.set([seg[i * 4] - cx, seg[i * 4 + 1] - cy, top, seg[i * 4 + 2] - cx, seg[i * 4 + 3] - cy, top], j * 6);
    out.kind[j] = kinds[i];
    out.layer[j] = l;
    out.width[j] = widths[i];
    out.height[j] = top - (l ? tops[shown[l - 1]] : 0);
  });
  return out;
}
