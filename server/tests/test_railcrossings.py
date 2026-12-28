"""Regression tests for railcrossings.py lateral ground envelope and non-finite guards."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import busstationmesh as bm  # noqa: E402
import railcrossings as rc  # noqa: E402

BIG = (-1000.0, -1000.0, 1000.0, 1000.0)


class _FakeLink:
    def __init__(self, xy, crosses, width=2.0):
        self.xy = np.asarray(xy, np.float64)
        self.crosses = list(crosses)
        self.width = width


class _Station:
    tracks = ()
    platforms = ()


def _dg(fn):
    return bm.DrawnGround(lambda xy: fn(np.asarray(xy, np.float64).reshape(-1, 2)))


class RailcrossingsEnvelopeTests(unittest.TestCase):
    def test_outer_ramp_end_meets_ground_on_cross_slope(self):
        # P1 regression: untapered lateral lift left a vertical step at the outer ramp end.
        xy = np.array([[0.0, 0.0], [200.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 100.0)], width=4.0)
        elev = _dg(lambda pts: 10.0 + 0.05 * pts[:, 1])
        lo_x = 100.0 - rc.REACH_M - rc.RAMP_M

        for collide in (True, False):
            m = bm._Mesh()
            rc.add(m, None, elev, _Station(), link, collide=collide)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, f"collide={collide}")
            V = got[0]
            self.assertTrue(np.isfinite(V).all(), f"collide={collide}")
            end_z = V[np.abs(V[:, 0] - lo_x) < 1e-6, 2]
            self.assertGreater(len(end_z), 0, f"collide={collide}")
            expected_end = 10.02 + (rc.STRIPE_LIFT_M if not collide else 0.0)
            self.assertAlmostEqual(float(end_z.max()), expected_end, delta=1e-6)

    def test_ramp_on_a_cross_slope_is_little_steeper_than_on_the_flat(self):
        # one uphill edge lifts the slab's whole width: the outer part must not become a kerb
        link = _FakeLink(np.array([[0.0, 0.0], [20.0, 0.0]], np.float64), crosses=[(0, 10.0)], width=4.0)

        def steepest(fn):
            m = bm._Mesh()
            rc.add(m, None, _dg(fn), _Station(), link, collide=True)
            V = m.result(BIG, (0.0, 0.0, 0.0))[0]
            xs = np.unique(np.round(V[:, 0], 6))
            top = np.array([V[np.abs(V[:, 0] - x) < 1e-5, 2].max() for x in xs])
            return float(np.max(np.abs(np.diff(top)) / np.diff(xs)))
        flat = steepest(lambda pts: np.full(len(pts), 10.0))
        for slope in (0.05, 0.25, 0.5, 2.0):
            self.assertLessEqual(steepest(lambda pts, k=slope: 10.0 + k * pts[:, 1]), flat + rc.LIFT_GRADE + 1e-6, slope)

    def test_crowned_mid_ramp_lifts_without_burying_rails_or_stepping_end(self):
        # P2 regression: slab inside the crossing span must stay flat at z_c = rail head - proud.
        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 10.0)], width=4.0)
        elev = _dg(lambda pts: 10.0 + 0.4 * np.abs(pts[:, 1]))
        z_c = 10.0 + rc.RAIL_TOP_M - rc.CROSS_PROUD_M
        lo_x = 10.0 - rc.REACH_M - rc.RAMP_M

        for collide in (True, False):
            m = bm._Mesh()
            rc.add(m, None, elev, _Station(), link, collide=collide)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, f"collide={collide}")
            V = got[0]
            self.assertTrue(np.isfinite(V).all(), f"collide={collide}")
            # Outer end matches exact centerline ground + 0.02 (10.02 on 10 + 0.4*|y| trough),
            # with zero lip from either the +/-1 m envelope or the +/-2 m outer edges (10.8).
            end_z = V[np.abs(V[:, 0] - lo_x) < 1e-6, 2]
            self.assertGreater(len(end_z), 0, f"collide={collide}")
            expected_end = 10.02 + (rc.STRIPE_LIFT_M if not collide else 0.0)
            self.assertAlmostEqual(float(end_z.max()), expected_end, delta=1e-6)
            # Mid-ramp (up = 0.625 at x = 7.2) lifts above the plain ramp (10.3469), by LIFT_GRADE at most.
            mid_z = V[np.abs(V[:, 0] - 7.2) < 0.1, 2]
            self.assertGreater(len(mid_z), 0, f"collide={collide}")
            self.assertGreater(float(mid_z.max()), 10.44, f"collide={collide}")
            self.assertLessEqual(float(mid_z.max()), z_c + rc.STRIPE_LIFT_M + 1e-6)
            # Inside track span, concrete top must stay at z_c (never burying rail heads at 10.58).
            span_z = V[(V[:, 0] >= 10.0 - rc.REACH_M + 1e-3) & (V[:, 0] <= 10.0 + rc.REACH_M - 1e-3), 2]
            self.assertGreater(len(span_z), 0, f"collide={collide}")
            top_cap = z_c + (rc.STRIPE_LIFT_M if not collide else 0.0) + 1e-6
            self.assertLessEqual(float(span_z.max()), top_cap, f"collide={collide}")

    def test_high_ground_inside_crossing_span_stays_above_terrain(self):
        # Terrain inside the crossing span higher than z_c must never bury the slab.
        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 10.0)], width=2.0)
        elev = _dg(lambda pts: np.where(np.abs(pts[:, 0] - 11.2) < 0.5, 11.0, 10.0))
        z_c = 10.0 + rc.RAIL_TOP_M - rc.CROSS_PROUD_M

        for collide in (True, False):
            m = bm._Mesh()
            rc.add(m, None, elev, _Station(), link, collide=collide)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, f"collide={collide}")
            V = got[0]
            self.assertTrue(np.isfinite(V).all(), f"collide={collide}")
            stripe = rc.STRIPE_LIFT_M if not collide else 0.0
            mound_z = V[np.abs(V[:, 0] - 11.2) < 0.1, 2]
            self.assertGreater(len(mound_z), 0, f"collide={collide}")
            self.assertGreaterEqual(float(mound_z.max()), 11.02 + stripe - 1e-6, f"collide={collide}")
            flat_z = V[np.abs(V[:, 0] - 9.2) < 0.1, 2]
            self.assertGreater(len(flat_z), 0, f"collide={collide}")
            self.assertLessEqual(float(flat_z.max()), z_c + stripe + 1e-6, f"collide={collide}")

    def test_ground_2m_env_lifts_narrow_v_dip_and_preserves_convex_crest(self):
        dip = _dg(lambda pts: 10.0 + 0.5 * np.abs(pts[:, 0] - 10.0))
        got_dip = rc._ground_2m_env(None, dip, np.array([[10.0, 0.0]], np.float64))
        self.assertAlmostEqual(float(got_dip[0]), 10.25, places=6)

        crest = _dg(lambda pts: 10.5 - 0.5 * np.abs(pts[:, 0] - 10.0))
        got_crest = rc._ground_2m_env(None, crest, np.array([[10.0, 0.0]], np.float64))
        self.assertEqual(float(got_crest[0]), 10.5)

    def test_ground_2m_env_exact_parity_on_linear_plane_and_deadband(self):
        def plane(pts):
            return 25.0 + 0.05 * pts[:, 0] - 0.03 * pts[:, 1]

        sample = np.array([[5.0, 1.0], [10.0, -2.0]], np.float64)
        got = rc._ground_2m_env(None, _dg(plane), sample)
        np.testing.assert_array_equal(got, plane(sample))

        tiny = _dg(lambda pts: np.where(
            (np.abs(pts[:, 0] - 10.0) < 1e-9) & (np.abs(pts[:, 1] - 0.0) < 1e-9), 10.0, 10.0 + 5e-7))
        self.assertEqual(float(rc._ground_2m_env(None, tiny, np.array([[10.0, 0.0]]))[0]), 10.0)

        above = _dg(lambda pts: np.where(
            (np.abs(pts[:, 0] - 10.0) < 1e-9) & (np.abs(pts[:, 1] - 0.0) < 1e-9), 10.0, 10.0 + 1e-4))
        self.assertAlmostEqual(
            float(rc._ground_2m_env(None, above, np.array([[10.0, 0.0]]))[0]), 10.0 + 1e-4, places=9)

    def test_non_finite_path_and_crossing_ends_handled_cleanly(self):
        bad_xy = np.array([[0.0, 0.0], [np.nan, 0.0], [20.0, 0.0]], np.float64)
        m_bad = bm._Mesh()
        rc.add(m_bad, None, _dg(lambda pts: np.full(len(pts), 12.0)), _Station(), _FakeLink(bad_xy, [(0, 10.0)]))
        self.assertIsNone(m_bad.result(BIG, (0.0, 0.0, 0.0)))

        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        link = _FakeLink(xy, crosses=[(0, 10.0)], width=2.0)
        nan_center = _dg(lambda pts: np.where(np.abs(pts[:, 0] - 10.0) < 0.5, np.nan, 12.0))
        for collide in (True, False):
            m = bm._Mesh()
            rc.add(m, None, nan_center, _Station(), link, collide=collide)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, f"collide={collide}")
            self.assertTrue(np.isfinite(got[0]).all(), f"collide={collide}")

        # Single NaN ramp sample (at ts = lo + 1.0 = 7.2) must interpolate smoothly rather than jump to z_c.
        nan_ramp = _dg(lambda pts: np.where(np.abs(pts[:, 0] - 7.2) < 0.1, np.nan, 10.0))
        m_nr = bm._Mesh()
        rc.add(m_nr, None, nan_ramp, _Station(), link, collide=True)
        got_nr = m_nr.result(BIG, (0.0, 0.0, 0.0))
        self.assertIsNotNone(got_nr)
        self.assertTrue(np.isfinite(got_nr[0]).all())
        z_nr = got_nr[0][np.abs(got_nr[0][:, 0] - 7.2) < 0.1, 2]
        self.assertGreater(len(z_nr), 0)
        self.assertLess(float(z_nr.max()), 10.40)

        m_all = bm._Mesh()
        rc.add(m_all, None, _dg(lambda pts: np.full(len(pts), np.nan)), _Station(), link, collide=True)
        self.assertIsNone(m_all.result(BIG, (0.0, 0.0, 0.0)))

    def test_modest_v_dip_and_side_slope_lift_mid_ramp(self):
        # P2 regression: modest side slopes (0.5 m) and narrow V-dips (0.25-0.5 m) must actually lift mid-ramp
        # above the linear centerline baseline while keeping outer ramp ends grounded and rail span capped at z_c.
        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        z_c = 10.0 + rc.RAIL_TOP_M - rc.CROSS_PROUD_M
        lo_x = 10.0 - rc.REACH_M - rc.RAMP_M
        # At x=7.2, up = 0.625 -> linear centerline baseline is 10.0 + (z_c - 10.0) * 0.625 (~10.3469).
        linear_mid = 10.0 + (z_c - 10.0) * ((7.2 - lo_x) / rc.RAMP_M)
        for label, elev_fn, width in (
            ("modest_side_slope", lambda pts: 10.0 + 0.25 * np.abs(pts[:, 1]), 4.0),
            ("narrow_v_dip", lambda pts: 10.0 + 0.5 * np.abs(pts[:, 1]), 2.0),
        ):
            link = _FakeLink(xy, crosses=[(0, 10.0)], width=width)
            m = bm._Mesh()
            rc.add(m, None, _dg(elev_fn), _Station(), link, collide=True)
            got = m.result(BIG, (0.0, 0.0, 0.0))
            self.assertIsNotNone(got, label)
            V = got[0]
            end_z = V[np.abs(V[:, 0] - lo_x) < 1e-6, 2]
            self.assertAlmostEqual(float(end_z.max()), 10.02, delta=1e-6, msg=label)
            mid_z = V[np.abs(V[:, 0] - 7.2) < 0.1, 2]
            self.assertGreater(float(mid_z.max()), linear_mid + 0.05, msg=label)
            span_z = V[(V[:, 0] >= 10.0 - rc.REACH_M + 1e-3) & (V[:, 0] <= 10.0 + rc.REACH_M - 1e-3), 2]
            self.assertLessEqual(float(span_z.max()), z_c + 1e-6, msg=label)

    def test_steep_cutting_and_hillside_cap_ramp_below_crossing_level(self):
        # P1 regression: steep side terrain must not push g_eff above max(g_safe, z_c),
        # which otherwise creates a hump higher than the crossing slab on approach ramps.
        xy = np.array([[0.0, 0.0], [20.0, 0.0]], np.float64)
        z_c = 10.0 + rc.RAIL_TOP_M - rc.CROSS_PROUD_M
        for label, elev_fn in (
            ("steep_cutting", lambda pts: 10.0 + 2.0 * np.abs(pts[:, 1])),
            ("one_sided_hillside", lambda pts: 10.0 + pts[:, 1]),
        ):
            link = _FakeLink(xy, crosses=[(0, 10.0)], width=4.0)
            for collide in (True, False):
                m = bm._Mesh()
                rc.add(m, None, _dg(elev_fn), _Station(), link, collide=collide)
                got = m.result(BIG, (0.0, 0.0, 0.0))
                self.assertIsNotNone(got, f"{label} collide={collide}")
                V = got[0]
                self.assertTrue(np.isfinite(V).all(), f"{label} collide={collide}")
                cap = max(z_c, 10.02) + (0.0 if collide else rc.STRIPE_LIFT_M) + 1e-6
                self.assertLessEqual(float(V[:, 2].max()), cap, msg=f"{label} collide={collide}")


if __name__ == "__main__":
    unittest.main()
