# The heat simulation against CalculiX (T-788)

`tools/ccx_heat.py` lets CalculiX 2.24 print the same G-code as the app's heat network: bead after bead at nozzle
temperature, on a mesh of 0.23 to 0.45 mm, with the constants of `data/thermal.yaml`. Differences come from our maths.
It says nothing about whether the fan, contact and nozzle constants are right; those are still estimates (T-477).

## The reference itself
- Square bar cooling in air against the textbook series: at most 0.3 C off over 20 s.
- Short pin with half the time step, two elements through a layer, or 16 instead of 6 pieces a layer: at most 0.6 C.
- No losses at all: both programs keep the same temperature (218.5 C).

## App minus CalculiX, mean and (rms), C
Quick level (2 mm cells). "Covered": the spot's temperature when the next layer lands. "4 s": its joint 4 s after it formed.

| Part | Covered, before | now | 4 s, before | now |
|---|---|---|---|---|
| PLA pin 3.6 mm | -5.0 (5.6) | -1.2 (1.9) | -3.7 (4.0) | +0.8 (1.0) |
| same, moved 1 mm over the cells | -5.5 (8.0) | -0.4 (5.3) | -3.5 (6.8) | +1.3 (5.4) |
| same, no fan | +1.1 (3.1) | -0.2 (1.0) | +1.5 (2.3) | +1.0 (1.1) |
| same, no wait between layers | +1.9 (6.4) | +3.4 (5.1) | -2.8 (3.3) | +2.1 (2.2) |
| PLA wall 1.8 mm | -6.7 (7.0) | -3.1 (3.5) | -3.9 (4.1) | +0.6 (1.1) |
| same, moved 1 mm | -7.0 (8.3) | -4.0 (4.5) | -4.2 (5.0) | 0.0 (1.4) |
| PLA block 12.6 mm | -5.8 (6.6) | -2.2 (5.5) | 0.0 (3.0) | +2.4 (3.7) |
| PLA pin on a plate | -4.9 (5.4) | -1.7 (4.1) | 0.0 (3.5) | +2.4 (3.6) |
| ABS pin, no fan | -1.1 (2.9) | -2.0 (2.4) | +1.3 (2.7) | +0.7 (0.8) |
| PETG wall, half fan | -6.5 (6.7) | -5.2 (5.6) | -0.8 (1.6) | +0.9 (1.3) |

Fine level (1 mm cells): covered -9.3 to -2.2 before, -4.9 to +3.0 now. Bond (0 to 1): -0.06 to 0 before, 0 to +0.03 now.
The five parts used while fixing: pin, pin without fan, fast pin, moved wall, block. The other five only checked the result.

## Causes
1. Heat left to the air from a cell's mean temperature; its surface is cooler (half a layer up, a third of the wall sideways).
2. The skin was measured along the middle of the outer line: 12 % short on a 3.6 mm pin.
3. A line's plastic went whole into the cell its middle falls in: cells 90 to 112 % full, heat flows by the emptier one.
4. New plastic always joined one step early, and the heat flows were those at the step's end: up to 2.7 C. Now mid-step,
   under 1 C at the same speed.
5. The nozzle warmed one cell, whatever its size, so the quick level got four times the fine level's heat.

On the T-471 test print the quick and fine level now give 78.7 and 78.8 C for the block (74.0 and 72.8 before).

## Left
- Walls read 3 to 5 C low when covered: a cell is covered all at once, real lines warm the next one's place first.
  With 0.45 mm cells it is 2 C.
- The block and the pin without a wait read 2 to 3 C warm 4 s after printing.
- `strength.usual_bond` went from 0.65 to 0.75: the same reference print in the corrected model, so strengths stay.
- People who tuned the heat model with the sag and snap tests should redo them: their limits belong to the old model.
