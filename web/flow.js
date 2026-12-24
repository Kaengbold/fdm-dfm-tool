// The flow of the new UI as one declarative list (T-530, plan §1.3, §2): each step names its layout, the inputs its
// result depends on (for stale marking, §1.7) and when it's skipped. Labels are message keys (step.<id>.label /
// .purpose in web/messages/en.js). No DOM: pure logic, unit-tested under Node.
// Three modes: Optimize ("Detailed check", the steps below), Tools (T-661: Part, then the Tools step: design changes
// placed by hand, no slicer settings) and Quick print (T-773: Part, then one step with a goal and a file). A step's ``modes`` says where it appears; without it, Optimize only.

export const STEPS = [
  { id: "part", layout: "part", modes: ["optimize", "tools", "quick"] },
  { id: "setup", layout: "work", uses: ["model"] },
  { id: "env", layout: "work", uses: ["model", "profile"] },
  { id: "holds", layout: "work", uses: ["model"], skipWhen: (s) => s.goal === "quality" || s.noLoads },
  { id: "loads", layout: "work", uses: ["model", "loads"], skipWhen: (s) => s.goal === "quality" || s.noLoads },
  { id: "details", layout: "work", uses: ["loads"], skipWhen: (s) => s.goal === "quality" || s.noLoads },
  { id: "analyse", layout: "work", uses: ["model", "profile", "goal", "environment", "loads", "depth"], result: "optimize" },
  { id: "options", layout: "options", uses: ["model", "profile", "goal", "environment", "loads", "depth"], result: "optimize" },
  { id: "sim", layout: "work", uses: ["model", "option"], result: "simulate" },
  { id: "problems", layout: "work", uses: ["model", "option"], result: "check" },
  { id: "done", layout: "work", uses: ["model", "option"] },
  // The Tools mode's own step (T-661): the part's problems as it lies, the tools, and download. Before the extras, so
  // Back from Tolerances returns here.
  { id: "workshop", layout: "work", uses: ["model", "profile"], modes: ["tools"] },
  // Quick print's own step (T-773): goal, one question, file.
  { id: "quick", layout: "work", uses: ["model", "profile", "goal", "quick"], modes: ["quick"], result: "quick" },
  // Several parts on one plate (T-777): only entered with several files. Its own Back leads to Part.
  { id: "plate", layout: "work", uses: ["profile", "goal"], modes: ["quick"], skipWhen: (s) => s.step !== "plate" },
  // Extras opened from Done (§15.1): in the rail only while open; Back returns to Done.
  { id: "tolerances", layout: "work", uses: ["model", "option"], skipWhen: (s) => s.step !== "tolerances", modes: ["optimize", "tools"] },
  { id: "tools", layout: "work", uses: ["model", "option"], skipWhen: (s) => s.step !== "tools" },
  { id: "lighter", layout: "work", uses: ["model", "option", "loads"], skipWhen: (s) => s.step !== "lighter" },
  { id: "tuned", layout: "work", uses: ["model", "option"], skipWhen: (s) => s.step !== "tuned" },
];
const byId = Object.fromEntries(STEPS.map((s) => [s.id, s]));

export const step = (id) => {
  if (!byId[id]) throw new Error(`Unknown step: ${id}`);
  return byId[id];
};

/** Is step ``s`` part of the state's mode (Optimize unless another is on)? */
export const inMode = (s, state) => (s.modes ?? ["optimize"]).includes(["tools", "quick"].includes(state?.mode) ? state.mode : "optimize");

/** The steps this state goes through (skipped ones and the other mode's left out). */
export const visibleSteps = (state) => STEPS.filter((s) => inMode(s, state) && !s.skipWhen?.(state));

export function nextStep(id, state) {
  const list = visibleSteps(state);
  const i = list.findIndex((s) => s.id === id);
  if (i < 0) return list.find((s) => STEPS.indexOf(s) > STEPS.indexOf(step(id)))?.id ?? null;
  return list[i + 1]?.id ?? null;
}

export function prevStep(id, state) {
  const list = visibleSteps(state);
  const i = list.findIndex((s) => s.id === id);
  if (i < 0) return [...list].reverse().find((s) => STEPS.indexOf(s) < STEPS.indexOf(step(id)))?.id ?? null;
  return list[i - 1]?.id ?? null;
}

/** May the user leave ``id`` forwards? (Next is disabled with a short reason otherwise.) */
export function canLeave(id, state) {
  switch (id) {
    case "part": return state.part ? null : "step.part.needPart";
    case "setup": return state.profile.printer ? null : "step.setup.needPrinter";
    case "holds": return state.holds.length ? null : "step.holds.needHold";
    case "loads": return state.loads.length ? null : "step.loads.needLoad";
    case "analyse": return state.optimized ? null : "step.analyse.needRun";
    case "options": return state.option ? null : "step.options.needOption";
    default: return null;
  }
}

/**
 * Rail entries for StepRail (web/ui/steprail.js): done (any visited step other than current, so users can jump freely
 * between completed sections without pressing Next repeatedly, T-610), current, upcoming, skipped; a done step whose
 * result is stale gets ``stale`` ("Needs a re-run"). ``isStale(resultName)`` from the store.
 */
export function railSteps(state, current, isStale = () => false, label = (id) => id) {
  const mine = STEPS.filter((s) => inMode(s, state));
  const cur = mine.indexOf(step(current));
  return mine.map((s, i) => {
    const skipped = Boolean(s.skipWhen?.(state));
    const status = skipped ? "skipped" : i === cur ? "current" : state.visited.includes(s.id) ? "done" : "upcoming";
    return { id: s.id, label: label(s.id), state: status, stale: status === "done" && Boolean(s.result) && isStale(s.result) };
  });
}
