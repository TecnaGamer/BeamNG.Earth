"""vegetation: tree tops from a canopy height model (one per crown, the tallest), never on buildings or roads,
deterministic; tiles of items in the anchor frame."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _plainkernel import PlainKernel  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import vegetation as veg  # noqa: E402

LAT, LON = 39.29, -76.58
KEY = mapcells.cell_of(LAT, LON)


class Raster:
    def __init__(self, data, x0, y0, dx, nodata=None):
        self.data, self.x0, self.y0, self.dx, self.dy, self.nodata = data, x0, y0, dx, dx, nodata

    def sample(self, lon, lat):
        return np.full(np.shape(lon), 30, np.uint8)        # grass everywhere


class Feats:
    """mapgeom.Features' fields the vegetation reads: one part of one ring per feature."""

    def __init__(self, kind, rows, cls=None):
        self.kind = np.full(len(rows), kind, np.uint8)
        self.rows = rows
        self.attrs = {"class": np.array(cls or [""] * len(rows), object)}
        self.lonlat = np.concatenate([np.asarray(r, np.float64) for r in rows]) if rows else np.zeros((0, 2))
        self.coord_off = np.cumsum([0] + [len(r) for r in rows]).astype(np.int64)
        self.ring_off = np.arange(len(rows) + 1, dtype=np.int64)
        self.part_off = np.arange(len(rows) + 1, dtype=np.int64)

    def parts(self, i):
        return [[np.asarray(self.rows[i], np.float64)]]


def cell_data():
    """A cell whose canopy has three crowns: one free, one under a building, one on a road."""
    lon0, lat0, lon1, lat1 = KEY.bounds()
    x0, y1 = veg._to3857(lon0, lat1)
    x1, y0 = veg._to3857(lon1, lat0)
    dx = (x1 - x0) / 512
    h = np.zeros((512, 512), np.uint8)
    yy, xx = np.mgrid[0:512, 0:512]
    crowns = [(100, 100), (300, 300), (100, 400)]          # (row, col)
    for r, c in crowns:
        h = np.maximum(h, np.clip(15 - np.hypot(yy - r, xx - c), 0, 15).astype(np.uint8))
    chm = Raster(h, x0, y1, dx, nodata=255)

    def lonlat(r, c):
        return veg._to4326(x0 + (c + 0.5) * dx, y1 - (r + 0.5) * dx)

    def square(r, c, half):
        pts = [lonlat(r - half, c - half), lonlat(r - half, c + half), lonlat(r + half, c + half),
               lonlat(r + half, c - half), lonlat(r - half, c - half)]
        return [(float(a), float(b)) for a, b in pts]
    building = Feats(3, [square(300, 300, 6)])
    a, b = lonlat(100, 380), lonlat(100, 420)
    road = Feats(2, [[(float(a[0]), float(a[1])), (float(b[0]), float(b[1]))]], ["residential"])
    layers = {"canopy": chm, "landcover": Raster(None, 0, 0, 1), "buildings": building, "roads": road,
              "water": Feats(3, [])}
    return SimpleNamespace(bounds=KEY.bounds(), layers=layers), crowns, lonlat


class FakeMapData:
    release = "t"

    def __init__(self):
        self.cd, self.crowns, self.lonlat = cell_data()
        self.osmtags = "layercake"

    def versions(self):
        return {"pipeline": 1, "overture": self.release, "osmtags": self.osmtags}

    def cell(self, key, layers=None, kind="demand"):
        if tuple(key)[1:] == (KEY.x, KEY.y):
            return self.cd
        empty = SimpleNamespace(bounds=None, layers={"buildings": None, "roads": None, "water": None})
        return empty


class CanopyTest(unittest.TestCase):
    def test_cell_uses_native_window_and_candidates(self):
        from unittest.mock import patch
        md = FakeMapData()
        kernel = veg._canopy_kernel()
        with patch.object(kernel, "veg_canopy_window", wraps=kernel.veg_canopy_window) as window, \
                patch.object(kernel, "veg_canopy", wraps=kernel.veg_canopy) as peaks:
            items = veg.Vegetation(md).cell(KEY)
        window.assert_called_once()
        peaks.assert_called_once()
        self.assertIs(peaks.call_args.args[0], md.cd.layers["canopy"].data)
        self.assertEqual(np.count_nonzero(items.kind == veg.KIND_TREE), 2)

    def test_high_latitude_ties_match_disc_max(self):
        rng = np.random.default_rng(117)
        data = rng.integers(0, 26, size=(37, 53), dtype=np.uint8)
        data[:10] %= 4
        data[10:20] %= 12
        data[20:, :18] = 19
        data[30, 37] = 255
        rows, cols = (np.ones(n, bool) for n in data.shape)
        cols[:2] = False
        rows[-3:] = False
        blocked = np.zeros_like(data, bool)
        blocked[::4, ::2] = True
        empty = np.zeros_like(blocked)
        push = np.zeros((3,) + data.shape, np.float32)
        k = veg._merc_k(69.)
        hs, jj, ii = veg._canopy_kernel().veg_canopy(
            data, None, cols, rows, blocked, empty, empty, empty, push, k, veg.BUSH_MIN_M, veg.TREE_MIN_M)
        self.assertEqual(hs.dtype, np.float32)
        self.assertEqual(jj.dtype, np.int64)
        self.assertEqual(ii.dtype, np.int64)
        self.assertEqual(hs[30, 37], np.float32((int(data[29:32, 36:39].sum()) - 255) / 9))
        expected = np.zeros_like(blocked)
        for lo, hi, r in ((1, 3, 1), (3, 8, 2), (8, 15, 3), (15, 255, 4)):
            expected |= (hs >= lo) & (hs < hi) & (hs >= fast._ef.disc_max(hs, round(r * k)))
        actual = np.nonzero(expected & ~blocked & rows[:, None] & cols)
        np.testing.assert_array_equal((jj, ii), actual)

    def test_dimension_mismatch_rejected(self):
        rows, cols = np.ones(2, bool), np.ones(4, bool)
        h = np.zeros((2, 4), np.uint8)
        empty = np.zeros_like(h, bool)
        push = np.zeros((3, 4, 2), np.float32)
        with self.assertRaisesRegex(ValueError, "dimensions"):
            veg._canopy_kernel().veg_canopy(h, None, cols, rows, empty, empty, empty, empty, push, 1., 1., 3.)


class VegetationTest(unittest.TestCase):
    def test_one_tree_per_free_crown(self):
        md = FakeMapData()
        it = veg.Vegetation(md, None).cell(KEY)
        trees = it.take(it.kind == veg.KIND_TREE)
        self.assertEqual(len(trees), 2, "the building's crown is left out, the road's moves off the road")
        lon, lat = md.lonlat(100, 100)
        free = np.argmin(abs(trees.lon - lon) * 85000 + abs(trees.lat - lat) * 111000)
        self.assertLess(abs(trees.lon[free] - lon) * 85000 + abs(trees.lat[free] - lat) * 111000, 4.0)
        self.assertGreaterEqual(trees.height[free], 12.0)
        rlon, rlat = md.lonlat(100, 400)                   # on the residential road's centreline
        street = 1 - free
        off = abs(trees.lat[street] - rlat) * 111000
        curb = veg.ROAD_HALF_WIDTH_M["residential"] + veg.TREE_PIT_M + 0.6     # a tree pit just past the curb
        self.assertGreater(off, curb - 1.0, "beside the road")
        self.assertLess(off, curb + 3.0)                   # (whole CHM pixels, ~2 m here)

    def test_a_wider_drawn_road_pushes_its_tree_further(self):
        md = FakeMapData()
        v = veg.Vegetation(md, None)
        v._specs = lambda f: [SimpleNamespace(width=16.0)] * len(f.kind)     # drawn 16 m wide (parking lanes)
        it = v.cell(KEY)
        trees = it.take(it.kind == veg.KIND_TREE)
        rlon, rlat = md.lonlat(100, 400)
        off = (np.hypot((trees.lon - rlon) * 85000, (trees.lat - rlat) * 111000)).min()
        self.assertGreater(off, 8.0 + veg.TREE_PIT_M, "past the drawn curb, not the class's")

    def test_its_sidewalks_kept_clear_too(self):
        # GitHub #424 / #425: the canopy's trees and the bushes stood on the sidewalks; a street tree (a top over the
        # road) still lands in a pit at the curb
        import roads as roadsmod
        md = FakeMapData()
        v = veg.Vegetation(md, None)
        v._specs = lambda f: [SimpleNamespace(width=8.0, walk=6.0)] * len(f.kind)
        orig = roadsmod.has_sidewalks
        roadsmod.has_sidewalks = lambda sp: True
        try:
            it = v.cell(KEY)
        finally:
            roadsmod.has_sidewalks = orig
        trees = it.take(it.kind == veg.KIND_TREE)
        self.assertEqual(len(trees), 2, "the street tree kept")
        rlon, rlat = md.lonlat(100, 400)
        off = np.hypot((trees.lon - rlon) * 85000, (trees.lat - rlat) * 111000).min()
        self.assertLess(off, 4.0 + veg.TREE_PIT_M + 0.6 + 4.0, "in a pit by the curb (whole CHM pixels), not past it")

    def test_footway_keeps_its_tree(self):
        md = FakeMapData()
        md.cd.layers["roads"].attrs["class"][:] = "footway"   # a sidewalk mapped as a line: street trees stand on it
        it = veg.Vegetation(md, None).cell(KEY)
        trees = it.take(it.kind == veg.KIND_TREE)
        rlon, rlat = md.lonlat(100, 400)
        self.assertLess((np.hypot((trees.lon - rlon) * 85000, (trees.lat - rlat) * 111000)).min(), 4.0)

    def test_deterministic(self):
        a = veg.Vegetation(FakeMapData(), None).cell(KEY)
        b = veg.Vegetation(FakeMapData(), None).cell(KEY)
        for f in ("lon", "lat", "height", "kind", "group", "rank", "yaw", "scale"):
            np.testing.assert_array_equal(getattr(a, f), getattr(b, f))

    def test_thin_keeps_the_tallest(self):
        jj = np.array([10, 10, 11, 40])          # crown radius of the 14 m top: 0.5 (0.12 h + 1) / 1.2 = 1.1 px
        ii = np.array([12, 12, 12, 40])
        h = np.array([10.0, 14.0, 9.0, 8.0])
        kj, ki = veg._thin(jj, ii, h, 1.2)
        self.assertEqual(sorted(zip(kj.tolist(), ki.tolist())), [(10, 12), (40, 40)])

    def test_tile_items_in_the_anchor_frame(self):
        md = FakeMapData()
        v = veg.Vegetation(md, None)
        f = geodesy.EnuFrame(LAT, LON)
        items = v.cell(KEY)
        e, n, _ = f.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
        tx, ty = int(np.floor(e[0] / veg.TILE)), int(np.floor(n[0] / veg.TILE))
        rows = veg.tile_items(f, tx, ty, v, lambda k: True, lambda la, lo: np.full(np.shape(la), 12.0))
        self.assertTrue(rows)
        g, x, y, z, yaw, sc, hgt, rank = rows[0]
        self.assertTrue(tx * veg.TILE <= x < (tx + 1) * veg.TILE and ty * veg.TILE <= y < (ty + 1) * veg.TILE)
        self.assertAlmostEqual(z, float(f.geodetic_to_enu(items.lat[:1], items.lon[:1], np.array([12.0]))[2][0]),
                               delta=0.5)


    def test_tile_ambience(self):
        # the forest ambience (the mod's ambience.lua): the tile's trees and bushes in AUDIO_CELL_M squares, each node
        # [x, y, z, depth, size, count] inside the tile, every sounding item counted once; Baltimore's set temperate
        md = FakeMapData()
        v = veg.Vegetation(md, None)
        f = geodesy.EnuFrame(LAT, LON)
        items = v.cell(KEY)
        e, n, _ = f.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
        tx, ty = int(np.floor(e[0] / veg.TILE)), int(np.floor(n[0] / veg.TILE))
        ground = lambda la, lo: np.full(np.shape(la), 12.0)        # noqa: E731
        js = veg.tile_items(f, tx, ty, v, lambda k: True, ground, as_json=True)
        rows = veg.tile_items(f, tx, ty, v, lambda k: True, ground)
        a = np.array(js.audio).reshape(-1, 6)
        self.assertGreater(len(a), 0)
        self.assertEqual(int(a[:, 5].sum()), sum(1 for r in rows if r[0] in veg.AUDIO_SOUND))
        self.assertTrue(((a[:, 0] >= tx * veg.TILE) & (a[:, 0] < (tx + 1) * veg.TILE)).all())
        self.assertTrue(((a[:, 4] >= 0) & (a[:, 4] <= 1)).all() and (a[:, 3] >= 0).all())
        self.assertEqual(js.biome[:2], [0, 0])
        import climate
        self.assertEqual(js.biome[2], int(climate.koppen_at(LAT, LON)))     # (47: the ground cover's climate)
        empty = veg.tile_items(f, tx + 40, ty + 40, v, lambda k: True, ground, as_json=True)
        self.assertEqual((empty, empty.audio), ("[]", []))         # (no items: still its set)
        self.assertEqual(empty.biome[:2], [0, 0])

    def test_dense_tile_sends_its_lowest_ranks(self):
        # GitHub #66: Bodø's forest tiles held 10-20k items each; a tile sends TILE_ROWS_MAX at most, the lowest ranks
        md = FakeMapData()
        v = veg.Vegetation(md, None)
        f = geodesy.EnuFrame(LAT, LON)
        items = v.cell(KEY)
        e, n, _ = f.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
        tx, ty = int(np.floor(e[0] / veg.TILE)), int(np.floor(n[0] / veg.TILE))
        ground = lambda la, lo: np.full(np.shape(la), 12.0)        # noqa: E731
        full = veg.tile_items(f, tx, ty, v, lambda k: True, ground)
        self.assertGreater(len(full), 20)
        old = veg.TILE_ROWS_MAX
        veg.TILE_ROWS_MAX = 10
        try:
            capped = veg.tile_items(f, tx, ty, v, lambda k: True, ground)
        finally:
            veg.TILE_ROWS_MAX = old
        self.assertEqual(len(capped), 10)
        lowest = sorted(r[7] for r in full)[:10]
        self.assertEqual(sorted(r[7] for r in capped), lowest)
        self.assertEqual([r for r in full if r in capped], capped, "in the tile's own order")


    def test_rocks_on_bare_ground_follow_its_slope(self):
        # the Bonneville Salt Flats had a rock every ~75 m2 (the user, 2026-10-20): none on flat bare ground
        class Bare(Raster):
            def sample(self, lon, lat):
                return np.full(np.shape(lon), veg.WC["bare"], np.uint8)

        class Ground:
            def __init__(self, grade):
                self.grade = grade

            def sample(self, lat, lon, zoom):
                return np.asarray(lat, np.float64) * 111320.0 * self.grade

        def rocks(dem):
            md = FakeMapData()
            md.cd.layers["landcover"] = Bare(None, 0, 0, 1)
            v = veg.Vegetation(md, None)
            v.dem = dem
            it = v.cell(KEY)
            return int(np.isin(it.group, (veg.G_ROCK, veg.G_DESERT_ROCK)).sum()), len(it)
        none, _ = rocks(None)
        self.assertGreater(none, 100)
        flat, n_flat = rocks(Ground(0.0))
        self.assertEqual(flat, 0, "a salt pan: bare")
        steep, _ = rocks(Ground(0.2))
        self.assertEqual(steep, none, "a slope over ROCK_SLOPE: every rock")
        some, _ = rocks(Ground(0.06))
        self.assertTrue(0 < some < none, "half way: some")


    def test_no_canopy_trees_on_barren_ground(self):
        # the canopy map misread the Bonneville Salt Flats' bright salt as ~19k trees up to 21 m: on bare ground with no
        # vegetated land within BARREN_NEAR_M, its tops are dropped
        class Cover(Raster):
            def sample(self, lon, lat):
                return np.full(np.shape(lon), self.data, np.uint8)
        md = FakeMapData()
        md.cd.layers["landcover"] = Cover(veg.WC["bare"], 0, 0, 1)
        it = veg.Vegetation(md, None).cell(KEY)
        self.assertEqual(int((it.kind == veg.KIND_TREE).sum()), 0)
        md.cd.layers["landcover"] = Cover(veg.WC["grass"], 0, 0, 1)
        self.assertGreater(int((veg.Vegetation(md, None).cell(KEY).kind == veg.KIND_TREE).sum()), 0, "on grass: kept")


class LatitudeTest(unittest.TestCase):
    """The canopy raster and the scatter grids are in Web Mercator units: the same pixels cover cos(lat) as much ground.
    A flat forest at 69 N had ~4.5x the trees per km2 of the same forest at 39 N, and its flat crowns' tops stood on a
    lattice. Now about the same density, and no lattice."""

    @staticmethod
    def density(lat, lon, dx):
        key = mapcells.cell_of(lat, lon)
        lon0, lat0, lon1, lat1 = key.bounds()
        cx, cy = veg._to3857((lon0 + lon1) / 2, (lat0 + lat1) / 2)
        n = 360                                                   # (a window of the cell: the real raster's pixels)
        x0, y1 = cx - n * dx / 2, cy + n * dx / 2
        h = np.full((n, n), 12, np.uint8)                         # one flat 12 m forest (an upsampled canopy's plateau)

        class Trees(Raster):
            def sample(self, lon, lat):
                return np.full(np.shape(lon), 10, np.uint8)      # WorldCover tree cover

        layers = {"canopy": Raster(h, x0, y1, dx, nodata=255), "landcover": Trees(None, 0, 0, 1),
                  "buildings": Feats(3, []), "roads": Feats(2, []), "water": Feats(3, [])}
        cd = SimpleNamespace(bounds=key.bounds(), layers=layers)

        class MD:
            release = "t"

            def cell(self, k, layers=None, kind="demand"):
                if tuple(k)[1:] == (key.x, key.y):
                    return cd
                return SimpleNamespace(bounds=None, layers={"buildings": None, "roads": None, "water": None})
        it = veg.Vegetation(MD(), None).cell(key)
        trees = it.take(it.kind == veg.KIND_TREE)
        km2 = (n * dx * np.cos(np.radians((lat0 + lat1) / 2)) / 1000.0) ** 2   # the window's ground area
        return len(trees) / km2, trees

    def test_same_density_at_69_n_as_at_39_n(self):
        dx = 1.194                                                # (the z17 canopy raster's pixel: the same at both)
        d39, _ = self.density(39.29, -76.58, dx)
        d69, trees = self.density(69.0127, 28.6714, dx)
        self.assertGreater(d39, 0)
        self.assertLess(d69 / d39, 1.6, (d39, d69))
        self.assertGreater(d69 / d39, 0.6, (d39, d69))
        # no lattice: the tops of a flat crown were kept in the raster's order, rows and columns at one spacing
        lat = np.asarray(trees.lat)
        rows = np.unique(np.round((lat - lat.min()) * 1e5).astype(np.int64))
        self.assertGreater(len(rows), len(lat) ** 0.5 * 1.5, "tops on few rows: a lattice")

    def test_merc_k(self):
        self.assertAlmostEqual(veg._merc_k(veg.MERC_REF_LAT), 1.0, places=9)
        self.assertAlmostEqual(veg._merc_k(69.0), 2.137, places=2)
        self.assertAlmostEqual(veg._merc_k(-69.0), veg._merc_k(69.0), places=12)


