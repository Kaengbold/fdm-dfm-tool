// Quick print's "I don't know" for the material (T-775): three short questions and the filaments the user has, one
// suggestion back with the reason, and a second choice. Whether a material fits is decided by the same rules as
// everywhere (args.evaluateMaterials); this file only turns the answers into them and picks the easiest one to print.
// No DOM, so it runs under Node (core/tests/test_material_help.py).
import { evaluateMaterials } from "./args.js";

/** The questions, in order, with their answers. */
export const QUESTIONS = { place: ["inside", "outside"], heat: ["room", "warm", "hot"], bend: ["stiff", "rubber"] };
const HEAT_C = { room: 20, warm: 40, hot: 70 };
const SUN_C = 50; // a part in the sun gets this warm by itself (args.TEMP_TIERS.sun)

export const answered = (a) => Object.entries(QUESTIONS).every(([q, options]) => options.includes(a?.[q]));

/** Where it's used, as the store keeps it, so the checks after this count on the same answers. */
export function environmentOf(answers) {
  const outside = answers.place === "outside";
  const tempC = Math.max(HEAT_C[answers.heat], outside ? SUN_C : 0);
  const temp = tempC === 70 ? "custom" : outside ? "sun" : answers.heat === "warm" ? "warm" : "indoors";
  return { temp, tempC, touches: outside ? ["outdoors"] : [] };
}

const WARP = { low: 0, medium: 1, high: 2 };
/** How much trouble a material is to print here: 0 is PLA. Warping counts double without a closed printer. */
function fuss(m, printer) {
  const open = !printer || printer.enclosure === "none";
  return (WARP[m.warp_risk] ?? 1) * (open ? 2 : 1) + (m.hygroscopic === "high" ? 1 : 0) + (m.abrasive ? 1 : 0);
}
const isRubber = (id, m) => /^tpu/.test(m.based_on ?? id);
const family = (id, m) => (m.based_on ?? id).split("_")[0]; // PLA and PLA+ are one choice, not two

/**
 * The material to print it in. ``have``: ids of the filaments the user has (empty: they'll buy one).
 * Returns {best, second, mustBuy}: best and second as {id, name, reasons, warps}, second null when there is no other
 * kind that fits; mustBuy: none of the filaments they have fits. Null when nothing fits at all.
 * ``reasons`` are message keys' last parts: flex | sun | heat | easy.
 */
export function suggestMaterial(catalog, printerId, answers, have = []) {
  const mats = catalog?.materials ?? {};
  const printer = catalog?.printers?.[printerId] ?? null;
  const fits = evaluateMaterials(catalog, { printer: printerId }, environmentOf(answers)).suitable
    .filter((r) => isRubber(r.id, mats[r.id]) === (answers.bend === "rubber"));
  if (!fits.length) return null;
  const mine = fits.filter((r) => have.includes(r.id));
  const mustBuy = have.length > 0 && !mine.length;
  const order = (a, b) => fuss(mats[a.id], printer) - fuss(mats[b.id], printer) || (a.price ?? 1e9) - (b.price ?? 1e9);
  const ranked = [...mine.sort(order), ...fits.filter((r) => !mine.includes(r)).sort(order)];
  const reasons = [...(answers.bend === "rubber" ? ["flex"] : []), ...(answers.place === "outside" ? ["sun"] : []),
    ...(answers.heat !== "room" ? ["heat"] : [])];
  const out = (r) => r && { id: r.id, name: r.name, reasons: reasons.length ? reasons : ["easy"], warps: r.warpWarn };
  const best = ranked[0];
  return { best: out(best), second: out(ranked.find((r) => family(r.id, mats[r.id]) !== family(best.id, mats[best.id]))) ?? null, mustBuy };
}
