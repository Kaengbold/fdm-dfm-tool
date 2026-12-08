// Compact 2D SVG mini-animations for the Problems step (T-613).
// Only mounted inside an expanded problem row (zero work when collapsed). Hovering a fix inside that row swaps the
// diagram to show what the fix does (e.g. round hole → teardrop to stop sagging) alongside the 3D ghost on the part.
import { h } from "../ui/dom.js";
import { t } from "../i18n.js";

const SVG = "http://www.w3.org/2000/svg";

function svg(attrs, ...children) {
  const el = document.createElementNS(SVG, "svg");
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  for (const c of children) if (c) el.append(c);
  return el;
}
function s(tag, attrs = {}) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

/** Map a finding rule to its 2D problem animation kind (or null if none fits). */
export function problemAnimKind(finding) {
  const r = String(finding?.rule ?? "").toLowerCase();
  if (/tipping_risk|tall_thin/.test(r)) return "tipping";
  if (/small_bed_contact|print_may_fail/.test(r)) return "small_bed";
  if (/warp|sharp_corner|peel|lift|shrink/.test(r)) return "warp";
  if (/sideways_hole|hole_oval|hole_closes|hole_undersized|bridge_sag/.test(r)) return "hole_sag";
  if (/overhang|unsupported|midair|trapped_support|droop|ledge|ceiling/.test(r)) return "overhang";
  if (/thin_wall|wall_thin|gap_fuses|shallow_relief|side_detail|narrow/.test(r)) return "thin_wall";
  if (/elephant|first_layer/.test(r)) return "elephant";
  if (/weak|upright_pin|thin_neck|stress|fillet|layer_bond/.test(r)) return "weak_corner";
  if (/heat|cool|small_layers/.test(r)) return "overheat";
  return null;
}

/** Map a hovered fix to its 2D fix-preview animation kind (or null to keep the problem animation). */
export function fixAnimKind(fix) {
  if (!fix) return null;
  const text = `${fix.id ?? ""} ${fix.text ?? ""} ${Object.keys(fix.settings ?? {}).join(" ")}`.toLowerCase();
  if (/teardrop/.test(text)) return "fix_teardrop";
  if (/sacrificial|bridge_layer|cover|midair/.test(text)) return "fix_bridge";
  if (/chamfer|elephant/.test(text)) return "fix_chamfer";
  if (/brim|ear|round|fillet/.test(text)) return "fix_brim_fillet";
  if (/support/.test(text)) return "fix_support";
  if (/thicken|wall_loops|wall|layer_height|infill/.test(text)) return "fix_thicken";
  return null;
}

function drawScene(kind) {
  const W = 220, H = 76;
  const base = { viewBox: `0 0 ${W} ${H}`, class: `prob-anim__svg is-${kind}`, role: "img", "aria-hidden": "true" };
  switch (kind) {
    case "tipping":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 102, y: 12, width: 16, height: 52, rx: 2, class: "pa-part pa-tip-body" }),
        s("path", { d: "M126 24 L144 24 M138 19 L144 24 L138 29", class: "pa-arrow pa-pulse" }));
    case "small_bed":
      return svg(base,
        s("line", { x1: 16, y1: 62, x2: 204, y2: 62, class: "pa-bed" }),
        s("path", { d: "M72 16 L148 16 L120 62 L100 62 Z", class: "pa-part pa-tip-body" }),
        s("line", { x1: 98, y1: 62, x2: 122, y2: 62, class: "pa-crack pa-pulse" }));
    case "warp":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("path", { d: "M34 60 L186 60 L186 24 L34 24 Z", class: "pa-part pa-warp-body" }),
        s("path", { d: "M34 56 L28 42 M186 56 L192 42", class: "pa-arrow pa-pulse" }));
    case "hole_sag":
      return svg(base,
        s("rect", { x: 40, y: 12, width: 140, height: 52, rx: 4, class: "pa-part" }),
        s("circle", { cx: 110, cy: 38, r: 18, class: "pa-void" }),
        s("path", { d: "M93 26 Q110 20 127 26", class: "pa-sag-line" }),
        s("path", { d: "M110 15 L110 27", class: "pa-arrow pa-pulse" }));
    case "overhang":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M36 64 L36 22 L152 22 L152 34 L76 34 L76 64 Z", class: "pa-part" }),
        s("path", { d: "M76 34 Q114 34 152 34", class: "pa-droop-line" }),
        s("path", { d: "M122 38 L122 52", class: "pa-arrow pa-pulse" }));
    case "thin_wall":
      return svg(base,
        s("rect", { x: 86, y: 12, width: 48, height: 52, rx: 2, class: "pa-part" }),
        s("line", { x1: 94, y1: 14, x2: 94, y2: 62, class: "pa-bead" }),
        s("line", { x1: 126, y1: 14, x2: 126, y2: 62, class: "pa-bead" }),
        s("rect", { x: 102, y: 16, width: 16, height: 44, class: "pa-gap pa-pulse" }));
    case "elephant":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("rect", { x: 56, y: 18, width: 108, height: 34, class: "pa-part" }),
        s("rect", { x: 46, y: 52, width: 128, height: 8, rx: 2, class: "pa-squish" }));
    case "weak_corner":
      return svg(base,
        s("path", { d: "M42 62 L42 16 L84 16 L84 44 L178 44 L178 62 Z", class: "pa-part" }),
        s("line", { x1: 44, y1: 44, x2: 84, y2: 44, class: "pa-crack pa-pulse" }),
        s("circle", { cx: 84, cy: 44, r: 7, class: "pa-hot-dot pa-pulse" }));
    case "overheat":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M96 64 L102 20 L118 20 L124 64 Z", class: "pa-part" }),
        s("ellipse", { cx: 110, cy: 22, rx: 12, ry: 7, class: "pa-hot-dot pa-pulse" }));
    case "fix_teardrop":
      return svg(base,
        s("rect", { x: 40, y: 10, width: 140, height: 56, rx: 4, class: "pa-part" }),
        s("circle", { cx: 110, cy: 42, r: 16, class: "pa-void" }),
        s("path", { d: "M96 34 L110 18 L124 34 Z", class: "pa-fix-cut" }));
    case "fix_chamfer":
      return svg(base,
        s("line", { x1: 16, y1: 62, x2: 204, y2: 62, class: "pa-bed" }),
        s("path", { d: "M44 62 L44 20 L166 20 L166 34 L82 34 L82 62 Z", class: "pa-part" }),
        s("path", { d: "M82 34 L112 34 L82 62 Z", class: "pa-fix-add" }));
    case "fix_brim_fillet":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("rect", { x: 48, y: 22, width: 124, height: 38, rx: 6, class: "pa-part" }),
        s("rect", { x: 26, y: 56, width: 168, height: 4, rx: 2, class: "pa-fix-add" }));
    case "fix_bridge":
      return svg(base,
        s("rect", { x: 44, y: 12, width: 132, height: 52, rx: 3, class: "pa-part" }),
        s("rect", { x: 74, y: 36, width: 72, height: 28, class: "pa-void" }),
        s("rect", { x: 94, y: 12, width: 32, height: 24, class: "pa-void" }),
        s("rect", { x: 74, y: 34, width: 72, height: 4, class: "pa-fix-add" }));
    case "fix_support":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M36 64 L36 22 L152 22 L152 34 L76 34 L76 64 Z", class: "pa-part" }),
        s("path", { d: "M108 64 L118 34 L132 34 L142 64 Z", class: "pa-fix-add" }));
    case "fix_thicken":
      return svg(base,
        s("rect", { x: 82, y: 12, width: 56, height: 52, rx: 2, class: "pa-part" }),
        s("rect", { x: 74, y: 12, width: 8, height: 52, class: "pa-fix-add" }),
        s("rect", { x: 138, y: 12, width: 8, height: 52, class: "pa-fix-add" }));
    default:
      return null;
  }
}

