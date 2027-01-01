# Quick strength level vs the real toolpaths (T-656)

Measured 2026-12-04 (Claude). Question from a user: "how confident are we that the numbers based on the number of walls
are correct: do we simulate true wall placement, top layers and infill as the slicer would, or an approximation?"

## What each level does

- **Quick level** (`strength.solid_fraction`, `element_scale`): voxels; walls are `walls × line width` deep from the
  side surfaces, top / bottom layers `layers × layer height` deep from surfaces facing up / down, sparse infill inside
  as a homogeneous material scaled by `infill^1.5` (Gibson–Ashby). Within a layer the plastic is the same in every
  direction. No seams, no gaps between walls and infill, no line directions.
- **Detailed level** (`gcode.py` → `strength.printed_from`): the sliced G-code's real plastic per cube, which way its
  lines run and when they were printed. It adds a third way to break: neighbouring lines in a layer pulling apart
  sideways ("lines").

## Measurement (round 1, before the fix below)

`api.strength` both ways on parts sliced by the installed OrcaSlicer (Bambu Lab P1S, PLA, 0.4 mm, 15 % infill, 4 top /
3 bottom layers, recommended orientation), `heat=False` so only the shell model differs. "Without lines" leaves out
the detailed level's extra failure mode (as `test_gcode.test_detailed_strength_close_to_simple_for_the_same_print`).

| Part | Walls | Quick ×SF | Detailed ×SF | Detailed without lines | Gap, all | Gap without lines | Detailed decides by |
|---|---|---|---|---|---|---|---|
| Bar 60×12×8, cantilever 5 kg | 2 | 1.03 | 0.69 | 0.85 | −33 % | −18 % | lines |
| | 3 | 1.12 | 0.83 | 0.85 | −26 % | −24 % | lines |
| | 4 | 1.21 | 0.79 | 0.93 | −35 % | −23 % | lines |
| Hook sample (loaded_hook.json) | 2 | 7.88 | 2.91 | 6.09 | −63 % | −23 % | lines |
| | 3 | 10.62 | 8.65 | 9.04 | −19 % | −15 % | lines |
| | 4 | 14.60 | 14.07 | 14.07 | −4 % | −4 % | material |
| L-bracket sample, 10 kg on the shelf | 2 | 0.89 | 0.66 | 1.30 | −26 % | +46 % | lines |
| | 3 | 0.95 | 0.43 | 0.99 | −55 % | +4 % | lines |
| | 4 | 1.68 | 1.50 | 1.50 | −11 % | −11 % | material |

(`missed_pct`, plastic in the G-code outside the model: 0 % for bar and hook, ~4 % for the bracket.)

## What it means

- The quick level is **optimistic**: in 9 of 9 cases the real toolpaths give a lower safety factor, by 4–63 %.
- Most of the gap is the "lines" failure mode, which the quick level doesn't have at all. It matters most with few
  walls, where the stress runs across the infill / wall lines.
- Without it the shell model itself is within about −25 % … +5 % on bar and hook; the bracket at 2 walls is +46 %
  (detailed stronger), so it is not a single factor.
- The L-bracket's detailed result at 3 walls (0.43) is lower than at 2 walls (0.66): worth a look at the "lines"
  criterion's sensitivity before it is used to correct the quick level.

## Left to do after round 1 (done in round 2 below)

1. Give the quick level an estimate of the "lines" mode (or a knock-down calibrated on a larger set) so a recipe the
   optimizer recommends doesn't fall below its target on the real G-code.
2. Until then, the quick result's range (`safety_range`) should include this gap; the page could say "the real print
   may be up to ~1/3 weaker; check with the detailed level (Simulation, sliced G-code)".
3. More parts (the corpus) and other materials, then a test that keeps the gap inside an agreed band.

Script (round 1): a scratch script, now `tools/quick_vs_gcode.py`; slicing with `mcp_server._slice(..., keep_gcode=True)`,
then `api.load_gcode` and `api.strength(..., detailed=True, heat=False)` against `api.strength(..., walls=w,
infill=0.15, top=4, bottom=3, heat=False)`.

## Round 2 (2026-12-05): the L-bracket anomaly, a fix, more parts and PETG

### Why 3 walls came out weaker than 2 on the L-bracket

The "lines" failure (neighbouring lines in a layer pulled apart) read a direction from every cube's lines. Three
artefacts of the detailed level's cube grid made it far too sensitive:

1. Each line was sampled only on its centreline, so on fine grids (h ≲ 0.5 mm) a cube between two wall lines got
   no plastic, and an outer cube only a sliver: fake gaps and fake one-direction cubes.
2. Sparse infill counted towards "lines all one way" like solid plastic, although infill is a cellular lattice
   whose strength the infill model already covers.
3. Top / bottom skins alternate ±45° from layer to layer, but a cube holds one or two layers, so many cubes saw a
   single direction and were judged as weak across it.

