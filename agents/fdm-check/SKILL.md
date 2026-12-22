---
name: fdm-check
description: Check a part for FDM 3D printing with the fdm-dfm MCP server (or the fdmdfm command line) - best orientation, print problems, strength under a load, warping, slicer settings, design changes, a 3MF for the slicer and a report with pictures. Use when the user wants to 3D print an STL or 3MF part, asks whether it will print or hold, or wants print settings.
---

# Checking a part for 3D printing

The `fdm-dfm` MCP server runs the FDM Check engine on the user's computer. No AI runs inside it: you
do the talking, it does the geometry and the numbers. Without MCP, the `fdmdfm` command line does the
same (`fdmdfm --help`; JSON on stdout, errors as one line on stderr).

## The usual flow

1. **Ask what it's for** if the user hasn't said: printer, material, what holds it and what pushes
   on it, how warm it gets. Don't guess loads; a part with no load needs no strength check.
2. `list_presets` → ids for `printer`, `material`, `nozzle`. Pass the same three to every later call.
   The user's own printer or filament: `set_custom_presets`.
3. `load_part(path)`. Check `unit_hint` (a part exported in inches is 25.4× too small: `scale_part`)
   and `bodies` (several bodies: `select_body`). `kind: "organic"` (a scan, sculpt or figure) means the
   checks for holes, gaps, pins and lettering are off; `set_cad_checks(true)` if it is really a CAD part.
4. **Ask the goal and let the optimizer choose** (what the web app does): `optimize_print(goal, loads,
   depth, printer, nozzle, …)` with goal `strong` / `balanced` / `fast` / `light` / `quality` (safety targets
   ×5 / ×3 / ×2 / ×1.5; quality checks no strength). It returns 2–4 verified `options`, each with `up`,
   `material`, `nozzle`, `layer_height`, walls / infill, time, grams, `safety` vs `target` and the `settings` for
   the 3MF. Use `depth="fast"` for a quick answer; `estimate_optimize_runtime` says how long a depth takes. Hard
   limits from the user ("PETG only", "0.4 nozzle") go in `constraints`. For `quality`, pass
   `faces={"clean": "visible"}` so support stays off the faces people see (`guess_visible_faces` lists them), or
   `{"clean": [id]}` for the one face the user says must look good. If nothing reaches the target,
   `feasible` is false and `ways_out` says what would help; say so plainly, never "impossible".
   Without a goal (just "how should I lay it?"): `find_orientations` → the first `up`.
   Doesn't the user know the load, or do they just want a file? `quick_print(goal, carry)` guesses the hold from the
   shape; if it returns `ask`, ask where the part is held and call again. It is no strength check: never say it holds.
5. `check_print(up)` → findings (each with plain `title`, `detail`, `why` and `fixes` for the design,
   the slicer or the printer and material), print time, filament, recommended slicer settings.
   `mode`: "print" when the model can't be changed, "design" when slicer settings can't.
6. Loads (only if it carries something): `list_faces` → face ids for `loads`; give them to `optimize_print`
   (step 4) or check one setup with `check_strength(up, loads)`. Not happy? `strength_options` (what helps most)
   or `optimise_strength` (lightest settings that hold).
7. Design changes (only if the user can change the model): `suggest_design_changes` →
   `apply_design_changes` saves a new STL and loads it; check again. For a redesign,
   `suggest_lighter_shape(up, loads, path.stl, keep=0.4)` saves a blocky shape that keeps the plastic only
   where the load runs: a guide for the user to rebuild in CAD, not a part to print as it is.
8. `export_3mf(up, path, settings=option["settings"])` → a 3MF with the part turned and the settings set, for
   OrcaSlicer / Bambu Studio (`slicer: "orca"`) or PrusaSlicer (`slicer: "prusa"`). Pass the chosen option's
   `material` and `nozzle` too.
9. Show it: `write_report(path.html, up, loads)` for the user to open, `render_image` to see the part
   yourself (bed, overhangs, problem close-up, stress, warp, compare) and `make_chart` for one chart.
10. `save_project(path.json, up, loads, …)` so the user can open your work in the web app and see it
    in 3D. A project the user saved there opens with `open_project` (it returns `up`, `loads`, … to reuse).

## Failed print with a photo

When the user shows a photo of a failed print (or pastes the summary from the web app's "Fix your broken prints"):

1. **Gather what they have**: printer, material, nozzle (`list_presets`), which way it sat on the bed (`up`),
   and any files they can share — the STL / 3MF part and/or the sliced `.gcode` / `.gcode.3mf` (neither is
   required, but both sharpen the answer).
2. **Audit the sliced G-code** (if provided): `audit_gcode_file(gcode_path, printer, material, nozzle, z_mm=…)`
   catches layer-1 fan, wrong nozzle/bed temperatures, fast first layers, flow above the hotend's melt limit,
   long direct-drive retractions, crossing infill, zero support gap, short layer times and too few top layers.
3. **Load and inspect the part** (if provided): `load_part(path)`. If the user points to where it failed or
   names a height ("about 18 mm up"), call `inspect_failure_spot(up, point=… or z_mm=…)` to check the layer,
   overhang angle, sideways holes, sharp base corners, sudden area jumps and nearby findings.
4. **Diagnose with reference pictures**: call `diagnose_failed_print(symptom, up, printer, material, nozzle,
   answers=…, point=…, z_mm=…, gcode_path=…, render_views=True)`. With `symptom=None` it lists all 18 symptom
   keys and their 1–3 narrowing questions; with `render_views=True` it returns ranked causes plus PNG views of
   the part (`bed`, `overhangs`, `warp`) with the failure spot/height highlighted in red.
5. **Compare photo vs. renders and fix**: match what you see in the user's photo against the rendered views and
   ranked clues, lead with the single most likely cause in plain words, and offer the next concrete action —
   `export_3mf` with fixed slicer settings, `apply_design_changes` for geometry fixes, `calibration_part` for a
   targeted test print (`temp`, `warping`, `fit`, `overhang`, `support_gap`, `snap`, `sag`), or `save_project`.

## Units and what the numbers mean

- Lengths in **mm**, forces in **kg** (the weight it carries, 1 kg ≈ 10 N), temperatures in **°C**,
  `infill` 0–1, `walls` in lines, time in minutes, filament in grams.
- `up`: a direction in the part's own coordinates that will point up on the printer.
- **Safety factor**: how many times the load the part holds before it breaks. The goal sets the target
  (Strong ×5, Balanced ×3, Fast ×2, Light ×1.5; at least ×3 when the load stays on, `constant_load`). Below ×1 it
  breaks.
- Strength, warping and heat are **rough estimates** from a coarse simulation: good for comparing
  options, not for safety-critical parts. `fine=True` or a sliced G-code (`load_gcode`,
  `detailed_strength`) gets closer. `detailed_strength(heat=True)` includes cooling only when the material's
  heat model is tuned (sag and snap tests); otherwise its cold-joint note is a rough hint, not a result.
- Severity: "problem" (fix it before printing), "warn" (check it), "info" (a tip).

## Talking to the user

- Plain words for hobbyists: "the hole will sag at the top", not "unsupported horizontal bore".
- Lead with the answer (prints fine / needs support here / will break at the clip), then the fix.
- Give a fix the user can do: a slicer setting is easiest, then printer or material, then the design.
- Say "about" for times, weights and safety factors, and that the first print is the real test.
- Give file paths for everything you saved (3MF, report, pictures).
