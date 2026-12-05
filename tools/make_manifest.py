"""Regenerate core/fdmcore/manifest.json — the engine files the web worker loads.

Usage: python tools/make_manifest.py            # file list (committed; changes only when files are added / removed)
       python tools/make_manifest.py --hashes   # {file: content hash} (Pages build only)
       python tools/make_manifest.py --app-version _site/web   # the built app's app-version.json (Pages build only)

With hashes the worker and sw.js cache each file until its content changes. They are not
committed: every engine edit would then need a re-run, parallel branches would conflict on
this file, and a stale hash would serve old code to a local dev server.
"""

import hashlib
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "core" / "fdmcore"
LOCAL_ONLY = {"mcp_server.py", "booleans.py", "slicer_cli.py", "cli.py", "local.py"}  # need packages Pyodide doesn't have, or run programs


def file_hash(path: Path) -> str:
    """Short content hash with LF normalisation so Windows and Linux checkouts agree."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:12]


def build_manifest(pkg: Path = PKG) -> dict[str, str]:
    entries = sorted(
        (rel, file_hash(p))
        for p in pkg.rglob("*")
        if p.suffix in (".py", ".yaml") and (rel := str(p.relative_to(pkg)).replace("\\", "/")) not in LOCAL_ONLY
    )
    return dict(entries)


def app_version(web: Path) -> str:
    """One hash over every file of the built app (paths and contents). sw.js serves the app's files cache-first
    while the site's app-version.json stays the same, and fetches them fresh once it changes (T-647). Only the
    Pages build writes it: a dev server without the file keeps fetching every file fresh."""
    h = hashlib.sha256()
    for p in sorted(q for q in web.rglob("*") if q.is_file() and q.name != "app-version.json"):
        h.update(p.relative_to(web).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


if __name__ == "__main__":
    if "--app-version" in sys.argv:
        web = Path(sys.argv[sys.argv.index("--app-version") + 1])
        version = app_version(web)
        (web / "app-version.json").write_text(json.dumps({"version": version}) + "\n", encoding="utf-8")
        print("app version", version)
        sys.exit(0)
    manifest = build_manifest()
    if "--hashes" not in sys.argv:
        manifest = list(manifest)
    (PKG / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    print(f"{len(manifest)} files")
