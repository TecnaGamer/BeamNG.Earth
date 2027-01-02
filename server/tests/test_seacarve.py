"""seacarve: the sea floor carved under ocean polygons, deterministic and continuous across the shoreline
and across cells; the far tiles' DEM sea sunk; which water-tile samples are sea; near()."""
import gc
import math
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import seacarve  # noqa: E402
import staging  # noqa: E402

LAT0, LON0 = 39.28, -76.59
SEA_LAT = 39.27         # the "sea": every point south of this latitude in the test's area


class RawCodecTest(unittest.TestCase):
    def test_sparse_edge_slots_and_broadcast_lookups(self):
        n = seacarve.RAW_BLOCK_PX + 1
        depth = np.zeros((n, n), np.float32)[::-1]
        level = np.full((n, n), np.nan, np.float32).T
        outline = np.zeros((n, n), bool)
        depth[0, -1] = -0.0
        level[-1, 0] = np.array(0x7fc00012, np.uint32).view(np.float32)
        outline[-1, -1] = True
        r = depth, level, outline
        parts = seacarve._in_blocks(r)
        np.testing.assert_array_equal(parts[0].idx, [[0, 1], [2, 3]])
        j = np.array([0, n - 1])[:, None]
        i = np.array([0, n - 1])
        for plane, values in zip(parts, r):
            self.assertEqual(plane[j, i].tobytes(), values[j, i].tobytes())
            self.assertEqual(np.asarray(plane).tobytes(), values.tobytes())
            self.assertEqual(plane[-1, -1].tobytes(), values[1, 1].tobytes())  # padded land
            with self.assertRaises(IndexError):
                plane[2 * seacarve.RAW_BLOCK_PX, 0]

    def test_reuse_encoded_slots_after_publication_failure(self):
        carver = seacarve.SeaCarver.__new__(seacarve.SeaCarver)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cell.npz")
            carver._path = lambda x, y: path
            carver._loaded_once = {(1, 2)}
            np.savez(path, any=True, depth=np.full((3, 3), 150, np.int16),
                     level=np.full((3, 3), 1., np.float32), outline=np.zeros((3, 3), bool))
            with mock.patch.object(seacarve, "_encode", wraps=seacarve._encode) as encode, \
                    mock.patch.object(staging, "replace_cached", side_effect=OSError("read only")):
                blocks, complete, short = carver._load(1, 2)
            self.assertEqual(encode.call_count, 1)
            self.assertEqual((complete, short), (True, False))
            self.assertEqual(blocks[0][0, 0], 1.5)
            self.assertEqual(os.listdir(d), ["cell.npz"])

    def test_bad_slot_index_is_rejected_before_lookup(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bad.npy")
            words = np.array([seacarve.RAW_MAGIC, seacarve.RAW_BLOCK_PX, 1, 1, 2, 1], "<i4")
            slot = np.zeros(seacarve.RAW_BLOCK_PX ** 2 * seacarve.RAW_DTYPE.itemsize, np.uint8)
            np.save(path, np.concatenate([words.view(np.uint8), slot]))
            with self.assertRaisesRegex(ValueError, "index out of range"):
                seacarve._open_raw(path)


class Water:
    """mapgeom.Features-like: one ocean polygon (the area south of SEA_LAT) and one lake beside it."""

    def __init__(self, polys):
        self.polys = polys
        self.attrs = {"subtype": np.array([s for s, _ in polys])}
        self.kind = np.full(len(polys), 3, np.uint8)

    def parts(self, i):
        return [[np.asarray(self.polys[i][1], np.float64)]]


class Cell:
    def __init__(self, water):
        self.layers = {"water": water}


class FakeMapData:
    release = "test"

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def cell(self, key, layers=None, kind="demand"):
        self.calls += 1
        if self.fail:
            raise OSError("offline")
        ocean = [(-77.5, 38.5), (-75.5, 38.5), (-75.5, SEA_LAT), (-77.5, SEA_LAT), (-77.5, 38.5)]
        lake = [(-76.62, 39.30), (-76.61, 39.30), (-76.61, 39.31), (-76.62, 39.31), (-76.62, 39.30)]
        return Cell(Water([("ocean", ocean), ("lake", lake)]))


class FakeBathy:
    """netfetch.Fetcher-like: NOAA's export, a sea floor BATHY m deep everywhere (a float TIFF)."""
    BATHY = -10.0

    def __init__(self):
        self.calls = 0

    def get(self, url, kind="demand"):
        import io
        import re
        from types import SimpleNamespace
        from PIL import Image
        self.calls += 1
        n = int(re.search(r"size=(\d+),", url).group(1))
        buf = io.BytesIO()
        Image.fromarray(np.full((n, n), self.BATHY, np.float32), mode="F").save(buf, "TIFF")
        return SimpleNamespace(body=buf.getvalue())


class BathyMapData(FakeMapData):
    def __init__(self):
        super().__init__()
        self.fetcher = FakeBathy()


def south(m):
    """The point m metres south of (SEA_LAT, LON0) (negative: north, on land)."""
    return SEA_LAT - m / 111320.0


class SeaRasterTest(unittest.TestCase):
    def test_lagoon_contact_matches_shore_steps(self):
        m = np.zeros((17, 17), bool)
        m[8, 8] = True
        steps = seacarve.shore_steps(~m, 9)
        for k in range(9):
            for y, x in ((0, 3), (0, 4), (2, 2), (6, 7), (7, 7), (8, 8)):
                other = np.zeros_like(m)
                other[y, x] = True
                self.assertEqual(seacarve._touches(m, other, k), steps[y, x] <= k)

    def test_coarse_offsets_flatness_and_bank_cutoff(self):
        step = seacarve.RIVER_DEM_STEP
        mask = np.zeros((6 * step, 9 * step), bool)
        mask[step:4 * step, 2 * step:5 * step] = True
        mask[0, -1] = True  # no interior in this component
        dem = np.full((5, 8), 2.25)
        sc = seacarve.SeaCarver.__new__(seacarve.SeaCarver)
        sc._coarse_dem = lambda *args: (dem, 0, 2)
        level = sc._river_levels(mask, 0, 0)
        self.assertEqual(level[step, 2 * step], np.float32(2.2))
        self.assertTrue(np.isnan(level[0, -1]))
        self.assertFalse(sc._lake_dry(mask, 1.25, 0, 0).any())
        dem[2, 1] += 0.5  # the only interior sample is well above the minimum
        self.assertTrue(np.isnan(sc._river_levels(mask, 0, 0)).all())
        self.assertEqual(sc._lake_dry(mask, 1.25, 0, 0).sum(), step ** 2)

    def test_finish_checks_interior_before_extending_levels(self):
        from unittest.mock import patch
        sc = seacarve.SeaCarver.__new__(seacarve.SeaCarver)
        sea = np.zeros((8, 8), bool)
        depth = np.zeros(sea.shape, np.float32)
        level = np.full(sea.shape, np.nan, np.float32)
        level[1, 3] = 4.0
        outline = sea.copy()
        args = sea, depth, level, outline, 0, 0, 8, 1.5, False
        with patch.multiple(seacarve, CELL_PX=4, PAD_PX=2, OUTLINE_PAD_PX=1, LEVEL_PAD_PX=1), \
                patch.object(seacarve.natural, "BATHY", False):
            self.assertIsNone(sc._finish(*args))
            outline[1, 3] = True
            d, z, o, complete = sc._finish(*args)
        self.assertTrue(complete and o[1, 2])
        self.assertEqual(z[1, 2], 4.0)
        self.assertTrue(np.isnan(z[2, 2]))
        self.assertEqual(d.shape, (6, 6))
        self.assertFalse(np.shares_memory(d, depth))
        self.assertTrue(np.isnan(level[2, 3]))

    def test_short_coarse_dem_is_rejected(self):
        mask = np.ones((8, 8), bool)
        dem = np.zeros((1, 1), np.float64)
        with self.assertRaises(ValueError):
            seacarve._raster_native().sea_lake_dry(mask, dem, (4, 0, 0), 1.)


class SeaCarveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sc = seacarve.SeaCarver(FakeMapData(), self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_depth_from_the_shore(self):
        d = [float(self.sc.depth(np.array([south(m)]), np.array([LON0]))[0]) for m in (-20, -2, 2, 10, 20, 100)]
        self.assertEqual(d[0], 0.0, "land")
        self.assertLess(d[1], 0.3, "within a pixel of the shore: hardly any depth")
        self.assertTrue(0 < d[2] < d[3] < d[4], f"deeper away from the shore: {d}")
        self.assertAlmostEqual(d[3], seacarve.DEPTH_SLOPE * 10, delta=0.6)
        self.assertEqual(d[5], seacarve.DEPTH_CAP)

    def test_lakes_are_not_sea(self):
        self.assertEqual(float(self.sc.depth(np.array([39.305]), np.array([-76.615]))[0]), 0.0)

    def test_continuous_across_cells(self):
        """Along a line through a cell edge the depth changes no more than its slope allows."""
        x, _ = seacarve._merc(np.array([SEA_LAT]), np.array([LON0]))
        edge_px = (math.floor(x[0] / seacarve.CELL_PX) + 1) * seacarve.CELL_PX
        edge_lon = edge_px / (256 << seacarve.PX_ZOOM) * 360.0 - 180.0
        lons = edge_lon + np.linspace(-0.0003, 0.0003, 61)
        d = self.sc.depth(np.full(61, south(12)), lons)
        self.assertLess(float(np.abs(np.diff(d)).max()), 0.05, d)

    def test_carve(self):
        lat = np.array([south(-50), south(50)])
        lon = np.full(2, LON0)
        z = np.array([3.21, 0.4])
        out = self.sc.carve(lat, lon, z)
        self.assertEqual(out[0], 3.21, "land: the DEM bit for bit")
        self.assertAlmostEqual(out[1], -seacarve.DEPTH_CAP, places=5)

    def test_cached_on_disk_and_deterministic(self):
        lat = np.array([south(7.3), south(31)])
        lon = np.array([LON0, LON0 + 0.001])
        a = seacarve.SeaCarver(BathyMapData(), self.tmp.name).depth(lat, lon)
        md = BathyMapData()
        b = seacarve.SeaCarver(md, self.tmp.name).depth(lat, lon)
        self.assertEqual(md.calls + md.fetcher.calls, 0, "read back from disk")
        np.testing.assert_array_equal(a, b)
        with tempfile.TemporaryDirectory() as other:
            np.testing.assert_array_equal(a, seacarve.SeaCarver(BathyMapData(), other).depth(lat, lon))

    @mock.patch.object(staging, "ADAPTIVE", False)  # exercise the legacy NPZ path
    def test_damaged_cell_files_built_again(self):
        """A cell file left empty, cut short or zeroed (a crash after its write) is built again, not an exception at
        every far tile and terrain block over the cell for good (telemetry 2026-11-08: far tiles' EOFError and
        BadZipFile)."""
        import glob
        lat = np.array([south(7.3), south(31)])
        lon = np.array([LON0, LON0 + 0.001])
        good = seacarve.SeaCarver(BathyMapData(), self.tmp.name).depth(lat, lon)
        files = glob.glob(os.path.join(self.tmp.name, "**", "*.npz"), recursive=True)
        self.assertTrue(files)
        for name, damage in (("empty", lambda b: b""), ("cut short", lambda b: b[:len(b) // 2]),
                             ("zeroed", lambda b: b"\0" * len(b))):
            for p in files:
                for raw in glob.glob(p[:-4] + ".rawb.npy"):
                    os.remove(raw)
                with open(p, "rb") as f:
                    body = f.read()
                with open(p, "wb") as f:
                    f.write(damage(body))
            with self.assertLogs("earthd.staging", "WARNING"):
                got = seacarve.SeaCarver(BathyMapData(), self.tmp.name).depth(lat, lon)
            np.testing.assert_array_equal(got, good, name)
            for p in files:
                with np.load(p) as f:       # written whole again
                    self.assertIn("any", f.files, name)

    def test_raw_copy_stores_only_the_blocks_with_water(self):
        """The raw copy keeps the RAW_BLOCK_PX blocks with water (and one land block): a landlocked first visit's
        cells were 9.4 MB each, 3 % of their pixels water (2026-11-05). Read back the same, lookups and all of it."""
        n = 1026
        rng = np.random.default_rng(3)
        depth = np.zeros((n, n), np.float32)
        level = np.full((n, n), np.nan, np.float32)
        outline = np.zeros((n, n), bool)
        depth[100:140, 600:700] = rng.random((40, 100), np.float32) * 3     # a pond
        level[98:142, 598:702] = 212.3
        outline[500:503, :] = True                                          # a river's outline across
        level[1020:, 1020:] = 0.0                                           # (a level of 0: not land)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.rawb.npy")
            seacarve._write_raw(p, (depth, level, outline))
            self.assertLess(os.path.getsize(p), 0.15 * n * n * seacarve.RAW_DTYPE.itemsize)
            got = seacarve._open_raw(p)
            for a, b in zip(got, (depth, level, outline)):
                self.assertEqual(a.shape, (n, n))
                np.testing.assert_array_equal(np.asarray(a), b)
                j, i = rng.integers(0, n, 3000), rng.integers(0, n, 3000)
                np.testing.assert_array_equal(a[j, i], b[j, i])
            self.assertEqual(float(got[1][1025, 1025]), 0.0)
            del got, a             # the loop variable also owns a mapped view; Windows cannot truncate it alive
            gc.collect()
            with open(p, "r+b") as fh:          # damaged: not read (the npz serves, and the copy is written again)
                fh.seek(-10, 2)
                fh.truncate()
            with self.assertRaises((ValueError, OSError)):   # Windows mmap rejects a truncated mapping with OSError
                seacarve._open_raw(p)
            # a raster under 2 x 2 px (water()'s lookup reads 2 x 2 pixels): damaged, the raw copy and the npz alike
            one = (np.ones((1, 1), np.float32),) * 2 + (np.zeros((1, 1), bool),)
            q = os.path.join(d, "one.rawb.npy")
            seacarve._write_raw(q, one)
            with self.assertRaises(ValueError):
                seacarve._open_raw(q)
            z = os.path.join(d, "one.npz")
            np.savez_compressed(z, any=True, depth=np.ones((1, 1), np.int16), level=one[1], outline=one[2])
            self.assertIsNone(staging.read_npz(z, lambda f: (seacarve._npz_raster(f),)))
            self.assertFalse(os.path.exists(z))

    def test_rasters_in_memory_as_blocks_bit_for_bit(self):
        """A cell decoded in a process is kept as its blocks (_in_blocks), not three full planes: the land blocks share
        one slot, and what is read back is the raster bit for bit, a -0.0 depth or another NaN in a land block too."""
        n = 1026
        rng = np.random.default_rng(5)
        depth = np.zeros((n, n), np.float32)
        level = np.full((n, n), np.nan, np.float32)
        outline = np.zeros((n, n), bool)
        depth[100:140, 600:700] = rng.random((40, 100), np.float32) * 3
        level[98:142, 598:702] = 212.3
        depth[900, 5] = -0.0                                                # (a rounded -0.0: not land's +0.0)
        level[7, 900] = np.array(0x7fc00001, np.uint32).view(np.float32)   # (another NaN)
        got = seacarve._in_blocks((depth, level, outline))
        self.assertTrue(all(isinstance(a, seacarve._Blocks) for a in got))
        self.assertLess(got[0].data.base.nbytes, 0.1 * n * n * seacarve.RAW_DTYPE.itemsize)
        for a, b in zip(got, (depth, level, outline)):
            self.assertEqual(a.shape, (n, n))
            whole = np.asarray(a)
            self.assertEqual(whole.dtype, b.dtype)
            self.assertEqual(whole.tobytes(), b.tobytes())
            j, i = rng.integers(0, n, 3000), rng.integers(0, n, 3000)
            self.assertEqual(a[j, i].tobytes(), b[j, i].tobytes())
        self.assertIsNone(seacarve._in_blocks(None))
        odd = (np.zeros((3, 4), np.float32),) * 3                          # (not a square raster: as it is)
        self.assertIs(seacarve._in_blocks(odd), odd)

    def test_lookup_from_the_blocks(self):
        """water()'s cell lookup (earthfast.sea_cell_lookup) reads the block-stored raster: the depth bilinear across a
        block edge and the raster's last pixels (clamped past it), the nearest pixel's level, only the cell's points
        written; plain planes give the same; by the sea a raster without its bathymetry writes nothing (False)."""
        n, b, c = 1026, seacarve.RAW_BLOCK_PX, seacarve.CELL_PX
        jj, ii = np.mgrid[0:n, 0:n].astype(np.float32)
        depth = (ii * 0.25 + jj * 0.5).astype(np.float32)
        level = np.full((n, n), 30.0, np.float32)
        level[:, 2 * b:] = 40.0
        r = seacarve._in_blocks((depth, level, np.zeros((n, n), bool)))
        kx, ky = 70, 90
        fx = np.array([b - 0.25, 2 * b + 0.5, n + 3.0, 10.0])          # raster coords: pixel i's centre at i + 0.5
        fy = np.array([b + 0.75, 5.5, n + 3.0, 10.0])
        mx, my = fx + kx * c - 0.5, fy + ky * c - 0.5
        cx = np.array([kx, kx, kx, kx + 1], np.int64)
        cy = np.full(4, ky, np.int64)
        for planes in (r, (depth, level)):
            d, lv = np.full(4, -1, np.float32), np.full(4, -1, np.float32)
            self.assertTrue(seacarve._lookup(planes, (mx, my, cx, cy), kx, ky, (d, lv), False))
            want = [fx[0] * 0.25 + fy[0] * 0.5, fx[1] * 0.25 + fy[1] * 0.5, (n - 1) * 0.75, -1]   # (exact in f32)
            self.assertEqual(d.tolist(), np.float32(want).tolist())
            self.assertEqual(lv.tolist(), [30.0, 40.0, 40.0, -1])
        sea = (depth, np.where(ii > 50, np.float32(seacarve.SEA_E), np.float32(30.0)).astype(np.float32))
        d = np.full(4, -1, np.float32)
        self.assertFalse(seacarve._lookup(seacarve._in_blocks(sea + (np.zeros((n, n), bool),)), (mx, my, cx, cy),
                                          kx, ky, (d, d.copy()), True))
        self.assertEqual(d.tolist(), [-1] * 4)

    @mock.patch.object(staging, "ADAPTIVE", False)  # exercise the legacy NPZ path
    def test_raw_copy_and_older_cells(self):
        """Read back memory-mapped (the raw copy) and from a cell cached before the raw copies (converted): the
        same water as the build."""
        import glob
        lat = np.array([south(7.3), south(31), south(-20)])
        lon = np.array([LON0, LON0 + 0.001, LON0])
        first = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        a = first.water(lat, lon)
        raws = glob.glob(os.path.join(self.tmp.name, "**", "*.rawb.npy"), recursive=True)
        self.assertFalse(raws, "no raw copy at a cell's first use (SeaCarver._second_use)")
        first._mem.clear()              # (out of the process's MEM_CELLS: needed again)
        first.water(lat, lon)
        raws = glob.glob(os.path.join(self.tmp.name, "**", "*.rawb.npy"), recursive=True)
        self.assertTrue(raws, "written at its second use")
        sc = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        b = sc.water(lat, lon)
        mapped = next(r for r, _, _ in sc._mem.values() if r is not None)[0].data
        self.assertFalse(mapped.flags.owndata or mapped.flags.writeable, "a view of the raw copy's mapping")
        del sc, mapped
        gc.collect()  # the mappings closed: Windows removes no mapped file
        for r in raws:
            os.remove(r)
        csc = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        c = csc.water(lat, lon)         # (from the npz, a cell cached before the raw copies)
        csc._mem.clear()
        csc.water(lat, lon)
        self.assertTrue(glob.glob(os.path.join(self.tmp.name, "**", "*.rawb.npy"), recursive=True))
        for x in (b, c):
            np.testing.assert_array_equal(a[0], x[0])
            np.testing.assert_array_equal(a[1], x[1])

    @mock.patch.object(staging, "ADAPTIVE", True)
    @mock.patch.object(staging, "REUSE", True)
    def test_compact_cells_preserve_all_planes_without_a_second_copy(self):
        root = Path(self.tmp.name)
        lat, lon = np.array([south(100)]), np.array([LON0])
        carver = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        expected = carver.water(lat, lon)
        cells = list(root.rglob("*.cips"))
        self.assertTrue(cells)
        self.assertFalse(list(root.rglob("*.rawb.npy")))
        self.assertFalse(list(root.rglob("*.npz")))
        before = {p: p.stat().st_mtime_ns for p in cells}
        for _ in range(2):
            reader = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
            for (x, y), (r, complete, _) in carver._mem.items():
                self.assertTrue(complete and reader.ready(x, y))
                result, full = reader.land_raster(x, y)
                self.assertTrue(full)
                for a, b in zip(r, result):
                    self.assertEqual(np.asarray(a).tobytes(), np.asarray(b).tobytes())
                    self.assertFalse(b.data.flags.writeable)
            for a, b in zip(reader.water(lat, lon), expected):
                np.testing.assert_array_equal(a, b)
            self.assertEqual(reader.md.calls + reader.md.fetcher.calls, 0)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in cells})
        self.assertFalse(list(root.rglob("*.rawb.npy")))

    @mock.patch.object(staging, "ADAPTIVE", True)
    @mock.patch.object(staging, "REUSE", True)
    def test_compact_damage_and_wrong_cell_are_misses(self):
        root = Path(self.tmp.name)
        lat, lon = np.array([south(100)]), np.array([LON0])
        a = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        good = a.depth(lat, lon)
        p = next(root.rglob("*.cips"))
        wrong = p.with_name("0.cips")
        wrong.write_bytes(p.read_bytes())
        with self.assertRaises(ValueError):
            seacarve._open_compact(str(wrong))
        for bad in (b"", p.read_bytes()[:-1], bytes(32) + b"\xff" * 4):
            p.write_bytes(bad)
            b = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
            np.testing.assert_array_equal(good, b.depth(lat, lon))
            self.assertGreater(b.md.calls, 0)
            seacarve._open_compact(str(p))

    @mock.patch.object(staging, "ADAPTIVE", True)
    @mock.patch.object(staging, "REUSE", True)
    def test_compact_short_never_persists_and_failed_write_retains_raster(self):
        root = Path(self.tmp.name)
        carver = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        a = np.ones((32, 32), np.float32)
        data = (a, a, a.astype(bool), True)
        with mock.patch.object(carver, "_build", return_value=(data, True)):
            self.assertEqual(carver._load(1, 2)[1:], (False, True))
        self.assertFalse(list(root.rglob("*.cips")))
        with mock.patch.object(carver, "_build", return_value=(data, False)), \
                mock.patch.object(staging, "replace_cached", side_effect=OSError("no space")):
            r, complete, short = carver._load(1, 2)
        self.assertTrue(complete and not short)
        self.assertEqual(r[0][0, 0], 1.0)
        self.assertFalse(list(root.rglob("*.tmp")))
        self.assertFalse(list(root.rglob("*.cips")))

    @mock.patch.object(staging, "ADAPTIVE", True)
    @mock.patch.object(staging, "REUSE", True)
    def test_regional_water_uses_exact_identity_without_extraction(self):
        import bakepack
        import cipwater
        with mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "tools"), *sys.path]):
            import prepare_cip_roads
        root = Path(self.tmp.name)
        dest = root / "new"
        (dest / bakepack.SUBDIR).mkdir(parents=True)
        lat, lon = np.array([south(100)]), np.array([LON0])
        carver = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        a = carver.depth(lat, lon)
        report = prepare_cip_roads.water(root, dest)
        self.assertEqual(report["cells"], 1)
        x, y = next(iter(carver._mem))
        b = seacarve.SeaCarver(BathyMapData(), str(dest))
        self.assertTrue(b.ready(x, y))
        self.assertTrue(b.land_raster(x, y)[1])
        np.testing.assert_array_equal(b.depth(lat, lon), a)
        self.assertFalse(list(dest.rglob("*.cips")))
        self.assertEqual(b.md.calls + b.md.fetcher.calls, 0)
        b.md.release = "other"
        self.assertFalse(seacarve.SeaCarver(b.md, str(dest)).ready(x, y))
        pack = dest / bakepack.SUBDIR / cipwater.FILE
        bad = bytearray(pack.read_bytes())
        bad[-1] ^= 1
        pack.write_bytes(bad)
        c = seacarve.SeaCarver(BathyMapData(), str(dest))
        np.testing.assert_array_equal(c.depth(lat, lon), a)
        self.assertGreater(c.md.calls, 0)

    def test_without_bathymetry_not_cached(self):
        lat, lon = np.array([south(50)]), np.array([LON0])
        self.sc.depth(lat, lon)
        md = FakeMapData()
        seacarve.SeaCarver(md, self.tmp.name).depth(lat, lon)
        self.assertGreater(md.calls, 0, "built again (the bathymetry may come later)")

    def test_bathymetry_depths(self):
        sc = seacarve.SeaCarver(BathyMapData(), None)
        d = [float(sc.depth(np.array([south(m)]), np.array([LON0]))[0]) for m in (-20, 3, 10, 100)]
        self.assertEqual(d[0], 0.0)
        self.assertAlmostEqual(d[2], seacarve.SHORE_SLOPE * 10, delta=1.0)
        self.assertAlmostEqual(d[3], -FakeBathy.BATHY, places=1)
        self.assertTrue(0 < d[1] < d[2] < d[3])

    def test_no_sea_floor_in_the_mosaic_generic_floor(self):
        """The mosaic's land DEM over a harbour (no depths): the generic floor, not BATHY_MIN (Sydney Harbour)."""
        md = BathyMapData()
        md.fetcher.BATHY = 3.0
        sc = seacarve.SeaCarver(md, None)
        self.assertAlmostEqual(float(sc.depth(np.array([south(100)]), np.array([LON0]))[0]), seacarve.DEPTH_CAP,
                               places=1)

    def test_harbour_water_is_sea(self):
        """natural=water + water=harbour (Port Jackson) is the sea, not a lake (its tags in Overture's attrs)."""
        class Tagged(FakeMapData):
            def cell(self, key, layers=None, kind="demand"):
                harbour = [(-77.5, 38.5), (-75.5, 38.5), (-75.5, SEA_LAT), (-77.5, SEA_LAT), (-77.5, 38.5)]
                w = Water([("water", harbour)])
                w.attrs["tags"] = np.array(['{"natural":"water","water":"harbour"}'], object)
                return Cell(w)
        sc = seacarve.SeaCarver(Tagged(), None)
        d, lv = sc.water(np.array([south(100)]), np.array([LON0]))
        self.assertEqual(float(lv[0]), seacarve.SEA_E)
        self.assertGreater(float(d[0]), 1.0)

    def test_a_lakes_harbour_is_not_the_sea(self):
        """GitHub #45: Chicago's harbours on Lake Michigan (176 m), tagged water=harbour, were carved as the sea at 0 m:
        holes 180 m deep. Near sea level (Port Jackson's DEM reads 2-6 m) it is still the sea."""
        class Tagged(FakeMapData):
            def cell(self, key, layers=None, kind="demand"):
                harbour = [(-77.5, 38.5), (-75.5, 38.5), (-75.5, SEA_LAT), (-77.5, SEA_LAT), (-77.5, 38.5)]
                w = LakeWater([("water", harbour)], ["h"])
                w.attrs["tags"] = np.array(['{"natural":"water","water":"harbour"}'], object)
                return Cell(w)

        class Dem:
            def __init__(self, z):
                self.z = z

            def sample(self, lat, lon, zoom, progress=None):
                return np.full(np.shape(lat), self.z)
        p = (np.array([south(100)]), np.array([LON0]))
        high = seacarve.SeaCarver(Tagged(), None, dem=Dem(176.0))
        self.assertFalse(bool(high.sea_at(Dem(176.0), *p, 512.0)[0]))
        self.assertAlmostEqual(float(high.lake_at(*p)[0]), 176.0, delta=seacarve.SHORE_DROP_M + 0.05)   # a lake at its level
        low = seacarve.SeaCarver(Tagged(), None, dem=Dem(4.0))
        self.assertTrue(bool(low.sea_at(Dem(4.0), *p, 512.0)[0]))

    def test_without_waiting(self):
        """Cells not at hand: the DEM band now, the cell built in the background for the next ask."""
        import time

        class Dem:
            def sample(self, lat, lon, zoom, progress=None):
                return np.full(np.shape(lat), 25.0)         # land by the band everywhere
        sc = seacarve.SeaCarver(BathyMapData(), self.tmp.name)
        p = (np.array([south(100)]), np.array([LON0]))
        self.assertFalse(sc.sea_at(Dem(), *p, 512.0, wait=False)[0], "the band (cell not at hand)")
        for _ in range(600):                 # (30 s: the gate's parallel lanes starved the 5 s this had, train26b 2026-12-14)
            if sc.ready(*map(int, np.floor(np.array(seacarve._merc(*p)) / seacarve.CELL_PX).ravel())):
                break
            time.sleep(0.05)
        self.assertTrue(sc.sea_at(Dem(), *p, 512.0, wait=False)[0], "the polygons once built")

    def test_no_map_data_no_sea(self):
        sc = seacarve.SeaCarver(FakeMapData(fail=True), None)
        self.assertFalse(sc.depth(np.array([south(100)]), np.array([LON0])).any())

    def test_near(self):
        self.assertTrue(self.sc.near(south(-1000), LON0, 2000))
        self.assertFalse(self.sc.near(south(-5000), LON0, 2000))


