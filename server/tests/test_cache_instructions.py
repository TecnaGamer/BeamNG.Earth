"""Cache lifecycle and bit-exact far terrain records. Synthetic inputs only."""
import io
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockworker
import cache
import cip
import farfield
import mapcells
import revisit
import revisitpack

if sys.version_info >= (3, 14):
    with mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "tools"), *sys.path]):
        import cip_delta


class ReleaseOrder(unittest.TestCase):
    active = "2026-12-16.10"

    def make(self, keys, release=active):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for key in keys:
            p = root / key
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * 100)
        disk = cache.Cache(tmp.name, start=False, map_release=release, now=lambda: 2_000_000_000)
        disk.scan()
        for i, key in enumerate(keys):
            disk._entries[key][1] = disk.started - 10000 + i
        return disk

    def test_only_older_raw_inputs_go_first(self):
        ordinary = ["mapdata/raw/overture/2026-12-16.10/a", "mapdata/raw/overture/2026-12-16.11/b",
                    "mapdata/raw/overture/not-a-release/c", "mapdata/raw/cip/2026-11-18.0/cell",
                    "mapdata/v2/overture/2026-11-18.0/roads", "imagery/old.jpg"]
        older = ["mapdata/raw/overture-pmtiles/2026-12-16.9/part",
                 "mapdata/raw/overture/2026-11-18.0/part"]
        disk = self.make(ordinary + older)
        self.assertEqual(disk.evict(), (0, 0))
        self.assertEqual(disk.evict(target=700), (1, 100))
        self.assertEqual(set(disk.keys()), set(ordinary + older[1:]))
        disk.evict(target=500)
        self.assertEqual(set(disk.keys()), set(ordinary[1:]))

    def test_protection_and_pin_filter_apply_before_removal(self):
        keys = ["imagery/a", "mapdata/raw/overture/2026-11-18.0/pinned",
                "mapdata/raw/overture/2026-11-18.0/used", "mapdata/raw/overture/2026-11-18.0/race"]
        disk = self.make(keys)
        disk.used(disk._path(keys[2]))
        def pins(batch):
            disk.used(disk._path(keys[3]))
            return [key == keys[1] for key in batch]
        disk.pinned = pins
        self.assertEqual(disk.evict(target=0), (1, 100))
        self.assertEqual(set(disk.keys()), set(keys[1:]))

    def test_no_release_uses_plain_lru(self):
        keys = ["imagery/a", "mapdata/raw/overture/2026-11-18.0/b"]
        for release in (None, "unknown"):
            disk = self.make(keys, release)
            disk.evict(target=100)
            self.assertEqual(list(disk.keys()), keys[1:])

    def test_cap_picks_old_download_before_active_cell(self):
        keys = ["mapdata/raw/cip/2026-12-16.10/cell", "mapdata/raw/overture/2026-11-18.0/a"]
        disk = self.make(keys)
        disk.set_cap(0.000000180)
        self.assertEqual(disk.evict(), (1, 100))
        self.assertEqual(list(disk.keys()), keys[:1])


class FarCache(unittest.TestCase):
    def tile(self, grid=True):
        n = 65
        xy = np.indices((n, n)).reshape(2, -1).T.astype(np.float64)
        z = np.arange(n*n, dtype=np.float64)
        positions = np.column_stack((xy, z * 0.1))
        return farfield.Built([1., 2., 3.], positions, positions[:, ::-1], xy.astype('>f4'), xy / n,
                              farfield.grid_triangles(n-1), z.astype('f4').reshape(n, n) if grid else None,
                              2., None, 3., 256., 1.)

    def same(self, tile, got):
        for k, a in vars(tile).items():
            b = getattr(got, k)
            if isinstance(a, np.ndarray):
                self.assertEqual((a.shape, a.dtype), (b.shape, b.dtype))
                self.assertEqual(a.tobytes(), b.tobytes(), k)
            else:
                self.assertEqual(a, b, k)

    def test_current_pack_and_legacy(self):
        tile = self.tile()
        buf = io.BytesIO()
        np.savez(buf, **{k: a for k, a in vars(tile).items() if isinstance(a, np.ndarray)})
        blob, meta = blockworker._built_blob(tile)
        self.assertLess(len(revisitpack.encode(blob)[1]), len(revisitpack.encode(buf.getvalue())[1]))
        self.same(tile, blockworker._built_from(buf.getvalue(), meta))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(revisitpack.reset)
        root = tmp.name
        with mock.patch.object(revisit, "ON", True), mock.patch.object(revisit, "SKIP", set()):
            self.assertTrue(revisit.store(root, "fargeo", "fixture", {"built.npz": blob}, meta))
            blobs, extra = revisit.load(root, "fargeo", "fixture")
            self.same(tile, blockworker._built_from(blobs["built.npz"], extra))

    def test_no_grid_and_unusual_bits(self):
        tile = self.tile(False)
        tile.positions[0] = [-0., np.inf, np.nan]
        self.same(tile, blockworker._built_from(*blockworker._built_blob(tile)))


@unittest.skipUnless(sys.version_info >= (3, 14), "offline experiment needs compression.zstd")
class Delta(unittest.TestCase):
    def setUp(self):
        self.cell = mapcells.CellKey(14, 8000, 6500)
        self.key = cip_delta.identity(8000, 6500, "a" * 16, "b" * 16)
        source = np.arange(1024, dtype=np.float64) / 7
        self.old = cip.encode_cell(self.cell, {"m:roads.10": {"values": source}})
        source[140] += 1
        self.new = cip.encode_cell(self.cell, {"m:roads.10": {"values": source}, "q": b"extra"})
        self.patch = cip_delta.make_delta(self.old, self.new, self.key)
        self.expected = sha256(self.patch).digest()

    def test_restored_cell_is_standalone(self):
        result = cip_delta.restore(self.old, self.patch, self.key, self.expected)
        self.assertEqual(cip_delta.unpack(self.new), cip_delta.unpack(result))
        restored = cip.decode_cell(self.cell, result)
        self.assertEqual(restored["q"], b"extra")
        self.assertEqual(restored["m:roads.10"]["values"].tobytes(),
                         cip.decode_cell(self.cell, self.new)["m:roads.10"]["values"].tobytes())

    def test_wrong_base_key_or_digest_is_a_miss(self):
        for base in (None, self.new, self.old[:-1], b"bad"):
            self.assertIsNone(cip_delta.restore(base, self.patch, self.key, self.expected))
        for key in (cip_delta.identity(8001, 6500, "a" * 16, "b" * 16),
                    cip_delta.identity(8000, 6500, "a" * 16, "c" * 16)):
            self.assertIsNone(cip_delta.restore(self.old, self.patch, key, self.expected))
        self.assertIsNone(cip_delta.restore(self.old, self.patch, self.key, b"wrong"))

    def test_bad_target_even_if_patch_digest_matches(self):
        incorrect = bytearray(self.patch)
        incorrect[cip_delta.PREFIX - 1] ^= 1
        for p in (bytes(incorrect), self.patch[:-1], self.patch + b"x"):
            self.assertIsNone(cip_delta.restore(self.old, p, self.key, sha256(p).digest()))
        with mock.patch.object(cip_delta, "MAX_RAW", 8):
            self.assertIsNone(cip_delta.restore(self.old, self.patch, self.key, self.expected))


if __name__ == "__main__":
    unittest.main()
