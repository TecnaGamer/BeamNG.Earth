"""Shared cliff tint and projected vertex colours."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cliffcolors
import fast


class CliffTone(unittest.TestCase):
    def setUp(self):
        fast.require_abi("CLIFF_TONE_ABI", 1, "cliff mineral tint")

    def test_mineral_precision(self):
        for dtype in (np.float32, np.float64, np.uint8):
            rgb = np.array([[151, 151, 151], [199, 7, 5], [0, 0, 0], [101, 112, 50]], dtype)[::-1]
            light = np.maximum((rgb[:, 0] + rgb[:, 1] + rgb[:, 2]) / 3., 1.)
            expected = rgb * (207. * np.sqrt(light / 151.) / light)[:, None]
            expected *= (230. / np.maximum(expected.max(axis=1), 230.))[:, None]
            result = cliffcolors.rock_tint(rgb)
            self.assertEqual(result.dtype, expected.dtype)
            self.assertEqual(result.tobytes(), expected.tobytes())

    def test_hue_and_strides(self):
        rgb = np.array([[510., 254., 20.], [2., 3., 4.]])
        self.assertEqual(cliffcolors.hold_hue(rgb[:, ::-1]).tolist(), [[10., 127., 255.], [4., 3., 2.]])
        self.assertEqual(cliffcolors.rock_tint(rgb[:0]).shape, (0, 3))

    def test_bands_and_half_ties(self):
        photo = np.array([[.5, 1.5, 2.5], [1., 2., 3.]])
        target = np.array([[100., 80., 60.], [255., 128., 32.]])
        colors, fade = fast._ef.cliff_tone(photo, target, np.array([0., 1.]), np.full(2, 2.), 1.6)
        self.assertEqual(colors.tolist(), [[0., 2., 2., 255.], [159., 80., 20., 255.]])
        self.assertEqual(fade.tolist(), [[0., .5], [.5, .5]])

    def test_cut_fade_uses_original_weight(self):
        up = np.array([.31, .45, .59, .99])
        weight = np.full(4, .5)
        photo = np.zeros((4, 3))
        colors, fade = fast._ef.cliff_tone(photo, np.full((4, 3), 100.), weight, up, None)
        self.assertEqual(colors[:, 0].tolist(), [50., 25., 6., 6.])
        self.assertEqual(fade.tolist(), [[.25, .5]] * 4)

    def test_bad_shapes(self):
        rgb = np.zeros((4, 3))
        with self.assertRaises(ValueError):
            fast._ef.cliff_tone(rgb, rgb, np.zeros(3), np.ones(4), None)
        with self.assertRaises(ValueError):
            cliffcolors.rock_tint(rgb[:, :2])

    def test_wrong_abi(self):
        with patch.object(fast._ef, "CLIFF_TONE_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                cliffcolors.rock_tint(np.ones((2, 3)))

    def test_single_precision_lip_before_rounding(self):
        up = np.array([.45], np.float32)
        photo = np.zeros((1, 3))
        target = np.full((1, 3), 101.)
        gain = np.clip((.59 - up) / .28, .12, 1.)
        colors, _ = fast._ef.cliff_tone(photo, target, np.ones(1), up.astype(float), None, True, True)
        np.testing.assert_array_equal(colors[:, :3], np.rint(gain[:, None] * target))
        self.assertEqual(colors[0, 0], 50.)
