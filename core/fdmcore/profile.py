"""Print profile = printer + material + nozzle presets, with derived values."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import re
from pathlib import Path

import yaml

DATA = Path(__file__).parent / "data"


@lru_cache(maxsize=None)
def _read_data(name: str) -> dict:
    return yaml.safe_load((DATA / f"{name}.yaml").read_text(encoding="utf-8"))


_expert: dict[str, dict] = {}  # file name -> {"a.b.c": value}: the Expert settings window's changes
_expert_data: dict[str, dict] = {}


def load_data(name: str) -> dict:
    """A data file, with the user's Expert changes (``set_expert``) on top."""
    over = _expert.get(name)
    if not over:
        return _read_data(name)
    if name not in _expert_data:
        import copy

        data = copy.deepcopy(_read_data(name))
        for path, value in over.items():
            *head, last = path.split(".")
            node = data
            for key in head:
                node = node[int(key)] if isinstance(node, list) else node[key]
            node[int(last) if isinstance(node, list) else last] = value
        _expert_data[name] = data
    return _expert_data[name]


def set_expert(changes: dict[str, dict[str, float]]) -> None:
    """Replace the Expert changes: ``{"thresholds": {"features.vanish_below_nozzle": 0.6}}``. Unknown
    paths raise KeyError, so a stale saved setting doesn't silently do nothing."""
    # Older saved settings can still contain the retired peel gate. Drop it
    # before validation so the engine can restore the other overrides.
    if "thresholds" in changes:
        thresholds = changes["thresholds"].copy()
        thresholds.pop("bed_adhesion.min_curl_layers", None)
        changes = {**changes, "thresholds": thresholds}
    for name, over in changes.items():
        data = _read_data(name)
        for path in over:
            node = data
            try:
                for key in path.split("."):
                    node = node[int(key)] if isinstance(node, list) else node[key]
            except (KeyError, IndexError, ValueError, TypeError):
                raise KeyError(f"Unknown setting {name}.{path}") from None
            if not isinstance(node, (int, float)) or isinstance(node, bool):
                raise KeyError(f"{name}: {path} is not a number")
    _expert.clear()
    _expert.update({k: dict(v) for k, v in changes.items() if v})
    _expert_data.clear()


_custom: dict = {"printers": {}, "materials": {}}  # the user's own presets (set_custom_presets)
_merged: dict | None = None


def presets() -> dict:
    """Built-in presets plus the user's own (their ids start with "my_")."""
    global _merged
    if _merged is None:
        base = load_data("presets")
        _merged = {**base, "printers": {**base["printers"], **_custom["printers"]},
                   "materials": {**base["materials"], **_custom["materials"]}}
    return _merged


# What a user preset may set: key -> (type, min, max). Everything else comes from ``based_on``.
PRINTER_FIELDS = {
    "name": (str, None, None),
    "bed": (list, 20, 2000),
    "enclosure": (("none", "passive", "heated"), None, None),
    "chamber_temp_c": (float, 0, 150),
    "hardened_nozzle": (bool, None, None),
    "speed": (("fast", "medium"), None, None),
    "multi_material": (("none", "optional", "builtin"), None, None),
    "moving_bed": (bool, None, None),
    "bed_surface": (("unknown", "textured_pei", "smooth_pei", "glass", "cool_plate",
                     "polyimide", "aluminium", "glass_glue", "buildtak"), None, None),
}
MATERIAL_FIELDS = {
    "name": (str, None, None),
    "max_overhang_deg": (float, 20, 75),
    "max_bridge_mm": (float, 1, 150),
    "min_layer_time_s": (float, 0, 60),
    "warp_risk": (("low", "medium", "high"), None, None),
    "abrasive": (bool, None, None),
    "hygroscopic": (("low", "medium", "high"), None, None),
    "max_flow_mm3s": (float, 1, 100),
    "z_strength_factor": (dict, 0.05, 1.0),
    "tensile_xy_mpa": (float, 1, 300),
    "modulus_xy_mpa": (float, 10, 50000),
    "density_g_cm3": (float, 0.5, 3.0),
    "shrinkage_pct": (float, 0, 5),
    "bed_temp_c": (float, 0, 200),
    "warp_length_mm": ("warp_lengths", 10, 1000),  # overrides thresholds.yaml for the measured enclosures
    "bed_grip_calibration": ("bed_grip", None, None),
    "heat_limit_c": (float, 20, 400),  # where printed parts lose most stiffness (glass transition)
    "uv_resistance": (("good", "fair", "poor"), None, None),
    "water": (("good", "fair", "poor", None), None, None),
    "food_notes": ("note", None, 240),  # plain-language food-contact note, or None if unknown
    "abrasion": (("good", "fair", "poor", None), None, None),
    "oil_fuel": (("good", "fair", "poor", None), None, None),
    "solvent": (("good", "fair", "poor", None), None, None),
    "skin": (("good", "fair", "poor", None), None, None),
    "fit_gap_mm": ("fits", 0.0, 2.0),  # measured with the fit test print: {"press", "snug", "sliding", "loose"}
    "fibre": (("none", "carbon", "glass"), None, None),  # chopped fibre filled (-CF / -GF)
    "hole_error_mm": (float, -2, 2),  # measured − modelled diameter of a printed hole (negative: holes come out small)
    "outer_error_mm": (float, -2, 2),  # measured − modelled outer size of a printed part
    "price_per_kg": (float, 0, 10000),  # what the user pays, any currency: the cost of a print
    "spool_left_g": (float, 0, 100000),  # filament left on the spool now: warns when a print won't fit on it
    # The heat window tuned on the user's printer (T-482, the sag and snap tests): the temperature above
    # which a covered spot loses its shape, and the bond between layers the snap test still found solid.
    "sag_limit_c": (float, 30, 300),
    "min_bond": (float, 0.02, 1.0),
    # Quality calibration (T-572): the best block of the temperature tower and the best ironing flow (%).
    "nozzle_temp_c": (float, 150, 450),
    "ironing_flow_pct": (float, 2, 40),
    "support_gap_mm": (float, 0.05, 0.6),  # support top gap that breaks off cleanly (the support gap test, T-170)
    "creep_readings": ("creep", 0.1, 25.0),  # [minutes since loading, drop from unloaded in mm]
}
ENCLOSURES = ("none", "passive", "heated")
WARPING_TEST_MM = (40, 80, 120, 160)


