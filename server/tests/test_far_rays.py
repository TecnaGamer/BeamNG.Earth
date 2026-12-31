"""Compare the native miss batch with the old per-key eye calculation on synthetic rings."""
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import farpvs as pv  # noqa: E402
import fast  # noqa: E402


class FarRaysTest(unittest.TestCase):
    def test_reference_bytes_and_strides(self):
        # dev 01cac2f45, two eyes and 6 x 6 blocks, four padding bits per view
        a = np.arange(121, dtype=np.float32).reshape(11, 11) * 2
        a[:, 6] = 270
        a[2:4, :] = 50
        views = np.array([[0., 0., 129.], [-375., 150., 214.]])
        for lo in (a, np.asfortranarray(a), np.repeat(a, 2, axis=1)[:, ::2], a[:, ::-1].copy()[:, ::-1]):
            rings = [(lo, a + 3., -550., -550., 100.)]
            args = rings, views, 47, 2, 25., 1600., 6371000., 6371000. / .87
            bits, = fast._ef.far_pvs(*args, packed=True)
            self.assertEqual(bits.shape, (2, 1, 5))
            self.assertEqual(bits.tobytes().hex(), "f3cf3cf180fbcf3cf380")
            full, = fast._ef.far_pvs(*args)
            np.testing.assert_array_equal(bits[:, 0], np.packbits(full.reshape(2, -1), axis=1))

    def test_miss_positions_and_cache_order(self):
        rings = pv.Rings.__new__(pv.Rings)
        a = np.arange(144, dtype=np.float32).reshape(12, 12) * 3.
        rings.reach = 3000.
        rings.rings = [(a, a + 4., -600., -600., 100.), (a, a + 40., -3000., -3000., 500.)]
        field = pv.Field(3, None, rings)
        keys = [(0, 0), (6, 0), (2, -1), (0, 0), (-6, 0)]
        views, at = [], []
        for i, (ix, iy) in enumerate(keys):
            x, y = ix * pv.VP_STEP, iy * pv.VP_STEP
            g = rings.ground_hi(x, y)
            if g is not None:
                views.append((x, y, g + pv.EYE_CLASSES[1]))
                at.append(i)
        expected = fast._ef.far_pvs(rings.rings, np.array(views), pv.AZIMUTHS, pv.GRAN, pv.D0,
                                    rings.reach * 3., pv.R_OCC, pv.R_TGT, packed=True)
        with patch.object(pv, "VP_CACHE", 3):
            got = field.viewpoints(keys, 1)
        self.assertEqual(at, [0, 2, 3, 4])
        self.assertIsNone(got[1])
        self.assertEqual(field.computed, 4)
        self.assertEqual(list(field.cache), [(0, 0, 1), (2, -1, 1), (-6, 0, 1)])
        for row, i in enumerate(at):
            for bitmap, plane in zip(got[i], expected, strict=True):
                np.testing.assert_array_equal(bitmap, plane[row, 0])
                self.assertIsNone(bitmap.base)
        self.assertIsNot(got[0], got[3])
        self.assertIs(field.viewpoints([(0, 0)], 1)[0], got[3])
        self.assertEqual(list(field.cache)[-1], (0, 0, 1))

    def test_mismatched_build(self):
        with patch.object(fast._ef, "FAR_RAYS_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "FAR_RAYS_ABI"):
                pv.require_rays()
