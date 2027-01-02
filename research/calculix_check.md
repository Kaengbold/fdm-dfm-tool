# The strength check against CalculiX (T-784)

CalculiX 2.24 (dhondt.de, GPL) is an independent FEA solver. `tools/ccx_check.py` gives it the same part, loads
and material values as the app (PLA, solid), so differences come from our maths and not from material data.
It says nothing about real layer bonds or print flaws.

## The reference itself
- Cantilever against beam theory: stress 12.263 / 12.263 MPa, bending 6.547 / 6.591 mm.
- Plate with a hole against Peterson: 11.2 to 11.4 / 10.7 MPa, 5 to 6 % higher. Not explained further.
- Half or twice the mesh size changes the safety by at most about 3 % (sharp bracket, tensile bar, hole plate).

## Same cubes in both
Movement agrees to 0.00 % and element stress within 0.2 % on 8 shapes: cantilever (flat, standing), sharp bracket,
tensile bar standing (both lengths), hole plate, c-hook standing, 1 x neck bent. The solver is right.

## Fine mesh of the real outline, before the fixes
Safety factor, quick level at default settings. Above 1 = the app is too optimistic.

| Shape | App | CalculiX | App / CalculiX |
|---|---|---|---|
| Bracket, sharp corner | 1.14 | 0.68 | 1.67 |
| Neck 1 x thickness, bent | 1.05 | 0.78 | 1.35 |
| Neck 1 x thickness, pulled | 2.05 | 1.55 | 1.32 |
| Neck 3 x thickness, pulled | 1.98 | 1.55 | 1.28 |
| Plate with hole | 5.54 | 4.60 | 1.20 |
| Bracket, 3 mm rounding | 2.17 | 1.84 | 1.18 |
| Cantilever flat | 2.33 | 2.16 | 1.08 |
| Neck 3 x thickness, bent | 0.53 | 0.49 | 1.07 |
| Cantilever standing | 1.24 | 1.17 | 1.06 |
| C-hook flat | 1.58 | 1.70 | 0.93 |
| Tensile bar flat | 2.47 | 2.72 | 0.91 |
| C-hook standing | 0.76 | 0.93 | 0.82 |
| Tensile bar standing | 1.17 | 1.54 | 0.76 |
| Tensile bar standing, 30 mm longer | 1.14 | 1.53 | 0.74 |

Drawn-sharp corners have the 0.2 mm rounding the app assumes; results there depend on that value.

## Causes
1. **Corner factor (T-785).** It is the textbook factor for a bar with a step on both sides, in bending. 4 mm wall
   on 12 mm, Kt app / CalculiX: r 0.2 bent 2.42 / 2.58 (fits), pulled 2.42 / 3.24, bent with the step on one side
   2.42 / 3.14; r 1 bent 1.49 / 1.47, pulled 1.49 / 1.82, one side 1.49 / 1.70. The "textbook" comparison for pulled necks
   in T-782 used the same bending factor, so it could not show this: those necks read about 30 % too strong.
2. **Stair steps (T-786).** App / CalculiX at five cube sizes, from coarse to fine: tensile bar standing 0.95, 0.85, 0.76, 0.91, 0.84;
   30 mm longer 0.96, 0.81, 0.74, 0.95, 0.78; flat 1.10, 1.00, 0.91, 1.01, 0.96. On the standing bar the cube centres alone give
   1.60 (reference 1.54), the surface reading takes it down to 1.17.
3. **Cubes too big for a hole (T-787).** Hole plate 1.20 at 0.95 mm cubes, 1.10 at 0.80 mm.

## After the fixes (T-785 to T-787)
App / CalculiX, quick level. Default cubes, then the range over three cube settings (8 500 to 17 000 cubes):

