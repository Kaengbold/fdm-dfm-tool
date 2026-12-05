// More options (T-658): Options shows the best 3 for the goal; this panel at the side lists every candidate the search
// checked (the engine's ``result.more``: one row per recipe, those that reach the target first in the goal's order),
// with filters to fix things (material, nozzle, a minimum strength factor, most time, most plastic, with / without
// design changes, also the ones below the target) and a sort. Using a row works like a card's Use this option.
// The filters are in morefilter.js (pure, Node-tested); MorePanel builds the panel.
import { h } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { SegmentedControl } from "../ui/choice.js";
import { NumberField } from "../ui/numberfield.js";
import { Select } from "../ui/select.js";
import { ToggleChip } from "../ui/chip.js";
import { t } from "../i18n.js";
import { formatLayerHeight, formatSafety } from "./format.js";
import { NO_FILTERS, SORTS, filterMore, hasDesign, moreChoices } from "./morefilter.js";

export { NO_FILTERS };

const minutesText = (m) => {
  const total = Math.round(m);
  return total >= 60 ? t("more.hours", { h: Math.floor(total / 60), m: String(total % 60).padStart(2, "0") }) : t("more.minutes", { m: total });
};

function rowCard(r, { onUse, onHover }) {
  const tags = [
    r.recommended ? t("more.recommended") : r.shown ? t("more.shown") : null,
    hasDesign(r) ? r.reinforcements?.map((x) => x.label).join(" · ") || t("more.design") : null,
  ].filter(Boolean);
  const safety = r.safety == null ? t("more.noStrength") : t(r.checked ? "more.safety" : "more.safetyEstimate", { sf: formatSafety(r.safety) });
  const card = h("li", { class: ["more-row", r.meets_target === false && "is-low"] },
    h("div", { class: "more-row__head" },
      h("b", {}, t("more.recipe", { material: r.material_name ?? r.material, nozzle: r.nozzle, layer: formatLayerHeight(r.layer_height),
        walls: r.walls, infill: Math.round(r.infill * 100) })),
      tags.map((x) => h("span", { class: "ui-badge" }, x))),
    h("div", { class: "more-row__nums num" },
      h("span", { class: r.meets_target === false ? "is-warn" : null }, safety),
      h("span", {}, minutesText(r.minutes)),
      h("span", {}, t("more.grams", { g: Math.round(r.total_g) })),
      r.cost != null ? h("span", {}, t("more.cost", { cost: r.cost.toFixed(2) })) : null),
    h("div", { class: "more-row__foot" },
      h("span", { class: "ui-hint" }, r.orientation),
      Button({ label: t("more.use"), size: "small", variant: r.meets_target === false ? "ghost" : "secondary", onClick: () => onUse(r) })));
  card.addEventListener("mouseenter", () => onHover?.(r));
  card.addEventListener("focusin", () => onHover?.(r));
  return card;
}

/**
 * The side panel. ``rows``: result.more; ``filters`` / ``onFilters(next)``: the panel's filter state (kept by the
 * caller across re-renders); ``onUse(row)``, ``onHover(row | null)`` (orient the stage), ``onClose``.
 */
export function MorePanel({ rows, filters, onFilters, onUse, onHover, onClose }) {
  const f = { ...NO_FILTERS, ...filters };
  // NumberField reports its value once when it is built: only a real change re-renders (else it loops).
  const set = (patch) => onFilters({ ...f, ...patch });
  const choices = moreChoices(rows);
  const list = filterMore(rows, f);
  const any = { value: "", label: t("more.any") };
  const filtersBox = h("div", { class: "more-filters" },
    h("div", { class: "more-filters__nums" },
      h("div", {}, h("div", { class: "ui-label" }, t("more.material")),
        Select({ label: t("more.material"), searchable: false, value: f.material, options: [any, ...choices.materials.map((m) => ({ value: m.id, label: m.name }))],
          onChange: (v) => set({ material: v ?? "" }) })),
      choices.nozzles.length > 1 ? h("div", {}, h("div", { class: "ui-label" }, t("more.nozzle")),
        Select({ label: t("more.nozzle"), searchable: false, value: f.nozzle,
          options: [any, ...choices.nozzles.map((n) => ({ value: n, label: `${n} mm` }))], onChange: (v) => set({ nozzle: v ?? "" }) })) : null),
    h("div", { class: "more-filters__nums" },
      NumberField({ label: t("more.minSafety"), value: f.minSafety ?? "", min: 0, onCommit: (v) => set({ minSafety: v }),
        onChange: (v) => { if (v == null && f.minSafety != null) set({ minSafety: null }); } }),
      NumberField({ label: t("more.maxMinutes"), value: f.maxMinutes ?? "", min: 1, onCommit: (v) => set({ maxMinutes: v }),
        onChange: (v) => { if (v == null && f.maxMinutes != null) set({ maxMinutes: null }); } }),
      NumberField({ label: t("more.maxGrams"), value: f.maxGrams ?? "", min: 1, onCommit: (v) => set({ maxGrams: v }),
        onChange: (v) => { if (v == null && f.maxGrams != null) set({ maxGrams: null }); } })),
    h("p", { class: "ui-hint" }, t("more.enterHint")),
    choices.design ? SegmentedControl({ label: t("more.design"), size: "small", value: f.design,
      options: ["any", "with", "without"].map((v) => ({ value: v, label: t(`more.design.${v}`) })), onChange: (v) => set({ design: v }) }) : null,
    h("div", { class: "more-filters__row" },
      ToggleChip({ label: t("more.below"), pressed: f.below, onChange: (v) => set({ below: v }) }),
      Button({ label: t("more.reset"), size: "small", variant: "ghost", onClick: () => onFilters({ ...NO_FILTERS }) })),
    SegmentedControl({ label: t("more.sort"), size: "small", value: f.sort,
      options: Object.keys(SORTS).map((v) => ({ value: v, label: t(`more.sort.${v}`) })), onChange: (v) => set({ sort: v }) }));
  const ul = h("ul", { class: "more-list" }, list.map((r) => rowCard(r, { onUse, onHover })));
  ul.addEventListener("mouseleave", () => onHover?.(null));
  const panel = h("aside", { class: "more-panel", role: "dialog", "aria-modal": "false", "aria-labelledby": "more-title", dataset: { role: "more-options" } },
    h("div", { class: "more-panel__head" },
      h("h2", { id: "more-title" }, t("more.title")),
      Button({ label: t("ui.close"), size: "small", variant: "ghost", onClick: onClose })),
    h("p", { class: "ui-hint" }, t("more.count", { count: list.length, total: rows?.length ?? 0 })),
    filtersBox,
    list.length ? ul : h("p", { class: "ui-hint" }, t("more.none")),
    h("p", { class: "ui-hint" }, t("more.estimateNote")));
  panel.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } });
  return panel;
}
