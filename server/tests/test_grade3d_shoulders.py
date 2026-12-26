"""grade3d.shoulders: a road's band outside its travel lanes fits where nothing else holds that place at its height
(#161: "reconstruct where a shoulder is even possible, and skip adding shoulder where it isn't", each side its own)."""
import numpy as np

import gradeshapes as gsh
import linenet
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import network, outputs, samples, shoulders


def _line(x0, y0, x1, y1, n=41):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", lane=4.0, half=6.0, level=0.0, cls="primary", core=None):
    rail = kind.startswith("rail")
    return Member(key, np.asarray(line, np.float64), kind, "rail" if rail else cls, None, level, half, None, None,
                  lane=lane, core=core)


def setup_function(_f):
    linenet.reset()


def _edges(ms, z_of):
    """{member key: (left, right) at its middle point}, every member's samples at z_of[its key]."""
    net = network.build(ms)
    sm = samples.sample(net)
    z = np.array([z_of[net.members[int(i)].key] for i in sm.member], np.float64)
    pcs = outputs.pieces_on_paths(net, sm, z)
    out = {}
    for (i, xy, _z, _p, _s), (left, right) in zip(pcs, shoulders.edges(net, pcs)):
        k = len(xy) // 2
        out.setdefault(net.members[i].key, (float(left[k]), float(right[k])))
    return out


def test_a_deck_shares_the_room_with_a_track_beside_it_and_keeps_its_band_where_there_is_none():
    # (Mount Henry: a motorway's deck, 12 m of lanes and 3 m shoulders, a rail deck beside it 1 m from its lanes' edge)
    y = 6.0 + 1.0 + TRAIN_HALF_M
    ms = [_m("mw", _line(-100, 0, 100, 0), "deck", lane=6.0, half=9.0, level=1.0),
          _m("tr", _line(-100, y, 100, y), "rail_deck", lane=TRAIN_HALF_M, half=2.0, level=1.0)]
    got = _edges(ms, {"mw": 10.0, "tr": 10.0})
    share = 1.0 * 3.0 / (3.0 + (2.0 - TRAIN_HALF_M))
    assert np.isclose(got["mw"][0], 6.0 + share, atol=0.05), got
    assert np.isclose(got["mw"][1], 9.0), got
    assert np.isclose(got["tr"][1], TRAIN_HALF_M + 1.0 - share, atol=0.05), got


def test_a_deck_clear_over_a_road_keeps_its_band_and_the_road_under_it_its_own():
    # (lanes overlapping in plan, the deck 10 m up: each one's band is under or over the other, clear of it)
    ms = [_m("deck", _line(-100, 0, 100, 0), "deck", lane=4.0, half=6.0, level=1.0),
          _m("road", _line(-100, 7, 100, 7), "ground", lane=3.5, half=5.0)]
    got = _edges(ms, {"deck": 20.0, "road": 10.0})
    assert np.allclose(got["deck"], (6.0, 6.0)), got
    assert np.allclose(got["road"], (5.0, 5.0)), got


def test_a_deck_beside_a_road_it_does_not_clear_shares_the_room():
    ms = [_m("deck", _line(-100, 0, 100, 0), "deck", lane=4.0, half=6.0, level=1.0),
          _m("road", _line(-100, 9.5, 100, 9.5), "ground", lane=3.5, half=5.0)]
    got = _edges(ms, {"deck": 12.0, "road": 10.0})
    gap = 9.5 - 4.0 - 3.5
    assert np.isclose(got["deck"][0], 4.0 + gap * 2.0 / 3.5, atol=0.05), got
    assert np.isclose(got["road"][1], 3.5 + gap * 1.5 / 3.5, atol=0.05), got


def test_two_roads_on_the_ground_within_a_walls_height_share_the_room():
    # (a road 1 m under one beside it, less than grading.WALL_CUT_M: no wall, their bands share the room alike; the
    # higher one's ground cannot hang over the lower one's lanes)
    ms = [_m("top", _line(-100, 0, 100, 0)), _m("trench", _line(-100, 10, 100, 10))]
    got = _edges(ms, {"top": 10.0, "trench": 9.0})
    assert np.isclose(got["top"][0], 5.0, atol=0.05) and np.isclose(got["top"][1], 6.0), got
    assert np.isclose(got["trench"][1], 5.0, atol=0.05) and np.isclose(got["trench"][0], 6.0), got


