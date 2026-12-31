"""Regression cases for the wall mesh fields on masked terrain."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import sheerrock


class WallFieldTest(unittest.TestCase):
    def test_border_depth_keeps_source_precision(self):
        for dtype in (np.float32, np.float64):
            sag = np.array([40., 1.], dtype)
            up = np.full(2, .9)
            _, lift = sheerrock._skin(np.zeros(2), up, up, np.ones(2), sag, np.zeros(2))
            expected = -(sheerrock.DIVE + np.minimum(.125 * sag, sheerrock.DIVE_SAG))
            np.testing.assert_array_equal(lift, expected.astype(np.float64))

    def test_hole_on_transposed_mask(self):
        mask = np.ones((20, 20), bool)
        mask[8, 10] = False
        steps = sheerrock._edge_field(mask.T)
        self.assertEqual(steps.dtype, np.uint8)
        np.testing.assert_array_equal(steps[6, :10], [4, 3, 2, 1, 0, 0, 1, 2, 3, 4])

    def test_scalar_and_vector_clearance(self):
        value = sheerrock._offset(.1, 10.)
        self.assertIsInstance(value, np.float64)
        self.assertEqual(value, sheerrock.MAX_OFFSET)
        np.testing.assert_array_equal(sheerrock._offset(np.array([.1, 1.]), 10.), [value, 0.])
        self.assertEqual(sheerrock._coverage(0, 1.), 0.)

    def test_foot_ramp_across_crest(self):
        up = np.full(3, .9)
        opacity, lift = sheerrock._skin(np.array([0, 0, 1]), up, up, np.ones(3),
                                         np.zeros(3), np.array([0., 1., 1.]))
        np.testing.assert_array_equal(opacity, [1., 0., 1.])
        np.testing.assert_array_equal(lift, [-sheerrock.DIVE, 0., sheerrock.FOOT_LIFT])

    def test_reject_truncated_halo(self):
        with self.assertRaisesRegex(ValueError, "halo"):
            sheerrock._foot(np.ones((30, 30), bool), np.zeros((32, 32)), np.ones(29))

    def test_older_extension(self):
        with patch.object(fast._ef, "WALL_FIELD_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "WALL_FIELD_ABI"):
                sheerrock._edge_field(np.zeros((32, 32), bool))
