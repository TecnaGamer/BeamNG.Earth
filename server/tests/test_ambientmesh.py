"""Synthetic vehicle panels. These checks need no game installation."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # (server/: fast)
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientstock as stock


class AmbientGeometry(unittest.TestCase):
    def test_merged_cell_cannot_reverse_a_panel(self):
        xyz = np.array([[-.1, -.35, -.35], [-.25, .15, -.1], [-.15, -.2, -.25],
                        [-.1, -.3, -.2], [.25, .35, .1], [-.2, -.3, .1]])
        points, keep = stock.simplify(np.asfortranarray(xyz), .26)
        np.testing.assert_array_equal(keep, [True, True])
        np.testing.assert_array_equal(points, xyz)

    def test_half_steps_and_collapsed_faces(self):
        xyz = np.array([[-.125, 0., 0.], [.125, 0., 0.], [.375, 0., 0.]], np.float32)
        points, keep = stock.simplify(xyz, .25)
        self.assertEqual(points.dtype, np.float64)
        np.testing.assert_array_equal(points, [[0., 0., 0.], [0., 0., 0.], [.375, 0., 0.]])
        np.testing.assert_array_equal(keep, [False])
        original, near = stock.simplify(xyz, None)
        self.assertIs(original, xyz)
        np.testing.assert_array_equal(near, [True])

    def test_signed_zero_uv_and_normal_seams(self):
        xyz = np.zeros((6, 3))
        xyz[1, 0] = -0.
        normals = np.zeros_like(xyz)
        normals[2, 2] = -1.
        uv = np.zeros((6, 2))
        uv[4, 0] = 1.
        mesh = stock.detail([('glass', xyz, normals, uv)], ['glass'], None, {'glass'})
        np.testing.assert_array_equal(mesh['tris'], [[0, 3, 2], [0, 1, 0]])
        self.assertEqual(mesh['tris'].dtype, np.int64)
        self.assertEqual(mesh['positions'].dtype, np.float32)
        self.assertTrue(np.signbit(mesh['positions'][3, 0]))
        self.assertEqual(mesh['normals'][2, 2], -1.)
        self.assertEqual(mesh['uvs'][1, 0], 1.)

    def test_materials_follow_retained_faces(self):
        tri = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        uv = np.zeros((3, 2))
        pieces = [('glass', np.zeros_like(tri), np.full_like(tri, np.nan), uv),
                  ('brake', tri, np.ones_like(tri), uv)]
        names = ['glass', 'bne_auto_tail']
        with self.assertRaisesRegex(ValueError, 'invalid UV or normal'):
            stock.detail(pieces, names, None, {'glass'})
        mesh = stock.detail(pieces, names, .105, {'glass'})
        np.testing.assert_array_equal(mesh['tri_materials'], [1])
        self.assertEqual(mesh['tri_materials'].dtype, np.int32)
        with self.assertRaisesRegex(ValueError, 'empty stock LOD'):
            stock.detail(pieces[:1], names, .26, {'glass'})
        tri[0, 0] = np.inf
        with self.assertRaisesRegex(ValueError, 'stock vertex outside'):
            stock.detail(pieces, names, .26, {'glass'})
