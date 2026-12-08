"""T-683: tool card icons, 'how it prints' pictures, and ghost size labels."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fdmcore import handshapes
from fdmcore.mesh import Mesh

ROOT = Path(__file__).resolve().parents[2]


def _box(sx: float = 40.0, sy: float = 40.0, sz: float = 10.0) -> Mesh:
    x0, x1 = -sx / 2, sx / 2
    y0, y1 = -sy / 2, sy / 2
    z0, z1 = 0.0, sz
    v = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], float)
    f = np.array([
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6],
        [3, 0, 4], [3, 4, 7],
    ], np.int32)
    return Mesh(v[f])


def test_engine_returns_wall_left_and_roof_metadata():
    m = _box(40.0, 40.0, 10.0)
    hole = handshapes.hole_edit(m, [10.0, 0.0, 10.0], [0, 0, 1], size="M3", kind="insert")
    assert hole["wall_left_mm"] is not None
    # M3 insert hole radius ~2.0 mm, centre at x=10 -> edge at x=20 -> wall left ~8.0 mm
    assert abs(hole["wall_left_mm"] - (10.0 - hole["intent"]["params"]["diameter_mm"] / 2)) < 0.15

    mag_closed = handshapes.magnet_edit(m, [0.0, 0.0, 10.0], [0, 0, 1], diameter=6.0, height=2.0, kind="closed")
    assert mag_closed["roof_mm"] == pytest.approx(0.6, abs=0.05)
    assert mag_closed["pause_layer"] >= 1
    assert mag_closed["wall_left_mm"] is not None and mag_closed["wall_left_mm"] > 15.0

    mag_open = handshapes.magnet_edit(m, [0.0, 0.0, 10.0], [0, 0, 1], diameter=6.0, height=2.0, kind="open")
    assert mag_open["wall_left_mm"] is not None and mag_open["wall_left_mm"] > 15.0

    mag_slot = handshapes.magnet_edit(m, [10.0, 0.0, 10.0], [0, 0, 1], diameter=6.0, height=2.0, kind="slot")
    assert mag_slot["roof_mm"] == pytest.approx(0.6, abs=0.05)
    assert mag_slot["slot_length_mm"] > 0

    foot = handshapes.foot_recess_edit(m, [0.0, 0.0, 0.0], [0, 0, 1], diameter=10.0, depth=1.5)
    assert foot["wall_left_mm"] is not None and foot["wall_left_mm"] > 10.0

    pf = handshapes.press_fit_edit(m, [0.0, 0.0, 10.0], [0, 0, 1], kind="hole", diameter=6.0, length=6.0)
    assert pf["wall_left_mm"] is not None and pf["wall_left_mm"] > 15.0


def test_every_tool_card_has_icon_picture_and_message_key():
    ws = (ROOT / "web" / "steps" / "workshop.js").read_text(encoding="utf-8")
    m = re.search(r"export const TOOL_CARDS = \[(.*?)\];", ws, re.S)
    assert m, "TOOL_CARDS not found"
    card_ids = re.findall(r'id:\s*"([^"]+)"', m.group(1))
    assert len(card_ids) >= 20

    en = (ROOT / "web" / "messages" / "en.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'^  "([\w.]+)":', en, re.M))
    missing_pic_keys = [cid for cid in card_ids if f"hand.pic.{cid}" not in keys]
    assert not missing_pic_keys, f"missing hand.pic.* keys: {missing_pic_keys}"

    anim_src = (ROOT / "web" / "steps" / "problemanim.js").read_text(encoding="utf-8")
    for cid in card_ids:
        assert f'case "{cid}":' in anim_src, f"missing tool picture scene for {cid}"

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to run ghostLabels checks")

    script = """
      import fs from 'node:fs';
      const url = (src) => 'data:text/javascript;base64,' + Buffer.from(src).toString('base64');
      const web = process.argv[1];
      const en = url(fs.readFileSync(web + '/messages/en.js', 'utf8'));
      const i18nUrl = url(fs.readFileSync(web + '/i18n.js', 'utf8').replace('"./messages/en.js"', JSON.stringify(en)));
      const domUrl = url(fs.readFileSync(web + '/ui/dom.js', 'utf8'));
      const animSrc = fs.readFileSync(web + '/steps/problemanim.js', 'utf8')
        .replace('"../ui/dom.js"', JSON.stringify(domUrl))
        .replace('"../i18n.js"', JSON.stringify(i18nUrl));
      const { TOOL_ICONS, ghostLabels } = await import(url(animSrc));
      const { t } = await import(i18nUrl);
      const cardIds = JSON.parse(fs.readFileSync(0, 'utf8'));
      const missingIcons = cardIds.filter((id) => !TOOL_ICONS[id]?.length);
      const out = {
        missingIcons,
        hole: ghostLabels('hole', { intent: { params: { diameter_mm: 4.0, depth_mm: 6.2 } }, wall_left_mm: 2.1 }, t),
        magnetClosed: ghostLabels('magnet', { intent: { params: { kind: 'closed', diameter_mm: 6.3, height_mm: 2.3 } }, roof_mm: 0.6, pause_layer: 23, wall_left_mm: 2.1 }, t),
        gaps: ghostLabels('gaps', { intent: { params: { shape: 'pins', diameter_mm: 0.2, count: 3 } } }, t),
        bridge: ghostLabels('bridge', { intent: { params: { kind: 'steps', wide_mm: 8.0, narrow_mm: 4.0, layer_height_mm: 0.2 } } }, t),
      };
      process.stdout.write(JSON.stringify(out));
    """
    res = subprocess.run(
        [node, "--input-type=module", "-e", script, str(ROOT / "web")],
        input=json.dumps(card_ids),
        text=True, encoding="utf-8", capture_output=True, check=True, timeout=30,
    )
    data = json.loads(res.stdout)
    assert not data["missingIcons"], f"missing TOOL_ICONS entries: {data['missingIcons']}"
    assert [x["text"] for x in data["hole"]] == ["Ø 4.0 × 6.2 mm", "Wall left 2.1 mm"]
    assert [x["text"] for x in data["magnetClosed"]] == [
        "Ø 6.3 × 2.3 mm", "Roof 0.6 mm · pause at layer 23", "Wall left 2.1 mm",
    ]
    assert data["gaps"][0]["text"] == "3 gaps · Ø 0.2 mm"
    assert [x["text"] for x in data["bridge"]] == ["Ø 8.0 → Ø 4.0 mm", "2 bridge layers (0.4 mm)"]


def test_tool_card_lines_are_short_and_plain():
    """T-717: the line under each tool card says what it does in one short, plain sentence (hobbyists, not engineers);
    the how-it-works detail lives in the example shown on hover."""
    ws = (ROOT / "web" / "steps" / "workshop.js").read_text(encoding="utf-8")
    card_ids = re.findall(r'id:\s*"([^"]+)"', re.search(r"export const TOOL_CARDS = \[(.*?)\];", ws, re.S).group(1))
    en = (ROOT / "web" / "messages" / "en.js").read_text(encoding="utf-8")
    text = dict(re.findall(r'^  "([\w.]+)":\s*"((?:[^"\\]|\\.)*)",', en, re.M))
    for key in ("workshop.demo.hint", "workshop.demo.before", "workshop.demo.after"):
        assert key in text, key
    jargon = re.compile(r"perimeter|arachne|tolerance|registration|flank|crest|M\d+\+|≥|male|female", re.I)
    for cid in card_ids:
        line = text[f"workshop.tool.{cid}.line"]
        first = line.split(". ")[0]
        assert len(first) <= 90, (cid, line)
        assert not jargon.search(line), (cid, line)
        # The how-it-works sentence fits the example box's fixed height (three short lines).
        assert len(text[f"hand.pic.{cid}"]) <= 150, (cid, text[f"hand.pic.{cid}"])
