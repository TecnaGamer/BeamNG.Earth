"""Regression cases for wall detection on the detailed and probe grids."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import sheerrock


class RockMaskTest(unittest.TestCase):
    def test_rotated_float_grid_and_missing_corner(self):
        for dtype in (np.float32, np.float64):
            h = np.array([[0., 3., np.nan], [4., 7., 9.]], dtype=dtype)
            actual = sheerrock._rise_squared(h[:, ::-1])
            self.assertEqual(actual.dtype, dtype)
            np.testing.assert_array_equal(actual, [[np.nan, 25.]])

    def test_support_at_two_cells_is_inclusive(self):
        native = sheerrock._rock_native()
        rise = np.zeros((25, 25))
        rise[12, 12] = 4.

        def detected():
            return native.rock_footprint(rise, 1., (1, 6, 1), None)[1, 1]

        rise[12, 15] = 4.
        self.assertFalse(detected())
        rise[12, 14] = 1.15 * 1.15
        self.assertTrue(detected())

    def test_no_core_on_missing_or_subthreshold_heights(self):
        native = sheerrock._rock_native()
        for value in (np.nan, np.inf, np.nextafter(1.35 * 1.35, 0.)):
            result = native.rock_footprint(np.full((54, 54), value), 1., (1, 6, 1), None)
            self.assertEqual(result.shape, (32, 32))
            self.assertFalse(result.any())

    def test_reject_transposed_mask_shape(self):
        with self.assertRaisesRegex(ValueError, "matching"):
            sheerrock._apron(np.ones((34, 40), bool), np.ones((40, 34)))

    def test_older_extension(self):
        with patch.object(fast._ef, "ROCK_MASK_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "ROCK_MASK_ABI"):
                sheerrock._rise_squared(np.zeros((2, 2)))