/** Build the interactive 2D animation widget for an expanded problem row. Call ``setFix(fix | null)`` on hover. */
export function problemPreview(finding) {
  const baseKind = problemAnimKind(finding);
  if (!baseKind) return null;
  const host = h("figure", { class: "prob-anim", dataset: { kind: baseKind } });
  let current = null;
  function show(kind, isFix = false) {
    if (kind === current) return;
    current = kind;
    host.dataset.kind = kind;
    host.classList.toggle("is-fix", isFix);
    host.replaceChildren(drawScene(kind), h("figcaption", { class: "prob-anim__cap" }, t(`problems.anim.${kind}`)));
  }
  show(baseKind, false);
  return Object.assign(host, {
    setFix(fix) {
      const fk = fixAnimKind(fix);
      show(fk ?? baseKind, Boolean(fk));
    },
  });
}

// ---------- Tools mode: card icons, "how it prints" picture strips & ghost size labels (T-683) ----------

/** 24 × 24 stroke icons for every card in TOOL_CARDS (workshop.js). */
export const TOOL_ICONS = {
  edge: ["M4 18V7a3 3 0 0 1 3-3h13", "M9 20h11V9", "M9 15a6 6 0 0 1 6-6"],
  gaps: ["M4 4h16v16H4z", "M12 8v8", "M8 12h8"],
  gussets: ["M5 19V5", "M5 19h14", "M5 11l8 8", "M5 15l4 4"],
  thicken: ["M9 4h6v16H9z", "M5 4v16", "M19 4v16", "M5 12h4", "M15 12h4"],
  hollow: ["M4 5h16v14H4z", "M8 5v10h8V5"],
  ledge: ["M4 19V5h15v5h-9v9z", "M10 10l9 0L10 19z"],
  roof: ["M12 5l6 6a6 6 0 1 1-12 0z"],
  ears: ["M5 19h14", "M7 19V9h10v10", "M4 19a3 3 0 1 1 6 0", "M14 19a3 3 0 1 1 6 0"],
  footchamfer: ["M4 19h16", "M7 19l-2-2V6h14v11l-2 2z"],
  bridge: ["M4 6h16v13H4z", "M8 19v-6h8v6", "M10 13V6h4v7", "M8 13h8"],
  sidebrace: ["M6 19V5h4v14z", "M12 19V7l7 12z", "M10 10h2", "M10 14h2", "M4 19h16"],
  supportwalls: ["M4 5h16v4H4z", "M6 19v-8", "M10 19v-8", "M14 19v-8", "M18 19v-8", "M5 19h14"],
  bedanchor: ["M4 18h16", "M7 18V8h6v10", "M13 17h3", "M16 18a3 3 0 1 1 5 0"],
  pillar: ["M4 5h16v3H4z", "M11 10h2v2h-2z", "M10 12h4v5h-4z", "M7 17h10v2H7z"],
  holeplug: ["M4 6h12v12H4z", "M10 12m-4 0a4 4 0 1 0 8 0a4 4 0 1 0-8 0", "M10 9v6", "M16 10h4v4h-4"],
  vent: ["M4 6l16 0", "M5 10l4-2 4 2v4l-4 2-4-2z", "M13 10l4-2 2 1v6l-2 1-4-2z"],
  tolerances: ["M8 5v14", "M16 5v14", "M8 12h8", "M10 9l-2 3 2 3", "M14 9l2 3-2 3"],
  hole: ["M4 5h16v14H4z", "M9 5v9h6V5", "M9 14l3 2 3-2"],
  nutslot: ["M4 5h16v14H4z", "M10 5v14", "M14 5v14", "M9 10h11v4H9z"],
  boss: ["M4 19h16", "M8 19l1-2V6h6v11l1 2", "M11 6v8h2V6"],
  magnet: ["M4 6h16v12H4z", "M8 10h8v4H8z", "M12 3v5", "M10 6l2 2 2-2"],
  footrecess: ["M4 18h16", "M6 18V9h12v9", "M9 18v-4h6v4"],
  keyhole: ["M12 6a2.5 2.5 0 0 1 2.5 2.5V12a4.5 4.5 0 1 1-5 0V8.5A2.5 2.5 0 0 1 12 6z"],
  ziptie: ["M4 10h16v4H4z", "M9 6h6v12H9z"],
  cable: ["M4 7h10a3 3 0 0 1 0 6h-4a3 3 0 0 0 0 6h10", "M4 7v0", "M20 19v0"],
  pressfit: ["M12 12m-7 0a7 7 0 1 0 14 0a7 7 0 1 0-14 0", "M12 5v2", "M12 17v2", "M5 12h2", "M17 12h2"],
  alignpeg: ["M5 16h14v4H5z", "M8 16V9l1-2h2l1 2v7", "M15 11a2 2 0 1 0 4 0a2 2 0 1 0-4 0", "M5 6h5a2 2 0 0 1 0 4H5a2 2 0 0 1 0-4z"],
  dovetail: ["M4 18h16", "M7 18l2-6H5l-1 6", "M17 18l-2-6h4l1 6", "M9 12l-3-6h12l-3 6z"],
  thread: ["M8 4h8v16H8z", "M6 7l12 2", "M6 11l12 2", "M6 15l12 2"],
  clip: ["M4 18h16", "M6 18V8h10l3 3-3 2H9v5"],
  hinge: ["M3 18h18", "M3 18V9h7v6h4V9h7v9"],
  piphinge: ["M4 8h16v8H4z", "M9 8l3 4-3 4", "M15 8l-3 4 3 4"],
  split: ["M4 6h6v12H4z", "M14 6h6v12h-6z", "M12 3v18"],
  text: ["M5 6h14", "M12 6v13", "M9 19h6"],
  labelplate: ["M4 6l2-2h12l2 2v12l-2 2H6l-2-2z", "M8 10h8", "M8 14h6"],
  knurl: ["M6 5h12v14H6z", "M6 9l4-4", "M6 15l10-10", "M10 19l8-8", "M6 15l4 4", "M6 9l10 10", "M10 5l8 8"],
};

