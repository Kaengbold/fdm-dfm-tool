// The new UI's shell (T-530, plan §1.2, §1.6, §1.7, §1.8, §2): header in grid row 1, the step rail, the 3D stage and
// the right panel whose footer keeps Back (left) and Next (right) in the same spot on every step. Steps plug in
// through registerStep(id, {render}); until their tasks land (T-531 …) a step shows only its title and purpose.
// Started by web/index.html (main.js).
import { h, icon } from "./ui/dom.js";
import { Button } from "./ui/button.js";
import { StepRail } from "./ui/steprail.js";
import { openModal } from "./ui/overlay.js";
import { t } from "./i18n.js";
import { autosave, createStore } from "./state.js";
import { STEPS, canLeave, nextStep, prevStep, railSteps, step } from "./flow.js";

const GEAR = ["M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z", "M12 2v3m0 14v3M2 12h3m14 0h3M4.9 4.9 7 7m10 10 2.1 2.1M4.9 19.1 7 17m10-10 2.1-2.1"];
const UNDO = ["M9 14 4 9l5-5", "M4 9h10a6 6 0 0 1 0 12h-3"];
const REDO = ["m15 14 5-5-5-5", "M20 9H10a6 6 0 0 0 0 12h3"];
const MOON = ["M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"];
const ISSUES_URL = "https://github.com/Kaengbold/fdm-dfm-tool/issues";

/** Help for the mode the user is in: the detailed check's steps mean nothing in Tools or Quick print (T-771). */
const HELP = {
  quick: { intro: "help.introQuick", steps: [["step.part.label", "help.step.part"], ["help.quick.goalName", "help.quick.goal"], ["help.quick.resultName", "help.quick.result"]] },
  tools: { intro: "help.introTools", steps: [["step.part.label", "help.step.part"], ["help.tools.pickName", "help.tools.pick"], ["help.tools.applyName", "help.tools.apply"]] },
};

function openHelp(mode) {
  const steps = HELP[mode]?.steps.map(([name, text]) => [t(name), t(text)]) ?? [
    [t("step.part.label"), t("help.step.part")],
    [t("step.setup.label"), t("help.step.setup")],
    [t("step.env.label"), t("help.step.env")],
    [t("step.holds.label"), t("help.step.holds")],
    [t("step.loads.label"), t("help.step.loads")],
    [t("step.details.label"), t("help.step.details")],
    [t("step.analyse.label"), t("help.step.analyse")],
    [t("step.options.label"), t("help.step.options")],
    [t("step.sim.label"), t("help.step.sim")],
    [t("step.problems.label"), t("help.step.problems")],
    [t("step.done.label"), t("help.step.done")],
  ];
  const body = h("div", { class: "help-body" },
    h("p", { class: "help-intro" }, t(HELP[mode]?.intro ?? "help.intro")),
    h("p", { class: "help-intro" }, t("help.modes")),
    h("h3", { class: "help-heading" }, t("help.stepsTitle")),
    h("ol", { class: "help-steps" }, steps.map(([name, text]) =>
      h("li", {}, h("b", {}, name), h("span", {}, text)))),
    h("h3", { class: "help-heading" }, t("help.viewTitle")),
    h("ul", { class: "help-list" },
      h("li", {}, t("help.viewMove")),
      h("li", {}, t("help.viewPick")),
      h("li", {}, t("help.viewBar"))),
    h("p", { class: "help-note" }, t("help.privacy")),
    h("p", { class: "help-report" },
      t("help.report"), " ",
      h("a", { class: "ui-link", href: ISSUES_URL, target: "_blank", rel: "noopener noreferrer" }, t("help.reportLink"))));
  const dialog = openModal({ title: t("help.title"), body, actions: [{ label: t("ui.close"), variant: "primary" }] });
  dialog.classList.add("help-modal");
}

/** Light by default, a switch for dark (§16.6), remembered in this browser (main.js reads it at start). */
function toggleTheme() {
  const dark = document.documentElement.dataset.theme !== "dark";
  if (dark) document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
  try { localStorage.setItem("fdm-theme", dark ? "dark" : "light"); } catch { /* storage blocked: this visit only */ }
  return dark;
}

