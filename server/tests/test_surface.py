"""Ground surfaces under the physics block (surface.py; earthd --surface on): the land-cover class ->
material table, the steep-slope rule, the masks (one per material, every sample in exactly one,
rows as the heightmap's), the cached land cover that never waits for the network, and the server
writing the masks next to the heightmap and naming them in the terrain message."""
import os
import sys
import struct
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import aeroways  # noqa: E402
import earthd  # noqa: E402
import geodesy  # noqa: E402
import heightmap  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import maprasters  # noqa: E402
import surface as sf  # noqa: E402

LAT, LON = 36.5785, -118.2923


class ClassifyTest(unittest.TestCase):
    def test_classes_map_to_materials(self):
        classes = np.array([[0, 10, 20, 30], [40, 50, 60, 70], [80, 90, 95, 100]], np.uint8)
        idx = sf.classify(classes, np.zeros(classes.shape), 2.0)
        self.assertEqual(idx.tolist(), [[sf.DIRT, sf.FOREST, sf.DUSTY, sf.GRASS], [sf.CROP, sf.DIRT, sf.LOOSE, sf.SNOW],
                                        [sf.MUD, sf.MUD, sf.MUD, sf.GRASS]])

    def test_arid_grassland_is_dry_grass(self):
        """Grassland in Koppen B (arid) is dry grass, elsewhere grass (2026-11-16); without positions, grass."""
        classes = np.full((2, 2), 30, np.uint8)
        lat = np.array([[36.1, 36.1], [52.0, 52.0]])      # Las Vegas valley (BWh), the Netherlands (Cfb)
        lon = np.array([[-115.2, -115.2], [5.0, 5.0]])
        idx = sf.classify(classes, np.zeros(classes.shape), 2.0, lat, lon)
        self.assertEqual(idx.tolist(), [[sf.DRYGRASS, sf.DRYGRASS], [sf.GRASS, sf.GRASS]])
        self.assertEqual(sf.classify(classes, np.zeros(classes.shape), 2.0).tolist(), [[sf.GRASS] * 2] * 2)

    def test_new_layers_fold_like_their_kin(self):
        """Forest floor, dry grass, crop soil and sand fold like the land cover they replaced; the look-alike merges
        keep one ground model per pair."""
        for m in (sf.FOREST, sf.DRYGRASS, sf.CROP, sf.SAND):
            self.assertIn(m, sf.FOLD_FROM)
        for a, b in sf.LOOKALIKE:
            self.assertEqual(sf.MATERIALS[a][1], sf.MATERIALS[b][1], (sf.MATERIALS[a], sf.MATERIALS[b]))
        self.assertEqual(sf.MATERIALS[sf.DIRT], ("beamngEarthDirt", "DIRT"))

    # MATERIALS as of 899a9f75 (before the layers of 2026-11-16): the indices blockcache kept blocks under
    OLD_MATERIALS = (("bngEarthGroundAsphalt", "ASPHALT_OLD"), ("bngEarthGroundGrass", "GRASS"),
                     ("bngEarthGroundDusty", "DIRT_DUSTY"), ("bngEarthGroundLoose", "DIRT_DUSTY_LOOSE"),
                     ("bngEarthGroundRock", "ROCK"), ("bngEarthGroundSnow", "SNOW"), ("bngEarthGroundMud", "MUD"),
                     ("bngEarthGroundCobble", "COBBLESTONE"), ("bngEarthGroundLawn", "GRASS"),
                     ("bngEarthGroundGolfRough", "GRASS"), ("bngEarthGroundGolfFairway", "GRASS"),
                     ("bngEarthGroundGolfGreen", "GRASS"), ("bngEarthGroundGolfBunker", "SAND"),
                     ("bngEarthGroundPavers", "ASPHALT_OLD"), ("bngEarthGroundBrick", "COBBLESTONE"),
                     ("beamngEarthDirt", "DIRT"))

    def test_persisted_indices_keep_their_materials(self):
        """A block kept before new layers (blockcache: its material index map; a stale generation is shown after an
        update) means the same materials now: every old index names the same material and ground model, in the
        block's .ter (write_ter's material list) and its masks (Codex review 2026-11-16: index 15, dirt, had become
        the forest floor)."""
        self.assertEqual(sf.MATERIALS[:len(self.OLD_MATERIALS)], self.OLD_MATERIALS)
        old = np.arange(64 * 64, dtype=np.int64).reshape(64, 64) % len(self.OLD_MATERIALS)
        idx = old.astype(np.uint8)
        with tempfile.TemporaryDirectory() as d:
            name, used = sf.write_ter(d, "old.ter", np.zeros((64, 64), np.uint16), idx)
            data = open(os.path.join(d, name), "rb").read()
            n = struct.unpack_from("<I", data, 1)[0]
            off = 5 + 2 * n * n
            lay = np.frombuffer(data[off:off + n * n], np.uint8).reshape(n, n)
            o, names = off + n * n + 4, []
            for _ in range(struct.unpack_from("<I", data, off + n * n)[0]):
                names.append(data[o + 1:o + 1 + data[o]].decode())
                o += 1 + data[o]
            self.assertEqual(names[-1], "beamngEarthDirt", "the listing ends with the default dirt")
            kept = lay != heightmap.TER_HOLE            # (write_ter's edge holes)
            self.assertGreater(int(kept.sum()), 60 * 60)
            got = np.array(names, object)[lay[kept]]
            want = np.array([m for m, _ in self.OLD_MATERIALS], object)[old[kept]]
            self.assertTrue((got == want).all(), "every sample its old material")
            masks = sf.write_masks(idx, d, "old")
            for i, (m, _) in enumerate(self.OLD_MATERIALS):
                mk = np.array(Image.open(os.path.join(d, masks[i])))
                self.assertTrue(np.array_equal(mk == 255, old == i), m)

    def test_unknown_class_is_dirt(self):
        self.assertEqual(sf.classify(np.array([[7, 255]], np.uint8), np.zeros((1, 2)), 2.0).tolist(), [[sf.DIRT, sf.DIRT]])

    def test_steep_ground_is_rock_but_snow_stays(self):
        n = 8
        u = np.tile(np.arange(n) * 2.0 * 1.2, (n, 1))          # slope 1.2 (50 deg) along x
        grass = np.full((n, n), 30, np.uint8)
        self.assertTrue((sf.classify(grass, u, 2.0) == sf.ROCK).all())
        self.assertTrue((sf.classify(np.full((n, n), 70, np.uint8), u, 2.0) == sf.SNOW).all())
        gentle = np.tile(np.arange(n) * 2.0 * 0.5, (n, 1))     # 27 deg: not rock
        self.assertTrue((sf.classify(grass, gentle, 2.0) == sf.GRASS).all())

    def test_town_yards_are_mostly_lawn_in_the_east_less_in_the_dry_west(self):
        def share(lat, lon):
            la, lo = np.meshgrid(np.linspace(lat, lat + 0.02, 200), np.linspace(lon, lon + 0.02, 200))
            idx = sf.classify(np.full(la.shape, 50, np.uint8), np.zeros(la.shape), 2.0, la, lo)
            self.assertTrue(np.isin(idx, (sf.LAWN, sf.DIRT)).all())
            return float((idx == sf.LAWN).mean())
        east, moab = share(39.28, -76.60), share(38.57, -109.56)
        self.assertGreater(east, 0.8, "Baltimore")
        self.assertLess(moab, east - 0.05, "Moab: fewer (the photo decides in detail mode: photo_lawns)")
        grass = np.full((2, 2), 30, np.uint8)
        self.assertTrue((sf.classify(grass, np.zeros((2, 2)), 2.0, np.full((2, 2), 39.3), np.full((2, 2), -76.6)) == sf.GRASS).all())

    def test_photo_lawns_only_where_the_photo_is_green(self):
        import tempfile
        n = 16
        idx = np.full((n, n), sf.LAWN, np.uint8)
        idx[:, :4] = sf.ASPHALT
        rgb = np.zeros((64, 64, 3), np.uint8)
        rgb[:] = (190, 188, 180)                    # pale paving ...
        rgb[:32] = (70, 110, 50)                    # ... the north half a lawn
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            names = sf.write_masks(idx[::-1], d, "b")
            changed = sf.photo_lawns(d, "b.ter", names, rgb)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                lay = _glob(np.frombuffer(f.read()[5 + 2 * n * n:5 + 3 * n * n], np.uint8).reshape(n, n), used)
            inner = lay[1:-1, 4:-1]                 # (the edge ring is holes)
            self.assertTrue((inner[: n // 2 - 1] == sf.DIRT).all(), "south half: paved")
            self.assertTrue((inner[n // 2:] == sf.LAWN).all(), "north half: lawn")
            self.assertTrue((lay[1:-1, 1:4] == sf.ASPHALT).all())
            self.assertGreater(changed, 0)
            lawn_mask = np.array(Image.open(os.path.join(d, names[sf.LAWN])))
            self.assertEqual(lawn_mask[1, 8], 255)
            self.assertEqual(lawn_mask[-2, 8], 0)


def _glob(lay, used):
    """A .ter's layer map (indices into its own list) as MATERIALS indices."""
    lut = np.full(256, 255, np.uint8)
    lut[:len(used)] = used
    return lut[lay]


class CompactTerTest(unittest.TestCase):
    def test_the_ter_lists_only_the_materials_used(self):
        # each material a .ter lists costs the swap's first draw ~20 ms (in-game probes 2026-10-18)
        import struct
        import tempfile
        n = 16
        idx = np.full((n, n), sf.GRASS, np.uint8)
        idx[:, :4] = sf.ASPHALT
        idx[:4] = sf.LAWN
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            self.assertEqual(used, [sf.ASPHALT, sf.GRASS, sf.LAWN, sf.DIRT])      # (a lawn may turn dirt)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                raw = f.read()
            off = 5 + 3 * n * n
            self.assertEqual(struct.unpack_from("<I", raw, off)[0], 4)
            lay = np.frombuffer(raw[5 + 2 * n * n:off], np.uint8).reshape(n, n)
            self.assertEqual(lay[8, 8], 1)
            self.assertTrue((_glob(lay, used)[1:-1, 1:-1] == idx[1:-1, 1:-1]).all())

    def test_no_layers_is_the_single_dirt_layer(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sf.write_ter(d, "b.ter", np.zeros((8, 8), np.uint16), None), ("b.ter", None))


class LayerFoldTest(unittest.TestCase):
    """Rarely used land-cover layers folded into the ones around them (surface.fold_layers: fewer materials per .ter,
    a cheaper swap; the user, 2026-11-11: "combine the ground layers and reduce them without reducing quality")."""

    def block(self, n=200):
        idx = np.full((n, n), sf.GRASS, np.uint8)
        idx[:, :40] = sf.DIRT
        idx[:, 90:96] = sf.ASPHALT                      # a road (painted)
        return idx

    def land_of(self, idx):
        land = idx.copy()
        land[idx == sf.ASPHALT] = sf.GRASS
        return land

    def test_specks_fold_into_their_neighbours(self):
        idx = self.block()
        idx[10:13, 10:13] = sf.ROCK                     # in the dirt
        idx[50:52, 150:152] = sf.ROCK                   # in the grass
        idx[100:102, 96] = sf.ROCK                      # by the road
        idx[150:152, 100:190] = sf.ROCK                 # a line along a bank (no core)
        st = {}
        out = sf.fold_layers(idx, self.land_of(idx), 1.0, st)
        self.assertFalse((out == sf.ROCK).any())
        self.assertTrue((out[10:13, 10:13] == sf.DIRT).all() and (out[50:52, 150:152] == sf.GRASS).all())
        self.assertTrue((out[100:102, 96] == sf.GRASS).all(), "the land cover beside it, not the road")
        self.assertTrue(((out == idx) | (idx == sf.ROCK)).all(), "nothing else changes")
        self.assertEqual(st["layersFolded"], 1)
        self.assertEqual(sf.used_materials(out), [sf.ASPHALT, sf.GRASS, sf.DIRT])

    def test_kept(self):
        n = 200

        def rock_rows(i):
            for r in range(0, 200, 4):
                i[r:r + 3, 100:103] = sf.ROCK           # 450 thin samples > 1 % of 200²
        cases = {
            "a big patch": lambda i: i.__setitem__((slice(10, 40), slice(100, 130)), sf.ROCK),     # its core 26² m² > 256
            "a road layer": lambda i: i.__setitem__((slice(10, 12), slice(100, 102)), sf.LOOSE),
            "the water bed": lambda i: i.__setitem__((slice(10, 12), slice(100, 102)), sf.MUD),
            "too many samples": rock_rows,
        }
        for what, put in cases.items():
            with self.subTest(what):
                idx = self.block(n)
                put(idx)
                out = sf.fold_layers(idx, self.land_of(idx), 1.0)
                self.assertTrue((out == idx).all())
        idx = self.block(n)
        idx[10:12, 100:102] = sf.LAWN
        land = self.land_of(idx)
        land[10:12, 100:102] = sf.GRASS                 # a mapped lawn painted over the land cover
        self.assertTrue((sf.fold_layers(idx, land, 1.0) == idx).all(), "a painted layer is kept")

    def test_patch_limit_in_square_metres(self):
        idx = self.block()
        idx[10:22, 100:112] = sf.ROCK                   # 12 x 12 samples: a core of 8² at 1 m (r 2), 10² x 4 m² at 2 m (r 1)
        self.assertFalse((sf.fold_layers(idx, self.land_of(idx), 1.0) == sf.ROCK).any())
        self.assertTrue((sf.fold_layers(idx, self.land_of(idx), 2.0) == sf.ROCK).any())

    def test_switch_off(self):
        idx = self.block()
        idx[10:13, 10:13] = sf.ROCK
        old = sf.FOLD_ON
        sf.FOLD_ON = False
        try:
            self.assertIs(sf.fold_layers(idx, self.land_of(idx), 1.0), idx)
        finally:
            sf.FOLD_ON = old

    def test_cap_merges_look_alikes_then_folds_the_least_used(self):
        n = 400
        idx = np.full((n, n), sf.GRASS, np.uint8)
        stripes = [sf.DIRT, sf.ASPHALT, sf.LAWN, sf.MUD, sf.COBBLE, sf.BRICK, sf.PAVERS, sf.GOLF_GREEN,
                   sf.GOLF_FAIRWAY, sf.LOOSE, sf.DUSTY]
        for k, m in enumerate(stripes):
            idx[:, 20 + 30 * k:40 + 30 * k] = m
        land = idx.copy()
        for m in (sf.ASPHALT, sf.COBBLE, sf.BRICK, sf.PAVERS, sf.GOLF_GREEN, sf.GOLF_FAIRWAY):
            land[idx == m] = sf.GRASS
        self.assertEqual(len(sf.used_materials(idx)), 12)
        counts = np.bincount(idx.ravel(), minlength=256)
        painted = np.bincount(idx[idx != land], minlength=256)
        folded, merged = sf.fold_policy(counts, painted, np.zeros(256), n, 1.0)
        self.assertEqual(merged, [(sf.GOLF_GREEN, sf.GOLF_FAIRWAY), (sf.BRICK, sf.COBBLE), (sf.GOLF_FAIRWAY, sf.LAWN)])
        self.assertEqual(folded, [])
        out = sf.fold_layers(idx, land, 1.0)
        self.assertEqual(len(sf.used_materials(out)), sf.LAYER_CAP)
        self.assertTrue((out[idx == sf.GOLF_GREEN] == sf.LAWN).all() and (out[idx == sf.BRICK] == sf.COBBLE).all())
        # no look-alike pairs left: the least used land-cover layer goes, whatever its size
        idx2 = idx.copy()
        idx2[idx2 == sf.BRICK] = sf.ROCK
        idx2[idx2 == sf.GOLF_GREEN] = sf.SNOW
        idx2[idx2 == sf.GOLF_FAIRWAY] = sf.GRASS
        half = idx2[200:]
        half[half == sf.SNOW] = sf.GRASS                # snow the least used land-cover layer
        idx2[:, 380:] = sf.ROCK
        land2 = np.where(np.isin(idx2, [sf.ASPHALT, sf.COBBLE, sf.PAVERS]), sf.GRASS, idx2).astype(np.uint8)
        out2 = sf.fold_layers(idx2, land2, 1.0)
        self.assertLessEqual(len(sf.used_materials(out2)), sf.LAYER_CAP)
        self.assertFalse((out2 == sf.SNOW).any())
        self.assertTrue((out2 == sf.ROCK).any())


class PhotoSnowTest(unittest.TestCase):
    def test_snow_only_where_the_photo_is_white(self):
        # WorldCover "snow and ice" on the Stelvio Pass's summit where the orthophoto has grey-brown scree (#40/#44)
        import tempfile
        n = 16
        idx = np.full((n, n), sf.SNOW, np.uint8)
        rgb = np.zeros((64, 64, 3), np.uint8)
        rgb[:] = (128, 118, 100)                    # scree ...
        rgb[:32] = (235, 238, 242)                  # ... the north half snow
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            names = sf.write_masks(idx[::-1], d, "b")
            sf.photo_lawns(d, "b.ter", names, rgb)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                lay = _glob(np.frombuffer(f.read()[5 + 2 * n * n:5 + 3 * n * n], np.uint8).reshape(n, n), used)
            inner = lay[1:-1, 1:-1]
            self.assertTrue((inner[: n // 2 - 1] == sf.LOOSE).all(), "south half: scree")
            self.assertTrue((inner[n // 2:] == sf.SNOW).all(), "north half: snow")


class WarpTest(unittest.TestCase):
    """Organic class borders: the land cover is read a few metres off, by smooth world-fixed noise."""

    def grid(self, lat0=LAT, lon0=LON, n=64):
        lat = lat0 + np.arange(n)[:, None] * 2.0 / 111320.0 + np.zeros((1, n))
        lon = lon0 + np.arange(n)[None, :] * 2.0 / (111320.0 * np.cos(np.radians(lat0))) + np.zeros((n, 1))
        return lat, lon

    def offsets(self, lat, lon):
        wl, wo = sf.warp(lat, lon)
        return (wo - lon) * 111320.0 * np.cos(np.radians(lat)), (wl - lat) * 111320.0

    def test_bounded_smooth_and_not_constant(self):
        dx, dy = self.offsets(*self.grid())
        bound = sum(a for _, a in sf.WARP_OCTAVES) + 1e-6
        self.assertTrue((np.abs(dx) <= bound).all() and (np.abs(dy) <= bound).all())
        self.assertLess(np.abs(np.diff(dx, axis=1)).max(), 3.0, "smooth between 2 m samples")
        self.assertGreater(dx.std(), 1.0, "it does move the samples")

    def test_world_fixed_and_deterministic(self):
        lat, lon = self.grid()
        a = sf.warp(lat, lon)
        b = sf.warp(lat[10:20, 10:20], lon[10:20, 10:20])      # another block sharing these points
        self.assertTrue(np.array_equal(a[0][10:20, 10:20], b[0]) and np.array_equal(a[1][10:20, 10:20], b[1]))
        c = sf.warp(lat, lon)
        self.assertTrue(np.array_equal(a[0], c[0]) and np.array_equal(a[1], c[1]))

    def test_straight_border_becomes_irregular(self):
        lat, lon = self.grid(n=128)
        wl, _ = sf.warp(lat, lon)
        north = wl > lat[64, 0]                                 # a straight east-west class border
        rows = [int(np.argmax(north[:, j])) for j in range(128)]
        self.assertGreater(len(set(rows)), 4, "the border wanders instead of staying on one row")


class MaskTest(unittest.TestCase):
    def test_one_mask_per_material_every_sample_in_one(self):
        rng = np.random.default_rng(1)
        idx = rng.integers(0, len(sf.MATERIALS), (16, 16)).astype(np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            names = sf.write_masks(idx, tmp, "hm_1_0_0")
            self.assertEqual(names, sf.mask_names("hm_1_0_0"))
            masks = [np.array(Image.open(os.path.join(tmp, n))) for n in names]
            self.assertTrue(all(m.dtype == np.uint8 and set(np.unique(m)) <= {0, 255} for m in masks))
            self.assertTrue((sum((m == 255).astype(int) for m in masks) == 1).all())
            for i, m in enumerate(masks):
                self.assertTrue(((m == 255) == (idx == i)).all())
            self.assertFalse([f for f in os.listdir(tmp) if f.endswith(".tmp")])


class FakeMapData:
    """The parts of mapdata.MapData the Surface uses: path / _load / has / prefetch, in memory."""

    def __init__(self, fill):
        self.fill = fill            # key -> class value (or None: no coverage)
        self.cached = {}
        self.prefetched = []

    def path(self, key, layer):
        return (str(key), layer)

    def _load(self, path):
        return self.cached.get(path)

    def has(self, key, layer):
        return self.path(key, layer) in self.cached

    def cell(self, key, layers, kind="demand"):
        """As MapData.cell for one raster layer: its Raster, None when stored as missing."""
        import types
        import mapdata as mapdatamod
        arrays = dict(self.cached[self.path(key, layers[0])])
        arrays.pop("provenance", None)
        r = None if "missing" in arrays else mapdatamod._raster_from(arrays)
        return types.SimpleNamespace(layers={layers[0]: r})

    def prefetch(self, key, layers):
        self.prefetched.append((key, layers))
        self.store(key)
        return True

    def store(self, key):
        v = self.fill(key)
        path = self.path(key, "landcover")
        if v is None:
            self.cached[path] = {"missing": np.array(1), "provenance": np.array("null")}
            return
        lon0, lat0, lon1, lat1 = key.bounds()
        data = np.full((4, 4), v, np.uint8)
        meta = {"crs": "EPSG:4326", "x0": lon0, "y0": lat1, "dx": (lon1 - lon0) / 4, "dy": (lat1 - lat0) / 4,
                "nodata": 0, "files": ["fake"]}
        import json
        self.cached[path] = {"data": data, "meta": np.array(json.dumps(meta)), "provenance": np.array("null")}


class SurfaceTest(unittest.TestCase):
    def test_not_cached_is_dirt_and_queued_then_cached(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        lat = np.full((3, 3), LAT)
        lon = np.full((3, 3), LON)
        key = mapcells.cell_of(LAT, LON)
        # the first block: nothing cached yet - no data (dirt), never waiting; a fetch is queued
        md._load = lambda path, real=md._load: None if not md.prefetched else real(path)
        classes, complete = s.classes(lat, lon)
        self.assertTrue((classes == 0).all())
        s.pool.shutdown(wait=True)                      # the queued fetch ran
        self.assertIn((key, ("landcover",)), md.prefetched)
        s.pool = sf.ThreadPoolExecutor(1)
        classes, complete = s.classes(lat, lon)
        self.assertTrue((classes == 30).all() and complete)

    def test_no_coverage_is_complete_dirt(self):
        md = FakeMapData(lambda key: None)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        md.store(mapcells.cell_of(LAT, LON))
        classes, complete = s.classes(np.array([LAT]), np.array([LON]))
        self.assertEqual(classes.tolist(), [0])
        self.assertTrue(complete)

    def test_ready_waits_for_the_cells_around(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        self.assertTrue(s.ready(LAT, LON, radius_m=500, timeout_s=10))
        classes, complete = s.classes(np.array([LAT]), np.array([LON]))
        self.assertEqual(classes.tolist(), [30])
        self.assertTrue(complete)

    def test_ready_gives_up_after_the_timeout(self):
        md = FakeMapData(lambda key: 30)
        import threading
        gate = threading.Event()
        real = md.prefetch
        md.prefetch = lambda key, layers: (gate.wait(5), real(key, layers))[1]
        s = sf.Surface(md)
        self.addCleanup(s.close)
        import time
        t0 = time.monotonic()
        self.assertFalse(s.ready(LAT, LON, radius_m=500, timeout_s=0.3))
        self.assertLess(time.monotonic() - t0, 2.0)
        gate.set()

    def test_prefetch_queues_the_cells_around_once_per_move(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        s.prefetch(LAT, LON, radius_m=2000)
        s.pool.shutdown(wait=True)
        n = len(md.prefetched)
        self.assertGreaterEqual(n, 4)
        s.pool = sf.ThreadPoolExecutor(1)
        s.prefetch(LAT + 0.001, LON, radius_m=2000)    # ~110 m: not again
        s.pool.shutdown(wait=True)
        self.assertEqual(len(md.prefetched), n)


class ServerSurfaceTest(unittest.TestCase):
    """earthd with a Surface: the masks are written next to the heightmap (rows as the heightmap's,
    row 0 = north) and the terrain message names them; Server() without one sends no layers."""

    class NorthGrass:
        def classes(self, lat, lon):
            lat = np.asarray(lat)
            return np.where(lat > LAT, 30, 0).astype(np.uint8), True     # (0: no data, the dirt)

        def block_classes(self, frame, cx, cy, lat, lon):
            return self.classes(lat, lon)

        def roads(self, lat, lon):
            return [], True

    class Dem:
        def sample(self, lat, lon, zoom, progress=None):
            return np.full(np.shape(lat), 1500.0)

        def stats_snapshot(self):
            return {}

    def make(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), imagery=None, cells=64, block=1024, **kw)
        self.addCleanup(s.hm_pool.shutdown)
        self.addCleanup(s.tile_pool.shutdown)
        s.dem = self.Dem()
        return s

    def test_gas_stations_paint_pads(self):
        # --gas-stations on: the ground's painters get the forecourts (Surface.gas_pads); off: they do not
        import types
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        s = self.make(surface=sur, mapdata=types.SimpleNamespace(), gas_stations=True)
        self.assertTrue(sur.gas_pads)
        s.keep_fuel_pads([("a", [FuelPadTest.ring(None, LAT, LON)])])      # (a road tile's, earthd.build_roads_tile)
        self.assertEqual(len(s.block_fuel_pads(s.new_anchor(LAT, LON), 0.0, 0.0, 512.0)), 1, "handed to a block")
        off = sf.Surface(None)
        self.addCleanup(off.close)
        self.make(surface=off, mapdata=types.SimpleNamespace())
        self.assertFalse(off.gas_pads)

    def test_block_worker_paints_pads(self):
        import blockworker
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        st = blockworker._State(tmp.name, True, False, False, False, True, gas_stations=True)
        self.assertTrue(st.surface.gas_pads)
        old, blockworker._s = getattr(blockworker, "_s", None), st
        try:                            # (the server's pads for the block, taken in: build / base_photo fuel_pads)
            blockworker._take_pads([("a", [FuelPadTest.ring(None, LAT, LON)])])
            self.assertEqual(len(st.surface.fuel_pads(np.array([LAT]), np.array([LON]))), 1)
            blockworker._take_pads([])          # (the server's switch off: nothing handed over, nothing painted)
            self.assertEqual(st.surface.fuel_pads(np.array([LAT]), np.array([LON])), [])
        finally:
            blockworker._s = old
        st.surface.close()
        st = blockworker._State(tmp.name, True, False, False, False, True)
        self.assertFalse(st.surface.gas_pads)
        st.surface.close()

    def test_masks_and_message(self):
        s = self.make(surface=self.NorthGrass())
        a = s.new_anchor(LAT, LON)
        info = s.make_heightmap(a, 0.0, 0.0, None)
        self.assertEqual(info["layers"], sf.mask_names(info["heightmap"][:-4]))
        self.assertTrue(info["surfaceComplete"])
        grass = np.array(Image.open(os.path.join(s.out_dir, info["layers"][sf.GRASS])))
        dirt = np.array(Image.open(os.path.join(s.out_dir, info["layers"][sf.DIRT])))
        self.assertEqual(grass.shape, (1024, 1024))         # one mask pixel per block sample
        self.assertTrue((grass[:200] == 255).all() and (grass[-200:] == 0).all(), "row 0 is north (grass)")
        self.assertTrue((dirt[-200:] == 255).all())
        conn = earthd.Connection.__new__(earthd.Connection)
        conn.s = s
        msg = conn.terrain_msg((a.id, 0.0, 0.0), info)
        # only the .ter's own materials (grass and dirt), in its order
        self.assertEqual(info["mats"], [sf.GRASS, sf.DIRT])
        self.assertEqual(msg["layers"], [f"{s.vfs_dir}/{info['layers'][i]}" for i in (sf.GRASS, sf.DIRT)])
        self.assertEqual(msg["materials"], [list(sf.MATERIALS[i]) for i in (sf.GRASS, sf.DIRT)])

    def test_late_provisional_cannot_replace_graded_files(self):
        import asyncio
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path

        started, release = threading.Event(), threading.Event()
        provisional = threading.local()

        class Surface(self.NorthGrass):
            def classes(self, lat, lon):
                classes, ready = super().classes(lat, lon)
                return (classes[::-1] if getattr(provisional, "active", False) else classes), ready

        s = self.make(surface=Surface())
        a = s.new_anchor(LAT, LON)
        key = (a.id, 128., 0.)
        s.anchor_q(a)
        sample = s.dem.sample

        def heights(*args):
            z = sample(*args)
            if getattr(provisional, "active", False):
                started.set()
                if not release.wait(30):
                    raise TimeoutError("graded worker never released provisional")
                return z + 1
            return z
        s.dem.sample = heights

        def stand_in():
            provisional.active = True
            return s.make_provisional_follow(a, *key[1:])

        c = earthd.Connection.__new__(earthd.Connection)
        c.s = s

        def files(msg):
            names = [msg["heightmap"], msg["ter"], *msg["layers"]]
            return {n: Path(s.out_dir, os.path.basename(n)).read_bytes() for n in names}

        with ThreadPoolExecutor(1) as pool:
            late = pool.submit(stand_in)
            try:
                self.assertTrue(started.wait(30))
                graded = asyncio.run(s.terrain(a, *key[1:]))
                first = files(c.terrain_msg(key, graded))
            finally:
                release.set()
            stand = files(c.terrain_msg(key, late.result()))
        asyncio.run(s.terrain(a, 256., 0.))
        returned = asyncio.run(s.terrain(a, *key[1:]))
        again = files(c.terrain_msg(key, returned))
        self.assertEqual([n for n in first if first[n] != again[n]], [], "graded files changed on return")
        with Image.open(os.path.join(s.out_dir, returned["heightmap"])) as im:
            png = np.asarray(im)[::-1]
        with open(os.path.join(s.out_dir, returned["ter"]), "rb") as terrain:
            version, size = struct.unpack("<BI", terrain.read(5))
            self.assertEqual((version, size), (heightmap.TER_VERSION, png.shape[0]))
            native = np.frombuffer(terrain.read(size * size * 2), "<u2").reshape(size, size)
            materials = np.frombuffer(terrain.read(size * size), np.uint8).reshape(size, size)
        np.testing.assert_array_equal(native, png)
        solid = materials != heightmap.TER_HOLE  # the terrain cuts holes after the import masks are painted
        for slot, material in enumerate(returned["mats"]):
            with Image.open(os.path.join(s.out_dir, returned["layers"][material])) as mask:
                np.testing.assert_array_equal(np.asarray(mask)[::-1][solid], (materials[solid] == slot) * 255)
        self.assertTrue(first.keys().isdisjoint(stand), "each build owns all its files")

    def test_default_server_sends_no_layers(self):
        s = self.make()
        a = s.new_anchor(LAT, LON)
        info = s.make_heightmap(a, 0.0, 0.0, None)
        self.assertNotIn("layers", info)
        conn = earthd.Connection.__new__(earthd.Connection)
        conn.s = s
        self.assertNotIn("layers", conn.terrain_msg((a.id, 0.0, 0.0), info))

    def test_cli_flag(self):
        with open(earthd.__file__) as f:
            src = f.read()
        self.assertIn('ap.add_argument("--surface", choices=("on", "off"), default="on"', src)


class LotTest(unittest.TestCase):
    def test_parking_lot_painted_asphalt(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Lots:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["parking", "fuel"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
                c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_lots(idx, lat, lon, [Lots()])
        self.assertEqual(out[15, 15], sf.ASPHALT)
        self.assertEqual(out[40, 40], sf.GRASS)
        self.assertEqual(int((out == sf.ASPHALT).sum()), int((sf.paint_lots(idx, lat, lon, [Lots()]) == sf.ASPHALT).sum()))

    def test_grass_lot_stays_grass(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Lots:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["parking"], object), "surface": np.array(["grass"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
                c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        self.assertTrue(np.array_equal(sf.paint_lots(idx, lat, lon, [Lots()]), idx))

    def test_photo_lots_asphalt(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-20.0, 20.0, 20.0, -20.0, -20.0])
        n = np.array([-15.0, -15.0, 15.0, 15.0, -15.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Lots:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["parking"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((64, 64, 3), 30, np.uint8)
        out = sf.photo_lots(rgb, frame, -32.0, -32.0, 64.0, [Lots()])
        self.assertGreater(int(out[32, 32, 0]), 60, "the lot painted")
        self.assertEqual(int(out[2, 2, 0]), 30, "the photo kept off it")
        self.assertTrue(np.array_equal(rgb[32, 32], [30, 30, 30]), "the input untouched")
        m = sf.lots_mask(frame, -32.0, -32.0, 64.0, 64, [Lots()])
        self.assertEqual(int(m[32, 32]), 255)
        self.assertEqual(int(m[2, 2]), 0)

    def test_pad_coverage(self):
        """A pad's coverage is the share of each pixel's 2 x 2 sub-pixel centres inside it (earthfast.pad_cover):
        whole pixels 1, a pixel the edge halves 0.5, overlapping pads counted once; photo_pads blends by it."""
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)

        def pad(e0, e1, n0, n1):
            la, lo, _ = frame.enu_to_geodetic(np.array([e0, e1, e1, e0]), np.array([n0, n0, n1, n1]), np.zeros(4))
            return np.asarray(la), np.asarray(lo)
        # a 64 m photo of 64 px over [-32, 32]²: column = e + 32, row = 32 - n
        a = sf._pads_px(frame, -32.0, -32.0, 64.0, 64, 64, [pad(-20.5, 20.0, -15.0, 15.0), pad(0.0, 20.0, -5.0, 5.0)])
        self.assertEqual(a.dtype, np.float32)
        self.assertAlmostEqual(float(a[30, 30]), 1.0, places=6)           # inside both: still 1
        self.assertAlmostEqual(float(a[30, 11]), 0.5, places=6)           # its west edge at column 11.5
        self.assertAlmostEqual(float(a[30, 12]), 1.0, places=6)
        self.assertEqual(float(a[30, 52]), 0.0)                           # east edge at column 52: outside
        self.assertEqual(float(a[2, 2]), 0.0)
        self.assertAlmostEqual(float(a.sum()), 40.5 * 30, places=3)       # the union's area in pixels
        self.assertIsNone(sf._pads_px(frame, -32.0, -32.0, 64.0, 64, 64, [pad(100.0, 120.0, 0.0, 10.0)]))
        # (a photo past the paved samples' luma cap: the flat colour; a pale grey one is a concrete lot's own tone now)
        rgb = np.full((64, 64, 3), 240, np.uint8)
        out = sf.photo_pads(rgb, frame, -32.0, -32.0, 64.0, [pad(-20.5, 20.0, -15.0, 15.0)])
        paved = np.array(sf.PHOTO_ROAD_RGBA["paved"][:3])
        self.assertTrue(np.array_equal(out[30, 30], paved))
        self.assertTrue(np.array_equal(out[30, 11], np.round((240 + paved) / 2)))   # half covered
        self.assertTrue(np.array_equal(out[2, 2], [240, 240, 240]) and np.array_equal(rgb[30, 30], [240, 240, 240]))

    def test_off_green_leaves_grass_and_softens_its_edge(self):
        """photo_pads(off_green=True) (an airfield's paving): coverage goes where the photo is grass, over 3 x 3 pixels,
        and nowhere else; off it, photo_pads is as it was."""
        rgb = np.full((32, 32, 3), 150, np.uint8)
        rgb[:, 16:] = (70, 110, 50)                     # grass on the east half
        cov = np.ones((32, 32), np.float32)
        out = sf._off_green(rgb, cov)
        self.assertTrue((out[:, :14] == 1.0).all(), "pavement: kept whole")
        self.assertTrue((out[:, 18:] == 0.0).all(), "grass: none")
        self.assertTrue(((out[:, 14:18] >= 0.0) & (out[:, 14:18] <= 1.0)).all())
        self.assertTrue((np.diff(out[10, 13:19]) <= 1e-6).all(), "falling across the edge, not a stair of noise")
        self.assertIs(sf._off_green(rgb, np.zeros((32, 32), np.float32)).dtype, np.dtype(np.float32))
        self.assertTrue(np.array_equal(cov, np.ones((32, 32), np.float32)), "the input untouched")
        self.assertEqual(float(sf._off_green(np.full((8, 8, 3), 150, np.uint8), np.ones((8, 8), np.float32)).min()), 1.0)


    def test_dirt_track_visible_on_pale_ground(self):
        """A dirt track painted into a pale field photo stays clearly darker than it (a farm track near Suchy Dul read
        as nothing at 0.45), yet keeps a trace of the photo: less opaque than gravel's and the asphalt's paint."""
        r, g, b, op = sf.PHOTO_ROAD_RGBA["dirt"]
        pale = 200.0
        blended = [pale * (1 - op) + c * op for c in (r, g, b)]
        self.assertTrue(all(pale - v >= 50.0 for v in blended), blended)
        self.assertLess(op, sf.PHOTO_ROAD_RGBA["paved"][3])
        self.assertTrue(r > b, "an earth brown, not grey")

    def test_square_painted_paving(self):
        """A land-use square (subtype pedestrian) is paving (the Zocalo read as dirt); a park is not."""
        lat0, lon0 = 19.43, -99.13
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.1e-5 + np.zeros((50, 1))

        class Land:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["plaza", "park"], object), "subtype": np.array(["pedestrian", "park"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                k = 0 if i == 0 else 25
                a, b = lon0 + (5 + k) * 2.1e-5, lon0 + (20 + k) * 2.1e-5
                c, d = lat0 + 5 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        out = sf.paint_lots(idx, lat, lon, [Land()])
        self.assertEqual(out[12, 12], sf.PAVERS, "no surface mapped: flat stone pavers")
        self.assertEqual(out[12, 37], sf.DIRT)

    def _square(self, lat0, lon0, surface, holes=False):
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Land:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["plaza"], object), "subtype": np.array(["pedestrian"], object),
                     "surface": np.array([surface], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                a, b = lon0 + 5 * 2.6e-5, lon0 + 40 * 2.6e-5
                c, d = lat0 + 5 * 2e-5, lat0 + 40 * 2e-5
                outer = np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])
                if not holes:
                    return [[outer]]
                e, f = lon0 + 18 * 2.6e-5, lon0 + 26 * 2.6e-5
                g, h = lat0 + 18 * 2e-5, lat0 + 26 * 2e-5
                return [[outer, np.array([(e, g), (f, g), (f, h), (e, h), (e, g)])]]
        return lat, lon, [Land()]

    def test_square_by_its_surface(self):
        """The user, 2026-11-11: "paint the plaza and apply a texture to it like the roads": each square's layer by its
        mapped surface, its holes (a fountain, a lawn) left as they were."""
        for lat0, lon0, surf, want in ((48.86, 2.32, "paving_stones", sf.PAVERS), (48.86, 2.32, "sett", sf.COBBLE),
                                       (48.86, 2.32, "asphalt", sf.ASPHALT), (40.71, -74.01, "bricks", sf.BRICK)):
            lat, lon, land = self._square(lat0, lon0, surf, holes=True)
            idx = np.full((50, 50), sf.GRASS, np.uint8)
            out = sf.paint_lots(idx, lat, lon, land)
            self.assertEqual(out[10, 10], want, surf)
            self.assertEqual(out[22, 22], sf.GRASS, "the hole")
            self.assertEqual(out[45, 45], sf.GRASS)
        lat, lon, land = self._square(48.86, 2.32, "sand")
        self.assertEqual(sf.paint_lots(np.full((50, 50), sf.GRASS, np.uint8), lat, lon, land)[10, 10], sf.GRASS,
                         "unpaved: the land cover")

    def test_square_by_its_own_tags(self):
        """surface:colour / paving_stones:material over the photo's vote and the surface rule (plazas.tag_look)."""
        import json
        for tags, want in (({"surface:colour": "red"}, sf.BRICK), ({"paving_stones:material": "concrete"}, sf.PAVERS),
                           ({"colour": "#b04a3a"}, sf.BRICK), ({"colour": "#9a9a9a"}, sf.PAVERS), ({}, sf.PAVERS)):
            lat, lon, land = self._square(48.86, 2.32, "paving_stones")
            land[0].attrs["tags"] = np.array([json.dumps(tags)], object)
            out = sf.paint_lots(np.full((50, 50), sf.DIRT, np.uint8), lat, lon, land,
                                lambda rings: [(plazas_mod().BRICK, 1.2)] * len(rings))
            self.assertEqual(out[10, 10], want, tags)

    def test_us_square_by_the_photo(self):
        """A US square mapped paving_stones: red brick where the photo shows red (us_looks), else grey pavers, also
        without a photo."""
        import plazas
        lat, lon, land = self._square(40.71, -74.01, "paving_stones")
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        self.assertEqual(sf.paint_lots(idx, lat, lon, land)[10, 10], sf.PAVERS, "no photo read: grey")
        red = sf.paint_lots(idx, lat, lon, land, lambda rings: [(plazas.BRICK, plazas.BRICK_REPEAT_M)] * len(rings))
        self.assertEqual(red[10, 10], sf.BRICK)
        grey = sf.paint_lots(idx, lat, lon, land, lambda rings: [plazas.PAVERS] * len(rings))
        self.assertEqual(grey[10, 10], sf.PAVERS)


class IslandFillTest(unittest.TestCase):
    def test_paved_island_left_to_its_photo(self):
        """A roundabout footprint the photo shows paved (Baltimore's Washington Monument circle) is not grassed over;
        a green one is."""
        poly = [(20, 20), (80, 20), (80, 80), (20, 80)]
        paved = np.full((100, 100, 3), (170, 165, 155), np.uint8)
        self.assertTrue(np.array_equal(sf._fill_island_photos(paved, [poly]), paved))
        grass = paved.copy()
        grass[30:70, 30:70] = (70, 120, 50)
        out = sf._fill_island_photos(grass, [poly])
        self.assertGreater(int(out[25, 25, 1]) - int(out[25, 25, 0]), 20, "the island grassed over")


class RoadToneTest(unittest.TestCase):
    """The roads painted in the photo's own pavement tone (earthfast.paint_lines_toned; the user, 2026-11-11: "start
    with 1")."""

    def test_tone_from_the_photo_not_the_cars(self):
        import fast
        rgb = np.full((200, 200, 3), (60, 110, 50), np.uint8)              # grass
        rgb[80:120, :] = (150, 148, 140)                                    # a pale concrete road across
        rgb[95:105, 20:40] = (20, 20, 25)                                   # a black car on it
        rgb[95:105, 120:126] = (250, 250, 250)                              # a marking
        segs = np.array([[0.0, 100.0, 200.0, 100.0]])
        cols = np.array([sf.PHOTO_ROAD_RGBA[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        tone = np.array([sf.PHOTO_ROAD_TONE[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        paved = np.array([list(sf.PHOTO_ROAD_RGBA).index("paved")], np.uint8)
        out = fast._ef.paint_lines_toned(rgb, segs, np.array([18.0]), paved, cols, tone, 12,
                                         sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        road = out[85:115, 5:195].reshape(-1, 3).astype(float)
        flat = np.array(sf.PHOTO_ROAD_RGBA["paved"][:3])
        self.assertGreater(road.mean(0)[0], flat[0] + 15, "lighter than the flat grey: the photo's concrete")
        self.assertLess(road.std(0).max(), 6.0, "even: no car or marking left in it")
        self.assertTrue((out[20, 20] == rgb[20, 20]).all(), "off the road: the photo")
        lum = road @ [0.299, 0.587, 0.114]
        self.assertLessEqual(lum.max(), sf.PHOTO_ROAD_TONE["paved"][1] + 1.0, "within the kind's range")
        cover = np.zeros((200, 200), np.float32)                            # a lot: paint_cover_toned
        cover[60:140, 60:140] = 1.0
        lot = rgb.copy()
        lot[60:140, 60:140] = (140, 138, 132)
        lot[90:100, 70:80] = (15, 15, 20)                                   # a parked car
        painted = fast._ef.paint_cover_toned(lot, cover, np.array(sf.PHOTO_ROAD_RGBA["paved"], np.float32),
                                             np.array(sf.PHOTO_ROAD_TONE["paved"], np.float32), 12,
                                             sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        inside = painted[65:135, 65:135].reshape(-1, 3).astype(float)
        self.assertGreater(inside.mean(0)[0], flat[0] + 15, "the lot's own pale asphalt")
        self.assertLess(inside.std(0).max(), 6.0, "no car left in it")
        self.assertTrue((painted[20, 20] == lot[20, 20]).all())
        bare = np.full((200, 200, 3), (60, 110, 50), np.uint8)              # no pavement in the photo: the flat colour
        flat_out = fast._ef.paint_lines_toned(bare, segs, np.array([18.0]), paved, cols, tone, 12,
                                              sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        self.assertTrue(np.allclose(flat_out[100, 100], flat, atol=1))

    def test_concrete_keeps_its_light_tone(self):
        """The user, 2026-11-12: "Concrete highways look too dark". A pale neutral pavement (a concrete motorway in
        NAIP: luma 165-200) keeps its shade on a paved road (it was held at the paved cap, 135, or left out of the
        samples past 185: the flat dark grey); a beige one (dry ground under a road drawn off its line) is held at the
        cap as before; a road the map says is concrete takes the photo's tone, its light flat colour without one."""
        import fast
        cols = np.array([sf.PHOTO_ROAD_RGBA[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        tone = np.array([sf.PHOTO_ROAD_TONE[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        segs = np.array([[0.0, 100.0, 200.0, 100.0]])
        kinds = list(sf.PHOTO_ROAD_RGBA)

        def painted(road_rgb, kind):
            rgb = np.full((200, 200, 3), (60, 110, 50), np.uint8)
            if road_rgb is not None:
                rgb[80:120, :] = road_rgb
            out = fast._ef.paint_lines_toned(rgb, segs, np.array([18.0]), np.array([kinds.index(kind)], np.uint8),
                                             cols, tone, 12, sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT,
                                             sf.PHOTO_TONE_GREEN)
            return float(np.median(out[90:110, 20:180].reshape(-1, 3).astype(float) @ [0.299, 0.587, 0.114]))
        self.assertGreater(painted((190, 188, 180), "paved"), 155.0, "pale concrete keeps its light grey")
        self.assertLess(painted((180, 165, 135), "paved"), 140.0, "a beige tone stays at the paved cap")
        self.assertLess(painted((100, 100, 104), "paved"), 105.0, "dark asphalt as before")
        conc = sf.PHOTO_ROAD_RGBA["concrete"]
        self.assertAlmostEqual(painted(None, "concrete"), 0.299 * conc[0] + 0.587 * conc[1] + 0.114 * conc[2],
                               delta=1.5)
        self.assertLess(painted((96, 96, 100), "concrete"), 125.0, "tagged concrete under a dark overlay: the photo's")


def plazas_mod():
    import plazas
    return plazas


class PhotoRoadsTest(unittest.TestCase):
    """Roads in the ground (surface.photo_roads, earthfast.paint_lines)."""

    def test_line_width_and_edge(self):
        import fast
        rgb = np.full((40, 40, 3), 200, np.uint8)
        out = fast._ef.paint_lines(rgb, np.array([[5.0, 20.0, 35.0, 20.0]]), np.array([4.0]), np.array([0], np.uint8),
                                   np.array([[0.0, 0.0, 0.0, 1.0]], np.float32))
        col = out[:, 20, 0]
        self.assertEqual(int(np.sum(col < 100)), 8, "eight pixels across a half width of 4")
        self.assertTrue(np.all(col[[10, 30]] == 200), "outside untouched")
        self.assertTrue(np.array_equal(rgb[20, 20], [200, 200, 200]), "the input untouched")

    def test_last_kind_wins(self):
        import fast
        rgb = np.zeros((20, 20, 3), np.uint8)
        segs = np.array([[0.0, 10.0, 20.0, 10.0], [10.0, 0.0, 10.0, 20.0]])
        out = fast._ef.paint_lines(rgb, segs, np.array([3.0, 3.0]), np.array([0, 1], np.uint8),
                                   np.array([[255, 0, 0, 1], [0, 0, 255, 1]], np.float32))
        self.assertEqual(list(out[10, 10]), [0, 0, 255])
        self.assertEqual(list(out[10, 2]), [255, 0, 0])

    def test_road_painted_at_its_width(self):
        import geodesy
        import roads
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        f = test_roads.features([[(-60, 0), (60, 0)]], ["residential"])
        rgb = np.full((128, 128, 3), 30, np.uint8)
        out = sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, [f])
        width = roads.road_specs(f)[0].width
        painted = int(np.sum(out[:, 64, 0] > 60))
        self.assertLessEqual(abs(painted - width), 2, f"{painted} px painted across a {width:.1f} m road")
        self.assertEqual(int(out[10, 64, 0]), 30, "the photo kept off the road")
        self.assertTrue(np.array_equal(sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, []), rgb))

    def test_tagged_concrete_painted_light(self):
        """A road the map says is concrete (concrete:plates too) is painted in concrete's light grey where the photo
        shows no pavement under it, not asphalt's."""
        import geodesy
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        rgb = np.full((128, 128, 3), (60, 110, 50), np.uint8)
        con = test_roads.features([[(-60, 0), (60, 0)]], ["residential"], surfaces=[(0, "concrete:plates")])
        asp = test_roads.features([[(-60, 0), (60, 0)]], ["residential"])
        lum = [float(sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, [f])[64, 64].astype(float)
                     @ [0.299, 0.587, 0.114]) for f in (con, asp)]
        self.assertGreater(lum[0], lum[1] + 50, f"concrete {lum[0]:.0f} vs asphalt {lum[1]:.0f}")


class FuelPadTest(unittest.TestCase):
    """Gas station forecourts painted asphalt (the user, 2026-10-23: "some stations spawn on dirt because we do not
    paint ashpat there"): Surface's store of the road tiles' pads (gasstations.tile_sites pads) and the three painters."""

    def ring(self, lat, lon, d=1e-4):
        return np.array([lat - d, lat - d, lat + d, lat + d]), np.array([lon - d, lon + d, lon + d, lon - d])

    def test_off_by_default(self):
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)])])
        self.assertEqual(sur.fuel_pads(np.array([40.0]), np.array([-80.0])), [])

    def test_store_by_area(self):
        # the road tiles hand their pads over (earthd); the painters ask for those around them, no map data read
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.gas_pads = True
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)]), ("b", [self.ring(41.0, -80.0)])])
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)])])            # (again from a re-sent tile: once)
        near = sur.fuel_pads(np.array([39.999, 40.001]), np.array([-80.001, -79.999]))
        self.assertEqual(len(near), 1)
        self.assertEqual(len(sur.fuel_pad_items(np.array([39.0, 42.0]), np.array([-81.0, -79.0]))), 2)
        self.assertEqual(sur.fuel_pads(np.array([10.0]), np.array([10.0])), [])

    def test_store_bounded(self):
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.gas_pads = True
        sur.add_fuel_pads([(str(k), [self.ring(40.0 + k * 1e-3, -80.0)]) for k in range(sf.FUEL_PAD_STATIONS + 10)])
        self.assertEqual(len(sur.fuel_pad_items(np.array([0.0, 90.0]), np.array([-180.0, 180.0]))),
                         sf.FUEL_PAD_STATIONS)

    def grid(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
        c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
        return lat, lon, [(np.array([c, c, d, d]), np.array([a, b, b, a]))]

    def test_paint_pads_asphalt(self):
        lat, lon, pads = self.grid()
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        out = sf.paint_pads(idx, lat, lon, pads)
        self.assertEqual(out[15, 15], sf.ASPHALT)
        self.assertEqual(out[40, 40], sf.DIRT)
        self.assertTrue(np.array_equal(sf.paint_pads(idx, lat, lon, []), idx))

    def test_photo_and_mask_pads(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        la, lo, _ = frame.enu_to_geodetic(np.array([-20.0, 20.0, 20.0, -20.0]), np.array([-10.0, -10.0, 10.0, 10.0]),
                                          np.zeros(4))
        pads = [(np.asarray(la), np.asarray(lo))]
        rgb = np.full((128, 128, 3), 30, np.uint8)
        out = sf.photo_pads(rgb, frame, -64.0, -64.0, 128.0, pads)
        self.assertGreater(int(out[64, 64, 0]), 60, "the pad painted")
        self.assertEqual(int(out[10, 10, 0]), 30, "the photo kept off it")
        m = sf.pads_mask(frame, -64.0, -64.0, 128.0, 128, pads)
        self.assertEqual(int(m[64, 64]), 255)
        self.assertEqual(int(m[10, 10]), 0)


class FieldTest(unittest.TestCase):
    def test_farmland_is_crop_soil(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
        c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
        ring = np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])

        class Fields:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["farmland", "parking"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                return [[ring]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_fields(idx, lat, lon, [Fields()])
        self.assertEqual(out[15, 15], sf.CROP)
        self.assertEqual(out[40, 40], sf.GRASS)
        self.assertTrue(np.array_equal(idx, np.full((50, 50), sf.GRASS, np.uint8)))

    def test_photo_furrows_run_with_the_long_side(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-30.0, 30.0, 30.0, -30.0, -30.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Field:
            kind = np.array([3], np.uint8)
            ids = np.array(["field-1"])
            attrs = {"class": np.array(["farmland"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((80, 80, 3), (40, 140, 50), np.uint8)
        out = sf.photo_fields(rgb, frame, -40.0, -40.0, 80.0, [Field()])
        self.assertTrue(np.array_equal(rgb[0, 0], [40, 140, 50]), "the input untouched, and outside the field")
        # the field is the middle band: rows ~30-50, columns ~10-70 (longer east-west, so furrows run east-west)
        window = out[32:48, 16:64].astype(np.int16)
        base = rgb[32:48, 16:64].astype(np.int16)
        delta = np.abs(window - base).sum(axis=2)
        self.assertGreater(int(delta.sum()), 0, "furrows darken the field")
        self.assertGreater(float(delta.mean(axis=1).std()), float(delta.mean(axis=0).std()) * 2,
                           "the stripes run with the long side")
        self.assertEqual(int(out[2, 2, 1]), 140, "outside the field the photo is unchanged")
        soil = np.abs(window.astype(np.int16) - np.array(sf.FARM_SOIL)).sum(axis=2)
        green = np.array([40, 140, 50], np.int16)
        self.assertGreater(int((soil < 80).sum()), 0, "the furrows stay bare soil")
        self.assertGreater(int(np.all(window == green, axis=2).sum()), 0, "the photo stays between the furrows")

    def test_dirt_road_is_not_striped(self):
        import geodesy
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        e = np.array([-30.0, 30.0, 30.0, -30.0, -30.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Field:
            kind = np.array([3], np.uint8)
            ids = np.array(["field-1"])
            attrs = {"class": np.array(["farmland"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        road = test_roads.features([[(0.0, -25.0), (0.0, 25.0)]], ["track"])
        rgb = np.full((80, 80, 3), (40, 140, 50), np.uint8)
        out = sf.photo_fields(rgb, frame, -40.0, -40.0, 80.0, [Field()], [road])
        self.assertTrue(np.array_equal(out[30:50, 35:45], rgb[30:50, 35:45]),
                        "furrows stop short of the dirt road")
        off = np.abs(out[30:50, 8:24].astype(np.int16) - rgb[30:50, 8:24].astype(np.int16)).sum()
        self.assertGreater(int(off), 0, "the field beside the road still has rows")
        self.assertTrue(np.array_equal(rgb, np.full((80, 80, 3), (40, 140, 50), np.uint8)))


class GolfSurfaceTest(unittest.TestCase):
    """Greens, fairways, rough and bunkers (Overture land_use class, subtype golf)."""

    def grid(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        return lat0, lon0, lat, lon

    def ring(self, lon0, lat0, c0, c1, r0, r1):
        a, b = lon0 + c0 * 2.6e-5, lon0 + c1 * 2.6e-5
        c, d = lat0 + r0 * 2e-5, lat0 + r1 * 2e-5
        return np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])

    def test_layers_cover_in_order_and_skip_other_bunkers(self):
        lat0, lon0, lat, lon = self.grid()
        rings = [
            self.ring(lon0, lat0, 5, 40, 5, 40),     # rough
            self.ring(lon0, lat0, 10, 30, 10, 30),   # fairway
            self.ring(lon0, lat0, 18, 26, 18, 26),   # green
            self.ring(lon0, lat0, 20, 23, 20, 23),   # bunker
            self.ring(lon0, lat0, 42, 48, 42, 48),   # military bunker
        ]

        class Land:
            kind = np.array([3, 3, 3, 3, 3], np.uint8)
            attrs = {
                "class": np.array(["rough", "fairway", "green", "bunker", "bunker"], object),
                "subtype": np.array(["golf", "golf", "golf", "golf", "military"], object),
            }

            def __len__(self):
                return 5

            def parts(self, i):
                return [[rings[i]]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_golf(idx, lat, lon, [Land()])
        self.assertEqual(out[8, 8], sf.GOLF_ROUGH)
        self.assertEqual(out[14, 14], sf.GOLF_FAIRWAY)
        self.assertEqual(out[18, 18], sf.GOLF_GREEN)   # (pixel centres: the bunker ring paints rows 19-22)
        self.assertEqual(out[21, 21], sf.GOLF_BUNKER)
        self.assertEqual(out[45, 45], sf.GRASS, "a bunker that is not a golf bunker stays grass")
        self.assertEqual(out[2, 2], sf.GRASS)
        self.assertTrue(np.array_equal(idx, np.full((50, 50), sf.GRASS, np.uint8)))

    def test_tee_is_fairway_and_a_course_outline_is_not(self):
        lat0, lon0, lat, lon = self.grid()
        rings = [self.ring(lon0, lat0, 8, 16, 8, 16), self.ring(lon0, lat0, 20, 40, 20, 40)]

        class Land:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["tee", "golf_course"], object),
                     "subtype": np.array(["golf", "golf"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                return [[rings[i]]]
        out = sf.paint_golf(np.full((50, 50), sf.GRASS, np.uint8), lat, lon, [Land()])
        self.assertEqual(out[12, 12], sf.GOLF_FAIRWAY)
        self.assertEqual(out[30, 30], sf.GRASS)

    def test_photo_tints_the_green_and_leaves_the_rest(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-15.0, 15.0, 15.0, -15.0, -15.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Green:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["green"], object), "subtype": np.array(["golf"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((80, 80, 3), 40, np.uint8)
        out = sf.photo_golf(rgb, frame, -40.0, -40.0, 80.0, [Green()])
        colour = np.array(sf.GOLF_PHOTO[2][1][:3], np.float32)
        op = float(sf.GOLF_PHOTO[2][1][3])
        expect = np.round(40 * (1.0 - op) + colour * op).astype(np.uint8)
        self.assertTrue(np.array_equal(out[40, 40], expect))
        self.assertTrue(np.array_equal(out[2, 2], [40, 40, 40]))
        self.assertTrue(np.array_equal(rgb[40, 40], [40, 40, 40]))


class ApronConcreteTest(unittest.TestCase):
    """An apron's slab joints, a gate's stand stains (surface._apron_slabs) and the infield's mown green
    (surface._infield_grass), in surface.photo_lots: subtle, over paving or vegetation only, the same in every tile."""
    FRAME = geodesy.EnuFrame(40.0, -76.0)
    CONCRETE, DRY, GREEN = (185, 183, 178), (150, 135, 85), (60, 100, 45)

    def lonlat(self, e, n):
        la, lo, _ = self.FRAME.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64), 0.0)
        return np.stack([lo, la], 1)

    def feats(self, rows):
        """Infrastructure Features of (kind, points, class) rows: points are (east, north) metres from the frame's origin."""
        geoms = []
        for kind, pts, _cls in rows:
            ring = list(pts) + ([pts[0]] if kind == mapgeom.POLYGON else [])
            geoms.append((kind, [[self.lonlat([p[0] for p in ring], [p[1] for p in ring])]]))
        f = mapgeom.build("infrastructure", np.array([f"i{k:03d}" for k in range(len(rows))]), geoms)
        f.attrs = {"class": mapgeom.text_column([r[2] for r in rows]),
                   "subtype": mapgeom.text_column(["airport"] * len(rows)),
                   "tags": mapgeom.text_column(["{}"] * len(rows)),
                   "surface": mapgeom.text_column([None] * len(rows))}
        return f

    def box(self, w, h, cx=0.0, cy=0.0):
        return [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)]

    def photo(self, texel, size=256.0, apron_box=(120.0, 60.0)):
        """A photo of a dry-grass field with a concrete apron (the box) on it, centred, and its Features."""
        px = int(round(size / texel))
        e, n = np.meshgrid((np.arange(px) + 0.5) * size / px - size / 2, size / 2 - (np.arange(px) + 0.5) * size / px)
        rgb = np.empty((px, px, 3), np.uint8)
        rgb[:] = self.DRY
        inside = (np.abs(e) < apron_box[0] / 2) & (np.abs(n) < apron_box[1] / 2)
        rgb[inside] = self.CONCRETE
        f = self.feats([(mapgeom.POLYGON, self.box(*apron_box), "apron"),
                        (mapgeom.POLYGON, self.box(600.0, 400.0), "international_airport")])
        return rgb, inside, f, size

    def lots(self, rgb, f, size, x0=None, y0=None):
        x0 = -size / 2 if x0 is None else x0
        y0 = -size / 2 if y0 is None else y0
        return sf.photo_lots(rgb, self.FRAME, x0, y0, size, [f])

    def test_joints_every_7_5_m_a_little_darker(self):
        rgb, inside, f, size = self.photo(0.25)
        base = sf.photo_pads(rgb, self.FRAME, -size / 2, -size / 2, size, aeroways.pads([f]), off_green=True)
        out = sf._apron_slabs(base, self.FRAME, -size / 2, -size / 2, size, [f])
        core = inside & (np.abs(np.arange(out.shape[1])[None, :] * 0.25 - size / 2) < 50) \
            & (np.abs(size / 2 - np.arange(out.shape[0])[:, None] * 0.25) < 25)
        was, now = base[core].astype(float).mean(axis=1), out[core].astype(float).mean(axis=1)
        ratio = now / was
        self.assertLess(float(ratio.min()), 0.97, "a joint is darker (a 0.3 m line on a 0.25 m texel: about 5.6 %)")
        self.assertGreater(float(ratio.min()), 0.88, "and under 12 %: subtle")
        self.assertLessEqual(float(ratio.max()), 1.0 + 1e-6)
        share = float((ratio < 0.985).mean())
        self.assertGreater(share, 0.04, "joints in both directions")
        self.assertLess(share, 0.20, "thin: a 0.3 m line every 7.5 m")
        # the lines repeat every 7.5 m along the apron's long edge: a row half way between two horizontal joints
        r = int((size / 2 + 11.25) / 0.25)
        row = out[r, :, :].astype(float).mean(axis=1)
        x = (np.arange(row.shape[0]) + 0.5) * 0.25 - size / 2
        sel = np.abs(x) < 50
        dark = np.flatnonzero(sel & (row < np.median(row[sel]) - 3))
        groups = np.split(dark, np.flatnonzero(np.diff(dark) > 3) + 1)
        centres = np.array([(x[g[0]] + x[g[-1]]) / 2 for g in groups if len(g)])
        self.assertGreaterEqual(len(centres), 12)
        self.assertTrue(np.allclose(np.diff(centres), 7.5, atol=0.3), np.diff(centres))

    def test_joints_follow_the_longest_edge_and_not_the_grass(self):
        # an apron turned 30 degrees: its joint lines turn with it
        c, s = np.cos(np.radians(30.0)), np.sin(np.radians(30.0))
        pts = [(c * x - s * y, s * x + c * y) for x, y in self.box(90.0, 45.0)]
        f = self.feats([(mapgeom.POLYGON, pts, "apron")])
        size, texel = 192.0, 0.25
        px = int(size / texel)
        e, n = np.meshgrid((np.arange(px) + 0.5) * texel - size / 2, size / 2 - (np.arange(px) + 0.5) * texel)
        u, v = e * c + n * s, -e * s + n * c
        rgb = np.full((px, px, 3), self.DRY, np.uint8)
        inside = (np.abs(u) < 45) & (np.abs(v) < 22.5)
        rgb[inside] = self.CONCRETE
        got = sf._apron_slabs(rgb, self.FRAME, -size / 2, -size / 2, size, [f])
        self.assertTrue(np.array_equal(got[~inside & (np.abs(u) > 55)], rgb[~inside & (np.abs(u) > 55)]), "grass untouched")
        v_line = np.abs(np.mod((u + 45) / 7.5 + 0.5, 1.0) - 0.5) * 7.5 < 0.1          # (on a joint, in the apron's frame)
        on = inside & v_line & (np.abs(u) < 38) & (np.abs(v) < 18)
        off = inside & (np.abs(np.mod((u + 45) / 7.5 + 0.5, 1.0) - 0.5) * 7.5 > 0.6) \
            & (np.abs(np.mod((v + 22.5) / 7.5 + 0.5, 1.0) - 0.5) * 7.5 > 0.6) & (np.abs(u) < 38) & (np.abs(v) < 18)
        self.assertLess(float(got[on].mean()), float(got[off].mean()) - 5.0)
        self.assertTrue(np.array_equal(got[off], rgb[off]), "between the joints: the photo")

    def test_coarse_texels_draw_one_faint_pixel_line(self):
        rgb, inside, f, size = self.photo(1.0)
        base = sf.photo_pads(rgb, self.FRAME, -size / 2, -size / 2, size, aeroways.pads([f]), off_green=True)
        out = sf._apron_slabs(base, self.FRAME, -size / 2, -size / 2, size, [f])
        ratio = (out[inside].astype(float).mean(axis=1) + 1e-9) / (base[inside].astype(float).mean(axis=1) + 1e-9)
        self.assertGreater(float(ratio.min()), 0.94, "faint at a 1 m texel (about 4 %)")
        self.assertLess(float(ratio.min()), 0.99, "but there")

    def test_stains_along_a_gates_centreline_and_the_joints_line_up_across_tiles(self):
        apron = (mapgeom.POLYGON, self.box(120.0, 60.0), "apron")
        gate = (mapgeom.POINT, [(3.0, 31.0)], "airport_gate")        # (just outside the apron's north edge)
        f = self.feats([apron, gate])
        size, texel = 128.0, 0.5
        px = int(size / texel)
        rgb = np.full((px, px, 3), self.CONCRETE, np.uint8)
        got = sf._apron_slabs(rgb, self.FRAME, -64.0, -64.0, size, [f])
        e = (np.arange(px) + 0.5) * texel - 64.0
        n = 64.0 - (np.arange(px) + 0.5) * texel
        row = got[int(np.argmin(np.abs(n - 12.0))), :, :].astype(float).mean(axis=1)      # (18 m in from the apron's edge)
        centre, beside = float(row[np.abs(e - 3.0) < 0.5].mean()), float(row[(e > 9.5) & (e < 12.5)].mean())
        self.assertLess(centre, beside - 3.0, "the stain: darker on the centreline")
        self.assertGreater(centre, beside * 0.8, "subtle")
        far = got[int(np.argmin(np.abs(n + 25.0))), :, :].astype(float).mean(axis=1)       # (past the stain's end)
        self.assertLess(abs(float(far[np.abs(e - 3.0) < 0.5].mean()) - float(far[(e > 9.5) & (e < 12.5)].mean())), 1.0)
        # a block of another origin draws the same joints and stains where they overlap
        r0, c0 = 40, 90
        part = sf._apron_slabs(rgb[r0:r0 + 64, c0:c0 + 64], self.FRAME, -64.0 + c0 * texel, 64.0 - (r0 + 64) * texel, 32.0, [f])
        diff = np.abs(part.astype(int) - got[r0:r0 + 64, c0:c0 + 64].astype(int))
        self.assertLessEqual(int(diff.max()), 1)
        self.assertLess(float((diff > 0).mean()), 0.01)

    def test_no_apron_no_change(self):
        f = self.feats([(mapgeom.LINE, [(-50.0, 0.0), (50.0, 0.0)], "taxiway")])
        rgb = np.full((64, 64, 3), 120, np.uint8)
        self.assertIs(sf._apron_slabs(rgb, self.FRAME, -32.0, -32.0, 64.0, [f]), rgb)
        self.assertIs(sf._apron_slabs(rgb, self.FRAME, -32.0, -32.0, 64.0, [None]), rgb)

    def test_infield_grass_half_way_to_mown_green_on_vegetation_only(self):
        size, texel = 128.0, 0.5
        px = int(size / texel)
        f = self.feats([(mapgeom.POLYGON, self.box(100.0, 100.0), "international_airport"),
                        (mapgeom.POLYGON, self.box(20.0, 20.0, 0.0, 0.0), "apron")])
        e, n = np.meshgrid((np.arange(px) + 0.5) * texel - 64, 64 - (np.arange(px) + 0.5) * texel)
        rgb = np.full((px, px, 3), self.GREEN, np.uint8)
        rgb[(e > 20) & (e < 40) & (n > 20)] = self.DRY
        rgb[(e > 20) & (e < 40) & (n < -20)] = (40, 80, 150)                 # water
        rgb[(e < -20) & (e > -40) & (n > 20)] = (140, 140, 138)              # a roof
        rgb[(e < -20) & (e > -40) & (n < -20)] = (150, 90, 60)               # bare soil
        painted = sf.photo_pads(rgb, self.FRAME, -64.0, -64.0, size, aeroways.pads([f]))        # (the apron's paving over the green)
        out = sf._infield_grass(painted, self.FRAME, -64.0, -64.0, size, [f], before=rgb)
        mown = sf._infield_target(painted).astype(float)
        for name, sel in (("green", (np.abs(e) < 15) & (n > 25) & (n < 45) & (np.abs(e) > 5)), ("dry", (e > 25) & (e < 35) & (n > 25) & (n < 40))):
            was = rgb[sel].astype(float)
            want = was + (mown - was) * sf.INFIELD_SHARE
            self.assertLess(float(np.abs(out[sel].astype(float) - want).max()), 1.01, name)
        for name, sel in (("water", (e > 25) & (e < 35) & (n < -25) & (n > -40)), ("roof", (e < -25) & (e > -35) & (n > 25) & (n < 40)),
                          ("soil", (e < -25) & (e > -35) & (n < -25) & (n > -40)), ("outside", (np.abs(e) > 55) | (np.abs(n) > 55)),
                          ("paving", (np.abs(e) < 8) & (np.abs(n) < 8))):
            self.assertTrue(np.array_equal(out[sel], (painted if name == "paving" else rgb)[sel]), name)
        self.assertTrue(np.array_equal(rgb[0, 0], self.GREEN), "the input untouched")

    def test_infield_keeps_the_photos_detail(self):
        size, texel = 128.0, 0.5
        px = int(size / texel)
        f = self.feats([(mapgeom.POLYGON, self.box(100.0, 100.0), "international_airport")])
        rng = np.random.default_rng(3)
        rgb = np.clip(np.array(self.GREEN, float) + rng.normal(0, 8, (px, px, 1)) + rng.normal(0, 2, (px, px, 3)), 0, 255).astype(np.uint8)
        out = sf._infield_grass(rgb, self.FRAME, -64.0, -64.0, size, [f])
        core = (slice(100, 156), slice(100, 156))
        s_in, s_out = (float(a[core].astype(float).std(axis=(0, 1)).mean()) for a in (rgb, out))
        self.assertGreater(s_out, 0.35 * s_in)
        self.assertLess(s_out, 0.65 * s_in)

    def test_infield_without_a_polygon_uses_the_pads_hull(self):
        size, texel = 512.0, 1.0
        px = int(size / texel)
        f = self.feats([(mapgeom.LINE, [(-50.0, 0.0), (50.0, 0.0)], "taxiway")])
        rgb = np.full((px, px, 3), self.DRY, np.uint8)                       # (the tile's own vegetation: dry, its median)
        for rr, cc in ((60, 0), (200, 0), (0, 240)):
            rgb[int(size / 2 - rr) - 2:int(size / 2 - rr) + 3, int(size / 2 + cc) - 2:int(size / 2 + cc) + 3] = self.GREEN
        out = sf.photo_lots(rgb, self.FRAME, -size / 2, -size / 2, size, [f])
        r = lambda n: int(size / 2 - n)
        c = lambda e: int(size / 2 + e)
        self.assertFalse(np.array_equal(out[r(60), c(0)], self.GREEN), "within 150 m of the taxiway: mown")
        self.assertTrue(np.array_equal(out[r(200), c(0)], self.GREEN), "past it: the photo")
        self.assertTrue(np.array_equal(out[r(0), c(240)], self.GREEN))

    def test_non_airport_ground_is_unchanged(self):
        rgb = np.full((64, 64, 3), self.GREEN, np.uint8)
        lot = self.feats([(mapgeom.POLYGON, self.box(30.0, 30.0), "parking")])
        lot.attrs["subtype"] = mapgeom.text_column(["transit"])
        out = sf.photo_lots(rgb, self.FRAME, -32.0, -32.0, 64.0, [lot])
        outside = np.ones((64, 64), bool)
        outside[16:48, 16:48] = False
        self.assertTrue(np.array_equal(out[outside], rgb[outside]), "no airport: no mown green, no joints")
        self.assertTrue(np.array_equal(sf.photo_lots(rgb, self.FRAME, -32.0, -32.0, 64.0, [None]), rgb))

    def test_deterministic(self):
        rgb, _inside, f, size = self.photo(0.5)
        a = self.lots(rgb, f, size)
        b = self.lots(rgb, f, size)
        self.assertTrue(np.array_equal(a, b))
        self.assertFalse(np.array_equal(a, rgb))


if __name__ == "__main__":
    unittest.main()