def _grip_calibration(value: dict) -> dict:
    """Validate the saved bar result and keep only its known fields."""
    required_bounds = {"calibrated": ("upper_n_mm", "grip_n_mm"), "lower_only": ("lower_n_mm",),
                       "upper_only": ("upper_n_mm",), "unknown_plate": (), "incompatible": (), "unresolved": ()}
    records = {}
    for enclosure, record in value.items():
        status, surface, bed_temp, flat = (record[k] for k in ("status", "surface", "bed_temp_c", "longest_flat_mm"))
        if (enclosure not in ENCLOSURES or surface not in PRINTER_FIELDS["bed_surface"][0]
                or not 0 <= float(bed_temp) <= 200 or flat not in (0, *WARPING_TEST_MM)):
            raise ValueError("Invalid warping calibration setup")
        fields = required_bounds[status]
        if status == "calibrated" and "lower_n_mm" in record:
            fields += ("lower_n_mm",)
        bounds = {k: float(record[k]) for k in fields}
        if not all(math.isfinite(v) and v >= 0 for v in bounds.values()):
            raise ValueError("Invalid warping calibration grip")
        if status == "calibrated" and not bounds.get("lower_n_mm", 0) < bounds["grip_n_mm"] < bounds["upper_n_mm"]:
            raise ValueError("Calibrated grip must be between the bar thresholds")
        records[enclosure] = {"status": status, "surface": surface, "bed_temp_c": float(bed_temp),
                              "longest_flat_mm": int(flat), **bounds}
    return records

FIBRE_NAME = re.compile(r"(?<![a-z])[cg]f(?![a-z])|carbon.?fib|glass.?fib", re.I)  # not "polycarbonate"


def fibre(material: dict) -> str | None:
    """"carbon" or "glass" for chopped-fibre filled filament (PLA-CF, PETG-CF, PA-GF…), else None: from
    the preset's ``fibre`` value, or for a user's own material without one, from -CF / -GF in its name.
    Fibres make a print stiffer, not stronger (rules.yaml fibre_filled)."""
    f = material.get("fibre")
    if f:
        return None if f == "none" else f
    m = FIBRE_NAME.search(material.get("name", ""))
    return None if m is None else "glass" if m.group(0)[0].lower() == "g" else "carbon"
FITS = ("press", "snug", "sliding", "loose")


