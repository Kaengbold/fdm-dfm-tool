"""Pseudo-slicer: cut an oriented mesh into 2D layer outlines.

This is not a toolpath slicer. It produces the solid cross-section of selected
layers (shapely geometry), which is enough to reason about overhangs, bridges,
thin walls and bed contact. The mesh must already be in print orientation with
its lowest point at z = 0.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from .mesh import Mesh

# Slice planes are nudged off round numbers so they don't hit vertices exactly.
_Z_JITTER = 1.37e-4
# Outlines are simplified to this (mm). Far below a printed line, but fine CAD exports carry
# thousands of points per circle, and every later shapely operation scales with point count.
# Also drops notches only a few hundredths of a mm deep (3DBenchy has rows of 0.02 mm ones): Pyodide's
# GEOS 3.12 throws "depth mismatch" when it buffers such an outline, which kills the engine (T-351).
# Slicers close gaps that small anyway (OrcaSlicer / PrusaSlicer slice_closing_radius 0.049 mm).
# Hole sizes come from layer areas: this makes them at most ~0.03 mm smaller.
SIMPLIFY_MM = 0.025


@dataclass(frozen=True)  # slice_mesh hands the same layers to several callers
class Layer:
    index: int  # index within the analysed layers
    z: float  # slice height (mm)
    dz: float  # distance to the previous analysed layer (first layer: its own height)
    geom: BaseGeometry  # solid cross-section (Polygon / MultiPolygon / empty)


# Slicings kept per loaded part (each a list of shapely layers; a few MB on huge parts).
SLICES_KEPT = 4


def slice_mesh(mesh: Mesh, layer_height: float, max_layers: int = 160) -> list[Layer]:
    """Section the mesh at up to ``max_layers`` evenly spaced heights.

    The first slice is always the middle of the first printed layer. When the part
    has more layers than ``max_layers``, the rest are sampled evenly; ``dz`` then
    spans several real layers.

    The check and the design suggestions each turn the loaded part and slice it the same way: on a 400k-face
    part that is ~15 s natively per slicing. The last few slicings are kept with the part (``Mesh.connectivity``,
    shared by its turned copies), keyed by the exact triangles, so a second identical slicing is free.
    """
    tris = np.ascontiguousarray(mesh.triangles)
    kept = mesh.connectivity("slices", lambda _: {})
    key = (hashlib.blake2b(memoryview(tris).cast("B"), digest_size=16).digest(), tris.shape, float(layer_height), int(max_layers))
    if key in kept:
        kept[key] = kept.pop(key)  # most recently used last
        return list(kept[key])
    layers = _slice(tris, layer_height, max_layers)
    kept[key] = layers
    while len(kept) > SLICES_KEPT:
        kept.pop(next(iter(kept)))
    return list(layers)


def _slice(tris: np.ndarray, layer_height: float, max_layers: int) -> list[Layer]:
    return list(LazyLayers(tris, layer_height, max_layers))


class LazyLayers:
    """slice_mesh's layers, each sectioned when first read: for callers that walk up from the bed and stop early
    (``_corner_height`` reads a corner's layers only up to where the corner ends). Same heights and outlines."""

    def __init__(self, tris: np.ndarray, layer_height: float, max_layers: int = 160):
        height = float(tris[..., 2].max())
        first = layer_height / 2
        n = max(1, min(int(np.ceil(height / layer_height)), max_layers))
        self._zs = np.linspace(first, max(first, height - layer_height / 2), n) + _Z_JITTER
        self._tris, self._lh = tris, layer_height
        self._zmin, self._zmax = tris[..., 2].min(axis=1), tris[..., 2].max(axis=1)
        self._done: dict[int, Layer] = {}

    def __len__(self) -> int:
        return len(self._zs)

    def __getitem__(self, i: int) -> Layer:
        if not -len(self) <= i < len(self):
            raise IndexError(i)
        i %= len(self)
        if i not in self._done:
            z = self._zs[i]
            dz = self._lh if i == 0 else float(z - self._zs[i - 1])
            self._done[i] = Layer(i, float(z), dz, section(self._tris[(self._zmin < z) & (self._zmax > z)], float(z)))
        return self._done[i]

    def __iter__(self):
        return (self[i] for i in range(len(self)))


def section(tris: np.ndarray, z: float) -> BaseGeometry:
    """Solid cross-section of a closed triangle soup at height z (even-odd fill)."""
    if len(tris) == 0:
        return Polygon()
    za = tris[..., 2]
    da, db = za - z, za[:, [1, 2, 0]] - z  # edge k runs from corner k to corner k + 1
    crossing = da * db < 0  # (N, 3) edges that cross the plane
    ok = crossing.sum(axis=1) == 2
    # Only the crossing edges of triangles cut in two (huge parts: most edges of a layer's triangles don't cross).
    row, k = np.nonzero(crossing & ok[:, None])  # by triangle, then edge: each triangle's segment stays together
    a, b = tris[row, k], tris[row, (k + 1) % 3]
    # Order each edge low->high so the shared edge of two neighbouring triangles
    # yields bit-identical points; that keeps the segment loops connected.
    swap = (da[row, k] > db[row, k])[:, None]
    lo, hi = np.where(swap, b, a), np.where(swap, a, b)
    t = (z - lo[:, 2]) / (hi[:, 2] - lo[:, 2])
    segs = (lo[:, :2] + t[:, None] * (hi[:, :2] - lo[:, :2])).reshape(-1, 2, 2)
    t = tris[ok]
    normals = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])[:, :2]
    return _segments_to_solid(segs, normals)


