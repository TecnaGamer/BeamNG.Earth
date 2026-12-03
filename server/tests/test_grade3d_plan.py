"""grade3d.plan: roads on the ground pushed aside in plan where the wall between two of them, beside a cutting, has no
room (#319: Popoli, the SR17's cutting 6.2-6.4 m beside residential road 0260f768, the cutting's face in the primary's
lanes)."""
import numpy as np
import pytest

import linenet
from gradeshapes import Member
from grade3d import network, outputs, plan, problem, samples, shoulders
from grade3d.solve import NotSolved


def _line(x0, y0, x1, y1, n=301):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, lane, half, cls, kind="ground", kmh=None):
    return Member(key, np.asarray(line, np.float64), kind, cls, kmh, 0.0, half, None, None, lane=lane)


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
    by = {}
    for (i, xy, _z, _p, s), v in zip(pcs, mv):
        by.setdefault(net.members[i].key, []).append((xy, v))
    return {k: (np.concatenate([a for a, _v in x]), np.concatenate([v for _a, v in x])) for k, x in by.items()}


def _popoli(gap=6.3):
    # (the primary's lanes 3.3 m each side of its line, its graded core 7.3; the residential's 1.75, 3.75)
    return [_m("primary", _line(-300, 0, 300, 0), 3.3, 7.3, "primary", kmh=50.0),
            _m("residential", _line(-300, gap, 300, gap), 1.75, 3.75, "residential", kmh=50.0)]


Z = {"primary": lambda xy: 100.0 - _cut(xy[0]), "residential": lambda xy: 100.0}


def _gap(by, a="primary", b="residential", near=30.0):
    (xa, va), (xb, vb) = by[a], by[b]
    pa, pb = xa + va, xb + vb
    keep = np.abs(xa[:, 0]) < near
    return np.array([np.interp(x, pb[:, 0], pb[:, 1]) - y for x, y in pa[keep]])


def test_the_roads_are_pushed_apart_until_the_wall_fits_between_their_lanes():
    by = _moves(_popoli(), Z)
    assert (_gap(by) >= 3.3 + 1.75 + shoulders.wall_band() - 0.02).all(), _gap(by).min()


def test_the_narrower_road_at_the_same_speed_moves_and_the_wider_hardly():
    # (the shortfall, 3.3 + 1.75 + the wall's band less 6.3 m, starts whole where the two are WALL_CUT_M apart: the
    # wider road helps the narrower's taper in there, no more)
    by = _moves(_popoli(), Z)
    xr, vr = by["residential"]
    mid = np.abs(xr[:, 0]) < 20
    assert (vr[mid, 1] > 0.5).all() and np.abs(vr[:, 0]).max() < 1e-9      # (away from it, square to its line)
    assert np.abs(by["primary"][1]).max() < 0.25 * np.abs(vr).max()


def test_the_move_eases_as_a_lane_s_taper_and_the_ends_that_meet_nothing_stay():
    by = _moves(_popoli(), Z)
    slope, bend = plan.taper_limits(50.0)
    for xy, v in by.values():
        assert np.abs(v[[0, -1]]).max() == 0.0
        s = xy[:, 0]
        d1 = np.diff(v[:, 1]) / np.diff(s)
        assert np.abs(d1).max() <= slope + 1e-6
        d2 = np.diff(d1) / ((s[2:] - s[:-2]) / 2)
        assert np.abs(d2).max() <= bend * 1.01 + 1e-9
        assert np.abs(v[np.abs(s) > 250]).max() < 1e-9


def test_roads_with_room_for_the_wall_or_at_one_level_stay_where_the_map_has_them():
    for ms, z in ((_popoli(gap=9.0), Z), (_popoli(), {"primary": lambda xy: 100.0, "residential": lambda xy: 100.0})):
        linenet.reset()
        by = _moves(ms, z)
        assert all(np.abs(v).max() == 0.0 for _xy, v in by.values())


def test_a_road_squeezed_between_two_cuttings_is_given_room_by_both():
    ms = _popoli() + [_m("other", _line(-300, 12.6, 300, 12.6), 3.3, 7.3, "primary", kmh=50.0)]
    by = _moves(ms, dict(Z, other=lambda xy: 100.0 - _cut(xy[0])))
    assert (_gap(by) >= 3.3 + 1.75 + shoulders.wall_band() - 0.02).all()
    assert (_gap(by, "residential", "other") >= 3.3 + 1.75 + shoulders.wall_band() - 0.02).all()


def test_a_road_that_ends_beside_the_cutting_keeps_its_end_and_the_other_gives_way():
    ms = [_m("primary", _line(-300, 0, 300, 0), 3.3, 7.3, "primary", kmh=50.0),
          _m("residential", _line(0, 6.3, 300, 6.3, n=151), 1.75, 3.75, "residential", kmh=50.0)]
    by = _moves(ms, Z)
    assert np.abs(by["residential"][1][0]).max() == 0.0
    xp, vp = by["primary"]
    assert vp[np.argmin(np.abs(xp[:, 0])), 1] < -0.5


