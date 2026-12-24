"""MCP server: lets an AI agent (Claude Code, Codex, Claude Desktop, …) operate the tool.

Runs locally over stdio with the user's own agent subscription — the tool itself
never talks to an AI provider. Every tool maps onto fdmcore.api, the same API the
web app uses, and every API method has a tool (``API_TOOLS``), so an agent can do what the app does.

    pip install -e "core[local]"
    claude mcp add fdm-dfm -- python -m fdmcore.mcp_server

Files: by default the agent may read and write anywhere the user can. Start the server with
``--folder DIR`` (or set ``FDM_DFM_FOLDER``) to keep it inside one folder. It never replaces an
existing file it didn't write itself in this session (set ``FDM_DFM_OVERWRITE=1`` to allow that).

Typical agent flow: load_part -> find_orientations -> check_print -> (list_faces ->
check_strength -> strength_options) -> suggest_design_changes -> apply_design_changes
-> export_3mf (-> slice_with_orcaslicer to confirm with the real slicer).
"""

from __future__ import annotations

import os
from pathlib import Path

# Simulations must leave the computer usable (video, browser) while they run: cap the maths
# libraries at half the cores. Set before numpy loads; the user's own settings win.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, str(max(1, (os.cpu_count() or 2) // 2)))

from mcp.server.mcpserver import Image, MCPServer  # noqa: E402  (after the thread cap)

from . import api
from .mesh import to_binary_stl

server = MCPServer(
    name="fdm-dfm",
    instructions=(
        "Design-for-FDM assistant. Load one part (STL), then analyse printability, orientation, "
        "strength and design changes. Directions ('up') are unit vectors in the part's own coordinates "
        "that will point up on the printer. Faces for loads come from list_faces. Strength results are "
        "rough indications: aim for a safety factor of 2 or more. Explain findings to the user in plain language."
    ),
)


def _profile(printer: str, material: str, nozzle: str, goal: str = "balanced", use_temp_c: float | None = None,
             constant_load: bool = False) -> dict:
    return {"printer": printer, "material": material, "nozzle": nozzle, "goal": goal, "use_temp_c": use_temp_c, "constant_load": constant_load}


# ---------- file access ----------
# The agent passes paths; these keep it to part / G-code / project files and, when the user asks
# for it, to one folder, and stop it from silently replacing a file the user already had.
PARTS = (".stl", ".3mf")
GCODE = (".gcode", ".bgcode", ".gco", ".g", ".3mf")
PROJECT = (".json",)
_written: set[Path] = set()  # files this server wrote: replacing those again is the normal loop


def _folder() -> Path | None:
    value = os.environ.get("FDM_DFM_FOLDER")
    return Path(value).expanduser().resolve() if value else None


def _path(path: str, kinds: tuple[str, ...], what: str) -> Path:
    p = Path(path).expanduser().resolve()
    if p.suffix.lower() not in kinds:
        raise ValueError(f"The {what} must end in {' or '.join(kinds)}: {p.name}")
    root = _folder()
    if root and not p.is_relative_to(root):
        raise ValueError(f"This server may only use files inside {root} (set with --folder / FDM_DFM_FOLDER)")
    return p


def _in(path: str, kinds: tuple[str, ...], what: str = "file") -> Path:
    """A file to read: right kind, inside the allowed folder."""
    return _path(path, kinds, what)


def _out(path: str, kinds: tuple[str, ...], what: str = "output file") -> Path:
    """A file to write: right kind, inside the allowed folder, and not someone's existing file."""
    p = _path(path, kinds, what)
    if p.exists() and p not in _written and os.environ.get("FDM_DFM_OVERWRITE") != "1":
        raise ValueError(f"{p} already exists: pick another name (or ask the user, who can allow "
                         "replacing files with FDM_DFM_OVERWRITE=1)")
    _written.add(p)
    return p


