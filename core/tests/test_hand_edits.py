"""The Tools mode's hand-placed design changes (T-662): a round or chamfer on the clicked edge, hidden strength gaps."""

from pathlib import Path

import numpy as np
import pytest

from fdmcore import api
from fdmcore.api import session as S
from fdmcore.booleans import apply_edits
from fdmcore.mesh import Mesh

SAMPLES = Path(__file__).resolve().parents[2] / "web" / "samples"
UP = [0, 0, 1]


@pytest.fixture()
def bracket():
    """The L-bracket sample: a 60 × 30 × 5 mm base at x -30…30 with a 5 mm wall standing at x -30…-25, 40 mm tall; the
    one inside corner runs along y at x -25, z 5."""
    api.load((SAMPLES / "l_bracket.stl").read_bytes(), "l_bracket.stl")
    return Mesh(S._require().mesh.triangles.copy())


def _applied(part: Mesh, edit: dict) -> float:
    refused: list = []
    out = apply_edits(part, [edit], refused)
    assert not refused, refused
    return out.volume() - part.volume()


def test_inside_corner_round_and_chamfer_add_the_right_plastic(bracket):
    """r 3 round: r²(1 − π/4) × 30 mm ≈ 58 mm³ added; a 3 mm chamfer about 3²/2 × 30 = 135 mm³ (both reach a hair into
    the part, so a little less shows). Both name the CAD edge for the STEP write-back."""
    rnd = api.hand_edge([-24.5, 0, 5.5], UP, 3, "round")
    assert rnd["op"] == "add" and rnd["source"] == "request" and "inside corner" in rnd["title"]
    assert rnd["intent"]["op"] == "fillet" and rnd["intent"]["refs"]["edges"]
    assert _applied(bracket, rnd) == pytest.approx(9 * (1 - np.pi / 4) * 30, rel=0.1)
    ch = api.hand_edge([-24.5, 0, 5.5], UP, 3, "chamfer")
    assert ch["intent"]["op"] == "chamfer" and _applied(bracket, ch) == pytest.approx(4.5 * 30, rel=0.12)
    assert ch["id"] != rnd["id"] and api.hand_edge([-24.5, 0, 5.5], UP, 3, "round")["id"] == rnd["id"]


def test_outside_edges_are_cut_back_and_a_round_never_hangs_over(bracket):
    """The base's top outer edge takes a round (r 2: 4(1 − π/4) × 30 ≈ 26 mm³ off); its bottom edge would curl
    down into the air as a round, so it gets a 45° chamfer (2²/2 × 30 = 60 mm³ off) and says why."""
    top = api.hand_edge([29.9, 0, 4.9], UP, 2, "round")
    assert top["op"] == "cut" and top["intent"]["op"] == "fillet"
    assert -_applied(bracket, top) == pytest.approx(4 * (1 - np.pi / 4) * 30, rel=0.1)
    bottom = api.hand_edge([29.9, 0, 0.1], UP, 2, "round")
    assert "chamfer" in bottom["title"] and "hang" in bottom["description"] and bottom["intent"]["op"] == "chamfer"
    assert -_applied(bracket, bottom) == pytest.approx(60, rel=0.02)
    # Turned over, the same edge is on top and can be a round.
    assert "round" in api.hand_edge([29.9, 0, 0.1], [0, 0, -1], 2, "round")["title"]


def test_an_edge_is_one_line_not_the_whole_part(bracket):
    """A click on the base's front-right edge rounds that edge only: the chain stops at the box's corners."""
    edit = api.hand_edge([29.9, 0, 4.9], UP, 1, "chamfer")
    pts = np.asarray(edit["edge_points"])
    assert np.allclose(pts[:, 0], 30, atol=0.01) and np.allclose(pts[:, 2], 5, atol=0.01)


def test_no_edge_near_the_click_says_so(bracket):
    with pytest.raises(ValueError, match="No sharp edge"):
        api.hand_edge([0, 0, 5], UP, 2, "round")


