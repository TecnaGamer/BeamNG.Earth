"""hedgerows: IGN BD TOPO's `haie` lines as trees and bushes (PR #1425): what the climate plants, nothing on blocked
pixels, the same every time; a vegetation cell takes them in France only and is not kept when built without them."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hedgerows  # noqa: E402
import mapcells  # noqa: E402
import vegetation as veg  # noqa: E402
from test_bdtopo import FakeFetcher  # noqa: E402

PROVENCE, NORMANDY, BALTIMORE = (43.9942, 4.7408), (49.1829, -0.3707), (39.2904, -76.6122)


def haie(coords, hauteur=None, multi=False):
    return {"type": "Feature", "properties": {"hauteur": hauteur},
            "geometry": {"type": "MultiLineString" if multi else "LineString", "coordinates": coords}}


def make_chm(bounds, n=256):
    x0, y1 = veg._to3857(bounds[0], bounds[3])
    x1, y0 = veg._to3857(bounds[2], bounds[1])
    return SimpleNamespace(data=np.zeros((n, n), np.uint8), x0=float(x0), y0=float(y1), dx=float(x1 - x0) / n,
                           dy=float(y1 - y0) / n, nodata=255)


def middle(bounds):
    return 0.5 * (bounds[0] + bounds[2]), 0.5 * (bounds[1] + bounds[3])


class PlaceTest(unittest.TestCase):
    def place(self, at, hauteur, blocked=False, n=256):
        bounds = mapcells.cell_of(*at).bounds()
        lon, lat = middle(bounds)
        recs = hedgerows.Records(hedgerows.parse([haie([[lon - 0.003, lat], [lon + 0.003, lat]], hauteur)]))
        return hedgerows.items(recs, make_chm(bounds, n), np.zeros((n, n), np.float32), np.full((n, n), blocked),
                               bounds)

    def test_parse(self):
        got = hedgerows.parse([haie([[4.74, 43.99], [4.742, 43.99]], 7.5),
                               haie([[[4.74, 43.99], [4.741, 43.99]], [[4.741, 43.99], [4.742, 43.99]]], None, True),
                               haie([[4.74, 43.99]]), None])
        self.assertEqual(got["line_off"].tolist(), [0, 2, 4, 6])
        self.assertEqual(got["h"].tolist(), [7.5, 0.0, 0.0])

    def test_the_climate_chooses_the_trees(self):
        south, mask = self.place(PROVENCE, 8.0)
        self.assertGreater(len(south), 40)
        self.assertTrue(mask.any())
        self.assertEqual(set(south.group.tolist()), {veg.G_CYPRESS, veg.G_OLIVE, veg.G_SHRUB})
        north, _ = self.place(NORMANDY, 8.0)
        self.assertEqual(set(north.group.tolist()), {veg.G_DECIDUOUS, veg.G_SHRUB})
        low, _ = self.place(PROVENCE, 1.5)          # (a low hedge: bushes)
        self.assertEqual(set(low.group.tolist()), {veg.G_SHRUB})

    def test_the_same_every_time_and_off_blocked_pixels(self):
        a, b = self.place(PROVENCE, 8.0)[0], self.place(PROVENCE, 8.0)[0]
        for f in ("lon", "lat", "height", "radius", "kind", "group", "rank", "yaw", "scale"):
            np.testing.assert_array_equal(getattr(a, f), getattr(b, f))
        got, mask = self.place(PROVENCE, 8.0, blocked=True)
        self.assertEqual((len(got), mask), (0, None))


class CellTest(unittest.TestCase):
    def cell(self, at, d, fail=False):
        key = mapcells.cell_of(*at)
        bounds = key.bounds()
        lon, lat = middle(bounds)

        class Grass:
            def sample(self, lo, la):
                return np.full(np.shape(lo), 30, np.uint8)

        layers = {"canopy": make_chm(bounds, 128), "landcover": Grass()}
        fx = FakeFetcher([haie([[lon - 0.002, lat], [lon + 0.002, lat]], 8.5)], fail=fail)
        md = SimpleNamespace(haie=hedgerows.Source(d, fx),
                             cell=lambda k, layers=None, kind="demand", _l=layers: SimpleNamespace(
                                 bounds=bounds, layers=_l if tuple(k)[1:] == (key.x, key.y) else {}))
        v = veg.Vegetation(md, None)
        return v, v.cell(key), fx, key

    def test_a_french_cell_has_them(self):
        with tempfile.TemporaryDirectory() as d:
            v, items, fx, key = self.cell(PROVENCE, d)
            self.assertEqual(fx.calls, 1)
            self.assertTrue((items.group == veg.G_CYPRESS).any())
            self.assertFalse(v.is_short(key))
            self.assertTrue(hedgerows.credited_near(d, *PROVENCE, 50.0))

    def test_built_without_them_is_not_kept(self):
        with tempfile.TemporaryDirectory() as d:
            v, items, _fx, key = self.cell(PROVENCE, d, fail=True)
            self.assertFalse((items.group == veg.G_CYPRESS).any())
            self.assertTrue(v.is_short(key))

    def test_nothing_is_asked_outside_france(self):
        with tempfile.TemporaryDirectory() as d:
            v, _items, fx, key = self.cell(BALTIMORE, d)
            self.assertEqual(fx.calls, 0)
            self.assertFalse(v.is_short(key))


if __name__ == "__main__":
    unittest.main()
