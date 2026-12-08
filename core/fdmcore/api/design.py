from __future__ import annotations

import numpy as np

from ..mesh import Mesh
from ..messages import story
from ..orientation import rotation_to_z
from ..placement import print_rotation
from ..profile import Profile, load_data
from . import check as _check
from . import load as _load
from . import orientation as _orient
from . import session as _S
from . import strength as _strength
from . import zones as _zones


# Edits that reshape a designed part: on a sculpt, 45° fills under every bump would change how it looks
# (its overhangs are what supports are for), and dozens of wedges on a curved surface touch each other
# edge on edge (T-489).
CAD_ONLY_EDITS = ("ledge-",)


def design(up, profile: dict | None = None, params: dict | None = None, keep_clear: list[dict] | None = None,
           findings: list[dict] | None = None) -> dict:
    """Detected features (holes, bosses), suggested geometry edits and plain-language CAD ``advice`` for this
    orientation. Each edit has a ``mesh`` (float32 triangles, part coordinates) made of closed ``pieces``
    (triangle counts) to add to the part (``op: "add"``) or cut away (``op: "cut"``), and says what it is for
    (features.link_to_findings): a finding of the check (``fixes``), the user's request, the strength
    check, or none ("other": only an idea). ``advice`` lists every design fix with its exact number, unit and
    point (part coordinates), whether or not an auto-apply edit exists (``edit_id`` or None).
    ``params`` adjusts edit sizes (see features.PARAMS); the values used come back in ``params``.
    ``keep_clear``: boxes (volume_at, kind "keep_clear") that must stay empty: edits adding plastic
    there come back with ``clash``. ``findings``: the current check's findings for this orientation
    (``rule``, ``bbox``, ``title``, ``metrics``); left out, the check runs here."""
    from ..features import PARAMS, design_advice, design_edits, edit_params, link_to_findings
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    coarse = s.kind == "organic" and s.mesh.face_count >= _orient.DENSE_ORGANIC_FACES and not s.cad_checks
    check_layers = check_rot = None
    if findings is None:
        findings, check_rot, check_layers = _check._check_for_design(up, profile)
    rotation, _ = print_rotation(s.mesh, up, p.printer["bed"], _orient._moving(p))
    to_print = _print_frame_map(s.mesh, rotation)
    from_print = _part_frame_map(s.mesh, rotation)
    feats = _load._features()
    design_layers = (check_layers if check_layers is not None and np.allclose(check_rot, rotation_to_z(up)) else None)
    edits = design_edits(s.mesh, s.regions, up, p, params, s.tags, *(s.weak_spot or (None, 1.0)), fits=s.fits,
                         gaps=s.gaps, hot_spots=s.hot_spots, fasteners=s.fasteners,
                         strength_verdict=s.strength_verdict, findings=findings, to_print=to_print,
                         features=feats, cad_checks=s.cad_checks, layers=design_layers, coarse=coarse)
    if not s.cad_checks:  # an organic shape (T-408), until the user turns the CAD checks back on
        edits = [e for e in edits if not e["id"].startswith(CAD_ONLY_EDITS)]
    for e in edits:
        if "intent" in e:
            _load._cad_refs(e["intent"])
    edits = link_to_findings(edits, findings, to_print)
    advice = design_advice(s.mesh, edits, findings, p, to_print, from_print, features=feats, up=up)
    return {
        "features": feats,
        "edits": _zones._keep_clear_clash(edits, up, keep_clear),
        "advice": advice,
        "params": edit_params(params),
        "param_ranges": {k: {"min": lo, "max": hi} for k, (_, lo, hi) in PARAMS.items()},
    }


def _hand_id(kind: str, *values) -> str:
    """A stable id for a hand-placed change: the same click and size give the same id (it replaces itself in the
    app's batch), different ones don't clash."""
    import hashlib
    import json

    return f"hand-{kind}-{hashlib.md5(json.dumps(values, default=float).encode()).hexdigest()[:8]}"


def _hand(edit: dict) -> dict:
    """A hand-placed change as the app takes it: the user asked for it (no "the part got bigger" refusal, an emboss
    or a fill does grow it), its CAD faces named for the STEP write-back."""
    edit["source"] = "request"
    edit["placed_by_user"] = True
    if edit.get("intent"):
        _load._cad_refs(edit["intent"])
    return edit


def hand_edge(point, up, size: float = 1.0, shape: str = "round", profile: dict | None = None) -> dict:
    """The Tools mode's Round / chamfer (T-662): a round or chamfer of ``size`` mm on the edge nearest ``point`` (a
    click on the part, part coordinates). An inside corner gets plastic added, an outside edge is cut back; a round
    that would hang over in this build direction (``up``) is a 45° chamfer there. One design edit (like design()'s,
    with its CAD intent for the STEP write-back) plus ``edge_points`` along the chosen edge to show it."""
    from ..handedits import edge_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    edit = edge_edit(s.mesh, point, float(size), shape, up, float(p.material["max_overhang_deg"]), np.asarray(s.regions),
                     edit_id=_hand_id("edge", [round(v, 2) for v in point], round(float(size), 2), shape))
    return _hand(edit)


def hand_gaps(points, up, normals=None, profile: dict | None = None, row: bool = False,
              size: float = 0.6, shape: str = "pins") -> dict:
    """The Tools mode's Strength gaps (T-662, T-673): hidden upright pin holes (``shape`` "pins", default) or thin
    wall-like slits (``shape`` "slots") of width ``size`` (0.6 mm default, or 0.2 mm for Slant 3D's fused-wall gaps)
    inside the part at the clicked ``points`` (part coordinates, ``normals`` their faces' outward normals), or, with
    ``row`` / "slots", along the line from the first point to the second. The slicer prints walls round each, so the
    part gets solid ribs there. One design edit (cuts, exact cylinders or prisms for STEP); spots where the part is too
    thin come back in ``refused``."""
    from ..handedits import GAP_SHAPES, gap_pins, gap_slots, row_points

    if shape not in GAP_SHAPES:
        raise ValueError(f"shape must be one of {GAP_SHAPES}")
    s = _S._require()
    p = Profile.from_dict(profile)
    pts = [[float(v) for v in q] for q in points]
    sz = float(size)
    if shape == "slots":
        if len(pts) != 2:
            raise ValueError("A slot needs two spots")
        edit = gap_slots(s.mesh, up, pts[0], pts[1], normals, size=sz,
                         edit_id=_hand_id("gaps", [[round(v, 2) for v in q] for q in pts], round(sz, 2), shape))
        return _hand(edit)
    if row:
        if len(pts) != 2:
            raise ValueError("A row needs two spots")
        n = normals[0] if normals else None
        pts = row_points(pts[0], pts[1])
        normals = [n] * len(pts)
    edit = gap_pins(s.mesh, up, pts, normals, p.line_width, size=sz,
                    edit_id=_hand_id("gaps", [[round(v, 2) for v in q] for q in pts], round(sz, 2), shape))
    return _hand(edit)


