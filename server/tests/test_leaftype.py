"""leaftype.py: the conifers' share of the forest at a point (Copernicus Land Cover 100 m's Forest Type, 2019, with
Europe's genus map). Only LC100 ships (PR #1545's ESA CCI 2020 map does not: its builder now reads CCI v2.0.7, 2015,
and its map joins PATHS once built and shipped); a listed map that is missing is an error."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image, ImageFile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import leaftype as lt  # noqa: E402


class LeafTypeTest(unittest.TestCase):
    def test_evergreen_share_counts_both_bands_and_skips_unknown_pixels(self):
        g = np.array([[[25, 50], [255, 255]], [[0, 0], [200, 50]]], np.uint8)
        with mock.patch.object(lt, "_load", return_value=g):
            a = lt.evergreen_share([45, 45, -45, -45, 45], [-135, -45, -135, -45, -90])
            np.testing.assert_allclose(a, [0.3, np.nan, 0, 1, 0.3])

    def test_places(self):
        s = lt.conifer_share(np.array([61.0, 49.25, 49.2, -3.1]), np.array([10.0, 19.95, 22.5, -60.0]))
        self.assertGreater(s[0], 0.85, "Norway's spruces and pines")
        self.assertGreater(s[1], 0.85, "the Tatras' spruces")
        self.assertLess(s[2], 0.3, "the Bieszczady's beeches")
        self.assertLess(s[3], 0.05, "the Amazon")

    def test_no_forest_no_say(self):
        self.assertTrue(np.isnan(lt.conifer_share(np.array([0.0]), np.array([-30.0]))[0]), "the Atlantic")

    def test_national_shares(self):
        """The map's conifers against the national forest inventories (Germany's BWI 2012: 54 %; Finland: ~90 %)."""
        g = lt._load()

        def share(s, w, n, e):
            a = g[int((90 - n) / 0.05):int((90 - s) / 0.05), int((w + 180) / 0.05):int((e + 180) / 0.05)]
            a = a[..., 0]
            return float(a[a != lt.NONE].mean()) / 250.0
        self.assertAlmostEqual(share(47.5, 6.0, 55.0, 15.0), 0.54, delta=0.08)
        self.assertGreater(share(60.0, 21.0, 70.0, 31.0), 0.8)

    def test_smooth(self):
        """Bilinear between the pixels: no step at a pixel's edge."""
        lon = np.linspace(17.0, 18.0, 401)
        s = lt.conifer_share(np.full(lon.shape, 53.6), lon)
        self.assertLess(float(np.nanmax(np.abs(np.diff(s)))), 0.2)

    def test_evergreen_broadleaves(self):
        s = lt.evergreen_broad_share(np.array([-3.1, 61.0]), np.array([-60.0, 10.0]))
        self.assertGreater(s[0], 0.8, "the Amazon")
        self.assertLess(s[1], 0.05, "Norway")


class MapsTest(unittest.TestCase):
    def test_only_lc100_listed_and_present(self):
        self.assertEqual(lt.PATHS, (lt.PATH,))
        for p in lt.PATHS:
            self.assertTrue(os.path.isfile(p), p)
            self.assertNotIn("cci", os.path.basename(p))

    def test_the_mean_of_one_map_is_that_map(self):
        la, lo = np.array([68.2, 40.0, 53.665]), np.array([14.0, 9.2, 17.895])
        np.testing.assert_array_equal(lt._bilinear(la, lo, 0), lt._bilinear1(la, lo, 0, lt.PATH))


class HardeningTest(unittest.TestCase):
    """(Codex r1 P3 on #1545; the take plan's CCI-less design) a listed map that is missing raises (a checkout without
    a file must not build another world); a map's size and mode checked on its header before decode; points of
    different lengths refused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def png(self, a, mode):
        p = os.path.join(self.tmp.name, f"leaf-{mode}-{a.shape[0]}.png")
        Image.fromarray(a, mode).save(p)
        return p

    def test_missing_listed_map_raises(self):
        gone = os.path.join(self.tmp.name, "leaftype_cci_2015.png")
        with mock.patch.object(lt, "PATHS", (lt.PATH, gone)):
            with self.assertRaises(FileNotFoundError):
                lt.conifer_share(np.array([61.0]), np.array([10.0]))

    def test_wrong_size_refused_before_decode(self):
        p = self.png(np.zeros((36, 72, 2), np.uint8), "LA")
        with mock.patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")):
            with self.assertRaisesRegex(ValueError, "7200"):
                lt._load(p)
        self.assertNotIn(p, lt._grids)

    def test_wrong_mode_refused(self):
        p = self.png(np.zeros((3600, 7200), np.uint8), "L")
        with self.assertRaisesRegex(ValueError, "LA"):
            lt._load(p)

    def test_points_of_different_lengths_refused(self):
        for f in (lt.conifer_share, lt.evergreen_broad_share, lt.evergreen_share):
            with self.subTest(f.__name__), self.assertRaises(ValueError):
                f(np.array([61.0, 62.0]), np.array([10.0]))

    def test_band_checked(self):
        with self.assertRaises(ValueError):
            lt._bilinear(np.array([61.0]), np.array([10.0]), 2)


if __name__ == "__main__":
    unittest.main()
