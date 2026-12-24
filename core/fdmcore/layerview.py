"""2D layer-by-layer cross-section preview for Tools-mode print tricks (T-684).

Computes ~5 key layers around a pending tool edit (strength gaps, closed magnet pocket, or counterbore/pocket bridge)
directly from the engine's own ``slicer.section``, combining the part and edit cross-sections and deriving real inset
perimeter wall loops at the profile's line width. Pure numpy + shapely (no scipy).
"""

from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon, box

from .mesh import Mesh

KINDS = ("gaps", "magnet", "bridge")
WALL_QUAD_SEGS = 6
MAX_WALL_LOOPS = 3


def _layer_z(layer_num: int, lh: float, fl: float) -> tuple[float, float, float]:
    """(z_bottom, z_mid, z_top) in mm for 1-based layer ``layer_num``."""
    if layer_num <= 1:
        return 0.0, fl * 0.5, fl
    z0 = fl + (layer_num - 2) * lh
    z1 = fl + (layer_num - 1) * lh
    return z0, 0.5 * (z0 + z1), z1


def _layer_of_z(z: float, lh: float, fl: float, total: int) -> int:
    """1-based layer number containing height ``z`` (mm), clamped to ``[1, total]``."""
    if z <= fl - 1e-6:
        return 1
    k = int(np.floor((z - fl) / lh + 1e-6)) + 2
    return max(1, min(total, k))


def _slice_at(tris: np.ndarray, zmin: np.ndarray, zmax: np.ndarray, z: float):
    from .slicer import section

    if len(tris) == 0:
        return Polygon()
    hit = (zmin < z) & (zmax > z)
    if not hit.any():
        return Polygon()
    return section(tris[hit], float(z))


def _slice_edit(piece_tris: list[tuple[np.ndarray, np.ndarray, np.ndarray]], z: float):
    """Slice each edit piece separately and union with robust overlay so touching pieces never cancel."""
    from .checks import _safe_overlay

    acc = Polygon()
    for tris, zmin, zmax in piece_tris:
        g = _slice_at(tris, zmin, zmax, z)
        if g.is_empty:
            continue
        acc = g if acc.is_empty else _safe_overlay(shapely.union, acc, g)
    return acc


def _coords2(seq) -> list[list[float]]:
    return [[round(float(x), 2), round(float(y), 2)] for x, y in seq]


def _polys_to_json(geom) -> list[dict]:
    from .slicer import parts

    out = []
    for p in parts(geom, 1e-4):
        ext = _coords2(p.exterior.coords)
        if len(ext) < 4:
            continue
        holes = [_coords2(r.coords) for r in p.interiors]
        holes = [h for h in holes if len(h) >= 4]
        out.append({"ext": ext, "holes": holes})
    return out


def _wall_lines(solid_pad, win_box, line_width: float, wall_loops: int) -> list[list[list[float]]]:
    """Actual inset perimeter loops (clipped to the viewing window) so walls follow real part/gap boundaries."""
    from .slicer import parts

    if solid_pad.is_empty or line_width <= 0:
        return []
    n_loops = max(1, min(MAX_WALL_LOOPS, int(wall_loops)))
    lines: list[list[list[float]]] = []
    for k in range(n_loops):
        inset = (k + 0.5) * line_width
        try:
            eroded = solid_pad.buffer(-inset, quad_segs=WALL_QUAD_SEGS)
        except Exception:
            break
        if eroded.is_empty:
            break
        for poly in parts(eroded, 1e-4):
            for ring in (poly.exterior, *poly.interiors):
                ls = LineString(ring.coords)
                try:
                    clipped = ls.intersection(win_box)
                except Exception:
                    continue
                if clipped.is_empty:
                    continue
                segs = [g for g in getattr(clipped, "geoms", [clipped]) if g.geom_type == "LineString"]
                for seg in segs:
                    pts = _coords2(seg.coords)
                    if len(pts) >= 2:
                        lines.append(pts)
    return lines