def hand_text(point, up, text: str, mode: str = "engrave", height: float = 8.0, depth: float | None = None,
              stroke: float | None = None, angle: float = 0.0, profile: dict | None = None) -> dict:
    """The Tools mode's Text (T-663): ``text`` engraved into or embossed on the flat face clicked at ``point``,
    capitals ``height`` mm tall, turned ``angle`` degrees. Sizes left out follow the nozzle and layer height (strokes
    about 2 lines wide, at least 2 layers deep); ``warnings`` says in plain words what would print badly. One design
    edit with exact prisms for the STEP write-back."""
    from ..handedits import text_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    edit = text_edit(s.mesh, point, text, mode, up, float(height), depth, stroke, float(angle), p.line_width, float(p.layer_height),
                     edit_id=_hand_id("text", [round(v, 2) for v in point], text, mode, height, depth, stroke, angle))
    return _hand(edit)


def hand_ledge(point, up, angle: float = 45.0, profile: dict | None = None) -> dict:
    """The Tools mode's 45° fill (T-666): fill under the flat face looking down at ``point`` (a ledge, an undercut's
    lip, a roof; part coordinates) with a slope ``angle`` degrees from vertical, so it prints without support. Both
    sides of a bridge or a pocket's roof fill half each, like a pointed roof; too low for the whole slope, it goes
    down to the bed. One design edit (adds plastic) with ``warnings`` in plain words."""
    from ..handshapes import ledge_fill

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    return _hand(ledge_fill(s.mesh, point, up, float(angle), float(p.layer_height), float(p.material["max_overhang_deg"]),
                            edit_id=_hand_id("ledge", [round(v, 2) for v in point], round(float(angle), 1))))


