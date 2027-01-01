"""Browser smoke test of the web app (headless Edge/Chrome via Playwright).

    pip install playwright
    python tools/e2e_smoke.py [--quick] [--only TEXT] [--headed] [--browser chrome|chromium] [--gemini-review] [--url URL]

Starts its own static server (or, with --url, uses a published copy such as https://kaengbold.github.io/fdm-dfm-tool/),
drives the app (web/index.html) like a user, and prints one line per check plus every
console error. Screenshots go to ./e2e-output/ (the page as each check left it). Exit code 1 on failure.
--only runs the checks whose name holds TEXT (several: a|b), e.g. to run parts at the same time.
Without --quick it also walks the whole app as one user journey at 1280×720 and 1440×900 (T-581).
With --gemini-review, the Gemini CLI looks at each screenshot for visual problems and writes its notes to
e2e-output/gemini-review.md (it only gets the image, no shell access).
"""

from __future__ import annotations

import argparse
import base64
import functools
import http.server
import re
import socketserver
import sys
import threading
import time
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "e2e-output"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    # Windows' registry maps .mjs to text/plain, and browsers refuse to import a module served
    # that way: the browser slicer (engine-st.mjs) would then always fall back to our own slicer.
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *args):
        pass


def serve() -> int:
    handler = functools.partial(QuietHandler, directory=str(ROOT))
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd.server_address[1]


class Run:
    """One line per check, and a screenshot of the page each check leaves (SharedUi takes it as the page closes)."""

    def __init__(self, ui):
        self.ui = ui
        self.failures: list[str] = []

    def step(self, name: str, fn):
        self.ui.shot = OUT / f"{len(self.failures):02d}_{re.sub(r'[^A-Za-z0-9_-]+', '_', name)[:60]}.png"
        try:
            print(f"PASS {name}: {fn() or ''}")
        except Exception as e:  # noqa: BLE001 - report and continue
            self.failures.append(name)
            print(f"FAIL {name}: {e}")


REVIEW_PROMPT = (
    "Do not run commands or edit files. This is a screenshot of a browser app that analyses 3D-print parts "
    "(a step list on the left, a 3D view of the part on a print bed, a panel on the right). List concrete visual problems only: "
    "cut-off or overlapping elements, unreadable text, broken or misplaced 3D rendering, confusing layout. "
    "Max 5 bullets, or 'No problems.' if it looks fine: @{path}"
)


def gemini_review(binary: str):
    """Ask the Gemini CLI to review each screenshot; it reads the image via @file, nothing else."""
    import subprocess

    notes = []
    for shot in sorted(OUT.glob("*.png")):
        rel = shot.relative_to(ROOT).as_posix()
        try:
            out = subprocess.run(
                [binary, "--model", "gemini-3.8-flash-medium", "-p", REVIEW_PROMPT.format(path=rel)],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=240,
            ).stdout.strip()
        except Exception as e:  # noqa: BLE001
            out = f"(review failed: {e})"
        notes.append(f"## {shot.name}\n\n{out}\n")
        print(f"reviewed {shot.name}")
    (OUT / "gemini-review.md").write_text("# Gemini screenshot review\n\n" + "\n".join(notes), encoding="utf-8")


class SharedUi:
    """The new-UI checks share one browser context, so Pyodide and its packages (tens of MB from the CDN) come from
    the browser cache after the first check instead of downloading again per check, which made later checks time
    out on slow runs. Each page still starts clean: this site's storage is wiped before it is handed out."""

    def __init__(self, browser, site: str):
        self.site = site
        self.ctx = browser.new_context(viewport={"width": 1280, "height": 720}, accept_downloads=True)
        self.shot = None  # where the next closed page's screenshot goes (Run.step sets it)

    def _clean_page(self):
        page = self.ctx.new_page()
        page.goto(f"{self.site}web/samples/loaded_hook.json")
        page.evaluate("""async () => {
          try { localStorage.clear(); sessionStorage.clear(); } catch {}
          for (const db of (await indexedDB.databases?.()) ?? []) await new Promise((r) => { const q = indexedDB.deleteDatabase(db.name); q.onsuccess = q.onerror = q.onblocked = r; });
        }""")
        return page

    def new_page(self, viewport=None, **_):
        page = self._clean_page()
        if viewport:
            page.set_viewport_size(viewport)
        close = page.close

        def shot_and_close(**kw):
            # The check's last view, also when it failed (its finally closes the page).
            if self.shot and not page.is_closed():
                try:
                    page.screenshot(path=str(self.shot), timeout=90_000)
                except Exception as e:  # noqa: BLE001 - a missing picture isn't a failed check
                    print(f"  (no screenshot: {e})")
            close(**kw)

        page.close = shot_and_close
        return page

    def new_context(self, **_):
        return _OneContext(self)

    def close(self):
        self.ctx.close()


class _OneContext:
    """What a check that asks for its own context gets: pages from the shared one; close() closes only its pages."""

    def __init__(self, shared):
        self.shared, self.pages = shared, []

    def new_page(self, **kw):
        page = self.shared.new_page(**kw)
        self.pages.append(page)
        return page

    def close(self):
        for page in self.pages:
            if not page.is_closed():
                page.close()


def _scaled_stl(path: Path, factor: float) -> bytes:
    """A binary STL scaled by ``factor`` (for the wrong-unit check)."""
    import struct

    data = bytearray(path.read_bytes())
    n = struct.unpack_from("<I", data, 80)[0]
    for i in range(n):
        off = 84 + i * 50 + 12
        coords = struct.unpack_from("<9f", data, off)
        struct.pack_into("<9f", data, off, *(c * factor for c in coords))
    return bytes(data)


def check_new_ui(browser, site: str) -> str:
    """The new UI (web/index.html, T-531): Start → Part → a sample lands on Setup with the part shown; a STEP file
    does too; nothing but the format line and Sample parts sits under the drop zone."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        # The first check loads with an empty browser cache: three.js and the other libraries come from the CDN.
        page.wait_for_selector("body[data-ready]", timeout=90_000)
        # Header Help dialog (T-631): opens and closes cleanly.
        page.locator(".app-header").get_by_role("button", name="Help", exact=True).click()
        help_dlg = page.locator("dialog.help-modal")
        help_dlg.wait_for(state="visible")
        assert "How FDM Check works" in help_dlg.inner_text()
        assert "github.com/Kaengbold/fdm-dfm-tool/issues" in (help_dlg.locator("a").get_attribute("href") or "")
        help_dlg.locator(".ui-modal__foot").get_by_role("button", name="Close", exact=True).click()
        help_dlg.wait_for(state="detached")
        fix_btn = page.locator("button[data-role='start-fix']")
        assert fix_btn.is_visible() and fix_btn.is_enabled(), "Fix your broken prints Start card not active"
        page.get_by_role("button", name="Detailed check").click()
        assert page.locator("#step-title").inner_text() == "Part"
        assert page.locator("h1").count() == 1 and page.locator("h1#step-title").count() == 1
        texts = page.locator(".drop-wrap").inner_text().split("\n")
        assert [x for x in texts if x.strip()] == ["Drop your part here", "Choose file", "STL, 3MF, STEP or a saved project", "Sample parts"], texts
        page.get_by_role("button", name="Sample parts").click()
        page.wait_for_selector(".sample-pop")
        page.keyboard.press("Shift+Tab")
        assert page.evaluate("() => document.activeElement === document.querySelector('.sample-pop .sample-card:last-child')"), "Shift+Tab escaped sample dialog"
        page.keyboard.press("Tab")
        assert page.evaluate("() => document.activeElement === document.querySelector('.sample-pop .sample-card:first-child')"), "Tab escaped sample dialog"
        assert page.locator(".sample-card .sample-thumb").count() == 8
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        assert page.evaluate("() => fdmUI.store.get().part.name") == "hook.stl"
        assert page.evaluate("() => fdmUI.services.stage.part !== null"), "part not shown on the stage"
        assert page.locator(".stage-camera").count() == 1
        page.wait_for_function("() => Boolean(fdmUI.store.get().catalog?.printers)", timeout=60_000)
        # A STEP file through the part pill (replace part) → Part → file input.
        page.locator(".part-pill").click()
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "l_bracket.step"))
        page.wait_for_function("() => fdmUI.store.get().part?.name === 'l_bracket.step' && document.getElementById('step-title')?.textContent === 'Setup'",
                               timeout=240_000)
        part = page.evaluate("() => fdmUI.store.get().part")
        assert part["kind"] == "step" and round(part["size"][0]) == 60, part
        # The STEP reader worker (~8 MB OpenCascade) must be torn down right after import (T-646).
        cdp = page.context.new_cdp_session(page)
        try:
            workers = [t["url"] for t in cdp.send("Target.getTargets")["targetInfos"] if t["type"] == "worker"]
        finally:
            cdp.detach()
        assert not any("step-worker.js" in u for u in workers), f"step-worker still running after import: {workers}"
        # Reload and "Continue where you left off" restores the STEP part (T-636).
        before_step = page.evaluate("""async () => {
          await fdmUI.saving.flush();
          const p = fdmUI.services.getPart();
          const r = await fdmUI.services.engine.call('regions');
          return { faces: p.faceIds?.length ?? 0, stepLen: p.stepBytes?.length ?? 0, regions: r.regions.length };
        }""")
        assert before_step["faces"] > 0 and before_step["stepLen"] > 0, before_step
        page.reload()
        page.wait_for_selector("body[data-ready]")
        page.locator(".recent-card", has_text="l_bracket.step").click()
        page.wait_for_function("() => fdmUI.store.get().part?.name === 'l_bracket.step' && document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.services.stage.part !== null",
                               timeout=240_000)
        after_step = page.evaluate("""async () => {
          const p = fdmUI.services.getPart();
          const r = await fdmUI.services.engine.call('regions');
          return { kind: fdmUI.store.get().part.kind, faces: p.faceIds?.length ?? 0, stepLen: p.stepBytes?.length ?? 0, regions: r.regions.length };
        }""")
        assert after_step == {"kind": "step", **before_step}, (before_step, after_step)
        # The kept STEP takes a design change back as STEP (T-637): the stored file and body volume plus an engine
        # edit through stepwrite.js (OpenCascade from the CDN, so it needs the network; skipped offline).
        step_out = page.evaluate("""async () => {
          const p = fdmUI.services.getPart();
          const design = await fdmUI.services.engine.call('design', { up: [0, 0, 1], profile: {} });
          const e = (design.edits ?? []).find((x) => !x.clash && x.mesh);
          if (!e) return { skip: 'no design edit on the bracket' };
          const edit = { ...e, mesh: new Float32Array(new Uint8Array(e.mesh).slice().buffer) };
          if (!(p.stepVolume > 0) || !Array.isArray(p.stepEdits)) return { bad: { volume: p.stepVolume, edits: p.stepEdits } };
          try {
            const { stepWithEdits } = await import('./stepwrite.js');
            const r = await stepWithEdits(p.stepBytes, p.stepVolume, [edit]);
            return { head: new TextDecoder().decode(r.out.slice(0, 13)), size: r.out.length, notes: r.notes.map((n) => n.how) };
          } catch (err) {
            const why = String(err.message ?? err);
            return /fetch|network|load/i.test(why) ? { skip: why } : { error: why };
          }
        }""")
        assert "bad" not in step_out, step_out
        if "skip" in step_out:
            print(f"  (STEP write-back not run: {step_out['skip']})")
        else:
            assert step_out["head"] == "ISO-10303-21;" and step_out["size"] > 1000 and step_out["notes"] != ["skipped"], step_out
        # A broken file: a plain reason and "Try another file", the flow stays on Part.
        page.locator(".part-pill").click()
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "broken.stl", "mimeType": "model/stl", "buffer": b"not a mesh at all"}])
        page.wait_for_selector(".drop-error", timeout=120_000)
        assert page.get_by_role("button", name="Try another file").is_visible()
        assert page.locator("#step-title").inner_text() == "Part"
        # A part drawn in inches (25.4× too small): the unit bar asks, scaling fixes the size, then on to Setup.
        tiny = _scaled_stl(ROOT / "web" / "samples" / "l_bracket.stl", 1 / 25.4)
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "inch_bracket.stl", "mimeType": "model/stl", "buffer": tiny}])
        page.wait_for_selector(".unit-bar", timeout=120_000)
        page.locator(".unit-bar button").first.click()
        page.wait_for_function("() => fdmUI.store.get().part?.name === 'inch_bracket.stl' && document.getElementById('step-title')?.textContent === 'Setup'",
                               timeout=120_000)
        scaled = page.evaluate("() => fdmUI.store.get().part.size")
        assert round(scaled[0]) == 60, scaled
        assert not errors, errors
        return f"sample and STEP land on Setup; STEP size {[round(v) for v in part['size']]} mm; broken file stays on Part; inch part scaled to {round(scaled[0])} mm"
    finally:
        page.close()


def check_new_ui_picker(browser, site: str) -> str:
    """The new UI's hover picker (T-540): a face shows its badge, an inside corner wins near its line, the keyboard
    list finds and picks a hole, and the GPU pick stays fast on a 500k-triangle part."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        page.evaluate("() => fdmUI.go('holds')")
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=120_000)
        box = page.locator(".stage-canvas").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.55, box["y"] + box["height"] * 0.62)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'face'")
        face = page.locator(".pick-badge").inner_text()
        assert face.startswith("Flat face"), face
        # The bracket's inside corner: put the cursor 3 px off its projected middle.
        x, y = page.evaluate("""async () => {
          const THREE = await import('three');
          const p = fdmUI.services.picker, st = fdmUI.services.stage;
          const line = p.data.edges.find((l) => l.kind === 'corner');
          const m = line.meta.midpoint, o = st.part.offset;
          const v = new THREE.Vector3(m[0] + o.x, m[1] + o.y, m[2] + o.z).project(st.camera);
          const r = st.canvas.getBoundingClientRect();
          return [(v.x + 1) / 2 * r.width + r.left + 3, (1 - v.y) / 2 * r.height + r.top];
        }""")
        page.mouse.move(x, y)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'corner'", timeout=5_000)
        corner = page.locator(".pick-badge").inner_text()
        assert corner.startswith("Inside corner"), corner
        page.mouse.move(box["x"] + 5, box["y"] + 5)
        # Keyboard: Tab-able stage, Enter opens the feature list, typing filters, Enter picks.
        page.locator(".stage-canvas").focus()
        page.keyboard.press("Enter")
        page.keyboard.type("hole")
        assert page.locator(".pick-badge").inner_text().endswith("mm hole")
        picked = page.evaluate("""() => new Promise((resolve) => {
          const off = fdmUI.services.picker.on('pick', (h) => { off(); resolve(h.info.kind); });
          document.querySelector('.feature-search').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
        })""")
        assert picked == "hole", picked
        assert page.locator(".feature-search").get_attribute("aria-label")
        page.wait_for_selector(".ui-radial", state="attached")
        page.keyboard.press("Escape")
        page.wait_for_selector(".ui-radial", state="detached")
        assert page.evaluate("() => document.activeElement === document.querySelector('.stage-canvas')"), "Escape did not return focus to canvas"
        # Big part: the pick reads one pixel from the GPU, whatever the triangle count.
        perf = page.evaluate("""async () => {
          const THREE = await import('three');
          const gl0 = fdmUI.services.stage.renderer.getContext();
          const dbg = gl0.getExtension('WEBGL_debug_renderer_info');
          const gpu0 = String(dbg ? gl0.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl0.getParameter(gl0.RENDERER)).toLowerCase();
          // 500k triangles only on a real GPU (that's what is timed); a software renderer gets ~50k, enough to check hits
          // without slowing the browser for the checks after this one.
          const soft = ['swiftshader', 'llvmpipe', 'software'].some((k) => gpu0.includes(k));
          const g = new THREE.IcosahedronGeometry(40, soft ? 50 : 160).toNonIndexed();
          const tris = new Float32Array(g.attributes.position.array), n = tris.length / 9;
          fdmUI.services.stage.showPart(tris);
          const fr = new Uint32Array(n).map((_, i) => i % 64);
          fdmUI.services.picker.setData({ face_regions: new Uint8Array(fr.buffer),
            regions: Array.from({ length: 64 }, (_, i) => ({ id: i, kind: 'curved', area_mm2: 100, centroid: [0, 0, 40] })) });
          const c = fdmUI.services.stage.canvas.getBoundingClientRect();
          const t0 = performance.now();
          let hits = 0;
          for (let i = 0; i < 30; i++) if (fdmUI.services.picker.pickAt(c.left + c.width * (0.4 + i / 150), c.top + c.height * 0.5)) hits++;
          const gl = fdmUI.services.stage.renderer.getContext();
          const info = gl.getExtension('WEBGL_debug_renderer_info');
          const gpu = info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
          return { n, ms: (performance.now() - t0) / 30, hits, gpu };
        }""")
        assert perf["hits"] == 30, perf
        # The pick costs one GPU draw: fast on a real graphics card. CI runners have none (SwiftShader / llvmpipe
        # draw in software, ~75 ms here), so the time limit applies only on real hardware.
        software = any(k in str(perf["gpu"]).lower() for k in ("swiftshader", "llvmpipe", "software"))
        assert software or perf["ms"] < 40, perf
        assert not errors, errors
        where = "software renderer, not timed" if software else "GPU"
        return f"{face}; {corner}; keyboard picked a hole; {perf['n']} triangles: {perf['ms']:.1f} ms per pick ({where})"
    finally:
        page.close()


def check_new_ui_settings(browser, site: str) -> str:
    """The new UI's Settings & calibration hub with the live Python engine (T-533): calibration STL download,
    calibration results pushed to custom_presets and used by api.tolerance, reload persistence into the engine,
    and Back returning to the part intact."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 720}, accept_downloads=True)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.wait_for_function("() => Boolean(fdmUI.services.settings?.isEngineSynced?.())", timeout=240_000)

        # Load a sample part so we can verify "Back to your part" preserves it.
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        assert page.locator(".sample-card .sample-thumb").count() == 8
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)

        # Open Settings -> Calibration tests -> Overhang: download STL + save 65 deg.
        page.locator(".app-header").get_by_role("button", name="Settings & calibration", exact=True).click()
        page.wait_for_selector(".settings-wrap")
        page.locator("#settings-tab-calibration").click()
        page.locator('[data-cal-card="overhang"]').click()
        with page.expect_download(timeout=60_000) as dl_info:
            page.get_by_role("button", name="Download model").click()
        stl_name = dl_info.value.suggested_filename
        stl_size = Path(dl_info.value.path()).stat().st_size
        assert stl_name.endswith(".stl") and stl_size > 1000, (stl_name, stl_size)
        page.locator('.cal-pick[data-pick-value="65"]').click()
        page.get_by_role("button", name="Save result").click()

        # Also enter Fits (snug +0.1 mm, sliding +0.3 mm).
        page.get_by_role("button", name="All calibration tests").click()
        page.locator('[data-cal-card="fit"]').click()
        groups = page.locator(".cal-picker")
        groups.nth(0).locator('[data-pick-value="0.1"]').click()
        groups.nth(1).locator('[data-pick-value="0.3"]').click()
        page.get_by_role("button", name="Save result").click()

        page.get_by_role("button", name="All calibration tests").click()
        page.locator('[data-cal-card="creep"]').click()
        creep_text = page.locator(".cal-detail").inner_text()
        assert "undefined" not in creep_text and "false" not in creep_text, creep_text
        assert "9.19 MPa" in page.locator(".cal-steps + .hint").inner_text()
        with page.expect_download(timeout=60_000) as creep_download:
            page.get_by_role("button", name="Download model").click()
        assert creep_download.value.suggested_filename == "creep_test.stl"
        assert Path(creep_download.value.path()).stat().st_size > 1000
        page.get_by_role("textbox", name="After 1 minute").fill("4")
        page.get_by_role("button", name="Save result").click()
        page.get_by_text("The ×3 target stays", exact=False).wait_for()
        revision = page.evaluate("() => fdmUI.store.revisions().profile")
        page.get_by_role("textbox", name="After 1 hour").fill("4.1")
        page.get_by_role("button", name="Save result").click()
        page.get_by_text("Early estimate.", exact=False).wait_for()
        assert page.evaluate("() => fdmUI.store.revisions().profile") > revision

        # Fit ABS grip from the warping bars on a known plate.
        page.evaluate("""async () => {
          const { settings } = fdmUI.services;
          const data = settings.getData();
          data.mine.printers.my_test_pei = { based_on: "prusa_mk4s", bed_surface: "textured_pei" };
          data.calibrationMaterial = "abs";
          settings.importJson(JSON.stringify(data));
          await settings.syncEngine();
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: "my_test_pei" } });
        }""")
        page.locator('[data-cal-card="warping"]').click()
        warp_text = page.locator(".cal-detail").inner_text()
        assert "undefined" not in warp_text and "false" not in warp_text, warp_text
        page.locator('.cal-pick[data-pick-value="40"]').click()
        page.get_by_role("button", name="Save result").click()
        page.get_by_text("Bed grip calibrated for Textured PEI at 100 °C.").wait_for(timeout=120_000)

        # Confirm the Python engine actually received the measured values and uses them in tolerance().
        page.wait_for_function(
            "() => fdmUI.store.get().catalog.materials.my_cal_pla?.max_overhang_deg === 65",
            timeout=30_000,
        )
        engine_check = page.evaluate("""async () => {
          await fdmUI.services.settings.syncEngine();
          const presets = await fdmUI.services.engine.call("presets");
          const tol = await fdmUI.services.engine.call("tolerance", {
            profile: { printer: "bambu_p1s", material: "my_cal_pla", nozzle: "0.4" },
          });
          const { adhesion } = await fdmUI.services.engine.call("warping", {
            up: [0, 0, 1], profile: { printer: "my_test_pei", material: "my_cal_abs" },
          });
          return { mat: presets.materials.my_cal_pla, grip: presets.materials.my_cal_abs.bed_grip_calibration.none, adhesion, tol };
        }""")
        assert engine_check["mat"]["max_overhang_deg"] == 65, engine_check
        assert engine_check["mat"]["creep_readings"] == [[1, 4], [60, 4.1]], engine_check
        assert engine_check["grip"]["longest_flat_mm"] == 40, engine_check
        assert engine_check["adhesion"]["shear_source"] == "calibrated", engine_check
        assert engine_check["tol"]["measured"] is True, engine_check
        assert abs(engine_check["tol"]["gaps"]["snug"] - 0.1) < 1e-6, engine_check

        # Back to your part returns with hook.stl intact on Setup.
        page.get_by_role("button", name="Back to your part").click()
        assert page.locator("#step-title").inner_text() == "Setup"
        assert page.evaluate("() => fdmUI.store.get().part?.name") == "hook.stl"

        # Reload: engine receives the persisted calibration automatically on boot.
        page.reload()
        page.wait_for_selector("body[data-ready]")
        page.wait_for_function("() => Boolean(fdmUI.services.settings?.isEngineSynced?.())", timeout=240_000)
        reloaded = page.evaluate("""async () => {
          const presets = await fdmUI.services.engine.call("presets");
          return { pla: presets.materials.my_cal_pla, abs: presets.materials.my_cal_abs };
        }""")
        assert reloaded["pla"]["max_overhang_deg"] == 65, reloaded
        assert reloaded["pla"]["creep_readings"] == [[1, 4], [60, 4.1]], reloaded
        assert reloaded["abs"]["bed_grip_calibration"]["none"] == engine_check["grip"], reloaded

        # More thresholds disclosure loads engine expert_settings cleanly.
        page.locator(".app-header").get_by_role("button", name="Settings & calibration", exact=True).click()
        page.wait_for_selector(".settings-wrap")
        page.locator("#settings-tab-active").click()
        page.get_by_role("button", name="More thresholds").click()
        page.wait_for_selector(".expert-row", timeout=30_000)
        assert not errors, errors
        return f"downloaded {stl_name} ({stl_size} B) and creep_test.stl; overhang, fit, creep and bed grip survived reload"
    finally:
        ctx.close()


def check_new_ui_gizmo(browser, site: str) -> str:
    """The new UI's direction gizmo (T-542): Push in / ±Z by one click (a second click flips the sign), a ring drag
    snaps to 15° with the angle shown, arrow keys nudge, Esc cancels."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        # The upright's inner face of the bracket: x = -25, facing +x.
        page.evaluate("""() => { window.cancelled = false;
          window.g = fdmUI.services.openGizmo([-25, 0, 25], [1, 0, 0], { onCancel: () => { window.cancelled = true; } }); }""")
        dirs = lambda: page.evaluate("() => window.g.direction().map((x) => Math.round(x * 1000) / 1000)")
        assert dirs() == [-1, 0, 0], "Push in should point into the face"
        page.get_by_role("button", name="+Z").click()
        assert dirs() == [0, 0, 1]
        page.get_by_role("button", name="+Z").click()
        assert dirs() == [0, 0, -1], "second click should flip to -Z"
        page.get_by_role("button", name="Push in").click()
        pts = page.evaluate("""async () => {
          const THREE = await import('three');
          const ring = window.g._debug.rings[0].holder, st = fdmUI.services.stage;
          ring.updateMatrixWorld(true);
          const r = st.canvas.getBoundingClientRect();
          return [60, 70, 81].map((deg) => { const a = deg * Math.PI / 180;
            const v = new THREE.Vector3(Math.cos(a), Math.sin(a), 0).applyMatrix4(ring.matrixWorld).project(st.camera);
            return [(v.x + 1) / 2 * r.width + r.left, (1 - v.y) / 2 * r.height + r.top]; });
        }""")
        page.mouse.move(*pts[0])
        page.mouse.down()
        page.mouse.move(*pts[1], steps=3)
        page.mouse.move(*pts[2], steps=3)
        label = page.locator(".gizmo-angle").inner_text()
        tilts = page.evaluate("() => window.g._debug.tilts")
        page.mouse.up()
        assert label == "15°" and tilts == [15, 0], (label, tilts)
        page.keyboard.press("ArrowUp")
        assert page.evaluate("() => window.g._debug.tilts") == [15, 15]
        page.keyboard.press("Escape")
        assert page.locator(".gizmo-row").count() == 0 and page.evaluate("() => window.cancelled"), "Esc didn't cancel"
        assert not errors, errors
        return f"push into the face, ±Z flips, ring drag snapped to {label}, arrow key nudged 15°, Esc cancelled"
    finally:
        page.close()


