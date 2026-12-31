"""Packed terrain and rock channel order and validation."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast


class CliffJoin(unittest.TestCase):
    def setUp(self):
        fast.require_abi("CLIFF_JOIN_ABI", 1, "projected cliff assembly")
        self.p = np.arange(12.).reshape(4, 3)
        self.n = -self.p
        self.uv = tuple(np.full((4, 2), float(i)) for i in range(3))
        self.ground = np.array([0, 2, 3], np.int64), np.array([2, 1, 0], np.int32)
        self.rock = (np.array([1, 2, 3], np.int64), np.array([0, 0, 1, 2], np.int64),
                     np.array([[0, 2, 3], [2, 1, 3]], np.int32), np.arange(8.).reshape(4, 2),
                     np.arange(6.).reshape(3, 2), np.arange(12, dtype=np.uint8).reshape(3, 4))

    def assemble(self):
        return fast._ef.cliff_join(self.p, self.n, self.uv, self.ground, self.rock)

    def test_duplicate_chart_corners(self):
        p, n, tris, uv, detail, tangent, colors, materials = self.assemble()
        np.testing.assert_array_equal(p, self.p[[0, 2, 3, 1, 1, 2, 3]])
        np.testing.assert_array_equal(n, -p)
        np.testing.assert_array_equal(tris, [[2, 1, 0], [3, 5, 6], [5, 4, 6]])
        np.testing.assert_array_equal(materials, [0, 1, 1])
        np.testing.assert_array_equal(uv[3:], self.rock[3])
        np.testing.assert_array_equal(tangent[3:], uv[3:])
        np.testing.assert_array_equal(detail[3:], self.rock[4][[0, 0, 1, 2]])
        np.testing.assert_array_equal(colors[3:], self.rock[5][[0, 0, 1, 2]])
        self.assertTrue((colors[:3] == 255).all())
        self.assertTrue((uv[:3] == 0).all() and (detail[:3] == 1).all() and (tangent[:3] == 2).all())

    def test_precision_and_ownership(self):
        for dtype in (np.float32, np.float64):
            self.n = (-self.p).astype(dtype)
            p, n, tris, *_, materials = self.assemble()
            self.assertEqual((n.dtype, tris.dtype, materials.dtype), (dtype, np.int32, np.int64))
            self.assertFalse(np.shares_memory(n, self.n))
            self.assertFalse(np.shares_memory(p, self.p))

    def test_incomplete_ground_face(self):
        self.ground = self.ground[0], self.ground[1][:2]
        with self.assertRaises(ValueError):
            self.assemble()

    def test_out_of_range_compact_id(self):
        for ids in (self.rock[0], self.rock[1], self.ground[0], self.ground[1]):
            old = ids[0]
            for value in (-1, 7):
                ids[0] = value
                with self.assertRaises(ValueError):
                    self.assemble()
            ids[0] = old

    def test_inconsistent_channels(self):
        self.uv = self.uv[0][:3], *self.uv[1:]
        with self.assertRaises(ValueError):
            self.assemble()