def _custom_entry(kind: str, key: str, spec: dict, fields: dict, base_table: dict) -> dict:
    base_id = spec.get("based_on")
    if base_id not in base_table:
        raise ValueError(f"{key}: based_on must be one of the built-in {kind}s ({', '.join(base_table)})")
    out = {k: v for k, v in base_table[base_id].items()}
    for field, value in spec.items():
        if field == "based_on":
            continue
        if field not in fields:
            raise ValueError(f"{key}: unknown field {field!r}")
        kind_, lo, hi = fields[field]
        if kind_ == "fits":
            value = {k: float(v) for k, v in dict(value).items() if k in FITS}
            if not all(lo <= v <= hi for v in value.values()):
                raise ValueError(f"{key}.{field} gaps must be between {lo} and {hi} mm")
        elif kind_ == "creep":
            try:
                value = sorted([float(t), float(d)] for t, d in value)
            except (TypeError, ValueError):
                raise ValueError(f"{key}.{field} needs pairs of minutes and millimetres") from None
            if (len(value) > 100 or len({t for t, _ in value}) != len(value)
                    or not all(1 <= t <= 525_600 and lo <= d <= hi for t, d in value)):
                raise ValueError(f"{key}.{field} needs distinct times (1–525600 min) and drops of {lo:g}–{hi:g} mm")
        elif kind_ == "note":
            value = None if value is None else str(value)[:hi]
        elif kind_ == "bed_grip":
            try:
                value = _grip_calibration(value)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{key}.{field} needs a valid warping calibration result") from exc
        elif kind_ == "warp_lengths":
            value = {e: float(v) for e, v in value.items() if e in ENCLOSURES}
            if not all(lo <= v <= hi for v in value.values()):
                raise ValueError(f"{key}.{field} must be between {lo} and {hi}")
        elif isinstance(kind_, tuple):
            if value not in kind_:
                allowed = ", ".join("null" if v is None else str(v) for v in kind_)
                raise ValueError(f"{key}.{field} must be one of {allowed}")
        elif kind_ is bool:
            value = bool(value)
        elif kind_ is str:
            value = str(value)[:60]
        elif kind_ is list:
            value = [float(v) for v in value]
            if len(value) != 3 or not all(lo <= v <= hi for v in value):
                raise ValueError(f"{key}.{field} must be three sizes in mm ({lo}–{hi})")
        elif kind_ is dict:
            value = {e: float(value.get(e, out.get(field, {}).get(e, hi))) for e in ENCLOSURES}
            if not all(lo <= v <= hi for v in value.values()):
                raise ValueError(f"{key}.{field} must be between {lo} and {hi}")
        else:
            value = float(value)
            if not lo <= value <= hi:
                raise ValueError(f"{key}.{field} must be between {lo} and {hi}")
        out[field] = value
    out["based_on"] = base_id
    return out


def set_custom_presets(printers: dict | None = None, materials: dict | None = None) -> None:
    """Replace the user's own presets. Each one names a built-in preset in ``based_on`` and overrides
    some fields (PRINTER_FIELDS / MATERIAL_FIELDS); ids get a "my_" prefix so they never clash."""
    global _custom, _merged
    base = load_data("presets")
    new = {"printers": {}, "materials": {}}
    for table, specs, fields in (("printers", printers, PRINTER_FIELDS), ("materials", materials, MATERIAL_FIELDS)):
        for key, spec in (specs or {}).items():
            pid = key if key.startswith("my_") else f"my_{key}"
            new[table][pid] = _custom_entry(table[:-1], pid, spec, fields, base[table])
    _custom, _merged = new, None


GOALS = ("balanced", "strength", "speed", "material")
# The app's names for the same goals (T-580, T-584); "quality" is balanced settings for parts people look at.
GOAL_ALIASES = {"strong": "strength", "fast": "speed", "light": "material", "quality": "balanced"}


def _uses(value) -> int | None:
    """How many times the load comes on: a whole number of at least 1, or None (not said)."""
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not float(value) >= 1:
        raise ValueError(f"uses must be a number of times, at least 1, got {value!r}")
    return int(round(float(value)))


def _tuning(d: dict, key: str, lo: float, hi: float) -> float | None:
    """One value of the profile's ``heat_tuning`` ({"sag_limit_c", "min_bond"}), checked; None when not given."""
    v = (d.get("heat_tuning") or {}).get(key)
    if v in (None, ""):
        return None
    v = float(v)
    if not lo <= v <= hi:
        raise ValueError(f"heat_tuning {key} must be between {lo:g} and {hi:g}, got {v:g}")
    return v