def check_new_ui_holds(browser, site: str) -> str:
    """The new UI's Holds step (T-541): click a face → radial menu → hold; click the inside corner → hold the corner;
    the holds map to the strength engine's format; "No loads" warns for Balanced and switching to Fast jumps on."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        page.evaluate("() => fdmUI.go('holds')")
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=120_000)
        assert page.get_by_role("button", name="Next").is_disabled(), "Next without a hold"
        box = page.locator(".stage-canvas").bounding_box()
        x, y = box["x"] + box["width"] * 0.55, box["y"] + box["height"] * 0.62
        page.mouse.move(x, y)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'face'")
        page.mouse.click(x, y)
        page.wait_for_selector(".ui-radial", state="attached")
        page.get_by_role("menuitem", name="Hold this face").click()
        # The inside corner: 3 px off its projected middle, then click.
        cx, cy = page.evaluate("""() => {
          const p = fdmUI.services.picker, line = p.data.edges.find((l) => l.kind === 'corner');
          const c = p.toClient(line.meta.midpoint);
          return [c.x + 3, c.y];
        }""")
        page.mouse.move(cx, cy)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'corner'", timeout=5_000)
        page.mouse.click(cx, cy)
        page.wait_for_selector(".ui-radial", state="attached")
        page.get_by_role("menuitem", name="Hold inside corner").click()
        holds = page.evaluate("() => fdmUI.store.get().holds.map((h) => [h.kind, h.type])")
        assert holds == [["face", "clamped"], ["corner", "clamped"]], holds
        assert page.locator(".hold-marker").count() == 2
        assert page.get_by_role("button", name="Next").is_enabled()
        loads = page.evaluate("""async () => { const m = await import('./steps/holds.js');
          return fdmUI.store.get().holds.map(m.holdLoad); }""")
        assert loads[0]["kind"] == "fixed" and "region" in loads[0] and loads[1]["edge_kind"] == "concave", loads
        # Undo removes the last hold.
        page.keyboard.press("Control+z")
        assert page.evaluate("() => fdmUI.store.get().holds.length") == 1
        # "It carries nothing" with Balanced asks first, then skips to Analyse; the goal stays (T-772).
        page.get_by_role("button", name="It carries nothing, skip this").click()
        assert "Your goal stays the same" in page.locator("dialog.ui-modal").inner_text()
        page.get_by_role("button", name="Skip the strength check").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Analyse'")
        assert page.evaluate("() => [fdmUI.store.get().goal, fdmUI.store.get().noLoads]") == ["balanced", True]
        assert not errors, errors
        return "face and inside-corner holds with markers; engine format ok; undo; skipping warns and keeps the goal"
    finally:
        page.close()


def check_new_ui_loads(browser, site: str) -> str:
    """The new UI's Loads and Load details steps (T-543): a load in N (Enter), one in MPa (× face area), MPa off on an
    inside corner, then Load details' three questions and on to Analyse with the loads in the engine's format."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        page.evaluate("() => { fdmUI.store.set({ holds: [{ id: 'h1', region: 0, type: 'screw', name: 'Screw hole', kind: 'hole' }] }); fdmUI.go('loads'); }")
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=120_000)
        assert page.get_by_role("button", name="Next").is_disabled(), "Next without a load"
        box = page.locator(".stage-canvas").bounding_box()

        def click_at(fx, fy):
            x, y = box["x"] + box["width"] * fx, box["y"] + box["height"] * fy
            page.mouse.move(x, y)
            page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'face'")
            page.mouse.click(x, y)
            page.wait_for_selector(".ui-pop")

        click_at(0.36, 0.42)  # the upright's face
        reached_gizmo = False
        for _ in range(12):
            page.keyboard.press("Tab")
            if page.evaluate("() => Boolean(document.activeElement?.closest('.gizmo-row'))"):
                reached_gizmo = True
                break
        assert reached_gizmo, "Tab never reached .gizmo-row from force popover"
        wrapped_pop = False
        for _ in range(12):
            page.keyboard.press("Tab")
            if page.evaluate("() => document.activeElement === document.querySelector('.ui-pop input')"):
                wrapped_pop = True
                break
        assert wrapped_pop, "Tab did not wrap from .gizmo-row back to force input"
        page.keyboard.type("50")
        assert "kg of weight" in page.locator(".ui-pop .ui-num__hint").inner_text()
        page.keyboard.press("Enter")
        page.wait_for_selector(".ui-pop", state="detached")
        click_at(0.55, 0.62)  # the base's top face
        page.locator(".ui-pop [role=radio]", has_text="MPa").click()
        page.locator(".ui-pop input").fill("0.5")
        assert "N total" in page.locator(".ui-pop .ui-num__hint").inner_text() and "MPa" in page.locator(".ui-pop .ui-num__hint").inner_text()
        page.get_by_role("button", name="OK").click()
        page.wait_for_selector(".ui-pop", state="detached")
        loads = page.evaluate("() => fdmUI.store.get().loads.map((l) => [Math.round(l.newtons), l.unit])")
        assert loads[0] == [50, "N"] and loads[1][1] == "MPa" and loads[1][0] > 500, loads
        assert page.locator(".load-label").count() == 2
        # MPa needs a face: on the inside corner it says so.
        cx, cy = page.evaluate("""async () => { const THREE = await import('three'); const p = fdmUI.services.picker, st = fdmUI.services.stage;
          const m = p.data.edges.find((l) => l.kind === 'corner').meta.midpoint, o = st.part.offset;
          const v = new THREE.Vector3(m[0] + o.x, m[1] + o.y, m[2] + o.z).project(st.camera); const r = st.canvas.getBoundingClientRect();
          return [(v.x + 1) / 2 * r.width + r.left + 3, (1 - v.y) / 2 * r.height + r.top]; }""")
        page.mouse.move(cx, cy)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'corner'", timeout=5_000)
        page.mouse.click(cx, cy)
        page.wait_for_selector(".ui-pop")
        page.locator(".ui-pop [role=radio]", has_text="MPa").click()
        assert "Pick a face" in page.locator(".ui-pop .ui-num__hint").inner_text()
        page.keyboard.press("Escape")
        page.wait_for_selector(".ui-pop", state="detached")
        assert page.locator(".gizmo-row").count() == 0
        page.get_by_role("button", name="Next").click()
        assert page.locator("#step-title").inner_text() == "Load details"
        page.get_by_role("radio", name="All the time").click()
        page.get_by_role("button", name="Yes").first.click()
        page.get_by_role("button", name="Next").click()
        assert page.locator("#step-title").inner_text() == "Analyse"
        args = page.evaluate("async () => { const m = await import('./steps/args.js'); const a = m.optimizeArgs(fdmUI.store.get()); return [a.profile.constant_load, a.loads.map((l) => l.kind)]; }")
        assert args == [True, ["fixed", "force", "force"]], args
        assert not errors, errors
        return "50 N by Enter, 0.5 MPa × face area, MPa off on a corner, Esc cancels; Load details → Analyse with engine loads"
    finally:
        page.close()


