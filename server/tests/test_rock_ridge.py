"""Wall shading and clearance at the native array boundary."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import sheerrock


class RockRidge(unittest.TestCase):
    def setUp(self):
        fast.require_abi("ROCK_RIDGE_ABI", 1, "wall normals")
        self.ef = fast._ef
        self.ids = np.array([0], dtype=np.int64)
        self.lat = np.array([43.])
        self.halo = np.zeros((6, 6), np.float32)

    def clearance(self, rise):
        return self.ef.rock_clearance(
            self.ids, self.halo, self.halo[2, 2:3], rise,
            np.ones(1), np.array([[0., 0., 1.]]), (sheerrock.SOLID, *sheerrock.RIDGE))

    def test_shared_vertex(self):
        h = np.arange(42, dtype=float).reshape(6, 7)
        west = self.ef.rock_normals(self.ids + 1, self.lat, h[:, :-1].copy(), 2, 17)
        east = self.ef.rock_normals(self.ids, self.lat, h[:, 1:].copy(), 2, 17)
        for a, b in zip(west, east):
            self.assertEqual(a.tobytes(), b.tobytes())
        self.assertLess(west[1][0, 0], 0.)
        self.assertLess(west[1][0, 1], 0.)

    def test_sag_precision(self):
        self.halo[2, 1:4] = [16777216, 8388608, 1]
        self.halo[[1, 3], 2] = 8388608
        _, sag = self.clearance(np.zeros((3, 3)))
        self.assertEqual(sag.dtype, np.float32)
        self.assertEqual(sag[0], 0.)

    def test_broad_crest(self):
        self.halo[2, 0] = -3.
        clearance, sag = self.clearance(np.zeros((3, 3)))
        self.assertEqual(clearance[0], sheerrock.SOLID)
        self.assertEqual(sag[0], 0.)

    def test_missing_sample(self):
        self.halo[2, 1] = np.nan
        self.halo[2, 0] = -3.
        clearance, sag = self.clearance(np.zeros((3, 3)))
        self.assertEqual(clearance[0], 1.)
        self.assertEqual(sag[0], 0.)

    def test_shape_and_index_checks(self):
        with self.assertRaises(ValueError):
            self.clearance(np.zeros((2, 3)))
        with self.assertRaises(ValueError):
            self.ef.rock_normals(self.ids - 1, self.lat, self.halo, 2, 17)
        with self.assertRaises(ValueError):
            self.ef.rock_normals(self.ids, self.lat, self.halo, 3, 17)
