"""server/evals/earth_drivability.py: drivability read from a built side's terrain and road tiles, on synthetic
heightmaps and surfaces (no Earth tree, no build).

    python -m pytest server/evals/tests/test_earth_drivability.py
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import earth_drivability as ed  # noqa: E402
import earth_view as ev  # noqa: E402


def quad(x0, y0, x1, y1, z):
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return np.array([[a, b, c], [a, c, d]], np.float64)


def surfaces(*tris):
    t = np.concatenate(tris) if tris else np.zeros((0, 3, 3))
    return ev.Surfaces(t)


EMPTY = surfaces()


def grid(z0=0.0):
    """An 81 x 81 m heightmap at 1 m from (-40, -40), flat at z0."""
    return np.full((81, 81), z0, np.float64), -40.0, -40.0


def bump(z, x0, y0, x, y, h=0.5):
    """A one-node bump at world (x, y) (a 1 m triangular peak over +-1 m)."""
    z[int(round(y - y0)), int(round(x - x0))] = h
    return z


def ml(xy=((-20.0, 0.0), (20.0, 0.0)), ranges=(), cls="residential", half=5.0, fid="f1"):
    return {"road": [(np.asarray(xy, np.float64), list(ranges))], "road_cls": [cls],
            "road_half": [half], "road_id": [fid]}


def test_flat_ground_road_is_drivable_with_three_wheel_tracks():
    z, x0, y0 = grid()
    r = ed.measure_lines(ml(), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 25.0)
    assert r["score"] == 0.0 and r["steps"] == 0 and r["parts"] == {}
    assert r["roads"] == 1 and r["tracks_sampled"] == 3


def test_a_bump_on_a_wheel_track_scores_by_the_log2_rule():
    z, x0, y0 = grid()
    bump(z, x0, y0, 0.0, 4.2)              # (left track at half 5 - TRACK_IN_M 0.8)
    r = ed.measure_lines(ml(), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 25.0)
    assert r["steps"] > 0 and r["score"] > 0
    key = "ground:f1"
    assert key in r["parts"] and r["parts"][key]["class"] == "residential"
    part = r["parts"][key]
    assert part["step_m"] > 0.1 and len(part["step_m_at"]) == 2
    assert "grade" not in part and "lift_g" not in part     # (residential: not a major class)
    assert r["score"] == pytest.approx(np.log2(part["step_m"] / 0.10), abs=1e-3)
    assert r["tracks_sampled"] == 3


def test_a_narrow_road_is_only_its_centre_track():
    z, x0, y0 = grid()
    bump(z, x0, y0, 0.0, 4.2)
    r = ed.measure_lines(ml(half=0.5), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 25.0)
    assert r["steps"] == 0 and r["parts"] == {} and r["tracks_sampled"] == 1


def test_grade_and_lift_are_centre_only_on_major_classes():
    z, x0, y0 = grid()
    bump(z, x0, y0, 0.0, 0.0, h=1.0)        # the centre line
    major = ed.measure_lines(ml(cls="motorway"), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 25.0)
    p = major["parts"]["ground:f1"]
    assert p["class"] == "motorway" and p["grade"] > 0.15 and p["lift_g"] > 0.2 and p["step_m"] > 0.1
    minor = ed.measure_lines(ml(cls="residential"), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 25.0)
    assert "grade" not in minor["parts"]["ground:f1"] and "lift_g" not in minor["parts"]["ground:f1"]


def test_only_samples_inside_the_radius_are_measured():
    z, x0, y0 = grid()
    z = bump(z, x0, y0, 15.0, 0.0)
    r = ed.measure_lines(ml(xy=((-20.0, 0.0), (20.0, 0.0))), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 5.0)
    assert r["steps"] == 0 and r["parts"] == {} and r["roads"] == 1
    z = bump(z, x0, y0, 0.0, 0.0)
    r = ed.measure_lines(ml(xy=((-20.0, 0.0), (20.0, 0.0))), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 5.0)
    assert r["steps"] > 0 and r["parts"]
    with pytest.raises(ValueError):
        ed.measure_lines(ml(xy=((-20.0, 30.0), (20.0, 30.0))), z, x0, y0, EMPTY, EMPTY, 0.0, 0.0, 5.0)


def test_a_bridge_stretch_stands_on_its_deck():
    z, x0, y0 = grid()
    deck = surfaces(quad(-8, -10, 8, 10, 5.0))
    line = ((-30.0, 0.0), (30.0, 0.0))
    r = ed.measure_lines(ml(xy=line, ranges=[(0.4, 0.6, "bridge")], cls="motorway"), z, x0, y0,
                         deck, EMPTY, 0.0, 0.0, 40.0)
    assert r["steps"] > 0 and r["score"] > 0
    assert "bridge:f1" in r["parts"] and r["parts"]["bridge:f1"]["class"] == "motorway"
    assert r["parts"]["bridge:f1"]["step_m"] > 1.0


def test_bridge_takes_the_deck_or_the_ground_whichever_is_higher():
    z, x0, y0 = grid(z0=1.0)
    deck = surfaces(quad(-8, -10, 8, 10, 0.7))      # (0.3 m under the ground, within DECK_UNDER_M)
    r = ed.measure_lines(ml(xy=((-30.0, 0.0), (30.0, 0.0)), ranges=[(0.4, 0.6, "bridge")]),
                         z, x0, y0, deck, EMPTY, 0.0, 0.0, 40.0)
    assert r["steps"] == 0 and r["score"] == 0.0 and r["parts"] == {}


def test_a_tunnel_stretch_stands_on_the_lowest_road_or_deck_level():
    z, x0, y0 = grid()
    floors = surfaces(quad(-8, -10, 8, 10, -5.0), quad(-8, -10, 8, 10, -2.0))
    line = ((-30.0, 0.0), (30.0, 0.0))
    r = ed.measure_lines(ml(xy=line, ranges=[(0.4, 0.6, "tunnel")], cls="motorway"), z, x0, y0,
                         EMPTY, floors, 0.0, 0.0, 40.0)
    assert r["steps"] > 0 and "tunnel:f1" in r["parts"]
    assert r["parts"]["tunnel:f1"]["step_m"] > 4.0        # (a 5 m drop to the -5 m floor, not 2 m)


def test_levels_are_chosen_by_continuity_not_by_the_highest_deck_alone():
    z, x0, y0 = grid()
    lower = quad(-14, -10, 14, 10, 0.0)
    upper = np.concatenate([quad(-14, -10, -10, 10, 10.0), quad(10, -10, 14, 10, 10.0)])
    deck = surfaces(lower, upper)
    r = ed.measure_lines(ml(xy=((-12.0, 0.0), (12.0, 0.0)), ranges=[(0.0, 1.0, "bridge")]),
                         z, x0, y0, deck, EMPTY, 0.0, 0.0, 30.0)
    assert r["steps"] == 0 and r["score"] == 0.0 and r["parts"] == {}


def test_a_ground_road_crossing_a_tunnel_takes_its_built_deck():
    z, x0, y0 = grid()
    deck = surfaces(quad(-10, -5, 10, 5, 5.0))
    a = ((-20.0, 0.0), (20.0, 0.0))
    b = ((0.0, -10.0), (0.0, 10.0))
    both = {"road": [(np.asarray(a, float), []), (np.asarray(b, float), [(0.0, 1.0, "tunnel")])],
            "road_cls": ["residential", "residential"], "road_half": [5.0, 5.0], "road_id": ["a", "b"]}
    r = ed.measure_lines(both, z, x0, y0, deck, EMPTY, 0.0, 0.0, 15.0)
    assert r["steps"] > 0 and "bridge:a" in r["parts"] and r["parts"]["bridge:a"]["step_m"] > 1.0
    alone = ml(xy=a, fid="a")
    r = ed.measure_lines(alone, z, x0, y0, deck, EMPTY, 0.0, 0.0, 15.0)
    assert r["score"] == 0.0 and r["parts"] == {}


def test_the_drivability_definitions_are_the_tests_modules():
    dv = ed._dv()
    assert dv.SPEED_MS == {"motorway": 36.0, "trunk": 28.0, "primary": 25.0, "secondary": 22.0}
    assert dv.TRACK_IN_M == 0.8
    assert dv.METRICS["step_m"][:2] == (0.10, 0.02)
    assert dv.METRICS["grade"][:2] == (0.15, 0.005)
    assert dv.METRICS["lift_g"][:2] == (0.20, 0.01)
