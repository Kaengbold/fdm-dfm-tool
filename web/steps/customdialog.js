// The Custom analysis dialog (T-659): every setting the optimizer otherwise fixes in the background, editable for this
// model: materials, the strength target, design changes, how big the search is (orientations, full recipe searches,
// reinforcement tests, materials with their own search), the strength grid, nozzles and layer heights, a time limit
// and the goal's weights. It opens filled with what a Complete run would use now (args.customDefaults from the
// engine's search_defaults), or with this model's saved Custom values; Back to the defaults refills it. Saving puts
// the values in the store (``custom``, saved in projects) and picks the Custom depth; they hold for every re-run.
import { h, uid } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { ToggleChip } from "../ui/chip.js";
import { openModal } from "../ui/overlay.js";
import { t } from "../i18n.js";
import { WEIGHT_KEYS, customDefaults, materialPicks, parseLayerHeights, printerNozzles } from "./args.js";

const section = (title, ...children) => h("section", { class: "custom-sec" }, h("h3", {}, title), ...children);

function form(v, limits, s, strengthOn) {
  const fields = {};
  const num = (key, label, { min, max, hint, int = true } = {}) => {
    const field = NumberField({ label, value: v[key] ?? "", min, max });
    fields[key] = { field, int };
    return hint ? h("div", {}, field, h("p", { class: "ui-hint" }, hint)) : field;
  };
  const lim = (key) => limits?.[key] ?? [];
  const picked = s.catalog?.materials ? materialPicks(s.catalog, s.profile ?? {}, s.environment ?? {}) : { rows: [] };
  const mats = new Set(v.materials ?? []);
  const misfit = h("p", { class: "ui-hint custom-misfit" });
  const showMisfit = () => {
    const bad = picked.rows.filter((r) => mats.has(r.id) && !r.fits).map((r) => r.name ?? r.id);
    misfit.textContent = bad.length ? t("custom.misfit", { materials: bad }) : "";
  };
  showMisfit();
  const matChips = h("div", { class: "custom-chips" }, picked.rows.map((r) => ToggleChip({ label: r.name ?? r.id, pressed: mats.has(r.id),
    onChange: (on) => { if (on) mats.add(r.id); else mats.delete(r.id); showMisfit(); } })));
  const noz = new Set((v.nozzles ?? []).map(String));
  const nozChips = h("div", { class: "custom-chips" }, printerNozzles(s.catalog, s.profile?.printer).map((n) => ToggleChip({ label: `${n} mm`, pressed: noz.has(n),
    onChange: (on) => { if (on) noz.add(n); else noz.delete(n); } })));
  let change = v.change ?? "slicer";
  let reinforce = Boolean(v.reinforce);
  const lhId = uid("lh");
  const lhInput = h("input", { id: lhId, type: "text", class: "ui-num__input num", value: (v.layer_heights ?? []).join(", "), autocomplete: "off" });

  const body = h("div", { class: "custom-form" },
    section(t("custom.sec.materials"), matChips, misfit),
    strengthOn ? section(t("custom.sec.strength"), num("target", t("custom.target"), { min: lim("target")[0], max: lim("target")[1], int: false, hint: t("custom.targetHint") })) : null,
    section(t("custom.sec.design"),
      SegmentedControl({ label: t("custom.change"), size: "small", value: change, options: ["slicer", "design", "both"].map((x) => ({ value: x, label: t(`analyse.change.${x}`) })),
        onChange: (x) => { change = x; } }),
      strengthOn ? ToggleChip({ label: t("custom.reinforce"), pressed: reinforce, onChange: (on) => { reinforce = on; } }) : null),
    section(t("custom.sec.search"),
      num("poses", t("custom.poses"), { min: lim("poses")[0], max: lim("poses")[1] }),
      strengthOn ? num("refine_poses", t("custom.refine"), { min: lim("refine_poses")[0], max: lim("refine_poses")[1] }) : null,
      strengthOn ? num("reinforce_poses", t("custom.reinforcePoses"), { min: lim("reinforce_poses")[0], max: lim("reinforce_poses")[1] }) : null,
      strengthOn ? num("own_materials", t("custom.ownMaterials"), { min: lim("own_materials")[0], max: lim("own_materials")[1] }) : null,
      strengthOn ? num("strength_voxels", t("custom.voxels"), { min: lim("strength_voxels")[0], max: lim("strength_voxels")[1], hint: t("custom.voxelsHint") }) : null),
    section(t("custom.sec.print"), h("div", { class: "ui-label" }, t("custom.nozzles")), nozChips,
      h("div", { class: "ui-num" }, h("label", { class: "ui-label", for: lhId }, t("custom.layers")), h("div", { class: "ui-num__row" }, lhInput),
        h("p", { class: "ui-hint" }, t("custom.layersHint")))),
    section(t("custom.sec.time"), num("budget_min", t("custom.budget"), { min: 1, max: 600, hint: t("custom.budgetHint") })),
    section(t("custom.sec.weights"), h("p", { class: "ui-hint" }, t("custom.weightsHint")),
      h("div", { class: "custom-weights" }, WEIGHT_KEYS.filter((k) => strengthOn || k !== "strength").map((k) => {
        const field = NumberField({ label: t(`weights.${k}`), value: v.weights?.[k] ?? "", min: 0, max: limits?.weight?.[1] ?? 10 });
        fields[`w:${k}`] = { field, int: false };
        return field;
      }))));

  /** The values in the form, or null while one is invalid (its field says why). */
  const read = () => {
    const out = { materials: [...mats], nozzles: [...noz], change, reinforce, weights: {} };
    for (const [key, { field, int }] of Object.entries(fields)) {
      if (field.classList.contains("is-error")) return null;
      const n = field.value;
      if (key.startsWith("w:")) { if (n != null) out.weights[key.slice(2)] = n; continue; }
      out[key] = n == null ? null : int ? Math.round(n) : n;
    }
    out.layer_heights = parseLayerHeights(lhInput.value);
    if (!out.materials.length) return null;
    return out;
  };
  return { body, read };
}

