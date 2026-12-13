"""grade3d.problem and grade3d.solve: the network's chains and couplings, the least earthwork that holds every join,
clearance and law, the answer measured from the heights alone; with no answer, the contradiction named."""
import numpy as np
import pytest

import gradeshapes as gsh
import linenet
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import ground, laws, layers, network, problem, region, samples, solve


def _line(x0, y0, x1, y1, n=11):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", cls="secondary", level=0.0, kmh=None, nodes=None, node_xy=None):
    return Member(key, np.asarray(line, np.float64), kind, "rail" if kind.startswith("rail") else cls, kmh, level,
                  4.0, None, nodes, node_xy=node_xy, lane=TRAIN_HALF_M if kind.startswith("rail") else 4.0)


def setup_function(_f):
    linenet.reset()


def _pose(ms, elev=lambda xy: np.full(len(xy), 10.0), planner=None):
    net = network.build(ms)
    lay = layers.order(net)
    sm = samples.sample(net, lay)
    g = ground.smooth(sm, ground.read(elev, sm))
    lw = laws.lay(net, sm, g, None if planner is None else region.shore(planner, net, sm, g))
    return net, sm, lw, problem.pose(net, sm, lw)


def _run(ms, elev=lambda xy: np.full(len(xy), 10.0), planner=None):
    net, sm, lw, pr = _pose(ms, elev, planner)
    sol = solve.solve(pr)
    return net, sm, lw, pr, sol, solve.measure(pr, sol.z)


def _z(net, sm, sol, key, x=None, y=None):
    i = [str(m.key) for m in net.members].index(key)
    p = net.at[i][0]
    xy, z = sm.xy[sm.of(p)], sol.z[sm.of(p)]
    k = np.argmin(np.abs(xy[:, 0] - x)) if x is not None else np.argmin(np.abs(xy[:, 1] - y))
    return float(z[k])


def _held(got):
    assert got["clear_short_max"] < 1e-5 and got["join_gap_max"] < 1e-6, got
    assert got["grade_excess_max"] < 1e-6 and got["curve_excess_max"] < 1e-6, got
    assert got["drive_excess_max"] < 1e-6 and got["lean_excess_max"] < 1e-6, got


def _measured_lift(net, sm, sol, key, cls):
    """The drivability measure's lift_g along a road's solved line (straight between its samples, read every metre)."""
    import drivability as dv
    i = [str(m.key) for m in net.members].index(key)
    p = net.at[i][0]
    s, z = sm.s[sm.of(p)], sol.z[sm.of(p)]
    return dv._lift(np.interp(np.arange(0.0, s[-1], 1.0), s, z), cls)[0]


def test_a_major_road_over_a_crest_holds_the_drive_law_as_the_measure_reads_it():
    # (#321: Vienna's Suedtiroler Platz primary, a city's 50 km/h street whose own curve is gentler than its drive
    # radius: its change of grade at each 4 m sample held to the step over the drive radius, measured 0.216 g on the
    # line between them; over the measure's 5 m chord a curve read at its samples is up to 7 x 4 / 25 = 1.12 times it)
    ms = [_m("road", _line(-200, 0, 200, 0, 101), cls="primary", kmh=50)]
    crest = lambda xy: 10.0 + 0.06 * np.maximum(0.0, 60.0 - np.abs(xy[:, 0]))      # (a 6 % crest, 3.6 m high)
    net, sm, lw, pr, sol, got = _run(ms, crest)
    _held(got)
    lift = _measured_lift(net, sm, sol, "road", "primary")
    assert lift.max() <= laws.DRIVE_LIFT_G + 1e-6, lift.max()
    # (the crest cut as tight as the law lets it: its chords at their bound)
    cols, coef, bound = solve.chords(pr.chains[0])
    assert np.max(np.abs((coef * sol.z[cols]).sum(1)) / bound) > 1.0 - 1e-6
    # (the law read at the samples alone, a curve of the drive radius: the measure reads it past the limit)
    for c in pr.chains:
        c["R"] = np.maximum(c["R"], c["drive"])
        c["drive"] = np.zeros(len(c["t"]))
    old = solve.solve(pr)
    assert _measured_lift(net, sm, old, "road", "primary").max() > laws.DRIVE_LIFT_G * 1.1


def test_every_line_holds_the_step_law_as_the_measure_reads_it():
    # (#500: Riva del Garda, Pontera: a service road turned from -4 % to its class's -17 % at one sample, a 0.13 m step
    # over a smooth hillside; a road on the ground may follow its terrain's own curve (AGENTS.md 3), here a crest of
    # radius 20 m, 0.2 at a 4 m sample. The measure's step_m reads the line straight between the samples every metre:
    # its change of grade at a sample)
    import drivability as dv
    hump = lambda xy: 10.0 - xy[:, 0] ** 2 / (2.0 * 20.0)
    for cls in ("residential", "service"):
        linenet.reset()
        ms = [_m("road", _line(-30, 0, 30, 0, 31), cls=cls)]
        net, sm, lw, pr, sol, got = _run(ms, hump)
        _held(got)
        s, z = sm.s[sm.of(0)], sol.z[sm.of(0)]
        step = dv._step(np.interp(np.arange(0.0, s[-1], 1.0), s, z), cls)[0]
        assert step.max() <= laws.STEP_LAW + 1e-6, (cls, step.max())
        # (the curve of the lay alone: the line turns as its terrain does, past the measure's limit)
        for p, c in enumerate(pr.chains):
            c["R"] = lw.R[sm.of(p)].copy()
        old = solve.solve(pr).z[sm.of(0)]
        assert dv._step(np.interp(np.arange(0.0, s[-1], 1.0), s, old), cls)[0].max() > laws.STEP_LAW * 1.2, cls


def test_the_drive_law_runs_on_through_a_junction_where_the_road_goes_on():
    # (#379: Vienna's Suedtiroler Platz, four decks meeting at one node. The network chains one road going straight on
    # through a node into one path (network.chain); the other, crossing it there, is two paths, each held to the law
    # along itself alone: the bend left to the node, 0.84 g there. It is read on through the node, as a car drives it)
    ms = [_m("a", _line(-200, 0, 0, 0, 51), cls="primary", kmh=50), _m("b", _line(0, 0, 200, 0, 51), cls="primary",
                                                                         kmh=50),
          _m("c", _line(0, 0, 0, 200, 51), cls="secondary", kmh=50), _m("d", _line(0, 0, 0, -200, 51),
                                                                         cls="secondary", kmh=50)]
    sag = lambda xy: 10.0 + 0.08 * np.abs(xy[:, 1])                 # (a sharp sag across the node, along c and d)
    net, sm, lw, pr, sol, got = _run(ms, sag)
    _held(got)
    path = lambda key: net.at[[str(m.key) for m in net.members].index(key)][0]
    assert path("c") != path("d")
    y = np.arange(-60.0, 60.0, 1.0)
    z = np.empty_like(y)
    for key, on in (("d", y <= 0.0), ("c", y > 0.0)):
        ys, zs = sm.xy[sm.of(path(key))][:, 1], sol.z[sm.of(path(key))]
        o = np.argsort(ys)
        z[on] = np.interp(y[on], ys[o], zs[o])
    import drivability as dv
    assert dv._lift(z, "secondary")[0].max() <= laws.DRIVE_LIFT_G + 1e-6
    # (across that joint only: the turns from it into the other road are no road going on)
    off = solve._flat(pr.chains, pr.couplings)[0]
    across = [{int(np.searchsorted(off, f, "right") - 1) for f in cols.ravel()}
              for _p, cols, _c, _b in solve.through(pr.chains, pr.couplings, off)]
    assert across and all(a == {path("c"), path("d")} for a in across)


