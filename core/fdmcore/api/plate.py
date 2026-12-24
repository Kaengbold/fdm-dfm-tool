"""Several different parts on one plate (T-777). The session holds one part at a time, so the page loads and plans the
parts one after the other and puts each one here as it prints; then they are laid out and written into one file."""

from __future__ import annotations

import numpy as np

from ..checks import orient
from ..mesh import Mesh
from ..placement import _slender, arrange_plates, print_rotation
from ..profile import Profile
from . import export as _export
from . import orientation as _orient
from . import session as _S

SUPPORT_REACH_MM = 3.0  # tree supports stand a little outside the part's outline

_parts: dict[str, dict] = {}  # key -> {"mesh": as it prints, "name", "settings", "fine", "outline", "reach", "keep"}


def _reach(settings: dict) -> float:
    """How far a brim and supports go beyond the part's outline (mm)."""
    brim = float(settings.get("brim_width") or 0) if settings.get("brim_type") not in (None, "no_brim") else 0.0
    return max(brim, SUPPORT_REACH_MM if str(settings.get("enable_support", "0")) == "1" else 0.0)


def plate_put(key: str, up, profile: dict | None = None, settings: dict | None = None, fine_layers: list[dict] | None = None) -> dict:
    """Keep the loaded part for the plate, turned to print with ``up`` on top, with its own slicer ``settings`` and
    ``fine_layers`` (as in ``export``). A ``key`` used before is replaced. Returns its triangles as it prints (f32,
    centred on x = y = 0, resting on z = 0), ``size_mm`` and ``fits`` (alone on this printer's bed)."""
    import shapely

    s = _S._require()
    p = Profile.from_dict(profile)
    moving = _orient._moving(p)
    rotation, fit = print_rotation(s.mesh, up, p.printer["bed"], moving)
    mesh = orient(s.mesh, rotation)
    points = mesh.triangles.reshape(-1, 3)
    size = np.ptp(points, axis=0)
    conf = _export._export_brim_settings(p, dict(settings or {}), set())
    hull = shapely.multipoints(points[:, :2]).convex_hull
    _parts[key] = {"mesh": mesh, "name": s.name, "settings": conf, "fine": list(fine_layers or []), "reach": _reach(conf),
                   "outline": np.asarray(shapely.geometry.polygon.orient(hull).exterior.coords)[:-1], "keep": bool(moving and _slender(points, size))}
    return {"triangles": points.astype(np.float32).tobytes(), "size_mm": [round(float(v), 2) for v in size], "fits": fit["fits"],
            "reason": fit.get("reason")}


def plate_arrange(keys: list[str], profile: dict | None = None) -> dict:
    """Lay the kept parts ``keys`` out on as few plates as they need: ``{"plates": [[{key, x, y, turned}]], "refused":
    [keys]}`` (placement.arrange_plates). Parts not named are forgotten."""
    for key in set(_parts) - set(keys):
        del _parts[key]
    p = Profile.from_dict(profile)
    plates, refused = arrange_plates([{"key": k, **{n: _parts[k][n] for n in ("outline", "reach", "keep")}} for k in keys], p.printer["bed"])
    return {"plates": plates, "refused": refused}


def _placed(item: dict) -> np.ndarray:
    tri = _parts[item["key"]]["mesh"].triangles
    if item.get("turned"):
        tri = np.stack([-tri[..., 1], tri[..., 0], tri[..., 2]], axis=-1)
    return tri + [item["x"], item["y"], 0.0]


def plate_export(items: list[dict], profile: dict | None = None) -> bytes:
    """One plate of ``plate_arrange`` as a 3MF: every part its own object, where it stands, with its own settings. The
    same file for OrcaSlicer, Bambu Studio, PrusaSlicer and Cura."""
    from ..export3mf import export_3mf_objects

    p = Profile.from_dict(profile)
    bed = p.printer["bed"]
    out = []
    for item in items:
        part = _parts[item["key"]]
        ranges = [{k: float(r[k]) for k in ("z0", "z1", "layer_height")} for r in part["fine"]]
        out.append((_placed(item), part["name"], part["settings"], ranges))
    return export_3mf_objects(out, bed_center=(bed[0] / 2, bed[1] / 2))


def plate_lines(items: list[dict], profile: dict | None = None) -> dict:
    """The whole plate as printed lines for the layer preview, in the form of ``print_lines``. The parts may have
    different layer heights: the layers are those of all parts, sorted by height."""
    from ..layerview import print_lines

    p = Profile.from_dict(profile)
    drawn = [print_lines(Mesh(_placed(item)), p, _parts[item["key"]]["settings"]) for item in items]
    z = sorted({v for d in drawn for v in d["z_mm"]})
    index = {v: i for i, v in enumerate(z)}
    layer = [np.array([index[v] for v in d["z_mm"]], np.int32)[np.frombuffer(d["layer"], np.int32)] for d in drawn]
    return {**{k: b"".join(d[k] for d in drawn) for k in ("segments", "kind", "width", "height")},
            "layer": np.concatenate(layer).astype(np.int32).tobytes(), "layer_no": list(range(1, len(z) + 1)), "z_mm": z, "total_layers": len(z)}
