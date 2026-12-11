"""The service worker serves the published app's files from its cache while app-version.json stays the same, and
fetches them again once it changes (T-647). A site without the file (a dev server) keeps fetching every file fresh."""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _site(tmp: Path) -> Path:
    """A copy of what the Pages build serves: web/ and the engine next to it."""
    shutil.copytree(ROOT / "web", tmp / "web", ignore=shutil.ignore_patterns("samples"))
    shutil.copytree(ROOT / "core" / "fdmcore", tmp / "core" / "fdmcore", ignore=shutil.ignore_patterns("__pycache__", "tests"))
    return tmp


def _serve(directory: Path, seen: list[str]):
    class Handler(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript", ".mjs": "text/javascript"}

        def log_message(self, *args) -> None:
            pass

        def do_GET(self):  # noqa: N802 - the http.server name
            seen.append(self.path.split("?")[0])
            super().do_GET()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _visit(ctx, url: str) -> str:
    page = ctx.new_page()
    page.goto(url)
    page.get_by_role("button", name="Part to optimal print").wait_for(timeout=60_000)
    page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
    controlled = page.evaluate("Boolean(navigator.serviceWorker.controller)")
    text = page.evaluate("fetch('messages/en.js').then((r) => r.text())")
    page.close()
    assert controlled
    return text


def test_a_published_version_comes_from_the_cache_until_it_changes(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    site = _site(tmp_path)
    version = site / "web" / "app-version.json"
    version.write_text(json.dumps({"version": "v1"}))
    seen: list[str] = []
    server = _serve(site, seen)
    url = f"http://127.0.0.1:{server.server_address[1]}/web/"
    with sync_api.sync_playwright() as p:
        browser = None
        for kw in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                browser = p.chromium.launch(**kw)
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("no browser for Playwright")
        ctx = browser.new_context()
        try:
            page = ctx.new_page()  # the first visit installs the worker
            page.goto(url)
            page.evaluate("navigator.serviceWorker.ready.then(() => 1)")
            page.close()
            _visit(ctx, url)  # fills the cache for v1
            seen.clear()
            _visit(ctx, url)
            # The browser itself may look for a new sw.js on a visit; that request never reaches the worker.
            app_files = [s for s in seen if s.startswith("/web/") and s not in ("/web/", "/web/app-version.json", "/web/sw.js")]
            assert "/web/" in seen and "/web/app-version.json" in seen
            assert app_files == [], app_files  # main.js, the steps, the styles, the messages: all from the cache

            # A new deploy: the changed file arrives with the new version.
            messages = site / "web" / "messages" / "en.js"
            messages.write_text(messages.read_text(encoding="utf-8") + "\n// deployed again\n", encoding="utf-8")
            version.write_text(json.dumps({"version": "v2"}))
            seen.clear()
            assert "deployed again" in _visit(ctx, url)
            assert "/web/main.js" in seen

            # No app-version.json, like a dev server: every app file is asked for again.
            version.unlink()
            seen.clear()
            _visit(ctx, url)
            assert "/web/main.js" in seen and "/web/messages/en.js" in seen
        finally:
            ctx.close()
            browser.close()
            server.shutdown()