Most likely the third wall moved the wall / infill boundary into cubes where these effects stacked up, so the
bracket "lost" strength; with all three fixed the order is right again. Fixes in `gcode.deposit` and `strength.printed_from`: lines are spread across their real
bead width (three offsets of the width worked out from volume / length / layer height), only walls and solid
layers count for line alignment (weighted by their share of the cube's plastic), solid-layer directions are
averaged over 3 × 3 × 3 cubes, and the sparse-infill density is averaged over the cavity room (about 4 mm), not
the whole cube. `test_lines_pulled_apart_sideways_are_weak` (a solid plate with all lines one way) still fails by
"lines", as it should. After the fix the bracket goes 1.44 → 1.59 → 2.42 for 2 / 3 / 4 walls.

### Measurement

`python tools/quick_vs_gcode.py` (54 cases: 9 parts × PLA / PETG × 2 / 3 / 4 walls; Bambu Lab P1S, 0.4 mm, 15 %
infill, 4 top / 3 bottom, `heat=False`). Gap = detailed / quick − 1.

| Part | Material | Walls | Shell (Q / D) | Quick ×SF | Detailed ×SF | Detailed without lines | Gap, all | Gap without lines | Detailed decides by |
|---|---|---:|---|---:|---:|---:|---:|---:|---|
| Bar 60×12×8, cantilever 5 kg | PLA | 2 | 40% / 38% | 0.84 | 0.86 | 0.86 | +3 % | +3 % | material |
|  |  | 3 | 46% / 43% | 0.92 | 0.92 | 0.92 | +0 % | +0 % | material |
|  |  | 4 | 52% / 47% | 1.02 | 1.01 | 1.01 | -2 % | -2 % | material |
| Bar 60×12×8, cantilever 5 kg | PETG | 2 | 40% / 38% | 0.75 | 0.77 | 0.77 | +2 % | +2 % | material |
|  |  | 3 | 46% / 43% | 0.82 | 0.83 | 0.83 | +0 % | +0 % | material |
|  |  | 4 | 52% / 47% | 0.92 | 0.91 | 0.91 | -2 % | -2 % | material |
| Hook sample (loaded_hook.json) | PLA | 2 | 52% / 46% | 7.88 | 8.56 | 8.56 | +9 % | +9 % | material |
|  |  | 3 | 69% / 58% | 10.62 | 11.12 | 11.12 | +5 % | +5 % | material |
|  |  | 4 | 85% / 71% | 14.60 | 14.00 | 14.00 | -4 % | -4 % | material |
| Hook sample (loaded_hook.json) | PETG | 2 | 52% / 46% | 7.09 | 7.71 | 7.71 | +9 % | +9 % | material |
|  |  | 3 | 69% / 58% | 9.56 | 10.01 | 10.01 | +5 % | +5 % | material |
|  |  | 4 | 85% / 71% | 13.14 | 12.60 | 12.60 | -4 % | -4 % | material |
| L-bracket sample, 10 kg on shelf | PLA | 2 | 50% / 40% | 0.95 | 1.44 | 1.44 | +51 % | +51 % | material |
|  |  | 3 | 64% / 53% | 1.11 | 1.59 | 1.59 | +43 % | +43 % | material |
|  |  | 4 | 79% / 65% | 2.57 | 2.42 | 2.42 | -6 % | -6 % | material |
| L-bracket sample, 10 kg on shelf | PETG | 2 | 50% / 40% | 0.89 | 1.33 | 1.33 | +50 % | +50 % | material |
|  |  | 3 | 64% / 53% | 1.00 | 1.43 | 1.43 | +43 % | +43 % | material |
|  |  | 4 | 79% / 65% | 2.32 | 2.17 | 2.17 | -6 % | -6 % | material |
| L-bracket flat, 10 kg pull on Ø6 hole | PLA | 2 | 47% / 42% | 11.30 | 11.97 | 11.97 | +6 % | +6 % | material |
|  |  | 3 | 54% / 48% | 10.67 | 11.51 | 11.51 | +8 % | +8 % | material |
|  |  | 4 | 61% / 55% | 11.53 | 12.06 | 12.06 | +5 % | +5 % | material |
| L-bracket flat, 10 kg pull on Ø6 hole | PETG | 2 | 47% / 42% | 10.17 | 10.78 | 10.78 | +6 % | +6 % | material |
|  |  | 3 | 54% / 48% | 9.60 | 10.36 | 10.36 | +8 % | +8 % | material |
|  |  | 4 | 61% / 55% | 10.38 | 10.86 | 10.86 | +5 % | +5 % | material |
| Shelf bracket (corpus), 10 kg on shelf | PLA | 2 | 50% / 44% | 1.45 | 1.36 | 1.36 | -6 % | -6 % | material |
|  |  | 3 | 63% / 55% | 1.70 | 1.61 | 1.61 | -5 % | -5 % | material |
|  |  | 4 | 76% / 65% | 1.54 | 1.74 | 1.74 | +13 % | +13 % | material |
| Shelf bracket (corpus), 10 kg on shelf | PETG | 2 | 50% / 44% | 1.33 | 1.24 | 1.24 | -6 % | -6 % | material |
|  |  | 3 | 63% / 55% | 1.53 | 1.45 | 1.45 | -5 % | -5 % | material |
|  |  | 4 | 76% / 65% | 1.38 | 1.56 | 1.56 | +13 % | +13 % | material |
| Pegboard hook (corpus), 2 kg on tip | PLA | 2 | 48% / 48% | 1.96 | 2.28 | 2.28 | +16 % | +16 % | material |
|  |  | 3 | 60% / 56% | 2.32 | 2.59 | 2.59 | +12 % | +12 % | material |
|  |  | 4 | 70% / 64% | 2.32 | 2.90 | 2.90 | +25 % | +25 % | material |
| Pegboard hook (corpus), 2 kg on tip | PETG | 2 | 48% / 48% | 1.77 | 2.05 | 2.05 | +16 % | +16 % | material |
|  |  | 3 | 60% / 56% | 2.09 | 2.33 | 2.33 | +12 % | +12 % | material |
|  |  | 4 | 70% / 64% | 2.09 | 2.61 | 2.61 | +25 % | +25 % | material |
| Drawer handle (corpus), 10 kg pull | PLA | 2 | 31% / 31% | 6.84 | 7.18 | 7.18 | +5 % | +5 % | material |
|  |  | 3 | 39% / 37% | 6.45 | 7.30 | 7.30 | +13 % | +13 % | material |
|  |  | 4 | 47% / 44% | 7.36 | 7.63 | 7.63 | +4 % | +4 % | material |
| Drawer handle (corpus), 10 kg pull | PETG | 2 | 31% / 31% | 6.16 | 6.46 | 6.46 | +5 % | +5 % | material |
|  |  | 3 | 39% / 37% | 5.80 | 6.57 | 6.57 | +13 % | +13 % | material |
|  |  | 4 | 47% / 44% | 6.62 | 6.87 | 6.87 | +4 % | +4 % | material |
| Cable clip sample, 1 kg opening arm | PLA | 2 | 68% / 58% | 2.18 | 2.33 | 2.33 | +7 % | +7 % | material |
|  |  | 3 | 83% / 76% | 3.33 | 2.75 | 2.75 | -17 % | -17 % | material |
|  |  | 4 | 88% / 80% | 4.11 | 2.92 | 2.92 | -29 % | -29 % | material |
| Cable clip sample, 1 kg opening arm | PETG | 2 | 68% / 58% | 1.96 | 2.10 | 2.10 | +7 % | +7 % | material |
|  |  | 3 | 83% / 76% | 3.00 | 2.48 | 2.48 | -17 % | -17 % | material |
|  |  | 4 | 88% / 80% | 3.70 | 2.63 | 2.63 | -29 % | -29 % | material |
| Tall pin (corpus), 0.5 kg sideways | PLA | 2 | 60% / 50% | 0.62 | 0.88 | 0.88 | +42 % | +42 % | layers |
|  |  | 3 | 75% / 64% | 0.68 | 0.88 | 0.88 | +28 % | +28 % | layers |
|  |  | 4 | 88% / 76% | 0.83 | 0.94 | 0.94 | +13 % | +13 % | layers |
| Tall pin (corpus), 0.5 kg sideways | PETG | 2 | 60% / 50% | 0.68 | 0.95 | 0.95 | +40 % | +40 % | layers |
|  |  | 3 | 75% / 64% | 0.74 | 0.95 | 0.95 | +27 % | +27 % | layers |
|  |  | 4 | 88% / 76% | 0.90 | 1.01 | 1.01 | +12 % | +12 % | layers |

**Summary (54 cases):** gap −29 % … +51 %, median +6 % (10th percentile −6 %, 90th +37 %). PLA and PETG give the
same gaps (same toolpaths, the material scales both levels alike). With the fix, "lines" no longer decides any of
these parts. The quick level's own shell model is what's left: it is pessimistic on thick parts where the
detailed level finds more plastic (L-bracket at 2–3 walls, tall pin) and optimistic on thin parts that are nearly
all wall (cable clip at 3–4 walls, −17 / −29 %, where the voxel shell counts the wall share higher than the real
G-code: 88 % vs 80 %).

### What the app does with it

- `thresholds.yaml` `strength_uncertainty.quick_vs_gcode_range: [0.7, 1.2]`: the quick result's range
  (`strength.safety_range`, used by `api.strength` and the optimizer) now includes the measured gap. 0.7 covers
  the worst measured case (−29 %); the top stays cautious at 1.2 rather than the measured +51 %. The detailed
  level gets no such range (it reads the real G-code).
- Where a quick safety range is shown (Options, the problems summary card, Done), the hint says the real print
  can be up to about 30 % weaker and to check important parts in Simulation.
- `test_gcode.test_quick_vs_recorded_orcaslicer_gcode_stays_within_band` keeps the gap in band on recorded
  OrcaSlicer G-code (bar, hook, L-bracket at 2 and 3 walls, `core/tests/gcode/quick_vs_gcode_*.gcode.gz`, 640 KB):
  detailed ≥ the quick range's low end, within 0.7–1.6 × quick, and the bracket's 3 walls ≥ 2 walls. A PETG
  variant slices live and skips without OrcaSlicer.

### Still open (not part of T-656)

- The optimizer still picks a recipe by the quick level's nominal safety, so a thin, wall-heavy part (cable clip
  at 4 walls) can be recommended at a target the real G-code misses by up to ~30 %. Picking by the low end would
  add plastic to every part; better to fix the quick shell model's wall share for thin parts (new task).

