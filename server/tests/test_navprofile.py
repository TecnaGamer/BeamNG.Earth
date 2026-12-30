"""Graph speeds and bridge heights at the same boundaries as the road planner."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import navgraph


class NavigationProfileTest(unittest.TestCase):
    def test_height_uses_first_tie_and_limited_end_reach(self):
        line = np.array([[0., 0.], [4., 0.], [0., 0.]])
        z = np.array([0., 4., 20.])
        parts = [(line, z, 1.2), (line, z + 50.)]
        self.assertEqual(navgraph._part_z(parts, 2., 1., 1.5), 2.)
        self.assertIsNone(navgraph._part_z(parts, 2., 1.5, 1.5))
        self.assertEqual(navgraph._part_z(parts, -1.5, 3., 8., 1.5), 0.)
        self.assertIsNone(navgraph._part_z(parts, np.nextafter(-1.5, -np.inf), 3., 8., 1.5))

    def test_single_continuous_floor(self):
        xy = np.array([[0., 0.], [5., 0.]])
        z = np.array([2., 3.])
        parts = [(xy, z), (xy + [6., 0.], z)]
        self.assertFalse(navgraph._open_floor(parts, [(1., 0.), (9., 0.)]))
        self.assertTrue(navgraph._open_floor(parts, [(7., 0.), (9., 0.)]))

    def test_braking_and_reversal(self):
        xy = np.array([[0., 0.], [10., 0.], [0., 0.]])
        low = 10. / 3.6
        approach = np.sqrt(low * low + 50.)
        np.testing.assert_array_equal(navgraph._speed_profile(xy, 6., False), [approach, low, approach])
        np.testing.assert_array_equal(navgraph._speed_profile(xy, 6., True, 2.), [2., 2., 2.])
