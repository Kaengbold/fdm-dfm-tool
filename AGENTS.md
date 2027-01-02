# Working on this repo (humans and AI agents)

Read this before changing anything. Several agents (Claude Code, Codex, Gemini CLI, …)
may work here in parallel; these rules keep their work from colliding.

## Coordination

1. **Pick a task from [TASKS.md](TASKS.md).** Only take tasks marked `[ ]` with no owner.
2. **Claim it first**: set `owner:` to your agent/user name and the branch, commit that
   one-line change to `main` (or ask the human to), then start work.
3. **One task = one branch** named `task/<ID>-<short-name>` (e.g. `task/T-021-text-check`).
   Keep the change scoped to the task; note unrelated problems as new tasks instead of fixing them.
4. **Don't edit files another open task obviously owns** (see the task's "files" hint). If you
   must, say so in the task line.
5. **Finish**: tests green → mark `[x]`, add one line of outcome (and PR link) → open a PR.
   If you stop early, leave `[~]` with a note on what's done and what's left.

## Project layout

| Path | What |
|---|---|
| `core/fdmcore/` | Python engine. Runs natively **and in the browser via Pyodide** |
| `core/fdmcore/data/` | `presets.yaml`, `rules.yaml` (knowledge base) |
| `core/tests/` | pytest suite |
| `web/` | Static app (no build step): `index.html` → `main.js`; `shell.js` header / step rail / panel, `state.js` the store, `flow.js` the steps; `steps/` one module per step, `ui/` components, `viewport/` the 3D stage, picker and gizmo; `tokens.css` the design tokens (see DESIGN.md); `worker.js` Pyodide, `slicer-worker.js` the browser OrcaSlicer, `geometry.js` manifold-3d, `step.js` STEP import, `stepwrite.js` STEP write-back, `mypresets.js` user presets, `report.js` HTML report, `project.js` project files (same format as `core/fdmcore/project.py`) |
| `agents/` | Guide for the user's own agent: `fdm-check/SKILL.md` (Claude Code skill), `AGENTS-snippet.md` (Codex) |
| `tools/` | `make_samples.py`, `make_manifest.py`, `e2e_smoke.py` |
| `research/` | Background material (unverified unless stated) |

## Hard constraints

- **Engine modules used by the web app may only import numpy, shapely, pyyaml, scipy**
  (Pyodide packages) + the standard library. scipy is loaded lazily (see `NEEDS_SCIPY` in
  `web/worker.js`). Local-only modules (`mcp_server.py`, `booleans.py`) are listed in
  `LOCAL_ONLY` in `tools/make_manifest.py`.
