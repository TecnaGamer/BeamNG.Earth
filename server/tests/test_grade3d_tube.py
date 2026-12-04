"""grade3d: a tunnel follows its own profile between its ends, not the hill over it (#451). The user, #412: "a tunnel
road profile is a curve between the two ends having the same grade as the end at the junction point and then curved
between the ends to meet these grades at the calculated junction points"."""
import numpy as np

import linenet
from gradeshapes import Member
from grade3d import ground, laws, layers, network, problem, samples, solve


def _line(x0, x1, n=11, y=0.0):
    return np.stack([np.linspace(x0, x1, n), np.full(n, y)], axis=1)


def _m(key, line, kind="ground", level=0.0, cls="secondary"):
    return Member(key, np.asarray(line, np.float64), kind, cls, None, level, 4.0, None, None, lane=4.0)


def setup_function(_f):
    linenet.reset()


def _hill(xy):
    """The approaches climbing 2 % to 10 m at the portals (x 100 and 700) and on 50 m in from them, a hill 12 m over the
    portals between, flat on top from x 250 to 550 (the approaches' ground as their smoothing reads it, no hill in it).
    Entering at +2 % and leaving at -2 %, every tube going up and coming down costs the first program the same grade
    change wherever it bends: what it lays the tube to among them is the rule's (_rule)."""
    x = xy[:, 0]
    ramp = 10.0 - 0.02 * np.maximum(np.maximum(100.0 - x, x - 700.0), 0.0)
    return np.where((x > 150.0) & (x < 650.0),
                    10.0 + 12.0 * np.clip(np.minimum(x - 150.0, 650.0 - x) / 100.0, 0.0, 1.0), ramp)


def _cubic(sm, z, t):
    """The curve between the tube's end samples meeting the grades of the roads at its ends (solve._tube_line)."""
    s = sm.s[t]
    i0, i1 = np.flatnonzero(t)[[0, -1]]
    g0 = (z[i0] - z[i0 - 1]) / (sm.s[i0] - sm.s[i0 - 1])
    g1 = (z[i1 + 1] - z[i1]) / (sm.s[i1 + 1] - sm.s[i1])
    L = s[-1] - s[0]
    u = (s - s[0]) / L
    return ((2 * u ** 3 - 3 * u ** 2 + 1) * z[i0] + (u ** 3 - 2 * u ** 2 + u) * L * g0
            + (-2 * u ** 3 + 3 * u ** 2) * z[i1] + (u ** 3 - u ** 2) * L * g1)


def _solved(ms):
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    g = ground.smooth(sm, ground.read(_hill, sm))
    pr = problem.pose(net, sm, laws.lay(net, sm, g))
    return net, sm, pr, solve.solve(pr)


def _of(net, sm, key):
    return sm.member == [str(m.key) for m in net.members].index(key)


def test_a_tube_under_a_hill_and_a_road_over_it_keeps_its_profile_not_the_road_s_clearance():
    # (#451: a 600 m tube under a 12 m hill went 11.3 -> 16.5 -> 11.3 m, drawn up to the clearance of the road over it)
    ms = [_m("a", _line(0, 100)), _m("t", _line(100, 700, 61), kind="tunnel", level=-1.0), _m("b", _line(700, 800)),
          _m("h", np.stack([np.full(41, 400.0), np.linspace(-200.0, 200.0, 41)], axis=1))]
    net, sm, pr, sol = _solved(ms)
    t, h = _of(net, sm, "t"), _of(net, sm, "h")
    assert solve.measure(pr, sol.z)["clear_short_max"] < 1e-6         # (its clearance under the road: a law)
    # (between ends at 10 m coming in at +2 % and -2 %: the curve meeting them, 10 + 600 * 0.02 / 4 = 13 m at its top,
    # not the 22 m hill less the road's clearance)
    assert np.abs(sol.z[t] - _cubic(sm, sol.z, t)).max() < 0.1 and sol.z[t].max() < 13.5
    assert np.abs(sol.z[h & (np.abs(sm.xy[:, 1]) > 50.0)] - 22.0).max() < 0.05     # (the road over it on its ground)


