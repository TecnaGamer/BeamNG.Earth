"""hedgerows: IGN BD TOPO's `haie` lines as trees and bushes (PR #1425): what the climate plants, nothing on blocked
pixels, the same every time; a vegetation cell takes them in France only and is not kept when built without them."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bdtopo  # noqa: E402
import geotiles  # noqa: E402
import hedgerows  # noqa: E402
import mapcells  # noqa: E402
import natural  # noqa: E402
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


def drawn(items, as_json=True, flat=True):
    """The groups the mod reads for the items' written geotiles (trees.lua shapeOf): {(group number, its name in the
    tile's header, "deciduous" past its end)}, and the headers."""
    v = SimpleNamespace(cell=lambda key: items)
    tx, ty = geotiles.tile_of(items.lat, items.lon)
    got, heads = set(), []
    for gx, gy in sorted(set(zip(np.asarray(tx).tolist(), np.asarray(ty).tolist()))):
        rows, pivot = veg.geo_tile_items(gx, gy, v, lambda k: True, lambda la, lo: np.full(np.shape(la), 12.0),
                                         as_json=as_json)
        with tempfile.TemporaryDirectory() as d:
            path, _n = veg.write_tile(d, "v", None, gx, gy, rows, flat=flat, geo={
                "key": geotiles.key(gx, gy), "frame": geotiles.centre(gx, gy), "pivot": pivot})
            with open(os.path.join(d, path.split("/")[-1])) as fh:
                js = json.load(fh)
        names = js["groups"]
        used = js["flat"][::js["stride"]] if flat else [r[0] for r in js["items"]]
        got |= {(int(g), names[int(g)] if int(g) < len(names) else "deciduous") for g in used}
        heads.append(js)
    return got, heads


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

    def test_the_written_tile_names_the_trees(self):
        """No BNE_NATURAL_* switch on, as by default: a tile's header ended before the cypress and the olive, and the
        mod drew the hedges as oaks and beeches."""
        south, north = self.place(PROVENCE, 8.0)[0], self.place(NORMANDY, 8.0)[0]
        with mock.patch.object(natural, "VEG_ON", False):
            for as_json, flat in ((True, True), (True, False), (False, True)):
                got, heads = drawn(south, as_json, flat)
                self.assertEqual(got, {(veg.G_CYPRESS, "cypress"), (veg.G_OLIVE, "olive"), (veg.G_SHRUB, "shrub")})
                for js in heads:
                    self.assertNotIn("nzp", js)
                    self.assertFalse(set(js["groups"]) & {"pine", "fir", "cliff", "leafoff_n"}, "only those it has")
            got, heads = drawn(north)
            self.assertEqual(got, {(veg.G_DECIDUOUS, "deciduous"), (veg.G_SHRUB, "shrub")})
            for js in heads:
                self.assertEqual(js["groups"], list(veg.BASE_GROUPS[:veg.G_NZ_BROADLEAF]), "elsewhere as before")

    def test_the_same_every_time_and_off_blocked_pixels(self):
        a, b = self.place(PROVENCE, 8.0)[0], self.place(PROVENCE, 8.0)[0]
        for f in ("lon", "lat", "height", "radius", "kind", "group", "rank", "yaw", "scale"):
            np.testing.assert_array_equal(getattr(a, f), getattr(b, f))
        got, mask = self.place(PROVENCE, 8.0, blocked=True)
        self.assertEqual((len(got), mask), (0, None))