## Round 3 (2026-12-08, T-679 / T-720): plastic shared between cubes by overlap

### What T-679 found

The cable clip's −29 % at 4 walls was mostly not the quick level. Its weak spot sits in surface cubes only partly
inside the part, and the detailed level counted their plastic badly: each sample of a line went wholly to the cube
its centre fell in, so a line lying across a cube boundary landed on one side only. On the plain 60 × 12 × 8 bar the
surface cubes got 0.56 (top), 0.93 (bottom), 0.98 (long sides) and 1.22 (ends) of the plastic their room holds,
though the total was right. The weakest cube decides, so this noise always pulled the detailed level down, most on
thin parts where nearly every cube is a surface cube. Experiments (scratch, not committed): giving the clip's
surface cubes the inside density brought its gap to −8 %; a 0.91 knock-down on the quick level's shell (what
T-679's Do suggested) only to −25 %, and it made the hook at 2 walls 20 % weaker; smoothing every cube over its
neighbours moved parts that were fine (bar −12 … −16 %).

### The fix (T-720, `gcode.deposit`)

Each line is cut into pieces at most h/3 long and two strips across its bead width; each piece is a small box
(length × half the width × layer height) whose plastic is split between the cubes it overlaps, in proportion to
the overlap along each grid axis (`gcode._split_boxes`). The bar's surface cubes now get 0.81 (top), 1.01
(bottom), 0.90 (long sides) and 1.12 (ends). What is left is mostly real: OrcaSlicer's last layer tops out at
7.88 mm on the 8 mm bar (0.2 mm first layer + 0.24 mm layers), so the top cube's room isn't all printed, and the
solid layers' lines overlap the walls at the ends. Less plastic falls off the grid (L-bracket at 12 000 cubes:
4.6 % → 3.6 %). Cost: about 2.5× the old deposit natively (L-bracket, 29 000 lines: 0.5 → 1.3 s at 12 000 cubes,
0.8 → 2.2 s at 40 000), inside a check that takes minutes.

