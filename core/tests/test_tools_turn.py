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
              "  soup: Array.from(T.turnSoup(tri, T.QUICK_TURNS.forward)), back: T.isIdentity(back) }));\n")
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
