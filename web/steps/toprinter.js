// "Get it onto your printer" (T-780). A web page can't reach most printers: Bambu Lab's need their own app, Prusa's refuse
// web pages, and the slicers only open links from the big model sites. So: the short way for the printer in use, and a
// real Send button for printers running Klipper (Moonraker's upload address), which allow it once the owner adds this
// page to their list. The address stays in this browser.
import { h } from "../ui/dom.js";
import { Button } from "../ui/button.js";
import { Disclosure } from "../ui/disclosure.js";
import { showToast } from "../ui/overlay.js";
import { t } from "../i18n.js";

const ADDRESS_KEY = "fdm-printer-address";
let open = false;
let state = null; // null | {sending} | {error: message key}
let address = null;

/** Which way fits this printer: bambu | prusa | klipper (anything that may run it) | other. */
export function wayFor(id) {
  if (/bambu/.test(id)) return "bambu";
  if (/prusa/.test(id)) return "prusa";
  return "klipper";
}

/** What the user typed ("192.168.1.20", "http://voron.local/") as an origin, or null when it isn't one. */
export function printerOrigin(text) {
  const typed = String(text ?? "").trim();
  if (!typed || /\s/.test(typed)) return null;
  try {
    const url = new URL(/^https?:\/\//i.test(typed) ? typed : `http://${typed}`);
    return url.origin;
  } catch {
    return null;
  }
}

/** Upload ``gcode`` to a Klipper printer; it doesn't start by itself: someone should look at the bed first. */
export async function sendToKlipper(origin, name, gcode, fetcher = globalThis.fetch) {
  const form = new FormData();
  form.append("file", new Blob([gcode], { type: "text/x.gcode" }), name);
  form.append("root", "gcodes");
  // targetAddressSpace: Chrome and Edge then ask the user whether this page may reach the home network, instead of
  // refusing an http address on an https page.
  const res = await fetcher(`${origin}/server/files/upload`, { method: "POST", body: form, targetAddressSpace: "local" });
  if (!res.ok) throw new Error(String(res.status));
}

const saved = () => { try { return localStorage.getItem(ADDRESS_KEY) ?? ""; } catch { return ""; } };

export function toPrinter({ store, services, gcode, waiting, name = null }) {
  const s = store.get();
  const way = wayFor(s.profile.printer ?? "");
  const steps = h("ol", { class: "quick-steps" }, [1, 2, 3].map((n) => h("li", {}, t(`toPrinter.${gcode || waiting ? way : "slicer"}.${n}`))));
  const content = h("div", { class: "step-group" }, steps);
  if (way === "klipper" && gcode) {
    address ??= saved();
    const input = h("input", { type: "text", class: "ui-num__input", value: address, placeholder: "192.168.1.20", "aria-label": t("toPrinter.address"), autocomplete: "off", spellcheck: "false",
      dataset: { role: "to-printer-address", focusKey: "to-printer-address" }, oninput: () => { address = input.value; } });
    const send = async () => {
      const origin = printerOrigin(address);
      if (!origin) { state = { error: "toPrinter.badAddress" }; services.rerender(); return; }
      state = { sending: true };
      services.rerender();
      try {
        await sendToKlipper(origin, `${(name ?? s.part?.name ?? "part").replace(/\.[^.]+$/, "")}.gcode`, gcode);
        try { localStorage.setItem(ADDRESS_KEY, address); } catch { /* storage blocked: this visit only */ }
        state = null;
        showToast({ message: t("toPrinter.sent"), tone: "good" });
      } catch {
        state = { error: "toPrinter.failed" };
      }
      services.rerender();
    };
    const button = Button({ label: t(state?.sending ? "toPrinter.sending" : "toPrinter.send"), variant: "secondary", disabled: Boolean(state?.sending), onClick: send });
    button.dataset.role = "to-printer-send";
    content.append(h("div", { class: "ui-label" }, t("toPrinter.klipperTitle")), h("div", { class: "quick-send" }, input, button));
    if (state?.error) content.append(h("p", { class: "drop-error", role: "alert" }, t(state.error)));
    content.append(h("p", { class: "ui-hint" }, t("toPrinter.klipperHint", { origin: location.origin })));
  }
  const el = Disclosure({ label: t("toPrinter.title"), open, onToggle: (v) => { open = v; }, content });
  el.dataset.role = "to-printer";
  return el;
}
