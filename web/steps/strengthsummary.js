// The one strength number the app stands by (T-762): the detailed check when it belongs to this part, option and loads,
// else the option's quick estimate. Simulation, Done, the report, the export and the below-target warning all ask here,
// so a weaker detailed result can't stay hidden behind the quick one. No DOM: unit-tested under Node.

const round1 = (x) => Math.round(x * 10) / 10;

/** {kind: "detailed" | "quick" | null, safety, range, target, below} for the store's chosen option. */
export function strengthSummary(store) {
  const o = store.get().option;
  const target = o?.target ?? null;
  const sim = store.isStale("simulate") ? null : store.result("simulate");
  const run = sim?.extra?.find((x) => x.name === "strength")?.value?.result;
  const sameLoads = Boolean(sim?.strengthDeps) && JSON.stringify(sim.strengthDeps) === JSON.stringify(store.deps("loads", "profile"));
  if (sameLoads && Number.isFinite(run?.safety_factor)) {
    const safety = run.safety_factor;
    return { kind: "detailed", safety, range: null, target, below: target != null && round1(safety) < target };
  }
  if (o?.safety == null) return { kind: null, safety: null, range: null, target, below: false };
  return { kind: "quick", safety: o.safety, range: o.safety_range ?? null, target, below: o.meets_target === false || o.warning === "below_target" };
}

/** How sure "enough" is: low (under the target), maybe (the range reaches under it) or ok. */
export function strengthTone({ safety, range, target, below }) {
  if (safety == null) return null;
  if (below || (target != null && round1(safety) < target)) return "low";
  return target != null && Array.isArray(range) && round1(range[0]) < target ? "maybe" : "ok";
}
