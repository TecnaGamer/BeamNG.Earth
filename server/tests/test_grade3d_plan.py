"""grade3d.plan: a road on the ground pushed aside in plan where the wall between it and another road in a cutting
beside it has no room (#319: Popoli, the SR17's cutting 6.2-6.4 m beside residential road 0260f768, the cutting's face
in the primary's lanes)."""
import numpy as np
import pytest

import gradeshapes as gsh
import linenet
from gradeshapes import Member
from grade3d import network, outputs, plan, problem, samples, shoulders
from grade3d.solve import NotSolved


def _line(x0, y0, x1, y1, n=301):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, lane, half, cls, kind="ground"):
    return Member(key, np.asarray(line, np.float64), kind, cls, None, 0.0, half, None, None, lane=lane)


def setup_function(_f):
    linenet.reset()


def _cut(x, depth=5.6, flat=35.0, ramp=60.0):
    """The cutting's floor under the ground (m) at x: depth over |x| < flat, rising back over ramp."""
    return depth * np.clip((flat + ramp - np.abs(x)) / ramp, 0.0, 1.0)


def _moves(ms, z_of):
    net = network.build(ms)
    sm = samples.sample(net)
    z = np.array([z_of[net.members[int(i)].key](sm.xy[n]) for n, i in enumerate(sm.member)], np.float64)
    pcs = outputs.pieces_on_paths(net, sm, z)
    pr = problem.Problem([], names=[problem.name(net, p) for p in net.paths])
    mv = plan.moves(net, sm, pr, pcs, None, "test")
    return net, pcs, mv


def _popoli(gap=6.3, lane_p=3.5, lane_r=2.75):
    return [_m("primary", _line(-300, 0, 300, 0), lane_p, 4.3, "primary"),
            _m("residential", _line(-300, gap, 300, gap), lane_r, 3.5, "residential")]


Z = {"primary": lambda xy: 100.0 - _cut(xy[0]), "residential": lambda xy: 100.0}


def test_the_two_roads_are_pushed_apart_until_the_wall_fits_between_their_lanes():
    net, pcs, mv = _moves(_popoli(), Z)
    by = {net.members[i].key: (xy, v) for (i, xy, _z, _p, _s), v in zip(pcs, mv)}
    (xp, vp), (xr, vr) = by["primary"], by["residential"]
    wall = shoulders.wall_band()
    mid = np.abs(xp[:, 0]) < 30
    gap = (xr[mid, 1] + vr[np.abs(xr[:, 0]) < 30, 1]) - (xp[mid, 1] + vp[mid, 1])
    assert (gap >= 3.5 + 2.75 + wall - 0.05).all(), gap.min()
    # (away from each other: the primary to the right, the residential to the left; nobody along its line)
    assert (vp[mid, 1] < 0).all() and (vr[np.abs(xr[:, 0]) < 30, 1] > 0).all()
    assert np.abs(vp[:, 0]).max() < 1e-9 and np.abs(vr[:, 0]).max() < 1e-9


def test_the_faster_road_moves_least_in_proportion_to_the_other_s_speed_squared():
    net, pcs, mv = _moves(_popoli(), Z)
    by = {net.members[i].key: (xy, v) for (i, xy, _z, _p, _s), v in zip(pcs, mv)}
    vp = by["primary"][1][np.abs(by["primary"][0][:, 0]) < 10, 1]
    vr = by["residential"][1][np.abs(by["residential"][0][:, 0]) < 10, 1]
    wp = gsh.speed(net.members[0]) ** 2
    wr = gsh.speed(net.members[1]) ** 2
    assert np.isclose(np.abs(vr).mean() / np.abs(vp).mean(), wp / wr, rtol=0.05)


def test_the_move_eases_out_along_the_road_and_the_road_s_ends_stay():
    net, pcs, mv = _moves(_popoli(), Z)
    for (i, xy, _z, _p, s), v in zip(pcs, mv):
        assert np.abs(v[[0, -1]]).max() == 0.0               # (its ends: the map's nodes)
        d = np.abs(np.diff(v[:, 1])) / np.maximum(np.abs(np.diff(xy[:, 0])), 1e-9)
        assert d.max() < 0.2, d.max()                         # (no step: eased over a lane's taper)
        far = np.abs(xy[:, 0]) > 250
        assert np.abs(v[far]).max() < 1e-9


def test_roads_with_room_for_the_wall_or_at_one_level_stay_where_the_map_has_them():
    for ms, z in ((_popoli(gap=10.0), Z),
                  (_popoli(), {"primary": lambda xy: 100.0, "residential": lambda xy: 100.0})):
        linenet.reset()
        _net, _pcs, mv = _moves(ms, z)
        assert all(np.abs(v).max() == 0.0 for v in mv)


def test_a_road_pushed_both_ways_has_no_answer():
    # (a street between two cuttings, too close to each for its wall)
    ms = _popoli() + [_m("other", _line(-300, 12.6, 300, 12.6), 3.5, 4.3, "primary")]
    with pytest.raises(NotSolved, match="both ways|leave|short"):
        _moves(ms, dict(Z, other=lambda xy: 100.0 - _cut(xy[0])))


def test_a_road_held_where_it_is_to_move_has_no_answer():
    # (the residential street ends in the cutting's deepest stretch: its end is the map's node)
    ms = [_m("primary", _line(-300, 0, 300, 0), 3.5, 4.3, "primary"),
          _m("residential", _line(0, 6.3, 300, 6.3, n=151), 2.75, 3.5, "residential")]
    with pytest.raises(NotSolved, match="held"):
        _moves(ms, Z)


def test_taper_is_the_build_s_lane_taper():
    # (earthfast tapers::speed_taper_m: MUTCD's W V min(V / 155, 0.62), at least the quintic's 0.5 m/s^2, 20-400 m)
    assert np.isclose(plan.taper(3.6, 30.0), 54.0, atol=1.0)
    assert np.isclose(plan.taper(3.6, 120.0), 268.0, atol=1.0)
    assert plan.taper(0.1, 30.0) == 20.0


def test_the_build_reads_the_roads_where_the_solve_put_them_and_the_solve_the_map_s_own(monkeypatch):
    from types import SimpleNamespace
    import grading
    import mapdata
    import roads
    monkeypatch.setattr(grading, "planned_roads", lambda store, md, key, f: ("planned", store, key, f))
    md = SimpleNamespace(plan_store_fn=lambda: "store")
    layer = [object()]
    assert mapdata.MapData._planned(md, "16/1/2", "roads", layer) == ("planned", "store", "16/1/2", layer)
    with roads.map_only():
        assert mapdata.MapData._planned(md, "16/1/2", "roads", layer) is layer
    assert mapdata.MapData._planned(md, "16/1/2", "buildings", layer) is layer
    assert mapdata.MapData._planned(SimpleNamespace(plan_store_fn=None), "16/1/2", "roads", layer) is layer


def test_a_moved_road_s_line_is_read_every_two_metres_its_vertices_kept():
    import grading
    pts = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 3.0]])
    dense, keep = grading._dense_line(pts, 2.0)
    assert np.allclose(dense[keep], pts)
    assert np.hypot(*np.diff(dense, axis=0).T).max() <= 2.0 + 1e-9
    assert len(dense) == 5 + 2 + 1