@dataclass(frozen=True)
class Profile:
    printer_id: str = "bambu_p1s"
    material_id: str = "pla"
    nozzle: str = "0.4"
    multi_material: bool = False  # AMS / MMU / second nozzle available (support interfaces in another material)
    goal: str = "balanced"  # what orientation and settings optimise for: see GOALS
    looks: bool = False  # the new UI's Quality goal (plan §14): settings for parts people look at (recommend.py)
    use_temp_c: float | None = None  # hottest the part gets in use (sun, car, near a heater); None = room
    constant_load: bool = False  # the load stays on (hangs permanently): plastic slowly creeps
    # Layer height override (mm); None follows the nozzle preset. Kept apart from the derived value, so
    # dataclasses.replace(p, nozzle=...) picks up the new nozzle's default instead of a stale height.
    layer_height_mm: float | None = None
    # The heat window tuned by the sag / snap tests (T-482), carried in the profile so a project file keeps
    # them; when not given, the material preset's own (My materials) count.
    tuned_sag_c: float | None = None
    tuned_bond: float | None = None
    repeated_load: bool | None = None  # known use pattern for advice; None when not supplied
    uses: int | None = None  # how many times a repeated load comes on (service.fatigue_share; None: REPEATED_USES)

    def __post_init__(self) -> None:
        lh = self.layer_height_mm
        if lh is None:
            return
        if isinstance(lh, bool) or not isinstance(lh, (int, float)) or not math.isfinite(lh) or lh <= 0:
            raise ValueError(f"layer_height must be a positive number, got {lh!r}")
        object.__setattr__(self, "layer_height_mm", float(lh))

    @property
    def layer_height(self) -> float:
        if self.layer_height_mm is not None:
            return self.layer_height_mm
        return presets()["nozzles"][self.nozzle]["layer_height"]

    @property
    def printer(self) -> dict:
        return presets()["printers"][self.printer_id]

    @property
    def material(self) -> dict:
        return presets()["materials"][self.material_id]

    @property
    def line_width(self) -> float:
        return presets()["nozzles"][self.nozzle]["line_width"]

    @property
    def enclosure(self) -> str:
        return self.printer["enclosure"]

    def warping_length(self, risk_lengths: dict) -> float | None:
        """Use the warping test result for this enclosure when one was saved."""
        material = self.material
        typical = risk_lengths.get(material.get("based_on", self.material_id), {})
        return material.get("warp_length_mm", {}).get(self.enclosure, typical.get(self.enclosure))

    @property
    def speeds(self) -> dict:
        factor = presets()["nozzles"][self.nozzle].get("speed", {})
        return {k: v * factor.get(k, 1.0) for k, v in presets()["speeds"][self.printer["speed"]].items()}

    @property
    def z_strength_factor(self) -> float:
        return self.material["z_strength_factor"][self.enclosure]

    @property
    def heat_tuning(self) -> dict:
        """The heat window values the user measured (``sag_limit_c``, ``min_bond``; only the ones known):
        the profile's first, else the material preset's."""
        out = {"sag_limit_c": self.tuned_sag_c, "min_bond": self.tuned_bond}
        return {k: float(v if v is not None else self.material.get(k)) for k, v in out.items()
                if v is not None or self.material.get(k) is not None}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Profile":
        d = d or {}
        constant_load = bool(d.get("constant_load", False))
        repeated_load = d.get("repeated_load")
        raw_lh = d.get("layer_height")
        if raw_lh in (None, ""):
            lh = None
        elif isinstance(raw_lh, bool):
            raise ValueError(f"layer_height must be a positive number, got {raw_lh!r}")
        else:
            lh = float(raw_lh)
        p = cls(
            printer_id=d.get("printer", cls.printer_id),
            material_id=d.get("material", cls.material_id),
            nozzle=str(d.get("nozzle", cls.nozzle)),
            multi_material=bool(d.get("multi_material", False)),
            goal=GOAL_ALIASES.get(d.get("goal"), d.get("goal", "balanced")),
            looks=bool(d.get("looks", False)) or d.get("goal") == "quality",
            use_temp_c=None if d.get("use_temp_c") in (None, "") else float(d["use_temp_c"]),
            constant_load=constant_load,
            layer_height_mm=lh,
            tuned_sag_c=_tuning(d, "sag_limit_c", 30, 300),
            tuned_bond=_tuning(d, "min_bond", 0.02, 1.0),
            repeated_load=repeated_load if isinstance(repeated_load, bool) else (False if constant_load else None),
            uses=_uses(d.get("uses")),
        )
        if p.goal not in GOALS:
            raise ValueError(f"Unknown goal: {p.goal} (use one of {', '.join(GOALS)})")
        for table, key in (("printers", p.printer_id), ("materials", p.material_id), ("nozzles", p.nozzle)):
            if key not in presets()[table]:
                raise ValueError(f"Unknown {table[:-1]} preset: {key}")
        return p
