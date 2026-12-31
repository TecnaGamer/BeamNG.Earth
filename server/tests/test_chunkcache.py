"""heightmap.ChunkCache / grid_u_chunked: a block built through the cache equals one built from scratch,
and a moved block only computes its new chunks."""
import os
import sys
import unittest
from collections import OrderedDict

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import geodesy  # noqa: E402
import geotiles  # noqa: E402
import heightmap  # noqa: E402


def elev(lat, lon):
    """A smooth synthetic DEM, elementwise."""
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    return 50.0 + 30.0 * np.sin(lat * 900.0) * np.cos(lon * 700.0) + 1000.0 * (lat - 39.28)


class ChunkCacheTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(39.2834, -76.5934)
        self.calls = []

        def counted(la, lo):
            self.calls.append(np.size(la))
            return elev(la, lo)
        self.elev = counted

    def test_equal_to_full_build(self):
        cache = heightmap.ChunkCache()
        for c in [(0.0, 0.0), (0.0, 128.0), (128.0, 256.0), (-384.0, 1024.0)]:
            got, _ = heightmap.grid_u_chunked(self.frame, self.elev, *c, 1024, cache)
            want = heightmap.grid_u(self.frame, elev, *c, 1024)
            self.assertTrue(np.array_equal(got, want), c)

    def test_moved_block_computes_new_chunks_only(self):
        cache = heightmap.ChunkCache()
        _, share = heightmap.grid_u_chunked(self.frame, self.elev, 0.0, 0.0, 1024, cache)
        self.assertEqual(share, 1.0)
        self.calls.clear()
        _, share = heightmap.grid_u_chunked(self.frame, self.elev, 0.0, 128.0, 1024, cache)
        self.assertEqual(share, 1 / 8)                  # one new row of 8 chunks (128 samples = 128 m each)
        self.assertEqual(sum(self.calls), 1024 * heightmap.CHUNK)
        self.calls.clear()
        _, share = heightmap.grid_u_chunked(self.frame, self.elev, 0.0, 128.0, 1024, cache)
        self.assertEqual((share, self.calls), (0.0, []))

    def test_diagonal_move_preserves_disjoint_coordinate_and_height_rows(self):
        """Only a corner overlaps: a missing chunk on a partly cached row reads its own offset in the flat result of the
        elevation call; the positions are the full build's bits (near the antimeridian, far south)."""
        frame = geodesy.EnuFrame(-68.1, 179.99)
        side = heightmap.CHUNK
        step = side * heightmap.SQUARE
        cache = heightmap.ChunkCache()
        for x, y in ((0, 0), (step, -step), (-step, step), (-step, step)):
            with self.subTest(x=x, y=y):
                kept, expected = {}, {}
                got, _ = heightmap.grid_u_chunked(frame, elev, x, y, 4 * side, cache, kept)
                want = heightmap.grid_u(frame, elev, x, y, 4 * side, expected)
                self.assertEqual(got.tobytes(), want.tobytes())
                for channel in ("lat", "lon"):
                    self.assertEqual(kept[channel].tobytes(), expected[channel].tobytes())

    def test_surface_accepts_strides_and_scalar_height(self):
        x = np.arange(35.0)[::-2]
        y = np.arange(10.0)[::2]
        keep = {}
        scalar, up = heightmap.surface(self.frame, lambda la, lo: 17.0, x, y, keep)
        self.assertEqual(scalar, 17.0)
        self.assertEqual(keep["lat"].shape, (len(y), len(x)))
        full = heightmap.surface_u(self.frame, lambda la, lo: np.full_like(la, 17.0), x.copy(), y.copy())
        self.assertEqual(up.tobytes(), full.tobytes())

    def test_every_row_is_its_own_points_bits(self):
        """The block kernels write whole rows over several threads: each sample the bits of the point's own conversion,
        on wide, tall, single and empty lattices."""
        for w, h in ((701, 303), (303, 701), (70001, 1), (1, 70001), (5, 3), (0, 4), (4, 0)):
            with self.subTest(w=w, h=h):
                xs, ys = np.arange(w) * 1.7 - 900.3, 411.9 - np.arange(h) * 2.3
                keep = {}
                z, up = heightmap.surface(self.frame, elev, xs, ys, keep)
                e, n = (a.ravel() for a in np.meshgrid(xs, ys))
                lat, lon, _ = self.frame.enu_to_geodetic(e, n, np.zeros(w * h))
                want = self.frame.geodetic_to_enu(lat, lon, z.ravel())[2]
                for name, got, exp in (("lat", keep["lat"], lat), ("lon", keep["lon"], lon), ("up", up, want)):
                    self.assertEqual(got.shape, (h, w), name)
                    self.assertEqual(got.tobytes(), np.asarray(exp, np.float64).tobytes(), name)

    def test_lru_cap(self):
        cache = heightmap.ChunkCache(cap=10)
        heightmap.grid_u_chunked(self.frame, self.elev, 0.0, 0.0, 1024, cache)
        self.assertEqual(len(cache.chunks), 10)

    def test_world_frame_samples_the_ellipsoid_lattice(self):
        frame = geotiles.WorldFrame(39.2834, -76.5934)
        cache = heightmap.ChunkCache()
        size = 2 * heightmap.CHUNK
        for cx in (65536, 65536 + heightmap.CHUNK * heightmap.SQUARE):
            positions = {}
            heightmap.grid_u_chunked(frame, elev, cx, 0, size, cache, positions)
            east, north, _ = frame.geodetic_to_enu(positions["lat"], positions["lon"], 0.)
            xs, ys = heightmap.sample_coords(cx, 0, size)
            self.assertLess(np.max(np.abs(east - xs)), 1e-5)
            self.assertLess(np.max(np.abs(north - ys[:, None])), 1e-5)

    def test_keep_matches_unchunked(self):
        k1, k2 = {}, {}
        heightmap.grid_u_chunked(self.frame, elev, 0.0, 0.0, 1024, heightmap.ChunkCache(), k1)
        heightmap.grid_u(self.frame, elev, 0.0, 0.0, 1024, k2)
        self.assertTrue(np.array_equal(k1["lat"], k2["lat"]) and np.array_equal(k1["lon"], k2["lon"]))


