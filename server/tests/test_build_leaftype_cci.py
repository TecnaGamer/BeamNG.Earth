"""tools/build_leaftype_cci.py: the leaf type map from ESA's CCI Land Cover v2.0.7 (2015, CEDA's one global GeoTIFF),
tested on small synthetic rasters only (the real file is 129600 x 64800 and not shipped). The counting must not
depend on how the file is cut into strips or tiles; a grid that is not the whole globe in whole output pixels is
refused."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("build_leaftype_cci", ROOT / "tools" / "build_leaftype_cci.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)

K = 3                       # source pixels per output pixel in these tests
OW, OH = 8, 4               # output pixels: a 24 x 12 source


def raster(seed=7):
    """A synthetic LCCS raster: every class the builder counts and a few it does not (0 no data, 10 cropland, 210
    water), at random."""
    classes = np.array([0, 10, 50, 60, 61, 62, 70, 71, 72, 80, 81, 82, 90, 160, 170, 210], np.uint8)
    rng = np.random.default_rng(seed)
    return classes[rng.integers(0, len(classes), (OH * K, OW * K))]


def reference(a, k=K):
    """The counts by the whole raster's block reshape (the PR's way, one tile in memory)."""
    h, w = a.shape

    def blocks(m):
        return m.reshape(h // k, k, w // k, k).sum(axis=(1, 3), dtype=np.uint32)
    needle = np.isin(a, (70, 71, 72, 80, 81, 82))
    trees = np.isin(a, (50, 60, 61, 62, 70, 71, 72, 80, 81, 82, 90, 160, 170))
    return (blocks(needle) * 2 + blocks(a == 90), blocks(np.isin(a, (50, 170))), blocks(trees))


class ClassesTest(unittest.TestCase):
    def test_luts(self):
        self.assertEqual(sorted(np.nonzero(builder.NEEDLE2_LUT == 2)[0]), [70, 71, 72, 80, 81, 82])
        self.assertEqual(sorted(np.nonzero(builder.NEEDLE2_LUT == 1)[0]), [90], "a mixed pixel half")
        self.assertEqual(sorted(np.nonzero(builder.EVB_LUT)[0]), [50, 170])
        self.assertEqual(sorted(np.nonzero(builder.TREE_LUT)[0]),
                         [50, 60, 61, 62, 70, 71, 72, 80, 81, 82, 90, 160, 170])
        for lut in (builder.NEEDLE2_LUT, builder.EVB_LUT, builder.TREE_LUT):
            self.assertEqual(lut.shape, (256,))


class CountTest(unittest.TestCase):
    def counts(self, a, cuts_r, cuts_c):
        acc = builder.Counts(OW, OH)
        rows = [0, *cuts_r, a.shape[0]]
        cols = [0, *cuts_c, a.shape[1]]
        for r0, r1 in zip(rows, rows[1:]):
            for c0, c1 in zip(cols, cols[1:]):
                acc.add(a[r0:r1, c0:c1], r0, c0, K)
        return acc

    def test_any_cut_counts_the_same(self):
        a = raster()
        want = reference(a)
        for why, cr, cc in (("one piece", [], []), ("aligned tiles", [6], [9, 15]),
                            ("strips of 1 and 2 rows", [1, 2, 4, 5, 7, 8, 10], []),
                            ("unaligned tiles", [4, 5], [1, 7, 8, 20]), ("one-pixel columns", [], list(range(1, 24)))):
            with self.subTest(why):
                got = self.counts(a, cr, cc)
                for x, y in zip((got.needle2, got.evb, got.trees), want):
                    np.testing.assert_array_equal(x, y)

    def test_shares(self):
        a = np.zeros((OH * K, OW * K), np.uint8)
        a[0:3, 0:3] = 70                    # pixel (0, 0): all needleleaf
        a[0:3, 3:6] = [[50, 50, 90], [60, 0, 0], [0, 0, 0]]   # (0, 1): 2 evergreen broad, 1 mixed, 1 broad: 4 trees
        a[3:6, 0:3] = [[70, 0, 0], [0, 0, 0], [0, 0, 210]]    # (1, 0): 1 tree, under MIN_TREE: no say
        acc = builder.Counts(OW, OH)
        acc.add(a, 0, 0, K)
        la = builder.shares(acc)
        self.assertEqual((la.shape, la.dtype), ((OH, OW, 2), np.uint8))
        self.assertEqual(builder.MIN_TREE, 3)
        self.assertEqual(la[0, 0].tolist(), [250, 0])
        self.assertEqual(la[0, 1].tolist(), [round(250 * 1 / 8), round(250 * 2 / 4)])
        self.assertEqual(la[1, 0].tolist(), [255, 255])
        self.assertEqual(la[3, 7].tolist(), [255, 255], "no trees: no say")


class GridTest(unittest.TestCase):
    def test_global_grid_accepted(self):
        px = 1 / 360
        self.assertEqual(builder.check_grid(129600, 64800, px, px, -180.0, 90.0, 0.05), (18, 7200, 3600))
        self.assertEqual(builder.check_grid(OW * K, OH * K, 360 / (OW * K), 180 / (OH * K), -180.0, 90.0,
                                            360 / OW), (K, OW, OH))

    def test_other_grids_refused(self):
        px = 1 / 360
        for why, args in (("not from 180 W", (129600, 64800, px, px, -179.0, 90.0, 0.05)),
                          ("not from 90 N", (129600, 64800, px, px, -180.0, 89.0, 0.05)),
                          ("not the whole width", (64800, 64800, px, px, -180.0, 90.0, 0.05)),
                          ("not the whole height", (129600, 32400, px, px, -180.0, 90.0, 0.05)),
                          ("pixels not square", (129600, 32400, px, 2 * px, -180.0, 90.0, 0.05)),
                          ("not whole output pixels", (129600, 64800, px, px, -180.0, 90.0, 0.051)),
                          ("output finer than the source", (129600, 64800, px, px, -180.0, 90.0, px / 2))):
            with self.subTest(why), self.assertRaises(ValueError):
                builder.check_grid(*args)


class TiepointTest(unittest.TestCase):
    """(Codex r1 P2 on slice A) the origin comes from both halves of the GeoTIFF tiepoint (raster i, j and model x, y):
    a tiepoint anchored at another pixel than (0, 0) moves the grid."""
    PX = 1 / 360

    def grid(self, tie, w=129600, h=64800):
        return builder.grid(w, h, (self.PX, self.PX, 0.0), tie, 0.05)

    def test_zero_anchor(self):
        self.assertEqual(self.grid((0, 0, 0, -180.0, 90.0, 0)), (18, 7200, 3600))

    def test_shifted_grid_refused(self):
        with self.assertRaises(ValueError):
            self.grid((18, 0, 0, -180.0, 90.0, 0))          # (its west edge at 180.05 W)
        with self.assertRaises(ValueError):
            self.grid((0, 36, 0, -180.0, 90.0, 0))          # (its north edge at 90.1 N)

    def test_nonzero_anchor_on_the_global_grid(self):
        self.assertEqual(self.grid((18, 36, 0, -180.0 + 18 * self.PX, 90.0 - 36 * self.PX, 0)), (18, 7200, 3600))

    def test_one_tiepoint_only(self):
        with self.assertRaises(ValueError):
            self.grid((0, 0, 0, -180.0, 90.0, 0, 10, 10, 0, -179.0, 89.0, 0))
        with self.assertRaises(ValueError):
            self.grid((0, 0, 0, -180.0))


class OutputTest(unittest.TestCase):
    def test_default_name_is_the_2015_map(self):
        self.assertEqual(os.path.basename(builder.OUT), "leaftype_cci_2015.png")
        self.assertEqual(os.path.dirname(builder.OUT), os.path.join(str(ROOT), "server"))

    def test_write_is_the_leaftype_layout(self):
        from PIL import Image
        acc = builder.Counts(OW, OH)
        acc.add(raster(), 0, 0, K)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "out.png")
            builder.write(builder.shares(acc), p)
            with Image.open(p) as im:
                self.assertEqual((im.format, im.mode, im.size), ("PNG", "LA", (OW, OH)))
                np.testing.assert_array_equal(np.asarray(im), builder.shares(acc))


if __name__ == "__main__":
    unittest.main()
