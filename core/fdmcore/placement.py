"""Placement on the printer bed: does the part fit, and how to turn it so it does.

The full print rotation is ``Rz @ rotation_to_z(up)``: first the build direction,
then (only if needed to fit) a turn about Z that lines the part's footprint up
with the bed's long axis.
"""

from __future__ import annotations

import numpy as np
import shapely

from .mesh import Mesh
from .orientation import rotation_to_z


# A bed slinger shakes the part along Y: a tall thin part standing broadside to that motion wobbles like a
# diving board (Z banding, coming loose) [sourced_F mistake #30, Prusa KB tall and thin objects].
SLINGER_MIN_HEIGHT_MM = 50.0
SLINGER_SLENDER = 5.0  # height at least this × the footprint's thin side


def _slender(pts: np.ndarray, size: np.ndarray) -> bool:
    """Tall and thin: high, with a narrow footprint (its smallest rotated rectangle's short side)."""
    if size[2] < SLINGER_MIN_HEIGHT_MM:
        return False
    rect = shapely.multipoints(pts[:, :2]).convex_hull.minimum_rotated_rectangle
    c = np.asarray(rect.exterior.coords)
    thin = min(np.linalg.norm(c[1] - c[0]), np.linalg.norm(c[2] - c[1]))
    return size[2] >= SLINGER_SLENDER * max(thin, 1e-6)


PLATE_GAP_MM = 10.0  # between copies: room for the nozzle and a brim, and less stringing between them
PLATE_EDGE_MM = 5.0  # kept clear round the bed's edge
MAX_COPIES = 100


