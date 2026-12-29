"""Regression tests for railbridges.py non-finite ground guards and slope grounding."""
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import busstationmesh as bm  # noqa: E402
import railbridges as rb  # noqa: E402

BIG = (-1000.0, -1000.0, 1000.0, 1000.0)


class _FakeLink:
    def __init__(self, xy, crosses, width=2.5, ends=(), steps=()):
        self.xy = np.asarray(xy, np.float64)
        self.crosses = list(crosses)
        self.width = width
        self.ends = list(ends)
        self.steps = list(steps)


class _Station:
    tracks = [(0, np.array([[0.0, 50.0], [30.0, 50.0]], np.float64))]
    platforms = ()


def _dg(fn):
    return bm.DrawnGround(lambda xy: fn(np.asarray(xy, np.float64).reshape(-1, 2)))


class RailbridgesGuardTests(unittest.TestCase):
    def test_deck_height_falls_back_when_crossing_ground_is_nan(self):
        xy = np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 10.0)])
        elev = _dg(lambda pts: np.where(np.abs(pts[:, 0] - 10.0) < 0.5, np.nan, 50.0))
        z = rb.deck_height(None, elev, _Station(), link)
        self.assertTrue(math.isfinite(z), f"expected finite deck height, got {z}")
        self.assertAlmostEqual(z, 50.0 + rb.RAIL_TOP_M + rb.CLEAR_M + rb.DECK_D, delta=0.01)

    def test_deck_height_and_add_bail_on_non_finite_path(self):
        bad_xy = np.array([[0.0, 0.0], [np.nan, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(bad_xy, crosses=[(0, 10.0)])
        elev = _dg(lambda pts: np.full(len(pts), 50.0))
        self.assertTrue(math.isnan(rb.deck_height(None, elev, _Station(), link)))
        m = bm._Mesh()
        rb.add(m, None, elev, _Station(), link)
        self.assertIsNone(m.result(BIG, (0.0, 0.0, 0.0)))

    def test_add_returns_without_nan_when_all_ground_is_nan(self):
        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 10.0)])
        m = bm._Mesh()
        rb.add(m, None, _dg(lambda pts: np.full(len(pts), np.nan)), _Station(), link)
        self.assertIsNone(m.result(BIG, (0.0, 0.0, 0.0)))

    def test_piers_ground_to_lowest_corner_on_cross_slope(self):
        path = rb.resample(np.array([[0.0, 0.0], [30.0, 0.0]], np.float64))
        elev = _dg(lambda pts: 100.0 - 2.0 * np.abs(pts[:, 1]))
        m = bm._Mesh()
        rb._piers(m, None, elev, _Station(), path, 110.0, 4.0, 0.0, 30.0)
        got = m.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        # Lowest corner of pier (y=+/-1.8) is 96.4 -> footing reaches 95.9, not center 99.5.
        self.assertLessEqual(float(got[0][:, 2].min()), 96.0)

    def test_piers_ground_to_center_on_concave_trough(self):
        # V-shaped trough under pier centerline: corners at y=+/-1.8 read 93.6, center reads 90.0.
        path = rb.resample(np.array([[0.0, 0.0], [30.0, 0.0]], np.float64))
        elev = _dg(lambda pts: 90.0 + 2.0 * np.abs(pts[:, 1]))
        m = bm._Mesh()
        rb._piers(m, None, elev, _Station(), path, 110.0, 4.0, 0.0, 30.0)
        got = m.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        # Footing must reach center ground - 0.5 = 89.5, not corner 93.1.
        self.assertLessEqual(float(got[0][:, 2].min()), 89.6)

    def test_piers_skip_inverted_and_all_nan_piers(self):
        path = rb.resample(np.array([[0.0, 0.0], [30.0, 0.0]], np.float64))
        m_inv = bm._Mesh()
        rb._piers(m_inv, None, _dg(lambda pts: np.full(len(pts), 120.0)), _Station(), path, 105.0, 3.0, 0.0, 30.0)
        self.assertIsNone(m_inv.result(BIG, (0.0, 0.0, 0.0)))

        m_nan = bm._Mesh()
        rb._piers(m_nan, None, _dg(lambda pts: np.full(len(pts), np.nan)), _Station(), path, 110.0, 3.0, 0.0, 30.0)
        self.assertIsNone(m_nan.result(BIG, (0.0, 0.0, 0.0)))

    def test_stair_grounds_tread_to_lowest_corner_on_cross_slope(self):
        # Short flight along +x with steep cross-slope dropping 4.0 m at tread edges (y=+/-2.0).
        pts = np.array([[0.0, 0.0], [6.0, 0.0]], np.float64)
        elev = _dg(lambda q: 10.0 - 2.0 * np.abs(q[:, 1]))
        m = bm._Mesh()
        got_pts = rb._stair(m, None, elev, pts[0], pts, 13.0, 4.0)
        self.assertIsNotNone(got_pts)
        got = m.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        # Edge at y=+/-2.0 is at z=6.0 -> tread bottom must reach 5.7, not center 9.7.
        self.assertLessEqual(float(got[0][:, 2].min()), 5.8)

    def test_stair_grounds_tread_to_center_on_concave_trough(self):
        # V-shaped trough under stair centerline: corners at y=+/-2.0 read 10.0, center reads 6.0.
        pts = np.array([[0.0, 0.0], [6.0, 0.0]], np.float64)
        elev = _dg(lambda q: 6.0 + 2.0 * np.abs(q[:, 1]))
        m = bm._Mesh()
        got_pts = rb._stair(m, None, elev, pts[0], pts, 13.0, 4.0)
        self.assertIsNotNone(got_pts)
        got = m.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        # First (highest) tread near x=0 has za > 12; its bottom must reach center ground - 0.3 = 5.7, not corner 9.7.
        first_v = got[0][got[0][:, 0] < 0.5, 2]
        self.assertGreater(len(first_v), 0)
        self.assertLessEqual(float(first_v.min()), 5.8)

    def test_stair_handles_nan_end_and_nan_extension(self):
        pts = np.array([[0.0, 0.0], [6.0, 0.0]], np.float64)
        m_all = bm._Mesh()
        self.assertIsNone(rb._stair(m_all, None, _dg(lambda q: np.full(len(q), np.nan)), pts[0], pts, 10.0, 2.5))
        self.assertIsNone(m_all.result(BIG, (0.0, 0.0, 0.0)))

        # Endpoint beyond x=5.5 returns NaN, interior points return 4.0 (below z_top=10.0).
        # Exercises both g_end fallback, g_new NaN break during extension, and add() handrail fallback.
        elev = _dg(lambda q: np.where(q[:, 0] > 5.5, np.nan, 4.0))
        m_stair = bm._Mesh()
        got_pts = rb._stair(m_stair, None, elev, pts[0], pts, 10.0, 2.5)
        self.assertIsNotNone(got_pts)
        got = m_stair.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        self.assertTrue(np.isfinite(got[0]).all())

        # Full visual add() including handrail height interpolation must produce finite vertices.
        link = _FakeLink(np.array([[0.0, 0.0], [20.0, 0.0]], np.float64), crosses=[(0, 10.0)])
        elev_add = _dg(lambda q: np.where(q[:, 0] > 21.0, np.nan, 50.0))
        m_vis = bm._Mesh()
        rb.add(m_vis, None, elev_add, _Station(), link, collide=False)
        vis = m_vis.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(vis)
        self.assertTrue(np.isfinite(vis[0]).all())

    def test_real_station_fixture_visual_and_collider_finite_on_slope(self):
        from test_railstationmesh import stations_of
        st = stations_of("kozyatyn")[0]
        st.country = "UA"
        links = [ln for ln in st.links if ln.kind == "over"]
        self.assertTrue(links)
        elev = _dg(lambda q: 100.0 + 0.04 * q[:, 0] - 0.08 * q[:, 1])
        for collide in (False, True):
            m = bm._Mesh()
            rb.add(m, None, elev, st, links[0], collide=collide)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, f"collide={collide}")
            self.assertTrue(np.isfinite(got[0]).all(), f"collide={collide}")
            self.assertGreater(len(got[0]), 20)


if __name__ == "__main__":
    unittest.main()
