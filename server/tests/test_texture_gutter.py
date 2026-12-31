"""Terrain texture sampling and encoded UV0 share one wrap border."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import imagery  # noqa: E402


class TextureGutterTest(unittest.TestCase):
    def test_incomplete_install(self):
        native = imagery.fast._ef
        exports = dict(TEXTURE_GUTTER_ABI=1, texture_gutter=native.texture_gutter,
                       gutter_square=native.gutter_square, gutter_uv=native.gutter_uv,
                       VERSION=native.VERSION, ROAD_SWAP_SNAPSHOT_VERSION=2, road_swap_snapshot=lambda: None)
        for key in ("TEXTURE_GUTTER_ABI", "texture_gutter", "gutter_square", "gutter_uv"):
            with self.subTest(key=key), patch.object(imagery.fast, "_ef", SimpleNamespace(**{**exports, key: None})):
                with self.assertRaises(imagery.fast.NativeMissing):
                    imagery.require_texture_gutter()

    def test_real_bounds(self):
        for px in (31, 32, 63, 64, 127, 128, 255, 256, 512, 4096):
            g = max(1, min(8, px // 32))
            self.assertEqual(imagery.gutter_px(px), g)
            t = 512. / (px - 2 * g)
            self.assertEqual(imagery.gutter_square(-128., 17., 512., px),
                             (-128. - g * t, 17. - g * t, px * t))

    def test_uv_order(self):
        a = np.linspace(-.25, 1.125, 24).reshape(6, 4)
        a.flags.writeable = False
        for coords in (a, a.T, a[::-2, 1::2], np.broadcast_to(a, (3, 6, 4)), a[:0], a.astype(np.float32)):
            b = imagery.gutter_uv(coords, 255)
            want = (7 + np.asarray(coords, np.float64) * 241) / 255
            self.assertEqual((b.shape, b.strides, b.dtype), (want.shape, want.strides, want.dtype))
            self.assertEqual(b.tobytes(), want.tobytes())
            self.assertFalse(np.shares_memory(coords, b))

    def test_scalar_and_errors(self):
        self.assertIsInstance(imagery.gutter_uv(.3, 256), np.float64)
        with np.errstate(divide="raise"), self.assertRaises(FloatingPointError):
            imagery.gutter_uv(.3, 0)
        with self.assertRaisesRegex(ZeroDivisionError, "^division by zero$"):
            imagery.gutter_square(0, 0, 1, 2)
        with self.assertRaisesRegex(ZeroDivisionError, "^float division by zero$"):
            imagery.gutter_square(0., 0., 1., 2)

    def test_reject_mismatched_buffers(self):
        out = np.full((2, 3), -1.)
        with self.assertRaises(ValueError):
            imagery.fast._ef.gutter_uv(np.ones((3, 2)), 256, out)
        self.assertTrue((out == -1.).all())