/** Small inline SVG icon for a tool card in TOOL_CARDS. */
export function toolIcon(id) {
  const paths = TOOL_ICONS[id] ?? ["M5 5h14v14H5z"];
  return svg(
    { viewBox: "0 0 24 24", class: "shop-tool__icon", "aria-hidden": "true", "data-icon": id },
    ...paths.map((d) => s("path", { d })),
  );
}

/** 220 × 76 "how it prints" diagram for every tool in TOOL_CARDS. */
function drawToolScene(id) {
  const W = 220, H = 76;
  const base = { viewBox: `0 0 ${W} ${H}`, class: `tool-pic__svg is-${id}`, role: "img", "aria-hidden": "true" };
  switch (id) {
    case "edge":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M34 64 L34 18 L66 18 L66 44 L106 44 L106 64 Z", class: "pa-part" }),
        s("path", { d: "M66 32 Q66 44 78 44 L66 44 Z", class: "pa-fix-add" }),
        s("path", { d: "M130 64 L130 20 L186 20 L186 52 L174 64 Z", class: "pa-part" }),
        s("path", { d: "M174 64 L186 52 L186 64 Z", class: "pa-fix-cut" }));
    case "gaps":
      return svg(base,
        s("rect", { x: 34, y: 12, width: 152, height: 52, rx: 4, class: "pa-part" }),
        s("path", { d: "M42 22 L66 54 M66 22 L42 54 M154 22 L178 54 M178 22 L154 54", class: "tp-infill" }),
        s("circle", { cx: 110, cy: 38, r: 19, class: "tp-wall-ring pa-pulse" }),
        s("circle", { cx: 110, cy: 38, r: 12, class: "tp-wall-ring" }),
        s("circle", { cx: 110, cy: 38, r: 4, class: "pa-fix-cut" }));
    case "gussets":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M52 64 L52 14 L76 14 L76 48 L168 48 L168 64 Z", class: "pa-part" }),
        s("path", { d: "M76 22 L114 48 L76 48 Z", class: "pa-fix-add" }),
        s("path", { d: "M90 32 L128 48 L90 48 Z", class: "pa-fix-add", style: "opacity:0.65" }));
    case "thicken":
      return svg(base,
        s("rect", { x: 86, y: 12, width: 48, height: 52, rx: 2, class: "pa-part" }),
        s("rect", { x: 74, y: 12, width: 12, height: 52, rx: 1, class: "pa-fix-add" }),
        s("rect", { x: 134, y: 12, width: 12, height: 52, rx: 1, class: "pa-fix-add" }),
        s("line", { x1: 80, y1: 16, x2: 80, y2: 60, class: "pa-bead" }),
        s("line", { x1: 110, y1: 16, x2: 110, y2: 60, class: "pa-bead" }),
        s("line", { x1: 140, y1: 16, x2: 140, y2: 60, class: "pa-bead" }));
    case "hollow":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 54, y: 14, width: 112, height: 50, rx: 3, class: "pa-part" }),
        s("rect", { x: 68, y: 14, width: 84, height: 36, class: "pa-fix-cut" }));
    case "ledge":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M42 64 L42 16 L166 16 L166 30 L84 30 L84 64 Z", class: "pa-part" }),
        s("path", { d: "M84 30 L118 30 L84 64 Z", class: "pa-fix-add" }));
    case "roof":
      return svg(base,
        s("rect", { x: 40, y: 10, width: 140, height: 56, rx: 4, class: "pa-part" }),
        s("circle", { cx: 110, cy: 42, r: 16, class: "pa-void" }),
        s("path", { d: "M96 34 L110 18 L124 34 Z", class: "pa-fix-cut" }));
    case "ears":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("rect", { x: 52, y: 20, width: 116, height: 40, rx: 2, class: "pa-part" }),
        s("ellipse", { cx: 52, cy: 58, rx: 18, ry: 4, class: "pa-fix-add" }),
        s("ellipse", { cx: 168, cy: 58, rx: 18, ry: 4, class: "pa-fix-add" }));
    case "footchamfer":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("path", { d: "M54 18 L166 18 L166 50 L156 60 L64 60 L54 50 Z", class: "pa-part" }),
        s("path", { d: "M54 50 L64 60 L54 60 Z", class: "pa-fix-cut" }),
        s("path", { d: "M166 50 L156 60 L166 60 Z", class: "pa-fix-cut" }));
    case "bridge":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 44, y: 12, width: 132, height: 52, rx: 3, class: "pa-part" }),
        s("rect", { x: 74, y: 38, width: 72, height: 26, class: "pa-void" }),
        s("rect", { x: 96, y: 12, width: 28, height: 26, class: "pa-void" }),
        s("rect", { x: 74, y: 34, width: 72, height: 4, class: "pa-fix-add" }),
        s("rect", { x: 86, y: 30, width: 48, height: 4, class: "pa-fix-add" }));
    case "sidebrace":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 80, y: 12, width: 14, height: 52, rx: 1, class: "pa-part" }),
        s("path", { d: "M100 64 L100 16 L108 16 L146 64 Z", class: "pa-fix-add" }),
        s("rect", { x: 92, y: 24, width: 10, height: 3, class: "pa-fix-add" }),
        s("rect", { x: 92, y: 38, width: 10, height: 3, class: "pa-fix-add" }),
        s("rect", { x: 92, y: 52, width: 10, height: 3, class: "pa-fix-add" }));
    case "supportwalls":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M38 64 L38 14 L182 14 L182 26 L68 26 L68 64 Z", class: "pa-part" }),
        s("rect", { x: 78, y: 31, width: 6, height: 30, class: "pa-fix-add" }),
        s("rect", { x: 108, y: 31, width: 6, height: 30, class: "pa-fix-add" }),
        s("rect", { x: 138, y: 31, width: 6, height: 30, class: "pa-fix-add" }),
        s("rect", { x: 168, y: 31, width: 6, height: 30, class: "pa-fix-add" }),
        s("rect", { x: 76, y: 60, width: 100, height: 4, class: "pa-fix-add" }));
    case "bedanchor":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("rect", { x: 84, y: 18, width: 52, height: 42, rx: 14, class: "pa-part" }),
        s("rect", { x: 64, y: 57, width: 22, height: 3, class: "pa-fix-add" }),
        s("ellipse", { cx: 48, cy: 58, rx: 18, ry: 4, class: "pa-fix-add" }),
        s("rect", { x: 134, y: 57, width: 22, height: 3, class: "pa-fix-add" }),
        s("ellipse", { cx: 172, cy: 58, rx: 18, ry: 4, class: "pa-fix-add" }));
    case "pillar":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("path", { d: "M42 64 L42 16 L154 16 L154 28 L72 28 L72 64 Z", class: "pa-part" }),
        s("rect", { x: 122, y: 33, width: 8, height: 6, class: "pa-fix-add" }),
        s("rect", { x: 118, y: 39, width: 16, height: 21, class: "pa-fix-add" }),
        s("rect", { x: 108, y: 60, width: 36, height: 4, class: "pa-fix-add" }));
    case "holeplug":
      return svg(base,
        s("rect", { x: 40, y: 12, width: 116, height: 52, rx: 4, class: "pa-part" }),
        s("circle", { cx: 98, cy: 38, r: 19, class: "pa-void" }),
        s("rect", { x: 94, y: 23, width: 8, height: 30, rx: 1, class: "pa-fix-add" }),
        s("path", { d: "M156 26 L180 26 L180 42 L156 48 Z", class: "pa-fix-add" }),
        s("path", { d: "M186 36 L202 36 M197 31 L202 36 L197 41", class: "tp-accent-arrow pa-pulse" }));
    case "vent":
      return svg(base,
        s("rect", { x: 34, y: 12, width: 152, height: 52, rx: 4, class: "pa-part" }),
        s("polygon", { points: "70,22 82,29 82,47 70,54 58,47 58,29", class: "pa-fix-cut" }),
        s("polygon", { points: "110,22 122,29 122,47 110,54 98,47 98,29", class: "pa-fix-cut" }),
        s("polygon", { points: "150,22 162,29 162,47 150,54 138,47 138,29", class: "pa-fix-cut" }));
    case "tolerances":
      return svg(base,
        s("rect", { x: 34, y: 18, width: 64, height: 40, rx: 3, class: "pa-part" }),
        s("rect", { x: 64, y: 26, width: 34, height: 24, class: "pa-void" }),
        s("rect", { x: 112, y: 28, width: 72, height: 20, rx: 2, class: "pa-fix-add" }),
        s("path", { d: "M108 38 L94 38 M99 33 L94 38 L99 43", class: "tp-accent-arrow pa-pulse" }));
    case "hole":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 46, y: 18, width: 128, height: 46, rx: 3, class: "pa-part" }),
        s("rect", { x: 94, y: 18, width: 32, height: 32, class: "pa-fix-cut" }),
        s("path", { d: "M110 6 L110 20 M105 15 L110 20 L115 15", class: "tp-accent-arrow pa-pulse" }));
    case "nutslot":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 44, y: 14, width: 132, height: 50, rx: 3, class: "pa-part" }),
        s("rect", { x: 96, y: 14, width: 16, height: 50, class: "pa-void" }),
        s("rect", { x: 88, y: 32, width: 88, height: 14, class: "pa-fix-cut" }),
        s("path", { d: "M192 39 L164 39 M169 34 L164 39 L169 44", class: "tp-accent-arrow pa-pulse" }));
    case "boss":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 34, y: 50, width: 152, height: 14, rx: 2, class: "pa-part" }),
        s("path", { d: "M76 50 L88 38 L88 16 L132 16 L132 38 L144 50 Z", class: "pa-fix-add" }),
        s("rect", { x: 102, y: 16, width: 16, height: 28, class: "pa-void" }));
    case "magnet":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 44, y: 20, width: 132, height: 44, rx: 3, class: "pa-part" }),
        s("rect", { x: 84, y: 32, width: 52, height: 18, class: "pa-void" }),
        s("rect", { x: 88, y: 36, width: 44, height: 12, rx: 2, class: "tp-drop-piece" }),
        s("line", { x1: 44, y1: 30, x2: 176, y2: 30, class: "tp-pause-line" }),
        s("path", { d: "M110 8 L110 24 M105 19 L110 24 L115 19", class: "tp-accent-arrow pa-pulse" }));
    case "footrecess":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("path", { d: "M44 16 L176 16 L176 60 L146 60 L140 54 L140 42 L80 42 L80 54 L74 60 L44 60 Z", class: "pa-part" }),
        s("rect", { x: 82, y: 44, width: 56, height: 16, rx: 3, class: "pa-fix-add" }));
    case "keyhole":
      return svg(base,
        s("rect", { x: 40, y: 10, width: 140, height: 56, rx: 4, class: "pa-part" }),
        s("path", { d: "M96 42 A14 14 0 1 0 124 42 L119 42 L119 24 L110 15 L101 24 L101 42 Z", class: "pa-fix-cut" }));
    case "ziptie":
      return svg(base,
        s("rect", { x: 36, y: 20, width: 148, height: 36, rx: 3, class: "pa-part" }),
        s("path", { d: "M82 56 L82 32 L110 20 L138 32 L138 56 Z", class: "pa-fix-cut" }),
        s("rect", { x: 92, y: 34, width: 36, height: 8, rx: 2, class: "pa-fix-add" }));
    case "pressfit":
      return svg(base,
        s("rect", { x: 38, y: 10, width: 144, height: 56, rx: 4, class: "pa-part" }),
        s("circle", { cx: 110, cy: 38, r: 21, class: "pa-void" }),
        s("polygon", { points: "110,17 106,24 114,24", class: "pa-fix-add" }),
        s("polygon", { points: "110,59 106,52 114,52", class: "pa-fix-add" }),
        s("polygon", { points: "89,38 96,34 96,42", class: "pa-fix-add" }),
        s("polygon", { points: "131,38 124,34 124,42", class: "pa-fix-add" }),
        s("circle", { cx: 110, cy: 38, r: 12, class: "tp-pin" }));
    case "clip":
      return svg(base,
        s("line", { x1: 16, y1: 62, x2: 204, y2: 62, class: "pa-bed" }),
        s("rect", { x: 38, y: 20, width: 34, height: 42, rx: 2, class: "pa-part" }),
        s("path", { d: "M72 34 L148 34 L164 24 L172 34 L172 48 L72 48 Z", class: "pa-fix-add" }),
        s("line", { x1: 76, y1: 41, x2: 164, y2: 41, class: "tp-layer-line" }));
    case "hinge":
      return svg(base,
        s("line", { x1: 16, y1: 60, x2: 204, y2: 60, class: "pa-bed" }),
        s("path", { d: "M34 60 L34 26 L98 26 L98 52 L122 52 L122 26 L186 26 L186 60 Z", class: "pa-part" }),
        s("rect", { x: 98, y: 26, width: 24, height: 26, class: "pa-fix-cut" }),
        s("rect", { x: 96, y: 52, width: 28, height: 8, class: "pa-fix-add" }));
    case "piphinge":
      return svg(base,
        s("line", { x1: 16, y1: 62, x2: 204, y2: 62, class: "pa-bed" }),
        s("path", { d: "M34 22 L88 22 L102 38 L88 54 L34 54 Z", class: "pa-part" }),
        s("path", { d: "M186 22 L132 22 L118 38 L132 54 L186 54 Z", class: "pa-part" }),
        s("polygon", { points: "96,22 124,22 110,38", class: "pa-fix-add" }),
        s("polygon", { points: "96,54 124,54 110,38", class: "pa-fix-add" }));
    case "split":
      return svg(base,
        s("rect", { x: 36, y: 18, width: 64, height: 42, rx: 3, class: "pa-part" }),
        s("rect", { x: 120, y: 18, width: 64, height: 42, rx: 3, class: "pa-part" }),
        s("rect", { x: 94, y: 34, width: 32, height: 10, rx: 2, class: "pa-fix-add" }),
        s("line", { x1: 110, y1: 10, x2: 110, y2: 66, class: "tp-pause-line" }));
    case "text":
      return svg(base,
        s("line", { x1: 16, y1: 62, x2: 204, y2: 62, class: "pa-bed" }),
        s("rect", { x: 40, y: 26, width: 140, height: 36, rx: 3, class: "pa-part" }),
        s("rect", { x: 64, y: 26, width: 12, height: 12, class: "pa-fix-cut" }),
        s("rect", { x: 90, y: 26, width: 12, height: 12, class: "pa-fix-cut" }),
        s("rect", { x: 124, y: 14, width: 12, height: 12, class: "pa-fix-add" }),
        s("rect", { x: 148, y: 14, width: 12, height: 12, class: "pa-fix-add" }));
    case "labelplate":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 36, y: 34, width: 148, height: 30, rx: 3, class: "pa-part" }),
        s("rect", { x: 52, y: 22, width: 116, height: 12, rx: 2, class: "pa-fix-add" }),
        s("line", { x1: 42, y1: 21, x2: 178, y2: 21, class: "tp-pause-line" }),
        s("rect", { x: 56, y: 12, width: 8, height: 10, class: "tp-drop-piece" }),
        s("rect", { x: 76, y: 12, width: 22, height: 10, class: "tp-drop-piece" }),
        s("rect", { x: 110, y: 12, width: 32, height: 10, class: "tp-drop-piece" }),
        s("rect", { x: 156, y: 12, width: 8, height: 10, class: "tp-drop-piece" }));
    case "alignpeg":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 26, y: 42, width: 168, height: 22, rx: 2, class: "pa-part" }),
        s("path", { d: "M54 42 L58 38 L58 24 L62 20 L68 20 L72 24 L72 38 L76 42 Z", class: "pa-fix-add" }),
        s("path", { d: "M144 42 L148 38 L148 24 L152 20 L158 20 L162 24 L162 38 L166 42 Z", class: "pa-fix-add" }),
        s("rect", { x: 26, y: 6, width: 168, height: 18, rx: 2, class: "pa-part", style: "opacity:0.55" }),
        s("rect", { x: 56, y: 10, width: 18, height: 14, rx: 2, class: "pa-fix-cut" }),
        s("rect", { x: 140, y: 10, width: 30, height: 14, rx: 4, class: "pa-fix-cut" }));
    case "dovetail":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 28, y: 42, width: 74, height: 22, rx: 2, class: "pa-part" }),
        s("path", { d: "M52 42 L40 18 L90 18 L78 42 Z", class: "pa-fix-add" }),
        s("rect", { x: 118, y: 20, width: 74, height: 44, rx: 2, class: "pa-part" }),
        s("path", { d: "M142 20 L130 46 L180 46 L168 20 Z", class: "pa-fix-cut" }));
    case "cable":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 38, y: 18, width: 144, height: 46, rx: 3, class: "pa-part" }),
        s("path", { d: "M90 18 L96 24 L96 28 L86 38 L86 52 L134 52 L134 38 L124 28 L124 24 L130 18 Z", class: "pa-fix-cut" }),
        s("circle", { cx: 110, cy: 40, r: 10, class: "tp-drop-piece" }));
    case "thread":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 36, y: 48, width: 148, height: 16, rx: 2, class: "pa-part" }),
        s("path", { d: "M82 48 L82 42 L76 38 L82 34 L76 30 L82 26 L76 22 L82 18 L88 12 L132 12 L138 18 L144 22 L138 26 L144 30 L138 34 L144 38 L138 42 L138 48 Z", class: "pa-fix-add" }));
    case "knurl":
      return svg(base,
        s("line", { x1: 16, y1: 64, x2: 204, y2: 64, class: "pa-bed" }),
        s("rect", { x: 64, y: 12, width: 92, height: 52, rx: 4, class: "pa-part" }),
        s("path", { d: "M72 20 L112 56 M92 20 L132 56 M112 20 L148 52 M148 20 L108 56 M128 20 L88 56 M108 20 L72 52", class: "pa-fix-cut", style: "fill:none;stroke-width:2.5" }));
    default:
      return null;
  }
}