/**
 * Open the dialog. Resolves when it closes; on Use these settings the store has ``custom`` and depth "custom".
 * ``services.engine.call("search_defaults")`` gives the defaults it starts from.
 */
export async function openCustomDialog(store, services) {
  const s = store.get();
  const strengthOn = s.goal !== "quality" && !s.noLoads;
  let engine = {};
  try {
    engine = await services.engine.call("search_defaults", { goal: s.goal === "quality" ? "balanced" : s.goal, depth: "complete",
      profile: { printer: s.profile?.printer, nozzle: s.profile?.nozzle || undefined }, change: s.change });
  } catch { /* no engine yet: the dialog still opens with what the page knows */ }
  const defaults = customDefaults(engine, s);
  let current = s.custom ? { ...defaults, ...s.custom, weights: { ...defaults.weights, ...(s.custom.weights ?? {}) } } : defaults;
  const holder = h("div", {});
  const error = h("p", { class: "drop-error", role: "alert", hidden: true }, t("custom.invalid"));
  let f = null;
  const fill = (v) => { f = form(v, engine.limits, s, strengthOn); holder.replaceChildren(f.body); };
  fill(current);
  const body = h("div", { class: "custom-dialog", dataset: { role: "custom-dialog" } },
    h("p", { class: "ui-hint" }, t(s.custom ? "custom.introSaved" : "custom.intro")),
    h("div", { class: "row" }, Button({ label: t("custom.reset"), size: "small", variant: "ghost", onClick: () => { current = defaults; fill(defaults); } })),
    holder, error);
  return new Promise((resolve) => {
    openModal({ title: t("custom.title"), body, onClose: () => resolve(store.get().custom), actions: [
      { label: t("ui.cancel"), variant: "ghost" },
      { label: t("custom.use"), variant: "primary", onClick: () => {
        const v = f.read();
        error.hidden = Boolean(v);
        if (!v) return false;
        store.set({ custom: v, depth: "custom" }, { undoable: false });
        return true;
      } }] });
  });
}
