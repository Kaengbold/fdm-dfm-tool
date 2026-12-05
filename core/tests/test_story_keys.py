"""Result explanations are built from whole-sentence message keys (T-643), so a translation is one more table."""
import importlib
import itertools
from types import SimpleNamespace
from unittest.mock import patch

import fdmcore.api  # noqa: F401  (loads the package so the submodules below resolve)
from fdmcore.messages import format_message, load_messages, story
from fdmcore.profile import Profile

S = importlib.import_module("fdmcore.api.strength")
W = importlib.import_module("fdmcore.api.warping")
TABLE = load_messages("en")


def _keys(message):
    """Every key in a message, nested parameters included."""
    yield message["key"]
    for value in message.get("params", {}).values():
        if isinstance(value, dict) and "key" in value:
            yield from _keys(value)


def _check(messages):
    assert messages and all(isinstance(m, dict) for m in messages)
    for m in messages:
        missing = [k for k in _keys(m) if k not in TABLE]
        assert not missing, missing
        text = format_message(m)
        assert "{" not in text, text  # every placeholder filled
        assert (text[0].isupper() or text[0].isdigit()) and text.rstrip()[-1] in ".!)", text  # a whole sentence, not a piece
    return story(messages)


def test_strength_stories_use_whole_sentence_keys():
    for p, mode, verdict, sf, near in itertools.product(
            [Profile.from_dict({}), Profile.from_dict({"use_temp_c": 50}), Profile.from_dict({"use_temp_c": 90}),
             Profile.from_dict({"constant_load": True})],
            ["layers", "material", "lines", "buckling"], ["fine", "borderline", "likely to break"], [0.45, 2.6, float("inf")],
            [False, True]):
        r = {"critical_point_print": [0, 0, 12.4], "mode": mode, "verdict": verdict, "safety_factor": sf, "near_support": near}
        assert _check(S._strength_story_list(r, p)) == S._strength_story(None, None, r, p)


def test_settings_stories_use_whole_sentence_keys():
    for met, sf, orient, compared in itertools.product([True, False], [1.3, 150], ["this one", "strongest"], [False, True]):
        best = dict(met=met, safety_factor=sf, walls=3, top=4, bottom=5, infill=0.25, grams=22.4, orientation=orient,
                    alternatives=[{"met": True, "grams": 31.6}])
        _check(S._optimise_story_list(best, 2.0, compared))
    for n, met, saves, mins in itertools.product([1, 3], [True, False], [0.2, 4.6], [0.4, 3.2]):
        zoned = {"zones": [{"infill": 0.4, "walls": 5}] * n, "walls": 2, "infill": 0.15, "met": met, "safety_factor": 2.34,
                 "grams": 18.6, "saves_grams": saves, "saves_min": mins, "zones_from": "strength result"}
        text = _check(S._zoned_story_list(zoned, 3.0))
        assert ("zones with" in text) == (n > 1)  # plural chosen by count, not glued on


def test_dynamics_and_warp_stories_use_whole_sentence_keys():
    for hz, hard, soft in itertools.product([12.3, 88.8, 412.0], [0.5, 2.5], [0.8, 1.6, 2.4]):
        _check(S._dynamics_story_list(dict(frequency_hz=hz, drop_mm=50, impact_safety=hard, impact_safety_soft=soft,
                                           impact_factor=6.4, impact_factor_soft=3.2, sag_mm=0.123, static_safety=7.7)))
    brim = {"modeled": True, "message": {"key": "warp.outer_brim", "params": {"width": 5.0}}}
    for enc, verdict, share in itertools.product(["none", "passive", "heated"], ["fine", "might lift", "likely to lift"], [0.1, 0.3, 0.7]):
        p = SimpleNamespace(enclosure=enc, printer={"name": "Test printer"}, material={"name": "PETG"})
        r = {"lift_ratio": 0.8, "reference_mm": 62.3, "verdict": verdict, "max_mm": 0.456, "stress_share": share, "stress_max": 11.7,
             "brim": brim}
        _check(W._warp_story_list(r, p))


def test_api_results_carry_the_messages():
    """The API hands out the messages beside the English text, and they say the same."""
    out = S._explain({}, S._optimise_story_list(dict(met=True, safety_factor=2.5, walls=3, top=4, bottom=5, infill=0.25, grams=22.4,
                                                    orientation="this one", alternatives=[]), 2.0, False))
    assert out["explanation"] == story(out["explanation_messages"])
    assert out["explanation"].startswith("3 walls, 4 top / 5 bottom layers and 25% infill reach about ×2.5 (you need ×2)")
    with patch.object(S, "required_safety", return_value=2):
        r = {"critical_point_print": [0, 0, 3], "mode": "layers", "verdict": "fine", "safety_factor": 7.0}
        assert S._strength_story_list(r, Profile.from_dict({}))[0]["params"]["band"]["key"] == "strength.band.plenty"


def test_heat_fit_and_split_texts_use_whole_sentence_keys():
    H = importlib.import_module("fdmcore.api.heat")
    from fdmcore.features import fit_size_messages, gap_size_messages

    for plan, hot, tower, guessed in itertools.product([[], [1]], [0, 1, 3], [False, True], [False, True]):
        r = {"before": {"too_hot": hot, "too_cold": 2, "print_min": 3.0}, "gcode": {"plan": plan, "too_hot": 1, "too_cold": 1, "print_min": 4.25},
             "slicer": {"too_hot": 1, "too_cold": 0, "print_min": 15.0, "cooling": {"ranges": [1], "tower": tower}},
             "aux_fan_estimated": True, "confidence": "partly tuned", "guessed": guessed}
        for line in H._cooling_summary_messages(r):
            _check(line)
    p = SimpleNamespace(material={"hole_error_mm": -0.12}, layer_height=0.2)
    for kind, fit, axis in itertools.product(["hole", "post"], ["press", "snug", "sliding", "loose"], [[0, 0, 1], [1, 0, 0]]):
        size, told = fit_size_messages({"type": kind, "diameter": 8.0, "axis": axis}, 8, fit, [0, 0, 1], p, 0.1)
        assert "Ø8 mm" in _check(told) or kind == "post"
    import numpy as np
    for kind, normal in itertools.product(["slot", "tab"], [np.array([0, 0, 1.0]), np.array([1.0, 0, 0])]):
        _check(gap_size_messages({"kind": kind, "distance_mm": 3.0, "normal_a": normal}, 3, "snug", [0, 0, 1], p, 0.1)[1])
    for n in (1, 2, 3):
        text = format_message({"key": "split.cut", "params": {"count": n, "axis": "x", "at": list(range(n)), "pieces": n + 1}})
        assert ("once" in text) == (n == 1) and "{" not in text
    _check([{"key": "split.placed", "params": {"axis": "x", "at": 12.5}}])
    _check([{"key": "split.placed_turned", "params": {"axis": "y", "angle": 45, "at": 10.6}},
            {"key": "split.dovetail_turned", "params": {"gap": 0.2}}])
