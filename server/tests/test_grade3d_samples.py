"""grade3d.samples: each path at an even step, on the member it is on there; joins and crossings at their nearest
samples."""
import numpy as np

import linenet
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import layers, network, samples


def _line(x0, y0, x1, y1, n=6):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", level=0.0):
    return Member(key, np.asarray(line, np.float64), kind, "rail" if kind.startswith("rail") else "secondary", 50,
                  level, 4.0, None, None, lane=TRAIN_HALF_M if kind.startswith("rail") else 4.0)


def setup_function(_f):
    linenet.reset()


def test_an_even_step_from_end_to_end_on_each_member():
    ms = [_m("a", _line(0, 0, 101, 0)), _m("b", _line(161, 0, 101, 0), "deck", 1.0), _m("c", _line(161, 0, 301, 0))]
    net = network.build(ms)
    sm = samples.sample(net)
    (h,) = sm.h
    assert abs(h - 301.0 / 75) < 1e-12 and len(sm) == 76
    # (even, but for the sample at each part start: the deck's two ends, 101 and 161, #755)
    xs = sm.xy[:, 0] if sm.xy[0, 0] < 1 else sm.xy[::-1, 0]
    even = np.linspace(0, 301, 76)
    at_start = np.isin(np.arange(76), [np.argmin(np.abs(even - 101)), np.argmin(np.abs(even - 161))])
    assert np.allclose(xs[~at_start], even[~at_start], atol=1e-9) and np.allclose(sm.xy[:, 1], 0)
    assert np.allclose(np.sort(xs[at_start]), [101.0, 161.0], atol=1e-9)
    on_deck = sm.member == 1
    x = sm.xy[on_deck, 0]
    assert x.min() >= 101 - 1e-9 and x.max() <= 161 + 1e-9 and on_deck.sum() >= 14


def test_a_crossing_and_a_join_at_their_nearest_samples():
    # (the T at a node of a's: its point at 150)
    ms = [_m("a", np.array([[0.0, 0.0], [40.0, 0.0], [80.0, 0.0], [150.0, 0.0], [200.0, 0.0]])),
          _m("x", _line(50, -100, 50, 100), "deck", 1.0), _m("t", _line(150, 0, 150, 80))]
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    (pa, ia, pb, ib, lay), = sm.crossings
    for p, i in ((pa, ia), (pb, ib)):
        assert np.hypot(*(sm.xy[sm.of(p)][i] - [50, 0])) <= sm.h[p] / 2 + 1e-9
    assert lay.upper is not None
    (pa, ia, pb, ib), = sm.joins
    for p, i in ((pa, ia), (pb, ib)):
        assert np.hypot(*(sm.xy[sm.of(p)][i] - [150, 0])) <= sm.h[p] / 2 + 1e-9


def test_the_flat_arrays_are_the_paths_in_order():
    ms = [_m("a", _line(0, 0, 40, 0)), _m("b", _line(0, 50, 0, 90)), _m("p", np.array([[500.0, 500.0]]))]
    net = network.build(ms)
    sm = samples.sample(net)
    assert sm.off[-1] == len(sm) == len(sm.xy) == len(sm.member)
    assert [sm.of(p).stop - sm.of(p).start for p in range(3)] == [11, 11, 1]
    assert sm.h[2] == 0.0


def test_a_join_and_a_crossing_are_exactly_at_a_sample():
    # (a T 61.3 m along a road (a node of both there), a deck crossing it at 137.9 m: neither on the even 4 m grid)
    a = _line(0, 0, 301, 0, 31)
    a = np.insert(a, np.searchsorted(a[:, 0], 61.3), [61.3, 0.0], axis=0)
    ms = [_m("a", a), _m("t", _line(61.3, 0, 61.3, 120, 13)),
          _m("x", _line(137.9, -60, 137.9, 60, 13), "deck", 1.0)]
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    (pa, ia, pb, ib), = sm.joins
    for p, i in ((pa, ia), (pb, ib)):
        assert np.hypot(*(sm.xy[sm.of(p)][i] - [61.3, 0])) < 1e-6
    (pa, ia, pb, ib, _lay), = sm.crossings
    for p, i in ((pa, ia), (pb, ib)):
        assert np.hypot(*(sm.xy[sm.of(p)][i] - [137.9, 0])) < 1e-6
    for p in range(len(sm.h)):
        d = np.diff(sm.s[sm.of(p)])
        assert (d > 0).all() and d.max() <= 1.5 * sm.h[p] + 1e-9          # (a sample moved half a step at most)


