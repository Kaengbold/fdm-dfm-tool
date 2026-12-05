# Research & Design Plan: "Fix Your Broken Prints" ("Why Did My Print Fail?")

**Status:** Research & design proposal (feeds `TASKS.md` T-384 / T-447 follow-up; replaces the "Coming soon" card in `web/steps/start.js`)
**Constraints:** Static web app (no build step, no built-in AI, no API keys); users may bring their own AI agent via `core/fdmcore/mcp_server.py`; browser engine runs under Pyodide (`numpy`, `shapely`, `pyyaml`, `scipy` only); **AGPL-3.0-or-later** licence; plain hobbyist language (`web/messages/en.js` + `t()`).

---

## 0. Current Baseline in This Repository

Before comparing external tools and options, here is what already exists in the codebase:

- **UI shell (`web/steps/start.js`, `web/steps/done.js`, `web/shell.js`):** During the 2026-11 UI redesign (`research/redesign-2026-11/PLAN-COMBINED.md` §15.4), the old `#failed-block` UI from T-447 was removed and the Start screen's right card (**"Fix your broken prints"**) was replaced with a disabled `"Coming soon"` placeholder (`is-soon`, `aria-disabled="true"`). The Done step (`web/steps/done.js`) currently has no link to failure diagnosis.
- **Symptom artwork (`web/img/symptoms/*.svg`):** 11 custom SVG illustrations already exist on disk (`warped_corner`, `layer_split`, `stringing`, `sagging_hole`, `elephant_foot`, `rough_overhang`, `came_loose`, `holes_wrong_size`, `missing_detail`, `seam_blobs`, `broke_in_use`).
- **Knowledge base (`core/fdmcore/data/symptoms.yaml`, `research/sourced_D_print_problems.yaml`):** 11 symptoms, each with a `label`, `why`, static `fixes` (`slicer` / `process` / `geometry`), linked `rules` from `rules.yaml`, and `sources`. Missing common failures: **layer shift**, **under-extrusion / gaps / clog**, **bad first layer (too close / too far)**, **top-surface pillowing / gaps**, **ringing / ghosting**, **spaghetti / air-printing**, and **support scarring / fused supports**.
- **Engine API (`core/fdmcore/api/check.py` → `diagnose()`):** Accepts `(symptom, up, profile, findings)` and returns the static `symptoms.yaml` entry plus a severity-sorted list of `on_your_part` findings whose `rule` is in `entry["rules"]`. It does **not** rank causes by printer/material/geometry/G-code evidence, ask narrowing questions, inspect G-code, map a 3D click to a Z-height/feature, or track outcomes.
- **MCP server (`core/fdmcore/mcp_server.py`):** Exposes `diagnose_failed_print` (thin wrapper around `api.diagnose`). Already imports `Image` from `mcp.server.mcpserver` (used by `render_image` to send PNGs to multimodal agents).
- **Existing reusable building blocks:**
  - `core/fdmcore/gcode.py` already parses plain `.gcode`, `.bgcode`, and `.gcode.3mf` (via `api/heat.py`) into a `Toolpath` with extruded lines, travel moves, speeds, slowdown causes (`overhang`, `bridge`, `small_perimeter`, `volumetric_cap`, `layer_time`), retractions (including wipe moves), part/aux fan commands, pressure advance, motion limits, chamber targets, and the slicer's `; key = value` settings block. *(Gap: `M104`/`M109` nozzle temp and `M140`/`M190` bed temp changes are not yet stored as per-layer time series on `Toolpath`, though `settings` holds the nominal values.)*
  - `core/fdmcore/checks.py` (`setup_findings`) already checks slicer/preset mistakes without a part (thick layers, zero support gap, excessive volumetric flow, sticky build plate, abrasive filament in brass nozzle).
  - `core/fdmcore/api/presets.py` already generates 11 built-in calibration prints (`layer_strength`, `warping`, `fit`, `overhang`, `bridge`, `support_gap`, `sag`, `snap`, `temp`, `ironing`, `creep`, plus `all`).
  - `web/viewport/picker.js` and `web/viewport/brush3d.js` already provide GPU-accelerated 3D face/edge/spot picking and disc markers on the part.
  - `web/mypresets.js` persists user printers, materials, and measured calibrations in `localStorage`.

---

## 1. What Exists Today (Landscape, Tools, Datasets & Licences)

### 1.1 Troubleshooting Guides & Interactive References

| Resource | Strength | Limitation for our users |
|---|---|---|
| **Simplify3D Print Quality Troubleshooting Guide** | The canonical visual-grid reference (~23 photographic defect tiles). Hobbyists immediately recognize defects by eye ("looks like *that* picture") without knowing jargon like "under-extrusion" or "pillowing". | Static HTML; slicer advice uses Simplify3D terms; no awareness of the user's part, material, or printer. |
| **Prusa Knowledge Base (Print Quality Troubleshooting)** | Deep, well-maintained articles on FDM physics (e.g., layer separation, Benchy hull line, stringing, elephant foot, layer shifts, first layer). High overlap with PrusaSlicer / OrcaSlicer settings. | Text-heavy browsing; users must already know which symptom name to open and manually cross-check their setup. |
| **Bambu Lab Wiki (Print Quality Problems & Solutions)** | Covers modern high-speed CoreXY failure modes: volumetric flow limits, aux fan warping, PLA heat creep in enclosed chambers, AMS/extruder clogs, PEI soap washing, LiDAR/plate quirks. | Scattered across printer-specific pages; no unified interactive triage. |
| **All3DP 3D Printing Troubleshooting Guide** | Broad beginner coverage (~30+ problems) mixing hardware, slicer, and filament issues in plain language. | Generic SEO-article format; lists 6–10 possible fixes per symptom with no ranking for the user's actual print. |
| **CNC Kitchen (Stefan Hermann)** | Experimental evidence linking settings to failure mechanics (temperature vs. layer adhesion, warping vs. infill/walls/chamber, moisture uptake in PA6/PETG, walls vs. infill for strength). | Video/blog format, not a diagnostic workflow; great as cited evidence behind our ranking rules. |
| **Ellis' Print Tuning Guide** & **Teaching Tech Calibration** | Gold-standard structured calibration workflows (first-layer squish, extrusion multiplier, pressure advance, retraction, cooling, max volumetric flow) with clear "if it looks like X, change Y" visual feedback. | Assumes the user is willing to tune the machine systematically rather than asking "why did *this* bracket fail at layer 42?" |

**Key takeaway:** Every existing guide is **part-blind and G-code-blind**. They list 5–10 equally weighted causes for every symptom. Our unique advantage is that we already have the user's **3D geometry, orientation, check findings, warping/heat/strength simulations, printer/material preset, and sliced G-code**.

---

### 1.2 Live Print Failure Detectors & Monitoring Plugins

| System | How it works | What it detects | Licence & Relevance |
|---|---|---|---|
| **Obico** (formerly *The Spaghetti Detective*) | Self-hostable or cloud server (`obico-server`) polling webcam frames through a YOLO-based CNN (`ml_api` via Darknet / CUDA / OpenVINO). OctoPrint & Klipper/Moonraker plugins. | Catastrophic mid-print failures: spaghetti tangles, detached parts, severe air-printing. | **AGPL-3.0** (`TheSpaghettiDetective/obico-server`, including `ml_api`; exact weights licence/origin should be verified in the model-cache download scripts before reuse — **unverified**). Built for *live webcam monitoring to pause a printer*, not diagnosing subtle post-print defects (warping, weak layer bonds, oval holes, heat creep). |
| **Bambu Lab AI Camera & Micro-LiDAR** (X1C / H2D) | On-device NPU runs spaghetti detection on corner chamber camera frames; toolhead Micro-LiDAR scans completed layer 1 for line gaps/lifting and calibrates flow dynamics. | Spaghetti (delayed multi-frame confirmation) and gross first-layer defects. | Proprietary hardware/firmware. Known blind spots: struggles with **dark/matte black filaments** and low lighting; LiDAR is unreliable on **textured PEI**, glossy/third-party plates, and transparent/glitter filaments; does not explain *why* a failure happened or suggest CAD/slicer fixes. |
| **PrintWatch** (Printpal.io) | Cloud AI computer-vision service with an OctoPrint plugin (and Klipper integrations) that monitors live camera feeds and pauses prints on anomalies. | Spaghetti, warping, blobs, layer shifts, general anomalies. | Client plugin (`OctoPrint-PrintWatch`) is **AGPL-3.0**, but the ML models and inference backend are **proprietary SaaS** — unusable for a static offline app. |
| **OctoEverywhere ("Gadget")** | Cloud-hosted AI failure detection bundled with free remote access for OctoPrint, Klipper, and Bambu printers. | Spaghetti, bed detachment, severe layer errors. | **Proprietary cloud service** — unusable for a static no-API-key app. |