### Measurement

`python tools/quick_vs_gcode.py`, same 54 cases and settings as round 2. Gap = detailed / quick − 1.

| Part | Walls | Gap, round 2 | Gap, round 3 |
|---|---:|---:|---:|
| Bar 60×12×8, cantilever 5 kg | 2 / 3 / 4 | +3 / +0 / −2 % | +7 / +5 / +4 % |
| Hook sample | 2 / 3 / 4 | +9 / +5 / −4 % | +12 / +11 / +1 % |
| L-bracket sample, on shelf | 2 / 3 / 4 | +51 / +43 / −6 % | +45 / +41 / −2 % |
| L-bracket flat, pull on hole | 2 / 3 / 4 | +6 / +8 / +5 % | +6 / +9 / +6 % |
| Shelf bracket (corpus) | 2 / 3 / 4 | −6 / −5 / +13 % | −6 / −5 / +17 % |
| Pegboard hook (corpus) | 2 / 3 / 4 | +16 / +12 / +25 % | +10 / +8 / +23 % |
| Drawer handle (corpus) | 2 / 3 / 4 | +5 / +13 / +4 % | +5 / +13 / +5 % |
| Cable clip sample | 2 / 3 / 4 | +7 / −17 / −29 % | +14 / −13 / −26 % |
| Tall pin (corpus) | 2 / 3 / 4 | +42 / +28 / +13 % | +43 / +38 / +22 % |

PLA and PETG give the same gaps (shown once). **Summary (54 cases):** −26 % … +45 %, median +8 % (10th percentile
−6 %, 90th +40 %); before −29 % … +51 %, median +6 %. "Lines" still decides none of them.

### What is left on the cable clip

Near its weak spot OrcaSlicer's beads cover only ~91 % of the cross-section at 4 walls (scratch check with the
layer's section and the beads as rectangles at their real widths: 90.9 % at z 5, 91.5 % at z 8.9; plastic 95–96 %
of the area). The narrow arm gets Arachne walls of 0.37–0.44 mm and small gaps where the loops meet, which the
quick level's "walls are solid" doesn't know. That is a real difference for the quick level to learn (T-679, after
the grid and zoom work in T-718 / T-719), not a counting error any more.

## Grid size (2026-12-08, T-718)

The detailed level now solves on cubes about one line width across (part volume / line width³, between the normal
12 000 and the Expert cap `detailed_voxels`, 150 000). Before that could work, the cubes left out around clamps and
spot loads had to become a fixed width: with 2 rings they shrank with the cubes and the clamp's endless stress peak
crept in (L-bracket detailed ×1.59 at 12 000 cubes, ×0.73 at 150 000). Now at least 3 mm around the rim of held
areas and spot loads; a load spread over a whole face keeps 2 rings.

Quick level, PLA, 3 walls, 15 % infill, normal grid vs about one line width (native, Python):

