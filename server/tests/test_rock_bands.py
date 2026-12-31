"""Geographic colour bands and detailed wall paint on the production boundary."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cliffcolors
import dnp
import fast
import sheerrock


class RockBands(unittest.TestCase):
    def setUp(self):
        fast.require_abi("ROCK_BANDS_ABI", 1, "rock mineral bands")

    def test_mixed_precision_and_strides(self):
        for k in range(8):
            lat, lon, z = [np.linspace(-a, a, 20, dtype=np.float32 if k & bit else float)
                           .reshape(5, 4)[::-1, ::2] for a, bit in [(74, 1), (179, 2), (3050, 4)]]
            x, y = lon * 111320., lat * 111320.
            fold = dnp.sin(.019*x + .024*y + .013*z)
            vein = dnp.sin(.034*z + .008*y - .011*x + 1.8*fold)
            patina = dnp.sin(.042*y - .037*x + .017*z + 1.5*vein)
            gain = 1. + .115*fold + .085*vein + .085*patina
            for ref, result in zip((gain, patina, vein), sheerrock.mineral(lat, lon, z), strict=True):
                self.assertEqual((ref.shape, ref.dtype), (result.shape, result.dtype))
                self.assertEqual(ref.tobytes(), result.tobytes())

    def test_chart_seam(self):
        lat = np.array([37., 37., 37.])
        lon = np.array([-102., -102., -102.])
        z = np.full(3, 123.456, np.float32)
        gain, patina, vein = sheerrock.mineral(lat, lon, z)
        weight = np.array([0., .3, 1.])
        rgb = np.tile([315., 165., 199.], (3, 1))
        colors, opacity = fast._ef.rock_paint(lat, lon, z, rgb, weight)
        expected = np.rint(cliffcolors.hold_hue(rgb * gain[:, None])).astype(np.uint8)
        self.assertEqual(colors[:, :3].tobytes(), expected.tobytes())
        self.assertTrue(np.all(colors[:, 3] == 255))
        ref = weight + .49 * (patina + .6 * vein) * weight * (1. - weight)
        self.assertEqual(opacity.tobytes(), ref.tobytes())

    def test_zero_and_interleaved_ties(self):
        a = np.zeros(1)
        colors, opacity = fast._ef.rock_paint(a, a, a, np.array([[1.5, 2.5, 3.5]]), a)
        self.assertEqual(colors.tolist(), [[2, 2, 4, 255]])
        self.assertEqual(opacity.tolist(), [0.])

    def test_broadcast_and_empty(self):
        self.assertEqual(sheerrock.mineral(0., 0., 0.), (1., 0., 0.))
        self.assertEqual(sheerrock.mineral(np.empty((0, 1)), np.zeros(4), 0.)[0].shape, (0, 4))

    def test_inconsistent_arrays(self):
        a = np.ones(2)
        with self.assertRaises(ValueError):
            fast._ef.rock_mineral(a, a, a[:1])
        with self.assertRaises(ValueError):
            fast._ef.rock_paint(a, a, a, np.ones((2, 4)), a)
        with self.assertRaises(ValueError):
            fast._ef.rock_paint(a, a, a, np.ones((2, 3)), a[:1])