def _chain(x, tube):
    return dict(t=np.zeros(len(x)), ds=np.diff(np.asarray(x, np.float64)), tube=np.asarray(tube, bool))


def test_a_tube_s_profile_meets_each_junction_and_runs_level_past_its_last():
    # (solve._tube_line: an end with a road outside it in its chain meets its height and grade; a chain's end the map
    # joins to another road meets its height, its grade free; an end with neither, where the map stops in the rock,
    # leaves the tube level from its junction (c84f6867 on #451: the Galleria Adige-Garda at Torbole, mapped 167 m in
    # from the lake, went down at -17 %, the first answer's grade carried on))
    x = np.arange(0.0, 101.0, 10.0)
    first = 10.0 + 0.02 * x + 0.001 * (x - 50.0) ** 2           # (the first answer: any shape)
    inner = [False] + [True] * 9 + [False]                      # (a road outside the tube at both ends)
    got = solve._tube_line([_chain(x, inner)], [], first, np.zeros(len(x)))
    g0, g1 = (first[1] - first[0]) / 10.0, (first[10] - first[9]) / 10.0
    u = (x[1:10] - 10.0) / 80.0
    want = ((2 * u ** 3 - 3 * u ** 2 + 1) * first[1] + (u ** 3 - 2 * u ** 2 + u) * 80.0 * g0
            + (-2 * u ** 3 + 3 * u ** 2) * first[9] + (u ** 3 - u ** 2) * 80.0 * g1)
    assert np.allclose(got[1:10], want) and got[0] == 0.0 and got[10] == 0.0
    dead = [False] + [True] * 10                                # (the map stops in the rock at its far end)
    got = solve._tube_line([_chain(x, dead)], [], first, np.zeros(len(x)))
    assert np.allclose(got[1:], first[1])
    # (its far end joined to another road's sample (a coupling "eq"): its height met there, its grade free: the curve
    # meeting the near end's grade straightens into it)
    other = dict(t=np.zeros(2), ds=np.array([10.0]), tube=np.zeros(2, bool))
    z = np.r_[first, 30.0, 30.0]
    got = solve._tube_line([_chain(x, dead), other], [(0, 10, 1, 0, "eq", 0.0)], z, np.zeros(len(z)))
    v = (x[1:] - 10.0) / 90.0
    d = -(first[10] - first[1] - 90.0 * (first[1] - first[0]) / 10.0) / 2
    assert np.allclose(got[1:11], first[1] + 90.0 * (first[1] - first[0]) / 10.0 * v - 3 * d * v ** 2 + d * v ** 3)
    # (no junction at either end: nothing to measure it from, the first answer)
    alone = [True] * 11
    got = solve._tube_line([_chain(x, alone)], [], first, np.zeros(len(x)))
    assert np.allclose(got, first)


def test_a_tube_between_ends_at_two_heights_follows_the_curve_meeting_their_grades():
    ms = [_m("a", _line(0, 100)), _m("t", _line(100, 700, 61), kind="tunnel", level=-1.0), _m("b", _line(700, 800))]

    def hill(xy):
        x = xy[:, 0]
        return np.where(x < 150.0, 10.0, np.where(x > 650.0, 16.0, 30.0))
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    pr = problem.pose(net, sm, laws.lay(net, sm, ground.smooth(sm, ground.read(hill, sm))))
    sol = solve.solve(pr)
    t = _of(net, sm, "t")
    assert np.abs(sol.z[t] - _cubic(sm, sol.z, t)).max() < 0.1
    assert sol.z[t].max() < max(sol.z[t][0], sol.z[t][-1]) + 0.5      # (not up towards the 30 m hill)
