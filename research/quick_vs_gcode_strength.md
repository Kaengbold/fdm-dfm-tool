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

## Measurement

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

## Left to do (T-656 stays open)

1. Give the quick level an estimate of the "lines" mode (or a knock-down calibrated on a larger set) so a recipe the
   optimizer recommends doesn't fall below its target on the real G-code.
2. Until then, the quick result's range (`safety_range`) should include this gap; the page could say "the real print
   may be up to ~1/3 weaker; check with the detailed level (Simulation, sliced G-code)".
3. More parts (the corpus) and other materials, then a test that keeps the gap inside an agreed band.

Script: `tools/` doesn't ship it yet; it was a scratch script slicing with `mcp_server._slice(..., keep_gcode=True)`,
then `api.load_gcode` and `api.strength(..., detailed=True, heat=False)` against `api.strength(..., walls=w,
infill=0.15, top=4, bottom=3, heat=False)`.