def check_new_ui_analyse(browser, site: str) -> str:
    """The new UI's Analyse step (T-550): depth cards with estimates, a Quality run lands on Options with a result,
    a changed input marks it stale (Next waits), and a long run shows its stages. T-552: Stop & show best so far comes
    on with the first partial result and lands on Options with those options ("Stopped early" + Continue); Continue
    runs again, which Cancel stops, leaving a working engine; a spent time budget says "Search ended early"."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        assert page.locator(".sample-card .sample-thumb").count() == 8
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'quality' }); fdmUI.go('analyse'); }")
        page.wait_for_function("() => [...document.querySelectorAll('.ui-cards__meta')].filter((e) => e.textContent.trim()).length >= 2", timeout=60_000)
        assert page.get_by_role("radio", name=re.compile("Complete")).count() == 0, "Complete shown for Quality"
        assert page.locator(".panel-foot").get_by_role("button", name="Start optimization").is_enabled(), "Start isn't in the foot"
        assert page.get_by_role("button", name="Next").count() == 0, "Next before a run"
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'", timeout=240_000)
        res = page.evaluate("() => { const r = fdmUI.store.result('optimize'); return [r.goal, r.options.length]; }")
        assert res[0] == "quality" and res[1] >= 1, res
        # A changed input: the result goes stale and Analyse waits for a new run.
        page.evaluate("""async () => {
          const reg = (await fdmUI.services.engine.call('regions')).regions;
          const back = reg.reduce((a, r) => (r.normal[1] < a.normal[1] ? r : a)).id;
          const top = reg.filter((r) => r.normal[2] > 0.99).reduce((a, r) => (r.area_mm2 > a.area_mm2 ? r : a)).id;
          await fdmUI.services.engine.call('set_expert', { values: { 'analysis.strength_voxels': 2500 } });
          fdmUI.store.set({ goal: 'balanced', depth: 'extended', holds: [{ region: back, type: 'clamped' }], loads: [{ region: top, newtons: 49, direction: [0, 0, -1] }] });
          fdmUI.go('analyse'); }""")
        assert page.evaluate("() => fdmUI.store.isStale('optimize')") and page.locator(".analyse-stale").count() == 1
        assert page.get_by_role("button", name="Next").count() == 0, "Next with a stale result"
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_selector(".ui-progress")
        stages = page.locator(".ui-progress__stages li").count()
        stop = page.get_by_role("button", name="Stop & show best so far")
        assert stop.is_disabled(), "Stop before any option"
        page.wait_for_function("() => !document.querySelector('.ui-progress__foot .ui-btn--secondary')?.disabled", timeout=300_000)
        stop.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'", timeout=30_000)
        got = page.evaluate("() => { const r = fdmUI.store.result('optimize'); return [r.stopped, r.partial, r.options.length, fdmUI.store.isStale('optimize')]; }")
        assert got[0] and got[1] and got[2] >= 1 and not got[3], got
        assert page.locator(".options-cols .ui-col").count() == got[2]
        assert "Stopped early" in page.locator(".options-banner").inner_text()
        page.get_by_role("button", name="Continue the search").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Analyse'")
        page.wait_for_selector(".ui-progress")
        page.get_by_role("button", name="Cancel").click()
        page.wait_for_selector(".ui-progress", state="detached")
        assert page.locator("#step-title").inner_text() == "Analyse"
        ok = page.evaluate("async () => (await fdmUI.services.engine.call('estimate_runtime', { depth: 'fast' })).seconds > 0")
        assert ok, "engine not usable after Cancel"
        assert page.evaluate("() => fdmUI.store.result('optimize').stopped"), "Cancel lost the kept result"
        # A spent time budget: the engine picks from what it checked, Options says so.
        page.evaluate("""async () => {
          const s = fdmUI.store.get();
          const r = await fdmUI.services.engine.call('optimize', { goal: 'balanced', depth: 'extended', profile: { printer: 'bambu_p1s' },
            loads: null, budget_s: 0 });
          fdmUI.store.setResult('optimize', r, fdmUI.store.deps('model', 'profile', 'goal', 'environment', 'loads', 'depth'));
          fdmUI.go('options'); }""")
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'")
        banner = page.locator(".options-banner").inner_text()
        assert "Search ended early" in banner and "Continue the search" in banner, banner
        assert not errors, errors
        return (f"Quality run → Options ({res[1]} option); stale after a change, Next waits; {stages} stages shown; "
                f"Stop showed {got[2]} best so far, Continue, Cancel left a working engine; budget ended early")
    finally:
        page.close()


def show_comparison_row(page, key: str):
    """Open the shared settings when a check needs a collapsed row."""
    row = page.locator(f'.ui-col__cell[data-row="{key}"]')
    if not row.count():
        page.locator(".options-shared").get_by_role("button", name="Show", exact=True).click()
    return row


def check_new_ui_custom(browser, site: str) -> str:
    """The Custom analysis (T-659): the fourth card opens a dialog filled with what Complete would use; changed values
    are kept for the part (Change them shows them, Back to the defaults refills, Cancel keeps the saved ones) and the
    run uses them (orientations, target, layer height)."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""async () => {
          const e = fdmUI.services.engine;
          await e.call('set_expert', { values: { 'analysis.strength_voxels': 2500 } });
          const reg = (await e.call('regions')).regions;
          const back = reg.reduce((a, r) => (r.normal[1] < a.normal[1] ? r : a)).id;
          const top = reg.filter((r) => r.normal[2] > 0.99).reduce((a, r) => (r.area_mm2 > a.area_mm2 ? r : a)).id;
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s', material: 'pla' }, goal: 'balanced',
            holds: [{ region: back, type: 'clamped' }], loads: [{ region: top, newtons: 49, direction: [0, 0, -1] }] });
          fdmUI.go('analyse'); }""")
        page.get_by_role("radio", name=re.compile("^Custom")).click()
        dialog = page.locator("[data-role=custom-dialog]")
        dialog.wait_for(state="visible", timeout=60_000)
        poses = dialog.get_by_label("Orientations to compare", exact=True)
        assert poses.input_value() == "6", poses.input_value()
        assert dialog.get_by_label("Strength target (×)").input_value() == "3"
        assert dialog.get_by_label("Strength simulation detail (cubes)").input_value() == "2500"
        poses.fill("2")
        dialog.get_by_label("Strength target (×)").fill("4.5")
        dialog.get_by_label("Layer heights to try (mm)").fill("0.28")
        dialog.get_by_label("Print time", exact=True).fill("2")
        page.screenshot(path=str(OUT / "custom_dialog_1280x720.png"))
        page.get_by_role("button", name="Use these settings").click()
        page.wait_for_selector("[data-role=custom-dialog]", state="detached")
        saved = page.evaluate("async () => { const s = fdmUI.store.get(); const a = (await import('./steps/args.js')).optimizeArgs(s); return [s.depth, s.custom, a.depth, a.custom, a.weights]; }")
        assert saved[0] == "custom" and saved[1]["poses"] == 2 and saved[1]["target"] == 4.5, saved
        assert saved[2] == "complete" and saved[3]["poses"] == 2 and saved[3]["layer_heights"] == [0.28] and saved[4]["time"] == 2, saved
        assert "Your own settings for this part" in page.locator(".panel-body").inner_text()
        page.locator("[data-role=custom-edit]").click()
        dialog.wait_for(state="visible", timeout=60_000)
        assert dialog.get_by_label("Orientations to compare", exact=True).input_value() == "2"
        dialog.get_by_role("button", name="Back to the defaults").click()
        assert dialog.get_by_label("Orientations to compare", exact=True).input_value() == "6"
        page.get_by_role("button", name="Cancel").click()
        assert page.evaluate("() => fdmUI.store.get().custom.poses") == 2
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'", timeout=300_000)
        r = page.evaluate("() => { const r = fdmUI.store.result('optimize'); return [r.options.map((o) => [o.layer_height, o.target]), new Set(r.more.map((o) => o.up.join())).size]; }")
        assert all(lh == 0.28 and target == 4.5 for lh, target in r[0]), r
        assert r[1] <= 2, r
        assert not errors, errors
        return f"dialog opened at Complete's values (6 orientations, ×3, 2500 cubes); custom 2 orientations, ×4.5, 0.28 mm kept and used: {r[0]}"
    finally:
        page.close()


def check_new_ui_options(browser, site: str) -> str:
    """The new UI's Options step (T-551): aligned columns from a real optimizer run; pin PLA, re-optimize, every new
    column uses PLA; an option below the target warns before it can be used. T-553: walls edited inside a column
    become a chip, that column needs a re-check (no Use), Esc cancels an edit, and re-optimize uses the value."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        assert page.locator(".sample-card .sample-thumb").count() == 8
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""async () => {
          const e = fdmUI.services.engine;
          await e.call('set_expert', { values: { 'analysis.strength_voxels': 2500 } });
          const reg = (await e.call('regions')).regions;
          const back = reg.reduce((a, r) => (r.normal[1] < a.normal[1] ? r : a)).id;
          const top = reg.filter((r) => r.normal[2] > 0.99).reduce((a, r) => (r.area_mm2 > a.area_mm2 ? r : a)).id;
          // 20 N: enough that strength matters, light enough that several PLA options still meet the target once the
          // hook's sharp inside corners count (T-723); this check is about editing columns, not about the numbers.
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'balanced', depth: 'fast',
            holds: [{ region: back, type: 'clamped' }], loads: [{ region: top, newtons: 20, direction: [0, 0, -1] }] });
          const m = await import('./steps/args.js');
          const deps = fdmUI.store.deps('model', 'profile', 'goal', 'environment', 'loads', 'depth');
          fdmUI.store.setResult('optimize', await e.call('optimize', m.optimizeArgs(fdmUI.store.get())), deps);
          fdmUI.go('options'); }""")
        page.wait_for_selector(".ui-col")
        n = page.locator(".ui-col").count()
        assert n >= 2, f"{n} columns"
        page.set_viewport_size({"width": 1920, "height": 1080})
        assert page.evaluate("""() => {
          const stage = document.querySelector('.stage').getBoundingClientRect();
          const panel = document.querySelector('.compare .panel-body');
          return Math.abs(stage.right - panel.getBoundingClientRect().left) < 1
            && panel.scrollHeight <= panel.clientHeight && panel.scrollWidth <= panel.clientWidth;
        }"""), "The Options comparison should sit beside the stage without scrolling at 1920×1080"
        assert page.get_by_role("button", name="Lock these settings", exact=True).count() == n
        assert page.get_by_role("button", name="Use this option", exact=True).count() == n
        page.screenshot(path=str(OUT / "options_1920x1080.png"))
        theme = page.locator(".app-header").get_by_role("button", name="Dark theme")
        theme.click()
        page.screenshot(path=str(OUT / "options_dark_1920x1080.png"), animations="disabled")
        theme.click()
        page.set_viewport_size({"width": 1280, "height": 720})
        shared = page.locator(".options-shared")
        assert "Same for all:" in shared.inner_text()
        before = page.locator(".ui-col").first.locator(".ui-col__cell").count()
        shared.get_by_role("button", name="Show", exact=True).click()
        assert page.locator(".ui-col").first.locator(".ui-col__cell").count() > before
        assert page.evaluate("""() => {
          const columns = [...document.querySelectorAll('.ui-col')];
          const rows = columns.map((col) => [...col.querySelectorAll('.ui-col__cell')]
            .map((cell) => cell.getBoundingClientRect().top).join(','));
          return rows.every((row) => row === rows[0]);
        }"""), "Comparison rows are misaligned"
        shared.get_by_role("button", name="Hide", exact=True).click()
        assert page.locator(".ui-col").first.locator(".ui-col__cell").count() == before
        # T-658: at most 3 in front; More options lists every candidate in a side panel, with filters and a sort.
        assert n <= 3, f"{n} columns in front"
        total = page.evaluate("() => fdmUI.store.result('optimize').more.length")
        more_btn = page.get_by_role("button", name=f"More options ({total})")
        if total > n:
            more_btn.click()
            panel = page.locator("[data-role=more-options]")
            panel.wait_for(state="visible", timeout=10_000)
            shown = panel.locator(".more-row").count()
            assert shown >= n and f"of {total} options" in panel.inner_text()
            panel.get_by_role("radio", name="Time").click()
            assert panel.get_by_role("radio", name="Time").get_attribute("aria-checked") == "true"
            panel.get_by_role("button", name="Also below the target").click()
            assert panel.locator(".more-row").count() >= shown
            panel.get_by_role("button", name="Clear filters").click()
            page.screenshot(path=str(OUT / "options_more_1280x720.png"))
            panel.get_by_role("button", name="Close").click()
            page.wait_for_selector("[data-role=more-options]", state="detached", timeout=10_000)
        else:
            assert more_btn.count() == 0
        mats = page.evaluate("() => fdmUI.store.result('optimize').options.map((o) => o.material)")
        i = mats.index("pla") if "pla" in mats else 0
        cell = show_comparison_row(page, "material").nth(i)
        cell.get_by_role("button", name=re.compile("^Change Material")).click()
        cell.get_by_role("button", name="Material", exact=True).click()
        assert cell.get_by_role("listbox", name="Material").is_visible()
        page.keyboard.press("Escape")
        cell.get_by_role("button", name="Cancel", exact=True).click()
        assert cell.get_by_role("button", name=re.compile("^Change Material")).is_visible()
        cell.hover()
        cell.locator(".ui-col__pin").click()
        assert "Material:" in page.locator(".ui-constraints").inner_text()
        pinned = page.evaluate("() => fdmUI.store.get().constraints.material")
        page.get_by_role("button", name="Re-optimize with my choices").click()
        page.wait_for_function("(m) => fdmUI.store.result('optimize').options.every((o) => o.material === m)", arg=pinned, timeout=180_000)
        after = page.evaluate("() => fdmUI.store.result('optimize').options.map((o) => o.material)")
        # Edit walls in the last column: a chip, the column needs a re-check; re-optimize uses the value.
        col = page.locator(".ui-col").last
        walls_now = page.evaluate("() => fdmUI.store.result('optimize').options.at(-1).walls")
        want = 6 if walls_now != 6 else 5
        show_comparison_row(page, "walls")
        col.get_by_role("button", name=re.compile("^Change Walls")).click()
        page.keyboard.press("Escape")
        assert col.locator(".ui-col__cell.is-editing").count() == 0, "Esc didn't cancel"
        col.get_by_role("button", name=re.compile("^Change Walls")).click()
        field = col.locator(".ui-col__cell.is-editing input")
        field.fill(str(want))
        field.press("Enter")
        assert page.evaluate("() => fdmUI.store.get().constraints.walls") == want
        assert f"Walls: {want}" in page.locator(".ui-constraints").inner_text()
        assert "Needs a re-check" in col.inner_text() and col.get_by_role("button", name="Use this option").count() == 0
        assert col.locator(".ui-col__value.is-edited").inner_text() == str(want)
        assert page.locator(".ui-col").first.get_by_role("button", name="Use this option").count() == 1, f"other columns stay usable ({page.locator('.ui-col').count()} columns, {after})"
        page.get_by_role("button", name="Re-optimize with my choices").click()
        page.wait_for_function("(w) => fdmUI.store.result('optimize').options.every((o) => o.walls === w)", arg=want, timeout=180_000)
        assert page.locator(".ui-col__value.is-edited").count() == 0 and "Needs a re-check" not in page.locator(".options-cols").inner_text()
        # Below the target: a clear warning first, and the warning travels with the option.
        page.evaluate("() => { const r = fdmUI.store.result('optimize'); r.options[0] = { ...r.options[0], meets_target: false, safety: 1.2, target: 3 }; fdmUI.services.rerender(); }")
        page.get_by_role("button", name="Use this option").first.click()
        assert "Below the strength target" in page.locator("dialog.ui-modal").inner_text()
        page.get_by_role("button", name="Use it anyway").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Simulation'")
        assert page.evaluate("() => fdmUI.store.get().option.warning") == "below_target"
        # Using a row from More options works like a card.
        if page.evaluate("() => fdmUI.store.result('optimize').more.filter((o) => o.meets_target !== false).length") > 1:
            page.evaluate("() => fdmUI.go('options')")
            page.get_by_role("button", name=re.compile(r"^More options \(")).click()
            row = page.locator("[data-role=more-options] .more-row").nth(1)
            row.get_by_role("button", name="Use this").click()
            page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Simulation'")
            assert page.evaluate("() => { const o = fdmUI.store.get().option; return Boolean(o && o.settings && o.more === undefined); }")
        assert not errors, errors
        return f"{n} aligned columns, {total} under More options; pinned {pinned}, re-optimized: {after}; walls edited to {want} in a column, re-optimized with it; below-target warns and is carried"
    finally:
        page.close()


def check_new_ui_simulation(browser, site: str) -> str:
    """The new UI's Simulation step (T-560): the chosen option is sliced in the background (browser OrcaSlicer when
    it's there, else our own slicer, said so), Run simulations gives the status lines, the overlay switch shows heat,
    warping (true size and exaggerated), internal stress and overhangs, Next names the problems, leaving clears the view."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        assert page.locator(".sample-card .sample-thumb").count() == 8
        page.wait_for_function("() => document.querySelectorAll('.sample-thumb.is-loading').length === 0", timeout=30_000)
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => {
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1,
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
              walls: 3, top: 4, bottom: 3, infill: 0.15, safety: 2.4, target: 2,
              settings: { wall_loops: '3', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('sim'); }""")
        assert "Flat · PLA · 0.4 mm · 3 walls · 15 % infill" in page.locator(".sim-setup").inner_text().replace("\u00a0", " ")
        assert page.get_by_role("button", name="Next").count() == 1, "Next before a run (skipping is allowed)"
        page.wait_for_function("() => !/Slicing|Getting ready/.test(document.querySelector('.sim-slice__text')?.textContent ?? 'Slicing')", timeout=180_000)
        sliced = page.locator(".sim-slice__text").inner_text()
        page.get_by_role("button", name="Run simulations").click()
        page.wait_for_selector(".sim-status", timeout=300_000)
        status = page.locator(".sim-status").inner_text().replace("\n", " ")
        basis = page.locator(".sim-status + .ui-hint").inner_text()
        if "OrcaSlicer in" in sliced:
            assert "G-code from OrcaSlicer" in basis, basis
        seen = []
        for name in ("Heat", "Warping", "Internal stress", "Overhangs"):
            page.locator(".sim-views").get_by_role("radio", name=name).click()
            seen.append(page.evaluate("() => Boolean(fdmUI.services.stage.field)"))
            if name == "Heat" and "OrcaSlicer in" not in sliced:
                assert "without G-code" in page.locator(".sim-legend").inner_text()
            if name == "Warping":
                page.locator(".sim-views").get_by_role("radio", name="Exaggerated").click()
                assert "exaggerated" in page.locator(".sim-legend").inner_text()
            if name == "Overhangs":
                assert "undersides" in page.locator(".sim-legend").inner_text()
                assert page.evaluate("() => fdmUI.services.stage.camera.position.z < 0")
        assert seen == [False, True, True, False], seen
        painted = page.evaluate("() => { const c = fdmUI.services.stage.part.geo.attributes.color.array; return new Set(Array.from(c.slice(0, 30000), (v) => v.toFixed(2))).size > 3; }")
        nxt = page.locator(".panel-foot .ui-btn--primary").inner_text()
        assert re.match(r"Review \d+ problems?|Continue to Done", nxt), nxt
        page.locator(".panel-foot .ui-btn--primary").click()
        assert page.evaluate("() => fdmUI.services.stage.field === null || fdmUI.services.stage.field === undefined")
        assert not errors, errors
        return f"{sliced} {status}; overlays shown (overhang paint: {painted}); footer '{nxt}', leaving cleared the view"
    finally:
        page.close()


def check_new_ui_strength_sim(browser, site: str) -> str:
    """The detailed strength check in the Simulation step (T-721): the loaded hook project with its held face and
    load, the hook's OrcaSlicer G-code picked as "Have a sliced file?", Run simulations. The status list has a
    Strength line, and the panel shows the quick estimate beside the detailed safety (the heat model isn't tuned
    in a fresh browser, so it says why there is no complete number)."""
    import gzip

    page = browser.new_page(viewport={"width": 1280, "height": 800})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "web" / "samples" / "loaded_hook.json"))
        page.wait_for_function("() => fdmUI.store.get().part?.name === 'hook.stl' && fdmUI.store.get().catalog?.printers", timeout=240_000)
        assert page.evaluate("() => (fdmUI.store.get().holds ?? []).length + (fdmUI.store.get().loads ?? []).length") >= 2
        # The option the hook's G-code was sliced for (core/tests/test_gcode.py): on its side, two walls.
        quick = page.evaluate("""async () => {
          const up = [1, 0, 0];
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'balanced', optimized: 1 });
          const st = await fdmUI.services.engine.call('strength', { up, profile: { printer: 'bambu_p1s', material: 'pla', nozzle: '0.4' },
            loads: [{ region: 2, kind: 'fixed' }, { region: 5, kind: 'force', kg: 2, direction: [0, 0, -1] }], walls: 2, infill: 0.15, top: 4, bottom: 3 });
          fdmUI.store.set({ option: { up, orientation: 'On its side', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
            walls: 2, top: 4, bottom: 3, infill: 0.15, safety: st.safety_factor, target: 3,
            settings: { wall_loops: '2', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('sim');
          return st.safety_factor; }""")
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Simulation'")
        gcode = gzip.decompress((ROOT / "core" / "tests" / "gcode" / "quick_vs_gcode_hook_w2.gcode.gz").read_bytes())
        page.set_input_files(".sim-slice input[type=file]", files=[{"name": "hook.gcode", "mimeType": "text/plain", "buffer": gcode}])
        page.wait_for_selector("text=Using your sliced file hook.gcode")
        page.get_by_role("button", name="Run simulations").click()
        page.wait_for_selector(".strength-sim", timeout=900_000)
        status = page.locator(".sim-status").inner_text().replace("\n", " ")
        assert "Strength" in status and "as sliced" in status, status
        box = page.locator(".strength-sim")
        assert box.locator(".drop-error").count() == 0, box.inner_text()
        cells = box.locator(".strength-sim__cell b").all_inner_texts()
        assert len(cells) >= 2 and all(re.fullmatch(r"\d+\.\d", c) for c in cells), cells
        assert abs(float(cells[0]) - quick) < 0.06, (cells, quick)
        text = box.inner_text()
        assert "Quick estimate" in text and "Detailed" in text, text
        if len(cells) == 2:
            assert "tune" in text.lower() or "sag" in text.lower(), text  # why there is no complete number
        page.screenshot(path=str(OUT / "new-ui-strength-sim.png"))
        # The Bending view (T-724): the part bends as the load grows, exaggerated with a label, the weak spot boxed.
        page.locator(".sim-views").get_by_role("radio", name="Bending").click()
        page.wait_for_timeout(500)
        assert not errors, errors
        page.wait_for_selector(".sim-legend >> text=Bending", timeout=10_000)
        shown = page.locator(".sim-legend").inner_text()
        assert re.search(r"Bending (shown ×\d+|at true size)", shown) and "Load:" in shown, shown
        sample = "() => { const a = fdmUI.services.stage.field.mesh.geometry.attributes.position.array; let s = 0; for (let i = 0; i < a.length; i += 97) s += a[i]; return s; }"
        page.wait_for_function("() => Boolean(fdmUI.services.stage.field?.disp && fdmUI.services.stage.marker)")
        frames = []
        for _ in range(4):
            frames.append(page.evaluate(sample))
            page.wait_for_timeout(350)
        assert len({round(f, 3) for f in frames}) > 1, frames  # it moves
        page.screenshot(path=str(OUT / "new-ui-strength-bend.png"))
        page.locator(".sim-views").get_by_role("radio", name="Normal").click()
        assert page.evaluate("() => !fdmUI.services.stage.field && !fdmUI.services.stage.marker")
        assert not errors, errors
        times = re.search(r"Bending (shown ×\d+|at true size)", shown)[1]
        return (f"hook: quick {cells[0]}, detailed {cells[1]}" + (f", complete {cells[2]}" if len(cells) > 2 else "")
                + f"; status '{status[-60:]}'; bending {times}, animates")
    finally:
        page.close()


def check_new_ui_heat(browser, site: str) -> str:
    """The heat model in the new UI's Simulation step (T-478): a real OrcaSlicer G-code of the test fixture, picked as
    "Have a sliced file?", goes through Run simulations. The status list has the cooling plan, its summary counts the
    spots fixed, the window map turns red spots green between As sliced and With the plan, a clicked spot says why,
    the layer slider cuts the view, "Optimize my G-code directly" downloads a checked copy, and another view clears it."""
    import gzip

    fixture = ROOT / "core" / "tests" / "gcode"
    OUT.mkdir(exist_ok=True)
    gcode = OUT / "heat_fixture.gcode"
    gcode.write_bytes(gzip.decompress((fixture / "orca.gcode.gz").read_bytes()))
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        # From the checkout, not fetched: a published site (--url) has no test files.
        page.evaluate("""async (b64) => {
          const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
          await fdmUI.services.loadPart('part.stl', bytes); }""", base64.b64encode((fixture / "part.stl").read_bytes()).decode())
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => {
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, noLoads: true,
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, infill: 0.15 } });
          fdmUI.go('sim'); }""")
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Simulation'")
        page.set_input_files(".sim-slice input[type=file]", str(gcode))
        page.wait_for_selector("text=Using your sliced file heat_fixture.gcode")
        page.get_by_role("button", name="Run simulations").click()
        page.wait_for_selector(".heat-summary", timeout=600_000)
        status = page.locator(".sim-status").inner_text()
        outside = re.search(r"(\d+) spots outside their window, (\d+) with the plan", status)
        assert "Cooling plan" in status and outside and int(outside[1]) > int(outside[2]), status
        assert re.search(r"would lift about [\d.]+\s+mm \([\d.]+–[\d.]+\s+mm\)", page.locator("aside.panel").inner_text())
        summary = page.locator(".heat-summary").inner_text()
        hot_spots = re.search(r"Too hot: (\d+) spots before, (\d+) after", summary)
        assert hot_spots and int(hot_spots[1]) > int(hot_spots[2]) and "Rough" in summary, summary
        assert "typical temperature at the next layer:" in summary and "typical layer bonding:" in summary, summary
        assert "uncertain material and printing data" in summary, summary
        page.locator(".sim-views").get_by_role("radio", name="Heat").click()
        page.wait_for_selector(".heat-slider")
        # The sliced paths stand in for the part (T-587); the plan leaves fewer red beads (instance colours).
        assert page.evaluate("() => fdmUI.services.heatView.paths.mesh.count > 1000 && !fdmUI.services.stage.part.group.visible")
        # The replay comes first (T-588): what we found (the hot pin's layers) and what we change, then a jump to a layer.
        story = page.locator("aside.panel").inner_text()
        assert "1 · Watch it print" in story and "2 · What we found" in story and "3 · What we change" in story, story
        assert "spots still too hot" in story or "spot still too hot" in story, story
        page.locator(".heat-found").get_by_role("button", name="Show").first.click()
        jumped = page.locator(".heat-slider").input_value()
        assert int(jumped) > 0 and "into the print" in page.locator(".heat-play + .ui-hint").inner_text()
        colours = "() => { const m = fdmUI.services.heatView.paths.mesh; return Array.from(m.instanceColor.array.slice(0, m.count * 3), (v) => v.toFixed(3)).join(); }"
        sliced = page.evaluate(colours)
        page.get_by_role("radio", name="With the plan").click()
        assert page.evaluate(colours) != sliced, "the plan's replay is coloured by its own temperatures"
        page.screenshot(path=str(OUT / "new-ui-heat-replay.png"))
        page.locator(".heat-slider").evaluate("(e) => { e.value = e.max; e.dispatchEvent(new Event('input')); }")  # all layers again
        page.get_by_role("radio", name="Too hot / too cold").click()
        hot = """() => { const hv = fdmUI.services.heatView, m = hv.paths.mesh, c = m.instanceColor.array;
          let n = 0;  // red: much more red than green and blue (colours are linear here)
          for (let i = 0; i < m.count; i++) if (c[i * 3] > 0.4 && c[i * 3 + 1] < 0.1 && c[i * 3 + 2] < 0.1) n++; return n; }"""
        page.get_by_role("radio", name="As sliced").click()
        red_before = page.evaluate(hot)
        page.get_by_role("radio", name="With the plan").click()
        red_after = page.evaluate(hot)
        assert red_before > red_after, (red_before, red_after)
        # Click a spot that was too hot: why, and what the plan did.
        page.evaluate("""async () => { const m = await import('./steps/heatlogic.js');
          const d = m.decode(fdmUI.store.result('simulate').extra.find((x) => x.name === 'heat').value.result);
          fdmUI.services.heatView.onPick(d.before.window.findIndex((w) => w === 1)); }""")
        why = page.locator(".heat-why").inner_text()
        assert "As sliced, the next layer covered it" in why and "So the plan changes this layer" in why, why
        # The layer slider shows the print up to a layer.
        total = page.evaluate("() => fdmUI.services.heatView.paths.mesh.count")
        page.locator(".heat-slider").fill("10")
        cut = page.evaluate("() => fdmUI.services.heatView.paths.mesh.count")
        assert 0 < cut < total, (cut, total)
        page.screenshot(path=str(OUT / "new-ui-heat-heat.png"))
        page.get_by_role("radio", name="Speed & fan changes").click()
        assert page.evaluate("() => fdmUI.services.heatView.marks?.mesh.visible ?? true")
        page.screenshot(path=str(OUT / "new-ui-heat-gcode.png"))
        charts = page.locator(".heat-chart").count()
        with page.expect_download(timeout=600_000) as dl:
            page.get_by_role("button", name="Download cooled G-code").click()
        name = dl.value.suggested_filename
        assert name == "part_cooled.gcode", name
        page.wait_for_selector(".heat-ok")
        # Another view takes the heat overlay away; leaving the step too.
        page.locator(".sim-views").get_by_role("radio", name="Overhangs").click()
        assert page.evaluate("() => !fdmUI.services.heatView.paths && fdmUI.services.stage.part.group.visible")
        assert not errors, errors
        return f"{hot_spots[1]} hot spots → {hot_spots[2]}; red on the stage {red_before} → {red_after}; slider {total} → {cut} beads; {charts} charts; downloaded {name}"
    finally:
        page.close()


def check_new_ui_quality(browser, site: str) -> str:
    """The new UI's Quality path (T-563, plan §14): no Holds / Loads / Load details in the rail, Analyse offers Fast and
    Extended only and tints the faces people see (our guess); a click marks a show face, which the optimizer gets;
    Options shows no Strength row."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Phone stand").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'quality' }); fdmUI.go('analyse'); }")
        rail = page.locator(".ui-rail").inner_text()
        assert not any(w in rail for w in ("Holds", "Loads", "Load details")), rail
        assert page.get_by_role("radio", name=re.compile("Complete")).count() == 0
        page.wait_for_selector(".showfaces")
        page.wait_for_function("() => fdmUI.services.picker.colored?.size > 0", timeout=120_000)
        assert "We assume the tinted outer faces" in page.locator(".showfaces").inner_text()
        tinted = page.evaluate("""() => {
          const st = fdmUI.services.stage, base = st.part.base, c = st.part.geo.attributes.color.array;
          let diff = 0;
          for (let i = 0; i < c.length; i += 3) if (Math.abs(c[i] - base.r) + Math.abs(c[i + 1] - base.g) + Math.abs(c[i + 2] - base.b) > 0.15) diff++;
          return diff;
        }""")
        assert tinted > 0, "guessed show faces were not tinted on the part"
        guessed = page.evaluate("() => fdmUI.services.picker.colored.size")
        box = page.locator(".stage-canvas").bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_function("() => fdmUI.services.picker.hit != null", timeout=10_000)
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_function("() => fdmUI.store.get().showFaces.length === 1")
        assert "1 show face marked" in page.locator(".showfaces").inner_text()
        marked = page.evaluate("() => fdmUI.store.get().showFaces")
        args = page.evaluate("async () => (await import('./steps/args.js')).optimizeArgs(fdmUI.store.get()).faces")
        assert args == {"clean": marked}, args
        page.get_by_role("radio", name=re.compile("Fast")).click()
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'", timeout=240_000)
        page.wait_for_selector(".ui-col")
        show_comparison_row(page, "time")
        labels = page.locator(".options-labels").inner_text()
        assert "Strength" not in labels and "Print time" in labels, labels
        assert page.evaluate("() => fdmUI.services.picker.colored?.size ?? 0") == 0, "Analyse's tint stayed on the part"
        assert not errors, errors
        return f"rail without holds/loads; Fast/Extended; {guessed} faces guessed as seen, show face {marked} marked and sent; Options without Strength"
    finally:
        page.close()


def check_new_ui_problems(browser, site: str) -> str:
    """The new UI's Problems & fixes step (T-561): grouped rows; opening one frames it and shows its fixes; a teardrop
    (design, with the one-time "changes your model" confirm) and a slicer fix go into one pending batch with a ghost;
    Confirm all changes applies them, carries the hold and load over, re-checks (strength too) and shows the result;
    Undo batch puts the part back."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Hole block").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""async () => {
          const e = fdmUI.services.engine;
          const reg = (await e.call('regions')).regions;
          const bottom = reg.reduce((a, r) => (r.normal[2] < a.normal[2] ? r : a)).id;
          const top = reg.reduce((a, r) => (r.normal[2] > a.normal[2] ? r : a)).id;
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'balanced', optimized: 1,
            holds: [{ id: 'h1', region: bottom, type: 'clamped' }], loads: [{ id: 'l1', region: top, newtons: 100, direction: [0, 0, -1] }],
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
              walls: 3, top: 4, bottom: 3, infill: 0.15, safety: 20, target: 3,
              settings: { wall_loops: '3', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('problems'); }""")
        page.wait_for_selector(".prob-list .ui-find", timeout=120_000)
        groups = page.locator(".prob-group h3").all_inner_texts()
        rows = page.locator(".ui-find").count()
        row = page.locator(".ui-find", has_text="Side hole prints oval").first
        cam = page.evaluate("() => fdmUI.services.stage.camera.position.toArray()")
        row.locator(".ui-find__head").click()
        moved = page.evaluate("(c) => fdmUI.services.stage.camera.position.toArray().some((v, i) => Math.abs(v - c[i]) > 0.5)", cam)
        assert moved, "opening the row didn't frame the hole"
        tags = row.locator(".ui-tag").all_inner_texts()
        assert tags[0] == "Slicer" and "Design" in tags, tags
        row.locator(".ui-fix", has_text="Teardrop").get_by_role("button", name="Add").click()
        assert "changes your model" in page.locator("dialog.ui-modal").inner_text().lower()
        page.locator("dialog.ui-modal").get_by_role("button", name="Add").click()
        row = page.locator(".ui-find", has_text="Side hole prints oval").first
        if row.locator(".ui-find__body").is_hidden():
            row.locator(".ui-find__head").click()
        row.locator(".ui-fix", has_text="bridge").get_by_role("button", name="Add").click()
        page.wait_for_selector(".ui-pending")
        bar = page.locator(".ui-pending").inner_text()
        assert "2 changes pending" in bar, bar
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") > 0, "no ghost for the teardrop"
        vol0 = page.evaluate("() => fdmUI.store.get().part.volume")
        page.get_by_role("button", name="Confirm all changes").click()
        page.wait_for_selector(".prob-batch", timeout=240_000)
        rerun = close_rerun_dialog(page)
        assert "Print checks" in rerun and "Strength with your loads" in rerun and "Re-checked:" in rerun, rerun
        card = page.locator(".prob-batch").inner_text().replace("\n", " ")
        assert "Re-checked:" in card and "Strength: ×" in card, card
        s = page.evaluate("""() => { const s = fdmUI.store.get(); return { name: s.part.name, volume: s.part.volume, holds: s.holds.length,
          loads: s.loads.length, bridge: s.option.settings.bridge_speed, pending: s.pending.length, design: s.design.length }; }""")
        assert s["name"].endswith("_dfm.stl") and s["volume"] < vol0, s
        assert s["holds"] == 1 and s["loads"] == 1 and s["bridge"] and s["pending"] == 0 and s["design"] == 1, s
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 0
        page.get_by_role("button", name="Undo these changes").click()
        page.wait_for_function("(v) => Math.abs(fdmUI.store.get().part.volume - v) < 0.01", arg=vol0, timeout=60_000)
        assert page.evaluate("() => fdmUI.store.get().option.settings.bridge_speed") is None
        nxt = page.locator(".panel-foot .ui-btn--primary").inner_text()
        assert nxt == "Continue to Done", nxt
        assert not errors, errors
        return f"groups {groups}, {rows} rows, framed: {moved}; teardrop + bridge fix → {card[:120]}; undo restored the part"
    finally:
        page.close()


def check_new_ui_good_to_do(browser, site: str) -> str:
    """Problems' Good to do group (T-650, T-651): the loaded hook project, its strength check run, then Problems shows
    the round at the weak spot first under Good to do, with its design change ready to add."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "web" / "samples" / "loaded_hook.json"))
        page.wait_for_function("() => fdmUI.store.get().part?.name === 'hook.stl' && fdmUI.store.get().catalog?.printers", timeout=240_000)
        page.evaluate("""async () => {
          const e = fdmUI.services.engine;
          const up = [1, 0, 0];
          const loads = [{ region: 2, kind: 'fixed' }, { region: 5, kind: 'force', kg: 2, direction: [0, 0, -1] }];
          const profile = { printer: 'bambu_p1s', material: 'pla', nozzle: '0.4' };
          const st = await e.call('strength', { up, loads, profile });
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'balanced', optimized: 1,
            option: { up, orientation: 'On its side', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
              walls: 3, top: 4, bottom: 3, infill: 0.15, safety: st.safety_factor, target: 3,
              settings: { wall_loops: '3', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('problems'); }""")
        group = page.locator(".prob-group--good")
        group.wait_for(timeout=180_000)
        first = group.locator(".ui-find").first
        title = first.locator(".ui-find__title").inner_text()
        assert "where the part is weakest" in title or "inside corners with the most stress" in title, title
        first.locator(".ui-find__head").click()
        assert first.locator(".ui-find__dot.is-good").count() == 1
        first.locator(".ui-fix").get_by_role("button", name="Add").click()
        assert "changes your model" in page.locator("dialog.ui-modal").inner_text().lower()  # slicer-only setup: asks once
        page.locator("dialog.ui-modal").get_by_role("button", name="Add").click()
        page.wait_for_selector(".ui-pending")
        rows = group.locator(".ui-find").count()
        assert not errors, errors
        return f"Good to do: {rows} rows, first '{title}', added to the batch"
    finally:
        page.close()


def close_rerun_dialog(page) -> str:
    """Confirm all changes opens a dialog while the checks re-run (T-653); once done it says what changed and has a
    Close button. Returns its text."""
    dlg = page.locator("dialog.ui-modal", has_text="Re-running the checks")
    close = dlg.locator(".prob-rerun__actions").get_by_role("button", name="Close")
    close.wait_for(timeout=60_000)
    text = dlg.inner_text()
    close.click()
    dlg.wait_for(state="detached", timeout=10_000)
    return text


def check_new_ui_done(browser, site: str) -> str:
    """The new UI's Done step (T-562): summary of the chosen option, slicer changes with ticks (an unticked one stays out
    of the export), Export 3MF for the remembered slicer, Save project, Share report, Download G-code from the browser
    OrcaSlicer, and the header's Export 3MF saying what goes out."""
    import gzip
    import io
    import json
    import zipfile

    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    manifest_reqs: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # What the browser really sends: Playwright's "request" event reports a request the service worker answers from
    # the network twice (seen on the Pages site, the first visit's slicer manifest).
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.on("Network.requestWillBeSent", lambda e: manifest_reqs.append(e["request"]["url"])
           if "muon3d-slicer-engine@" in e["request"]["url"] and e["request"]["url"].endswith("/manifest.json") else None)
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Hole block").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => {
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true,
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
              walls: 3, top: 4, bottom: 3, infill: 0.15, minutes: 41, part_g: 12, total_g: 12, support_g: 0,
              settings: { wall_loops: '3', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('sim'); }""")
        page.wait_for_selector(".sim-slice__text", timeout=30_000)
        page.wait_for_function("() => !/Getting ready|Slicing with/.test(document.querySelector('.sim-slice__text')?.textContent ?? '')", timeout=120_000)
        # A sliced file opened in Simulation is only read there: Done must never hand it back as ours (T-757).
        page.set_input_files(".sim-slice input[type=file]", files=[{"name": "other.gcode", "mimeType": "text/plain", "buffer": b"; SOMEONE ELSE'S PART\nG1 X1\n"}])
        page.wait_for_function("() => document.querySelector('.sim-slice__text')?.textContent.includes('other.gcode')", timeout=15_000)
        page.evaluate("() => fdmUI.go('done')")
        page.wait_for_selector(".done-grid")
        grid = " ".join(page.locator(".done-grid").inner_text().split())
        assert "PLA" in grid and "41 min" in grid, grid
        page.wait_for_selector(".done-rows .ui-disc__head", timeout=120_000)
        page.locator(".done-rows .ui-disc__head").click()
        labels = page.locator(".done-settings li").all_inner_texts()
        assert any("Thin layers" in x for x in labels), labels
        row = page.locator(".done-settings li", has_text="ironing")
        row.locator("input[type=checkbox]").uncheck()
        assert page.evaluate("() => fdmUI.store.get().exportOff") == ["ironing_type"]
        page.locator(".done-export-row").get_by_role("radio", name="PrusaSlicer").click()
        with page.expect_download(timeout=120_000) as dl:
            page.locator(".done-export-row").get_by_role("button", name="Export 3MF").click()
        mf = zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read()))
        config = " ".join(mf.read(n).decode("utf-8", "replace") for n in mf.namelist() if n.lower().endswith((".config", ".ini")))
        assert dl.value.suggested_filename == "hole_block.3mf", dl.value.suggested_filename
        assert "elefant_foot_compensation" in config and "ironing_type" not in config, config[:400]
        assert page.evaluate("() => localStorage.getItem('fdm-target-slicer')") == "prusa"
        page.evaluate("""() => fdmUI.store.set({
          environment: { temp: 'car', tempC: 70, touches: ['water', 'outdoors'] },
          details: { duration: 'always', vibration: 'vibration', mountedKg: 0.5 },
          copies: 3, pauses: [4.2],
          boxes: [{ id: 'box-e2e', kind: 'void', up: [0, 0, 1], region: 0, box: { kind: 'void', lo: [0, 0, 0], hi: [4, 4, 4] }, notes: ['Hidden gap'] }],
        }, { undoable: false })""")
        with page.expect_download(timeout=120_000) as dl:
            page.get_by_role("button", name="Save project").click()
        project_bytes = open(dl.value.path(), "rb").read()
        project = json.loads(project_bytes.decode("utf-8"))
        assert project["format"] == "fdm-check-project" and project["up"] == [0, 0, 1] and "ironing_type" in project["excluded_settings"], project.keys()
        with page.expect_download(timeout=120_000) as dl:
            page.get_by_role("button", name="Share report").click()
        report = open(dl.value.path(), encoding="utf-8").read()
        assert "Print check: hole_block.stl" in report and "fdm-check-project" in report
        # No design changes: no changed-model card (STL / STEP only come after design changes).
        assert page.locator("[data-role=done-file-model]").count() == 0
        # With a design change the changed model comes as STL (an STL part: no STEP to write the change into).
        page.evaluate("() => fdmUI.store.set({ design: [{ id: 'e2e', kind: 'design', title: 'x', edits: [] }] }, { undoable: false })")
        model = page.locator("[data-role=done-file-model]")
        assert model.get_by_role("button", name="Download changed STL").count() == 1 and model.get_by_role("button", name="Download changed STEP").count() == 0
        page.evaluate("() => fdmUI.store.set({ design: [] }, { undoable: false })")
        page.wait_for_function("() => !document.querySelector('[data-role=done-file-model]')")
        # The browser OrcaSlicer is there only after tools/vendor.py (local runs, the Pages build), not in CI.
        if not site.startswith("http://127.0.0.1:") or any((ROOT / "vendor").glob("muon3d-slicer-engine@*/engine-st.mjs")):
            with page.expect_download(timeout=300_000) as dl:
                page.get_by_role("button", name="Download G-code").click()
            gcode = open(dl.value.path(), "rb").read()
            assert dl.value.suggested_filename == "hole_block.gcode" and b"G1 " in gcode, len(gcode)
            assert b"SOMEONE ELSE" not in gcode, "Done gave back the file opened in Simulation"
            # The printer's stock OrcaSlicer profiles, named (T-756), and the same ticked changes as the 3MF: ironing
            # was unticked above, so it stays off; the 3MF's elephant-foot change is in.
            used = page.locator("[data-role=done-gcode-profiles]").inner_text()
            assert "Profiles used:" in used and "Bambu Lab" in used, used
            assert b"; ironing_type = no ironing" in gcode, re.findall(rb"; ironing_type = .*", gcode)
            # Speeds and accelerations we never change are the stock process profile's, as in OrcaSlicer itself.
            stock = json.loads(gzip.decompress((ROOT / "core" / "fdmcore" / "data" / "orca_profiles.json.gz").read_bytes()))["profiles"]
            process = stock[used.split("·")[1].strip()]["data"]
            for key in ("default_acceleration", "inner_wall_speed", "sparse_infill_speed", "travel_speed"):
                line = re.search(rb"; " + key.encode() + rb" = (.*)", gcode)
                want = process[key] if isinstance(process[key], list) else [process[key]]
                assert line and line.group(1).decode().strip() in (",".join(want), want[0]), (key, line and line.group(1), want)
            got = f"G-code ({len(gcode) // 1024} kB, {used})"
            page.locator("[data-role=done-files]").screenshot(path=str(OUT / "done_files.png"))
        else:
            btn = page.get_by_role("button", name="Download G-code")
            page.wait_for_function("() => [...document.querySelectorAll('.done-gcode button')].some((b) => b.textContent.includes('Download G-code') && b.disabled)", timeout=15_000)
            assert btn.is_disabled()
            got = page.locator(".done-gcode").inner_text()
            assert "isn't available" in got, got
        # Simulation's real G-code print time overrides the option's estimate on Done (T-621).
        page.evaluate("""() => {
          fdmUI.store.setResult('simulate', { detailed: true, gcode: { print_time_min: 73 } }, fdmUI.store.deps('model', 'option'));
          fdmUI.services.rerender(); }""")
        assert "1 h 13 min" in page.locator(".done-grid").inner_text()
        page.locator(".app-header").get_by_role("button", name="Export 3MF").click()
        what = page.locator("dialog.ui-modal").inner_text()
        assert "Chosen option: Flat" in what, what
        with page.expect_download(timeout=120_000) as dl:
            page.locator("dialog.ui-modal").get_by_role("button", name="Export 3MF").click()
        assert dl.value.suggested_filename.endswith(".3mf")
        assert len(manifest_reqs) == 1, f"expected 1 slicer manifest probe across sim+done, got {len(manifest_reqs)}: {manifest_reqs}"
        # Reopening the saved project brings back goal, touches, load details, copies, pauses, boxes and exportOff (T-636).
        page.evaluate("""() => fdmUI.store.set({
          goal: 'balanced', environment: { temp: 'indoors', tempC: 20, touches: [] },
          details: { duration: 'often', vibration: 'no' }, copies: 1, pauses: [], boxes: [], exportOff: [],
        }, { undoable: false })""")
        page.locator(".part-pill").click()
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "hole_block.fdmcheck.json", "mimeType": "application/json", "buffer": project_bytes}])
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
        restored = page.evaluate("""() => { const s = fdmUI.store.get();
          return { goal: s.goal, env: s.environment, details: s.details, copies: s.copies, pauses: s.pauses,
            boxes: s.boxes.map((b) => [b.kind, b.box.lo, b.box.hi]), exportOff: s.exportOff }; }""")
        assert restored == {
            "goal": "fast",
            "env": {"temp": "car", "tempC": 70, "touches": ["water", "outdoors"]},
            "details": {"duration": "always", "vibration": "vibration", "mountedKg": 0.5},
            "copies": 3, "pauses": [4.2],
            "boxes": [["void", [0, 0, 0], [4, 4, 4]]],
            "exportOff": ["ironing_type"],
        }, restored
        assert not errors, errors
        return f"{grid}; {len(labels)} slicer changes, unticked ironing stays out; 3MF for PrusaSlicer remembered; project, report, {got}; header export"
    finally:
        page.close()


def check_quick_print(browser, site: str) -> str:
    """Quick print (T-773): goal and file in one step. Strong on a stand asks where it's held (the answer changes the
    direction) and takes "I'm not sure"; the result makes no strength claim, gives a file, and Fine-tune goes on in the
    detailed check. The next part starts clean (T-758)."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    verdict = "[data-role=quick-verdict]"

    def sample(name: str) -> None:
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text=name).click()
        page.wait_for_selector("[data-role=quick-make]", timeout=240_000)

    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.locator("[data-role=start-quick]").click()
        sample("Phone stand")
        make = page.locator("[data-role=quick-make]")
        assert make.is_disabled(), "no printer yet"
        page.locator("[data-role=quick-printer] button").first.click()
        page.keyboard.type("P1S")
        page.keyboard.press("Enter")
        assert "goal" in make.inner_text() and make.is_disabled(), make.inner_text()
        page.locator("[role=radio][data-value=strong]").click()
        make.click()
        page.wait_for_selector("[data-role=quick-ask]", timeout=240_000)
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=60_000)
        spots = page.locator(".quick-marker").count()
        assert spots >= 2 and page.locator(".quick-holds button").count() == spots
        page.get_by_role("button", name="I'm not sure").click()
        page.wait_for_selector(verdict, timeout=240_000)
        said = page.locator(".panel-body").inner_text()
        assert "Not checked for a specific load" in said and "×" not in said, said
        page.wait_for_function("() => !document.querySelector('[data-role=quick-gcode]')?.disabled", timeout=240_000)
        # The layer preview (T-780): the print as lines, a slider through them, and the plain part again.
        page.locator("[data-role=layers-switch]").get_by_role("radio", name="Layers").click()
        page.wait_for_selector("[data-role=layers-slider]", timeout=120_000)
        assert not page.evaluate("() => fdmUI.services.stage.part.group.visible"), "the part covers its layers"
        page.screenshot(path=str(OUT / "quick_layers.png"))
        page.locator("[data-role=layers-slider]").evaluate("(el) => { el.value = 0; el.dispatchEvent(new Event('input')); }")
        assert page.locator("[data-role=layers-at]").inner_text().startswith("Layer 1 of ")
        page.locator("[data-role=layers-switch]").get_by_role("radio", name="Model").click()
        assert page.evaluate("() => fdmUI.services.stage.part.group.visible")
        # The goals side by side: Fast takes less time than Quality.
        page.locator("[data-role=quick-compare]").click()
        page.wait_for_selector("[data-role=quick-compare-table]", timeout=240_000)
        assert page.locator("[data-role=quick-compare-table] tbody tr").count() == 5
        page.screenshot(path=str(OUT / "quick_compare.png"))
        with page.expect_download(timeout=120_000) as dl:
            page.locator("[data-role=quick-3mf]").click()
        assert dl.value.suggested_filename == "phone_stand.3mf"
        if page.locator("[data-role=quick-gcode]").count():  # only with the browser slicer (tools/vendor.py)
            page.locator("[data-role=quick-gcode]").click()
            asked = page.locator("dialog.ui-modal").inner_text()
            assert "Bambu Lab P1S" in asked and "PLA" in asked, asked
            with page.expect_download(timeout=120_000) as dl:
                page.get_by_role("button", name="Yes, download").click()
            walls = page.evaluate("() => fdmUI.store.get().option.walls")
            assert f"; wall_loops = {walls}".encode() in open(dl.value.path(), "rb").read()
            got = "G-code"
        else:
            assert "3MF" in page.locator("[data-role=quick-no-gcode]").inner_text()
            got = "3MF (no browser slicer here)"
        page.locator("[data-role=quick-tune]").click()
        state = page.evaluate("() => { const s = fdmUI.store.get(); return [s.mode, s.step, s.goal, s.profile.material, Boolean(fdmUI.store.result('optimize')), fdmUI.store.isStale('optimize')]; }")
        assert state == ["optimize", "setup", "strong", "pla", True, False], state
        # Back to Quick print with another part: nothing of the stand is left, the printer is.
        page.evaluate("() => { fdmUI.store.set({ mode: 'quick', holds: [{ region: 1 }] }, { undoable: false }); fdmUI.go('part'); }")
        sample("Hook")
        left = page.evaluate("() => { const s = fdmUI.store.get(); return [s.option, s.holds.length, s.quickHold, s.profile.printer, fdmUI.store.result('quick') ?? null]; }")
        assert left == [None, 0, None, "bambu_p1s", None], left
        page.locator("[role=radio][data-value=fast]").click()
        page.locator("[data-role=quick-make]").click()
        page.wait_for_selector(verdict, timeout=240_000)
        assert "Strength wasn't checked" in page.locator(verdict).inner_text()
        assert not errors, errors
        return f"asked with {spots} spots, no strength claim, {got}, fine-tune, next part clean"
    finally:
        page.close()