def test_a_street_into_an_underpass_under_the_trunk_it_leaves_is_no_one_pavement_with_that_trunk():
    # (#527, Fujiyoshida's Route 139: a street leaves the trunk's node and falls into the cut of an underpass's portal
    # 14 m from the trunk. Held to one surface with the trunk at its mouth, the underpass had no room to pass 5.15 m
    # under it: no answer. A road leading into a structure within the reach of its clearance under or over another road
    # is not one pavement with that road)
    ms = [_m("w", _line(-300, 0, 0, 0, 76), cls="trunk"), _m("e", _line(0, 0, 300, 0, 76), cls="trunk"),
          _m("street", _line(0, 0, 40, -14, 12), cls="residential"),
          _m("tube", _line(40, -14, 52, 20, 10), "tunnel", cls="unclassified", level=-1.0),
          _m("up", _line(52, 20, 70, 120, 26), cls="unclassified")]
    bank = lambda xy: 10.0 - 4.0 * np.clip((np.abs(xy[:, 1]) - 4.0) / 8.0, 0.0, 1.0)   # (the trunk on its bank)
    net, sm, _lw, pr, sol, got = _run(ms, bank)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    assert not any(c[4] == "lean" for c in pr.couplings)


def test_a_bridge_over_a_road_clears_it_and_its_approaches_meet_the_ground():
    ms = [_m("w", _line(-400, 0, -100, 0)), _m("deck", _line(-100, 0, 100, 0), "deck", level=1.0),
          _m("e", _line(100, 0, 400, 0)), _m("under", _line(0, -300, 0, 300))]
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    need = gsh.headroom(ms[3]) + gsh.deck_depth(200.0)
    assert _z(net, sm, sol, "deck", x=0.0) - _z(net, sm, sol, "under", y=0.0) >= need - 1e-5
    _held(got)
    assert abs(_z(net, sm, sol, "w", x=-400.0) - 10.0) < 1e-5      # (far off, the road on its terrain)
    assert abs(_z(net, sm, sol, "under", y=-300.0) - 10.0) < 1e-5


def test_the_faster_line_moves_least():
    # (a road deck over a track: the clearance is made by the road. Under the deck the terrain is neither's, so the
    # track may dip a little there where that saves the road's ramps; off it, it stays on its terrain)
    ms = [_m("deck", _line(-60, 0, 60, 0), "deck", level=1.0),
          _m("a", _line(-500, 0, -60, 0)), _m("b", _line(60, 0, 500, 0)),
          _m("rail", _line(0, -800, 0, 800), "rail")]
    net, sm, _lw, _pr, sol, got = _run(ms)
    _held(got)
    rail_move = abs(_z(net, sm, sol, "rail", y=0.0) - 10.0)
    deck_rise = _z(net, sm, sol, "deck", x=0.0) - 10.0
    assert deck_rise >= 5.0 and rail_move < 0.02 * deck_rise, (rail_move, deck_rise)
    assert abs(_z(net, sm, sol, "rail", y=-400.0) - 10.0) < 1e-5


def test_a_street_over_a_tunnel_stays_on_its_terrain_and_the_tunnel_goes_under():
    # (a street on the ground over a tunnel, its portals' approaches on either side: the slower street does not move)
    ms = [_m("w", _line(-600, 0, -150, 0, 46), cls="primary"), _m("tube", _line(-150, 0, 150, 0, 31), "tunnel",
                                                                    cls="primary", level=-1.0),
          _m("e", _line(150, 0, 600, 0, 46), cls="primary"), _m("street", _line(0, -300, 0, 300, 61), cls="residential")]
    net, sm, _lw, _pr, sol, got = _run(ms)
    _held(got)
    assert abs(_z(net, sm, sol, "street", y=0.0) - 10.0) < 1e-5
    assert _z(net, sm, sol, "tube", x=0.0) <= 10.0 - gsh.headroom(ms[1]) - gsh.COVER_M + 1e-5


def test_a_road_ending_near_a_tunnels_middle_is_not_joined_to_it():
    # (Suedtiroler Platz: a street ends 1.8 m off the line of the tunnel under it; the two share a map node, but at the
    # tunnel's portal, not there: no join, the street over the tunnel by its clearance. Its end meets a lane there: an
    # end the map joins to nothing driven would be open, layers' "open")
    portal = ("b", 150.0, 0.0)
    ms = [_m("w", _line(-600, 0, -150, 0, 46), cls="primary", nodes=frozenset({"a"}), node_xy=(("a", -150.0, 0.0),)),
          _m("tube", _line(-150, 0, 150, 0, 31), "tunnel", cls="primary", level=-1.0, nodes=frozenset({"a", "b"}),
             node_xy=(("a", -150.0, 0.0), portal)),
          _m("e", _line(150, 0, 600, 0, 46), cls="primary", nodes=frozenset({"b"}), node_xy=(portal,)),
          _m("street", _line(0, 1.8, 0, 300, 31), cls="residential", nodes=frozenset({"b", "s", "x"}),
             node_xy=(portal, ("s", 0.0, 300.0), ("x", 0.0, 1.8))),
          _m("lane", _line(0, 1.8, -200, 300, 31), cls="residential", nodes=frozenset({"x"}),
             node_xy=(("x", 0.0, 1.8),))]
    net = network.build(ms)
    keys = [str(m.key) for m in net.members]
    st, tu = keys.index("street"), keys.index("tube")
    assert not any({i, j} == {st, tu} for i, _si, j, _sj in net.joins)
    _net, sm, _lw, pr, sol, got = _run(ms)
    _held(got)
    assert any(w == "clear" for w, _k in pr.why)


def _under_then_over():
    # (a level-2 deck, and a road mapped under it at level 1 that turns and comes back over it at level 3 20 m on: the
    # two never joined, the road would climb 12.7 m in 40 m. Two decks joined to each other too near their one crossing
    # are a joint, layers' "joined"; this is no single crossing's joint: two clearances that cannot both hold)
    return [_m("mid", _line(-300, 0, 300, 0, 61), "deck", level=2.0),
            _m("lo", np.array([[-10.0, -300.0], [-10.0, 10.0], [10.0, 10.0]]), "deck", level=1.0),
            _m("hi", _line(10, 10, 10, -300, 63), "deck", level=3.0)]


def test_a_contradiction_is_named_not_eased():
    # (the solve names where, the test side's search what contradicts: no player waits for the search, #210)
    _net, _sm, _lw, pr = _pose(_under_then_over())
    with pytest.raises(solve.NotSolved) as e:
        solve.solve(pr)
    assert "the area has no answer" in str(e.value) and "\n" not in str(e.value), str(e.value)
    named = solve.conflict(pr)
    msg = "\n".join(named)
    assert "clearance" in msg and "mid deck" in msg and ("lo deck" in msg or "hi deck" in msg), msg


def test_a_contradiction_is_named_by_what_lies_round_it():
    # (the same contradiction with a city's streets and bridges 5 km off, which hold: the search reads round the
    # conflict first, and names only what contradicts)
    far = [m._replace(line=m.line + np.array([5000.0, 5000.0])) for m in _grid_with_bridges()]
    _net, _sm, _lw, pr = _pose(_under_then_over() + far)
    with pytest.raises(solve.NotSolved):
        solve.solve(pr)
    named = solve.conflict(pr)
    assert named and all("mid deck" in ln or "lo deck" in ln or "hi deck" in ln for ln in named), named


