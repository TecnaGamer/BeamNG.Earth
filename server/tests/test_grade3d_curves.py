"""grade3d.curves: a path's height as a cubic B-spline in its arc length, synthetic paths only."""
import numpy as np

import linenet
from gradeshapes import Member
from grade3d import curves, network, samples

RNG = np.random.default_rng(7)
KNOTS = np.array([0.0, 30.0, 55.0, 120.0, 200.0, 260.0])


def _line(x0, y0, x1, y1, n=6):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", level=0.0):
    return Member(key, np.asarray(line, np.float64), kind, "secondary", 50, level, 4.0, None, None, lane=4.0)


def setup_function(_f):
    linenet.reset()


def _paths(ms):
    net = network.build(ms)
    return net, samples.sample(net)


def test_the_basis_is_a_partition_of_unity():
    c = curves.Curve(KNOTS)
    s = RNG.uniform(0.0, c.length, 200)
    B = curves.basis(c, s)
    assert B.shape == (200, c.n + 3) and c.n_control == len(KNOTS) + 2
    np.testing.assert_allclose(np.asarray(B.sum(axis=1)).ravel(), 1.0, atol=1e-12)
    assert max(B.getnnz(axis=1)) <= 4, "a height is on at most 4 control heights"
    for d in (1, 2):
        assert max(curves.basis(c, s, d).getnnz(axis=1)) <= 4


def test_a_cubic_is_reproduced_with_its_grade_and_curvature():
    c = curves.Curve(KNOTS)
    a = np.array([2.0, 0.3, -0.004, 1.5e-5])
    z = np.polynomial.Polynomial(a)
    s = np.linspace(0.0, c.length, 120)
    coef = curves.fit(c, s, z(s))
    q = RNG.uniform(0.0, c.length, 100)
    np.testing.assert_allclose(curves.basis(c, q) @ coef, z(q), atol=1e-9)
    np.testing.assert_allclose(curves.basis(c, q, 1) @ coef, z.deriv(1)(q), atol=1e-9)
    np.testing.assert_allclose(curves.basis(c, q, 2) @ coef, z.deriv(2)(q), atol=1e-9)


def test_the_curve_is_c2_at_every_breakpoint():
    c = curves.Curve(KNOTS)
    coef = RNG.normal(size=c.n_control)
    eps = 1e-10
    for k in c.knots[1:-1]:
        for d in (0, 1, 2):
            left = curves.basis(c, [k - eps], d) @ coef
            right = curves.basis(c, [k + eps], d) @ coef
            assert abs(left[0] - right[0]) < 1e-9, (k, d)


def test_the_grade_stays_inside_its_control_coefficients():
    c = curves.Curve(KNOTS)
    D, den = curves.grade_rows(c)
    assert D.shape == (c.n + 2, c.n + 3) and den.shape == (c.n + 2,)
    s = np.arange(0.0, c.length + 1e-9, 0.1)
    G = curves.basis(c, s, 1)
    for _ in range(100):
        coef = RNG.normal(size=c.n_control) * 5.0
        assert np.abs(G @ coef).max() <= np.abs(D @ coef).max() + 1e-12


def test_the_curvature_is_largest_at_a_breakpoint():
    c = curves.Curve(KNOTS)
    s = np.arange(0.0, c.length + 1e-9, 0.1)
    for _ in range(20):
        coef = RNG.normal(size=c.n_control) * 5.0
        along = np.abs(curves.basis(c, s, 2) @ coef).max()
        at = np.abs(curves.basis(c, c.knots, 2) @ coef).max()
        assert abs(along - at) < 1e-9


def test_a_path_of_no_length_has_its_one_height():
    c = curves.Curve([0.0, 0.0])
    assert c.n_control == 1
    np.testing.assert_allclose(curves.basis(c, [0.0]).toarray(), [[1.0]])
    assert curves.grade_rows(c)[0].shape[0] == 0
    np.testing.assert_allclose(curves.fit(c, [0.0], [4.0]), [4.0])


def test_a_flat_path_gets_its_ends_its_joins_and_a_fill_no_further_apart_than_100_m():
    ms = [_m("a", _line(0, 0, 1000, 0, 101)), _m("b", _line(300, 0, 300, -100, 11)), _m("c", _line(700, 0, 700, 100, 11))]
    net, sm = _paths(ms)
    p = net.at[0][0]
    sl = sm.of(p)
    k = curves.knots_of(net, sm, p, np.zeros(sl.stop - sl.start))
    np.testing.assert_allclose(k, np.arange(0.0, 1001.0, 100.0), atol=1e-6)
    assert 300.0 in np.round(k, 6) and 700.0 in np.round(k, 6)


