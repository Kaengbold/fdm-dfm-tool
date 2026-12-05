# Designed Supports (CAD-Modeled Supports) for FDM 3D Printing

Research for the FDM DFM web app's **Tools mode** (`core/fdmcore/handshapes.py`, `web/brep.js`).

> **Verification note:** Claims and dimensions below come from official slicer/tool documentation, published guides, and open-source code found via web search, plus sourced entries already in this repo (`research/sourced_A1_geometry_rules.yaml`, `research/sourced_A2_slant3d_design_rules.yaml`, `research/sourced_C_orcaslicer_settings.yaml`). Anything derived from video notes, community consensus, or indirect summaries rather than an opened primary specification is marked *(unverified)* and must be verified with test prints before hard-coding into `core/fdmcore/data/rules.yaml`.

---

## 1. What Are Designed Supports — and What Kinds Exist?

**Designed supports** (also called *custom CAD supports*, *modeled supports*, or *breakaway features*) are support structures modeled straight into the 3D part (STL, 3MF, or STEP) so the part prints reliably with the slicer's own auto-supports turned **off**. Instead of letting a slicer guess where to put dense grids or trees, the designer places simple, repeatable shapes that snap or poke away cleanly by hand.

Below are the main kinds used in FDM printing today, grouped by job:

1. **Breakaway support walls / fins / ribs (Z-gap or XY-gap)**
   - Thin vertical walls (1–2 printed lines thick) rising from the bed—or from a lower flat face—to stop one layer (~0.2 mm) short of an overhang or bridge, or sitting beside a sloped/tilted edge with a small XY gap (0.15–0.25 mm) and narrow breakaway teeth ("tines").
   - Wide flat walls are often slotted/perforated vertically into narrow strips ("fingers") or tapered at the top to a single-line contact edge so they peel away one strip at a time instead of acting like a solid glued block.
2. **Thin sacrificial supports under overhangs, slots, and holes**
   - Single-wall or 2-line sacrificial strips/plugs built directly inside a horizontal slot, under a floating rib, or inside a wide rectangular opening, stopping 1 layer short of the roof so the slicer bridges cleanly across them.