def test_no_answer_where_nothing_can_move_far_enough_names_the_two_roads():
    # (two short roads whose ends meet nothing, a deep cutting in their middle: no taper reaches the move)
    ms = [_m("primary", _line(-12, 0, 12, 0, n=13), 3.3, 7.3, "primary", kmh=90.0),
          _m("residential", _line(-12, 5.5, 12, 5.5, n=13), 1.75, 3.75, "residential", kmh=90.0)]
    with pytest.raises(NotSolved, match="primary.*residential|residential.*primary"):
        _moves(ms, {"primary": lambda xy: 100.0 - 5.0, "residential": lambda xy: 100.0})


def test_a_node_moves_with_every_road_joined_there():
    # (the residential goes on past its node as a second street: the node moves, both streets ease out along themselves)
    ms = [_m("primary", _line(-300, 0, 300, 0), 3.3, 7.3, "primary", kmh=50.0),
          _m("residential", _line(-300, 6.3, 0, 6.3, n=151), 1.75, 3.75, "residential", kmh=50.0),
          _m("street", _line(0, 6.3, 0, 300, n=151), 1.75, 3.75, "residential", kmh=50.0),
          _m("lane", _line(0, 6.3, 300, 6.3, n=151), 1.75, 3.75, "residential", kmh=50.0)]
    z = dict(Z, street=lambda xy: 100.0, lane=lambda xy: 100.0)
    by = _moves(ms, z)
    names = ("residential", "street", "lane")
    node = [(by[k][0] + by[k][1])[np.argmin(np.hypot(*(by[k][0] - [0, 6.3]).T))] for k in names]
    assert np.allclose(node[0], node[1]) and np.allclose(node[0], node[2])
    assert node[0][1] > 6.3 + 0.5


def test_the_taper_limits_are_the_build_s_speed_taper_s_terms():
    slope, bend = plan.taper_limits(50.0)
    assert np.isclose(slope, 1.875 / (50.0 * 50.0 / 155.0))
    assert np.isclose(bend, 0.5 / (50.0 / 3.6) ** 2)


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


def _laws(ms):
    linenet.reset()
    net = network.build(ms)
    sm = samples.sample(net)
    pr = problem.Problem([], names=[problem.name(net, p) for p in net.paths])
    plan.laws(net, sm, pr)
    return net, pr


def test_roads_the_moves_can_part_get_no_room_law_but_where_they_are_held():
    # (the two run beside each other 600 m, their ends meeting nothing: held there, one level is the law there; along
    # the rest the moves can part them, so the heights are free where the cutting is)
    net, pr = _laws(_popoli())
    sm = samples.sample(net)
    xs = [sm.xy[sm.of(c[0])][c[1]][0] for c in pr.couplings]
    assert xs and min(np.abs(xs)) > 250.0


def test_roads_no_move_can_part_are_held_at_one_level_where_they_are_short():
    # (the two short roads of the no-answer case: whatever their heights, the height solve holds them within
    # WALL_CUT_M of each other beside each other, so no wall stands in their lanes)
    import grading
    ms = [_m("primary", _line(-12, 0, 12, 0, n=13), 3.3, 7.3, "primary", kmh=90.0),
          _m("residential", _line(-12, 5.5, 12, 5.5, n=13), 1.75, 3.75, "residential", kmh=90.0)]
    net, pr = _laws(ms)
    assert pr.couplings and all(c[4] == "within" and c[5] == grading.WALL_CUT_M for c in pr.couplings)
    assert {w[0] for w in pr.why} == {"room"}
    assert all(c[0] != c[2] for c in pr.couplings)


def test_the_height_solve_keeps_a_room_law():
    from grade3d import solve
    ch = [dict(t=np.array([0.0, 0.0]), w=np.ones(2), R=np.zeros(2), ds=np.array([10.0]), glim=np.array([1.0]),
               xy=np.array([[0.0, 0.0], [10.0, 0.0]]), lo=np.full(2, -np.inf)),
          dict(t=np.array([5.0, 5.0]), w=np.ones(2), R=np.zeros(2), ds=np.array([10.0]), glim=np.array([1.0]),
               xy=np.array([[0.0, 5.0], [10.0, 5.0]]), lo=np.full(2, -np.inf))]
    cp = [(0, 0, 1, 0, "within", 2.0), (0, 1, 1, 1, "within", 2.0)]
    c, A, b, A_eq, b_eq, bounds, _g, n = solve.program(ch, cp, [("room", (0, 1))] * 2)
    res = solve.highs(c, A_ub=A, b_ub=b, A_eq=A_eq, b_eq=b_eq, bounds=bounds)
    z = res.x[:n]
    assert res.status == 0 and np.all(np.abs(z[:2] - z[2:]) <= 2.0 + 1e-6)
