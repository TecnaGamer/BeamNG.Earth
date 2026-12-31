"""Road site sampling and retry policy across the native boundary."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard
npyguard.apply()
import numpy as np
import geotiles
import roadstate


class RoadSites(unittest.TestCase):
    def setUp(self):
        self.ef = roadstate._ef()
        self.assertEqual(self.ef.ROAD_SITES_ABI, 1)

    def test_sample_order(self):
        keys = [(0, 0), (55000, 65536)]
        ys, xs = self.ef.road_site_samples(keys, geotiles.Z, 64.)
        la, lo = np.array([geotiles.centre(*k) for k in keys]).T
        dy = 64. / 111320.
        np.testing.assert_array_equal(ys.reshape(5, 2), [la, la + dy, la - dy, la, la])
        np.testing.assert_array_equal(xs[:6], np.tile(lo, 3))
        self.assertTrue(np.all(xs[6:8] > lo))
        self.assertTrue(np.all(xs[8:] < lo))

    def test_strided_short_cover(self):
        h = np.array([[-7., 990., 1015.6, 1000., 1000.]] * 3).T
        cover = np.array([50., 0., 10.])[::2]
        rows = self.ef.road_site_keys(np.array([0., -1., 2.]), h, 50, 64., True, cover)
        self.assertEqual(rows, [(-1, -1, 1000, True), (-1, 1, 0, True)])

    def test_holes_and_retry(self):
        h = np.full((5, 2), 1000.)
        h[-1, 0] = np.inf
        for complete in (True, False):
            rows = self.ef.road_site_keys(np.zeros(2), h, 50, 64., complete, None)
            self.assertEqual(rows, [(40, 0, 0, False), (40, 0, 0, complete)])

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            self.ef.road_site_keys(np.zeros(1), np.zeros((4, 1)), 50, 64., True, None)
        with self.assertRaises(ValueError):
            self.ef.road_site_samples([(0, 0)], 64, 64.)