def check_plate(browser, site: str) -> str:
    """Several parts on one plate (T-777): three files dropped at once lie on the plate without overlap, one gets its own
    goal, each is planned with its own layers and direction, and one 3MF carries all of them with their own settings. The
    browser slicer (when it is there) slices them together. Taking a part off and changing a goal plans only what changed."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    files = [str(ROOT / "web" / "samples" / n) for n in ("hook.stl", "mushroom.stl", "cable_clip.stl")]
    verdict = "[data-role=plate-verdict]"
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.locator("[data-role=start-quick]").click()
        with page.expect_file_chooser() as chooser:
            page.get_by_role("button", name="Choose files").click()
        chooser.value.set_files(files)
        page.wait_for_selector("[data-role=plate-part]", timeout=240_000)
        assert page.locator("[data-role=plate-part]").count() == 3
        make = page.locator("[data-role=plate-make]")
        assert make.is_disabled(), "no printer yet"
        page.locator("[data-role=quick-printer] button").first.click()
        page.keyboard.type("P1S")
        page.keyboard.press("Enter")
        page.locator("[role=radio][data-value=fast]").click()
        page.locator("[data-role=plate-part-goal] .ui-select__button").nth(1).click()
        page.locator("[data-role=plate-part-goal] [role=option]:visible", has_text="Quality").first.click()
        page.screenshot(path=str(OUT / "plate_choices.png"))
        make.click()
        page.wait_for_selector(verdict, timeout=240_000)
        said = page.locator(verdict).inner_text()
        assert "3 parts on one plate" in said and "Not checked for a specific load" in said, said
        lines = page.locator("[data-role=plate-list] li").all_inner_texts()
        assert sum("Quality" in x for x in lines) == 1 and sum("Fast" in x for x in lines) == 2, lines
        with page.expect_download(timeout=120_000) as dl:
            page.locator("[data-role=plate-3mf]").click()
        assert dl.value.suggested_filename == "plate.3mf"
        with zipfile.ZipFile(dl.value.path()) as z:
            conf = z.read("Metadata/model_settings.config").decode()
        heights = re.findall(r'key="layer_height" value="([\d.]+)"', conf)
        assert conf.count("<object id=") == 3 and len(set(heights)) == 2, heights
        page.wait_for_selector("[data-role=plate-gcode]:not([disabled]), [data-role=plate-no-gcode]", timeout=240_000)
        got = "3MF (no browser slicer here)"
        if page.locator("[data-role=plate-gcode]").count():
            page.locator("[data-role=plate-gcode]").click()
            with page.expect_download(timeout=120_000) as dl:
                page.get_by_role("button", name="Yes, download").click()
            text = Path(dl.value.path()).read_text(encoding="utf-8", errors="replace")
            assert dl.value.suggested_filename == "plate.gcode" and all(n in text for n in ("hook", "mushroom", "cable_clip")), "a part is missing in the G-code"
            got = "G-code"
        page.locator("[data-role=layers-switch]").get_by_role("radio", name="Layers").click()
        page.wait_for_selector("[data-role=layers-slider]", timeout=120_000)
        page.screenshot(path=str(OUT / "plate_layers.png"))
        page.locator("[data-role=layers-switch]").get_by_role("radio", name="Model").click()
        page.screenshot(path=str(OUT / "plate_result.png"))
        # Back to the choices: one part off, another goal for one: only that one is planned again.
        page.get_by_role("button", name="Change parts or goals").click()
        page.locator("[data-role=plate-remove]").first.click()
        page.wait_for_function("() => document.querySelectorAll('[data-role=plate-part]').length === 2")
        page.locator("[data-role=plate-part-goal] .ui-select__button").first.click()
        page.locator("[data-role=plate-part-goal] [role=option]:visible", has_text="Save plastic").first.click()
        page.locator("[data-role=plate-make]").click()
        page.wait_for_selector(verdict, timeout=240_000)
        assert "2 parts on one plate" in page.locator(verdict).inner_text()
        # One file is a plain Quick print again, and nothing of the plate is in its way.
        page.evaluate("() => fdmUI.go('part')")
        assert page.get_by_role("button", name="Back to your plate (2 parts)").count() == 1
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Hook").click()
        page.wait_for_selector("[data-role=quick-make]", timeout=240_000)
        assert not errors, errors
        return f"3 parts, layers {sorted(set(heights))}, {got}, one off, one replanned, then a single part"
    finally:
        page.close()


def check_quick_changes(browser, site: str) -> str:
    """Quick print's material help (T-775) and design changes (T-776) on the L-bracket: three answers pick PETG for a
    part that stands outside; with small changes allowed its sideways holes get a pointed roof by themselves and can be
    undone; the fill in the weak corner is only offered, shows on the part, goes in with Add it; another goal starts
    from the user's own part again, and with settings only it stays that way."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    volume = lambda: page.evaluate("() => fdmUI.store.get().part.volume")
    row = "[data-role=quick-small] [data-role=quick-small-toggle]"

    def settled(selector: str) -> None:
        page.locator(selector).first.wait_for(timeout=240_000)
        page.wait_for_function("() => !document.querySelector('.panel-body .spinner')", timeout=240_000)

    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.locator("[data-role=start-quick]").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="bracket").click()
        page.wait_for_selector("[data-role=quick-make]", timeout=240_000)
        own = volume()
        page.locator("[data-role=quick-printer] button").first.click()
        page.keyboard.type("A1 mini")
        page.keyboard.press("Enter")
        page.locator("[role=radio][data-value=strong]").click()
        page.locator("[data-role=quick-material] button").first.click()
        page.get_by_role("option", name="I don't know").click()
        assert page.locator("[data-role=quick-make]").is_disabled(), "the questions are still open"
        for answer in ("Outside", "Room", "No, stiff"):
            page.locator("[data-role=quick-help]").get_by_role("radio", name=answer, exact=True).click()
        assert "Take PETG" in page.locator("[data-role=quick-help-answer]").inner_text()
        page.get_by_role("button", name="More choices").click()
        page.locator("[data-role=quick-may-change] [data-value=both]").click()
        page.locator("[data-role=quick-make]").click()
        settled("[data-role=quick-small]")
        roofed = volume()
        assert roofed < own, "the roofs take a little plastic away"
        assert "Pointed roof" in page.locator("[data-role=quick-small]").inner_text()
        page.locator("[data-role=quick-offer-show]").first.click()
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") > 0 and volume() == roofed, "only shown"
        page.screenshot(path=str(OUT / "00_quick_changes.png"))
        page.locator("[data-role=quick-offer-add]").first.click()
        settled("[data-role=quick-offer-remove]")
        assert volume() > roofed, "the fill adds plastic"
        page.locator(row).first.click()
        settled(".quick-row.is-off")
        assert volume() > own, "the roofs are gone, the fill stays"
        page.wait_for_function("() => !document.querySelector('[data-role=quick-gcode]')?.disabled", timeout=240_000)
        with page.expect_download(timeout=120_000) as dl:
            page.locator("[data-role=quick-3mf]").click()
        assert dl.value.suggested_filename.endswith("_changed.3mf"), dl.value.suggested_filename
        page.get_by_role("button", name="Change the choices").click()
        page.locator("[data-role=quick-may-change] [data-value=slicer]").click()
        page.locator("[data-role=quick-make]").click()
        settled("[data-role=quick-verdict]")
        assert abs(volume() - own) < 0.01 * own and not page.locator("[data-role=quick-small], [data-role=quick-offer]").count(), "the user's own part again"
        assert not errors, errors
        return "PETG for outside, roofs by themselves and undone, corner fill shown, added, own part back"
    finally:
        page.close()


def check_new_ui_tolerances(browser, site: str) -> str:
    """Tolerances & fits (T-570), from Done's card: the electronics box's round holes and pegs are listed; heat-set
    inserts in all four screw holes (a ghost goes in, the hole is resized) go into Problems' batch through the
    one-time "changes your model" confirm; a snug fit on a peg with a Ø7 hole jams (red), and the printed-size overlay
    shows; a peg clicked on the part selects it; Problems confirms the batch."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Electronics box").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true,
          option: { up: [0, 0, 1], orientation: 'As loaded', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4, bottom: 3,
            infill: 0.15, settings: { wall_loops: '2' } } }); fdmUI.go('done'); }""")
        page.get_by_role("button", name="Check the fits").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tolerances & fits'")
        page.wait_for_selector(".tol-row", timeout=120_000)
        rows = page.locator(".tol-row").all_inner_texts()
        assert any("4 × Ø2.8 mm holes" in r for r in rows) and any("4 × Ø7 mm pegs" in r for r in rows), rows
        assert "Tolerances & fits" in page.locator(".ui-rail").inner_text()
        # Inserts in the screw holes.
        page.locator(".tol-row", has_text="Ø2.8 mm holes").click()
        page.get_by_role("radio", name="Screw / insert").click()
        page.get_by_role("radio", name="Heat-set insert").click()
        page.wait_for_function("() => /Model this hole Ø4/.test(document.querySelector('.tol-verdict')?.textContent ?? '')", timeout=60_000)
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-mate') != null"), "no ghost"
        page.get_by_role("button", name="Change the model").click()
        assert "changes your model" in page.locator("dialog.ui-modal").inner_text().lower()
        page.locator("dialog.ui-modal").get_by_role("button", name="Add").click()
        page.wait_for_function("() => fdmUI.store.get().pending.some((p) => p.id.startsWith('tol:'))", timeout=120_000)
        item = page.evaluate("() => { const p = fdmUI.store.get().pending.find((p) => p.id.startsWith('tol:')); return [p.title, p.edits.length]; }")
        assert "M3" in item[0] and "4 the same" in item[0] and item[1] >= 4, item
        # A snug sleeve on a Ø7 peg: no gap left, it jams.
        page.locator(".tol-row", has_text="Ø7 mm pegs").click()
        page.get_by_role("radio", name="Snug").click()
        verdict = page.locator(".tol-verdict").inner_text()
        assert verdict.startswith("Will jam") and "typical PLA" in verdict, verdict
        page.locator(".sim-views").get_by_role("radio", name="×10").click()
        circles = page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-printed').children.length")
        assert circles == 2 * 8, circles  # a grey (modelled) and an orange (printed) circle per hole and peg
        # Clicking a peg on the part selects it (here: back to the holes first, then a peg's top).
        page.locator(".tol-row", has_text="Ø2.8 mm holes").click()
        # A cylinder's centroid is on its axis, inside the peg: aim at the middle of its triangle that faces the camera most.
        spots = page.evaluate("""() => { const p = fdmUI.services.picker, st = fdmUI.services.stage, pos = st.partTriangles();
          const cam = st.camera.position.clone().sub(st.controls.target).normalize();
          return [1, 9, 13, 17].map((r) => { let best = null, bestDot = 0.3;
            for (const t of p.trianglesOf(r)) { const v = pos.subarray(t * 9, t * 9 + 9);
              const a = [v[3] - v[0], v[4] - v[1], v[5] - v[2]], b = [v[6] - v[0], v[7] - v[1], v[8] - v[2]];
              const n = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]], l = Math.hypot(...n) || 1;
              const d = (n[0] * cam.x + n[1] * cam.y + n[2] * cam.z) / l;
              if (d > bestDot) { bestDot = d; best = [(v[0] + v[3] + v[6]) / 3, (v[1] + v[4] + v[7]) / 3, (v[2] + v[5] + v[8]) / 3]; } }
            if (!best) return null; const c = p.toClient(best); return [c.x, c.y, r]; }).filter(Boolean); }""")
        for x, y, region in spots:
            page.mouse.move(x, y)
            try:
                page.wait_for_function("(r) => fdmUI.services.picker.hit?.region === r", arg=region, timeout=3_000)
                break
            except Exception:  # noqa: BLE001 - this peg is behind a wall from here: the next one
                continue
        else:
            raise AssertionError(f"no peg to click among {spots}")
        page.mouse.click(x, y)
        page.wait_for_function("() => /Ø7 mm pegs/.test(document.querySelector('.tol-row.is-selected')?.textContent ?? '')", timeout=10_000)
        hit = page.locator(".tol-row.is-selected b").inner_text()
        assert "Ø7 mm pegs" in hit, hit
        # Problems confirms the batch with the inserts.
        page.get_by_role("button", name="Review changes").first.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Problems'", timeout=60_000)
        vol0 = page.evaluate("() => fdmUI.store.get().part.volume")
        page.get_by_role("button", name="Confirm all changes").click()
        page.wait_for_selector(".prob-batch", timeout=300_000)
        close_rerun_dialog(page)
        vol1 = page.evaluate("() => fdmUI.store.get().part.volume")
        assert vol1 != vol0 and page.evaluate("() => fdmUI.store.get().design.length") == 1, (vol0, vol1)
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-mate')") is None
        assert not errors, errors
        return f"rows {rows}; M3 inserts ×4 added and confirmed (volume {vol0:.0f} → {vol1:.0f} mm³); snug Ø7 peg: {verdict[:40]}; ×10 overlay; clicked on the part: {hit}"
    finally:
        page.close()


def check_new_ui_workshop(browser, site: str) -> str:
    """The Tools mode (T-661): Start's Tools card → Part → a STEP part lands on the Tools step, checked as it lies;
    Tolerances & fits opens from its card (Back returns), a snug fit on the Ø6 hole goes into the batch; Apply changes
    makes it; a round from Good to do is the next change; Undo takes that one back; a chamfer on a clicked edge, a
    hidden strength gap (T-662) and engraved text (T-663) go in together; STL and STEP download, every change exact."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Advanced design tools").click()
        assert page.locator("#step-title").inner_text() == "Part"
        rail = page.locator(".ui-rail").inner_text()
        assert "Tools" in rail and "Setup" not in rail, rail
        assert "STEP works best" in page.locator(".drop-wrap").inner_text()
        # The samples open as STEP here (T-664).
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' && fdmUI.store.get().part?.name === 'hook.step'", timeout=240_000)
        assert page.evaluate("() => fdmUI.services.getPart().stepBytes?.length > 0 && fdmUI.services.getPart().faceIds?.length > 0")
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "l_bracket.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' && fdmUI.store.get().part?.name === 'l_bracket.step' && fdmUI.store.get().catalog", timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        assert page.locator("[data-role=shop-tools] [data-tool=tolerances]").count() == 1
        assert page.locator(".app-header .workflow").inner_text() == "Advanced design tools"
        assert not page.locator(".app-header").get_by_role("button", name="Export 3MF").is_visible(), "3MF export in the Tools mode"
        # Tolerances & fits, then back with a snug fit on the Ø6 hole waiting.
        page.locator("[data-tool=tolerances]").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tolerances & fits'")
        page.wait_for_selector(".tol-row", timeout=120_000)
        page.locator(".tol-row", has_text="Ø6").first.click()
        page.get_by_role("radio", name="Snug").click()
        page.get_by_role("button", name="Add to my changes").click()
        page.wait_for_function("() => fdmUI.store.get().pending.some((p) => p.id.startsWith('tol:'))", timeout=120_000)
        assert "Apply them on the Tools step" in page.locator(".ui-toast").first.inner_text()
        assert page.locator(".panel-foot").get_by_role("button", name="Back").count() == 1
        page.get_by_role("button", name="Review changes").first.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools'", timeout=60_000)
        vol0 = page.evaluate("() => fdmUI.store.get().part.volume")
        page.locator("[data-role=shop-batch]").get_by_role("button", name="Apply changes").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 1 && !fdmUI.store.get().pending.length", timeout=300_000)
        vol1 = page.evaluate("() => fdmUI.store.get().part.volume")
        assert vol1 != vol0, (vol0, vol1)
        # The next tool works on the changed part: a round from Good to do.
        page.wait_for_selector(".prob-group--good .ui-find__head", timeout=240_000)
        page.locator(".prob-group--good .ui-find__head").first.click()
        page.locator(".prob-group--good .ui-fix").first.get_by_role("button", name="Add").click()
        page.locator("[data-role=shop-batch]").get_by_role("button", name="Apply changes").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 2", timeout=300_000)
        page.get_by_role("button", name="Undo last change").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 1", timeout=120_000)
        assert abs(page.evaluate("() => fdmUI.store.get().part.volume") - vol1) < 1
        assert page.evaluate("() => fdmUI.services.getPart().stepEdits.length") >= 1
        # Round / chamfer (T-662): a click on the bottom outer edge (sent as the picker's click) gives a chamfer, since
        # a round there would hang in the air; Hidden strength gaps: a click on the base's top puts a pin inside.
        box = page.evaluate("""() => { const p = fdmUI.services.stage.partTriangles(); const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
          for (let i = 0; i < p.length; i += 3) for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], p[i + k]); hi[k] = Math.max(hi[k], p[i + k]); }
          return [lo, hi]; }""")
        lo, hi = box
        pick = "(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))"
        page.locator("[data-tool=edge]").click()
        page.wait_for_selector("[data-role=hand-edge]")
        # Outside tool stays Solid on the stage view switch (T-681).
        assert page.locator("[data-role=shop-view-switch] [data-value=solid]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        page.evaluate(pick, [hi[0] - 0.1, (lo[1] + hi[1]) / 2, lo[2] + 0.1])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        edge_title = page.locator("[data-role=hand-preview] b").inner_text()
        assert "chamfer" in edge_title and "hang" in page.locator("[data-role=hand-preview]").inner_text(), edge_title
        page.screenshot(path=str(OUT / "workshop_edge_1280x720.png"))
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        # Back with a tool open returns to the tool list, not to the Part step (T-680).
        page.locator(".panel-foot").get_by_role("button", name="Back").click()
        page.wait_for_selector("[data-role=shop-tools]")
        assert page.evaluate("() => fdmUI.store.get().step") == "workshop"
        assert page.locator("[data-role=hand-edge]").count() == 0
        assert page.locator("[data-role=shop-view-switch]").count() == 0
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        page.locator("[data-tool=gaps]").click()
        page.wait_for_selector("[data-role=hand-gaps]")
        # Inside tool opens in See-through; keyboard arrows move between views (T-681).
        assert page.locator("[data-role=shop-view-switch] [data-value=xray]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.locator("[data-role=shop-view-switch] [data-value=xray]").focus()
        page.keyboard.press("ArrowLeft")
        assert page.locator("[data-role=shop-view-switch] [data-value=solid]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        page.keyboard.press("ArrowRight")
        assert page.locator("[data-role=shop-view-switch] [data-value=xray]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.keyboard.press("ArrowRight")
        assert page.locator("[data-role=shop-view-switch] [data-value=cut]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "cut"
        assert page.locator("[data-role=shop-cut]").is_visible()
        page.keyboard.press("ArrowLeft")
        assert page.locator("[data-role=shop-view-switch] [data-value=xray]").get_attribute("aria-checked") == "true"
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate(pick, [(lo[0] + hi[0]) / 2 - 5, (lo[1] + hi[1]) / 2, lo[2] + 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        gap_title = page.locator("[data-role=hand-preview] b").inner_text()
        assert gap_title == "1 hidden strength gap", gap_title
        # T-684: 2D engine-sliced layer view with walls wrapping around the strength gap.
        page.wait_for_selector("[data-role=layer-view][data-kind=gaps] svg", timeout=60_000)
        assert page.locator("[data-role=layer-view] path.lv-walls").count() >= 1
        gap_l0 = page.locator("[data-role=layer-num]").inner_text()
        page.locator("[data-role=layer-tick]").first.click()
        assert page.locator("[data-role=layer-num]").inner_text() != gap_l0
        shot = OUT / "workshop_gaps_1280x720.png"
        page.screenshot(path=str(shot))
        assert _stage_ghost_pixels(shot, page.locator(".stage-canvas").bounding_box(), "red") > 0, "strength gap ghost not visible"
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        # Small 0.2 mm pin and a 0.2 mm hidden strength slot along a row (T-673).
        page.get_by_role("radio", name="0.2 mm (Slant 3D)").click()
        page.evaluate(pick, [(lo[0] + hi[0]) / 2 + 18, (lo[1] + hi[1]) / 2 + 8, lo[2] + 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        gap02_title = page.locator("[data-role=hand-preview] b").inner_text()
        assert gap02_title == "1 hidden strength gap (0.2 mm)", gap02_title
        shot02 = OUT / "workshop_gaps02_1280x720.png"
        page.screenshot(path=str(shot02))
        assert _stage_ghost_pixels(shot02, page.locator(".stage-canvas").bounding_box(), "red") > 0, "0.2 mm gap ghost not visible"
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("radio", name="Slot along a row").click()
        page.evaluate(pick, [(lo[0] + hi[0]) / 2 - 15, (lo[1] + hi[1]) / 2 - 8, lo[2] + 5])
        page.evaluate(pick, [(lo[0] + hi[0]) / 2 + 20, (lo[1] + hi[1]) / 2 - 8, lo[2] + 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        slot_title = page.locator("[data-role=hand-preview] b").inner_text()
        assert slot_title == "1 hidden strength slot (0.2 mm)", slot_title
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        # Text (T-663): "V2" engraved upright on the wall's outside. Closing gaps restores Solid view.
        page.get_by_role("button", name="All tools").click()
        assert page.locator("[data-role=shop-view-switch]").count() == 0
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        page.locator("[data-tool=text]").click()
        page.locator("[data-role=hand-text-input]").fill("V2")
        page.locator("[data-role=hand-text-input]").press("Tab")
        page.evaluate(pick, [lo[0], (lo[1] + hi[1]) / 2, lo[2] + 15])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        text_title = page.locator("[data-role=hand-preview] b").inner_text()
        assert text_title == 'Engrave "V2"' and page.locator("[data-role=hand-warning]").count() == 0, text_title
        page.screenshot(path=str(OUT / "workshop_text_1280x720.png"))
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        assert page.evaluate("() => fdmUI.store.get().pending.filter((p) => p.id.startsWith('hand:')).length") == 5
        page.get_by_role("button", name="All tools").click()
        vol2 = page.evaluate("() => fdmUI.store.get().part.volume")
        page.locator("[data-role=shop-batch]").get_by_role("button", name="Apply changes").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 6", timeout=300_000)
        vol3 = page.evaluate("() => fdmUI.store.get().part.volume")
        assert vol3 < vol2 - 40, (vol2, vol3)  # chamfer ~15 mm³, 0.2 mm slot ~21 mm³, pins + letters more
        with page.expect_download(timeout=120_000) as dl:
            page.get_by_role("button", name="Download STL").click()
        stl = open(dl.value.path(), "rb").read()
        assert dl.value.suggested_filename == "l_bracket_dfm.stl" and len(stl) > 84, (dl.value.suggested_filename, len(stl))
        with page.expect_download(timeout=300_000) as dl:
            page.get_by_role("button", name="Download STEP").click()
        step = open(dl.value.path(), "rb").read()
        assert dl.value.suggested_filename == "l_bracket_dfm.step" and step.startswith(b"ISO-10303-21"), (dl.value.suggested_filename, step[:20])
        notes = page.locator("[data-role=shop-download] .ui-hint").all_inner_texts()
        assert not notes, f"a change wasn't made exactly in the STEP: {notes}"  # the chamfer's edge found by place (brep.edgesThrough)
        page.screenshot(path=str(OUT / "workshop_1280x720.png"))
        assert not errors, errors
        return (f"STEP part on Tools; snug Ø6 fit applied (volume {vol0:.0f} → {vol1:.0f} mm³); round applied and undone; "
                f"{edge_title} + {gap_title} + {gap02_title} + {slot_title} + {text_title} ({vol2:.0f} → {vol3:.0f} mm³); "
                f"STL {len(stl) // 1024} kB, STEP {len(step) // 1024} kB, every change exact")
    finally:
        page.close()


def _tools_open(page, site: str, sample: str, name: str) -> None:
    """Start the Tools mode on a sample part (it opens as STEP there) and wait for its check."""
    page.goto(f"{site}web/")
    page.wait_for_selector("body[data-ready]")
    page.get_by_role("button", name="Advanced design tools").click()
    page.get_by_role("button", name="Sample parts").click()
    page.locator(".sample-card", has_text=sample).click()
    page.wait_for_function(f"() => document.getElementById('step-title')?.textContent === 'Tools' && fdmUI.store.get().part?.name === '{name}' "
                           "&& fdmUI.store.get().catalog", timeout=240_000)
    page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)


INSIDE_GHOST_COLOR = {"gaps": "red", "hole": "red", "roof": "red", "magnet": "red", "hinge": "red", "bridge": "green", "hollow": "red",
                      "nutslot": "red", "footrecess": "red", "keyhole": "red", "ziptie": "red", "pressfit": "red", "vent": "red",
                      "holeplug": "green", "alignpeg": "red", "dovetail": "red", "cable": "red", "thread": "red"}


def _decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    """Decode an 8-bit non-interlaced RGB or RGBA PNG (Playwright screenshots) to (width, height, rgb_bytes)."""
    import struct
    import zlib

    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"not a PNG: {path}"
    pos, w, h, ctype, chunks = 8, 0, 0, 0, []
    while pos < len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            w, h, depth, ctype = struct.unpack_from(">IIBB", body, 0)
            assert depth == 8 and ctype in (2, 6), (depth, ctype)
        elif tag == b"IDAT":
            chunks.append(body)
        elif tag == b"IEND":
            break
    bpp = 3 if ctype == 2 else 4
    stride = w * bpp
    raw = zlib.decompress(b"".join(chunks))
    out = bytearray(w * h * 3)
    prev = bytearray(stride)
    cur = bytearray(stride)
    off = 0
    for y in range(h):
        ft = raw[off]
        off += 1
        row = raw[off : off + stride]
        off += stride
        for i in range(stride):
            x = row[i]
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 0:
                cur[i] = x
            elif ft == 1:
                cur[i] = (x + a) & 0xFF
            elif ft == 2:
                cur[i] = (x + b) & 0xFF
            elif ft == 3:
                cur[i] = (x + ((a + b) >> 1)) & 0xFF
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[i] = (x + pr) & 0xFF
        dst = y * w * 3
        if bpp == 3:
            out[dst : dst + w * 3] = cur
        else:
            out[dst : dst + w * 3 : 3] = cur[0::4]
            out[dst + 1 : dst + w * 3 : 3] = cur[1::4]
            out[dst + 2 : dst + w * 3 : 3] = cur[2::4]
        prev, cur = cur, prev
    return w, h, bytes(out)


def _stage_ghost_pixels(shot_path: Path, box: dict, color: str = "red") -> int:
    """Count pixels matching the ghost hue inside the stage canvas (excluding top view bar and bottom camera bar)."""
    w, h, rgb = _decode_png_rgb(shot_path)
    x0 = max(0, int(box["x"]) + 8)
    x1 = min(w, int(box["x"] + box["width"]) - 8)
    y0 = max(0, int(box["y"]) + 60)
    y1 = min(h, int(box["y"] + box["height"]) - 52)
    hits = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            i = row + x * 3
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            if color == "red" and r - max(g, b) >= 25:
                hits += 1
            elif color == "green" and g - max(r, b) >= 20:
                hits += 1
    return hits


def _tools_place(page, tool: str, point, setup=None) -> str:
    """Open a hand tool, click ``point`` on the part (sent as the picker's click), wait for its ghost and put it in
    the batch; verifies See-through and ghost visibility on inside tools (T-681). Returns the change's title."""
    page.locator(f"[data-tool={tool}]").click()
    page.wait_for_selector(f"[data-role=hand-{tool}]")
    want = "xray" if tool in INSIDE_GHOST_COLOR else "solid"
    assert page.locator(f"[data-role=shop-view-switch] [data-value={want}]").get_attribute("aria-checked") == "true", (tool, want)
    assert page.locator(".stage").get_attribute("data-view") == want, (tool, want)
    if setup:
        setup()
    page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", point)
    page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
    title = page.locator("[data-role=hand-preview] b").inner_text()
    shot = OUT / f"workshop_{tool}_1280x720.png"
    page.screenshot(path=str(shot))
    if tool in INSIDE_GHOST_COLOR:
        n = _stage_ghost_pixels(shot, page.locator(".stage-canvas").bounding_box(), INSIDE_GHOST_COLOR[tool])
        assert n > 0, f"{tool} ghost ({INSIDE_GHOST_COLOR[tool]}) not visible in {shot.name}"
    page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
    page.get_by_role("button", name="All tools").click()
    assert page.locator(".stage").get_attribute("data-view") == "solid", (tool, "not restored to solid")
    return title


def _tools_apply(page) -> float:
    """Apply changes; the part's volume change (mm³)."""
    before = page.evaluate("() => [fdmUI.store.get().part.volume, fdmUI.store.get().design.length]")
    page.locator("[data-role=shop-batch]").get_by_role("button", name="Apply changes").click()
    page.wait_for_function(f"() => fdmUI.store.get().design.length > {before[1]} && !fdmUI.store.get().pending.length", timeout=300_000)
    return page.evaluate("() => fdmUI.store.get().part.volume") - before[0]


def _tools_step(page) -> list[str]:
    """Download the changed part as STEP; the notes on changes that weren't made exactly."""
    with page.expect_download(timeout=300_000) as dl:
        page.get_by_role("button", name="Download STEP").click()
    assert open(dl.value.path(), "rb").read().startswith(b"ISO-10303-21")
    return page.locator("[data-role=shop-download] .ui-hint").all_inner_texts()


def check_new_ui_workshop_turn(browser, site: str) -> str:
    """Which way up? (T-729): in the Tools mode the part turns before the tools: a quarter turn swaps its height and
    depth and the check runs again, the STEP write-back turns the CAD solid the same way, a clicked flat face goes down
    onto the bed (a click off a flat face says so), Back to as in your file undoes it, one of the engine's best ways up
    shows on the bed while pointed at and turns the part when clicked, and waiting changes lock the turn."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    part = "() => fdmUI.store.get().part"
    turned_box = """() => { const p = fdmUI.services.stage.partTriangles(); const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
      for (let i = 0; i < p.length; i += 3) for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], p[i + k]); hi[k] = Math.max(hi[k], p[i + k]); }
      return [lo, hi]; }"""
    near = lambda a, b, tol=0.2: all(abs(x - y) <= tol for x, y in zip(a, b))
    try:
        _tools_open(page, site, "Wall hook", "hook.step")
        box = page.locator("[data-role=shop-turn]")
        assert "Which way up?" in box.inner_text() and "as it lies in your file" in box.inner_text(), box.inner_text()
        size0 = page.evaluate(part)["size"]
        # A quarter turn: height and depth swap, the problems come back for the turned part.
        page.locator("[data-role=shop-turn-forward]").click()
        page.wait_for_function("() => fdmUI.store.get().part.turn", timeout=120_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        size1 = page.evaluate(part)["size"]
        assert near(size1, [size0[0], size0[2], size0[1]]), (size0, size1)
        assert "turned from how it lies" in page.locator("[data-role=shop-turn-now]").inner_text()
        # The STEP write-back turns the CAD solid the same way as the part shown.
        shown = page.evaluate(turned_box)
        written = page.evaluate("""async () => { const src = fdmUI.services.getPart(); const { stepWithEdits } = await import(new URL('stepwrite.js', location.href).href);
          const r = await stepWithEdits(src.stepBytes, src.stepVolume, src.stepEdits); const p = r.soup; const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
          for (let i = 0; i < p.length; i += 3) for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], p[i + k]); hi[k] = Math.max(hi[k], p[i + k]); }
          return { box: [lo, hi], notes: r.notes }; }""")
        assert near(written["box"][0], shown[0]) and near(written["box"][1], shown[1]), (written["box"], shown)
        assert written["notes"] == [], written["notes"]
        # Put a face on the bed: a click off a flat face says so; a flat face whose outside points +X goes down.
        pick = "(hit) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn(hit))"
        page.locator("[data-role=shop-turn-face]").click()
        page.wait_for_selector("[data-role=shop-turn-pick]")
        page.evaluate(pick, {"kind": "edge", "point": [0, 0, 0], "info": {}})
        page.wait_for_function("() => document.querySelector('[data-role=shop-turn-pick]')?.textContent.includes(\"isn't on a flat face\")")
        page.evaluate(pick, {"kind": "face", "region": 0, "point": [0, 0, 0], "info": {"kind": "flat", "normal": [1, 0, 0]}})
        page.wait_for_function(f"() => Math.abs(fdmUI.store.get().part.size[2] - {size1[0]}) < 0.2", timeout=120_000)
        assert page.locator("[data-role=shop-turn-pick]").count() == 0
        # Back to as in your file.
        page.wait_for_selector("[data-role=shop-turn-reset]:not([disabled])", timeout=240_000)
        page.locator("[data-role=shop-turn-reset]").click()
        page.wait_for_function("() => !fdmUI.store.get().part.turn", timeout=120_000)
        assert near(page.evaluate(part)["size"], size0), (size0, page.evaluate(part)["size"])
        assert page.evaluate("() => fdmUI.services.getPart().stepEdits.length") == 0
        # Rotate (T-756): OrcaSlicer-style rings on the part. Dragging the red ring a quarter turn round X, out over its
        # scale (15° steps), tips the shown part; Apply turn turns the real part: height and depth swap.
        page.wait_for_selector("[data-role=shop-turn-rotate]:not([disabled])", timeout=240_000)
        page.locator("[data-role=shop-turn-rotate]").click()
        page.wait_for_selector("[data-role=shop-turn-rotating]")
        assert page.locator("[data-role=shop-turn-apply]").is_disabled()
        ring_at = """([deg, out]) => { const st = fdmUI.services.stage, g = st.scene.getObjectByName("rotate-gizmo");
          const c = g.position, r = g.children[0].geometry.parameters.radius * out, a = deg * Math.PI / 180;
          const p = c.clone(); p.y += Math.cos(a) * r; p.z += Math.sin(a) * r; p.project(st.camera);
          const b = st.canvas.getBoundingClientRect(); return [b.left + (p.x + 1) / 2 * b.width, b.top + (1 - p.y) / 2 * b.height]; }"""
        x, y = page.evaluate(ring_at, [45, 1.0])
        page.mouse.move(x, y)
        page.mouse.down()
        for deg in range(50, 140, 5):
            page.mouse.move(*page.evaluate(ring_at, [deg, 1.12]))
        assert page.locator(".gizmo-angle").inner_text() == "+90°", page.locator(".gizmo-angle").inner_text()
        page.screenshot(path=str(OUT / "tools_rotate_1280x720.png"))
        page.mouse.up()
        page.wait_for_selector("[data-role=shop-turn-apply]:not([disabled])")
        page.locator("[data-role=shop-turn-apply]").click()
        page.wait_for_function("() => fdmUI.store.get().part.turn", timeout=120_000)
        assert near(page.evaluate(part)["size"], [size0[0], size0[2], size0[1]]), (size0, page.evaluate(part)["size"])
        assert page.evaluate("() => fdmUI.store.get().part.turn[0][0]") == 1
        page.wait_for_selector("[data-role=shop-turn-reset]:not([disabled])", timeout=240_000)
        page.locator("[data-role=shop-turn-reset]").click()
        page.wait_for_function("() => !fdmUI.store.get().part.turn", timeout=120_000)
        # The engine's best ways up: shown on the bed while pointed at, the part turns that way on a click.
        page.wait_for_selector("[data-role=shop-turn-best]:not([disabled])", timeout=240_000)
        page.locator("[data-role=shop-turn-best]").click()
        page.wait_for_selector("[data-role=shop-turn-option]", timeout=240_000)
        option = page.locator("[data-role=shop-turn-option]").first
        option.hover()
        assert page.evaluate("() => fdmUI.services.stage.oriented") is not None
        page.screenshot(path=str(OUT / "tools_turn_1280x720.png"))
        name = option.inner_text().split(":")[0]
        option.click()
        page.wait_for_function("() => fdmUI.store.get().part.turnName || (!fdmUI.store.get().part.turn && !document.querySelector('[data-role=shop-turn-option]'))", timeout=120_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        now = page.locator("[data-role=shop-turn-now]").inner_text()
        assert name in now or "as it lies in your file" in now, (name, now)  # the best way may be the way it lies
        # Waiting changes lock the turn (they're placed in the part as it is now).
        page.evaluate("() => fdmUI.store.set({ pending: [{ id: 'x', kind: 'design', title: 'x', edits: [] }] })")
        page.wait_for_selector("[data-role=shop-turn-locked]")
        assert page.locator("[data-role=shop-turn-forward]").count() == 0
        page.evaluate("() => fdmUI.store.set({ pending: [] })")
        page.wait_for_selector("[data-role=shop-turn-forward]")
        assert not errors, errors
        return f"turned {size0} → {size1}, STEP turned the same way, face on the bed, back, best way up '{name}', locked while changes wait"
    finally:
        page.close()


def check_new_ui_workshop_picker(browser, site: str) -> str:
    """The Tools mode's clicks on the part (T-730): the face regions every hover and click needs come before the check
    (behind it they waited for all of it, minutes on a big part, and the tools seemed dead), and a Cancel while they
    wait asks for them again once the engine has the part back (before, no face ever lit up again for that part). A tool
    opened while the check runs stops it, so its clicks don't wait for all of it; the check runs again on the list."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        # Note whether the picker had its faces when the problems list first showed.
        page.evaluate("""() => { window.__facesAtProblems = null; new MutationObserver((_, obs) => {
          if (document.querySelector('[data-role=shop-problems]')) { window.__facesAtProblems = Boolean(fdmUI.services.picker.data); obs.disconnect(); }
        }).observe(document.body, { childList: true, subtree: true }); }""")
        page.get_by_role("button", name="Advanced design tools").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        assert page.evaluate("() => window.__facesAtProblems") is True, "the check finished before the faces came"
        # Cancel while the faces wait: they still come, and a click on a face reaches the open tool.
        page.evaluate("() => fdmUI.go('part')")
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Mushroom").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' && fdmUI.store.get().part?.name === 'mushroom.step'", timeout=240_000)
        if not page.evaluate("() => Boolean(fdmUI.services.picker.data)"):
            page.evaluate("() => fdmUI.services.engine.cancel()")
        page.locator("[data-tool=hole]").click()
        page.wait_for_selector("[data-role=hand-hole]")
        page.wait_for_function("() => Boolean(fdmUI.services.picker.data)", timeout=120_000)
        top = page.evaluate("""() => { const pk = fdmUI.services.picker; const i = pk.data.regions.findIndex((r) => r.kind === 'flat' && r.normal[2] > 0.9);
          const r = pk.data.regions[i]; return pk.toClient(r.centroid); }""")
        page.mouse.move(top["x"] - 4, top["y"] - 4)
        page.mouse.move(top["x"], top["y"])
        page.wait_for_function("() => fdmUI.services.picker.hit !== null", timeout=10_000)
        page.mouse.click(top["x"], top["y"])
        page.wait_for_function("() => !document.querySelector('[data-role=hand-hole] .sim-running') && document.querySelector('[data-role=hand-preview]')",
                               timeout=120_000)
        # Opening the tool stopped the check (a click would wait for all of it); back on the list it runs again.
        page.locator(".shop-hand").get_by_role("button", name="All tools").click()
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        assert not [e for e in errors if e != "Cancelled"], errors
        return "faces before the check; a tool opened during the check stops it, faces come back and a click reaches the tool; the check runs again on the list"
    finally:
        page.close()