def test_grid_moves_the_nearest_sample_or_puts_one_in():
    s = samples.grid(40.0, [9.0, 9.02, 21.9, 40.0])
    assert np.allclose(s, [0, 4, 9.0, 12, 16, 20, 21.9, 28, 32, 36, 40][:len(s)]) or (9.0 in s and 21.9 in s)
    assert 9.0 in s and 21.9 in s and np.all(np.diff(s) > 0) and s[0] == 0 and s[-1] == 40.0


def test_a_road_the_map_joins_to_a_bridge_s_span_is_on_its_approach_and_no_pavement_with_the_road_under():
    # (#722, La Defense: car park storey roads (OSM level=1) entered from Rue Michel-Ange's bridge, read as ground, were one
    # pavement with the service road running under the bridge beside them, held 6.35 m under the bridge 80 m on)
    ms = [_m("w", _line(-300, 0, -100, 0, 21)), _m("bridge", _line(-100, 0, 100, 0, 21), "deck", 1.0),
          _m("e", _line(100, 0, 300, 0, 21)),
          _m("spur", _line(0, 0, 0, 40, 9)),                   # (off the span's middle)
          _m("under", _line(6, 60, 6, -100, 33))]              # (beside the spur, then under the bridge)
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    app = samples.approaches(net, sm)
    p = net.at[3][0]
    sl = sm.of(p)
    assert app[sl][np.hypot(*(sm.xy[sl] - [0.0, 0.0]).T) > 1.0].all()     # (all but the join's own sample)
    q = net.at[4][0]
    assert not any((a == p and b == q) or (a == q and b == p) for a, _i, b, _j, _t, _d, _c in sm.shared)


def test_the_along_window_matches_the_whole_line_bit_for_bit():
    # (#721: _along reads a bracketing window for a few arc lengths; it must give the same bits as np.interp on the
    # whole line, also at its ends and with the two points a tangent reads)
    line = np.stack([np.linspace(0.0, 3000.0, 3001), 40.0 * np.sin(np.linspace(0.0, 12.0, 3001))], axis=1)
    cum = np.r_[0.0, np.cumsum(np.hypot(*np.diff(line, axis=0).T))]

    class _Net:
        lines = [line]
        s = [cum]
        L = [float(cum[-1])]

    class _Path:
        start = np.array([0.0])
        parts = [(0, True)]

    for q in (np.array([0.0, 10.0]), np.array([1499.5, 1500.5]), np.array([cum[-1] - 1.0, cum[-1]]),
              np.array([-5.0, 0.0]), np.array([cum[-1], cum[-1] + 5.0]),
              np.array([0.0, 1234.5, 2000.0, cum[-1]]), np.array([777.7, 777.7, 777.7, 777.7, 777.7])):
        xy, mem = samples._along(_Net(), _Path(), q)
        ref = np.stack([np.interp(q, cum, line[:, 0]), np.interp(q, cum, line[:, 1])], axis=1)
        assert np.array_equal(xy, ref)
        assert (mem == 0).all()

    short = line[:5]
    scum = cum[:5]

    class _Short:
        lines = [short]
        s = [scum]
        L = [float(scum[-1])]

    for q in (np.array([0.0, scum[-1]]), np.array([scum[1], scum[3], scum[3]])):
        xy, mem = samples._along(_Short(), _Path(), q)
        ref = np.stack([np.interp(q, scum, short[:, 0]), np.interp(q, scum, short[:, 1])], axis=1)
        assert np.array_equal(xy, ref)
        assert (mem == 0).all()
