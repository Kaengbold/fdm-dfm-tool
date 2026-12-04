""""Install app" in Edge / Chrome (T-449): the page links a web app manifest whose icons exist at the sizes it states."""

import json
import struct
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "web"


def _png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


def test_the_manifest_makes_the_app_installable():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<link rel="manifest" href="manifest.webmanifest" />' in page
    manifest = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] and manifest["display"] == "standalone" and manifest["start_url"] == "./"
    sizes = set()
    for icon in manifest["icons"]:
        path = WEB / icon["src"]
        assert path.is_file(), icon["src"]
        if icon["type"] == "image/png":
            w, h = _png_size(path)
            assert icon["sizes"] == f"{w}x{h}", icon["src"]
            sizes.add((w, icon.get("purpose", "any")))
    # Chromium offers to install with a 192 and a 512 px icon; Android crops the maskable one.
    assert {(192, "any"), (512, "any"), (512, "maskable")} <= sizes
    for linked in ("img/icon.svg", "img/apple-touch-icon.png"):
        assert f'href="{linked}"' in page and (WEB / linked).is_file()