/** Compact "how it prints" picture strip mounted at the top of each open tool panel (T-683). */
export function toolPicture(id) {
  const art = drawToolScene(id);
  if (!art) return null;
  return h("figure", { class: "tool-pic", dataset: { role: "tool-pic", tool: id } },
    art,
    h("figcaption", { class: "tool-pic__cap" }, t(`hand.pic.${id}`)));
}

// The parts of a tool scene that are the change itself; the rest is the part as it was (T-717).
const CHANGE = ".pa-fix-add, .pa-fix-cut, .tp-drop-piece, .tp-wall-ring, .tp-accent-arrow, .tp-pause-line, .tp-layer-line, .tp-pin";

/** Looping worked example for the tool list (T-717): the part as it is, a click where the tool goes, then the part
 * with the change, so "what does this do?" is answered before the tool is opened. Same drawing as the open tool's
 * picture; CSS runs the loop (and shows the result still when the user asks for less motion). */
export function toolDemo(id) {
  const art = drawToolScene(id);
  if (!art) return null;
  art.classList.add("tool-demo__svg");
  const ring = s("circle", { cx: 110, cy: 38, r: 7, class: "td-click" });
  art.append(ring);
  // Put the click on the change: its box is only known once the drawing is on the page.
  requestAnimationFrame(() => {
    try {
      const boxes = [...art.querySelectorAll(CHANGE)].map((el) => el.getBBox()).filter((b) => b.width || b.height);
      if (!boxes.length) return;
      const b = boxes[0];
      ring.setAttribute("cx", String(b.x + b.width / 2));
      ring.setAttribute("cy", String(b.y + b.height / 2));
    } catch { /* not laid out (hidden): the centre will do */ }
  });
  return h("figure", { class: "tool-demo", dataset: { role: "tool-demo", demo: id } },
    art,
    h("span", { class: "tool-demo__badge", "aria-hidden": "true" },
      h("span", { class: "td-before" }, t("workshop.demo.before")),
      h("span", { class: "td-after" }, t("workshop.demo.after"))));
}

