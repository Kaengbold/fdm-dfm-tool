// Quick print's rules without a page (T-773): what stops it, which automatic fixes it names, the one line why, and the
// setup remembered between visits. No DOM, so it runs under Node (core/tests/test_quick_step.py).

const SETUP_KEY = "fdm-last-setup";
const NOT_STOPPING = new Set(["support_marks"]); // looks only
const NO_FILE = new Set(["exceeds_build_volume", "small_bed_contact"]); // a file for these can't be printed at all

/** The findings Quick print can't settle by itself: ``list`` their short titles (each once), ``noFile`` when a file
 * would make no sense (too big for the printer, nothing touches the bed). */
export function stoppers(findings) {
  const hard = (findings ?? []).filter((f) => (f.severity === "problem" && !NOT_STOPPING.has(f.rule)) || f.rule === "print_may_fail");
  return { list: [...new Set(hard.map((f) => f.short_title ?? f.title ?? f.rule))], noFile: hard.some((f) => f.severity === "problem" && NO_FILE.has(f.rule)) };
}

const FIXES = [
  ["quick.fix.supports", (v) => v.enable_support === "1"],
  ["quick.fix.brim", (v) => v.brim_type != null && v.brim_type !== "no_brim"],
  ["quick.fix.bridges", (v) => v.bridge_speed != null],
  ["quick.fix.cooling", (v) => v.slow_down_for_layer_cooling === "1"],
  ["quick.fix.holes", (v) => v.xy_hole_compensation != null],
];

/** The safe slicer fixes that went in by themselves, as message keys. ``rows``: done.js settingRows. */
export function safeFixes(rows) {
  const v = Object.fromEntries(rows.map((r) => [r.key, String(r.value)]));
  return FIXES.filter(([, on]) => on(v)).map(([key]) => key);
}

/** The one line why, as a message key. Never a claim that it holds: no load was checked. */
export function whyLine(goal, strength) {
  if (!strength) return goal === "strong" ? "quick.why.noStrength" : `quick.why.${goal}`;
  if (strength.kept == null) return "quick.why.unknown";
  return strength.kept >= 0.8 ? "quick.why.strong" : "quick.why.compromise";
}

/** What this plan brings over printing the file as it came with a slicer's usual settings: at most two messages, the
 * strongest first, and only differences big enough to notice (``came``: the engine's as_it_came row). */
export function whyBetter(option, came, strength) {
  if (!came) return [];
  const out = [];
  const x = strength?.gain;
  if (x >= 1.3) out.push({ key: x >= 10 ? "quick.better.strongMuch" : "quick.better.strong", params: { x: Math.round(x * 10) / 10 } });
  const support = (came.support_g ?? 0) - (option.support_g ?? 0);
  if (support >= 1) out.push({ key: "quick.better.support", params: { g: Math.round(support) } });
  const min = came.minutes - option.minutes;
  if (min >= 2 && min >= 0.05 * came.minutes) out.push({ key: "quick.better.time", params: { count: Math.round(min) } });
  const g = came.total_g - option.total_g;
  if (g >= 1 && g >= 0.05 * came.total_g && support < 1) out.push({ key: "quick.better.plastic", params: { g: Math.round(g) } });
  if (!out.length && liesKey(option.up) === "quick.lies.loaded") out.push({ key: "quick.better.same", params: {} });
  return out.slice(0, 2);
}

const EDIT_TEXT = { short_bridge: "quick.change.teardrop", sharp_bed_corners: "quick.change.corners", elephant_foot: "quick.change.foot" };
/** Design changes as the rows the user sees: one per kind of small change (eight rounded corners are one row), one per
 * title for the offered ones. [{key, title | text (message key), line, ids}] */
export function changeRows(edits) {
  const rows = new Map();
  for (const e of edits ?? []) {
    const text = EDIT_TEXT[e.rule] ?? null;
    const key = text ? e.rule : e.title;
    const row = rows.get(key) ?? { key, text, title: e.title, line: e.description, ids: [] };
    row.ids.push(e.id);
    rows.set(key, row);
  }
  return [...rows.values()];
}

/** How the part lies, in words anyone can picture, for the build direction ``up`` (part coordinates): a message key. */
export function liesKey(up) {
  const z = up[2] / Math.hypot(...up);
  if (z > 0.98) return "quick.lies.loaded";
  if (z < -0.98) return "quick.lies.flipped";
  return Math.max(Math.abs(up[0]), Math.abs(up[1])) / Math.hypot(...up) > 0.98 ? "quick.lies.side" : "quick.lies.tilted";
}

const TIMES = [/;\s*total estimated time:\s*([^;\n]+)/, /;\s*model printing time:\s*([^;\n]+)/, /;\s*estimated printing time \(normal mode\)\s*=\s*([^\n]+)/];

/** The slicer's own print time in minutes out of its G-code comments (they're near the start or the end), or null. */
export function gcodeMinutes(gcode) {
  const cut = (a, b) => (typeof gcode === "string" ? gcode.slice(a, b) : new TextDecoder().decode(gcode.slice(a, b)));
  const text = gcode ? `${cut(0, 20_000)}\n${cut(-60_000)}` : "";
  for (const re of TIMES) {
    const m = re.exec(text);
    if (!m) continue;
    const part = (unit) => Number(new RegExp(`(\\d+)\\s*${unit}\\b`).exec(m[1])?.[1] ?? 0);
    const total = part("d") * 1440 + part("h") * 60 + part("m") + part("s") / 60;
    if (total > 0) return total;
  }
  return null;
}

/** The printer, filament and nozzle used last time in this browser, as far as ``catalog`` still has them. */
export function lastSetup(catalog, storage = globalThis.localStorage) {
  try {
    const last = JSON.parse(storage?.getItem(SETUP_KEY) ?? "{}") ?? {};
    return {
      printer: last.printer in (catalog?.printers ?? {}) ? last.printer : null,
      material: last.material in (catalog?.materials ?? {}) ? last.material : null,
      nozzle: last.nozzle ? String(last.nozzle) : null,
    };
  } catch {
    return { printer: null, material: null, nozzle: null };
  }
}

export function rememberSetup(setup, storage = globalThis.localStorage) {
  try { storage?.setItem(SETUP_KEY, JSON.stringify(setup)); } catch { /* storage blocked: this visit only */ }
}