class SpeciesTest(unittest.TestCase):
    """species_groups: Eurasia's birches / oaks / beeches and pines / spruces from the stock shapes, dead trees,
    the warm towns' palms, the rainforests' trees."""

    def g(self, group, lat, lon, lcls=10, h=14.0, elev=None, u=0.5, ub=None, uc=None, snag=0.9, palm=0.9):
        import climate
        la, lo = np.array([lat]), np.array([lon])
        k = climate.koppen_many(la, lo)
        return int(veg.species_groups(np.array([group], np.uint8), np.array([h]), la, lo, np.array([lcls]), k,
                                      None if elev is None else np.array([float(elev)]),
                                      np.array([u if ub is None else ub]), np.array([u if uc is None else uc]),
                                      np.array([snag]), np.array([palm]))[0])

    def test_conifers_pines_low_spruces_up(self):
        self.assertEqual(self.g(veg.G_CONIFER, 52.23, 21.0, elev=100, u=0.9), veg.G_PINE_EU, "Warsaw: pines")
        self.assertEqual(self.g(veg.G_CONIFER, 52.23, 21.0, elev=100, u=0.05), veg.G_SPRUCE, "a few spruces")
        self.assertEqual(self.g(veg.G_CONIFER, 49.25, 19.95, elev=1200, u=0.8), veg.G_SPRUCE, "the Tatras: spruces")
        self.assertEqual(self.g(veg.G_CONIFER, 52.23, 21.0, elev=None, u=0.9), veg.G_PINE_EU, "no DEM: the lowlands")

    def test_broadleaves_by_climate_and_height(self):
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, elev=100, u=0.1), veg.G_BIRCH)
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, elev=100, u=0.5), veg.G_OAK)
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, elev=100, u=0.9), veg.G_BEECH)
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, elev=100, u=0.6), veg.G_OAK, "lowland: an oak")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 49.2, 22.6, elev=900, u=0.6), veg.G_BEECH, "Bieszczady: a beech")
        for u in (0.1, 0.5, 0.95):
            self.assertEqual(self.g(veg.G_DECIDUOUS, 68.0, 25.0, elev=200, u=u), veg.G_BIRCH, "Lapland: birches")

    def test_the_americas_and_others_keep_theirs(self):
        # North America's broadleaves by its own shares (species.rs broad_share): Maryland's oaks, hardly any birches
        self.assertEqual(self.g(veg.G_DECIDUOUS, 39.3, -76.6, u=0.1), veg.G_OAK, "Maryland")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 39.3, -76.6, u=0.9), veg.G_BEECH, "its maples and beeches")
        # its conifers no longer the generic group (Douglas firs): mostly pines this far south
        self.assertEqual(self.g(veg.G_CONIFER, 39.3, -76.6, u=0.9), veg.G_PINE_EU, "Maryland's pines")
        self.assertEqual(self.g(veg.G_MEDITERRANEAN, 41.9, 12.5, u=0.1), veg.G_MEDITERRANEAN, "Rome's own trees")
        self.assertEqual(self.g(veg.G_PALM, 25.8, -80.2, lcls=50, palm=0.0), veg.G_PALM, "Miami")

    def test_rainforest(self):
        self.assertEqual(self.g(veg.G_DECIDUOUS, -3.1, -60.0, h=8.0), veg.G_TROPICAL, "Manaus: no oaks")
        self.assertEqual(self.g(veg.G_PALM, -3.1, -60.0, palm=0.9), veg.G_TROPICAL, "fewer palms in the forest")
        self.assertEqual(self.g(veg.G_PALM, -3.1, -60.0, palm=0.1), veg.G_PALM)
        self.assertEqual(self.g(veg.G_PALM, -3.1, -60.0, lcls=50, palm=0.9), veg.G_PALM, "in town as before")

    def test_warm_towns_palms(self):
        self.assertEqual(self.g(veg.G_MEDITERRANEAN, 41.39, 2.17, lcls=50, palm=0.05), veg.G_PALM_DRY, "Barcelona")
        self.assertEqual(self.g(veg.G_MEDITERRANEAN, 41.39, 2.17, lcls=50, palm=0.5), veg.G_MEDITERRANEAN)
        self.assertEqual(self.g(veg.G_MEDITERRANEAN, 41.39, 2.17, lcls=10, palm=0.05), veg.G_MEDITERRANEAN,
                         "not in the hills' woods")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 25.2, 55.27, lcls=50, palm=0.3), veg.G_PALM_DRY, "Dubai")
        self.assertNotEqual(self.g(veg.G_DECIDUOUS, 48.14, 11.58, lcls=50, palm=0.01), veg.G_PALM_DRY, "Munich: none")

    def test_dead_trees(self):
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, elev=100, u=0.5, snag=0.001), veg.G_SNAG_BROAD)
        self.assertEqual(self.g(veg.G_CONIFER, 52.23, 21.0, elev=100, u=0.9, snag=0.001), veg.G_SNAG_CONIFER)
        self.assertEqual(self.g(veg.G_CONIFER, 39.3, -76.6, snag=0.001), veg.G_SNAG_CONIFER, "everywhere temperate")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, lcls=50, u=0.5, snag=0.001), veg.G_OAK, "not in town")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 52.23, 21.0, h=25.0, u=0.5, snag=0.001), veg.G_OAK, "nor tall")

    def test_stands(self):
        """Trees a few metres apart mostly share a stand's value, trees far apart do not; uniform over many stands;
        the same for the same tree."""
        rng = np.random.default_rng(3)
        x0, y0 = 2338000.0, 6840000.0       # (Warsaw, Web Mercator)
        mx = x0 + rng.uniform(0, 4000, 20000)
        my = y0 + rng.uniform(0, 4000, 20000)
        gx, gy = (mx / 1.2).astype(np.int64), (my / 1.2).astype(np.int64)
        u = veg.stand_u(mx, my, gx, gy, 52.2, 51)
        self.assertTrue(np.array_equal(u, veg.stand_u(mx, my, gx, gy, 52.2, 51)))
        self.assertAlmostEqual(float(u.mean()), 0.5, delta=0.03)
        d = veg.stand_u(mx + 3.0, my, gx + 1, gy, 52.2, 51)
        self.assertGreater(float((np.abs(d - u) < 1e-12).mean()), 0.7, "neighbours in one stand")
        far = veg.stand_u(mx + 2000.0, my, gx, gy, 52.2, 51)
        self.assertLess(float((np.abs(far - u) < 1e-12).mean()), 0.05)


class SpeciesPlacesTest(unittest.TestCase):
    """species_groups by place: palms, redwoods, steppe junipers, plantations, the world's biomes; the open twins."""

    def test_palms_by_the_climate(self):
        import climate
        for (lat, lon), want in (((34.05, -118.25), veg.G_PALM_DRY), ((25.77, -80.19), veg.G_PALM),
                                 ((-3.1, -60.0), veg.G_PALM), ((41.39, 2.17), veg.G_PALM_DRY)):
            la, lo = np.array([lat]), np.array([lon])
            k = climate.koppen_many(la, lo)
            g = veg.species_groups(np.array([veg.G_PALM], np.uint8), np.array([12.0]), la, lo,
                                   np.array([veg.WC["built"]]), k, None, np.array([0.5]), np.array([0.5]),
                                   np.array([0.9]), np.array([0.1]))
            self.assertEqual(int(g[0]), want, (lat, lon, int(k[0])))

    def test_redwoods_only_in_their_fog_belt(self):
        import climate
        for (lat, lon), want in (((41.2, -124.0), veg.G_REDWOOD), ((37.9, -122.6), veg.G_REDWOOD),
                                 ((46.8, -121.7), veg.G_PINE_WEST), ((33.7, -84.4), veg.G_PINE_WEST)):
            la, lo = np.array([lat]), np.array([lon])
            g = veg.species_groups(np.array([veg.G_PINE_WEST], np.uint8), np.array([32.0]), la, lo,
                                   np.array([veg.WC["tree"]]), climate.koppen_many(la, lo), None, np.array([0.5]),
                                   np.array([0.5]), np.array([0.9]), np.array([0.9]))
            self.assertEqual(int(g[0]), want, (lat, lon))

    def test_steppe_junipers(self):
        import climate
        for (lat, lon), lc, want in (((39.9, 32.9), "grass", veg.G_JUNIPER), ((39.9, 32.9), "tree", None),
                                     ((52.2, 21.0), "grass", None), ((48.0, 68.0), "grass", None),
                                     ((40.6, -2.6), "shrub", veg.G_JUNIPER)):
            la, lo = np.array([lat]), np.array([lon])
            k = climate.koppen_many(la, lo)
            g = veg.species_groups(np.array([veg.G_DECIDUOUS], np.uint8), np.array([6.0]), la, lo,
                                   np.array([veg.WC[lc]]), k, None, np.array([0.5]), np.array([0.5]),
                                   np.array([0.9]), np.array([0.1]))
            if want is None:
                self.assertNotEqual(int(g[0]), veg.G_JUNIPER, (lat, lon, lc))
            else:
                self.assertEqual(int(g[0]), want, (lat, lon, lc, int(k[0])))

    def test_eucalypt_plantations(self):
        """Portugal's and Galicia's eucalypt plantations: whole stands of the lowland forest."""
        import climate
        tree, built = veg.WC["tree"], veg.WC["built"]
        for (lat, lon), grp, lc, elev, u, want in (
                ((40.64, -8.45), veg.G_MEDITERRANEAN, tree, 80, 0.1, True),      # Aveiro's hills
                ((42.88, -8.55), veg.G_DECIDUOUS, tree, 250, 0.1, True),         # Santiago de Compostela
                ((43.30, -8.30), veg.G_CONIFER, tree, None, 0.2, True),          # A Coruna, no DEM
                ((40.64, -8.45), veg.G_MEDITERRANEAN, tree, 80, 0.8, False),     # a stand of the rest
                ((40.64, -8.45), veg.G_MEDITERRANEAN, built, 80, 0.1, False),    # not in town
                ((40.32, -7.61), veg.G_CONIFER, tree, 1500, 0.1, False),         # Serra da Estrela: frost
                ((38.57, -7.91), veg.G_MEDITERRANEAN, tree, 250, 0.2, False),    # the Alentejo's montado
                ((52.23, 21.0), veg.G_DECIDUOUS, tree, 100, 0.0, False)):        # Warsaw
            la, lo = np.array([lat]), np.array([lon])
            g = veg.species_groups(np.array([grp], np.uint8), np.array([14.0]), la, lo, np.array([lc]),
                                   climate.koppen_many(la, lo), None if elev is None else np.array([float(elev)]),
                                   np.array([0.5]), np.array([0.5]), np.array([0.9]), np.array([0.9]),
                                   u_stand=np.array([u]))
            self.assertEqual(int(g[0]) == veg.G_EUCALYPTUS, want, (lat, lon, elev, u))
        # (the share itself: 0.45 of the stands in the western lowlands, species.rs EUC_SHARE)
        n = 2000
        la, lo = np.full(n, 40.6), np.full(n, -8.5)
        g = veg.species_groups(np.full(n, veg.G_MEDITERRANEAN, np.uint8), np.full(n, 14.0), la, lo,
                               np.full(n, tree, np.uint8), climate.koppen_many(la, lo), np.full(n, 100.0),
                               np.full(n, 0.5), np.full(n, 0.5), np.full(n, 0.9), np.full(n, 0.9),
                               u_stand=(np.arange(n) + 0.5) / n)
        self.assertAlmostEqual(float(np.mean(g == veg.G_EUCALYPTUS)), 0.45, delta=0.01)

    def test_world_biomes(self):
        """the biome rules (species.rs world_group): savannas' acacias, the tropics' rainforest trees, the tropics' and the south's pines,
        the laurel forests, the south's beeches, the maritime pines."""
        import climate
        tree, grass = veg.WC["tree"], veg.WC["grass"]
        for (lat, lon), grp, lc, elev, us, want, where in (
                ((13.5, 2.1), veg.G_DECIDUOUS, grass, 200, 0.5, veg.G_SAVANNA, "Niamey's savanna"),
                ((13.5, 2.1), veg.G_TROPICAL, grass, 200, 0.5, veg.G_SAVANNA, "regional's tropical tree there"),
                ((-2.5, 37.5), veg.G_DECIDUOUS, grass, 1200, 0.5, veg.G_SAVANNA, "Kenya's"),
                ((-15.8, -47.9), veg.G_DECIDUOUS, tree, 1100, 0.5, veg.G_SAVANNA, "the Cerrado"),
                ((-3.1, -60.0), veg.G_DECIDUOUS, tree, 50, 0.5, veg.G_TROPICAL, "the Amazon"),
                ((22.5, 79.0), veg.G_DECIDUOUS, tree, 400, 0.5, veg.G_TROPICAL, "the Deccan's forests"),
                ((-41.0, -72.5), veg.G_DECIDUOUS, tree, 300, 0.1, veg.G_LAUREL, "Valdivia's evergreen forest"),
                ((-41.0, -72.5), veg.G_DECIDUOUS, tree, 300, 0.95, veg.G_BEECH, "and its Nothofagus"),
                ((-45.0, -71.5), veg.G_DECIDUOUS, tree, 600, 0.95, veg.G_BEECH, "Patagonia's lenga"),
                ((25.0, 113.0), veg.G_DECIDUOUS, tree, 300, 0.2, veg.G_LAUREL, "southern China"),
                ((31.5, 130.5), veg.G_DECIDUOUS, tree, 100, 0.2, veg.G_LAUREL, "Kyushu"),
                ((52.2, 21.0), veg.G_DECIDUOUS, tree, 100, 0.01, None, "Warsaw: no laurels"),
                ((-38.4, 176.6), veg.G_CONIFER, tree, 400, 0.5, veg.G_PINE_WEST, "Kaingaroa's radiata pines"),
                ((14.5, -86.5), veg.G_CONIFER, tree, 900, 0.5, veg.G_PINE_WEST, "Honduras' pines"),
                ((44.2, -0.8), veg.G_CONIFER, tree, 50, 0.5, veg.G_PINE_MARITIME, "the Landes"),
                ((42.9, -8.5), veg.G_CONIFER, tree, 250, 0.99, veg.G_PINE_MARITIME, "Galicia"),
                ((53.6, 17.9), veg.G_CONIFER, tree, 120, 0.5, None, "Bory Tucholskie: Scots pines"),
                ((-37.5, 145.5), veg.G_DECIDUOUS, tree, 400, 0.99, veg.G_EUCALYPTUS, "Victoria's forests")):
            la, lo = np.array([lat]), np.array([lon])
            g = int(veg.species_groups(np.array([grp], np.uint8), np.array([14.0]), la, lo, np.array([lc]),
                                       climate.koppen_many(la, lo), np.array([float(elev)]), np.array([0.5]),
                                       np.array([0.9]), np.array([0.9]), np.array([0.9]), u_stand=np.array([us]))[0])
            if want is None:
                self.assertNotIn(g, (veg.G_LAUREL, veg.G_PINE_MARITIME, veg.G_PINE_WEST), where)
            else:
                self.assertEqual(veg.GROUPS[g], veg.GROUPS[want], where)
        self.assertEqual(int(veg.zones(np.array([-34.0]), np.array([-71.2]))[0]), veg.ZONE_MED, "Chile's matorral")
        self.assertEqual(int(veg.zones(np.array([-33.9]), np.array([18.5]))[0]), veg.ZONE_MED, "the Cape")
        self.assertEqual(int(veg.zones(np.array([34.05]), np.array([-118.25]))[0]), 0, "California: its own groups")

    def test_world_groups_in_the_mod(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        mod = os.path.join(root, "mod/beamng_earth/lua/ge/extensions/beamngEarth")
        lua = open(os.path.join(mod, "trees.lua"), encoding="utf-8").read()
        signs = open(os.path.join(mod, "townsigns.lua"), encoding="utf-8").read()
        for name in ("savanna", "laurel", "pine_maritime"):
            self.assertIn(f"\n  {name} = {{", lua, name)
            self.assertIn(f"{name} = true", signs, name)

    def test_no_mossy_forest_trees_in_the_open(self):
        g = veg.open_groups(np.array([veg.G_OAK, veg.G_DECIDUOUS, veg.G_SNAG_BROAD, veg.G_SNAG_CONIFER, veg.G_BEECH,
                                      veg.G_OAK], np.uint8), np.array([1, 1, 1, 1, 1, 0], bool))
        self.assertEqual(g.tolist(), [veg.G_DECIDUOUS_OPEN, veg.G_DECIDUOUS_OPEN, veg.G_DECIDUOUS_OPEN,
                                      veg.G_CONIFER_OPEN, veg.G_BEECH_OPEN, veg.G_OAK])
        md = FakeMapData()
        it = veg.Vegetation(md, None).cell(KEY)
        trees = it.take(it.kind == veg.KIND_TREE)
        rlon, rlat = md.lonlat(100, 400)
        d = np.hypot((trees.lon - rlon) * 85000, (trees.lat - rlat) * 111000)
        self.assertEqual(int(trees.group[np.argmin(d)]), veg.G_DECIDUOUS_OPEN, "the street tree")
        self.assertIn(int(trees.group[np.argmax(d)]), (veg.G_DECIDUOUS, veg.G_BIRCH, veg.G_OAK, veg.G_BEECH),
                      "the free crown, 300 m off: a forest broadleaf (36: by its species)")
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "mod/beamng_earth/lua/ge/extensions/beamngEarth/trees.lua")
        lua = open(path, encoding="utf-8").read()
        for name in veg.GROUPS:                     # every open twin (species.rs open_groups) the mod's catalog makes
            if name.endswith("_open"):
                self.assertIn(f"'{name[:-5]}'", lua[lua.index("M.FOREST_ONLY"):], name)

    def test_the_mod_has_every_species(self):
        """Every group the species rules can give (species.rs) has its shapes in the mod's catalogue: an unknown one is
        drawn as a generic broadleaf."""
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "mod/beamng_earth/lua/ge/extensions/beamngEarth/trees.lua")
        with open(path, encoding="utf-8") as f:
            lua = f.read()
        for g in (veg.G_BIRCH, veg.G_OAK, veg.G_BEECH, veg.G_PINE_EU, veg.G_SPRUCE, veg.G_SNAG_BROAD, veg.G_SNAG_CONIFER,
                  veg.G_PALM_DRY, veg.G_REDWOOD, veg.G_SAVANNA, veg.G_LAUREL, veg.G_PINE_MARITIME, veg.G_OAK_VETERAN,
                  veg.G_BIRCH_CLUMP, veg.G_OAK_CLUMP, veg.G_BEECH_CLUMP):
            self.assertRegex(lua, rf"\n  {veg.GROUPS[g]} = \{{", veg.GROUPS[g])

class PlantationTest(unittest.TestCase):
    """New Zealand's mapped needle-leaved forests are pines."""

    def groups(self, leaf_type):
        import json
        from unittest import mock
        md = FakeMapData()
        if leaf_type:
            w, s, e, n = KEY.bounds()
            f = Feats(3, [[(w, s), (e, s), (e, n), (w, n), (w, s)]], ["forest"])
            f.attrs["tags"] = np.array([json.dumps({"leaf_type": leaf_type})], object)
            md.cd.layers["land"] = f
        # (New Zealand moved over the fake cell at Baltimore; its mix all broad-leaved, so a pine is the forest's)
        with mock.patch.object(veg, "NZ_BOX", (39.0, -77.0, 40.0, -76.0)), \
                mock.patch.object(veg, "NZ_MIX", ((1.0, 0.0, 0.0, 0.0),) * len(veg.NZ_MIX)), \
                mock.patch.object(veg, "NZ_PLANTATION_PINE", 1.0):
            it = veg.Vegetation(md, None).cell(KEY)
        trees = it.take(it.kind == veg.KIND_TREE)
        self.assertGreater(len(trees), 0)
        return set(trees.group.tolist())

    def test_needle_leaved_forest_is_pine(self):
        self.assertEqual(self.groups("needleleaved"), {veg.G_NZ_PINE})
        for other in ("broadleaved", None):
            self.assertNotIn(veg.G_NZ_PINE, self.groups(other), other)


