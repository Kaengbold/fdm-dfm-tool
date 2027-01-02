"""Check the heat simulation against CalculiX, an independent FEA solver (T-788).

CalculiX prints the same G-code on a fine mesh: bead after bead is added at the nozzle's temperature and
cools with the same constants (data/thermal.yaml) as the app, so a difference comes from our maths (coarse
cells, time steps, merged layers), not from the constants. It says nothing about whether those are right.

    python tools/ccx_heat.py [shape ...]      # no shape: all of them
    python tools/ccx_heat.py self             # the reference itself against a textbook case

Needs CalculiX: set CCX to the ccx program. Only for checking: it isn't part of the app.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "core")]

from fdmcore import gcode, kinematics, thermal  # noqa: E402
from fdmcore.profile import Profile  # noqa: E402

CCX = os.environ.get("CCX", "ccx")
SOLVER = os.environ.get("CCX_SOLVER", "SPOOLES")
W, LH = 0.45, 0.2  # line width and layer height of the test parts, mm
GAP = 0.01  # mm, thickness of the thin sheet that stands for the contact between two layers
NOZZLE_REACH = 1.5  # mm round the nozzle (thermal.yaml, nozzle_reheat)


@dataclass
class Shape:
    """Solid rectangles stacked on each other: [(lines in x, lines in y, layers)], centred on one another."""
    blocks: list
    speed: float = 40.0  # mm/s
    fan: int = 100
    min_layer_s: float = 0.0  # wait beside the part until the layer took this long
    material: str = "pla"
    printer: str = "bambu_a1"
    shift: tuple = (0.0, 0.0)  # moves the part over the app's cells, like a part placed elsewhere on the bed
    bead: int = 2  # elements across a line
    extra: dict = field(default_factory=dict)


SHAPES = {
    "pin": lambda: Shape([(8, 8, 20)], min_layer_s=4),
    "pin fast": lambda: Shape([(8, 8, 20)]),
    "pin shifted": lambda: Shape([(8, 8, 20)], min_layer_s=4, shift=(1.0, 1.0)),
    "pin no fan": lambda: Shape([(8, 8, 20)], min_layer_s=4, fan=0),
    "wall": lambda: Shape([(28, 4, 20)], min_layer_s=4),
    "wall shifted": lambda: Shape([(28, 4, 20)], min_layer_s=4, shift=(0.0, 1.0)),
    "block": lambda: Shape([(28, 28, 12)], min_layer_s=8, bead=1),
    "pin on a plate": lambda: Shape([(28, 28, 4), (8, 8, 14)], min_layer_s=4, bead=1),
    "abs pin": lambda: Shape([(8, 8, 20)], min_layer_s=6, fan=0, material="abs", printer="bambu_p1s"),
    "petg wall": lambda: Shape([(28, 4, 20)], min_layer_s=6, fan=50, material="petg"),
}


def write_gcode(s: Shape) -> str:
    """Outer wall, then straight lines inside it, turned a quarter each layer."""
    e = W * LH / (np.pi * 1.75**2 / 4)
    out = ["M83", f"M106 S{round(s.fan * 2.55)}"]
    z, k = 0.0, 0
    top = max(b[0] for b in s.blocks) * W / 2 + 10 + s.shift[0], max(b[1] for b in s.blocks) * W / 2 + 10 + s.shift[1]
    for nx, ny, layers in s.blocks:
        x0, y0 = top[0] - nx * W / 2, top[1] - ny * W / 2
        for _ in range(layers):
            z += LH
            k += 1
            path = []
            a, b, c, d = x0 + W / 2, y0 + W / 2, x0 + (nx - 0.5) * W, y0 + (ny - 0.5) * W
            loop = [(a, b), (c, b), (c, d), (a, d), (a, b)]
            out += [";LAYER_CHANGE", f"G1 Z{z:.3f} F600", "; FEATURE: Outer wall", f"G1 X{a:.4f} Y{b:.4f} F9000"]
            for p, q in zip(loop, loop[1:]):
                length = abs(q[0] - p[0]) + abs(q[1] - p[1])
                out.append(f"G1 X{q[0]:.4f} Y{q[1]:.4f} E{length * e:.6f} F{s.speed * 60:.0f}")
                path.append(length / s.speed)
            out.append("; FEATURE: Internal solid infill")
            along_x = k % 2 == 1
            lines, run = (ny - 2, (nx - 2) * W) if along_x else (nx - 2, (ny - 2) * W)
            for i in range(lines):
                side = (i + 1.5) * W
                lo, hi = (x0 + W, x0 + W + run) if along_x else (y0 + W, y0 + W + run)
                if i % 2:
                    lo, hi = hi, lo
                p, q = ((lo, y0 + side), (hi, y0 + side)) if along_x else ((x0 + side, lo), (x0 + side, hi))
                out += [f"G1 X{p[0]:.4f} Y{p[1]:.4f} F9000",
                        f"G1 X{q[0]:.4f} Y{q[1]:.4f} E{run * e:.6f} F{s.speed * 60:.0f}"]
                path.append(run / s.speed)
            wait = s.min_layer_s - sum(path)
            if wait > 0:
                out += [f"G1 X{x0 - 6:.3f} Y{y0 - 6:.3f} F9000", f"G4 P{wait * 1000:.0f}"]
    return "\n".join(out)


# ---- the reference -------------------------------------------------------------------------------------------

class Print:
    """The part as a fine grid of elements, each with the time the nozzle laid it, and CalculiX runs in between.

    Every layer has its own sheet of nodes top and bottom; a thin sheet of elements joins it to the layer below
    with the contact's conductance, as the app's joints have. Two births never share a run."""

    def __init__(self, s: Shape, tp, tm, c: dict, folder: str, dt: float = 0.1, deep: int = 1):
        self.s, self.c, self.dir, self.dt, self.deep = s, c, Path(folder), dt, deep
        self.tp, self.tm = tp, tm
        h = W / s.bead
        nx, ny = max(b[0] for b in s.blocks) * s.bead, max(b[1] for b in s.blocks) * s.bead
        lines = np.flatnonzero(np.isin(tp.kind, thermal.PART_KINDS))
        self.lo = np.array([10 + s.shift[0], 10 + s.shift[1]])
        cells = []  # layer, ix, iy
        k = 0
        for bx, by, layers in s.blocks:
            i0, j0 = (nx - bx * s.bead) // 2, (ny - by * s.bead) // 2
            i, j = np.meshgrid(np.arange(i0, i0 + bx * s.bead), np.arange(j0, j0 + by * s.bead), indexing="ij")
            for _ in range(layers):
                cells.append(np.column_stack([np.full(i.size, k), i.ravel(), j.ravel()]))
                k += 1
        self.cell = np.concatenate(cells)
        self.layers, self.nx, self.ny, self.h = k, nx, ny, h
        self.xy = self.lo + (self.cell[:, 1:] + 0.5) * h
        n = len(self.cell)
        self.born = np.zeros(n)
        for layer in range(k):  # laid by the nearest line of its layer, when the nozzle was beside it
            e = np.flatnonzero(self.cell[:, 0] == layer)
            own = lines[tp.layer[lines] == layer]
            a, d = tp.p0[own, :2].astype(float), (tp.p1[own, :2] - tp.p0[own, :2]).astype(float)
            f = np.clip(((self.xy[e, None] - a) * d).sum(2) / (d**2).sum(1), 0, 1)
            gap = np.linalg.norm(self.xy[e, None] - a - f[..., None] * d, axis=2)
            best = gap.argmin(1)
            at = np.arange(len(e))
            self.born[e] = tm.t0[own[best]] + (tm.t1[own[best]] - tm.t0[own[best]]) * f[at, best]
        # Nozzle temperature as the app has it: a little less at high flow.
        flow = tp.volume[lines] / np.maximum(tm.t1[lines] - tm.t0[lines], 1e-6)
        self.birth_c = c["nozzle_c"] - float(np.median(thermal._interp(c["melt_drop"], flow)))

        # Nodes: (layer, sheet 0..deep, ix, iy)
        sheets = deep + 1
        def node(layer, sheet, i, j):
            return ((layer * sheets + sheet) * (nx + 1) + i) * (ny + 1) + j
        L, i, j = self.cell.T
        ring = ((0, 0), (1, 0), (1, 1), (0, 1))
        self.conn = np.stack([np.column_stack([node(L, q, i + a, j + b) for a, b in ring] +
                                              [node(L, q + 1, i + a, j + b) for a, b in ring]) for q in range(deep)], 1)
        index = {tuple(v): e for e, v in enumerate(self.cell)}
        self.below = np.array([index.get((a - 1, b, d), -1) for a, b, d in self.cell])
        self.above = np.array([index.get((a + 1, b, d), -1) for a, b, d in self.cell])
        self.side = np.array([[index.get((a, b + u, d + v), -1) for u, v in ((0, -1), (1, 0), (0, 1), (-1, 0))]
                              for a, b, d in self.cell])
        self.glue = np.column_stack([np.column_stack([node(L - 1, deep, i + a, j + b) for a, b in ring]),
                                     np.column_stack([node(L, 0, i + a, j + b) for a, b in ring])])
        g = np.indices((k, sheets, nx + 1, ny + 1)).reshape(4, -1)
        self.nodes = np.column_stack([self.lo[0] + g[2] * h, self.lo[1] + g[3] * h,
                                      g[0] * (LH + GAP) + g[1] * LH / deep])
        self.T = np.full(len(self.nodes), float(c["chamber_c"]))
        self.write_mesh()

    def write_mesh(self) -> None:
        with open(self.dir / "nodes.inc", "w") as f:
            f.write("*NODE,NSET=ALL\n")
            np.savetxt(f, np.column_stack([np.arange(1, len(self.nodes) + 1), self.nodes]), "%d,%.6f,%.6f,%.6f")
        c = self.c
        t = np.r_[np.arange(0, 300, 4.0)]
        cp = thermal._heat_capacity(t, c)
        mm = 1e-3  # W/mK to W/mmK
        flat = W - np.pi / 4 * LH  # of a bead with round sides and the same plastic, as the app reckons it
        neck = c["contact"] * flat / W * 1e-6  # W/mm2K over the whole face
        joint = neck * GAP
        lines = [f"*PHYSICAL CONSTANTS,ABSOLUTE ZERO=-273.15,STEFAN BOLTZMANN={thermal.SIGMA * 1e-6:.9g}"]
        lines += ["*MATERIAL,NAME=MP", "*CONDUCTIVITY,TYPE=ORTHO", f"{c['k'] * mm:.6g},{c['k'] * mm:.6g},{c['k'] * c['z_ratio'] * mm:.6g}",
                  "*DENSITY", f"{c['rho'] * 1e-9:.6g}", "*SPECIFIC HEAT", *(f"{v:.6g},{x:.1f}" for v, x in zip(cp, t)),
                  "*SOLID SECTION,ELSET=EP,MATERIAL=MP"]
        self.tail = lines
        self.glue_lines = ["*MATERIAL,NAME=MJ", "*CONDUCTIVITY,TYPE=ORTHO", f"{joint * 1e-3:.6g},{joint * 1e-3:.6g},{joint:.6g}",
                           "*DENSITY", "1e-12", "*SPECIFIC HEAT", "1.", "*SOLID SECTION,ELSET=EJ,MATERIAL=MJ"]

    def mean(self, e) -> np.ndarray:
        """Each element's temperature (its plastic's mean)."""
        return self.T[self.conn[e]].mean(axis=(1, 2))

    def add(self, e: np.ndarray, alive: np.ndarray) -> None:
        """New plastic at nozzle temperature; where it touches its neighbour the two share their heat."""
        old = np.bincount(self.conn[alive].ravel(), minlength=len(self.T))
        new = np.bincount(self.conn[e].ravel(), minlength=len(self.T))
        hit = new > 0
        self.T[hit] = (self.T[hit] * old[hit] + self.birth_c * new[hit]) / (old[hit] + new[hit])

    def run(self, alive: np.ndarray, t0: float, t1: float, fan: float, z_print: float, dt: float) -> tuple:
        """One stretch of time without new plastic: (times, temperatures of every node then)."""
        c, mask = self.c, np.zeros(len(self.cell), bool)
        mask[alive] = True
        L = self.cell[:, 0]
        used = np.unique(self.conn[alive])
        glued = alive[(self.below[alive] >= 0)]
        number = np.full((len(self.cell), self.deep), -1)
        number[alive] = np.arange(1, alive.size * self.deep + 1).reshape(-1, self.deep)
        z = self.tp.layer_z[L] - LH / 2
        # The app's own convection, air temperature and fan, face by face.
        h = (thermal._interp(c["h_fan"], fan) * np.exp(-np.maximum(z_print - z, 0) / c["fan_falloff_mm"]) + c["h_still"]) * 1e-6
        room = float(thermal.chamber_air(c, (t0 + t1) / 2))
        air = room + (c["bed_c"] - room) * np.exp(-z / c["air_bed_mm"])
        films, rads = [], []
        open_top = alive[(self.above[alive] < 0) | ~mask[self.above[alive]]]
        bottom = alive[L[alive] == 0]
        samples = np.arange(t0, t1, 0.02)
        nozzle = kinematics.nozzle_at(self.tp, self.tm, samples) if len(samples) else np.zeros((0, 3))
        for e in open_top:
            films.append((number[e, -1], 2, air[e], h[e]))
            rads.append((number[e, -1], 2, air[e]))
        if len(nozzle) and not self.s.extra.get("no_nozzle"):
            d = np.linalg.norm(self.xy[open_top, None] - nozzle[:, :2], axis=2)
            share = ((d < NOZZLE_REACH) & (nozzle[:, 2] - z[open_top][:, None] < 2 * LH)).mean(1)
            for q, e in enumerate(open_top):
                if share[q] > 0:  # one film a face: the nozzle's heat and the air's together
                    g = c["nozzle_h"] * 1e-6 * share[q]
                    films[q] = (films[q][0], 2, (air[e] * h[e] + g * c["nozzle_c"]) / (h[e] + g), h[e] + g)
        films += [(number[e, 0], 1, c["bed_c"], c["bed_contact"] * 1e-6) for e in bottom]
        face = (3, 4, 5, 6)
        for q in range(4):  # only the part's skin; the cut beside a line still to come loses no heat
            skin = alive[self.side[alive, q] < 0]
            for r in range(self.deep):
                films += [(number[e, r], face[q], air[e], h[e]) for e in skin]
                rads += [(number[e, r], face[q], air[e]) for e in skin]
        lines = ["*INCLUDE,INPUT=nodes.inc", "*ELEMENT,TYPE=DC3D8,ELSET=EP"]
        ids = np.column_stack([np.arange(1, alive.size * self.deep + 1), self.conn[alive].reshape(-1, 8) + 1])
        lines += [",".join(map(str, row)) for row in ids.tolist()]
        lines += self.tail
        if len(glued):
            lines.append("*ELEMENT,TYPE=DC3D8,ELSET=EJ")
            ids = np.column_stack([np.arange(len(glued)) + alive.size * self.deep + 1, self.glue[glued] + 1])
            lines += [",".join(map(str, row)) for row in ids.tolist()] + self.glue_lines
        lines += ["*INITIAL CONDITIONS,TYPE=TEMPERATURE"] + [f"{i + 1},{self.T[i]:.6f}" for i in used]
        steps = max(1, int(np.ceil((t1 - t0) / dt - 1e-9)))
        lines += [f"*STEP,INC={steps + 5}", f"*HEAT TRANSFER,DIRECT,SOLVER={SOLVER}", f"{(t1 - t0) / steps:.9g},{t1 - t0:.9g}",
                  "*FILM"] + [f"{e},F{f},{sink:.5f},{v:.6g}" for e, f, sink, v in films]
        lines += ["*RADIATE"] + [f"{e},R{f},{sink:.5f},{c['emissivity']:.4f}" for e, f, sink in rads]
        lines += ["*NODE FILE", "NT", "*END STEP", ""]
        (self.dir / "job.inp").write_text("\n".join(lines))
        frd = self.dir / "job.frd"
        frd.unlink(missing_ok=True)
        p = subprocess.run([CCX, "-i", "job"], cwd=self.dir, env={"OMP_NUM_THREADS": "2", **os.environ},
                           capture_output=True, text=True, errors="replace")
        if p.returncode or not frd.exists() or "*ERROR" in p.stdout:
            raise RuntimeError(p.stdout[-1500:])
        out, rows = [], None
        for line in frd.read_text(errors="replace").splitlines():
            if line.startswith(" -4"):
                rows = [] if "NDTEMP" in line else None
            elif rows is not None and line.startswith(" -1"):
                rows.append((int(line[3:13]), float(line[13:25])))
            elif rows is not None and line.startswith(" -3"):
                T = self.T.copy()
                a = np.array(rows)
                T[a[:, 0].astype(int) - 1] = a[:, 1]
                out.append(T)
                rows = None
        if len(out) != steps:
            raise RuntimeError(f"{len(out)} results for {steps} time steps")
        self.T = out[-1]
        return t0 + (t1 - t0) * np.arange(1, steps + 1) / steps, out


def reference(s: Shape, tp, tm, c: dict, births: int = 6, dt: float = 0.1, deep: int = 1, keep=None) -> dict:
    """Print the part in CalculiX. ``births``: how many pieces a layer is laid in."""
    with tempfile.TemporaryDirectory() as folder:
        p = Print(s, tp, tm, c, folder, dt, deep)
        n = len(p.cell)
        cover, weld, above = np.full(n, np.nan), np.zeros(n), np.zeros(n)
        joint = np.full((n, len(thermal.DELAYS_S)), np.nan)
        groups = []
        for layer in range(p.layers):
            e = np.flatnonzero(p.cell[:, 0] == layer)
            e = e[np.argsort(p.born[e], kind="stable")]
            groups += [g for g in np.array_split(e, births)]
        times = [float(p.born[g].mean()) for g in groups]
        alive = np.zeros(0, int)
        for q, g in enumerate(groups):
            b = p.below[g]
            has = b >= 0
            under = p.mean(b[has])
            cover[b[has]] = under
            t_contact = (LH * 1e-3 / 2) ** 2 * c["rho"] * c["cp_melt"] / c["k"]
            weld[g[has]] += t_contact / thermal._reptation_s((p.birth_c + under) / 2, c)
            p.add(g, alive)
            alive = np.sort(np.concatenate([alive, g]))
            watch = alive[p.below[alive] >= 0]
            old = (p.mean(watch) + p.mean(p.below[watch])) / 2
            z_print = float(tp.layer_z[p.cell[g[0], 0]])
            t_prev = times[q]
            # Fine time steps while the new plastic cools fast, three times longer ones in a long wait after it.
            start = times[q]
            if q + 1 == len(groups):  # the app follows the last joints while they cool, too
                stretches = [(start, start + 1, dt), (start + 1, start + 10, 5 * dt), (start + 10, start + thermal.COOL_DOWN_S, 20 * dt)]
            elif times[q + 1] - start > 15 * dt:
                stretches = [(start, start + 10 * dt, dt), (start + 10 * dt, times[q + 1], 3 * dt)]
            else:
                stretches = [(start, times[q + 1], dt)]
            steps = [x for a, b, d in stretches for x in zip(*p.run(alive, a, b, s.fan, z_print, d))]
            for t, T in steps:
                p.T = T
                now = (p.mean(watch) + p.mean(p.below[watch])) / 2
                weld[watch] += (t - t_prev) / thermal._reptation_s((old + now) / 2, c)
                share = np.clip((np.maximum(old, now) - c["tg"]) / np.maximum(np.abs(old - now), 1e-9), 0, 1)
                above[watch] += (t - t_prev) * share
                for k, delay in enumerate(thermal.DELAYS_S):
                    due = (t_prev - p.born[watch] < delay) & (t - p.born[watch] >= delay)
                    part = (delay - (t_prev - p.born[watch[due]])) / (t - t_prev)
                    joint[watch[due], k] = old[due] + (now[due] - old[due]) * np.clip(part, 0, 1)
                old, t_prev = now, t
            if keep is not None:
                keep(p, t_prev)
        bond = np.where(p.below >= 0, np.minimum(weld, 1) ** 0.25, np.nan)
        return {"layer": p.cell[:, 0], "xy": p.xy, "born": p.born, "cover_c": cover, "bond": bond, "above_tg_s": above, "joint_c": joint}


# ---- the comparison ------------------------------------------------------------------------------------------

def app(s: Shape, tier: str = "quick", **overrides):
    profile = Profile.from_dict({"printer": s.printer, "material": s.material, "nozzle": "0.4"})
    tp = gcode.parse(write_gcode(s))
    tm = kinematics.timing(tp)
    return thermal.simulate(tp, tm, profile, tier, overrides=overrides or None), tp, tm, thermal.constants(profile, toolpath=tp)


def on_cells(r: dict, h) -> dict:
    """The reference averaged over the app's cells (joined slivers go to the nearest cell)."""
    from scipy.spatial import cKDTree

    node = np.empty(len(r["layer"]), int)
    for layer in np.unique(r["layer"]):
        ours, theirs = np.flatnonzero(h.layer == layer), np.flatnonzero(r["layer"] == layer)
        node[theirs] = ours[cKDTree(h.xy[ours]).query(r["xy"][theirs])[1]]
    count = np.bincount(node, minlength=len(h.layer))
    def mean(v):
        return np.bincount(node, v, minlength=len(h.layer)) / np.maximum(count, 1)
    return {"cover_c": mean(r["cover_c"]), "bond": mean(r["bond"]), "above_tg_s": mean(r["above_tg_s"]),
            "joint_4s": mean(r["joint_c"][:, thermal.DELAYS_S.index(4.0)]), "count": count}