def check_new_ui_workshop_more(browser, site: str) -> str:
    """The Tools mode's second round of hand tools (T-666 …), each on a sample opened as STEP, applied and written back
    into the STEP: the 45° fill under the mushroom's cap (T-666), a nut hole through it (T-667), a teardrop and a flat roof on the hole block (T-668), gussets in the L-bracket's corner (T-669),
    mouse ears on its base (T-670), counterbore bridge steps and cover on the counterbore block (T-671),
    magnet pockets (open, closed with pause layer, side slot) on the L-bracket (T-672), Split on an edited bar (T-674),
    and placed 0° / 45° cuts with pins and dovetail on the dumbbell (T-675)."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    done = []
    try:
        _tools_open(page, site, "Mushroom", "mushroom.step")
        groups = page.locator("[data-role=shop-tools] .shop-group h4").all_inner_texts()
        assert len(groups) == 4, groups
        # T-683: every tool card has its inline SVG icon.
        card_count = page.locator("[data-role=shop-tools] [data-tool]").count()
        icon_count = page.locator("[data-role=shop-tools] [data-tool] svg[data-icon]").count()
        assert card_count >= 20 and icon_count == card_count, (card_count, icon_count)
        # T-728: pointing at a card plays its worked example above the list; keyboard focus does the same, and the
        # example stays in view while the list scrolls to its last card.
        assert "Point at a tool" in page.locator("[data-role=shop-demo]").inner_text()
        page.locator("[data-tool=sidebrace]").hover()
        page.wait_for_selector("[data-role=shop-demo][data-demo=sidebrace] [data-role=tool-demo] svg .td-click")
        demo_text = page.locator("[data-role=shop-demo]").inner_text()
        assert "Breakaway side brace" in demo_text and "wobble" in demo_text, demo_text
        page.locator("[data-tool=magnet]").focus()
        page.wait_for_selector("[data-role=shop-demo][data-demo=magnet] [data-role=tool-demo]")
        page.locator("[data-tool=knurl]").scroll_into_view_if_needed()
        page.locator("[data-tool=knurl]").hover()
        page.wait_for_selector("[data-role=shop-demo][data-demo=knurl]")
        demo_box = page.locator("[data-role=shop-demo]").bounding_box()
        panel_box = page.locator(".panel-body").bounding_box()
        assert demo_box and panel_box and demo_box["y"] >= panel_box["y"] - 1 and demo_box["y"] + demo_box["height"] <= panel_box["y"] + panel_box["height"], (demo_box, panel_box)
        page.screenshot(path=str(OUT / "tools_demo_hover.png"))
        title = _tools_place(page, "ledge", [12, 12, 20])
        assert title == "45° fill under this ledge", title
        added = _tools_apply(page)
        assert abs(added - 13500) < 500, added  # a 45° slope from the stem out to the cap's edge, all round
        done.append(f"{title} +{added:.0f} mm³")
        # Screw hole (T-667) + edge-distance placement (T-685): an M3 nut from the cap's top (40 × 40 mm square,
        # x ∈ [-20, 20], y ∈ [-20, 20], z = 26). Click, type 10 / 15 mm from the edges, flip edge, centre, check phone
        # width, then type 10 / 10 mm and apply through the cap and new fill.
        page.locator("[data-tool=hole]").click()
        page.wait_for_selector("[data-role=hand-hole]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        assert page.locator("[data-role=tool-pic][data-tool=hole] svg").count() == 1
        page.get_by_role("radio", name="Nut").click()
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-5, -5, 26])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        page.wait_for_selector("[data-role=place-edges]", timeout=60_000)
        assert page.locator("[data-role=place-dist-u]").input_value() == "15"
        assert page.locator("[data-role=place-dist-v]").input_value() == "15"
        page.locator("[data-role=place-dist-u]").fill("10")
        page.locator("[data-role=place-dist-v]").fill("15")
        page.locator("[data-role=place-dist-v]").press("Enter")
        page.wait_for_function(
            "() => !document.querySelector('[data-role=hand-hole] .sim-running') && document.querySelector('[data-role=hand-preview]')",
            timeout=120_000,
        )
        assert page.locator("[data-role=place-dist-u]").input_value() == "10"
        assert page.locator("[data-role=place-dist-v]").input_value() == "15"
        # Flip edge 1 to measure from the opposite edge (40 - 10 = 30), then back.
        page.locator("[data-role=place-flip-u]").click()
        assert page.locator("[data-role=place-dist-u]").input_value() == "30"
        page.locator("[data-role=place-flip-u]").click()
        assert page.locator("[data-role=place-dist-u]").input_value() == "10"
        # Fits phone width (390 px): panel and placement box do not overflow horizontally and inputs stay usable.
        fits_phone = page.evaluate("""() => {
          const panel = document.querySelector('.panel');
          const el = document.querySelector('[data-role=place-edges]');
          const inp = document.querySelector('[data-role=place-dist-u]');
          if (!panel || !el || !inp) return { ok: false };
          const er = el.getBoundingClientRect(), ir = inp.getBoundingClientRect(), pr = panel.getBoundingClientRect();
          return {
            ok: pr.width <= 390 && el.scrollWidth <= el.clientWidth + 1 && er.width <= 390 && ir.width >= 60,
            panelW: pr.width, boxW: er.width, scrollW: el.scrollWidth, clientW: el.clientWidth, inputW: ir.width,
          };
        }""")
        assert fits_phone["ok"], f"edge-distance placement overflows 390 px phone width: {fits_phone}"
        # Centre button moves to (20, 20), then type 10 / 10 mm and add to batch.
        page.locator("[data-role=place-centre]").click()
        page.wait_for_function("() => document.querySelector('[data-role=place-dist-u]')?.value === '20'", timeout=60_000)
        assert page.locator("[data-role=place-dist-v]").input_value() == "20"
        page.locator("[data-role=place-dist-u]").fill("10")
        page.locator("[data-role=place-dist-v]").fill("10")
        page.locator("[data-role=place-dist-v]").press("Enter")
        page.wait_for_function(
            "() => !document.querySelector('[data-role=hand-hole] .sim-running') && document.querySelector('[data-role=hand-preview]')",
            timeout=120_000,
        )
        title = page.locator("[data-role=hand-preview] b").inner_text()
        assert title == "M3 bolt hole with nut pocket", title
        # T-683: size & wall-left labels pinned to the ghost follow the camera when it turns.
        hole_labels = page.locator("[data-role=ghost-labels] [data-role=ghost-label]").all_inner_texts()
        assert any("Ø" in s for s in hole_labels) and any("Wall left" in s for s in hole_labels), hole_labels
        pos_iso = page.evaluate("() => { const e = document.querySelector('[data-role=ghost-labels]'); return [Number(e?.dataset.x), Number(e?.dataset.y)]; }")
        page.evaluate("() => fdmUI.services.stage.view('top')")
        pos_top = page.evaluate("() => { const e = document.querySelector('[data-role=ghost-labels]'); return [Number(e?.dataset.x), Number(e?.dataset.y)]; }")
        page.evaluate("() => fdmUI.services.stage.view('iso')")
        assert abs(pos_iso[0] - pos_top[0]) + abs(pos_iso[1] - pos_top[1]) > 5, (pos_iso, pos_top)
        shot_h = OUT / "workshop_hole_1280x720.png"
        page.screenshot(path=str(shot_h))
        assert _stage_ghost_pixels(shot_h, page.locator(".stage-canvas").bounding_box(), "red") > 0
        # Cut view (T-682) slices through the hole centre with a solid cap showing the wall left around it.
        page.locator("[data-role=shop-view-switch] [data-value=cut]").click()
        assert page.locator(".stage").get_attribute("data-view") == "cut"
        assert page.evaluate("() => fdmUI.services.stage.renderer.localClippingEnabled && Boolean(fdmUI.services.stage._cutPart)")
        shot_hc = OUT / "workshop_hole_cut_1280x720.png"
        page.screenshot(path=str(shot_hc))
        assert _stage_ghost_pixels(shot_hc, page.locator(".stage-canvas").bounding_box(), "red") > 0, "hole cut ghost not visible"
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        assert page.locator("[data-role=ghost-labels]").count() == 0
        assert page.evaluate("() => !fdmUI.services.stage.renderer.localClippingEnabled && !fdmUI.services.stage._cutPart")
        # Check the queued edit's exact CAD centre landed at (-10, -10, 26) (10 mm from both edges).
        hole_center = page.evaluate("() => fdmUI.store.get().pending.at(-1)?.edits?.[0]?.intent?.shapes?.[0]?.center")
        assert hole_center and abs(hole_center[0] - (-10.0)) < 0.05 and abs(hole_center[1] - (-10.0)) < 0.05, hole_center
        removed = -_tools_apply(page)
        assert 100 < removed < 250, removed
        done.append(f"{title} −{removed:.0f} mm³ (placed 10/10 mm from edges)")
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append("every change exact in the STEP")
        # Gussets (T-669) are tried on the L-bracket below; first the hole block.
        # Teardrop (T-668) on the hole block's sideways hole along X (both halves, the upright hole cuts it in two),
        # a flat roof on the one along Y.
        _tools_open(page, site, "Hole block", "hole_block.step")
        title = _tools_place(page, "roof", [15, 0, 21])
        assert title == "Teardrop for the sideways Ø12.0 mm hole", title
        title2 = _tools_place(page, "roof", [0, 15, 21], lambda: page.get_by_role("radio", name="Flat roof").click())
        assert title2.startswith("Flat roof"), title2
        removed = -_tools_apply(page)
        assert 150 < removed < 260, removed  # ≈ 138 + 61 mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"teardrop + flat roof −{removed:.0f} mm³, exact in the STEP")
        # Gussets (T-669): three in the L-bracket's inside corner.
        _tools_open(page, site, "L-bracket", "l_bracket.step")
        title = _tools_place(page, "gussets", [-24.5, 0, 5.5])
        assert title == "3 gussets in this corner", title
        added = _tools_apply(page)
        assert abs(added - 288) < 20, added
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title} +{added:.0f} mm³, exact in the STEP")
        # Mouse ears (T-670): one at a clicked corner of the L-bracket's base, then at every sharp corner (the first
        # one's corner again: the plastic counts once), one layer on the bed.
        title = _tools_place(page, "ears", [29.5, 14.5, 0.2])
        assert title == "Mouse ear at this corner", title
        page.locator("[data-tool=ears]").click()
        page.get_by_role("radio", name="All sharp corners").click()
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        every = page.locator("[data-role=hand-preview] b").inner_text()
        assert every == "Mouse ears at 4 corners", every
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        added = _tools_apply(page)
        assert abs(added - 47.05) < 2, added
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"mouse ears at 4 corners +{added:.1f} mm³, exact in the STEP")
        # Magnet pocket (T-672): open, closed (reporting pause layer 23) and side slot on the L-bracket's 5 mm base.
        title = _tools_place(page, "magnet", [-8, 0, 5])
        assert title == "Open magnet pocket (Ø6 × 2 mm)", title
        page.locator("[data-tool=magnet]").click()
        page.wait_for_selector("[data-role=hand-magnet]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.get_by_role("radio", name="Closed (pause)").click()
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [22, -7, 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        preview = page.locator("[data-role=hand-preview]").inner_text()
        assert "Closed magnet pocket (Ø6 × 2 mm)" in preview and "layer 23" in preview, preview
        # T-684: 2D layer view shows the exact pause layer reported by the engine (layer 23) and scrubs into the cavity.
        page.wait_for_selector("[data-role=layer-view][data-kind=magnet] svg", timeout=60_000)
        lv_mag = page.locator("[data-role=layer-view][data-kind=magnet]")
        assert lv_mag.get_attribute("data-pause-layer") == "23"
        assert lv_mag.get_attribute("data-layer") == "23" and lv_mag.get_attribute("data-pause") == "true"
        assert "layer 23" in page.locator("[data-role=layer-pause-badge]").inner_text()
        page.locator("[data-role=layer-tick][data-layer='22']").click()
        assert lv_mag.get_attribute("data-layer") == "22" and lv_mag.get_attribute("data-pause") == "false"
        page.locator("[data-role=layer-tick][data-layer='23']").click()
        assert lv_mag.get_attribute("data-layer") == "23"
        shot_mc = OUT / "workshop_magnet_closed_1280x720.png"
        page.screenshot(path=str(shot_mc))
        assert _stage_ghost_pixels(shot_mc, page.locator(".stage-canvas").bounding_box(), "red") > 0, "closed magnet ghost not visible"
        # Cut view (T-682) on the closed magnet pocket: plane through feature centre, square to clicked face,
        # slider shifts it along its normal, Turn 90° rotates it 90° about face normal, controls fit 390 px width.
        page.locator("[data-role=shop-view-switch] [data-value=cut]").click()
        assert page.locator(".stage").get_attribute("data-view") == "cut"
        cut_info = page.evaluate("""() => {
          const st = fdmUI.services.stage;
          const p = st.clipPlane, cs = st.cutState;
          const dist = Math.abs(p.distanceToPoint(cs.originGeo.clone().applyMatrix4(st.part.group.matrixWorld)));
          const dotFace = Math.abs(p.normal.dot(cs.faceNormal));
          return { clip: st.renderer.localClippingEnabled, cap: Boolean(st._cutPart), dist, dotFace,
                   n: p.normal.toArray(), c: p.constant };
        }""")
        assert cut_info["clip"] and cut_info["cap"], cut_info
        assert cut_info["dist"] < 0.05 and cut_info["dotFace"] < 1e-4, cut_info
        assert page.locator("[data-role=tool-pic][data-tool=magnet] svg").count() == 1
        mag_labels = page.locator("[data-role=ghost-labels] [data-role=ghost-label]").all_inner_texts()
        assert any("Ø" in s for s in mag_labels) and any("pause at layer 23" in s for s in mag_labels) and any("Wall left" in s for s in mag_labels), mag_labels
        shot_mcut = OUT / "workshop_magnet_cut_1280x720.png"
        page.screenshot(path=str(shot_mcut))
        assert _stage_ghost_pixels(shot_mcut, page.locator(".stage-canvas").bounding_box(), "red") > 0, "closed magnet cut ghost not visible"
        # Move the slider along the plane normal and verify the plane shifts and readout updates.
        page.locator("[data-role=shop-cut-slider]").fill("2")
        page.locator("[data-role=shop-cut-slider]").dispatch_event("input")
        c_moved = page.evaluate("() => fdmUI.services.stage.clipPlane.constant")
        assert abs(c_moved - cut_info["c"]) > 1.5, (cut_info["c"], c_moved)
        assert "2.0" in page.locator("[data-role=shop-cut-val]").inner_text()
        # Turn 90° about the face normal: new normal is perpendicular to the previous one and offset resets to 0.
        page.locator("[data-role=shop-cut-turn]").click()
        turned = page.evaluate("""() => {
          const p = fdmUI.services.stage.clipPlane, cs = fdmUI.services.stage.cutState;
          return { n: p.normal.toArray(), dotFace: Math.abs(p.normal.dot(cs.faceNormal)), off: cs.offset };
        }""")
        dot_90 = abs(sum(a * b for a, b in zip(cut_info["n"], turned["n"])))
        assert dot_90 < 1e-4 and turned["dotFace"] < 1e-4 and turned["off"] == 0, (cut_info["n"], turned)
        page.screenshot(path=str(OUT / "workshop_magnet_cut_90_1280x720.png"))
        # Phone width (390 px): view switch and Cut bar fit cleanly inside a 390 px stage without overflow.
        fit_390 = page.evaluate("""() => {
          const st = document.querySelector('.stage');
          const prev = [st.style.width, st.style.maxWidth, st.style.flex];
          st.style.width = '390px'; st.style.maxWidth = '390px';
          const sr = st.getBoundingClientRect();
          const sw = document.querySelector('[data-role=shop-view-switch]').getBoundingClientRect();
          const cut = document.querySelector('[data-role=shop-cut]').getBoundingClientRect();
          const sl = document.querySelector('[data-role=shop-cut-slider]').getBoundingClientRect();
          const tn = document.querySelector('[data-role=shop-cut-turn]').getBoundingClientRect();
          [st.style.width, st.style.maxWidth, st.style.flex] = prev;
          return {
            stageW: sr.width,
            swOk: sw.left >= sr.left - 1 && sw.right <= sr.right + 1 && sw.width <= 390,
            cutOk: cut.left >= sr.left - 1 && cut.right <= sr.right + 1 && cut.width <= 390,
            slW: sl.width, tnW: tn.width,
          };
        }""")
        assert fit_390["swOk"] and fit_390["cutOk"] and fit_390["slW"] >= 80 and fit_390["tnW"] >= 40, fit_390
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        assert page.locator("[data-role=shop-cut]").count() == 0
        title3 = _tools_place(page, "magnet", [22, 8, 5], lambda: page.get_by_role("radio", name="Side slot").click())
        assert title3 == "Side magnet slot (Ø6 × 2 mm)", title3
        removed = -_tools_apply(page)
        assert 240 < removed < 275, removed  # ≈ 63.4 (open) + 63.4 (closed) + 130.8 (slot) mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"magnet open + closed (layer 23) + slot −{removed:.0f} mm³, exact in the STEP")
        # Snap-fit clip & matching catch (T-676): clip flat on the bed on the L-bracket's back wall (warns for PLA),
        # plus its matching catch higher up the same wall; both exact in the STEP.
        page.locator("[data-tool=clip]").click()
        page.wait_for_selector("[data-role=hand-clip]")
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-30, 0, 3])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        preview = page.locator("[data-role=hand-preview]").inner_text()
        assert "Snap-fit clip (12 × 6 mm)" in preview and "brittle" in preview, preview
        page.screenshot(path=str(OUT / "workshop_clip_1280x720.png"))
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        title_catch = _tools_place(page, "clip", [-30, 0, 16], lambda: page.get_by_role("radio", name="Matching catch").click())
        assert title_catch.startswith("Snap-fit catch"), title_catch
        net_clip = _tools_apply(page)
        assert 65 < net_clip < 95, net_clip  # ≈ +119.1 (clip) − 37.8 (catch) mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"snap-fit clip + catch +{net_clip:.0f} mm³ (PLA warning), exact in the STEP")
        # Living hinge (T-678): PLA gets a plain no with why; switching to PETG allows cutting a 1.5 mm fold slot
        # across the L-bracket's flat base leaving a 2-layer (0.40 mm) strip on the bed, exact in the STEP.
        page.locator("[data-tool=hinge]").click()
        page.wait_for_selector("[data-role=hinge-no-material]")
        no_pla = page.locator("[data-role=hinge-no-material]").inner_text()
        assert "PLA" in no_pla and "cracks" in no_pla, no_pla
        page.get_by_role("button", name="All tools").click()
        page.evaluate("() => { const p = fdmUI.store.get().profile ?? {}; fdmUI.store.set({ profile: { ...p, material: 'petg' } }); }")
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        title_hinge = _tools_place(page, "hinge", [0, 0, 5])
        assert title_hinge == "Living hinge (1.5 mm gap, 0.40 mm strip)", title_hinge
        removed_hinge = -_tools_apply(page)
        assert abs(removed_hinge - 207) < 10, removed_hinge  # 30 × 1.5 × (5.0 − 0.4) = 207 mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"living hinge −{removed_hinge:.0f} mm³ (PLA refused, PETG 0.40 mm strip), exact in the STEP")
        # Counterbore bridge (T-671): two M3 counterbores opening at the bottom — 2-layer steps on the left,
        # 1-layer cover on the right, both exact in the STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "counterbore_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'counterbore_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        # Counterbore bridge steps in See-through and Cut view (T-671, T-681, T-682).
        page.locator("[data-tool=bridge]").click()
        page.wait_for_selector("[data-role=hand-bridge]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-10 + 3.25, 0, 1.7])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title = page.locator("[data-role=hand-preview] b").inner_text()
        assert title == "Bridge steps for the Ø6.5 → Ø3.4 mm counterbore", title
        # T-684: 2D layer view shows the two crossing bridge layers from the engine slicer.
        page.wait_for_selector("[data-role=layer-view][data-kind=bridge] svg", timeout=60_000)
        assert page.locator("[data-role=layer-view] [data-role=layer-tick]").count() >= 4
        assert page.locator("[data-role=layer-view] path.lv-edit-add").count() >= 1
        page.locator("[data-role=layer-tick]").nth(2).click()
        assert "90°" in page.locator("[data-role=layer-caption]").inner_text()
        page.locator("[data-role=shop-view-switch] [data-value=cut]").click()
        assert page.locator(".stage").get_attribute("data-view") == "cut"
        shot_bc = OUT / "workshop_bridge_cut_1280x720.png"
        page.screenshot(path=str(shot_bc))
        assert _stage_ghost_pixels(shot_bc, page.locator(".stage-canvas").bounding_box(), "green") > 0, "bridge cut ghost not visible"
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        assert page.locator(".stage").get_attribute("data-view") == "solid"
        title2 = _tools_place(page, "bridge", [10 + 3.25, 0, 1.7], lambda: page.get_by_role("radio", name="1-layer cover").click())
        assert title2 == "One-layer cover for the Ø6.5 → Ø3.4 mm counterbore", title2
        added = _tools_apply(page)
        assert abs(added - 13.39) < 0.6, added  # ≈ 6.75 (steps) + 6.64 (cover) mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"counterbore steps + cover +{added:.1f} mm³, exact in the STEP")
        # Split in Tools mode (T-674): apply a bolt hole on a 300 mm bar, then split the edited part and download pieces.
        # Also verify Hollow (T-677) explains plainly that STL parts need a STEP file.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "long_bar.stl", "mimeType": "model/stl", "buffer": _bar_stl(300, 30, 20)}])
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'long_bar.stl' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=hollow]").click()
        page.wait_for_selector("[data-role=hollow-need-step]")
        assert "STEP" in page.locator("[data-role=hollow-need-step]").inner_text()
        page.get_by_role("button", name="All tools").click()
        _tools_place(page, "hole", [50, 15, 20], lambda: (
            page.get_by_role("radio", name="Bolt").click(),
            page.get_by_role("radio", name="M5").click(),
        ))
        removed = -_tools_apply(page)
        assert 400 < removed < 650, removed
        edited_vol = page.evaluate("() => fdmUI.store.get().part.volume")
        page.locator("[data-tool=split]").click()
        page.wait_for_selector("[data-role=hand-split]")
        page.get_by_role("button", name="Find the cut").click()
        page.wait_for_selector(".tools-list li", timeout=180_000)
        assert page.locator(".tools-list li").count() == 2
        assert page.evaluate("() => fdmUI.services.stage.field != null"), "split pieces not shown"
        dls = []
        on_dl = lambda d: dls.append(d)
        page.on("download", on_dl)
        try:
            with page.expect_download(timeout=120_000):
                page.get_by_role("button", name="Download the").click()
            for _ in range(40):
                if len(dls) >= 3:
                    break
                page.wait_for_timeout(100)
        finally:
            page.remove_listener("download", on_dl)
        by_name = {d.suggested_filename: open(d.path(), "rb").read() for d in dls}
        assert {"long_bar_dfm_piece_1.stl", "long_bar_dfm_piece_2.stl", "long_bar_dfm_pin.stl"} <= set(by_name), list(by_name)
        pieces_vol = _stl_volume(by_name["long_bar_dfm_piece_1.stl"]) + _stl_volume(by_name["long_bar_dfm_piece_2.stl"])
        assert 250 < edited_vol - pieces_vol < 450, (edited_vol, pieces_vol)
        assert pieces_vol < 180_000 - 700, pieces_vol
        assert _stl_volume(by_name["long_bar_dfm_pin.stl"]) > 100
        page.get_by_role("button", name="All tools").click()
        assert page.evaluate("() => fdmUI.services.stage.field == null"), "split view not cleared"
        done.append(f"split in Tools: 2 pieces + pin ({pieces_vol:.0f} mm³, reflects M5 hole)")
        # Placed split (T-675): click the dumbbell to place a cut plane (0° and turned 45°), move it, get pieces with pin holes and a 45° dovetail.
        _tools_open(page, site, "Dumbbell", "dumbbell.step")
        orig_vol = page.evaluate("() => fdmUI.store.get().part.volume")
        page.locator("[data-tool=split]").click()
        page.wait_for_selector("[data-role=hand-split]")
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [2, 0, 18])
        page.wait_for_selector("[data-role=split-slider]", timeout=60_000)
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 1, "cut plane preview not shown"
        page.get_by_role("button", name="Split here").click()
        page.wait_for_selector(".tools-list li", timeout=180_000)
        assert page.locator(".tools-list li").count() == 2
        assert page.evaluate("() => fdmUI.services.stage.field != null"), "placed split pieces not shown"
        dls0 = []
        on_dl0 = lambda d: dls0.append(d)
        page.on("download", on_dl0)
        try:
            with page.expect_download(timeout=120_000):
                page.get_by_role("button", name="Download the").click()
            for _ in range(40):
                if len(dls0) >= 3:
                    break
                page.wait_for_timeout(100)
        finally:
            page.remove_listener("download", on_dl0)
        by0 = {d.suggested_filename: open(d.path(), "rb").read() for d in dls0}
        assert {"dumbbell_piece_1.stl", "dumbbell_piece_2.stl", "dumbbell_pin.stl"} <= set(by0), list(by0)
        vol0 = _stl_volume(by0["dumbbell_piece_1.stl"]) + _stl_volume(by0["dumbbell_piece_2.stl"])
        assert 250 < orig_vol - vol0 < 420, (orig_vol, vol0)  # 2 pins = 4 holes (~332 mm³)
        # Turn the plane 45°, move it to 0 mm, split with pins and download.
        page.get_by_role("radio", name="45°").click()
        assert page.evaluate("() => fdmUI.services.stage.field == null && fdmUI.services.stage.ghosts.length === 1")
        page.locator("[data-role=split-slider]").fill("0")
        page.locator("[data-role=split-slider]").dispatch_event("change")
        page.get_by_role("button", name="Split here").click()
        page.wait_for_selector(".tools-list li", timeout=180_000)
        assert "45°" in page.locator("[data-role=hand-split]").inner_text()
        dls45 = []
        on_dl45 = lambda d: dls45.append(d)
        page.on("download", on_dl45)
        try:
            with page.expect_download(timeout=120_000):
                page.get_by_role("button", name="Download the").click()
            for _ in range(40):
                if len(dls45) >= 3:
                    break
                page.wait_for_timeout(100)
        finally:
            page.remove_listener("download", on_dl45)
        by45 = {d.suggested_filename: open(d.path(), "rb").read() for d in dls45}
        assert {"dumbbell_piece_1.stl", "dumbbell_piece_2.stl", "dumbbell_pin.stl"} <= set(by45), list(by45)
        vol45 = _stl_volume(by45["dumbbell_piece_1.stl"]) + _stl_volume(by45["dumbbell_piece_2.stl"])
        assert 250 < orig_vol - vol45 < 420, (orig_vol, vol45)
        # Switch to dovetail on the 45° cut.
        page.get_by_role("radio", name="Dovetail").click()
        page.get_by_role("button", name="Split here").click()
        page.wait_for_selector(".tools-list li", timeout=180_000)
        assert "dovetail" in page.locator("[data-role=hand-split]").inner_text()
        page.get_by_role("button", name="All tools").click()
        assert page.evaluate("() => fdmUI.services.stage.field == null && fdmUI.services.stage.ghosts.length === 0")
        done.append(f"placed split: 0° ({vol0:.0f} mm³) + 45° ({vol45:.0f} mm³) + 45° dovetail")
        # Hollow solid block (T-677): open the 40 × 30 × 20 mm STEP block, open its top face to 2 mm walls,
        # verify the analytic volume drop (24000 -> 7152 mm³, −16848 mm³) and download the hollowed STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        title_hollow = _tools_place(page, "hollow", [0, 0, 20])
        assert title_hollow == "Hollow out (2 mm walls, open face)", title_hollow
        removed_hollow = -_tools_apply(page)
        assert abs(removed_hollow - 16848) < 50, removed_hollow
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"hollow STEP block −{removed_hollow:.0f} mm³ (2 mm walls, STL explained), exact in the STEP")
        # Elephant-foot chamfer (T-701) + Side nut slot (T-700) on a fresh solid_block.step (40 × 30 × 20 mm),
        # both exact in the STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        # T-701: opening Elephant-foot chamfer auto-previews all bottom edges in one click.
        page.locator("[data-tool=footchamfer]").click()
        page.wait_for_selector("[data-role=hand-footchamfer]")
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_fc = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_fc == "0.5 mm elephant-foot chamfer (all bottom edges)", title_fc
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_fc = -_tools_apply(page)
        assert 14 < removed_fc < 21, removed_fc  # ≈ 17.3 mm³ around the 140 mm perimeter
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_fc} −{removed_fc:.1f} mm³, exact in the STEP")
        # T-700: M3 side nut slot on the same block.
        page.locator("[data-tool=nutslot]").click()
        page.wait_for_selector("[data-role=hand-nutslot]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [12, 8, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_ns = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_ns == "M3 side nut slot", title_ns
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_ns = -_tools_apply(page)
        assert 260 < removed_ns < 340, removed_ns  # bolt hole + 5.8 × 2.7 mm hex slot to y = 15 (reach 7 mm)
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_ns} −{removed_ns:.0f} mm³, exact in the STEP")
        # T-702: Counterbore bridge steps on the side nut slot just cut at [12, 8, 20] (bolt hole wall at x = 13.7, z = 16).
        title_nb = _tools_place(page, "bridge", [12 + 1.7, 8, 16])
        assert "Bridge steps" in title_nb and "slot" in title_nb, title_nb
        added_nb = _tools_apply(page)
        assert 4.0 < added_nb < 14.0, added_nb
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_nb} +{added_nb:.1f} mm³, exact in the STEP")
        # T-703: Mounting boss / PCB standoff with 45° foot + 4 ribs on solid_block.step's top face, exact in the STEP.
        title_boss = _tools_place(page, "boss", [-8, 0, 20], lambda: page.get_by_role("radio", name="Foot + 4 ribs").click())
        assert title_boss == "M3 insert boss (Ø8 × 10 mm)", title_boss
        added_boss = _tools_apply(page)
        assert 480 < added_boss < 560, added_boss
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_boss} +{added_boss:.0f} mm³ (foot + 4 ribs), exact in the STEP")
        # T-704: Rubber foot recess on solid_block.step's bottom bed face (includes 0.5 mm 45° rim chamfer cone),
        # exact in the STEP.
        page.locator("[data-tool=footrecess]").click()
        page.wait_for_selector("[data-role=hand-footrecess]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-10, -5, 0])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_fr = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_fr == "Rubber foot recess (Ø10 × 1.5 mm)", title_fr
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_fr = -_tools_apply(page)
        assert 115 < removed_fr < 145, removed_fr  # ≈ 125.0 (cylinder) + 4.2 (0.5 mm bed rim chamfer) mm³
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_fr} −{removed_fr:.0f} mm³, exact in the STEP")
        # T-705: Keyhole hanger slot on a fresh solid_block.step's top face (45° undercut roof), exact in the STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=keyhole]").click()
        page.wait_for_selector("[data-role=hand-keyhole]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_kh = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_kh == "M4 keyhole slot (Ø9 / 4.5 mm)", title_kh
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_kh = -_tools_apply(page)
        assert 850 < removed_kh < 1250, removed_kh
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_kh} −{removed_kh:.0f} mm³, exact in the STEP")
        # T-706: Zip-tie flush anchor bridge on solid_block.step's top face (offset from keyhole), exact in the STEP.
        page.locator("[data-tool=ziptie]").click()
        page.wait_for_selector("[data-role=hand-ziptie]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.get_by_role("radio", name="Anchor bridge").click()
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [13, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_zt = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_zt == "Zip-tie anchor bridge (3.6 mm tie, 5 mm strap)", title_zt
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_zt = -_tools_apply(page)
        assert 115 < removed_zt < 155, removed_zt
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_zt} −{removed_zt:.0f} mm³, exact in the STEP")
        # T-707: Press-fit crush-rib hole + matching chamfered pin on solid_block.step, both exact in the STEP.
        page.locator("[data-tool=pressfit]").click()
        page.wait_for_selector("[data-role=hand-pressfit]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-13, 8, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_pfh = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_pfh == "Crush-rib press-fit hole (Ø6 mm, 3 ribs)", title_pfh
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_pfh = -_tools_apply(page)
        assert 240 < removed_pfh < 275, removed_pfh
        page.locator("[data-tool=pressfit]").click()
        page.wait_for_selector("[data-role=hand-pressfit]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.get_by_role("radio", name="Press-fit pin").click()
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-13, -8, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_pfp = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_pfp == "Press-fit pin (Ø6 × 8 mm)", title_pfp
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        added_pfp = _tools_apply(page)
        assert 205 < added_pfp < 235, added_pfp
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_pfh} −{removed_pfh:.0f} mm³ + pin +{added_pfp:.0f} mm³, exact in the STEP")
        # T-708: Support-free vent grille (point-up hex + 45° louvre) on enclosure.step's 2 mm walls, exact in the STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "web" / "samples" / "enclosure.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'enclosure.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=vent]").click()
        page.wait_for_selector("[data-role=hand-vent]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-40, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_vh = page.locator("[data-role=hand-preview] b").inner_text()
        assert "Point-up hex vent grille" in title_vh, title_vh
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        title_vl = _tools_place(page, "vent", [40, 0, 20], lambda: page.get_by_role("radio", name="45° louvres").click())
        assert "45° louvre vent grille" in title_vl, title_vl
        removed_v = -_tools_apply(page)
        assert removed_v > 450, removed_v
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"vent hex + 45° louvres −{removed_v:.0f} mm³, exact in the STEP")
        # T-709: Thicken a thin wall on enclosure.step's 2 mm back wall (y = +30 -> 3.0 mm, this side only),
        # exact in the STEP.
        page.locator("[data-tool=thicken]").click()
        page.wait_for_selector("[data-role=hand-thicken]")
        page.get_by_role("radio", name="This side only").click()
        page.locator("[data-role=hand-thicken] input").fill("3")
        page.locator("[data-role=hand-thicken] input").dispatch_event("change")
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 30, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_tw = page.locator("[data-role=hand-preview] b").inner_text()
        assert "Thicken" in title_tw and "3.00 mm" in title_tw, title_tw
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        added_tw = _tools_apply(page)
        assert 2800 < added_tw < 3400, added_tw  # ≈ 1 mm × 80 mm × 38 mm = 3040 mm³ on y = +30 wall
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_tw} +{added_tw:.0f} mm³, exact in the STEP")
        # T-710: Print-in-place hinge with 45° cone pins in PLA on a fresh l_bracket.step (5 mm base -> proud Ø6 mm
        # barrel add + 3 knuckle cuts + 2 revolved 45° cone gap cuts, splitting into 2 shells kept together), exact STEP.
        _tools_open(page, site, "L-bracket", "l_bracket.step")
        page.locator("[data-tool=piphinge]").click()
        page.wait_for_selector("[data-role=hand-piphinge]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 0, 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_pip = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_pip == "Print-in-place hinge (3 knuckles, Ø6 mm)", title_pip
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_pip = -_tools_apply(page)
        # Net volume change ≈ −104 mm³ (both hinged halves kept together, not split & half dropped!).
        assert 70 < removed_pip < 140, removed_pip
        notes = _tools_step(page)
        assert not notes, f"not exact in the STEP: {notes}"
        done.append(f"{title_pip} −{removed_pip:.0f} mm³, exact in the STEP")
        # T-686: Patterns (closed by default) — 4 corner M3 bolt holes (same inset from each edge) and a circle of 6
        # open magnets on mushroom.step, each one edit with N exact CAD shapes, exact in the STEP, undone in one step.
        _tools_open(page, site, "Mushroom", "mushroom.step")
        page.locator("[data-tool=hole]").click()
        page.wait_for_selector("[data-role=hand-hole]")
        page.get_by_role("radio", name="Bolt").click()
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 0, 26])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        page.wait_for_selector("[data-role=place-pattern]", timeout=60_000)
        assert page.locator("[data-role=place-pattern]").get_attribute("open") is None, "Pattern should be closed by default"
        page.locator("[data-role=place-pattern-toggle]").click()
        page.locator("[data-role=place-pattern-kind]").get_by_role("radio", name="4 corners").click()
        page.wait_for_selector("[data-role=place-pat-inset]", timeout=60_000)
        page.locator("[data-role=place-pat-inset]").fill("6")
        page.locator("[data-role=place-pat-inset]").press("Enter")
        page.wait_for_function(
            "() => !document.querySelector('[data-role=hand-hole] .sim-running') && document.querySelector('[data-role=hand-preview] b')?.textContent === '4 × M3 bolt hole'",
            timeout=120_000,
        )
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        assert page.evaluate("() => fdmUI.store.get().pending.at(-1)?.edits?.[0]?.intent?.shapes?.length") == 4
        removed_4h = -_tools_apply(page)
        assert 195 < removed_4h < 245, removed_4h  # 4 × M3 bolt holes through 6 mm cap ≈ 218 mm³
        # Circle of 6 open magnets (Ø6 × 2 mm, R = 12 mm) on the same mushroom cap.
        page.locator("[data-tool=magnet]").click()
        page.wait_for_selector("[data-role=hand-magnet]")
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 0, 26])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        page.wait_for_selector("[data-role=place-pattern]", timeout=60_000)
        assert page.locator("[data-role=place-pattern]").get_attribute("open") is None
        page.locator("[data-role=place-pattern-toggle]").click()
        page.locator("[data-role=place-pattern-kind]").get_by_role("radio", name="Circle").click()
        page.wait_for_selector("[data-role=place-pat-radius]", timeout=60_000)
        page.locator("[data-role=place-pat-radius]").fill("12")
        page.locator("[data-role=place-pat-radius]").press("Enter")
        page.wait_for_function(
            "() => !document.querySelector('[data-role=hand-magnet] .sim-running') && document.querySelector('[data-role=hand-preview] b')?.textContent === '6 × Open magnet pocket (Ø6 × 2 mm)'",
            timeout=120_000,
        )
        mag6_labels = page.locator("[data-role=ghost-labels] [data-role=ghost-label]").all_inner_texts()
        assert any(s.startswith("6 × ") for s in mag6_labels), mag6_labels
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        assert page.evaluate("() => fdmUI.store.get().pending.at(-1)?.edits?.[0]?.intent?.shapes?.length") == 6
        vol_before_6m = page.evaluate("() => fdmUI.store.get().part.volume")
        removed_6m = -_tools_apply(page)
        assert 350 < removed_6m < 410, removed_6m  # 6 × Ø6.2 × 2.1 mm magnet pockets ≈ 380 mm³
        notes = _tools_step(page)
        assert not notes, f"pattern shapes not exact in the STEP: {notes}"
        # One Undo removes all 6 magnets together.
        page.get_by_role("button", name="Undo last change").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 1", timeout=120_000)
        assert abs(page.evaluate("() => fdmUI.store.get().part.volume") - vol_before_6m) < 1
        done.append(f"patterns: 4 corner M3 holes −{removed_4h:.0f} mm³ + circle of 6 magnets −{removed_6m:.0f} mm³ (1-step undo), exact in the STEP")
        # Breakaway side brace (T-688) on hook.step: tipping_risk before -> drops after applying, exact in STEP.
        _tools_open(page, site, "Wall hook", "hook.step")
        assert "base" in page.locator("[data-role=shop-problems]").inner_text().lower() or "tall" in page.locator("[data-role=shop-problems]").inner_text().lower()
        title = _tools_place(page, "sidebrace", [0, -2, 25])
        assert "side brace" in title.lower(), title
        added_brace = _tools_apply(page)
        assert added_brace > 500, added_brace
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.wait_for_selector("[data-role=shop-ds-hint]", timeout=30_000)
        assert "base only 4 mm" not in page.locator("[data-role=shop-problems]").inner_text().lower()
        notes = _tools_step(page)
        assert not notes, f"side brace not exact in STEP: {notes}"
        done.append(f"{title} +{added_brace:.0f} mm³ (tipping dropped), exact in the STEP")
        # Breakaway support walls (T-689) on mushroom.step: overhang reads as supported after re-check, exact in STEP.
        _tools_open(page, site, "Mushroom", "mushroom.step")
        assert "support" in page.locator("[data-role=shop-problems]").inner_text().lower()
        title = _tools_place(page, "supportwalls", [12, 12, 20])
        assert "support walls" in title.lower(), title
        added_walls = _tools_apply(page)
        assert added_walls > 2000, added_walls
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        assert "supported underside" not in page.locator("[data-role=shop-problems]").inner_text().lower()
        notes = _tools_step(page)
        assert not notes, f"support walls not exact in STEP: {notes}"
        done.append(f"{title} +{added_walls:.0f} mm³ (overhang supported), exact in the STEP")
        # Snap-off bed anchor (T-690) on round dumbbell.step (where mouse ears refuse): bed contact grows, exact in STEP.
        _tools_open(page, site, "Dumbbell", "dumbbell.step")
        title = _tools_place(page, "bedanchor", [15, 0, 0.5])
        assert "bed anchor" in title.lower(), title
        added_anc = _tools_apply(page)
        assert 55 < added_anc < 70, added_anc  # Ø14 x 0.4 mm pad (~61.6 mm³) + 1-layer tab
        notes = _tools_step(page)
        assert not notes, f"bed anchor not exact in STEP: {notes}"
        done.append(f"{title} +{added_anc:.1f} mm³, exact in the STEP")
        # Support pillar (T-691) under hook.step's hanging arm: stacked rings, separate body, exact in STEP.
        _tools_open(page, site, "Wall hook", "hook.step")
        title = _tools_place(page, "pillar", [0, 15, 5.5])
        assert "support pillar" in title.lower(), title
        added_pil = _tools_apply(page)
        assert 40 < added_pil < 80, added_pil  # foot + Ø3.5 shaft + Ø1.2 tip under z=5.5
        notes = _tools_step(page)
        assert not notes, f"support pillar not exact in STEP: {notes}"
        done.append(f"{title} +{added_pil:.1f} mm³, exact in the STEP")
        # Pull-out hole plug (T-692) on l_bracket.step's Ø8 mm sideways hole: answers sideways_hole_oval, exact in STEP.
        _tools_open(page, site, "L-bracket", "l_bracket.step")
        assert "oval" in page.locator("[data-role=shop-problems]").inner_text().lower() or "sideways" in page.locator("[data-role=shop-problems]").inner_text().lower()
        title = _tools_place(page, "holeplug", [-27.5, 4.0, 28.0])
        assert "pull-out plug" in title.lower(), title
        added_plug = _tools_apply(page)
        assert 40 < added_plug < 80, added_plug  # 1 mm blade inside Ø8 × 5 mm bore + 4 mm self-supporting tab
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        assert "prints oval" not in page.locator("[data-role=shop-problems]").inner_text().lower()
        notes = _tools_step(page)
        assert not notes, f"hole plug not exact in STEP: {notes}"
        done.append(f"{title} +{added_plug:.1f} mm³ (sideways hole answered), exact in the STEP")
        # T-711: Multi-line label plate (raised badge with colour-swap layer) on l_bracket.step's top base, exact in STEP.
        page.locator("[data-tool=labelplate]").click()
        page.wait_for_selector("[data-role=hand-labelplate]")
        assert page.locator("[data-role=tool-pic][data-tool=labelplate] svg").count() == 1
        page.locator("[data-role=hand-labelplate-input]").fill("BOX 1\nM3")
        page.locator("[data-role=hand-labelplate-input]").dispatch_event("change")
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [5, 0, 5])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        lp_preview = page.locator("[data-role=hand-preview]").inner_text()
        assert "Raised label plate" in lp_preview and "layer 32" in lp_preview, lp_preview
        lp_labels = page.locator("[data-role=ghost-labels] [data-role=ghost-label]").all_inner_texts()
        assert any("Swap colour at layer 32" in s for s in lp_labels), lp_labels
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        added_lp = _tools_apply(page)
        assert added_lp > 200, added_lp
        notes = _tools_step(page)
        assert not notes, f"label plate not exact in STEP: {notes}"
        done.append(f"label plate +{added_lp:.0f} mm³ (swap layer 32), exact in the STEP")
        # T-712: Alignment peg + round socket + oval anti-bind socket on a fresh solid_block.step, exact in STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=alignpeg]").click()
        page.wait_for_selector("[data-role=hand-alignpeg]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-12, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_ap1 = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_ap1 == "Alignment peg (Ø4 × 5 mm)", title_ap1
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        title_ap2 = _tools_place(page, "alignpeg", [0, 0, 20], lambda: page.get_by_role("radio", name="Round socket").click())
        assert title_ap2 == "Alignment socket (Ø4 mm, snug)", title_ap2
        title_ap3 = _tools_place(page, "alignpeg", [12, 0, 20], lambda: page.get_by_role("radio", name="Oval socket").click())
        assert "Oval alignment socket" in title_ap3, title_ap3
        net_ap = _tools_apply(page)
        # +64 (peg) − 79 (round socket) − 112 (oval socket) ≈ −127 mm³
        assert -160 < net_ap < -95, net_ap
        notes = _tools_step(page)
        assert not notes, f"alignment pegs/sockets not exact in STEP: {notes}"
        done.append(f"align peg + round & oval sockets {net_ap:+.0f} mm³, exact in the STEP")
        # T-713: Sliding dovetail rail (top face) + matching female slot with clearance & corner reliefs (bottom face)
        # on a fresh solid_block.step, exact in STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=dovetail]").click()
        page.wait_for_selector("[data-role=hand-dovetail]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [0, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_dtr = page.locator("[data-role=hand-preview] b").inner_text()
        assert title_dtr == "Dovetail rail (16 × 24 mm, 45°)", title_dtr
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        title_dts = _tools_place(page, "dovetail", [0, 0, 0], lambda: page.get_by_role("radio", name="Female slot").click())
        assert "Dovetail slot" in title_dts, title_dts
        net_dt = _tools_apply(page)
        # Rail (+1242) minus slot with clearance & corner reliefs (−1460) ≈ −220 mm³
        assert -400 < net_dt < -50, net_dt
        notes = _tools_step(page)
        assert not notes, f"dovetail rail/slot not exact in STEP: {notes}"
        done.append(f"dovetail rail + slot {net_dt:+.0f} mm³, exact in the STEP")
        # T-714: 3-point L-bend snap-in cable channel (prisms + revolved corner) on a fresh solid_block.step, exact STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=cable]").click()
        page.wait_for_selector("[data-role=hand-cable]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        for pt in [[-14, -6, 20], [4, -6, 20], [4, 8, 20]]:
            page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", pt)
            page.wait_for_timeout(150)
        page.wait_for_function(
            "() => !document.querySelector('[data-role=hand-cable] .sim-running') && document.querySelector('[data-role=hand-preview] b')?.textContent?.includes('32 mm')",
            timeout=120_000,
        )
        title_cc = page.locator("[data-role=hand-preview] b").inner_text()
        assert "Snap-in cable groove" in title_cc, title_cc
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        removed_cc = -_tools_apply(page)
        assert 450 < removed_cc < 750, removed_cc
        notes = _tools_step(page)
        assert not notes, f"cable channel not exact in STEP: {notes}"
        done.append(f"{title_cc} −{removed_cc:.0f} mm³, exact in the STEP")
        # T-715: Modelled coarse 45°-flank external M10 stud + matching internal M10 threaded bore on a fresh
        # solid_block.step, exact helical B-rep sweep in STEP.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "solid_block.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'solid_block.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        page.locator("[data-tool=thread]").click()
        page.wait_for_selector("[data-role=hand-thread]")
        assert page.locator(".stage").get_attribute("data-view") == "xray"
        page.evaluate("(pt) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: 0, point: pt }))", [-8, 0, 20])
        page.wait_for_selector("[data-role=hand-preview]", timeout=120_000)
        title_the = page.locator("[data-role=hand-preview] b").inner_text()
        assert "External thread (Ø10" in title_the, title_the
        page.locator("[data-role=hand-preview]").get_by_role("button", name="Add to my changes").click()
        page.get_by_role("button", name="All tools").click()
        title_thi = _tools_place(page, "thread", [8, 0, 20], lambda: page.get_by_role("radio", name="Internal hole").click())
        assert "Internal thread (Ø10" in title_thi, title_thi
        net_th = _tools_apply(page)
        # External stud (+630) minus internal threaded bore (−690) ≈ −60 mm³
        assert -150 < net_th < 50, net_th
        notes = _tools_step(page)
        assert not notes, f"helical threads not exact in STEP: {notes}"
        done.append(f"coarse M10 threads (ext + int) {net_th:+.0f} mm³, exact helix in the STEP")
        # T-716: 45° diamond knurling (mesh-only STL with plain STEP note) + vertical flutes (exact STEP) on knob.step.
        page.evaluate("() => fdmUI.go('part')")
        page.set_input_files(".drop-wrap input[type=file]", str(ROOT / "tools" / "fixtures" / "knob.step"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tools' "
                               "&& fdmUI.store.get().part?.name === 'knob.step' && fdmUI.store.get().catalog",
                               timeout=240_000)
        page.wait_for_selector("[data-role=shop-problems]", timeout=240_000)
        before_kd = page.evaluate("() => fdmUI.store.get().design.length")
        title_kd = _tools_place(page, "knurl", [12, 0, 7])
        assert "Diamond knurling (Ø24" in title_kd, title_kd
        removed_kd = -_tools_apply(page)
        assert 150 < removed_kd < 550, removed_kd
        # Diamond knurling is mesh-only: STEP download finishes quickly with a plain skipped note.
        notes_kd = _tools_step(page)
        assert notes_kd and any("diamond knurling" in s.lower() for s in notes_kd), notes_kd
        # Undo back to smooth knob, then test Vertical flutes (exact STEP).
        page.get_by_role("button", name="Undo last change").click()
        page.wait_for_function(f"() => fdmUI.store.get().design.length === {before_kd}", timeout=120_000)
        title_kf = _tools_place(page, "knurl", [12, 0, 7], lambda: page.get_by_role("radio", name="Vertical flutes (STEP)").click())
        assert "Vertical grip flutes (Ø24" in title_kf, title_kf
        removed_kf = -_tools_apply(page)
        assert 200 < removed_kf < 600, removed_kf
        notes = _tools_step(page)
        assert not notes, f"vertical flutes not exact in STEP: {notes}"
        done.append(f"knurl: diamond −{removed_kd:.0f} mm³ (mesh-only) + flutes −{removed_kf:.0f} mm³ exact in the STEP")
        assert not errors, errors
        return "; ".join(done)
    finally:
        page.close()


def check_new_ui_lighter_tuned(browser, site: str) -> str:
    """Make it lighter and Tuned settings (T-571), from Done's cards. Lighter: settings that still reach the option's
    target sit beside it and are used after a confirm; the lighter-shape guide shows on the part and downloads.
    Tuned: from a sliced G-code (the test fixture, as "Have a sliced file?"), the cooling plan's slicer part goes into
    the option and the 3MF."""
    import gzip

    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    done = []
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Hole block").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""async () => {
          const reg = (await fdmUI.services.engine.call('regions')).regions;
          const bottom = reg.reduce((a, r) => (r.normal[2] < a.normal[2] ? r : a)).id;
          const top = reg.reduce((a, r) => (r.normal[2] > a.normal[2] ? r : a)).id;
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'balanced', optimized: 1,
            holds: [{ id: 'h1', region: bottom, type: 'clamped' }], loads: [{ id: 'l1', region: top, newtons: 100, direction: [0, 0, -1] }],
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2,
              walls: 4, top: 5, bottom: 4, infill: 0.4, safety: 30, target: 3, settings: { wall_loops: '4', sparse_infill_density: '40%' } } });
          fdmUI.go('done'); }""")
        page.get_by_role("button", name="Find lighter settings").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Make it lighter'")
        page.get_by_role("button", name="Find lighter settings").click()
        page.wait_for_selector(".light-col.is-way", timeout=300_000)
        cols = page.locator(".light-col").count()
        page.get_by_role("button", name="Use these").first.click()
        assert "Strength" in page.locator("dialog.ui-modal").inner_text()
        page.locator("dialog.ui-modal").get_by_role("button", name="Use these").click()
        o = page.evaluate("() => { const o = fdmUI.store.get().option; return [o.lighter, o.walls, o.infill, o.safety, o.target]; }")
        assert o[0] and (o[1] < 4 or o[2] < 0.4) and o[3] >= o[4], o
        done.append(f"lighter: walls {o[1]}, infill {round(o[2] * 100)} %, ×{o[3]} ({cols - 1} ways)")
        page.get_by_role("button", name="Show the lighter shape").click()
        page.get_by_role("button", name="Download the guide (STL)").wait_for(timeout=300_000)  # the shape takes a while late in a long run
        with page.expect_download(timeout=300_000) as dl:
            page.get_by_role("button", name="Download the guide (STL)").click()
        assert dl.value.suggested_filename == "hole_block_lighter_guide.stl"
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 1
        page.locator(".panel-foot").get_by_role("button", name="Back").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Done'")
        assert "Lighter settings in use" in page.locator(".done-card", has_text="Want it even lighter").inner_text()
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 0
        done.append("shape guide shown and downloaded")
        # Tuned settings need a G-code: without one they say so; with the fixture's, the cooling plan goes in.
        page.get_by_role("button", name="Slower hot layers").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Tuned settings'")
        assert "needs the G-code" in page.locator(".panel").inner_text()
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        part = ROOT / "core" / "tests" / "gcode"
        page.set_input_files(".drop-wrap input[type=file]", str(part / "part.stl"))
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true,
          option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4, bottom: 3,
            infill: 0.15, settings: { wall_loops: '2' } } }); fdmUI.go('sim'); }""")
        page.set_input_files(".sim-slice input[type=file]", files=[{"name": "part.gcode", "mimeType": "text/plain",
                                                                   "buffer": gzip.decompress((part / "orca.gcode.gz").read_bytes())}])
        page.get_by_role("button", name="Run simulations").click()
        page.wait_for_selector(".sim-status", timeout=300_000)
        page.evaluate("() => fdmUI.go('tuned')")
        page.get_by_role("button", name="Work out slower layers").click()
        page.wait_for_selector(".tuned-summary", timeout=300_000)
        lines = page.locator(".tuned-ranges li").all_inner_texts()
        assert any("cooling tower" in x for x in lines), lines
        page.get_by_role("button", name="Put these in the 3MF").click()
        assert page.evaluate("() => fdmUI.store.get().option.cooling?.tower?.height") > 0
        page.locator(".panel-foot").get_by_role("button", name="Back").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Done'")
        assert "cooling plan goes into the 3MF" in page.locator(".done-card", has_text="Tuned settings").inner_text()
        with page.expect_download(timeout=120_000) as dl:
            page.locator(".done-export-row").get_by_role("button", name="Export 3MF").click()
        assert dl.value.suggested_filename.endswith(".3mf")
        done.append(f"tuned: {lines[0][:40]} into the 3MF")
        assert not errors, errors
        return "; ".join(done)
    finally:
        page.close()


def _bar_stl(x: float, y: float, z: float) -> bytes:
    """A plain box as binary STL (outward-wound, for a part too big for the bed)."""
    import struct

    v = [(a * x, b * y, c * z) for a in (0, 1) for b in (0, 1) for c in (0, 1)]
    faces = [(0, 3, 2), (0, 1, 3), (4, 7, 5), (4, 6, 7), (0, 5, 1), (0, 4, 5), (2, 7, 6), (2, 3, 7), (0, 6, 4), (0, 2, 6), (1, 7, 3), (1, 5, 7)]
    out = bytearray(80) + struct.pack("<I", len(faces))
    for f in faces:
        out += struct.pack("<3f", 0, 0, 0) + b"".join(struct.pack("<3f", *v[i]) for i in f) + b"\0\0"
    return bytes(out)


def _stl_volume(raw: bytes) -> float:
    """Volume (mm³) of a binary STL."""
    import struct

    n = struct.unpack_from("<I", raw, 80)[0]
    vol = 0.0
    for i in range(n):
        ax, ay, az, bx, by, bz, cx, cy, cz = struct.unpack_from("<9f", raw, 96 + i * 50)
        vol += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
    return abs(vol) / 6.0


def check_new_ui_tools(browser, site: str) -> str:
    """Done's More tools (T-564). On the electronics box: a stronger zone and a hidden gap from clicks (ghosts, kept for
    the 3MF), copies on the plate (the bed view, Done says so, the 3MF has them), the box heat (verdict and the walls
    coloured) and two versions compared. Then a 300 mm bar: Problems' "Too big" offers Split it, which opens the split
    tool; the pieces are cut, shown apart and downloaded with the pins."""
    import io
    import zipfile

    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    done = []
    title = "() => document.getElementById('step-title')?.textContent"
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Electronics box").click()
        page.wait_for_function(f"() => ({title})() === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true,
          option: { up: [0, 0, 1], orientation: 'As loaded', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4, bottom: 3,
            infill: 0.15, minutes: 60, total_g: 20, settings: { wall_loops: '2' } } }); fdmUI.go('done'); }""")
        page.get_by_role("button", name="More tools").click()
        page.locator(".done-tools li", has_text="Zones and hidden gaps").get_by_role("button", name="Open").click()
        page.wait_for_function(f"() => ({title})() === 'More tools'")
        assert "More tools" in page.locator(".ui-rail").inner_text()
        # Zones: a click on the floor (stronger) and on a side wall (hidden gap). The pick is sent as the picker sends it.
        page.wait_for_function("() => fdmUI.services.picker.data", timeout=120_000)
        regions = page.evaluate("""() => { const r = fdmUI.services.picker.data.regions.filter((x) => x.kind === 'flat');
          const up = r.filter((x) => x.normal[2] > 0.9).sort((a, b) => b.area_mm2 - a.area_mm2)[0];
          const side = r.filter((x) => Math.abs(x.normal[0]) > 0.9).sort((a, b) => b.area_mm2 - a.area_mm2)[0];
          return [up.id, side.id]; }""")
        pick = "(r) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: r, point: null }, 0, 0))"
        page.evaluate(pick, regions[0])
        page.wait_for_function("() => fdmUI.store.get().boxes.length === 1", timeout=60_000)
        page.get_by_role("radio", name="Hidden gap").click()
        page.evaluate(pick, regions[1])
        page.wait_for_function("() => fdmUI.store.get().boxes.length === 2", timeout=60_000)
        kinds = page.evaluate("() => fdmUI.store.get().boxes.map((b) => b.kind)")
        assert kinds == ["stronger", "void"], kinds
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 2
        assert page.locator(".tools-list li").count() == 2
        assert "null" not in page.locator(".panel").inner_text()
        done.append("zones: stronger + hidden gap")
        # Copies.
        page.get_by_role("radio", name="Copies").click()
        page.wait_for_selector(".tools-count", timeout=60_000)
        assert page.evaluate("() => fdmUI.services.stage.ghosts.length") == 0
        page.get_by_role("button", name="One more").click()
        page.wait_for_function("() => fdmUI.store.get().copies === 2 && document.querySelectorAll('.tools-plate__part').length === 2", timeout=60_000)
        fill = page.get_by_role("button", name="Fill the plate")
        most = int(fill.inner_text().split("(")[1].rstrip(")"))
        fill.click()
        page.wait_for_function("(n) => document.querySelectorAll('.tools-plate__part').length === n", arg=most, timeout=60_000)
        done.append(f"copies: {most} on the plate")
        # Box heat.
        page.get_by_role("radio", name="Box heat").click()
        page.get_by_role("button", name="Work out the heat").click()
        page.wait_for_selector(".tools-verdict", timeout=180_000)
        verdict = page.locator(".tools-verdict").inner_text()
        assert "°C inside" in verdict, verdict
        assert page.evaluate("() => fdmUI.services.stage.field != null"), "walls not coloured"
        assert page.locator(".sim-legend").count() == 1
        # Changing Power inside marks the old heat result stale and restores the primary button.
        page.get_by_role("textbox", name="Power inside").fill("10")
        assert page.locator(".tools-verdict").count() == 0, "stale box heat verdict stayed visible"
        assert page.evaluate("() => fdmUI.services.stage.field == null"), "stale box heat field stayed on"
        assert "ui-btn--primary" in (page.get_by_role("button", name="Work out the heat").get_attribute("class") or "")
        done.append("box heat: " + verdict.split("\n")[0])
        # Versions: keep, change the walls, keep again; the second row shows the difference.
        page.get_by_role("radio", name="Versions").click()
        assert page.evaluate("() => fdmUI.services.stage.field == null"), "heat field left on"
        page.get_by_role("button", name="Keep this version").click()
        page.wait_for_function("() => document.querySelectorAll('.tools-table tbody tr').length === 1")
        page.evaluate("() => fdmUI.store.set({ option: { ...fdmUI.store.get().option, walls: 4, minutes: 75, total_g: 26 } })")
        page.get_by_role("button", name="Keep this version").click()
        page.wait_for_function("() => document.querySelectorAll('.tools-table tbody tr').length === 2")
        rows = page.locator(".tools-table tbody tr").all_inner_texts()
        assert len(rows) == 2 and "+15 min" in rows[1] and "+6 g" in rows[1], rows
        done.append("versions compared")
        # Switch (T-755): a version with a design change, then back to the first one and forward again. Same model, so
        # only the store's design list tells them apart; the engine loads the kept file each time.
        page.evaluate("() => fdmUI.store.set({ design: [{ id: 'e2e-change', title: 'e2e change' }] }, { undoable: false })")
        page.get_by_role("button", name="Keep this version").click()
        page.wait_for_function("() => document.querySelectorAll('.tools-table tbody tr').length === 3")
        assert page.locator(".tools-table tr.is-current").count() == 1, "the shown version isn't marked"
        page.locator(".tools-table tbody tr").nth(0).get_by_role("button", name="Switch to this").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 0 && document.querySelector('.tools-table tbody tr:first-child.is-current')", timeout=60_000)
        page.locator(".tools-table tbody tr").nth(2).get_by_role("button", name="Switch to this").click()
        page.wait_for_function("() => fdmUI.store.get().design.length === 1 && document.querySelector('.tools-table tbody tr:nth-child(3).is-current')", timeout=60_000)
        assert page.evaluate("() => fdmUI.services.stage.part != null"), "no model shown after switching"
        page.evaluate("() => fdmUI.store.set({ design: [] }, { undoable: false })")
        done.append("versions switched")
        # Back on Done: the extras are listed, and the 3MF carries the copies and the zones.
        page.locator(".panel-foot").get_by_role("button", name="Back").click()
        page.wait_for_function(f"() => ({title})() === 'Done'")
        summary = page.locator(".ui-disc__head", has_text="More tools").inner_text()
        assert "2 zones or gaps" in summary and f"{most} copies" in summary, summary
        with page.expect_download(timeout=120_000) as dl:
            page.locator(".done-export-row").get_by_role("button", name="Export 3MF").click()
        z = zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read()))
        text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".model", ".config")))
        assert text.count("modifier") + text.count("negative") >= 2 or text.count("<object ") > most, "no zones in the 3MF"
        done.append(f"3MF with extras ({len(z.namelist())} files)")
        assert not errors, errors

        # A part too big for the bed: Problems' Split it.
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "long_bar.stl", "mimeType": "model/stl", "buffer": _bar_stl(300, 30, 20)}])
        page.wait_for_function(f"() => ({title})() === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true,
          option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4, bottom: 3,
            infill: 0.15, settings: { wall_loops: '2' } } }); fdmUI.go('problems'); }""")
        row = page.locator(".ui-find", has_text="Too big")
        row.wait_for(timeout=180_000)
        row.locator(".ui-find__head").click()
        row.get_by_role("button", name="Split it").click()
        page.wait_for_function(f"() => ({title})() === 'More tools'")
        page.get_by_role("button", name="Find the cut").click()
        page.wait_for_selector(".tools-list li", timeout=180_000)
        pieces = page.locator(".tools-list li").count()
        assert pieces >= 2, pieces
        assert page.evaluate("() => fdmUI.services.stage.field != null"), "pieces not shown"
        names = []
        page.on("download", lambda d: names.append(d.suggested_filename))
        page.get_by_role("button", name="Download the").click()
        page.wait_for_function("() => true")
        page.wait_for_timeout(2_000)
        assert "long_bar_piece_1.stl" in names and "long_bar_pin.stl" in names, names
        done.append(f"split: {pieces} pieces + pins")
        assert not errors, errors
        return "; ".join(done)
    finally:
        page.close()


def _sliced_tower() -> bytes:
    """A stand-in for a sliced temperature tower: layer marks every 0.2 mm up to 49 mm, the slicer's own temperatures."""
    out = ["M104 S220", "M109 S220", "G28"]
    for k in range(1, 246):
        z = round(0.2 * k, 2)
        out += [";LAYER_CHANGE", f";Z:{z:g}", f"G1 Z{z:g} F600", "G1 X10 Y10 E0.5 F1800"]
    out += ["M104 S0"]
    return "\n".join(out).encode()


