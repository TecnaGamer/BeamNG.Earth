"""A rail fill's foot stops at a road or another track, not a slope over them (railways._foot_limits)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast  # noqa: E402
import railways  # noqa: E402
from test_railways import FRAME, features  # noqa: E402


class FootLimitsTest(unittest.TestCase):
    def setUp(self):
        self.xy = np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0]])
        self.side = np.array([[0.0, 1.0]] * 3)        # the left side of a track running east
        self.foot = np.full(3, 5.0)

    def test_a_road_beside_the_fill_stops_its_foot(self):
        road = (np.array([[0.0, 6.0], [20.0, 6.0]]), 2.0, 0.0)
        got = railways._foot_limits(self.xy, self.side, self.foot, [], [road])
        # the road's edge is at 4 m (6 - half 2), its clearance 0.5: the foot ends at 3.5
        np.testing.assert_allclose(got, np.full(3, 3.5), atol=1e-9)

    def test_another_track_beside_the_fill_stops_its_foot(self):
        other = [("a-line", np.array([[0.0, 5.0], [20.0, 5.0]]))]
        got = railways._foot_limits(self.xy, self.side, self.foot, other, [])
        # the other deck's edge (half 2.4) and 1 m clear leave 1.6; the ballast top (1.8) is the wall's face
        np.testing.assert_allclose(got, np.full(3, railways.BALLAST_TOP_M + 0.01), atol=1e-9)

    def test_a_road_on_the_other_side_does_not_clip(self):
        road = (np.array([[0.0, -6.0], [20.0, -6.0]]), 2.0, 0.0)
        got = railways._foot_limits(self.xy, self.side, self.foot, [], [road])
        np.testing.assert_allclose(got, self.foot)

    def test_a_far_road_or_track_does_not_clip(self):
        road = (np.array([[0.0, 40.0], [20.0, 40.0]]), 2.0, 0.0)
        other = [("far", np.array([[0.0, -40.0], [20.0, -40.0]]))]
        got = railways._foot_limits(self.xy, self.side, self.foot, other, [road])
        np.testing.assert_allclose(got, self.foot)


@unittest.skipUnless(hasattr(fast._ef, "rail_street_room"), "a kernel from before the ballast knew the streets")
class BesideAStreetTest(unittest.TestCase):
    """A street beside the track (not crossing it) ends the ballast's top and foot at its edge."""

    def ballast(self, streets, ground=lambda xy: np.full(len(xy), 10.0), low=9.65):
        f = features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])
        P, T, UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], ground, streets=streets)
        keep = [i for i, m in enumerate(mats) if "ballast" in m]
        p = np.asarray(P)[np.unique(np.asarray(T)[np.isin(M, keep)])]
        p = p[(p[:, 0] > 20) & (p[:, 0] < 230)]
        return p[p[:, 2] > low], p

    def setUp(self):
        self.free, _ = self.ballast([])
        lo, hi = float(self.free[:, 1].min()), float(self.free[:, 1].max())
        self.assertAlmostEqual(hi - lo, 2 * railways.BALLAST_TOP_M, delta=0.01)
        self.y = (lo + hi) / 2                               # the track's own line

    def street(self, off, half=3.0):
        return [(np.array([[-50.0, self.y + off], [300.0, self.y + off]]), half)]

    def test_the_top_ends_at_the_edge(self):
        top, every = self.ballast(self.street(4.6))          # the street's edge 1.6 m from the track
        self.assertAlmostEqual(float(top[:, 1].max()) - self.y, 1.6, delta=0.01)
        self.assertLess(float(every[:, 1].max()) - self.y, 1.62, "nothing over the street")
        self.assertAlmostEqual(float(top[:, 1].min()) - self.y, -1.8, delta=0.01, msg="the far side stays")

    def test_no_gravel_in_the_lane_where_the_sleepers_reach_into_it(self):
        top, every = self.ballast(self.street(3.6))          # the street's edge 0.6 m from the track
        self.assertGreater(float(top[:, 2].max()), 10.0, "the bed stays on the ground")
        self.assertLess(float(every[:, 1].max()) - self.y, 0.62, "nothing over the street")

    def test_the_ballast_of_a_track_in_a_street_is_under_it(self):
        top, _ = self.ballast(self.street(2.0))
        self.assertAlmostEqual(float(top[:, 1].max()) - self.y, 0.35, delta=0.01)
        self.assertLess(float(top[:, 2].max()), 10.0, "the ballast under the street's surface")

    def test_a_track_beside_a_street_with_room_keeps_its_height(self):
        top, _ = self.ballast(self.street(4.6))
        self.assertAlmostEqual(float(top[:, 2].max()), float(self.free[:, 2].max()), delta=1e-6)

    def test_a_street_on_another_level_leaves_the_top(self):
        low = lambda xy: np.where(np.asarray(xy)[:, 1] > self.y + 1.0, 5.0, 10.0)
        top, _ = self.ballast(self.street(4.6), low)
        self.assertAlmostEqual(float(top[:, 1].max()) - self.y, 1.8, delta=0.01)

    def test_paths_are_no_streets(self):
        import types
        s = lambda c, w: types.SimpleNamespace(cls=c, width=w, kind="paved")
        ln = np.zeros((2, 3))
        got = railways.drawn_streets([("a", s("footway", 2.0), ln), ("b", s("primary", 7.0), ln)])
        self.assertEqual([h for _l, h in got], [3.5])


if __name__ == "__main__":
    unittest.main()
