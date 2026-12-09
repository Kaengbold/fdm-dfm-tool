"""Compare the quick strength model against the detailed level on real OrcaSlicer G-code (T-656).

Slices each test part with the installed OrcaSlicer at 2 / 3 / 4 walls (Bambu Lab P1S, 0.4 mm
nozzle, 15 % infill, 4 top / 3 bottom layers, recommended orientation by default), then runs
``api.strength`` both ways (``heat=False`` so only the shell / toolpath model differs) and prints
a Markdown table with shell share, safety factors, failure modes and the quick-vs-detailed gap.

    python tools/quick_vs_gcode.py                              # default suite (PLA + PETG)
    python tools/quick_vs_gcode.py --parts bar hook l_bracket   # subset of parts
    python tools/quick_vs_gcode.py --materials pla              # PLA only
    python tools/quick_vs_gcode.py --walls 2 3 4 --json out.json

Dev-only (needs OrcaSlicer installed locally; set ORCA_SLICER if not in the default install folder).
"""

from __future__ import annotations

import argparse
import base64
import importlib
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from fdmcore import api, gcode, mcp_server, strength  # noqa: E402
from fdmcore.mesh import Mesh, to_binary_stl  # noqa: E402
from fdmcore.profile import Profile  # noqa: E402
from fdmcore.slicer_cli import find_orca  # noqa: E402
from fdmcore.voxel import inside_fraction  # noqa: E402

SAMPLES = ROOT / "web" / "samples"
CORPUS = ROOT / "core" / "tests" / "corpus"
S_API = importlib.import_module("fdmcore.api.strength")


def _box_stl(sx: float, sy: float, sz: float) -> bytes:
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * [sx, sy, sz]
    f = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]
    return to_binary_stl(Mesh(v[np.array(f)]))


def _loaded_hook() -> tuple[bytes, list[dict], list[int] | None]:
    proj = json.loads((SAMPLES / "loaded_hook.json").read_text(encoding="utf-8"))
    return base64.b64decode(proj["part"]["stl"]), proj["loads"], proj["part"].get("face_ids")


def cases() -> dict[str, dict]:
    """Parts and realistic load cases covering bending, curved hooks, brackets, thin clips,
    upright layer tension, and hole pull-out."""
    hook_stl, hook_loads, hook_faces = _loaded_hook()
    return {
        "bar": {
            "label": "Bar 60×12×8, cantilever 5 kg",
            "stl": _box_stl(60, 12, 8),
            "loads": [
                {"point": [0, 6, 4], "radius": 4, "kind": "fixed"},
                {"point": [60, 6, 4], "radius": 4, "kind": "force", "kg": 5, "direction": "down"},
            ],
        },
        "hook": {
            "label": "Hook sample (loaded_hook.json)",
            "stl": hook_stl,
            "face_ids": hook_faces,
            "loads": hook_loads,
        },
        "l_bracket": {
            "label": "L-bracket sample, 10 kg on shelf",
            "stl": (SAMPLES / "l_bracket.stl").read_bytes(),
            "loads": [
                {"region": 1, "kind": "fixed"},
                {"region": 4, "kind": "force", "kg": 10, "direction": "down"},
            ],
        },
        "l_bracket_hole": {
            "label": "L-bracket flat, 10 kg pull on Ø6 hole",
            "stl": (SAMPLES / "l_bracket.stl").read_bytes(),
            "up": [0.0, 0.0, 1.0],
            "loads": [
                {"region": 1, "kind": "fixed"},
                {"region": 9, "kind": "force", "kg": 10, "direction": [1, 0, 0]},
            ],
        },
        "shelf_bracket": {
            "label": "Shelf bracket (corpus), 10 kg on shelf",
            "stl": (CORPUS / "shelf_bracket.stl").read_bytes(),
            "loads": [
                {"region": 7, "kind": "fixed"},
                {"region": 4, "kind": "force", "kg": 10, "direction": "down"},
            ],
        },
        "pegboard_hook": {
            "label": "Pegboard hook (corpus), 2 kg on tip",
            "stl": (CORPUS / "pegboard_hook.stl").read_bytes(),
            "loads": [
                {"region": 8, "kind": "fixed"},
                {"region": 6, "kind": "force", "kg": 2, "direction": "down"},
            ],
        },
        "drawer_handle": {
            "label": "Drawer handle (corpus), 10 kg pull",
            "stl": (CORPUS / "drawer_handle.stl").read_bytes(),
            "loads": [
                {"region": 2, "kind": "fixed"},
                {"region": 6, "kind": "fixed"},
                {"region": 4, "kind": "force", "kg": 10, "direction": [0, 0, 1]},
            ],
        },
        "cable_clip": {
            "label": "Cable clip sample, 1 kg opening arm",
            "stl": (SAMPLES / "cable_clip.stl").read_bytes(),
            "loads": [
                {"region": 5, "kind": "fixed"},
                {"region": 11, "kind": "force", "kg": 1, "direction": [1, 0, 0]},
            ],
        },
        "tall_pin": {
            "label": "Tall pin (corpus), 0.5 kg sideways",
            "stl": (CORPUS / "tall_pin.stl").read_bytes(),
            "loads": [
                {"region": 3, "kind": "fixed"},
                {"region": 1, "kind": "force", "kg": 0.5, "direction": [1, 0, 0]},
            ],
        },
    }


