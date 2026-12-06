"""tq358 profile_sag_* (checks.lane_metrics): synthetic lane tracks on a flat terrain block, no build, no binaries."""
import unittest

import numpy as np

from checks import Terrain, lane_metrics, near_points, profile_runs, sag_reference, surface
from compare import LANE_FIELDS, REVIEW_LIMIT, UNITS, pair, validate_metrics

SAG = ("profile_sag_over_10cm", "profile_sag_max_m", "profile_sag_samples")


def block(height):
    """A 420 m terrain block (origin -10, -10), every lattice column at height(x), asphalt."""
    terrain = Terrain.__new__(Terrain)
    terrain.origin = np.array([-10., -10.])
    x = np.arange(420) + terrain.origin[0]
    terrain.z = np.tile(np.asarray(height(x), dtype=float), (420, 1))
    terrain.mat = np.full((420, 420), surface.ASPHALT)
    return terrain


def dip_at(x0, depth=.3, half=5.):
    return lambda x: -depth*np.maximum(0., 1.-np.abs(x-x0)/half)


def soffit(x0, x1, z=6.):
    """A horizontal underside over the road (y -4..4) from x0 to x1: the samples under it are under a structure."""
    return [[[x0, -4, z], [x1, -4, z], [x1, 4, z]], [[x0, -4, z], [x1, 4, z], [x0, 4, z]]]


QUAD = np.array([[-1., -5.], [401., -5.], [401., 25.], [-1., 25.]])


def road(xy, level="ground", id="r"):
    return dict(id=id, level=level, width=3, lanes=1, paved=True, xy=xy)


class ProfileSag(unittest.TestCase):
    def test_sag_near_a_structure_is_counted(self):
        # stations 0..398 m; the sag's floor at 100 m (0.30, 0.18 at +-2 m, 0.06 at +-4 m); the soffit 119..131 m
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], soffit(119, 131), [])
        self.assertEqual(got["clearance_samples"], 6)                     # (120..130 under the soffit)
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertAlmostEqual(got["profile_sag_max_m"], .3, places=4)
        self.assertEqual(got["profile_sag_samples"], 56)                  # (70..180 m: within 50 m, inclusive)

    def test_the_same_sag_far_from_any_structure_is_not_counted(self):
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], soffit(319, 331), [])
        self.assertEqual(got["profile_sag_over_10cm"], 0)
        self.assertEqual(got["profile_sag_max_m"], 0)
        self.assertEqual(got["profile_sag_samples"], 56)
        # no structure at all: nothing examined, the keys still there
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], [], [])
        self.assertEqual([got[k] for k in SAG], [0, 0, 0])

    def test_a_deck_on_another_way_counts_by_plan_distance(self):
        # the deck is its own OSM way 20 m to the side: along the ground track it is not there at all
        deck = [[[110, 17, 8], [140, 17, 8], [140, 23, 8]], [[110, 17, 8], [140, 23, 8], [110, 23, 8]]]
        lines = [road([[0, 0], [400, 0]]), road([[111, 20], [139, 20]], "bridge", "deck")]
        got = lane_metrics(lines, QUAD, block(dip_at(100)), deck, [], [])
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertAlmostEqual(got["profile_sag_max_m"], .3, places=4)

    def test_smooth_grades_give_zero(self):
        for height in (lambda x: .05*x + (x-200)**2/10000,           # a 5000 m sag curve on a 5% grade
                       lambda x: (x-200)**2/10000,                     # its floor (median 16 m off: 0.0256 m)
                       lambda x: .04*x,                                # a constant grade
                       lambda x: -.06*x + 3):
            got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(height), [], soffit(189, 211, 60.), [])
            self.assertEqual(got["profile_sag_over_10cm"], 0)
            self.assertLess(got["profile_sag_max_m"], .03)
            self.assertGreater(got["profile_sag_samples"], 0)
        z = .04*np.arange(200)*2.
        np.testing.assert_array_equal(sag_reference(z), z)               # (exact: selection, no averaging)

    def test_a_track_shorter_than_the_window(self):
        # 15 samples (0..28 m): the floor at 14 m has 7 samples each side, its median 0
        lines = [road([[0, 0], [30, 0]])]
        got = lane_metrics(lines, QUAD, block(dip_at(14)), [], soffit(19, 25), [])
        self.assertEqual(got["lane_samples"], 15)
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertEqual(got["profile_sag_samples"], 15)
        self.assertEqual(got, lane_metrics(lines, QUAD, block(dip_at(14)), [], soffit(19, 25), []))
        self.assertEqual(sag_reference([]).tolist(), [])
        self.assertEqual(sag_reference([5.]).tolist(), [5.])
        self.assertEqual(sag_reference([5., 1.]).tolist(), [5., 1.])     # (both ends: h = 0, dip 0)
        self.assertEqual(sag_reference([0., -1., 0., 0.]).tolist(), [0., 0., 0., 0.])

    def test_runs_split_at_gaps_and_holes(self):
        s = np.array([0., 2, 4, 8, 10, 12, 14, 16])
        z = np.array([0., 0, 0, 0, np.nan, 0, 0, 0])
        self.assertEqual([r.tolist() for r in profile_runs(s, z)], [[0, 1, 2], [3], [5, 6, 7]])
        self.assertEqual(profile_runs(np.zeros(0), np.zeros(0)), [])

    def test_near_points_is_exact_at_the_radius(self):
        pts = np.array([[0., 0], [50, 0], [50.001, 0], [-30, 40], [149, 0], [-100, -100]])
        got = near_points(pts, np.array([[0., 0], [199, 0]]), 50.)
        self.assertEqual(got.tolist(), [True, True, False, True, True, False])
        self.assertEqual(near_points(pts, np.zeros((0, 2)), 50.).tolist(), [False]*6)

    def test_repeat_runs_and_line_order_are_identical(self):
        lines = [road([[0, 0], [400, 0]]), road([[0, 2], [400, 2]], id="b"), road([[0, 0], [400, 0]], id="c")]
        args = (QUAD, block(dip_at(100)), [], soffit(119, 131), [])
        first = lane_metrics(lines, *args)
        self.assertEqual(first, lane_metrics(lines, *args))
        backwards = lane_metrics(lines[::-1], *args)
        self.assertEqual({k: first[k] for k in SAG}, {k: backwards[k] for k in SAG})
        self.assertEqual(first["profile_sag_over_10cm"], 9)

    def test_no_lanes_still_emits_the_keys(self):
        got = lane_metrics([], QUAD, block(lambda x: 0*x), [], [], [])
        self.assertEqual({k: got[k] for k in SAG}, dict.fromkeys(SAG, 0))
        self.assertTrue(all(k in got for k in SAG))