| Shape | Before | After | Range before | Range after |
|---|---|---|---|---|
| Bracket, sharp corner | 1.67 | 1.17 | | 1.08 to 1.17 |
| Bracket, 3 mm rounding | 1.18 | 0.95 | | 0.95 to 0.97 |
| Neck 1 x thickness, bent | 1.35 | 1.10 | | 0.93 to 1.10 |
| Neck 1 x thickness, pulled | 1.32 | 0.94 | | 0.80 to 0.94 |
| Neck 3 x thickness, pulled | 1.28 | 0.88 | | 0.88 to 0.95 |
| Neck 3 x thickness, bent | 1.07 | 1.01 | | 1.01 to 1.08 |
| Plate with hole | 1.20 | 1.00 | 1.08 to 1.28 | 1.00 to 1.05 |
| Cantilever flat | 1.08 | 1.08 | 1.03 to 1.10 | 1.03 to 1.10 |
| Cantilever standing | 1.06 | 1.06 | 1.01 to 1.08 | 1.01 to 1.08 |
| C-hook flat | 0.93 | 0.98 | | 0.97 to 0.99 |
| C-hook standing | 0.82 | 0.85 | | 0.85 |
| Tensile bar flat | 0.91 | 1.15 | 0.91 to 1.07 | 1.15 to 1.18 |
| Tensile bar standing | 0.76 | 1.09 | 0.76 to 0.96 | 1.09 to 1.13 |
| Tensile bar standing, 30 mm longer | 0.74 | 1.15 | 0.74 to 0.97 | 1.07 to 1.25 |

Ten more corner shapes (4 mm wall; step on both sides, on one side, free L, free T, plate held on its back; bent and
pulled; also turned 30 degrees) went from 0.74 to 1.58 to 0.75 to 1.12. Four more hole plates: 0.92 to 1.11 (before 1.04 to 1.45).

Shapes never used for tuning, after the last fix: wall hook 1.17, gusseted bracket 1.14, free L standing 1.10, slanted arm 1.06,
strap with a hole bent in its plane 1.00. The first run of these five gave 1.32, 1.39, 1.10, 0.73 and 1.00 and led to three more
fixes (no cap for thick walls, the angle rule, the thickness of slanted walls), so only the free L and the strap are strictly blind.

## The corner factor
Flat bars in CalculiX (d = 10 mm, r/d 0.03 to 0.5, D/d 1.5 to 3). Share of (Pilkey's Kt - 1):

| Wall | r/d 0.03 | 0.05 | 0.1 | 0.2 | used |
|---|---|---|---|---|---|
| bent, step on both sides (D/d 3) | 1.15 | 1.10 | 1.06 | 1.03 | 1.1 |
| bent, step on one side | 1.59 | 1.51 | 1.48 | 1.49 | 1.6 |
| bent, the other wall bends on (free L) | 2.27 | 2.15 | 2.07 | 2.01 | 2.1 |
| pulled, step on both sides | 1.75 | 1.70 | 1.71 | 1.78 | 1.75 |
| pulled, step on one side | 0.98 | 0.96 | 1.00 | 1.04 | 1.0 |

Between "one side" and "free L" the square of the two walls' stress ratio decides: base 1.5 / 2 / 3 x the wall, Kt 3.36 / 3.21 / 3.19.
Corners gentler than square keep sqrt(sin angle) of Kt - 1: at r/d 0.05, bent, both sides, 30 / 37.5 / 45 / 60 / 90 degrees
Kt 2.11 / 2.28 / 2.39 / 2.51 / 2.57.

A post on a base wider all round concentrates less when pulled: a round one (axisymmetric, D/d 3) has Kt 2.62 / 2.01 at r/d 0.05 / 0.1,
a long wall 3.43 / 2.63. On the same cubes a square post reads like a round one. Used: 1.15 pulled, 1.0 bent.

The sample hook (5 kg, solid PLA): CalculiX 2.32, app 2.49. A dog bone with a 12 / 15.2 mm neck: 1.03 / 1.20, app 1.09 / 1.21.

`shoulder_kt` also had a wrong sign in the last coefficient for steps up to twice the radius (-0.200 h/r instead of +0.200):
the two halves of the fit didn't meet at h/r = 2. At D/d 2, r/d 0.3 it gave 1.31; now 1.39, CalculiX 1.44.

Still open: bending reads 3 to 10 % too strong; a load spread over a short arm more (wall hook, gusset, 14 to 17 %).
