// Pure helpers for Setup and Environment (T-532, plan §5, §6, §10.3): maps the UI store into api.optimize()
// arguments and evaluates material suitability with the same rules as core/fdmcore/optimizer.py allowed_materials.
// No DOM imports so this module can be unit-tested directly under Node (core/tests/test_steps_setup_env.py).

export const TEMP_TIERS = {
  indoors: 20,
  warm: 40,
  sun: 50,
  car: 70,
  freezing: -10,
  custom: null,
};

export const TOUCH_IDS = ["water", "food", "outdoors", "abrasion", "oil_fuel", "solvent", "skin"];

/** Temperature tiers that mean standing in the sun: the UV rating counts too (T-654, optimizer.py env "sun"). */
export const SUN_TIERS = ["sun", "car"];

export const SLICERS = ["orca", "bambu", "prusa", "cura"];
export const SLICER_KEY = "fdm-target-slicer";

/** The remembered export target also decides whether the slicer can print mouse ears. */
export function targetSlicer() {
  try {
    const saved = localStorage.getItem(SLICER_KEY);
    return SLICERS.includes(saved) ? saved : "orca";
  } catch {
    return "orca";
  }
}

const HEAT_MARGIN_C = 10; // matches optimizer.py: heat_limit_c < temp + 10

/** Available nozzle sizes (sorted strings) for a printer, falling back to the catalog's nozzle list. */
export function printerNozzles(catalog, printerId) {
  const printer = catalog?.printers?.[printerId];
  const raw = Array.isArray(printer?.nozzles) && printer.nozzles.length
    ? printer.nozzles
    : Object.keys(catalog?.nozzles ?? {});
  return [...new Set(raw.map(String))].sort((a, b) => Number(a) - Number(b));
}

/** Default nozzles ticked when a printer is chosen (T-609): 0.4 and 0.6 mm when available, else all printer nozzles. */
export const DEFAULT_NOZZLES = ["0.4", "0.6"];

export function defaultNozzles(catalog, printerId) {
  const avail = printerNozzles(catalog, printerId);
  if (!avail.length) return [];
  const preferred = avail.filter((n) => DEFAULT_NOZZLES.includes(n));
  return preferred.length ? preferred : avail;
}

/** Ticked nozzle sizes for the current profile (0.4 and 0.6 mm by default when profile.nozzles is empty). */
export function activeNozzles(catalog, profile) {
  const avail = printerNozzles(catalog, profile?.printer);
  if (!avail.length) return [];
  const chosen = Array.isArray(profile?.nozzles) ? profile.nozzles.map(String) : [];
  if (!chosen.length) return defaultNozzles(catalog, profile?.printer);
  const kept = avail.filter((n) => chosen.includes(n));
  return kept.length ? kept : defaultNozzles(catalog, profile?.printer);
}

/** Materials ordered with owned spools first (when catalog.owned exists), preserving catalog order otherwise. */
export function orderedMaterials(catalog) {
  const mats = catalog?.materials ?? {};
  const owned = Array.isArray(catalog?.owned) ? catalog.owned.filter((id) => id in mats) : [];
  const ownedSet = new Set(owned);
  const rest = Object.keys(mats).filter((id) => !ownedSet.has(id));
  return [...owned, ...rest].map((id) => ({ id, ...mats[id], owned: ownedSet.has(id) }));
}

/**
 * Evaluate which catalog materials fit the printer and environment (matches optimizer.py allowed_materials).
 * Returns { suitable, skipped, lockedConflict, hasVerified, hasFood }.
 */
