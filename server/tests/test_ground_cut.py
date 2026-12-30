"""earthfast.cut_ground: a far tile cut from its squares row by row gives what sampling every texel by itself gave."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fast


def by_texel(tiles, nx, ny, side, px, x0, y0, size, west, north, spacing):
    """The formula, a texel at a time: two taps along x in the two source rows, then the rows."""
    whole = np.concatenate([np.concatenate(tiles[j * nx:(j + 1) * nx], 1) for j in range(ny - 1, -1, -1)]).astype(float)
    h, w = whole.shape[:2]
    texel, out = size / px, np.empty((px, px, 3), np.uint8)
    for r in range(px):
        v = min(max((north - (y0 + size - (r + 0.5) * texel)) / spacing - 0.5, 0.0), h - 1.0)
        a, fy = int(v), v - int(v)
        b = min(a + 1, h - 1)
        for c in range(px):
            u = min(max((x0 + (c + 0.5) * texel - west) / spacing - 0.5, 0.0), w - 1.0)
            i, fx = int(u), u - int(u)
            k = min(i + 1, w - 1)
            top = whole[a, i] * (1.0 - fx) + whole[a, k] * fx
            bot = whole[b, i] * (1.0 - fx) + whole[b, k] * fx
            out[r, c] = np.rint(top * (1.0 - fy) + bot * fy)
    return out


class GroundCut(unittest.TestCase):
    def test_same_bytes(self):
        rng = np.random.default_rng(7)
        side, spacing = 16, 2.0
        for nx, ny, px, x0, y0, size in (
                (1, 1, 16, 0.0, 0.0, 32.0),             # its own square, texel for texel
                (2, 2, 24, 20.0, 20.0, 24.0),           # across the squares' borders, finer than they are
                (3, 2, 20, 3.7, 1.3, 60.0),             # coarser: source rows left out
                (2, 3, 40, -9.0, -9.0, 80.0),           # past the edges: the border rows and columns again
                (2, 2, 7, 11.1, 40.3, 5.0)):            # several texel rows in one source row
            tiles = [rng.integers(0, 256, (side, side, 3), dtype=np.uint8) for _ in range(nx * ny)]
            crowns = [rng.integers(0, 256, (side, side, 3), dtype=np.uint8) for _ in range(nx * ny)]
            at = (nx, ny, side, px, x0, y0, size, 0.0, ny * side * spacing, spacing)
            with self.subTest(at=at):
                ground, canopy = fast._ef.cut_ground(list(zip(tiles, crowns)), *at)
                np.testing.assert_array_equal(ground, by_texel(tiles, *at))
                np.testing.assert_array_equal(canopy, by_texel(crowns, *at))
                ground, canopy = fast._ef.cut_ground([(tiles[0], None)] + list(zip(tiles, crowns))[1:], *at)
                self.assertIsNone(canopy)
                np.testing.assert_array_equal(ground, by_texel(tiles, *at))

    def test_squares_in_any_memory_layout(self):
        """Squares that are a cut of a larger picture, upside down or in Fortran order: their pixels, not their bytes."""
        rng = np.random.default_rng(11)
        side, spacing = 16, 2.0
        whole = rng.integers(0, 256, (3 * side, 3 * side, 4), dtype=np.uint8)
        tiles = [whole[5:5 + side, 3:3 + side, :3], whole[2 * side - 1:side - 1:-1, side:2 * side, 2::-1],
                 np.asfortranarray(whole[:side, -side:, 1:]), np.ascontiguousarray(whole[-side:, :side, :3])]
        self.assertEqual([t.flags.c_contiguous for t in tiles], [False, False, False, True])
        at = (2, 2, side, 24, 20.0, 20.0, 24.0, 0.0, 2 * side * spacing, spacing)
        ground, canopy = fast._ef.cut_ground([(t, t[:, ::-1]) for t in tiles], *at)
        np.testing.assert_array_equal(ground, by_texel(tiles, *at))
        np.testing.assert_array_equal(canopy, by_texel([t[:, ::-1] for t in tiles], *at))


if __name__ == "__main__":
    unittest.main()
