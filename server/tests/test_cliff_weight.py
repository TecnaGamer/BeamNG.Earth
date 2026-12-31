"""Weights on the source lattice of a simplified distant cliff."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import farcliffs
import fast


class CliffWeight(unittest.TestCase):
    def setUp(self):
        fast.require_abi("CLIFF_WEIGHT_ABI", 2, "distant cliff weights")

    def test_shared_edge_and_strided_normals(self):
        xy = np.array([[0., .5], [.5, .5], [1., .5]])
        field = np.zeros((5, 5), np.float32)
        source = np.array([[.72, 0.], [.72, 0.], [.72, 0.]])
        tile = SimpleNamespace(planar=xy[::-1], grid=field, size=44.)
        out = farcliffs._wall_weight(tile, 11., source[:, 0])
        self.assertEqual(out.dtype, np.float64)
        self.assertEqual(out[0], out[2])
        self.assertGreater(out[0], 0.)
        self.assertEqual(out[1], 0.)

    def test_nearest_even_on_full_grid(self):
        xy = np.array([[.125, .375], [.875, .625], [0., 1.]])
        mask, radius, sigma = fast._ef.cliff_apron(xy, np.array([.1, .2, .38]), (5, 5), 8.8)
        self.assertEqual(radius, 2)
        self.assertEqual(sigma, 12. / 8.8)
        self.assertEqual(np.argwhere(mask).tolist(), [[2, 0], [2, 4]])

    def test_ledge_ramp_precision(self):
        xy = np.array([[0., 0.], [1., 1.]])
        up = np.array([.4, .99])
        for dtype in (np.float32, np.float64):
            rise = np.full((3, 3), 13., dtype=dtype)
            rise[0, 0] = 9.
            expected = (0.61 - 2. / np.sqrt(4. + rise[:1, 0])) / 0.11
            weights = fast._ef.cliff_ledge_weights(xy, up, 2., rise)
            self.assertEqual(weights.tolist(), [float(expected[0]), 0.])
            rise[0, 1] = 11.
            self.assertIsNone(fast._ef.cliff_ledge_weights(xy, up, 2., rise))

    def test_steep_fold_and_missing_corner(self):
        grid = np.zeros((9, 9), np.float32)
        grid[:, 4] = 10.
        grid[1, 4] = np.nan
        tile = SimpleNamespace(planar=np.array([[.5, 0.], [.5, .5], [1., 1.]]), grid=grid)
        out = farcliffs._ledge_weight(tile, 4., np.full(3, .46))
        self.assertTrue(np.isnan(out[0]))
        self.assertEqual(out[1:].tolist(), [1., 0.])

    def test_invalid_grid_and_coordinates(self):
        xy = np.array([[0., 2.]])
        up = np.array([.3])
        with self.assertRaises(IndexError):
            fast._ef.cliff_apron(xy, up, (5, 5), 4.)
        with self.assertRaises(ValueError):
            fast._ef.cliff_wall_weights(xy, up, 32., np.zeros((3, 4), np.float32))
        with self.assertRaises(ValueError):
            fast._ef.cliff_ledge_weights(xy, up[:0], 2., np.zeros((3, 3)))

    def test_wrong_abi(self):
        with patch.object(fast._ef, "CLIFF_WEIGHT_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                farcliffs._wall_weight(None, 4., None)

    def test_single_precision_wall_fade(self):
        xy = np.array([[0., .5], [1., .5]], np.float32)
        tile = SimpleNamespace(planar=xy, grid=np.zeros((5, 5), np.float32), size=44.)
        up = np.array([.72, .83], np.float32)
        wall = np.clip((.89 - up) / .39, 0., 1.)
        expected = wall * np.clip((.99 - up) / .22, 0., 1.)
        result = farcliffs._wall_weight(tile, 11., up)
        self.assertEqual(result.dtype, np.float32)
        self.assertEqual(result.tobytes(), expected.tobytes())
