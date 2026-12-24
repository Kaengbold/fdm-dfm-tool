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
    lock = {"material": p.material_id, "nozzle": p.nozzle}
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
        strength = {"kept": r["kept"], "hold": r["hold"], "weak": r["weak"], "guesses": guesses}
        if r["up"] is not None:
            lock.update(up=r["up"], walls=r["walls"], infill=shells.infill, top=shells.top, bottom=shells.bottom)
    with stage(share, 1.0):
        out = _strength.optimize(goal=goal, depth="fast", profile=d, constraints=lock, faces=faces)
    if not out["options"]:
        raise ValueError(out.get("explanation") or "Nothing could be checked.")
    return {"ask": False, "option": out["options"][0], "strength": strength, "result": out}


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