class RegionalTest(unittest.TestCase):
    def g(self, group, h, lat, lon, lcls, u=0.9):
        return int(veg.regional(np.array([group]), np.array([h]), np.array([lat]), np.array([lon]),
                                np.array([lcls]), np.array([u]))[0])

    def test_regions(self):
        self.assertEqual(self.g(veg.G_DECIDUOUS, 12, 39.3, -76.6, 10), veg.G_DECIDUOUS, "the east keeps its trees")
        self.assertEqual(self.g(veg.G_CONIFER, 20, 37.7, -119.6, 10), veg.G_PINE_WEST, "Sierra conifers: pines")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 5, 38.6, -109.5, 20), veg.G_JUNIPER, "Moab scrub trees: junipers")
        self.assertEqual(self.g(veg.G_ROCK, 1, 38.6, -109.5, 60), veg.G_DESERT_ROCK)
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 25.8, -80.2, 50, u=0.1), veg.G_PALM, "Miami street trees")
        # GitHub #110: Houston and Austin are live oaks and loblolly pines, few palms; the Rio Grande Valley's are palms
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 29.76, -95.37, 50, u=0.1), veg.G_DECIDUOUS, "Houston street trees")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 30.27, -97.74, 50, u=0.3), veg.G_DECIDUOUS, "Austin")
        self.assertEqual(self.g(veg.G_CONIFER, 20, 30.3, -95.5, 10), veg.G_PINE_WEST, "East Texas pines")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 26.2, -98.2, 50, u=0.1), veg.G_PALM, "McAllen street trees")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 25.8, -80.2, 50, u=0.9), veg.G_DECIDUOUS)

    def test_mediterranean(self):
        """The Mediterranean basin's Cs climates take Italy's trees (holm / cork oaks, olives, maritime pines,
        cypresses) for most broadleaves and conifers; Munich and California keep theirs."""
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 41.9, 12.5, 50, u=0.5), veg.G_MEDITERRANEAN, "Rome")
        # off town a conifer stays one (the maritime and Aleppo pines, species_groups); in town Italy's trees
        self.assertEqual(self.g(veg.G_CONIFER, 15, 43.3, 5.37, 10, u=0.5), veg.G_CONIFER, "Marseille's pines")
        self.assertEqual(self.g(veg.G_CONIFER, 15, 43.3, 5.37, 50, u=0.5), veg.G_MEDITERRANEAN, "Marseille in town")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 41.9, 12.5, 10, u=0.95), veg.G_DECIDUOUS, "a share stays")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 48.14, 11.58, 50, u=0.1), veg.G_DECIDUOUS, "Munich")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 34.05, -118.25, 10, u=0.5), veg.G_OAK_WEST, "California")
        self.assertEqual(self.g(veg.G_SHRUB, 1, 41.9, 12.5, 10, u=0.1), veg.G_SHRUB, "bushes are not trees")
        # by the ecoregions: North Africa's and the Adriatic's maquis in, Galicia's oak woods out
        self.assertEqual(self.g(veg.G_DECIDUOUS, 6, 36.8, 10.18, 50, u=0.5), veg.G_MEDITERRANEAN, "Tunis")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 14, 43.5, 16.44, 50, u=0.5), veg.G_MEDITERRANEAN, "Split")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 9, 42.88, -8.55, 10, u=0.5), veg.G_DECIDUOUS, "Santiago")

    def test_mediterranean_evergreen_share(self):
        """off town the evergreen broadleaves by the ecoregion's inventory share (ECO_EVERGREEN)."""
        n = 4000
        u = (np.arange(n) + 0.5) / n
        for (lat, lon), lo, hi, where in (((38.5, -7.5), 0.75, 1.0, "the Alentejo's cork and holm oaks"),
                                          ((43.0, 12.0), 0.0, 0.2, "Umbria's deciduous oaks")):
            g = veg.regional(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, 10.0), np.full(n, lat),
                             np.full(n, lon), np.full(n, veg.WC["tree"], np.uint8), u)
            share = float(np.mean(g == veg.G_MEDITERRANEAN))
            self.assertTrue(lo <= share <= hi, f"{where}: {share:.2f}")

    def test_more_regional_trees(self):
        """2026-11-10 asset survey: Australia's eucalypts, temperate Europe's riverside poplars, the Mojave's creosote."""
        self.assertEqual(self.g(veg.G_DECIDUOUS, 15, -35.3, 149.1, 10, u=0.5), veg.G_EUCALYPTUS, "Canberra")
        self.assertEqual(self.g(veg.G_CONIFER, 20, -37.8, 145.0, 10, u=0.95), veg.G_CONIFER, "a share stays (pines)")
        self.assertEqual(self.g(veg.G_DECIDUOUS, 15, -12.4, 130.8, 10, u=0.5), veg.G_EUCALYPTUS, "Darwin's savanna")

        def rip(lat, lon, group=veg.G_DECIDUOUS, u=0.2, near=True, lc=veg.WC["grass"]):
            return int(veg.regional(np.array([group]), np.array([18.0]), np.array([lat]), np.array([lon]),
                                    np.array([lc]), np.array([u]), riparian=np.array([near]))[0])
        self.assertEqual(rip(47.4, 0.7), veg.G_POPLAR, "the Loire's banks")
        self.assertEqual(rip(47.4, 0.7, lc=veg.WC["built"]), veg.G_POPLAR, "a riverside town")
        self.assertEqual(rip(49.15, 22.48, lc=veg.WC["tree"]), veg.G_DECIDUOUS,
                         "a forest stream: no Lombardy poplars (Bieszczady)")
        self.assertEqual(rip(47.4, 0.7, near=False), veg.G_DECIDUOUS, "away from water")
        self.assertEqual(rip(47.4, 0.7, u=0.6), veg.G_DECIDUOUS, "a share only")
        self.assertEqual(rip(47.4, 0.7, group=veg.G_CONIFER), veg.G_CONIFER, "broadleaves only")
        self.assertEqual(rip(39.3, -76.6), veg.G_DECIDUOUS, "not in America")
        self.assertEqual(self.g(veg.G_SHRUB, 1, 35.0, -116.0, 20, u=0.3), veg.G_CREOSOTE, "the Mojave")
        self.assertEqual(self.g(veg.G_SHRUB, 1, 38.6, -109.5, 20, u=0.3), veg.G_DESERT_SHRUB, "Moab: cold desert")

    def nz(self, group, lat, lon=175.0, lcls="tree", n=20000):
        rng = np.random.default_rng(5)
        return veg.nz_groups(np.full(n, group, np.uint8), np.full(n, lat), np.full(n, lon),
                             np.full(n, veg.WC[lcls], np.uint8), rng.random(n), rng.random(n))

    def test_new_zealand_trees(self):
        """Northern conifers and oaks are not New Zealand's; tropical in the north only."""
        for lat, want in ((-35.0, (0.65, 0.12, 0.15, 0.08)), (-39.5, (0.45, 0.35, 0.15, 0.05)),
                          (-45.9, (0.05, 0.75, 0.20, 0.00))):
            for g in (veg.G_DECIDUOUS, veg.G_CONIFER):
                got = self.nz(g, lat)
                for group, share in zip(veg.NZ_TREES, want):
                    self.assertAlmostEqual(float(np.mean(got == group)), share, delta=0.02, msg=(lat, group))
        self.assertFalse(np.any(self.nz(veg.G_DECIDUOUS, -43.6) == veg.G_NZ_PALM), "no palms by Christchurch")
        for m in veg.NZ_MIX:
            self.assertAlmostEqual(sum(m), 1.0)
        for lat, share in ((-36.0, 0.10), (-45.5, 0.35)):
            self.assertAlmostEqual(float(np.mean(self.nz(veg.G_CONIFER, lat, lcls="built") == veg.G_DECIDUOUS)), share,
                                   delta=0.02, msg="towns keep some European trees")

    def test_new_zealand_bushes_and_rocks(self):
        north, south = self.nz(veg.G_SHRUB, -35.0), self.nz(veg.G_DESERT_SHRUB, -45.9)
        self.assertTrue(np.all(north == veg.G_NZ_SHRUB_NORTH))
        self.assertTrue(np.all(south == veg.G_NZ_SHRUB_SOUTH), "no desert bushes")

    def test_nz_keeps_a_mapped_leaf_type(self):
        n = 20000
        u, town_u = np.random.default_rng(1).random(n), np.ones(n)
        said = np.ones(n, bool)
        for lcls in ("tree", "built"):
            got = veg.nz_groups(np.full(n, veg.G_CONIFER, np.uint8), np.full(n, -36.0), np.full(n, 175.0),
                                np.full(n, veg.WC[lcls]), u, np.zeros(n), said)
            self.assertTrue(np.all(got == veg.G_NZ_PINE), "needle-leaved: a pine, in town too")
        got = veg.nz_groups(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, -36.0), np.full(n, 175.0),
                            np.full(n, veg.WC["tree"]), u, town_u, said)
        self.assertEqual(set(got.tolist()), {veg.G_NZ_BROADLEAF, veg.G_NZ_EVERGREEN}, "broad-leaved: no pine, no palm")
        self.assertAlmostEqual(float(np.mean(got == veg.G_NZ_BROADLEAF)), 0.65 / 0.77, delta=0.02)

    def test_nz_palms_without_heights_leave_the_cell_short(self):
        import revisit

        class Dem:
            def sample(self, lat, lon, zoom):
                raise OSError("offline")
        v = veg.Vegetation(None, None)
        v.dem, v._tl.short = Dem(), False
        n = 2000
        u = np.random.default_rng(1).random(n)
        with revisit.scope() as b:
            v._nz(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, -36.0), np.full(n, 175.0),
                  np.full(n, veg.WC["tree"]), u, np.ones(n))
        self.assertTrue(v._tl.short)
        self.assertFalse(b.complete)
        self.assertTrue(np.all(self.nz(veg.G_DESERT_ROCK, -39.0) == veg.G_ROCK))
        self.assertTrue(np.all(self.nz(veg.G_ROCK, -39.0) == veg.G_ROCK))

    def test_new_zealand_only(self):
        for lat, lon in ((-33.9, 151.2), (-42.9, 147.3), (39.3, -76.6)):
            for g in (veg.G_DECIDUOUS, veg.G_SHRUB, veg.G_DESERT_SHRUB):
                self.assertTrue(np.all(self.nz(g, lat, lon, n=100) == g), (lat, lon, g))

    def test_new_zealand_box_holds_no_other_land(self):
        """NZ_BOX (south of 34 S, 166-179 E) takes in no other island group: Hawaii is north of the equator, Chatham
        and Pitt lie east of the antimeridian (generic, as in the buildings and surface), Norfolk and Lord Howe north
        of 34 S, the subantarctic islands south of 47.6 S. Every group stays there; New Zealand's ends are inside."""
        others = ((21.31, -157.86), (22.07, -159.5), (19.72, -155.08), (-43.95, -176.56), (-44.27, -176.2),
                  (-29.03, 167.95), (-31.55, 159.08), (-18.14, 178.44), (-21.14, -175.2), (-22.27, 166.45),
                  (-29.25, -177.9), (-54.5, 158.94), (-50.7, 166.1), (-49.68, 178.77), (-42.88, 147.33),
                  (-33.87, 151.21), (-45.57, -72.07), (-54.8, -68.3), (-33.92, 18.42), (-37.0, -12.3))
        every = np.arange(len(veg.GROUPS), dtype=np.uint8)
        n = len(every)
        for lat, lon in others:
            for lcls in ("tree", "built", "shrub", "bare"):
                got = veg.nz_groups(every, np.full(n, lat), np.full(n, lon), np.full(n, veg.WC[lcls], np.uint8),
                                    np.linspace(0, 0.99, n), np.linspace(0.99, 0, n), np.ones(n, bool))
                np.testing.assert_array_equal(got, every, err_msg=f"{lat}, {lon}, {lcls}")
        for lat, lon in ((-34.43, 172.68), (-36.85, 174.76), (-38.66, 178.02), (-41.29, 174.78), (-43.53, 172.64),
                         (-46.41, 168.35), (-46.9, 168.13)):
            self.assertTrue(np.all(self.nz(veg.G_SHRUB, lat, lon, n=100) != veg.G_SHRUB), (lat, lon))

    def test_new_zealand_palms_stay_low(self):
        v = veg.Vegetation.__new__(veg.Vegetation)
        v._tl = __import__("threading").local()

        class Hills:
            def sample(self, lat, lon, zoom):
                return np.where(np.asarray(lon) > 175.0, 600.0, 20.0)
        v.dem = Hills()
        n = 4000
        rng = np.random.default_rng(5)
        lon = np.where(np.arange(n) % 2, 175.5, 174.5)
        got = v._nz(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, -36.0), lon, np.full(n, veg.WC["tree"]),
                    rng.random(n), rng.random(n))
        self.assertFalse(np.any((got == veg.G_NZ_PALM) & (lon > 175.0)))
        self.assertTrue(np.any((got == veg.G_NZ_PALM) & (lon < 175.0)))

    def test_beyond_north_america(self):
        """2026-10-15: Douglas firs in Punjab's fields; the Sahara's bushes were the East's."""
        self.assertLess(float(veg._conifer_share(30.9, 75.8)), 0.1, "Punjab: hardly any conifers")
        self.assertLess(float(veg._conifer_share(-1.3, 36.8)), 0.05, "Nairobi")
        self.assertGreaterEqual(float(veg._conifer_share(61.0, 10.0)), 0.6, "Norway")
        # the leaf type map (leaftype.py) where it has forest, the coarse rule elsewhere
        self.assertGreater(float(veg._conifer_share(44.2, -0.8)), 0.8, "the Landes' pines")
        self.assertGreater(float(veg._conifer_share(53.6, 17.9)), 0.8, "Bory Tucholskie")
        self.assertLess(float(veg._conifer_share(49.2, 22.5)), 0.3, "the Bieszczady's beeches")
        self.assertGreater(float(veg._conifer_share(32.5, -83.5)), 0.6, "Georgia's loblolly pines (FIA: pine types 45 % statewide)")
        self.assertLess(float(veg._conifer_share(43.0, 12.0)), 0.2, "Umbria's oaks")
        # (the coarse rule: 0.2 at 38 S outside North America, 0.02 in the tropics)
        self.assertGreaterEqual(float(veg._conifer_share(-38.4, 176.6)), 0.2,
                                "Kaingaroa's radiata pines: no less than the coarse rule south of the tropics")
        self.assertEqual(float(veg._conifer_share(0.0, -30.0)), 0.02, "no forest about: the coarse rule")
        self.assertEqual(self.g(veg.G_SHRUB, 1, 22.3, -4.6, 60), veg.G_DESERT_SHRUB, "the Sahara")
        self.assertEqual(self.g(veg.G_ROCK, 1, -25.0, 133.0, 20), veg.G_DESERT_ROCK, "inner Australia")
        self.assertEqual(self.g(veg.G_SHRUB, 1, 52.0, 5.0, 20), veg.G_SHRUB, "Dutch shrubland: no desert")

    def test_the_species_move_no_tree(self):
        """The species rules choose the trees' groups; where they stand, how high and how turned is as without them."""
        from unittest import mock
        key, md, dem = ElsewhereParityTest.place(LAT, LON)
        got = []
        for on in (True, False):
            v = veg.Vegetation(md, None)
            v.dem = dem
            with mock.patch.object(veg.Vegetation, "_species", veg.Vegetation._species if on else
                                   lambda self, group, *a, **k: group):
                it = v.cell(key)
            got.append(it.take(~np.isin(it.group, veg.CLUMP_GROUPS)))
        a, b = got
        for field in ("lon", "lat", "height", "radius", "rank", "yaw", "kind"):
            np.testing.assert_array_equal(getattr(a, field), getattr(b, field), err_msg=field)
        self.assertTrue((a.group != b.group).any())

    def test_a_mapped_leaf_type_over_the_share(self):
        import natural
        code = np.array([natural.LEAF_NEEDLE, natural.LEAF_MIXED, natural.LEAF_BROAD, 0], np.uint8)
        np.testing.assert_allclose(veg._leaf_share(code, np.array([.04, .04, .15, .15])), [.9, .5, .1, .15])


class DilateTest(unittest.TestCase):
    def test_grows_by_r_in_both_axes(self):
        m = np.zeros((9, 9), bool)
        m[4, 4] = True
        d = veg._dilate(m, 2)
        self.assertEqual(int(d.sum()), 25)
        self.assertTrue(d[2:7, 2:7].all())


class GrassClimateTest(unittest.TestCase):
    """grass_climate: the Koppen class, + GRASS_OCEANIC for a dry-summer climate among temperate forests."""

    def test_places(self):
        import climate
        for lat, lon, k, oceanic, where in ((42.88, -8.55, 9, True, "Santiago"), (47.6, -122.3, 9, True, "Seattle"),
                                            (37.8, -122.4, 9, False, "San Francisco"), (40.9, -4.1, 9, False, "Segovia"),
                                            (52.23, 21.0, None, False, "Warsaw")):
            got = int(climate.koppen_at(lat, lon))
            if k is not None:
                self.assertEqual(got, k, where)
            self.assertEqual(veg.grass_climate(got, lat, lon), got + (veg.GRASS_OCEANIC if oceanic else 0), where)


class PalmFitTest(unittest.TestCase):
    """The town palms by the sea and low (species.rs palm_factor): none on Valensole's plateau (550 m), full on the
    coast."""

    @staticmethod
    def palms(lat, lon, elev, koppen=None):
        """The share of a town's broadleaves (built land cover) that are palms there."""
        import climate
        n = 2000
        la, lo = np.full(n, lat), np.full(n, lon)
        k = climate.koppen_many(la, lo) if koppen is None else np.full(n, koppen)
        g = veg.species_groups(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, 10.0), la, lo,
                               np.full(n, veg.WC["built"], np.uint8), k, None if elev is None else np.full(n, elev),
                               np.full(n, 0.5), np.full(n, 0.5), np.full(n, 0.9), (np.arange(n) + 0.5) / n)
        return float(np.mean(np.isin(g, (veg.G_PALM, veg.G_PALM_DRY))))

    def test_places(self):
        self.assertEqual(self.palms(43.836, 5.986, 550.0), 0.0, "Valensole: a cold plateau")
        nice = self.palms(43.70, 7.27, 10.0)
        self.assertGreater(nice, 0.0, "Nice: the coast")
        seville = self.palms(37.39, -5.99, 10.0)
        self.assertGreater(seville, 0.0, "Seville: inland but low, palms in plenty")
        self.assertLess(seville, self.palms(36.72, -4.42, 10.0) + 1e-9, "fewer than Malaga's, on the coast")
        self.assertEqual(self.palms(40.42, -3.70, 650.0), 0.0, "Madrid: high")
        self.assertEqual(self.palms(37.18, -3.60, 700.0), 0.0, "Granada: high")
        self.assertGreater(self.palms(31.63, -8.0, None, koppen=4), 0.0, "a hot desert's oasis: any distance")


class VeteranOakTest(unittest.TestCase):
    """A rare veteran oak inside loose broadleaf woods (veteran_oaks), never in the open or a dense stand."""

    def test_cover(self):
        m = np.zeros((10, 10), bool)
        m[:, :5] = True
        c = veg._cover_near(np.where(m, 3.0, 2.9), 3.0, 1, np.array([5, 5, 5, 0]), np.array([0, 4, 9, 0]))
        self.assertEqual(list(c), [1.0, 2 / 3, 0.0, 1.0])        # (the window clipped at the edges)

    def test_rules(self):
        n = 8
        g = np.array([veg.G_OAK, veg.G_DECIDUOUS, veg.G_OAK, veg.G_DECIDUOUS_OPEN, veg.G_OAK, veg.G_BEECH, veg.G_OAK,
                      veg.G_OAK], np.uint8)
        h = np.array([13.0, 15.0, 13.0, 13.0, 25.0, 13.0, 13.0, 13.0])
        lat = np.array([50.0] * 7 + [10.0])
        lc = np.full(n, veg.WC["tree"], np.uint8)
        cover = np.array([0.4, 0.5, 0.9, 0.4, 0.4, 0.4, 0.4, 0.4])
        u = np.array([0.01, 0.02, 0.01, 0.01, 0.01, 0.01, 0.5, 0.01])
        out = veg.veteran_oaks(g, h, lat, lc, cover, u)
        self.assertEqual(list(out == veg.G_OAK_VETERAN),
                         [True, True, False, False, False, False, False, False])
        # (a dense stand, the open twin, too tall, a beech, the hash over the share, the tropics: none)
        self.assertEqual(list(veg.veteran_oaks(g, h, lat, np.full(n, veg.WC["grass"], np.uint8), cover, u)
                              == veg.G_OAK_VETERAN), [False] * n)

    def test_groups_in_order(self):
        self.assertEqual(veg.GROUPS[veg.G_OAK_VETERAN], "oak_veteran")
        self.assertEqual(veg.GROUPS[veg.G_TRO_GIANT], "tro_giant")
        self.assertEqual(veg.G_TRO_GIANT, 61, "species.rs holds these numbers: New Zealand's groups come after them")
        self.assertEqual(len(veg.BASE_GROUPS), 69)


class DataKeyTest(unittest.TestCase):
    """The cells' folder holds a hash of the species maps (data_key): a changed map never serves the old cells."""

    def test_key_follows_the_files(self):
        import shutil
        import tempfile
        here = os.path.dirname(os.path.abspath(veg.__file__))
        with tempfile.TemporaryDirectory() as d:
            for n in veg.DATA_FILES:
                shutil.copy(os.path.join(here, n), d)
            k0 = veg.data_key(d)
            self.assertEqual(k0, veg.data_key(), "the same files, the same key")
            with open(os.path.join(d, "leaftype_2019.png"), "ab") as f:
                f.write(b"x")
            self.assertNotEqual(veg.data_key(d), k0, "a changed map, another key")
            os.remove(os.path.join(d, "treegenus_2020.npz"))
            self.assertNotEqual(veg.data_key(d), k0, "a missing map, another key")
        # (the cells' folder hashes every input, _ident: the species maps' digest one of them)
        from unittest import mock
        v = veg.Vegetation(FakeMapData(), tempfile.gettempdir())
        self.assertEqual(v._ident()["species"], veg.data_key())
        f0 = v._folder()
        self.assertIsNotNone(f0)
        with mock.patch.object(veg, "data_key", lambda: "0" * 12):
            self.assertNotEqual(v._folder(), f0, "another species map, another cells' folder")

    def test_the_kept_geotiles_key_holds_it(self):
        # (the finished vegetation geotiles, revisit kind "vegg", built from the cells: another map, another key, else
        # a replaced species map kept serving the old geotiles)
        import types
        from unittest import mock
        import blockworker
        import revisit

        class CacheRead(Exception):
            pass
        md = types.SimpleNamespace(versions=lambda: {})
        keys = []
        for digest in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):
            # (through the cell's folder, Vegetation.cell_ident: _ident holds the digest)
            state = types.SimpleNamespace(md=md, cache_dir="fixture", grading=False, widths=None, surface=None,
                                          sea=None, airports=None, lids=None, dem=None, veg=None)
            with mock.patch.object(revisit, "ON", True), mock.patch.object(blockworker, "_s", state), \
                    mock.patch.object(veg, "data_key", lambda: digest), \
                    mock.patch.object(revisit, "load", side_effect=CacheRead) as load:
                with self.assertRaises(CacheRead):
                    blockworker.veg_geo(1, 0., 0., 15, 0, 0, "", "")
                keys.append(load.call_args.args[2])
        self.assertNotEqual(keys[0], keys[1])

    def test_sources_md_lists_each_file_hash(self):
        import hashlib
        import re
        here = os.path.dirname(os.path.abspath(veg.__file__))
        text = open(os.path.join(here, "..", "SOURCES.md"), encoding="utf-8").read()
        for n in veg.DATA_FILES:
            with open(os.path.join(here, n), "rb") as f:
                sha = hashlib.sha256(f.read()).hexdigest()
            m = re.search(r"`server/" + re.escape(n) + r"` \| `([0-9a-f]{64})`", text)
            self.assertIsNotNone(m, f"{n} in SOURCES.md's species maps table")
            self.assertEqual(m.group(1), sha, f"{n}: SOURCES.md's sha256 (a rebuilt map: update its row)")