def compare(h, r: dict) -> str:
    """App minus CalculiX over the layers away from the start and the end."""
    c = on_cells(r, h)
    ours = {"cover_c": h.cover_c, "bond": h.bond, "above_tg_s": h.above_tg_s, "joint_4s": h.joint_c[:, thermal.DELAYS_S.index(4.0)]}
    last = int(h.layer.max())
    use = (h.layer >= 2) & (h.layer < last - 2) & (c["count"] > 0)
    out = []
    for name, unit in (("cover_c", "C"), ("joint_4s", "C"), ("above_tg_s", "s"), ("bond", "")):
        a, b = ours[name][use], c[name][use]
        ok = np.isfinite(a) & np.isfinite(b)
        d = a[ok] - b[ok]
        if not len(d):
            continue
        digits = 2 if name == "bond" else 1
        out.append(f"{name} {np.median(a[ok]):.{digits}f} / {np.median(b[ok]):.{digits}f}{unit} "
                   f"(off {d.mean():+.{digits}f}, 90% within {np.quantile(np.abs(d), 0.9):.{digits}f}, hottest {a[ok].max():.{digits}f} / {b[ok].max():.{digits}f})")
    return " | ".join(out)


def check_reference() -> None:
    """A long square bar cooling in air against the textbook series (two crossed slabs)."""
    s = Shape([(8, 8, 1)], bead=4)
    a, tp, tm, c = app(s)
    c = {**c, "cp_melt": c["cp_glassy"], "latent": 0, "emissivity": 0.0, "bed_contact": 0.0, "air_bed_mm": 1e-6}
    with tempfile.TemporaryDirectory() as folder:
        p = Print(s, tp, tm, c, folder, 0.1, 1)
        everything = np.arange(len(p.cell))
        p.above = everything.copy()  # closed top: heat leaves through the four sides only
        p.T[:] = 200.0
        h_side = float(thermal._interp(c["h_fan"], 100)) + c["h_still"]
        half = 8 * W / 2 * 1e-3
        bi, alpha = h_side * half / c["k"], c["k"] / c["rho"] / c["cp_glassy"]
        roots = []
        for m in range(20):
            lo, hi = m * np.pi + 1e-9, m * np.pi + np.pi / 2 - 1e-9
            for _ in range(80):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if mid * np.tan(mid) < bi else (lo, mid)
            roots.append(lo)
        z = np.array(roots)
        for t0, t1 in ((0, 2), (2, 5), (5, 10), (10, 20)):
            p.run(everything, t0, t1, 100, float(tp.layer_z[0]), 0.1)
            series = (2 * bi**2 / (z**2 * (bi**2 + bi + z**2)) * np.exp(-(z**2) * alpha * t1 / half**2)).sum()
            print(f"bar after {t1:2d} s: {p.mean(everything).mean():.2f} C, textbook {25 + 175 * series**2:.2f} C")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["self"]:
        check_reference()
    else:
        for name in args or SHAPES:
            shape = SHAPES[name]()
            heat, path, clock, const = app(shape)
            ref = reference(shape, path, clock, const)
            print(f"{name:16s}", compare(heat, ref), flush=True)
            for tier, text in (("fine", "  1 mm cells"),):
                print(f"{text:16s}", compare(app(shape, tier)[0], ref), flush=True)
