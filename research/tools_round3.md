# Tools Mode — Round 3 Research: Visualisation, Dimensioned Placement & New Tools

Research prepared for **FDM Check** (Tools mode, building on `T-661`–`T-678` on `task/T-680-tools-back`, `DESIGN.md`, and `research/tools_mode_research.md`).

> **Verification note:** Design-rule numbers and CAD workflows below come from the documentation and engineering guides listed in **Sources** (including verified links already in the repo's `research/` folder). Any rule of thumb, heuristic threshold, or estimate not backed by a directly verified technical source is explicitly tagged `(unverified)` and should not be copied into `core/fdmcore/data/rules.yaml` without verification.

---

## Context: What Tools Mode Does Today

Tools mode (`web/steps/workshop.js`, `handtools.js`, `handmore.js`, `core/fdmcore/handshapes.py`, `handedits.py`) already ships 15 tools across four groups:

- **Stronger:** Round / chamfer an edge, Strength gaps (0.6 mm pins / 0.2 mm Slant 3D slots), Gussets in a corner, Hollow out a solid (STEP only)
- **Prints without support:** 45° fill under a ledge, Teardrop / flat roof for a sideways hole, Mouse ears, Counterbore bridge (2-layer steps or 1-layer cover)
- **Fits and putting together:** Tolerances & fits, Screw hole / insert / bolt / nut pocket, Magnet pocket (open, closed with pause layer, side slot), Snap-fit clip & catch, Living hinge (PETG/nylon/TPU), Split the part (auto or placed 0°/45° plane with pins or dovetail)
- **Labels:** Engrave / emboss text

Two real usability walls show up as soon as a hobbyist tries the internal tools:

1. **You can't see inside the part.** In `web/viewport/stage.js`, `showGhosts()` draws pending edits with `transparent: true, opacity: 0.55, depthWrite: false` — with standard `depthTest: true` against an opaque grey `part.mesh`. Any cut buried inside the solid (closed magnet pocket, hidden strength pins/slots, blind screw holes, counterbore bridge layers, closed hollow cavities, side-slot bumps) is **completely hidden behind the outer walls**. `Stage.setXray(on)` already exists (setting `opacity: 0.35, depthWrite: false`), but it isn't surfaced or switched on in Tools mode, and plain transparency alone still hides how thick the remaining roof/wall is or how the slicer prints the trick.
2. **Placement is eyeball-only.** Every face-based tool takes a single raw click `hit.point` and passes it straight to `api.hand_*`. There is no way to place a screw hole "10 mm from the left edge and 8 mm from the top", centre a magnet on a lid, line up two holes, or drop a 4-hole mounting pattern.

---

## Section A — Visualising Internal & Hidden Features

### A.1 How CAD & Slicer Tools Solve This

| Tool | What it does for internal features | What works great for hobbyists | What is overkill for us |
|---|---|---|---|
| **Fusion 360** (*Section Analysis*, *Sketch Slice*) | Cuts the part along a clicked face/plane with a draggable arrow gizmo, Flip toggle, and a hatched/solid cap colour on cut material; *Sketch Slice* auto-slices at the active face while editing. | Instant read of wall thickness, blind hole depth, and roof layers. | Managing saved section objects in a browser tree; arbitrary multi-axis rotation handles. |
| **Onshape** (*Section View*) | Slices through any plane, flat face, or Mate Connector (`Alt+Shift+S`); cut cross-sections stay selectable and clearly show internal clearances and thread depths. | Picking a feature automatically knows the best cut plane — zero manual plane setup. | Multi-part assembly exclusion lists. |
| **Shapr3D** (*Section View*) | Cuts along a face/plane with solid coloured cut caps and *2D Section View* silhouette outlines so you still understand where the cut sits on the whole part. | Keeping outer silhouette edges visible prevents getting lost when zoomed into a cut. | Drawing-sheet hatch standards. |
| **Tinkercad** (*Hole ghost & Transparent toggle*) | Cuts are drawn as translucent striped red shapes; parts can toggle transparent so internal holes read immediately without leaving edit mode. | Zero learning curve — red translucent volume inside a glassy part needs no explanation. | No cross-section measurement or print-layer view. |
| **PrusaSlicer / OrcaSlicer** (*Preview layer slider, Pause `+` marker*) | Vertical Z layer slider cuts the print layer-by-layer, shows actual extruded walls vs. infill, and marks pause layers (e.g. "Pause at layer 23 to drop magnet in"). | Directly answers *"how does this actually print?"* — especially for pause pockets, counterbore bridges, and strength gaps making extra walls. | Full toolpath rendering for every edit preview (too slow to re-slice on every click). |

### A.2 Candidate Visualisation Techniques (with Three.js Effort)

#### 1. Auto X-Ray + Always-Visible Internal Ghosts (Two-Pass See-Through)
- **What it shows:** The moment you open an internal tool (or preview an internal edit), the part turns semi-transparent (`opacity ~0.28–0.35`, keeping crisp outer `EdgesGeometry` lines so the silhouette never turns muddy), while the feature ghost renders **boldly inside it** — solid-looking red for cuts, green for additions, plus a faint inner outline (`depthTest: false` wireframe/edge overlay at low opacity so even overlapping walls never hide a tiny 0.2 mm strength slit).
- **Effort in Three.js:** **Small (S).** `Stage.setXray(on)` already exists in `web/viewport/stage.js` (lines 317–326). Extending `showGhosts()` to add an optional `xray` mode + a subtle `EdgesGeometry` silhouette on cut ghosts (with `renderOrder = 3`, `depthTest: false`, `opacity: 0.35`) takes ~40 lines.
- **Gotchas:** With `depthWrite: false` on the transparent part, overlapping part walls can look slightly flat on complex meshes; keeping the part's crisp dark `edgeLines` visible (`opacity: 0.45`) largely fixes spatial depth perception.
- **Tools that benefit:** **All internal tools** — Screw/insert/nut holes, Magnet pockets (all 3 modes), Strength gaps (pins & slots), Counterbore bridge, Teardrop/flat roof, Hollow, Snap-fit catch, Split pins.

#### 2. Feature-Centred Section / Cut-Away View (with Solid Stencil Cap)
- **What it shows:** A clean architectural slice right through the centre of the clicked feature (perpendicular to the clicked face, facing the camera), with a **draggable offset slider** ("Slide cut") and a **Flip / Turn 90°** button. Cut solid plastic shows a clean solid cap (using `--surface-sunken` / a slightly darker muted grey with optional diagonal hatch texture) so the user immediately sees:
  - the 0.6 mm roof above a closed magnet pocket and the floor behind it,
  - how close a blind screw hole or insert gets to breaking through the back wall,
  - the 2-layer bridge step shelves inside a counterbore,
  - the uniform 2 mm wall thickness of a hollowed STEP solid,
  - the 2-layer living hinge web sitting on the bed.
- **Effort in Three.js:** **Medium (M).**
  - Enable `this.renderer.localClippingEnabled = true` in `Stage` constructor (`web/viewport/stage.js`).
  - Pass `clippingPlanes: [plane]` to `part.mesh.material`, `part.edges.material`, and optionally to ghost meshes (or leave ghosts unclipped / clipped with a brighter cap so the cut cavity stands out in red!).
  - **Solid cap via stencil buffer** (the standard Three.js `webgl_clipping_stencil` pattern): render back-faces of the clipped mesh incrementing stencil (`IncrementWrapStencilOp`) and front-faces decrementing (`DecrementWrapStencilOp`) with `colorWrite: false, depthWrite: false`, then draw a plane quad aligned to `plane` with `stencilFunc: THREE.NotEqualStencilFunc, stencilRef: 0`.
  - **Gotchas to handle:**
    1. *Z-fighting on moving planes:* offset the cap quad by ~0.02 mm along the plane normal or use `polygonOffset` (`polygonOffsetFactor: 1`).
    2. *Non-manifold / damaged STLs:* stencil parity relies on closed shells; if the part failed the watertight check (the store already knows `part.damaged`), fall back cleanly to an uncapped BackSide dark-interior tint (`side: THREE.DoubleSide` with darker backface shading) rather than showing broken stencil streaks.
    3. *Performance on 500k-triangle meshes:* stencil capping adds two extra depth/stencil passes over `part.geo`. On meshes over ~100k triangles, either throttle cap updates while dragging the slider or fall back to the single-pass BackSide interior tint while dragging and draw the crisp stencil cap on pointer-up.
    4. *Picking while clipped:* GPU ID picking (`picker.js`) must clip with the same plane (or disable clipping during new-click picking) so clicks don't hit invisible clipped-away triangles.
- **Tools that benefit:** Magnet pocket, Screw/insert/nut hole, Counterbore bridge, Hollow solid, Living hinge, Teardrop/flat roof, Strength gaps, Snap-fit catch, Split pins/dovetail.

#### 3. 3D Callout Labels with Real Dimensions & Print Facts
- **What it shows:** Compact, high-contrast pills anchored to key 3D points on the active ghost (reusing the exact projection pattern `loads.js` already uses for `"50 N"` labels and `picker.js` uses for the hover badge):
  - **Closed magnet pocket:** `"Roof: 0.6 mm (3 layers)"`, `"Pause at layer 23 (4.6 mm)"`, `"Pocket: Ø6.2 × 2.1 mm"`, `"Wall behind: 1.3 mm"`.
  - **Screw / insert hole:** `"Ø4.0 mm × 6.2 mm deep"`, `"Wall left: 2.1 mm"`.
  - **Strength gaps:** `"0.2 mm slit → adds 2–3 extra walls inside"`.
  - **Living hinge:** `"0.40 mm strip (2 layers on bed)"`.
  - **Counterbore bridge:** `"2 bridge layers (0.4 mm)"`.
- **Effort in Three.js:** **Small (S).** Pure HTML pills projected from 3D world points inside the stage overlay (`vec.project(camera)`), updated on `controls` `change` — no WebGL text textures, automatic crisp Atkinson Hyperlegible typography, dark/light tokens, and screen-reader accessible. Keep at most **2–3 callouts** visible at once so the viewport stays calm.
- **Tools that benefit:** Every internal tool and every dimension-sensitive tool (magnet, hole, bridge, gaps, hollow, hinge, clip, teardrop).

#### 4. Small Animated "How It Prints" Explainer Diagrams (2D SVG)
- **What it shows:** A clean, quiet 2D cross-section SVG (220 × 90 px, matching `web/steps/problemanim.js`!) shown inside each open tool's panel (and optionally as a tiny static icon on each tool card) that explains the *printing trick* in 3 seconds without reading a paragraph:
  - **Magnet pocket (closed):** Layers build up → nozzle pauses & parks at the red dashed pause line → magnet drops in → roof bridges across and seals it.
  - **Magnet pocket (side slot):** Part finishes printing → magnet pushes in from the side past the two small bumps and clicks into place.
  - **Strength gaps:** Top-down sliced layer view comparing *Before* (outer walls + sparse crosshatch infill) vs. *After* (the 0.2 mm slit forces the slicer to wrap solid extra perimeter walls right down the middle of the part).
  - **Counterbore bridge (2-layer steps):** Layer N bridges two straight chords narrowing the hole to a slot → Layer N+1 bridges perpendicularly to form a square → Layer N+2 prints the small round hole supported on all 4 sides.
  - **Teardrop / flat roof:** Round sideways hole drooping vs. 45° teardrop / 0.4 mm flat bridge roof printing clean.
  - **Living hinge:** 2 continuous horizontal lines laid flat on the bed, then the two halves built up separately above the gap.
  - **Snap-fit clip:** Layer lines running *along* the arm (strong) vs. *across* an upright clip (snaps).
- **Effort:** **Small–Medium (S–M).** Zero new dependencies — follows the exact CSS-animated inline SVG architecture already proven in `web/steps/problemanim.js`, automatically respects `data-theme="dark"` and `prefers-reduced-motion: reduce`. The engine doesn't even need to slice anything for the conceptual diagram.
- **Tools that benefit:** All 15+ tools, especially the non-obvious FDM tricks (strength gaps, closed magnet pause, counterbore bridge steps, living hinge, snap-fit orientation, teardrop).

#### 5. Live Sliced-Layer Preview at the Feature (True Z-Slice Band)
- **What it shows:** A mini horizontal cross-section (or 3D Z-clip slider right through the feature's Z range) rendered from the engine's own `core/fdmcore/slicer.py` `section()` output — showing the real part outline + the cut hole/slot + **simulated perimeter rings** (offsetting the 2D Shapely polygon inward by `wall_count × line_width`!).
  - **Why this is magic for Strength Gaps & Magnet Pockets:** You literally *see* the extra wall loops appear around the 0.2 mm strength slit on the user's actual part, and for a closed magnet pocket you can scrub 5 layers (`Layer 21 → 22 → 23 Pause → 24 Roof → 25 Sealed`) and watch the hole disappear under the roof!
- **Effort:** **Medium (M).** `core/fdmcore/slicer.py` already runs fast 2D Shapely sections in Pyodide; computing 3–4 inward `poly.buffer(-k * line_width)` rings around a single Z height (or 5 layers around the pocket) takes milliseconds in Python and renders cleanly onto a small 2D `<canvas>` in the panel or as 3D `THREE.LineLoop`s on the clipping plane.
  - *Pyodide GEOS caution:* per `AGENTS.md`, guard Shapely inward buffers carefully (only repair invalid polygons, never speculative snapping, test with `node tools/pyodide_check.mjs`).
- **Tools that benefit:** **Strength gaps** (killer feature — makes the "hidden walls" trick 100% obvious), **Magnet pocket** (pause layer scrub), **Counterbore bridge** (see the 2 perpendicular bridge steps layer-by-layer), **Screw hole** (see wall loops around the bore).

#### 6. Before / After Toggle (Applied Preview)
- **What it shows:** A quick hold-or-toggle button (`Compare: Before | After`) on the stage bar while a preview is active, or right after clicking Apply, switching between the unmodified mesh and the boolean-applied result (using `web/geometry.js` `manifold-3d` locally on a preview copy when fast, or toggling ghost vs. cut-away).
- **Effort:** **Small (S)** for toggling ghost / clipped view; **Medium (M)** if running live `manifold-3d` boolean previews on every parameter tweak (can stall ~0.5–2 s on complex STLs, so best kept opt-in or only after Apply).
- **Tools that benefit:** Text, 45° ledge fill, Edge round/chamfer, Hollow, Gussets.

#### 7. Small Explainer Pictures on Each Tool Card
- **What it shows:** Each card in the Tools list (`TOOL_CARDS` in `workshop.js`) gets a crisp 40 × 40 px monochrome-plus-accent SVG glyph showing the geometry change (e.g. a slotted wall with concentric walls for Strength gaps, a magnet dropping into a pocket with a pause icon, a 45° slope under a ledge, a teardrop hole).
- **Effort:** **Small (S).** Static SVG icons using `tokens.css` variables (`--text-2`, `--accent`, `--good`, `--bad`). Makes scanning 15+ tools much faster than reading 15 text titles.
- **Tools that benefit:** All tools (discoverability).

---

### A.3 Recommended Visualisation Set (Works for Every Internal Tool)

Instead of building bespoke 3D visualisers per tool, ship **four small, composable building blocks** that work together seamlessly and fit `DESIGN.md`:

1. **Smart View Mode Pill on the Stage** (sits cleanly beside the bottom-left camera bar whenever a tool preview is active):
   - **`Solid` | `X-ray` | `Section`**
   - **Auto-default by tool:** Surface tools (`ledge`, `ears`, `gussets`, `text`, `edge`, `clip`) open in `Solid`; internal tools (`hole`, `magnet`, `gaps`, `bridge`, `roof`, `hollow`, `hinge`, `catch`) **automatically switch to `X-ray` or `Section`** the moment a preview appears (and restore `Solid` when leaving the tool).
   - In **`X-ray`**, the part goes translucent (`opacity: 0.30`) with crisp edges, and internal ghosts render with a soft always-on-top edge outline so even a 0.2 mm slit pops immediately.
   - In **`Section`**, the clipping plane auto-snaps **through the clicked feature's centre** (perpendicular to the clicked face, facing the camera) with a solid stencil cap and a tiny inline **Slide cut** slider + **Turn 90°** button.
2. **2–3 Floating 3D Callout Pills** attached to the active ghost (`Roof 0.6 mm · Pause layer 23`, `Ø4.0 × 6.2 mm`, `Wall left 2.1 mm`), automatically reading metadata the engine already returns (`pause_layer`, `pause_z_mm`, `strip_mm`, depth, remaining wall).
3. **One Reusable 2D SVG "How It Prints" Strip** at the top of each open tool panel (extending `web/steps/problemanim.js`), plus crisp 40 px SVG icons on the tool cards.
4. **Live 2D Layer-Ring Slice** specifically for the three "print-trick" tools (**Strength gaps**, **Closed magnet pocket**, **Counterbore bridge**): a compact 2D canvas in the panel with a tiny 5-layer scrubber showing actual perimeter walls wrapping around the gap, the pause layer before the magnet roof closes, or the two perpendicular bridge steps.

---

## Section B — Placing Features by Exact Dimensions

### B.1 How CAD Software Places Features Relative to Edges

| Tool | Placement interaction | Strengths | Friction points to avoid |
|---|---|---|---|
| **Fusion 360** (*Hole → At Point*) | Click a planar face → click 1st linear edge, type distance → click 2nd linear edge, type distance (or drag blue handle on screen). | Directly answers *"how far from the edges?"* without needing a separate sketch mode. | Requires remembering to click two extra edges *after* placing the point — beginners often miss the References box. |
| **Onshape** (*Implicit Mate Connectors*) | Hovering a face automatically shows snap dots at the face centre, edge midpoints, and vertices; holding `Shift` locks the face's snap dots so you can move to one without losing the face. | Zero-click snapping to centre and midpoints; super fast. | Mate connector icons and axes look intimidating to non-engineers. |
| **Tinkercad** (*Ruler `R` & Measure `I`*) | Shows green distance lines from a reference corner/edge directly on the 3D view; clicking any number turns it into a text input that moves the object live. | Easiest mental model for hobbyists — see a distance, click it, type the number you want. | Requires manually placing a Ruler origin first. |
| **Shapr3D** (*Guidelines & Notable Points*) | Dragging shows purple dashed alignment guides to midpoints, centres, and nearby features; dimension labels sit right next to the guides and are directly editable. | Effortless alignment to existing holes and midpoints while dragging. | Touch-first gesture overloading can feel hidden on a mouse. |

### B.2 Proposed Placement UX for FDM Check (Hobbyist-Friendly & Compact Width)

> **Layout note (`DESIGN.md` vs. phone width):** `DESIGN.md` specifies a desktop-only layout (`≥ 1280 × 720`) with a **384 px right panel**. Designing the placement controls to fit cleanly inside a single **340–360 px column** (2 compact inputs side-by-side + 1-line snap chips) naturally fits `DESIGN.md`'s 384 px panel with zero horizontal crowding *and* stays usable at phone width if ever needed.

#### Step 1: Click on a flat face (unchanged first step!)
The user clicks roughly where they want the hole, magnet, clip, text, or gap. The feature previews immediately — **no extra setup required** if they only wanted a quick placement.

#### Step 2: Live Edge-Distance Readout (Automatic, Zero Extra Clicks)
As soon as a flat face is clicked, the app automatically finds the **two nearest roughly perpendicular edges** of that face in the face's 2D plane (say, **Edge A** along the face's local `U` axis and **Edge B** along `V`):
- **On the 3D stage:**
  - Two clean dashed dimension lines extend from the feature's centre perpendicularly to Edge A and Edge B (using `--accent` blue, `depthTest: false` so they never clip into the face).
  - The two reference edges highlight softly so there is zero ambiguity about *which* edge `"12.0 mm"` is measured from.
  - Two compact clickable dimension pills sit at the midpoints of those lines (e.g. `12.0 mm` and `8.5 mm`) — clicking a pill focuses its input (or opens a tiny inline numeric popover right on the stage, like Tinkercad's Measure tool and our existing `popover3d.js`).
- **In the right panel (compact `Position` block, ~352 px wide):**
  ```
  Position on face
  ┌──────────────────┐  ┌──────────────────┐
  │ From edge A [mm] │  │ From edge B [mm] │
  │ 12.0       [⇄]   │  │ 8.5        [⇄]   │
  └──────────────────┘  └──────────────────┘
  [Centre]  [Snap: 1 mm ▾]  [Pick edge…]
  ```
  - Typing a number (e.g. `10`) and pressing Enter (or blurring) moves the feature **live** to exactly `10.0 mm` from that edge and refreshes the ghost.
  - The small **`⇄` flip button** inside each field switches measurement to the **opposite edge** of the face (e.g., if the face is 40 mm wide and you're at 12 mm from the left edge, flipping measures `28.0 mm` from the right edge — super handy when you know *"10 mm from the right side"*!).
  - **`Pick edge…`** (optional power move, Fusion-style): lets the user click any other straight edge or existing round hole on the same face to measure from it instead (for example, spacing a new hole exactly `20 mm` centre-to-centre from an existing screw hole).

#### Step 3: Drag on Face + Smart Snapping
The feature centre shows a small draggable handle dot on the clicked face:
- **Drag** moves the feature smoothly across the face plane (projecting pointer rays onto the face plane `(origin, normal)` so dragging never slips off onto another face).
- **Magnetic snapping (on by default, hold `Shift` for free move — matching `gizmo.js`!):**
  1. **Face centre** (bounding-box centre & area centroid) — shows crosshair snap lines to both axes.
  2. **Edge midpoints** (halfway along `U` or `V` of the face) — shows a single centreline across the face (`Midline`).
  3. **Existing holes / features on the same face** — snaps to share their `U` or `V` line (purple/blue dashed alignment guide, Shapr3D-style) or concentric with an existing hole.
  4. **Grid snap** (`Off` / `0.5 mm` / `1 mm` default / `5 mm`, measured relative to the active reference edges so dragging lands on clean `10.0`, `11.0`, `12.0 mm`!).
- **Quick one-tap **`Centre`** button:** instantly centres the feature on the clicked face (the single most common hobbyist intent — e.g. magnet in the middle of a lid, text centred on a front face, hole centred on a bracket tab).
- **Keyboard nudge** (when handle or stage is focused): arrow keys nudge by the grid step (`1 mm`, `Shift` = `0.1 mm`).

#### Step 4: Pattern Option (Optional Disclosure — Keeps Single Placement Simple)
Collapsed by default behind a `Disclosure` (`Pattern: Single ▸`), expanding cleanly within 360 px:
- **Segmented control:** `Single` | `Row` | `Grid` | `Circle`
- **Row:**
  - `Count` (`2–20`), `Direction` (`Along A` / `Along B` / `Custom angle`), and a toggle **`Spacing`** (e.g. `15 mm` apart) vs. **`Fit evenly`** (spreads `N` copies evenly between the start margin and the opposite edge with equal margins — huge time-saver for mounting holes!).
- **Grid:**
  - `Columns × Rows` (`N × M`), `Spacing A` / `Spacing B` (or `Mirror to 4 corners` preset: uses the current `(edge A, edge B)` inset from all 4 corners of a rectangular face in one click!).
- **Circle (Bolt circle):**
  - `Count` (`3–16`), `Circle Ø` (`mm`, centred on the current point — e.g. 4 M3 holes on a Ø30 mm circle around the face centre), `Start angle` (`0°` default).
- **Live safety check per copy:** Every pattern copy previews as a ghost; if copy #3 would break out of the face or leave a wall too thin, that specific copy highlights amber/red and explains why (reusing the `refused` pattern `hand_gaps` already has!).

### B.3 How This Maps Cleanly to the Engine (`handshapes.py` / `handedits.py`)

This is the best part: **almost none of the geometry code in `handshapes.py` needs to change**, because every face-based tool already accepts `point` in part coordinates!

#### 1. New lightweight engine endpoint: `api.face_frame(point, up)`
When the user clicks a face in Tools mode, call `api.face_frame(point, up)` once per clicked face (fast, < 10 ms in Pyodide):
- Reuses `clicked_face(mesh, point, ...)` and `_on_face`-style coplanar triangle extraction (already in `handedits.py` lines 250–262 and `regions.py`) to build the exact 2D Shapely polygon of the clicked flat face.
- **Canonical 2D face frame `(origin, u, v, normal)`:**
  - `normal`: outward unit normal of the flat face.
  - `u`, `v`: orthonormal tangent axes in the face plane. Choose `u` along the **longest straight exterior edge** of the face (or print-frame X/Y projected onto the face if circular/curved), and `v = normal × u`. This makes `U` and `V` line up intuitively with rectangular brackets, enclosures, and plates instead of arbitrary cross-product axes!
- **Reference edges extracted from the face's exterior ring:**
  - Simplify tiny collinear mesh segments (`simplify(0.01)`), then return the face's straight exterior edges as 2D segments `[{id, a: [u0, v0], b: [u1, v1], normal2d: [nu, nv], length}]`, plus the bounding box `[u_min, u_max, v_min, v_max]`.
  - Automatically pick **Edge A** (nearest edge mostly parallel to `v`, so distance is along `u`) and **Edge B** (nearest edge mostly parallel to `u`, so distance is along `v`), plus their opposite edges (`oppA`, `oppB`) for the `⇄` flip button.
  - If the clicked face is a **circle / disc** (e.g. top of a cylinder or knob), fall back gracefully to `From centre (X, Y)` + `Radius from rim` instead of fake polygonal edges!
- **Snap targets returned in `(u, v)`:**
  - `bbox_center`: `[(u_min + u_max) / 2, (v_min + v_max) / 2]`
  - `centroid`: `[poly.centroid.x, poly.centroid.y]`
  - `midpoints`: midpoints of major straight edges (gives both `u` and `v` midlines)
  - `hole_centers`: centres of interior rings (`poly.interiors`, i.e. existing holes on that face!) so you can align concentric or in-line with existing holes!
- **Boundary polygon** (`ring2d`): returned as a small list of `[u, v]` points so JS can do instant client-side inside-face clamping and live edge-distance computation at **60 fps while dragging** without round-tripping to Pyodide on every mousemove!

#### 2. Mapping `(distA, distB)` back to `point` for `handshapes.py`
In JS (and verified in Python):
- Given edge A with inward unit normal `nA` and point `a0` on edge A, and edge B with inward unit normal `nB` and point `b0` on edge B:
  - Solve the 2×2 linear system `(p2d - a0) · nA = distA`, `(p2d - b0) · nB = distB` (for orthogonal edges this is simply `u = u_edgeA + distA`, `v = v_edgeB + distB`).
  - Convert back to 3D part coordinates:
    ```
    point = origin + p2d.u * u + p2d.v * v
    ```
- Pass that exact `point` to the existing `hand_hole`, `hand_magnet`, `hand_text`, `hand_clip`, `hand_hinge`, `hand_gaps` calls!
- **For non-orthogonal / angled edges** (e.g. a trapezoidal face): the 2×2 solve still gives the exact unique point at perpendicular distance `distA` from Edge A and `distB` from Edge B (as long as `|det(nA, nB)| > 0.15`; otherwise fall back to bounding-box axes `U / V`).

#### 3. Mapping Patterns to the Engine
- **Option 1 (simplest, zero duplicate geometry code):** Add an optional `points: list[point]` parameter to `hand_hole`, `hand_magnet`, `hand_text` (or a thin wrapper `api.hand_pattern(tool, points, params)` in `api/design.py`) that calls the single-point `handshapes.*_edit` for each point, merges all `pieces`, `piece_ops`, and `intent.shapes` into **one combined design edit**, and collects any failed spots in `refused: [{index, point, reason}]` (just like `hand_gaps` already does!).
- **STEP write-back benefit:** Merging `intent.shapes` into one edit means a 4-hole bolt pattern exports as 4 exact analytical cylinders in STEP (`web/brep.js`) and applies/undoes as **one single Undo step**.
- **Bonus for `hand_gaps` (slots/rows):** The exact same face-frame snapping lets a user place a strength-gap slot perfectly centred down a rib or 3 mm in from an edge, instead of clicking two freehand points!

#### 4. Which Existing Tools Should Get Dimensioned Placement?
- **Full `(Edge A, Edge B)` + drag + snap + pattern:** Screw hole / insert / nut (`hole`), Magnet pocket (`magnet`), Strength gaps (`gaps` — single pin or 2-point row/slot).
- **Full `(Edge A, Edge B)` + drag + snap (single, no pattern needed):** Text (`text` — "Centre on face" is huge here!), Snap-fit clip & catch (`clip` — position along the wall + `Centre`), Living hinge (`hinge` — exact fold-line distance from an edge + `Centre`).
- **Not needed (feature-locked):** Teardrop (`roof`), Counterbore bridge (`bridge`), Edge round/chamfer (`edge`), 45° ledge fill (`ledge`), Hollow (`hollow`), Mouse ears (`ears`). *(Split already has its own distance input + slider from T-675!)*

---

## Section C — New Tools-Mode Tool Ideas

The tools below go **beyond** what is already built in `T-661`–`T-678` and **beyond** the 12 tools already scoped in `research/tools_mode_research.md` (with three explicitly marked as high-impact *extensions* to existing tools where users feel a clear gap).

### C.1 Fasteners, Inserts & Hardware

#### 1. Side-Entry Captive Nut Slot *(extends Screw hole / Nut pocket)*
- **What it does:** Cuts a horizontal slot entering from the nearest side wall into a bolt hole so a standard M2–M6 hex nut slides in from the side after printing — no pause layer, no heat-set iron, and stronger pull-out resistance than self-tapping into plastic.
- **Why it helps printing:** Today `hand_hole(kind="nut")` cuts a hex pocket straight into the clicked face; if that face points down or is buried inside an assembly, the nut can fall out or its roof needs supports. A side-entry slot keeps solid plastic above and below the nut, traps it against spinning, and prints cleanly when given a 45° peaked/chamfered roof and a tiny 0.2 mm retention pinch at the mouth.
- **Click / parameters:** Click the flat face where the bolt enters (or click an existing bolt hole); `Size` (M2–M6), `Depth along bolt` (mm from face), `Exit side` (Auto nearest side, or pick side).
- **Geometry & design rules:** Slot width = nut across-flats + `0.2–0.3 mm` (e.g. M3: 5.5 → 5.7 mm), slot height = nut thickness + `0.2 mm` (e.g. M3: 2.4 → 2.6 mm), bolt clearance hole `+0.2 mm` (M3 → 3.2 mm), 45° chamfered/peaked roof on wide slots, optional `0.2 mm` pinch bumps near mouth (`0.2 mm` pinch is a community guideline, *(unverified)* against a formal datasheet; nut clearances verified in existing `thresholds.yaml` and captive-nut guides). Exact prism + cylinder in both `manifold-3d` and STEP.
- **Effort:** **S** (reuses `handshapes._slot_exit` from `magnet_edit` + `thresholds.yaml` fastener table!).
- **Value:** **High** — one of the most loved FDM joinery tricks (used all over Prusa printer parts).

#### 2. Standalone Mounting Boss / PCB Standoff *(extends Screw hole)*
- **What it does:** Adds a raised cylindrical mounting post/standoff on a clicked flat face (e.g., to lift a PCB, Raspberry Pi, or sensor board off an enclosure floor), complete with a sized screw/insert hole, optional 45° base fillet or 3–4 radial gusset ribs, and a tiny lead-in chamfer at the top for heat-set inserts.
- **Why it helps printing:** Today `hand_hole` only adds a boss *on the back* when a wall is too thin. Hobbyists converting boxes or designing electronics enclosures constantly need standoffs rising *up* from a flat floor. Auto-adding a base fillet (`≥ 1 mm`) or 45° ribs stops tall thin posts from snapping along layer lines, and sizing the wall thickness `≥ 1×` fastener diameter (Hubs) or `≥ 2 mm` for heat-set inserts prevents splitting.
- **Click / parameters:** Click flat face (pairs directly with Section B's **Grid pattern** for PCB mounting holes!); `Fastener` (M2 / M2.5 / M3 / M4, Screw pilot / Heat-set insert / Plain peg), `Height` (mm), `Base reinforcement` (`45° fillet` / `4 ribs` / `None`).
- **Geometry & design rules:** Outer cylinder (dia = bore + `2 × wall`, capped so boss height `≤ 3× OD` without ribs — warns & auto-suggests ribs above `3× OD`, matching existing `_boss_ribs` in `features.py`), inner bore with CNC Kitchen's `+0.2 mm` printed-hole compensation option (M3 Ruthex: 4.2 mm), 0.5 mm top lead-in chamfer *(unverified)* for easy insert pre-seating, 45° base chamfer/fillet. Exact cylinders/cones/prisms in STEP.
- **Effort:** **S**.
- **Value:** **High** — huge win for electronics enclosures and mechanical brackets, especially combined with Grid placement.

#### 3. Modeled Coarse 3D-Printed Threads (45° Flank Angle)
- **What it does:** Cuts an internal threaded hole or adds an external threaded stud/neck (e.g. M8–M30 bolts, camera tripod mounts, jar/cap lids, cable glands) using an FDM-friendly **45° flank profile** instead of metal 60° ISO V-threads.
- **Why it helps printing:** Standard 60° metric threads have 30°-from-horizontal flanks that droop and bind on FDM printers, and fine pitches (< 1.0 mm) fuse solid. Switching to 45° flanks (90° included angle), enforcing pitch `≥ 1.0 mm` (and `≥ 5 × layer_height`), and baking in `0.2–0.4 mm` diametral clearance produces threads that spin smoothly right off the bed — and the tool warns/refuses below M6, pointing the user to Screw pilot or Heat-set insert instead.
- **Click / parameters:** Click a flat face (or existing upright hole/peg); `Internal / External`, `Size` (M6, M8, M10, M12, Custom Ø + pitch 1.5–4.0 mm), `Length` (mm), `Clearance` (`Snug 0.2 mm` / `Easy spin 0.35 mm`).
- **Geometry & design rules:** Helical swept trapezoidal/45°-flank triangle mesh with lead-in/lead-out chamfers; must print upright (warns strongly if axis is tilted > 20° from Z). Clean in `manifold-3d`; **hard/heavy in STEP** (OpenCascade helical B-rep boolean is slow and fragile — best kept mesh-exact with a STEP fallback note, or smooth cylinder + note). Pitch `≥ 5 layers` and `0.2–0.4 mm` diametral clearance from FDM thread guides *(exact optimal clearance varies by printer; should use user's calibrated `fit_gap_mm` when available)*.
- **Effort:** **L** (helical mesh builder + lead-in fade + STEP caveat).
- **Value:** **Med** (very popular for caps, knobs, and large M8+ fasteners; less needed for M2–M5 where inserts/nuts win).

#### 4. Press-Fit Pin & Crush-Rib Hole Pair
- **What it does:** Places either a chamfered press-fit peg or a **crush-ribbed hole** (a slightly oversized circular hole lined with 3–4 narrow internal ribs that deform slightly when a steel rod, bearing, or printed pin is pressed in).
- **Why it helps printing:** Exact press-fits are notoriously fragile on FDM because ±0.15 mm printer variation turns a snug fit into either a cracked wall or a loose rattle. Crush ribs localize the interference to 3–4 thin ridges (Rahix: **bore oversized +0.4 mm, crush ribs undersized −0.2 mm**), giving a forgiving, repeatable press-fit without cracking the part.
- **Click / parameters:** Click flat face (or existing hole); `Type` (`Crush-rib hole` / `Chamfered pin`), `Mating Ø` (mm, e.g. 608 bearing Ø22 mm, 6 mm shaft, 5 mm dowel), `Depth / Length` (mm), `Rib count` (`3` or `4`).
- **Geometry & design rules:** Oversized bore (`D + 0.4 mm`) with 3–4 semicircular/triangular ribs projecting inward to `D - 0.2 mm` (Rahix); matching pin with `0.5 mm` 45° lead-in chamfer at tip and base fillet. Exact prism/cylinders in STEP.
- **Effort:** **S–M**.
- **Value:** **High** — solves one of the top real-world hobbyist frustrations (bearings, rods, magnets, dowels).

---

### C.2 Mounting, Enclosures & Everyday Functional Features

#### 5. Keyhole Wall-Mount Hanger Slot
- **What it does:** Cuts a recessed keyhole slot into the back of a part so it hangs cleanly and flush on a wall screw or nail head.
- **Why it helps printing:** Naive keyhole slots have a flat internal ceiling that collapses without impossible-to-remove internal supports, and users routinely forget rear head clearance or print the hanger upright where layer lines shear off under load. This tool generates a **support-free 45° teardrop-roofed keyhole** with proper screw-head clearance behind the front skin, and warns if the current build orientation puts pull-load across layer lines.
- **Click / parameters:** Click the flat back face; `Screw size` (`#6 / 3.5 mm`, `#8 / 4 mm`, `M4 pan`, `M5 pan`, or Custom), `Hang direction` (`Auto up` / `Rotate 90°`), `Front wall thickness` (`2.0 mm` default).
- **Geometry & design rules:** Entry hole Ø`10–12 mm` (screw head Ø + `1–2 mm`), narrow shank slot `4.5–5.0 mm` wide × `8–10 mm` travel, rear recessed pocket `3–4 mm` deep behind a `2 mm` front lip, with **45° chamfered/teardrop top transition** so zero supports are needed *(exact default screw dimensions are standard pan-head heuristics, marked `(unverified)` until checked against DIN/ANSI pan-head tables)*. Exact prisms in STEP.
- **Effort:** **S–M**.
- **Value:** **High** — wall mounts, router brackets, hooks, and signs are among the top things hobbyists print.

#### 6. Rubber Foot / Silicone Bumper Recess
- **What it does:** Cuts a shallow, flat-bottomed circular recess on a flat face (usually the bottom of an enclosure, stand, or coaster) to locate self-adhesive silicone/rubber bumper feet — or 4 corners at once via the Grid / 4-corner pattern.
- **Why it helps printing:** Stick-on rubber feet peel off sideways if stuck to a flat bottom, yet a naive pocket on `Z = 0` gets shrunk by first-layer elephant foot so the foot won't sit flat, or gets cut too deep so the plastic scrapes the desk. This tool adds `+0.3 mm` diameter clearance, sets depth to **~60–70% of the foot height** (so the rubber still stands proud ~1 mm), and adds a **0.5 mm 45° relief chamfer at the bottom rim** to swallow elephant foot.
- **Click / parameters:** Click bottom/flat face; `Foot preset` (`Ø8 × 2 mm`, `Ø10 × 3 mm`, `Ø12.7 × 3.5 mm` — standard 3M Bumpon sizes *(unverified)*, or Custom), `Recess depth` (auto `0.65 × height`, editable), `4 corners at once` toggle (when on a rectangular face).
- **Geometry & design rules:** Cylinder cut (`D + 0.3 mm`) + 45° chamfer cone at mouth (`0.5 mm`); warns if the ceiling bridges > `max_bridge_mm` when printed face-down (normal Ø8–13 mm bridges effortlessly!). Exact cylinder + frustum in STEP.
- **Effort:** **S**.
- **Value:** **High** — tiny effort, super practical for almost every desk object or enclosure.

#### 7. Zip-Tie (Cable-Tie) Pass-Through Slot & Anchor Bridge
- **What it does:** Cuts a paired pass-through tunnel (or U-shaped recessed channel under a flush surface bridge) so a standard nylon zip tie loops cleanly through a wall or flat plate to strap down cables, hoses, batteries, or tubes.
- **Why it helps printing:** Hobbyists often model zip-tie slots too thin (they fuse shut), too tight around corners (ties snag), or with long flat ceilings that sag. This tool enforces `tie_width + 0.5–0.8 mm` width, `≥ 1.8–2.0 mm` slot thickness, a **≥ 2.5–3.0 mm solid strap bridge**, and **45° chamfered roofs** when printed on a vertical wall so zero supports are needed.
- **Click / parameters:** Click a flat face; `Tie size` (`Small 2.5 mm`, `Standard 3.6 mm`, `Heavy 4.8 mm`), `Style` (`Through-wall pair` or `Flush surface loop`), `Orientation` (`0° / 90°`).
- **Geometry & design rules:** Two rectangular slots (or one recessed bridge tunnel with 45° entry ramps so the tie bends smoothly without a 90° kink); bridge thickness `≥ 2.5 mm` (`≥ 6` lines). Standard tie widths & clearances from general FDM guides *(exact 45° entry-ramp radius is an engineering estimate, `(unverified)`)*. Exact prisms in STEP.
- **Effort:** **S–M**.
- **Value:** **High** — beloved by robotics, drone, bike-mount, and electronics makers.

#### 8. Cable Routing Channel & Snap-In Wire Groove
- **What it does:** Cuts a neat recessed channel along a face (between two clicked points or along an edge) to route a wire/USB cable flush inside a stand, lamp, or enclosure, with optional small **retention lips / clip tabs** so the wire doesn't fall out.
- **Why it helps printing:** Keeps wires from getting pinched when parts sit flat on a desk. Automatically adds `+10–15%` clearance over the cable OD, uses a **teardrop/45° roof** if the channel runs horizontally along a side wall (preventing overhang droop), and restricts snap-in narrowing lips to flexible/tough materials (PETG/TPU, warning on brittle PLA).
- **Click / parameters:** Click start & end on a flat face (or click a side edge for an exit notch); `Cable Ø` (3 / 4 / 5 / 6 mm or Custom), `Profile` (`Open trough`, `Snap-in lip`, `Exit notch`), `Depth`.
- **Geometry & design rules:** Swept U-channel (or keyhole-section snap trough with opening `~0.85 × cable_OD` for PETG/TPU *(unverified)*); 45° sloped top if running horizontally on a vertical face. Exact prism in STEP.
- **Effort:** **M**.
- **Value:** **Med–High** (very useful for phone stands, desk organizers, lamps, electronics cases).

#### 9. Ventilation Grille / Support-Free Louver & Hex Vent Pattern
- **What it does:** Cuts an array of airflow openings into an enclosure wall or lid — choosing between **vertical slots**, **upright-safe honeycomb (point-up hexes)**, or **45° angled rain/dust louvers** — sized automatically for the user's nozzle so thin ribs between vents never turn into weak single-line hairs.
- **Why it helps printing:** Standard CAD vent holes on vertical walls create dozens of ugly drooping overhangs or fragile 0.4 mm webs that string and break. Orienting hexagons **point-up** (all top edges at 60°/30° — or diamond 45° slots for strict 45° printers) and spacing ribs at `≥ 3 × line_width` (~1.3 mm) makes enclosure vents print cleanly with zero support and no stringing mess.
- **Click / parameters:** Click flat face; `Area` (width × height mm, centred on click with Section B edge distances), `Style` (`Point-up hex`, `45° diamond`, `45° louver slats`, `Slots`), `Opening size` (mm), `Rib thickness` (default `≥ 3 × line_width`).
- **Geometry & design rules:** Array of prism cuts clipped cleanly to stay `≥ 2 mm` inside the face boundary; louver slats angled at `45°` (or `≤ max_overhang_deg`) so each blade builds self-supported. Exact prisms in STEP (watch face count on huge arrays — cap cells e.g. ≤ 80).
- **Effort:** **M**.
- **Value:** **High** — pairs naturally with the app's existing Electronics Box Heat tool (`box_heat`) and Hollow tool (`T-677`)!

#### 10. Label Plate / Recessed Badge & Text Upgrades *(extends Text)*
- **What it does:** Upgrades the existing `Text` tool (`T-663`) with: (a) an optional **raised or recessed framed nameplate** (adds a flat pad with a 45° chamfered border so you can put readable labels even on textured/narrow spots or make crisp colour-change top layers), (b) **multi-line text** with `Left / Centre / Right` alignment, and (c) **45° underside bevel** on embossed side-face text so raised letters on vertical walls don't droop!
- **Why it helps printing:** Currently `hand_text` only places a single line of capitals with perpendicular (90° overhang!) walls when embossed on a vertical side face, and refuses non-flat areas. A 45° chamfered border / raised badge also makes filament-swap two-colour labels effortless (the tool can even report the exact colour-change layer, just like `magnet_edit` reports `pause_layer`!).
- **Click / parameters:** Inside `Text`: add `Multi-line` textarea, `Align`, `Badge frame` (`None` / `Raised pad` / `Recessed plaque`), and `Print colour-swap layer` readout when facing up.
- **Geometry & design rules:** Flat prism pad with 45° chamfered edge + existing `textfont.py` letter prisms; keeps existing `≥ 2 × line_width` stroke and `≥ 2 × layer_height` depth rules. Exact in STEP.
- **Effort:** **S–M**.
- **Value:** **Med–High** (direct polish on a high-visibility existing tool).

---

### C.3 Printability & Geometry Fixes (Hand-Placed Versions of Proven Tricks)

#### 11. All-Bottom-Edges Elephant-Foot Chamfer *(extends Round / chamfer)*
- **What it does:** Adds a crisp 45° chamfer (`0.4–0.6 mm` default, adjustable `0.2–1.5 mm`) along the **entire bed-contact perimeter** (outer outline + bottom holes, or outer only) in one click — no need to hunt and click 12 separate bottom edges one by one with `hand_edge`.
- **Why it helps printing:** The first layer squishes outward ~0.1–0.2 mm (Bambu Wiki / Prusa KB), flaring bottom edges so parts don't fit sockets and feel sharp. Slicer elephant-foot compensation works globally and can shrink tiny pins; a baked 45° CAD chamfer travels with the STL/STEP regardless of who slices it.
- **Click / parameters:** No click even needed (auto-targets `Z = 0` bed footprint!), or click a bottom face; `Size` (`0.4 / 0.5 / 0.8 mm`), `Include bottom holes` toggle.
- **Geometry & design rules:** `core/fdmcore/features.py` **already implements `_foot_chamfer`** (`foot_chamfer_mm` default `0.5 mm`, range `0.2–1.5 mm`) for the automatic Optimizer! Exposing it as a hand tool (with STEP `MakeChamfer` on `Z = 0` edges) is almost free.
- **Effort:** **S**.
- **Value:** **High** — effortless one-click quality upgrade on almost every print.

#### 12. Local Thin-Wall Thickener (Wall-Thickness Fix)
- **What it does:** Click a thin wall or rib (or select one flagged by `single_line_wall` / `wall_line_mismatch`) and thicken it outward or on both sides to an exact multiple of the printer's line width (e.g. `2`, `3`, or `4` walls — `0.85`, `1.25`, `1.65 mm` on a 0.4 mm nozzle) while automatically staying clear of nearby walls so gaps don't fuse.
- **Why it helps printing:** Injection-moulded STEP parts often have `1.0 mm` walls or `0.6 mm` ribs that fall into an awkward slicer dead zone (only 1 wall, or gaps inside). `core/fdmcore/additions.py` already has auto `thicken_walls` (`T-041`), but users in Tools mode currently have no way to click *just one* fragile wall and make it 3 perimeters thick.
- **Click / parameters:** Click a thin wall face; `Target thickness` (`2 / 3 / 4 lines` or exact mm), `Grow side` (`Both sides` / `This side only`).
- **Geometry & design rules:** Offset face slab along the clicked face normal (keeping `≥ 0.3 mm` clearance from opposing walls so gaps don't fuse). Exact prism on flat faces in STEP.
- **Effort:** **M**.
- **Value:** **High** — directly targets the core "injection-moulded part → FDM" mission of Tools mode.

#### 13. Universal Bridging-Friendly Pocket / Nut-Trap Step *(extends Counterbore bridge)*
- **What it does:** Generalises T-671's `Counterbore bridge` beyond round stepped holes to **any downward-facing stepped pocket** — especially downward-facing **hex nut traps**, rectangular captive slots, and stepped blind bores where a smaller hole opens out of the ceiling of a wider cavity.
- **Why it helps printing:** Right now `hand_hole(kind="nut")` warns *"The pocket opens downward, so its roof has to bridge round the bolt hole: the Counterbore bridge tool fixes that"*, yet `bridge_edit` only recognises *two coaxial round bores* and refuses hex pockets! Extending it to cut/add a 1-layer membrane or 2-layer chord steps across hex or rectangular pockets closes a real gap in the current toolset.
- **Click / parameters:** Click a downward-facing hex/rectangular pocket roof (or toggle "Auto-add bridge layer" right inside `hand_hole(kind="nut")` when facing down).
- **Geometry & design rules:** Same 1-layer (`1 × layer_height`) sacrificial membrane or 2-layer perpendicular chord steps spanning the pocket's bounding wall to frame the bolt hole. Exact prism in STEP.
- **Effort:** **S**.
- **Value:** **High** — fixes an actual mismatch currently visible to users!

#### 14. Built-In Breakaway Support Fin (Custom Local Support)
- **What it does:** Places a single thin, easy-to-snap-off **breakaway support fin or pillar** (0.8 mm wide wall with a `0.2 mm` vertical air gap or perforated notch at the top, plus a tiny base pad) right under one tricky isolated overhang where a 45° fill can't be used because another part needs that clearance space.
- **Why it helps printing:** Sometimes you *cannot* add a permanent 45° slope (it would collide with a mating bracket), and turning on slicer supports coats the whole model in wasteful tree supports. Built-in CAD sacrificial fins (a classic Prusa/Voron design trick) snap off cleanly with pliers in one second and travel inside the STL/STEP.
- **Click / parameters:** Click the overhanging spot; `Gap at top` (`0.2 mm` default, or user's calibrated `support_gap_mm`!), `Fin thickness` (`2 × line_width`), `Width` (mm).
- **Geometry & design rules:** Thin vertical wall extending from the bed (or surface below) up to `z_ceiling - support_gap_mm`, with a small flared foot (`3 mm`) on the bed so it doesn't tip over *(fin proportions are community heuristics, `(unverified)`)*. Exact prism in STEP.
- **Effort:** **S–M**.
- **Value:** **Med** (niche compared to 45° fill, but a lifesaver when clearance space is non-negotiable).

---

### C.4 Multi-Part Joining, Mechanisms & Surface Grip

#### 15. Print-in-Place (PiP) Knuckle / Barrel Hinge
- **What it does:** Cuts and builds an articulated **print-in-place knuckle hinge** along a straight bed-flat seam between two halves of a box/lid/clamp — using self-supporting **45° conical pins** inside matching conical sockets so it prints assembled in one piece with zero supports and swings freely right off the bed.
- **Why it helps printing:** Today's `Living hinge` (`T-678`) explicitly refuses PLA (the #1 hobbyist filament!) because PLA snaps after a few bends. A print-in-place knuckle hinge works great in **PLA, PETG, and ABS**, carries real load, and lasts thousands of cycles — provided radial clearance (`0.25–0.35 mm` by material), axial endplay (`0.2–0.3 mm`), 45° self-supporting cones, and a `0.2 mm` first-layer relief chamfer (against elephant-foot fusing) are modelled accurately.
- **Click / parameters:** Click the hinge line on a flat part lying on the bed (same interaction as Living hinge!); `Knuckle count` (`3` / `5`), `Pin Ø` (auto from part thickness, e.g. `4–8 mm`), `Clearance` (auto from material / calibrated `fit_gap_mm`: PLA `0.30 mm`, PETG `0.35 mm`, ABS `0.25 mm`).
- **Geometry & design rules:** Alternating knuckle barrels joined to opposite halves with interlocking 45° double-cone pivots, `0.3 mm` radial clearance, `0.25 mm` axial gap between knuckles, and bottom chamfer so first-layer squish doesn't weld the hinge shut. Requires clean boolean union+cut; exact cylinders/cones in STEP (though high face count).
- **Effort:** **L** (careful geometry to join smoothly into arbitrary part thickness without breaking out top/bottom).
- **Value:** **High** — unlocks hinges for the 80%+ of hobbyists printing in PLA.

#### 16. Alignment Pegs & Mating Socket Pair (with Anti-Bind Slot)
- **What it does:** Places a chamfered **alignment pin** on one part (or face) and a matching **alignment socket** (or slotted oval anti-bind socket for the second pin on spans > 100 mm) on the mating part — for gluing, bolting, or stacking separate parts accurately without splitting a single body.
- **Why it helps printing:** `Split the part` (`T-674/675`) adds pins only when cutting *one* STL in half. When a hobbyist already has two separate CAD parts (e.g. a box and a lid), they want to drop matching registration pins and sockets at exact edge distances (using Section B!). Adding a `0.5 mm` lead-in chamfer and offering an **oval slot** for the second pin prevents binding from 0.2% thermal shrinkage across wide parts.
- **Click / parameters:** Click flat face; `Side` (`Pin` / `Round socket` / `Oval anti-bind socket`), `Diameter` (`3 / 4 / 5 / 6 mm`), `Height / Depth` (mm), `Fit` (`Press 0.1 mm` / `Snug 0.2 mm` / `Easy 0.3 mm` — uses calibrated `fit_gap_mm`).
- **Geometry & design rules:** Cylinder + `0.5 mm` 45° tip/mouth chamfer + base fillet on pins; warns if pin prints upright and tall (`H > 2 × D`, weak across layers). Exact cylinders/cones/prisms in STEP.
- **Effort:** **S**.
- **Value:** **Med–High** (very useful once Section B's exact edge placement exists so both parts line up!).

#### 17. Sliding Dovetail Rail / Detachable Mount
- **What it does:** Adds a standalone **male dovetail rail** or cuts a matching **female dovetail groove** on any clicked flat face — letting users make detachable wall mounts, tool holders, battery slides, or modular accessories that slide on and lock without screws.
- **Why it helps printing:** Different from `Split` (which cuts one body in two): this attaches a mounting interface onto an existing face. Automatically builds 45°–60° printable flanks, applies `0.2–0.3 mm` per-face sliding clearance, adds **tiny inner-corner relief pockets** in the female groove (so nozzle corner rounding never jams the male tip), and adds an optional end-stop wall.
- **Click / parameters:** Click flat face; `Side` (`Male rail` / `Female slot`), `Width` (`10–40 mm`), `Length` (mm), `Depth` (`3–8 mm`), `Clearance` (`0.25 mm` default), `End stop` (`Open both ends` / `Closed stop`).
- **Geometry & design rules:** Extruded 45°/60° trapezoidal prism + corner relief cuts + entry chamfer. Warns if the dovetail slides vertically with overhangs > `max_overhang_deg`. Exact prisms in STEP.
- **Effort:** **M**.
- **Value:** **Med–High** — modular mounts (French cleats, wall slides) are hugely popular in 3D printing.

#### 18. 45° Diamond Knurling / Thumb-Grip Texture
- **What it does:** Adds a crisp, support-free **45° diamond knurl** (or vertical flutes) around a clicked cylindrical face (knobs, thumbscrews, jar lids, tool handles) so printed parts are easy to grip with wet or oily fingers.
- **Why it helps printing:** Standard fine machined knurling turns into mush on a 0.4 mm nozzle, and horizontal grooves droop. Using **45° crossed grooves** with `≥ 0.6–0.8 mm` tooth depth prints completely support-free on upright cylinders and looks professionally finished.
- **Click / parameters:** Click an upright cylindrical face; `Pattern` (`Diamond 45°` / `Vertical ribs`), `Pitch` (`2.0–4.0 mm`), `Depth` (`0.6–1.2 mm`).
- **Geometry & design rules:** Vertical cylinders only (refuses horizontal cylinders with plain why); tooth depth `≥ 0.6 mm` (`~1.5 × line_width`). Easy to generate as a clean boolean ring in `manifold-3d`; **heavy/faceted in STEP** (dozens of small diamond faces — best marked STL-only or simplified flutes in STEP).
- **Effort:** **M–L**.
- **Value:** **Low–Med** (delightful for knobs and handles, narrower audience than fasteners/enclosures).

---

## Ranked Summary Table (Recommended Roadmap for Round 3)

Prioritised by **hobbyist impact ÷ implementation effort**, grouping Visualisation (**A**), Placement (**B**), and New Tools (**C**).

| Rank | Area | Item | Value | Effort | Why do it in this order |
|---:|---|---|---:|:---:|---|
| 1 | **A** | **Auto X-ray + always-visible internal ghost outlines** | High | **S** | Immediately solves "I can't see my hole / magnet / strength gap" for every internal tool in ~40 lines of `stage.js`. |
| 2 | **A** | **Feature-centred Section View (clipping plane + solid stencil cap + Slide cut)** | High | **M** | Gold-standard CAD inspection of wall thickness, roof layers, blind depths, and counterbore steps. |
| 3 | **B** | **Edge-distance placement (`api.face_frame` + 2 live edge distances + flip + Centre + drag/snap)** | High | **M** | Unlocks real precision for holes, magnets, text, clips, hinges, and gaps without teaching CAD sketching. |
| 4 | **A** | **3D callout pills + 2D SVG "how it prints" explainers & tool-card icons** | High | **S–M** | Makes non-obvious FDM tricks (pause layer, strength gaps, bridge steps) self-explanatory at a glance. |
| 5 | **A** | **Live 2D layer-ring slice (Strength gaps, Magnet pause, Counterbore bridge)** | High | **M** | Shows actual perimeter walls forming around 0.2 mm slits and lets users scrub the exact magnet pause layer. |
| 6 | **B** | **Pattern placement (Row / Grid / 4-corners / Bolt circle)** | High | **M** | Multiplies the value of Screw holes, Standoffs, Rubber feet, and Magnets; exports as one clean STEP edit. |
| 7 | **C** | **Side-entry captive nut slot** *(extends Screw hole)* | High | **S** | Reuses `_slot_exit` + `thresholds.yaml`; huge practical upgrade over face-entry nut pockets. |
| 8 | **C** | **All-bottom-edges elephant-foot chamfer** *(extends Edge)* | High | **S** | Reuses existing `features._foot_chamfer`; one-click quality upgrade for almost every part. |
| 9 | **C** | **Universal bridge step for downward nut pockets & slots** *(extends Counterbore bridge)* | High | **S** | Fixes an existing UX dead end where `hand_hole(nut)` points to `bridge` and `bridge` refuses hex pockets. |
| 10 | **C** | **Standalone mounting boss / PCB standoff** *(extends Screw hole)* | High | **S** | Essential for enclosures & brackets; pairs directly with Grid pattern. |
| 11 | **C** | **Rubber foot / bumper recess** | High | **S** | Super quick to build; huge daily utility on desk parts and cases (especially with 4-corners). |
| 12 | **C** | **Keyhole wall-mount hanger slot** | High | **S–M** | Support-free 45° teardrop keyhole solves a notorious FDM gotcha for wall mounts. |
| 13 | **C** | **Zip-tie pass-through slot & anchor bridge** | High | **S–M** | Everyday mechanical utility with clear FDM wall/roof rules. |
| 14 | **C** | **Press-fit pin & crush-rib hole pair** | High | **S–M** | Solves bearing/rod/dowel press-fits across printer tolerance drift (Rahix verified rule). |
| 15 | **C** | **Ventilation grille / 45° louver & point-up hex pattern** | High | **M** | Natural companion to Hollow (`T-677`) and Electronics Box Heat. |
| 16 | **C** | **Local thin-wall thickener** | High | **M** | Hand-placed version of auto `thicken_walls`; core to IM → FDM conversion. |
| 17 | **C** | **Print-in-place (PiP) knuckle hinge** | High | **L** | Brings hinges to PLA users (who are blocked from Living Hinge), but geometry is intricate. |
| 18 | **C** | **Label plate / recessed badge & multi-line text** *(extends Text)* | Med–High | **S–M** | Makes Text useful on real parts and adds colour-swap layer callout. |
| 19 | **C** | **Alignment pegs & mating socket (+ anti-bind oval slot)** | Med–High | **S** | Great companion to dimensioned placement for 2-part boxes/lids. |
| 20 | **C** | **Sliding dovetail rail / detachable mount** | Med–High | **M** | Clean modular wall/accessory mounting with corner reliefs. |
| 21 | **C** | **Cable routing channel & snap-in wire groove** | Med–High | **M** | Very handy for stands/enclosures; path picking slightly richer than 1-click tools. |
| 22 | **C** | **Built-in breakaway support fin** | Med | **S–M** | Useful escape hatch when 45° fill would block clearance. |
| 23 | **C** | **Modeled coarse 3D-printed threads (45° flank)** | Med | **L** | High complexity and STEP-unfriendly; only beats inserts at M8+ / caps. |
| 24 | **C** | **45° diamond knurling / thumb-grip texture** | Low–Med | **M–L** | Nice cosmetic/ergonomic polish for knobs; heavy mesh/STEP footprint. |

---

## Sources

### CAD Visualisation & Placement References (Sections A & B)
- **Autodesk Fusion — Section Analysis & Hole Tool:**
  - Autodesk Help (Section Analysis & Hole references): https://help.autodesk.com/view/fusion360/ENU/
- **Onshape — Section View, Hole & Mate Connectors:**
  - Onshape Help — Section View: https://cad.onshape.com/help/Content/sectionview.htm
  - Onshape Help — Hole Feature: https://cad.onshape.com/help/Content/hole.htm
  - Onshape Help — Mate Connector: https://cad.onshape.com/help/Content/mateconnector.htm
- **Shapr3D — Section View, Snapping & Dimensions:**
  - Shapr3D Help Center: https://support.shapr3d.com/
- **Tinkercad — Ruler, Align & Measure Tools:**
  - Tinkercad Learning Center / Blog: https://www.tinkercad.com/
- **PrusaSlicer & OrcaSlicer — Layer Preview, Pause at Layer & Cut Tool:**
  - Prusa Knowledge Base — Insert pause or custom G-code at layer: https://help.prusa3d.com/article/insert-pause-or-custom-g-code-at-layer_120490
  - Prusa Knowledge Base — Cut tool (Planar, Dovetail, Dowel, Snap): https://help.prusa3d.com/article/cut-tool_1779
  - OrcaSlicer Wiki — Bridging & Counterbore hole bridging: https://github.com/OrcaSlicer/OrcaSlicer/wiki/quality_settings_bridging
  - OrcaSlicer Wiki — Brim & Mouse ears: https://github.com/OrcaSlicer/OrcaSlicer/wiki/others_settings_brim
- **Three.js — Local Clipping Planes & Solid Stencil Caps:**
  - Three.js Official Example — `webgl_clipping_stencil.html`: https://github.com/mrdoob/three.js/blob/master/examples/webgl_clipping_stencil.html

### FDM Design Rules & Hardware References (Section C)
- **General FDM Design, Clearances, Overhangs & Chamfers:**
  - Hubs (Protolabs Network) — How to design parts for FDM 3D printing: https://www.hubs.com/knowledge-base/how-design-parts-fdm-3d-printing/
  - Prusa Knowledge Base — Modeling with 3D printing in mind (0.2 mm accuracy, 0.3 mm movable clearance, chamfers on bed): https://help.prusa3d.com/article/modeling-with-3d-printing-in-mind_164135
  - Rahix — Design for 3D-Printing (teardrops, flat-top roofs, crush ribs +0.4 / −0.2 mm, counterbore bridge stack, chamfers vs. fillets, text limits, magnets): https://blog.rahix.de/design-for-3d-printing/
  - Bambu Lab Wiki — Elephant foot compensation: https://wiki.bambulab.com/en/software/bambu-studio/parameter/elephant-foot
  - Nophead (Hydraraptor) — Polyholes (vertical hole shrinkage): https://hydraraptor.blogspot.com/2011/02/polyholes.html
- **Fasteners, Heat-Set Inserts, Bosses & Snap-Fits:**
  - CNC Kitchen — Are our heat-set insert datasheets wrong? (M3 Ruthex 4.2 mm bore, ~0.25 mm hole undersize): https://www.cnckitchen.com/blog/are-our-heat-set-insert-datasheets-wrong
  - Hubs — How to assemble 3D printed parts with threaded fasteners (wall thickness ≥ 1× fastener diameter): https://www.hubs.com/knowledge-base/how-assemble-3d-printed-parts-threaded-fasteners/
  - Hubs — How to design snap-fit joints for 3D printing: https://www.hubs.com/knowledge-base/how-design-snap-fit-joints-3d-printing/
  - Protolabs — Design stronger moulded parts (ribs/gussets ≤ 60% wall thickness, 1.5–2.5 mm uniform walls): https://www.protolabs.com/en-gb/resources/design-tips/design-stronger-moulded-parts/
- **Strength Gaps & 45° Orientation:**
  - 3Druck (reporting Slant 3D) — Reinforced wall structures / ~0.2 mm micro-slots: https://3druck.com/diy/youtuber-zeigt-verstaerkte-wandstrukturen-fuer-robustere-3d-gedruckte-teile-57137340/
  - CNC Kitchen — Stop printing flat! The 45° secret for stronger parts: https://www.cnckitchen.com/blog/stop-printing-flat-the-45-secret-for-stronger-parts
- **Secondary Community / Vendor Guides Consulted (verify specific numbers before adding to `rules.yaml`):**
  - Captive nut slots, keyhole hangers, zip-tie slots, cable channels, rubber foot recesses, print-in-place hinges, 45° printed threads, dovetails, and knurling rules synthesised from FDM engineering guides (LoftSmith, RapidDirect, X3D Studios, Formlabs, Maker's Muse clearance/PiP videos, and community design guides). Specific unverified defaults are marked `(unverified)` inline above.