class NorthBirchTest(unittest.TestCase):
    """Europe's north: fewer conifers than the leaf maps (EU-Forest's plots), its broadleaves birches."""

    def test_factor(self):
        la, lo = np.array([50.0, 62.0, 69.5, 62.0, 62.0]), np.array([20.0, 26.0, 27.0, 100.0, -100.0])
        f = veg._conifer_share(la, lo) / veg._conifer_share(la, lo, north=False)
        self.assertEqual(f[0], 1.0)                         # (central Europe as it was)
        self.assertAlmostEqual(f[1], 0.86, places=6)
        self.assertLess(f[2], f[1])
        self.assertEqual((f[3], f[4]), (1.0, 1.0))          # (Siberia, Canada as they were)

    def test_finland_more_birches(self):
        lat, lon = np.array([62.0]), np.array([26.0])
        self.assertLess(veg._conifer_share(lat, lon)[0], veg._conifer_share(lat, lon, north=False)[0])


class MedFringeTest(unittest.TestCase):
    """a Mediterranean coast under a mountain ecoregion takes the Mediterranean one's rules (eco_med)."""

    def test_makarska_is_mediterranean(self):
        # Sveti Petar's Aleppo pine park forest, in the Dinaric Mountains' polygon under Biokovo; the town's north
        # half (a Cfb pixel by the sea) too
        for lat, lon in ((43.2948, 17.0093), (43.3020, 17.0180)):
            e = int(veg.eco_med(np.array([lat]), np.array([lon]))[0])
            self.assertIn(e, veg.ECO_MED, (lat, lon, e))
        self.assertTrue(bool(veg.mediterranean(np.array([43.2948]), np.array([17.0093]))[0]))

    def test_inland_and_oceanic_stay(self):
        # Biokovo's summit, the Po plain at Alessandria, the Zagros at Duhok, Galicia (Csb) at Santiago, Sarajevo
        for lat, lon in ((43.343, 17.050), (44.91, 8.61), (36.87, 42.99), (42.88, -8.54), (43.86, 18.41)):
            e = int(veg.eco_med(np.array([lat]), np.array([lon]))[0])
            import ecoregion
            self.assertEqual(e, int(ecoregion.eco_many(np.array([lat]), np.array([lon]))[0]), (lat, lon))
            self.assertNotIn(e, veg.ECO_MED, (lat, lon))


class ShareRulesTest(unittest.TestCase):
    """the conifer share kept to the map, the beech belt, the pine woods' broadleaves."""

    def test_conifer_odds_keep_the_share(self):
        h = np.linspace(3.0, 30.0, 2000)
        for s in (0.05, 0.3, 0.7, 0.97):
            p = veg.conifer_odds(np.full(len(h), s), h)
            self.assertAlmostEqual(float(p.mean()), s, delta=0.04, msg=f"share {s}")
            self.assertLess(float(p[0]), float(p[-1]), "the tall trees more likely conifers")
        self.assertEqual(float(veg.conifer_odds(np.array([1.0]), np.array([4.0]))[0]), 1.0)
        self.assertEqual(float(veg.conifer_odds(np.array([0.0]), np.array([25.0]))[0]), 0.0)

    def _shares(self, lat, lon, elev):
        """(birch, oak, beech) shares of a wood's broadleaves there (species_groups over the species choice's u)."""
        import climate
        n = 2000
        la, lo = np.full(n, lat), np.full(n, lon)
        g = veg.species_groups(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, 14.0), la, lo,
                               np.full(n, veg.WC["tree"], np.uint8), climate.koppen_many(la, lo), np.full(n, elev),
                               (np.arange(n) + 0.5) / n, np.full(n, 0.5), np.full(n, 0.9), np.full(n, 0.9))
        return np.array([np.mean(g == grp) for grp in (veg.G_BIRCH, veg.G_OAK, veg.G_BEECH)])

    def test_beech_belt(self):
        # (the genus map, ForestPaths, already gives the Bieszczady mostly beeches; the belt adds to them uphill)
        low, mid = self._shares(49.15, 22.48, 250.0), self._shares(49.15, 22.48, 700.0)
        self.assertGreater(mid[2], 0.6, "the Bieszczady at 700 m: mostly beeches")
        self.assertLess(mid[1], 0.15, "hardly any oaks")
        self.assertGreater(mid[2], low[2], "more beeches uphill")
        self.assertGreater(low[1], mid[1], "the foothills' oaks")

    def test_east_asia_conical_conifers(self):
        import climate
        for (lat, lon), want_min, where in (((31.9, 131.3), 0.7, "Miyazaki's sugi"),         # (CONICAL_JAPAN)
                                            ((24.5, 113.5), 0.5, "Guangdong's Chinese fir")):  # (CONICAL_CHINA)
            n = 2000
            la, lo = np.full(n, lat), np.full(n, lon)
            u = (np.arange(n) + 0.5) / n
            g = veg.species_groups(np.full(n, veg.G_CONIFER, np.uint8), np.full(n, 14.0), la, lo,
                                   np.full(n, veg.WC["tree"]), climate.koppen_many(la, lo), np.full(n, 50.0),
                                   np.full(n, 0.5), u, np.full(n, 0.9), np.full(n, 0.9))
            spruce = float(np.mean(g == veg.G_SPRUCE))
            self.assertGreaterEqual(spruce, want_min - 0.01, where)

    def test_north_america_conifers(self):
        """Canada's and New England's generic conifers mostly spruce-shaped (NFI: pines 15 % of the conifers), the
        Great Lakes' more pines; none left Douglas firs (the generic group)."""
        import climate
        for (lat, lon), lo, hi, where in (((54.0, -100.0), 0.75, 0.95, "Manitoba's boreal forest"),
                                          ((47.0, -92.0), 0.5, 0.8, "Minnesota's pinelands")):
            n = 2000
            la, lo_ = np.full(n, lat), np.full(n, lon)
            u = (np.arange(n) + 0.5) / n
            g = veg.species_groups(np.full(n, veg.G_CONIFER, np.uint8), np.full(n, 14.0), la, lo_,
                                   np.full(n, veg.WC["tree"]), climate.koppen_many(la, lo_), np.full(n, 300.0),
                                   np.full(n, 0.5), u, np.full(n, 0.9), np.full(n, 0.9))
            self.assertFalse((g == veg.G_CONIFER).any(), where)
            spruce = float(np.mean(g == veg.G_SPRUCE))
            self.assertTrue(lo <= spruce <= hi, f"{where}: {spruce:.2f}")

    def test_coast_palms(self):
        """the tropics' shore: COAST_PALM_SHARE of its broadleaves palms; not inland, not a mangrove's, not a
        casuarina (pine_west), not outside the tropics' climates."""
        n = 4000
        u = (np.arange(n) + 0.5) / n
        tree, mang = veg.WC["tree"], veg.WC["mangrove"]

        def share(lat, lon, grp, lc, coast):
            g = veg.coast_palms(np.full(n, grp, np.uint8), np.full(n, lat), np.full(n, lon), np.full(n, lc, np.uint8),
                                np.full(n, coast), u)
            return float(np.mean(g == veg.G_PALM))
        self.assertAlmostEqual(share(-8.68, 115.26, veg.G_TROPICAL, tree, True), 0.6, delta=0.01)   # (COAST_PALM_SHARE)
        self.assertEqual(share(-8.68, 115.26, veg.G_TROPICAL, tree, False), 0.0, "inland")
        self.assertEqual(share(-8.68, 115.26, veg.G_TROPICAL, mang, True), 0.0, "a mangrove")
        self.assertEqual(share(-8.68, 115.26, veg.G_PINE_WEST, tree, True), 0.0, "the casuarinas")
        self.assertEqual(share(-33.9, 18.4, veg.G_OAK, tree, True), 0.0, "Cape Town's shore")

    def test_pine_woods_broadleaves(self):
        # (the pine woods' beeches birches or oaks, species.rs PINE_WOOD_*: Bory Tucholskie's map share over 0.9)
        self.assertGreater(float(veg._conifer_share(53.6, 17.9)), 0.9)
        pine, mixed = self._shares(53.6, 17.9, 120.0), self._shares(52.23, 21.0, 100.0)
        self.assertLess(pine[2], 0.05, "hardly a beech among Bory Tucholskie's pines")
        self.assertLess(pine[2], mixed[2] / 4, "fewer than in Mazovia's mixed woods")
        self.assertGreater(pine[0], mixed[0], "their birches")
        self.assertAlmostEqual(float(pine.sum()), 1.0, places=6)


@unittest.skipUnless(hasattr(veg.fast._ef, "veg_seat"), "needs a kernel with vegseat.rs")
class SeatSteepTest(unittest.TestCase):
    def seated(self, group, ground):
        f = geodesy.EnuFrame(LAT, LON)
        e, n = np.array([10.0, 20.0, 30.0]), np.zeros(3)
        la, lo, _ = f.enu_to_geodetic(e, n, np.zeros(3))
        it = veg.Items(lo, la, np.full(3, 8.0), np.ones(3), np.zeros(3, np.uint8), np.full(3, group, np.uint8),
                       np.zeros(3), np.zeros(3), np.ones(3))

        def elev(lat, lon):
            x, _, _ = f.geodetic_to_enu(np.asarray(lat), np.asarray(lon), np.zeros(np.size(lat)))
            return ground(np.asarray(x, np.float64))
        return veg._seat_steep(f, it, e, n, ground(e), elev) - ground(e)

    def test_a_tree_at_the_top_of_a_face_stands_on_the_drawn_ground(self):
        """A 6 m face half a metre past the second tree: the terrain's 2 m squares cut its corner, the tree hung over
        them. Trees on level ground or an even slope and rocks keep their height."""
        def face(x):
            return np.where(x > 20.5, 4.0, 10.0)
        dz = self.seated(veg.G_CONIFER, face)
        self.assertAlmostEqual(dz[1], -3.0, delta=0.02)
        self.assertTrue(np.allclose(dz[[0, 2]], 0.0))
        self.assertTrue(np.allclose(self.seated(veg.G_ROCK, face), 0.0))
        self.assertTrue(np.allclose(self.seated(veg.G_CONIFER, lambda x: 0.8 * x), 0.0, atol=0.02))


class RockSinkTest(unittest.TestCase):
    def test_rocks_sink_into_slopes_trees_do_not(self):
        # a 45-degree hillside rising to the east (z = e): a 2 m rock sinks ROCK_SINK of its height, a tree stays
        f = geodesy.EnuFrame(LAT, LON)
        e = np.array([10.0, 20.0, 30.0]); n = np.zeros(3)
        la, lo, _ = f.enu_to_geodetic(e, n, np.zeros(3))
        it = veg.Items(lo, la, np.array([2.0, 2.0, 15.0]), np.ones(3), np.zeros(3, np.uint8),
                       np.array([veg.G_ROCK, veg.G_DESERT_ROCK, veg.G_CONIFER], np.uint8), np.zeros(3), np.zeros(3),
                       np.ones(3))

        def elev(lat, lon):
            x, _, _ = f.geodetic_to_enu(np.asarray(lat), np.asarray(lon), np.zeros(np.size(lat)))
            return np.asarray(x, np.float64)
        z = veg._sink_rocks(f, it, e, n, e.copy(), elev)
        self.assertAlmostEqual(z[0], 10.0 - veg.ROCK_SINK * 2.0, delta=0.02)
        self.assertAlmostEqual(z[1], 20.0 - veg.ROCK_SINK * 2.0, delta=0.02)
        self.assertEqual(z[2], 30.0)
        flat = veg._sink_rocks(f, it, e, n, np.zeros(3), lambda la, lo: np.zeros(np.size(la)))
        self.assertTrue(np.allclose(flat, 0.0, atol=0.02), "no sinking on flat ground")


class GradedFaceTest(unittest.TestCase):
    def test_no_tree_on_a_cutting_rocks_stay(self):
        """A road cut 3 m into a slope (Mount Washington, Pittsburgh): the tree and the bush on its face go, a tree
        0.5 m off the DEM stays, and a rock on the face stays (sunk into it)."""
        g = np.array([veg.G_DECIDUOUS, veg.G_SHRUB, veg.G_CONIFER, veg.G_ROCK], np.uint8)
        it = veg.Items(np.zeros(4), np.arange(4.0), np.full(4, 10.0), np.ones(4), np.zeros(4, np.uint8), g,
                       np.zeros(4), np.zeros(4), np.ones(4))
        zg = np.array([97.0, 98.0, 99.5, 97.0])        # graded
        raw = lambda la, lo: np.full(np.size(la), 100.0)    # noqa: E731
        it2, e2, n2, z2 = veg._off_graded(it, np.arange(4.0), np.zeros(4), zg, raw)
        self.assertEqual(list(it2.group), [veg.G_CONIFER, veg.G_ROCK])
        self.assertEqual(list(e2), [2.0, 3.0])
        self.assertEqual(list(z2), [99.5, 97.0])
        same = veg._off_graded(it, np.arange(4.0), np.zeros(4), zg, None)
        self.assertEqual(len(same[0]), 4, "no raw ground: all kept")


class FlatTileTest(unittest.TestCase):
    """A vegetation tile as one flat array (the mod's hello.vegFlat): no table per item in the game's Lua (trees.lua)."""

    def test_flat_json(self):
        import json
        rows = [[0, 1.5, -2.25, 3.0, 90.0, 1.0, 12.0, 0.5], [3, -0.0, 4.0, 5.5, -45.5, 0.8, 2.0, 0.0001]]
        js = veg.JsonRows(json.dumps(rows, separators=(",", ":")))
        js.n = 2
        self.assertEqual(veg.flat_json(rows), json.dumps([v for r in rows for v in r], separators=(",", ":")))
        self.assertEqual(veg.flat_json(js), veg.flat_json(rows))
        self.assertEqual(json.loads(veg.flat_json(js)), [v for r in rows for v in r])
        one = veg.JsonRows(json.dumps(rows[:1], separators=(",", ":")))
        self.assertEqual(json.loads(veg.flat_json(one)), rows[0])
        self.assertEqual(veg.flat_json([]), "[]")
        self.assertEqual(veg.flat_json(veg.JsonRows("[]")), "[]")

    def test_write_tile_both_formats(self):
        import json
        import os
        import tempfile
        rows = [[1, 10.0, 20.0, 30.0, 0.0, 1.0, 15.0, 0.25]] * 3
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(veg.write_tile(tmp, "/v", 7, -1, 2, rows), ("/v/veg_7_-1_2.json", 3))
            self.assertEqual(veg.write_tile(tmp, "/v", 7, -1, 2, rows, flat=True), ("/v/veg_7_-1_2.flat.json", 3))
            with open(os.path.join(tmp, "veg_7_-1_2.json")) as fh:
                old = json.load(fh)
            with open(os.path.join(tmp, "veg_7_-1_2.flat.json")) as fh:
                new = json.load(fh)
        self.assertEqual(old, {"groups": veg.tile_groups([1]), "items": rows})        # an older mod's: unchanged
        self.assertEqual(new, {"groups": veg.tile_groups([1]), "stride": veg.FLAT_STRIDE, "flat": rows[0] * 3})
        self.assertEqual(veg.FLAT_STRIDE, len(rows[0]))


class FlatHelloTest(unittest.TestCase):
    """The connection builds its vegetation tiles flat only for a mod whose hello says it reads them (vegFlat)."""

    def run_hello(self, extra):
        import staticmaps
        import test_server
        h = test_server.ServerHarness()
        h.setUp()
        try:
            self.assertEqual(staticmaps.CACHE_DIR, h.server.cache_dir)
            asked = []
            h.server.build_veg_tile = lambda aid, tx, ty, flat=False: asked.append(flat)
            h.c.send(dict({"type": "hello", "protocol": 4, "format": h.MOD_FORMAT, "modVersion": "0.4.0"}, **extra))
            h.c.until(lambda m: m["type"] == "hello", timeout=10)
            h.conn().build_veg_tile(1, 0, 0)
            return h.conn().veg_flat, asked
        finally:
            h.tearDown()

    def test_vegflat_hello(self):
        self.assertEqual(self.run_hello({"vegFlat": True}), (True, [True]))

    def test_older_mod_gets_rows(self):
        self.assertEqual(self.run_hello({}), (False, [False]))
        self.assertEqual(self.run_hello({"vegFlat": "yes"}), (False, [False]))      # (only a JSON true)