export function evaluateMaterials(catalog, profile, environment) {
  const mats = catalog?.materials ?? {};
  const printer = catalog?.printers?.[profile?.printer] ?? null;
  const tempC = environment?.tempC;
  const touches = (environment?.touches ?? []).filter((x) => TOUCH_IDS.includes(x));
  const ownedSet = new Set(Array.isArray(catalog?.owned) ? catalog.owned : []);
  const hasFood = touches.includes("food");
  const checks = SUN_TIERS.includes(environment?.temp) && !touches.includes("outdoors") ? [...touches, "sun"] : touches;

  function check(id, m) {
    const reasons = [];
    const unverified = [];
    if (tempC != null && m.heat_limit_c != null && Number(m.heat_limit_c) < Number(tempC) + HEAT_MARGIN_C) {
      reasons.push({ kind: "heat", limit: Math.round(Number(m.heat_limit_c)) });
    }
    if ((m.abrasive || (m.fibre && m.fibre !== "none")) && printer && !printer.hardened_nozzle) {
      reasons.push({ kind: "hardened" });
    }
    for (const touch of checks) {
      if (touch === "food") continue;
      const rating = touch === "outdoors" || touch === "sun" ? m.uv_resistance : m[touch];
      if (rating === "poor") reasons.push({ kind: "poor", touch });
      else if (rating == null) unverified.push(touch);
    }
    const warpWarn = Boolean(m.warp_risk === "high" && printer && printer.enclosure === "none");
    const price = m.price_per_kg != null && Number.isFinite(Number(m.price_per_kg)) ? Number(m.price_per_kg) : null;
    return { id, name: m.name ?? id, owned: ownedSet.has(id), reasons, unverified, verified: unverified.length === 0, warpWarn, price };
  }

  const suitable = [];
  const skipped = [];
  for (const [id, m] of Object.entries(mats)) {
    const res = check(id, m);
    if (res.reasons.length === 0) suitable.push(res);
    else skipped.push(res);
  }
  // Verified materials first, then owned spools, preserving catalog order within each group.
  suitable.sort((a, b) => Number(b.verified) - Number(a.verified) || Number(b.owned) - Number(a.owned));

  let lockedConflict = null;
  const lockedId = profile?.material || "";
  if (lockedId && lockedId in mats) {
    const res = check(lockedId, mats[lockedId]);
    if (res.reasons.length > 0) lockedConflict = { id: res.id, name: res.name, reasons: res.reasons };
  }

  return {
    suitable,
    skipped,
    lockedConflict,
    hasVerified: suitable.some((m) => m.verified),
    hasFood,
  };
}

/**
 * Every material with whether it is considered (T-654): ticked when it fits, unless the user unticked it; a material
 * that doesn't fit only when the user ticked it anyway (``environment.picks``: id -> true / false, the user's changes to
 * the suggestion). Returns { rows: [{...evaluateMaterials row, fits, ticked}] in catalog order, ``materials``: the ticked ids (null while nothing was changed: all that fit), ``keep``: ticked
 * ones that don't fit (the optimizer keeps them, with their problems as cons) }.
 */
export function materialPicks(catalog, profile, environment) {
  const res = evaluateMaterials(catalog, profile, environment);
  const picks = environment?.picks && typeof environment.picks === "object" ? environment.picks : {};
  const fit = new Map(res.suitable.map((m) => [m.id, m]));
  const bad = new Map(res.skipped.map((m) => [m.id, m]));
  const rows = Object.keys(catalog?.materials ?? {}).map((id) => {
    const m = fit.get(id) ?? bad.get(id);
    const fits = fit.has(id);
    return { ...m, fits, ticked: picks[id] ?? fits };
  });
  const changed = Object.keys(picks).some((id) => id in (catalog?.materials ?? {}));
  const ticked = rows.filter((r) => r.ticked).map((r) => r.id);
  return { rows, materials: changed ? ticked : null, keep: rows.filter((r) => r.ticked && !r.fits).map((r) => r.id), eval: res };
}

/**
 * Map the UI store state into keyword arguments for core/fdmcore/api.py optimize().
 * Locked material / nozzle go into constraints; ticked nozzles go into nozzles; environment carries temp_c & touches.
 */
const G = 9.81;
const where = (x) => (Array.isArray(x.points) && x.points.length ? { points: x.points, radius: x.radius } // painted with the brush (T-573)
  : x.edge != null ? { edge: x.edge, edge_kind: x.edgeKind ?? "feature" } : { region: x.region });

/** A hold as the strength engine takes it (core/fdmcore/strength.py: kind fixed, hold clamped | resting | screw). */
export function holdToEngine(hold) {
  if (hold.kind === "fixed" && !("type" in hold)) return hold; // already in the engine's format (old projects)
  return { ...where(hold), kind: "fixed", hold: hold.type ?? "clamped" };
}

/** A load (stored in N) as the engine takes it: kg along a direction vector, with its load case. */
export function loadToEngine(load) {
  if (load.kind === "force" && load.kg != null && load.newtons == null) return load; // old projects
  return { ...where(load), kind: "force", kg: load.newtons / G, direction: load.direction, ...(load.case > 1 ? { case: load.case } : {}) };
}

/** The faces that should stay free of support marks (Quality, §14): the ones the user marked as show faces, else our
 * guess (``"visible"``: the outer faces, api.visible_faces). Other goals: none. */
export function facesArg(state) {
  if (state?.goal !== "quality") return null;
  return { clean: state.showFaces?.length ? [...state.showFaces] : "visible" };
}