LAKE_LAT, LAKE_LON = 39.30, -76.62        # a 600 m x 600 m lake (north of the test's sea)
D = 600 / 111320.0


class LakeWater(Water):
    def __init__(self, polys, ids):
        super().__init__(polys)
        self.ids = np.array(ids)
        n = len(polys)
        self.attrs["class"] = np.array([""] * n, object)
        self.attrs["is_intermittent"] = np.zeros(n, bool)


class LakeMapData(FakeMapData):
    def cell(self, key, layers=None, kind="demand"):
        self.calls += 1
        sq = lambda la, lo, d: [(lo, la), (lo + d, la), (lo + d, la + d), (lo, la + d), (lo, la)]   # noqa: E731
        return Cell(LakeWater([("lake", sq(LAKE_LAT, LAKE_LON, D)),
                               ("pond", sq(LAKE_LAT, LAKE_LON + 2 * D, 0.00005)),     # ~5 m: too small
                               ("lake", sq(LAKE_LAT + 2 * D, LAKE_LON, D))],          # not flat
                              ["a", "b", "c"]))


class LakeDem:
    """50 m inside the first lake, sloping across the third, 60 m around (a valley at 30 m east of x+D)."""

    def sample(self, lat, lon, zoom, progress=None):
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        e = np.full(lat.shape, 60.0)
        e[(lon > LAKE_LON + 1.2 * D) & (lat < LAKE_LAT + D)] = 30.0
        in1 = (lat > LAKE_LAT) & (lat < LAKE_LAT + D) & (lon > LAKE_LON) & (lon < LAKE_LON + D)
        e[in1] = 50.0
        island = (np.abs(lat - LAKE_LAT - 0.75 * D) < 0.08 * D) & (np.abs(lon - LAKE_LON - 0.75 * D) < 0.08 * D)
        e[island] = 56.0                # an island inside the outline
        in3 = (lat > LAKE_LAT + 2 * D) & (lat < LAKE_LAT + 3 * D) & (lon > LAKE_LON) & (lon < LAKE_LON + D)
        e[in3] = 40.0 + (lat[in3] - LAKE_LAT - 2 * D) / D * 20.0
        return e