| Part | 12 000 cubes | ~line width | Change |
|---|---:|---:|---:|
| Bar 60×12×8, cantilever 5 kg | 1.07 (0.78 mm) | 0.87 (0.45 mm, 12 s) | −19 % |
| Hook sample | 10.6 (0.87 mm) | 5.64 (0.45 mm, 17 s) | −47 % |
| L-bracket sample, on shelf | 1.11 (1.05 mm) | 0.84 (0.45 mm, 43 s) | −25 % |
| L-bracket flat, pull on hole | 10.7 (1.05 mm) | 8.06 (0.45 mm, 41 s) | −24 % |
| Shelf bracket (corpus) | 1.70 (1.00 mm) | 1.03 (0.43 mm, 35 s) | −39 % |
| Pegboard hook (corpus) | 2.32 (0.70 mm) | 1.40 (0.30 mm*) | −40 % |
| Drawer handle (corpus) | 6.45 (1.09 mm) | 4.48 (0.50 mm, 32 s) | −31 % |
| Cable clip sample | 3.33 (0.43 mm) | 1.96 (0.21 mm*) | −41 % |
| Tall pin (corpus) | 0.68 (0.58 mm) | 0.33 (0.40 mm*) | −52 % |

\* finer than a line width (a slip in the measuring script); the trend is the same.

Convergence with the 3 mm band (Quick): bar ×1.07 / 1.02 / 0.88 / 0.81 / 0.84 / 0.78 at 12 / 30 / 63 / 100 / 160 /
250 thousand cubes; L-bracket ×1.11 / 0.86 / 0.83 at 12 / 40 / 100 thousand. About one line width is within ~10 % of
the finest runs. So the normal grid is 20–50 % too safe on every part here: the plain 8-node cubes are too stiff in
bending with few across a wall, and the stress is read half a cube inside the surface (T-750). Browser time of the
whole detailed check (L-bracket, Pyodide): 42 000 cubes 25 s, 104 000 cubes 43 s, 157 000 cubes 105 s
(`node tools/time_detailed_pyodide.mjs`).

The rounds above compare Quick and Detailed on the same grid (`tools/quick_vs_gcode.py --detailed-grid same`, the
default), so they measure what the G-code changes; `--detailed-grid line` includes the grid difference.

## Why the normal grid reads too safe, and zoom boxes (2026-12-09, T-750 / T-719)

**Surface reading (T-750).** The stress was read at each cube's centre, half a cube inside the surface. On a textbook
cantilever (60 × 12 × 8 mm, tip load) the centre of the outer cube reads 1/n low with n cubes across the bending
direction (−33 % at 3, −25 % at 4, −12 % at 8); read on the cube's side where it is the part's surface (strain of the
8-node cube changes linearly across it), it is within 1–7 % of M·c/I (`fea.surface_stress`; a cube only partly part
is read where its plastic ends). Test: `test_coarse_cantilever_reads_the_stress_on_its_surface`.

Tried and dropped: incompatible-mode cubes (Wilson–Taylor, condensed, same cost per cube). Exact on the cantilever at
2–4 cubes across (deflection −13 % → −1 % at 2), but on the 9 parts they changed the safety by about 1 %, while
making the parts ~5 % softer pushed more of them over the large-bending trigger (the L-bracket optimiser run went from
4.4 s to 20.7 s) and moved the tuned warping (curl +7 %). Plain cubes stay.

**What the 9-part gap really is.** Surface reading moved the 9 parts by only ~1 % (bar ×1.07 → 1.06 at 12 000 cubes),
so it is not the main cause. Printed solid (100 % infill) the gap between 12 000 cubes and about a line width is
−5 … −32 % (bar −5, hook −32, L-bracket +2, L-bracket hole −22, shelf −14, pegboard −26, drawer −28, clip −23, pin
−22 %); with 3 walls and 15 % infill it is −19 … −52 %. Two causes:

1. Thin shells blurred: a 1.35 mm shell is one or two coarse cubes, which share their room with the soft infill
   behind (stiffness mixed as if side by side). Where load must pass from the shell into the infill and back (near
   clamps and loads, where a wall turns), the fine grid finds much more strain in the infill next to the shell. This
   adds 5–30 points to the gap.
2. Corners and the rims of held areas: the weak spot on several parts sits at a sharp inside corner or just past the
   3 mm band around a held face, where the stress keeps rising as the cubes shrink (not converged: hook ×14.3 at
   0.58 mm, ×10.7 at 0.45 mm, solid). A finer whole-part grid isn't the truth there either (T-723).

