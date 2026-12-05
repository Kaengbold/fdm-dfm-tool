// More options' filters (T-658), pure so they run under Node: the panel is in moreoptions.js.

export const NO_FILTERS = Object.freeze({ material: "", nozzle: "", minSafety: null, maxMinutes: null, maxGrams: null,
  design: "any", below: false, sort: "goal" });

export const SORTS = {
  goal: null, // the engine's order
  time: (a, b) => a.minutes - b.minutes,
  plastic: (a, b) => a.total_g - b.total_g,
  strength: (a, b) => (b.safety ?? 0) - (a.safety ?? 0),
  cost: (a, b) => (a.cost ?? Infinity) - (b.cost ?? Infinity),
};

export const hasDesign = (r) => Boolean(r.edits?.length || r.reinforcements?.length);

/** The rows that pass ``f`` (see NO_FILTERS), sorted. Rows below the target only when ``f.below``. */
export function filterMore(rows, f = NO_FILTERS) {
  const out = (rows ?? []).filter((r) => (f.below || r.meets_target !== false)
    && (!f.material || r.material === f.material)
    && (!f.nozzle || String(r.nozzle) === String(f.nozzle))
    && (f.minSafety == null || (r.safety ?? 0) >= f.minSafety)
    && (f.maxMinutes == null || r.minutes <= f.maxMinutes)
    && (f.maxGrams == null || r.total_g <= f.maxGrams)
    && (f.design === "any" || (f.design === "with") === hasDesign(r)));
  const by = SORTS[f.sort];
  return by ? [...out].sort(by) : out;
}

/** The values the filters can take on these rows: materials (id, name) and nozzles, in first-seen order. */
export function moreChoices(rows) {
  const materials = new Map(), nozzles = new Set();
  for (const r of rows ?? []) {
    if (!materials.has(r.material)) materials.set(r.material, r.material_name ?? r.material);
    nozzles.add(String(r.nozzle));
  }
  return { materials: [...materials].map(([id, name]) => ({ id, name })), nozzles: [...nozzles].sort((a, b) => Number(a) - Number(b)),
    design: (rows ?? []).some(hasDesign) };
}
