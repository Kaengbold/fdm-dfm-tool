"""Yielding (T-726): plastic that bends and stays bent before it breaks.

The strength check is linear: the stress grows with the load until it reaches the plastic's strength, and
there it says "breaks". Tough plastics don't snap there: past their yield point they stretch at about the
same stress, the load moves to the cubes beside them, and only when the stretch reaches the strain at break
does the part tear. Let go, they spring back by the elastic part only: what is left is the permanent bend.

Here the plastic is elastic up to its in-plane strength, then flat (elastic, perfectly plastic, von Mises),
solved by the secant method of deformation plasticity (Hencky): a cube that is past yield gets the stiffness
that puts its stress back on the yield stress for the strain it has, and the part is solved again, until
nothing changes. The load only grows (one load, scaled), which is where that method holds. Strain is the
cube's equivalent strain, von Mises stress / secant stiffness (Poisson's effect on it left out).

The strain at break per material is in thresholds.yaml (``yielding``, with sources); a material without one
(TPU: an elastomer with no yield point; nylon blends: too varied) isn't followed. The layers still part like
glass: their bond doesn't yield (a crack between layers stays the "layers" way to break, from the stresses
of the yielded part).
"""
from __future__ import annotations

import numpy as np

from .fea import element_stress, rotate_stiffness
from .orientation import rotation_to_z
from .profile import Profile, load_data
from .strength import LoadCase, _solve, material_for, von_mises

ROUNDS = 25  # secant solves at most
SETTLED = 0.01  # stop when no cube's stiffness share changes by more than this
FLOOR = 0.002  # a fully yielded cube keeps this share of its stiffness (the solve needs some)
COLLAPSE = 20.0  # moving this many times as far as the springy part alone: the part folds (a hinge formed)


def break_strain(profile: Profile) -> float | None:
    """Strain at break in the layer plane (0..1) for the profile's material, None when it isn't followed."""
    table = load_data("thresholds")["yielding"]["break_strain_pct"]
    m = profile.material
    pct = table.get(profile.material_id, table.get(m.get("based_on", "")))
    return None if pct is None else float(pct) / 100


def yielding(case: LoadCase, up, profile: Profile, scale: np.ndarray, start: np.ndarray | None = None) -> dict | None:
    """Follow the part past yield under ``case``'s full load. ``scale``: the stiffness and strength share per
    cube (shells or the G-code), ``start``: a displacement to start the solves from (the run's). None when the material isn't
    followed. Result: ``yields`` (False: springy all the way, nothing changes), ``yield_share`` (share of the
    load where it starts), ``strain_pct`` (largest stretch, outside the cubes left out at supports and loads),
    ``break_strain_pct``, ``breaks``, ``collapses``, ``max_mm`` (largest movement under the load),
    ``set_mm`` (largest bend left after letting go), ``yielded`` (cubes past yield), and the fields ``u``
    (under the load) and ``u_set`` (left after)."""
    eps_b = break_strain(profile)
    if eps_b is None:
        return None
    mat = material_for(profile)
    c = rotate_stiffness(mat.stiffness_print_frame(), rotation_to_z(up))
    e, sy = mat.e_xy, mat.strength_xy
    ok = ~case.ignore
    u_elastic, info = _solve(case, c, scale, e, x0=start)  # springy all the way (the run may have bent it large)
    if info != 0:
        return None
    vm = von_mises(element_stress(case.model, c, scale, u_elastic))
    ratio = vm / (sy * np.maximum(scale, 1e-3))
    worst = float(ratio[ok].max(initial=0))
    out = {"break_strain_pct": eps_b * 100, "yield_share": float(1 / worst) if worst > 0 else float("inf")}
    elastic_max = float(np.linalg.norm(u_elastic, axis=1).max(initial=0))
    if worst <= 1:
        strain = vm / (e * np.maximum(scale, 1e-3))
        return {**out, "yields": False, "breaks": False, "collapses": False, "strain_pct": float(strain[ok].max(initial=0) * 100),
                "max_mm": elastic_max, "set_mm": 0.0, "yielded": 0, "u": u_elastic, "u_set": np.zeros_like(u_elastic)}

    share = np.ones(len(scale))  # each cube's secant stiffness / its elastic stiffness
    u = u_elastic
    settled = collapses = False
    for _ in range(ROUNDS):
        u_new, info = _solve(case, c, scale * share, e, x0=u)
        if info != 0 or not np.isfinite(u_new).all() or np.linalg.norm(u_new, axis=1).max() > COLLAPSE * elastic_max:
            collapses = True
            break
        u = u_new
        strain = von_mises(element_stress(case.model, c, scale * share, u)) / (e * np.maximum(scale * share, 1e-9))
        target = np.clip(np.where(e * strain > sy, sy / np.maximum(e * strain, 1e-12), 1.0), FLOOR, 1.0)
        change = float(np.abs(target - share).max())
        share = target
        if change < SETTLED:
            settled = True
            break
    collapses = collapses or not settled and bool((share[ok] <= FLOOR * 1.01).any())
    strain = von_mises(element_stress(case.model, c, scale * share, u)) / (e * np.maximum(scale * share, 1e-9))
    top = float(strain[ok].max(initial=0))
    u_set = u - u_elastic  # letting go springs back by the elastic answer (unloading is elastic)
    return {**out, "yields": True, "breaks": bool(collapses or top >= eps_b), "collapses": bool(collapses),
            "strain_pct": top * 100, "max_mm": float(np.linalg.norm(u, axis=1).max(initial=0)),
            "set_mm": float(np.linalg.norm(u_set, axis=1).max(initial=0)), "yielded": int((share[ok] < 0.999).sum()),
            "settled": settled, "u": u, "u_set": u_set}