const fmt1 = (v) => (Math.round(Number(v) * 10) / 10).toFixed(1);
const fmt2 = (v) => {
  const n = Math.round(Number(v) * 100) / 100;
  return Number.isInteger(n) ? `${n}.0` : String(n);
};

/**
 * Derive 1–3 concise size labels pinned to a tool's preview ghost from what the engine already returns (T-683).
 * Pure function (no DOM) so unit tests can verify every tool directly under Node.
 */
export function ghostLabels(toolId, edit, translate = t) {
  if (!edit) return [];
  const p = edit.intent?.params ?? {};
  const out = [];
  const push = (text, tone = null) => { if (text && out.length < 3) out.push(tone ? { text, tone } : { text }); };
  const wallLeft = () => {
    if (edit.wall_left_mm == null) return;
    push(translate("hand.label.wallLeft", { mm: fmt1(edit.wall_left_mm) }), edit.wall_left_mm < 1.0 ? "warn" : "info");
  };

  switch (toolId) {
    case "hole":
      if (p.diameter_mm != null && p.depth_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(p.diameter_mm), h: fmt1(p.depth_mm) }), "main");
      }
      wallLeft();
      break;
    case "magnet":
      if (p.diameter_mm != null && p.height_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(p.diameter_mm), h: fmt1(p.height_mm) }), "main");
      }
      if (p.kind === "closed" && edit.pause_layer != null) {
        const roof = edit.roof_mm != null ? fmt1(edit.roof_mm) : "0.6";
        push(translate("hand.label.roofPause", { mm: roof, layer: edit.pause_layer }), "info");
      } else if (p.kind === "slot" && edit.slot_length_mm != null) {
        const roof = edit.roof_mm != null ? fmt1(edit.roof_mm) : "0.6";
        push(translate("hand.label.slotRoof", { reach: fmt1(edit.slot_length_mm), roof }), "info");
      }
      wallLeft();
      break;
    case "gaps": {
      const count = p.count ?? edit.gap_points?.length ?? 1;
      if (p.shape === "slots") {
        push(translate("hand.label.gapSlots", { count, mm: fmt2(p.width_mm ?? 0.2) }), "main");
        const len = (edit.slot_segments ?? []).reduce((s, g) => s + (g.length_mm ?? 0), 0);
        if (len > 0) push(translate("hand.label.length", { mm: fmt1(len) }), "info");
      } else {
        push(translate("hand.label.gapPins", { count, mm: fmt2(p.diameter_mm ?? 0.6) }), "main");
      }
      break;
    }
    case "bridge": {
      const wide = p.wide_mm ?? p.span_mm;
      if (wide != null && p.narrow_mm != null) {
        push(translate("hand.label.bridgeSpan", { wide: fmt1(wide), narrow: fmt1(p.narrow_mm) }), "main");
      }
      const lh = p.layer_height_mm ?? 0.2;
      if (p.kind === "cover") push(translate("hand.label.bridgeCover", { mm: fmt2(lh) }), "info");
      else push(translate("hand.label.bridgeSteps", { mm: fmt2(2 * lh) }), "info");
      break;
    }
    case "edge":
      if (p.size != null) {
        const key = edit.intent?.op === "chamfer" ? "hand.label.chamfer" : "hand.label.round";
        push(translate(key, { mm: fmt1(p.size) }), "main");
      }
      break;
    case "text":
      if (edit.size_mm?.length === 2) {
        push(translate("hand.label.wh", { w: fmt1(edit.size_mm[0]), h: fmt1(edit.size_mm[1]) }), "main");
      }
      if (p.depth_mm != null) {
        push(translate(edit.op === "add" ? "hand.label.raise" : "hand.label.depth", { mm: fmt1(p.depth_mm) }), "info");
      }
      break;
    case "ledge":
      if (p.angle_deg != null) push(translate("hand.label.slope", { deg: Math.round(p.angle_deg) }), "main");
      break;
    case "roof":
      if (p.diameter_mm != null) push(translate("hand.label.diam", { d: fmt1(p.diameter_mm) }), "main");
      if (p.shape) push(translate(p.shape === "flat" ? "hand.roof.flat" : "hand.roof.teardrop"), "info");
      break;
    case "gussets":
      if (p.count != null && p.thickness_mm != null) {
        push(translate("hand.label.gussets", { count: p.count, mm: fmt1(p.thickness_mm) }), "main");
      }
      break;
    case "ears":
      if (p.diameter_mm != null && p.height_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(p.diameter_mm), h: fmt2(p.height_mm) }), "main");
      }
      if (p.count > 1) push(translate("hand.label.corners", { count: p.count }), "info");
      break;
    case "footchamfer":
      if (p.size != null) push(translate("hand.label.chamfer", { mm: fmt1(p.size) }), "main");
      if (edit.edge_count) push(translate("hand.label.edges", { count: edit.edge_count }), "info");
      break;
    case "nutslot":
      if (p.size && p.diameter_mm != null) push(translate("hand.label.sizeDiam", { size: p.size, d: fmt1(p.diameter_mm) }), "main");
      if (edit.slot_width_mm != null && edit.slot_height_mm != null) {
        push(translate("hand.label.slotSize", { w: fmt1(edit.slot_width_mm), h: fmt1(edit.slot_height_mm) }), "info");
      }
      break;
    case "boss":
      if (p.diameter_mm != null && p.height_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(p.diameter_mm), h: fmt1(p.height_mm) }), "main");
      }
      if (p.bore_mm != null && p.bore_mm > 0) push(translate("hand.label.bore", { d: fmt1(p.bore_mm) }), "info");
      break;
    case "footrecess":
      if (p.diameter_mm != null && p.depth_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(p.diameter_mm), h: fmt1(p.depth_mm) }), "main");
      }
      wallLeft();
      break;
    case "keyhole":
      if (p.slot_mm != null && p.length_mm != null) {
        push(translate("hand.label.slotSize", { w: fmt1(p.slot_mm), h: fmt1(p.length_mm) }), "main");
      }
      if (p.wall_mm != null) push(translate("hand.label.frontLip", { mm: fmt1(p.wall_mm) }), "info");
      break;
    case "ziptie":
      if (edit.slot_width_mm != null && edit.slot_height_mm != null) {
        push(translate("hand.label.slotSize", { w: fmt1(edit.slot_width_mm), h: fmt1(edit.slot_height_mm) }), "main");
      }
      if (edit.bridge_mm != null) push(translate("hand.label.bridgeLen", { mm: fmt1(edit.bridge_mm) }), "info");
      break;
    case "pressfit": {
      const d = edit.bore_diameter_mm ?? edit.pin_diameter_mm ?? p.diameter_mm;
      const len = edit.depth_mm ?? edit.height_mm ?? p.length_mm;
      if (d != null && len != null) push(translate("hand.label.diamDepth", { d: fmt1(d), h: fmt1(len) }), "main");
      if (edit.ribs > 0) push(translate("hand.label.ribs", { count: edit.ribs }), "info");
      wallLeft();
      break;
    }
    case "vent":
      if (p.width_mm != null && p.height_mm != null) {
        push(translate("hand.label.wh", { w: fmt1(p.width_mm), h: fmt1(p.height_mm) }), "main");
      }
      if (p.slot_mm != null && p.wall_mm != null) {
        push(translate("hand.label.ventCells", { slot: fmt1(p.slot_mm), wall: fmt1(p.wall_mm) }), "info");
      }
      break;
    case "thicken":
      if (edit.target_mm != null) push(translate("hand.label.wallTarget", { mm: fmt1(edit.target_mm) }), "main");
      break;
    case "hollow":
      if (p.wall_mm != null) push(translate("hand.label.wallTarget", { mm: fmt1(p.wall_mm) }), "main");
      push(translate(p.open ? "hand.hollow.open" : "hand.hollow.closed"), "info");
      break;
    case "clip":
      if (p.length_mm != null && p.width_mm != null) {
        push(translate("hand.label.wh", { w: fmt1(p.length_mm), h: fmt1(p.width_mm) }), "main");
      }
      if (p.thickness_mm != null) push(translate("hand.label.armThick", { mm: fmt1(p.thickness_mm) }), "info");
      break;
    case "hinge":
      if (p.gap_mm != null && p.span_mm != null) {
        push(translate("hand.label.hingeGap", { gap: fmt1(p.gap_mm), span: fmt1(p.span_mm) }), "main");
      }
      if (p.strip_mm != null) push(translate("hand.label.hingeStrip", { mm: fmt2(p.strip_mm) }), "info");
      break;
    case "piphinge":
      if (edit.knuckles != null && edit.diameter_mm != null) {
        push(translate("hand.label.pipKnuckles", { count: edit.knuckles, d: fmt1(edit.diameter_mm) }), "main");
      }
      if (edit.clearance_mm != null) push(translate("hand.label.clearance", { mm: fmt2(edit.clearance_mm) }), "info");
      break;
    case "sidebrace":
      if (edit.thickness_mm != null && edit.reach_mm != null) {
        push(translate("hand.label.finSize", { thick: fmt1(edit.thickness_mm), reach: fmt1(edit.reach_mm) }), "main");
      }
      if (edit.xy_gap_mm != null && edit.tines != null) {
        push(translate("hand.label.gapTabs", { gap: fmt2(edit.xy_gap_mm), count: edit.tines }), "info");
      }
      break;
    case "supportwalls":
      if (edit.wall_count != null && edit.spacing_mm != null) {
        push(translate("hand.label.supportWalls", { count: edit.wall_count, spacing: fmt1(edit.spacing_mm) }), "main");
      }
      if (edit.z_gap_mm != null && edit.gap_layers != null) {
        push(translate("hand.label.zGapLayers", { mm: fmt2(edit.z_gap_mm), count: edit.gap_layers }), "info");
      }
      break;
    case "bedanchor":
      if (edit.diameter_mm != null && edit.pad_height_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(edit.diameter_mm), h: fmt2(edit.pad_height_mm) }), "main");
      }
      if (edit.tab_height_mm != null && edit.count != null) {
        push(translate("hand.label.anchorTabs", { count: edit.count, mm: fmt2(edit.tab_height_mm) }), "info");
      }
      break;
    case "pillar":
      if (edit.diameter_mm != null && edit.height_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(edit.diameter_mm), h: fmt1(edit.height_mm) }), "main");
      }
      if (edit.tip_mm != null && edit.z_gap_mm != null) {
        push(translate("hand.label.pillarTipGap", { tip: fmt1(edit.tip_mm), gap: fmt2(edit.z_gap_mm) }), "info");
      }
      break;
    case "holeplug":
      if (edit.diameter_mm != null) {
        push(translate("hand.label.diam", { d: fmt1(edit.diameter_mm) }), "main");
      }
      if (edit.z_gap_mm != null && edit.pull_tab_mm != null) {
        push(translate("hand.label.plugGapTab", { gap: fmt2(edit.z_gap_mm), tab: fmt1(edit.pull_tab_mm) }), "info");
      }
      break;
    case "labelplate":
      if (edit.size_mm?.length === 2) {
        push(translate("hand.label.wh", { w: fmt1(edit.size_mm[0]), h: fmt1(edit.size_mm[1]) }), "main");
      }
      if (edit.swap_layer != null) {
        push(translate("hand.label.swapLayer", { layer: edit.swap_layer }), "info");
      } else if (p.depth_mm != null) {
        push(translate(p.style === "recessed" ? "hand.label.depth" : "hand.label.raise", { mm: fmt1(p.depth_mm) }), "info");
      }
      break;
    case "alignpeg": {
      const k = edit.kind ?? p.kind;
      if (k === "oval" && edit.bore_mm != null && edit.slot_length_mm != null) {
        push(translate("hand.label.slotSize", { w: fmt1(edit.bore_mm), h: fmt1(edit.slot_length_mm) }), "main");
      } else {
        const d = edit.bore_mm ?? edit.diameter_mm ?? p.diameter_mm;
        const len = edit.depth_mm ?? edit.length_mm ?? p.length_mm;
        if (d != null && len != null) push(translate("hand.label.diamDepth", { d: fmt1(d), h: fmt1(len) }), "main");
      }
      if (edit.gap_mm != null && edit.gap_mm > 0) push(translate("hand.label.clearance", { mm: fmt2(edit.gap_mm) }), "info");
      wallLeft();
      break;
    }
    case "dovetail":
      if (edit.width_mm != null && edit.length_mm != null) {
        push(translate("hand.label.wh", { w: fmt1(edit.width_mm), h: fmt1(edit.length_mm) }), "main");
      }
      if (edit.kind === "slot" && edit.clearance_mm != null) {
        push(translate("hand.label.clearance", { mm: fmt2(edit.clearance_mm) }), "info");
      } else if (edit.flank_deg != null) {
        push(translate("hand.label.slope", { deg: Math.round(edit.flank_deg) }), "info");
      }
      wallLeft();
      break;
    case "cable":
      if (edit.cable_mm != null && edit.length_mm != null) {
        push(translate("hand.label.diamDepth", { d: fmt1(edit.cable_mm), h: fmt1(edit.length_mm) }), "main");
      }
      if (edit.profile_kind === "snap" && edit.mouth_mm != null) {
        push(translate("hand.label.snapMouth", { mm: fmt1(edit.mouth_mm) }), "info");
      }
      wallLeft();
      break;
    case "thread":
      if (edit.diameter_mm != null && edit.pitch_mm != null) {
        push(translate("hand.label.threadSize", { d: fmt1(edit.diameter_mm), p: fmt2(edit.pitch_mm) }), "main");
      }
      if (edit.clearance_mm != null) {
        push(translate("hand.label.clearance", { mm: fmt2(edit.clearance_mm) }), "info");
      }
      wallLeft();
      break;
    case "knurl":
      if (edit.diameter_mm != null && edit.teeth != null) {
        push(translate("hand.label.knurlTeeth", { d: fmt1(edit.diameter_mm), count: edit.teeth }), "main");
      }
      if (edit.depth_mm != null) {
        push(translate("hand.label.depth", { mm: fmt2(edit.depth_mm) }), "info");
      }
      break;
    default:
      break;
  }
  if (!out.length && edit.title) push(edit.title, "main");
  const patCount = edit.pattern?.count ?? (p.pattern ? p.count : null);
  if (patCount > 1 && out.length) {
    out[0] = { ...out[0], text: translate("hand.label.patternCount", { count: patCount, text: out[0].text }) };
  }
  return out;
}