def _segments_to_solid(segs: np.ndarray, normals: np.ndarray | None = None) -> BaseGeometry:
    polys = _chain_rings(segs, normals) if normals is not None else None
    if polys is None:
        polys = _merge_rings(segs)  # open or inconsistently wound mesh: slower, more forgiving
    if len(polys) == 0:
        return Polygon()
    polys = shapely.simplify(polys, SIMPLIFY_MM, preserve_topology=False)  # invalid results are repaired below
    bad = ~shapely.is_valid(polys)
    if bad.any():
        polys[bad] = shapely.buffer(polys[bad], 0)
    rings = [g for g in polys if g.area > 1e-6]
    if not rings:
        return Polygon()
    solid = _even_odd(rings)
    # Only repair what is broken. In Pyodide a GEOS error aborts the whole engine (try/except
    # can't catch it), and grid-snapping every outline (set_precision) made later buffers throw.
    if not solid.is_empty and not solid.is_valid:
        solid = shapely.union_all(parts(shapely.make_valid(solid)))
    return solid


def _chain_rings(segs: np.ndarray, normals: np.ndarray) -> np.ndarray | None:
    """Closed loops from cut segments, fully vectorised; None if the loops don't close cleanly.

    Each segment is turned so the solid lies on its left (from the triangle's outward normal);
    then every point starts exactly one segment and "next segment" is a permutation whose
    cycles are the loops. Loop membership and order come from pointer jumping (log n passes)."""
    if len(segs) < 3:
        return None
    d = segs[:, 1] - segs[:, 0]
    flip = d[:, 0] * -normals[:, 1] + d[:, 1] * normals[:, 0] < 0
    return directed_rings(np.where(flip[:, None, None], segs[:, ::-1], segs))


def directed_rings(segs: np.ndarray, ids: np.ndarray | None = None) -> np.ndarray | None:
    """Polygons from directed segments (N, 2, 2) that each end where the next starts; None unless every point
    starts exactly one segment and ends one. ``ids``: point ids (N, 2) if known."""
    n = len(segs)
    if n < 3:
        return None
    ids = _point_ids(segs.reshape(-1, 2)).reshape(-1, 2) if ids is None else ids
    start, end = ids[:, 0], ids[:, 1]
    first = np.full(ids.max() + 1, -1)
    first[start] = np.arange(n)
    if np.bincount(start).max() > 1:
        return None
    nxt = first[end]
    if (nxt < 0).any():
        return None
    rounds = int(np.ceil(np.log2(n))) + 1
    label, jump = np.arange(n), nxt.copy()
    for _ in range(rounds):  # label = smallest segment index in the loop
        label = np.minimum(label, label[jump])
        jump = jump[jump]
    # Cut each loop before its leader and count steps to that end: larger = earlier in the loop.
    last = nxt == label[nxt]
    step = np.where(last, np.arange(n), nxt)
    dist = (~last).astype(np.int64)
    for _ in range(rounds):
        dist = dist + dist[step]
        step = step[step]
    # By loop, then along it: one int64 sort (Pyodide is 32-bit, where label * n would overflow).
    order = np.argsort(label.astype(np.int64) * (n + 1) + (n - dist))
    lab = label[order]
    keep = np.bincount(lab)[lab] >= 3
    order, lab = order[keep], lab[keep]
    if len(order) == 0:
        return np.array([], dtype=object)
    ring_index = np.cumsum(np.r_[False, lab[1:] != lab[:-1]])  # lab is sorted: 0, 1, … per loop
    rings = shapely.linearrings(segs[order, 0], indices=ring_index)
    return np.asarray(shapely.polygons(rings))