def test_a_curve_law_in_a_contradiction_is_named():
    # (a deck of three samples 10 m apart, a vertical curve of 100 m: its grade changes 0.1 at most at the middle one;
    # both ends joined to a street's one sample, the middle 5 m over it: a change of 1.0. The curve's law is a row of
    # the grade change's two parts, whose heights the search reads through the equality row that defines them, #216)
    deck = dict(t=np.full(3, 10.0), w=np.zeros(3), xy=np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0]]),
                R=np.full(3, 100.0), ds=np.full(2, 10.0), glim=np.full(2, 0.5), lo=np.full(3, -np.inf))
    street = dict(t=np.full(1, 10.0), w=np.ones(1), xy=np.array([[10.0, 5.0]]), R=np.zeros(1), ds=np.zeros(0),
                  glim=np.zeros(0), lo=np.full(1, -np.inf))
    pr = problem.Problem([deck, street], [(0, 0, 1, 0, "eq", 0.0), (0, 2, 1, 0, "eq", 0.0), (0, 1, 1, 0, "ge", 5.0)],
                         [("join", 0), ("join", 1), ("clear", 0)], ["the deck", "the street"])
    with pytest.raises(solve.NotSolved):
        solve.solve(pr)
    named = solve.conflict(pr)
    assert len(named) == 2 and any("vertical curve 100 m of [the deck]" in ln for ln in named) and \
        any(ln.startswith("clearance 5.00 m") for ln in named), named


def test_a_problem_with_an_answer_has_no_conflict():
    _net, _sm, _lw, pr = _pose(_grid_with_bridges())
    assert solve.conflict(pr) == []


def _hilly(xy):
    return 10.0 + 6.0 * np.sin(xy[:, 0] / 90.0) + 4.0 * np.cos(xy[:, 1] / 70.0)


def _grid_with_bridges():
    ms = []
    for k, y in enumerate(range(0, 1201, 200)):          # (east-west streets, each with a bridge over x = 600)
        ms += [_m("w%d" % k, _line(0, y, 520, y, 27)), _m("d%d" % k, _line(520, y, 680, y, 9), "deck", level=1.0),
               _m("e%d" % k, _line(680, y, 1200, y, 27))]
    ms.append(_m("mw", _line(600, -100, 600, 1300, 71), cls="motorway", kmh=100))
    return ms


def test_blocks_blend_to_what_one_solve_gives_and_hold_its_clearances_across_a_seam():
    ms = _grid_with_bridges()
    net, sm, _lw, pr, whole, got = _run(ms, _hilly)
    for block_m in (400.0, 650.0):                      # (a seam beside the motorway, and one along it)
        sol = solve.solve_blocks(pr, sm, block_m=block_m, ramp_m=60.0, margin_m=250.0, workers=2)
        assert sol.diagnostics["blocks"] >= 4 and sol.diagnostics["status"] == "Solved", sol.diagnostics
        m = solve.measure(pr, sol.z)
        assert m["clear_short_max"] < 0.1 and m["join_gap_max"] < 1e-3, m
        assert np.abs(sol.z - whole.z).max() < 0.5, np.abs(sol.z - whole.z).max()


def test_a_block_takes_a_paths_runs_inside_it_and_the_couplings_of_two_samples_there():
    ms = _grid_with_bridges()
    _net, sm, _lw, pr = _pose(ms)
    bl = solve.blocks(pr, sm, block_m=400.0, ramp_m=50.0, margin_m=50.0)
    seen = np.zeros(len(sm), int)
    for b in bl:
        seen[b.idx] += 1
        assert len(b.idx) == sum(e - a + 1 for _p, a, e in b.runs) and len(b.couplings) == len(b.why)
        for c in b.couplings:
            pa, ia, pb, ib = c[:4]
            assert 0 <= ia <= b.runs[pa][2] - b.runs[pa][1] and 0 <= ib <= b.runs[pb][2] - b.runs[pb][1]
    assert seen.min() >= 1                              # (every sample in a block, those near a seam in two or four)
    w = sum(solve.blend_weight(sm.xy, b.core, 50.0) * np.isin(np.arange(len(sm)), b.idx) for b in bl)
    assert np.allclose(w, 1.0)


def test_problem_holds_joins_equal_and_clearances_over():
    ms = [_m("a", _line(0, 0, 200, 0)), _m("x", _line(100, -100, 100, 100), "deck", level=1.0),
          _m("t", _line(200, 0, 200, 80)), _m("u", _line(200, 0, 300, -50))]
    _net, _sm, _lw, pr = _pose(ms)
    # ("ground": t and u leave a's end side by side, one ground with each other while their lines overlap, #230)
    assert {w for w, _k in pr.why} == {"join", "clear", "ground"}
    for c, (what, _k) in zip(pr.couplings, pr.why):
        assert c[4] == {"join": "eq", "clear": "ge", "ground": "lean"}[what]
    clear = [c for c, (what, _k) in zip(pr.couplings, pr.why) if what == "clear"]
    assert len(clear) >= 3 and len({c[3] for c in clear}) >= 3     # (the lower held along the deck's width)


_THREADS_SCRIPT = r"""
import os, sys, threading
sys.path.insert(0, sys.argv[1])
import numpy as np
from grade3d import solve
def work():
    n = 20
    A = np.random.rand(30, n); b = np.random.rand(30)
    assert solve.highs(np.ones(n), A_ub=-A, b_ub=-b, bounds=[(0, 10)] * n).status == 0
for k in range(100):
    ts = [threading.Thread(target=work) for _ in range(4)]
    for t in ts: t.start()
    for t in ts:
        t.join(20)
        if t.is_alive():
            os._exit(2)
print("ok")
"""


def test_threads_that_solve_end_and_the_process_exits():
    # (a thread that ran HiGHS itself never ended on Windows, its join waiting for ever: every solve runs on the
    # process's own HiGHS threads, solve.highs. Run apart, under a limit: a hang is a failure, not a stuck suite)
    import os
    import subprocess
    import sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    got = subprocess.run([sys.executable, "-c", _THREADS_SCRIPT, here], capture_output=True, text=True, timeout=120)
    assert got.returncode == 0 and got.stdout.strip() == "ok", (got.returncode, got.stdout, got.stderr[-2000:])


def test_a_road_lying_along_under_a_deck_is_held_under_it_across_the_whole_intersection():
    # (#155, the user: a road is a volume as wide as its carriageway and as tall as its headroom; where two at two
    # levels intersect, the upper clears the lower. A busway along under the motorway's deck, as the A23's: their
    # centre lines never cross. Its ends join nothing driven, so within 20 m of them its height is unknown: "open")
    ms = [_m("w", _line(-700, 0, -300, 0, 41)), _m("deck", _line(-300, 0, 300, 0, 61), "deck", level=1.0),
          _m("e", _line(300, 0, 700, 0, 41)), _m("bus", _line(-100, 3, 100, 3, 21))]
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    assert not any(lay.upper for *_x, lay in sm.crossings)              # (no line crosses another)
    need = max(lay.need for *_x, lay in sm.volumes if lay.upper is not None)
    for x in np.linspace(-75.0, 75.0, 7):
        assert _z(net, sm, sol, "deck", x=x) - _z(net, sm, sol, "bus", x=x) >= need - 1e-5
    _held(got)


def test_a_deck_crossing_a_road_at_a_shallow_angle_clears_it_along_their_overlap():
    # (#151, found at Kawazu's Nanadaru loop, #148: two roads crossing at about 3.4 deg and lying over each other for
    # 100 m and more were held apart only within the crossing's stencil, about 22 m round where their lines cross (four
    # half widths across MIN_SIN). The volumes (#155) hold the deck over the street all along where the deck's line
    # lies within the street's lanes: here 266 m, to x = +-133 m. x = +-150 m: the deck's line 4.5 m off the street's,
    # their lanes overlapping by 3.5 m, is the open question on #151, not asserted here)
    deck = np.concatenate([_line(-400, 100, -200, 6, 31), _line(-200, 6, 200, -6, 81)[1:],
                           _line(200, -6, 400, -100, 31)[1:]])
    ms = [_m("w", _line(-600, 100, -400, 100)), _m("deck", deck, "deck", level=1.0),
          _m("e", _line(400, -100, 600, -100)), _m("street", _line(-600, 0, 600, 0, 61))]
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    need = gsh.headroom(ms[3]) + gsh.deck_depth(float(np.hypot(*np.diff(deck, axis=0).T).sum()))
    for x in (-130.0, -100.0, -60.0, 0.0, 60.0, 100.0, 130.0):
        assert _z(net, sm, sol, "deck", x=x) - _z(net, sm, sol, "street", x=x) >= need - 1e-3, x


