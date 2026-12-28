"""BCD1 native codec, regional builder and actual CIP archive reads."""
import hashlib
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_cip_updates as builder
import cip
import cipupdates
import fast
import mapcells
import netfetch
import test_cip


def sha(b):
    return hashlib.sha256(b).digest()


@unittest.skipUnless(getattr(fast._ef, "CIP_DELTA_ABI", 0) == 1, "rebuild earthfast with BCD1")
class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture = test_cip.Archive()
        fixture.tmp = tmp.name
        self.keys = [test_cip.KEY, mapcells.CellKey(14, 4706, 6244)]
        rng = random.Random(42)
        old = {k: {"q": rng.randbytes(32768)} for k in self.keys}
        self.new = {k: {"q": v["q"][:-1] + b"!"} for k, v in old.items()}
        self.rel, self.old = fixture._build(old)
        inputs = {"code": cip.code_inputs(self.rel), "data": {"rails": "r2", "lanes": "l1"}}
        _, self.build = fixture._build(self.new, inputs)
        self.raw = self.root / "raw"
        self.cdn = self.root / "out"
        ids = [(self.rel, self.old), (self.rel, self.build)]
        pairs = builder.pairs(self.root / "scratch", str(self.cdn), ids, (4705, 6244, 4706, 6244))
        stage = self.root / "stage"
        self.pin = builder.write(stage, *ids[0], *ids[1], pairs)
        self.pkg = self.cdn / "cip1" / self.rel / self.build / "delta1" / self.pin["sha256"]
        self.pkg.parent.mkdir()
        stage.rename(self.pkg)
        self.base = []
        for k in self.keys:
            path = self.raw / "cip" / self.rel / self.old / "cells/tiles/14" / str(k.x) / f"{k.y}.cip"
            path.parent.mkdir(parents=True)
            path.write_bytes(cip.encode_cell(k, old[k]))
            self.base.append(path)
        self.fetcher = netfetch.Fetcher(offline=True)
        self.addCleanup(self.fetcher.close)

    def reader(self):
        r = cip.Reader(str(self.raw), self.fetcher, self.rel, str(self.cdn), self.build, self.pin)
        self.addCleanup(r.pool.shutdown)
        return r

    def read(self, r, i=0):
        k = self.keys[i]
        self.assertEqual(r.one(k, "q"), self.new[k]["q"])

    def test_native_integrity(self):
        base = self.base[0].read_bytes()
        k = self.keys[0]
        target = cip.encode_cell(k, self.new[k])
        key = cipupdates.identity(k.x, k.y, self.old, self.build)
        ef = fast._ef
        p = ef.cip_make_delta(base, target, key)
        for b, patch, identity, digest in [
                (target, p, key, sha(p)), (base, p, key, bytes(32)),
                (base, p, key[:-1] + bytes([key[-1] ^ 1]), sha(p)),
                (base, p[:-1], key, sha(p[:-1])), (base, p+b"x", key, sha(p+b"x")),
                (base, p[:56]+bytes(32)+p[88:], key, sha(p[:56]+bytes(32)+p[88:]))]:
            with self.assertRaises(ValueError):
                ef.cip_apply_delta(b, patch, identity, digest)
        if sys.version_info >= (3, 14):
            import cip_delta
            other = cip_delta.make_delta(base, target, key)
            for restored in (cip_delta.restore(base, p, key, sha(p)),
                             ef.cip_apply_delta(base, other, key, sha(other))):
                self.assertEqual(cip_delta.unpack(target), cip_delta.unpack(restored))

    def test_prefetch_coalesces_and_survives_eviction(self):
        r = self.reader()
        with mock.patch.object(r.updates, "_read", wraps=r.updates._read) as read:
            r.prefetch(self.keys)
            self.assertEqual(read.call_count, 1)
        self.assertEqual(r.stats["delta_cells"], 2)
        for p in self.base:
            p.unlink()
        self.cdn.rename(self.root / "gone")
        fresh = self.reader()
        self.read(fresh)
        self.read(fresh, 1)
        self.assertEqual(fresh.stats["delta_cells"], 0)

    def test_first_visit_skips_delta(self):
        self.base[0].unlink()
        r = self.reader()
        self.read(r)
        self.assertIsNone(r.updates.index)
        self.read(r, 1)
        self.assertEqual(r.stats["delta_cells"], 1)

    def test_corrupt_base_retries_only_one_full_cell(self):
        self.base[0].write_bytes(b"broken")
        r = self.reader()
        r.prefetch(self.keys)
        self.read(r)
        self.read(r, 1)
        self.assertEqual(r.stats["delta_cells"], 1)
        self.assertEqual(r.stats["delta_misses"], 1)

    def test_bad_index_falls_back(self):
        (self.pkg / "index.json").write_bytes(b"{}")
        r = self.reader()
        self.read(r)
        self.assertEqual(r.stats["delta_index_misses"], 1)

    def test_tampered_patch_falls_back(self):
        path = self.pkg / "p0.bin"
        path.write_bytes(bytes(path.stat().st_size))
        r = self.reader()
        self.read(r)
        self.assertEqual(r.stats["delta_misses"], 1)

    def test_range_response(self):
        r = self.reader()
        r.updates.url = "https://example.invalid"
        resp = SimpleNamespace(status=206, body=b"abc")
        with mock.patch.object(self.fetcher, "get", return_value=resp) as get:
            self.assertEqual(r.updates._read(r.archive(), 0, 5, 8, "demand"), resp.body)
            self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=5-7")
            self.assertEqual(get.call_args.kwargs["max_bytes"], 3)
            resp.status = 200
            with self.assertRaises(ValueError):
                r.updates._read(r.archive(), 0, 5, 8, "demand")

    def test_invalid_pin_disables_updates(self):
        self.pin["build"] = "../not-a-build"
        r = self.reader()
        self.assertIsNone(r.updates)
        self.read(r)

    def test_failed_install_retries_full_cell(self):
        import pmtiles
        r = self.reader()
        write = pmtiles._write
        writes = []

        def interrupt(path, payload):
            if path.endswith(".cip"):
                self.assertFalse(Path(path).exists())
                writes.append(path)
                if len(writes) == 1:
                    raise OSError("interrupted installation")
            write(path, payload)

        with mock.patch.object(pmtiles, "_write", side_effect=interrupt):
            self.read(r)
        self.assertEqual(len(writes), 2)
        self.assertEqual(r.stats["delta_misses"], 1)
        self.assertEqual(r.stats["delta_cells"], 0)

    def test_deferred_request_is_respected(self):
        r = self.reader()
        with mock.patch.object(r.updates, "_read", side_effect=netfetch.Deferred("test")):
            with self.assertRaises(netfetch.Deferred):
                r.prefetch(self.keys)
        self.read(r)
        self.assertEqual(r.stats["delta_cells"], 1)

    def test_switch_needs_matching_build_and_native_reader(self):
        import cdn
        spec = dict(enabled=True, release=self.rel, build=self.build, delta=self.pin)
        with mock.patch.object(cdn, "switch", return_value={"cip": spec}), mock.patch.object(cip, "ENV", ""), \
                mock.patch.object(cip, "ON", False), mock.patch.object(cip, "BUILD", ""), \
                mock.patch.object(cip, "_READERS", {}):
            def reader(label):
                r = cip.reader(str(self.root / label), self.fetcher, self.rel, use_switch=True)
                self.addCleanup(r.pool.shutdown)
                return r
            self.assertIsNotNone(reader("ok").updates)
            with mock.patch.object(fast._ef, "CIP_DELTA_ABI", 0):
                self.assertIsNone(reader("legacy").updates)
            with mock.patch.object(cip, "BUILD", "3"*16):
                self.assertIsNone(reader("override").updates)
            del spec["build"]
            self.assertIsNone(reader("latest").updates)

    def test_fetcher_requests_only_delta_ranges(self):
        import mapfixtures
        url = "https://tiles.tgforever.net"
        transport = mapfixtures.Transport({url + "/" + p.relative_to(self.cdn).as_posix(): p.read_bytes()
                                           for p in self.cdn.rglob("*") if p.is_file()})
        fetcher = netfetch.Fetcher(transport=transport)
        self.addCleanup(fetcher.close)
        r = cip.Reader(str(self.raw), fetcher, self.rel, url, self.build, self.pin)
        self.addCleanup(r.pool.shutdown)
        r.prefetch(self.keys)
        self.read(r)
        self.read(r, 1)
        self.assertEqual(transport.count(".pmtiles"), 0)
        self.assertEqual(transport.count("delta1/"), 2)
        self.assertEqual(transport.bytes("p0.bin"), (self.pkg / "p0.bin").stat().st_size)

    def test_fast_frame_over_cap_retries_level_three(self):
        # The repeated tail sits outside level one's smaller match window.
        # A level-three cell still fits and must remain usable as an update.
        k = self.keys[0]
        data = random.Random(13).randbytes(8050000)
        sections = {"q": data + data[-1100000:]}
        target = cip.encode_cell(k, sections, level=3)
        self.assertLess(len(target), cipupdates.CELL)
        self.assertGreater(len(cip.encode_cell(k, sections, level=1)), cipupdates.CELL)
        key = cipupdates.identity(k.x, k.y, self.old, self.build)
        patch = fast._ef.cip_make_delta(target, target, key)
        restored = fast._ef.cip_apply_delta(target, patch, key, sha(patch))
        self.assertLessEqual(len(restored), cipupdates.CELL)
        self.assertEqual(cip.decode_cell(k, restored), sections)
