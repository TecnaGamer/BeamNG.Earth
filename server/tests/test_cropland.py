"""cropland: France's declared vineyards and orchards the map lacks (IGN RPG, PR #1424): the crop codes, one year's
register asked for with the crops alone, no field twice, rows as the map's own fields have."""
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cropland  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import natural  # noqa: E402
import vegetation as veg  # noqa: E402
from test_bdtopo import FakeFetcher  # noqa: E402
from test_hedgerows import drawn, make_chm  # noqa: E402

TAVEL = (44.0110, 4.7000)
BOUNDS = mapcells.cell_of(*TAVEL).bounds()
LON, LAT = 0.5 * (BOUNDS[0] + BOUNDS[2]), 0.5 * (BOUNDS[1] + BOUNDS[3])


def box(dx, dy, w=0.0012, h=0.0009):
    x, y = LON + dx, LAT + dy
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]


def parcel(pid, code, *rings):
    return {"type": "Feature", "properties": {"id_parcel": pid, "code_cultu": code},
            "geometry": {"type": "MultiPolygon", "coordinates": [list(rings)]}}


def land_use(cls, ring):
    return mapgeom.Features(layer="land_use", ids=np.array(["w1"]), kind=np.array([mapgeom.POLYGON], np.uint8),
                            part_off=np.array([0, 1]), ring_off=np.array([0, 1]), coord_off=np.array([0, len(ring)]),
                            lonlat=np.array(ring, np.float64), attrs={"class": np.array([cls])})


VINES = parcel("7", "VRC", box(0, 0), box(0.0005, 0.0004, 0.0002, 0.0001))
OLIVES = parcel("3", "OLI", box(0.002, 0))
APPLES = parcel("5", "VRG", box(0.004, 0))
OTHERS = [parcel("8", "TRU", box(0.006, 0)), parcel("9", "BTH", box(0.006, 0.002))]


class LayerTest(unittest.TestCase):
    def setUp(self):
        self.recs = cropland.Records(cropland.parse([VINES, OLIVES, APPLES] + OTHERS + [None]))

    def test_classes_and_holes(self):
        got = cropland.layer(self.recs)
        self.assertEqual(list(got.ids), ["~rpg:3", "~rpg:5", "~rpg:7"])
        self.assertEqual([str(c) for c in got.attrs["class"]], ["orchard", "orchard", "vineyard"])
        self.assertEqual(got.attrs["olive"].tolist(), [True, False, False])
        self.assertEqual([len(p) for p in (got.parts(2)[0], got.parts(0)[0])], [2, 1])
        np.testing.assert_array_equal(got.parts(2)[0][1], np.array(box(0.0005, 0.0004, 0.0002, 0.0001)))

    def test_no_field_the_map_has(self):
        big = land_use("vineyard", box(-0.001, -0.001, 0.0025, 0.003))      # (a hillside round the parcel)
        self.assertEqual(list(cropland.layer(self.recs, big).ids), ["~rpg:3", "~rpg:5"])
        small = land_use("orchard", box(0.0022, 0.0002, 0.0002, 0.0002))    # (a plot in the parcel)
        self.assertEqual(list(cropland.layer(self.recs, small).ids), ["~rpg:5", "~rpg:7"])
        self.assertEqual(len(cropland.layer(self.recs, land_use("farmland", box(-0.01, -0.01, 0.02, 0.02)))), 3)
        self.assertIsNone(cropland.layer(cropland.EMPTY, big))

    def test_rows_and_olive_trees(self):
        got = cropland.layer(self.recs)
        chm = make_chm(BOUNDS, 512)
        blocked = np.zeros((512, 512), bool)
        rows = veg.vineyard_items(got, chm, blocked, BOUNDS)
        self.assertGreater(len(rows), 20)
        trees = veg.orchard_items(got, chm, blocked, BOUNDS)
        olive = trees.group == veg.G_OLIVE
        west = trees.lon < LON + 0.0033
        self.assertGreater(int(olive.sum()), 50)
        np.testing.assert_array_equal(olive, west)
        with mock.patch.object(natural, "VEG_ON", False):       # (as by default: named in the written tile all the same)
            named, _heads = drawn(trees)
        self.assertIn((veg.G_OLIVE, "olive"), named)
        self.assertEqual(named, {(g, veg.GROUPS[g]) for g, _name in named})


class SourceTest(unittest.TestCase):
    def test_the_request_and_the_cache(self):
        key = mapcells.cell_of(*TAVEL)
        with tempfile.TemporaryDirectory() as d:
            fx = FakeFetcher([VINES, OLIVES])
            urls, get = [], fx.get
            fx.get = lambda url, **kw: (urls.append(url), get(url, **kw))[1]
            src = cropland.Source(d, fx)
            self.assertTrue(src.wait([key]))
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urls[0].split("?", 1)[1]).items()}
            self.assertEqual(q["TYPENAMES"], f"RPG.{cropland.EDITION}:parcelles_graphiques")
            self.assertEqual(q["SORTBY"], "id_parcel")
            self.assertIn("code_cultu IN ('OLI','VRC','VRG','VRN','VRT')", q["CQL_FILTER"])
            self.assertNotIn("BBOX", q)
            self.assertIn(str(cropland.EDITION), src.dir)
            again = cropland.Source(d, FakeFetcher([], fail=True)).cached(key)
            self.assertEqual((again.n, again.id.tolist()), (2, ["~rpg:7", "~rpg:3"]))


if __name__ == "__main__":
    unittest.main()
