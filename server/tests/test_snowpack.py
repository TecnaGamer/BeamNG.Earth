"""Exercise the BSNP reader through the earthfast Python bindings."""
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import fast
import snowcover
import snowfield


@unittest.skipUnless(getattr(fast._ef, "VERSION", 0) >= 676, "needs earthfast 676 (snowpack)")
class SnowpackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ef = fast._ef
        cls.file, cls.manifest, cls.index = cls.ef.snowpack_sample(1, 6)
        cls.entry, = cls.ef.snowpack_index(cls.index)
        cls.h0, cls.hours, _, _, refs = cls.ef.snowpack_manifest(cls.manifest, cls.entry)
        cls.ref, = refs

    def test_roundtrip(self):
        ef = self.ef
        self.assertEqual(ef.snowpack_pick(self.index, self.h0), self.entry)
        shard = ef.snowpack_shard(self.file, *self.ref, self.h0, self.hours)
        self.assertEqual((shard.x, shard.y, shard.h0, shard.hours), (*self.ref[:2], self.entry[1], 36))
        cells = shard.cells()
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells, sorted(set(cells), key=lambda c: (c[1], c[0])))
        for ci, cj in cells:
            self.assertEqual(ef.snowpack_shard_of(ci, cj), self.ref[:2])
            self.assertEqual(len(shard.forcing(ci, cj)), self.hours)
            self.assertEqual(len(shard.roads(ci, cj, 0, self.hours - 1)), 10)
        self.assertTrue(any(shard.look(ci, cj, 0) for ci, cj in cells))
        absent = next((ci, cj) for cj in range(shard.y * 16, (shard.y + 1) * 16)
                      for ci in range(shard.x * 16, (shard.x + 1) * 16) if (ci, cj) not in cells)
        look = shard.look(*absent, 0)
        self.assertIsNone(look)
        self.assertEqual(snowcover.key_parts(look), ())

    def test_rejects_invalid_shards(self):
        x, y, size, digest = self.ref
        corrupt = b'X' + self.file[1:]
        truncated = self.file[:-1]
        # Match the damaged files' outer metadata so these cases reach the codec.
        for name, data, length, sha in (
            ("magic", corrupt, size, hashlib.sha256(corrupt).hexdigest()),
            ("truncated", truncated, len(truncated), hashlib.sha256(truncated).hexdigest()),
            ("sha", self.file, size, ("0" if digest[0] != "0" else "1") + digest[1:]),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.ef.snowpack_shard(data, x, y, length, sha, self.h0, self.hours)

    def test_latitude_matches_snowfield(self):
        for cj in range(720):
            south = snowfield.cell_box(0, cj)[0]
            self.assertEqual(self.ef.snowpack_lat_e2(cj), round((south + 0.125) * 100), cj)

    def test_selftest_golden(self):
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 4490167006740492386)
