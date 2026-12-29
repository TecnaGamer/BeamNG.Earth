"""BNE_ROAD_FOLLOW (roads keep the land's crests and dips): grading.profile_sigma with the switch on and off."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import fast  # noqa: E402
import grading  # noqa: E402
import roads  # noqa: E402


def spec(cls, urban=False, **kw):
    return roads.Spec(7.0, "paved", urban, cls, **kw)


class FollowTest(unittest.TestCase):
    def test_off_is_unchanged(self):
        with mock.patch.object(grading, "FOLLOW_ON", False):
            self.assertEqual(grading.profile_sigma(spec("tertiary")), 20.0)
            self.assertEqual(grading.profile_sigma(spec("primary")), grading.SIGMA_MAJOR_M)

    def test_on_shorter_for_minor_classes_majors_kept(self):
        with mock.patch.object(grading, "FOLLOW_ON", True):
            self.assertEqual(grading.profile_sigma(spec("tertiary")), 6.0)
            self.assertEqual(grading.profile_sigma(spec("primary")), 12.0)
            self.assertEqual(grading.profile_sigma(spec("tertiary", link=True)), grading.FOLLOW_LINK_SIGMA_M)
            self.assertEqual(grading.profile_sigma(spec("motorway")), grading.SIGMA_MAJOR_M)
            self.assertEqual(grading.profile_sigma(spec("trunk")), grading.SIGMA_MAJOR_M)
            self.assertEqual(grading.profile_sigma(roads.Spec(4.0, "gravel", False, "track")),
                             grading.DIRT_SIGMA_MINOR_M)      # dirt roads as before

    def test_median_shorter_below_trunk_roads_only(self):
        with mock.patch.object(grading, "FOLLOW_ON", False):
            self.assertEqual(grading.profile_median(spec("tertiary")), grading.MEDIAN_M)
        with mock.patch.object(grading, "FOLLOW_ON", True):
            self.assertEqual(grading.profile_median(spec("tertiary")), grading.FOLLOW_MEDIAN_M)
            self.assertEqual(grading.profile_median(spec("primary", link=True)), grading.FOLLOW_MEDIAN_M)
            # (motorways and trunks keep the long median that takes coarse elevation's tree and bridge spikes out, #271)
            self.assertEqual(grading.profile_median(spec("motorway")), grading.MEDIAN_M)
            self.assertEqual(grading.profile_median(spec("trunk")), grading.MEDIAN_M)
            self.assertEqual(grading.profile_median(roads.Spec(4.0, "gravel", False, "track")), grading.DIRT_MEDIAN_M)
        self.assertEqual(grading.MEDIAN_M, float(os.environ.get("BNE_GRADE_MEDIAN", "24")))   # (never changed in place)

    def test_on_keeps_a_100m_dip(self):
        s = np.arange(0.0, 600.0, grading.PROFILE_STEP)
        z = -2.0 * np.exp(-((s - 300.0) / 25.0) ** 2)         # a 2 m dip about 100 m across
        kept = {}
        for on in (False, True):
            with mock.patch.object(grading, "FOLLOW_ON", on):
                zs = grading.smooth_profile(z, grading.PROFILE_STEP, grading.profile_sigma(spec("tertiary")))
            kept[on] = -float(zs.min()) / 2.0
        self.assertLess(kept[False], 0.7)
        self.assertGreater(kept[True], 0.85)

    def lidar(self):
        return mock.patch.multiple(grading, FOLLOW_ON=True, FOLLOW_LIDAR=True)

    def test_lidar_follows_only_where_the_elevation_is_fine(self):
        with self.lidar():
            for cls in ("motorway", "trunk", "primary", "tertiary", "residential"):
                self.assertEqual(grading.profile_sigma(spec(cls)), grading.FOLLOW_CLASS_SIGMA_M[cls])
                far = grading.profile_sigma(spec(cls), True), grading.profile_median(spec(cls), True)
                how = grading.road_smoothing(spec(cls), True)
                self.assertEqual(how, (far[1], far[0]))         # (coarse elevation: as with the switch off)
                with mock.patch.multiple(grading, FOLLOW_ON=False, FOLLOW_LIDAR=False):
                    self.assertEqual(how, grading.road_smoothing(spec(cls)))
            self.assertEqual(grading.profile_median(spec("motorway")), grading.MEDIAN_M)
            dirt = roads.Spec(4.0, "gravel", False, "track")
            self.assertEqual(grading.road_smoothing(dirt), (grading.DIRT_MEDIAN_M, grading.DIRT_SIGMA_MINOR_M))
        with mock.patch.multiple(grading, FOLLOW_ON=True, FOLLOW_LIDAR=False):    # ("on": as before, everywhere)
            self.assertEqual(grading.road_smoothing(spec("primary"), True), (grading.FOLLOW_MEDIAN_M, 12.0))

    @unittest.skipUnless(hasattr(fast._ef, "follow_profile"), "the native module was built before follow_profile")
    def test_lidar_keeps_a_hill_and_not_an_edge(self):
        s = np.arange(0.0, 800.0, grading.PROFILE_STEP)
        crest = 1.5 / (1.0 + ((s - 300.0) / 50.0) ** 2)
        edge = np.where(s > 550.0, 0.8, 0.0)
        with self.lidar():
            how = grading.road_smoothing(spec("tertiary"))
            self.assertEqual(grading.smoothing_reach(how), grading.CLASS_SIGMA_M["tertiary"])
            z = grading.road_profile(crest + edge, grading.PROFILE_STEP, how)
        at = int(300.0 / grading.PROFILE_STEP)
        self.assertGreater(float(z[at]), 1.42)
        bend = np.abs(z[4:] - 2.0 * z[2:-2] + z[:-4]) / (2.0 * grading.PROFILE_STEP) ** 2
        self.assertLess(float(bend.max()), how[4] * 1.05)
        short = grading.smooth_profile(grading.median_profile(crest + edge, grading.PROFILE_STEP, how[0]),
                                       grading.PROFILE_STEP, how[1])
        self.assertGreater(float((np.abs(short[4:] - 2.0 * short[2:-2] + short[:-4])
                                  / (2.0 * grading.PROFILE_STEP) ** 2).max()), how[4])


if __name__ == "__main__":
    unittest.main()