class _Before:
    """ChunkCache as it was in Python (server/heightmap.py of 55183a9a4), the policy the Rust one is held to."""

    def __init__(self, cap):
        self.cap, self.chunks, self.geo, self.wet, self.dirty = cap, OrderedDict(), OrderedDict(), OrderedDict(), set()

    def get(self, k):
        got = self.chunks.get(k)
        if got is not None:
            self.chunks.move_to_end(k)
            if k in self.geo:
                self.geo.move_to_end(k)
        return got

    def get_geo(self, k):
        got = self.geo.get(k)
        if got is not None:
            self.geo.move_to_end(k)
        return got

    def put_geo(self, k, geo):
        if k in self.chunks and geo is not None:
            self.geo[k] = geo
            self.geo.move_to_end(k)
            self._trim(self.geo)

    def _trim(self, d):
        while len(d) > heightmap.CHUNK_GEO_CACHE:
            d.popitem(last=False)

    def put(self, k, u, geo=None):
        self.dirty.discard(k)
        self.chunks[k] = u
        self.chunks.move_to_end(k)
        if geo is not None:
            self.geo[k] = geo
            self.geo.move_to_end(k)
        while len(self.chunks) > self.cap:
            old, _ = self.chunks.popitem(last=False)
            self.geo.pop(old, None)
            self.dirty.discard(old)
        self._trim(self.geo)

    def mark_dirty(self, ks):
        self.dirty.update(k for k in ks if k in self.chunks)

    def drop(self, ks):
        for k in ks:
            self.chunks.pop(k, None)
            self.geo.pop(k, None)
            self.dirty.discard(k)

    def wet_commit(self, ks, fresh):
        self.wet.update(fresh)
        for k in ks:
            if k in self.wet:
                self.wet.move_to_end(k)
        self._trim(self.wet)


class PolicyTest(unittest.TestCase):
    def test_every_step_keeps_what_the_python_cache_kept(self):
        rng = np.random.default_rng(8)
        old, new = _Before(150), heightmap.ChunkCache(cap=150)
        for step in range(6000):
            ks = [(int(a), int(b)) for a, b in rng.integers(-8, 8, (int(rng.integers(1, 9)), 2))]
            k, op = ks[0], int(rng.integers(0, 8))
            if op == 0:
                self.assertIs(old.get(k), new.get(k))
            elif op == 1:
                self.assertIs(old.get_geo(k), new.get_geo(k))
            elif op == 2:
                geo = (object(), object())
                old.put_geo(k, geo)
                new.put_geo(k, geo)
            elif op == 3 and step % 5 == 0:
                old.drop(ks[:3])
                new.drop(ks[:3])
            elif op == 4:
                old.mark_dirty(ks[:2])
                new.mark_dirty(ks[:2])
                self.assertEqual(any(x in old.dirty for x in ks), new.any_dirty(ks))
            elif op == 5:
                ks = list(dict.fromkeys(ks))
                fresh = [(x, object()) for x in ks if x not in old.wet]
                old.wet_commit(ks, fresh)
                new.wet_commit(ks, fresh)
            else:
                u, geo = object(), (object(), object()) if op == 6 else None
                old.put(k, u, geo)
                new.put(k, u, geo)
            for name in ("chunks", "geo", "wet"):
                self.assertEqual(list(getattr(old, name).items()), list(getattr(new, name).items()), (step, name))
            self.assertEqual(old.dirty, new.dirty)
        new.clear()
        self.assertFalse(new.chunks or new.geo or new.wet or new.dirty)


if __name__ == "__main__":
    unittest.main()
