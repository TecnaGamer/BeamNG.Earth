"""Terrain photo and detail coordinates at the lower edge of a tile."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import farfield
import fast


class SkirtUVTest(unittest.TestCase):
    def setUp(self):
        self.mesh = SimpleNamespace(
            positions=np.array([[0., 0., 2.], [4., 0., 2.], [0., 0., 0.], [4., 0., 1.]]),
            tris=np.array([[0, 2, 1], [1, 2, 3]], dtype=np.int64),
            planar=np.array([[0., 0.], [1., 0.], [0., 0.], [1., 0.]]),
            grid=np.zeros((2, 2)), clipped=False, size=4., skirt=2.)
        self.detail = self.mesh.planar * 2.

    def test_planar_view_is_copied_only_for_a_write(self):
        view = self.mesh.planar.view()
        self.mesh.skirt = 0.
        self.assertIs(farfield._skirt_uvs(self.mesh, view, self.detail)[0], view)
        self.mesh.skirt = 2.
        photo, detail = farfield._skirt_uvs(self.mesh, view, self.detail)
        self.assertFalse(np.shares_memory(photo, view))
        self.assertIs(detail, self.detail)
        np.testing.assert_array_equal(view[:, 1], np.zeros(4))
        np.testing.assert_array_equal(photo[:, 1], [0., 0., .5, .5])
        np.testing.assert_array_equal(detail[:, 1], [0., 0., 1., 1.])

    def test_cut_preserves_gutter_and_distinct_heights(self):
        self.mesh.clipped = True
        photo = np.repeat(.25 + .5 * self.mesh.planar, 2, axis=1)[:, ::2]
        self.assertIs(farfield._skirt_uvs(self.mesh, photo, self.detail)[0], photo)
        np.testing.assert_array_equal(photo, [[.25, .25], [.75, .25], [.25, .5], [.75, .375]])
        np.testing.assert_array_equal(self.detail, [[0., 0.], [2., 0.], [0., 1.], [2., .5]])

    def test_repeated_end_uses_original_detail(self):
        self.mesh.tris = np.vstack([self.mesh.tris, self.mesh.tris])
        farfield._skirt_uvs(self.mesh, self.mesh.planar, self.detail)
        np.testing.assert_array_equal(self.detail[:, 1], [0., 0., 1., 1.])

    def test_bad_index_leaves_both_channels_untouched(self):
        self.mesh.tris[-1, 2] = 4
        photo = self.mesh.planar.copy()
        with self.assertRaisesRegex(IndexError, "index 4 is out of bounds"):
            farfield._skirt_uvs(self.mesh, photo, self.detail)
        np.testing.assert_array_equal(photo, self.mesh.planar)
        np.testing.assert_array_equal(self.detail, self.mesh.planar * 2.)

    def test_wrong_abi(self):
        with patch.object(fast._ef, "SKIRT_UV_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "SKIRT_UV_ABI"):
                farfield._skirt_uvs(self.mesh, self.mesh.planar, self.detail)