const steps = new Map(); // id -> {render({body, stage, store, go, services})}
const screens = new Map(); // start | settings -> render({root, store, go, openRoute, services})
/** A step's content. ``render`` fills the panel body and the stage's overlay layer (``stage``; the 3D view itself
 * is ``services.stage``); it runs again when the state changes. ``next({store, state})`` (optional) returns
 * ``{label, to, confirm?}`` for the Next button, or nothing for the usual one (``confirm(go)`` runs instead of going
 * straight on, so a step can ask first: Problems with changes still pending; ``{label, run, disabled?, role?}``: a button
 * in Next's spot that does something here, Quick print's "Make my print file"); ``leave({store, services})`` (optional) runs when
 * another step or screen takes over. */
export function registerStep(id, def) {
  step(id);
  steps.set(id, def);
}
/** A step's own action in Next's spot. */
function actionButton({ label, run, disabled, role }) {
  const el = Button({ label, variant: "primary", disabled, onClick: run });
  if (role) el.dataset.role = role;
  return el;
}
/** A full-canvas screen (Start, Settings & calibration). */
export function registerScreen(name, render) {
  screens.set(name, render);
}

/** Build the app into ``root`` (the .app grid of index.html). Returns {store, go, route} for steps and tests. */
export function startShell(root, { store = createStore(), saving = autosave(store), services = {} } = {}) {
  let route = "start"; // start | flow | settings
  const header = buildHeader();
  const screen = h("main", { class: "app-screen", id: "screen" });
  // One stage for the whole flow: the 3D view (services.stage) lives in it; steps draw in its overlay layer.
  const stageEl = h("section", { class: "stage", "aria-label": t("shell.stage") });
  const stageUi = h("div", { class: "stage-ui" });
  stageEl.append(stageUi);
  root.replaceChildren(header.el, screen);

  let declined = null; // the inputs "Not now" was said for: asked again only once something else changes (T-770)
  let returnTo = null; // downstream step the user jumped back from (T-610)
  const ANALYSE_IDX = STEPS.indexOf(step("analyse"));

  function go(id) {
    const s = store.get();
    const fromIdx = STEPS.indexOf(step(s.step));
    const toIdx = STEPS.indexOf(step(id));
    if (fromIdx >= ANALYSE_IDX && toIdx < ANALYSE_IDX) returnTo = s.step;
    else if (toIdx >= ANALYSE_IDX) returnTo = null;
    const visited = s.visited.includes(id) ? s.visited : [...s.visited, id];
    store.set({ step: id, visited }, { undoable: false });
    route = "flow";
    render(true);
  }

  /** User clicked Next or a step in the sidebar: if leaving an upstream step with stale results, offer to re-run
   * and return to where they came from (T-610). */
  function navigate(target) {
    const s = store.get();
    const fromIdx = STEPS.indexOf(step(s.step));
    const toIdx = STEPS.indexOf(step(target));
    const stale = store.isStale("optimize") || store.isStale("simulate");
    const leavingUpstream = fromIdx < ANALYSE_IDX && (toIdx > fromIdx);
    const jumpingDownstream = toIdx >= ANALYSE_IDX;
    const inputs = JSON.stringify(store.deps("model", "profile", "goal", "environment", "loads", "depth", "option"));
    if (leavingUpstream && stale && inputs !== declined && services.rerunAll && (returnTo || jumpingDownstream)) {
      const dest = jumpingDownstream ? target : returnTo;
      openModal({
        title: t("nav.rerunTitle"),
        body: t("nav.rerunBody", { step: t(`step.${dest}.label`) }),
        actions: [
          { label: t("nav.rerunLater"), variant: "ghost", onClick: () => { declined = inputs; go(target); } },
          { label: t("nav.rerunNow"), variant: "primary", onClick: () => {
            returnTo = null;
            services.rerunAll({ store, go, services, returnStep: dest });
          } },
        ],
      });
      return;
    }
    go(target);
  }
  function openRoute(name) {
    route = name;
    render(true);
  }

  let shownStep = null;
  function render(moved = false) {
    const s = store.get();
    // A re-render replaces the panel: keep focus on the active control when staying on the step, or move to the
    // step title when navigating (§1.8).
    const active = document.activeElement;
    const focusKey = !moved && screen.contains(active) ? active?.dataset?.focusKey : null;
    const sel = focusKey && "selectionStart" in active ? [active.selectionStart, active.selectionEnd] : null;
    const hadFocus = screen.contains(active) || active === document.body;
    // Keep the right panel's scroll position across same-step re-renders (T-611).
    const prevScroll = !moved ? (screen.querySelector(".panel-body")?.scrollTop ?? 0) : 0;
    header.update(s, route);
    // The step being left tidies what it put on the shared 3D view (Simulation's colours and result surface).
    const showing = route === "flow" ? s.step : null;
    if (shownStep !== showing) { steps.get(shownStep)?.leave?.({ store, services }); shownStep = showing; }
    if (route !== "flow") {
      screen.dataset.layout = "full";
      const own = screens.get(route);
      const body = h("div", { class: "screen-body" });
      screen.replaceChildren(body);
      if (own) own({ root: body, store, go, openRoute, services });
      else body.append(route === "start" ? startPlaceholder() : settingsPlaceholder());
      body.querySelector("h1")?.setAttribute("tabindex", "-1");
      if (moved) body.querySelector("h1")?.focus();
      return;
    }
    const def = step(s.step);
    screen.dataset.layout = def.layout;
    const rail = StepRail({
      label: t("shell.steps"), collapsed: def.layout === "options",
      steps: railSteps(s, s.step, (r) => store.isStale(r), (id) => t(`step.${id}.label`)),
      onGo: navigate,
    });
    rail.classList.add("rail");
    screen.dataset.mode = s.mode; // Quick print has two steps: a rail for them would only take room (shell.css)
    const title = h("h1", { tabindex: "-1", id: "step-title" }, t(`step.${s.step}.label`));
    const body = h("div", { class: "panel-body" });
    stageUi.replaceChildren();
    stageEl.className = "stage";
    const blocked = canLeave(s.step, s);
    const back = prevStep(s.step, s);
    // A step may name its own way on (Simulation: "Review problems (4)" or "All clear: Done"), still in Next's spot.
    const own = steps.get(s.step)?.next?.({ store, state: s });
    const next = own?.to ?? nextStep(s.step, s);
    const ownBack = steps.get(s.step)?.back?.({ store, state: s, services }) ?? null;
    const foot = h("div", { class: "panel-foot" },
      // A step may also take Back for itself first (Tools: an open tool closes back to the tool list, T-680).
      ownBack ? Button({ label: t("shell.back"), variant: "ghost", onClick: ownBack })
        : back ? Button({ label: t("shell.back"), variant: "ghost", onClick: () => go(back) }) : h("span"),
      own?.run ? actionButton(own) : next ? Button({ label: own?.label ?? t("shell.next"), variant: "primary", disabled: Boolean(blocked), title: blocked ? t(blocked) : null, onClick: () => (own?.confirm ? own.confirm(() => navigate(next)) : navigate(next)) }) : h("span"));
    const head = h("div", { class: "panel-head" }, title, h("p", { class: "hint" }, t(`step.${s.step}.purpose`)));
    (steps.get(s.step)?.render ?? (() => {}))({ body, stage: stageUi, store, go, openRoute, services });
    let panel = null;
    if (def.layout === "part") {
      stageUi.prepend(head);
      stageUi.append(body, foot);
      stageEl.classList.add("stage--part");
    } else if (def.layout === "options") {
      panel = h("section", { class: "compare panel" }, head, body, foot);
    } else {
      panel = h("aside", { class: "panel", "aria-labelledby": "step-title" }, head, body, foot);
    }
    if (stageEl.parentElement !== screen) {
      screen.replaceChildren(rail, stageEl, ...(panel ? [panel] : []));
    } else {
      // Keep stageEl mounted in place so panel-only rerenders don't detach the WebGL canvas or churn ResizeObserver.
      while (stageEl.previousSibling) stageEl.previousSibling.remove();
      while (stageEl.nextSibling) stageEl.nextSibling.remove();
      screen.insertBefore(rail, stageEl);
      if (panel) screen.append(panel);
    }
    services.stage?.attach(stageEl);
    if ((s.part || s.step === "plate") && def.layout !== "part" && services.cameraBar) stageUi.append(services.cameraBar());
    const keep = focusKey && screen.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`);
    if (keep) {
      keep.focus({ preventScroll: !moved });
      if (sel && "setSelectionRange" in keep) try { keep.setSelectionRange(sel[0], sel[1]); } catch { /* non-selectable */ }
    } else if (moved || hadFocus) {
      title.focus({ preventScroll: !moved });  // focus moves to each new step title (§1.8)
    }
    if (!moved && prevScroll > 0) body.scrollTop = prevScroll;
  }

  function startPlaceholder() {
    return h("section", { class: "start" }, h("h1", { tabindex: "-1" }, t("start.title")),
      h("div", { class: "row" }, Button({ label: t("start.optimize"), variant: "primary", onClick: () => go(store.get().step) }),
        Button({ label: t("shell.settings"), onClick: () => openRoute("settings") })));
  }
  function settingsPlaceholder() {
    return h("section", { class: "start" }, h("h1", { tabindex: "-1" }, t("shell.settings")),
      Button({ label: t("shell.backToPart"), variant: "ghost", onClick: () => openRoute(store.get().part ? "flow" : "start") }));
  }

  function buildHeader() {
    const brand = h("button", { type: "button", class: "brand", title: t("shell.toStart") }, h("span", { class: "logo", "aria-hidden": "true" }), t("shell.brand"));
    const workflow = h("span", { class: "workflow" }, t("shell.workflow"));
    const pill = h("button", { type: "button", class: "part-pill", title: t("shell.replacePart"), hidden: true });
    const undo = Button({ iconPath: UNDO, title: t("shell.undo"), variant: "ghost", onClick: () => store.undo() });
    const redo = Button({ iconPath: REDO, title: t("shell.redo"), variant: "ghost", onClick: () => store.redo() });
    const exportBtn = Button({ label: t("shell.export"), variant: "secondary", onClick: () => services.openExport?.() });
    const settings = Button({ label: t("shell.settings"), variant: "ghost", iconPath: GEAR, onClick: () => openRoute("settings") });
    const theme = Button({ iconPath: MOON, variant: "ghost", title: t("shell.theme"), onClick: () => theme.setAttribute("aria-pressed", String(toggleTheme())) });
    theme.setAttribute("aria-pressed", String(document.documentElement.dataset.theme === "dark"));
    const help = Button({ label: t("shell.help"), variant: "ghost", onClick: () => openHelp(route === "flow" ? store.get().mode : null) });
    const el = h("header", { class: "app-header" }, brand, workflow, pill, h("span", { class: "ui-grow" }), undo, redo, exportBtn, settings, theme, help);
    brand.addEventListener("click", () => {
      const s = store.get();
      if (!s.part) { openRoute("start"); return; }
      openModal({ title: t("shell.leaveTitle"), body: t("shell.leaveBody"), actions: [
        { label: t("shell.stay"), variant: "ghost" },
        { label: t("shell.leave"), variant: "primary", onClick: () => openRoute("start") }] });
    });
    pill.addEventListener("click", () => go("part"));
    return {
      el,
      update(s, where) {
        pill.hidden = !s.part;
        if (s.part) pill.replaceChildren(h("b", {}, s.part.name), h("span", { class: "num" }, s.part.size ? ` · ${s.part.size.map((v) => Math.round(v)).join(" × ")} mm` : ""));
        workflow.hidden = where !== "flow";
        // The Tools mode (T-661) changes the design only: its own name, and no 3MF (that's slicer settings). Quick print
        // has its file on the page.
        workflow.textContent = t({ tools: "shell.workflowTools", quick: "shell.workflowQuick" }[s.mode] ?? "shell.workflow");
        exportBtn.hidden = s.mode === "tools" || s.mode === "quick";
        undo.disabled = !store.canUndo();
        redo.disabled = !store.canRedo();
        exportBtn.disabled = !s.part || STEPS.indexOf(step(s.step)) < STEPS.indexOf(step("setup"));
      },
    };
  }

  // Ctrl+Z / Ctrl+Y (and Ctrl+Shift+Z), not while typing in a field (§1.8).
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.target.closest?.("input, textarea, [contenteditable]")) return;
    const key = e.key.toLowerCase();
    if (key === "z" && !e.shiftKey) { e.preventDefault(); store.undo(); }
    else if (key === "y" || (key === "z" && e.shiftKey)) { e.preventDefault(); store.redo(); }
  });
  services.rerender ??= () => render(false);
  store.subscribe((_, changed) => { if (!changed.every((k) => k === "step" || k === "visited")) render(false); });
  render(true);
  return { store, go, openRoute, saving, services, get route() { return route; } };
}