def check_new_ui_quality_calibration(browser, site: str) -> str:
    """Quality settings and tests (T-572): the temperature tower downloads, a sliced tower comes back with each block's
    temperature set, the best block is saved as the material's temperature; the ironing test downloads as a 3MF with
    the flows set, the smoothest is saved; the engine has both. Then a Quality part's Done list has the looks settings
    (slower outer wall, inner-outer-inner, aligned seam)."""
    import io
    import zipfile

    ctx = browser.new_context(viewport={"width": 1280, "height": 720}, accept_downloads=True)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    done = []
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.wait_for_function("() => Boolean(fdmUI.services.settings?.isEngineSynced?.())", timeout=240_000)
        page.locator(".app-header").get_by_role("button", name="Settings & calibration", exact=True).click()
        page.wait_for_selector(".settings-wrap")
        page.locator("#settings-tab-calibration").click()
        # Temperature tower.
        page.locator('[data-cal-card="temp"]').click()
        with page.expect_download(timeout=60_000) as dl:
            page.get_by_role("button", name="Download model").click()
        assert dl.value.suggested_filename == "temp_tower.stl", dl.value.suggested_filename
        with page.expect_download(timeout=60_000) as dl:
            page.set_input_files('.cal-picker-group input[type=file]', files=[{"name": "temp_tower.gcode", "mimeType": "text/plain", "buffer": _sliced_tower()}])
        text = open(dl.value.path(), encoding="utf-8").read()
        assert dl.value.suggested_filename == "temp_tower_temps.gcode" and "M104 S230" in text and "M104 S205" in text, dl.value.suggested_filename
        assert text.rstrip().endswith("M104 S0"), "heater left on"
        page.locator('.cal-pick[data-pick-value="215"]').click()
        page.get_by_role("button", name="Save result").click()
        done.append("tower: G-code with 230 → 205 °C, 215 saved")
        # Ironing.
        page.get_by_role("button", name="All calibration tests").click()
        page.locator('[data-cal-card="ironing"]').click()
        with page.expect_download(timeout=60_000) as dl:
            page.get_by_role("button", name="Download model").click()
        assert dl.value.suggested_filename == "ironing_test.3mf", dl.value.suggested_filename
        z = zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read()))
        assert z.read("Metadata/layer_config_ranges.xml").decode().count('opt_key="ironing_flow"') == 5
        page.locator('.cal-pick[data-pick-value="12"]').click()
        page.get_by_role("button", name="Save result").click()
        # Support gap (T-170): one table per gap, each gap set on its own object.
        page.get_by_role("button", name="All calibration tests").click()
        page.locator('[data-cal-card="support_gap"]').click()
        with page.expect_download(timeout=60_000) as dl:
            page.get_by_role("button", name="Download model").click()
        assert dl.value.suggested_filename == "support_gap_test.3mf", dl.value.suggested_filename
        z = zipfile.ZipFile(io.BytesIO(open(dl.value.path(), "rb").read()))
        assert z.read("Metadata/model_settings.config").decode().count('key="support_top_z_distance"') == 5
        page.locator('.cal-pick[data-pick-value="0.2"]').click()
        page.get_by_role("button", name="Save result").click()
        page.get_by_role("button", name="All calibration tests").click()
        cards = page.locator(".cal-grid").inner_text()
        assert "Prints best at 215 °C" in cards and "Irons best at 12 % flow" in cards and "Supports 0.2 mm below the part" in cards, cards
        got = page.evaluate("""async () => { await fdmUI.services.settings.syncEngine();
          const m = (await fdmUI.services.engine.call("presets")).materials.my_cal_pla; return [m.nozzle_temp_c, m.ironing_flow_pct, m.support_gap_mm]; }""")
        assert got == [215, 12, 0.2], got
        done.append("ironing: 3MF with 5 flows, 12 % saved; support gap: 3MF with 5 gaps, 0.2 mm saved")
        # A Quality part: the looks settings on Done.
        page.get_by_role("button", name="Back to your part").click()
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Hole block").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s', material: '' }, goal: 'quality', optimized: 1,
          option: { up: [0, 0, 1], orientation: 'Flat', material: 'my_cal_pla', material_name: 'My PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4,
            bottom: 3, infill: 0.15, settings: { wall_loops: '2' } } }); fdmUI.go('done'); }""")
        page.wait_for_selector(".done-settings li", state="attached", timeout=180_000)
        rows = page.locator(".done-settings").text_content()
        for want in ("Outer wall speed", "Wall order", "inner-outer-inner wall", "Seam"):
            assert want in rows, (want, rows)
        done.append("Quality Done list: outer wall, wall order, seam")
        assert not errors, errors
        return "; ".join(done)
    finally:
        ctx.close()


def _extras_parts() -> tuple[bytes, bytes]:
    """A 40 × 30 × 10 mm plate with a Ø8.4 hole and a 3 mm slot, and a Ø8.2 peg standing in the hole (one assembly).
    Fixture files (made with fdmcore's extrude): the browser test runs without the engine's Python packages."""
    fixtures = ROOT / "tools" / "fixtures"
    return (fixtures / "slot_plate.stl").read_bytes(), (fixtures / "slot_plate_peg.stl").read_bytes()


def check_new_ui_later_extras(browser, site: str) -> str:
    """T-573: Tolerances' Flat gaps (two slot walls clicked: 3 mm measured, a blade slides in; a 3 mm part jams red, a
    2.5 mm one fits; the change goes into Problems' batch) and Mating part (a peg from the same assembly: the gap painted
    on the part, the tightest spot marked, snug); and the Holds brush (paint by dragging over the top: one painted hold,
    sent to the engine as points with a radius)."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    done = []
    title = "() => document.getElementById('step-title')?.textContent"
    plate, peg = _extras_parts()
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.set_input_files(".drop-wrap input[type=file]", files=[{"name": "slot_plate.stl", "mimeType": "model/stl", "buffer": plate}])
        page.wait_for_function(f"() => ({title})() === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("""() => { fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' }, goal: 'fast', optimized: 1, noLoads: true, change: 'both',
          option: { up: [0, 0, 1], orientation: 'Flat', material: 'pla', material_name: 'PLA', nozzle: '0.4', layer_height: 0.2, walls: 2, top: 4, bottom: 3,
            infill: 0.15, settings: { wall_loops: '2' } } }); fdmUI.go('tolerances'); }""")
        page.wait_for_selector(".tol-modes", timeout=120_000)
        page.wait_for_function("() => fdmUI.services.picker.data", timeout=120_000)
        # Flat gaps: the two slot walls (x = 28 facing +x, x = 31 facing -x).
        page.get_by_role("radio", name="Flat gaps").click()
        walls = page.evaluate("""() => { const r = fdmUI.services.picker.data.regions.filter((x) => x.kind === 'flat' && Math.abs(x.normal[0]) > 0.99);
          const inSlot = r.filter((x) => x.area_mm2 > 150 && x.area_mm2 < 250);
          return [inSlot.find((x) => x.normal[0] > 0).id, inSlot.find((x) => x.normal[0] < 0).id]; }""")
        pick = "(r) => fdmUI.services.picker.listeners.pick.forEach((fn) => fn({ kind: 'face', region: r, point: null }, 0, 0))"
        page.evaluate(pick, walls[0])
        assert "other side" in page.locator(".panel").inner_text()
        page.evaluate(pick, walls[1])
        page.wait_for_selector(".tol-card", timeout=60_000)
        head = page.locator(".tol-card b").first.inner_text()
        assert head.startswith("Slot: 3.00 mm"), head
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-feeler')?.children.length") == 1
        field = page.locator(".tol-card input").first
        field.fill("3")
        field.press("Enter")
        page.wait_for_function("() => /Will jam/.test(document.querySelector('.tol-verdict')?.textContent ?? '')", timeout=60_000)
        field = page.locator(".tol-card input").first
        field.fill("2.5")
        field.press("Enter")
        page.wait_for_function("() => /^Fits/.test(document.querySelector('.tol-verdict')?.textContent ?? '')", timeout=60_000)
        done.append("slot 3.00 mm: 3 mm jams, 2.5 mm fits")
        page.locator(".tol-card").get_by_role("button", name="Add to my changes").click()
        page.wait_for_function("() => fdmUI.store.get().pending.some((p) => p.id.startsWith('tol:gap-'))", timeout=120_000)
        item = page.evaluate("() => fdmUI.store.get().pending.find((p) => p.id.startsWith('tol:gap-')).title")
        done.append(f"in the batch: {item}")
        # Mating part: the peg.
        page.get_by_role("radio", name="Mating part").click()
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-feeler')") is None, "blade left behind"
        page.set_input_files('.panel input[type=file][accept=".stl,.3mf,.obj"]', files=[{"name": "peg.stl", "mimeType": "model/stl", "buffer": peg}])
        page.wait_for_selector(".sim-legend", timeout=180_000)
        verdict = page.locator(".tol-verdict").inner_text()
        assert verdict.startswith("Snug") and "0.10 mm" in verdict, verdict
        assert page.evaluate("() => fdmUI.services.stage.field != null && fdmUI.services.stage.ghosts.length === 1")
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('tol-tight') != null")
        done.append("peg: snug, gap painted, tightest marked")
        page.get_by_role("radio", name="Holes & pegs").click()
        assert page.evaluate("() => fdmUI.services.stage.field == null && fdmUI.services.stage.ghosts.length === 0"), "map left behind"
        # The brush on Holds: paint across the top.
        page.evaluate("() => fdmUI.go('holds')")
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=120_000)
        a, b = page.evaluate("() => [fdmUI.services.picker.toClient([4, 4, 10]), fdmUI.services.picker.toClient([22, 4, 10])].map((c) => [c.x, c.y])")
        page.mouse.move(*a)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'face'")
        page.mouse.click(*a)
        page.wait_for_selector(".ui-radial", state="attached")
        page.get_by_role("menuitem", name="Paint part of this face").click()
        assert "Drag over the part" in page.locator(".panel").inner_text()
        page.mouse.move(*a)
        page.mouse.down()
        for k in range(1, 13):
            page.mouse.move(a[0] + (b[0] - a[0]) * k / 12, a[1] + (b[1] - a[1]) * k / 12)
        page.mouse.up()
        spots = int(page.locator(".hold-brush .ui-hint").last.inner_text().split()[0])
        assert spots >= 4, spots
        page.locator(".hold-brush").get_by_role("button", name="Done").click()
        hold = page.evaluate("""async () => { const m = await import('./steps/args.js'); const h = fdmUI.store.get().holds.at(-1);
          return [h.name, m.holdToEngine(h)]; }""")
        assert hold[0] == "Painted area" and len(hold[1]["points"]) == spots and hold[1]["radius"] == 4 and "region" not in hold[1], hold
        assert page.evaluate("() => fdmUI.services.stage.controls.enabled"), "view left frozen"
        assert page.evaluate("() => fdmUI.services.stage.part.group.getObjectByName('hold-brush')?.children.length") == spots
        done.append(f"brush: {spots} spots, one painted hold")
        assert not errors, errors
        return "; ".join(done)
    finally:
        page.close()


def check_old_project(browser, site: str) -> str:
    """Projects from before the cut-over (T-580) still open: an old-style project (goal "strength", a load in kg
    pointing "down") and a shared report with a project inside land on Setup with the part, its holds and loads."""
    sys.path.insert(0, str(ROOT / "core"))
    from fdmcore.project import dump

    stl = (ROOT / "web" / "samples" / "hook.stl").read_bytes()
    text = dump("hook.stl", stl, profile={"printer": "bambu_p1s", "material": "petg", "nozzle": "0.4", "goal": "strength"},
                loads=[{"region": 0, "kind": "fixed"}, {"region": 1, "kind": "force", "kg": 2.0, "direction": "down"}],
                faces={"clean": [3]})
    report = ('<!doctype html><title>Print check</title><p>shared</p><script type="application/json" id="fdm-check-project">'
              + text.replace("<", "\\u003c") + "</script>")
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        seen = []
        for name, body in (("hook_project.json", text), ("hook_report.html", report)):
            page.goto(f"{site}web/")
            page.wait_for_selector("body[data-ready]")
            page.get_by_role("button", name="Detailed check").click()
            page.set_input_files(".drop-wrap input[type=file]", files=[{"name": name, "mimeType": "text/plain", "buffer": body.encode()}])
            page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup'", timeout=240_000)
            s = page.evaluate("""() => { const s = fdmUI.store.get(); return { part: s.part.name, goal: s.goal, material: s.profile.material,
              holds: s.holds.map((h) => [h.region, h.type, Array.isArray(h.point)]), loads: s.loads.map((l) => [l.region, Math.round(l.newtons * 10) / 10, l.direction]),
              faces: s.showFaces }; }""")
            assert s == {"part": "hook.stl", "goal": "strong", "material": "petg", "holds": [[0, "clamped", True]],
                         "loads": [[1, 19.6, [0, 0, -1]]], "faces": [3]}, s
            seen.append(name)
        assert not errors, errors
        return f"{', '.join(seen)}: part, goal strength → strong, PETG, hold and 2 kg load (19.6 N down) back on their faces"
    finally:
        page.close()


def _face_on_screen(page, exclude=()) -> tuple[int, float, float]:
    """A big flat face turned towards the camera, and where its middle is on screen, confirmed by hovering it there
    (the picker must report that face). Works at any window size, unlike fixed fractions of the canvas."""
    cands = page.evaluate("""(exclude) => { const p = fdmUI.services.picker, st = fdmUI.services.stage;
      const cam = st.camera.position.clone().sub(st.controls.target).normalize();
      return p.data.regions.filter((r) => r.kind === 'flat' && !exclude.includes(r.id) && r.normal[0] * cam.x + r.normal[1] * cam.y + r.normal[2] * cam.z > 0.25)
        .sort((a, b) => b.area_mm2 - a.area_mm2).slice(0, 6).map((r) => { const c = p.toClient(r.centroid); return [r.id, c.x, c.y]; }); }""", list(exclude))
    for region, x, y in cands:
        page.mouse.move(x, y)
        try:
            page.wait_for_function("(r) => fdmUI.services.picker.hit?.kind === 'face' && fdmUI.services.picker.hit.region === r", arg=region, timeout=3_000)
            return region, x, y
        except Exception:  # noqa: BLE001 - hidden behind another face from here: try the next one
            continue
    raise AssertionError(f"no face to click among {cands}")


def check_journey(browser, site: str, viewport=(1280, 720)) -> str:
    """The whole app like a user (T-581): Start → sample → Setup (printer) → Environment → Holds (a face and the inside
    corner) → Loads (N, then MPa) → Load details → Analyse (Cancel, then Fast) → Options (pin PLA, re-optimize, use)
    → Simulation → Problems (a slicer fix, Confirm all changes) → Done (Export 3MF, Tolerances) → Settings and back →
    Undo / Redo → the Quality path → the dark theme (screenshot)."""
    w, h = viewport
    page = browser.new_page(viewport={"width": w, "height": h})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    title = lambda: page.locator("#step-title").inner_text()  # noqa: E731
    wait_step = lambda name, t=240_000: page.wait_for_function("(n) => document.getElementById('step-title')?.textContent === n", arg=name, timeout=t)  # noqa: E731
    nxt = lambda: page.locator(".panel-foot .ui-btn--primary").click()  # noqa: E731

    def next_to(name: str):
        """Next on Setup or Environment, on to ``name``. Coming back from a later step with results out of date,
        each of these asks "Settings changed" first (T-610), and it may open a moment after the click: Not now."""
        nxt()
        page.wait_for_function("(n) => document.getElementById('step-title')?.textContent === n || "
                               "document.querySelector('dialog.ui-modal[open]')", arg=name, timeout=240_000)
        modal = page.locator("dialog.ui-modal[open]")
        if modal.count():
            modal.get_by_role("button", name="Not now").click()
        wait_step(name)

    done = []
    try:
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        wait_step("Setup")
        page.wait_for_function("() => fdmUI.store.get().catalog")
        page.get_by_role("button", name="Printer").click()
        page.locator(".ui-select__pop:not([hidden]) .ui-select__search").fill("P1S")
        page.locator(".ui-select__pop:not([hidden]) .ui-select__option", has_text="Bambu Lab P1S").click()
        next_to("Environment")
        next_to("Holds")
        page.wait_for_function("() => fdmUI.services.picker.enabled && fdmUI.services.picker.data", timeout=120_000)
        held, x, y = _face_on_screen(page)
        page.mouse.click(x, y)
        page.get_by_role("menuitem", name="Hold this face").click()
        cx, cy = page.evaluate("""() => { const p = fdmUI.services.picker, c = p.toClient(p.data.edges.find((l) => l.kind === 'corner').meta.midpoint);
          return [c.x + 3, c.y]; }""")
        page.mouse.move(cx, cy)
        page.wait_for_function("() => fdmUI.services.picker.hit?.kind === 'corner'", timeout=5_000)
        page.mouse.click(cx, cy)
        page.get_by_role("menuitem", name="Hold inside corner").click()
        assert page.evaluate("() => fdmUI.store.get().holds.map((x) => x.kind)") == ["face", "corner"]
        done.append("2 holds")
        nxt()
        wait_step("Loads")
        page.wait_for_function("() => fdmUI.services.picker.enabled", timeout=60_000)
        pushed, x, y = _face_on_screen(page, exclude=[held])
        page.mouse.click(x, y)
        page.wait_for_selector(".ui-pop")
        page.keyboard.type("50")
        page.keyboard.press("Enter")
        page.wait_for_selector(".ui-pop", state="detached")
        _, x, y = _face_on_screen(page, exclude=[held, pushed])
        page.mouse.click(x, y)
        page.wait_for_selector(".ui-pop")
        page.locator(".ui-pop [role=radio]", has_text="MPa").click()
        page.locator(".ui-pop input").fill("0.05")
        page.get_by_role("button", name="OK").click()
        page.wait_for_selector(".ui-pop", state="detached")
        units = page.evaluate("() => fdmUI.store.get().loads.map((l) => l.unit)")
        assert units == ["N", "MPa"], units
        # Undo takes the last load back, Redo puts it there again (the header buttons, §1.7).
        page.locator(".app-header button[title^='Undo']").click()
        assert page.evaluate("() => fdmUI.store.get().loads.length") == 1
        page.locator(".app-header button[title^='Redo']").click()
        assert page.evaluate("() => fdmUI.store.get().loads.length") == 2
        done.append("loads in N and MPa, undo/redo")
        nxt()
        wait_step("Load details")
        nxt()
        wait_step("Analyse")
        page.get_by_role("radio", name=re.compile("Extended")).click()
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_selector(".ui-progress")
        page.locator(".ui-progress").get_by_role("button", name="Cancel").click()
        page.wait_for_selector(".ui-progress", state="detached", timeout=120_000)
        assert title() == "Analyse"
        page.get_by_role("radio", name=re.compile("Fast")).click()
        page.get_by_role("button", name="Start optimization").click()
        wait_step("Options", 600_000)
        done.append("analysis cancelled, then Fast")
        page.wait_for_selector(".ui-col")
        page.screenshot(path=str(OUT / f"journey_options_{w}x{h}.png"))
        mats = page.evaluate("() => fdmUI.store.result('optimize').options.map((o) => o.material)")
        cell = show_comparison_row(page, "material").nth(mats.index("pla") if "pla" in mats else 0)
        cell.hover()
        cell.locator(".ui-col__pin").click()
        pinned = page.evaluate("() => fdmUI.store.get().constraints.material")
        page.get_by_role("button", name="Re-optimize with my choices").click()
        page.wait_for_function("(m) => !document.querySelector('.ui-progress') && fdmUI.store.result('optimize').options.every((o) => o.material === m)", arg=pinned, timeout=600_000)
        page.get_by_role("button", name="Use this option").first.click()
        if page.locator("dialog.ui-modal").count():
            page.get_by_role("button", name="Use it anyway").click()
        wait_step("Simulation")
        done.append(f"options pinned to {pinned}")
        # The part stands the way it prints once an option is chosen (T-585), and says so beside the camera bar.
        orientation = page.evaluate("() => fdmUI.store.get().option.orientation")
        shown = "the way it lies in your file" if orientation == "As in your file" else orientation
        assert orientation and shown in page.locator(".stage-turned").inner_text(), "the part shows how it prints"
        done.append(f"turned to print ({orientation})")
        page.get_by_role("button", name="Run simulations").click()
        page.wait_for_selector(".sim-status", timeout=300_000)
        nxt()
        page.wait_for_function("() => ['Problems', 'Done'].includes(document.getElementById('step-title')?.textContent)", timeout=60_000)
        if title() == "Problems":
            page.wait_for_selector(".prob-list .ui-find, .prob-clear", timeout=180_000)
            for i in range(page.locator(".ui-find").count()):
                row = page.locator(".ui-find").nth(i)
                row.locator(".ui-find__head").click()
                add = row.locator(".ui-fix", has=page.locator(".ui-tag.is-slicer")).get_by_role("button", name="Add")
                if add.count():
                    add.first.click()
                    break
            if page.locator(".ui-pending").count():
                page.get_by_role("button", name="Confirm all changes").click()
                page.wait_for_selector(".prob-batch", timeout=300_000)
                close_rerun_dialog(page)
                done.append("a slicer fix confirmed and re-checked")
            nxt()
            wait_step("Done")
        page.wait_for_selector(".done-grid")
        with page.expect_download(timeout=120_000) as dl:
            page.locator(".done-export-row").get_by_role("button", name="Export 3MF").click()
        assert dl.value.suggested_filename.endswith(".3mf")
        page.get_by_role("button", name="Check the fits").click()
        wait_step("Tolerances & fits")
        page.wait_for_selector(".tol-row, .tol-list:empty", state="attached", timeout=120_000)
        page.locator(".panel-foot").get_by_role("button", name="Back").click()
        wait_step("Done")
        done.append("3MF exported, Tolerances opened")
        page.locator(".app-header").get_by_role("button", name="Settings & calibration", exact=True).click()
        page.get_by_role("button", name="Back to your part").click()
        wait_step("Done")
        # The Quality path: no holds, loads or load details; Analyse offers Fast and Extended and shows the faces people see.
        page.locator(".ui-rail").get_by_role("button", name="Setup").click()
        wait_step("Setup")
        page.get_by_role("radio", name=re.compile("Quality")).click()
        rail = page.locator(".ui-rail").inner_text()
        assert not any(x in rail for x in ("Holds", "Loads", "Load details")), rail
        next_to("Environment")
        next_to("Analyse")  # straight from Environment: Quality has no holds or loads
        assert page.get_by_role("radio", name=re.compile("Complete")).count() == 0, "Complete offered for Quality"
        page.wait_for_selector(".showfaces")  # the faces people see: guessed, tinted on the part
        done.append("Quality path")
        page.locator(".app-header").get_by_role("button", name="Dark theme").click()
        page.wait_for_timeout(500)  # colours fade over --t (200 ms)
        bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor.match(/\\d+/g).slice(0, 3).map(Number)")
        assert sum(bg) < 200, bg
        page.screenshot(path=str(OUT / f"journey_dark_{w}x{h}.png"))
        page.locator(".app-header").get_by_role("button", name="Dark theme").click()
        done.append("dark theme")
        assert not errors, errors
        return f"{w}×{h}: " + ", ".join(done)
    finally:
        page.close()


def check_no_weight(browser, site: str) -> str:
    """A downloaded model that carries nothing gets from Start to Done without a click on the part and with the same goal
    (T-772); on the way the small input bugs of T-770: an OBJ file, a temperature that doesn't count, scripts that
    can't load."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    try:
        # A browser that was never here: in the shared one, the offline copy (sw.js) would bring the blocked script back.
        fresh = getattr(browser, "ctx", None)
        new = (fresh.browser if fresh else browser).new_context(service_workers="block")
        first = new.new_page()
        first.route("**/main.js", lambda r: r.abort())
        first.goto(f"{site}web/")
        first.wait_for_selector("#load-failed:not([hidden])", timeout=20_000)
        assert "Check your connection" in first.locator("#load-failed").inner_text()
        first.unroute("**/main.js")
        first.locator("#load-failed button").click()
        first.wait_for_selector("body[data-ready]", timeout=90_000)
        assert first.locator("#load-failed").is_hidden()
        new.close()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]", timeout=60_000)
        page.get_by_role("button", name="Detailed check").click()
        page.locator("input[type=file]").first.set_input_files({"name": "thing.obj", "mimeType": "text/plain", "buffer": b"v 0 0 0"})
        page.wait_for_selector(".drop-error")
        assert "OBJ files don't work here. Use an STL" in page.locator(".drop-error").inner_text()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="Wall hook").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=240_000)
        page.evaluate("() => fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'bambu_p1s' } })")
        assert page.locator(".step-goal-cards .ui-cards__line:visible").count() == 5, "every goal says what it does"
        page.locator("[data-role=setup-carry]").get_by_role("radio", name="No").click()
        rail = page.locator(".ui-rail").inner_text()
        assert not any(x in rail for x in ("Holds", "Loads", "Load details")), rail
        nxt = page.locator(".panel-foot .ui-btn--primary")
        nxt.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Environment'")
        page.locator("[data-focus-key=env-temp-custom]").click()
        page.locator("[data-focus-key=env-custom-temp]").fill("300")
        nxt.click()
        assert page.locator("#step-title").inner_text() == "Environment", "left with a temperature that doesn't count"
        page.locator("[data-focus-key=env-custom-temp]").fill("30")
        nxt.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Analyse'")
        page.get_by_role("radio", name=re.compile("Fast")).click()
        page.get_by_role("button", name="Start optimization").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Options'", timeout=300_000)
        names = page.evaluate("() => fdmUI.store.result('optimize').options.map((o) => o.orientation)")
        assert not any("side down" in n for n in names), names
        page.screenshot(path=str(OUT / "no_weight_options.png"))
        page.get_by_role("button", name="Use this option").first.click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Simulation'")
        page.evaluate("() => fdmUI.go('done')")
        page.wait_for_selector("[data-role=done-verdict]", timeout=120_000)
        assert page.evaluate("() => fdmUI.store.get().goal") == "balanced"
        assert not errors, errors
        return f"Start to Done without a force, still Balanced; {names}; 300 °C and an OBJ file are refused; failed scripts say so"
    finally:
        page.close()