class DemFailedTest(unittest.TestCase):
    """A cell built while the DEM could not answer is not kept on disk (from PR #295): its slope rocks were missing for
    good."""

    def test_failed_dem_cell_not_cached(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            v = veg.Vegetation(None, cache_dir=tmp)
            v._path = lambda x, y, folder=None: os.path.join(tmp, f"{x}_{y}.npz")

            def build(x, y, fail):
                if fail:
                    v._short()
                return veg.Items(*(np.zeros(0) for _ in range(9)))
            v._build = lambda x, y: build(x, y, True)
            v._load(1, 2)
            self.assertFalse(os.path.exists(v._path(1, 2)), "a failed DEM: not kept")
            v._build = lambda x, y: build(x, y, False)
            v._load(1, 2)
            self.assertTrue(os.path.exists(v._path(1, 2)), "answered: kept")


class CellKeyTest(unittest.TestCase):
    """tq384: a cell's file is keyed by every input that changes its items (Vegetation._ident): a road's drawn width
    that changed with the weekly OSM tags, the roads' facts format, the measured widths, the DEM or a build switch moved no
    key, so trees masked against the old carriageway stood in the new lanes for good. A cell built short of an input is
    not kept, nor is what is built from it."""

    def setUp(self):
        import revisit
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(revisit._switches.clear)
        revisit._switches.clear()

    @staticmethod
    def md():
        """FakeMapData without its road (the fake's Features are too thin for roads.road_specs, which then fails: a
        short cell)."""
        md = FakeMapData()
        md.cd = SimpleNamespace(bounds=md.cd.bounds, layers=dict(md.cd.layers, roads=None))
        return md

    def path(self, md=None, **settings):
        v = veg.Vegetation(md or self.md(), self.tmp.name)
        for k, val in settings.items():
            setattr(v, k, val)
        return v._path(KEY.x, KEY.y)

    def test_key_moves_with_each_input(self):
        import os
        from unittest import mock
        import revisit
        import roads
        base = self.path()
        self.assertIsNotNone(base)
        self.assertEqual(base, self.path(), "the same inputs: the same file")
        md = self.md()
        md.osmtags = "2026-12-07"
        self.assertNotEqual(self.path(md), base, "the weekly OSM tag build")
        with mock.patch.object(roads, "FACTS_FORMAT", roads.FACTS_FORMAT + 1):
            self.assertNotEqual(self.path(), base, "the roads' facts format")
        with mock.patch.object(roads, "MEASURED_SPECS", "measured-old"):
            self.assertNotEqual(self.path(), base, "the measured widths' specs' version (Codex r384-vegkey r4 P1)")
        import germanroads
        with mock.patch.object(germanroads, "VERSION", germanroads.VERSION + "-old"):
            self.assertNotEqual(self.path(), base, "the German survey specs' version (tq410)")
        self.assertNotEqual(self.path(widths=object()), base, "the measured widths")
        self.assertNotEqual(self.path(surface=object()), base, "the built-up land rule")
        self.assertNotEqual(self.path(dem=object()), base, "the DEM")
        with mock.patch.dict(os.environ, {"BNE_RACEWAY_DIG": "on"}):
            revisit._switches.clear()
            self.assertNotEqual(self.path(), base, "a build switch")
        revisit._switches.clear()
        self.assertEqual(self.path(), base)
        self.assertIsNone(veg.Vegetation(None, self.tmp.name)._path(KEY.x, KEY.y), "no map data identity: not kept")

    def test_archive_namespace_keys_the_cells(self):
        """tq557 iso-A (b, Codex r4 P1-2): the revisit namespace (decision archive on: ("dec", n); off on a cache that
        had it: ("decseen", n)) in the cells' identity: a cell an archive-on run kept is not read by an archive-off
        run, nor the other way; namespace () the folder and its key the same as before (no "ns" in the identity)."""
        from unittest import mock
        import revisit
        built = []

        def veg_at(ns):
            v = veg.Vegetation(self.md(), self.tmp.name)

            def build(x, y):
                built.append(ns)
                return veg.Items(*(np.full(1, float(len(built))) for _ in range(9)))
            v._build = build
            return v
        paths = {}
        for ns in ((), ("dec", 1), ("decseen", 1)):
            with mock.patch.object(revisit, "namespace", lambda cache_dir=None, ns=ns: ns):
                v = veg_at(ns)
                self.assertEqual("ns" in v._ident(), bool(ns))
                paths[ns] = v._path(KEY.x, KEY.y)
                v._load(KEY.x, KEY.y)
                self.assertTrue(os.path.exists(paths[ns]), "kept in its namespace")
        self.assertEqual(len(set(paths.values())), 3, "one folder per namespace")
        self.assertEqual(len(built), 3, "each namespace built its own (none read another's)")
        for ns in ((), ("dec", 1), ("decseen", 1)):
            with mock.patch.object(revisit, "namespace", lambda cache_dir=None, ns=ns: ns):
                got = veg_at(ns)._load(KEY.x, KEY.y)
            self.assertEqual(float(got.lon[0]), float(built.index(ns) + 1), "its own namespace's cell read back")
        self.assertEqual(len(built), 3, "read, not built again")
        with mock.patch.object(revisit, "namespace", lambda cache_dir=None: ()):
            v = veg.Vegetation(self.md(), self.tmp.name)
            import hashlib
            import json
            text = json.dumps(v._ident(), sort_keys=True, separators=(",", ":"), default=veg._plain)
            self.assertEqual(paths[()], os.path.join(v.dir, hashlib.sha256(text.encode()).hexdigest()[:24],
                                                     str(KEY.x), f"{KEY.y}.npz"), "namespace (): the folder of before")

    # db446ba51's Vegetation._ident() / _folder() / _path() for CellKeyTest.md() with no BNE_* / BNGE_* variable set
    # (run in a scratch worktree of db446ba51, tq557 iso-C, Codex r5 P3): an independent baseline, not computed by
    # the code under test. A change here is a change of every archive-off player's vegetation cells: on purpose only.
    BASE_446_IDENT = ('{"canopy":"v2-ml3","dem":null,"facts":[35,"measured2","de-roads-v4"],"layers":{"roads":10},'
                      '"md":{"osmtags":"layercake","overture":"t","pipeline":1},"natural":"",'
                      '"switches":"da39a3ee5e6b4b0d","urban":false,"widths":null}')
    BASE_446_FOLDER = "1236904cf25d2336956796cf"
    # tq557 iso-F (Codex r7 P1-2, "RE-PLAN ONCE"): the identity of before plus "iso": revisit.ISO_EPOCH (a release
    # before may have masked a cell with the decision archive's road answers under the identity above).
    # And the bundled leaf type map's own hash (PR #1781, with vegetation.VERSION 36: every cell is made again then).
    FOREST = "ef16c485d6f6bfd4c919d28b5b9ce99ed05950769e98296ecd9c89c756ceaa0e"
    # (and the species maps' digest, vegetation.data_key: PR #1545, VERSION 37)
    SPECIES = "bfa494cf494c"
    # (and India's road profile's version, indiaroads.VERSION: PR #1799)
    ISO1_IDENT = ('{"canopy":"v2-ml3","dem":null,"facts":[35,"measured2","de-roads-v4","in-roads-v6"],"forest":["' + FOREST +
                  '"],"iso":1,"layers":{"roads":10},'
                  '"md":{"osmtags":"layercake","overture":"t","pipeline":1},"natural":"","species":"' + SPECIES + '",'
                  '"switches":"da39a3ee5e6b4b0d","urban":false,"widths":null}')
    ISO1_FOLDER = "554e70eb8ac3717315cc2abd"

    def test_default_identity_is_db446ba51s_salted(self):
        """tq557 iso-C (Codex r5 P3): namespace () (archive off, a cache that never had it on): the cells' identity
        bytes, folder and path are db446ba51's (the hard-coded baseline above) with tq557 iso-F's salt; a cell kept
        in db446ba51's folder is not read (built again), and stays on disk."""
        import json
        from unittest import mock
        import revisit
        import roads
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_"))}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(revisit, "namespace", lambda cache_dir=None: ()), \
                mock.patch.object(veg, "VERSION", 36), \
                mock.patch.object(roads, "FACTS_FORMAT", 35):      # (the baseline's tree cells and road facts)
            revisit._switches.clear()
            v = veg.Vegetation(self.md(), self.tmp.name)
            text = json.dumps(v._ident(), sort_keys=True, separators=(",", ":"), default=veg._plain)
            self.assertEqual(text, self.ISO1_IDENT)
            self.assertEqual(json.loads(text), dict(json.loads(self.BASE_446_IDENT), iso=1, forest=[self.FOREST],
                                                    species=self.SPECIES,
                                                    facts=[35, "measured2", "de-roads-v4", "in-roads-v6"]))
            self.assertEqual(v._folder(), self.ISO1_FOLDER)
            self.assertEqual(v._path(KEY.x, KEY.y), os.path.join(self.tmp.name, "vegetation", f"v{veg.VERSION}",
                                                                 self.ISO1_FOLDER, str(KEY.x), f"{KEY.y}.npz"))
            old = os.path.join(self.tmp.name, "vegetation", f"v{veg.VERSION}", self.BASE_446_FOLDER, str(KEY.x), f"{KEY.y}.npz")
            built = []

            def build(x, y):
                built.append((x, y))
                return veg.Items(*(np.full(1, float(len(built))) for _ in range(9)))
            v._build = build
            v._load(KEY.x, KEY.y)
            os.makedirs(os.path.dirname(old), exist_ok=True)
            os.replace(v._path(KEY.x, KEY.y), old)          # (a cell where db446ba51 .. e65e78b81 kept it)
            again = veg.Vegetation(self.md(), self.tmp.name)
            again._build = build
            again._load(KEY.x, KEY.y)
            self.assertEqual(len(built), 2, "the cell of before not read: built again")
            self.assertTrue(os.path.exists(old), "nothing deleted")
        revisit._switches.clear()

    def test_live_verdicts_not_kept_and_bc_indexes_keyed(self):
        # (Codex r384-vegkey r3 P1: BNE_ROADSURF_NOW's live verdicts; LidarBC's indexes, a repaired one, the same key)
        from unittest import mock
        import maprasters
        import roadsurf
        base = self.path()
        with mock.patch.object(roadsurf, "ON", True), mock.patch.object(roadsurf, "NOW", True):
            self.assertIsNone(self.path(), "live verdicts: not kept")
        with mock.patch.object(maprasters, "BC_CANOPY", True):
            with mock.patch.object(maprasters, "_BC_IDENT", ["aaaa"]):
                a = self.path()
            with mock.patch.object(maprasters, "_BC_IDENT", ["xbbbb"]):
                b = self.path()
        self.assertEqual(len({base, a, b}), 3)
        self.assertEqual(maprasters.bc_ident(), maprasters.bc_ident())
        self.assertNotIn("x", maprasters.bc_ident(), "both indexes read")

    def test_old_inputs_cell_not_found(self):
        import os
        v = veg.Vegetation(self.md(), self.tmp.name)
        v.cell(KEY)
        self.assertTrue(os.path.exists(v._path(KEY.x, KEY.y)))
        self.assertTrue(v.ready(KEY))
        md = self.md()
        md.osmtags = "2026-12-07"
        w = veg.Vegetation(md, self.tmp.name)
        self.assertFalse(w.ready(KEY), "built on the old tags: not this one's")
        md.osmtags = "layercake"                        # (the same instance, its inputs changed back and forth)
        self.assertTrue(w.ready(KEY))
        md.osmtags = "2026-12-07"
        self.assertFalse(w.ready(KEY))

    def test_forest_map_changes_invalidate_warm_cells(self):
        from unittest import mock
        v = veg.Vegetation(self.md(), self.tmp.name)
        v.cell(KEY)
        self.assertTrue(v.ready(KEY))
        self.assertGreaterEqual(veg.VERSION, 36)
        with mock.patch.object(veg.leaftype, "forest_id", return_value=("different map",)):
            self.assertFalse(v.ready(KEY))
        self.assertTrue(v.ready(KEY))

    def short_md(self, layer):
        whole = self.md()

        class Short(FakeMapData):
            def __init__(self):
                self.cd, self.osmtags = whole.cd, whole.osmtags

            def cell(self, key, layers=None, kind="demand"):
                if layer in (layers or ()) and "canopy" not in layers:      # (a neighbour's, the land use)
                    raise IOError("not at hand")
                return super().cell(key, layers, kind)
        return Short()

    def test_cell_built_short_not_kept(self):
        import os
        import revisit
        for md in (self.short_md("land_use"), self.short_md("water")):
            with self.subTest(type(md)):
                v = veg.Vegetation(md, self.tmp.name)
                with revisit.scope() as b:
                    v.cell(KEY)
                self.assertFalse(b.complete, "what is built from it is not kept either")
                self.assertFalse(os.path.exists(v._path(KEY.x, KEY.y)), "a read failed: the cell not kept")
                with revisit.scope() as b:
                    v.cell(KEY)                         # (from memory)
                self.assertFalse(b.complete, "a short cell from memory faults its taker too")
        v = veg.Vegetation(self.md(), self.tmp.name)
        with revisit.scope() as b:
            v.cell(KEY)
        self.assertTrue(b.complete)
        self.assertTrue(os.path.exists(v._path(KEY.x, KEY.y)), "whole: kept")
        with revisit.scope() as b:
            v.cell(KEY)
        self.assertTrue(b.complete)

    def test_fault_in_build_not_kept_and_retried(self):
        import os
        from unittest import mock
        import revisit
        v = veg.Vegetation(self.md(), self.tmp.name)
        real, calls = v._build, []

        def build(x, y):
            calls.append((x, y))
            if len(calls) == 1:
                revisit.fault()                         # (a layer that stood in for another, the land cover queued)
            return real(x, y)
        v._build = build
        v.cell(KEY)
        self.assertFalse(os.path.exists(v._path(KEY.x, KEY.y)))
        v.cell(KEY)
        self.assertEqual(len(calls), 1, "served from memory meanwhile")
        with mock.patch.object(veg, "SHORT_RETRY_S", -1.0):
            v.cell(KEY)
        self.assertEqual(len(calls), 2, "built again after SHORT_RETRY_S")
        self.assertTrue(os.path.exists(v._path(KEY.x, KEY.y)), "whole this time: kept")


    def test_key_moves_with_the_layer_versions(self):
        # (Codex r384-vegkey P1: MapData.path reads roads.<n> by LAYER_VERSIONS, not in MapData.versions)
        from unittest import mock
        import mapdata
        base = self.path()
        with mock.patch.dict(mapdata.LAYER_VERSIONS, {"roads": mapdata.LAYER_VERSIONS["roads"] + 1}):
            self.assertNotEqual(self.path(), base)
        self.assertEqual(self.path(), base)

    @staticmethod
    def long_road(cls="residential"):
        """A road layer of one segment whose first point is three cells west of KEY and which crosses KEY (a segment is
        kept whole in every cell it touches: its home cell, its first point's, any distance away)."""
        import mapgeom
        w = mapcells.CellKey(KEY.z, KEY.x - 3, KEY.y).bounds()
        b = KEY.bounds()
        lat = (b[1] + b[3]) / 2
        pts = [((w[0] + w[2]) / 2, lat), ((b[0] + b[2]) / 2, lat)]
        rt = lambda dt: mapgeom.RuleTable(np.zeros(0, np.int32), np.zeros(0, dt), np.zeros(0, np.float32),  # noqa: E731
                                          np.zeros(0, np.float32))
        return mapgeom.Features(
            layer="roads", ids=np.array(["long"]), kind=np.full(1, mapgeom.LINE, np.uint8),
            part_off=np.array([0, 1], np.int64), ring_off=np.array([0, 1], np.int64),
            coord_off=np.array([0, 2], np.int64), lonlat=np.array(pts, np.float64),
            attrs={"class": np.array([cls]), "subtype": np.array(["road"])},
            rules={"surface": rt("<U32"), "width": rt(np.float32), "level": rt(np.float32), "flags": rt("<U8"),
                   "subclass": rt("<U8")})

    def test_rs_cells_follow_a_roads_home_any_distance_away(self):
        # (Codex r384-vegkey r2 P1: a 5 x 5 ring round the cell missed a segment whose first point is further)
        from unittest import mock
        import roadsurf
        far = str(mapcells.CellKey(KEY.z, KEY.x - 3, KEY.y))
        with mock.patch.object(roadsurf, "ON", True):
            self.assertEqual(veg.rs_cells([None, self.long_road()]), [far])
            self.assertEqual(veg.rs_cells([self.long_road("primary")]), [], "a class the aerial does not judge")
        with mock.patch.object(roadsurf, "ON", False):
            self.assertEqual(veg.rs_cells([self.long_road()]), [])

    def test_kept_cell_rebuilt_when_its_roads_verdicts_move(self):
        # (Codex r384-vegkey P1, r2 P1: a verdict learned on one drive changes a road's width and sidewalks on the next
        # start; the road's home cell is three cells away)
        import json
        import os
        from unittest import mock
        import roadsurf
        store = os.path.join(self.tmp.name, "rs")
        far = mapcells.CellKey(KEY.z, KEY.x - 3, KEY.y)
        real = veg.rs_cells
        with mock.patch.object(roadsurf, "ON", True), mock.patch.object(roadsurf, "cache_dir", lambda: store), \
                mock.patch.object(roadsurf, "t0", lambda: float("inf")), \
                mock.patch.object(roadsurf, "_entries", {}), mock.patch.object(roadsurf, "_digests", {}), \
                mock.patch.object(veg, "rs_cells", lambda layers: real([self.long_road()])):

            def verdict(kind):
                p = roadsurf._path(far)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as fh:
                    json.dump({"v": {"long": [kind, 1.0]}}, fh)
                roadsurf._entries.clear()
                roadsurf._digests.clear()

            def builds():
                v = veg.Vegetation(self.md(), self.tmp.name)
                real_build, n = v._build, []
                v._build = lambda x, y: n.append(1) or real_build(x, y)
                it = v.cell(KEY)
                return len(n), it, v
            n, it, v = builds()
            self.assertEqual(n, 1)
            self.assertEqual(v._path(KEY.x, KEY.y), self.path(), "the verdicts not in the file's name")
            self.assertEqual(veg.Vegetation.rs_of(it), ([str(far)], ""))
            self.assertEqual(builds()[0], 0, "the same verdicts: the kept file")
            verdict(roadsurf.UNPAVED)
            n, it, _ = builds()
            self.assertEqual(n, 1, "a verdict learned since at the road's home: built again")
            tag = veg.Vegetation.rs_of(it)[1]
            self.assertTrue(tag.startswith("rs"))
            n, it, _ = builds()
            self.assertEqual((n, veg.Vegetation.rs_of(it)), (0, ([str(far)], tag)), "kept with the new verdicts")
            verdict(roadsurf.PAVED)
            self.assertEqual(builds()[0], 1)

    def test_short_cell_not_ready_past_its_retry(self):
        # (Codex r384-vegkey P2: the warm thread and genground's build_soon skipped a short cell kept in memory)
        from unittest import mock
        v = veg.Vegetation(self.short_md("water"), self.tmp.name)
        self.assertIsNone(v.peek(KEY), "nothing built")
        v.cell(KEY)
        self.assertTrue(v.ready(KEY), "served meanwhile")
        self.assertTrue(v.is_short(KEY), "genground keeps its photo pending")
        self.assertIsNotNone(v.peek(KEY))
        with mock.patch.object(veg, "SHORT_RETRY_S", -1.0):
            self.assertFalse(v.ready(KEY), "to be built again")
        w = veg.Vegetation(self.md(), self.tmp.name)
        w.cell(KEY)
        self.assertFalse(w.is_short(KEY))
        with mock.patch.object(veg, "SHORT_RETRY_S", -1.0):
            self.assertTrue(w.ready(KEY), "a whole cell stays ready")


class ClumpTest(unittest.TestCase):
    """GitHub #1074: a forest square's trees get one far clump item; they are flagged (negative scale)."""

    def _items(self, lat, lon, group, lcls=10):
        n = len(lat)
        f32 = lambda v: np.full(n, v, np.float32)       # noqa: E731
        it = veg.Items(np.asarray(lon, float), np.asarray(lat, float), f32(20.0), f32(3.4),
                       np.full(n, veg.KIND_TREE, np.uint8), np.asarray(group, np.uint8),
                       np.linspace(0.1, 0.9, n).astype(np.float32), f32(0.0), f32(1.0))
        return it, np.full(n, lcls, np.uint8)

    def test_a_dense_square_becomes_one_clump(self):
        cell = veg.clump_cell(LAT)
        # a square's corner (Web Mercator, from the world's edge): three firs in it, one fir alone two squares away
        x0 = (np.floor((-8524000.0 + 20037508.342789244) / cell) + 0.5) * cell - 20037508.342789244
        y0 = (np.floor((4764000.0 + 20037508.342789244) / cell) + 0.5) * cell - 20037508.342789244
        xs = np.array([x0 - 2, x0 + 2, x0, x0 + 2 * cell])
        ys = np.array([y0, y0 + 1, y0 - 2, y0])
        lon, lat = veg._to4326(xs, ys)
        it, lc = self._items(lat, lon, [veg.G_CONIFER, veg.G_CONIFER, veg.G_DECIDUOUS, veg.G_CONIFER])
        out = veg.clumps(it, lc, LAT)
        self.assertEqual(len(out), 5)
        self.assertEqual(list(out.scale[:4] < 0), [True, True, True, False])
        self.assertEqual(int(out.group[4]), veg.G_CONIFER_CLUMP, "most of them firs")
        self.assertAlmostEqual(float(out.rank[4]), float(it.rank[:3].min()), places=6)
        cx, cy = veg._to3857(out.lon[4:], out.lat[4:])
        self.assertAlmostEqual(float(cx[0]), float(xs[:3].mean()), places=3)
        self.assertAlmostEqual(float(cy[0]), float(ys[:3].mean()), places=3)
        again = veg.clumps(it, lc, LAT)
        self.assertTrue(np.array_equal(again.lon, out.lon) and np.array_equal(again.yaw, out.yaw), "deterministic")

    def test_a_forest_road_through_a_square_keeps_its_clumps_off_it(self):
        # the user, 2026-11-16 ("take into consideration if the road is blocked by other buildings or trees"): a track
        # through a square of 20 m firs (a clump's radius 8 m), three each side 7-8.5 m off its line; the square's one
        # clump stood on its lanes
        cell = veg.clump_cell(LAT)
        k = 1.0 / np.cos(np.radians(LAT))               # Web Mercator m per ground m
        sx = np.floor((-8524000.0 + 20037508.342789244) / cell) * cell - 20037508.342789244
        sy = np.floor((4764000.0 + 20037508.342789244) / cell) * cell - 20037508.342789244
        mid = sy + cell / 2

        def firs(off):
            xs = sx + cell * np.array([0.1, 0.5, 0.9, 0.15, 0.55, 0.85])
            lon, lat = veg._to4326(xs, mid + k * np.asarray(off, float))
            return self._items(lat, lon, [veg.G_CONIFER] * 6)
        it, lc = firs([7.0, 8.5, 8.0, -8.0, -8.5, -7.0])
        before = veg.clumps(it, lc, LAT)
        self.assertEqual(len(before), 7, "no roads: one clump")
        _, cy0 = veg._to3857(before.lon[6:], before.lat[6:])
        self.assertLess(abs(float(cy0[0]) - mid) / k, 1.0, "on the track's line")
        # the track on a CHM-like grid round the square (1 Web Mercator m pixels)
        chm = SimpleNamespace(x0=sx - 100.0, y0=sy + cell + 100.0, dx=1.0, dy=1.0)
        a, b = veg._to4326(np.array([sx - 80.0, sx + cell + 80.0]), np.array([mid, mid]))
        road = Feats(2, [[(float(a[0]), float(b[0])), (float(a[1]), float(b[1]))]], ["track"])
        segs = veg._road_segs(road, (int(cell) + 200, int(cell) + 200), chm, veg.CLUMP_ROAD_MARGIN_DEFAULT_M,
                              margins=veg.CLUMP_ROAD_MARGIN_M)
        self.assertIsNotNone(segs)
        out = veg.clumps(it, lc, LAT, roads=veg.ClumpRoads([segs], chm))
        self.assertEqual(len(out), 8, "one clump each side of the track")
        self.assertTrue(np.all(out.scale[:6] < 0), "every fir a clump's")
        _, cy = veg._to3857(out.lon[6:], out.lat[6:])
        reach = veg.ROAD_HALF_DEFAULT_M + veg.CLUMP_ROAD_MARGIN_DEFAULT_M
        for c, rad in zip(cy, out.radius[6:]):
            self.assertGreaterEqual(abs(float(c) - mid) / k, reach + float(rad) - 0.05, "clear of the track")
        again = veg.clumps(it, lc, LAT, roads=veg.ClumpRoads([segs], chm))
        self.assertTrue(np.array_equal(again.lon, out.lon) and np.array_equal(again.lat, out.lat), "deterministic")
        # firs 3-5 m off the line: no clump fits beside the track (it would move 6 m): they stay single
        it, lc = firs([3.0, 5.0, 4.0, -4.0, -5.0, -3.0])
        out = veg.clumps(it, lc, LAT, roads=veg.ClumpRoads([segs], chm))
        self.assertEqual(len(out), 6)
        self.assertTrue(np.all(out.scale > 0), "shown far as single trees")
        # (Codex review of cff64d91) a clump moved off the track must stay in its own cell (the next cell's tiles never
        # show it) and off water and buildings (the tiles drop a clump in water): else its firs stay single
        it, lc = firs([7.0, 8.5, 8.0, -8.0, -8.5, -7.0])
        n = int(cell) + 200
        wet = np.zeros((n, n), bool)
        wet[: int(round(chm.y0 - mid)), :] = True          # water from the track's line up (north)
        out = veg.clumps(it, lc, LAT, roads=veg.ClumpRoads([segs], chm, blocked=wet))
        self.assertEqual(len(out), 7, "the north side's clump would stand in the water: left out")
        self.assertEqual(list(out.scale[:6] < 0), [False, False, False, True, True, True])
        own = (sx - 100.0, sy - 100.0, sx + 100.0, mid + k * 9.0)     # the cell ends 9 m north of the track
        out = veg.clumps(it, lc, LAT, roads=veg.ClumpRoads([segs], chm, own=own))
        self.assertEqual(len(out), 7, "the north side's clump would leave the cell: left out")
        self.assertEqual(list(out.scale[:6] < 0), [False, False, False, True, True, True])

    def test_street_trees_and_palms_stay_single(self):
        x0, y0 = -8524000.0, 4764000.0
        lon, lat = veg._to4326(np.array([x0, x0 + 1, x0 + 2]), np.array([y0, y0 + 1, y0]))
        it, lc = self._items(lat, lon, [veg.G_DECIDUOUS] * 3, lcls=veg.WC["built"])
        self.assertEqual(len(veg.clumps(it, lc, LAT)), 3)
        it, lc = self._items(lat, lon, [veg.G_PALM] * 3)
        self.assertEqual(len(veg.clumps(it, lc, LAT)), 3)

    def test_grid_fits_the_geotiles(self):
        import geotiles
        tile = 2 * np.pi * veg.R / (1 << geotiles.Z)
        for lat in (0.0, 45.0, 60.0, 80.0):
            k = tile / veg.clump_cell(lat)
            self.assertAlmostEqual(k, round(k), places=9)
            self.assertTrue(10 <= veg.clump_cell(lat) * np.cos(np.radians(lat)) <= 27)

    def test_clumps_beside_the_tile_cap(self):
        n = 30
        it = veg.Items(*(np.zeros(n) for _ in range(4)), np.zeros(n, np.uint8),
                       np.array([veg.G_CONIFER] * 20 + [veg.G_CONIFER_CLUMP] * 10, np.uint8),
                       np.linspace(0, 1, n).astype(np.float32)[::-1].copy(), np.zeros(n), np.ones(n))
        old = veg.TILE_ROWS_MAX, veg.CLUMP_ROWS_MAX
        veg.TILE_ROWS_MAX, veg.CLUMP_ROWS_MAX = 5, 3
        try:
            keep = veg._capped(it)
        finally:
            veg.TILE_ROWS_MAX, veg.CLUMP_ROWS_MAX = old
        self.assertEqual(int(np.sum(it.group[keep] == veg.G_CONIFER)), 5)
        self.assertEqual(int(np.sum(it.group[keep] == veg.G_CONIFER_CLUMP)), 3)
        self.assertTrue(np.all(np.diff(keep) > 0))


class TrunkThinTest(unittest.TestCase):
    """_thin_trunks: the tall trees' trunks TRUNK_MIN_M apart, _thin's count kept where the canopy has room, every
    tree on the canopy, none moved."""

    def _canopy(self, n=200, h=22.0):
        hs = np.full((n, n), h, np.float32)          # a flat canopy plateau, 1 m pixels (Web Mercator, at the equator)
        mx = (np.arange(n) + 0.5) * 1.0
        my = 1000.0 - (np.arange(n) + 0.5) * 1.0
        return hs, mx, my

    def _nn(self, jj, ii):
        d = np.hypot(jj[:, None] - jj[None, :], ii[:, None] - ii[None, :]).astype(float)
        np.fill_diagonal(d, 1e9)
        return d.min(axis=1)

    def test_lattice_spaced_count_kept(self):
        hs, mx, my = self._canopy()
        g = np.arange(60, 140, 2)                    # a flat canopy's lattice: tops 2 m apart, 2500 / ha
        jj, ii = [a.ravel() for a in np.meshgrid(g, g, indexing="ij")]
        jj, ii = jj[::8], ii[::8]                    # (310 / ha: room for them at 3.5 m)
        valid = np.zeros(hs.shape, bool)
        valid[60:140, 60:140] = True
        oj, oi = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        self.assertGreater(float(self._nn(oj, oi).min()), veg.TRUNK_MIN_M * 0.99, "no two trunks nearer")
        self.assertGreater(len(oj), 0.9 * len(jj), "the count kept (the canopy has room)")
        self.assertTrue(valid[oj, oi].all(), "every tree on the canopy")

    def test_never_off_canopy(self):
        hs, mx, my = self._canopy()
        jj = np.array([100, 101, 100, 101]); ii = np.array([100, 100, 101, 101])
        valid = np.zeros(hs.shape, bool)
        valid[99:103, 99:103] = True                 # a single crown: no room for four trunks
        oj, oi = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        self.assertEqual(len(oj), 1, "one trunk where only one fits")
        self.assertTrue(valid[oj, oi].all())

    def test_short_untouched_deterministic(self):
        hs, mx, my = self._canopy(h=5.0)
        jj, ii = np.array([100, 101, 102]), np.array([100, 100, 100])
        valid = np.zeros(hs.shape, bool)
        oj, oi = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        self.assertEqual(sorted(zip(oj.tolist(), oi.tolist())), [(100, 100), (101, 100), (102, 100)])
        hs, mx, my = self._canopy()
        rng = np.random.default_rng(1)
        jj, ii = rng.integers(50, 150, 900), rng.integers(50, 150, 900)
        valid = np.ones(hs.shape, bool)
        a = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        b = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        self.assertTrue(np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1]))

    def test_refill_drops_no_kept_tree_and_every_square_keeps_its_count_or_less(self):
        """A square short of trees is filled round its neighbours' trees, never in their place."""
        hs, mx, my = self._canopy(n=240)
        rng = np.random.default_rng(5)
        jj = np.concatenate([rng.integers(41, 79, 400), np.arange(42, 80, 5).repeat(8)])      # crowded | loose squares
        ii = np.concatenate([rng.integers(41, 80, 400), np.tile(np.arange(80, 118, 5), 8)])
        valid = np.ones(hs.shape, bool)
        first = {}
        ef = veg.fast._ef

        class Kernel:
            def __getattr__(self, name):
                return getattr(ef, name)

            def thin_tops(self, j, i, *a):
                keep = ef.thin_tops(j, i, *a)
                first.setdefault("kept", set(zip(np.asarray(j)[keep].tolist(), np.asarray(i)[keep].tolist())))
                return keep
        from unittest import mock
        with mock.patch.object(veg.fast, "_ef", Kernel()):
            oj, oi = veg._thin_trunks(jj, ii, hs, valid, 1.0, 0.0, mx, my)
        out = set(zip(oj.tolist(), oi.tolist()))
        self.assertTrue(first["kept"] <= out, "no kept tree swapped or dropped")
        self.assertGreater(len(out), len(first["kept"]), "the crowded square filled")
        self.assertGreater(float(self._nn(oj, oi).min()), veg.TRUNK_MIN_M * 0.99)
        k = lambda j, i: np.bincount((j // 40) * 6 + i // 40, minlength=36)      # noqa: E731
        self.assertTrue((k(oj, oi) <= k(jj, ii)).all(), "no square over its count")

    def test_ground_distance_at_49_north(self):
        """The raster's pixels are Web Mercator's: the distance is kept on the ground."""
        dx, lat = 1.194328566955879, 49.6
        n = 240
        hs = np.full((n, n), 25.0, np.float32)
        mx, my = 2.0e6 + np.arange(n) * dx, 6.3e6 - np.arange(n) * dx
        jj, ii = (a.ravel() for a in np.mgrid[20:220:2, 20:220:2])
        oj, oi = veg._thin_trunks(jj, ii, hs, np.ones(hs.shape, bool), dx, lat, mx, my)
        near = float(self._nn(oj, oi).min()) * dx * np.cos(np.radians(lat))
        self.assertGreater(near, veg.TRUNK_PER_H * 25.0 * 0.99)
        self.assertLess(near, veg.TRUNK_PER_H * 25.0 + 2 * dx)


class WarmTest(unittest.TestCase):
    """warm_around runs on the event loop at every pose: it only keeps the place there. The warm thread checks the
    cells' files, each once, and builds the missing ones nearest first (up to 64 file checks a pose held the loop on a
    busy hard drive, GitHub #1054)."""

    def test_file_checks_on_the_warm_thread_once_per_cell(self):
        import collections
        import math
        import os
        import tempfile
        import threading
        import time
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            v = veg.Vegetation(None, cache_dir=tmp)
            v._path = lambda x, y, folder=None: os.path.join(tmp, f"{x}_{y}.npz")
            built = []

            def load(x, y, folder=None):
                built.append((x, y))
                open(v._path(x, y), "wb").close()
                return veg.Items(*(np.zeros(0) for _ in range(9)))
            v._load = load
            checks, threads, real = collections.Counter(), set(), os.path.exists

            def exists(p):
                if str(p).startswith(tmp):
                    checks[p] += 1
                    threads.add(threading.get_ident())
                return real(p)
            d = veg.WARM_M / 111320.0
            dl = d / math.cos(math.radians(LAT))
            cells = {(k.x, k.y) for k in mapcells.cells_for_bbox(LAT - d, LON - dl, LAT + d, LON + dl)}
            with mock.patch.object(veg.os.path, "exists", exists):
                for _ in range(10):                     # poses
                    v.warm_around(LAT, LON)
                for _ in range(1000):
                    if set(built) >= cells and v._warm_at is None:
                        break
                    time.sleep(0.01)
                time.sleep(0.2)                         # (the warm thread idle)
                self.assertEqual(set(built), cells)
                self.assertEqual(len(built), len(cells), "each built once")
                self.assertEqual(built[0], (KEY.x, KEY.y), "nearest first")
                self.assertNotIn(threading.get_ident(), threads, "warm_around checks no file itself")
                with v._lock:
                    v._mem.clear()                      # (out of memory: found on disk)
                n = sum(checks.values())
                for _ in range(20):
                    self.assertEqual(v._warm_cells(LAT, LON, veg.WARM_M), [])
                self.assertEqual(sum(checks.values()), n + len(cells), "each cell's file checked once in 20 places")


class OrchardTest(unittest.TestCase):
    def test_trees_stand_in_lines(self):
        import mapgeom
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-40.0, 40.0, 40.0, -40.0, -40.0])
        n = np.array([-20.0, -20.0, 20.0, 20.0, -20.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))
        ring = np.stack([lo, la], 1)
        feats = mapgeom.build("land_use", np.array(["orch-1"]), [(mapgeom.POLYGON, [[ring]])])
        feats.attrs["class"] = np.array(["orchard"], object)
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        pad, dx = 40.0, 2.0
        x0, x1 = float(x.min()) - pad, float(x.max()) + pad
        y0, y1 = float(y.min()) - pad, float(y.max()) + pad
        cols = int(np.ceil((x1 - x0) / dx))
        rows = int(np.ceil((y1 - y0) / dx))
        chm = Raster(np.zeros((rows, cols), np.uint8), x0, y1, dx)
        clear = np.zeros((rows, cols), bool)
        items = veg.orchard_items(feats, chm, clear, None)
        self.assertGreaterEqual(len(items), 500, "rows at 2.5 m by 3 m")
        self.assertLessEqual(len(items), 1100)
        self.assertTrue(np.all(items.kind == veg.KIND_TREE))
        self.assertTrue(np.all((items.height >= 4.2) & (items.height <= 6.5)))
        yaw = (np.asarray(items.yaw) + 180.0) % 360.0 - 180.0
        self.assertLess(float(np.max(np.abs(yaw))), 16.0, "one row direction")
        _, nn, _ = frame.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
        order = np.sort(np.asarray(nn))
        nlines = 1 + int(np.sum(np.diff(order) > 1.2))
        self.assertGreaterEqual(nlines, 12)
        self.assertLessEqual(nlines, 22)
        blocked = np.ones((rows, cols), bool)
        self.assertEqual(len(veg.orchard_items(feats, chm, blocked, None)), 0)
        half = np.zeros((rows, cols), bool)
        centres = x0 + (np.arange(cols) + 0.5) * dx
        half[:, centres < float(x.mean())] = True
        kept = veg.orchard_items(feats, chm, half, None)
        self.assertGreater(len(items), len(kept))
        self.assertGreater(len(kept), 0)
        xx, yy = veg._to3857(kept.lon, kept.lat)
        c = np.floor((xx - chm.x0) / chm.dx).astype(np.int64)
        r = np.floor((chm.y0 - yy) / chm.dy).astype(np.int64)
        self.assertFalse(bool(half[r, c].any()))