def test_hidden_gaps_stay_inside_and_a_row_spaces_them(bracket):
    """A gap clicked on the base's top goes down into the plate with plastic all round; one on the wall's outside
    goes into the wall. A row from one spot to another places pins every few millimetres. Exact cylinders for STEP."""
    one = api.hand_gaps([[0, 0, 5]], UP, [[0, 0, 1]])
    assert one["op"] == "cut" and one["title"] == "1 hidden strength gap" and not one["refused"]
    shape = one["intent"]["shapes"][0]
    assert shape["kind"] == "ring" and shape["add"] is False and shape["outer"] == pytest.approx(0.3)
    lost = -_applied(bracket, one)
    assert 0 < lost < np.pi * 0.3 ** 2 * 5  # a 0.6 mm pin, less than the plate's height
    gx, gy, gz = one["gap_points"][0]
    assert gz >= 1.0 - 1e-6  # plastic left under it
    wall = api.hand_gaps([[-30, 0, 20]], UP, [[-1, 0, 0]])
    assert wall["gap_points"][0][0] == pytest.approx(-30 + 1.3, abs=0.05)  # 1 mm of plastic + its radius into the wall
    row = api.hand_gaps([[-20, -10, 5], [20, 10, 5]], UP, [[0, 0, 1]], row=True)
    pts = np.asarray(row["gap_points"])
    assert len(pts) >= 10 and np.diff(pts[:, 0]).min() > 2


def test_a_gap_where_the_part_is_too_thin_is_refused(bracket):
    """The wall's top edge: no room for 1 mm of plastic round a pin hole there."""
    with pytest.raises(ValueError, match="No gap fits"):
        api.hand_gaps([[-29.5, 14.5, 39.9]], UP, [[0, 0, 1]])


def test_engraved_text_cuts_letters_into_the_face(bracket):
    """“TOP” on the wall's outside: cut 0.6 mm deep, standing upright (the letters' height runs along the build
    direction), nothing to warn about; every letter piece is closed (the booleans take them)."""
    edit = api.hand_text([-30, 0, 15], UP, "TOP", "engrave", 8)
    assert edit["op"] == "cut" and edit["title"] == 'Engrave "TOP"' and edit["warnings"] == []
    pts = np.frombuffer(edit["mesh"], "<f4").reshape(-1, 3)
    assert pts[:, 0].max() == pytest.approx(-29.4, abs=0.01)  # 0.6 mm into the 5 mm wall (its face is at x = -30)
    assert pts[:, 0].min() == pytest.approx(-30.15, abs=0.01)  # and a hair outside, so the cut leaves no skin
    assert np.ptp(pts[:, 2]) == pytest.approx(edit["size_mm"][1], abs=0.05)  # upright: the letters' height is in Z
    assert np.ptp(pts[:, 1]) > np.ptp(pts[:, 2])  # reads along the wall
    assert -_applied(bracket, edit) > 10
    assert edit["intent"]["op"] == "text" and len(edit["intent"]["shapes"]) == 3


def test_embossed_text_stands_out_and_may_grow_the_part(bracket):
    edit = api.hand_text([0, -15, 2.5], UP, "AB8", "emboss", 4, stroke=0.8)
    assert edit["op"] == "add" and edit["placed_by_user"] is True
    assert _applied(bracket, edit) > 5
    assert not any("small" in w for w in edit["warnings"])


def test_text_warnings_follow_the_nozzle_and_layers(bracket):
    """Strokes under 2 line widths, under 2 layers deep, letters under 5 strokes tall, characters the font lacks,
    and text running over the face's edge (the Ø6 hole) each get a plain warning."""
    edit = api.hand_text([10, -4, 5], UP, "M3 Ä", "engrave", 2.5, depth=0.3, stroke=0.6,
                         profile={"nozzle": "0.4", "layer_height_mm": 0.2})
    text = " ".join(edit["warnings"])
    for words in ("thinner than 2 lines", "Less than 2 layers", "at least 3.0 mm tall", "doesn't have: Ä", "edge of this face"):
        assert words in text, (words, edit["warnings"])
    assert edit["title"] == 'Engrave "M3 Ä"'


def test_every_glyph_gives_closed_pieces():
    """The ear-clipped letter pieces stay closed for the whole font at small and large sizes (a Delaunay cap left
    T-junctions the mesh booleans refuse)."""
    import shapely
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    from manifold3d import Error

    from fdmcore.booleans import _to_manifold
    from fdmcore.handedits import letter_pieces
    from fdmcore.textfont import GLYPHS, layout

    text = "".join(k for k in GLYPHS if len(k) == 1)
    for height, stroke in ((3, 0.84), (10, 1.25)):
        strokes, _ = layout(text, height, stroke * 1.6)
        shape = unary_union([shapely.buffer(LineString(s), stroke / 2, quad_segs=3) for s in strokes])
        for poly in shape.geoms:
            pieces = letter_pieces(poly, -0.15, 0.6)
            assert pieces
            vol = sum(Mesh(q).volume() for q in pieces)
            assert vol == pytest.approx(poly.area * 0.75, rel=0.02)
            for q in pieces:
                assert _to_manifold(q).status() == Error.NoError