class GatedBathy(FakeBathy):
    """NOAA's export held until the gate opens (a slow server)."""

    def __init__(self):
        super().__init__()
        import threading
        self.gate = threading.Event()

    def get(self, url, kind="demand"):
        self.gate.wait(60)    # longer than the joins below: a loaded machine must not open it early
        return super().get(url, kind)


class LandLookupTest(unittest.TestCase):
    """Lookups on land in a coastal cell do not wait for the sea's bathymetry (a coastal first visit's road tiles
    waited minutes for NOAA, 2026-11-06), and get what they would have got after it; a lookup by the sea waits."""

    def run_bg(self, fn):
        import threading
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", fn()), daemon=True)
        t.start()
        return t, out

    def test_land_without_waiting_sea_waits(self):
        md = BathyMapData()
        md.fetcher = GatedBathy()
        land = (np.array([south(-200), south(-40), south(-10)]), np.array([LON0, LON0 + 0.002, LON0]))
        sea = (np.array([south(100)]), np.array([LON0]))
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as d2:
            sc = seacarve.SeaCarver(md, d)
            t, out = self.run_bg(lambda: sc.water(*land))
            t.join(20)
            self.assertFalse(t.is_alive(), "land: answered with the bathymetry still out")
            calls = md.calls
            ts, outs = self.run_bg(lambda: sc.water(*sea))
            ts.join(0.5)
            self.assertTrue(ts.is_alive(), "by the sea: waits for it")
            md.fetcher.gate.set()
            ts.join(20)
            self.assertFalse(ts.is_alive(), "by the sea: answered once the bathymetry is in")
            self.assertAlmostEqual(float(outs["r"][0][0]), -FakeBathy.BATHY, places=1)
            rsc = seacarve.SeaCarver(BathyMapData(), d2)
            ref = rsc.water(*land)
            for a, b in zip(out["r"], ref):
                np.testing.assert_array_equal(a, b)
            self.assertFalse(sc._land, "the whole raster replaced the one without bathymetry")
            self.assertEqual(md.calls, calls, "built with the bathymetry from the first build's state, not again")
            for ex in (sc._full_ex, sc._prefetch_ex, rsc._full_ex, rsc._prefetch_ex):
                if ex is not None:              # (the land cells' background builds still writing in d / d2)
                    ex.shutdown(wait=True)