class VineyardTest(unittest.TestCase):
    def _field(self, e, n, cls="vineyard"):
        import mapgeom
        frame = geodesy.EnuFrame(44.9, -0.15)
        la, lo, _ = frame.enu_to_geodetic(np.asarray(e, float), np.asarray(n, float), np.zeros(len(e)))
        ring = np.stack([lo, la], 1)
        feats = mapgeom.build("land_use", np.array(["vy-1"]), [(mapgeom.POLYGON, [[ring]])])
        feats.attrs["class"] = np.array([cls], object)
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        pad, dx = 40.0, 2.0
        x0, y1 = float(x.min()) - pad, float(y.max()) + pad
        cols = int(np.ceil((float(x.max()) + pad - x0) / dx))
        rows = int(np.ceil((y1 - float(y.min()) + pad) / dx))
        return frame, feats, ring, Raster(np.zeros((rows, cols), np.uint8), x0, y1, dx), np.zeros((rows, cols), bool)

    def test_the_dem_is_asked_under_no_native_call(self):
        # a height may wait for a download: the fields' points out, the heights asked in their order, all planted at once
        from unittest import mock
        rings = [np.array([[0., 0.], [90., 0.], [90., 90. + i]]) for i in range(4)]
        hole = np.array([[1., 1.], [2., 1.], [2., 2.]])
        fields = [(f"vy-{i}", ring, [hole, hole[:2]] if i == 1 else [], 4000. + i) for i, ring in enumerate(rings)]
        queries = []

        def points(xy, holes, area, sec):
            queries.append((xy, len(holes), area, sec))
            return None if xy is rings[2] else (np.full(8, area), np.arange(8.))
        planted = []
        kernel = PlainKernel(queries=points, plant=lambda *a: planted.append(a))

        def heights(lat, lon):
            kernel.idle(f"heights {lat[0]:.0f}")
            return None if lat[0] == 4001. else lat + lon
        with mock.patch.object(veg, "_vineyard_kernel", return_value=kernel), \
                mock.patch.object(veg, "_field_rings", side_effect=lambda *a: iter(fields)):
            self.assertEqual(len(veg.vineyard_items(None, None, None, None, heights)), 0)
            self.assertEqual(kernel.log, ["queries", "heights 4000", "queries", "heights 4001", "queries", "queries",
                                          "heights 4003", "plant"])
            self.assertEqual([q[1:] for q in queries], [(0, 4000., None), (1, 4001., None), (0, 4002., None),
                                                        (0, 4003., None)])
            (got, *rest), = planted
            self.assertEqual(rest, [None, None, None])
            self.assertEqual([g[0] for g in got], [veg._fid_key(f[0]) for f in fields])
            self.assertTrue(all(g[1] is ring for g, ring in zip(got, rings)))
            self.assertEqual([len(g[2]) for g in got], [0, 1, 0, 0])
            self.assertIsNone(got[1][3], "the DEM cannot say")
            self.assertIsNone(got[2][3], "too small to tell")
            np.testing.assert_array_equal(got[0][3], 4000. + np.arange(8.))
            np.testing.assert_array_equal(got[3][3], 4003. + np.arange(8.))
            kernel.log.clear()
            veg.vineyard_items(None, None, None)
            self.assertEqual(kernel.log, ["plant"], "no DEM: nothing asked")
            with self.assertRaisesRegex(ValueError, "7 heights for 8 points"):
                veg.vineyard_items(None, None, None, None, lambda lat, lon: lat[1:])

    def test_native_rows_query_one_ordered_height_batch(self):
        from unittest.mock import Mock, patch
        _, feats, _, chm, clear = self._field([-85, 85, 85, -85, -85], [-35, -35, 35, 35, -35])
        heights = Mock(side_effect=lambda lat, lon: np.zeros_like(lat))
        kernel = Mock(wraps=veg._vineyard_kernel())
        with patch.object(veg, "_vineyard_kernel", return_value=kernel):
            items = veg.vineyard_items(feats, chm, clear, heights=heights)
        kernel.plant.assert_called_once()
        heights.assert_called_once()
        lat, lon = (a.reshape(4, -1) for a in heights.call_args.args)
        np.testing.assert_array_equal(lat[0], lat[1])
        np.testing.assert_array_equal(lon[2], lon[3])
        self.assertTrue((lon[0] > lon[1]).all() and (lat[2] > lat[3]).all())
        self.assertGreater(len(items), 50)

    def test_rank_cap_preserves_layout_order_then_assigns_heights(self):
        from unittest.mock import patch
        _, feats, _, chm, clear = self._field([-85, 85, 85, -85, -85], [-35, -35, 35, 35, -35])
        all_rows = veg.vineyard_items(feats, chm, clear)
        with patch.object(veg, "VINE_CELL_MAX", 7):
            few = veg.vineyard_items(feats, chm, clear)
        keep = np.sort(np.argsort(all_rows.rank, kind="stable")[:7])
        self.assertEqual(len(few), 7)
        for field in ("lat", "lon", "rank", "group", "yaw"):
            np.testing.assert_array_equal(getattr(few, field), getattr(all_rows, field)[keep])
        np.testing.assert_array_equal(few.height, all_rows.height[:7])

    def test_single_row_overlaps_neighbour_group_at_both_ends(self):
        from polygon import Path
        xy = np.array([[-10.5, -1.], [10.5, -1.], [10.5, 1.], [-10.5, 1.]])
        points = veg._row_fill(xy, Path(xy), [], np.array([1., 0.]), 0., np.zeros((1, 2)), None, None, 1.)
        np.testing.assert_array_equal(points, [[-7.75, 0.], [7.75, 0.]])

    def test_rows_along_the_long_sides_inside_the_field(self):
        # a parallelogram 200 m along x with 45-degree ends: its principal axis is skewed, its rows run along x
        frame, feats, ring, chm, clear = self._field([0, 200, 260, 60, 0], [0, 0, 60, 60, 0])
        it = veg.vineyard_items(feats, chm, clear, None)
        self.assertGreater(len(it), 60)
        self.assertTrue(np.all((it.group == veg.G_VINE) | (it.group == veg.G_VINE_ROW)))
        self.assertGreater(int(np.sum(it.group == veg.G_VINE)), 30, "the groups inside")
        yaw = np.asarray(it.yaw) % 180.0
        self.assertTrue(np.all(np.minimum(yaw, 180.0 - yaw) < 0.5), "rows along the long sides")
        from polygon import Path
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        path = Path(np.column_stack([x, y]))
        cx, cy = veg._to3857(it.lon, it.lat)
        half = np.where(it.group == veg.G_VINE, veg.VINE_ALONG_M / 2 - 1.0, veg.VINE_SEG_M / 2 - 0.3) * self.SEC
        for s in (-1, 1):
            self.assertTrue(np.all(path.contains_points(np.column_stack([cx + s * half, cy]))), "both ends inside")
        again = veg.vineyard_items(feats, chm, clear, None)
        self.assertTrue(np.array_equal(again.lon, it.lon) and np.array_equal(again.yaw, it.yaw), "deterministic")
        self.assertEqual(len(veg.vineyard_items(feats, chm, np.ones_like(clear), None)), 0, "roads / buildings: none")

    def test_only_vineyards(self):
        frame, feats, ring, chm, clear = self._field([0, 100, 100, 0, 0], [0, 0, 50, 50, 0], cls="orchard")
        self.assertEqual(len(veg.vineyard_items(feats, chm, clear, None)), 0)

    SEC = 1.0 / np.cos(np.radians(44.9))        # (Web Mercator m per ground m at the test fields)

    def _rows(self, it):
        """{row's y (Web Mercator m, rounded): sorted [(x0, x1, group)]} of rows running east-west: each item's
        extent along its row (a group's three rows)."""
        cx, cy = veg._to3857(it.lon, it.lat)
        row = veg.VINE_ROW_M * self.SEC
        lines = []
        for x, y, g in zip(cx, cy, it.group):
            half = (veg.VINE_ALONG_M if g == veg.G_VINE else veg.VINE_SEG_M) / 2 * self.SEC
            for dy in ((-1, 0, 1) if g == veg.G_VINE else (0,)):
                lines.append((float(y + dy * row), float(x - half), float(x + half), int(g)))
        first = min(r[0] for r in lines)            # (a row's own y: the rest are whole rows from it)
        out = {}
        for y, a, b, g in lines:
            out.setdefault(first + round((y - first) / row) * row, []).append((a, b, g))
        return {k: sorted(v) for k, v in out.items()}

    GAP = 0.6           # m: what a row may leave open (the samples' half step, a stretch's few decimetres)

    def _closed(self, items, ry):
        """No gap along a row's items (sorted by start) wider than GAP: each starts before the furthest end yet."""
        reach = items[0][1]
        for a, b, g in items[1:]:
            self.assertLess(a - reach, self.GAP * self.SEC, f"row {ry}: open at {a:.1f}")
            reach = max(reach, b)
        return reach

    def test_rows_run_up_to_slanted_edges(self):
        # the parallelogram's 45-degree ends: every row runs closed from edge to edge (the groups alone left their
        # 15.9 m steps: open triangles; the nearest count of World-to-BeamNG left a gap beside each group and a
        # stretch under a segment empty: small triangles, the user's in-game check 2026-11-20)
        frame, feats, ring, chm, clear = self._field([0, 200, 260, 60, 0], [0, 0, 60, 60, 0])
        it = veg.vineyard_items(feats, chm, clear, None)
        self.assertGreater(int(np.sum(it.group == veg.G_VINE_ROW)), 20, "single rows at the ends")
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        y0 = float(y.min())
        rows = self._rows(it)
        self.assertGreater(len(rows), 20)
        checked = 0

        def at(i, j, ry):                                     # (the edge from corner i to j at the row's y)
            return float(x[i] + (x[j] - x[i]) * (ry - y[i]) / (y[j] - y[i]))
        for ry, items in rows.items():
            d = ry - y0
            if d < 1.0 or d > float(y.max()) - y0 - 1.0:
                continue
            left, right = at(0, 3, ry), at(1, 2, ry)
            self.assertLess(items[0][0] - left, self.GAP * self.SEC, f"row {ry}: up to the left edge")
            self.assertLess(right - self._closed(items, ry), self.GAP * self.SEC, f"row {ry}: up to the right edge")
            single = [(a, b) for a, b, g in items if g == veg.G_VINE_ROW]
            self.assertTrue(all(a >= left - 0.4 * self.SEC and b <= right + 0.4 * self.SEC for a, b in single),
                            f"row {ry}: no single row past the edge")
            checked += 1
        self.assertGreater(checked, 15)

    def test_rows_run_up_to_a_road(self):
        # a road 6 m wide across the field (the canopy grid's blocked pixels): no item on it, the rows reach it
        # within one segment from both sides
        frame, feats, ring, chm, clear = self._field([0, 200, 200, 0, 0], [0, 0, 60, 60, 0])
        blocked = clear.copy()
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        road0, road1 = float(x.min()) + 97.0 * self.SEC, float(x.min()) + 103.0 * self.SEC
        cols = chm.x0 + (np.arange(blocked.shape[1]) + 0.5) * chm.dx
        blocked[:, (cols >= road0) & (cols <= road1)] = True
        it = veg.vineyard_items(feats, chm, blocked, None)
        rows = self._rows(it)
        self.assertGreater(len(rows), 15)
        near = (self.GAP * self.SEC + chm.dx)               # (the road's pixels: one more pixel either way)
        for ry, items in rows.items():
            west = [r for r in items if r[1] <= road0 + near]
            east = [r for r in items if r[0] >= road1 - near]
            self.assertFalse([1 for a, b, g in items if a < road0 - near and b > road1 + near], "none across")
            self.assertTrue(west and east, f"row {ry}: on both sides")
            self.assertLess(road0 - self._closed(west, ry), near, f"row {ry}: up to the road from the west")
            self.assertLess(east[0][0] - road1, near, f"row {ry}: up to the road from the east")
            self._closed(east, ry)

    def test_row_fill_only_in_a_narrow_field(self):
        # a strip too narrow for a group (5 m): single rows only, along it
        frame, feats, ring, chm, clear = self._field([0, 120, 120, 0, 0], [0, 0, 5, 5, 0])
        it = veg.vineyard_items(feats, chm, clear, None)
        self.assertGreater(len(it), 15)
        self.assertTrue(np.all(it.group == veg.G_VINE_ROW))

    @staticmethod
    def _slope(frame, grade, deg):
        """heights(lat, lon): ground rising grade (rise over run) towards deg counter-clockwise from east."""
        c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))

        def heights(lat, lon):
            e, n, _ = frame.geodetic_to_enu(np.asarray(lat, float), np.asarray(lon, float), np.zeros(np.size(lat)))
            return grade * (c * np.asarray(e) + s * np.asarray(n))
        return heights

    @staticmethod
    def _yaw_off(it, deg):
        """The rows' largest angle from the axis deg (yaws are axes: 180 degrees apart are the same)."""
        d = (np.asarray(it.yaw, float) - deg) % 180.0
        return float(np.max(np.minimum(d, 180.0 - d)))

    def test_rows_down_the_slope(self):
        # World-to-BeamNG's rows: on a 10 % slope rising north the rows run north-south, across the field's long
        # sides; flat, or without heights, along them as before
        frame, feats, ring, chm, clear = self._field([0, 200, 260, 60, 0], [0, 0, 60, 60, 0])
        down = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.10, 90.0))
        self.assertGreater(len(down), 30)
        self.assertLess(self._yaw_off(down, 90.0), 0.5, "rows along the fall line")
        flat = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.0, 90.0))
        self.assertLess(self._yaw_off(flat, 0.0), 0.5, "flat: along the long sides")
        gentle = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.01, 90.0))
        self.assertLess(self._yaw_off(gentle, 0.0), 0.5, "under VINE_FALL_MIN: along the long sides")
        self.assertLess(self._yaw_off(veg.vineyard_items(feats, chm, clear, None, lambda la, lo: None), 0.0), 0.5,
                        "the DEM cannot say: along the long sides")

    def test_groups_end_to_end_on_a_slope(self):
        # a 30 % slope along the rows: the groups lie pitched (15.9 m over the ground), so their centres are spaced by
        # their run over the map, a little overlapping (VINE_JOIN_M); 15.9 m flat apart left a gap at every joint
        frame, feats, ring, chm, clear = self._field([0, 30, 30, 0, 0], [0, 0, 200, 200, 0])
        it = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.30, 90.0))
        g = it.group == veg.G_VINE
        self.assertGreater(int(g.sum()), 6)
        self.assertLess(self._yaw_off(it, 90.0), 0.5, "rows down the slope")
        cx, cy = veg._to3857(it.lon[g], it.lat[g])
        steps = []
        for x in np.unique(np.round(cx, 1)):                  # (a column of groups: one middle row)
            ys = np.sort(cy[np.round(cx, 1) == x])
            steps += np.diff(ys).tolist()
        want = (veg.VINE_ALONG_M - veg.VINE_JOIN_M) / np.sqrt(1.0 + 0.30 ** 2) * self.SEC
        self.assertTrue(steps)
        np.testing.assert_allclose(steps, want, rtol=0.01)
        flat = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.0, 90.0))
        fy = np.sort(veg._to3857(flat.lon[flat.group == veg.G_VINE], flat.lat[flat.group == veg.G_VINE])[1])
        self.assertAlmostEqual(float(np.min(np.diff(fy)[np.diff(fy) > 1.0])),
                               (veg.VINE_ALONG_M - veg.VINE_JOIN_M) * self.SEC, delta=0.05)

    def test_rows_keep_to_an_edge_near_the_fall_line(self):
        # the slope's fall line 10 degrees off the long sides (within VINE_SNAP_DEG): the rows stay parallel to them;
        # 40 degrees off: down the slope
        frame, feats, ring, chm, clear = self._field([0, 200, 260, 60, 0], [0, 0, 60, 60, 0])
        near = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.10, 10.0))
        self.assertLess(self._yaw_off(near, 0.0), 0.5)
        far = veg.vineyard_items(feats, chm, clear, None, self._slope(frame, 0.10, 40.0))
        self.assertLess(self._yaw_off(far, 40.0), 1.0)

    def test_fall_axis_over_a_crest(self):
        # a ridge along x, falling north and south of it: one axis, north-south (the mean of the gradients is 0)
        frame, feats, ring, chm, clear = self._field([0, 200, 200, 0, 0], [-60, -60, 60, 60, -60])
        _, xy, holes, area = next(veg._field_rings(feats, "vineyard", veg.VINE_MIN_M2))

        def ridge(lat, lon):
            _, n, _ = frame.geodetic_to_enu(np.asarray(lat, float), np.asarray(lon, float), np.zeros(np.size(lat)))
            return -0.1 * np.abs(np.asarray(n))
        u, slope, _ge, _gn = veg._fall_axis(xy, holes, area, ridge, 1.0 / np.cos(np.radians(44.9)))
        self.assertAlmostEqual(abs(float(u[1])), 1.0, places=3)
        self.assertGreater(slope, 0.08)

    def _tile(self, yaws, groups):
        frame = geodesy.EnuFrame(44.9, -0.15)
        e = np.array([10.0 + 30 * i for i in range(len(yaws))])
        n = np.full(len(yaws), 20.0)
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(len(e)))
        k = len(yaws)
        it = veg.Items(lo, la, np.full(k, 2.6, np.float32), np.full(k, 1.2, np.float32), np.ones(k, np.uint8),
                       np.array(groups, np.uint8), np.zeros(k, np.float32), np.array(yaws, np.float32),
                       np.ones(k, np.float32))
        return frame, it, e, n

    def test_vine_tilt_lies_on_the_slope(self):
        # 10 % up north: a group along north-south pitches atan(0.1) (down when it faces south), none rolls; one
        # along east-west rolls instead; a tree stays upright
        frame, it, e, n = self._tile([90.0, 270.0, 0.0, 0.0], [veg.G_VINE, veg.G_VINE, veg.G_VINE, veg.G_DECIDUOUS])
        tilt = veg._vine_tilt(frame, it, e, n, self._slope(frame, 0.10, 90.0))
        want = np.degrees(np.arctan(0.1))
        np.testing.assert_allclose(tilt[0], [want, -want, 0.0, 0.0], atol=0.05)
        np.testing.assert_allclose(tilt[1], [0.0, 0.0, want, 0.0], atol=0.05)
        self.assertIsNone(veg._vine_tilt(*self._tile([0.0], [veg.G_DECIDUOUS])[:4], lambda la, lo: np.zeros(np.shape(la))))
        steep = veg._vine_tilt(frame, it, e, n, self._slope(frame, 3.0, 90.0))
        self.assertEqual(float(steep[0][0]), veg.VINE_TILT_MAX_DEG, "a DEM spike: at most VINE_TILT_MAX_DEG")

    def test_tile_rows_with_vines(self):
        # a tile with vines: rows of TILT_STRIDE numbers, the native module's text the same as json.dumps of the rows,
        # the flat file's stride 10; a tile without: 8 as before
        import json
        import os
        import tempfile
        frame, it, e, n = self._tile([90.0, 0.0], [veg.G_VINE, veg.G_DECIDUOUS])
        z = np.array([5.0, 6.0])
        tilt = veg._vine_tilt(frame, it, e, n, self._slope(frame, 0.10, 90.0))
        rows = veg._tile_rows(it, e, n, z, tilt, False, 44.9, -0.15)
        js = veg._tile_rows(it, e, n, z, tilt, True, 44.9, -0.15)
        self.assertEqual([len(r) for r in rows], [veg.TILT_STRIDE] * 2)
        self.assertEqual(rows[0][8:], [5.7, 0.0])
        self.assertEqual(rows[1][8:], [0.0, 0.0])
        self.assertEqual(str(js), json.dumps(rows, separators=(",", ":")))
        self.assertEqual((js.stride, js.n), (veg.TILT_STRIDE, 2))
        plain = veg._tile_rows(it, e, n, z, None, True, 44.9, -0.15)
        self.assertEqual(plain.stride, veg.FLAT_STRIDE)
        self.assertEqual(json.loads(plain), [r[:8] for r in rows])
        with tempfile.TemporaryDirectory() as tmp:
            for got, stride in ((js, veg.TILT_STRIDE), (rows, veg.TILT_STRIDE), (plain, veg.FLAT_STRIDE)):
                path, _ = veg.write_tile(tmp, "/v", 1, 0, 0, got, flat=True)
                with open(os.path.join(tmp, os.path.basename(path))) as f:
                    doc = json.load(f)
                self.assertEqual(doc["stride"], stride)
                self.assertEqual(len(doc["flat"]), 2 * stride)


