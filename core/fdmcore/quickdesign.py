"""Quick print's design changes (T-776): which of the suggested edits may go in by themselves, and which to ask about.

The line between the two is what a change can break. Taking a little plastic away where the check found something
(a teardrop roof, a rounded corner on the bed, a small chamfer at the bed) can't stop the part from fitting. Adding
plastic, or opening a gap, can: those are only offered. On top of ``design``'s edits this places ribs in the inside
corner that takes the most stress."""

from __future__ import annotations

import numpy as np

from .mesh import Mesh
from .profile import Profile

SMALL = ("short_bridge", "sharp_bed_corners", "elephant_foot")  # all of them cuts
OFFER = ("single_line_wall", "tall_boss", "foot_fillet", "open_gap", "support_marks")
RIB_SHARE = 0.18  # of the part's diagonal: how far a rib reaches along both faces
RIB_MM = (4.0, 20.0)
RIB_EVERY_MM = 20.0  # one rib per this much corner
MAX_RIBS = 4
MIN_CORNER_MM = 4.0
FILL_MM = 10.0  # the largest leg of a filled corner (handedits.SIZE_RANGE)
SCREW_HEAD = 1.0  # a screw's head and driver need the hole's diameter as radius (heads are about twice the hole)
SCREW_REACH_MM = 60.0  # this far in front of the hole


def pick(mesh: Mesh, edits: list[dict], features: list[dict], findings: list[dict], up, profile: Profile,
         weak: dict | None = None, corners: bool = True) -> dict:
    """``{"small", "offers"}`` out of ``design``'s ``edits`` (see api.quick_design). ``corners``: also place ribs (not
    on scans and sculptures, whose inside corners aren't joints)."""
    real = {f.get("finding_id") for f in findings if f.get("severity") in ("problem", "warn")}
    asked_by_check = [e for e in edits if e.get("source") == "finding" and not e.get("clash")]
    small = [e for e in asked_by_check if e["rule"] in SMALL and e["op"] == "cut"]
    rib = _weak_corner(mesh, weak, up, profile) if corners else None
    rib = rib and _clear_of_holes(rib, features)
    offers = [e for e in asked_by_check if e["rule"] in OFFER and e["finding_id"] in real]
    return {"small": small, "offers": ([rib] if rib else []) + offers}


def _weak_corner(mesh: Mesh, weak: dict | None, up, profile: Profile) -> dict | None:
    """The rib (or fill) for the inside corner at the weak spot, or None when the weak spot isn't at one."""
    from .features import CHAMFER_REACH_VOXELS
    from .handedits import nearest_edge, sharp_edges

    if not weak or not weak.get("point"):
        return None
    inside = [e for e in sharp_edges(mesh) if e["concave"]]
    k = nearest_edge(inside, weak["point"], reach=CHAMFER_REACH_VOXELS * float(weak.get("voxel_mm") or 1.0) / 2)
    return None if k is None else _rib(mesh, inside[k], np.asarray(up, float) / np.linalg.norm(up), profile)


def _rib(mesh: Mesh, edge: dict, up: np.ndarray, profile: Profile) -> dict | None:
    """Ribs across the inside corner at ``edge``; where the corner stands upright, a filled corner instead (ribs there
    would be plates hanging in the air). None when the faces are too small for it."""
    from .handedits import _inside_chamfers, edge_chain, nearest_edge, sharp_edges
    from .features import _edit
    from .handshapes import _leg, gusset_edit

    a, b = np.asarray(edge["a"]), np.asarray(edge["b"])
    length = float(np.linalg.norm(b - a))
    if length < MIN_CORNER_MM:  # the corner of a slot through a wall, not two sides that meet
        return None
    mid = (a + b) / 2
    size = float(np.clip(RIB_SHARE * np.linalg.norm(np.ptp(mesh.triangles.reshape(-1, 3), axis=0)), *RIB_MM))
    if abs((b - a) / max(length, 1e-9) @ up) > 0.7:
        size = min(_leg(mesh, mid, edge["t1"], edge["n1"], min(size, FILL_MM)), _leg(mesh, mid, edge["t2"], edge["n2"], min(size, FILL_MM)))
        if size < RIB_MM[0] / 2:
            return None
        edges = sharp_edges(mesh)
        ks = edge_chain(edges, nearest_edge(edges, mid))
        e = _edit("quick-fill", "quick_rib", "Fill the weak corner",
                  f"A sloped {size:.0f} mm fill ties the two sides of the corner together, so it bends less.",
                  _inside_chamfers(edges, ks, size), op="add")
    else:
        try:
            e = gusset_edit(mesh, mid, up, size, None, int(np.clip(round(length / RIB_EVERY_MM), 1, MAX_RIBS)), profile.line_width,
                            float(profile.material["max_overhang_deg"]), edit_id="quick-rib")
        except ValueError:  # the faces are too small, or the corner isn't one ribs fit in
            return None
        if any("may need support" in w for w in e["warnings"]):
            return None
        e["rule"] = "quick_rib"
        _name_ribs(e)
    e.update(source="offer", finding_id=None, fixes=None)
    return e


def _name_ribs(e: dict) -> None:
    n = len(e["pieces"])
    e["title"] = f"Add {n} ribs in the weak corner" if n > 1 else "Add a rib in the weak corner"
    e["description"] = "A small triangle ties the two sides of the corner together, so it bends less. It prints without support."


def _clear_of_holes(e: dict, features: list[dict]) -> dict | None:
    """``e`` without the pieces that stand in front of a hole, where a screw's head and the screwdriver go; None when
    nothing is left."""
    tris = np.frombuffer(e["mesh"], "<f4").reshape(-1, 3, 3).astype(float)
    ends = np.cumsum(e["pieces"])
    keep = []
    for i, n in enumerate(e["pieces"]):
        t = tris[ends[i] - n:ends[i]]
        # Corners, middles and edge middles, and the way from each to the piece's centre: dense enough for a small prism.
        pts = np.concatenate([t.reshape(-1, 3), t.mean(axis=1), (t + np.roll(t, 1, axis=1)).reshape(-1, 3) / 2])
        pts = np.concatenate([pts, (pts + pts.mean(axis=0)) / 2])
        if not any(_in_front(pts, f) for f in features if f.get("type") == "hole" and f.get("tag") != "none"):
            keep.append(i)
    if len(keep) == len(e["pieces"]):
        return e
    if not keep:
        return None
    e = {**e, "mesh": np.concatenate([tris[ends[i] - e["pieces"][i]:ends[i]] for i in keep]).astype("<f4").tobytes(),
         "pieces": [e["pieces"][i] for i in keep]}
    if e.get("intent") and len(e["intent"].get("shapes") or []) == len(ends):
        e["intent"] = {**e["intent"], "shapes": [e["intent"]["shapes"][i] for i in keep]}
    if e["id"] == "quick-rib":
        _name_ribs(e)
    return e


def _in_front(pts: np.ndarray, hole: dict) -> bool:
    d = pts - np.asarray(hole["center"], float)
    axis = np.asarray(hole["axis"], float)
    along = d @ axis
    off = np.linalg.norm(d - along[:, None] * axis, axis=1)
    return bool(np.any((off < SCREW_HEAD * hole["diameter"]) & (np.abs(along) < SCREW_REACH_MM)))