def test_the_lower_roads_wall_keeps_its_band_and_the_two_bands_share_the_rest():
    # (the user's choice on #169, "Wall in lower road's band": 8 m apart in height, a wall between them; 4 m of room
    # between their lanes, 1.8 m of it the wall's band, the rest shared by their 2 m bands alike)
    wall = shoulders.wall_band()
    ms = [_m("top", _line(-100, 0, 100, 0)), _m("trench", _line(-100, 12, 100, 12))]
    got = _edges(ms, {"top": 10.0, "trench": 2.0})
    rest = (12.0 - 8.0 - wall) / 2.0
    assert np.isclose(got["top"][0], 4.0 + rest, atol=0.05) and np.isclose(got["top"][1], 6.0), got
    assert np.isclose(got["trench"][1], 4.0 + rest, atol=0.05) and np.isclose(got["trench"][0], 6.0), got
    # (less room than the wall: no band, their lanes whole here; the wall over them alike, grading.level_boundary)
    ms = [_m("top", _line(-100, 0, 100, 0)), _m("trench", _line(-100, 9, 100, 9))]
    got = _edges(ms, {"top": 10.0, "trench": 2.0})
    assert np.isclose(got["top"][0], 4.0, atol=0.05) and np.isclose(got["trench"][1], 4.0, atol=0.05), got


def test_a_road_on_the_ground_is_fitted_out_to_its_graded_core():
    # (a town's street graded wider than its volume: its carriageway as a town's, grading.plan_halves)
    ms = [_m("a", _line(-100, 0, 100, 0), half=6.0, core=7.5), _m("b", _line(-100, 13, 100, 13), half=6.0, core=7.5)]
    got = _edges(ms, {"a": 10.0, "b": 10.0})
    assert np.isclose(got["a"][1], 7.5) and np.isclose(got["a"][0], 6.5, atol=0.05), got


def test_lanes_overlapping_at_one_level_leave_no_band_between_them():
    ms = [_m("a", _line(-100, 0, 100, 0)), _m("b", _line(-100, 7, 100, 7))]
    got = _edges(ms, {"a": 10.0, "b": 10.0})
    assert np.isclose(got["a"][0], 4.0) and np.isclose(got["b"][1], 4.0), got


def test_a_tunnel_below_the_ground_under_its_roof_leaves_the_road_over_it_its_band():
    ms = [_m("road", _line(-100, 0, 100, 0)), _m("tube", _line(-100, 8, 100, 8), "tunnel", level=-1.0)]
    deep = 10.0 - gsh.HEADROOM_M - gsh.HEADROOM_MARGIN_M - gsh.COVER_M - 1.0
    got = _edges(ms, {"road": 10.0, "tube": deep})
    assert np.allclose(got["road"], (6.0, 6.0)), got
    got = _edges(ms, {"road": 10.0, "tube": 9.0})
    assert got["road"][0] < 6.0 - 0.5, got


def test_a_road_going_on_keeps_its_band_where_it_goes_on():
    # (two ways end to end, one path: the next way's lanes are its own road's, not another's)
    ms = [_m("w", _line(-100, 0, 0, 0)), _m("e", _line(0, 0, 100, 0))]
    net = network.build(ms)
    sm = samples.sample(net)
    pcs = outputs.pieces_on_paths(net, sm, np.full(len(sm), 10.0))
    for (_i, _xy, _z, _p, _s), (left, right) in zip(pcs, shoulders.edges(net, pcs)):
        assert np.allclose(left, 6.0) and np.allclose(right, 6.0)


def test_a_ray_meets_a_capsule_where_it_enters_it():
    p = np.array([[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 5.0]])
    d = np.array([[0.0, 1.0], [0.0, -1.0], [1.0, 0.0], [0.0, 1.0]])
    a = np.array([[-10.0, 5.0], [-10.0, 5.0], [3.0, -1.0], [-10.0, 5.0]])
    b = np.array([[10.0, 5.0], [10.0, 5.0], [3.0, 1.0], [10.0, 5.0]])
    u = shoulders._ray_capsule(p, d, a, b, np.array([2.0, 2.0, 0.5, 2.0]))
    assert np.allclose(u[[0, 2, 3]], [3.0, 2.5, 0.0]) and np.isinf(u[1]), u