class BaleTest(unittest.TestCase):
    def _fields(self, lat, cls, n=40, size=(400.0, 300.0)):
        """n fields side by side (one polygon each), size m."""
        import mapgeom
        frame = geodesy.EnuFrame(lat, 1.6)
        geoms = []
        for k in range(n):
            e = np.array([0, size[0], size[0], 0, 0.0]) + k * (size[0] + 20)
            nn = np.array([0, 0, size[1], size[1], 0.0])
            la, lo, _ = frame.enu_to_geodetic(e, nn, np.zeros(5))
            geoms.append((mapgeom.POLYGON, [[np.stack([lo, la], 1)]]))
        feats = mapgeom.build("land_use", np.array([f"f{lat}-{k}" for k in range(n)]), geoms)
        feats.attrs["class"] = np.array([cls] * n, object)
        return feats, frame

    def test_bales_on_a_share_of_the_fields(self):
        feats, frame = self._fields(48.3, "farmland")
        it = veg.bale_items(feats, None, None, None)
        self.assertTrue(np.all(it.group == veg.G_STRAW_N))
        e, n, _ = frame.geodetic_to_enu(it.lat, it.lon, np.zeros(len(it)))
        fields = set((np.asarray(e) // 420).astype(int))
        self.assertTrue(2 <= len(fields) <= 16, f"a share of the 40 fields: {len(fields)}")
        per = len(it) / max(len(fields), 1) / 12.0
        self.assertTrue(4 <= per <= 20, f"bales a hectare: {per:.1f}")
        x = np.asarray(e) % 420
        self.assertTrue(np.all((x > veg.BALE_EDGE_M - 0.5) & (x < 400 - veg.BALE_EDGE_M + 0.5)), "the headland clear")
        again = veg.bale_items(feats, None, None, None)
        self.assertTrue(np.array_equal(again.lon, it.lon), "deterministic")

    def test_by_class_hemisphere_and_size(self):
        self.assertTrue(np.all(veg.bale_items(self._fields(-35.0, "meadow")[0], None, None, None).group
                               == veg.G_SILAGE_S))
        self.assertEqual(len(veg.bale_items(self._fields(10.0, "farmland")[0], None, None, None)), 0, "not in the tropics")
        self.assertEqual(len(veg.bale_items(self._fields(48.3, "vineyard")[0], None, None, None)), 0)
        big = self._fields(48.3, "farmland", n=40, size=(2000.0, 1200.0))[0]
        self.assertEqual(len(veg.bale_items(big, None, None, None)), 0, "a polygon of many fields: none")


class FarmFoliageTest(unittest.TestCase):
    def test_shrubs_line_the_gaps_between_rows(self):
        import mapgeom
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-45.0, 45.0, 45.0, -45.0, -45.0])
        n = np.array([-22.0, -22.0, 22.0, 22.0, -22.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))
        ring = np.stack([lo, la], 1)
        feats = mapgeom.build("land_use", np.array(["field-1"]), [(mapgeom.POLYGON, [[ring]])])
        feats.attrs["class"] = np.array(["farmland"], object)
        x, y = veg._to3857(ring[:, 0], ring[:, 1])
        pad, dx = 30.0, 2.0
        x0, x1 = float(x.min()) - pad, float(x.max()) + pad
        y0, y1 = float(y.min()) - pad, float(y.max()) + pad
        cols = int(np.ceil((x1 - x0) / dx))
        rows = int(np.ceil((y1 - y0) / dx))
        chm = Raster(np.zeros((rows, cols), np.uint8), x0, y1, dx)
        items = veg.farm_foliage(feats, chm, np.zeros((rows, cols), bool), None)
        self.assertGreaterEqual(len(items), 40)
        self.assertLessEqual(len(items), 280)
        self.assertTrue(np.all(items.kind == veg.KIND_BUSH))
        _, nn, _ = frame.geodetic_to_enu(items.lat, items.lon, np.zeros(len(items)))
        order = np.sort(np.asarray(nn))
        nlines = 1 + int(np.sum(np.diff(order) > 2.0))
        self.assertGreaterEqual(nlines, 8)
        self.assertLessEqual(nlines, 14)
        blocked = np.ones((rows, cols), bool)
        self.assertEqual(len(veg.farm_foliage(feats, chm, blocked, None)), 0)


class TiedCapTest(unittest.TestCase):
    """At a tile's cap (_capped) the lowest ranks are kept, ties broken by the items' order (a stable sort): the same
    rows on every CPU. numpy's argpartition put equal ranks in its CPU's own order (x86-simd-sort's AVX2 or AVX-512
    code, the scalar code elsewhere): which of the tied items a tile kept depended on the machine (2026-11-18). The
    vegetation geotiles are kept by the code's hash (revisit kind "vegg": vegetation.py is in revisit.source_closure),
    so the new rule makes them again."""

    def test_ties_at_the_cut_keep_the_first(self):
        from unittest import mock
        rank = np.array([0.5, 0.2, 0.5, 0.1, 0.5, 0.5, 0.9, 0.5], np.float32)
        it = SimpleNamespace(group=np.zeros(len(rank), np.int64), rank=rank)
        with mock.patch.object(veg, "TILE_ROWS_MAX", 4):
            got = veg._capped(it)
        # 0.1 and 0.2, then the first two of the five tied at 0.5 (items 0 and 2), in index order
        self.assertEqual(got.tolist(), [0, 1, 2, 3])

    def test_clumps_capped_apart(self):
        from unittest import mock
        rank = np.full(6, 0.3, np.float32)
        group = np.array([0, veg.CLUMP_GROUPS[0], 0, veg.CLUMP_GROUPS[0], 0, veg.CLUMP_GROUPS[0]])
        it = SimpleNamespace(group=group, rank=rank)
        with mock.patch.object(veg, "TILE_ROWS_MAX", 2), mock.patch.object(veg, "CLUMP_ROWS_MAX", 1):
            self.assertEqual(veg._capped(it).tolist(), [0, 1, 2])

    def test_vegetation_in_the_tiles_code_key(self):
        import os
        import revisit
        self.assertIn("vegetation.py", revisit.source_closure(os.path.dirname(os.path.abspath(veg.__file__))))


PARITY_BASE = "5efcc20b0"      # origin/dev before S2 of #1574 (fixed: the checks keep their meaning once S2 is on dev)


