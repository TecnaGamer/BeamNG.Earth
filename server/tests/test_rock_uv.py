"""Check the rock mesh index and texture coordinate boundary."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import sheerrock


class RockChartTest(unittest.TestCase):
    def test_height_product_keeps_source_precision(self):
        pos = np.array([[0., 0., 0.], [1., 0., 2.], [0., 1., 0.]])
        tris = np.array([[0, 1, 2]], np.int32)
        a = np.zeros(3)
        for dtype, expected in [(np.float32, "0x1.e254ef61512eap-4"),
                                (np.float64, "0x1.e254f07a2f896p-4")]:
            z = np.array([123., 20., 3.], dtype)
            _, _, uv = sheerrock.chart(pos, tris, pos * 0, a, a, z, pos * 0)
            self.assertEqual(float(uv[0, 0]).hex(), expected)

    def test_sparse_strided_ids(self):
        ids = np.array([8, 97, 8, 90000000, 5], np.int32)[::-1]
        used, inverse = sheerrock._compact(ids)
        self.assertEqual(used.dtype, np.int64)
        self.assertEqual(inverse.dtype, np.int32)
        np.testing.assert_array_equal(used, [5, 8, 97, 90000000])
        np.testing.assert_array_equal(used[inverse], ids)

    def test_invalid_ids(self):
        with self.assertRaises(IndexError):
            sheerrock._compact(np.array([], np.int64))
        with self.assertRaises(ValueError):
            sheerrock._compact(np.array([2, -1]))

    def test_displaced_faces_share_whole_repeat_origin(self):
        native = sheerrock._chart_native()
        corners = np.array([[0, 1, 2], [1, 2, 3]], np.int64)
        axes = np.zeros(2, bool)
        normals = np.zeros((4, 3))
        coord = np.full(4, 35.)
        delta = np.zeros_like(normals)
        delta[3, 2] = 6.
        used, tris, uv = native.rock_chart(corners, axes, normals, coord, coord, coord,
                                            delta, sheerrock.REPEAT)
        np.testing.assert_array_equal(used, np.arange(4))
        np.testing.assert_array_equal(tris, corners)
        np.testing.assert_array_equal(uv[0], uv[2])
        self.assertGreater(uv[3, 1], uv[2, 1])
        self.assertTrue(np.all(np.floor(uv.min(axis=0)) == 0))

    def test_reject_mismatched_vertex_arrays(self):
        pos = np.zeros((3, 3))
        q = np.zeros(3)
        with self.assertRaisesRegex(ValueError, "vertex"):
            sheerrock._chart_native().rock_chart(np.array([[0, 1, 2]], np.int64),
                                                   np.zeros(1, bool), pos, q, q, q[:2], pos, 168.)

    def test_older_extension(self):
        with patch.object(fast._ef, "ROCK_UV_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "ROCK_UV_ABI"):
                sheerrock._compact(np.array([0]))