class PrefetchTest(unittest.TestCase):
    def test_prefetched_cells_whole_on_disk(self):
        """A teleport's cells (earthd.warm_place) built whole with their sea floor in the background: on disk for the
        road processes, nobody asked yet."""
        import time
        with tempfile.TemporaryDirectory() as d:
            sc = seacarve.SeaCarver(BathyMapData(), d)
            mx, my = seacarve._merc(np.array([south(100)]), np.array([LON0]))
            k = (int(mx[0] // seacarve.CELL_PX), int(my[0] // seacarve.CELL_PX))
            self.assertEqual(sc.prefetch_full([k]), 1)
            self.assertEqual(sc.prefetch_full([k]), 0, "asked once")
            t0 = time.monotonic()
            while not (sc.ready(*k) and sc._mem.get(k, (None, False))[1]) and time.monotonic() - t0 < 10:
                time.sleep(0.05)
            path = sc._path(*k)
            self.assertTrue(os.path.exists(seacarve._compact_path(path) or path), "whole, on disk")
            other = seacarve.SeaCarver(FakeMapData(fail=True), d)
            self.assertAlmostEqual(float(other.depth(np.array([south(100)]), np.array([LON0]))[0]), -FakeBathy.BATHY,
                                   places=1)


class BathyKeptTest(unittest.TestCase):
    """NOAA's answers kept on disk (seacarve.BATHY_DIR): another process (another SeaCarver on the same cache) and a
    later visit read them, not NOAA again (43 % of a coastal first visit's NOAA requests were repeats, 2026-11-12); a
    failed request keeps nothing; a raster without its bathymetry makes what reads it short (revisit.fault)."""

    @mock.patch.object(staging, "ADAPTIVE", False)  # exercise the legacy NPZ path
    def test_one_request_per_cell_across_processes(self):
        import glob
        with tempfile.TemporaryDirectory() as d:
            lat, lon = np.array([south(100)]), np.array([LON0])
            a = seacarve.SeaCarver(BathyMapData(), d)
            da = a.depth(lat, lon)
            self.assertEqual(a.md.fetcher.calls, 1)
            self.assertTrue(glob.glob(os.path.join(d, "seacarve", seacarve.BATHY_DIR, "*.tif")))
            for p in glob.glob(os.path.join(d, "seacarve", f"v{seacarve.VERSION}", "**", "*.npz"), recursive=True):
                os.remove(p)            # (the raster built again: only its bathymetry is kept)
            b = seacarve.SeaCarver(BathyMapData(), d)
            np.testing.assert_array_equal(b.depth(lat, lon), da)
            self.assertEqual(b.md.fetcher.calls, 0, "NOAA's answer from the disk")

    def test_a_failed_request_keeps_nothing_and_reads_short(self):
        import glob
        import revisit

        class Down(FakeBathy):
            def get(self, url, kind="demand"):
                import netfetch
                self.calls += 1
                raise netfetch.FetchFailed("timed out")
        with tempfile.TemporaryDirectory() as d:
            md = BathyMapData()
            md.fetcher = Down()
            sc = seacarve.SeaCarver(md, d)
            lat, lon = np.array([south(100)]), np.array([LON0])
            with revisit.scope() as b:
                sc.depth(lat, lon)
            self.assertFalse(b.complete)
            self.assertFalse(glob.glob(os.path.join(d, "seacarve", seacarve.BATHY_DIR, "*.tif")))
            with revisit.scope() as b:  # (the generic floor from memory, BATHY_RETRY_S: still short)
                sc.depth(lat, lon)
            self.assertFalse(b.complete, "a raster without its bathymetry read again")
            with revisit.scope() as b:  # (land in the same cell: the same answer with its bathymetry or without)
                sc.depth(np.array([south(-200)]), lon)
            self.assertTrue(b.complete, "land away from the sea read the raster")
            ok = seacarve.SeaCarver(BathyMapData(), d)
            with revisit.scope() as b:
                ok.depth(lat, lon)
            self.assertTrue(b.complete)

    def test_prefetch_points_queues_the_cells(self):
        import glob
        import time
        with tempfile.TemporaryDirectory() as d:
            sc = seacarve.SeaCarver(BathyMapData(), d)
            self.assertEqual(sc.prefetch_points(np.array([south(100), south(120)]), np.array([LON0, LON0])), 1)
            t0 = time.monotonic()
            while sc.md.fetcher.calls == 0 and time.monotonic() - t0 < 10:
                time.sleep(0.05)
            # (the cell's build goes on after the fetch, writing its raster: waited for before the folder goes; gate 293
            # under load removed it meanwhile, "Directory not empty: 'bathy'")
            sc._prefetch_ex.shutdown(wait=True)
            self.assertEqual(sc.md.fetcher.calls, 1, "fetched in the background")
            self.assertTrue(glob.glob(os.path.join(d, "seacarve", seacarve.BATHY_DIR, "*.tif")), "and kept")


class WaterPolygonTest(unittest.TestCase):
    def test_scanline_matches_ring_crossings_at_pixel_centres(self):
        from polygon import contains_points
        from types import SimpleNamespace
        ox, oy = 8388608, 8388608
        def ring(points):
            x, y = np.asarray(points, np.float64).T
            lat, lon = seacarve._lonlat(x + ox, y + oy)
            return np.column_stack((lon, lat))
        parts = [[ring([(-5, -5), (-5, 24.5), (24.5, 24.5), (24.5, -5)]),
                  ring([(1.5, 1.5), (20.5, 20.5), (1.5, 20.5), (1.5, 1.5)])],
                 [ring([(5.5, 5.5), (5.5, 28.5), (29.5, 28.5), (5.5, 5.5)])]]
        actual = np.zeros((32, 32), bool).T
        actual[-1, -1] = True
        expected = actual.copy()
        y, x = np.indices(actual.shape)
        centres = np.column_stack((x.ravel(), y.ravel())) + 0.5
        for part in parts:
            inside = np.zeros_like(expected)
            for ll in part:
                mx, my = seacarve._merc(ll[:, 1], ll[:, 0])
                projected = np.column_stack((mx - ox, my - oy))
                inside ^= contains_points(projected, centres).reshape(actual.shape)
            expected |= inside
        seacarve.SeaCarver._rasterise(SimpleNamespace(parts=lambda i: parts), 0, actual, ox, oy)
        np.testing.assert_array_equal(actual, expected)

    def test_tagged_bay_can_also_be_a_lake(self):
        f = Water([(kind, []) for kind in ("ocean", "lake", "lake", "river", "river", "lake")])
        f.attrs["tags"] = ["", '{"water" : "bay"}', "", "", "", ""]
        f.attrs["name"] = ["", "", "FOUNTAIN", "", "", ""]
        f.attrs["is_intermittent"] = [0, 0, 0, 0, 1, 0]
        f.kind[-1] = 2
        sea, rivers, lakes = seacarve._water_rows(f, True)
        self.assertEqual((sea.tolist(), rivers.tolist(), lakes.tolist()), ([0, 1], [3], [1]))

    def test_shore_probes_match_bounded_erosion_and_exclude_wet(self):
        m = np.zeros((36, 69), bool)
        m[1:23, 54:67] = True
        wet = m.copy()
        wet[8:19, 46:50] = True
        inner, outer = seacarve.SHORE_RING_PX
        dist = seacarve.shore_steps(~m, outer + 1)
        y, x = np.nonzero((dist >= inner) & (dist <= outer) & ~wet)
        idx = np.linspace(0, len(x) - 1, 37).astype(np.int64)
        expected = seacarve._lonlat(571 + x[idx] + 0.5, 482 + y[idx] + 0.5)
        actual = seacarve._polygon_native().sea_sample_points(
            m, "shore", (37, 100, inner, outer), (571, 482, 256 << seacarve.PX_ZOOM), wet)
        np.testing.assert_array_equal(actual, expected)


class LakeTest(unittest.TestCase):
    def setUp(self):
        self.sc = seacarve.SeaCarver(LakeMapData(), None, dem=LakeDem())

    def test_level_carve_and_filters(self):
        mid = (np.array([LAKE_LAT + D / 2]), np.array([LAKE_LON + D / 2]))
        self.assertEqual(float(self.sc.lake_at(*mid)[0]), 50.0)
        z = self.sc.carve(*mid, np.array([50.0]))
        self.assertAlmostEqual(float(z[0]), 50.0 - seacarve.LAKE_DEPTH_CAP, places=4)
        land = (np.array([LAKE_LAT - D / 2]), np.array([LAKE_LON + D / 2]))
        self.assertEqual(float(self.sc.carve(*land, np.array([61.25]))[0]), 61.25)
        self.assertTrue(np.isnan(self.sc.lake_at(*land)[0]))
        steep = (np.array([LAKE_LAT + 2.5 * D]), np.array([LAKE_LON + D / 2]))
        self.assertTrue(np.isnan(self.sc.lake_at(*steep)[0]), "not flat: not a lake")
        island = (np.array([LAKE_LAT + 0.75 * D]), np.array([LAKE_LON + 0.75 * D]))
        self.assertTrue(np.isnan(self.sc.lake_at(*island)[0]), "an island in the outline stays dry")
        self.assertEqual(float(self.sc.carve(*island, np.array([56.0]))[0]), 56.0, "and is not carved")
        tiny = (np.array([LAKE_LAT + 0.00002]), np.array([LAKE_LON + 2 * D + 0.00002]))
        self.assertTrue(np.isnan(self.sc.lake_at(*tiny)[0]), "too small")
        sea = (np.array([south(100)]), np.array([LON0]))
        self.assertTrue(np.isnan(self.sc.lake_at(*sea)[0]), "the sea is not a lake")

    def test_tiles_never_over_the_valley(self):
        import seatiles
        f = geodesy.EnuFrame(LAKE_LAT + D / 2, LAKE_LON + D / 2)
        dem = LakeDem()
        tiles = seatiles.plan_lakes(f, 0.0, 0.0, self.sc.lake_at, lambda la, lo: dem.sample(la, lo, 15))
        self.assertTrue(tiles)
        valley_x = float(f.geodetic_to_enu(LAKE_LAT, LAKE_LON + 1.2 * D, 0)[0])
        for t in tiles:
            self.assertLessEqual(t.x + t.size / 2, valley_x + 1e-6, t)
            la, lo, _ = f.enu_to_geodetic(t.x, t.y, 0.0)
            self.assertAlmostEqual(t.z, float(f.geodetic_to_enu(la, lo, 50.0)[2]), places=5)


CAN_LAT, CAN_LON = 39.36, -76.62          # a 40 m wide town canal the DEM does not see (flat 2 m all round),
CW, CL = 40 / 111320.0, 0.006               # and a polder's lake 2 m under the sea in ground 1.5 m under it


class CanalMapData(FakeMapData):
    def cell(self, key, layers=None, kind="demand"):
        self.calls += 1
        rect = lambda la, lo, h, w: [(lo, la), (lo + w, la), (lo + w, la + h), (lo, la + h), (lo, la)]   # noqa: E731
        return Cell(LakeWater([("water", rect(CAN_LAT, CAN_LON, CW, CL)),
                               ("lake", rect(CAN_LAT + 10 * CW, CAN_LON, 5 * CW, CL)),
                               ("lake", rect(CAN_LAT + 20 * CW, CAN_LON, 5 * CW, CL))], ["k", "p", "z"]))


class CanalDem:
    def sample(self, lat, lon, zoom, progress=None):
        lat = np.asarray(lat, np.float64)
        polder = (lat > CAN_LAT + 6 * CW) & (lat < CAN_LAT + 18 * CW)
        inside = (lat > CAN_LAT + 10 * CW) & (lat < CAN_LAT + 15 * CW)
        lon = np.asarray(lon, np.float64)
        at_sea_level = (lat > CAN_LAT + 20 * CW) & (lat < CAN_LAT + 25 * CW) & (lon > CAN_LON) & (lon < CAN_LON + CL)
        return np.where(polder, np.where(inside, -2.0, -1.5), np.where(at_sea_level, 0.1, 2.0))


class ShoreTest(unittest.TestCase):
    def test_level_no_higher_than_the_ground_round_it(self):
        # GitHub #8 / #53: a canal's water at street level flooded the streets (Petten, Maarssen)
        sc = seacarve.SeaCarver(CanalMapData(), None, dem=CanalDem())
        mid = (np.array([CAN_LAT + CW / 2]), np.array([CAN_LON + CL / 2]))
        self.assertAlmostEqual(float(sc.lake_at(*mid)[0]), 2.0 - seacarve.SHORE_DROP_M, places=4)

    def test_an_inland_lake_at_sea_level_is_not_the_sea(self):
        sc = seacarve.SeaCarver(CanalMapData(), None, dem=CanalDem())
        mid = (np.array([CAN_LAT + 22.5 * CW]), np.array([CAN_LON + CL / 2]))
        self.assertAlmostEqual(float(sc.lake_at(*mid)[0]), 0.1, places=4)
        self.assertFalse(bool(sc.sea_at(CanalDem(), *mid, 512.0)[0]))

    def test_a_lake_under_the_sea_stays_a_lake(self):
        sc = seacarve.SeaCarver(CanalMapData(), None, dem=CanalDem())
        mid = (np.array([CAN_LAT + 12.5 * CW]), np.array([CAN_LON + CL / 2]))
        self.assertAlmostEqual(float(sc.lake_at(*mid)[0]), -2.0, places=4)
        self.assertFalse(bool(sc.sea_at(CanalDem(), *mid, 512.0)[0]), "not the sea (a tile at 0 m over the polder)")


RIV_LAT, RIV_LON = 39.33, -76.62           # a 100 m wide, 1.2 km long river falling west to east, then a
W = 100 / 111320.0                          # tidal one at sea level south of it
L = 1200 / (111320.0 * math.cos(math.radians(39.33)))


class RiverMapData(FakeMapData):
    ocean = True        # the sea just south of the tidal river (False: an inland river at sea level)

    def cell(self, key, layers=None, kind="demand"):
        self.calls += 1
        rect = lambda la, lo: [(lo, la), (lo + L, la), (lo + L, la + W), (lo, la + W), (lo, la)]   # noqa: E731
        polys = [("river", rect(RIV_LAT, RIV_LON)), ("river", rect(RIV_LAT - 3 * W, RIV_LON))]
        if self.ocean:
            polys.append(("ocean", rect(RIV_LAT - 4 * W, RIV_LON)))
        return Cell(LakeWater(polys, ["r", "t", "o"][:len(polys)]))


class RiverDem:
    """The upper river's surface at 30 m falling 0.5 m per 100 m eastwards, banks 5 m higher; the tidal
    river at 0.1 m."""

    def sample(self, lat, lon, zoom, progress=None):
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        fall = (lon - RIV_LON) / L * 6.0
        upper = (lat > RIV_LAT) & (lat < RIV_LAT + W)
        tidal = (lat > RIV_LAT - 3 * W) & (lat < RIV_LAT - 2 * W)
        return np.where(upper, 30.0 - fall, np.where(tidal, 0.1, 35.0 - fall))


class RiverTest(unittest.TestCase):
    def setUp(self):
        self.sc = seacarve.SeaCarver(RiverMapData(), None, dem=RiverDem())

    def test_level_follows_the_fall(self):
        la = np.full(5, RIV_LAT + W / 2)
        lo = RIV_LON + np.array([0.1, 0.3, 0.5, 0.7, 0.9]) * L
        d, lv = self.sc.water(la, lo)
        self.assertTrue(np.all(np.isfinite(lv)) and np.all(d > 0), "the bed carved below the river's level")
        np.testing.assert_allclose(lv, 30.0 - np.array([0.1, 0.3, 0.5, 0.7, 0.9]) * 6.0, atol=0.25)
        self.assertTrue(np.all(np.diff(lv) < 0), "falls downstream")
        self.assertTrue(np.all(np.isnan(self.sc.lake_at(la, lo))), "a river is not a lake (no flat tiles)")

    def test_river_edges_are_not_lakes(self):
        """Just past a river's edge (the depth is bilinear) no lookup reads a lake: tiles would sit there."""
        lo = RIV_LON + np.linspace(0.1, 0.9, 40) * L
        for off in (-2.0, -0.5, 0.5, 2.0):          # metres outside the north and south edges
            for la in (RIV_LAT + W + off / 111320.0, RIV_LAT - off / 111320.0):
                self.assertTrue(np.all(np.isnan(self.sc.lake_at(np.full(40, la), lo))), (off, la))

    def test_tidal_river_is_sea(self):
        p = (np.array([RIV_LAT - 2.5 * W]), np.array([RIV_LON + L / 2]))
        d, lv = self.sc.water(*p)
        self.assertGreater(float(d[0]), 0.0)
        self.assertEqual(float(lv[0]), seacarve.SEA_E)
        self.assertTrue(np.isnan(self.sc.lake_at(*p)[0]))

    def test_inland_river_at_sea_level_is_not_sea(self):
        # GitHub #8: the Vecht at Maarssen (~0 m, 50 km from the coast) was "tidal", the sea's tiles over the town
        md = RiverMapData()
        md.ocean = False
        sc = seacarve.SeaCarver(md, None, dem=RiverDem())
        p = (np.array([RIV_LAT - 2.5 * W]), np.array([RIV_LON + L / 2]))
        d, lv = sc.water(*p)
        self.assertGreater(float(d[0]), 0.0)
        self.assertNotEqual(float(lv[0]), seacarve.SEA_E)
        self.assertFalse(bool(sc.sea_at(RiverDem(), *p, 512.0)[0]))

    def test_no_tiles_for_rivers(self):
        import seatiles
        f = geodesy.EnuFrame(RIV_LAT + W / 2, RIV_LON + L / 2)
        dem = RiverDem()
        self.assertEqual(seatiles.plan_lakes(f, 0.0, 0.0, self.sc.lake_at, lambda la, lo: dem.sample(la, lo, 15)),
                         [], "rivers slope: River objects (riverlines.py), not flat tiles")


class SinkTest(unittest.TestCase):
    def test_dem_sea_sunk_land_kept(self):
        e = np.array([0.0, 0.25, -0.4, 0.5, 40.0, -3.0])
        out = seacarve.sink(e)
        np.testing.assert_array_equal(out[:3], [-seacarve.SINK_M] * 3)
        np.testing.assert_array_equal(out[3:], e[3:])

    def test_sea_dem(self):
        class Flat:
            def sample(self, lat, lon, zoom, progress=None):
                return np.zeros(np.shape(lat))
        sc = seacarve.SeaCarver(FakeMapData(), None)
        lat, lon = np.array([south(-50), south(50)]), np.full(2, LON0)
        np.testing.assert_allclose(seacarve.SeaDem(Flat(), sc).sample(lat, lon, 15), [0.0, -seacarve.DEPTH_CAP])
        np.testing.assert_allclose(seacarve.SeaDem(Flat()).sample(lat, lon, 15), [-seacarve.SINK_M] * 2)


class SeaAtTest(unittest.TestCase):
    def test_polygons_near_dem_band_far(self):
        class Dem:
            def sample(self, lat, lon, zoom, progress=None):
                return np.where(np.asarray(lon) > LON0, 0.1, 25.0)     # east: sea level, west: land
        sc = seacarve.SeaCarver(FakeMapData(), None)
        lat = np.array([south(-500), south(-500), south(500)])
        lon = np.array([LON0 + 0.01, LON0 - 0.01, LON0 - 0.01])
        self.assertEqual(list(sc.sea_at(Dem(), lat, lon, 512.0)), [False, False, True], "small: the polygons")
        self.assertEqual(list(sc.sea_at(Dem(), lat, lon, 4096.0)), [True, False, False], "large: the DEM band")



class OldRasterTest(unittest.TestCase):
    """A raster kept by the code before rule K (seacarve/v20) is never read: a neighbour's water read failing in the
    pool left no fault then, so a v20 raster can be one built short that looks complete (it is built again)."""

    @mock.patch.object(staging, "ADAPTIVE", False)  # exercise the legacy NPZ path
    def test_a_v20_raster_is_not_loaded(self):
        import glob
        import shutil
        import revisit
        with tempfile.TemporaryDirectory() as d:
            lat, lon = np.array([south(100)]), np.array([LON0])
            seacarve.SeaCarver(BathyMapData(), d).depth(lat, lon)
            cur = os.path.join(d, "seacarve", f"v{seacarve.VERSION}")
            old = os.path.join(d, "seacarve", "v20")
            kept = glob.glob(os.path.join(cur, "**", "*.npz"), recursive=True)
            self.assertTrue(kept, "the raster was kept")
            for p in kept:              # (the same raster where the code before rule K kept it)
                q = os.path.join(old, os.path.relpath(p, cur))
                if q != p:
                    os.makedirs(os.path.dirname(q), exist_ok=True)
                    shutil.copyfile(p, q)
            if cur != old:
                shutil.rmtree(cur)
            md = FakeMapData(fail=True)     # (offline now: a raster read from the disk asks no map data)
            sc = seacarve.SeaCarver(md, d)
            with revisit.scope() as b:
                sc.depth(lat, lon)
            self.assertGreater(md.calls, 0, "the v20 raster was not read: the cell is built again")
            self.assertFalse(b.complete, "and that build, offline, is short")


class PlanAgainTest(unittest.TestCase):
    """earthd: the water planned again after SEA_CHECK_S only when the last plan lacked map data."""

    def conn(self):
        import types
        import earthd
        c = earthd.Connection.__new__(earthd.Connection)
        c.s = types.SimpleNamespace(anchors={1: types.SimpleNamespace(frame=None)}, sea=None, dem=None)
        c.sea_busy, c.started = False, []

        def spawn(coro):
            c.started.append(1)
            coro.close()
        c.spawn = spawn
        return c

    def test_complete_plan_kept(self):
        import time
        import earthd
        import seatiles
        sq = seatiles.square_of(10.0, 10.0)
        old = time.monotonic() - earthd.SEA_CHECK_S - 1
        c = self.conn()
        c.sea_checked = (1, sq, old, True)
        c.sea_tiles(1, 10.0, 10.0)
        self.assertEqual(c.started, [], "complete: not planned again")
        c.sea_checked = (1, sq, old, False)
        c.sea_tiles(1, 10.0, 10.0)
        self.assertEqual(c.started, [1], "incomplete: planned again")
        c = self.conn()
        c.sea_checked = (1, sq, time.monotonic(), True)
        c.sea_tiles(1, 10.0 + seatiles.PLAN_SQUARE, 10.0)
        self.assertEqual(c.started, [1], "another square: planned")


class UndergroundLinesTest(unittest.TestCase):
    """The beds of rivers piped underground are not carved (riverlines.underground)."""

    def test_no_bed_along_a_piped_river(self):
        import riverlines
        carved = []

        class Lines:
            def __init__(self):
                self.ids = np.array(["open", "piped"])
                self.kind = np.full(2, 2, np.uint8)
                self.attrs = {"subtype": np.array(["river", "river"]), "class": np.array(["river", "river"]),
                              "is_intermittent": np.zeros(2, bool),
                              "tags": np.array(['{"waterway":"river"}', '{"waterway":"river","tunnel":"yes"}'],
                                               object)}

            def parts(self, i):
                return [[np.array([(RIV_LON, RIV_LAT + i * 0.001), (RIV_LON + L, RIV_LAT + i * 0.001)])]]

        sc = seacarve.SeaCarver(RiverMapData(), None, dem=RiverDem())
        sc._water = lambda key: Lines()
        sc._line_runs = lambda pts, n, px: carved.append(len(pts)) or []     # (one call a ring of a line kept)
        n = 8
        sc._carve_lines(0, 0, 0.0, 0.0, n, 1.0, np.zeros((n, n)), np.full((n, n), np.nan), np.zeros((n, n), bool))
        self.assertEqual(len(carved), 1, "the open river once (one cell's lines seen once), the piped one never")
        self.assertTrue(riverlines.underground(Lines(), 1))


if __name__ == "__main__":
    unittest.main()