def check_new_ui_fix(browser, site: str) -> str:
    """Fix your broken prints (T-694): reachable in one click from Start (without a part) and from Done (carrying the
    part, orientation, settings and findings); three screens with ranked causes, test print and AI-chat brief."""
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        # 1. One click from Start — works with NO part loaded.
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]", timeout=90_000)
        page.locator("button[data-role='start-fix']").click()
        page.wait_for_selector(".fix-symptom-card", timeout=180_000)
        # Nothing is guessed: the printer and the material come first (T-766), and they are remembered.
        page.wait_for_function("() => document.querySelector('[data-role=fix-need-setup]')", timeout=60_000)
        assert page.locator(".fix-symptom-card").first.is_disabled(), "a symptom before the printer and the material"
        for name, pick in (("Printer", "Bambu Lab P1S"), ("Material", "PLA")):
            page.locator(".fix-setup-row").get_by_role("button", name=name).click()
            page.locator(".ui-select__pop:not([hidden]) .ui-select__option", has_text=re.compile("^" + re.escape(pick) + "(?!\\+)")).click()
        page.wait_for_function("() => !document.querySelector('[data-role=fix-need-setup]')")
        total_cards = page.locator(".fix-symptom-card").count()
        assert total_cards >= 18, f"expected >=18 symptom cards, got {total_cards}"
        page.locator(".fix-group-chip[data-group='walls']").click()
        walls_cards = page.locator(".fix-symptom-card").count()
        assert 0 < walls_cards < total_cards, (walls_cards, total_cards)
        page.locator(".fix-group-chip[data-group='all']").click()
        page.locator(".fix-symptom-card[data-symptom='stringing']").click()
        page.wait_for_selector("[data-fix-screen='questions']")
        page.locator(".fix-choice[data-question='spool_age'][data-option='wet_or_old']").click()
        page.locator("[data-role='fix-show-causes']").click()
        page.wait_for_selector("[data-fix-screen='results']")
        top_start = page.locator(".fix-cause").first.get_attribute("data-cause")
        assert top_start == "wet_filament", f"expected wet_filament first, got {top_start}"
        assert page.locator("[data-role='fix-copy-brief']").is_visible()
        assert page.locator("[data-role='fix-calibration'] button").count() >= 1

        # 2. One click from Done — carries the part, orientation, settings and findings.
        page.goto(f"{site}web/")
        page.wait_for_selector("body[data-ready]")
        page.get_by_role("button", name="Detailed check").click()
        page.get_by_role("button", name="Sample parts").click()
        page.locator(".sample-card", has_text="L-bracket").click()
        page.wait_for_function("() => document.getElementById('step-title')?.textContent === 'Setup' && fdmUI.store.get().catalog", timeout=180_000)
        page.evaluate("""() => {
          fdmUI.store.set({ profile: { ...fdmUI.store.get().profile, printer: 'prusa_mk4s', material: 'abs' }, goal: 'balanced', optimized: 1, noLoads: true,
            option: { up: [0, 0, 1], orientation: 'Flat', material: 'abs', material_name: 'ABS', nozzle: '0.4', layer_height: 0.2,
              walls: 3, top: 4, bottom: 3, infill: 0.15, minutes: 35, part_g: 18, total_g: 18, support_g: 0,
              settings: { wall_loops: '3', top_shell_layers: '4', bottom_shell_layers: '3', sparse_infill_density: '15%', layer_height: '0.20' } } });
          fdmUI.go('done'); }""")
        page.wait_for_selector("[data-role='done-fix']", timeout=60_000)
        page.wait_for_selector(".done-rows .ui-disc__head", timeout=120_000)
        page.locator("[data-role='done-fix']").click()
        page.wait_for_selector("[data-role='fix-part-bar'].has-part", timeout=60_000)
        bar_text = page.locator("[data-role='fix-part-bar']").inner_text()
        assert "l_bracket.stl" in bar_text, bar_text
        page.locator(".fix-symptom-card[data-symptom='warped_corner']").click()
        page.wait_for_selector("[data-fix-screen='questions']")
        # T-696: click a spot on the 3D part & adjust the height ring, verify live clues update
        page.wait_for_selector("[data-role='fix-stage'] canvas", timeout=30_000)
        page.locator("[data-role='fix-stage']").scroll_into_view_if_needed()
        page.wait_for_function("() => Boolean(fdmUI.services.picker.data)", timeout=30_000)
        # Project a solid flat face centroid onto the canvas and click it
        pt = page.evaluate("""() => {
          fdmUI.services.stage.resize();
          const d = fdmUI.services.picker.data;
          const flats = d.regions.filter((x) => x.kind === 'flat').sort((a, b) => b.area_mm2 - a.area_mm2);
          for (const r of flats) {
            const p = fdmUI.services.picker.toClient(r.centroid);
            if (!p.behind && fdmUI.services.picker.triangleAt(p.x, p.y) >= 0) return p;
          }
          return fdmUI.services.picker.toClient(d.regions[0].centroid);
        }""")
        page.mouse.move(pt["x"], pt["y"])
        page.wait_for_timeout(150)
        page.mouse.click(pt["x"], pt["y"])
        page.wait_for_function("() => /Layer \\d+/i.test(document.querySelector('[data-role=\"fix-spot-clues\"]')?.textContent ?? '')", timeout=30_000)
        clicked_clue = page.locator("[data-role='fix-spot-clues']").inner_text()
        assert "Layer" in clicked_clue, clicked_clue
        # Move height slider to bed (0.2 mm) -> clues update to layer 1/2 on the bed
        page.locator("input[data-role='fix-height-slider']").fill("0.2")
        page.wait_for_function("() => /Right on the bed/i.test(document.querySelector('[data-role=\"fix-spot-clues\"]')?.textContent ?? '')", timeout=30_000)
        bed_clue = page.locator("[data-role='fix-spot-clues']").inner_text()
        assert bed_clue != clicked_clue, (clicked_clue, bed_clue)
        page.locator("[data-role='fix-show-causes']").click()
        page.wait_for_selector("[data-fix-screen='results']")
        assert page.locator("[data-role='fix-part-evidence']").is_visible(), "part findings not carried into Fix"
        assert page.locator("[data-role='fix-spot-evidence']").is_visible(), "spot clues not shown on results"
        first_cause = page.locator(".fix-cause").first
        assert first_cause.get_attribute("data-cause") == "shrinkage_no_enclosure"
        assert first_cause.get_attribute("data-confidence") == "flagged_on_print"

        # T-698: apply a slicer fix, download a test print, save history + learned preset, verify Done export & reload
        with page.expect_download(timeout=60_000) as cal_dl:
            page.locator("[data-role='fix-calibration'] button").first.click()
        assert cal_dl.value.suggested_filename.endswith((".stl", ".3mf")), cal_dl.value.suggested_filename

        page.locator("[data-role='fix-apply-setting']").first.click()
        applied_settings = page.evaluate("() => fdmUI.store.get().option.settings")
        assert applied_settings.get("brim_width") == "8" and applied_settings.get("close_fan_the_first_x_layers") == "3", applied_settings

        # Save a note to history and a learned value to My presets
        page.locator("input[data-role='fix-history-input']").fill("Added 8 mm brim and closed draft")
        page.locator("[data-role='fix-save-history']").click()
        page.wait_for_selector("[data-role='fix-history']", timeout=10_000)
        assert "Added 8 mm brim" in page.locator("[data-role='fix-history']").inner_text()
        page.locator("[data-role='fix-save-preset-btn']").click()
        page.wait_for_function("() => Object.keys(fdmUI.store.get().catalog?.materials || {}).some((k) => k.startsWith('my_'))", timeout=30_000)

        # Jump back to Done and confirm the applied slicer fix shows in Done's export changes
        page.evaluate("() => fdmUI.go('done')")
        page.wait_for_selector(".done-rows .ui-disc__head", timeout=60_000)
        page.locator(".done-rows .ui-disc__head").click()
        done_settings_text = " ".join(page.locator(".done-settings li").all_inner_texts())
        assert "close fan the first x layers" in done_settings_text.lower() or "brim width" in done_settings_text.lower(), done_settings_text

        # Reload and confirm the saved history reappears for the same printer & material next visit
        page.reload()
        page.wait_for_selector("body[data-ready]", timeout=60_000)
        page.locator("button[data-role='start-fix']").click()
        page.wait_for_selector(".fix-symptom-card", timeout=180_000)
        # Switch printer/material to Prusa MK4S + ABS or check stored failure log persisted across reload
        persisted_log = page.evaluate("() => JSON.parse(localStorage.getItem('fdm.failureLog') || '[]')")
        assert any("Added 8 mm brim" in e.get("note", "") for e in persisted_log), persisted_log

        # 3. Drop a G-code with a known slip-up (grid infill) -> ranks grid_infill_collision first (T-695).
        bad_gcode = (
            "; generated by OrcaSlicer 2.2.0\nM83\nM140 S55\nM104 S215\n"
            "; FEATURE: Outer wall\nG0 X0 Y0 Z0.2 F6000\nG1 X20 Y0 E1.0 F1500\nG1 X20 Y20 E1.0 F1500\n"
            "G0 X0 Y0 Z0.4 F6000\nG1 X20 Y0 E1.0 F3000\n; sparse_infill_pattern = grid\n"
        ).encode("utf-8")
        page.locator("input[data-role='fix-gcode-input']").set_input_files(
            {"name": "grid_fail.gcode", "mimeType": "text/plain", "buffer": bad_gcode}
        )
        page.wait_for_selector("[data-role='fix-gcode-bar'].has-part", timeout=60_000)
        assert "grid_fail.gcode" in page.locator("[data-role='fix-gcode-bar']").inner_text()
        page.locator(".fix-symptom-card[data-symptom='came_loose']").click()
        page.wait_for_selector("[data-fix-screen='questions']")
        page.locator("[data-role='fix-show-causes']").click()
        page.wait_for_selector("[data-fix-screen='results']")
        assert page.locator("[data-role='fix-gcode-evidence']").is_visible()
        gc_top = page.locator(".fix-cause").first
        assert gc_top.get_attribute("data-cause") == "grid_infill_collision", gc_top.get_attribute("data-cause")
        assert gc_top.get_attribute("data-confidence") == "flagged_on_print"
        assert not errors, errors
        return f"Start ({total_cards} symptoms, {top_start} #1) + Done (warping, applied fix, test print, history) + G-code (grid_infill_collision #1)"
    finally:
        page.close()


