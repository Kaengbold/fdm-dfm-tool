"""The Tools mode's "Which way up?" (T-729, web/steps/tools/turn.js): the turn that puts a clicked face on the bed
points its normal straight down and is a proper rotation (so triangles keep their winding), quarter turns stay exact,
and turning back by the transpose gives the part as it lay in the file."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def turns(tmp_path_factory):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    copy = tmp_path_factory.mktemp("turn") / "turn.mjs"
    copy.write_text((ROOT / "web" / "steps" / "tools" / "turn.js").read_text(encoding="utf-8"), encoding="utf-8")
    normals = [[0.3, -0.5, 0.8], [0, 1, 0], [0, 0, 1], [0, 0, -1], [-1, 0, 0], [0.001, 0, 1]]
    script = (f'import * as T from "{copy.as_uri()}";\n'
              f"const normals = {json.dumps(normals)};\n"
              "const tri = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]);\n"
              "const back = T.mul(T.transpose(T.QUICK_TURNS.side), T.mul(T.transpose(T.QUICK_TURNS.forward), T.mul(T.QUICK_TURNS.forward, T.QUICK_TURNS.side)));\n"
              "console.log(JSON.stringify({ normals, down: normals.map((n) => T.faceDown(n)), quick: T.QUICK_TURNS,\n"
              "  soup: Array.from(T.turnSoup(tri, T.QUICK_TURNS.forward)), back: T.isIdentity(back),\n"
              "  axis: [0, 1, 2].map((k) => [T.axisTurn(k, 90), T.axisTurn(k, 37.5)]),\n"
              "  frame: T.inPartFrame(T.axisTurn(2, 90), T.QUICK_TURNS.forward),\n"
              "  snap: [T.snapTurn(52, true), T.snapTurn(-8, true), T.snapTurn(52.345, false)] }));\n")
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_a_clicked_face_ends_flat_on_the_bed(turns):
    for n, r in zip(turns["normals"], turns["down"]):
        r = np.asarray(r)
        n = np.asarray(n, float) / np.linalg.norm(n)
        np.testing.assert_allclose(r @ n, [0, 0, -1], atol=1e-9)
        np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-9)
        assert np.linalg.det(r) == pytest.approx(1.0)  # turned, never mirrored


def test_quick_turns_are_exact_quarter_and_half_turns(turns):
    for r in turns["quick"].values():
        r = np.asarray(r, float)
        assert set(np.unique(r)) <= {-1.0, 0.0, 1.0} and np.linalg.det(r) == 1.0
    assert turns["back"]


def test_triangles_turn_with_the_part(turns):
    soup = np.asarray(turns["soup"]).reshape(3, 3)
    np.testing.assert_allclose(soup, (np.asarray(turns["quick"]["forward"]) @ np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]]).T).T)


def test_ring_turns_are_right_handed_about_their_axis(turns):
    """Rotate rings (T-756): red / green / blue turn about X / Y / Z, counter-clockwise seen from the axis' tip, like
    the slicers; any angle stays a proper rotation."""
    for k, (quarter, any_angle) in enumerate(turns["axis"]):
        q = np.asarray(quarter)
        e = np.eye(3)
        np.testing.assert_allclose(q @ e[(k + 1) % 3], e[(k + 2) % 3], atol=1e-12)  # X: y → z, Y: z → x, Z: x → y
        np.testing.assert_allclose(q @ e[k], e[k], atol=1e-12)
        a = np.asarray(any_angle)
        np.testing.assert_allclose(a @ a.T, np.eye(3), atol=1e-12)
        assert np.linalg.det(a) == pytest.approx(1.0)
        assert np.degrees(np.arccos((np.trace(a) - 1) / 2)) == pytest.approx(37.5)


def test_a_screen_turn_becomes_the_same_turn_of_the_shown_part(turns):
    """Turning the shown part (shown = q · part) by d on screen is turning the part itself by qᵀ · d · q."""
    q = np.asarray(turns["quick"]["forward"], float)
    d = np.asarray(turns["axis"][2][0], float)
    m = np.asarray(turns["frame"], float)
    np.testing.assert_allclose(q @ m, d @ q, atol=1e-12)


def test_dragging_over_the_scale_turns_in_15_degree_steps(turns):
    assert turns["snap"] == [45, -15, 52.3]