**Key takeaway:** Existing AI failure detectors solve a **different problem** (*real-time abort during printing from a fixed webcam*). None of them diagnose a finished failed part from a hand-held photo alongside its STL/3MF/G-code.

---

### 1.3 Research Datasets & Papers on Classifying FDM Defects from Photos

| Dataset / Paper | Size & Capture Setup | Defect Classes | Licence | Accuracy & Key Finding |
|---|---|---|---|---|
| **CAXTON** — Brion & Pattinson, *Nature Communications* 2022 (`10.1038/s41467-022-31985-y`) | ~1.2M images (~948k clean subset), 192 parts, nozzle-mounted close-up camera during printing. | Continuous/multi-head labels: **flow rate, lateral speed, Z-offset, hotend temp** (+ bed temp, nozzle XY). | Dataset: **CC BY 4.0** (Apollo, Univ. of Cambridge); Code (`cam-cambridge/caxton`): **MIT**. | High generalizability across colors/geometries *only for nozzle-tip live monitoring*, not whole-part post-print photos. |
| **Minds-R-Lab / 3D-Printing-Dataset** (GitHub) | 2,638 RGB images taken with an iPhone 13 Pro on a uniform white background (Prusa MK4, PLA) + verified Roboflow images. | **9 classes:** Okay, Spaghetti, Stringing, Blobs/Zits, Warping, Z-Seam, Layer Shifting, Delamination, Overhang. | Repository licence **unverified** (check `LICENSE` on GitHub before any reuse; also includes Roboflow-sourced subsets whose upstream licences must be audited). | Benchmarked 10 models (80/20 split): **Swin-T** reached **87% accuracy / 87% F1** (best on subtle flaws like delamination & Z-seam); **MobileNetV2** reached **95% F1 on spaghetti** but struggled on subtle defects. |
| **Zenodo — Quality Control in AM (FFF Defect Dataset)** (`10.5281/zenodo.14712897`, `10.5281/zenodo.18628777`) & **Multi-Material PLA/ABS Layerwise Dataset** | 11,593+ high-res images from multi-angle / RPi HQ camera DoE runs. | Extrusion errors, layer shifts, warping, stringing, cracking/delamination, OK. | Open-access / Creative Commons (exact CC variant per DOI **unverified** — check each Zenodo record). | Controlled lab lighting and fixed camera framing; strong domain gap vs. cluttered desk smartphone photos. |
| **Kaggle — 3D Printing Errors** (Nils Hagen Beyer) | 5,000+ images across multiple geometries and angles. | 4 classes: `GOOD`, `STRINGING`, `UNDEREXTRUSION`, `SPAGHETTI`. | **Apache 2.0**. | Only 4 coarse classes; misses warping, elephant foot, layer shift, overhang curl, dimensional error, breakage. |
| **Roboflow Universe** (e.g., `classification-of-defects-in-3d-printing`) | Community-contributed defect crops (variable quality/resolution). | Bed adhesion, nozzle clog, blobs/zits, stringing, layer shifting, etc. | Commonly **CC BY 4.0** (individual project licences vary; provenance of scraped photos is often **unverified**). | Useful for prototyping, noisy labels for production. |
| **Hugging Face Open Checkpoints** (`shane806/3d-print-fail-detect`, `ApatheticWithoutTheA/3D-Print-Failure-Detector`) | Pre-exported ONNX / Safetensors / YOLOv11s checkpoints. | `shane806`: undocumented README, **~202 MB** ONNX (`MIT`); `ApatheticWithoutTheA`: **3 classes** (`spaghetti`, `stringing`, `zits`) on YOLOv11s (**licence unverified** — Ultralytics YOLO is AGPL-3.0, compatible with our AGPL-3.0, but training dataset licences must be checked). | MIT / AGPL-3.0 (dataset provenance **unverified**). | Either huge (~202 MB) with opaque classes, or only 3 coarse live-cam classes. |
| **VLM / MLLM Papers (2024–2026):** *LLM-3D Print* (arXiv:2408.14307), *FA3D* (2025/2026), *Beyond CLIP* (arXiv 2026) | Multimodal LLMs (GPT-4o / Gemini class) and few-shot CLIP/VLM frameworks evaluating FDM images + print parameters. | Broad open-vocabulary defects (stringing, oozing, warping, layer separation, layer shift, under/over-extrusion) + parameter reasoning. | Academic papers (cloud VLMs are proprietary; CLIP/SigLIP weights are MIT/Apache-2.0). | Crucial finding from *Beyond CLIP* (2026): **raw zero-shot CLIP underperforms on 3D-printing surface defects** because web pretraining lacks fine extrusion semantics, whereas **few-shot calibration (~50 refs/class)** or **frontier multimodal VLMs given parameter context** perform far better. |

---

## 2. Evaluation of Options Against Our Constraints

Hard constraints reminder: **static site, no build step, no built-in AI / API keys, Pyodide (`numpy`/`shapely`/`pyyaml`/`scipy`), AGPL-3.0, plain hobbyist language.**