CHECKS = [
    ("quick print", "check_quick_print"),
    ("quick print, material and design changes", "check_quick_changes"),
    ("quick print, several parts on one plate", "check_plate"),
    ("sample and STEP land on Setup", "check_new_ui"),
    ("fix failed prints", "check_new_ui_fix"),
    ("nothing to carry, and small input bugs", "check_no_weight"),
    ("old projects and shared reports open", "check_old_project"),
    ("holds", "check_new_ui_holds"),
    ("direction gizmo", "check_new_ui_gizmo"),
    ("settings", "check_new_ui_settings"),
    ("hover picker", "check_new_ui_picker"),
    ("loads", "check_new_ui_loads"),
    ("analyse", "check_new_ui_analyse"),
    ("custom analysis", "check_new_ui_custom"),
    ("options", "check_new_ui_options"),
    ("simulation", "check_new_ui_simulation"),
    ("simulation, heat", "check_new_ui_heat"),
    ("simulation, strength", "check_new_ui_strength_sim"),
    ("quality", "check_new_ui_quality"),
    ("problems", "check_new_ui_problems"),
    ("good to do", "check_new_ui_good_to_do"),
    ("done", "check_new_ui_done"),
    ("tolerances", "check_new_ui_tolerances"),
    ("tolerances extras and the hold brush", "check_new_ui_later_extras"),
    ("lighter and tuned settings", "check_new_ui_lighter_tuned"),
    ("more tools", "check_new_ui_tools"),
    ("tools mode", "check_new_ui_workshop"),
    ("tools mode, which way up", "check_new_ui_workshop_turn"),

    ("tools mode, clicks on the part", "check_new_ui_workshop_picker"),
    ("tools mode, more tools", "check_new_ui_workshop_more"),
    ("quality settings and tests", "check_new_ui_quality_calibration"),
]


def _run_suite(site: str, args) -> Run:
    with sync_playwright() as p:
        channel = None if args.browser == "chromium" else args.browser
        browser = p.chromium.launch(channel=channel, headless=not args.headed)
        ui = SharedUi(browser, site)
        run = Run(ui)
        try:
            wanted = lambda name: not args.only or re.search(args.only, name)  # noqa: E731
            for name, fn in filter(lambda c: wanted(c[0]), CHECKS):
                run.step(name, lambda fn=fn: globals()[fn](ui, site))
            if not args.quick:  # the whole journey, at both desktop sizes the plan designs for (§1.1)
                for size in ((1280, 720), (1440, 900)):
                    if not wanted(f"journey {size[0]}x{size[1]}"):
                        continue
                    run.step(f"journey {size[0]}x{size[1]}", lambda size=size: check_journey(ui, site, size))
        finally:
            ui.close()
            browser.close()
    return run


def main():
    sys.stdout.reconfigure(errors="replace")  # results quote UI text (×, →); Windows consoles may not have them
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="the checks only, without the two full journeys (CI runs this)")
    ap.add_argument("--only", metavar="TEXT", help="only the checks whose name matches this text or pattern")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--browser", default="msedge", choices=["msedge", "chrome", "chromium"],
                    help="chromium = Playwright's own build (CI: playwright install chromium)")
    ap.add_argument("--gemini-review", action="store_true", help="have the Gemini CLI review the screenshots")
    ap.add_argument("--url", help="test a published site instead of this checkout (the folder that holds web/), "
                    "e.g. https://kaengbold.github.io/fdm-dfm-tool/")
    ap.add_argument("--gemini-bin", default=str(Path.home() / ".gemini" / "bin" / "agy.exe"))
    args = ap.parse_args()
    started = time.monotonic()
    OUT.mkdir(exist_ok=True)
    site = args.url.rstrip("/") + "/" if args.url else f"http://127.0.0.1:{serve()}/"
    run = _run_suite(site, args)
    if args.gemini_review:
        gemini_review(args.gemini_bin)
    print(f"\n{len(run.failures)} failure(s) in {time.monotonic() - started:.1f}s; screenshots in {OUT}")
    sys.exit(1 if run.failures else 0)


if __name__ == "__main__":
    main()