def _clean(value):
    """Drop binary payloads (meant for the 3D viewer) from results."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if not isinstance(v, (bytes, bytearray))}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


@server.tool()
def list_presets() -> dict:
    """Available printers, materials and nozzles (ids to pass to other tools)."""
    p = api.get_presets()
    return {
        "printers": {k: v["name"] for k, v in p["printers"].items()},
        "materials": {k: v["name"] for k, v in p["materials"].items()},
        "nozzles": list(p["nozzles"]),
    }


@server.tool()
def load_part(path: str) -> dict:
    """Load an STL or 3MF file (millimetres). Files with several bodies load the largest; the result lists
    them all (``bodies``) and ``unit_hint`` warns about parts exported in inches or metres.
    ``kind``: "cad" or "organic" (a scan, sculpt or figure); organic parts start with the checks that
    assume CAD intent off (``cad_checks``, see set_cad_checks). Replaces any previously loaded part."""
    p = _in(path, PARTS, "part file")
    return _clean(api.load(p.read_bytes(), p.name))


@server.tool()
def set_cad_checks(on: bool) -> dict:
    """Turn the checks that assume CAD intent on or off: holes, gaps between moving parts, pins, raised or
    engraved lettering, detail in the first layer and detected features. Off by itself for organic parts
    (``kind`` from load_part); turn it on when a CAD part was taken for a sculpt."""
    return _clean(api.set_cad_checks(on))


@server.tool()
def select_body(index: int) -> dict:
    """Switch to another body of a multi-body file (index into ``bodies`` from load_part)."""
    return _clean(api.select_body(index))


@server.tool()
def scale_part(factor: float) -> dict:
    """Rescale the loaded part, e.g. 25.4 for a part exported in inches."""
    return _clean(api.scale(factor))


@server.tool()
def find_orientations(
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    loads: list[dict] | None = None,
    faces: dict[str, list[int] | str] | None = None,
) -> dict:
    """Rank print orientations. With loads (see check_strength), strength is included in the ranking.
    ``faces`` marks faces (ids from list_faces) the user cares about: {"clean": [...] no support marks,
    "bed": [...] on the bed, "vertical": [...] upright, e.g. a hole that must come out round}; "clean": "visible"
    stands for the faces people see (guess_visible_faces)."""
    return _clean(api.orientations(_profile(printer, material, nozzle), loads=loads or None, faces=faces))


@server.tool()
def check_print(
    up: list[float],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    mode: str = "both",
    faces: dict[str, list[int] | str] | None = None,
    use_temp_c: float | None = None,
) -> dict:
    """Printability findings, rough print time/filament and recommended slicer settings for one orientation.
    mode: 'print' (can't change the model), 'design' (can't change slicer settings) or 'both'.
    ``faces`` as in find_orientations: support on a "clean" face is reported as a problem.
    use_temp_c: hottest the part gets in use (warns near the material's heat limit)."""
    return _clean(api.check(up, _profile(printer, material, nozzle, use_temp_c=use_temp_c), mode, faces))


@server.tool()
def list_faces() -> list[dict]:
    """Faces (regions) of the part with id, kind (flat / cylinder / hole / curved), area_mm2,
    normal, centroid and hole_diameter (on holes) — use ids for loads."""
    return api.regions()["regions"]


@server.tool()
def guess_visible_faces() -> dict:
    """The faces people will see, guessed: the outer ones (on the part's convex hull), so hole walls, pockets and
    slots are left out. ``regions``: face ids (as list_faces), ``share``: their part of the surface. For a part that
    should look good, keep support off them: ``faces={"clean": "visible"}`` in optimize_print / check_print, or
    mark the one face that matters as {"clean": [id]}."""
    return api.visible_faces()


@server.tool()
def list_round_features(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Round holes and pegs the user can set a fit on: region id, kind (hole / peg), diameter, axis, centre, the
    regions of the same size (``same``), the fit or fastener already set, and ``printed_mm``: the size it comes
    out at on this printer (measured with the fit test, or typical). ``tolerance``: the fit gaps in use. Then
    ``set_fit`` / ``set_fastener`` on a region, and ``suggest_design_changes`` offers the resize."""
    return _clean(api.round_features(up, _profile(printer, material, nozzle)))


@server.tool()
def list_edges(radius_mm: float = 2.0) -> dict:
    """Sharp outer feature edges (``feature_edges``) and inside corners (``concave_edges``) of the part.
    Each entry has ``id``, ``closed``, ``length_mm``, ``midpoint``, ``normal``, ``regions``, ``points``
    (sampled along the polyline) and ``radius`` mm. Pass ``{"points": e["points"], "radius": e["radius"],
    "kind": "fixed" | "force", ...}`` (or ``{"edge": e["id"], "edge_kind": "feature" | "concave", ...}``)
    directly to check_strength."""
    import numpy as np

    from .regions import EDGE_BAND_RADIUS, sample_polyline, unpack_polylines

    r = api.regions()
    rad = float(radius_mm) if radius_mm > 0 else EDGE_BAND_RADIUS

    def pack(group: dict) -> list[dict]:
        lines = unpack_polylines(group)
        return [
            {**meta, "points": np.round(sample_polyline(pts, 0.75 * rad), 3).tolist(), "radius": rad}
            for meta, pts in zip(group["meta"], lines)
        ]

    return {
        "feature_edges": pack(r["feature_edges"]),
        "concave_edges": pack(r["concave_edges"]),
    }


@server.tool()
def check_strength(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    walls: int | None = None,
    infill: float | None = None,
    top: int | None = None,
    bottom: int | None = None,
    fine: bool = False,
    use_temp_c: float | None = None,
    constant_load: bool = False,
    zones: list[dict] | None = None,
) -> dict:
    """Rough strength check. use_temp_c: hottest the part gets in use (weaker when warm, soft near the
    material's heat limit); constant_load: the load stays on (uses the room-temperature creep test or a ×3 target).
    fine=True: a finer grid (slower); compare with the normal one to see how
    far to trust the answer. walls (lines), infill (0–1), top/bottom (solid layers): how it is
    printed; omitted = the goal's usual settings. loads: [{"region": id, "kind": "fixed", "hold": "clamped"|"resting"|"screw"},
    {"region": id, "kind": "force", "kg": 5, "direction": "push"|"pull"|"down"|[x,y,z], "case": 1}].
    Forces with different ``case`` numbers are separate situations; the weakest decides (all listed in ``cases``).
    Instead of "region", a load can sit on a spot: "point": [x, y, z] (part coordinates) with "radius" mm
    (default 3) — for an edge, a corner or part of a big face — on an area/edge band: "points": [[x, y, z], …] with
    "radius" (everything within it of any point, like the web app's brush or list_edges), or directly on a
    list_edges entry: "edge": id, "edge_kind": "feature" | "concave" (with optional "radius").
    ``zones``: stronger areas (add_zone, or optimise_strength's ``zoned``) printed with their own walls / infill.
    Returns safety factor, verdict and failure mode ('layers' = layers separate, 'material' = plastic yields)."""
    return _clean(api.strength(up, loads, _profile(printer, material, nozzle, use_temp_c=use_temp_c, constant_load=constant_load),
                               walls, infill, top, bottom, fine, zones=zones))


@server.tool()
def check_dynamics(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    drop_mm: float = 0.0,
    mounted_kg: float = 0.0,
    walls: int | None = None,
    infill: float | None = None,
    top: int | None = None,
    bottom: int | None = None,
    zones: list[dict] | None = None,
) -> dict:
    """Vibration and knocks (simplified). frequency_hz: how fast the part swings as held — 20–200 Hz is
    where motors, fans and printers shake, so it may resonate; drop_mm: the load falls this far onto the
    part (impact_factor / impact_safety: how many times harder than held still and the safety factor then, for a hard
    object on a part screwed into wood; *_soft: for something soft; thresholds.yaml "drop");
    mounted_kg: something fixed on the loaded face that swings with it. loads, walls, infill, top, bottom
    and zones as in check_strength."""
    r = api.dynamics(up, loads, _profile(printer, material, nozzle), drop_mm, mounted_kg, True, walls, infill, top, bottom, zones)
    return _clean({k: v for k, v in r.items() if not isinstance(v, bytes)})


@server.tool()
def detailed_strength(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    gcode_path: str | None = None,
    settings: dict[str, str] | None = None,
    fine: bool = False,
    heat: bool = False,
) -> dict:
    """Strength from the real sliced print: the plastic really in each spot (walls, solid layers, infill)
    and which way the printed lines run — lines pulled apart sideways are a third way to break ('lines').
    Uses ``gcode_path`` (sliced from our 3MF in this orientation), or slices with the installed OrcaSlicer
    (our recommended settings, or ``settings`` overrides; tens of seconds). loads as in check_strength.
    Without ``heat`` it is the ideal print: the material's usual layer bond everywhere. ``heat`` (the complete
    check, slower) adds the heat simulation; its estimates change the safety only once the material's heat
    model is tuned (the sag and snap tests, ``heat_tuning``): then ``heat`` in the result compares the safety
    with the same print bonded as usual. Not tuned (``heat.applied`` false), the safety stays the ideal one
    and ``heat`` names the cold joint that would matter, as a rough estimate to mention, not a result."""
    prof = _profile(printer, material, nozzle)
    if gcode_path:
        text = _in(gcode_path, GCODE, "G-code file").read_text(errors="replace")
        sliced = None
    else:
        sliced = _slice(up, printer, material, nozzle, settings, keep_gcode=True)
        text = sliced["orcaslicer"].pop("gcode")
    out = {"gcode": api.load_gcode(text, up, prof), **_clean(api.strength(up, loads, prof, fine=fine, detailed=True, heat=heat))}
    if sliced:
        out["slicer_settings"] = sliced["settings"]
    return out


@server.tool()
def material_advice(
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    use_temp_c: float | None = None,
    outdoors: bool = False,
    flexible: bool = False,
    up: list[float] | None = None,
    loads: list[dict] | None = None,
) -> list[dict]:
    """Which material to print it in: each one rated good / with care / not suitable with reasons —
    heat where it's used, sunlight, flexible or not, what the printer can print, and with ``up`` and
    ``loads`` (as in check_strength) the safety factor for the load. Best (and easiest) first."""
    return api.material_advice(_profile(printer, material, nozzle, use_temp_c=use_temp_c), up, loads, outdoors, flexible)


@server.tool()
def set_fit(region: int, up: list[float], partner_mm: float | None = None, fit: str = "sliding", material: str = "pla") -> dict:
    """Say what goes into a round hole (or what a round post goes into): the mating part's diameter in mm
    and the fit: "press", "snug", "sliding" or "loose". Returns the diameter to model and why;
    suggest_design_changes then offers the resize. partner_mm None forgets it. Region ids from list_faces."""
    return api.set_fit(region, up, partner_mm, fit, {"material": material})


@server.tool()
def set_fastener(region: int, up: list[float], size: str | None = "M3", use: str = "screw", material: str = "pla",
                 nozzle: str = "0.4") -> dict:
    """Say what fastens into a round hole: size "M2"–"M6" and use: "screw" (cut straight into the plastic),
    "insert" (heat-set insert), "nut_top" (bolt, nut in a hex pocket at the upper end), "nut_side" (nut pushed
    in through a slot from the side) or "bolt" (clearance hole). Returns the hole size, depth, wall and pocket
    to model, and the walls to print if the design can't change; suggest_design_changes then offers the
    resize, a boss and the pocket or slot. size None forgets it. Region ids from list_faces."""
    return api.set_fastener(region, up, size, use, {"material": material, "nozzle": nozzle})


@server.tool()
def fastener_suggestions(up: list[float], material: str = "pla", nozzle: str = "0.4") -> dict:
    """Round holes that look like standard screw holes (within 0.3 mm of an M2–M6 pilot, clearance or insert
    size), grouped so equal holes get one question ("All four Ø2.8 mm holes: is an M3 screw going in?"),
    with the likely uses and the hole size each needs. Answer with set_fastener for each region of a group."""
    return api.fastener_suggestions(up, {"material": material, "nozzle": nozzle})

@server.tool()
def set_gap(face_a: int, face_b: int, up: list[float], partner_mm: float | None = None, fit: str = "sliding", material: str = "pla") -> dict:
    """A slot or tab between two parallel flat faces (ids from list_faces): their distance and whether
    it is a slot (empty between) or a tab (plastic between). With partner_mm (thickness of what goes in,
    or of the slot the tab goes into) and fit ("press", "snug", "sliding", "loose"): the size to model
    and why; suggest_design_changes then offers moving both faces. partner_mm None only measures."""
    return api.set_gap(face_a, face_b, up, partner_mm, fit, {"material": material})


@server.tool()
def strength_options(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    walls: int | None = None,
    infill: float | None = None,
    top: int | None = None,
    bottom: int | None = None,
) -> list[dict]:
    """Safety factor with more walls, more infill, more top/bottom layers and the strongest orientation."""
    return api.strength_options(up, loads, _profile(printer, material, nozzle), walls, infill, top, bottom)


@server.tool()
def stronger_orientation(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    walls: int | None = None,
    infill: float | None = None,
    top: int | None = None,
    bottom: int | None = None,
) -> dict:
    """Quick check whether the part holds clearly more (1.3x) lying another way: the strongest of the six square
    build directions (``up``, None if none is clearly better), its safety factor and ``current`` for ``up``."""
    return api.stronger_orientation(up, loads, _profile(printer, material, nozzle), walls, infill, top, bottom)


@server.tool()
def optimise_strength(
    up: list[float],
    loads: list[dict],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    goal: str = "balanced",
    target: float | None = None,
    zones: bool = False,
    use_temp_c: float | None = None,
    constant_load: bool = False,
) -> dict:
    """Lightest walls / top-bottom layers / infill that reach ``target`` safety (default ×2, ×3 for
    goal "strength"), for this orientation and the strongest one. Returns slicer ``settings``,
    grams, ``explanation`` and the steps tried. Takes up to a minute. ``zones=True`` also tries
    stronger zones only around the most stressed places (returned as ``zoned``, with ``zones`` to
    pass to export_3mf)."""
    return _clean(api.optimise_strength(up, loads, _profile(printer, material, nozzle, goal, use_temp_c, constant_load), target, zones))


@server.tool()
def suggest_design_changes(
    up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", params: dict | None = None,
    keep_clear: list[dict] | None = None,
) -> dict:
    """Detected holes/bosses (``rounded_edge``: a fillet in an inside corner) and suggested geometry edits
    for this orientation: teardrop holes and corner
    chamfers (cut away, ``op: cut``), 45° fills under ledges, sacrificial layers over holes that start in
    mid-air and thicker walls (added, ``op: add``).
    ``params`` sets edit sizes, e.g. {"chamfer_mm": 2, "teardrop_angle_deg": 40, "ledge_max_mm": 20,
    "wall_lines": 3}; ranges come back in the result. ``keep_clear``: boxes from place_box(kind="keep_clear");
    edits that would add plastic into one come back with ``clash``. Each edit says what it is for in ``source``:
    "finding" (``fixes``: the check finding it fixes), "request" (a size the user asked for), "strength" (the weak
    spot of the last strength check) or "other" (no finding asks for it: offer it only as an idea)."""
    return _clean(api.design(up, _profile(printer, material, nozzle), params, keep_clear))


@server.tool()
def tag_feature(region: int, tag: str | None) -> dict:
    """Confirm or correct a detected feature (region id from suggest_design_changes): "hole", "boss",
    or "none" when it isn't one (e.g. a rounded edge taken for a hole). None forgets the answer.
    Ask the user about features with confidence "low". Rejected holes get no edits and no hole findings."""
    return _clean(api.tag_feature(region, tag))


@server.tool()
def apply_design_changes(
    up: list[float],
    edit_ids: list[str],
    output_path: str,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    params: dict | None = None,
    keep_clear: list[dict] | None = None,
) -> dict:
    """Apply suggested edits (ids from suggest_design_changes, same params and keep_clear), save the modified STL and load it."""
    edits = {e["id"]: e for e in api.design(up, _profile(printer, material, nozzle), params, keep_clear)["edits"]}
    unknown = [i for i in edit_ids if i not in edits]
    if unknown:
        raise ValueError(f"Unknown edit ids: {unknown}")
    return _save_and_load_edits(api._require().mesh, [edits[i] for i in edit_ids], output_path)


@server.tool()
def export_3mf(
    up: list[float],
    output_path: str,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    settings: dict[str, str] | None = None,
    zones: list[dict] | None = None,
    slicer: str = "orca",
    fine_layers: list[dict] | None = None,
    faces: dict | None = None,
    grip: bool = False,
    copies: int = 1,
    cooling: dict | None = None,
) -> str:
    """Write the oriented part as 3MF with slicer settings (recommended ones unless overridden).
    ``grip``: fuzzy skin on the outer walls, a grippy surface for knobs and handles (grip_texture finding).
    ``copies``: that many on the plate (plan_plate says how many fit).
    ``fine_layers``: the metrics (z0, z1, layer_height) of shallow_slope_stairs findings: thinner layers there.
    ``faces`` {"clean": [region ids from list_faces]}: faces people see; the seam is kept off them.
    ``zones`` (add_zone, or optimise_strength's ``zoned``) become modifier volumes, and boxes from place_box
    (support, blocker, void) support enforcers, blockers and negative volumes; then the file is for one
    slicer: ``slicer`` "orca" (OrcaSlicer and Bambu Studio) or "prusa". ``cooling``: slower speeds per height
    and a cooling tower, {"ranges": [{"z0", "z1", "speeds": {"outer_wall" | "inner_wall" | "sparse_infill" |
    "internal_solid_infill" | "top_surface": mm/s}}], "tower": {"height", "diameter"}} (mm), for spots that stay
    too hot (heat_model); a fan change per height can't go into a slicer project."""
    prof = _profile(printer, material, nozzle)
    merged = {r["key"]: r["value"] for r in api.check(up, prof)["settings"]}
    merged.update(settings or {})
    out = _out(output_path, (".3mf",), "3MF path")
    out.write_bytes(api.export(up, prof, merged, zones, slicer, fine_layers=fine_layers, faces=faces, grip=grip, copies=copies,
                                cooling=cooling))
    return str(out)


@server.tool()
def slice_with_orcaslicer(
    up: list[float],
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    settings: dict[str, str] | None = None,
) -> dict:
    """Slice for real with the installed OrcaSlicer (its own printer/process/filament profiles plus our
    recommended settings, or ``settings`` overrides). Returns OrcaSlicer's print time, filament use and
    layer count next to our quick estimate. Slow (tens of seconds) — use it to confirm a final choice."""
    return _slice(up, printer, material, nozzle, settings)


def _slice(up, printer: str, material: str, nozzle: str, settings: dict | None, keep_gcode: bool = False,
           cooling_slowdown: bool = True, goal: str = "balanced") -> dict:
    from .profile import Profile, presets
    from .slicer_cli import find_orca, pick_profiles, slice_3mf, without_cooling_slowdown

    orca = find_orca()
    if orca is None:
        raise RuntimeError("OrcaSlicer not found. Install it, or set ORCA_SLICER to its executable.")
    prof = _profile(printer, material, nozzle, goal)
    result = api.check(up, prof)
    merged = {r["key"]: r["value"] for r in result["settings"]}
    merged.update(settings or {})
    p = Profile.from_dict(prof)
    base_material = presets()["materials"][material].get("based_on", material)  # the user's own presets name one
    matched = pick_profiles(orca, presets()["printers"][printer]["name"], nozzle, base_material, float(merged.get("layer_height", p.layer_height)))
    used = matched if cooling_slowdown else without_cooling_slowdown(matched)
    sliced = slice_3mf(api.export(up, prof, merged), used, orca, keep_gcode=keep_gcode)
    if "filament_cm3" in sliced:
        sliced["filament_g"] = round(sliced["filament_cm3"] * p.material["density_g_cm3"], 1)
    return {
        "orcaslicer": sliced,
        "estimate": {k: round(result["stats"][k], 1) for k in ("print_time_min", "filament_g")},
        "profiles": {k: v["name"] for k, v in matched.items()},
        "settings": merged,
    }


@server.tool()
def optimize_print_cooling(up: list[float], output_path: str, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                           goal: str = "balanced", settings: dict[str, str] | None = None, loads: list[dict] | None = None,
                           intents: list[dict] | None = None, fine: bool = True) -> dict:
    """Slice the part with the installed OrcaSlicer and write G-code with our cooling plan instead of the slicer's
    own slowdown for layer cooling: sliced with that slowdown switched off (everything else as recommended, or
    ``settings``), so its speeds are clean; then the cooling plan (fan ahead of time, slower layers or park moves
    only where spots stay too hot) on the fine heat model, written and checked like optimize_gcode_file. If the
    plan doesn't pass its checks, Orca's own G-code (with its slowdown) is written instead, and ``why`` says so.
    ``minutes`` compares Orca's own G-code, the one without the slowdown and ours by the same timing model
    (printing only; ``orca_estimate`` is the slicer's own, with its start routine). Takes a minute or more."""
    import numpy as np

    from .gcode import parse
    from .kinematics import timing

    out = _out(output_path, (".gcode",), "G-code path")  # before the slow part: a bad path fails at once
    prof = _profile(printer, material, nozzle, goal)
    own = _slice(up, printer, material, nozzle, settings, keep_gcode=True, goal=goal)["orcaslicer"]
    clean = _slice(up, printer, material, nozzle, settings, keep_gcode=True, cooling_slowdown=False, goal=goal)["orcaslicer"]
    text = clean.pop("gcode")
    api.load_gcode(text, up, prof)
    r = api.optimize_gcode(up, text.encode(), prof, loads, intents, fine)
    moving = lambda g: round(timing(parse(g)).total_s / 60, 1)
    minutes = {"orca_with_its_slowdown": moving(own["gcode"]), "without_slowdown": moving(text),
               "orca_estimate": {"with_its_slowdown": own.get("print_time_min"), "without_slowdown": clean.get("print_time_min")}}
    if r["ok"]:
        out.write_bytes(r["data"])
        api.load_gcode(own["gcode"], up, prof)  # how Orca's own slowdown does, by the same heat model
        orca_hot = int((np.frombuffer(api.heat_model(up, prof, fine, intents, loads)["window"], np.uint8) == 1).sum())
        hot = {"orca_with_its_slowdown": orca_hot, "without_slowdown": r["too_hot"][0], "with_cooling_plan": r["too_hot"][1]}
        ours, theirs = r["minutes"][1], minutes["orca_with_its_slowdown"]
        summary = (f"{ours:.1f} min against {theirs:.1f} with OrcaSlicer's own slowdown, "
                   + (f"and {hot['with_cooling_plan']} spots too hot instead of {orca_hot}." if hot["with_cooling_plan"] != orca_hot
                      else f"with the same {orca_hot} spots too hot.")
                   + (" Slower, because cooling those spots takes time." if ours > theirs and hot["with_cooling_plan"] < orca_hot else ""))
        return {"path": str(out), "source": "cooling plan", "minutes": {**minutes, "with_cooling_plan": ours},
                "spots_too_hot": hot, "changes": r["changes"], "summary": summary}
    heat = api.heat_model(up, prof, fine, intents, loads)
    if not any(f["rule"] in ("heat_too_hot", "heat_weak_bond") for f in heat["findings"]):
        out.write_text(text, encoding="utf-8")  # nothing to fix: the clean slice is fine as it is
        return {"path": str(out), "source": "no slowdown needed", "minutes": minutes,
                "why": "Every spot stays in its temperature window without the slicer's slowdown."}
    out.write_text(own["gcode"], encoding="utf-8")
    return {"path": str(out), "source": "OrcaSlicer's own", "minutes": minutes,
            "why": "The cooling plan didn't pass its checks: " + "; ".join(r["problems"])}


@server.tool()
def get_report(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", mode: str = "both") -> str:
    """Markdown report of findings, fixes and settings."""
    return api.report(up, _profile(printer, material, nozzle), mode)


@server.tool()
def write_report(output_path: str, up: list[float], loads: list[dict] | None = None, printer: str = "bambu_p1s",
                 material: str = "pla", nozzle: str = "0.4", mode: str = "both") -> dict:
    """The report a person reads, with pictures and charts: ``output_path`` ending in .html (one file that
    opens in any browser and prints to PDF) or .md (pictures saved next to it). With ``loads`` (like
    check_strength) it says whether the part holds. Give the user the path. Takes 30–60 s."""
    from . import reports

    return reports.write(str(_out(output_path, (".html", ".htm", ".md"), "report path")), up, _profile(printer, material, nozzle), loads, mode)


@server.tool()
def make_chart(kind: str, output_path: str, up: list[float], loads: list[dict] | None = None, printer: str = "bambu_p1s",
               material: str = "pla", nozzle: str = "0.4", use_temp_c: float | None = None) -> dict:
    """Chart as an SVG file for the user: "orientations" (safety factor per orientation with ``loads``, else
    the support each needs), "nozzles" (print time and filament per nozzle: two files, ``_filament`` added
    to the second name), "warping" (how hard the base curls against the longest bar that stays flat),
    "heat" (strength left vs. temperature, ``use_temp_c`` marked)."""
    from . import charts

    return {"saved": charts.write(kind, str(_out(output_path, (".svg",), "chart path")), up, _profile(printer, material, nozzle, use_temp_c=use_temp_c), loads)}


@server.tool()
def set_custom_presets(printers: dict | None = None, materials: dict | None = None) -> dict:
    """Add the user's own printers and materials (same fields as presets.yaml; a material can say
    ``based_on`` a built-in one and change only some values). Replaces earlier custom ones; their ids
    then work in every tool. Returns the full list like list_presets."""
    api.custom_presets(printers, materials)
    return list_presets()


@server.tool()
def calibration_part(kind: str, output_path: str, material: str = "pla") -> dict:
    """Save a test print for measuring the user's own material on their printer. ``kind``:
    "layer_strength", "warping", "fit", "overhang", "bridge", "sag", "snap", "temp" (a temperature tower for
    ``material``: then heat_tuning_gcode "temp" on its sliced G-code), "ironing" (save it as .3mf: each step's
    ironing flow is set in it), "support_gap" (save it as .3mf: each table's support gap is set in it), "creep"
    (a hanging weight test) or "all" (the starter test plate).
    ``how`` says what to print and measure. The measured numbers go into a custom material (set_custom_presets:
    nozzle_temp_c from the tower, ironing_flow_pct from the ironing test, support_gap_mm from the support gap
    test, or creep_readings as [minutes since loading, drop in mm from the unloaded tip] pairs with a first
    reading at one minute)."""
    r = api.calibration_part(kind, {"material": material})
    if "3mf" in r and str(output_path).lower().endswith(".3mf"):
        out = _out(output_path, (".3mf",), "3MF path")
        out.write_bytes(r["3mf"])
    else:
        out = _out(output_path, (".stl",), "STL path")
        out.write_bytes(r["stl"])
    extra = {k: r[k] for k in ("temps", "flows", "gaps", "creep_test") if k in r}
    return {"saved": str(out), "how": r["how"], **extra}


@server.tool()
def calibrate_bed_grip(longest_flat_mm: int, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Fit bed grip from the 40, 80, 120 and 160 mm warping bars. Use 0 if every bar lifted.
    Set the printer's build plate and material's bed temperature in the presets first.
    Save the returned record under its enclosure in the material's bed_grip_calibration field."""
    return api.calibrate_bed_grip(longest_flat_mm, _profile(printer, material, nozzle))


@server.tool()
def check_orientation(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Score one build direction of your choice (``up``: the part axis that points up on the printer),
    packed like the entries of find_orientations: score, support area, bed contact, height, reasons."""
    return _clean(api.orientation(up, _profile(printer, material, nozzle)))


@server.tool()
def optimize_print(
    goal: str = "balanced",
    loads: list[dict] | None = None,
    depth: str = "extended",
    printer: str = "bambu_p1s",
    nozzle: str = "0.4",
    use_temp_c: float | None = None,
    constant_load: bool = False,
    owned: list[str] | None = None,
    materials: list[str] | None = None,
    nozzles: list[str] | None = None,
    touches: list[str] | None = None,
    constraints: dict | None = None,
    change: str = "slicer",
    faces: dict | None = None,
    budget_seconds: float | None = None,
    weights: dict | None = None,
    custom: dict | None = None,
) -> dict:
    """The best 2–4 ways to print the loaded part for a goal (strong / balanced / fast / light / quality):
    orientation, material, nozzle, layer height, walls, top/bottom and infill, each checked for strength at its
    own pose. Safety targets: strong ×5, balanced ×3, fast ×2, light ×1.5 (×3 at least for a load that stays on);
    quality and no loads skip strength. ``loads`` as for check_strength. ``depth`` fast / extended / complete
    (extended can take a few minutes). ``owned``: materials the user has; ``materials`` / ``nozzles``: the only
    ones to consider; ``touches``: water, food, outdoors, abrasion, oil_fuel, solvent, skin. ``constraints``:
    hard limits (material, nozzle, layer_height, walls, top, bottom, infill, up). ``change``: slicer / design /
    both. ``faces`` as in find_orientations, or ``{"clean": "visible"}`` for the faces people see as guessed by
    guess_visible_faces (what the app does for quality): orientations with support on them rank lower. Returns
    ``options`` (with ``settings`` to pass to export_3mf), ``feasible`` and, if nothing reaches the target, ``ways_out``.
    ``budget_seconds``: stop searching after about that long and pick from what was checked (``ended_early``; run it
    again without a budget to search the rest). ``weights``: the goal's weights changed (time, plastic, support,
    orientation, strength, warp, price). ``custom``: a Custom analysis, the user's own search settings for this run
    (start from custom_analysis_defaults and change what they asked for)."""
    profile = {"printer": printer, "nozzle": nozzle, "use_temp_c": use_temp_c, "constant_load": constant_load}
    return _clean(api.optimize(goal, loads, depth, profile, owned, materials, nozzles, {"temp_c": use_temp_c, "touches": touches or []},
                               constraints, change, faces, budget_seconds, weights, custom))


@server.tool()
def quick_print(goal: str = "strong", carry: str = "unsure", printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                hold: dict | None = None, faces: dict | None = None) -> dict:
    """One good enough way to print the loaded part when the user can't or won't say what loads it (the app's Quick
    print). ``goal`` strong / quality / light / fast; ``carry`` (what it will carry): nothing / light / heavy / unsure.
    For strength it guesses holds and pushes from the shape. ``{"ask": True, "guesses": [...]}`` means the answer
    depends on where the part is held: ask the user, then call again with ``hold`` = {"guess": id}, {"regions": [face
    ids]} or {"any": True} (they don't know). Else ``option`` (``settings`` for export_3mf) and ``strength`` (None: not
    looked at; ``kept`` None: couldn't be). It is NOT a strength check: never tell the user it holds a load; for a known
    load use optimize_print. ``faces`` as in optimize_print. Run check_print on the option before exporting."""
    r = api.quick_print(goal, carry, {"printer": printer, "material": material, "nozzle": nozzle}, hold, faces)
    return _clean({k: v for k, v in r.items() if k != "result"})  # result: the same option once more, for the app's Options step


@server.tool()
def custom_analysis_defaults(goal: str = "balanced", depth: str = "complete", printer: str = "bambu_p1s", material: str = "pla",
                             nozzle: str = "0.4", change: str = "both") -> dict:
    """What optimize_print at ``depth`` would use (the app's Custom analysis starts from these): how many
    orientations it tries and refines, materials, the strength target, layer heights, local reinforcement, the
    strength grid, the goal's weights, and the allowed range of each number. Change the ones the user asks for and
    pass them as ``custom`` (and ``weights``) to optimize_print."""
    return _clean(api.search_defaults(goal, depth, _profile(printer, material, nozzle), change))


@server.tool()
def estimate_optimize_runtime(
    depth: str = "extended",
    loads: list[dict] | None = None,
    goal: str = "balanced",
    printer: str = "bambu_p1s",
    nozzle: str = "0.4",
    use_temp_c: float | None = None,
    constant_load: bool = False,
    owned: list[str] | None = None,
    materials: list[str] | None = None,
    nozzles: list[str] | None = None,
    touches: list[str] | None = None,
    constraints: dict | None = None,
    change: str = "slicer",
) -> dict:
    """Calibrated runtime estimate for optimize_print on the loaded part: ``seconds`` on this machine and
    ``browser_seconds`` (~3× slower in the browser), from triangle count, size, voxel count and candidate
    count. Runs instantaneously without solving FEA."""
    profile = {"printer": printer, "nozzle": nozzle, "use_temp_c": use_temp_c, "constant_load": constant_load}
    return _clean(api.estimate_runtime(depth, loads, profile, goal, owned, materials, nozzles,
                                       {"temp_c": use_temp_c, "touches": touches or []}, constraints, change))


@server.tool()
def compare_nozzles(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> list[dict]:
    """The same part with every nozzle size: print time, filament, problems that come with the bigger
    nozzles (``new``) and the detail each one can't print."""
    return _clean(api.compare_nozzles(up, _profile(printer, material, nozzle)))


@server.tool()
def heat_model(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", fine: bool = False,
               goal: str = "balanced", intents: list[dict] | None = None, loads: list[dict] | None = None, focus: bool = False) -> dict:
    """Heat simulation over the G-code from load_gcode: how hot each spot still is when the next layer covers it
    and how well each joint between layers bonds. ``findings``: spots that stay too hot (sag, blobs), joints too
    cold to bond well, and slowdowns for cooling that aren't needed. ``goal`` (balanced / strength / speed /
    material) moves the limits; ``intents`` = [{"kind": "cosmetic" | "dimension_critical" | "load_bearing",
    "point": [x, y, z], "radius": mm}] tightens them where they are. ``loads`` (as for check_strength) say
    where the layers must bond well; without them that is guessed from the shape (``guessed``, see
    spot_importance). ``hottest`` lists the worst spots; ``fine`` is slower and more exact; ``focus`` runs fine
    detail only around the spots that matter (a big part: nearly the fine answer there, at about the quick cost)."""
    return _clean(api.heat_model(up, _profile(printer, material, nozzle, goal), fine, intents, loads, focus))


@server.tool()
def optimize_cooling(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", goal: str = "balanced",
                     loads: list[dict] | None = None, intents: list[dict] | None = None, fine: bool = False) -> dict:
    """A cooling plan for the G-code from load_gcode: where spots stay too hot (sag, blobs) it turns the fan up
    ahead of time, slows layers or adds short park moves; where the slicer slowed layers for cooling they didn't
    need, it undoes that (faster, better bonded). Two plans, both checked with the heat simulation: ``gcode``
    (fan and speeds per layer) and ``slicer`` (slower heights and a cooling tower: pass its ``cooling`` to
    export_3mf). ``summary`` says what changes, in plain words. loads / intents as for heat_model."""
    return _clean(api.optimize_cooling(up, _profile(printer, material, nozzle, goal), loads, intents, fine))


@server.tool()
def optimize_gcode_file(up: list[float], gcode_path: str, output_path: str, printer: str = "bambu_p1s", material: str = "pla",
                        nozzle: str = "0.4", goal: str = "balanced", loads: list[dict] | None = None,
                        intents: list[dict] | None = None) -> dict:
    """Write the cooling plan (optimize_cooling's ``gcode`` plan) into a copy of a plain .gcode file: only speeds,
    part fan commands and short park moves change; the original stays as it is. The copy is read back and
    simulated first and only written when nothing got worse; else ``problems`` says why. Load the same file
    with load_gcode first."""
    src = _in(gcode_path, (".gcode", ".gco", ".g"), "G-code file")
    r = api.optimize_gcode(up, src.read_bytes(), _profile(printer, material, nozzle, goal), loads, intents)
    if not r["ok"]:
        return {"ok": False, "problems": r["problems"]}
    out = _out(output_path, (".gcode",), "G-code path")
    out.write_bytes(r.pop("data"))
    return {**_clean(r), "path": str(out)}


@server.tool()
def heat_tuning_gcode(kind: str, gcode_path: str, output_path: str, material: str = "pla") -> dict:
    """The G-code for a tuning print (calibration_part "sag", "snap" or "temp"), from the user's sliced test part: sag
    switches the slicer's slowdown for cooling off, snap steps the fan down every 8 mm, temp sets each block of the
    temperature tower to its temperature (``material``'s, as on the tower). Keep the written file: tune_heat_window
    reads it with the result (sag, snap)."""
    src = _in(gcode_path, (".gcode", ".gco", ".g"), "G-code file")
    r = api.tuning_gcode(kind, src.read_bytes(), {"material": material})
    out = _out(output_path, (".gcode",), "G-code path")
    out.write_bytes(r.pop("data"))
    return {**r, "path": str(out)}


@server.tool()
def tune_heat_window(kind: str, gcode_path: str, at_mm: float | None = None, printer: str = "bambu_p1s", material: str = "pla",
                     nozzle: str = "0.4") -> dict:
    """What a heat tuning print says, from its test G-code (heat_tuning_gcode's file): sag ``at_mm`` where the tallest
    pin first drooped (None: none did), snap ``at_mm`` below which the wall broke easily (None: it held everywhere).
    Returns the value (``sag_limit_c`` or ``min_bond``) to save with the material or pass as the profile's heat_tuning."""
    src = _in(gcode_path, (".gcode", ".gco", ".g"), "G-code file")
    return api.tune_heat(kind, src.read_bytes(), at_mm, _profile(printer, material, nozzle))


@server.tool()
def spot_importance(up: list[float], loads: list[dict] | None = None, printer: str = "bambu_p1s", material: str = "pla",
                    nozzle: str = "0.4", goal: str = "balanced", intents: list[dict] | None = None) -> dict:
    """How much each spot of the part matters for bonding between layers (weight 0.2–1), which heat_model uses
    to be strict where it counts. From ``loads`` (as for check_strength) when given, else guessed from the shape
    (``guessed``: pins, ribs and their roots, sharp inside corners, screw holes, outer walls). ``areas`` lists the
    important spots with the reason in plain words; per-spot arrays come as bytes."""
    return _clean(api.importance(up, loads, _profile(printer, material, nozzle, goal), intents))


@server.tool()
def check_warping(up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                  detailed: bool = False) -> dict:
    """Warping simulation: how hard the base wants to curl off the bed (``lift_ratio``: 1 = like the longest
    bar that stays flat for this material and printer, above 1 it likely lifts), where it lifts first
    (``lift_points_print``) and the stress left inside after cooling. ``detailed`` uses the G-code from
    load_gcode (its real layer times)."""
    return _clean(api.warping(up, _profile(printer, material, nozzle), detailed))


@server.tool()
def load_gcode(path: str, up: list[float], printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Read the G-code the part was sliced to (from our 3MF, in orientation ``up``; plain G-code or a
    ``.gcode.3mf``) and check that it is this part. Afterwards check_warping(detailed=True) uses its real
    layer times; detailed_strength does the same for strength (and can slice by itself). Also reports the
    firmware and ``slowdown_min``: minutes added by each reason the slicer printed lines slower than set
    (overhang, bridge, small_perimeter, volumetric_cap, layer_time; only layer_time is for cooling)."""
    return _clean(api.load_gcode(_in(path, GCODE, "G-code file").read_bytes(), up, _profile(printer, material, nozzle)))


@server.tool()
def add_pause_to_gcode(path: str, output_path: str, pause_heights: list[float]) -> dict:
    """Put a pause into a G-code the user sliced (plain or Bambu Studio's ``.gcode.3mf``), before the first
    layer above each height in ``pause_heights`` (``top_z`` of the pause_to_insert findings), so they can drop
    a magnet or nut in. For Bambu Studio, which ignores the pause in export_3mf's file; OrcaSlicer and
    PrusaSlicer take it from there. Saves the file to ``output_path``."""
    src = _in(path, GCODE, "G-code file")
    out = _out(output_path, GCODE, "G-code file")
    r = api.pause_gcode(src.read_bytes(), pause_heights)
    out.write_bytes(r["data"])
    return {"saved": str(out), "pauses": r["pauses"]}


@server.tool()
def audit_gcode_file(
    path: str,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    z_mm: float | None = None,
) -> dict:
    """Audit a sliced ``.gcode``, ``.bgcode``, or ``.gcode.3mf`` at ``path`` for common failure slip-ups:
    fan on layer 1, nozzle or bed temperature out of range, fast first layer, flow above hotend melt limit,
    excessive direct-drive retraction, crossing infill, zero support gap, very short layer times, and too
    few top layers. Works even without load_part. Optional ``z_mm`` inspects that layer height."""
    raw = _in(path, GCODE, "G-code file").read_bytes()
    return _clean(api.audit_gcode(raw, _profile(printer, material, nozzle), z_mm=z_mm))


@server.tool()
def inspect_failure_spot(
    up: list[float],
    point: list[float] | None = None,
    z_mm: float | None = None,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
) -> dict:
    """Inspect a failure spot (``point`` in part coordinates [x, y, z]) or print height (``z_mm`` above bed)
    on the loaded part printed with ``up`` as build direction. Returns layer number, local overhang/bridge
    angle, sideways holes, sharp base corners, sudden area jumps, thin walls, nearby check findings and
    signals that feed into diagnose_failed_print."""
    return _clean(api.inspect_spot(up, point=point, z_mm=z_mm, profile=_profile(printer, material, nozzle)))


@server.tool()
def diagnose_failed_print(
    symptom: str | None = None,
    up: list[float] | None = None,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    answers: dict[str, str] | None = None,
    point: list[float] | None = None,
    z_mm: float | None = None,
    gcode_path: str | None = None,
    render_views: bool = False,
    width: int = 640,
    height: int = 480,
) -> dict | list:
    """"My print failed": rank likely causes for ``symptom`` (None lists all 18 symptoms with their questions)
    using the printer/material setup, optional user ``answers``, optional loaded part (in orientation ``up``),
    optional failure ``point`` (part coords) or height ``z_mm`` (mm above bed), and optional sliced ``gcode_path``
    (.gcode / .bgcode / .gcode.3mf). Set ``render_views=True`` (when a part is loaded) to also receive PNG
    reference pictures of the part (on the bed, overhangs, and warping) with the failure spot/height marked
    so you can visually compare them against the user's smartphone photo."""
    import json

    prof = _profile(printer, material, nozzle)
    gcode_audit = None
    gcode_flags = None
    if gcode_path:
        gcode_audit = _clean(api.audit_gcode(_in(gcode_path, GCODE, "G-code file").read_bytes(), prof, z_mm=z_mm))
        gcode_flags = gcode_audit.get("flags")

    if symptom is None:
        return _clean(api.diagnose(None, up, prof, gcode_flags=gcode_flags))

    spot_res = None
    has_part = api._session is not None
    use_up = up if up is not None else ([0.0, 0.0, 1.0] if has_part else None)
    if has_part and (point is not None or z_mm is not None):
        spot_res = _clean(api.inspect_spot(use_up, point=point, z_mm=z_mm, profile=prof))

    result = _clean(api.diagnose(
        symptom,
        use_up,
        prof,
        answers=answers,
        spot=spot_res,
        gcode_flags=gcode_flags,
    ))
    if gcode_audit is not None:
        result["gcode_audit"] = gcode_audit

    if not render_views or not has_part or use_up is None:
        return result

    from . import render

    spot_pt = spot_res.get("point_print") if spot_res else None
    spot_h = spot_res.get("z_mm") if (spot_res and spot_pt is None) else (float(z_mm) if (z_mm is not None and spot_pt is None) else None)
    images = []
    rendered_names = []
    for view in ("bed", "overhangs", "warp"):
        try:
            data = render.picture(view, use_up, prof, width=width, height=height, spot_point=spot_pt, spot_z=spot_h)
            images.append(Image(data=data, format="png"))
            rendered_names.append(view)
        except Exception:
            continue
    result["rendered_views"] = rendered_names
    return [json.dumps(result, ensure_ascii=False), *images]


@server.tool()
def check_clearance(path: str, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The gap between the loaded part and a mating part (STL / 3MF at ``path``, exported from the same CAD
    assembly so both keep their places): the closest gap per side (negative = overlap), where, and the fit it
    gives (overlap, too tight, press, snug, sliding, loose, free) with what to leave for the next looser fit."""
    return _clean(api.clearance(_in(path, PARTS, "part file").read_bytes(), _profile(printer, material, nozzle)))


@server.tool()
def check_setup(printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", settings: dict[str, str] | None = None) -> dict:
    """Mistakes in a printer / material / nozzle choice and slicer values (``settings``, OrcaSlicer keys such as
    layer_height, support_top_z_distance, outer_wall_speed): layers too thick for the nozzle, support touching the
    part, faster than the hotend melts, PETG on smooth PEI, abrasive filament in a brass nozzle. No part needed."""
    return _clean(api.setup_check(_profile(printer, material, nozzle), settings))


@server.tool()
def printer_tolerance(printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The fit gaps in use (typical, or measured with the fit test print in My materials) and the slicer hole
    compensation that follows from them (None until the fit test is measured)."""
    return _clean(api.tolerance(_profile(printer, material, nozzle)))


@server.tool()
def heat_curve(material: str = "pla", use_temp_c: float | None = None) -> dict:
    """How much of its strength a material keeps from −20 °C to past its heat limit (``temps_c`` with
    ``share_pct``), where it gets brittle (``cold_c``) or soft (``soft_c``), and a plain sentence for
    ``use_temp_c``. No part needed."""
    return _clean(api.heat_curve({"material": material}, use_temp_c))


@server.tool()
def box_heat(power_w: float, ambient_c: float = 25.0, cooling: str = "closed", point: list[float] | None = None,
             face: int | None = None, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The loaded part as a box for electronics using ``power_w`` watts in a room at ``ambient_c``: the air
    temperature inside and whether the plastic stays below where it goes soft. ``cooling``: "closed" or
    "fan" (vents land in between). Where the electronics sit: ``point`` (part coordinates, mm) or
    ``face`` (a triangle index; they sit just inside it); default the middle. ``wall_max_c`` and
    ``hottest_point`` say which wall gets warmest."""
    return _clean(api.box_heat(power_w, ambient_c, cooling, _profile(printer, material, nozzle), point, face))


@server.tool()
def add_zone(up: list[float], region: int | None = None, point: list[float] | None = None, margin: float = 3.0,
             walls: int | None = None, infill: float | None = None, shape: str | None = None,
             printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """A "strong in one area" zone: an upright box (or "cylinder" / "ball" ``shape``) around a face
    (``region`` from list_faces) or a spot (``point``, part coordinates), ``margin`` mm bigger, printed
    with more walls and denser infill (default two more walls and 40 %). Pass returned zones as
    ``zones`` to strength_variant or export_3mf."""
    return _clean(api.zone_at(up, region, point, margin, walls, infill, _profile(printer, material, nozzle), shape))


@server.tool()
def place_box(up: list[float], kind: str, region: int | None = None, point: list[float] | None = None,
              point2: list[float] | None = None, margin: float | None = None, shape: str = "box",
              printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """An advanced design box around a face (``region``), a spot (``point``) or between two spots
    (``point`` and ``point2``, part coordinates). ``kind``: "support" / "blocker" (force or forbid
    supports there), "void" (a hidden gap the slicer prints walls round), "keep_clear" (space that must
    stay empty: pass it in ``keep_clear`` to suggest_design_changes), "add_solid" / "cut_solid" (plastic
    to add or cut: apply_blocks). Returns the box and plain notes on what it does here."""
    return _clean(api.volume_at(up, kind, region, point, point2, margin, _profile(printer, material, nozzle), shape))


@server.tool()
def move_box(up: list[float], box: dict, by: list[float], printer: str = "bambu_p1s", material: str = "pla",
             nozzle: str = "0.4") -> dict:
    """A box from place_box moved by ``by`` mm (part coordinates), same size, with new notes."""
    return _clean(api.volume_move(up, box, by, _profile(printer, material, nozzle)))


@server.tool()
def apply_blocks(up: list[float], boxes: list[dict], output_path: str) -> dict:
    """Join the "add_solid" boxes onto the part and cut the "cut_solid" ones out of it (boxes from
    place_box with the same ``up``), save the changed STL and load it as the part."""
    edits = api.volume_solid(up, boxes)
    if not edits:
        raise ValueError('No "add_solid" or "cut_solid" boxes given')
    return _save_and_load_edits(api._require().mesh, edits, output_path)


@server.tool()
def snap_model(path: str, point: list[float], normal: list[float], output_path: str, spin_deg: float = 0.0) -> dict:
    """Put another model (STL / 3MF at ``path``) onto the part: its biggest flat face goes flat onto the
    part's face at ``point`` (part coordinates; ``normal`` points out of the part, e.g. that face's normal
    from list_faces), centred there and turned ``spin_deg``. Joined into one part, saved as STL and loaded."""
    src = _in(path, PARTS, "model file")
    edit = api.snap_model(src.read_bytes(), point, normal, spin_deg, src.stem)
    return {"placed": edit["description"], **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def strength_variant(
    up: list[float],
    loads: list[dict],
    variant_path: str,
    printer: str = "bambu_p1s",
    material: str = "pla",
    nozzle: str = "0.4",
    walls: int | None = None,
    infill: float | None = None,
    top: int | None = None,
    bottom: int | None = None,
    zones: list[dict] | None = None,
) -> dict:
    """Strength of a changed copy of the part (STL / 3MF at ``variant_path``) without replacing the loaded
    one: for comparing design ideas. Loads move to the matching faces of the copy. Returns the safety
    factor, verdict and how much plastic the change adds (``added_g``). loads as in check_strength."""
    data = _in(variant_path, PARTS, "part file").read_bytes()
    return _clean(api.strength_variant(up, loads, data, _profile(printer, material, nozzle), walls, infill, top, bottom, zones))


@server.tool()
def expert_settings() -> dict:
    """Every number the checks use (analysis grids and all thresholds), grouped, each with its default,
    the value in use, its range and the note on what it does and where it comes from."""
    return api.expert_settings()


@server.tool()
def set_expert_settings(values: dict[str, float]) -> dict:
    """Change numbers from expert_settings by ``path``, e.g. {"analysis.strength_voxels": 20000}.
    Values not given go back to their defaults. Only for users who know why they change them."""
    return api.set_expert(values)


@server.tool()
def render_image(view: str, up: list[float], output_path: str, loads: list[dict] | None = None, finding: int = 0,
                 other_path: str | None = None, width: int = 800, height: int = 600, printer: str = "bambu_p1s",
                 material: str = "pla", nozzle: str = "0.4") -> list:
    """PNG picture of the loaded part printed with ``up`` as the build direction, saved to ``output_path`` and
    returned so you can see it. ``view``: "bed" (on the bed), "overhangs" (seen from below; red needs
    support, amber borderline, green on the bed), "problem" (finding number ``finding`` from check_print,
    its area in red), "stress" (needs ``loads`` like check_strength; blue little stress, red close to
    breaking, blue faces held, purple arrows the forces), "warp" (curled shape after cooling,
    exaggerated), "compare" (``other_path``, an earlier STL / 3MF, on the left, the loaded part on the
    right). Takes 1–8 s."""
    from . import render

    other = _in(other_path, PARTS, "part file").read_bytes() if other_path else None
    data = render.picture(view, up, _profile(printer, material, nozzle), loads, finding, other, width, height)
    out = _out(output_path, (".png",), "picture path")
    out.write_bytes(data)
    return [f"saved {out}", Image(data=data, format="png")]


@server.tool()
def save_project(output_path: str, up: list[float], loads: list[dict] | None = None, faces: dict[str, list[int]] | None = None,
                 zones: list[dict] | None = None, boxes: list[dict] | None = None, settings: dict[str, str] | None = None,
                 printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4", goal: str = "balanced",
                 use_temp_c: float | None = None, mode: str = "both") -> dict:
    """Save the loaded part (as it is now, after scaling and design changes) with the build direction,
    loads, marked ``faces``, ``zones`` (add_zone / optimise_strength), ``boxes`` (place_box) and slicer
    ``settings`` as a project file (.json). The user opens it in the web app (drop it in, or "Open")
    and sees in 3D what you did; projects saved there open with open_project. Holes, screws and slots sized
    with set_fit / set_fastener / set_gap are saved with it."""
    import numpy as np

    from . import project

    s = api._require()
    regions = np.frombuffer(api.regions()["face_regions"], "<u4")  # same face ids after reloading
    text = project.dump(s.name, to_binary_stl(s.mesh), regions.tolist(), profile=_profile(printer, material, nozzle, goal, use_temp_c),
                        mode=mode, up=[float(v) for v in up], loads=loads, faces=faces, zones=zones, volumes=boxes, settings=settings,
                        holes=api.holes_state())
    out = _out(output_path, PROJECT, "project path")
    out.write_text(text, encoding="utf-8")
    return {"saved": str(out)}


@server.tool()
def open_project(path: str) -> dict:
    """Open a project file (from the web app's "Save project" or save_project): loads the part and returns
    what was set: ``profile`` (printer, material, nozzle, goal), ``up``, ``loads``, ``faces``, ``zones``,
    ``volumes`` (pass as boxes / keep_clear), ``settings``. Use them in the next calls. Holes, screws and
    slots sized in it are sized again (``holes_sized``: how many; design_changes then offers them)."""
    from . import project

    p = project.read(_in(path, PROJECT, "project file").read_bytes())
    info = _clean(api.load(p.pop("stl"), p.pop("name"), p.pop("face_ids")))
    holes = p.pop("holes", None)
    if holes and p.get("up"):
        r = api.restore_holes(holes, p["up"], p.get("profile"))
        p["holes_sized"] = len(r["fits"]) + len(r["fasteners"]) + len(r["gaps"])
    return {**p, "part": info}


@server.tool()
def suggest_lighter_shape(up: list[float], loads: list[dict], output_path: str, keep: float = 0.4, fine: bool = False,
                          printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Topology optimisation: a lighter shape that keeps only ``keep`` (0.15–0.9, default 0.4) of the plastic,
    where ``loads`` (as in check_strength) run through the part. Saves it as a blocky STL at ``output_path``
    for the user to redesign the part from in CAD (not a finished part; it only removes plastic). Compares
    the plastic and the safety factor (both printed solid) with the whole part. ~10–30 s, ``fine`` ~4× longer."""
    r = api.topology(up, loads, _profile(printer, material, nozzle), keep, fine)
    out = _out(output_path, (".stl",), "STL path")
    out.write_bytes(r["stl"])
    return {"saved": str(out), **_clean(r)}


@server.tool()
def plan_plate(up: list[float], copies: int | None = None, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """Several copies of the loaded part on one plate, printed ``up``: how many fit (``most``), where ``copies`` of
    them go (offsets from the bed's centre; all that fit when None), the plate's print time and plastic (one
    part's from the check, times the copies, rough), and what printing them all at once or one after another
    means. export_3mf(copies=...) writes them into the 3MF."""
    prof = _profile(printer, material, nozzle)
    plan = api.plate(up, prof, copies)
    stats = api.check(up, prof)["stats"]
    one_min, one_g = stats.get("print_time_min"), stats.get("total_g", stats.get("filament_g"))
    if one_min is not None:
        plan["plate_time_min"] = round(one_min * plan["copies"])
    if one_g is not None:
        plan["plate_grams"] = round(one_g * plan["copies"], 1)
    return plan


@server.tool()
def split_part(output_folder: str, joint: str = "pins", purpose: str = "fit", printer: str = "bambu_p1s", material: str = "pla",
               nozzle: str = "0.4", loads: list[dict] | None = None, plane: dict | None = None) -> dict:
    """Cut a part that is too big for the printer flat into pieces that fit, with holes for alignment pins
    (``joint`` "pins") or a sliding dovetail ("dovetail"). Saves piece_1.stl, piece_2.stl, … (and pin.stl:
    print that many pins, standing up) into ``output_folder`` and says where it cut and how to put the pieces
    together. ``purpose`` "supports": cut a part that fits so each piece needs much less support (errors when no
    cut helps); "strength" (with ``loads`` as for check_strength): cut so each piece prints with its layers along its own
    load and together they hold clearly more (errors when no cut does); "placed" (with ``plane``: {axis, at?, point?, angle?}):
    cut along a plane you choose (across x/y/z or turned, e.g. 45°). ``rotations``: how to turn each piece to print
    it. The loaded part stays as it was."""
    from .booleans import apply_edits
    from .mesh import Mesh
    import numpy as np

    plan = api.split(_profile(printer, material, nozzle), joint, purpose, loads, plane)
    folder = Path(output_folder).expanduser().resolve()
    paths = [_out(str(folder / f"piece_{i}.stl"), (".stl",), "piece") for i in range(1, len(plan["pieces"]) + 1)]
    pin = _out(str(folder / "pin.stl"), (".stl",), "pin")
    folder.mkdir(parents=True, exist_ok=True)
    part = api._require().mesh
    saved = []
    for out, piece in zip(paths, plan["pieces"]):
        edits = [{**e, "mesh": np.frombuffer(e["mesh"], "<f4").reshape(-1, 3, 3)} for e in piece["edits"]]
        out.write_bytes(to_binary_stl(apply_edits(part, edits, check=False)))  # cutting it apart is the point
        saved.append(str(out))
    if plan["pin"]["count"]:
        pin.write_bytes(to_binary_stl(Mesh(np.frombuffer(plan["pin"]["stl_triangles"], "<f4").reshape(-1, 3, 3))))
        saved.append(str(pin))
    return {"saved": saved, "cuts_mm": plan["cuts"], "joint": plan["joint"], "pins": plan["pin"]["count"],
            "rotations": [p["rotation"] for p in plan["pieces"]], "explanation": plan["explanation"]}


@server.tool()
def round_edge(point: list[float], output_path: str, up: list[float], size: float = 1.0, shape: str = "round",
               printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Round / chamfer: a round (``shape`` "round") or 45° chamfer ("chamfer") of ``size`` mm on
    the sharp edge nearest ``point`` (part coordinates, within 3 mm), along that one edge line. An inside corner gets
    plastic added (stronger), an outside edge is cut back; with build direction ``up`` a round that would hang over
    becomes a chamfer and ``description`` says so. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_edge(point, up, size, shape, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_strength_gaps(points: list[list[float]], output_path: str, up: list[float], normals: list[list[float]] | None = None,
                      row: bool = False, size: float = 0.6, shape: str = "pins",
                      printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Strength gaps: thin hidden pin holes (``shape`` "pins") or wall-like slits (``shape``
    "slots") of width ``size`` mm (0.6 mm default, or 0.2 mm for Slant 3D's fused-wall gaps) inside the part at
    ``points`` (spots on its surface, part coordinates; ``normals`` their faces' outward normals, e.g. from list_faces),
    or with ``row`` / "slots" along the line from the first point to the second. The slicer prints walls round each gap,
    so the part gets solid ribs there (stronger without changing its outside). Spots where the part is too thin come
    back in ``refused``. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_gaps(points, up, normals, _profile(printer, material, nozzle), row, size, shape)
    return {"made": edit["title"], "description": edit["description"], "refused": edit.get("refused", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_text(point: list[float], text: str, output_path: str, up: list[float], mode: str = "engrave", height: float = 8.0,
             depth: float | None = None, stroke: float | None = None, angle: float = 0.0, printer: str = "bambu_p1s",
             material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Text: ``text`` engraved into ("engrave") or raised on ("emboss") the flat face at
    ``point`` (part coordinates), capitals ``height`` mm tall, turned ``angle`` degrees, in a single-stroke font
    (A–Z, 0–9, common signs). ``depth`` and ``stroke`` (line width, mm) left out follow the nozzle and layer height.
    ``warnings`` says in plain words what would print badly (too thin, too shallow, over the face's edge, missing
    characters): pass them on. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_text(point, up, text, mode, height, depth, stroke, angle, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def fill_under_ledge(point: list[float], output_path: str, up: list[float], angle: float = 45.0, printer: str = "bambu_p1s",
                     material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode 45° fill: fill under the flat face looking down at ``point`` (part coordinates; a ledge,
    an undercut's lip, a roof) with a slope ``angle`` degrees from vertical (30–60), so it prints without support in
    build direction ``up``. A bridge or pocket roof gets a pointed roof from both sides; a ledge too low for the whole
    slope is filled down to the bed. ``warnings`` in plain words: pass them on. Saved as STL at ``output_path`` and
    loaded as the part."""
    edit = api.hand_ledge(point, up, angle, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_fastener_hole(point: list[float], output_path: str, up: list[float], size: str = "M3", kind: str = "insert",
                      depth: float | None = None, boss: bool = True, printer: str = "bambu_p1s", material: str = "pla",
                      nozzle: str = "0.4", pattern: dict | None = None) -> dict:
    """The app's Tools mode screw hole: a hole for a fastener at ``point`` (part coordinates, on a flat face), straight
    into the part. ``kind``: "screw" (pilot hole the screw cuts its thread in), "insert" (heat-set insert), "bolt"
    (clearance hole through) or "nut" (bolt hole through with a hexagonal nut pocket at this face); ``size`` M2, M2.5,
    M3, M4, M5 or M6. ``depth`` (screw / insert) overrides the depth they need; ``boss`` adds a round boss on the back
    where the part is too thin. Optional ``pattern`` (row, grid, corners, circle) places N copies in one edit.
    ``warnings`` in plain words: pass them on. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_hole(point, up, size, kind, depth, boss, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def shape_hole_top(point: list[float], output_path: str, up: list[float], shape: str = "teardrop") -> dict:
    """The app's Tools mode Teardrop: the sideways round hole clicked at ``point`` (part coordinates, on its wall) gets
    a top that prints without support in build direction ``up``: ``shape`` "teardrop" (a 90° point) or "flat" (a flat
    roof 0.4 mm above the circle, keeps the hole nearly round). Saved as STL at ``output_path`` and loaded as the
    part."""
    edit = api.hand_roof(point, up, shape)
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_gussets(point: list[float], output_path: str, up: list[float], size: float = 8.0, thickness: float | None = None,
                count: int = 3, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Gussets: ``count`` triangular gussets spread along the inside corner nearest ``point``
    (part coordinates), reaching ``size`` mm along both faces, ``thickness`` mm thick (default 60 % of the wall, at
    least 2 lines). Their sloped face is kept within the material's overhang in build direction ``up``; an upright
    corner is refused (the plates would hang in the air). ``warnings`` in plain words. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_gussets(point, up, size, thickness, count, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}



@server.tool()
def add_mouse_ears(point: list[float], output_path: str, up: list[float], diameter: float = 10.0, layers: int = 1,
                   every: bool = False, printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Mouse ears: thin round pads ``diameter`` mm across and ``layers`` layers thick on the bed,
    centred on the sharp first-layer corner nearest ``point`` (part coordinates) for build direction ``up``, or on all
    of them with ``every``. They keep the corners from lifting (warping) and snap off after printing. ``warnings`` in
    plain words. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_ears(point, up, diameter, layers, every, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_counterbore_bridge(point: list[float], output_path: str, up: list[float], kind: str = "steps",
                           printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Counterbore bridge: adds bridge layers inside the wide bore of the downward-facing
    stepped hole, hex nut pocket, or side nut slot at ``point`` (part coordinates) for build direction ``up``, so its
    overhanging ceiling prints without support. ``kind`` is "steps" (two perpendicular 1-layer bridge steps, no
    clean-up) or "cover" (a 1-layer sacrificial layer across the small hole, drill out after printing). ``warnings`` in
    plain words. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_bridge(point, up, kind, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_magnet_pocket(point: list[float], output_path: str, up: list[float], diameter: float = 6.0, height: float = 2.0,
                      kind: str = "open", printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                      pattern: dict | None = None) -> dict:
    """The app's Tools mode Magnet pocket: cuts a pocket for a disc magnet (``diameter`` × ``height`` mm, with press-fit
    clearance) at the flat face ``point`` (part coordinates) for build direction ``up``. ``kind`` is "open" (open to
    that face), "closed" (hidden inside the part below a few roof layers; returns ``pause_layer`` and ``pause_z_mm`` for
    dropping the magnet in mid-print) or "slot" (a rectangular-ended slot from the nearest side with two small retention
    bumps). Optional ``pattern`` (row, grid, corners, circle) places N copies in one edit. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_magnet(point, up, diameter, height, kind, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    for k in ("pause_layer", "pause_z_mm", "top_z_mm", "slot_length_mm", "pattern_points"):
        if k in edit:
            out[k] = edit[k]
    return out


@server.tool()
def add_snap_clip(point: list[float], output_path: str, up: list[float], kind: str = "clip", length: float = 12.0,
                  thickness: float = 1.5, width: float = 6.0, hook: float = 1.0,
                  printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                  pattern: dict | None = None) -> dict:
    """The app's Tools mode Snap-fit clip: adds a cantilever clip lying flat along the bed (``kind="clip"``) or cuts
    the matching catch window/notch with 0.5 mm clearance (``kind="catch"``) on the vertical side face at ``point``
    (part coordinates) for build direction ``up``. Optional ``pattern`` places N copies in one edit. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_clip(point, up, kind, length, thickness, width, hook, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def add_living_hinge(point: list[float], output_path: str, up: list[float], gap: float = 1.5, direction: str = "auto",
                     printer: str = "bambu_p1s", material: str = "petg", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Living hinge: cuts a ``gap`` mm fold slot through a flat part lying on the bed along the
    line through ``point`` (part coordinates) for build direction ``up``, leaving a 2-layer flat strip on the bed so
    the lid folds cleanly. Only offered for PETG, nylon or TPU (refuses PLA and other brittle materials with why).
    ``direction`` is "auto" (across the shorter span), "x", or "y". Saved as STL at ``output_path`` and loaded as
    the part."""
    edit = api.hand_hinge(point, up, gap, direction, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "strip_mm": edit["strip_mm"], "span_mm": edit["span_mm"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_nut_slot(point: list[float], output_path: str, up: list[float], size: str = "M3", depth: float | None = None,
                 printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                 pattern: dict | None = None) -> dict:
    """The app's Tools mode Side nut slot: cuts a bolt clearance through-hole at ``point`` (part coordinates, on a
    flat face) and a captive hex nut slot entering from the nearest side edge partway down the bolt axis. Optional
    ``pattern`` places N copies in one edit. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_nut_slot(point, up, size, depth, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "slot_width_mm": edit["slot_width_mm"], "slot_height_mm": edit["slot_height_mm"],
           "depth_mm": edit["depth_mm"], "reach_mm": edit["reach_mm"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def add_foot_chamfer(output_path: str, up: list[float], size: float = 0.5, holes: bool = True,
                     printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Elephant-foot chamfer: cuts a 45° chamfer of ``size`` mm (0.2–1.5 mm, default 0.5) along
    all bottom edges sitting on the bed in build direction ``up`` (set ``holes=False`` to chamfer only the outer rim
    and leave bottom holes sharp). ``warnings`` in plain words. Saved as STL at ``output_path`` and loaded as the
    part."""
    edit = api.hand_foot_chamfer(up, size, holes, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "edge_count": edit["edge_count"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_mounting_boss(point: list[float], output_path: str, up: list[float], size: str = "M3", kind: str = "insert",
                      height: float = 10.0, diameter: float | None = None, foot: bool = True, ribs: bool = False,
                      printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                      pattern: dict | None = None) -> dict:
    """The app's Tools mode Mounting boss / PCB standoff: adds a cylindrical standoff on the flat face at ``point``
    (part coordinates) rising ``height`` mm along the face normal, sized for ``size`` (M2–M6) and ``kind`` ("insert"
    heat-set insert, "screw" pilot hole, or "plain" peg), with optional 1 mm 45° chamfered foot (``foot=True``) and
    4 radial 45° support ribs (``ribs=True``). Optional ``pattern`` places N copies in one edit. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_boss(point, up, size, kind, height, diameter, foot, ribs, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "diameter_mm": edit["diameter_mm"], "height_mm": edit["height_mm"], "bore_mm": edit["bore_mm"],
           "hole_depth_mm": edit["hole_depth_mm"], "foot_mm": edit["foot_mm"], "ribs": edit["ribs"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def add_foot_recess(point: list[float], output_path: str, up: list[float], diameter: float = 10.0, depth: float = 1.5,
                    printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                    pattern: dict | None = None) -> dict:
    """The app's Tools mode Rubber foot recess: cuts a flat-bottomed circular pocket at the flat face ``point`` (part
    coordinates) for a Ø``diameter`` mm self-adhesive rubber foot or silicone bumper (+0.3 mm clearance, ``depth`` mm
    deep). Optional ``pattern`` (e.g. ``{"kind": "corners", "inset": 8}``) places N copies in one edit. Saved as STL
    at ``output_path`` and loaded as the part."""
    edit = api.hand_foot_recess(point, up, diameter, depth, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "pocket_diameter_mm": edit["pocket_diameter_mm"], "depth_mm": edit["depth_mm"],
           "chamfer_mm": edit["chamfer_mm"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def add_keyhole_slot(point: list[float], output_path: str, up: list[float], size: str = "M4", length: float = 10.0,
                     wall: float = 2.0, angle: float = 0.0, printer: str = "bambu_p1s", material: str = "pla",
                     nozzle: str = "0.4", pattern: dict | None = None) -> dict:
    """The app's Tools mode Keyhole slot: cuts a screw-hanger keyhole slot at the flat face ``point`` (part
    coordinates) for ``size`` ("M3", "M4", or "M5" pan-head screw). Optional ``pattern`` places N copies in one edit.
    Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_keyhole(point, up, size, length, wall, angle, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "head_diameter_mm": edit["head_diameter_mm"], "slot_width_mm": edit["slot_width_mm"],
           "pocket_depth_mm": edit["pocket_depth_mm"], "total_depth_mm": edit["total_depth_mm"],
           "roof_style": edit["roof_style"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    if "pattern_points" in edit:
        out["pattern_points"] = edit["pattern_points"]
    return out


@server.tool()
def add_ziptie_slot(point: list[float], output_path: str, up: list[float], kind: str = "through",
                    size: str = "standard", bridge: float = 5.0, angle: float = 0.0,
                    printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                    pattern: dict | None = None) -> dict:
    """The app's Tools mode Zip-tie slot / anchor bridge: cuts a pass-through slot or a flush anchor bridge at the
    flat face ``point`` (part coordinates). Optional ``pattern`` places N copies in one edit. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_ziptie(point, up, kind, size, bridge, angle, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "slot_width_mm": edit["slot_width_mm"], "slot_height_mm": edit["slot_height_mm"],
           "depth_mm": edit["depth_mm"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    for k in ("bridge_length_mm", "strap_thickness_mm", "peaked_roof", "pattern_points"):
        if k in edit:
            out[k] = edit[k]
    return out


@server.tool()
def add_press_fit(point: list[float], output_path: str, up: list[float], kind: str = "hole", diameter: float = 6.0,
                  length: float = 8.0, ribs: int | None = None, printer: str = "bambu_p1s", material: str = "pla",
                  nozzle: str = "0.4", pattern: dict | None = None) -> dict:
    """The app's Tools mode Press-fit pin & crush-rib hole: cuts a crush-ribbed hole or adds a chamfered press-fit pin
    at the flat face ``point`` (part coordinates). Optional ``pattern`` places N copies in one edit. Saved as STL at
    ``output_path`` and loaded as the part."""
    edit = api.hand_press_fit(point, up, kind, diameter, length, ribs, _profile(printer, material, nozzle), pattern=pattern)
    out = {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
           "tip_diameter_mm": edit["tip_diameter_mm"], "ribs": edit["ribs"],
           **_save_and_load_edits(api._require().mesh, [edit], output_path)}
    for k in ("bore_diameter_mm", "core_diameter_mm", "depth_mm", "length_mm", "pattern_points"):
        if k in edit:
            out[k] = edit[k]
    return out


@server.tool()
def add_vent_grille(point: list[float], output_path: str, up: list[float], style: str = "hex", width: float = 24.0,
                    height: float = 18.0, slot: float = 4.0, wall: float = 1.5, printer: str = "bambu_p1s",
                    material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Vent grille: cuts a support-free ventilation grille through the flat wall at ``point``
    (part coordinates) over a ``width`` × ``height`` mm area with ``slot`` mm openings and ``wall`` mm ribs
    between them. ``style`` is "hex" (point-up hexagons aligned with print-up) or "louvre" (45° angled louvre
    slots). ``warnings`` in plain words. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_vent(point, up, style, width, height, slot, wall, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "count": edit["count"], "open_area_mm2": edit["open_area_mm2"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def thicken_wall(point: list[float], output_path: str, up: list[float], lines: float = 3.0,
                 thickness: float | None = None, side: str = "both", printer: str = "bambu_p1s",
                 material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Thicken thin wall: thickens the thin wall at ``point`` (part coordinates) to
    ``thickness`` mm (or ``lines`` printed lines when ``thickness`` is omitted) on ``side`` ("both" sides or
    "this" clicked face only), staying clear of nearby walls so gaps don't fuse shut. ``warnings`` in plain
    words. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_thicken_wall(point, up, lines, thickness, side, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "from_mm": edit["from_mm"], "to_mm": edit["to_mm"], "side": edit["side"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_pip_hinge(point: list[float], output_path: str, up: list[float], knuckles: int = 3,
                  diameter: float | None = None, clearance: float | None = None, cone_gap: float | None = None,
                  direction: str = "auto", printer: str = "bambu_p1s", material: str = "pla",
                  nozzle: str = "0.4") -> dict:
    """The app's Tools mode Print-in-place hinge: splits the part along a plane perpendicular to the flat
    face at ``point`` (part coordinates) into ``knuckles`` interleaved round knuckles with 45° self-supporting
    cone pins (``diameter`` mm, ``clearance`` mm, ``cone_gap`` mm, ``direction`` "auto" / "x" / "y"). Works in
    PLA, PETG, ABS and other rigid filaments; refuses when the hinge axis is not parallel to the bed. Saved as
    a two-shell STL at ``output_path`` and loaded together as the part."""
    edit = api.hand_pip_hinge(point, up, knuckles, diameter, clearance, cone_gap, direction,
                              _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "knuckles": edit["knuckles"], "diameter_mm": edit["diameter_mm"], "clearance_mm": edit["clearance_mm"],
            "cone_gap_mm": edit["cone_gap_mm"], "span_mm": edit["span_mm"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_side_brace(point: list[float], output_path: str, up: list[float], thickness: float | None = None,
                   reach: float | None = None, xy_gap: float | None = None, tine_spacing: float = 5.0,
                   top_only: bool = False, both_sides: bool = False, printer: str = "bambu_p1s",
                   material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Breakaway side brace (T-688): adds a thin triangular fin beside a tall thin wall or
    tilted face at ``point`` (part coordinates) for build direction ``up``, held on by tiny snap-off tabs every
    ``tine_spacing`` mm (or ``top_only`` near the top) so the nozzle can't push the part over. ``both_sides`` adds
    a mirrored fin on the opposite side when clear. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_side_brace(point, up, thickness, reach, xy_gap, tine_spacing, top_only, both_sides,
                               _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "reach_mm": edit["reach_mm"], "height_mm": edit["height_mm"], "xy_gap_mm": edit["xy_gap_mm"],
            "tines": edit["tines"], "sides": edit["sides"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_support_walls(point: list[float], output_path: str, up: list[float], z_gap: float | None = None,
                      spacing: float | None = None, thickness: float | None = None, xy_gap: float | None = None,
                      connect_base: bool = True, printer: str = "bambu_p1s", material: str = "pla",
                      nozzle: str = "0.4") -> dict:
    """The app's Tools mode Breakaway support walls (T-689): places thin parallel walls under a flat downward
    overhang at ``point`` (part coordinates) for build direction ``up``, stopping a snapped 1–2 layer Z gap
    below it (wider for PETG) with XY clearance from adjacent walls. Saved as STL at ``output_path`` and loaded
    together as the part."""
    edit = api.hand_support_walls(point, up, z_gap, spacing, thickness, xy_gap, connect_base,
                                  _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "wall_count": edit["wall_count"], "z_gap_mm": edit["z_gap_mm"], "gap_layers": edit["gap_layers"],
            "spacing_mm": edit["spacing_mm"], "xy_gap_mm": edit["xy_gap_mm"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_bed_anchor(point: list[float], output_path: str, up: list[float], diameter: float | None = None,
                   pad_layers: int | None = None, gap: float | None = None, tab_width: float | None = None,
                   around: bool = False, count: int = 3, printer: str = "bambu_p1s", material: str = "pla",
                   nozzle: str = "0.4") -> dict:
    """The app's Tools mode Snap-off bed anchor (T-690): adds a flat round hold-down pad on the bed outside
    a curved or small base edge near ``point`` (or ``count`` evenly spaced pads ``around`` the base) for build
    direction ``up``, joined by a 1-layer twist-off tab. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_bed_anchor(point, up, diameter, pad_layers, gap, tab_width, around, count,
                               _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "diameter_mm": edit["diameter_mm"], "pad_height_mm": edit["pad_height_mm"],
            "tab_height_mm": edit["tab_height_mm"], "count": edit["count"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_support_pillar(point: list[float], output_path: str, up: list[float], diameter: float | None = None,
                       z_gap: float | None = None, tip: float | None = None, foot: float | None = None,
                       printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Support pillar (T-691): places a snap-off post with a wide bed foot and small
    contact cap under a small downward overhang at ``point`` (part coordinates) for build direction ``up``,
    stopping a snapped 1–2 layer Z gap below it. Saved as STL at ``output_path`` and loaded together as the part."""
    edit = api.hand_support_pillar(point, up, diameter, z_gap, tip, foot, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "diameter_mm": edit["diameter_mm"], "tip_mm": edit["tip_mm"], "foot_mm": edit["foot_mm"],
            "height_mm": edit["height_mm"], "z_gap_mm": edit["z_gap_mm"], "on_bed": edit["on_bed"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_hole_plug(point: list[float], output_path: str, up: list[float], z_gap: float | None = None,
                  xy_gap: float | None = None, thickness: float | None = None, pull_tab: float | None = None,
                  printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Pull-out hole plug (T-692): adds a slim vertical breakaway blade inside the
    sideways round hole clicked at ``point`` (Ø6 mm+, ideal for ≥ 8 mm holes that must stay round) for build
    direction ``up``, with a snapped 1–2 layer Z gap under the crown and a self-supporting pull tab sticking
    out for pliers. Saved as STL at ``output_path`` and loaded together as the part."""
    edit = api.hand_hole_plug(point, up, z_gap, xy_gap, thickness, pull_tab, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "diameter_mm": edit["diameter_mm"], "thickness_mm": edit["thickness_mm"],
            "z_gap_mm": edit["z_gap_mm"], "pull_tab_mm": edit["pull_tab_mm"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_label_plate(point: list[float], text: str, output_path: str, up: list[float], style: str = "raised",
                    align: str = "center", height: float = 6.0, plate_height: float | None = None,
                    depth: float | None = None, margin: float = 2.5, border: bool = True, angle: float = 0.0,
                    printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Label plate (T-711): adds a raised nameplate pad (with raised letters and optional
    raised border rim, plus a 45° underside bevel on vertical walls) or cuts a recessed plaque with raised letters
    inside it at ``point`` (part coordinates) for build direction ``up``. Supports multi-line ``text`` (newline
    separated), ``align`` ("left" / "center" / "right"), and reports ``swap_layer`` / ``swap_z_mm`` for a
    two-colour filament swap when facing up. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_label_plate(point, up, text, style, align, height, plate_height, depth, margin, border, angle,
                                _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "size_mm": edit["size_mm"], "lines": edit["lines"], "style": edit["style"],
            "swap_layer": edit.get("swap_layer"), "swap_z_mm": edit.get("swap_z_mm"),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_align_peg(point: list[float], output_path: str, up: list[float], kind: str = "peg", diameter: float = 4.0,
                  length: float = 5.0, fit: str = "snug", slot_extra: float = 1.5, angle: float = 0.0,
                  printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
                  pattern: dict | None = None) -> dict:
    """The app's Tools mode Alignment pegs & sockets (T-712): places a chamfered alignment peg (``kind="peg"``),
    matching round socket (``kind="socket"``) or elongated anti-bind oval socket (``kind="oval"``, with
    ``slot_extra`` mm play along ``angle`` degrees) at ``point`` (part coordinates) using ``thresholds.yaml["fits"]``
    and calibrated ``fit_gap_mm`` for ``fit`` ("press", "snug", "sliding", "loose"). Optional ``pattern`` places
    multiple copies in one edit. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_align_peg(point, up, kind, diameter, length, fit, slot_extra, angle,
                              _profile(printer, material, nozzle), pattern)
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "kind": edit.get("kind", kind), "diameter_mm": edit.get("diameter_mm", diameter),
            "bore_mm": edit.get("bore_mm"), "gap_mm": edit.get("gap_mm"),
            "slot_length_mm": edit.get("slot_length_mm"),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_dovetail(point: list[float], output_path: str, up: list[float], kind: str = "rail", width: float = 16.0,
                 length: float = 24.0, depth: float = 4.5, flank_deg: float = 45.0, clearance: float | None = None,
                 end_stop: bool = False, angle: float = 0.0, printer: str = "bambu_p1s", material: str = "pla",
                 nozzle: str = "0.4", pattern: dict | None = None) -> dict:
    """The app's Tools mode Sliding dovetail (T-713): adds a male dovetail rail (``kind="rail"``) or cuts a
    matching female dovetail slot (``kind="slot"``) at ``point`` (part coordinates) for detachable mounts, with
    printable ``flank_deg`` (45°–65°) flanks, per-face sliding ``clearance`` (default 0.25 mm), inner-corner
    reliefs on female slots and optional ``end_stop``. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_dovetail(point, up, kind, width, length, depth, flank_deg, clearance, end_stop, angle,
                             _profile(printer, material, nozzle), pattern)
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "kind": edit.get("kind", kind), "width_mm": edit.get("width_mm", width),
            "length_mm": edit.get("length_mm", length), "depth_mm": edit.get("depth_mm", depth),
            "clearance_mm": edit.get("clearance_mm"),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_cable_channel(points: list[list[float]], output_path: str, up: list[float], diameter: float = 4.0,
                      profile_kind: str = "snap", depth: float | None = None, printer: str = "bambu_p1s",
                      material: str = "pla", nozzle: str = "0.4") -> dict:
    """The app's Tools mode Cable channel (T-714): cuts a recessed cable routing channel or snap-in wire groove
    along the multi-point path ``points`` (2–12 spots on one flat face, part coordinates) for a Ø``diameter`` mm
    cable. ``profile_kind`` is "snap" (45° printable snap-in retention lips) or "open" (chamfered U-trough,
    adding a 45° roof automatically on horizontal side-wall runs). Saved as STL at ``output_path`` and loaded
    as the part."""
    edit = api.hand_cable_channel(points, up, diameter, profile_kind, depth, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "cable_mm": edit["cable_mm"], "width_mm": edit["width_mm"], "mouth_mm": edit["mouth_mm"],
            "depth_mm": edit["depth_mm"], "length_mm": edit["length_mm"], "segments": edit["segments"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_thread(point: list[float], output_path: str, up: list[float], kind: str = "external", diameter: float = 10.0,
               pitch: float | None = None, length: float = 10.0, clearance: float | None = None,
               printer: str = "bambu_p1s", material: str = "pla", nozzle: str = "0.4",
               pattern: dict | None = None) -> dict:
    """The app's Tools mode Modelled coarse threads (T-715): adds an external 45°-flank threaded stud
    (``kind="external"``) or cuts an internal threaded hole (``kind="internal"``) at ``point`` (part coordinates)
    from M8 (Ø8 mm) upwards for large fasteners and caps (refuses < 8 mm and recommends heat-set inserts or
    captive nuts). Uses printable 45° flanks, blunted crests, and mating ``clearance`` (default 0.3 mm). Saved
    as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_thread(point, up, kind, diameter, pitch, length, clearance,
                           _profile(printer, material, nozzle), pattern)
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "kind": edit.get("kind", kind), "diameter_mm": edit.get("diameter_mm", diameter),
            "pitch_mm": edit.get("pitch_mm"), "length_mm": edit.get("length_mm", length),
            "clearance_mm": edit.get("clearance_mm"), "turns": edit.get("turns"),
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def add_knurling(point: list[float], output_path: str, up: list[float], pattern: str = "diamond", pitch: float = 2.5,
                 depth: float = 0.7, margin: float | None = None, printer: str = "bambu_p1s", material: str = "pla",
                 nozzle: str = "0.4") -> dict:
    """The app's Tools mode Diamond knurling (T-716): cuts support-free 45° diamond knurling (``pattern="diamond"``,
    mesh-only for STL/3MF) or vertical grip flutes (``pattern="flutes"``, exact in STEP) around the upright
    cylindrical knob face clicked at ``point`` (part coordinates) for build direction ``up``. Refuses sideways
    cylinders with why. Saved as STL at ``output_path`` and loaded as the part."""
    edit = api.hand_knurl(point, up, pattern, pitch, depth, margin, _profile(printer, material, nozzle))
    return {"made": edit["title"], "description": edit["description"], "warnings": edit.get("warnings", []),
            "pattern": edit["pattern"], "diameter_mm": edit["diameter_mm"], "teeth": edit["teeth"],
            "pitch_mm": edit["pitch_mm"], "depth_mm": edit["depth_mm"], "mesh_only": edit["mesh_only"],
            **_save_and_load_edits(api._require().mesh, [edit], output_path)}


@server.tool()
def face_frame(point: list[float], up: list[float]) -> dict:
    """Local 2D frame, outline and snap targets for the planar face under ``point`` (part coordinates) for build
    direction ``up``: returns ``origin``, ``u``, ``v``, ``normal``, ``point`` (in 2D mm), ``size``, ``outline``,
    ``holes``, ``center`` and ``snaps`` (face centre, edge midpoints and coaxial hole axes). Use it to compute an
    exact 3D ``point = origin + pu * u + pv * v`` at given distances from the face's edges before calling a hand tool."""
    return api.face_frame(point, up)


def _save_and_load(mesh, output_path: str, designed_supports: list[dict] | None = None) -> dict:
    out = _out(output_path, (".stl",), "STL path")
    out.write_bytes(to_binary_stl(mesh))
    return {"saved": str(out), **_clean(api.load(out.read_bytes(), out.name, keep_together=True, designed_supports=designed_supports))}


def _save_and_load_edits(part, edits: list[dict], output_path: str) -> dict:
    """Apply ``edits`` with the after-change checks (T-434), save and load the result; ``left_out``
    says which edits were refused and why, in words to pass on to the user."""
    from .booleans import apply_edits

    existing = list(api._require().designed_supports) if api._session is not None else []
    refused: list[dict] = []
    mesh = apply_edits(part, edits, refused)
    refused_ids = {r["id"] for r in refused}
    added_ds = [e["support"] for e in edits if e.get("role") == "designed_support" and e.get("support") and e.get("id") not in refused_ids]
    result = _save_and_load(mesh, output_path, designed_supports=existing + added_ds)
    if refused:
        result["left_out"] = [f"Left out \"{r['title']}\": {r['reason']}." for r in refused]
    return result


# The tool for every api.METHODS entry (test_mcp fails when a new API method has none).
API_TOOLS = {
    "quick_print": "quick_print",
    "presets": "list_presets",
    "custom_presets": "set_custom_presets",
    "calibration_part": "calibration_part",
    "calibrate_bed_grip": "calibrate_bed_grip",
    "load": "load_part",
    "set_cad_checks": "set_cad_checks",
    "load_gcode": "load_gcode",
    "heat_model": "heat_model",
    "importance": "spot_importance",
    "optimize_cooling": "optimize_cooling",
    "optimize_gcode": "optimize_gcode_file",
    "tuning_gcode": "heat_tuning_gcode",
    "tune_heat": "tune_heat_window",
    "pause_gcode": "add_pause_to_gcode",
    "setup_check": "check_setup",
    "tolerance": "printer_tolerance",
    "clearance": "check_clearance",
    "diagnose": "diagnose_failed_print",
    "audit_gcode": "audit_gcode_file",
    "inspect_spot": "inspect_failure_spot",
    "warping": "check_warping",
    "set_fit": "set_fit",
    "set_fastener": "set_fastener",
    "round_features": "list_round_features",
    "fastener_suggestions": "fastener_suggestions",
    "split": "split_part",
    "plate": "plan_plate",
    "set_gap": "set_gap",
    "volume_solid": "apply_blocks",
    "snap_model": "snap_model",
    "material_advice": "material_advice",
    "heat_curve": "heat_curve",
    "dynamics": "check_dynamics",
    "select_body": "select_body",
    "scale": "scale_part",
    "orientations": "find_orientations",
    "orientation": "check_orientation",
    "check": "check_print",
    "export": "export_3mf",
    "report": "get_report",
    "regions": "list_faces",
    "visible_faces": "guess_visible_faces",
    "optimise_strength": "optimise_strength",
    "expert_settings": "expert_settings",
    "set_expert": "set_expert_settings",
    "box_heat": "box_heat",
    "zone_at": "add_zone",
    "volume_at": "place_box",
    "volume_move": "move_box",
    "tag_feature": "tag_feature",
    "strength": "check_strength",
    "strength_variant": "strength_variant",
    "strength_options": "strength_options",
    "stronger_orientation": "stronger_orientation",
    "design": "suggest_design_changes",
    "compare_nozzles": "compare_nozzles",
    "optimize": "optimize_print",
    "estimate_runtime": "estimate_optimize_runtime",
    "search_defaults": "custom_analysis_defaults",
    "hand_edge": "round_edge",
    "hand_gaps": "add_strength_gaps",
    "hand_text": "add_text",
    "hand_ledge": "fill_under_ledge",
    "hand_hole": "add_fastener_hole",
    "hand_roof": "shape_hole_top",
    "hand_gussets": "add_gussets",
    "hand_ears": "add_mouse_ears",
    "hand_bridge": "add_counterbore_bridge",
    "hand_magnet": "add_magnet_pocket",
    "hand_clip": "add_snap_clip",
    "hand_hinge": "add_living_hinge",
    "hand_nut_slot": "add_nut_slot",
    "hand_foot_chamfer": "add_foot_chamfer",
    "hand_boss": "add_mounting_boss",
    "hand_foot_recess": "add_foot_recess",
    "hand_keyhole": "add_keyhole_slot",
    "hand_ziptie": "add_ziptie_slot",
    "hand_press_fit": "add_press_fit",
    "hand_vent": "add_vent_grille",
    "hand_thicken_wall": "thicken_wall",
    "hand_pip_hinge": "add_pip_hinge",
    "hand_side_brace": "add_side_brace",
    "hand_support_walls": "add_support_walls",
    "hand_bed_anchor": "add_bed_anchor",
    "hand_support_pillar": "add_support_pillar",
    "hand_hole_plug": "add_hole_plug",
    "hand_label_plate": "add_label_plate",
    "hand_align_peg": "add_align_peg",
    "hand_dovetail": "add_dovetail",
    "hand_cable_channel": "add_cable_channel",
    "hand_thread": "add_thread",
    "hand_knurl": "add_knurling",
    "face_frame": "face_frame",
    "topology": "suggest_lighter_shape",
}
# Only for the web app: it keeps the engine's state while restarting its worker (Cancel). The MCP
# server's engine never restarts under the agent, so there is nothing to hand back.
APP_ONLY = {"session_state", "restore_state", "holes_state", "restore_holes",  # agents: save_project / open_project
            "print_mesh",  # the browser slicer's input; agents slice with export + optimize_print_cooling / local OrcaSlicer
            "quick_design",  # Quick print's sorted picks with their meshes; agents use the design tools and gussets
            "quick_compare",  # the goals side by side; agents call quick_print or optimize per goal
            "plate_put", "plate_arrange", "plate_export", "plate_lines",  # several parts on one plate, built part by part by the page
            "print_lines",  # the layer preview's drawing for the 3D view
            "clearance_map",  # the gap painted on the part, for the 3D view; agents use check_clearance's numbers
            "hand_layer_view"}  # 2D layer scrubber for a pending browser ghost; agents read pause_layer/metadata from the tool


def main():
    import argparse

    ap = argparse.ArgumentParser(description="FDM DFM tool for AI agents (MCP over stdio)")
    ap.add_argument("--folder", help="only read and write files inside this folder")
    a = ap.parse_args()
    if a.folder:
        os.environ["FDM_DFM_FOLDER"] = a.folder
    server.run("stdio")


if __name__ == "__main__":
    main()