class SagCompare(unittest.TestCase):
    def test_compare_wiring(self):
        self.assertEqual((UNITS["profile_sag_over_10cm"], REVIEW_LIMIT["profile_sag_over_10cm"]), (5, 5))
        self.assertTrue(set(SAG) <= LANE_FIELDS)

        def scene(count, peak, examined):
            m = {"lane_samples": 10, "profile_sag_over_10cm": count, "profile_sag_max_m": peak,
                 "profile_sag_samples": examined}
            return dict(snapshot="s", code="c", tiles={"A": dict(metrics=m, seconds=1),
                                                       "B": dict(metrics={**m, "profile_sag_over_10cm": 0, "profile_sag_max_m": .05},
                                                                 seconds=1)})
        got = pair({"id": "p"}, scene(0, .02, 40), scene(5, .31, 30))
        self.assertIn(["A", "profile_sag_over_10cm"], got["alerts"])
        self.assertNotIn(["A", "profile_sag_samples"], got["alerts"])
        self.assertEqual(got["regression"], 1.0)                          # (5 samples / weight 5; lower is better)
        self.assertEqual(got["delta"]["profile_sag_max_m"], .26)          # (a max over tiles, not a sum)
        fixed = pair({"id": "p"}, scene(4, .2, 40), scene(0, .02, 40))
        self.assertLess(fixed["score_candidate"], fixed["score_default"])
        legacy = {"tiles": {"A": {"metrics": {**dict.fromkeys(LANE_FIELDS - set(SAG), 0), "lane_samples": 1,
                                              "marking_fragments": 0, "source_faults": 0, "lidar_waits": 0}}}}
        with self.assertRaisesRegex(ValueError, "profile_sag_over_10cm"):
            validate_metrics(legacy, "default")


if __name__ == "__main__":
    unittest.main()