def test_twin_tracks_beside_each_other_s_short_bridges_are_no_volumes_over_each_other():
    # (Compiegne: two tracks 3.4 m apart, each over a stream on a 5 m bridge of its own, the two bridges 5 m apart: a
    # train is 3.15 m wide, so the one on its bridge is beside the other, not over it)
    def track(way, y, x0, x1):
        return [_m(way + "w", _line(-800, y, x0, y, 41), "rail"), _m(way + "b", _line(x0, y, x1, y, 3), "rail_deck",
                                                                   level=1.0),
                _m(way + "e", _line(x1, y, 800, y, 41), "rail")]
    ms = track("a", 0.0, -5.0, 0.0) + track("b", 3.4, 0.0, 5.0)
    _net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    # (each track's bridge meets its own approach at its abutment: "joined", no clearance; none between the two)
    assert all(pa == pb and lay.why == "joined" for pa, _i, pb, _j, lay in sm.volumes)


def test_two_roads_side_by_side_whose_bridges_ends_are_offset_are_beside_each_other():
    # (#155, Porte Maillot: two tubes side by side, their portals 1 m apart along the road, each was asked 5.15 m over
    # the other a few metres apart and its block had no answer. One stretch of two roads overlapping holds one order;
    # asked both, the two are side by side ("beside"). Here two roads 3 m apart, each on a bridge of its own, the
    # bridges' ends 2 m apart along them: each comes off its structure onto the other's level within
    # layers.NEAR_END_M of where they overlap, so the near-end merge by the kinds decides it before beside does
    # ("merge", #318). Either way no order between them: no clearance)
    def road(way, y, x0, x1):
        return [_m(way + "w", _line(-800, y, x0, y, 41)), _m(way + "b", _line(x0, y, x1, y, 5), "deck", level=1.0),
                _m(way + "e", _line(x1, y, 800, y, 41))]
    ms = road("a", 0.0, -10.0, 10.0) + road("b", 3.0, -8.0, 12.0)
    _net, sm, _lw, pr, sol, _got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    between = [lay for pa, _i, pb, _j, lay in sm.volumes if pa != pb]
    assert between and all(lay.upper is None and lay.need == 0.0 and lay.why == "merge" for lay in between)


def test_a_tunnel_joined_to_nothing_sits_at_its_ground_where_its_clearance_lets_it():
    # (#155: a street mapped as a tunnel under a deck, joined to nothing, costs no earthwork and has no join: its height
    # was whatever vertex the LP reached, an open trench at 5.2 m under the 8 m marsh, then 0.0 m with four more rows
    # elsewhere. Among answers of one earthwork and grade change, a free piece's mean height is nearest its ground's:
    # under a deck the ground holds flat, as high as the deck's clearance lets it)
    ms = [_m("w", _line(-700, 0, -300, 0, 41)), _m("deck", _line(-300, 0, 300, 0, 61), "deck", level=1.0),
          _m("e", _line(300, 0, 700, 0, 41)), _m("tube", _line(0, -40, 0, 40, 21), "tunnel", level=-1.0)]
    net, sm, _lw, pr, sol, _got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    (p,) = [p for p, path in enumerate(net.paths) if str(net.members[path.parts[0][0]].key) == "tube"]
    need = max(lay.need for *_x, lay in sm.volumes if lay.upper is not None)
    assert np.allclose(sol.z[sm.of(p)], _z(net, sm, sol, "deck", x=0.0) - need, atol=1e-3)


def _street_and_ramp(kind, level, start):
    """A street on the ground along x, and a ramp of kind (a tunnel, a deck) from start (x, y) running into it at a
    shallow angle, up to its node on the street at (0, 0): its last 28 m inside the street's width."""
    line = [list(start), [-28.0, -4.0], [0.0, 0.0]]
    n = int(np.hypot(*np.diff(np.asarray(line), axis=0).T).sum() / 2.0) + 1
    s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(np.asarray(line), axis=0).T))]
    t = np.linspace(0.0, s[-1], n)
    ramp = np.stack([np.interp(t, s, np.asarray(line)[:, 0]), np.interp(t, s, np.asarray(line)[:, 1])], axis=1)
    return [_m("street", _line(-600, 0, 600, 0, 121), cls="primary", kmh=30),
            _m("ramp", ramp, kind, cls="service", level=level)]


@pytest.mark.parametrize("kind,level", [("tunnel", -1.0), ("deck", 1.0)])
def test_a_ramp_is_not_held_under_or_over_the_street_it_merges_into(kind, level):
    # (#199, Issy's car park on Rue Aristide Briand: its exit, a tunnel up to its node on the street, runs inside the
    # street's width for its last 28 m. The pairs from 21 m out were held 5.15 m under the street, the street's own
    # 14 % counted with the ramp's 17 % as what parts them: 0.33 m more than the two can, and the block had no answer;
    # where they can, the street is bent for the room. Yokohama's link, a deck beside the motorway it joins 28 m on,
    # the same over it. Here the ramp comes from the side, 28 m of it inside the street: nowhere can its own grade
    # part them)
    ms = _street_and_ramp(kind, level, (-200.0, -60.0))
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    between = [lay for pa, _i, pb, _j, lay in sm.volumes if pa != pb]
    assert between and all(lay.upper is None for lay in between)
    assert {lay.why for lay in between} == {"merge", "joined"}
    p = net.at[[str(m.key) for m in net.members].index("street")][0]
    assert np.abs(sol.z[sm.of(p)] - 10.0).max() < 1e-6         # (the street lies on its ground)
    _held(got)


def test_a_tunnel_long_under_the_street_it_joins_is_under_it_from_where_its_own_grade_gets_it_there():
    # (a tube 300 m under the street it surfaces into is under it: the merge is the last stretch only, as far as the
    # tube's own grade needs for the clearance)
    ms = _street_and_ramp("tunnel", -1.0, (-300.0, -4.0))
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    g = gsh.max_grade(ms[1])
    held = [(lay, float(-sm.xy[sm.of(pa)][i][0])) for pa, i, pb, _j, lay in sm.volumes if pa != pb]
    need = max(lay.need for lay, _x in held)
    assert need > 0
    for lay, x in held:
        # (x: m back from the node along the street, the ramp's own way there a little longer; its other end is
        # joined to nothing driven: within 20 m of it "open")
        if need / g + 8.0 < x < 270.0:
            assert lay.upper is not None, (x, lay.why)
        elif x < need / g - 8.0:
            assert lay.upper is None and lay.why in ("merge", "joined"), (x, lay.why)
    assert _z(net, sm, sol, "street", x=-150.0) - _z(net, sm, sol, "ramp", x=-150.0) >= need - 1e-5
    _held(got)


def test_two_roads_at_one_level_are_no_volumes_whatever_they_overlap():
    # (no clearance between them: their overlapping carriageways are one pavement, the junction's ground, #321)
    ms = [_m("a", _line(-300, 0, 300, 0, 61)), _m("b", _line(-200, 4, 200, 4, 41))]
    _net, sm, _lw, pr = _pose(ms)
    assert sm.volumes == [] and {c[4] for c in pr.couplings} == {"lean"}


def _twice(pr):
    """The laws of pr's least-cost program (solve.program) given more than once: [(row, its first)], a law a row and
    its kind (its group's first word: a lean of the junctions' ground and a room's within over one pair are two)."""
    _c, A, _b, _Ae, _be, _bd, g, _n, _lay = solve.program(pr.chains, pr.couplings, pr.why)
    A = A.tocsr()
    A.sum_duplicates()
    A.sort_indices()
    first, out = {}, []
    for i in range(A.shape[0]):
        s = slice(A.indptr[i], A.indptr[i + 1])
        key = (A.indices[s].tobytes(), A.data[s].tobytes(), str(g[i][0]))
        if key in first:
            out.append((i, first[key]))
        first.setdefault(key, i)
    return out


