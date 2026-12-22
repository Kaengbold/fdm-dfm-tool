// Start screen (T-531, plan §3, §15.4, §16.5): what would you like to do? Four big cards (Quick print, T-773; Detailed check; Tools = design
// changes by hand, T-661; Fix your broken prints = the failed-print helper, T-694), a slim Settings & calibration card, and "Continue" when
// this browser has unfinished work.
import { h, icon } from "../ui/dom.js";
import { registerScreen } from "../shell.js";
import { t } from "../i18n.js";
import { nextStep } from "../flow.js";
import { openFix } from "./fix.js";

const CUBE = ["M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Z", "m4 7.5 8 4.5 8-4.5M12 12v9"];
const WRENCH = "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4 2.6-2.6Z";
const BOLT = "M13 2 4 14h7l-1 8 9-12h-7l1-8Z";
const GEAR = ["M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z", "M12 2v3m0 14v3M2 12h3m14 0h3M4.9 4.9 7 7m10 10 2.1 2.1M4.9 19.1 7 17m10-10 2.1-2.1"];
const PENCIL = ["M4 20h4L19 9l-4-4L4 16v4Z", "m13.5 6.5 4 4"];
const ARROW = "M5 12h14m-6-6 6 6-6 6";
const CHEVRON = "m9 6 6 6-6 6";

registerScreen("start", ({ root, store, go, openRoute, services }) => {
  const s = store.get();
  // Each card sets its mode; coming from the other mode goes back to the part (it stays loaded).
  const enter = (mode) => {
    const same = (s.mode ?? "optimize") === mode;
    if (!same) store.set({ mode }, { undoable: false });
    go(s.part && same ? s.step : s.part ? nextStep("part", { ...s, mode }) : "part");
  };
  const quick = h("button", { type: "button", class: "big-card is-go", dataset: { role: "start-quick" }, onclick: () => enter("quick") },
    h("span", { class: "big-icon" }, icon(BOLT)),
    h("span", { class: "big-title" }, t("start.quick")),
    h("span", { class: "big-line" }, t("start.quickLine")),
    h("span", { class: "big-cta" }, t("start.go"), icon(ARROW)));
  const optimize = h("button", { type: "button", class: "big-card is-go", dataset: { role: "start-optimize" }, onclick: () => enter("optimize") },
    h("span", { class: "big-icon" }, icon(CUBE)),
    h("span", { class: "big-title" }, t("start.optimize")),
    h("span", { class: "big-line" }, t("start.optimizeLine")),
    h("span", { class: "big-cta" }, t("start.go"), icon(ARROW)));
  const tools = h("button", { type: "button", class: "big-card is-go", dataset: { role: "start-tools" }, onclick: () => enter("tools") },
    h("span", { class: "big-icon" }, icon(PENCIL)),
    h("span", { class: "big-title" }, t("start.tools")),
    h("span", { class: "big-line" }, t("start.toolsLine")),
    h("span", { class: "big-cta" }, t("start.go"), icon(ARROW)));
  const fix = h("button", { type: "button", class: "big-card is-go", dataset: { role: "start-fix" },
    onclick: () => openFix({ store, openRoute, services, from: "start" }) },
    h("span", { class: "big-icon" }, icon(WRENCH)),
    h("span", { class: "big-title" }, t("start.fix")),
    h("span", { class: "big-line" }, t("start.fixLine")),
    h("span", { class: "big-cta" }, t("start.go"), icon(ARROW)));
  const settings = h("button", { type: "button", class: "slim-card", onclick: () => openRoute("settings") },
    icon(GEAR), h("span", { class: "slim-text" }, h("b", {}, t("shell.settings")), h("span", {}, t("start.settingsLine"))), icon(CHEVRON));
  const recent = h("section", { class: "recent", hidden: true });
  root.append(h("div", { class: "start" }, h("h1", {}, t("start.title")), h("div", { class: "big-cards" }, quick, optimize, tools, fix), settings, recent));

  // Unfinished work in this browser (autosave): one "Continue" card.
  services.restoreLast?.().then((last) => {
    if (!last?.state?.part) return;
    recent.hidden = false;
    recent.append(h("div", { class: "recent-head" }, h("span", { class: "ui-label" }, t("start.recent"))),
      h("button", { type: "button", class: "recent-card", onclick: () => services.continueLast(last) },
        last.thumb ? h("img", { src: last.thumb, alt: "" }) : null,
        h("b", {}, last.state.part.name),
        h("span", {}, t("start.savedAt", { when: new Date(last.savedAt).toLocaleString() }))));
  });
});