def _shell_shares(up, loads, prof: dict, walls: int, infill: float, top: int, bottom: int) -> tuple[float, float]:
    """Mean solid-shell plastic share across cubes: quick model vs deposited G-code."""
    p = Profile.from_dict(prof)
    model = S_API._load_case(loads, None)[0].model
    sh = strength.Shells(walls=walls, infill=infill, top=top, bottom=bottom)
    quick_shell = float(strength.solid_fraction(model, up, sh, p).mean())
    g = api._session.gcode
    q_rot, shift, rot = g["q"], g["shift"], g["rot"]
    to_part = lambda x, is_dir: (x @ q_rot.T) @ rot if is_dir else (x @ q_rot.T + shift) @ rot
    dep = gcode.deposit(g["toolpath"], model.grid, model.elems, to_part)
    inside = inside_fraction(api._session.mesh, model.grid)[tuple(model.elems.T)]
    room = np.maximum(inside, 0.05) * model.grid.h**3
    detailed_shell = float(np.clip(dep["volume"][:, :2].sum(axis=1) / room, 0.0, 1.0).mean())
    return quick_shell, detailed_shell


def measure(part_ids: list[str], materials: list[str], walls_list: list[int], *,
            printer: str = "bambu_p1s", nozzle: str = "0.4", infill: float = 0.15,
            top: int = 4, bottom: int = 3) -> list[dict]:
    suite = cases()
    rows = []
    for pid in part_ids:
        spec = suite[pid]
        api.load(spec["stl"], pid, spec.get("face_ids"))
        for mat in materials:
            prof = {"printer": printer, "material": mat, "nozzle": nozzle}
            up = spec.get("up") or api.orientations(prof)["orientations"][0]["up"]
            for w in walls_list:
                q = api.strength(up, spec["loads"], prof, walls=w, infill=infill, top=top, bottom=bottom, heat=False)
                sl = mcp_server._slice(
                    up, printer, mat, nozzle,
                    {
                        "wall_loops": str(w),
                        "sparse_infill_density": f"{int(round(infill * 100))}%",
                        "top_shell_layers": str(top),
                        "bottom_shell_layers": str(bottom),
                    },
                    keep_gcode=True,
                )
                api.load_gcode(sl["orcaslicer"]["gcode"], up)
                d = api.strength(up, spec["loads"], prof, detailed=True, heat=False, zoom=False)  # same grid as quick
                nolines = 1.0 / max(d["fi_layers_max"], d["fi_material_max"])
                q_shell, d_shell = _shell_shares(up, spec["loads"], prof, w, infill, top, bottom)
                q_sf, d_sf = float(q["safety_factor"]), float(d["safety_factor"])
                gap = (d_sf / q_sf - 1.0) * 100.0
                gap_nl = (nolines / q_sf - 1.0) * 100.0
                row = {
                    "part": pid,
                    "label": spec["label"],
                    "material": mat,
                    "walls": w,
                    "up": [round(float(x), 3) for x in up],
                    "quick_sf": round(q_sf, 3),
                    "quick_mode": q["mode"],
                    "detailed_sf": round(d_sf, 3),
                    "detailed_mode": d["mode"],
                    "detailed_nolines_sf": round(float(nolines), 3),
                    "gap_pct": round(gap, 1),
                    "gap_nolines_pct": round(gap_nl, 1),
                    "quick_shell_pct": round(q_shell * 100, 1),
                    "detailed_shell_pct": round(d_shell * 100, 1),
                    "missed_pct": float(d["detailed"]["missed_pct"]),
                }
                rows.append(row)
                print(
                    f"{pid:15s} {mat:4s} w={w} | Q={q_sf:6.2f}({q['mode']:8s}) "
                    f"D={d_sf:6.2f}({d['mode']:8s}) nl={nolines:6.2f} | "
                    f"gap={gap:+5.1f}% (nl={gap_nl:+5.1f}%) | shell={q_shell*100:4.0f}%/{d_shell*100:4.0f}% "
                    f"missed={row['missed_pct']:4.1f}%",
                    flush=True,
                )
    return rows


