// More hand tools for the Tools mode (T-666 …), on handtools.js's pattern: click the part, the engine builds the
// change (api/design.py → handshapes.py) and it shows as a ghost; Add to my changes puts it in the Tools step's batch.
// 45° fill (T-666): click the underside of a ledge; it is filled with a slope the printer can build without support.
import { h } from "../ui/dom.js";
import { NumberField } from "../ui/numberfield.js";
import { t } from "../i18n.js";
import { TOOLS_UP, toolsProfile } from "./args.js";
import { call, makeTool, status } from "./handtools.js";

/** A tool that asks again with the same click when a number changes. */
const again = (tool, store, services) => { if (tool.state.point) tool.ask(store, services); };
const pickAt = (tool) => (hit, store, services) => { tool.state.point = hit.point; tool.ask(store, services); };

// ---------- 45° fill under a ledge ----------

const ledgeState = { angle: 45, point: null, edit: null, error: null, busy: false };
export const ledgeTool = makeTool("ledge", ledgeState,
  (s, services) => call(services, "hand_ledge", { point: ledgeState.point, up: TOOLS_UP, angle: ledgeState.angle, profile: toolsProfile(s) }),
  (tool, { body, store, services }) => {
    const st = tool.state;
    body.append(h("p", { class: "ui-hint" }, t("hand.ledge.how")),
      NumberField({ label: t("hand.ledge.angle"), value: st.angle, min: 30, max: 60, units: [{ value: "deg", label: "°" }],
        onChange: (v) => { if (v != null && v !== st.angle) { st.angle = v; again(tool, store, services); } } }),
      h("p", { class: "ui-hint" }, t("hand.ledge.angleHint")));
    status(tool, body, store, services, st.point ? null : t("hand.ledge.pick"));
  });
ledgeTool.fresh = () => ({ point: null });
ledgeTool.onPick = pickAt(ledgeTool);

export const MORE_TOOLS = { ledge: ledgeTool };