/** Only the show faces the user marked (for the checks and the export: support marks there are a problem, and the
 * slicer keeps the seam off them). Our guess only steers the optimizer. */
export function markedFaces(state) {
  return state?.goal === "quality" && state.showFaces?.length ? { clean: [...state.showFaces] } : null;
}

const sameUp = (a, b) => Boolean(a && b) && a.every((v, i) => Math.abs(v - b[i]) < 1e-6);

/** More tools' boxes (stronger zones, hidden gaps, support, blockers) made for the chosen option's orientation. */
export function boxesFor(state) {
  return (state?.boxes ?? []).filter((b) => sameUp(b.up, state?.option?.up)).map((b) => b.box);
}

/** How the chosen option is printed, as warping, check and strength take it (walls, infill, top, bottom and zones:
 * Make it lighter's and More tools' boxes), so the strength check finds the warping run for this print (T-640). */
export function printShells(state) {
  const o = state?.option;
  if (!o) return {};
  const zones = [...(o.zones ?? []), ...boxesFor(state)];
  return { walls: o.walls, infill: o.infill, top: o.top, bottom: o.bottom, ...(zones.length ? { zones } : {}) };
}

// A Custom analysis (T-659): the numbers the engine takes as ``custom`` (optimizer.search_plan, api.optimize); the
// dialog's other values (materials, design changes, nozzles, weights, time limit) go into the usual arguments.
export const CUSTOM_ENGINE_KEYS = ["poses", "refine_poses", "reinforce_poses", "own_materials", "target", "layer_heights", "reinforce", "strength_voxels"];
export const WEIGHT_KEYS = ["time", "plastic", "support", "orientation", "strength", "warp", "price"];

const pickKeys = (o, keys) => Object.fromEntries(keys.filter((k) => o?.[k] != null).map((k) => [k, o[k]]));

/** The Custom run in use: the state's values when the depth is "custom", else null. */
export const customOf = (state) => (state?.depth === "custom" && state?.custom && typeof state.custom === "object" ? state.custom : null);

/** The weights a run uses: a Custom run's, else the Settings defaults for the goal (T-660), else none (built-in). */
export function weightsFor(state) {
  const c = customOf(state);
  const w = c?.weights ?? state?.weights?.[state?.goal || "balanced"];
  return w && typeof w === "object" && Object.keys(w).length ? pickKeys(w, WEIGHT_KEYS) : null;
}

/** The time limit for a Custom run in seconds (null: none); undefined when the run isn't Custom. */
export function customBudget(state) {
  const c = customOf(state);
  if (!c) return undefined;
  return Number.isFinite(c.budget_min) && c.budget_min > 0 ? Math.round(c.budget_min * 60) : null;
}

/**
 * The Custom dialog's starting values (T-659): what a Complete run would use now, not factory values: the engine's
 * ``search_defaults`` (poses, target, layer heights, grid, the goal's weights) with this page's materials (the
 * Environment picks), design changes, nozzles and the Settings weights.
 */
export function customDefaults(engine, state) {
  const args = optimizeArgs({ ...state, depth: "complete" });
  const picked = state?.catalog?.materials ? materialPicks(state.catalog, state.profile ?? {}, state.environment ?? {}) : null;
  const materials = args.materials ?? picked?.rows.filter((r) => r.ticked).map((r) => r.id) ?? [];
  return {
    ...pickKeys(engine, CUSTOM_ENGINE_KEYS),
    materials: [...materials],
    change: args.change,
    nozzles: [...(args.nozzles ?? [])],
    budget_min: null,
    weights: { ...pickKeys(engine?.weights, WEIGHT_KEYS), ...pickKeys(state?.weights?.[state?.goal || "balanced"], WEIGHT_KEYS) },
  };
}

/** "0.16, 0.2 0.28" → [0.16, 0.2, 0.28] (numbers 0.04–1 mm, sorted, no repeats); null when nothing usable. */
export function parseLayerHeights(text) {
  const out = [...new Set(String(text ?? "").split(/[\s,;]+/).map(Number).filter((x) => Number.isFinite(x) && x >= 0.04 && x <= 1)
    .map((x) => Math.round(x * 100) / 100))].sort((a, b) => a - b);
  return out.length ? out : null;
}

