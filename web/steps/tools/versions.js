// Versions (T-564, More tools): keep this version's numbers (time, plastic, strength, open problems, setup) and
// compare versions side by side, each against the first one kept: after design changes in Problems, another option,
// or a new file of the same part. Kept in the project (state ``versions``), so they survive a reload. No slicer does this.
// T-755: a kept version also keeps its model (the file the engine had, in the autosave's extras) and what was built on
// it (holds, loads, gaps, pauses), so "Switch to this" can put that model back in the 3D view.
import { h } from "../../ui/dom.js";
import { Button } from "../../ui/button.js";
import { t } from "../../i18n.js";
import { setupLine } from "../simulate.js";

// What goes back with a model: it is built on that model's faces.
const BUILT_ON = ["design", "holds", "loads", "noLoads", "pauses", "boxes"];
let kept = 0;
let switching = null; // id of the version being switched to
let error = null;

/** Which model is shown: the same file and the same design changes make the same model. */
export function modelKey(s) {
  return [s.part?.name ?? "", Math.round((s.part?.volume ?? 0) * 1000), (s.design ?? []).map((d) => d.id).join(",")].join("|");
}

/** The numbers of the part and option as they are now. ``check``: Problems' fresh check result, or null. */
export function snapshot(s, check, label) {
  const o = s.option ?? {};
  const accepted = new Set(s.accepted ?? []);
  const problems = check ? check.check.findings.filter((f) => f.severity !== "info" && !accepted.has(f.finding_id) && !(o.fixed ?? []).includes(f.finding_id)).length : null;
  return {
    id: `v-${Date.now().toString(36)}-${kept++}`, label, part: s.part?.name ?? "", design: s.design?.length ?? 0,
    minutes: o.minutes ?? null, grams: o.total_g ?? o.part_g ?? null, safety: o.safety ?? null, target: o.target ?? null, problems,
    setup: s.option ? setupLine(o, s.catalog) : "",
    model: { key: modelKey(s), part: structuredClone(s.part), ...structuredClone(Object.fromEntries(BUILT_ON.map((k) => [k, s[k]]))) },
  };
}

/** "+12 min" / "−3 g" against the first version, or "" when the same or unknown. ``digits``: rounding. */
export function delta(now, first, unit, digits = 0) {
  if (now == null || first == null) return "";
  const d = Math.round((now - first) * 10 ** digits) / 10 ** digits;
  if (!d) return "";
  return `${d > 0 ? "+" : "−"}${Math.abs(d)}${unit}`;
}

/** Keep the version as it is now: its numbers in the project, its model file beside the autosave. */
async function keep(store, services, label) {
  const s = store.get();
  const fresh = store.isStale("check") ? null : store.result("check") ?? null;
  const v = snapshot(s, fresh, label);
  const saved = await services.keepModel?.(v.id);
  if (!saved) delete v.model; // nothing to switch back to (storage blocked): the numbers still compare
  store.set({ versions: [...(store.get().versions ?? []), v] });
  return v;
}

/** Put a kept version's model back, keeping the one shown first if no version has it yet (so it can come back). */
async function switchTo(v, store, services) {
  if (switching) return;
  switching = v.id;
  error = null;
  services.rerender();
  try {
    const s = store.get();
    const list = s.versions ?? [];
    if (s.part && !list.some((x) => x.model?.key === modelKey(s))) await keep(store, services, t("tools.versions.before", { n: list.length + 1 }));
    if (!(await services.showModel?.(v.id))) throw new Error(t("tools.versions.noModel"));
    // Not on the undo stack: the model itself isn't (as with applying changes); switch again to go back.
    store.set({ part: v.model.part, ...structuredClone(Object.fromEntries(BUILT_ON.map((k) => [k, v.model[k]]))) }, { undoable: false });
  } catch (e) {
    error = e.message;
  } finally {
    switching = null;
    services.rerender();
  }
}

function remove(v, store, services) {
  store.set({ versions: store.get().versions.filter((x) => x.id !== v.id) });
  services.dropModel?.(v.id);
}

export function render({ body, store, services }) {
  const s = store.get();
  const list = s.versions ?? [];
  const fresh = store.isStale("check") ? null : store.result("check") ?? null;
  const shown = modelKey(s);
  body.append(h("p", { class: "ui-hint" }, t("tools.versions.intro")),
    Button({ label: t("tools.versions.keep"), variant: "primary", disabled: Boolean(switching),
      onClick: () => keep(store, services, t("tools.versions.name", { n: list.length + 1 })) }));
  if (!fresh) body.append(h("p", { class: "ui-hint" }, t("tools.versions.noCheck")));
  if (error) body.append(h("p", { class: "drop-error", role: "alert" }, error));
  if (!list.length) return;
  const first = list[0];
  const cell = (main, d) => h("td", { class: "num" }, main, d ? h("small", { class: "tools-delta" }, ` ${d}`) : null);
  const minutes = (m) => (m == null ? "—" : m >= 60 ? t("done.hours", { h: Math.floor(m / 60), m: Math.round(m % 60) }) : t("done.minutes", { m: Math.round(m) }));
  const action = (v) => {
    if (v.model?.key === shown) return h("small", { class: "tools-sub", "aria-current": "true" }, t("tools.versions.shown"));
    if (!v.model) return null;
    return Button({ label: switching === v.id ? t("tools.versions.switching") : t("tools.versions.switch"), size: "small",
      disabled: Boolean(switching), onClick: () => switchTo(v, store, services) });
  };
  body.append(h("table", { class: "tools-table" },
    h("thead", {}, h("tr", {}, ["version", "time", "plastic", "strength", "problems", "", ""].map((k) => h("th", {}, k ? t(`tools.versions.col.${k}`) : "")))),
    h("tbody", {}, list.map((v) => h("tr", { class: v.model?.key === shown ? "is-current" : null },
      h("td", {}, h("b", {}, v.label), h("small", { class: "tools-sub" }, [v.part, v.design ? t("tools.versions.changes", { count: v.design }) : null,
        v.setup].filter(Boolean).join(" · "))),
      cell(minutes(v.minutes), delta(v.minutes, first.minutes, " min")),
      cell(v.grams == null ? "—" : `${Math.round(v.grams)} g`, delta(v.grams, first.grams, " g")),
      cell(v.safety == null ? "—" : `×${v.safety}`, delta(v.safety, first.safety, "", 1)),
      cell(v.problems == null ? "—" : String(v.problems), delta(v.problems, first.problems, "")),
      h("td", {}, action(v)),
      h("td", {}, Button({ label: t("problems.remove"), size: "small", variant: "ghost", disabled: Boolean(switching), onClick: () => remove(v, store, services) })))))));
}