def plate_layout(footprint, bed, count: int | None = None, gap: float = PLATE_GAP_MM) -> tuple[int, list[list[float]]]:
    """How many copies of a part with this ``footprint`` (x, y mm, as it prints) fit the ``bed`` in rows,
    ``gap`` apart, and where ``count`` of them go (offsets from the bed's centre, first one in the middle row,
    rows filled from the front). (0, []) when not even one fits."""
    w, d = float(footprint[0]), float(footprint[1])
    bx, by = bed[0] - 2 * PLATE_EDGE_MM, bed[1] - 2 * PLATE_EDGE_MM
    cols, rows = int((bx + gap) // (w + gap)), int((by + gap) // (d + gap))
    most = min(cols * rows, MAX_COPIES) if w <= bed[0] and d <= bed[1] else 0
    if most == 0 and w <= bed[0] and d <= bed[1]:
        most, cols, rows = 1, 1, 1  # fits alone, not with the edge margin
    n = most if count is None else max(0, min(int(count), most))
    if n == 0:
        return most, []
    use_cols = min(cols, n)
    use_rows = -(-n // use_cols)
    out = []
    for k in range(n):
        r, c = divmod(k, use_cols)
        in_row = min(use_cols, n - r * use_cols)
        out.append([(c - (in_row - 1) / 2) * (w + gap), (r - (use_rows - 1) / 2) * (d + gap)])
    return most, out


def print_rotation(mesh: Mesh, up, bed, moving_bed: bool = False) -> tuple[np.ndarray, dict]:
    """Rotation into print orientation and a fit report for a bed ``[x, y, z]`` (mm). ``moving_bed``: the bed
    moves along Y; a tall thin part is turned so its footprint's long side runs along Y (``for_bed_motion``)."""
    r0 = rotation_to_z(up)
    pts = mesh.triangles.reshape(-1, 3) @ r0.T
    size = pts.max(axis=0) - pts.min(axis=0)
    bx, by, bz = bed
    fit = {"fits": True, "turned_deg": 0.0, "size_mm": size.tolist(), "bed_mm": list(bed)}
    if size[2] > bz:
        fit.update(fits=False, reason=f"{size[2]:.0f} mm tall, the printer only fits {bz:.0f} mm")
        return r0, fit
    if size[0] <= bx and size[1] <= by and not (moving_bed and _slender(pts, size)):
        return r0, fit

    # Smallest footprint rectangle, long side along the bed's longer axis.
    rect = shapely.multipoints(pts[:, :2]).convex_hull.minimum_rotated_rectangle
    c = np.asarray(rect.exterior.coords)
    e1, e2 = c[1] - c[0], c[2] - c[1]
    long_edge = e1 if np.linalg.norm(e1) >= np.linalg.norm(e2) else e2
    a, b = max(np.linalg.norm(e1), np.linalg.norm(e2)), min(np.linalg.norm(e1), np.linalg.norm(e2))
    fits_as_is = size[0] <= bx and size[1] <= by
    target = np.pi / 2 if fits_as_is or by > bx else 0.0  # along Y for the bed's motion (it fits), else the bed's long side
    turn = target - np.arctan2(long_edge[1], long_edge[0])
    if a <= max(bx, by) and b <= min(bx, by):
        rz = np.array([[np.cos(turn), -np.sin(turn), 0], [np.sin(turn), np.cos(turn), 0], [0, 0, 1]])
        fit.update(turned_deg=float(np.degrees(turn) % 360), size_mm=[b, a, size[2]] if target else [a, b, size[2]],
                   for_bed_motion=fits_as_is)
        return rz @ r0, fit
    if fits_as_is:  # turned along Y it wouldn't fit: leave it
        return r0, fit
    fit.update(fits=False, reason=f"footprint {a:.0f} × {b:.0f} mm, the bed is {bx:.0f} × {by:.0f} mm")
    return r0, fit


PART_GAP_MM = 5.0  # between two different parts
BRIM_GAP_MM = 1.0  # between their brims or supports, and from those to the bed's edge
PLATE_CELL_MM = 2.0  # how finely arrange_plates looks for a free spot
# Some printers can't print in a front corner of their bed (bed_exclude_area in OrcaSlicer's profiles: Bambu Lab P1 and
# X1 on the left, Elegoo Centauri on the right). Kept free on every printer: a few mm nobody misses.
BED_CORNER_MM = (18.0, 28.0)


def _covered(outline: np.ndarray, reach: float, turned: bool, half: int) -> np.ndarray:
    """Grid nodes (2·half + 1 each way, the part's centre in the middle) within ``reach`` of a convex ``outline``
    (counter-clockwise). Never too few: corners count as square, and a node covers half its cell's diagonal more."""
    pts = np.column_stack([-outline[:, 1], outline[:, 0]]) if turned else outline
    axis = np.arange(-half, half + 1) * PLATE_CELL_MM
    gx, gy = np.meshgrid(axis, axis, indexing="ij")
    edge = np.roll(pts, -1, axis=0) - pts
    length = np.linalg.norm(edge, axis=1)
    pts, edge = pts[length > 1e-9], edge[length > 1e-9] / length[length > 1e-9, None]
    out = np.full(gx.shape, -np.inf)
    for (px, py), (ex, ey) in zip(pts, edge):
        out = np.maximum(out, (gx - px) * ey - (gy - py) * ex)
    return out <= reach + PLATE_CELL_MM * np.sqrt(0.5)


def arrange_plates(parts: list[dict], bed) -> tuple[list[list[dict]], list]:
    """Different parts on as few plates as they need, without overlap: ``(plates, refused)``. ``parts``: {"key",
    "outline": convex footprint centred on 0 (n × 2, mm, counter-clockwise), "reach": brim and supports around it (mm),
    "keep": don't turn it}. A plate is a list of {"key", "x", "y" (mm from the bed's centre), "turned": a quarter turn
    counter-clockwise}; ``refused`` are the keys too big for the bed.

    Biggest first, each on the first plate with room, where it keeps the group smallest: short ways between the parts
    save print time, and the middle of the bed is the warmest and flattest part of it. A big part in the middle can
    leave no room beside it, so when that takes several plates, filling them row by row from the back is tried too."""
    plates, refused = _pack(parts, bed, compact=True)
    if len(plates) > 1:
        rows = _pack(parts, bed, compact=False)
        if len(rows[0]) < len(plates):
            return rows
    return plates, refused


def _pack(parts: list[dict], bed, compact: bool) -> tuple[list[list[dict]], list]:
    bx, by = float(bed[0]), float(bed[1])
    nx, ny = int(bx / 2 // PLATE_CELL_MM), int(by / 2 // PLATE_CELL_MM)
    xs, ys = np.arange(-nx, nx + 1) * PLATE_CELL_MM, np.arange(-ny, ny + 1) * PLATE_CELL_MM
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    corner = (np.abs(gx) >= bx / 2 - BED_CORNER_MM[0]) & (gy <= -by / 2 + BED_CORNER_MM[1])
    plates: list[dict] = []
    refused = []

    def spot(plate: dict, part: dict):
        best = None
        for turned in (False,) if part.get("keep") else (False, True):
            size = np.ptp(part["outline"], axis=0)[::-1 if turned else 1]
            room = np.array([bx, by]) / 2 - size / 2 - max(PLATE_EDGE_MM, part["reach"] + BRIM_GAP_MM)
            if (room < 0).any():
                continue
            half = int(np.ceil((size.max() / 2 + part["reach"] + PART_GAP_MM) / PLATE_CELL_MM)) + 1
            mask = _covered(part["outline"], max(PART_GAP_MM, 2 * part["reach"] + BRIM_GAP_MM) / 2, turned, half)
            shape = [n + 2 * half for n in gx.shape]
            # How many taken nodes the part would cover, for its centre on every node: a correlation.
            hit = np.fft.irfft2(np.fft.rfft2(plate["taken"], shape) * np.fft.rfft2(mask[::-1, ::-1], shape), shape)
            hit = hit[half:half + gx.shape[0], half:half + gx.shape[1]]
            free = (hit < 0.5) & (np.abs(gx) <= room[0]) & (np.abs(gy) <= room[1])
            if not free.any():
                continue
            lo = np.minimum(plate["lo"][:, None, None], np.stack([gx - size[0] / 2, gy - size[1] / 2]))
            hi = np.maximum(plate["hi"][:, None, None], np.stack([gx + size[0] / 2, gy + size[1] / 2]))
            w, d = hi - lo
            cost = np.maximum(w, d) ** 2 + w * d + 1e-3 * (gx ** 2 + gy ** 2) if compact else gx + size[0] / 2 - 1e3 * (gy - size[1] / 2)
            cost = np.where(free, cost, np.inf)
            i, j = np.unravel_index(np.argmin(cost), cost.shape)
            if best is None or cost[i, j] < best[0]:
                best = (cost[i, j], i, j, turned, mask, half, lo[:, i, j], hi[:, i, j])
        return best

    def fresh() -> dict:
        return {"parts": [], "taken": corner.astype(float), "lo": np.full(2, np.inf), "hi": np.full(2, -np.inf)}

    for part in sorted(parts, key=lambda p: -float(np.prod(np.ptp(p["outline"], axis=0) + 2 * p["reach"]))):
        where = None
        for plate in [p for p in plates if not p.get("alone")] + [fresh()]:
            where = spot(plate, part)
            if where:
                break
        if where is None:
            size = np.ptp(part["outline"], axis=0)
            if size[0] <= bx and size[1] <= by:  # only without the free edge: a plate of its own
                plates.append({"parts": [{"key": part["key"], "x": 0.0, "y": 0.0, "turned": False}], "alone": True})
            else:
                refused.append(part["key"])
            continue
        _, i, j, turned, mask, half, lo, hi = where
        if not plate["parts"]:
            plates.append(plate)
        a, b = max(0, i - half), max(0, j - half)
        block = mask[a - i + half:, b - j + half:][:gx.shape[0] - a, :gx.shape[1] - b]
        plate["taken"][a:a + block.shape[0], b:b + block.shape[1]] += block
        plate.update(lo=lo, hi=hi)
        plate["parts"].append({"key": part["key"], "x": float(xs[i]), "y": float(ys[j]), "turned": turned})

    by_key = {p["key"]: p for p in parts}
    for plate in plates:
        if plate.get("alone"):
            continue
        shift = -(plate["lo"] + plate["hi"]) / 2  # the group in the middle, unless that puts something in a corner
        reach = max(by_key[q["key"]]["reach"] for q in plate["parts"])
        w, d = (plate["hi"] - plate["lo"]) / 2 + reach
        if w <= bx / 2 - BED_CORNER_MM[0] or d <= by / 2 - BED_CORNER_MM[1]:
            for q in plate["parts"]:
                q["x"] += float(shift[0])
                q["y"] += float(shift[1])
    return [p["parts"] for p in plates], refused