export function optimizeArgs(state) {
  const goal = state?.goal || "balanced";
  const custom = customOf(state);
  const depth = custom ? "complete" : state?.depth === "custom" ? "complete" : state?.depth || "extended";
  const change = custom?.change || state?.change || "slicer";
  const prof = state?.profile ?? {};
  const env = state?.environment ?? {};
  const tempC = env.tempC != null && Number.isFinite(Number(env.tempC))
    ? Number(env.tempC)
    : (TEMP_TIERS[env.temp] ?? 20);
  const touches = [...new Set((env.touches ?? []).filter((x) => TOUCH_IDS.includes(x)))];

  const details = state?.details;
  const skipStrength = goal === "quality" || Boolean(state?.noLoads);
  const profile = {
    use_temp_c: tempC,
    constant_load: details?.duration === "always" || details?.duration === "constant",
  };
  if (!skipStrength) {
    if (details?.vibration === "vibration" || details?.duration === "often") profile.repeated_load = true;
    // Shaking runs into the millions of times (the tiring curve's 2 million); "often" keeps the engine's 10,000 (T-725).
    if (details?.vibration === "vibration") profile.uses = 2_000_000;
    else if (profile.constant_load || details?.duration === "short") profile.repeated_load = false;
  }
  if (prof.printer) profile.printer = prof.printer;
  if (prof.nozzle) profile.nozzle = String(prof.nozzle);
  if (goal === "quality") profile.looks = true; // settings for parts people look at (recommend.py, T-572)

  const constraints = { ...(state?.constraints ?? {}) };
  if (prof.material) constraints.material = prof.material;
  if (prof.nozzle) constraints.nozzle = String(prof.nozzle);

  let nozzles = null;
  if (Array.isArray(prof.nozzles) && prof.nozzles.length) {
    nozzles = [...new Set(prof.nozzles.map(String))].sort((a, b) => Number(a) - Number(b));
  } else if (state?.catalog) {
    const def = defaultNozzles(state.catalog, prof.printer);
    if (def.length) nozzles = def;
  }

  const owned = Array.isArray(state?.catalog?.owned) ? [...state.catalog.owned] : [];
  const sun = SUN_TIERS.includes(env.temp) && !touches.includes("outdoors"); // "Sun and rain" already counts UV
  const picked = state?.catalog?.materials ? materialPicks(state.catalog, prof, env) : null;
  let materials = picked?.materials ?? null;
  let keep = picked?.keep ?? [];
  if (custom && Array.isArray(custom.materials) && custom.materials.length) {
    materials = [...custom.materials];
    keep = picked ? custom.materials.filter((id) => picked.rows.some((r) => r.id === id && !r.fits)) : [];
  }
  if (custom && Array.isArray(custom.nozzles) && custom.nozzles.length) nozzles = [...new Set(custom.nozzles.map(String))].sort((a, b) => Number(a) - Number(b));
  const weights = weightsFor(state);
  const rawLoads = [...(state?.holds ?? []).map(holdToEngine), ...(state?.loads ?? []).map(loadToEngine)];
  const loads = skipStrength || !rawLoads.length ? null : rawLoads;

  return {
    goal,
    loads,
    depth,
    profile,
    owned,
    materials,
    nozzles,
    environment: { temp_c: tempC, touches, ...(sun ? { sun: true } : {}), ...(keep.length ? { keep } : {}) },
    constraints,
    change,
    faces: facesArg(state),
    ...(weights ? { weights } : {}),
    ...(custom ? { custom: pickKeys(custom, CUSTOM_ENGINE_KEYS) } : {}),
  };
}

// ---------- the Tools mode (T-661) ----------

/** The Tools mode checks the part as it lies in the file (the user's own print orientation). */
export const TOOLS_UP = [0, 0, 1];

/** The printer the Tools mode checks for: the one picked before, else a common one the catalog has. */
export function toolsPrinter(state) {
  const printers = state?.catalog?.printers ?? {};
  const mine = state?.profile?.printer;
  if (mine && (mine in printers || !Object.keys(printers).length)) return mine;
  if ("bambu_p1s" in printers || !Object.keys(printers).length) return "bambu_p1s";
  return Object.keys(printers)[0];
}

/** The engine profile in the Tools mode: the picked printer and material (PLA when it's "Decide later"). */
export function toolsProfile(state) {
  const prof = state?.profile ?? {};
  const out = { printer: toolsPrinter(state), material: prof.material || "pla" };
  if (prof.nozzle) out.nozzle = String(prof.nozzle);
  return out;
}

/** Applied designed-support metadata carried on ``state.design`` entries (T-687), in part coordinates. */
export function designedSupportsOf(design) {
  return (design ?? []).flatMap((d) => (d?.supports?.length ? d.supports : d?.role === "designed_support" && d.support ? [d.support] : []));
}