3. **Support pillars / cones / columns**
   - Individual posts under small isolated overhangs (a hook tip, a protruding lug, a downward boss). Wider at the bed (so they don't tip over) and narrowed at the top to a small contact tip with a 1-layer Z gap.
4. **Tree-like / branching designed supports**
   - Angled arms (≤ 45° from vertical) branching out from one sturdy trunk on the bed to reach several overhang points while dodging lower parts of the model. Popularized by Autodesk Meshmixer for organic/miniature parts; in CAD they are mostly used only for high-volume print-farm parts where slicer tree supports are too inconsistent.
5. **Sacrificial bridging layers & sequential bridge stacks** *(already in Tools mode as Counterbore bridge, T-671)*
   - A 1-layer (0.20 mm) closed membrane across a downward-facing counterbore or floating hole, or a two-stage perpendicular bridge stack (two 1-layer stepped rectangles) that turns an unprintable floating circle into straight bridges. The membrane punches out with a hex key or drill bit; the bridge stack needs zero cleanup.
6. **Support "fences", anti-wobble buttress walls, sway braces, and combs**
   - Tall, thin parts (slender walls, tall pins, lithophanes, parts tilted at 45° on a narrow edge) flex or tip over under lateral nozzle drag. A wide-base triangular fin, an external vertical fence, or a "comb" linking multiple thin blades braces the part against sideways wobble while touching it only through narrow breakaway tines or thin shear tabs.
7. **Mouse ears / brim tabs & CAD "spring rafts" (lily-pad anchors)** *(corner mouse ears already in Tools mode, T-670)*
   - Thin 1–2 layer (0.2–0.4 mm) discs anchored to the bed at sharp corners to stop warping without a full-perimeter brim.
   - Slant 3D's **lily-pad / spring raft** extends this to tiny footprints and rounded bases: an outer pad or anchor frame sits 1–1.5 mm away from the part and connects through 2–3 narrow single-layer breakaway bridges (0.8–1.2 mm wide) that twist off in seconds without deburring a curved edge.
8. **Chamfer / 45° substitutes & permanent gussets** *(already in Tools mode as 45° overhang fill T-666 and Gussets T-669)*
   - Not removable supports, but the #1 rule of FDM design: replace a 90° overhang, undercut, or bottom fillet with a self-supporting 45° slope, arch, or triangular gusset so no support is needed at all.
9. **Snap-off tabs / shear tabs / sprue bridges**
   - Tiny narrow tabs (1–2 layers thick × 0.8–1.5 mm wide) that: (a) hold a loose/floating piece of a print-in-place mechanism still while it prints so the nozzle doesn't kick it loose, or (b) link small parts together into a flat break-apart kit card or shared bed anchor.
10. **Supports for sideways bores, captive nut slots, and threaded inserts** *(teardrop & flat-top roofs already in Tools mode, T-668)*
    - Horizontal holes ≤ 8 mm usually use a 45° teardrop or flat-top roof. When a horizontal bore (> 8 mm) or side pocket *must* stay truly round (for a bearing, O-ring, optical tube, or large heat-set insert boss) or has a wide flat roof, designers model a **removable internal blade/plug** with a 1-layer Z gap at the crown, XY clearance from the side walls, and a small protruding tab to pull it out with pliers.
11. **Print-in-place (PiP) clearances & self-supporting joints**
    - Air gaps and 45° conical bearing/hinge interfaces built directly into multi-part assemblies so moving joints print together without welding shut—sometimes combined with tiny snap-off tack tabs that break free on the first twist.
12. **Other specialized patterns in use**
    - **Separate-body multi-material interface pads:** A 1-layer (0.2 mm) CAD body placed at the contact face of a support and assigned to an incompatible filament (PETG interface on a PLA part, or vice versa) in a multi-extruder/AMS slicer, enabling a **0 mm Z gap** for a smooth underside with effortless peel-off.
    - **45°-tilt cradle fins:** Printing an entire bracket or box tilted at 45° on a chamfered edge for isotropic strength, cradled by one or two triangular breakaway fins anchored to the bed (heavily promoted by Slant 3D).
    - **Sacrificial cooling towers / dummy pillars:** A tall thin dummy column placed beside a small spire to force longer layer times when slicer cooling settings cannot be guaranteed *(our app already addresses this via heat/cooling optimization in Optimize mode)*.

---

## 2. Detailed Reference by Support Type (0.4 mm Nozzle, 0.20 mm Layer Height)

### 2.1 Dimensions, Usage, Removal, Finish & Failure Modes

*Scaling note:* For other nozzle sizes, scale wall/tine widths proportionally (`nozzle / 0.4`, e.g. 1.5× for a 0.6 mm nozzle) as implemented in `support-fins`, and always size **Z gaps in whole multiples of the layer height** because slicers quantize vertical gaps to discrete layers.

| Type | When it's the right choice | Typical dimensions (0.4 mm nozzle, 0.2 mm layers) | Removal & finish | Main failure modes |
|---|---|---|---|---|
| **Breakaway support walls / fins** (under overhangs) | Flat or gently sloped overhangs/ledges that must stay open underneath (so a 45° fill won't fit); long bridges (> material limit) | **Wall thickness:** 0.8–1.0 mm (2 solid lines; `support-fins` default 1.0 mm). **Top contact tip:** tapered to 0.45–0.60 mm (1 line). **Z gap:** 0.20 mm (1 layer PLA/ABS) to 0.25–0.30 mm (PETG). **XY gap to vertical walls:** 0.40–0.80 mm. **Wall spacing:** 6–10 mm (`support-fins` auto: ~9 mm). **Base foot:** flared pad 2–4 mm wide × 0.4 mm tall | **Easy by hand** (twist/peel strip by strip with fingers or pliers). Underside shows neat bridge lines—cleaner and more uniform than grid supports, still slightly rougher than a bed face | Wall tips over if tall without a base pad; Z gap too tight (≤ 0.15 mm) welds solid; Z gap too wide (> 0.35 mm) causes sagging spaghetti; parallel walls spaced too closely (< 1 mm gap) fuse into an unremovable block; Classic slicer wall generator may drop tips < 0.45 mm |
| **Thin sacrificial support strips / plugs** (inside slots/bridges) | Narrow horizontal slots, U-channels, or long flat roofs where an internal blade can slide or snap out after printing | **Blade thickness:** 0.8–1.0 mm (2 lines). **Z gap to ceiling:** 0.20 mm (1 layer). **XY gap to side walls:** 0.40–0.60 mm (≥ 1 line width). **Pull tab:** 3–5 mm sticking out past the slot mouth *(unverified)* | **Easy with pliers** if a pull tab sticks out; clean flat bridged roof above | Trapped forever if the pocket is deeper than pliers can reach or if XY gap < 0.3 mm lets it fuse to side walls |
| **Support pillars / cones** | Isolated small overhangs (hook tip, floating boss, small cantilever < 15 mm wide) | **Bed foot:** Ø5–8 mm × 0.4 mm pad. **Shaft:** Ø2.5–4.0 mm (or hollow/solid 3-wall post). **Tip contact:** Ø0.8–1.2 mm *(unverified)*. **Z gap:** 0.20 mm (1 layer); if resting on the part instead of the bed, add a 0.20 mm bottom Z gap too | **Snaps off by hand** or with flush cutters; leaves one tiny spot rather than scarring a whole face | Tall slender pillar (height > 8–10× diameter) wobbles or gets knocked over by nozzle travel; tip too small fails to catch the perimeter loop |
| **Tree-like / branching CAD supports** | Complex overhangs where a straight post would hit the part below; farm-printed parts that cannot rely on slicer tree supports | **Trunk:** Ø4–8 mm on bed. **Branch angle:** ≤ 45° from vertical. **Branch diameter:** Ø2–3 mm tapering to Ø0.8–1.2 mm tip. **Z gap:** 0.20 mm *(unverified)* | **Moderate** (snap or clip each branch tip); minimal point marks | Very hard to model by hand in CAD; branches > 45° droop; thin branches snap mid-print; almost always beaten by OrcaSlicer/PrusaSlicer organic tree supports for one-off parts |
| **Sacrificial bridging layer / bridge stack** *(built: T-671)* | Upright counterbores or stepped holes facing down (a circular hole starting in mid-air) | **Membrane:** 1 layer (0.20 mm) thick, overlapping hole wall by 0.2 mm. **2-stage stack:** two perpendicular 1-layer (0.20 mm) slots reducing the circle to a square around the small bore | **Membrane:** poke/drill out in 2 seconds. **Bridge stack:** zero cleanup, ready straight off the bed; crisp hole start | Membrane made ≥ 2 layers thick (≥ 0.4 mm) becomes tough to punch out cleanly in PETG/ABS; wrong layer height in slicer can turn 0.20 mm into 2 layers (at 0.10 mm) or skip it (at 0.28 mm) |
| **Anti-wobble support fins / fences / combs** (Slant 3D style) | Tall thin walls/pins (`tipping_risk`, `tall_thin_feature`), or parts printed tilted at 45° on a thin edge (`small_bed_contact`) | **Fin body:** 1.6–2.4 mm thick (4–6 perimeters) with wide triangular foot on bed + 0.40 mm anchor pad. **XY air gap (fin body to part):** 0.15–0.25 mm. **Breakaway tines:** 0.40–0.50 mm wide (1 extrusion line so Arachne makes a hairpin loop that kisses the part) × 1–2 layers tall, spaced every 3–6 mm (`support-fins`: 6 mm vertical; Slant 3D: 2–5 mm) *(Slant 3D numbers from video notes, unverified on opened text page)* | **Very clean snap-off by hand** (peels off like a zipper along the tines); minimal tiny witness dots on the side wall | Vertical continuous tine (instead of short horizontal teeth) welds along the entire height and rips chunks out of the wall; Classic wall generator without `detect_thin_wall` drops 0.40 mm tines; fin too thin (< 1.2 mm) wobbles with the part |
| **Mouse ears & CAD spring rafts / lily-pads** *(corner ears built: T-670)* | Sharp corners lifting from the bed (ears), or small/round footprints that tip or peel (lily-pad / spring raft) | **Corner mouse ear:** Ø8–15 mm, 0.20–0.40 mm thick (1–2 layers), 1.5–3.0 mm overlap. **Lily-pad / spring raft:** Ø12–16 mm × 0.40 mm pad offset 1.0–1.5 mm away, joined by a 0.20 mm (1 layer) × 0.8–1.2 mm breakaway tab *(Slant 3D video notes, unverified)* | **Mouse ear:** snaps/trims off corners quickly. **Lily-pad tab:** twists off by hand in < 2 s with almost zero edge burr | Tab thicker than 2 layers requires a knife; too narrow (< 0.6 mm) fails to resist ABS/ASA peel force and snaps mid-print |
| **Chamfer / 45° substitutes & gussets** *(built: T-666, T-669)* | Whenever the underside clearance or sharp corner isn't functionally required | **Overhang slope:** ≤ 45° from vertical (gives ≥ 50% layer overlap). **Bottom bed edge:** 0.4–1.0 mm × 45° chamfer (never a fillet). **Gusset thickness:** 60–80% of wall thickness (min 2 lines = 0.85 mm) | **Zero removal** (permanent part of the model); cleanest possible finish | Changes functional clearance underneath a ledge; thick gussets (> 80% of wall) can leave shrink sink marks on cosmetic outer walls |
| **Snap-off tabs / shear tabs** | Anchoring small parts together, holding print-in-place moving pieces steady during printing, or bridging tiny fragile overhangs | **Tab thickness:** 0.20–0.40 mm (1–2 layers). **Tab width:** 0.8–1.5 mm *(unverified)*. **Neck/notch:** V-notch or 0.4–0.5 mm waist right at the part boundary | **Twist/snap by hand** or one snip with flush cutters; tiny nib at the break point | Too thick (> 0.6 mm) in tough PETG/nylon won't snap without flexing/whitening the part; too thin breaks loose mid-print if the nozzle bumps it |
| **Sideways bore / nut-slot sacrificial plugs** | Horizontal round holes > 8 mm that *must* stay circular (bearings, seals, threaded inserts) or wide side pockets where teardrop won't work | **Plug body:** vertical blade (0.8–1.2 mm thick) or crescent resting on the bore floor, **XY clearance** 0.4–0.5 mm from side walls, **Z gap** 0.20–0.25 mm under the crown arch, **pull tab** 3–5 mm out the mouth *(unverified)* | **Pull straight out with pliers**; crown stays circular instead of drooping 0.5+ mm | Welding to bore floor if printed on top of curved floor without a bottom Z gap (0.20 mm) or narrow foot; unreachable in blind holes deeper than ~4× diameter |
| **Print-in-place clearances** | Hinges, gears, planetary bearings, captive sliders printed assembled | **XY radial clearance (0.4 mm nozzle):** 0.20 mm tight/tuned, **0.30 mm safe standard**, 0.40 mm loose/ABS. **Z vertical clearance:** ≥ 0.40 mm (2 layers) for flat stacked faces, or use 45° conical/chamfered races | **Breaks free by hand** with a gentle twist; smooth working joint | Over-extrusion or elephant foot fuses layer 1 (always add a 0.4 mm bottom chamfer on PiP joints); flat Z gap of only 0.2 mm bridges and welds shut |
| **Multi-material interface pad** (separate CAD body) | Dual-extruder or AMS/MMU printers needing mirror-smooth flat overhangs | **Interface body height:** 0.20–0.40 mm (1–2 layers) assigned to PETG on PLA (or PLA on PETG, or PVA/HIPS). **Z gap:** **0.00 mm** | **Peels off effortlessly** by hand; nearly flat, smooth bottom surface | Cross-contamination during filament purge weakens the actual part's layer adhesion if purge volume is too low |

---

### 2.2 Material Notes (PLA, PETG, ABS/ASA, TPU)

A single hard-coded Z gap does **not** work across all filaments because melt viscosity, stickiness, cooling rate, and ductility differ dramatically:

| Material | Suggested Z gap (0.2 mm layers) | Suggested XY gap (fin/wall) | Removal feel & behavior | Practical guidance for designed supports |
|---|---|---|---|---|
| **PLA / PLA+** | **0.20 mm** (1 layer; up to 0.24–0.28 mm if printed hot) | **0.15–0.20 mm** (tine fin) / **0.40 mm** (separate wall) | **Best for designed supports.** Stiff, cools fast, bridges well, snaps cleanly with a crisp fracture | Default baseline for all breakaway designs. Tines, 1-layer membranes, and 0.20 mm Z-gap walls all pop off reliably by hand |
| **PETG** | **0.24–0.30 mm** *(1–1.5 layers; at 0.20 mm layers, test 0.20 mm with tiny contact tips or 0.30–0.40 mm on wider strips — unverified exact threshold)* | **0.20–0.25 mm** (tine fin) / **0.50–0.60 mm** (separate wall) | **Sticky and tough.** Bonds aggressively to itself when hot and bends/stretches before snapping | Minimize contact area (use thin 0.45 mm tines or knife-edge tips, never wide flat tops). Avoid thick snap-off tabs (> 0.4 mm); flush cutters beat hand-twisting. If multi-material is available, use a **PLA interface pad at 0 mm Z gap** |
| **ABS / ASA** | **0.20–0.25 mm** (1 layer) | **0.20–0.25 mm** (tine fin) / **0.45–0.50 mm** (separate wall) | **Snaps crisply** once cool, but shrinks and curls upward while printing | Don't oversize the Z gap (> 0.30 mm) or warm-chamber overhangs will curl/sag into the gap. Anchor tall fins with wider bed pads (or mouse ears on the fin foot!) so the fin itself doesn't warp off the plate. Pairs cleanly with HIPS dissolvable interfaces |
| **TPU (flexible)** | **0.30–0.40 mm** (if unavoidable) | **0.50–0.80 mm** | **Worst for breakaway supports.** Stretches like rubber instead of snapping and welds strongly to itself | **Warn the user and avoid breakaway supports if possible.** Prefer 45° slopes/chamfers (`ledge_fill`), part reorientation, or water-soluble PVA. If a designed support must be used, design it to be **cut away cleanly with flush cutters or a sharp blade**, not snapped off |

---

## 3. Why Designed Supports Beat Slicer Supports — and When They Don't

### Where designed supports win
1. **Repeatable across any slicer and printer:** The support is baked into the STL/STEP geometry. You slice with supports **OFF**—so sharing a file on Printables/MakerWorld or running it across a 50-printer farm produces identical results on Cura, PrusaSlicer, Bambu Studio, and OrcaSlicer.
2. **Faster, cleaner removal by hand:** Slicers optimize for geometric coverage, not grip or snap leverage. A CAD fin with a wide thumb-tab and 0.45 mm tines peels off in one piece in 2 seconds instead of 5 minutes of picking tiny fused grid fragments out of corners.
3. **Dramatically less plastic and faster print time:** Slicer grid/normal supports fill large volumes beneath an overhang; thin CAD fins or strategic pillars often add only ~5% extra plastic (`printfins.com` benchmark) and need no support-interface retractions or dense floor/roof layers.
4. **Better, predictable surface finish:** You decide the exact thin line or tiny dot where support touches the part, keeping cosmetic or mating faces completely untouched.
5. **Solves problems slicers ignore:** Auto-supports almost never brace tall, thin vertical walls against nozzle wobble (`tipping_risk`, `tall_thin_feature`) or stabilize 45°-tilted parts on a knife-edge. Anti-wobble CAD fins and lily-pad tabs solve these directly.
6. **Zero risk of support invading tight clearances:** On print-in-place hinges, threads, or internal channels, auto-supports often sneak into 0.3 mm gaps and ruin the part; CAD supports go strictly where you put them.

### When slicer supports are still the better choice
1. **Organic, sculpted, or miniature geometry:** Figurines, scans, and doubly curved overhangs have dozens of irregular overhang islands at varying heights. Modern **Organic / Tree supports** in OrcaSlicer, PrusaSlicer, and Bambu Studio automatically snake around complex curves in seconds—modeling those in CAD is impractical.
2. **Multi-material soluble or incompatible-filament interfaces (PVA, HIPS, PETG-on-PLA):** Slicers automatically generate dense 0 mm-gap interface layers with filament swaps and purge towers; replicating that in CAD requires multi-body exports and manual filament assignment per body.
3. **Layer-height independence:** A CAD support with a fixed 0.20 mm Z gap only equals 1 exact empty layer when printed at 0.20 mm (or 0.10 mm) layer height. If the user later slices at 0.28 mm or 0.16 mm—or enables variable layer height—the gap can round down to 0 layers (welding solid!) or up to 2 layers (sagging). Slicer supports recompute `top_z_distance` automatically for whatever layer height you pick.
4. **One-off prototypes with quick paint-on supports:** If you only print a part once and never share the file, painting two strokes in Bambu Studio / PrusaSlicer / OrcaSlicer takes 10 seconds and keeps the CAD model clean.
5. **Very large, wide flat overhangs:** Supporting a 100 × 100 mm flat ceiling with spaced CAD walls still asks the part to bridge between walls; a slicer's snug grid with a dense interface pattern gives flatter overall support across huge ceilings (especially with a release interface).

---

## 4. How Other Tools Do It

| Tool / Ecosystem | Approach to custom / designed supports | Strengths | Limitations |
|---|---|---|---|
| **Slant 3D** (methodology & print-farm DfAM) | Advocates *eliminating* slicer supports entirely via 45° orientation + triangular breakaway support fins (0.15–0.25 mm gap + 0.40–0.45 mm tines), lily-pad / spring rafts, 1-layer sacrificial bridges, and 45° chamfers | Battle-tested at mass-production farm scale; slicer-agnostic; minimal cleanup | Manual CAD modeling takes time per part; tines rely on Arachne or tuned thin-wall slicing |
| **Support Fins (`gittrahan/support-fins` / `printfins.com`)** | Open-source browser utility & slicer/CAD companion that automatically analyzes overhangs and bakes breakaway support fins (1.0 mm wall, 0.6 mm tip, 0.5 mm tines, ~9 mm wall spacing, 6 mm sway-brace tine spacing) straight into STL/3MF/STEP | Automates Slant 3D's fin idea; nozzle-scaled (`nozzle/0.4`); ~5% plastic overhead; exports geometry ready to slice with supports off | Separate tool outside the DFM check/fix workflow; baked Z-gap still depends on chosen layer height |
| **Autodesk Fusion** (Manufacture → Additive workspace & Design) | Additive workspace provides **Volume**, **Bar**, and **Tree** support generators with overhang angle, anchor strip/point, and thickening controls (primarily geared toward metal/SLA/industrial workflows); FDM users mostly model breakaway fins/plugs manually as separate bodies in the Design workspace | Full B-rep parametric control in Design; industrial support templates in Additive | Additive support workspace is complex/paid-extension-heavy and aimed more at metal/SLA than hobby FDM; manual CAD supports are repetitive |
| **Onshape** (Part Studios + FeatureScript) | Multi-part Part Studios make separate support bodies easy to manage via Configurations; community **FeatureScripts** (e.g., Evan Reese / *The OnSherpa* and forum libraries) automate *Bridge Layer / Counterbore*, *3D Printed Holes / Teardrops*, and mouse-ear tabs | Parametric, version-controlled, reusable across assemblies | Requires Onshape account & learning FeatureScript; no built-in general FDM breakaway-fin generator |
| **nTop (nTopology)** | Implicit modeling & field-driven DfAM blocks (*Bar Supports*, *Manufacturing Support Beams*, custom perforated/lattice supports) with Fusion integration | Unmatched mathematical control over fracture lines, thermal heat-sinking, and complex organic overhangs | Enterprise industrial tool (mostly metal LPBF aerospace/medical), overkill and inaccessible for hobby FDM |
| **PrusaSlicer / Bambu Studio / OrcaSlicer** | **Paint-on supports** (left-click enforcers, right-click blockers, smart fill, `For support enforcers only` / Manual mode); **Modifier meshes** to locally block/enforce supports; **Organic / Tree** and **Snug** styles; built-in **Brim Ears / Mouse Ears** (OrcaSlicer & Bambu Studio); built-in **Bridge Counterbore Hole** (`partially_bridged` / sacrificial in OrcaSlicer); multi-material interface selection | Fast, interactive, layer-height-aware, saved in `.3mf`; handles organic shapes effortlessly | Settings stay locked inside a slicer-specific `.3mf` (lost in STL/STEP); cannot easily add anti-wobble side fins or custom pull-tab bore plugs |
| **Autodesk Meshmixer** | *Analysis → Overhangs* generates branching tree supports with click-drag manual branch editing, exported merged into the STL | Pioneered branching tree supports and interactive manual branch placement | Discontinued/legacy UX; tuned originally for SLA resin (poor FDM contact geometry); superseded for FDM by native slicer organic/tree supports |
| **Cura plugins (`5axes` / `Custom Supports Reborn`)** | `5axes/CustomSupportCylinder` (and Cura 5 successor *Custom Supports Reborn* by Slashee the Cow) lets users stamp cylindrical, tube, cube, or line support posts directly onto overhangs; `5axes/TabAntiWarping` / `TabPlus` stamps corner mouse-ear discs | Super simple click-to-place mental model that hobbyists love | Cura-only; generates slicer support volumes rather than exact STEP B-rep geometry; no anti-wobble tine fins |
| **OpenSCAD & `BelfrySCAD/BOSL2`** | Scripted parametric modules (`mouse_ear`, breakaway tabs, `walls.scad` self-supporting structures, Assistive Forge breakaway signage tabs) | Reproducible code; great for parametric kits | Code-only workflow; not usable on imported STL/STEP parts from CAD |

---

## 5. Concrete Proposal for Our App's Tools Mode

### What Tools mode already covers (do not duplicate)
Our Tools mode (`core/fdmcore/handshapes.py`, T-661…T-678) already provides the key *permanent* support-elimination tools and two classic sacrificial helpers:
- **45° overhang fill** (`ledge_fill`, T-666) — eliminates ledge/undercut supports permanently
- **Teardrop / flat-top sideways hole** (`roof_edit`, T-668) — eliminates horizontal hole sag permanently
- **45° corner gussets** (`gusset_edit`, T-669) — stiffens and self-supports inside corners
- **Mouse ears at bed corners** (`ears_edit`, T-670) — stops sharp base corners from lifting
- **Counterbore bridge trick** (`bridge_edit`, T-671) — 2-step bridge or 1-layer sacrificial cover on downward counterbores

### Gaps remaining for "Designed Supports"
Users still have **no geometry tool** when:
1. An overhang or long bridge *must stay open underneath* (so 45° fill would block a mating part),
2. A tall thin wall or 45°-tilted part risks tipping/wobbling (`tipping_risk`, `tall_thin_feature`, `small_bed_contact`),
3. A small isolated hook tip or boss hangs in mid-air,
4. A part with a **rounded or tiny base** needs bed anchoring (`ears_edit` explicitly refuses parts with no sharp corners!), or
5. A large horizontal round hole (> 8 mm, e.g. for a bearing) or wide side slot cannot be turned into a teardrop.

### 5 Proposed Designed-Support Tools (Ranked by Value vs Effort)

All 5 tools follow the existing `handshapes.py` pattern: operate in `PrintFrame(mesh, up)`, return `features._edit(...)` with closed triangle `pieces` (for `manifold-3d` preview/STL) **and** exact `intent` shapes (`prism` and `ring` — **no new B-rep primitives needed** in `web/brep.js`!).

---

#### Rank 1 — **Breakaway support fin (anti-wobble brace)** · *Value: Very High · Effort: Small–Medium*
*Solves a problem slicers genuinely cannot fix well (tall thin walls swaying or tilted parts tipping), and stays a single connected solid.*

- **What the user clicks:** A tall, thin vertical wall, slender post, or tilted/angled side face (in print orientation).
- **Parameters (defaults & ranges, 0.4 mm nozzle):**
  - *Fin thickness:* default `1.6 mm` (4 lines; range `1.0–3.0 mm`, auto-scaled by `nozzle / 0.4`)
  - *Base width (reach on bed):* default `max(12 mm, 0.35 × height)` (range `6–40 mm`)
  - *Gap from part (XY):* default `0.20 mm` for PLA/ABS, `0.25 mm` for PETG (range `0.15–0.40 mm`)
  - *Breakaway teeth (tines):* thickness `max(0.45 mm, 1.1 × nozzle)` (single line), spacing `5 mm` vertically (range `3–10 mm`), height `2 layers` (`0.40 mm`), or toggle *Top tab only* (one tab near the top of a rigid tilted part)
  - *Both sides:* checkbox (off by default; adds mirrored fins on both faces of a thin wall)
- **Geometry to generate (exact STEP):**
  - One extruded **prism** in the fin's vertical plane: a right-triangle/trapezoid buttress sitting on `z = 0` (with a 0.4 mm tall flared base pad for bed grip) stopped `xy_gap` away from the clicked wall, **plus** rectangular tine prisms bridging across `xy_gap` (overlapping 0.2 mm into both the fin and the part so `manifold-3d` and `BRepAlgoAPI_Fuse` form **one clean connected solid**).
  - *Important:* Refuse if the clicked face points flat up/down (`|n·up| > 0.85`) or if the fin footprint collides with another wall of the part (clip reach to the first ray hit, just like `gusset_edit`).
- **How the app checks & suggests it:**
  - Trigger suggestion in Tools mode directly from existing `tipping_risk`, `tall_thin_feature`, and `small_bed_contact` findings (frame the finding's `bbox` and offer *"Add a breakaway brace fin"*).
  - Warn when material is **TPU** (*"Flexible filament stretches instead of snapping—plan to snip the tabs off with flush cutters"*).
  - Warn when slicer wall generator isn't Arachne or tip width < 1 line width.
- **Plain-language UI copy:**
  - Card title: **Breakaway side brace**
  - Description: *"Adds a thin triangular fin next to a tall or narrow wall, held on by tiny snap-off teeth so the nozzle can't push the part over while printing. Snaps off by hand afterwards."*
- **What to test:**
  - Analytic volume of fin + N tines; verify at mid-tine Z the fin connects via `tine_width` strip and between tines there is a clean `xy_gap` air gap in horizontal `section()` slices; verify clipping against a nearby obstacle wall; verify STEP exactness (`BRepCheck_Analyzer` valid, all flat faces) via Node test; Pyodide GEOS check; e2e on a tall thin bracket or tilted sample.

---

#### Rank 2 — **Breakaway support walls under an overhang** · *Value: Very High · Effort: Medium*
*Replaces messy slicer grid supports under flat ledges and long bridges when 45° fill cannot be used.*

- **What the user clicks:** A downward-facing overhang face, flat ledge, or bridge roof (same `_ceiling_at()` helper `ledge_fill` already uses!).
- **Parameters (defaults & ranges, 0.4 mm nozzle):**
  - *Gap under the overhang (Z):* default `1 layer` (`0.20 mm` PLA/ABS), `0.25–0.30 mm` for PETG (range `0.15–0.45 mm`, shown alongside *"= 1 layer at your 0.20 mm setting"*)
  - *Wall spacing:* default `8 mm` (range `4–15 mm`, capped by half the material's `max_bridge_mm`)
  - *Wall thickness:* default `1.0 mm` (2 lines; range `0.8–2.0 mm`, scaled with nozzle)
  - *Clearance from side walls (XY):* default `0.5 mm` (range `0.3–1.5 mm`)
  - *Connect at the bottom:* checkbox (default **on** — joins all parallel walls on a 2-layer `0.40 mm` bed pad so they stay upright and peel off together as one comb)
- **Geometry to generate (exact STEP):**
  - Find the overhang polygon `ceiling` at height `zc` via `additions.ceilings()`. Inset it by `xy_gap` from any adjacent solid walls (`_below(zc - 0.05)`).
  - Slice the inset polygon into parallel wall strips spaced by `spacing` along the shorter bridge span (so the part bridges cleanly across the walls!).
  - For each strip, extrude a vertical **prism** from `z_bot` (the bed `z = 0`, or `z_floor + z_gap` if the strip lands on a lower part face!) up to `zc - z_gap`. Optionally taper the top 1 mm to a 0.5 mm contact edge (`_sloped_piece`-style flat-sided prism, still exact planar faces in STEP!).
  - If *Connect at the bottom* is on and walls reach the bed, union a `2 × layer_height` (`0.40 mm`) base strip prism at `z = 0` tying all walls together.
  - **STEP / B-rep note (critical!):** Because of the Z gap, the support comb is a **separate disconnected body** from the part. In `web/brep.js`, `BRepAlgoAPI_Fuse(part, support)` on two disjoint solids produces a valid `TopoDS_Compound` containing two solids—we must verify `applyEdits`, `isValid`, `tessellate`, and STEP export preserve both solids cleanly (and test re-importing into OrcaSlicer/PrusaSlicer/Bambu Studio as one assembly with supports off).
- **How the app checks & suggests it:**
  - Reuse `support_marks` and `long_bridge` findings to highlight overhanging ceilings and offer *"Add breakaway support walls"* right next to *"45° overhang fill"* (explaining: *"Use 45° fill if you don't need space underneath; use breakaway walls if the space must stay open"*).
  - Refuse if the overhang is inside a closed cavity (`_cavity_is_closed` / `trapped_support`)—you couldn't remove the walls!
  - Warn if `layer_height` changes later (the Z gap is baked for the current layer height) or if material is TPU.
- **Plain-language UI copy:**
  - Card title: **Breakaway support walls**
  - Description: *"Places thin parallel walls under a flat overhang with a tiny gap on top so you can slice with supports turned off and snap the walls out by hand."*
- **What to test:**
  - Verify `zc - top_z == z_gap` to within `1e-3 mm` on every wall; verify `xy_gap` clearance from the vertical wall next to the ledge; verify walls landing on a lower shelf also get a bottom `z_gap`; verify closed-cavity refusal; verify `BRepAlgoAPI_Fuse` disjoint compound round-trips cleanly through STEP write + re-read; Pyodide check + e2e on `l_bracket` / `feature_test`.

---

#### Rank 3 — **Breakaway bed anchor (lily-pad tab)** · *Value: High · Effort: Small*
*Directly plugs the gap in `ears_edit` (T-670) for rounded bases, tiny footprints, and tilted parts, using Slant 3D's cleanest twist-off pad.*

- **What the user clicks:** Any spot along a bottom edge touching the bed (curved or straight) — or toggle *"Around the base"* (auto-places 3–4 evenly spaced pads around a small/round footprint).
- **Parameters (defaults & ranges):**
  - *Pad size:* default `14 mm` diameter (range `8–25 mm`)
  - *Pad thickness:* default `2 layers` (`0.40 mm`; range `1–3 layers`)
  - *Gap from part:* default `1.2 mm` (range `0.8–2.5 mm`)
  - *Breakaway bridge tab:* `1 layer` (`0.20 mm`) thick × `1.2 mm` wide (range `0.8–2.5 mm` wide)
- **Geometry to generate (exact STEP):**
  - Project the clicked point onto the bed outline (`section(fr.mesh.triangles, 0.1)`), compute outward normal `n` at that edge point.
  - Place a cylinder (`ring` intent, `inner=0`, `outer=d/2`, `z=0..pad_h`) centred `gap + d/2` outward along `n` (checked not to collide with the part footprint).
  - Connect it to the part with one flat rectangular **prism** (`z=0..layer_height`, width `tab_w`, overlapping 0.3 mm into both part and pad).
  - Single connected solid, 100% exact `ring` + `prism` in STEP!
- **How the app checks & suggests it:**
  - Reuse `small_bed_contact`, `tipping_risk`, and `warping` findings—especially when `ears_edit` says *"its outline is round"*!
  - In `warp.py`, the added bed anchor is part of the mesh's first layer, so re-running warping automatically sees the extra bed adhesion!
- **Plain-language UI copy:**
  - Card title: **Snap-off bed anchor**
  - Description: *"Adds a flat hold-down pad beside a small or curved base, linked by a paper-thin tab you can twist off cleanly in two seconds—no knife trimming around curved edges."*
- **What to test:**
  - Works on a round cylinder (where `ears_edit` refuses) and a narrow tilted edge; verify pad never overlaps the part body; verify tab height equals `1 × layer_height` and joins cleanly; STEP exactness (`ring` + `prism`); Pyodide check + e2e.

---

#### Rank 4 — **Breakaway support pillar** · *Value: Medium–High · Effort: Small*
*The CAD equivalent of Cura's wildly popular `CylindricCustomSupport`—fast, obvious, zero new B-rep primitives.*

- **What the user clicks:** Any small overhanging point, downward boss, hook tip, or protruding corner (`n·up < -0.3`).
- **Parameters (defaults & ranges):**
  - *Pillar diameter:* default `3.5 mm` (range `2.0–8.0 mm`)
  - *Top gap (Z):* default `0.20 mm` (1 layer PLA/ABS; `0.25–0.30 mm` PETG; range `0.15–0.45 mm`)
  - *Tip size:* default `1.2 mm` contact cap (range `0.8–3.0 mm`)
  - *Base pad diameter:* default `max(6 mm, 2 × diameter)` × `0.40 mm` thick (when resting on the bed)
- **Geometry to generate (exact STEP, zero new `brep.js` primitives):**
  - Cast a downward ray (`handshapes.ray_hits`) from the clicked point to find where the pillar lands: either the bed (`z = 0`) or a lower face of the part (`z_hit`).
  - Build a stacked 3-section cylinder using existing `ring` intents (`inner = 0`):
    1. **Foot** (if on bed: `outer = pad_d/2`, `z = 0..0.40 mm`; if landing on the part: start at `z_hit + z_gap` with a narrow `tip_d/2` bottom breakaway cap so it snaps cleanly off the lower surface too!).
    2. **Shaft** (`outer = d/2`, stopping `1.0 mm` below `z_top`).
    3. **Contact cap** (`outer = tip_d/2`, up to `z_hit_top - z_gap`).
  - Refuse if height < `2 × layer_height` or if the shaft intersects the part sideways (auto-trim or warn to move the click slightly outward).
- **How the app checks & suggests it:**
  - Reuse small-area `support_marks` findings (< ~150 mm² overhang patches) where parallel walls would be overkill.
  - Warn if pillar aspect ratio `height / diameter > 10` (*"Tall thin pillar may wobble—widen it or use a side brace"*).
  - Refuse inside closed cavities (`trapped_support`).
- **Plain-language UI copy:**
  - Card title: **Support pillar**
  - Description: *"Places a single snap-off post straight under a hanging tip or small ledge so you don't need full slicer supports."*
- **What to test:**
  - Pillar landing on bed vs landing on a lower step (verify bottom `z_gap` on part-to-part pillar); verify exact top `z_gap`; verify aspect-ratio warning and side-collision check; verify 3 stacked `ring` intents fuse into one exact STEP solid (disjoint from main part); Pyodide check + e2e on `hook.step`.

---

#### Rank 5 — **Removable horizontal bore / slot plug** · *Value: Medium · Effort: Small–Medium*
*Completes horizontal-hole support when a teardrop/flat-top roof (`roof_edit`) isn't allowed (bearings, O-rings, big round cutouts > 8 mm, or wide side slots).*

- **What the user clicks:** A sideways cylindrical hole (≥ 6 mm diameter, via `picked_hole()`) or a side-opening horizontal slot/pocket ceiling.
- **Parameters (defaults & ranges):**
  - *Top gap (Z):* default `0.20 mm` (1 layer; range `0.15–0.40 mm`)
  - *Side clearance (XY):* default `0.50 mm` (range `0.30–1.0 mm`)
  - *Blade thickness:* default `1.0 mm` (2 lines; range `0.8–2.0 mm`)
  - *Pull tab length:* default `4.0 mm` sticking out the open end (range `0–10 mm`)
- **Geometry to generate (exact STEP):**
  - For a horizontal round hole of radius `R` along axis `a`: extrude a single vertical blade **prism** along the hole axis (plus `pull_tab` extending out the nearest open mouth, or both ends for a through-hole).
    - Bottom sits `z_gap` above the bottom of the bore (resting on a tiny 0.45 mm contact nib or 1-layer tack so it doesn't roll, or on the bed if the bore is low);
    - Top stops `z_gap` below the top crown arc (leaving a horizontal flat or stepped top wide enough to shorten the crown bridge to < 3 mm);
    - Width stays `>= xy_gap` clear of the curved side walls.
  - Pure extruded `prism` along the bore axis → 100% exact in STEP!
- **How the app checks & suggests it:**
  - Offer alongside *Teardrop / flat roof* on `sideways_hole_oval` findings when diameter ≥ 8 mm (*"Need this hole to stay truly round? Add a pull-out support plug instead"*).
  - Refuse on blind holes/pockets deeper than 4× opening width (`trapped_support`) or diameter < 6 mm (where teardrop/plain printing already works).
- **Plain-language UI copy:**
  - Card title: **Pull-out hole plug**
  - Description: *"Adds a slim support strip inside a wide sideways hole so the top stays round, with a tab sticking out to pull it free with pliers."*
- **What to test:**
  - Verify top crown gap == `z_gap` and side clearance ≥ `xy_gap`; verify pull tab protrudes outside the bore mouth; verify refusal on vertical holes, tiny holes (< 6 mm), and deep blind pockets; STEP exactness (`prism`); Pyodide check + e2e on a sample with a large horizontal hole.

---

### Summary Ranking Table (Value vs Effort)

| Rank | Proposed Tool | Existing Findings It Answers | STEP B-rep Geometry | Disjoint Body? | Effort |
|---:|---|---|---|---|---|
| **1** | **Breakaway side brace** (`stabilizer_fin_edit`) | `tipping_risk`, `tall_thin_feature`, `small_bed_contact` | `prism` (fin + breakaway tines) | No (1 connected solid via tines) | Small–Medium |
| **2** | **Breakaway support walls** (`support_wall_edit`) | `support_marks`, `long_bridge`, `bridge_sag` | `prism` (parallel walls + bed comb) | Yes (1-layer Z gap) | Medium |
| **3** | **Snap-off bed anchor** (`bed_anchor_edit`) | `small_bed_contact`, `warping` (round bases), `tipping_risk` | `ring` + `prism` (pad + 1-layer tab) | No (1 connected solid via tab) | Small |
| **4** | **Support pillar** (`support_pillar_edit`) | Small-area `support_marks` | Stacked `ring`s (foot + shaft + cap) | Yes (1-layer Z gap) | Small |
| **5** | **Pull-out hole plug** (`bore_plug_edit`) | `sideways_hole_oval` (≥ 8 mm), wide `bridge_sag` | `prism` (blade + pull tab) | Yes (1-layer Z gap) | Small–Medium |

---

### Crucial App-Integration Details (Engine Checks & STEP Write-Back)

1. **Prevent false-positive re-checks after adding a designed support:**
   - Designed supports *deliberately* introduce 0.15–0.25 mm gaps (`< gaps.fuse_below_mm` / `gaps.z_fuse_below_mm`) and 0.45–1.0 mm thin strips (`< single_wall_below_nozzle` or `rough_below_nozzle`).
   - Meanwhile, a 0.20 mm (1-layer) Z gap leaves one empty slice in `checks.py`'s pseudo-slicer, so `_support_findings()` would still flag the overhang as unsupported (`support_marks`) if it only inspects layer `i - 1`.
   - **Recommended fix:** Tag designed-support edits with metadata (e.g. `role: "designed_support"` and their bounding/footprint regions). During re-check in Tools mode / Optimize:
     - Suppress `gap_fuses`, `flat_gap_fuses`, `single_line_wall`, and `fine_detail_rough` inside designed-support edit volumes.
     - Treat an overhang layer as supported if a designed-support solid sits within `1–2 × layer_height` directly beneath it, flipping `support_marks` to resolved (and reminding the user in Export/Done: *"Leave slicer supports OFF for areas with designed supports"*).
2. **Disjoint solids in `web/brep.js` and `manifold-3d`:**
   - `manifold-3d` unions disjoint meshes cleanly into one multi-component mesh (valid STL/3MF).
   - In `web/brep.js`, `BRepAlgoAPI_Fuse` on disjoint solids returns a `TopoDS_Compound`. Add a dedicated Node check (`tools/check_brep_edits.mjs`) confirming that `applyEdits` → `isValid` → `ShapeUpgrade_UnifySameDomain` → `tessellate` → STEP write-back → re-import preserves both the main solid and any Z-gapped support solid without dropping either or breaking `faceIds` on the main part.
3. **Slicer export alignment (3MF & G-code):**
   - Whenever a part contains any `role: "designed_support"` edit, Remind/set `enable_support: "false"` (or place an automatic support blocker over the designed-support bbox if other overhangs still need slicer supports) and recommend `wall_generator: "arachne"` so 0.45 mm breakaway tines slice cleanly instead of disappearing.

---

## 6. Sources

### Slant 3D & Breakaway Support Fins
- **Support Fins (open-source tool & parameter docs, Matthew Trahan):** https://github.com/gittrahan/support-fins and https://printfins.com/ — fin wall thickness (1.0 mm / 2 lines), tip (0.6 mm), tines (0.5 mm), 6 mm vertical sway-brace tine spacing, ~9 mm auto wall spacing, `nozzle / 0.4` scaling, ~5% plastic overhead.
- **Rahix — *Design for 3D-Printing* (synthesizing Slant 3D DfAM rules):** https://blog.rahix.de/design-for-3d-printing/ — horizontal hole teardrops/flat roofs, sacrificial layers, sequential bridge stacks, bottom chamfers vs fillets, grip fins, clearances.
- **Slant 3D — *How to Design Better Support Fins for 3D Printing* (video):** https://www.youtube.com/watch?v=vnn4XeKQobs *(video notes in `research/sourced_A2_slant3d_design_rules.yaml`; exact tine numbers marked unverified on opened text page)*.
- **Slant 3D — *You Don't Use Fins Enough* (video):** https://www.youtube.com/watch?v=6gPPAiqSkBc *(video notes in repo)*.
- **Slant 3D — *Stop Using Slicer Supports | Design for 3D Printing* (video):** https://www.youtube.com/watch?v=_R2E8VwyNz0 *(video notes in repo)*.
- **Slant 3D — *6 Rafts You Have Never Seen!* (video, lily-pad / spring rafts):** https://www.youtube.com/watch?v=4LTkVb6rP84 *(video notes in repo)*.
- **Slant 3D — *Brims, Rafts & Supports — The RIGHT Way to Design 3D Printed Parts* (video):** https://www.youtube.com/watch?v=3AZWuVRUh2c *(video notes in repo)*.
- **Slant 3D — *How to Avoid Supports in 3D Printing* (video):** https://www.youtube.com/watch?v=cPKB6xX6hBA *(video notes in repo)*.

### Slicer Documentation & Multi-Material Interfaces
- **Prusa Knowledge Base — *Support material*:** https://help.prusa3d.com/article/support-material_1698 — overhang thresholds, Top contact Z distance (50–75% of layer height for single-material, 0 mm for soluble), XY separation, Snug/Grid/Organic styles.
- **Prusa Knowledge Base — *Paint-on supports*:** https://help.prusa3d.com/article/paint-on-supports — support enforcers/blockers and `For support enforcers only` mode.
- **Prusa Knowledge Base — *Modifiers*:** https://help.prusa3d.com/article/modifiers — modifier meshes for local setting and support overrides.
- **Prusa Knowledge Base — *Arachne perimeter generator*:** https://help.prusa3d.com/article/arachne-perimeter-generator_352769 — variable extrusion widths for thin walls and breakaway tines.
- **Prusa Knowledge Base — *Modeling with 3D printing in mind*:** https://help.prusa3d.com/article/modeling-with-3d-printing-in-mind_164135 — overhang angles, clearances, nozzle effects.
- **OrcaSlicer Wiki — *Support painting*:** https://github.com/OrcaSlicer/OrcaSlicer/wiki/prepare_support_painting
- **OrcaSlicer Wiki — *Support settings*:** https://github.com/OrcaSlicer/OrcaSlicer/wiki/support_settings_support
- **OrcaSlicer Wiki — *Support advanced settings*:** https://github.com/OrcaSlicer/OrcaSlicer/wiki/support_settings_advanced
- **OrcaSlicer Wiki — *Brim / Mouse ear*:** https://github.com/OrcaSlicer/OrcaSlicer/wiki/others_settings_brim
- **OrcaSlicer Wiki — *Bridging & Bridge counterbore hole*:** https://github.com/OrcaSlicer/OrcaSlicer/wiki/quality_settings_bridging
- **Bambu Lab Wiki — *Support Painting*:** https://wiki.bambulab.com/en/software/bambu-studio/support-painting
- **Bambu Lab Wiki — *Brim Ear (Mouse Ears)*:** https://wiki.bambulab.com/en/software/bambu-studio/brim-ear
- **Bambu Lab Wiki — *TPU Printing Guide*:** https://wiki.bambulab.com/en/knowledge-sharing/tpu-printing-guide

### CAD, DfAM & Print-in-Place Guides
- **Hubs — *How to design parts for FDM 3D printing*:** https://www.hubs.com/knowledge-base/how-design-parts-fdm-3d-printing/ — 45° overhang rule (50% layer overlap), bridges, clearances.
- **Maker's Muse — *Secret to 3D Printing Counterbored Holes without Support* (video):** https://www.youtube.com/watch?v=am1026s43bd — sequential 2-layer bridge stack vs 1-layer sacrificial membrane.
- **Maker's Muse — *Clearance and Tolerance 3D Printing Gauge* (video):** https://www.youtube.com/watch?v=TYuLVN3YHw8 — 0.2 mm tight vs 0.3 mm free print-in-place clearances on a 0.4 mm nozzle.
- **Teaching Tech — *Calibration: Bridging*:** https://teachingtechyt.github.io/calibration.html#bridging — empirical bridging limits and tuning.
- **CNC Kitchen — *How to Prevent Warping in 3D Printing* (video):** https://www.youtube.com/watch?v=HNAtHl6kB7Y — corner stress concentration and mouse ears.

### Other CAD / Mesh / Open-Source Support Tools
- **Autodesk Fusion Additive Manufacturing & Supports:** https://www.autodesk.com/products/fusion-360/overview (Manufacture → Additive workspace: Volume, Bar, Tree supports).
- **Autodesk Meshmixer (Overhangs / Tree supports):** https://meshmixer.com/ — legacy branching support generator with manual branch editing.
- **nTop (nTopology) DfAM & Support Structures:** https://www.ntop.com/ — implicit field-driven bar/beam/lattice support blocks.
- **Onshape FeatureScript ecosystem:** https://www.onshape.com/en/features/custom-features (community 3D-printing FeatureScripts such as Bridge Layer / Counterbore and 3D Printed Holes).
- **Cura Custom Support & Anti-Warping Plugins (`5axes`):** https://github.com/5axes/CustomSupportCylinder, https://github.com/5axes/TabAntiWarping, https://github.com/5axes/TabPlus (and Cura 5 Marketplace successors *Custom Supports Reborn* / *Tab Anti-Warping Reborn*).
- **OpenSCAD `BOSL2` Library:** https://github.com/BelfrySCAD/BOSL2 — parametric attachment framework and FDM-friendly wall structures (`walls.scad`).
