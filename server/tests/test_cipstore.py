"""Offline integration tests using real BCIP frames and BNWT ranges."""
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cip
import cipstore
import covermap
import mapdata
import mapgeom
import mapcells
import netfetch
import test_cip

A = test_cip.KEY
B = mapcells.CellKey(14, A.x + 1, A.y)
C = mapcells.CellKey(14, A.x - 1, A.y)


@unittest.skipUnless(test_cip.HAVE, "needs earthfast with cip")
class LocalStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.helper = test_cip.Archive()
        self.helper.tmp = tmp.name
        self.enterContext(mock.patch.object(cip, "PACKS", True))
        self.enterContext(mock.patch.object(cip, "BATCH", True))
        layers = {}
        for n in ("water", "land_use"):
            layers["m:" + mapdata.MapData.layer_name(n)] = dict(mapgeom.empty(n).to_arrays(""), provenance="{}")
        self.cells = {k: {**layers, "t:rail": str(k).encode()} for k in (A, B, C)}
        self.release, self.build = self.helper._build(self.cells)
        self.r = self.reader()
        self.arch = self.r.archive()
        self.store = self.arch.store
        self.path = Path(self.store.containing((14, A.x, A.y)))

    def reader(self):
        r = cip.Reader(str(self.root / "cache/mapdata/raw"), netfetch.Fetcher(offline=True), self.release,
                       base=str(self.root / "out"), build=self.build)
        self.addCleanup(r.close)
        return r

    def test_prefetch_restart_late_arrival_and_no_rewrites(self):
        with mock.patch.object(cip, "listeners", [mock.Mock()]) as listeners:
            self.r.prefetch([A, B])
            listeners[0].assert_called_once_with(str(self.path))
        original = self.path.read_bytes()
        self.assertFalse(list(self.root.glob("cache/**/*.cip")))
        self.r.prefetch([C])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(Path(self.arch._tile_path(14, C.x, C.y)).exists())
        other = self.reader()
        self.assertTrue(other.manifest())
        with mock.patch.object(other, "fetch_squares", side_effect=AssertionError):
            other.prefetch([A, B, C])
            for k in self.cells:
                self.assertTrue(other.has_section(k, "m:water"))
                self.assertFalse(other.has_section(k, "m:roads"))
                self.assertEqual(other.one(k, "t:rail"), str(k).encode())
                self.assertEqual(other._cell_bytes(k, "demand"), cip.encode_cell(k, self.cells[k]))
        self.assertEqual(self.path.read_bytes(), original)
        other.clear_memory()
        self.assertEqual(other.archive().store._load.cache_info().currsize, 0)

    def test_corrupt_and_wrong_identity_are_misses(self):
        self.r.prefetch([A, B])
        self.assertTrue(self.store.get(14, A.x, A.y))
        for release, build in [(self.release, "wrong"), ("wrong", self.build)]:
            self.assertIsNone(cipstore.Store(self.arch.dir, release, build).get(14, A.x, A.y))
        data = self.path.read_bytes()
        self.path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.assertFalse(self.arch.cached((14, A.x, A.y)))
        self.r.prefetch([A, B])
        self.assertEqual(self.r.one(A, "t:rail"), str(A).encode())
        self.assertEqual(len(list(self.root.glob("cache/**/*.cip"))), 2)

    def test_no_links_and_large_or_empty_records(self):
        with mock.patch.object(os, "link", side_effect=OSError("unsupported")):
            self.r.prefetch([A, B])
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.root.glob("cache/**/*.tmp")))
        self.assertEqual(self.r.one(B, "t:rail"), str(B).encode())
        x, y = A.x, A.y + 1
        big = bytes(cipstore.MAX_CELL + 1)
        self.arch.save_tiles([((14, x, y), big), ((14, x + 1, y), b"")])
        self.assertEqual(self.arch.read_tile((14, x, y)), big)
        self.assertEqual(self.arch.read_tile((14, x + 1, y)), b"")
        self.assertFalse(self.path.exists())

    def test_competing_writers_do_not_lose_children(self):
        barrier = threading.Barrier(2)
        link = os.link

        def race(*args):
            barrier.wait(5)
            link(*args)
        with mock.patch.object(os, "link", race), ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.arch.save_tiles, [((14, k.x, k.y), str(k).encode()) for k in group])
                       for group in ((A, B), (B, C))]
            for f in futures:
                f.result(10)
        for k in self.cells:
            self.assertEqual(self.arch.read_tile((14, k.x, k.y)), str(k).encode())
        self.assertEqual(len(list(self.root.glob("cache/**/*.cip"))), 1)

    def test_one_and_many_share_pending_decode(self):
        entered, release = threading.Event(), threading.Event()
        decode = cip.decode_cell

        def slow(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return decode(*args)
        with mock.patch.object(cip, "decode_cell", side_effect=slow) as calls, ThreadPoolExecutor(2) as pool:
            f = pool.submit(self.r.many, A, ["t:rail", "absent", "m:water", "t:rail"])
            self.assertTrue(entered.wait(5))
            g = pool.submit(self.r.one, A, "m:water")
            release.set()
            got = f.result(10)
            self.assertIs(g.result(10), got["m:water"])
            self.assertEqual(list(got), ["t:rail", "m:water"])
            calls.assert_called_once()
        self.helper._counted(self.r)
        self.assertFalse(self.r._decoding)

    def test_partial_decode_failure(self):
        decode = cip.decode_cell

        def bad(key, data, names):
            if "t:rail" in names:
                raise ValueError("damaged later section")
            return decode(key, data, names)
        with mock.patch.object(cip, "decode_cell", bad):
            self.assertEqual(list(self.r.many(A, ["m:water", "t:rail"])), ["m:water"])
        self.assertFalse(self.r._decoding)
        self.assertEqual(self.r.one(A, "t:rail"), str(A).encode())

    def test_packed_layer_discovery_and_batched_map_reads(self):
        root = str(self.root / "cache")
        md = mapdata.MapData(root, fetcher=netfetch.Fetcher(offline=True), release=self.release)
        self.addCleanup(md.close)
        self.addCleanup(lambda: md.pool.shutdown(wait=True))
        md.cip = self.r
        self.r.prefetch([A, B])
        with mock.patch.object(cip, "decode_cell", wraps=cip.decode_cell) as calls:
            result = md.cell(A, ("water", "land_use"))
            self.assertEqual(set(result.layers), {"water", "land_use"})
            calls.assert_called_once()
        cm = covermap.CoverMap(None, root, md)
        self.addCleanup(cm.close)
        self.assertTrue(cm.build(wait=1))
        path = self.path.relative_to(root).as_posix()
        cm._ops([(path, True)])
        cm._cip_cells(14, A.x, A.y, 2, 1)
        self.assertEqual(set(cm.cips[path]), {f"cip/{layer}/14/{k.x}/{k.y}.npz"
                                              for k in (A, B) for layer in ("water", "land_use")})
        self.assertEqual(len(cm._ops([(path, False)])), 4)
        self.assertNotIn(path, cm.cips)

    def test_bad_member_does_not_evict_its_neighbour(self):
        self.arch.save_tiles([((14, A.x, A.y), b"invalid"), ((14, B.x, B.y), cip.encode_cell(B, self.cells[B]))])
        self.assertIsNone(self.r.one(A, "t:rail"))
        self.assertEqual(self.r.one(A, "t:rail"), str(A).encode())
        self.assertEqual(self.r.one(B, "t:rail"), str(B).encode())
        self.assertTrue(self.path.is_file())

    def test_pinning_and_eviction(self):
        import fast
        self.r.prefetch([A, B])
        key = self.path.relative_to(self.root / "cache").as_posix()
        lat, lon = B.center()
        self.assertEqual(fast._ef.keys_in_boxes([key], [(lat, lon, lat, lon)]), [True])
        self.assertEqual(fast._ef.keys_in_cover([key], [(14, B.x, B.y)]), [True])
        self.assertEqual(fast._ef.keys_in_cover([key], [(14, B.x + 4, B.y)]), [False])
        self.assertTrue(self.arch.cached((14, A.x, A.y)))
        self.path.unlink()
        self.assertFalse(self.arch.cached((14, A.x, A.y)))

    def test_concurrent_demand_gathers_only_requested_cells(self):
        keys = (A, B, C, mapcells.CellKey(14, A.x + 2, A.y))
        rows = []
        # An extended timeout makes this independent of CI scheduling. Four
        # requests release the group immediately, even on a slow machine.
        with mock.patch.object(cip, "GATHER_S", 5), ThreadPoolExecutor(4) as pool, \
                mock.patch.object(self.r, "fetch_squares", side_effect=lambda a, ks, kind: rows.append(ks)):
            jobs = [pool.submit(self.r._gather, self.arch, (14, k.x, k.y), "demand") for k in keys]
            for job in jobs:
                job.result(10)
        self.assertEqual(rows, [sorted((14, k.x, k.y) for k in keys)])
        self.assertEqual(self.r._gathering, {})

    def test_direct_saved_area_does_not_copy_cip_or_lose_an_evicted_layer(self):
        self.enterContext(mock.patch.object(cip, "DIRECT", True))
        md = mapdata.MapData(str(self.root / "cache"), fetcher=netfetch.Fetcher(offline=True), release=self.release)
        self.addCleanup(md.close)
        md.cip = self.r
        self.assertTrue(md.predownload(A, "water"))
        path = Path(md.path(A, "water"))
        self.assertFalse(path.exists())
        self.assertTrue(md.has(A, "water"))
        # A retained decoded layer alone cannot satisfy an offline-area save.
        Path(self.arch._tile_path(14, A.x, A.y)).unlink()
        self.assertTrue(md.predownload(A, "water"))
        self.assertTrue(path.is_file())

    def test_adaptive_direct_roads_do_not_expand_local_npz_into_a_mirror(self):
        import numpy as np
        md = mapdata.MapData(str(self.root / "cache"), fetcher=netfetch.Fetcher(offline=True), release=self.release)
        self.addCleanup(md.close)
        md.cip = self.r
        path = md.path(A, "roads")
        arrays = {"ids": np.arange(40), "provenance": np.array("{}")}
        md._store(path, arrays)
        with mock.patch.object(cip, "DIRECT", True), mock.patch.object(mapdata.staging, "ADAPTIVE", True):
            with mock.patch.object(md, "_mirror_dir", side_effect=AssertionError("expanded raw roads")):
                self.assertIs(md._mirrored(A, "roads", path, arrays), arrays)
            self.assertTrue(Path(path).is_file())
            self.assertFalse(Path(md._mirror_dir(path)).exists())

    def test_direct_rasters_keep_the_compressed_source(self):
        import numpy as np
        md = mapdata.MapData(str(self.root / "cache"), fetcher=netfetch.Fetcher(offline=True), release=self.release)
        self.addCleanup(md.close)
        md.cip = self.r
        for name in mapdata.RASTER_LAYERS:
            path = md.path(A, name)
            arrays = {"data": np.arange(64, dtype=np.uint8), "provenance": np.array("{}")}
            md._store(path, arrays)
            saved = Path(path).read_bytes()
            with mock.patch.object(cip, "DIRECT", True):
                got, hit = md.layer_arrays(A, name)
                self.assertTrue(hit)
                self.assertEqual(got["data"].tobytes(), arrays["data"].tobytes())
                self.assertEqual(Path(path).read_bytes(), saved)
                self.assertFalse(Path(md._mirror_dir(path)).exists())