def hand_hole(point, up, size: str = "M3", kind: str = "insert", depth: float | None = None, boss: bool = True,
              profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's screw hole (T-667, T-686): at the clicked spot on a flat face (``point``, part coordinates),
    straight in: ``kind`` "screw" (pilot hole), "insert" (heat-set insert), "bolt" (clearance hole through) or "nut"
    (bolt hole with a nut pocket at this face), ``size`` M2 … M6, sizes from the fastener table. ``depth`` (screw /
    insert) overrides the depth they need; ``boss`` adds a round boss on the back where the part is too thin for it.
    Optional ``pattern`` (row, grid, corners, circle) returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, hole_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    dep = None if depth in (None, "") else float(depth)
    eid = _hand_id("hole", [round(v, 2) for v in point], size, kind, depth, bool(boss), pattern)
    return _hand(apply_pattern(s.mesh, point, up, pattern,
                               lambda pt, sub_id: hole_edit(s.mesh, pt, up, str(size), kind, dep, bool(boss), p.line_width, edit_id=sub_id),
                               eid))


def hand_roof(point, up, shape: str = "teardrop", profile: dict | None = None) -> dict:
    """The Tools mode's Teardrop (T-668): the sideways round hole clicked at ``point`` gets a top that prints without
    support, ``shape`` "teardrop" (a 90° point) or "flat" (a flat roof 0.4 mm above the circle). Any size, also below
    the automatic teardrops' 5 mm. One design edit (a cut) with its exact prism."""
    from ..handshapes import roof_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    point = [float(v) for v in point]
    return _hand(roof_edit(s.mesh, _load._features(), point, up, shape,
                           edit_id=_hand_id("roof", [round(v, 2) for v in point], shape, [round(float(v), 3) for v in up])))


def hand_gussets(point, up, size: float = 8.0, thickness: float | None = None, count: int = 3,
                 profile: dict | None = None) -> dict:
    """The Tools mode's Gussets (T-669): ``count`` triangular gussets in the inside corner nearest ``point`` (part
    coordinates), ``size`` mm along each face, ``thickness`` mm thick (default 60 % of the wall, at least 2 lines),
    their sloped face within the material's overhang for build direction ``up``. One design edit (adds plastic)."""
    from ..handshapes import gusset_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    thickness = None if thickness in (None, "") else float(thickness)
    return _hand(gusset_edit(s.mesh, point, up, float(size), thickness, int(count), p.line_width, float(p.material["max_overhang_deg"]),
                             edit_id=_hand_id("gussets", [round(v, 2) for v in point], size, thickness, count)))



def hand_ears(point, up, diameter: float = 10.0, layers: int = 1, every: bool = False, profile: dict | None = None) -> dict:
    """The Tools mode's Mouse ears (T-670): thin round pads ``diameter`` mm across, ``layers`` layers thick, on the bed
    at the sharp first-layer corner nearest ``point`` (part coordinates; ``every``: at all of them) for build direction
    ``up``, to keep the corners from lifting. One design edit (adds plastic) with exact cylinders."""
    from ..handshapes import ears_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    edit = ears_edit(s.mesh, point, up, float(diameter), int(layers), float(p.layer_height), bool(every))
    # Named by the corners it covers, not the click: a second click on the same corner replaces the ear.
    edit["id"] = _hand_id("ears", edit["intent"]["shapes"])
    return _hand(edit)


def hand_bridge(point, up, kind: str = "steps", profile: dict | None = None) -> dict:
    """The Tools mode's Counterbore bridge (T-671, T-702): adds bridge layers inside the wide bore or downward-facing
    hex nut pocket / side slot at ``point`` (part coordinates) for build direction ``up``, either ``kind`` "steps"
    (two perpendicular 1-layer strips, no clean-up) or "cover" (a 1-layer sacrificial layer to drill out). One design
    edit (adds plastic) with exact shapes for STEP."""
    from ..handshapes import bridge_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    edit = bridge_edit(s.mesh, point, up, kind, float(p.layer_height), features=_load._features())
    # Named by the shapes it makes, not the exact click spot: clicking the same hole again replaces it.
    edit["id"] = _hand_id("bridge", edit["intent"]["shapes"])
    return _hand(edit)


def hand_magnet(point, up, diameter: float = 6.0, height: float = 2.0, kind: str = "open",
                profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Magnet pocket (T-672, T-686): at the clicked flat face ``point`` (part coordinates) for a disc
    magnet ``diameter`` × ``height`` mm (with press-fit clearance): ``kind`` "open" (open to that face), "closed"
    (hidden pocket inside the part, reporting the 1-based ``pause_layer`` and ``pause_z_mm``) or "slot" (entering from
    the nearest side face with two small retention bumps). Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, magnet_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    raw = profile or {}
    first_layer = raw.get("first_layer_height") or raw.get("first_layer")
    fl = None if first_layer in (None, "") else float(first_layer)
    eid = _hand_id("magnet", [round(v, 2) for v in point], round(float(diameter), 2),
                   round(float(height), 2), kind, pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: magnet_edit(s.mesh, pt, up, float(diameter), float(height), kind,
                                                        float(p.layer_height), fl, p.line_width,
                                                        float(p.material["max_bridge_mm"]), edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_clip(point, up, kind: str = "clip", length: float = 12.0, thickness: float = 1.5, width: float = 6.0,
              hook: float = 1.0, profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Snap-fit clip (T-676, T-686): at the clicked vertical side face ``point`` (part coordinates) for
    build direction ``up``: ``kind`` "clip" adds a cantilever arm lying flat along the bed (layers run along the arm)
    with a lead-in hook and root rounds; "catch" cuts the matching rectangular notch or window with 0.5 mm clearance.
    Warns for brittle PLA. Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, clip_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    eid = _hand_id("clip", [round(v, 2) for v in point], kind, round(float(length), 2),
                   round(float(thickness), 2), round(float(width), 2), round(float(hook), 2), pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: clip_edit(s.mesh, pt, up, kind, float(length), float(thickness),
                                                      float(width), float(hook), p.line_width, p.material_id,
                                                      p.material.get("name", p.material_id), p.material.get("based_on"),
                                                      edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_hinge(point, up, gap: float = 1.5, direction: str = "auto", profile: dict | None = None) -> dict:
    """The Tools mode's Living hinge (T-678): cuts a ``gap`` mm fold slot through a flat part lying on the bed at
    ``point`` (part coordinates) for build direction ``up``, leaving a 2-layer flat strip on the bed joining the two
    halves. Only offered for PETG, nylon or TPU; PLA and other brittle materials are refused with why. One design
    edit (cut) with an exact prism for STEP."""
    from ..handshapes import hinge_edit
    from ..profile import fibre

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    raw = profile or {}
    first_layer = raw.get("first_layer_height") or raw.get("first_layer")
    edit = hinge_edit(s.mesh, point, up, float(gap), direction, float(p.layer_height),
                      None if first_layer in (None, "") else float(first_layer),
                      p.material_id, p.material.get("name", p.material_id), p.material.get("based_on"),
                      fibre(p.material),
                      edit_id=_hand_id("hinge", [round(v, 2) for v in point], round(float(gap), 2), direction))
    return _hand(edit)


def hand_nut_slot(point, up, size: str = "M3", depth: float | None = None, profile: dict | None = None,
                  pattern: dict | None = None) -> dict:
    """The Tools mode's Side nut slot (T-700, T-686): cuts a bolt clearance through-hole at ``point`` (part coordinates,
    on a flat face) and a captive hex nut slot entering from the nearest side wall partway down the bolt axis
    (``depth`` mm from the clicked face, or centred in the wall when None). Optional ``pattern`` returns one edit."""
    from ..handshapes import apply_pattern, nut_slot_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    d = None if depth in (None, "") else float(depth)
    eid = _hand_id("nut-slot", [round(v, 2) for v in point], str(size), d, pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: nut_slot_edit(s.mesh, pt, up, str(size), d, p.line_width,
                                                          float(p.material["max_bridge_mm"]), edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_foot_chamfer(up, size: float = 0.5, holes: bool = True, profile: dict | None = None) -> dict:
    """The Tools mode's Elephant-foot chamfer (T-701): cuts a 45° chamfer of ``size`` mm (0.2–1.5 mm, default 0.5)
    along all bottom edges on the bed in build direction ``up`` (``holes=False`` keeps bottom holes sharp). Reuses
    ``features._foot_chamfer`` with an exact ``chamfer`` intent over the bottom CAD edges for STEP."""
    from ..handshapes import foot_chamfer_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    edit = foot_chamfer_edit(s.mesh, up, float(size), bool(holes), p, np.asarray(s.regions),
                             edit_id=_hand_id("foot-chamfer", round(float(size), 2), bool(holes),
                                              [round(float(v), 3) for v in up]))
    return _hand(edit)


def hand_boss(point, up, size: str = "M3", kind: str = "insert", height: float = 10.0,
              diameter: float | None = None, foot: bool = True, ribs: bool = False,
              profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Mounting boss / PCB standoff (T-703, T-686): adds a raised cylinder at ``point`` (part
    coordinates, on a flat face) with a heat-set insert hole, screw pilot hole or plain peg, an optional 1 mm 45°
    chamfered foot, and optional 4 radial 45° ribs. Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, boss_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    d = None if diameter in (None, "") else float(diameter)
    eid = _hand_id("boss", [round(v, 2) for v in point], str(size), kind,
                   round(float(height), 2), d, bool(foot), bool(ribs), pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: boss_edit(s.mesh, pt, up, str(size), kind, float(height), d,
                                                      bool(foot), bool(ribs), p.line_width, edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_foot_recess(point, up, diameter: float = 10.0, depth: float = 1.5, profile: dict | None = None,
                     pattern: dict | None = None) -> dict:
    """The Tools mode's Rubber foot recess (T-704, T-686): cuts a flat-bottomed round pocket at ``point`` (part
    coordinates, on a flat face) for a Ø``diameter`` mm self-adhesive rubber foot or bumper (+0.3 mm clearance,
    ``depth`` mm deep), with a 0.5 mm 45° rim relief chamfer when placed on the bed. Optional ``pattern`` returns
    one edit with N exact shapes."""
    from ..handshapes import apply_pattern, foot_recess_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    eid = _hand_id("foot-recess", [round(v, 2) for v in point],
                   round(float(diameter), 2), round(float(depth), 2), pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: foot_recess_edit(s.mesh, pt, up, float(diameter), float(depth),
                                                             p.line_width, float(p.material["max_bridge_mm"]),
                                                             edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_keyhole(point, up, size: str = "M4", length: float = 10.0, wall: float = 2.0, angle: float = 0.0,
                 profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Keyhole slot (T-705, T-686): cuts a screw-hanger keyhole slot at ``point`` (part coordinates,
    on a flat face) for ``size`` (M3 / M4 / M5 pan-head screw), with a rear undercut pocket behind a ``wall`` mm
    front lip and an orientation-aware 45° roof relative to build direction ``up``. Optional ``pattern`` returns one
    edit with N exact shapes."""
    from ..handshapes import apply_pattern, keyhole_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    eid = _hand_id("keyhole", [round(v, 2) for v in point], str(size),
                   round(float(length), 2), round(float(wall), 2), round(float(angle), 1), pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: keyhole_edit(s.mesh, pt, up, str(size), float(length), float(wall),
                                                         float(angle), p.line_width,
                                                         float(p.material["max_bridge_mm"]), edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_ziptie(point, up, kind: str = "through", size: str = "standard", bridge: float = 5.0, angle: float = 0.0,
                profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Zip-tie slot / anchor bridge (T-706, T-686): cuts either a through-wall pass-through slot
    or a flush anchor bridge at ``point`` (part coordinates, on a flat face) for ``size`` ("small", "standard", or
    "heavy"). Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, ziptie_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    eid = _hand_id("ziptie", [round(v, 2) for v in point], kind, str(size),
                   round(float(bridge), 2), round(float(angle), 1), pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: ziptie_edit(s.mesh, pt, up, kind, str(size), float(bridge), float(angle),
                                                        p.line_width, float(p.material["max_bridge_mm"]),
                                                        edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_press_fit(point, up, kind: str = "hole", diameter: float = 6.0, length: float = 8.0,
                   ribs: int | None = None, profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Press-fit pin & crush-rib hole (T-707, T-686): places either a crush-ribbed hole
    (``kind="hole"``) or a chamfered press-fit pin (``kind="pin"``, with optional crush ribs) at ``point``
    (part coordinates, on a flat face). Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, press_fit_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    r_cnt = None if ribs in (None, "") else int(ribs)
    eid = _hand_id("press-fit", [round(v, 2) for v in point], kind,
                   round(float(diameter), 2), round(float(length), 2), r_cnt, pattern)
    edit = apply_pattern(s.mesh, point, up, pattern,
                         lambda pt, sub_id: press_fit_edit(s.mesh, pt, up, kind, float(diameter), float(length),
                                                           r_cnt, p, edit_id=sub_id),
                         eid)
    return _hand(edit)


def hand_vent(point, up, style: str = "hex", width: float = 24.0, height: float = 18.0, slot: float = 4.0,
              wall: float = 1.5, profile: dict | None = None) -> dict:
    """The Tools mode's Vent grille (T-708): cuts a support-free array of point-up hexagons (``style="hex"``)
    or 45° angled louvres (``style="louvre"``) through the clicked flat wall at ``point`` (part coordinates)
    over a ``width`` × ``height`` mm area with ``slot`` mm openings and ``wall`` mm ribs between. Exact prisms
    for STEP."""
    from ..handshapes import vent_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    edit = vent_edit(s.mesh, point, up, style, float(width), float(height), float(slot), float(wall), p.line_width,
                     edit_id=_hand_id("vent", [round(v, 2) for v in point], style, round(float(width), 1),
                                      round(float(height), 1), round(float(slot), 2), round(float(wall), 2)))
    return _hand(edit)


def hand_thicken_wall(point, up, lines: float = 3.0, thickness: float | None = None, side: str = "both",
                      profile: dict | None = None) -> dict:
    """The Tools mode's Thicken thin wall (T-709): local hand-placed version of ``additions.thicken_walls``.
    Grows the thin wall clicked at ``point`` (part coordinates) to ``thickness`` mm (or ``lines`` printed lines
    when ``thickness`` is None) on ``"both"`` sides or ``"this"`` clicked face only, staying clear of nearby
    walls so gaps don't fuse shut. Exact prisms for STEP."""
    from ..handshapes import thicken_wall_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    th = None if thickness in (None, "") else float(thickness)
    edit = thicken_wall_edit(s.mesh, point, up, float(lines), th, side, p,
                             edit_id=_hand_id("thicken", [round(v, 2) for v in point], round(float(lines), 2),
                                              th, side))
    return _hand(edit)


def hand_pip_hinge(point, up, knuckles: int = 3, diameter: float | None = None, clearance: float | None = None,
                   cone_gap: float | None = None, direction: str = "auto", profile: dict | None = None) -> dict:
    """The Tools mode's Print-in-place hinge (T-710): splits the part along a plane perpendicular to the flat
    face clicked at ``point`` (part coordinates) for build direction ``up``, creating ``knuckles`` interleaved
    round knuckles alternating between the two halves with self-supporting 45° cone pins and at least
    ``clearance`` (default from ``thresholds.yaml["fits"]["gap_mm"]["loose"]``, or calibrated ``fit_gap_mm``)
    and ``cone_gap`` everywhere between the two halves. Works in PLA, PETG, ABS and other rigid filaments;
    refuses when the hinge axis is not parallel to the print bed. Exact CAD shapes for STEP."""
    from ..handshapes import pip_hinge_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    d = None if diameter in (None, "") else float(diameter)
    c = None if clearance in (None, "") else float(clearance)
    g = None if cone_gap in (None, "") else float(cone_gap)
    edit = pip_hinge_edit(s.mesh, point, up, int(knuckles), d, c, g, direction, p,
                          edit_id=_hand_id("pip-hinge", [round(v, 2) for v in point], int(knuckles),
                                           d, c, g, direction))
    return _hand(edit)


def hand_side_brace(point, up, thickness: float | None = None, reach: float | None = None,
                    xy_gap: float | None = None, tine_spacing: float = 5.0, top_only: bool = False,
                    both_sides: bool = False, profile: dict | None = None) -> dict:
    """The Tools mode's Breakaway side brace (T-688): adds a thin triangular fin rising from the bed beside
    a tall thin wall or tilted face at ``point`` (part coordinates), separated by ``xy_gap`` and joined by
    tiny snap-off tabs every ``tine_spacing`` mm (or ``top_only`` near the top). ``both_sides`` mirrors the
    fin on the opposite side of a thin wall when clear. Tagged ``role: "designed_support"``; exact STEP prisms."""
    from ..handshapes import side_brace_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    t_val = None if thickness in (None, "") else float(thickness)
    r_val = None if reach in (None, "") else float(reach)
    g_val = None if xy_gap in (None, "") else float(xy_gap)
    edit = side_brace_edit(
        s.mesh, point, up, t_val, r_val, g_val, float(tine_spacing), bool(top_only), bool(both_sides), p,
        edit_id=_hand_id("side-brace", [round(v, 2) for v in point], t_val, r_val, g_val,
                         round(float(tine_spacing), 2), bool(top_only), bool(both_sides)),
    )
    return _hand(edit)


def hand_support_walls(point, up, z_gap: float | None = None, spacing: float | None = None,
                       thickness: float | None = None, xy_gap: float | None = None,
                       connect_base: bool = True, profile: dict | None = None) -> dict:
    """The Tools mode's Breakaway support walls (T-689): places a comb of thin parallel walls under the flat
    downward overhang clicked at ``point`` (part coordinates), stopping a snapped 1–2 layer Z gap below it
    (wider for PETG) and clear of adjacent side walls. Tagged ``role: "designed_support"``; exact STEP prisms."""
    from ..handshapes import support_walls_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    zg = None if z_gap in (None, "") else float(z_gap)
    sp = None if spacing in (None, "") else float(spacing)
    th = None if thickness in (None, "") else float(thickness)
    xg = None if xy_gap in (None, "") else float(xy_gap)
    edit = support_walls_edit(
        s.mesh, point, up, zg, sp, th, xg, bool(connect_base), p,
        edit_id=_hand_id("support-walls", [round(v, 2) for v in point], zg, sp, th, xg, bool(connect_base)),
    )
    return _hand(edit)


def hand_bed_anchor(point, up, diameter: float | None = None, pad_layers: int | None = None,
                    gap: float | None = None, tab_width: float | None = None, around: bool = False,
                    count: int = 3, profile: dict | None = None) -> dict:
    """The Tools mode's Snap-off bed anchor (T-690): places a flat round hold-down pad on the bed outside
    a curved or small base edge at ``point`` (or ``count`` pads evenly spaced ``around`` the base), linked
    by a 1-layer twist-off tab. Tagged ``role: "designed_support"``; exact STEP cylinder + prism."""
    from ..handshapes import bed_anchor_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    pt = None if point is None else [float(v) for v in point]
    d = None if diameter in (None, "") else float(diameter)
    pl = None if pad_layers in (None, "") else int(pad_layers)
    g = None if gap in (None, "") else float(gap)
    tw = None if tab_width in (None, "") else float(tab_width)
    edit = bed_anchor_edit(
        s.mesh, pt, up, d, pl, g, tw, bool(around), int(count), p,
        edit_id=_hand_id("bed-anchor", None if pt is None else [round(v, 2) for v in pt],
                         d, pl, g, tw, bool(around), int(count)),
    )
    return _hand(edit)


def hand_support_pillar(point, up, diameter: float | None = None, z_gap: float | None = None,
                        tip: float | None = None, foot: float | None = None, profile: dict | None = None) -> dict:
    """The Tools mode's Support pillar (T-691): places a snap-off post with a wide bed foot (or narrow bottom
    tip when landing on the part) and small contact cap stopping a snapped 1–2 layer Z gap below the clicked
    downward overhang spot ``point``. Tagged ``role: "designed_support"``; exact stacked STEP cylinders."""
    from ..handshapes import support_pillar_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    d = None if diameter in (None, "") else float(diameter)
    zg = None if z_gap in (None, "") else float(z_gap)
    tp = None if tip in (None, "") else float(tip)
    ft = None if foot in (None, "") else float(foot)
    edit = support_pillar_edit(
        s.mesh, point, up, d, zg, tp, ft, p,
        edit_id=_hand_id("support-pillar", [round(v, 2) for v in point], d, zg, tp, ft),
    )
    return _hand(edit)


def hand_hole_plug(point, up, z_gap: float | None = None, xy_gap: float | None = None,
                   thickness: float | None = None, pull_tab: float | None = None,
                   profile: dict | None = None) -> dict:
    """The Tools mode's Pull-out hole plug (T-692): places a slim vertical breakaway blade inside the
    sideways cylindrical hole clicked at ``point`` (Ø6 mm+, ideal for ≥ 8 mm holes that must stay round)
    with a snapped 1–2 layer top/bottom Z gap and a self-supporting pull tab for pliers. Tagged
    ``role: "designed_support"``; single exact STEP prism."""
    from ..handshapes import hole_plug_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    zg = None if z_gap in (None, "") else float(z_gap)
    xg = None if xy_gap in (None, "") else float(xy_gap)
    th = None if thickness in (None, "") else float(thickness)
    ptab = None if pull_tab in (None, "") else float(pull_tab)
    edit = hole_plug_edit(
        s.mesh, _load._features(), point, up, zg, xg, th, ptab, p,
        edit_id=_hand_id("hole-plug", [round(v, 2) for v in point], zg, xg, th, ptab),
    )
    return _hand(edit)


def hand_label_plate(point, up, text: str, style: str = "raised", align: str = "center", height: float = 6.0,
                     plate_height: float | None = None, depth: float | None = None, margin: float = 2.5,
                     border: bool = True, angle: float = 0.0, profile: dict | None = None) -> dict:
    """The Tools mode's Label plate (T-711): raised or recessed multi-line badge on the flat face at ``point``
    (part coordinates) for build direction ``up``, reusing the single-stroke font and reporting ``swap_layer``
    / ``swap_z_mm`` for a two-colour filament swap when facing up. Exact prisms for STEP."""
    from ..handshapes import label_plate_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    raw = profile or {}
    first_layer = raw.get("first_layer_height") or raw.get("first_layer")
    fl = None if first_layer in (None, "") else float(first_layer)
    ph = None if plate_height in (None, "") else float(plate_height)
    dep = None if depth in (None, "") else float(depth)
    edit = label_plate_edit(
        s.mesh, point, text, up, style, align, float(height), ph, dep, float(margin), bool(border), float(angle),
        p.line_width, float(p.layer_height), fl,
        edit_id=_hand_id("label-plate", [round(v, 2) for v in point], text, style, align, round(float(height), 2),
                         ph, dep, round(float(margin), 2), bool(border), round(float(angle), 1)),
    )
    return _hand(edit)


def hand_align_peg(point, up, kind: str = "peg", diameter: float = 4.0, length: float = 5.0, fit: str = "snug",
                   slot_extra: float = 1.5, angle: float = 0.0, profile: dict | None = None,
                   pattern: dict | None = None) -> dict:
    """The Tools mode's Alignment pegs & sockets (T-712, T-686): places a chamfered alignment peg (``kind="peg"``),
    matching round socket (``kind="socket"``) or anti-bind oval socket (``kind="oval"``) at ``point`` (part
    coordinates) using ``thresholds.yaml["fits"]`` and the user's calibrated fit gap. Optional ``pattern`` returns
    one edit with N exact CAD shapes."""
    from ..handshapes import align_peg_edit, apply_pattern

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    eid = _hand_id("align-peg", [round(v, 2) for v in point], kind, round(float(diameter), 2),
                   round(float(length), 2), fit, round(float(slot_extra), 2), round(float(angle), 1), pattern)
    edit = apply_pattern(
        s.mesh, point, up, pattern,
        lambda pt, sub_id: align_peg_edit(s.mesh, pt, up, kind, float(diameter), float(length), fit,
                                          float(slot_extra), float(angle), p, edit_id=sub_id),
        eid,
    )
    return _hand(edit)


def hand_dovetail(point, up, kind: str = "rail", width: float = 16.0, length: float = 24.0, depth: float = 4.5,
                  flank_deg: float = 45.0, clearance: float | None = None, end_stop: bool = False,
                  angle: float = 0.0, profile: dict | None = None, pattern: dict | None = None) -> dict:
    """The Tools mode's Sliding dovetail (T-713, T-686): adds a male dovetail rail (``kind="rail"``) or cuts a
    matching female dovetail groove (``kind="slot"``) with printable 45°–65° flanks, sliding clearance, corner
    reliefs and optional end stop. Optional ``pattern`` returns one edit with N exact CAD prisms."""
    from ..handshapes import apply_pattern, dovetail_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    clr = None if clearance in (None, "") else float(clearance)
    eid = _hand_id("dovetail", [round(v, 2) for v in point], kind, round(float(width), 2), round(float(length), 2),
                   round(float(depth), 2), round(float(flank_deg), 1), clr, bool(end_stop), round(float(angle), 1), pattern)
    edit = apply_pattern(
        s.mesh, point, up, pattern,
        lambda pt, sub_id: dovetail_edit(s.mesh, pt, up, kind, float(width), float(length), float(depth),
                                         float(flank_deg), clr, bool(end_stop), float(angle), p, edit_id=sub_id),
        eid,
    )
    return _hand(edit)


def hand_cable_channel(points, up, diameter: float = 4.0, profile_kind: str = "snap", depth: float | None = None,
                       profile: dict | None = None) -> dict:
    """The Tools mode's Cable channel / snap-in wire groove (T-714): cuts an open U-trough or 45° snap-in wire
    groove along the clicked multi-point path ``points`` (2–12 spots on one flat face, part coordinates) for a
    Ø``diameter`` mm cable. Exact prisms + revolved corners for STEP."""
    from ..handshapes import cable_channel_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    pts = [[float(v) for v in q] for q in points]
    dep = None if depth in (None, "") else float(depth)
    edit = cable_channel_edit(
        s.mesh, pts, up, float(diameter), profile_kind, dep, p,
        edit_id=_hand_id("cable", [[round(v, 2) for v in q] for q in pts], round(float(diameter), 2), profile_kind, dep),
    )
    return _hand(edit)


def hand_thread(point, up, kind: str = "external", diameter: float = 10.0, pitch: float | None = None,
                length: float = 10.0, clearance: float | None = None, profile: dict | None = None,
                pattern: dict | None = None) -> dict:
    """The Tools mode's Modelled coarse threads (T-715, T-686): adds an external 45°-flank threaded stud
    (``kind="external"``) or cuts an internal threaded hole (``kind="internal"``) from M8 (Ø8 mm) upwards for
    large fasteners and caps (refuses < 8 mm and recommends inserts/nuts). Exact helical B-rep sweep in STEP.
    Optional ``pattern`` returns one edit with N exact shapes."""
    from ..handshapes import apply_pattern, thread_edit

    s = _S._require()
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    pit = None if pitch in (None, "") else float(pitch)
    clr = None if clearance in (None, "") else float(clearance)
    eid = _hand_id("thread", [round(v, 2) for v in point], kind, round(float(diameter), 2), pit,
                   round(float(length), 2), clr, pattern)
    edit = apply_pattern(
        s.mesh, point, up, pattern,
        lambda pt, sub_id: thread_edit(s.mesh, pt, up, kind, float(diameter), pit, float(length), clr, p, edit_id=sub_id),
        eid,
    )
    return _hand(edit)


def hand_knurl(point, up, pattern: str = "diamond", pitch: float = 2.5, depth: float = 0.7,
               margin: float | None = None, profile: dict | None = None) -> dict:
    """The Tools mode's Diamond knurling & vertical grip flutes (T-716): cuts support-free 45° diamond knurling
    (mesh-only for STL/3MF) or vertical grip flutes (exact in STEP) around the upright cylindrical knob face
    clicked at ``point`` (part coordinates) for build direction ``up``."""
    from ..handshapes import knurl_edit
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    point = [float(v) for v in point]
    mg = None if margin in (None, "") else float(margin)
    edit = knurl_edit(
        s.mesh, _load._features(), point, up, pattern, float(pitch), float(depth), mg, p,
        edit_id=_hand_id("knurl", [round(v, 2) for v in point], pattern, round(float(pitch), 2),
                         round(float(depth), 2), mg),
    )
    return _hand(edit)


def face_frame(point, up) -> dict:
    """Local 2D frame, outline and snap targets for the planar face under ``point`` (part coordinates) for build
    direction ``up`` (T-685). Lets Tools mode show distances to the face's edges and drag/snap in the browser while
    every hand tool still receives one exact 3D ``point``."""
    from ..faceframe import face_frame as build_frame

    s = _S._require()
    feats = _load._features() if s.regions is not None else None
    return build_frame(s.mesh, [float(v) for v in point], [float(v) for v in up], features=feats)


def hand_layer_view(up, kind: str, data: bytes | None = None, op: str = "cut",
                    pieces: list[int] | None = None, profile: dict | None = None,
                    meta: dict | None = None) -> dict:
    """2D layer-by-layer cross-section preview for print tricks (T-684: strength gaps, closed magnet pocket,
    counterbore/pocket bridge). Slices the current part and the pending edit's triangle mesh (``data``, float32 bytes)
    at the ~5 layers that matter using ``slicer.section``."""
    from ..layerview import layer_preview

    s = _S._require()
    if data is None:
        raise ValueError("Missing preview mesh for layer view")
    raw = bytes(data) if not isinstance(data, (bytes, bytearray, memoryview)) else data
    tris = np.frombuffer(raw, dtype="<f4").reshape(-1, 3, 3)
    p = Profile.from_dict(profile)
    raw = profile or {}
    first_layer = raw.get("first_layer_height") or raw.get("first_layer")
    wall_loops = int(raw.get("wall_loops") or raw.get("walls") or 3)
    return layer_preview(
        s.mesh, [float(v) for v in up], kind, tris,
        op=op, layer_height=float(p.layer_height),
        first_layer=float(first_layer) if first_layer else None,
        line_width=float(p.line_width), wall_loops=wall_loops,
        pieces=pieces, meta=meta,
    )


def set_fit(region: int, up, partner_mm: float | None = None, fit: str = "sliding", profile: dict | None = None) -> dict:
    """Say what goes into a round hole (or what a round post goes into): the mating part's diameter
    and the fit ("press", "snug", "sliding", "loose"). Returns the diameter to model and why; design()
    then offers the resize as an edit. ``partner_mm`` None forgets it."""
    from ..features import accepted, fit_size_messages
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    feats = {f["region"]: f for f in accepted(_load._features())}
    if region not in feats:
        raise ValueError(f"Face {region} is not a round hole or post")
    if partner_mm is None:
        s.fits.pop(region, None)
        return {"region": region}
    squeeze = _warp_squeeze_hole(feats[region], up)
    size, told = fit_size_messages(feats[region], float(partner_mm), fit, up, Profile.from_dict(profile), squeeze)
    s.fits[region] = {"partner_mm": float(partner_mm), "fit": fit, "warp_mm": squeeze}
    s.fasteners.pop(region, None)  # one size per hole
    return {"region": region, "suggested_mm": round(size, 2), "modelled_mm": round(feats[region]["diameter"], 2),
            **_told(told + _coarse_note(region)), "warp_mm": round(squeeze, 3)}


def set_fastener(region: int, up, size: str | None = "M3", use: str = "screw", profile: dict | None = None) -> dict:
    """Say what fastens into a round hole: ``size`` ("M2"–"M6") and ``use`` ("screw" cut straight into
    the plastic, "insert" heat-set insert, "nut_top" bolt with a nut in a pocket at the upper end,
    "nut_side" nut pushed in from the side, "bolt" through). Returns the hole size, depth, wall and
    nut pocket to model, and the slicer fix; design() then offers the changes. ``size`` None forgets it."""
    from ..features import accepted, fastener_plan
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    feats = {f["region"]: f for f in accepted(_load._features())}
    if region not in feats or feats[region]["type"] != "hole":
        raise ValueError(f"Face {region} is not a round hole")
    if size is None:
        s.fasteners.pop(region, None)
        return {"region": region}
    plan = fastener_plan(s.mesh, feats[region], size, use, up, Profile.from_dict(profile))
    s.fasteners[region] = {"size": size, "use": use}
    s.fits.pop(region, None)  # one size per hole: the fastener's
    return {"region": region, **plan, **_told(plan["explanation_messages"] + _coarse_note(region))}


def fastener_suggestions(up, profile: dict | None = None) -> dict:
    """Grouped screw / insert / nut sizing suggestions for round holes near standard metric sizes."""
    from ..features import suggest_fasteners
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    return {"suggestions": suggest_fasteners(s.mesh, _load._features(), up, Profile.from_dict(profile))}


SAME_SIZE_MM = 0.05  # round features this close in diameter (and of one kind) count as the same, for "apply to all"


def round_features(up, profile: dict | None = None) -> dict:
    """Every round hole and peg the user can set a fit on (the Tolerances step, T-570): ``features`` with region,
    ``kind`` (hole / peg), diameter, axis, centre, length (part coordinates), ``same`` (regions of the same kind and
    size, for "apply to all"), what is set on it (``fit``: partner_mm + fit, or ``fastener``: size + use) and
    ``printed_mm``, the size it comes out at on this printer: the user's measured hole / outer error when they
    measured it (``printed_from``: "measured"), else the typical undersize of small holes ("typical"). Plus
    ``tolerance`` (the fit gaps in use, see tolerance())."""
    from ..features import accepted
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    p = Profile.from_dict(profile)
    holes_t = load_data("thresholds")["holes"]
    typical = float(np.mean(holes_t["typical_undersize_mm"]))
    hole_err, outer_err = p.material.get("hole_error_mm"), p.material.get("outer_error_mm")
    feats = [f for f in accepted(_load._features()) if f["type"] in ("hole", "boss") and f.get("full_circle")]
    out = []
    for f in feats:
        hole = f["type"] == "hole"
        d = float(f["diameter"])
        if hole and hole_err is not None:
            printed, source = d + float(hole_err), "measured"
        elif not hole and outer_err is not None:
            printed, source = d + float(outer_err), "measured"
        elif hole and d <= holes_t["undersize_up_to_mm"]:
            printed, source = d - typical, "typical"
        else:
            printed, source = d, "typical"
        same = [g["region"] for g in feats if g["type"] == f["type"] and abs(float(g["diameter"]) - d) <= SAME_SIZE_MM]
        out.append({"region": int(f["region"]), "kind": "hole" if hole else "peg", "diameter": round(d, 2),
                    "axis": [float(x) for x in f["axis"]], "center": [float(x) for x in f["center"]], "length": round(float(f["length"]), 2),
                    "same": same, "fit": s.fits.get(f["region"]), "fastener": s.fasteners.get(f["region"]),
                    "printed_mm": round(printed, 2), "printed_from": source})
    return {"features": out, "tolerance": _check.tolerance(profile)}


def _told(messages: list[dict]) -> dict:
    """``explanation`` and its whole-sentence ``explanation_messages`` (T-643)."""
    return {"explanation": story(messages), "explanation_messages": messages}


def _coarse_note(region: int) -> list[dict]:
    """A warning to add when the hole / post ``region`` was exported with too few facets (coarse_facets):
    its measured size, and so the advice, is off by about the facets' error."""
    from ..checks import coarse_surfaces

    s = _S._require()
    if s.coarse is None:
        s.coarse = coarse_surfaces(s.mesh)
    pts = s.mesh.triangles[s.regions == region].reshape(-1, 3)
    for c in s.coarse:
        lo, hi = np.array(c["bbox"]) + [[-0.01], [0.01]]
        if len(pts) and np.all((pts >= lo) & (pts <= hi)):
            return [{"key": "fit.coarse_facets", "params": {"error": round(c["error_mm"], 2)}}]
    return []


def split(profile: dict | None = None, joint: str = "pins", purpose: str = "fit", loads: list[dict] | None = None,
          plane: dict | None = None) -> dict:
    """A part too big for the printer, cut flat into pieces that fit (split.py), joined with alignment
    pins or (``joint`` "dovetail") a sliding dovetail: each piece's ``edits`` (cut the rest away, then
    the pin holes) to apply to the part and its print ``rotation``, the pin as triangles
    (``pin.stl_triangles``, float32) and how many, and a plain explanation. Keeps the cut away from the
    weak spot of the last strength check, and uses the snug gap from the fit test print. ``purpose``
    "supports": cut a part that fits so each piece, turned its own best way, needs much less support
    (split.support_cut; each piece's ``rotation`` is then that way); raises when no cut helps enough.
    ``purpose`` "strength" (needs ``loads``, as for strength): cut so each piece prints its own strong way and
    together they hold clearly more (split.strength_cut), the glued face where little load crosses it.
    ``purpose`` "placed" (T-675, needs ``plane``: {axis, at?, point?, angle?}): cut along a plane the user placed."""
    from ..split import placed_split, split_plan

    s = _S._require()
    p = Profile.from_dict(profile)
    gap = (p.material.get("fit_gap_mm") or {}).get("snug")
    if joint not in ("pins", "dovetail"):
        raise ValueError('joint is "pins" or "dovetail"')
    weak = s.weak_spot[0] if s.weak_spot else None
    if purpose == "fit":
        return split_plan(s.mesh, p.printer["bed"], weak, gap, joint)
    if purpose == "placed":
        if not isinstance(plane, dict):
            raise ValueError('purpose "placed" needs a plane (axis and position or point)')
        return placed_split(s.mesh, p.printer["bed"], axis=plane.get("axis", 0), at=plane.get("at"),
                            point=plane.get("point"), angle=float(plane.get("angle", 0.0)), fit_gap_mm=gap, joint=joint)
    if purpose == "strength":
        return _strength_split(s, p, gap, joint, weak, loads)
    if purpose != "supports":
        raise ValueError('purpose is "fit", "supports", "strength" or "placed"')
    from ..split import _half, support_cut

    cut = support_cut(s.mesh, _orient.orientation_settings(p), p)
    if cut is None:
        raise ValueError("No straight cut makes the pieces need much less support: print it in one piece")
    plan = split_plan(s.mesh, p.printer["bed"], weak, gap, joint, force=(cut["axis"], [cut["cut"]]))
    for i, (piece, up) in enumerate(zip(plan["pieces"], cut["ups"])):
        piece["rotation"] = print_rotation(_half(s.mesh, cut["axis"], cut["cut"], i == 0), up, p.printer["bed"], _orient._moving(p))[0].tolist()
    _why_cut(plan, {"key": "split.supports", "params": {"pieces": round(cut["pieces_mm3"] / 1000, 1), "whole": round(cut["whole_mm3"] / 1000, 1)}})
    plan["support_mm3"] = {"whole": round(cut["whole_mm3"]), "pieces": round(cut["pieces_mm3"])}
    return plan


def _why_cut(plan: dict, why: dict) -> None:
    """Say why a part that fits is cut, in place of the "cut so the pieces fit the bed" sentence."""
    plan["explanation_messages"] = [why if m["key"] == "split.cut" else m for m in plan["explanation_messages"]]
    plan["explanation"] = story(plan["explanation_messages"])


def _strength_split(s: _S.Session, p: Profile, gap, joint: str, weak, loads: list[dict] | None) -> dict:
    """split(purpose="strength"): the cut, each piece turned its strong way, and what it buys (T-347)."""
    from ..split import _half, split_plan, strength_cut

    if not loads:
        raise ValueError("Set where it is held and the load first (Holds and Loads)")
    cut = strength_cut(s.mesh, _strength._load_case(loads), p, _strength._shells(p))
    if cut is None:
        raise ValueError("No straight cut makes it clearly stronger: print it in one piece")
    plan = split_plan(s.mesh, p.printer["bed"], weak, gap, joint, force=(cut["axis"], [cut["cut"]]))
    for i, (piece, up) in enumerate(zip(plan["pieces"], cut["ups"])):
        piece["rotation"] = print_rotation(_half(s.mesh, cut["axis"], cut["cut"], i == 0), up, p.printer["bed"], _orient._moving(p))[0].tolist()
    _why_cut(plan, {"key": "split.strength", "params": {k: _strength._safety_message(cut[k]) for k in ("safety", "whole_safety", "joint_safety")}})
    plan["safety"] = {k: round(float(cut[k]), 2) for k in ("whole_safety", "safety", "joint_safety")}
    return plan


def set_gap(face_a: int, face_b: int, up, partner_mm: float | None = None, fit: str = "sliding", profile: dict | None = None) -> dict:
    """A slot or tab between two flat faces the user picked: their distance and which it is (slot:
    empty between them, tab: plastic between). With ``partner_mm`` (thickness of what goes in, or of
    the slot the tab goes into) and ``fit``: the size to model and why; design() then offers moving both
    faces as an edit. If a warping simulation ran for this orientation, how much the gap closes as the
    part curls is added. ``partner_mm`` None only measures (and forgets a size given before)."""
    from ..features import flat_pair, gap_size_messages
    from ..regions import find_regions

    s = _S._require()
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    a, b = sorted((int(face_a), int(face_b)))
    pair = flat_pair(s.mesh, s.regions, a, b)
    out = {"faces": [a, b], "kind": pair["kind"], "distance_mm": round(pair["distance_mm"], 3), "plane": pair["plane"]}
    if partner_mm is None:
        s.gaps.pop((a, b), None)
        return out
    closing = _warp_closing_pair(pair, a, b, up)
    size, told = gap_size_messages(pair, float(partner_mm), fit, up, Profile.from_dict(profile), closing)
    s.gaps[(a, b)] = {"partner_mm": float(partner_mm), "fit": fit, "warp_mm": closing}
    return {**out, "suggested_mm": round(size, 2), **_told(told), "warp_mm": round(closing, 3)}


def _warp_points(up):
    """(model, displacement at points) from the last warping run, if it was for ``up``."""
    s = _S._require()
    w = s.warp
    if w is None or np.dot(w["up"], np.asarray(up, float) / np.linalg.norm(up)) < 0.999:
        return None
    from ..strength import sample_nodes

    return lambda pts: sample_nodes(w["model"], w["u"], np.asarray(pts, float) @ w["turn"].T)


def _warp_closing_pair(pair: dict, a: int, b: int, up) -> float:
    """How much a slot narrows (or a tab thickens) as the part curls, by the warping simulation (mm, ≥ 0)."""
    at = _warp_points(up)
    if at is None:
        return 0.0
    s = _S._require()
    ua = at(s.mesh.triangles[s.regions == a].mean(axis=1)).mean(axis=0)
    ub = at(s.mesh.triangles[s.regions == b].mean(axis=1)).mean(axis=0)
    e = pair["centre_b"] - pair["centre_a"]
    e = e / np.linalg.norm(e)
    grow = float((ub - ua) @ e)  # how much the faces move apart
    return max(-grow if pair["kind"] == "slot" else grow, 0.0)


def _warp_squeeze_hole(feature: dict, up) -> float:
    """How much a hole closes (or a post grows) across its narrowest way as the part curls (mm, ≥ 0):
    the wall's movement toward the axis on opposite sides."""
    at = _warp_points(up)
    if at is None:
        return 0.0
    s = _S._require()
    tris = s.mesh.triangles[s.regions == feature["region"]]
    pts = tris.mean(axis=1)
    axis = np.asarray(feature["axis"], float)
    radial = pts - np.asarray(feature["center"], float)
    radial -= np.outer(radial @ axis, axis)
    radial /= np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1e-9)
    inward = -(at(pts) * radial).sum(axis=1)  # + = the wall moves toward the axis
    # Diameter change per direction: both sides of the hole along it.
    angle = np.arctan2(radial @ np.cross(axis, radial[0]), radial @ radial[0])
    bins = np.round(angle / (np.pi / 8)).astype(int) % 8  # opposite sides share a bin
    change = np.bincount(bins, inward, minlength=8) / np.maximum(np.bincount(bins, minlength=8), 1) * 2
    squeeze = float(change.max())
    return max(squeeze if feature["type"] == "hole" else -float(change.min()), 0.0)


def tag_feature(region: int, tag: str | None) -> dict:
    """Confirm or correct a detected feature: ``tag`` "hole", "boss" or "none" (not a feature);
    None forgets the answer. Rejected holes get no edits and no hole findings."""
    from ..features import TAGS
    from ..regions import find_regions

    s = _S._require()
    if tag is not None and tag not in TAGS:
        raise ValueError(f"tag must be one of {TAGS}")
    if s.regions is None:
        s.regions = find_regions(s.mesh)
    if tag is None:
        s.tags.pop(int(region), None)
    else:
        s.tags[int(region)] = tag
    return {"features": _load._features()}


HOLE_RULES = {"hole_closes", "small_hole_undersized", "insert_wall_thin", "screw_wall_thin", "sideways_hole_oval", "bridge_sag", "hole_starts_midair"}


def _drop_rejected(findings: list[dict], mesh: Mesh, r: np.ndarray) -> list[dict]:
    """Remove hole findings at features the user said aren't holes (by distance to the feature's axis)."""
    s = _S._require()
    if not any(t == "none" for t in s.tags.values()) or s.regions is None:
        return findings
    from ..features import detect_features

    rejected = []
    for f in detect_features(mesh, s.regions, s.tags):
        if f["tag"] == "none":
            rejected.append((np.asarray(_to_print_frame(mesh, r, f["center"])), r @ np.asarray(f["axis"]), f["radius"], f["length"]))

    def at_rejected(finding) -> bool:
        if finding["rule"] not in HOLE_RULES or not finding.get("bbox"):
            return False
        mid = (np.asarray(finding["bbox"][0]) + np.asarray(finding["bbox"][1])) / 2
        for c, axis, radius, length in rejected:
            along = (mid - c) @ axis
            if np.linalg.norm(mid - c - along * axis) <= radius + 1.0 and abs(along) <= length / 2 + radius:
                return True
        return False

    return [f for f in findings if not at_rejected(f)]


def _to_print_frame(mesh: Mesh, r: np.ndarray, point) -> list[float]:
    """Part-frame point -> coordinates of the oriented part shown on the bed (print rotation ``r``)."""
    return _print_frame_map(mesh, r)(np.asarray(point, float)).tolist()


def _print_frame_map(mesh: Mesh, r: np.ndarray):
    """Part-frame points (… × 3) -> the print frame of ``orient(mesh, r)``, where check's findings are."""
    pts = mesh.triangles.reshape(-1, 3) @ r.T
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    shift = np.array([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])
    return lambda p: np.asarray(p) @ r.T + shift


def _part_frame_map(mesh: Mesh, r: np.ndarray):
    """Print-frame points (… × 3) -> part coordinates (inverse of ``_print_frame_map``)."""
    pts = mesh.triangles.reshape(-1, 3) @ r.T
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    shift = np.array([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])
    return lambda p: (np.asarray(p) - shift) @ r
