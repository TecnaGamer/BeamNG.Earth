"""Exercise the BSNP reader through the earthfast Python bindings."""
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
import fast
import snowcover
import snowfield


BINDINGS = ("snowpack_sample", "snowpack_index", "snowpack_pick", "snowpack_manifest", "snowpack_shard",
            "snowpack_shard_of", "snowpack_lat_e2", "snowpack_selftest")
MISSING_BINDINGS = [name for name in BINDINGS if not callable(getattr(fast._ef, name, None))]


class RequiredSnowpackTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("BNE_REQUIRE_SNOWPACK") == "1", "set BNE_REQUIRE_SNOWPACK=1 to require bindings")
    def test_bindings_present(self):
        self.assertEqual(MISSING_BINDINGS, [], "required earthfast snowpack bindings are missing")


@unittest.skipIf(MISSING_BINDINGS, "earthfast lacks bindings: " + ", ".join(MISSING_BINDINGS))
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
        inventory = json.dumps(json.loads(self.manifest)["shards"], sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(self.entry[0].split("-")[1], hashlib.sha256(inventory).hexdigest()[:12])
        self.assertEqual(ef.snowpack_pick(self.index, self.h0), self.entry)
        shard = ef.snowpack_shard(self.file, *self.ref, self.h0, self.hours)
        self.assertEqual((shard.x, shard.y, shard.h0, shard.hours), (*self.ref[:2], self.entry[1], 36))
        cells = shard.cells()
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells, sorted(set(cells), key=lambda c: (c[1], c[0])))
        for ci, cj in cells:
            self.assertEqual(ef.snowpack_shard_of(ci, cj), self.ref[:2])
            self.assertEqual(len(shard.forcing(ci, cj)), self.hours + 6)
            self.assertIsNone(shard.roads(ci, cj, 0, self.hours))
            self.assertEqual(len(shard.roads(ci, cj, 0, self.hours - 1)), 10)

    def test_decoded_look_contributes_to_key(self):
        shard = self.ef.snowpack_shard(self.file, *self.ref, self.h0, self.hours)

        def texture_key(cell, h):
            tables = {}
            for coords in shard.cells():
                look = shard.look(*coords, h)
                if look:
                    tables[coords] = snowcover.Table(look, (0,) * 5)
            field = snowcover.Field(cells=tables)
            with patch.multiple(snowcover, ON=True, MODE="real", _provider=lambda *box: field,
                                _provider_climate=False, _packs=None):
                return snowcover.key_parts(snowcover.spec_for_box(*snowfield.cell_box(*cell)))

        # The sample's northeast corner has no covered neighbours. Its cell at (1144, 219)
        # has cover at both hours and changes its visible table at hour 20.
        absent = (1151, 208)
        covered = (1144, 219)
        self.assertIsNone(shard.look(*absent, 0))
        self.assertEqual(texture_key(absent, 0), ())
        initial = texture_key(covered, 0)
        later = texture_key(covered, 20)
        self.assertTrue(initial and later)
        self.assertNotEqual(initial, later)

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
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 5819819621169965330)