@pytest.mark.parametrize("scene", ["one pavement", "bridge", "shallow deck", "slip road"])
def test_a_posed_program_holds_no_law_twice(scene):
    # (#558: Popoli's programs gave 188 of their rows twice, and HiGHS's presolve failed on them: a junctions' ground
    # pair whose samples are each the other's foot, posed from both roads; a sample pair cleared by a crossing and a
    # volume both. Each law once; two laws over one pair, a lean and a room's within, stay two)
    deck = np.concatenate([_line(-400, 100, -200, 6, 31), _line(-200, 6, 200, -6, 81)[1:],
                           _line(200, -6, 400, -100, 31)[1:]])
    ms = {"one pavement": [_m("a", _line(-300, 0, 300, 0, 61)), _m("b", _line(-200, 4, 200, 4, 41))],
          "bridge": [_m("w", _line(-400, 0, -100, 0)), _m("deck", _line(-100, 0, 100, 0), "deck", level=1.0),
                     _m("e", _line(100, 0, 400, 0)), _m("under", _line(0, -300, 0, 300))],
          "shallow deck": [_m("w", _line(-600, 100, -400, 100)), _m("deck", deck, "deck", level=1.0),
                           _m("e", _line(400, -100, 600, -100)), _m("street", _line(-600, 0, 600, 0, 61))],
          "slip road": _slip_road()}[scene]
    _net, _sm, _lw, pr = _pose(ms, _hillside if scene == "slip road" else (lambda xy: np.full(len(xy), 10.0)))
    assert len(pr.couplings) > 0
    assert _twice(pr) == []


# Casagranda's car park helix (#226; 45.877, 10.848, frame metres less (10000, -7450)): a service road up a deck, its
# level-2 piece round a tight turn and down onto its level-1 piece, which loops round under it and leaves on the ground:
# one path crossing over itself, its two passes a whole turn (36 m) apart along it.
_HELIX_UP = [(25.1, 26.3), (25.1, 26.4), (25.5, 28.1), (28.4, 31.0), (32.2, 31.0), (40.9, 24.8)]
_HELIX_DOWN = [(22.2, 24.8), (26.7, 30.6), (30.1, 31.8), (32.6, 31.8), (34.7, 29.8), (35.9, 26.9), (35.9, 23.1),
               (33.4, 20.6), (31.8, 20.2), (30.1, 19.8), (26.8, 21.4), (25.1, 24.3), (25.1, 26.3)]


def _helix():
    return [_m("lead", _line(140.9, 24.8, 40.9, 24.8, 21), "deck", "service", level=1.0),
            _m("up", _HELIX_UP, "deck", "service", level=2.0),
            _m("down", _HELIX_DOWN, "deck", "service", level=1.0),
            _m("away", _line(22.2, 24.8, -12.3, -20.1, 13), cls="service")]


def test_a_road_crossing_over_itself_is_held_over_its_other_pass_not_over_its_own_stretch():
    # (#226: the crossing's sample windows, extended across the angle as if both roads were straight, ran toward each
    # other along the one road, and every window sample was paired with the crossing's other sample: the level-2 piece
    # 5 m over the level-1 piece 20 m further along it, which no grade holds; every block round it had no answer, and
    # every road tile there failed)
    net, sm, _lw, pr, sol, got = _run(_helix())
    assert len(net.paths) == 1, "the helix is one road"
    assert any(pa == pb and lay.upper for pa, _ia, pb, _ib, lay in sm.crossings), "it crosses over itself"
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    s = sm.s[sm.of(0)]
    for (_pu, iu, _pl, il, kind, _need), why in zip(pr.couplings, pr.why):
        if kind == "ge":
            assert abs(float(s[iu]) - float(s[il])) > 30.0, ("held over its other pass only", why, s[iu], s[il])


def _hillside(xy):
    """Flat at 10 m south of y = 0, rising 10 % to the north."""
    return 10.0 + 0.1 * np.maximum(np.asarray(xy, np.float64)[:, 1], 0.0)


def _slip_road():
    """A motorway along x on flat ground and a slip road leaving its node at (0, 0) at 14 degrees, up a hillside."""
    return [_m("main", _line(-300, 0, 300, 0, 151), cls="motorway"),
            _m("slip", _line(0, 0, 194, 48.5, 51), cls="service")]


def test_a_road_leaving_a_junction_is_on_its_ground_as_far_as_the_two_lie_side_by_side():
    # (#230, the user: "road leading to junctions should not be fixed separatedly we should expand junction ground road
    # grading, up to a distance variable depending on grade and movement on the ground connection node". The slip road's
    # own terrain climbs 2.4 % from the node; solved alone it lay 0.39 m over the motorway 3.9 m from its line, the one
    # pavement between them leaning 10 %. While their travel lanes overlap it leaves that road's pavement no faster
    # than the junction's grade times its distance from it, the faster road standing where it is)
    net, sm, _lw, pr, sol, got = _run(_slip_road(), _hillside)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    key = [str(m.key) for m in net.members]
    main, slip = (sm.of(net.at[key.index(k)][0]) for k in ("main", "slip"))
    assert np.abs(sol.z[main] - 10.0).max() < 0.02
    d, z = sm.xy[slip][:, 1], sol.z[slip]
    near = (d > 0.5) & (d <= 4.0)
    assert near.sum() >= 3
    assert (np.abs(z[near] - 10.0) <= problem.JUNCTION_GRADE * d[near] + 0.02).all(), (d[near], z[near])
    assert (_hillside(sm.xy[slip][near]) - 10.0 > problem.JUNCTION_GRADE * d[near] + 0.05).any(), "its terrain is higher"
    far = d > 30.0
    assert np.abs(z[far] - _hillside(sm.xy[slip][far])).max() < 0.05     # (past the junction, on its own terrain)


def test_only_roads_on_the_ground_are_a_junction_s_ground():
    # (a tunnel or a deck leaving the node is made to leave the ground: held to the street beside it, DC's Capitol
    # Crossing motorway stayed at street level past its portal)
    _net, _sm, _lw, pr = _pose(_street_and_ramp("tunnel", -1.0, (-200.0, -60.0)))
    assert "ground" not in {w for w, _k in pr.why}


def _ground_rows(pr):
    return [c for c, (what, _k) in zip(pr.couplings, pr.why) if what == "ground"]


def _row_d(sm, c):
    """m between a junction ground row's sample and the other line's place it is held to."""
    pa, ia, pb, jb, _k, _v, t = c
    xa, xb = sm.xy[sm.of(pa)], sm.xy[sm.of(pb)]
    q = xb[jb] + t * (xb[min(jb + 1, len(xb) - 1)] - xb[jb])
    return float(np.hypot(*(xa[ia] - q)))


def test_the_junction_s_ground_ends_where_a_wall_fits_between_their_lanes_whatever_width_they_are_built_to():
    # (Boston's Storrow Drive: a slip road's graded core mapped 16 m wide for 2.4 m of lanes; the trunk at the foot of
    # its 3.8 m bank, 12 to 16 m from its line for 200 m, was held to it by their built widths. One pavement while no
    # wall fits between their travel lanes (#410), past that their room and wall, #319)
    from grade3d import shoulders
    ms = [m._replace(half=16.0, core=16.0, lane=2.4) for m in _slip_road()]
    _net, sm, _lw, pr = _pose(ms, _hillside)
    rows = _ground_rows(pr)
    assert rows
    band = 4.8 + shoulders.wall_band()
    d = [_row_d(sm, c) for c in rows]
    assert max(d) < band + 1e-6 and max(d) > band - sm.h.max()