def _fit(ms, z_of, lid_keys=()):
    """{member key: (edges (left, right), narrowing (left, right)) at its middle point}; the members of lid_keys a deck
    the build makes of them over a tube, their whole line."""
    net = network.build(ms)
    sm = samples.sample(net)
    z = np.array([z_of[net.members[int(i)].key] for i in sm.member], np.float64)
    pcs = outputs.pieces_on_paths(net, sm, z)
    lids = [np.full(len(xy), net.members[i].key in lid_keys) for i, xy, _z, _p, _s in pcs]
    out = {}
    for (i, xy, _z, _p, _s), e, n in zip(pcs, shoulders.edges(net, pcs, lids), shoulders.narrowing(net, pcs, lids)):
        k = len(xy) // 2
        out.setdefault(net.members[i].key, ((float(e[0][k]), float(e[1][k])), (float(n[0][k]), float(n[1][k]))))
    return out


def test_a_road_the_build_makes_a_deck_of_keeps_its_slab_beside_the_open_road_it_clears():
    # (Popoli, #193: the SR17, lanes 3.1 m, 4.3 m to its slab's edge and a 7.3 m graded core, 5.8 m over Via Aldo Moro
    # in the open beside it, a wall's band from its lanes. As a road on the ground it holds the earth under it: a wall,
    # no room for its band, and the 4.2 m its core lost taken off the deck's 4.3 m slab, its travel lanes too. As the
    # deck the build makes of it there it holds its roof alone and clears the street: its slab whole (its core less
    # the 3 m its slab is narrower, which the deck's builder takes back: roads.cut_fn), and the street's band whole
    # under it)
    y = 3.1 + 3.0 + shoulders.wall_band()
    ms = [_m("sr17", _line(-100, 0, 100, 0), lane=3.1, half=4.3, core=7.3),
          _m("street", _line(-100, y, 100, y), lane=3.0, half=4.0, core=6.3)]
    z = {"sr17": 267.8, "street": 262.0}
    ground = _fit(ms, z)
    assert np.isclose(ground["sr17"][0][0], 3.1, atol=0.05), ground        # (no band on the street's side)
    assert np.isclose(ground["sr17"][1][0], 4.2, atol=0.05), ground        # (4.2 m off its core)
    lid = _fit(ms, z, ("sr17",))
    assert np.allclose(lid["sr17"][0], (4.3, 4.3)), lid
    assert np.allclose(lid["sr17"][1], (3.0, 3.0)), lid
    assert np.allclose(lid["street"][0], (6.3, 6.3)), lid


def test_a_lid_shares_the_room_with_a_deck_at_its_height_by_its_slab():
    # (a deck beside it at its own height: the two hold the same place, the room between their lanes shared by the
    # slab's 1.2 m band, not the core's 4.2 m)
    ms = [_m("lid", _line(-100, 0, 100, 0), lane=3.1, half=4.3, core=7.3),
          _m("deck", _line(-100, 8.1, 100, 8.1), "deck", lane=4.0, half=6.0, level=1.0)]
    got = _fit(ms, {"lid": 20.0, "deck": 20.0}, ("lid",))
    share = 1.0 * 1.2 / (1.2 + 2.0)
    assert np.isclose(got["lid"][0][0], 3.1 + share, atol=0.05), got
    assert np.isclose(got["lid"][1][0], 7.3 - 3.1 - share, atol=0.05), got
    assert np.isclose(got["lid"][0][1], 4.3) and np.isclose(got["lid"][1][1], 3.0), got


def test_a_lid_over_its_tube_keeps_its_band():
    # (the tube it is the roof of, under it along its line: the lid stands on that roof, as the road on the ground did)
    ms = [_m("lid", _line(-100, 0, 100, 0), lane=3.1, half=4.3, core=7.3),
          _m("tube", _line(-100, 5, 100, 5), "tunnel", lane=3.0, half=4.0, level=-1.0)]
    got = _fit(ms, {"lid": 15.2, "tube": 10.0}, ("lid",))
    assert np.allclose(got["lid"][0], (4.3, 4.3)), got
