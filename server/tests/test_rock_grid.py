"""Wall triangles, visibility and streaming address compatibility."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast


class RockGridTest(unittest.TestCase):
    def setUp(self):
        fast.require_abi("ROCK_GRID_ABI", 1, "detailed rock grid")
        self.native = fast._ef

    def test_minimum_and_winding(self):
        h = np.zeros((5, 7))
        keep = np.ones((4, 6), bool)
        ids, faces = self.native.rock_grid(h, keep)
        self.assertEqual(ids.tolist(), list(range(35)))
        self.assertEqual(ids.dtype, np.int64)
        self.assertEqual(faces.dtype, np.int32)
        self.assertEqual(faces[:2].tolist(), [[0, 1, 8], [0, 8, 7]])
        keep[0, 0] = False
        self.assertIsNone(self.native.rock_grid(h, keep))

    def test_saddle_precision(self):
        h = np.zeros((5, 7))
        keep = np.ones((4, 6), bool)
        h[0, :2] = 2**24
        h[1, 0] = 1
        self.assertEqual(self.native.rock_grid(h, keep)[1][0].tolist(), [0, 1, 7])
        self.assertEqual(self.native.rock_grid(h.astype(np.float32), keep)[1][0].tolist(), [0, 1, 8])

    def test_visible_corner(self):
        faces = np.array([[0, 1, 2], [2, 3, 1]], np.int32)
        weight = np.array([1., 0., 0., 1.])
        lift = np.array([0., 1., 1., 1.])
        self.assertEqual(self.native.rock_visible(faces, weight, lift).tolist(), [[2, 3, 1]])
        lift[3] = -1
        self.assertEqual(self.native.rock_visible(faces, weight, lift).shape, (0, 3))

    def test_address_survives_writer_flip(self):
        ids = np.array([0, 32, 33*32, 33*33-1], np.int64)
        fade = self.native.rock_fade(ids, np.array([0., 1., 1., 0.]))
        self.assertEqual(fade.dtype, np.float64)
        fade[:, 1] = 1 - fade[:, 1]
        self.assertEqual(self.native.rock_edge_mask(fade.astype(np.float32), 32, 6), 0b01101111)

    def test_invalid_arrays(self):
        with self.assertRaises(ValueError):
            self.native.rock_grid(np.zeros((5, 8)), np.ones((4, 6), bool))
        with self.assertRaises(ValueError):
            self.native.rock_visible(np.array([[0, 1, -1]], np.int32), np.ones(3), np.ones(3))
        with self.assertRaises(ValueError):
            self.native.rock_fade(np.arange(2, dtype=np.int64), np.ones(1))
        with self.assertRaises(ValueError):
            self.native.rock_edge_mask(np.zeros((2, 3), np.float32), 32, 6)