def test_the_junction_s_ground_is_one_pavement_only_where_the_map_has_the_two_at_one_level():
    # (#321: Nanpu's trunk link rising to its own deck 34 m from the primary's carriageway, one surface against the
    # map's levels: no answer. One of the two on its own deck over a third line the other is not, within the reach its
    # grade law needs to make that clearance: two roads beside each other, no lean)
    def rows(ms, *extra):
        # (the rows of the motorway and the slip road's junction)
        net, sm, _lw, pr = _pose(ms + list(extra), _hillside)
        key = lambda p: net.members[sm.member[sm.of(p)][0]].key
        return [c for c in _ground_rows(pr) if {key(c[0]), key(c[2])} in ({"main", "slip"}, {"main", "s1"})]
    assert rows(_slip_road())
    rising = [_slip_road()[0], _m("s1", _line(0, 0, 24, 6, 7), cls="service"),
              _m("s2", _line(24, 6, 80, 20, 15), "deck", cls="service", level=1.0),
              _m("s3", _line(80, 20, 194, 48.5, 30), cls="service")]
    assert rows(rising) and not rows(rising, _m("x", _line(64, -2, 64, 70, 37)))
    # (far past that reach the map has them at one level at the junction)
    far = [_slip_road()[0], _m("s1", _line(0, 0, 120, 30, 31), cls="service"),
           _m("s2", _line(120, 30, 160, 40, 11), "deck", cls="service", level=1.0),
           _m("s3", _line(160, 40, 194, 48.5, 9), cls="service")]
    assert rows(far, _m("x", _line(140, 20, 140, 80)))
    # (a bridge over one of them near the junction: the bridge rises, the road stays on its ground, one pavement:
    # counted, Perth's Kwinana interchange lost its junctions' ground under the motorway's decks, AGENTS.md 3)
    assert rows(_slip_road(), _m("over", _line(-30, -40, -30, 40), "deck", level=1.0))
    # (both under one deck: one level, one pavement)
    assert rows(_slip_road(), _m("over", _line(40, -40, 40, 40), "deck", level=1.0))


def _twin_approaches(kind, apart=9.0):
    """Two roads side by side `apart` m apart, each over a 40 m part of kind, into one node at (0, 0), and a road on (9 m:
    their carriageways, 2 x 4 m, not overlapping, within the junction's band of a wall's room)."""
    h = apart / 2.0
    return [_m("a", _line(-200, h, -40, h, 41)), _m("a2", _line(-40, h, 0, 0, 11), kind, level=float(kind == "deck")),
            _m("b", _line(-200, -h, -40, -h, 41)), _m("b2", _line(-40, -h, 0, 0, 11), kind, level=float(kind == "deck")),
            _m("on", _line(0, 0, 200, 0, 51))]


def test_the_ground_past_a_deck_is_not_its_node_s_ground():
    # (Prague: two decks meeting at one node, their ground approaches side by side 35 m before it, held to each other
    # at their abutments: the decks' ends 0.2 m apart there, each bridge 1.3 g steeper onto its deck)
    _net, _sm, _lw, pr = _pose(_twin_approaches("deck"))
    assert not _ground_rows(pr)
    _net, sm, _lw, pr = _pose(_twin_approaches("ground"))
    xs = [float(sm.xy[sm.of(c[0])][c[1]][0]) for c in _ground_rows(pr)]
    assert xs and min(xs) < -150.0                  # (on the ground all the way to the node, they are)


def test_two_roads_on_the_ground_whose_carriageways_overlap_are_one_pavement_joined_or_not():
    # (#321: Perth's Morley Drive roundabout and the slip lane passing it 7 m off, at grade on flat ground and joined only
    # 90 m on, solved 1.4 m apart: the slip lane's carriageway over the roundabout's wheel track, a 1.6 m step there.
    # Two roads on the ground whose carriageways overlap stand on one ground, AGENTS.md 3; not where they lie apart)
    step = lambda xy: 10.0 + 1.5 * (np.asarray(xy, np.float64)[:, 1] > 3.0)      # (each its own terrain, 1.5 m apart)
    for apart, one in ((6.0, True), (12.0, False)):
        ms = [_m("a", _line(-200, 0, 200, 0, 81)), _m("b", _line(-150, apart, 150, apart, 61))]
        net, sm, _lw, pr, sol, got = _run(ms, step)
        assert sol.diagnostics["status"] == "Solved", sol.diagnostics
        _held(got)
        assert bool(_ground_rows(pr)) == one, apart
        key = [str(m.key) for m in net.members]
        a, b = (sm.of(net.at[key.index(k)][0]) for k in ("a", "b"))
        mid = np.abs(sm.xy[b][:, 0]) < 100.0
        gap = np.abs(np.interp(sm.xy[b][mid, 0], sm.xy[a][:, 0], sol.z[a]) - sol.z[b][mid]).max()
        if one:
            assert gap <= problem.JUNCTION_GRADE * apart + 0.02, gap
        else:
            assert gap > 1.4, gap                   # (each on its own terrain)


def test_the_junction_s_ground_is_a_law_named_by_its_two_roads_when_it_cannot_hold():
    # (#321: where two carriageways overlap the build lays one surface, so the solve gives it one; held there only by
    # earthwork, Tamar's service road was left 0.45 m off the residential road on 1.3 m of shared pavement. Held 5 m
    # over the road by its clearance and on one pavement with it at once: no answer, the two named)
    ms = [_m("w", _line(-400, 0, -100, 0)), _m("deck", _line(-100, 0, 100, 0), "deck", level=1.0),
          _m("e", _line(100, 0, 400, 0)), _m("under", _line(0, -300, 0, 300))]
    _net, _sm, _lw, pr = _pose(ms)
    pu, iu, pl, il = next(c[:4] for c in pr.couplings if c[4] == "ge")
    pr.couplings.append((pu, iu, pl, il, "lean", 0.0, 0.0))
    pr.why.append(("ground", 0))
    with pytest.raises(solve.NotSolved):
        solve.solve(pr)
    named = solve.conflict(pr)
    ground = [ln for ln in named if ln.startswith("junction ground")]
    assert ground and pr.names[pu] in ground[0] and pr.names[pl] in ground[0], named


def test_a_block_holds_the_junction_s_ground_of_the_samples_it_has():
    # (a "lean" coupling reads the other path's sample and the next: a block takes it where it has both)
    _net, sm, _lw, pr, whole, _got = _run(_slip_road(), _hillside)
    bl = solve.blocks(pr, sm, block_m=150.0, ramp_m=20.0, margin_m=40.0)
    lean = [c for b in bl for c in b.couplings if c[4] == "lean"]
    assert lean and all(len(c) == 7 for c in lean)
    for b in bl:
        for pa, ia, pb, jb, kind, *_r in b.couplings:
            if kind == "lean":
                assert jb + (_r[1] > 0) <= b.runs[pb][2] - b.runs[pb][1]
    sol = solve.solve_blocks(pr, sm, block_m=150.0, ramp_m=20.0, margin_m=40.0, workers=1)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(solve.measure(pr, sol.z))


def _water_east_of(x0, level=0.0):
    """A planner whose water (seacarve.SeaCarver.water: depth, level) lies east of x0 m in its frame, at level (the
    sea's surface: seacarve.SEA_E)."""
    import geodesy
    from types import SimpleNamespace
    frame = geodesy.EnuFrame(45.0, 10.0)

    def water(la, lo):
        e, _n, _ = frame.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
        wet = np.asarray(e) > x0
        return np.where(wet, 5.0, 0.0), np.where(wet, level, np.nan)
    return SimpleNamespace(frame=frame, water=water)


SEA_DECK_M = 60.0       # m: the held deck's length in _sea_crossing


