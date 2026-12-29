"""rockface.py: steep ground in the far tiles' photos drawn as rock."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import geodesy  # noqa: E402
import rockface  # noqa: E402


class RockFaceTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(46.59, 7.91, 0.0)

    def test_block_axes_follow_the_active_photo_source(self):
        from unittest.mock import patch
        import genground
        for enabled in (True, False):
            with patch.object(genground, "ON", enabled):
                got = rockface.block_axes(-512.5, -513., 1024)
                expected = rockface.block_axes(-512.5, -513., 1024, enabled)
                for axis, reference in zip(got, expected):
                    np.testing.assert_array_equal(axis, reference)

    def test_shifted_block_and_mesh_paint_the_same_cliff(self):
        def hills(x, y):
            return x + ((x + y[:, None]) % 48) * 0.5

        rgb = np.full((128, 128, 3), (60, 140, 50), np.uint8)
        for step in (2, 4, 8):
            axis = np.arange(0, 129, step)
            mesh = hills(axis, axis)
            grid = rockface.tile_grid(mesh, 128, True)
            self.assertTrue(np.shares_memory(mesh, grid))
            self.assertIs(rockface.tile_grid(mesh, 128, False), mesh)
            far = rockface.rock(rgb, self.frame, 0, 0, 128, grid, 0, 0, 128 / (len(grid) - 1))
            self.assertFalse(np.array_equal(far, rgb))
            for origin in (-512.5, -385.0, -0.5):
                xs, ys, spacing = rockface.block_axes(origin, origin, 1024, True)
                self.assertLessEqual(xs[0], origin)
                self.assertGreaterEqual(xs[-1], origin + 1024)
                near = rockface.rock(rgb, self.frame, 0, 0, 128, hills(xs, ys), xs[0], ys[0], spacing)
                np.testing.assert_array_equal(near, far)

    def test_gutter_preserves_a_uniform_slope_at_the_edge(self):
        rgb = np.full((256, 256, 3), (60, 140, 50), np.uint8)
        sq = (-8., -8., 144.)
        tile = np.tile(np.arange(17) * 10., (17, 1))
        wider = np.tile(np.arange(-1, 18) * 10., (19, 1))
        near = rockface.rock(rgb, self.frame, *sq, wider, -8., -8., 8.)
        far = rockface.tile_rock(rgb, self.frame, sq, tile, 0., 0., 128., True)
        np.testing.assert_array_equal(near, far)
        old = rockface.tile_rock(rgb, self.frame, sq, tile, 0., 0., 128., False)
        self.assertFalse(np.array_equal(near[:, 14], old[:, 14]))

    def test_plain_photo_and_coarse_tiles(self):
        xs, ys, step = rockface.block_axes(-512.5, -513., 1024, False)
        self.assertEqual((len(xs), xs[0], ys[-1], step), (65, -512.5, 511., 16.))
        for n in (9, 24, 26):
            grid = np.zeros((n, n))
            self.assertIs(rockface.tile_grid(grid, 128, True), grid)

    def test_flat_ground_unchanged(self):
        rgb = np.full((64, 64, 3), (60, 140, 50), np.uint8)
        U = np.zeros((9, 9), np.float32)
        out = rockface.rock(rgb, self.frame, 0.0, 0.0, 256.0, U, 0.0, 0.0, 32.0)
        self.assertIs(out, rgb)

    def test_cliff_turns_to_rock_and_varies(self):
        """A wall in the middle of the tile: its texels lose the photo's green, the flat parts keep it."""
        rgb = np.full((128, 128, 3), (60, 140, 50), np.uint8)
        x = np.arange(9) * 32.0
        U = np.tile(np.where(x < 112, 0.0, 300.0), (9, 1)).astype(np.float32)      # a 300 m step at x ~ 128
        U[:, 4] = 150.0
        out = rockface.rock(rgb, self.frame, 0.0, 0.0, 256.0, U, 0.0, 0.0, 32.0)
        wall = out[:, 60:68].reshape(-1, 3).astype(int)
        flat = out[:, 5:10].reshape(-1, 3).astype(int)
        self.assertTrue((flat == (60, 140, 50)).all())
        self.assertLess(np.mean(wall[:, 1] - wall[:, 0]), 40, "the wall's green mostly gone")
        self.assertGreater(wall.std(), 0.0, "not one flat colour")

    def test_deterministic_and_smooth(self):
        """The same wall gives the same rock every time, varied but without texel-to-texel jumps."""
        rgb = np.full((64, 64, 3), (60, 140, 50), np.uint8)
        U = np.tile(np.linspace(0.0, 400.0, 9), (9, 1))
        a = rockface.rock(rgb, self.frame, 0.0, 0.0, 256.0, U, 0.0, 0.0, 32.0)
        b = rockface.rock(rgb, self.frame, 0.0, 0.0, 256.0, U, 0.0, 0.0, 32.0)
        np.testing.assert_array_equal(a, b)
        self.assertGreater(np.abs(np.diff(a.astype(int), axis=1)).max(), 0, "the noise varies")
        self.assertLess(np.abs(np.diff(a.astype(int), axis=1)).mean(), 20, "and is smooth")


if __name__ == "__main__":
    unittest.main()
