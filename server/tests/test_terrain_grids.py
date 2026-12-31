"""Seams and rounding at the near and far terrain boundary."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import numpy as np  # noqa: E402

import heightmap as hm  # noqa: E402


class TerrainGridsTest(unittest.TestCase):
    def test_west_and_south_of_origin(self):
        for s in (1., 2.):
            n, stride = int(1024 / s), int(128 / s)
            with patch.object(hm, "SQUARE", s), patch.object(hm, "CHUNK", stride):
                x, y = hm.sample_coords(-128, 0, n)
                self.assertEqual(x[stride:].tobytes(), y[:-stride].tobytes())
                self.assertEqual((x[0], y[0]), (-640., -512.))
                entries = hm.block_chunks(-128, 0, n)
                self.assertEqual((entries[0], entries[8], entries[-1]),
                                 ((0, 0, (-5, -4)), (0, 1, (-5, -3)), (7, 7, (2, 3))))
                self.assertIsNone(hm.block_chunks(-s, 0, n))
                with self.assertRaisesRegex(ValueError, "block centre 0.5 is not on"):
                    hm.block_chunks(0, 0.5, n)
        self.assertEqual(hm.lattice_coords(1, 0).strides, (0,))

    def test_survey_and_block_limits(self):
        q = 1 / 1024
        self.assertEqual(hm.choose_q(46.), 2 * q)
        edge = 65534 * q - 16
        self.assertEqual(hm.block_q(edge), q)
        self.assertEqual(hm.block_q(np.nextafter(edge, np.inf)), 2 * q)
        self.assertIs(type(hm.block_q(10, (1, 2))), int)
        with self.assertRaises(IndexError):
            hm.choose_q(10, ())

    def test_far_tile_signed_half_steps(self):
        q = 1 / 256
        u = np.array([[-2.5, -1.5, -.5, .5, 1.5, 2.5, 65536.5]]) * q
        expected = np.array([[-2., -2., -0., 0., 2., 2., 65536.]])
        for view in (lambda x: x, lambda x: x[:, ::-1]):
            a = view(u)
            a.flags.writeable = False
            self.assertEqual(hm.quantise(a, q).tobytes(), view(expected).tobytes())
            self.assertEqual(hm.quantise(a, q, metres=True).tobytes(), (view(expected) * q).tobytes())

    def test_stored_grid_layout_and_scalar(self):
        a = np.array([[0, 256, 512], [1024, 4096, 65535]], np.uint16).T
        z = hm.heights(a, -8., 256.)
        self.assertEqual(z.strides, (8, 24))
        np.testing.assert_array_equal(z, [[-8., -4.], [-7., 8.], [-6., 248. - 1 / 256]])
        self.assertIs(type(hm.heights(a[0, 0], -8., 256.)), np.float64)
        self.assertEqual(hm.heights(a[::-1, ::2], -8., 256.).tobytes(), z[::-1, ::2].tobytes())

    def test_broadcast_and_unaligned(self):
        a = np.broadcast_to(np.array([-.5, 1.5, 2.5]), (2, 3))
        rounded = hm.quantise(a, 1.)
        self.assertEqual(rounded.strides, (24, 8))
        self.assertEqual(rounded.tobytes(), np.array([[-0., 2., 2.]] * 2).tobytes())
        for dtype in (np.float64, np.uint16):
            x = np.ndarray((2, 3), dtype=dtype, buffer=bytearray(49), offset=1)
            x[:] = [[0, 1, 2], [3, 4, 5]]
            self.assertFalse(x.flags.aligned)
            np.testing.assert_array_equal(hm.quantise(x, 1.), x)
            np.testing.assert_array_equal(hm.heights(x, 0., 65536.), x)
