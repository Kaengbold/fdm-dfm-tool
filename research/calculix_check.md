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

## Fine mesh of the real outline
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