def _sea_crossing(ground, planner=None):
    # (a motorway's short deck over a residential street, both on flat ground at the given height, the deck's ends at
    # junctions whose other motorways hold it: it cannot rise, so the street dips under it where it can. AGENTS.md 3: "a
    # road that is neither an overpass nor a tunnel stays at ground level ... it is not dug under its ground, nor lifted
    # off it, to make room for another structure": a deck that can rise takes the clearance (laws.yields, #487); the
    # floor is tested where it truly cannot. The sea 20 m east of the street unless planner says where the water is)
    h = SEA_DECK_M / 2.0
    ms = [_m("w", _line(-400, 0, -h, 0), cls="motorway"), _m("deck", _line(-h, 0, h, 0, 7), "deck", "motorway", 1.0),
          _m("e", _line(h, 0, 400, 0), cls="motorway"), _m("street", _line(0, -300, 0, 300), cls="residential"),
          _m("w2", _line(-h, 0, -250, -220), cls="motorway"), _m("e2", _line(h, 0, 250, 220), cls="motorway")]
    return ms, _run(ms, lambda xy: np.full(len(xy), ground), _water_east_of(20.0) if planner is None else planner)


def test_a_road_away_from_the_sea_has_no_floor():
    # (seatiles splits the tiles away from a road dug under the sea that has no sea within LOW_ROAD_SHORE_M: no water
    # over it, so no floor; nor by a basin over the sea: Boston's Charles behind its dam, the Storrow Drive links)
    import grading
    import seatiles
    floor = seatiles.SEA_E + grading.UNDER_SEA_M
    for planner in (_water_east_of(300.0), _water_east_of(20.0, level=2.0)):
        _ms, (net, sm, lw, _pr, sol, got) = _sea_crossing(1.5, planner)
        _held(got)
        assert np.all(np.isneginf(lw.lo[sm.of(net.at[3][0])])), "no floor under the street"
        assert _z(net, sm, sol, "street", y=0.0) < floor - 1.0, "the street dips under the deck as anywhere inland"


def test_a_road_on_dry_ground_by_the_sea_is_never_dug_under_its_surface():
    # (#515, #518: Perth's freeways by the Swan River, on ground 1-3 m up, dug under the sea that floods the square)
    import grading
    import seatiles
    floor = seatiles.SEA_E + grading.UNDER_SEA_M
    ms, (net, sm, lw, _pr, sol, got) = _sea_crossing(1.5)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    assert got["floor_short_max"] < 1e-6, got
    street = sol.z[sm.of(net.at[3][0])]
    assert street.min() >= floor - 1e-6, street.min()
    need = gsh.headroom(ms[3]) + gsh.deck_depth(SEA_DECK_M)
    assert _z(net, sm, sol, "deck", x=0.0) - _z(net, sm, sol, "street", y=0.0) >= need - 1e-5
    # (the street dips as far as its floor; the deck makes the rest)
    assert abs(_z(net, sm, sol, "street", y=0.0) - floor) < 1e-3
    lo = lw.lo[sm.of(net.at[3][0])]
    assert np.allclose(lo, floor)


def test_a_road_on_ground_under_its_floor_is_not_lowered_and_a_polder_s_dips():
    import grading
    import seatiles
    floor = seatiles.SEA_E + grading.UNDER_SEA_M
    # (a bank under the floor, over a polder's: the road keeps its ground, it is not lowered)
    bank = (grading.UNDER_POLDER_M + floor) / 2
    _ms, (net, sm, lw, _pr, sol, got) = _sea_crossing(bank)
    _held(got)
    assert _z(net, sm, sol, "street", y=0.0) >= bank - 1e-6
    assert np.allclose(lw.lo[sm.of(net.at[3][0])], bank)
    # (a polder behind its dikes: no floor, the street dips under the deck as anywhere inland)
    _ms, (net, sm, lw, _pr, sol, got) = _sea_crossing(grading.UNDER_POLDER_M - 3.0)
    _held(got)
    assert np.all(np.isneginf(lw.lo[sm.of(net.at[3][0])]))
    assert _z(net, sm, sol, "street", y=0.0) < grading.UNDER_POLDER_M - 3.0 - 0.5


TIE_TOL_M = 0.02        # m: what the rule leaves free (#373: 0 at Maillot, 1.8 cm at most at Nanpu)


def _viaduct_and_a_junction():
    # (a residential deck 400 m long over a street, its curvature free to lie anywhere along it at one cost; 500 m off,
    # a side street joined to a secondary at "j": rows that have nothing to do with the deck)
    j = (("j", 300.0, 500.0),)
    ms = [_m("w", _line(-600, 0, -200, 0, 61), cls="residential"),
          _m("deck", _line(-200, 0, 200, 0, 81), "deck", cls="residential", level=1.0),
          _m("e", _line(200, 0, 600, 0, 61), cls="residential"),
          _m("under", _line(0, -300, 0, 300, 61), cls="residential"),
          _m("main", _line(-600, 500, 600, 500, 121), cls="secondary", nodes=frozenset({"j"}), node_xy=j),
          _m("side", _line(300, 500, 300, 800, 31), cls="residential", nodes=frozenset({"j"}), node_xy=j)]
    net, sm, _lw, pr = _pose(ms)
    deck = sm.of(net.at[[str(m.key) for m in net.members].index("deck")][0])
    return net, sm, pr, deck


def _vertex(pr):
    """The heights of the first program alone: whichever least-cost answer HiGHS's path reaches."""
    c, A, b, A_eq, b_eq, bounds, _g, n, _lay = solve.program(pr.chains, pr.couplings, pr.why)
    return solve.highs(c, A_ub=A, b_ub=b, A_eq=A_eq, b_eq=b_eq, bounds=bounds).x[:n]


def _least_cost_width(pr, idx):
    """How far each sample idx ranges over the least-cost answers (solve._face)."""
    c, A, b, A_eq, b_eq, bounds, _g, _n, _lay = solve.program(pr.chains, pr.couplings, pr.why)
    Au, bu, Ae, be, bn = solve._face(solve.highs(c, A_ub=A, b_ub=b, A_eq=A_eq, b_eq=b_eq, bounds=bounds),
                                      c, A, b, A_eq, b_eq, bounds)
    out = []
    for k in idx:
        g = np.zeros(len(c))
        g[k] = 1.0
        lo = solve.highs(g, A_ub=Au, b_ub=bu, A_eq=Ae, b_eq=be, bounds=bn).x[k]
        hi = solve.highs(-g, A_ub=Au, b_ub=bu, A_eq=Ae, b_eq=be, bounds=bn).x[k]
        out.append(hi - lo)
    return np.array(out)


def test_the_least_cost_face_holds_the_answer_it_was_read_from():
    # (#423's rule, Compiegne's block (-9, -7) of region (520, 349): HiGHS's prices hold to its tolerances, and a price on
    # a row its answer leaves slack is its rounding. Held as the row's limit, with another row it had no point in
    # common: the rule's program had no answer though the first had one. min x, 1 <= x <= 5 as rows: the answer x = 1
    # with a rounding's price on the slack row x <= 5)
    from types import SimpleNamespace as NS
    import scipy.sparse as sp
    A, b, c = sp.csr_matrix(np.array([[-1.0], [1.0]])), np.array([-1.0, 5.0]), np.array([1.0])
    res = NS(x=np.array([1.0]), ineqlin=NS(marginals=np.array([-1.0, -1e-6])),
             lower=NS(marginals=np.array([0.0])), upper=NS(marginals=np.array([0.0])))
    Au, bu, Ae, be, bn = solve._face(res, c, A, b, None, None, [(None, None)])
    assert np.all(Au @ res.x <= bu + 1e-9) and np.allclose(Ae @ res.x, be)
    got = solve.highs(np.zeros(1), A_ub=Au, b_ub=bu, A_eq=Ae, b_eq=be, bounds=bn)
    assert got.status == 0 and abs(got.x[0] - 1.0) < 1e-9