def _dev_vegetation():
    """The pre-S2 vegetation.py (PARITY_BASE; BNGE_PARITY_REF: another ref) as a module of its own, or None (no git, or
    the base commit missing from this clone): S2 of #1574 must leave every place outside New Zealand as it was."""
    import subprocess
    import types
    explicit = os.environ.get("BNGE_PARITY_REF")
    ref = explicit or PARITY_BASE
    try:
        src = subprocess.run(["git", "show", f"{ref}:server/vegetation.py"], cwd=Path(veg.__file__).parent,
                             capture_output=True, text=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        if explicit:            # (a ref asked for by name: its absence is a failure, not a skip)
            raise
        return None
    mod = types.ModuleType("vegetation_parity_ref")
    mod.__file__ = veg.__file__
    sys.modules[mod.__name__] = mod
    try:
        exec(compile(src, f"{ref}:server/vegetation.py", "exec"), mod.__dict__)
    except Exception:           # (a ref whose vegetation.py no longer loads with today's modules)
        sys.modules.pop(mod.__name__, None)
        if explicit:
            raise
        return None
    return mod


class ElsewhereParityTest(unittest.TestCase):
    """Outside New Zealand the cells, the tiles' rows and the tile files are the pre-S2 base's (PARITY_BASE; S2 of
    #1574): Hawaii, Australia, the Pacific's islands round NZ_BOX
    (Chatham east of the antimeridian, Norfolk, Lord Howe, Fiji), the box's edges, the rest of the world."""
    PLACES = ((39.29, -76.58), (21.31, -157.86), (22.07, -159.5), (-33.87, 151.21), (-42.88, 147.33),
              (-43.95, -176.56), (-29.03, 167.95), (-31.55, 159.08), (-18.14, 178.44), (-33.7, 172.7),
              (-40.0, 179.3), (-48.0, 168.0), (-45.57, -72.07), (-33.92, 18.42))
    CLASSES = np.array([10, 10, 20, 30, 40, 50, 60, 10, 20, 95], np.uint8)

    @classmethod
    def setUpClass(cls):
        cls.dev = _dev_vegetation()
        if cls.dev is None:
            raise unittest.SkipTest(f"no {PARITY_BASE} vegetation.py to compare with")
        # Isolate NZ's rules against the original baseline where there is no forest-type coverage.
        # The mapped case now deliberately changes the groups worldwide (RegionalTest).
        from unittest import mock
        no_forest = mock.patch.object(veg.leaftype, "evergreen_share", return_value=np.nan)
        no_forest.start()
        cls.addClassCleanup(no_forest.stop)
        # Nor the trunks' spacing, which moves the baseline's trees worldwide (TrunkThinTest).
        no_spacing = mock.patch.object(veg, "_thin_trunks", side_effect=lambda jj, ii, *a: (jj, ii))
        no_spacing.start()
        cls.addClassCleanup(no_spacing.stop)
        # The species rules (PR #1545) change the groups worldwide: off here, their own tests cover them. What is left is the base's.
        same = lambda group, *a, **k: group     # noqa: E731
        for name, fake in (("_species", lambda self, group, *a, **k: group),):
            p = mock.patch.object(veg.Vegetation, name, fake)
            p.start()
            cls.addClassCleanup(p.stop)
        for name, fake in (("open_groups", same), ("coast_palms", same),
                           ("veteran_oaks", same), ("_conifer_share", cls.dev._conifer_share),
                           ("conifer_odds", lambda share, h, *a: share * np.clip(h / 12.0, 0.5, 1.2)), ("eurasia", lambda la, lo: np.zeros(len(la), bool)),
                           ("regional", cls.dev.regional),
                           ("CLUMP_OF", {g: c for g, c in veg.CLUMP_OF.items() if g != veg.G_TROPICAL})):
            p = mock.patch.object(veg, name, fake)
            p.start()
            cls.addClassCleanup(p.stop)

    @classmethod
    def place(cls, lat, lon):
        """A map-data stand-in at (lat, lon): a forest canopy of hashed crowns over mixed land cover, a road, a
        building; a DEM of rolling hills (rocks by slope, the palms' heights)."""
        key = mapcells.cell_of(lat, lon)
        lon0, lat0, lon1, lat1 = key.bounds()
        x0, y1 = veg._to3857(lon0, lat1)
        x1, y0 = veg._to3857(lon1, lat0)
        dx = (x1 - x0) / 512
        rng = np.random.default_rng(7)
        yy, xx = np.mgrid[0:512, 0:512]
        h = np.zeros((512, 512), np.float64)
        for r, c, t in zip(rng.integers(0, 512, 160), rng.integers(0, 512, 160), rng.uniform(4, 25, 160)):
            h = np.maximum(h, t - 0.6 * np.hypot(yy - r, xx - c))
        chm = Raster(np.clip(h, 0, 254).astype(np.uint8), x0, y1, dx, nodata=255)
        classes = cls.CLASSES

        class Cover(Raster):
            def sample(self, lon, lat):
                k = (np.floor(np.asarray(lon) * 3000).astype(np.int64) * 7
                     + np.floor(np.asarray(lat) * 3000).astype(np.int64) * 13) % len(classes)
                return classes[k]

        def lonlat(r, c):
            return veg._to4326(x0 + (c + 0.5) * dx, y1 - (r + 0.5) * dx)
        corners = [lonlat(296, 296), lonlat(296, 304), lonlat(304, 304), lonlat(304, 296), lonlat(296, 296)]
        a, b = lonlat(100, 380), lonlat(100, 420)
        layers = {"canopy": chm, "landcover": Cover(None, 0, 0, 1),
                  "buildings": Feats(3, [[(float(p), float(q)) for p, q in corners]]),
                  "roads": Feats(2, [[(float(a[0]), float(a[1])), (float(b[0]), float(b[1]))]], ["residential"]),
                  "water": Feats(3, [])}
        md = FakeMapData()
        md.cd = SimpleNamespace(bounds=key.bounds(), layers=layers)
        here = (key.x, key.y)
        md.cell = lambda k, layers=None, kind="demand": md.cd if tuple(k)[1:] == here else SimpleNamespace(
            bounds=None, layers={"buildings": None, "roads": None, "water": None})

        class Hills:
            def sample(self, lat, lon, zoom):
                return 150.0 + 250.0 * np.sin(np.asarray(lat, np.float64) * 900.0) \
                    * np.cos(np.asarray(lon, np.float64) * 700.0)
        return key, md, Hills()

    def test_cells_tiles_and_files_as_on_dev(self):
        import json
        f64 = ("lon", "lat", "height", "radius", "rank", "yaw", "scale")
        tiles = 0
        for lat, lon in self.PLACES:
            key, md, dem = self.place(lat, lon)
            got = []
            for mod in (veg, self.dev):
                v = mod.Vegetation(md, None)
                v.dem = dem
                got.append((v, v.cell(key)))
            (vn, a), (vd, b) = got
            self.assertGreater(len(a), 100, (lat, lon))
            self.assertGreater(int(np.sum(a.kind == veg.KIND_BUSH)), 0, (lat, lon))
            for fld in f64 + ("kind", "group"):
                np.testing.assert_array_equal(getattr(a, fld), getattr(b, fld), err_msg=f"{lat}, {lon}: {fld}")
            frame = geodesy.EnuFrame(lat, lon)
            e, n, _ = frame.geodetic_to_enu(a.lat, a.lon, np.zeros(len(a)))
            ground = lambda la, lo: np.full(np.shape(la), 12.0)        # noqa: E731
            for k in (0, len(a) // 2, len(a) - 1):
                tx, ty = int(np.floor(e[k] / veg.TILE)), int(np.floor(n[k] / veg.TILE))
                rn = veg.tile_items(frame, tx, ty, vn, lambda c: True, ground, as_json=True)
                rd = self.dev.tile_items(frame, tx, ty, vd, lambda c: True, ground, as_json=True)
                self.assertEqual(str(rn), str(rd), (lat, lon, tx, ty))
                # (the biome's third number is the Koppen class, the grass's: PR #1545)
                self.assertEqual((rn.audio, tuple(rn.biome)[:2]), (rd.audio, tuple(rd.biome)), (lat, lon, tx, ty))
                rn.biome = rd.biome
                self.assertGreater(rn.n, 0)
                tiles += 1
                with tempfile.TemporaryDirectory() as dn, tempfile.TemporaryDirectory() as dd:
                    veg.write_tile(dn, "v", 1, tx, ty, rn, flat=True)
                    self.dev.write_tile(dd, "v", 1, tx, ty, rd, flat=True)
                    name = f"veg_1_{tx}_{ty}.flat.json"
                    with open(os.path.join(dn, name), "rb") as fh, open(os.path.join(dd, name), "rb") as gh:
                        ours, base = json.loads(fh.read()), json.loads(gh.read())
                    known = len(base["groups"])     # (the species rules' groups are named after the base's)
                    self.assertEqual(ours.pop("groups")[:known], base.pop("groups"))
                    self.assertEqual(list(ours), list(base))
                    self.assertEqual(ours, base, (lat, lon, tx, ty, "the file, header too"))
        self.assertEqual(tiles, 3 * len(self.PLACES))

    def test_natural_groups_keep_their_names(self):
        self.assertEqual(veg.BASE_GROUPS[:len(self.dev.BASE_GROUPS)], self.dev.BASE_GROUPS)
        self.assertEqual(veg.GROUPS[len(veg.BASE_GROUPS):], veg.NATURAL_GROUPS)
        for name in self.dev.GROUPS:            # (the species rules' oak, beech, birch and redwood are the mapped trees' too)
            self.assertEqual(veg.GROUPS.count(name), 1, name)

    def test_new_zealand_differs(self):
        """The harness sees New Zealand (Auckland): its bushes New Zealand's, its trees partly so (more far clumps)."""
        key, md, dem = self.place(-36.85, 174.76)
        a, b = (mod.Vegetation(md, None) for mod in (veg, self.dev))
        a.dem = b.dem = dem
        a, b = a.cell(key), b.cell(key)
        self.assertTrue(np.isin(a.group, (veg.G_NZ_SHRUB_NORTH, veg.G_NZ_SHRUB_SOUTH)).any())
        self.assertTrue(np.isin(a.group, veg.NZ_TREES).any())
        self.assertFalse(np.isin(a.group, (veg.G_SHRUB, veg.G_DESERT_SHRUB, veg.G_CONIFER)).any())
        self.assertTrue(np.isin(b.group, (veg.G_SHRUB, veg.G_DESERT_SHRUB)).any())

    def test_farm_foliage_as_on_dev(self):
        import mapgeom
        for lat, lon in self.PLACES + ((-41.0, 175.5),):
            frame = geodesy.EnuFrame(lat, lon)
            e = np.array([-45.0, 45.0, 45.0, -45.0, -45.0])
            n = np.array([-22.0, -22.0, 22.0, 22.0, -22.0])
            la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))
            ring = np.stack([lo, la], 1)
            feats = mapgeom.build("land_use", np.array(["field-1"]), [(mapgeom.POLYGON, [[ring]])])
            feats.attrs["class"] = np.array(["farmland"], object)
            x, y = veg._to3857(ring[:, 0], ring[:, 1])
            x0, y1, dx = float(x.min()) - 30.0, float(y.max()) + 30.0, 2.0
            cols, rows = int(np.ceil((x.max() + 30.0 - x0) / dx)), int(np.ceil((y1 - y.min() + 30.0) / dx))
            chm = Raster(np.zeros((rows, cols), np.uint8), x0, y1, dx)
            a = veg.farm_foliage(feats, chm, np.zeros((rows, cols), bool), None)
            b = self.dev.farm_foliage(feats, chm, np.zeros((rows, cols), bool), None)
            self.assertGreater(len(a), 20)
            for fld in ("lon", "lat", "height", "radius", "rank", "yaw", "scale", "kind"):
                np.testing.assert_array_equal(getattr(a, fld), getattr(b, fld), err_msg=f"{lat}, {lon}: {fld}")
            same = np.array_equal(a.group, b.group)
            self.assertEqual(same, (lat, lon) != (-41.0, 175.5), (lat, lon))     # (Wellington's hedges: NZ's bushes)

    def files(self, lat, lon, k=None):
        """Our and the base's flat tile files (parsed) of one tile at (lat, lon): the cell's item k's."""
        import json
        key, md, dem = self.place(lat, lon)
        out = []
        for mod in (veg, self.dev):
            v = mod.Vegetation(md, None)
            v.dem = dem
            it = v.cell(key)
            frame = geodesy.EnuFrame(lat, lon)
            e, n, _ = frame.geodetic_to_enu(it.lat, it.lon, np.zeros(len(it)))
            j = len(it) // 2 if k is None else k
            tx, ty = int(np.floor(e[j] / veg.TILE)), int(np.floor(n[j] / veg.TILE))
            rows = mod.tile_items(frame, tx, ty, v, lambda c: True, lambda la, lo: np.full(np.shape(la), 12.0),
                                  as_json=True)
            with tempfile.TemporaryDirectory() as d:
                mod.write_tile(d, "v", 1, tx, ty, rows, flat=True)
                with open(os.path.join(d, f"veg_1_{tx}_{ty}.flat.json")) as fh:
                    out.append(json.load(fh))
        return out

    @staticmethod
    def named(js):
        """A flat tile file's rows with their group decoded by the header's names."""
        s, f, names = js["stride"], js["flat"], js["groups"]
        return [[names[int(f[i])]] + f[i + 1:i + s] for i in range(0, len(f), s)]

    def test_new_zealand_header_names_only_its_groups(self):
        """A tile names New Zealand's groups only where it has an item of one ("" in the others' places, the list
        cut after its last name): the mod registers the NZ shrub caps from the header, no row read (Codex r1 P2-2)."""
        nz, _ = self.files(-36.85, 174.76)
        names = nz["groups"]
        used = {int(g) for g in nz["flat"][::nz["stride"]]}
        self.assertTrue(used & set(range(veg.G_NZ_BROADLEAF, veg.G_NZ_BROADLEAF_CLUMP + 1)))
        for g in range(veg.G_NZ_BROADLEAF, veg.G_NZ_BROADLEAF_CLUMP + 1):
            if g < len(names):
                self.assertEqual(names[g], veg.GROUPS[g] if g in used else "", g)
            else:
                self.assertNotIn(g, used)
        self.assertNotEqual(names[-1], "")
        self.assertEqual(names[:26], list(self.dev.BASE_GROUPS))
        for row in self.named(nz):
            self.assertIn(row[0], veg.GROUPS)

    def test_tile_groups(self):
        from unittest import mock
        import natural
        base = list(veg.BASE_GROUPS[:veg.G_NZ_BROADLEAF])
        self.assertEqual(base[:26], list(self.dev.BASE_GROUPS))
        with mock.patch.object(natural, "VEG_ON", False):
            self.assertEqual(veg.tile_groups(()), base, "elsewhere: the base's header")
            self.assertEqual(veg.tile_groups([0, 3, veg.G_VINE_ROW]), base)
            self.assertEqual(veg.tile_groups([veg.G_NZ_SHRUB_SOUTH]), base + [""] * 5 + ["nz_shrub_south"])
            # (a natural group with an item, whatever put it there: France's hedges and olive groves)
            self.assertEqual(veg.tile_groups([0, veg.G_CYPRESS]), base + [""] * 9 + ["cypress"])
            both = veg.tile_groups([veg.G_NZ_PINE, veg.G_OLIVE])
            self.assertEqual({g: n for g, n in enumerate(both) if n and g >= len(base)},
                             {veg.G_NZ_PINE: "nz_pine", veg.G_OLIVE: "olive"})
            for g in range(len(veg.GROUPS)):
                self.assertEqual(veg.tile_groups([g])[g], veg.GROUPS[g])
        with mock.patch.object(natural, "VEG_ON", True):
            got = veg.tile_groups([1])
            self.assertEqual(got, base + [""] * 7 + list(veg.NATURAL_GROUPS), "natural: their numbers kept")
            self.assertEqual([got[g] for g in range(veg.G_PINE, veg.G_LEAFOFF_S + 1)], list(veg.NATURAL_GROUPS))

    def test_header_marks_its_sparse_names(self):
        """A tile naming a New Zealand group says its header names them only with an item (nzp: 1), so the mod may
        register the NZ caps by name; a tile elsewhere has no marker (the base's file), nor a header of every name
        (a JsonRows not made by _tile_rows) (Codex r2 P2-2)."""
        import json
        nz, _ = self.files(-36.85, 174.76)
        self.assertEqual(nz.get("nzp"), 1)
        self.assertEqual(list(nz)[:2], ["groups", "nzp"])
        elsewhere, _ = self.files(21.31, -157.86)
        self.assertNotIn("nzp", elsewhere)
        rows = veg.JsonRows("[[%d,1.0,2.0,3.0,0.0,1.0,1.0,0.5]]" % veg.G_DECIDUOUS)
        rows.n = 1
        with tempfile.TemporaryDirectory() as d:
            for flat in (False, True):
                veg.write_tile(d, "v", 1, 0, 0, rows, flat=flat)
                with open(os.path.join(d, "veg_1_0_0" + (".flat" if flat else "") + ".json")) as fh:
                    js = json.load(fh)
                self.assertEqual(js["groups"], list(veg.GROUPS))
                self.assertNotIn("nzp", js, "a header of every name: no marker")
            veg.write_tile(d, "v", 1, 0, 0, [[veg.G_NZ_PINE, 1.0, 2.0, 3.0, 0.0, 1.0, 1.0, 0.5]])
            with open(os.path.join(d, "veg_1_0_0.json")) as fh:
                self.assertEqual(json.load(fh).get("nzp"), 1, "list rows too")

    def test_natural_on_rows_by_name_as_on_the_base(self):
        """With the natural switches' groups in the lists the numbers move (seven NZ slots before them): the rows by
        name, and every other number, are the base's (Codex r1 P3)."""
        from unittest import mock
        import natural
        with mock.patch.object(natural, "VEG_ON", True):
            for lat, lon in ((39.29, -76.58), (21.31, -157.86), (-43.95, -176.56)):
                ours, base = self.files(lat, lon)
                self.assertEqual(len(ours["groups"]), len(veg.GROUPS))
                self.assertEqual(self.named(ours), self.named(base), (lat, lon))
                self.assertEqual({k: v for k, v in ours.items() if k not in ("groups", "flat")},
                                 dict({k: v for k, v in base.items() if k not in ("groups", "flat")},
                                      biome=base["biome"] + ours["biome"][2:]))     # (and the Koppen class, the grass's)


class NzLeafPriorTest(unittest.TestCase):
    """BNE_NATURAL_LEAF: a forest's leaf type (natural_leaf_share's prior: needleleaved 90 % conifers) holds in New
    Zealand too: its conifers NZ pines, its broadleaves NZ's broad-leaved trees; only an untyped forest takes the
    latitude mix (Codex r1 P2-3 on the S2 take of #1574). Through both call sites: the canopy's and the mapped trees'."""
    LAT, LON = -36.85, 174.76
    TREES = (veg.G_NZ_BROADLEAF, veg.G_NZ_EVERGREEN, veg.G_NZ_PINE, veg.G_NZ_PALM, veg.G_DECIDUOUS, veg.G_CONIFER)

    def pine_share(self, it):
        t = it.take((it.kind == veg.KIND_TREE) & np.isin(it.group, self.TREES))
        self.assertGreater(len(t), 40)
        return float(np.mean(t.group == veg.G_NZ_PINE))

    def canopy(self, code):
        from unittest import mock
        import natural
        key, md, dem = ElsewhereParityTest.place(self.LAT, self.LON)
        v = veg.Vegetation(md, None)
        v.dem = dem
        with mock.patch.object(natural, "LEAF", True), mock.patch.object(
                veg.Vegetation, "_leaf_raster", lambda s, x, y, own, chm, shape: np.full(shape, code, np.uint8)):
            return v.cell(key)

    def test_canopy_keeps_the_leaf_prior(self):
        import natural
        self.assertGreater(self.pine_share(self.canopy(natural.LEAF_NEEDLE)), 0.75, "needleleaved: pines")
        self.assertLess(self.pine_share(self.canopy(natural.LEAF_BROAD)), 0.2, "broadleaved: few")
        self.assertLess(self.pine_share(self.canopy(0)), 0.3, "untyped: the latitude mix")

    def mapped(self, code):
        import natural

        class Forest(Raster):
            def sample(self, lon, lat):
                return np.full(np.shape(lon), veg.WC["tree"], np.uint8)
        key, md, _ = ElsewhereParityTest.place(self.LAT, self.LON)
        chm = md.cd.layers["canopy"]
        n = 2000
        rng = np.random.default_rng(3)
        x = chm.x0 + rng.uniform(10, 500, n) * chm.dx
        y = chm.y0 - rng.uniform(10, 500, n) * chm.dy
        mapped = (x, y, np.full(n, 12.0), np.full(n, 3.0), np.full(n, len(natural.SPECIES), np.uint8),
                  np.zeros(n, bool), np.zeros(n, np.uint8))
        v = veg.Vegetation(md, None)
        return v._mapped_items(mapped, Forest(None, 0, 0, 1), np.full(chm.data.shape, code, np.uint8), chm, None,
                               self.LAT)

    def test_mapped_trees_keep_the_forests_leaf_prior(self):
        import natural
        self.assertGreater(self.pine_share(self.mapped(natural.LEAF_NEEDLE)), 0.75, "needleleaved forest: pines")
        self.assertLess(self.pine_share(self.mapped(natural.LEAF_BROAD)), 0.2)
        self.assertLess(self.pine_share(self.mapped(0)), 0.3, "untyped: the latitude mix")

    def test_cells_from_before_the_fix_not_read(self):
        """Cells built while New Zealand still dropped the leaf prior (the S2 draft's VERSION 34) are not read."""
        self.assertGreaterEqual(veg.VERSION, 35)


if __name__ == "__main__":
    unittest.main()