class CellTest(unittest.TestCase):
    def cell(self, at, d, fail=False, n=128, canopy=0):
        key = mapcells.cell_of(*at)
        bounds = key.bounds()
        lon, lat = middle(bounds)

        class Grass:
            def sample(self, lo, la):
                return np.full(np.shape(lo), 30, np.uint8)

        chm = make_chm(bounds, n)
        chm.data[:] = canopy
        layers = {"canopy": chm, "landcover": Grass()}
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
            with mock.patch.object(natural, "VEG_ON", False):
                got, _heads = drawn(items)
            self.assertIn((veg.G_CYPRESS, "cypress"), got)
            self.assertEqual(got, {(g, veg.GROUPS[g]) for g, _name in got})

    def test_no_trunk_is_put_back_in_a_hedge(self):
        """The trunks' thinning fills free spots from the canopy: not from a mapped hedge's own, whose tops were left
        out (the tree group's _thin_trunks beside the hedges, merged 2026-12-28)."""
        masks, trunks = [], []
        place, thin = hedgerows.items, veg._thin_trunks

        def placed(*a):
            got = place(*a)
            masks.append(got[1])
            return got

        def thinned(*a):
            trunks.append(thin(*a))
            return trunks[-1]

        with tempfile.TemporaryDirectory() as d, mock.patch.object(hedgerows, "items", placed), \
                mock.patch.object(veg, "_thin_trunks", thinned):
            self.cell(PROVENCE, d, n=1024, canopy=30)      # (trees tall enough to lose trunks here)
        (mask,), ((jj, ii),) = masks, trunks
        self.assertTrue(mask.any())
        self.assertGreater(len(jj), 1000)
        self.assertEqual(int(mask[jj, ii].sum()), 0)

    def test_built_without_them_is_not_kept(self):
        with tempfile.TemporaryDirectory() as d:
            v, items, _fx, key = self.cell(PROVENCE, d, fail=True)
            self.assertFalse((items.group == veg.G_CYPRESS).any())
            self.assertTrue(v.is_short(key))

    def test_an_outage_does_not_build_the_cell_again_before_it_is_asked_again(self):
        """Short of the hedges alone, a cell was built again a minute later though the source asks again only after
        bdtopo.RETRY_S: the same trees, at the full cost, for as long as IGN was down."""
        with tempfile.TemporaryDirectory() as d:
            now = [1000.0]
            clock = SimpleNamespace(**{n: getattr(time, n) for n in ("perf_counter", "sleep", "strftime", "gmtime")},
                                    time=lambda: 1.7e9 + now[0], monotonic=lambda: now[0])
            with mock.patch.object(bdtopo, "time", clock), mock.patch.object(veg, "time", clock):
                v, _items, fx, key = self.cell(PROVENCE, d, fail=True)
                self.assertTrue(v.is_short(key))
                self.assertEqual(fx.calls, 1)
                with mock.patch.object(v, "_build", wraps=v._build) as build:
                    now[0] += veg.SHORT_RETRY_S + 30.0
                    self.assertTrue(v.ready(key))
                    v.cell(key)
                    self.assertEqual(build.call_count, 0, "nothing new to be had: not built again")
                    self.assertTrue(v.is_short(key), "and still short: what takes it is not kept")
                    now[0] += bdtopo.RETRY_S
                    fx.fail = False
                    self.assertFalse(v.ready(key))
                    items = v.cell(key)
                    self.assertEqual((build.call_count, fx.calls), (1, 2))
                self.assertTrue((items.group == veg.G_CYPRESS).any())
                self.assertFalse(v.is_short(key))

    def test_a_cell_short_of_something_else_too_is_built_again_soon(self):
        with tempfile.TemporaryDirectory() as d:
            real = veg.Vegetation._measured

            def other(v, *a):
                v._short()
                return real(v, *a)
            with mock.patch.object(veg.Vegetation, "_measured", other):
                v, _items, _fx, key = self.cell(PROVENCE, d, fail=True)
            with mock.patch.object(veg, "SHORT_RETRY_S", -1.0):
                self.assertFalse(v.ready(key))

    def test_a_layer_that_cannot_be_made_leaves_the_other_trees(self):
        """A native module without hedge_items: the whole cell had no trees (the error left _build)."""
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(bdtopo, "native", side_effect=RuntimeError("earthfast has no hedge_items")), \
                    self.assertLogs(veg.log, "WARNING"):
                v, items, _fx, key = self.cell(PROVENCE, d)
            self.assertFalse((items.group == veg.G_CYPRESS).any())
            self.assertTrue(v.is_short(key), "not kept")

    def test_nothing_is_asked_outside_france(self):
        with tempfile.TemporaryDirectory() as d:
            v, _items, fx, key = self.cell(BALTIMORE, d)
            self.assertEqual(fx.calls, 0)
            self.assertFalse(v.is_short(key))


if __name__ == "__main__":
    unittest.main()