**Zoom boxes (T-719, `zoom.py`).** After the run over the whole part, up to 3 boxes (at least 3 mm or 3 coarse cubes
each way from the weak spot, +2 coarse cubes of margin) are cut in cubes of a line width (Simple) or half a line width
(Detailed / Complete), their material worked out the same way as on the whole part (on a bigger box so walls and
infill aren't cut off), their sides moved as the coarse run says (submodelling), supports and loads inside them
applied, and the same 3 mm band around held rims left out. Fed a run already on the box's cube size, a box gives the
same answer within 5–8 % (bar ×0.80 vs ×0.85; `test_a_box_on_the_same_cubes_finds_what_the_whole_part_run_found`).
From the coarse run (Simple, 3 walls, 15 % infill; gap to a whole-part line-width run):

| Part | Coarse | Zoomed |
|---|---:|---:|
| Bar 60×12×8, held on a spot | +23 % | +26 % |
| Hook sample | +79 % | +22 % |
| L-bracket sample, on shelf | +30 % | +4 % |
| L-bracket flat, pull on hole | +39 % | −29 % |
| Shelf bracket (corpus) | +58 % | +44 % |
| Pegboard hook (corpus) | +57 % | +27 % |
| Drawer handle (corpus) | +41 % | +10 % |
| Tall pin (corpus) | +110 % | +32 % |

(Cable clip: its normal grid is already 0.43 mm, a line-width box adds nothing.) The boxes roughly halve the error but
don't reach ±10 %: they take their sides from the coarse run, whose movement is itself off where the coarse grid
blurs the shell next to a clamp or a load (the bar's weak spot is next to the held spot: a 6 mm margin still gives
+18 %), and boxes containing a load inherit the coarse load spread (L-bracket hole, −29 %).

So the boxes run where they are honest: the detailed check (on line-width cubes the coarse movement is good) and
"Check accuracy" (`fine`). The plain Simple check stays on the optimiser's grid so the two agree; it is still too
safe by the amounts above, which T-750 leaves open (see TASKS.md).

Detailed level, zoomed at half a line width (0.23 mm) from its line-width run, against a whole-part run as fine as
fits natively (OrcaSlicer, PLA, 3 walls, 15 %): bar ×0.58 vs ×0.54 at 0.30 mm (+8 %); cable clip ×2.25 vs ×1.24 at
0.23 mm, but the clip's whole-part answer keeps falling with the cubes (×3.53 at 0.45 mm): its weak spot is a sharp
inside corner, which no cube size settles (T-723). Browser (Pyodide, L-bracket quick check): 26.5 s, the boxes add
8–13 s (`node tools/time_detailed_pyodide.mjs l_bracket quick`).

## Inside corners (T-723)

**What the grid sees.** A T-shaped shoulder: a 4 mm wall on a 12 mm base, 10 mm deep, 20 N sideways 30 mm above the corner, PLA (50 MPa in the layer plane). The beam stress at the root is 6M/(t·d²) = 22.5 MPa. Without a corner factor, the quick check's safety means a stress of:

| inside corner | 0.5–0.6 mm cubes | 0.39 mm cubes (`fine`) |
|---|---|---|
| sharp | 0.95 × beam | 1.18 × beam |
| r 0.5 mm | 1.08 × | 1.11 × |
| r 1 mm | 1.02 × | 1.08 × |
| r 2 mm | 0.99 × | 0.98 × |
| r 3 mm | 0.89 × | 0.91 × |

So the grid reads about the beam stress, whatever the corner. The concentration is missing, not half counted. (T-342's note warned against multiplying the voxel peak by Kt; this is the measurement that settles it for the whole-part grid.)

**The factor.**
- Kt is Pilkey, *Formulas for Stress, Strain, and Structural Matrices*, 2nd ed. (Wiley 2005): the shoulder-fillet fit for a stepped flat bar in bending, as given at amesweb.info/stress-concentration-factor-calculator/shoulder-fillets-in-flat-bar.aspx. It checks out against Peterson's chart values (D/d 1.5, r/d 0.1: 1.86; D/d 3, r/d 0.3: 1.42).
- Used only inside the photoelastic data's r/d 0.03–0.3. The first-range fit (h/r ≤ 2) doesn't join the second at h/r = 2 for wide shoulders, which lie outside the data.
- The fit's second range stops at h/r = 20. A taller step is taken as h = 20 r (D = d + 40 r), so h/r and 2h/D stay a pair the fit covers. Clipping h/r alone (as first done) kept 2h/D from the real step, and the factor then rose as the neck got wider: the flat dog-bone's neck 12 → 15 mm read Kt 2.42 → 2.59 and thickening it hardly helped (T-751). Now both read 2.81.
- A printed "sharp" corner has r = 0.2 mm (half a line). Steps up to 0.6 mm are surface texture, left out.
- A gentler bend takes Kt^((1−λ)/(1−λ₉₀)), with λ from Williams (1952): 0.5445 at 90°, 0.6736 at 45°.

**Reading the nominal.** Close to a corner the stress isn't beam-like yet: on a 4 mm L the wall's surface one cube from the corner reads 0.7 × the beam stress. So the nominal is read on the wall's surface one and two wall thicknesses out and carried back to the corner in a straight line. The corner cubes take the higher of their own reading and Kt × that nominal. Only each wall's own cubes are raised (a thick base next to a thin wall carries less).

**Result**, same shoulder, safety against 50 MPa / (Kt × beam):

| corner | Pilkey | quick check |
|---|---|---|
| sharp | 0.92 | 1.02 (+11 %) |
| r 0.5 | 1.22 | 1.35 (+11 %) |
| r 1 | 1.49 | 1.68 (+13 %) |
| r 2 | 1.56 (r/d 0.3) | 1.86 |
| r 3 | 1.56 (r/d 0.3) | 1.95 |

The fillet itself also thickens the root, which the grid sees. The sharp L-bracket in `core/tests/test_corner_stress.py` reads 3.2 against 3.9 rounded with r 1 mm; without the factor the two read the same.

**Short necks (T-782).** A 4 mm neck between two 12 mm ends, sharp corners, 0.6 mm cubes; the app's safety over the textbook's (Pilkey's Kt × F/A or 6M/(t·d²)), so below 1 is cautious and above 1 too optimistic:

| neck length / thickness | pulled, before | pulled, now | bent, before | bent, now |
|---|---|---|---|---|
| 1 | 0.95 | 0.97 | 1.24 | 1.31 |
| 1.5 | 0.60 | 0.91 | 0.89 | 1.22 |
| 2 | 0.65 | 0.89 | 1.04 | 1.00 |
| 2.5 | 0.76 | 0.93 | 1.21 | 1.02 |
| 3 | 0.93 | 0.94 | 1.41 | 1.03 |
| 6 | 0.97 | 0.97 | 1.13 | 1.14 |

Two errors partly hid each other. The point two thicknesses out could lie inside the next thick part, where the stress is low, which the straight line back to the corner turned into a high one. And on some grids both points were read a cube below the surface, which is low in bending. Now the points stay on the wall (closer together on a short neck, a single one in the middle of a very short one: nearer than half a thickness to a corner they held its own peak, and a thickened stem read weaker than before), on its outermost cubes, each the mean over three cubes of wall: on a wall turned 15–60° against the grid one cube in a notch reads up to 1.4 ×. Turned necks: 0.76–0.97 pulled, 0.97–1.10 bent. The sample hook (PLA, solid by hand, 7.5 kg on the arm): 1.68 by hand, 1.51 now, over 2 before. The mushroom's stem (3 walls, 10 kg sideways): about 1.1 by hand, 1.05 now, 1.46 before; its zoom box said 1.02 both times. Known limit: a neck up to 1.5 times as long as it is thick reads 1.2–1.3 when bent (one reading can't tell how the bending grows towards the corner).

**Corners beside a loaded face (T-782).** The cubes on every loaded face and two rings around them were left out of the result, so the corner at a loaded shelf's root never counted. That makes sense at clamps and spot loads, not for a load spread over a face. Inside corners there count now. Shelf bracket (corpus), PLA, solid, 10 kg on the shelf: 0.86 by hand at the shelf's root, 1.05 now; before 0.90, by luck: the corner on the held plate read the other corner's peak. Only reading the stress in the right place gave 2.24. The sample L-bracket (3 walls, 15 % infill, 10 kg on the shelf, 1.7 mm cubes): about 1.0 now, 12.5 before (0.9 by hand for a solid one).

**Zoom boxes** (T-719) solve in their own smaller cubes, without the factor. Inside a box the box's reading replaces the coarse one, so the detailed level resolves the corner as far as half-line cubes can.

**Limits.**
- A shoulder in bending stands in for every inside corner: tension Kt is similar, a pocket corner differs.
- Elastic Kt only. PETG and nylon yield and spread the peak (T-726); repeated loads need a fatigue Kf (T-725).
- Not checked against printed parts: Zabihollah et al. (2024, T-342 note) measured apparent static factors of 1.85–2.2 on PLA fillets, the same size as these.
- Design changes tried on the grid (`augment_cases`, the optimiser's quick look at a round or rib) drop the factor where the new plastic touches the corner. Their result reads up to Kt too strong (about 1.4 for a 3 mm round on a 4 mm wall). The check of the changed part itself (`strength_variant`, a new load) finds its corners again.

## Round 4 (2026-12-09, T-679): wall depth, and where the quick level stands after T-718 … T-751

All [SIM] changes up to T-719 / T-751 in, OrcaSlicer 2.x, Bambu Lab P1S, 0.4 mm, 15 % infill, 4 top / 3 bottom,
`python tools/quick_vs_gcode.py` (Detailed on the quick level's cubes, no zoom) and `--detailed-grid line` (Detailed on
its own cubes of about a line width, no zoom). 54 cases each.

**Wall share.** On the same cubes the quick level counted more solid shell than the G-code lays down on every thin
part, by 5–11 points (PLA, 3 walls: hook 69 / 60 %, L-bracket 65 / 55 %, shelf bracket 63 / 55 %, tall pin 75 / 66 %,
clip 83 / 79 %; the 60 × 12 × 8 bar 46 / 46 %). Per cube, the difference sits in the cubes at the inner edge of the
walls (tall pin, cubes the quick level counts 50–99 % wall: quick 0.98, G-code 0.46): the quick walls reached too deep.
They were `walls × line width` deep, but neighbouring lines overlap: a line's sides are rounded, so slicers space them
`width − layer height × (1 − π/4)` apart (Slic3r's flow model, shared by PrusaSlicer, Bambu Studio and OrcaSlicer;
Prusa knowledge base, "Extrusion width"). With 0.45 mm lines and 0.2 mm layers that's 0.407 mm a line, 3 walls
1.22 mm instead of 1.35 mm (`strength.wall_depth`, test `test_walls_are_as_deep_as_the_slicer_lays_them`).

| | Detailed on the same cubes | Detailed on line-width cubes |
|---|---|---|
| before | min −30 %, median −2 %, max +45 %; 59 % within ±10 % | min −42 %, median −11 %, max +20 %; 39 % within ±10 % |
| after  | min −28 %, median +5 %, max +44 %; 52 % within ±10 % | min −40 %, median −9 %, max +23 %; 48 % within ±10 % |

(Gap = Detailed / Quick − 1; negative: the quick level is too strong.) Against the detailed level on its own cubes,
which is what the app shows since T-718, the change helps (tall pin −10 → −5 %, L-bracket at 4 walls −36 → −14 %,
hook at 2 walls −30 → −23 %). On the same cubes the median moves to +5 %, mostly the bar (+5 → +8 %) and the L-bracket
at 4 walls, where its thin section stops being solid all through (−4 → +30 %): a step the quick level now takes at a
different wall count than the G-code.

**What decides the rest** (line-width cubes, after):

- Hook −23 … −28 %, drawer handle −24 … −40 %, L-bracket on its shelf −14 … −27 %, bar −9 … −12 %: the cube size, not
  the shell (on the same cubes these parts agree within 0 … +12 %, except the L-bracket). This is T-750: the normal
  12 000-cube grid reads too safe where the shell is one or two cubes thick and at corners.
- Shelf bracket +15 … +23 % at 2 and 3 walls: the detailed level is the stronger one.
- On the same cubes the L-bracket at 2–3 walls is +43 % (the detailed level stronger), and the shelf bracket at 3
  walls −28 %, decided by its seam (T-722): the only 2 of 54 cases a seam decides.
- `quick_vs_gcode_range` stays [0.7, 1.2], not narrowed: its weak end covers the toolpath gap (same cubes, down to
  0.72) but not the grid's (line-width cubes, down to 0.60), which T-750 has to close in the quick level itself.

## Normal grid vs line-width cubes by wall count (2026-12-09, T-750)

After T-723 (corner factor) and T-751, the quick level alone, no G-code: the normal grid (12 000 cubes) against the
same check on cubes of about a line width (`detailed_voxels`), same walls, PLA, 15 % infill, 4 top / 3 bottom,
recommended orientation, `zoom=False` (zoomed: the boxes on the normal-grid run). Gap = normal / line-width − 1;
positive: the normal grid reads too safe. Normal cube size in brackets.

| Part | 2 walls | 3 walls | 4 walls | solid | 3 walls, zoomed |
|---|---:|---:|---:|---:|---:|
| Bar 60×12×8 (0.78 mm) | +25 % | +24 % | +22 % | +5 % | +28 % |
| Hook sample (0.87 mm) | +58 % | +64 % | +129 % | +35 % | +44 % |
| Drawer handle (1.09 mm) | +77 % | +70 % | +53 % | +40 % | +26 % |
| L-bracket on its shelf (1.05 mm) | +38 % | +31 % | +136 % | 0 % | +1 % |
| L-bracket, pull on hole | | +17 % | | | −38 % |
| Shelf bracket (1.00 mm) | | −22 % | | −26 % | −7 % |
| Pegboard hook (0.70 mm) | −3 % | 0 % | −2 % | −2 % | +3 % |
| Cable clip (0.43 mm) | | 0 % | | 0 % | 0 % |
| Tall pin (0.58 mm) | +3 % | +6 % | +11 % | +1 % | +5 % |

What it shows:

1. **Shells on coarse cubes.** Where the normal cubes are 0.78 mm or more, 3 walls read 20–30 points safer than the
   same part printed solid (bar +24 vs +5, hook +64 vs +35, drawer +70 vs +40, L-bracket +31 vs 0). Where they are
   0.70 mm or less (pegboard hook, tall pin, cable clip), shelled and solid agree within about 10 %. A 3-wall shell is
   1.22 mm: one or two coarse cubes.
2. **Sections that fill.** At 4 walls (1.63 mm from each side) the coarse grid fills the L-bracket's thin section
   completely; on line-width cubes an infill core stays (+136 %). The hook's line-width answer is lower at 4 walls
   (×4.40) than at 3 (×5.22), so even its fine answer isn't settled.
3. **Curved parts** read 35–40 % too safe even solid (hook, drawer handle): the stair-stepped surface on coarse cubes.
4. **The corner factor** (T-723) on coarse cubes makes the shelf bracket 22–26 % too weak.

The zoom boxes bring the 3-wall median to +2 % but not the spread (−38 … +44 %). No single factor fits: the shell
part depends on the walls and on whether a section fills. The direct fix is smaller normal cubes, about 0.7 mm
(L-bracket ~40 000 instead of 12 000), at roughly 2–3× the quick check's and the optimiser's browser time; that is
the owner's call (TASKS.md, T-750).

Script: the quick level on both grids per part (`api.strength(..., zoom=False)` with `strength_voxels` set to
`detailed_voxels(volume, line width)` for the fine run), no OrcaSlicer needed.
