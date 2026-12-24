// The force typed on the Loads step (T-764): newtons are the truth, whatever unit shows. Switching N ↔ MPa converts the
// number, and an untouched number gives back exactly the newtons it came from (no rounding creep). No DOM: unit-tested
// under Node (core/tests/test_force_field.py).

/** About ten tonnes: more than any hobby print is asked to hold, so more is a typing slip. */
export const MAX_NEWTONS = 100_000;

export const toNewtons = (value, unit, area) => (unit === "MPa" ? value * area : value);

/** ``newtons`` as shown in ``unit``: four significant digits, never in exponent form. */
export const shownIn = (newtons, unit, area) => String(Number((unit === "MPa" ? newtons / area : newtons).toPrecision(4)));

/** One force field: ``newtons`` it opens with (or null). */
export function forceEntry(newtons, area) {
  let exact = newtons == null ? null : { text: null, unit: null, newtons };
  return {
    /** The text for ``unit`` when it opens or the unit changes; remembers which newtons it stands for. */
    show(unit, text = null, from = unit) {
      const now = text == null ? exact?.newtons : this.newtons(text, from);
      if (now == null || !(now > 0)) return text ?? "";
      const out = shownIn(now, unit, area);
      exact = { text: out, unit, newtons: now };
      return out;
    },
    /** The newtons ``text`` in ``unit`` stands for, or null when it isn't a number. */
    newtons(text, unit) {
      if (exact && text === exact.text && unit === exact.unit) return exact.newtons;
      const v = Number(String(text).replace(",", ".").replace(/\s/g, ""));
      return String(text).trim() === "" || !Number.isFinite(v) ? null : toNewtons(v, unit, area);
    },
    /** What's wrong with it: "zero" | "big" | null. */
    problem(text, unit) {
      const n = this.newtons(text, unit);
      if (n == null) return null;
      return !(n > 0) ? "zero" : n > MAX_NEWTONS ? "big" : null;
    },
  };
}
