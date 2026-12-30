"""Plant geotile sampling and publication boundaries."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import powerplants as pp


class IdentityFrame:
    def geodetic_to_enu(self, lat, lon, h):
        return lon, lat, h


class PlantTileTest(unittest.TestCase):
    def setUp(self):
        self.plant = dict(id="pp:0:1", name="Plant", fuel="C", mw=120, closed=False,
                          lat=1.25, lon=-0.125, towersGone=False, osmArea=False)
        self.tower = dict(kind=0, lat=1.5, lon=2.5, height=150., diam=90., osm="w2")
        self.stack = dict(kind=1, lat=2., lon=4., height=100., diam=8., osm="w3")
        self.sites = [(0, self.plant, [self.tower, self.stack])]

    def test_flattening_and_projected_order(self):
        def ground(lat, lon):
            np.testing.assert_array_equal(lat, [1.25, 1.5, 2.])
            np.testing.assert_array_equal(lon, [-0.125, 2.5, 4.])
            lon[:] = 9.
            return [2.675, 10., 20.]

        row, = pp.geotile_rows(IdentityFrame(), self.sites, ground)
        self.assertEqual((row["x"], row["z"]), (-0.12, 2.67))
        self.assertEqual(row["solids"], [])
        self.assertEqual([(s["id"], s["x"], s["z"]) for s in row["sources"]],
                         [("osm:w2", 2.5, 161.), ("osm:w3", 4., 121.)])
        self.assertEqual([s["z"] for s in row["stands"]], [10., 20.])

    def test_retired_plant_keeps_only_intact_stands(self):
        self.plant.update(closed=True, towersGone=True)
        row, = pp.geotile_rows(IdentityFrame(), self.sites, lambda *_: [0., 1., 2.])
        self.assertEqual(row["sources"], [])
        self.assertEqual([s["id"] for s in row["stands"]], ["osm:w3"])

    def test_no_partial_results(self):
        def unavailable(*_):
            raise OSError("missing elevation")

        self.assertEqual(pp.geotile_rows(None, [], unavailable), [])
        self.assertEqual(pp.geotile_rows(None, iter(()), unavailable), [])
        with self.assertRaisesRegex(OSError, "missing elevation"):
            pp.geotile_rows(None, self.sites, unavailable)
        self.assertIsNone(pp.geotile_rows(None, self.sites, lambda *_: [0., np.inf, 2.]))