def _dedup_layers(spec: list[tuple[int, str]], total: int, keep_roles: set[str]) -> list[tuple[int, str]]:
    """Keep unique 1-based layers in ascending order, preserving priority roles when two entries land on the same layer."""
    by_layer: dict[int, str] = {}
    for layer_num, role in spec:
        L = max(1, min(total, int(layer_num)))
        if L not in by_layer or role in keep_roles:
            by_layer[L] = role
    return sorted(by_layer.items(), key=lambda kv: kv[0])


def layer_preview(mesh: Mesh, up, kind: str, edit_tris: np.ndarray, op: str = "cut",
                  layer_height: float = 0.2, first_layer: float | None = None,
                  line_width: float = 0.42, wall_loops: int = 3,
                  pieces: list[int] | None = None, meta: dict | None = None) -> dict:
    """Slice ~5 key layers around a pending ``gaps``, ``magnet`` (closed) or ``bridge`` edit.

    Uses ``PrintFrame`` and ``slicer.section`` directly (same frame and layer numbering as ``handshapes._pause_layer``).
    Returns a JSON-friendly dict with ``view_box`` ``[x0, y0, x1, y1]``, ``default_index``, ``layer_height_mm``,
    ``line_width_mm``, ``pause_layer`` (for closed magnets), and ``layers`` (each with ``layer``, ``z_mm``, ``role``,
    ``pause``, ``solid``, ``edit``, ``walls``, and optional ``ghost``).
    """
    from .checks import _safe_overlay
    from .handshapes import PrintFrame, _pause_layer
    from .slicer import _Z_JITTER

    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    tris_edit = np.asarray(edit_tris, float).reshape(-1, 3, 3)
    if len(tris_edit) == 0:
        raise ValueError("Nothing to slice for this preview")

    lh = max(0.05, float(layer_height))
    fl = max(0.05, float(first_layer)) if first_layer else lh
    lw = max(0.15, float(line_width))
    fr = PrintFrame(mesh, up)
    part_tris = fr.mesh.triangles
    part_zmin, part_zmax = part_tris[..., 2].min(axis=1), part_tris[..., 2].max(axis=1)
    part_height = float(part_zmax.max())
    total_layers = max(1, int(np.ceil((part_height - fl) / lh - 1e-6)) + 1)

    edit_print = fr.to_print(tris_edit.reshape(-1, 3)).reshape(-1, 3, 3)
    piece_list: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    if pieces:
        start = 0
        for n in pieces:
            n = int(n)
            sub = edit_print[start:start + n]
            start += n
            if len(sub):
                piece_list.append((sub, sub[..., 2].min(axis=1), sub[..., 2].max(axis=1)))
    if not piece_list:
        piece_list.append((edit_print, edit_print[..., 2].min(axis=1), edit_print[..., 2].max(axis=1)))

    ex0, ey0, ez0 = edit_print.reshape(-1, 3).min(axis=0)
    ex1, ey1, ez1 = edit_print.reshape(-1, 3).max(axis=0)
    meta = meta or {}

    pause_layer: int | None = None
    pause_z: float | None = None
    default_role = ""

    if kind == "magnet":
        if meta.get("pause_layer") is not None:
            pause_layer = int(meta["pause_layer"])
            pause_z = round(float(meta.get("pause_z_mm") or _layer_z(pause_layer, lh, fl)[2]), 2)
        else:
            top_z = float(meta["top_z_mm"]) if meta.get("top_z_mm") is not None else float(ez1)
            pause_layer, pause_z_raw = _pause_layer(top_z, lh, fl)
            pause_z = round(float(pause_z_raw), 2)
        l_bot = _layer_of_z(float(ez0) + 0.05 * lh, lh, fl, total_layers)
        l_open_last = max(l_bot, min(total_layers, pause_layer - 1))
        l_mid = max(l_bot, (l_bot + l_open_last) // 2)
        l_floor = max(1, l_bot - 1)
        l_roof = min(total_layers, pause_layer + 1)
        raw_spec = [
            (l_floor, "magnet_floor"),
            (l_mid, "magnet_open"),
            (l_open_last, "magnet_last_open"),
            (pause_layer, "magnet_pause"),
            (l_roof, "magnet_roof"),
        ]
        chosen = _dedup_layers(raw_spec, total_layers, {"magnet_pause", "magnet_last_open"})
        default_role = "magnet_pause"
    elif kind == "gaps":
        l_bot = _layer_of_z(float(ez0) + 0.05 * lh, lh, fl, total_layers)
        l_top = _layer_of_z(float(ez1) - 0.05 * lh, lh, fl, total_layers)
        l_mid = (l_bot + l_top) // 2
        raw_spec = [
            (max(1, l_bot - 1), "gap_below"),
            (l_bot, "gap_start"),
            (l_mid, "gap_mid"),
            (l_top, "gap_top"),
            (min(total_layers, l_top + 1), "gap_above"),
        ]
        chosen = _dedup_layers(raw_spec, total_layers, {"gap_mid", "gap_below", "gap_above"})
        default_role = "gap_mid"
    else:  # bridge
        b_kind = str(meta.get("kind") or "steps")
        l_b1 = _layer_of_z(float(ez0) + 0.25 * lh, lh, fl, total_layers)
        if b_kind == "cover":
            raw_spec = [
                (max(1, l_b1 - 1), "bridge_wide"),
                (l_b1, "bridge_cover"),
                (min(total_layers, l_b1 + 1), "bridge_hole"),
                (min(total_layers, l_b1 + 2), "bridge_above"),
            ]
            chosen = _dedup_layers(raw_spec, total_layers, {"bridge_cover", "bridge_wide", "bridge_hole"})
            default_role = "bridge_cover"
        else:
            l_b2 = _layer_of_z(float(ez0) + 1.25 * lh, lh, fl, total_layers)
            if l_b2 == l_b1 and l_b1 < total_layers:
                l_b2 = l_b1 + 1
            raw_spec = [
                (max(1, l_b1 - 1), "bridge_wide"),
                (l_b1, "bridge_step1"),
                (l_b2, "bridge_step2"),
                (min(total_layers, l_b2 + 1), "bridge_hole"),
                (min(total_layers, l_b2 + 2), "bridge_above"),
            ]
            chosen = _dedup_layers(raw_spec, total_layers, {"bridge_step1", "bridge_step2", "bridge_wide", "bridge_hole"})
            default_role = "bridge_step1"

    span = max(float(ex1 - ex0), float(ey1 - ey0), 4.0)
    pad = max(5.0, min(14.0, span * 0.65))
    cx, cy = 0.5 * float(ex0 + ex1), 0.5 * float(ey0 + ey1)
    half = 0.5 * max(float(ex1 - ex0), float(ey1 - ey0)) + pad
    win_box = box(cx - half, cy - half, cx + half, cy + half)
    wall_margin = max(2.0, (MAX_WALL_LOOPS + 1) * lw + 0.5)
    win_pad = box(cx - half - wall_margin, cy - half - wall_margin, cx + half + wall_margin, cy + half + wall_margin)

    # Magnet silhouette under the pause layer so users see where the disc drops in before the roof bridges over.
    pocket_ghost = []
    if kind == "magnet":
        mid_z = 0.5 * float(ez0 + ez1) + _Z_JITTER
        pg = _slice_edit(piece_list, mid_z)
        if not pg.is_empty:
            pocket_ghost = _polys_to_json(_safe_overlay(shapely.intersection, pg, win_box))

    layers_out = []
    default_index = 0
    for idx, (L, role) in enumerate(chosen):
        if role == default_role:
            default_index = idx
        _, z_mid, z_hi = _layer_z(L, lh, fl)
        z_slice = z_mid + _Z_JITTER
        part_g = _slice_at(part_tris, part_zmin, part_zmax, z_slice)
        edit_g = _slice_edit(piece_list, z_slice)
        if edit_g.is_empty:
            combined = part_g
        elif op == "add":
            combined = _safe_overlay(shapely.union, part_g, edit_g)
        else:
            combined = _safe_overlay(shapely.difference, part_g, edit_g)

        solid_pad = _safe_overlay(shapely.intersection, combined, win_pad) if not combined.is_empty else Polygon()
        solid_vis = _safe_overlay(shapely.intersection, solid_pad, win_box) if not solid_pad.is_empty else Polygon()
        edit_vis = _safe_overlay(shapely.intersection, edit_g, win_box) if not edit_g.is_empty else Polygon()
        walls = _wall_lines(solid_pad, win_box, lw, wall_loops)

        is_pause = (kind == "magnet" and pause_layer is not None and L == pause_layer)
        entry = {
            "layer": int(L),
            "z_mm": round(float(z_hi), 2),
            "role": role,
            "pause": is_pause,
            "solid": _polys_to_json(solid_vis),
            "edit": _polys_to_json(edit_vis),
            "walls": walls,
        }
        if is_pause and pocket_ghost:
            entry["ghost"] = pocket_ghost
        layers_out.append(entry)

    out = {
        "kind": kind,
        "op": op,
        "view_box": [round(cx - half, 2), round(cy - half, 2), round(cx + half, 2), round(cy + half, 2)],
        "default_index": default_index,
        "layer_height_mm": round(lh, 3),
        "line_width_mm": round(lw, 3),
        "total_layers": int(total_layers),
        "layers": layers_out,
    }
    if pause_layer is not None:
        out["pause_layer"] = int(pause_layer)
        out["pause_z_mm"] = pause_z
    return out


# ---------------------------------------------------------------- the whole print, layer by layer (T-780)

LINE_KINDS = ("outer_wall", "inner_wall", "solid", "infill", "support", "brim")
SUPPORT_SPACING_MM = 2.5
PREVIEW_LAYERS = 120  # more would only cost time: the eye can't tell them apart


def _hatch(geom, spacing: float, angle_deg: float) -> np.ndarray:
    """Parallel lines ``spacing`` apart inside ``geom``: (n, 4) x0 y0 x1 y1. Plain scanline arithmetic: thousands of
    line-in-polygon overlays per part would be slow, and one that fails in the browser's GEOS can't be caught."""
    rings = shapely.get_rings(shapely.get_parts(geom))
    if not len(rings) or spacing <= 0:
        return np.empty((0, 4))
    a = np.radians(angle_deg)
    turn = np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
    edges = np.concatenate([np.hstack([c[:-1], c[1:]]) for c in (shapely.get_coordinates(r) @ turn.T for r in rings)])
    lo, hi = np.minimum(edges[:, 1], edges[:, 3]), np.maximum(edges[:, 1], edges[:, 3])
    first = np.ceil(lo / spacing - 0.5).astype(int)
    count = np.maximum(np.ceil(hi / spacing - 0.5).astype(int) - first, 0)  # half open, so a corner counts once
    e = np.repeat(np.arange(len(edges)), count)
    if not len(e):
        return np.empty((0, 4))
    row = np.repeat(first, count) + np.arange(len(e)) - np.repeat(np.cumsum(count) - count, count)
    y = (row + 0.5) * spacing
    x0, y0, x1, y1 = edges[e].T
    x = x0 + (y - y0) / (y1 - y0) * (x1 - x0)
    order = np.lexsort((x, row))
    x, y = x[order], y[order]
    pairs = len(x) // 2
    xy = np.stack([x[: 2 * pairs], y[: 2 * pairs]], axis=1) @ turn
    return xy.reshape(-1, 4)


def _outline(geom) -> np.ndarray:
    """A shape's rings as (n, 4) line pieces."""
    rings = [shapely.get_coordinates(r) for r in shapely.get_rings(shapely.get_parts(geom))]
    return np.concatenate([np.hstack([c[:-1], c[1:]]) for c in rings]) if rings else np.empty((0, 4))


def print_lines(mesh: Mesh, profile, settings: dict) -> dict:
    """The print as lines for a 3D preview, without a slicer: walls, solid layers, infill, support and brim of ``mesh``
    (in print orientation, on z = 0) from slicer ``settings`` (OrcaSlicer keys). Our own drawing of the plan: a slicer
    lays its lines a little differently. A tall part shows every so many layers (``layer_no`` has their numbers).

    {segments: f32 x0 y0 z0 x1 y1 z1 (z = the line's top), kind: u8 (LINE_KINDS), layer: i32, width / height: f32,
    layer_no, z_mm (per layer), total_layers}."""
    from .refine import support_outlines
    from .slicer import slice_mesh
    from .warp import BRIM_TYPES, _brim_outline

    def number(key: str, usual: float) -> float:
        try:
            return float(str(settings.get(key, usual)).rstrip("%"))
        except ValueError:
            return usual

    lh, lw = float(settings.get("layer_height") or profile.layer_height), profile.line_width
    walls, density = int(number("wall_loops", 2)), number("sparse_infill_density", 15) / 100
    top, bottom = int(number("top_shell_layers", 4)), int(number("bottom_shell_layers", 3))
    layers = slice_mesh(mesh, lh, PREVIEW_LAYERS)
    height = float(mesh.triangles[..., 2].max())
    total = max(1, int(round(height / lh)))
    support = support_outlines(layers, profile) if str(settings.get("enable_support", "0")) == "1" else {}

    pieces: list[tuple[np.ndarray, int, int]] = []  # (n, 4) lines, kind, layer
    numbers = [max(1, min(total, int(np.ceil(layer.z / lh)))) for layer in layers]
    if settings.get("brim_type") in BRIM_TYPES and number("brim_width", 0) > 0:
        brim = _brim_outline(mesh, {**settings, "brim_width": number("brim_width", 0)}, lh, float(profile.nozzle))
        pieces += [(_outline(brim), 5, 0), (_hatch(brim, lw, 45), 5, 0)]
    for i, layer in enumerate(layers):
        if i in support:
            pieces += [(_outline(support[i]), 4, i), (_hatch(support[i], SUPPORT_SPACING_MM, 0), 4, i)]
        if layer.geom.is_empty:
            continue
        for k in range(walls):
            loop = layer.geom.buffer(-(k + 0.5) * lw, quad_segs=WALL_QUAD_SEGS)
            if loop.is_empty:
                break
            pieces.append((_outline(loop), 1 if k else 0, i))
        inner = layer.geom.buffer(-walls * lw, quad_segs=WALL_QUAD_SEGS)
        if inner.is_empty:
            continue
        angle = 45 if i % 2 else -45
        if numbers[i] <= bottom or numbers[i] > total - top or i + 1 == len(layers):
            pieces.append((_hatch(inner, lw, angle), 2, i))
        elif density > 0:
            pieces.append((_hatch(inner, lw / density, angle), 3, i))

    pieces = [p for p in pieces if len(p[0])]
    n = [len(p[0]) for p in pieces]
    xy = np.concatenate([p[0] for p in pieces]) if pieces else np.empty((0, 4))
    layer_of = np.repeat([p[2] for p in pieces], n).astype(np.int32)
    tops = np.array([k * lh for k in numbers])
    # A drawn layer stands for all the real ones down to the drawn one below, so a tall part shows no gaps.
    tall = np.diff(np.concatenate([[0.0], tops]))
    z = tops[layer_of] if len(layer_of) else np.empty(0)
    seg = np.column_stack([xy[:, 0], xy[:, 1], z, xy[:, 2], xy[:, 3], z])
    return {"segments": seg.astype(np.float32).tobytes(), "kind": np.repeat([p[1] for p in pieces], n).astype(np.uint8).tobytes(),
            "layer": layer_of.tobytes(), "width": np.full(len(seg), lw, np.float32).tobytes(),
            "height": np.maximum(tall[layer_of], 0.02).astype(np.float32).tobytes() if len(layer_of) else b"",
            "layer_no": numbers, "z_mm": [round(float(v), 2) for v in tops], "total_layers": total}