### Option (a): Guided Diagnostic Questions (Decision Tree / Narrowing Triage)
- **What it is:** Ask 2–4 plain, fast multiple-choice questions that narrow 20+ causes down to 1–3 high-confidence root causes:
  1. *When did it go wrong?* (Layer 1 / Early layers / Mid-print at a specific height / Near the top / Looked fine until it broke or didn't fit)
  2. *What did you see?* (Visual symptom picker, filtered by stage!)
  3. *1–2 targeted follow-up questions* per symptom (e.g., for *came loose*: "Did a corner curl up first, or did the whole part tip over?" — separates thermal warping from tipping/dirty bed; for *layer split*: "Did it crack on the printer, or snap when you bent it?" — separates enclosure/shrinkage from layer orientation/under-extrusion; for *stringing*: "Was the spool open for weeks / did you hear faint popping?" — separates wet filament from temperature/retraction).
- **Pros:** Zero dependencies, instant (<1 ms), works offline and without a part loaded, teaches hobbyists *how* to tell look-alike symptoms apart (e.g., wet filament vs. bad retraction; heat creep clog vs. under-extrusion; warping vs. dirty bed).
- **Cons:** Relies on user self-report; must stay ultra-short (max 3 clicks to an answer, never a 15-question interrogation).
- **Effort:** **Low** (data in `symptoms.yaml` + simple branching engine function + UI cards).

### Option (b): Improved Symptom Picture Matching
- **What it is:** Upgrade the existing 11-symptom SVG picker (`web/img/symptoms/*.svg`) to cover the ~18–20 real-world FDM failure modes (adding **layer shift**, **under-extrusion / gaps**, **bad first layer**, **top-surface gaps / pillowing**, **ghosting / ringing**, **spaghetti / knocked loose**, **fused / scarred supports**, **heat-creep mid-print clog**), grouped by *where/when it shows up* (Base & bed / Walls & sides / Holes, overhangs & top / Whole print & strength) with crisp high-contrast SVGs (light + dark theme friendly) and short "Looks like / Not to confuse with" captions.
- **Pros:** Matches Simplify3D's proven "spot it by eye" UX; tiny asset footprint (~3–5 KB per SVG, self-hosted, zero licence issues); works in light & dark mode (`tokens.css`); zero jargon required to start.
- **Cons:** SVGs are slightly abstract compared to real macro photos (mitigated by clean stylized macro illustrations + short plain captions, or CC-BY/self-shot real defect photos later).
- **Effort:** **Low–Medium** (author 7–9 new SVGs + expand `symptoms.yaml` + `web/messages/en.js`).

### Option (c): Part + Check Findings + Printer/Material/Settings Cause Ranking
- **What it is:** Whenever a part (or saved `.fdmcheck.json` project) and/or printer+material preset is loaded, score and **rank** every candidate cause using concrete evidence from the engine:
  - **Geometry & checks (`api.check`):** e.g., `small_bed_contact` (first-layer area 4 mm²), `tipping_risk` (height/base ratio > 4:1), `warping` (long flat base + sharp corners), `small_layers_cooling` (tiny tip layers), `sideways_hole_oval`, `too_thin_to_print`, `thin_neck`, `weak_upright_pin`.
  - **Simulations (if run, or run lazily):** `warping` (`lift_ratio > 1` + exact peel corner), `heat_model` (`heat_too_hot` / `heat_weak_bond`), `strength` (failure mode `layers` vs. `material`, low safety factor).
  - **Printer & material (`Profile`):** e.g., `moving_bed: true` (bed-slinger → tall thin parts tipping & Y-axis ringing/layer shift), `enclosure: "none"` + ABS/ASA/PC/PA (high warping & delamination), `enclosure: "passive"`/`"heated"` + PLA (heat creep risk if door closed!), `aux_fan: true` on Bambu P1S/X1C (asymmetric PLA/PETG warping on the left side!), hygroscopic material (`petg`, `tpu`, `pa`, `pc` → wet filament ranked #1 for stringing/blobs), `bed_surface` (PETG on smooth PEI; uncleaned textured PEI), `hardened_nozzle: false` + CF/GF filament (nozzle wear / clog / bad tolerances).
- **Pros:** **Our biggest differentiator.** Turns generic web advice ("maybe add a brim, maybe clean bed, maybe use enclosure") into specific evidence: *"Very likely on your part: only 18 mm² touches the bed and your Bambu A1 moves the bed back and forth."* Works even with *just* printer + material (no STL) via preset rules, and becomes razor-sharp with the STL loaded.
- **Cons:** Needs careful weighting so we never hide a hardware/process cause (like a dirty plate or wet spool) when the geometry happens to look fine. Always label causes clearly as **"Flagged on your part" / "Likely for your printer & plastic" / "Also check on the printer"**.
- **Effort:** **Medium** (declarative evidence rules in `symptoms.yaml` + scoring function in `core/fdmcore/diagnose.py`).

### Option (d): G-code / `.gcode.3mf` Failure Audit
- **What it is:** Let the user drop the exact `.gcode`, `.bgcode`, or `.gcode.3mf` (or slicer `.3mf` project) that failed — **with or without the STL** — and inspect what the printer *actually* did using `core/fdmcore/gcode.py` + `checks.setup_findings`:
  - **Temperatures (`M104`/`M109` nozzle, `M140`/`M190` bed, `M141`/`M191` chamber):** Too cold for material (layer splitting, under-extrusion, clog), too hot (stringing, overhang droop, PLA heat creep), bed hotter than material softening point after layer 1 (elephant foot), missing chamber preheat for ABS/ASA/PC.
  - **First layer:** First-layer height vs. nozzle, first-layer speed (> 40–50 mm/s risks detachment), first-layer line width, brim/skirt presence (`brim_width` / `brim_type`), cooling fan turning on at layer 1 (`M106` on layer 0/1!).
  - **Cooling & layer times:** Short layer times without slowdown (`layer_times` < `min_layer_time_s`), aux fan (`P2` on Bambu) running high on warp-prone materials, fan at 100% on ABS/ASA/PETG (layer splitting).
  - **Flow & speeds:** Peak volumetric flow (`volume / dt`) exceeding material's `max_flow_mm3s` (causes matte bands, under-extrusion, weak layers, extruder clicks), excessive outer-wall acceleration (`M204`/`SET_VELOCITY_LIMIT` → ringing/layer shift).
  - **Retraction & travels (`tp.retracts`, `tp.travel`):** Excessive retraction distance (> 1.5–2.0 mm on direct-drive → heat creep / clogs; 0 mm → stringing), high travel-crossing counts between islands per layer, missing wipe/Z-hop settings.
  - **Supports & infill:** `support_top_z_distance < 0.15 mm` (welded supports), grid infill (`sparse_infill_pattern: grid` — nozzle knocks over intersecting lines on tall parts, causing layer shifts or detachment!), insufficient top shell layers (< 3–4 → pillowing).
  - **Height-specific audit:** If the user says "it failed around 24 mm" (or clicks a spot), inspect the exact layer range `z ± 2 mm`: sudden cross-section drop (Benchy hull line / shrink line), fan ramp-up layer, sudden speed/flow spike, unsupported overhang/bridge starting there, or a temperature change.
- **Pros:** Catches mistakes **not present in the STL at all** (wrong filament preset sliced, grid infill knocking parts over, fan on layer 1, 28 mm³/s flow spike on a 15 mm³/s hotend, 3 mm retraction on direct drive). Runs 100% locally in Pyodide; `gcode.py` already does ~80% of the parsing.
- **Cons:** G-code files can be large (5–50 MB), though `gcode.py` already streams in 4 MB chunks. Plain Cura G-code has fewer comment settings than Orca/Bambu/Prusa, so checks must degrade gracefully when a setting key is absent (and prefer real G-code commands like `M104`/`M106`/`M204` over comments!).
- **Effort:** **Medium** (~15 lines added to `gcode.py` to record `M104`/`M109`/`M140`/`M190` events + a dedicated `gcode_audit()` module ~250 LOC).

### Option (e): Browser-Side Photo Analysis with a Small Open Model (ONNX Runtime Web / Transformers.js / TF.js)
- **Let's evaluate this rigorously against our constraints:**
  - **Runtimes & licences:** `onnxruntime-web` (**MIT**), `@huggingface/transformers` / Transformers.js (**Apache-2.0**), `@tensorflow/tfjs` (**Apache-2.0**). All three are **AGPL-3.0 compatible** and can run in a static site via ES modules + WASM/WebGPU without a build step (just like `manifold-3d` and `occt-import-js` today).
  - **Available open models, sizes, and real-world accuracy:**
    1. *Zero-shot CLIP / SigLIP in browser* (`Xenova/clip-vit-base-patch16`, `siglip-base`): INT8 quantized size is **85–150 MB** (on top of our already-117 MB vendored Pyodide stack!). Worse, academic benchmarks (*Beyond CLIP*, 2026) show **raw zero-shot CLIP performs poorly on fine FDM extrusion defects** (confuses stringing with overhangs, cannot distinguish subtle under-extrusion, Z-seam, elephant foot, or layer splitting from normal layer lines).
    2. *Existing fine-tuned FDM classifiers* (`shane806/3d-print-fail-detect` ~202 MB ONNX MIT, undocumented classes; `ApatheticWithoutTheA` YOLOv11s 3 classes only: spaghetti/stringing/zits; Obico's Darknet YOLO: spaghetti/detachment on live webcams only). None cover our 11–18 post-print defect classes reliably.
    3. *Training our own MobileNetV3-Small / ConvNeXt-Tiny (~5–15 MB INT8 ONNX)* on open datasets (Minds-R-Lab + Kaggle Apache-2.0 + Zenodo CC-BY): **Technically feasible** and tiny (~6–12 MB), **but** has three major caveats:
       - **Severe domain gap:** Minds-R-Lab was shot on a uniform white background with a Prusa MK4 in PLA; real hobbyists take blurry, dark, glossy, multi-color, hand-held phone photos on cluttered desks. A 9-class MobileNetV2 gets ~95% F1 on spaghetti but drops sharply on subtle defects even *within* the clean lab dataset, and worse in the wild.
       - **Dataset licence audit burden:** Aggregating Roboflow/GitHub images requires verifying every upstream licence for clean AGPL-3.0 redistribution.
       - **UX hazard:** A 65%-accurate local classifier that confidently mislabels "rough overhang" as "stringing" is *worse* than letting the user tap one of 12 crisp visual cards in 2 seconds (or asking their own frontier VLM via MCP).
- **Verdict on Option (e):** **Do NOT put a browser ML model in the MVP or core path.** The cost/benefit ratio is poor compared to Options (a)+(b)+(c)+(d)+(g)+(f). If revisited later (Tier 4 / experimental), only ship an **opt-in** small MobileNetV3/Swin-Tiny ONNX (~10 MB, trained strictly on audited CC-BY/Apache-2.0 data) strictly as a **"Top-3 symptom suggestions to highlight in the picker"** — never as an authoritative diagnosis.

### Option (f): Handing Photo + Full Context to the User's Own AI Agent (MCP + Web Export)
- **What it is:** Frontier multimodal LLMs (Claude, GPT, Gemini — which the user already pays for via Claude Desktop, Claude Code, Codex, etc.) *already* excel at reading messy smartphone photos of failed prints (*LLM-3D Print*, *FA3D*). What those agents currently **lack** is exact grounding in the user's part geometry, print orientation, G-code parameters, and simulation maps.
  We can bridge both workflows cleanly with **zero API keys in the app**:
  1. **MCP server (`core/fdmcore/mcp_server.py`):** Add a rich `diagnose_failed_print` / `build_failure_dossier` workflow where the user shows their photo to their AI agent (in Claude Desktop / Claude Code / etc.) and the agent calls our MCP tools with the part, optional G-code, symptom, and/or failure spot/height. Our MCP tool returns:
     - Structured JSON: ranked causes, matching check findings, G-code audit anomalies, local geometry/heat/warp/stress metrics at the failure height/spot, printer/material flags, and recommended calibration prints.
     - **Rendered reference PNGs (`Image` blocks)** via `render.py` — the oriented part on the bed, overhang map, and (if a spot/height is given) a marked close-up / slice view — so the multimodal agent can visually compare the user's smartphone photo directly against the 3D CAD geometry and predicted hot/warp/overhang zones!
     - One-step follow-up: the agent can immediately apply fixes (`export_3mf`, `apply_design_changes`, `calibration_part`, `optimize_print_cooling`) and save a `.fdmcheck.json` project for the user to inspect in the browser.
  2. **Web app "Ask your AI assistant" handoff (no API keys!):** Right inside the web app's diagnosis screen, provide a **"Copy for your AI assistant"** button (copies a compact, structured plain-text/Markdown troubleshooting brief containing printer, material, nozzle, part size/bed contact/findings, G-code audit highlights, clicked Z-height, and user answers) + **"Download `.fdmcheck.json`"** — so any user can paste that brief + drop their phone photo into ChatGPT/Claude/Gemini in 10 seconds, *even without setting up MCP*.
- **Pros:** Zero model weight bloat, zero API keys, zero licence issues, dramatically better photo understanding than any small browser CNN, and makes both MCP users and regular ChatGPT/Claude web users get expert-level photo diagnosis grounded in real physics/G-code facts.
- **Cons:** Photo analysis isn't "automatic inside the browser tab" — requires either an MCP-connected agent or pasting the copied brief + photo into their AI chat.
- **Effort:** **Low–Medium** (copy-brief formatter in JS + upgraded MCP tool + `render.py` failure-spot view).

### Option (g): "Mark the Spot on the Model" (3D Interactive Failure Pinning)
- **What it is:** When the user has their 3D model loaded, they can click directly on the part where it failed (or drag a horizontal "Failed around height Z = ___ mm" slider when the whole print failed at a layer!). Reuses `web/viewport/picker.js` (GPU triangle picking) and `web/viewport/brush3d.js` (visual pin/disc).
  The engine receives `point: [x, y, z]` (part coordinates) or `z_mm: float` (print height) + `up` and inspects that exact neighbourhood (`radius ~ 5–8 mm` or `z ± 1.5 mm`):
  - **Print height & layer number:** e.g., *"Height 18.4 mm (layer 92 of 180) — 51% through the print."*
  - **Local geometry at that spot:** Is it on the bed (`z < 1 mm`)? A sharp base corner? A steep overhang (`> max_overhang_deg`)? A bridge? A sideways hole? A thin wall (`< 2 × line_width`)? A sharp inside corner? A sudden cross-section area jump (floor-to-wall transition → `floor_shrink_line` / Benchy hull line)?
  - **Overlapping check findings:** Filters `check()` findings whose `bbox` contains or lies near `point` / `z_mm`!
  - **Simulation values at that spot (if available):** Local peel/warp corner distance (`warp`), local spot cooling time & peak temp (`heat_model`), local stress concentration (`strength`), and (if G-code is loaded) exact speed, fan %, flow mm³/s, layer time, and travel/seam density at that layer!
- **Pros:** Solves the hardest part of hobbyist troubleshooting ("I don't know what this area is called — it just messed up *right here*!"). Uses infrastructure we **already built** (`picker.js`, `brush3d.js`, `checks.py` bboxes, `gcode.py` layers, `heat.py`, `warp.py`). Feels genuinely magical and impossible for static troubleshooting blogs to match.
- **Cons:** Requires the user to have the 3D part loaded and oriented the way they printed it (we should let them pick the face that was on the bed in one click if they came straight from Start!).
- **Effort:** **Medium** (new `api.inspect_spot()` ~150 LOC + reuse `picker.js` + Z-plane ring in Three.js).

### Option (h): Follow-Up Calibration Prints, One-Click Fixes & Outcome Memory
- **What it is:** Close the loop so troubleshooting actually fixes the next print and teaches the tool about the user's machine:
  1. **Direct action from every cause:**
     - *Slicer fix:* **"Apply to my print settings"** (pushes recommended settings directly into the active project's option/3MF export, or copies exact OrcaSlicer/Bambu/Prusa setting names + values).
     - *Design fix:* **"Open in Problems & Fixes"** (jumps straight to the matching auto-fix like teardrop hole, chamfer, thicker wall, or split part).
     - *Calibration print:* Links directly to our **11 existing built-in calibration generators** (`api.calibration_part`: `temp`, `warping`, `fit`, `overhang`, `bridge`, `support_gap`, `sag`, `snap`, `layer_strength`, `ironing`, `creep`) — e.g., stringing or layer split → "Download a Temperature Tower for your PLA"; warping → "Download the 40–160 mm Warping Bars"; holes too small → "Download the Fit Test". (Optionally add a small **Retraction Tower** calibration part later.)
  2. **Remember outcomes (`localStorage` print journal per printer + material):**
     - Small "Did this fix it?" / "Save what worked" note stored locally in `localStorage` (`fdm.failureLog`, linked to printer + material preset ID).
     - When a fix changes a durable machine/material fact (e.g., lowered PLA nozzle temp to 205 °C, measured warp length 80 mm, hole error −0.18 mm, bed needs glue/brim for PETG), offer a one-click **"Save to my `<Material>` preset"** (uses existing `mypresets.js` fields!).
     - Next time that user opens the helper with the same printer + material, surface a gentle reminder: *"Last time with My PETG on Bambu P1S, drying the spool fixed stringing."*
- **Pros:** Turns a one-off troubleshooting page into a learning loop that improves every future print in the Optimize flow too! Almost all calibration STL/3MF generators and preset storage **already exist**.
- **Cons:** Keep the outcome log lightweight and optional (no nag popups); strictly local (`localStorage` + exportable in backup/settings).
- **Effort:** **Low–Medium** (wire existing `calibration_part` & `mypresets.js` + small `localStorage` journal).

---

### Summary Matrix: Options Compared

| Option | Fits Constraints? | Value to Hobbyist | Engineering Effort | Recommendation |
|---|---|---|---|---|
| **(a) Guided questions (2–3 click triage)** | 100% | High | Low | **Build (Core)** |
| **(b) Expanded SVG symptom picture grid** | 100% | High | Low–Med | **Build (Core)** |
| **(c) Part + findings + printer/material ranking** | 100% | **Very High** | Medium | **Build (Core)** |
| **(d) G-code / `.gcode.3mf` failure audit** | 100% | **Very High** | Medium | **Build (Core)** |
| **(e) Browser ONNX/TF.js photo classifier** | Marginal (size/accuracy/licence audit) | Low–Med (domain gap) | High | **Defer / Skip MVP** |
| **(f) Photo + dossier handoff to user's AI (MCP + Copy Brief)** | 100% | **Very High** | Low–Med | **Build (Core)** |
| **(g) "Mark the spot / height on the 3D model"** | 100% | **Very High** | Medium | **Build (Phase 2)** |
| **(h) Calibration links, apply-fix & outcome memory** | 100% | High | Low–Med | **Build (Phase 2)** |

---

## 3. Recommended Design

### 3.1 Core Philosophy
Make "Fix your broken prints" work cleanly at **three depths**, with zero mandatory uploads:
1. **No files (30 seconds):** Pick your printer + plastic (pre-filled from last used) → pick what happened by picture + 1–2 quick questions → ranked causes & fixes + calibration print link.
2. **With your model and/or G-code (60 seconds):** Drop the STL/3MF, `.fdmcheck.json` project, and/or the `.gcode`/`.gcode.3mf` you actually printed → optionally click where it failed on the 3D part (or set the failure height) → engine cross-references geometry, findings, simulations, and G-code settings to pinpoint the most likely cause *on this exact print*.
3. **With a photo (via your own AI):** One click to copy a grounded diagnosis brief (for ChatGPT/Claude/Gemini web + your phone photo) or use the MCP tool from Claude Desktop / Claude Code / Codex where the agent gets rendered 3D/overhang/heat views alongside the JSON dossier.

---

### 3.2 Screen-by-Screen Flow (Plain Language)

Fits directly into `web/shell.js` as a dedicated route (`route = "fix"`, or sub-flow parallel to Optimize) launched from:
- **Start screen (`web/steps/start.js`):** Enable the right-hand **"Fix your broken prints"** card (remove `Coming soon`).
- **Done step (`web/steps/done.js`):** Add a subtle link at the bottom: *"Printed it and something went wrong? Troubleshoot this print →"* (pre-loads the current part, chosen orientation, profile, check findings, and G-code automatically!).

#### Screen 1 — "What went wrong?" (Fast Visual Triage)
- **Top context strip (optional, collapsed if launched from Start; pre-filled if launched from Done):**
  - Printer + Material + Nozzle pills (defaults to the user's last-used setup, editable in 1 click).
  - Compact drop bar: *"Have the file you printed? Drop STL, 3MF, G-code, or a saved project for part-specific answers (optional)"*.
- **Stage filter pills (optional shortcut, default = "All"):**
  `All` · `First layer & bed` · `Walls & sides` · `Holes, overhangs & top` · `Stopped or shifted` · `Broke or didn't fit`
- **Visual symptom grid (16–18 cards, each with high-contrast SVG + plain 4–7 word label + 1-line "looks like" hint):**
  - *First layer & bed:* Corner lifted (warping) · Part came loose / knocked over · Bottom bulges out (elephant foot) · Messy or thin first layer
  - *Walls & sides:* Layers split or cracked · Strings and cobwebs · Blobs or scar line (seam) · Ripples near corners (ringing) · Gaps or weak spongy layers (under-extrusion) · Thin walls or text missing
  - *Holes, overhangs & top:* Rough or curled overhangs · Sagging bridge or sideways hole · Holes or gaps on top (pillowing) · Supports stuck or scarred surface
  - *Stopped or shifted:* Print shifted sideways (layer shift) · Spaghetti / printed in mid-air · Stopped extruding mid-print (clog / heat creep)
  - *Broke or didn't fit:* Holes too small / parts don't fit · It broke when used
- **Bottom helper:** *"Not sure which one? Answer 2 quick questions"* → opens a 2-step mini-filter (*When did it happen?* + *What does the plastic look like?* → highlights the top 2–3 matching cards).

#### Screen 2 — "Tell us a little more" (Quick Narrowing + Optional 3D Spot / G-code)
*(Kept on one clean panel alongside the 3D stage if a model is loaded; takes 5–10 seconds, every item skippable so users can jump straight to answers.)*
- **1–3 symptom-specific quick questions** (single-click choice chips, e.g., for *Part came loose*:
  - *"When did it let go?"* → `First few layers` / `Halfway up` / `Near the top`
  - *"Did a corner lift up first?"* → `Yes, corners curled` / `No, it popped off clean` / `Not sure`
  - *"Did you wash the plate recently?"* → `Yes, with dish soap` / `Wiped with alcohol` / `Not recently`)
- **If a 3D part is loaded:**
  - *"Which side sat on the bed?"* (auto-set if launched from Done or matched from G-code; otherwise 1 click on the face that was down).
  - **"Click where it failed on the part"** (uses `picker.js` + `brush3d.js`) **OR** drag the **"Failed around height: ___ mm"** horizontal slice ring on the 3D model. Clicking immediately shows a tiny chip: *"Layer 64 (12.8 mm) — steep overhang & thin wall here"*.
- **If a `.gcode` / `.gcode.3mf` is dropped:**
  - Instant badge: *"Read G-code: Bambu Studio · 220 °C nozzle · 60 °C bed · 142 layers · 3 potential clues found"*.
- Primary button: **"Show likely causes"** (also updates live if answers are simple).

#### Screen 3 — "Why it likely happened & how to fix it" (Ranked Diagnosis & Actions)
Organized cleanly from **most specific to your print** to **general printer checks**:

1. **Evidence banner (only when part / G-code / spot gave direct hits):**
   - Example: *"On your bracket at 14.2 mm (layer 71): the cross-section drops by 78% and your G-code keeps 100% fan on PETG with 4.2 s layer time."*
   - Clicking an evidence item frames that exact spot / height on the 3D model!
2. **Ranked Causes (top 3 expanded/visible, rest behind "Other possible causes"):**
   Each cause card shows:
   - **Confidence badge** with plain wording: `Flagged on your print` (red/amber) · `Likely for your setup` (amber) · `Worth checking` (neutral)
   - **Plain-language "Why":** 1–2 sentences + the exact numbers from *their* part/G-code if available (e.g., *"Your first layer only touches 14 mm² of the bed and your Bambu A1 moves the bed back and forth"*).
   - **Fixes grouped by effort** (`Quick printer check` / `Slicer setting` / `Model change`), each with an actionable button when possible:
     - **Apply to my settings** (stages into the active Optimize/Done project or opens a ready-to-export 3MF override)
     - **Open in Problems & Fixes** (if a matching geometry auto-fix exists)
     - **Download test print** (links directly to `api.calibration_part`, e.g., Temperature Tower, Warping Bars, Fit Test, Overhang Test, Support Gap Test)
3. **"Have a photo? Ask your own AI assistant" card (collapsed or compact footer card):**
   - **"Copy summary for AI chat"** — copies a tight, structured Markdown block (symptom, answers, printer/material/nozzle, part metrics, matching findings, G-code anomalies, clicked spot Z-height) with a 1-line instruction: *"Paste this into Claude, ChatGPT, or Gemini together with a photo of your failed print."*
   - **"Save project for MCP agent (`.fdmcheck.json`)"** — when a part is loaded, saves the project so Claude Code / Claude Desktop / Codex can open it directly.
4. **"Remember what worked" footer strip:**
   - Optional 1-click chips: `Fixed it! Save to my notes` (lets user pick which fix worked + optionally update their custom material preset, e.g. nozzle temp or brim preference) or `Still failing → Try next cause`.

---

### 3.3 Data Needed: Extending `core/fdmcore/data/symptoms.yaml`

Keep backward compatibility with existing `symptoms.<id>.label / why / fixes / rules / sources`, and add structured diagnostic fields:

```yaml
symptoms:
  came_loose:
    label: The part came off the bed or was knocked over
    group: bed                 # bed | walls | geometry | motion | strength
    looks_like: Part detached mid-print, slid across the plate, or turned into spaghetti
    not_confused_with: [warped_corner, layer_shift]
    svg: came_loose.svg
    why: >
      A small footprint gives the nozzle a long lever on a tall part, and the first layer
      only holds on as much area as it has.
    questions:
      - id: when
        prompt: When did it come loose?
        options:
          - {id: first_layers, label: During the first few layers}
          - {id: mid_print, label: Partway up}
          - {id: near_top, label: Near the top}
      - id: curled
        prompt: Did a corner curl up before it let go?
        options:
          - {id: yes, label: Yes, corners lifted}
          - {id: no, label: No, it popped off cleanly}
          - {id: unsure, label: Not sure}
      - id: plate_clean
        prompt: Was the plate washed with warm water and dish soap recently?
        options:
          - {id: washed, label: Yes}
          - {id: ipa_only, label: Only wiped with alcohol}
          - {id: no, label: Not recently}
    causes:
      - id: tiny_footprint_or_tall
        title: Too little plastic touching the bed for its height
        base_weight: 0.45
        signals:
          rules: [small_bed_contact, tipping_risk, tall_thin_feature, print_may_fail]
          printer: {moving_bed: true}
          answers: {when: [mid_print, near_top], curled: [no]}
          gcode: [no_brim, fast_first_layer]
        why: Tall narrow parts act like a lever when the nozzle passes or the bed moves back and forth.
        fixes:
          - {domain: slicer, text: Add an outer brim (6–10 mm) and slow layer 1 to 20–30 mm/s., settings: {brim_type: outer_only, brim_width: "8", initial_layer_speed: "25"}}
          - {domain: geometry, text: Turn the part onto a bigger flat face or widen the base.}
        calibration: [warping]
      - id: curling_warped_off
        title: Thermal shrinkage curled the corners until it popped off
        base_weight: 0.35
        signals:
          rules: [warping, bed_adhesion, enclosure_recommended]
          material: {warp_risk: [medium, high]}
          printer: {aux_fan: true}
          answers: {curled: [yes]}
          gcode: [fan_on_first_layers, aux_fan_high, bed_temp_low]
        why: Shrinking upper layers pull the corners up until only the middle holds on.
        fixes:
          - {domain: slicer, text: Turn off the part fan for the first 3–4 layers and add mouse ears or a brim., settings: {close_fan_the_first_x_layers: "3", brim_type: mouse_ear}}
          - {domain: process, text: Print ABS/ASA/PC/PA in a closed chamber; turn down the side aux fan on enclosed CoreXY printers.}
        calibration: [warping]
      - id: grid_infill_collision
        title: Nozzle clipped crossing infill lines and knocked the part over
        base_weight: 0.20
        signals:
          answers: {when: [mid_print, near_top], curled: [no]}
          gcode: [crossing_infill_pattern, no_zhop]
        why: Grid and cubic infill cross over themselves on the same layer, building tiny ridges the nozzle can hit.
        fixes:
          - {domain: slicer, text: Switch infill from Grid to Gyroid or Cross Hatch, and enable a small Z-hop (0.2–0.4 mm)., settings: {sparse_infill_pattern: gyroid}}
      - id: dirty_plate_or_z_offset
        title: Finger oils on the build plate or first layer not squished enough
        base_weight: 0.40
        signals:
          answers: {when: [first_layers], plate_clean: [ipa_only, no]}
          gcode: [bed_temp_low]
        why: Alcohol spreads skin oils instead of removing them, and a high first layer leaves round lines that barely grip.
        fixes:
          - {domain: process, text: Wash the build plate with warm water and plain dish soap, rinse well, and don't touch the print area.}
          - {domain: slicer, text: Use a wider first layer (0.5 mm on a 0.4 nozzle) and check your bed temperature., settings: {initial_layer_line_width: "0.5"}}
    rules: [small_bed_contact, tipping_risk, tall_thin_feature, warping, bed_adhesion, print_may_fail]
    calibration: [warping]
    sources: [...]
```

**New symptoms to add (bringing 11 → 18):**
1. `layer_shift` (belt/pulley slip, grid infill collision, excessive travel acceleration, bed-slinger Y jerk, warped edge collision)
2. `under_extrusion` (volumetric flow exceeded, nozzle too cold, partial clog, abrasive filament wear, wrong nozzle size / line width, wet filament)
3. `poor_first_layer` (Z-offset too high/low, dirty plate, fast layer 1, bed temp wrong, cooling fan on layer 1)
4. `top_gaps_pillowing` (too few top shell layers, sparse infill too low, insufficient part cooling, under-extrusion)
5. `ghosting_ringing` (high outer-wall acceleration/speed, bed-slinger Y axis, sharp 90° vertical CAD corners, uncalibrated input shaper)
6. `clog_heat_creep` (PLA in closed chamber > 40 °C, excessive retraction > 1.5 mm on direct drive, nozzle too cold, abrasive/filled filament in 0.4 mm nozzle)
7. `support_scarring` (`support_top_z_distance` too small/zero, same material without interface gap, trapped supports, steep overhangs on visible faces)

*(Note: Every new symptom keeps plain-language keys in `web/messages/en.js` / `core/fdmcore/data/messages/` and cites verified sources from Prusa KB, Bambu Wiki, Simplify3D, Ellis' Guide, and CNC Kitchen.)*

---

### 3.4 Engine API Functions to Add (Pyodide-Safe)

All new logic lives in a new pure-Python/numpy module `core/fdmcore/diagnose.py` (remember to run `python tools/make_manifest.py` when adding it!).

1. **Extend `core/fdmcore/gcode.py` (small, backwards-compatible addition):**
   - Record temperature commands (`M104`/`M109` nozzle, `M140`/`M190` bed) in `Toolpath.temps = {"line", "t", "target": "nozzle"|"bed", "temp_c", "wait"}` during `parse()`. Zero extra deps, negligible speed cost.

2. **`api.audit_gcode(data: bytes | str, profile: dict | None = None, z_mm: float | None = None) -> dict`**
   - Parses plain `.gcode`, `.bgcode`, or `.gcode.3mf` (does **not** require a loaded STL!).
   - Extracts actual vs. expected parameters and returns structured `flags` (each with `id`, `severity`, `symptom_hints`, `z_range`, `detail`, `measured`, `recommended`):
     - `nozzle_temp_low` / `nozzle_temp_high` (compared to `profile.material["nozzle_temp_c"]` range)
     - `bed_temp_low` / `bed_temp_high_elephant_foot` (bed > material softening temp after layer 1)
     - `fan_on_first_layers` (`M106 S>0` on layers 0–2)
     - `fan_high_for_material` (e.g., > 30% on ABS/ASA/PC/PA)
     - `aux_fan_high` (`M106 P2` > 40% on Bambu for warp-prone parts)
     - `flow_exceeds_material` (peak `volume / dt` > `max_flow_mm3s * 1.15`)
     - `crossing_infill_pattern` (`sparse_infill_pattern` in `{"grid", "triangles", "cubic", "tri-hexagon"}`)
     - `fast_first_layer` (layer 0 median speed > 45 mm/s)
     - `no_brim` (no brim when base contact is small or warp risk is high)
     - `excessive_retraction` (direct-drive retract > 1.8 mm → heat creep) / `no_retraction` (0 mm → stringing)
     - `no_zhop` (when crossing infill or tall islands exist)
     - `support_gap_zero` / `layer_too_thick` (reuses `checks.setup_findings(profile, tp.settings)`)
     - `short_layer_time` (layers below `min_layer_time_s` without cooling slowdown)
     - `too_few_top_layers` (`top_shell_layers < 3` or top thickness `< 0.6 mm`)
     - `high_outer_wall_accel` (`M204` / `outer_wall_acceleration` > 5000 mm/s² on bed-slinger or > 8000 mm/s²)
   - When `z_mm` is provided, also returns `at_z`: layer index, local speed, fan %, flow mm³/s, layer time, travel count, and any step-change (speed/fan/temp/area jump) within `z_mm ± 1.5 mm`.

3. **`api.inspect_spot(up, point: list[float] | None = None, z_mm: float | None = None, profile: dict | None = None, findings: list[dict] | None = None) -> dict`**
   - Maps a 3D click (`point` in part coords) or height (`z_mm` in print coords) onto the oriented part:
     - Returns `z_mm`, `layer_index`, `layer_total`, `pct_height`, `region` (flat/hole/cylinder/curved), local overhang angle, whether it's on the bed (`z < 1 mm`) or near a sharp base corner, cross-section area change across `z ± 1 mm` (catches Benchy hull line / shrink transitions!), nearby `findings` (filtered by `bbox` proximity), nearby `warp` peel points / `heat_model` hot or cold spots / `strength` high-stress voxels (when cached in session), and `gcode_at_z` (when G-code is loaded).

4. **Upgrade `api.diagnose(...) -> dict` (backwards-compatible):**
   - Signature:
     ```python
     def diagnose(
         symptom: str | None = None,
         up=None,
         profile: dict | None = None,
         findings: list[dict] | None = None,
         answers: dict[str, str] | None = None,
         spot: dict | None = None,          # {"point": [x,y,z]} or {"z_mm": float}
         gcode_flags: list[dict] | None = None,
     ) -> dict
     ```
   - When `symptom is None`: returns all symptoms grouped with `id`, `label`, `group`, `looks_like`, `svg`, `questions`, and (if a part/G-code is loaded) `likely_symptoms` preview.
   - When `symptom` is given:
     - Computes `ranked_causes` (sorted descending by deterministic score = `base_weight + rule_hits + gcode_hits + preset_hits + spot_hits + answer_hits`, normalized into 3 plain buckets: `"flagged_on_print"`, `"likely_for_setup"`, `"also_check"`).
     - Keeps existing top-level keys (`symptom`, `label`, `why`, `fixes`, `sources`, `on_your_part`) so existing tests and callers don't break!
     - Adds `questions`, `ranked_causes`, `spot_summary`, `gcode_clues`, `calibration` (recommended `calibration_part` kinds + labels), and `ai_brief` (a concise, deterministic Markdown summary ready to paste alongside a photo into any AI chat).

---

### 3.5 MCP Tool Shape (For the User's Own Multimodal AI Agent)

Keep `API_TOOLS` in `core/fdmcore/mcp_server.py` 1-to-1 with `api.METHODS`:

1. **`audit_gcode_file(path: str, printer="bambu_p1s", material="pla", nozzle="0.4", z_mm: float | None = None) -> dict`**
   - Maps to `api.audit_gcode`. Works even without `load_part`!
2. **`inspect_failure_spot(up: list[float], point: list[float] | None = None, z_mm: float | None = None, printer="bambu_p1s", material="pla", nozzle="0.4") -> dict`**
   - Maps to `api.inspect_spot`. Lets an agent inspect the exact Z-height or 3D spot the user mentions ("it failed 2 cm up on the left overhang").
3. **Upgraded `diagnose_failed_print(...) -> list`**
   - Inputs:
     ```python
     def diagnose_failed_print(
         symptom: str | None = None,
         up: list[float] | None = None,
         printer: str = "bambu_p1s",
         material: str = "pla",
         nozzle: str = "0.4",
         answers: dict[str, str] | None = None,
         point: list[float] | None = None,
         z_mm: float | None = None,
         gcode_path: str | None = None,
         render_views: bool = False,
         output_folder: str | None = None,
     ) -> dict | list
     ```
   - Behavior:
     - If `gcode_path` is passed, runs `audit_gcode` (and `load_gcode` if a part + `up` are loaded) automatically.
     - Returns the full structured JSON (`ranked_causes`, `on_your_part`, `gcode_clues`, `spot_summary`, `calibration`, `recommended_next_tools`).
     - When `render_views=True` and a part is loaded, renders 1–2 small PNGs via `render.py` (`bed` view with failure height/spot highlighted + `overhangs` or `warp` view depending on symptom) and returns `[json_summary, Image(data=..., format="png"), ...]` so a vision-capable agent (Claude Desktop, Claude Code, Codex) can **visually compare the user's smartphone photo directly against our 3D model and predicted trouble zones**.
   - Also update `agents/fdm-check/SKILL.md` and `agents/AGENTS-snippet.md` with a short "Failed print workflow" recipe: *ask user for photo + symptom/height → `load_part` / `audit_gcode_file` → `diagnose_failed_print(..., render_views=True)` → compare photo vs. rendered part & clues → offer fixed `export_3mf` / `apply_design_changes` / `calibration_part`.*

---

### 3.6 What to Test

- **Engine unit tests (`core/tests/test_diagnose.py`):**
  - Schema validation on `symptoms.yaml`: every symptom has valid `group`, `svg` file on disk in `web/img/symptoms/`, every `rules` entry exists in `rules.yaml`, every `calibration` entry exists in `presets.CALIBRATION`, every fix has a valid `domain`, and every symptom has ≥1 `slicer` or `process` fix (hard constraint in `AGENTS.md`).
  - Cause ranking tests:
    - Tall narrow part (`small_bed_contact` + `tipping_risk`) on `bambu_a1` (`moving_bed: true`) ranks `tiny_footprint_or_tall` #1 for `came_loose`.
    - ABS on open printer (`prusa_mk4s`) ranks enclosure/shrinkage #1 for `warped_corner` and `layer_split`.
    - Hygroscopic PETG + answer `wet/open` ranks drying #1 for `stringing`.
    - `inspect_spot` at a horizontal hole / overhang / base corner returns the right layer number, local overhang angle, and filters findings to that neighbourhood.
  - G-code audit tests (`core/tests/test_gcode_audit.py`):
    - Synthetic OrcaSlicer, PrusaSlicer, Bambu `.gcode.3mf`, and Cura G-code fixtures triggering `fan_on_first_layers`, `crossing_infill_pattern` (grid), `flow_exceeds_material`, `nozzle_temp_low`, `bed_temp_high_elephant_foot`, `excessive_retraction`, `support_gap_zero`, and `at_z` height inspection.
- **Pyodide parity check:** Run `node tools/pyodide_check.mjs` (verify `diagnose`, `audit_gcode`, `inspect_spot` run cleanly in Pyodide with zero GEOS crashes).
- **Manifest & MCP tests:** Run `python tools/make_manifest.py` and `pytest core/tests/test_mcp.py core/tests/test_more_printers.py` (verify every new API method is in `API_TOOLS` and every new i18n key is in `web/messages/en.js`).
- **Browser smoke tests (`tools/e2e_smoke.py`):**
  - Start screen → click **"Fix your broken prints"** → pick a symptom without a part → answer 1 narrowing question → see ranked causes + calibration link + "Copy for AI" button.
  - Complete Optimize flow to Done → click **"Something went wrong?"** → verify part & findings are pre-loaded → click a spot on the 3D part / move height slider → verify local clues appear → drop a test `.gcode` → verify G-code clue appears → click "Apply to my settings" / download calibration STL.
  - Check light + dark theme and keyboard navigation on the symptom grid.

---

## 4. Implementable Task Breakdown (Ranked by Value vs. Effort)

### Tier 1 — High Value, Low Effort (Ship First: Un-park the Start Card)

1. **T-FIX-1: Expand `symptoms.yaml` + missing SVG illustrations + deterministic cause ranking**
   - **Do:** Add 7 new symptoms (`layer_shift`, `under_extrusion`, `poor_first_layer`, `top_gaps_pillowing`, `ghosting_ringing`, `clog_heat_creep`, `support_scarring`) with matching light/dark-safe SVGs in `web/img/symptoms/`. Add `group`, `looks_like`, `questions`, `causes[]` (with `signals` for rules, printer, material, answers), and `calibration` links to all 18 symptoms. Create `core/fdmcore/diagnose.py` implementing ranked scoring and `ai_brief` generation; keep `api.diagnose()` backwards-compatible; update `core/fdmcore/manifest.json` via `make_manifest.py`.
   - **Done when:** `test_diagnose.py` passes (schema, SVG presence, rule/calibration validity, ranking cases across open/enclosed/bed-slinger/hygroscopic setups) and `node tools/pyodide_check.mjs` passes.

2. **T-FIX-2: Build the "Fix your broken prints" UI screen and wire Start + Done entry points**
   - **Do:** Create `web/steps/fix.js` (+ `fix.css`, all strings in `web/messages/en.js`) registered in `web/shell.js` (`route = "fix"`). Implement Screen 1 (stage filter + 18-card visual SVG grid + optional printer/material selector & file drop), Screen 2 (1–3 narrowing choice chips), and Screen 3 (ranked cause cards with plain confidence badges, "Copy summary for AI chat", and calibration download buttons). Enable the **"Fix your broken prints"** card in `web/steps/start.js` (remove `Coming soon`) and add a *"Something went wrong?"* link on `web/steps/done.js` that carries over the loaded part, orientation, profile, and findings.
   - **Done when:** Reachable in 1 click from Start and 1 click from Done; works with and without a part; `python tools/e2e_smoke.py --quick` passes with new browser checks for both paths.

### Tier 2 — Very High Value, Medium Effort (What Makes It Beat Every Static Guide)

3. **T-FIX-3: G-code & `.gcode.3mf` failure auditor (`gcode.py` + `api.audit_gcode`)**
   - **Do:** Record `M104`/`M109`/`M140`/`M190` temperature events in `core/fdmcore/gcode.py`. Implement `audit_gcode` in `core/fdmcore/diagnose.py` detecting the ~14 high-signal G-code mistakes (fan on layer 1, grid/crossing infill, volumetric flow spike, temp out of material range, bed temp > softening point, fast first layer, excessive direct-drive retraction, zero support gap, short layer times, few top layers, aux fan high, high accel) plus `at_z` layer inspection. Wire G-code / `.gcode.3mf` drop into `web/steps/fix.js` so clues feed directly into cause ranking and `ai_brief`.
   - **Done when:** `test_gcode_audit.py` passes on OrcaSlicer, PrusaSlicer, Bambu `.gcode.3mf`, and Cura fixtures; Pyodide check passes; dropping a flawed G-code in the browser surfaces the matching G-code clue at rank #1.

4. **T-FIX-4: "Mark the spot or height on the 3D model" (`api.inspect_spot` + 3D picker/Z-ring)**
   - **Do:** Implement `api.inspect_spot(up, point, z_mm, profile, findings)` returning layer index/height, local overhang/wall/corner/area-jump diagnostics, filtered nearby findings, and cached heat/warp/strength/G-code clues at that spot. In `web/steps/fix.js`, reuse `web/viewport/picker.js` and `web/viewport/brush3d.js` so users can click the failed spot on their part or drag a horizontal height ring (and pick which face was on the bed if opened from Start). Clicking a cause's evidence badge focuses the 3D camera on that spot.
   - **Done when:** Unit tests verify `inspect_spot` on corpus parts (overhang, sideways hole, base corner, floor-to-wall shrink line); browser smoke test clicks a spot / drags height and sees layer-specific clues update.

### Tier 3 — High Leverage, Low–Medium Effort (Close the Loop + AI Agent Bridge)

5. **T-FIX-5: Multimodal MCP failure-diagnosis tool & agent skill update**
   - **Do:** Expose `audit_gcode_file` and `inspect_failure_spot` in `core/fdmcore/mcp_server.py`; upgrade `diagnose_failed_print` to accept `answers`, `point`, `z_mm`, `gcode_path`, and `render_views=True` (returning rendered `bed` + `overhangs`/`warp` PNGs via `Image` with the spot/height marked). Add a "Failed print with photo" workflow to `agents/fdm-check/SKILL.md` and `agents/AGENTS-snippet.md`.
   - **Done when:** `test_mcp.py` covers all new tools and `render_views=True` returns valid PNG `Image` content alongside ranked JSON.

6. **T-FIX-6: Actionable fixes, calibration links & local outcome memory**
   - **Do:** On Screen 3 of `web/steps/fix.js`, add **"Apply to my settings"** (pushes slicer fix settings into the current project's option / 3MF export), **"Open in Problems & Fixes"** (jumps to matching geometry edits), direct **"Download test print"** buttons wired to `api.calibration_part` (plus consider adding a simple Retraction Tower to `presets.py`), and a lightweight `localStorage` journal (`fdm.failureLog`) keyed by printer + material with optional 1-click saving of learned values (temp, warp length, fit gap) into `mypresets.js`.
   - **Done when:** Applying a slicer fix updates the Done export settings; downloading a recommended calibration part works from Screen 3; saved outcomes reappear on the next visit for the same printer + material.

### Tier 4 — Optional / Deferred (Only After Tiers 1–3 Prove Useful)

7. **T-FIX-7 (Deferred / Research Spike): Opt-in local browser photo classifier (ONNX)**
   - **Do:** Only if user telemetry/feedback shows users still want in-browser photo auto-picking without an external AI: audit licences of CC-BY / Apache-2.0 datasets (e.g., Kaggle Apache-2.0 + audited Zenodo records), train a tiny MobileNetV3-Small (<10 MB INT8 ONNX), load `onnxruntime-web` (MIT) lazily on opt-in click, and use it *only* to highlight top-3 symptom cards in the picker (never to skip human confirmation).
   - **Done when:** Real-world smartphone test set (mixed lighting, dark & glossy filaments, cluttered desks) achieves ≥80% top-3 accuracy across ≥10 classes with fully audited AGPL-3.0-compatible training data and ≤15 MB download.

---

## 5. Sources

### Troubleshooting Guides & FDM Knowledge
- Simplify3D — Print Quality Troubleshooting Guide: https://www.simplify3d.com/support/print-quality-troubleshooting/
- Prusa Knowledge Base — Print quality troubleshooting category: https://help.prusa3d.com/category/print-quality-troubleshooting_225
- Prusa Knowledge Base — Stringing and oozing: https://help.prusa3d.com/article/stringing-and-oozing_1804
- Prusa Knowledge Base — Layer separation and splitting: https://help.prusa3d.com/article/layer-separation-and-splitting-fdm_1806
- Prusa Knowledge Base — Elephant foot compensation: https://help.prusa3d.com/article/elephant-foot-compensation_114487
- Prusa Knowledge Base — Seam position: https://help.prusa3d.com/article/seam-position_151069
- Prusa Knowledge Base — Variable layer height function: https://help.prusa3d.com/article/variable-layer-height-function_1750
- Bambu Lab Wiki — Print Quality Troubleshooting Guide: https://wiki.bambulab.com/en/knowledge-sharing/print-quality-troubleshooting-guide *(exact slug unverified against live HTTP 200)*
- Bambu Lab Wiki — Filament drying recommendations: https://wiki.bambulab.com/en/filament-acc/filament/dry-filament
- Bambu Lab Wiki — PEI plate cleaning guide: https://wiki.bambulab.com/en/filament-acc/acc/pei-plate-clean-guide
- Bambu Lab Wiki — Extruder clog troubleshooting: https://wiki.bambulab.com/en/x1/troubleshooting/extruder-clog
- All3DP — 3D Printing Troubleshooting Guide: https://all3dp.com/2/3d-printing-troubleshooting-guide-common-problems-fixes/ *(exact slug unverified against live HTTP 200)*
- Ellis' Print Tuning Guide: https://ellis3dp.com/Print-Tuning-Guide/
- Teaching Tech 3D Printer Calibration: https://teachingtechyt.github.io/calibration.html
- CNC Kitchen — The influence of extrusion temperature on layer adhesion: https://www.cnckitchen.com/blog/the-influence-of-extrusion-temperature-on-layer-adhesion
- CNC Kitchen — How to prevent warping in 3D printing (YouTube): https://www.youtube.com/watch?v=HNAtHl6kB7Y
- CNC Kitchen — Carbon fiber nylon PA6 vs PA12 moisture tests: https://www.cnckitchen.com/blog/carbon-fiber-nylon-in-3d-printing-pa6-vs-pa12-tested

### Failure Detectors & Printer Plugins
- Obico (formerly The Spaghetti Detective) server repository (AGPL-3.0): https://github.com/TheSpaghettiDetective/obico-server *(individual pre-trained weight file licences in `/model_cache/` marked **unverified**)*
- OctoPrint Plugin Repository (Obico, OctoEverywhere, PrintWatch): https://plugins.octoprint.org/
- OctoEverywhere (Gadget AI failure detection — proprietary): https://octoeverywhere.com/
- PrintWatch / Printpal.io (AGPL-3.0 client plugin, proprietary cloud AI — exact GitHub URL for `OctoPrint-PrintWatch` marked **unverified**): https://printpal.io/

### Datasets, Papers & Browser ML Runtimes
- Brion, D. A. J. & Pattinson, S. W. (2022), *Generalisable 3D printing error detection and correction via multi-head neural networks* (CAXTON), *Nature Communications*, DOI: https://doi.org/10.1038/s41467-022-31985-y (Dataset CC BY 4.0 on Univ. of Cambridge Apollo; code MIT on GitHub `cam-cambridge/caxton` — exact Apollo handle URL **unverified**)
- Minds-R-Lab — 3D-Printing-Dataset (2,638 RGB images, 9 classes, Swin-T / MobileNetV2 benchmarks): https://github.com/Minds-R-Lab/3D-Printing-Dataset *(exact `LICENSE` file and upstream Roboflow subset licences **unverified**)*
- Zenodo — Quality Control in Additive Manufacturing: Image Dataset for Defect Detection in FFF: https://doi.org/10.5281/zenodo.14712897 and https://doi.org/10.5281/zenodo.18628777 *(exact CC licence variant per record **unverified**)*
- Kaggle — 3D Printing Errors (Nils Hagen Beyer, Apache 2.0, 4 classes) — search via https://www.kaggle.com/datasets *(exact slug **unverified**)*
- Roboflow Universe — 3D Printing Defect Classification datasets (mostly CC BY 4.0, provenance varies): https://universe.roboflow.com/ *(exact project slug **unverified**)*
- Hugging Face — `shane806/3d-print-fail-detect` (~202 MB ONNX/Safetensors, MIT, empty model card): https://huggingface.co/shane806/3d-print-fail-detect
- Hugging Face — `ApatheticWithoutTheA/3D-Print-Failure-Detector` (YOLOv11s, 3 classes: spaghetti/stringing/zits): https://huggingface.co/ApatheticWithoutTheA/3D-Print-Failure-Detector *(exact licence & dataset provenance **unverified**)*
- *LLM-3D Print: Large Language Models To Monitor and Control 3D Printing* (2024/2025): https://arxiv.org/abs/2408.14307
- *FA3D: A Fault-Aware Monitoring Framework for 3D Printing Using Vision-Language Models* (2025/2026) and *Beyond CLIP: Calibrated (Few-Shot) Defect Detection With System One Decision Models* (2026) — surfaced via web search on ResearchGate/arXiv *(direct canonical DOIs/URLs **unverified**)*
- ONNX Runtime Web (MIT): https://onnxruntime.ai/docs/tutorials/web/
- Hugging Face Transformers.js (Apache-2.0): https://huggingface.co/docs/transformers.js/
- TensorFlow.js (Apache-2.0): https://www.tensorflow.org/js
