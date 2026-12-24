from __future__ import annotations

from ..profile import Profile
from ..progress import stage
from . import check as _check
from . import design as _design
from . import load as _load
from . import orientation as _orient
from . import session as _S
from . import strength as _strength


def quick_print(goal: str = "strong", carry: str = "unsure", profile: dict | None = None, hold: dict | None = None,
                faces: dict | None = None) -> dict:
    """Quick print (T-773): one good enough way to print the part, without holds or loads from the user (quick.py).

    ``goal`` as in ``optimize``; ``carry``: nothing / light / heavy / unsure. ``profile``: printer, material and nozzle
    (all three are kept as they are). Strong, and any goal for something heavy, places the part for strength; then the
    result may be ``{"ask": True, "guesses": [{id, kind: holes | face, regions, point, normal}]}``: it depends on where
    the part is held, so ask the user and call again with ``hold`` = {"guess": id}, {"regions": [ids]} or {"any": True}
    (they don't know either).

    Otherwise ``{"ask": False, "option": the option as in optimize, "strength": None | {"kept", "hold", "guesses"}}``.
    The option has no safety number: nothing here knows the real load. ``strength`` is None when it wasn't looked at
    (another goal) and ``{"kept": None}`` when it couldn't be (no flat face to hold the part by, too thin)."""
    from .. import optimizer, quick
    from ..features import accepted
    from ..regions import find_regions, region_info

    if goal not in optimizer.GOALS:
        raise ValueError(f"Unknown goal: {goal} (use one of {', '.join(optimizer.GOALS)})")
    if carry not in quick.CARRIES:
        raise ValueError(f"Unknown carry: {carry} (use one of {', '.join(quick.CARRIES)})")
    s = _S._require()
    d = dict(profile or {})
    d.pop("goal", None)
    p = Profile.from_dict(d)
    # Thinner layers for looks and thicker ones for speed, or Quality and Fast would make the same file.
    layer = {"quality": 0.4, "fast": 0.7}.get(goal, 0.5) * float(p.nozzle)
    if goal == "fast" and quick.uses_strength(goal, carry):
        layer = 0.5 * float(p.nozzle)  # thick layers bond worse
    lock = {"material": p.material_id, "nozzle": p.nozzle, "layer_height": round(round(layer / 0.02) * 0.02, 2)}
    strength = None
    share = 0.0
    if quick.uses_strength(goal, carry):
        share = 0.7
        if s.regions is None:
            s.regions = find_regions(s.mesh)
        infos = region_info(s.mesh, s.regions, accepted(_load._features()))
        shells = optimizer._plan_shells(p, goal)
        with stage(0.0, share):
            r = quick.plan(s.mesh, s.regions, infos, p, _orient.orientation_settings(p), goal=goal, carry=carry, hold=hold,
                           shells=shells, grams=lambda model, up, sh: _strength._grams_minutes_of(model, up, sh, p, s.mesh)[0])
        guesses = [{**g, "point": infos[g["regions"][0]]["centroid"], "normal": infos[g["regions"][0]]["normal"]} for g in r["guesses"]]
        if r["ask"]:
            return {"ask": True, "guesses": guesses}
        strength = {"kept": r["kept"], "gain": r["gain"], "hold": r["hold"], "weak": r["weak"], "guesses": guesses}
        if r["up"] is not None:
            lock.update(up=r["up"], walls=r["walls"], infill=shells.infill, top=shells.top, bottom=shells.bottom)
    with stage(share, 1.0):
        out = _strength.optimize(goal=goal, depth="fast", profile=d, constraints=lock, faces=faces)
    if not out["options"]:
        raise ValueError(out.get("explanation") or "Nothing could be checked.")
    return {"ask": False, "option": out["options"][0], "strength": strength, "result": out}


AS_IT_CAME = {"up": [0.0, 0.0, 1.0], "layer_height": 0.2, "walls": 2, "infill": 0.15, "top": 5, "bottom": 3}  # a slicer's defaults


def _plan_row(option: dict) -> dict:
    return {k: option[k] for k in ("up", "minutes", "total_g", "support_g", "walls", "infill", "layer_height")}


def quick_compare(profile: dict | None = None, carry: str = "unsure", hold: dict | None = None, faces: dict | None = None,
                  goals: list[str] | None = None) -> dict:
    """What the goals cost next to each other: ``{"as_it_came": row, "goals": {goal: row}}``, a row being {up, minutes,
    total_g, support_g, walls, infill, layer_height}. ``as_it_came``: the way it lies in the file with a slicer's usual
    settings. ``profile``, ``carry``, ``hold`` and ``faces`` as in ``quick_print``; ``goals``: only these (an empty list:
    just ``as_it_came``, which is quick)."""
    d = dict(profile or {})
    d.pop("goal", None)
    p = Profile.from_dict(d)
    want = ["strong", "quality", "light", "fast"] if goals is None else list(goals)
    out = {"as_it_came": None, "goals": {}}
    with stage(0.0, 0.2 if want else 1.0):
        r = _strength.optimize(goal="balanced", depth="fast", profile=d,
                               constraints={"material": p.material_id, "nozzle": p.nozzle, **AS_IT_CAME})
    if r["options"]:
        out["as_it_came"] = _plan_row(r["options"][0])
    for i, goal in enumerate(want):
        with stage(0.2 + 0.8 * i / len(want), 0.2 + 0.8 * (i + 1) / len(want)):
            q = quick_print(goal, carry, d, hold, faces)
            if q["ask"]:  # good for all the likely holds: the user is only comparing
                q = quick_print(goal, carry, d, {"any": True}, faces)
        out["goals"][goal] = _plan_row(q["option"])
    return out


def quick_design(up, profile: dict | None = None, findings: list[dict] | None = None, weak: dict | None = None) -> dict:
    """Design changes for Quick print (T-776, quickdesign.py): ``{"small": [edits], "offers": [edits]}`` as ``design``
    gives them. ``small`` only take a little plastic away where the check found something (a teardrop roof in a sideways
    hole, rounded bed corners, a chamfer at the bed), so they can go in by themselves. ``offers`` add plastic or change a
    fit (ribs in a weak corner, thicker walls, a filled ledge): show each one and ask first. ``findings``: check's for
    this ``up``; ``weak``: ``quick_print``'s ``strength["weak"]``, where a rib helps most."""
    from .. import quickdesign

    s = _S._require()
    p = Profile.from_dict(profile)
    if findings is None:
        findings = _check.check(up, profile)["findings"]
    d = _design.design(up, profile, findings=findings)
    out = quickdesign.pick(s.mesh, d["edits"], d["features"], findings, up, p, weak, s.kind != "organic")
    for e in out["offers"]:
        if e.get("intent"):
            _load._cad_refs(e["intent"])
    return out


def print_lines(up, profile: dict | None = None, settings: dict | None = None) -> dict:
    """The print as lines, layer by layer, for the 3D preview when there is no G-code (layerview.print_lines)."""
    from ..checks import orient
    from ..layerview import print_lines as lines
    from ..placement import print_rotation

    s = _S._require()
    p = Profile.from_dict(profile)
    rotation, _ = print_rotation(s.mesh, up, p.printer["bed"], _orient._moving(p))
    return lines(orient(s.mesh, rotation), p, dict(settings or {}))
