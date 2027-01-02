"""The stress at the part's real surface, where the cubes only make a staircase of it (T-786).

On a slanted or curved surface every step has an edge and a notch: single cubes there read up to 40 % off, and
which ones do changes with the cube size (a tensile bar with rounded shoulders read 0.74–0.97 × CalculiX's safety,
research/calculix_check.md). The cube centres around them are right on average, so the stress there is taken from a
straight-line fit through the neighbours' centres, read where the real surface runs through the cube (patch
recovery: Zienkiewicz and Zhu, Int. J. Numer. Methods Eng. 33 (1992) 1331–1364). Flat faces along the grid keep their
own reading (``fea.surface_stress``), which is exact in bending.

Around a round hole the stress falls off faster than cubes of a quarter of its radius can follow: there the fit
follows the curve beside a hole in a pulled plate (Kirsch 1898) instead of a straight line (T-787).
"""
from __future__ import annotations

from itertools import product

import numpy as np
import scipy.sparse as sp

from .fea import Model
from .mesh import Mesh

REACH = 1.2  # cubes: how fast a neighbour's weight falls off (exp(-(distance / REACH)²))
TILT = 0.1  # a surface leaning less than this (second-largest part of its normal) is along the grid
SLOPE_RIDGE = 0.02  # holds a slope at 0 where the neighbours can't tell it (a wall one cube thick)
AROUND = np.array([o for o in product(range(-2, 3), repeat=3) if sum(x * x for x in o) <= 6])
HOLE_BLUR = 1.12  # cubes still blur the peak: what the fit reads low on average (research/calculix_check.md)
BESIDE = np.array([o for o in product((-1, 0, 1), repeat=3) if any(o)])


def beside_hole(distance: np.ndarray) -> np.ndarray:
    """Stress beside a hole in a pulled plate over its value at the edge, ``distance`` in hole radii (Kirsch)."""
    q = 1 / np.maximum(distance, 1.0) ** 2
    return (2 + q + 3 * q * q) / 6


class SurfaceFit:
    """Cubes on slanted and curved surfaces, and how to read each from its neighbours: ``weights`` @ the
    stress of every cube (for solid plastic) is the stress at the surface of the cubes ``cubes``."""

    def __init__(self, model: Model, holes: list[dict] | None = None):
        g, e = model.grid, model.elems
        n = len(e)
        fill = np.ones(n) if g.fill is None else g.fill[tuple(e.T)]
        shape = np.array(g.solid.shape) + 4
        plastic, index = np.zeros(shape), np.full(shape, -1)
        at = e + 2
        plastic[tuple(at.T)], index[tuple(at.T)] = fill, np.arange(n)
        outer = np.zeros(n, dtype=bool)
        normal = np.zeros((n, 3))  # away from the plastic around
        for o in BESIDE:
            beside = tuple((at + o).T)
            normal -= plastic[beside][:, None] * o / (o @ o)
            if np.abs(o).sum() == 1:
                outer |= index[beside] < 0
        normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-9)[:, None]
        pick = outer & (np.sort(np.abs(normal), axis=1)[:, 1] > TILT)

        centres = g.centers(e)
        radius, from_axis = np.zeros(n), np.ones((n, 1))
        near_hole = [_around(centres, h, g.h) for h in holes or ()]
        for h, (close, distance) in zip(holes or (), near_hole):
            pick |= outer & close
            radius[outer & close] = h["radius"]
        self.cubes = np.flatnonzero(pick)
        m = len(self.cubes)
        around = index[tuple((at[self.cubes][:, None] + AROUND[None]).transpose(2, 0, 1))]
        weight = np.exp(-(AROUND**2).sum(axis=1) / REACH**2) * np.where(around >= 0, fill[around], 0.0) ** 2
        # The unknowns: the stress in the cube's middle and its slopes, in cubes.
        basis = np.broadcast_to(np.column_stack([np.ones(len(AROUND)), AROUND]), (m, len(AROUND), 4)).copy()
        n_ = normal[self.cubes]
        depth = np.maximum(fill[self.cubes] - 0.5, 0.0) * np.abs(n_).sum(axis=1)
        read = np.column_stack([np.ones(m), n_ * depth[:, None]])
        for h, (close, distance) in zip(holes or (), near_hole):
            k = np.flatnonzero(close[self.cubes] & outer[self.cubes])
            basis[k, :, 0] = beside_hole(distance[around[k]] / h["radius"])
            basis[k, :, 1:] = 0.0  # the curve has the slope already
            read[k] = (HOLE_BLUR, 0, 0, 0)
        left = np.einsum("mk,mki,mkj->mij", weight, basis, basis) + np.diag([1e-9] + [SLOPE_RIDGE] * 3)
        share = np.einsum("mi,mki,mk->mk", np.linalg.solve(left, read[..., None])[..., 0], basis, weight)
        ok = around >= 0
        self.weights = sp.csr_matrix((share[ok], (np.repeat(np.arange(m), ok.sum(axis=1)), around[ok])), shape=(m, n))

    def apply(self, points: list[np.ndarray], scale: np.ndarray) -> list[np.ndarray]:
        """``points`` (stresses per cube: centre, then sides) with the fitted cubes' readings replaced."""
        if not len(self.cubes):
            return points
        fitted = scale[self.cubes, None] * (self.weights @ (points[0] / np.maximum(scale, 1e-12)[:, None]))
        out = []
        for p in points:
            p = p.copy()
            p[self.cubes] = fitted
            out.append(p)
        return out


def round_holes(mesh: Mesh, region: np.ndarray | None) -> list[dict]:
    """The part's round holes, for ``SurfaceFit``."""
    from .features import detect_features

    return [] if region is None else [f for f in detect_features(mesh, region) if f["type"] == "hole" and f["full_circle"]]


def read_surface(model: Model, points: list[np.ndarray], scale: np.ndarray) -> list[np.ndarray]:
    """``SurfaceFit.apply`` for ``model``; the fit is worked out once per grid and kept on it."""
    if model.surface_fit is None:
        model.surface_fit = SurfaceFit(model, model.holes)
    return model.surface_fit.apply(points, scale)


def _around(centres: np.ndarray, hole: dict, h: float) -> tuple[np.ndarray, np.ndarray]:
    """Cubes at a hole's wall, and every cube's distance from the hole's axis."""
    axis = np.asarray(hole["axis"], float)
    rel = centres - np.asarray(hole["center"], float)
    along = rel @ axis
    distance = np.linalg.norm(rel - along[:, None] * axis, axis=1)
    return (np.abs(along) <= hole["length"] / 2 + h) & (np.abs(distance - hole["radius"]) <= h), distance