- **After adding/removing an engine file, run `python tools/make_manifest.py`** — a test fails otherwise.
- **A GEOS error in Pyodide kills the engine** (C++ exception, `try/except` can't catch it). Pyodide ships
  an older GEOS than pip, so code that works natively can crash in the browser. Don't snap or
  "clean" geometry speculatively; repair only invalid shapes. Run `node tools/pyodide_check.mjs`
  after touching `slicer.py` / `checks.py` geometry code.
- **Every API result must be JSON-friendly** (bytes allowed for arrays). `api.dispatch` converts numpy types.
- **New findings need a `rules.yaml` entry** with at least one `slicer` or `process` fix
  (for users who can't edit the model). Facts in rules need a source in the PR description.
- **Plain language** in everything users see: hobbyists, not engineers.
- **Licence AGPL-3.0-or-later.** Only add dependencies with compatible licences; note them in README.
- **No secrets in the repo.** The app has no AI built in and asks for no API keys (agents bring their own, see PLAN section 6).

## Commands

```sh
cd core && python -m pytest -q                 # engine tests (~8 min; while working, run the test files you touch)
python tools/e2e_smoke.py                      # browser test in headless Edge: every step, then the whole journey at two sizes (pip install playwright)
python tools/e2e_smoke.py --quick              # the step checks only (what CI runs)
python tools/e2e_smoke.py --gemini-review      # + Gemini screenshot review
node tools/pyodide_check.mjs                   # engine in Pyodide under Node (once: npm install --no-save --prefix tools pyodide@0.27.8)
node tools/time_deposit_pyodide.mjs           # detailed strength: time the plastic-per-cube step in Pyodide on a recorded G-code
node tools/make_step_fixture.mjs               # regenerate the STEP test part (once: npm install --no-save --prefix tools replicad-opencascadejs@1.1.0)
node tools/make_step_samples.mjs               # regenerate the samples' STEP versions for the Tools mode (same install)
node tools/check_step_faces.mjs                # STEP face ids: importer vs OpenCascade (once: npm install --no-save --no-package-lock --prefix tools replicad-opencascadejs@1.1.0 occt-import-js@0.0.23)
node tools/check_hollow.mjs                    # STEP hollowing (OpenCascade thick solid / offset): analytic volume and even walls (same install)
python tools/slicer_check.py                   # do installed OrcaSlicer / Bambu Studio / PrusaSlicer apply our 3MF settings?
python tools/ccx_check.py                      # strength maths vs CalculiX, an independent FEA solver (needs gmsh and the ccx program, see the file)
python tools/ccx_heat.py                       # the same for the heat simulation: CalculiX prints the G-code bead by bead (5-20 min a part)
python tools/quick_vs_gcode.py                 # compare quick strength level vs detailed OrcaSlicer G-code on samples/corpus
node tools/time_detailed_pyodide.mjs           # detailed strength: time the whole check in Pyodide at several cube counts (the detailed_voxels cap); "l_bracket quick": the quick check without / with zoom boxes
python tools/orca_profiles.py                  # regenerate the OrcaSlicer profiles local slicing ships with (pinned OrcaSlicer version)
python tools/orca_printers.py                  # regenerate the list of other printers OrcaSlicer knows ("My printer isn't listed")
python tools/make_samples.py                   # regenerate web/samples (needs trimesh, manifold3d)
python tools/make_corpus.py                    # regenerate core/tests/corpus (regression parts, same deps)
python tools/vendor.py vendor                  # download the pinned browser libraries (the Pages build serves them itself)
python -m http.server 8000                     # then open http://localhost:8000/web/
```

Run both pytest and the e2e smoke test before marking a task done if you touched `web/`
or `core/fdmcore/api.py`.

CI (`.github/workflows/`) runs each check only on pull requests that change its files, and not again
on `main` after the merge, to save Actions minutes (they are limited). The browser smoke test (~15 min) doesn't
run by itself at all: add the label `browser-test` to a pull request when it's ready to merge (each push then
re-runs it; remove the label to stop), or start it by hand from the Actions tab ("Run workflow"). So run the
checks locally as above before opening a pull request. Engine tests run on both of the runner's cores (`-n 2`).

## User text (getting ready for other languages)

English only for now, but new text goes in by key, so a translation is one more table later (T-454):

- **Web app:** text lives in `web/messages/en.js` under a key (`<area>.<what>`). Use `t("key", {params})` from
  `web/i18n.js` in scripts and `data-i18n="key"` (or `-placeholder`, `-title`) in `index.html`. Write one whole
  sentence per key with `{name}` placeholders; never glue sentences together from pieces, word order differs
  between languages. Plurals: `{one: "…", other: "…"}` chosen by `params.count`. Numbers, lists and nested
  messages are formatted by `t()` for the language: pass them as parameters, not as text.
- **Code that doesn't show text itself** (pure helpers like `mypresets.js`, later the engine) returns
  `{key, params}` messages; the app calls `t()` on them. Engine texts move the same way when they're touched:
  the result carries `message: {key, params}` beside today's English `detail`, the table for them goes in
  `core/fdmcore/data/messages/`.
- Move old text over when you change a pane anyway; "My printer isn't listed" is the first one and the example.
  `core/tests/test_more_printers.py` checks that every key the page uses is in the table.

## Style

- Match the surrounding code: small functions, docstrings that say *why*, no dead code.
- Python: type hints, numpy vectorised over loops where it matters (Pyodide is ~3× slower).
- JS: plain ES modules, no framework, no build step; pin CDN versions.
- Commit messages: imperative summary line, body explains why.

## Shell gotcha (Windows / Git Bash)

Long inline `python - <<'EOF'` patch scripts sometimes break in the agent shell quoting.
Write the script to a file and run it, or use your editor tool.