def test_one_answer_among_many_of_least_cost_whatever_the_rows_order():
    # (#373: the deck has many answers of its least cost; the rule takes one, the same one whatever order the rows come
    # in, and it costs no more than the least)
    _net, sm, pr, deck = _viaduct_and_a_junction()
    on = np.flatnonzero(np.abs(sm.xy[deck][:, 0]) < 200.0)[::4]
    assert _least_cost_width(pr, np.arange(len(sm.xy))[deck][on]).max() > 5 * TIE_TOL_M
    sol = solve.solve(pr)
    _held(solve.measure(pr, sol.z))
    k = np.random.default_rng(0).permutation(len(pr.couplings))
    again = solve.solve(problem.Problem(pr.chains, [pr.couplings[i] for i in k], [pr.why[i] for i in k], pr.names))
    assert np.abs(again.z - sol.z).max() < 1e-4
    assert abs(sol.diagnostics["objective"] - again.diagnostics["objective"]) < 1e-6 * sol.diagnostics["objective"]
    assert solve.measure(pr, sol.z)["earthwork"] <= solve.measure(pr, _vertex(pr))["earthwork"] + 1e-6


def test_an_unrelated_join_changed_moves_the_deck_no_more_than_the_rule_leaves_free():
    # (#373: Porte Maillot's primary_link bridge ea7bf85b moved 0.07-0.16 m when a service road's join 70 m off changed
    # (#362). Here the side street's join 500 m off is taken out: HiGHS's vertex moves the deck, the rule does not)
    _net, sm, pr, deck = _viaduct_and_a_junction()
    far = [k for k, (w, _i) in enumerate(pr.why) if w == "join"]
    a = [sm.off[pr.couplings[k][0]] + pr.couplings[k][1] % len(pr.chains[pr.couplings[k][0]]["t"]) for k in far]
    assert far and np.allclose(sm.xy[a], [300.0, 500.0], atol=1.0)
    cut = problem.Problem(pr.chains, [c for k, c in enumerate(pr.couplings) if k not in far],
                          [w for k, w in enumerate(pr.why) if k not in far], pr.names)
    assert np.abs(solve.solve(cut).z[deck] - solve.solve(pr).z[deck]).max() <= TIE_TOL_M
    assert np.abs(_vertex(cut)[deck] - _vertex(pr)[deck]).max() > TIE_TOL_M     # (what it was: luck)


def test_a_deck_s_curvature_is_spread_along_it_not_piled_at_its_law():
    # (the drive-law load: per curve sample its metres times u^2, u its grade change's share of its law)
    _net, sm, pr, deck = _viaduct_and_a_junction()
    p = int(np.searchsorted(sm.off, deck.start, side="right") - 1)
    ds, R = np.asarray(pr.chains[p]["ds"]), np.asarray(pr.chains[p]["R"])[1:-1]
    ell = (ds[:-1] + ds[1:]) / 2.0

    def load(z):
        u = np.abs(np.diff(np.diff(z[sm.of(p)]) / ds)) * R / ell
        return float((ell * u * u)[R > 0].sum())
    assert load(solve.solve(pr).z) < 0.9 * load(_vertex(pr))


def test_a_railway_over_a_road_on_the_ground_takes_the_clearance_the_road_keeps_its_ground():
    # (#487, AGENTS.md 3 and 5: Perth's Ellenbrook Line crosses the Tonkin Hwy roundabout on a 24 m deck, on the ground
    # either side; the ring, cheaper to move than the railway, was dug 2.9 m under it. The road keeps its ground, the
    # railway rises from its deck's ends within its grade, filled under)
    ms = [_m("road", _line(-300, 0, 300, 0, 121), cls="trunk"),
          _m("r1", _line(0, -400, 0, -12, 41), "rail"), _m("rd", _line(0, -12, 0, 12, 7), "rail_deck", level=1.0),
          _m("r2", _line(0, 12, 0, 400, 41), "rail")]
    net, sm, _lw, pr, sol, got = _run(ms)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    key = [str(m.key) for m in net.members]
    road = sm.of(net.at[key.index("road")][0])
    assert np.abs(sol.z[road] - 10.0).max() < 0.02, sol.z[road].min()
    (pu, iu, pl, il, _k, need), = [c for c in pr.couplings if c[4] == "ge"][:1]
    assert sol.z[sm.of(pu)][iu] - sol.z[sm.of(pl)][il] >= need - 1e-6


def test_where_two_carriageways_overlap_they_are_one_surface():
    # (#502: the junction's ground let two converging roads differ by its grade times their distance, and the build
    # lays each carriageway on its own road's surface: a 0.17 to 0.32 m step where the two met, 3.8 to 5 m apart at
    # Prague, Tamar and the M1. While their carriageways overlap, one surface; past it they part at the junction's grade
    # over the ground between them)
    net, sm, _lw, pr, sol, got = _run(_slip_road(), _hillside)
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    _held(got)
    key = [str(m.key) for m in net.members]
    slip = sm.of(net.at[key.index("slip")][0])
    d, z = sm.xy[slip][:, 1], sol.z[slip]
    over = (d > 0.5) & (d < 4.0 + 4.0)                    # (the two lanes' half widths: overlapping)
    assert over.sum() >= 3
    assert (np.abs(z[over] - 10.0) <= problem.SHARED_EPS_M + 1e-6).all(), (d[over], z[over])


def test_two_tracks_into_their_switch_lie_on_one_bed():
    # (#512: Silistra's two tracks run 0.7 to 1.4 m apart into their switch and were left 0.25 to 0.3 m apart in height
    # there. Two tracks on the ground the map joins are one bed while their gauges overlap, as two roads one pavement)
    j = (("sw", 0.0, 0.0),)
    ms = [_m("a", _line(-300, 0, 300, 0, 151), "rail", nodes=frozenset({"sw"}), node_xy=j),
          _m("b", _line(0, 0, 300, 12, 76), "rail", nodes=frozenset({"sw"}), node_xy=j)]
    net, sm, _lw, pr, sol, got = _run(ms, lambda xy: 10.0 + 0.8 * np.maximum(np.asarray(xy, np.float64)[:, 1], 0.0))
    assert sol.diagnostics["status"] == "Solved", sol.diagnostics
    assert _ground_rows(pr), "the switch's bed"
    key = [str(m.key) for m in net.members]
    a, b = (sm.of(net.at[key.index(k)][0]) for k in ("a", "b"))
    xb = sm.xy[b][:, 0]
    over = (xb > 5.0) & (sm.xy[b][:, 1] < 2.0 * TRAIN_HALF_M)
    assert over.sum() >= 3
    za = np.interp(xb[over], sm.xy[a][:, 0], sol.z[a])
    assert (np.abs(sol.z[b][over] - za) <= problem.SHARED_EPS_M + 1e-6).all(), (xb[over], sol.z[b][over] - za)


def test_a_program_highs_presolve_broke_on_solves():
    # (#497: Popoli's block (-3, -2), its least-cost program as the solve posed it, 47,462 columns: HiGHS's presolve took
    # it to "Solve error" (Status 4) though it is feasible and solves in 2 s without it; solve.highs runs every program
    # without presolve. Saved by agent de0f6896)
    import os
    import scipy.sparse as sp
    d = np.load(os.path.join(os.path.dirname(__file__), "fixtures", "highs_popoli_block.npz"), allow_pickle=False)
    A = sp.csr_matrix((d["ub_data"], d["ub_indices"], d["ub_indptr"]), shape=tuple(d["ub_shape"]))
    E = sp.csr_matrix((d["eq_data"], d["eq_indices"], d["eq_indptr"]), shape=tuple(d["eq_shape"]))
    bounds = [(None if not np.isfinite(a) else float(a), None if not np.isfinite(b) else float(b))
              for a, b in zip(d["lo"], d["hi"])]
    res = solve.highs(d["c"], A_ub=A, b_ub=d["b_ub"], A_eq=E, b_eq=d["b_eq"], bounds=bounds,
                      options=dict(primal_feasibility_tolerance=solve.FACE_FEAS, dual_feasibility_tolerance=solve.FACE_FEAS))
    assert res.status == 0, res.message