def format_markdown(rows: list[dict]) -> str:
    lines = [
        "| Part | Material | Walls | Shell (Q / D) | Quick ×SF | Detailed ×SF | Detailed without lines | Gap, all | Gap without lines | Detailed decides by |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    prev = None
    for r in rows:
        key = (r["part"], r["material"])
        label = r["label"] if key != prev else ""
        mat = r["material"].upper() if key != prev else ""
        prev = key
        lines.append(
            f"| {label} | {mat} | {r['walls']} | {r['quick_shell_pct']:.0f}% / {r['detailed_shell_pct']:.0f}% "
            f"| {r['quick_sf']:.2f} | {r['detailed_sf']:.2f} | {r['detailed_nolines_sf']:.2f} "
            f"| {r['gap_pct']:+.0f} % | {r['gap_nolines_pct']:+.0f} % | {r['detailed_mode']} |"
        )
    gaps = [r["gap_pct"] for r in rows]
    if gaps:
        lines += [
            "",
            f"Summary ({len(rows)} cases): gap min {min(gaps):+.1f} %, median {float(np.median(gaps)):+.1f} %, "
            f"max {max(gaps):+.1f} % (p10 {float(np.percentile(gaps, 10)):+.1f} %, p90 {float(np.percentile(gaps, 90)):+.1f} %).",
        ]
    return "\n".join(lines)


def main() -> int:
    suite = cases()
    ap = argparse.ArgumentParser(description="Measure quick vs detailed (OrcaSlicer G-code) strength gap.")
    ap.add_argument("--parts", nargs="+", choices=list(suite), default=list(suite), help="Parts to measure")
    ap.add_argument("--materials", nargs="+", default=["pla", "petg"], help="Materials (e.g. pla petg)")
    ap.add_argument("--walls", nargs="+", type=int, default=[2, 3, 4], help="Wall counts")
    ap.add_argument("--printer", default="bambu_p1s")
    ap.add_argument("--nozzle", default="0.4")
    ap.add_argument("--infill", type=float, default=0.15)
    ap.add_argument("--top", type=int, default=4)
    ap.add_argument("--bottom", type=int, default=3)
    ap.add_argument("--json", type=Path, default=None, help="Write full results JSON here")
    ap.add_argument("--detailed-grid", choices=["same", "line"], default="same",
                    help="same: detailed on the quick level's cubes (what the G-code changes, comparable with earlier "
                         "rounds); line: its own cubes of about a line width (T-718), so the gap includes the grid")
    args = ap.parse_args()
    if args.detailed_grid == "same":
        session = importlib.import_module("fdmcore.api.session")
        session._analysis["detailed_voxels"] = session._grid("strength_voxels")

    orca = find_orca()
    if orca is None:
        print("OrcaSlicer not found. Install it or set ORCA_SLICER to its executable.", file=sys.stderr)
        return 2
    print(f"Using OrcaSlicer: {orca}", flush=True)
    rows = measure(args.parts, args.materials, args.walls, printer=args.printer, nozzle=args.nozzle,
                   infill=args.infill, top=args.top, bottom=args.bottom)
    print("\n" + format_markdown(rows))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