def _point_ids(pts: np.ndarray) -> np.ndarray:
    """Same id for bit-identical points. One uint64 hash per point sorts several times faster than np.unique on
    16-byte records (huge parts cut hundreds of thousands of edges per layer, T-004). Two points sharing a hash
    would make one point start two segments, which _chain_rings already rejects: the slower merge takes over."""
    bits = np.ascontiguousarray(pts, dtype=np.float64).view(np.uint64)
    y = bits[:, 1] * np.uint64(0xC2B2AE3D27D4EB4F)
    key = (bits[:, 0] * np.uint64(0x9E3779B97F4A7C15)) ^ ((y >> np.uint64(29)) | (y << np.uint64(35)))
    order = np.argsort(key)
    sorted_key = key[order]
    new = np.empty(len(key), bool)
    new[:1] = True
    new[1:] = sorted_key[1:] != sorted_key[:-1]
    ids = np.empty(len(key), np.intp)  # numpy's index type (32-bit in Pyodide: bincount refuses int64 there)
    ids[order] = np.cumsum(new) - 1
    return ids


def _merge_rings(segs: np.ndarray) -> np.ndarray:
    merged = shapely.line_merge(shapely.multilinestrings(shapely.linestrings(segs)))
    out = []
    for line in getattr(merged, "geoms", [merged]):
        coords = np.asarray(line.coords)
        if len(coords) < 4:
            continue
        if not line.is_ring:
            # Small gaps come from dirty meshes; close them, drop anything badly open.
            if np.linalg.norm(coords[0] - coords[-1]) > 0.05:
                continue
            coords = np.vstack([coords, coords[:1]])
        out.append(Polygon(coords))
    return np.array(out, dtype=object)


def _even_odd(polys: list[BaseGeometry]) -> BaseGeometry:
    """Combine loop interiors by nesting depth: even depth = solid, odd depth = hole."""
    tree = shapely.STRtree(polys)
    probes = shapely.points([_first_point(p) for p in polys])
    pairs = tree.query(probes, predicate="within")  # [probe idx, containing poly idx]
    depth = np.bincount(pairs[0], minlength=len(polys))
    parent = {}
    for child, container in zip(*pairs):
        # The direct parent is the container one level shallower.
        if depth[container] == depth[child] - 1:
            parent[child] = container
    pieces = []
    for i, poly in enumerate(polys):
        if depth[i] % 2:
            continue
        holes = [polys[c] for c, p in parent.items() if p == i]
        pieces.append(poly.difference(shapely.union_all(holes)) if holes else poly)
    return shapely.union_all(pieces)


def _first_point(poly: BaseGeometry):
    geom = poly.geoms[0] if hasattr(poly, "geoms") else poly
    return geom.exterior.coords[0]


def parts(geom: BaseGeometry, min_area: float = 0.0) -> list[Polygon]:
    """Polygons of a (multi)polygon result, dropping slivers below ``min_area``."""
    if geom.is_empty:
        return []
    polys = [g for g in getattr(geom, "geoms", [geom]) if isinstance(g, Polygon)]
    if not polys:
        return []
    # One vectorised call: the morphological checks split a curved layer into thousands of slivers (T-458).
    return [p for p, a in zip(polys, shapely.area(polys)) if a > min_area]