def test_a_path_over_a_sine_ground_is_refined_until_it_fits_or_its_intervals_are_8_m():
    net, sm = _paths([_m("a", _line(0, 0, 1000, 0, 101))])
    sl = sm.of(0)
    s = sm.s[sl]
    ground = 5.0 * np.sin(2.0 * np.pi * s / 80.0)
    k = curves.knots_of(net, sm, 0, ground)
    assert len(k) > 11 and np.diff(k).min() >= curves.MIN_KNOT_M - 1e-9
    c = curves.Curve(k)
    fitted = curves.basis(c, s) @ curves.fit(c, s, ground)
    off = np.abs(fitted - ground) > curves.FIT_TOL_M
    assert not off.any() or np.diff(k).min() < 2 * curves.MIN_KNOT_M
    assert np.abs(fitted - ground).max() <= curves.FIT_TOL_M + 1e-9


def test_a_deck_is_not_refined_to_the_ground_under_it_and_a_part_start_is_a_breakpoint():
    ms = [_m("a", _line(0, 0, 100, 0)), _m("b", _line(100, 0, 160, 0), "deck", level=1.0), _m("c", _line(160, 0, 300, 0))]
    net, sm = _paths(ms)
    (p,) = {int(x) for x in net.at.values() and [v[0] for v in net.at.values()]}
    s = sm.s[sm.of(p)]
    under = (s > 100.0) & (s < 160.0)
    ground = np.where(under, 50.0 * np.sin(s), 0.0)
    k = curves.knots_of(net, sm, p, ground)
    # (the fill's 230 m on the station nearest it: 228 and 232 are as near, the lower is taken, #755)
    np.testing.assert_allclose(k, [0.0, 100.0, 160.0, 228.0, 300.0], atol=1e-6)


def test_every_breakpoint_is_a_station_so_no_station_reads_a_sliver_of_a_cubic():
    # (#755: knots from means, fills and midpoints fell mm off stations, whose rows then read a cubic B-spline as 1e-12 ..
    # 1e-8 of their largest, and Perth 915's dual simplex ended with no status)
    x = np.unique(np.r_[np.linspace(0.0, 1000.0, 101), 301.7, 702.9])
    ms = [_m("a", np.stack([x, np.zeros(len(x))], axis=1)), _m("b", _line(301.7, 0, 301.7, -100, 11)),
          _m("c", _line(702.9, 0, 702.9, 100, 11))]
    net, sm = _paths(ms)
    p = net.at[0][0]
    s = sm.s[sm.of(p)]
    k = curves.knots_of(net, sm, p, 5.0 * np.sin(2.0 * np.pi * s / 80.0))
    assert len(k) > 11 and np.isin(k, s).all()
    B = curves.basis(curves.Curve(k), s).tocsr()
    for r in range(B.shape[0]):
        v = np.abs(B.data[B.indptr[r]:B.indptr[r + 1]])
        assert v.min() > 1e-6 * v.max(), (s[r], v)


def test_breakpoints_nearer_than_8_m_are_one_and_a_short_path_is_one_segment():
    np.testing.assert_allclose(curves._merge(np.array([300.0, 303.0]), 1000.0), [0.0, 301.5, 1000.0])
    np.testing.assert_allclose(curves._merge(np.array([996.0, 4.0]), 1000.0), [0.0, 1000.0])
    net, sm = _paths([_m("a", _line(0, 0, 6, 0, 3))])
    np.testing.assert_allclose(curves.knots_of(net, sm, 0, np.zeros(len(sm))), [0.0, 6.0])


def test_a_lone_station_gives_a_level_road_and_an_unreached_stretch_a_straight_one():
    c = curves.Curve(KNOTS)
    np.testing.assert_allclose(curves.fit(c, [10.0], [4.0]), np.full(c.n_control, 4.0), atol=1e-9)
    s = np.array([0.0, 5.0, c.length - 5.0, c.length])
    coef = curves.fit(c, s, [1.0, 1.0, 9.0, 9.0])
    np.testing.assert_allclose(np.diff(coef, 2)[3:-3], 0.0, atol=1e-6)


def test_the_paths_of_a_call_are_fitted_as_each_alone():
    a, b = curves.Curve(KNOTS), curves.Curve([0.0, 40.0, 120.0])
    sa, sb = np.linspace(0.0, a.length, 50), np.linspace(0.0, 120.0, 30)
    ta, tb = 3.0 + 0.01 * sa, 7.0 - 0.02 * sb + 0.5 * np.sin(sb / 9.0)
    got = curves.fit_all([a, b], [sa, sb], [ta, tb], smooth=1e-3)
    np.testing.assert_allclose(got[0], curves.fit(a, sa, ta, 1e-3), atol=1e-9)
    np.testing.assert_allclose(got[1], curves.fit(b, sb, tb, 1e-3), atol=1e-9)
    np.testing.assert_allclose(curves.fit_all([curves.Curve([0.0, 0.0])], [[0.0]], [[6.0]]), [[6.0]])
