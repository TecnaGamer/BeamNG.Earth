"""Reusing provisional lane solves must leave the live path available on every miss."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]

import bakepack
import build_cip_region
import cipfacts
import cipflow
import mapcells
import prepare_cip_region
import revisit
import roads


class Layer:
    def __init__(self, md, cell):
        self.ids = ["a1", "b", "c", "d"]
        self._bnge_cell = (str(cell), "roads", json.dumps(md.versions(), sort_keys=True))
        self._bnge_cip_stamp = md.roads_stamp(str(cell))
        self._bnge_ctx = ()

    def __len__(self):
        return len(self.ids)


class LaneFlowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cell = mapcells.CellKey(14, 4823, 6159)
        self.near = self.cell.neighbours()[0]
        self.outer = mapcells.CellKey(14, 4826, 6162)
        self.remote = mapcells.CellKey(14, 4835, 6163)
        self.repairs = {}
        self.versions = {"rails": "r", "lanes": "l"}
        md = self.md = SimpleNamespace(cache_dir=temp.name, cip=SimpleNamespace(build="fixture"),
                                      versions=lambda: self.versions,
                                      path=lambda c, layer: self.root / str(c.x),
                                      _stamp=lambda p: str(p.stat().st_size))
        md.roads_stamp = lambda k: self.repairs.get(k, f"cip {md.cip.build} {k}")
        self.layers = {c: Layer(md, c) for c in cipflow.halo(self.cell)}
        self.f = self.layers[self.cell]
        md.cell = Mock(side_effect=lambda c, **kw: SimpleNamespace(layers={"roads": self.layers[c]}))
        self.counts = ([None, 1, 4, 8], [2, 8, None, 1])
        self.enter_patch(revisit, "ON", new=True)
        self.enter_patch(revisit, "SKIP", new=set())
        self.allowed = self.enter_patch(cipfacts, "allowed", return_value=True)
        self.enter_patch(revisit, "code_key", return_value="profile")
        self.read = self.enter_patch(cipfacts, "read")
        self.record()

    def enter_patch(self, obj, name, **kw):
        ctx = patch.object(obj, name, **kw)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def record(self, pins=None):
        self.key = cipflow.identity(self.md, self.cell)
        self.payload = cipflow.encode(self.f, self.counts, {self.remote}, pins or {})
        self.read.side_effect = lambda d, k: self.payload if k == self.key else None

    def test_both_counts_match_without_live_solve(self):
        self.assertEqual(len(self.layers), 49)
        self.assertTrue(cipflow.prime(self.md, self.cell))
        fail = Mock(side_effect=AssertionError("repeated lane solve"))
        self.assertEqual(roads.lane_flow(self.f), self.counts[0])
        self.assertEqual(roads._cell_memo(self.f, "_ramp_rule_home", fail), self.counts[1])
        self.assertEqual(len(self.payload), cipflow._HEADER.size + 4 + len(self.f))

    def test_session_bypass_and_old_packs(self):
        for attr, value in (("ON", False), ("SKIP", {"cellfacts"})):
            with patch.object(revisit, attr, value):
                self.assertFalse(cipflow.prime(self.md, self.cell))
        self.read.assert_not_called()
        self.read.side_effect = None
        self.read.return_value = None
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.md.cell.assert_not_called()

    def test_fault_during_read_cannot_prime_a_clean_layer(self):
        def failed(*args, **kwargs):
            revisit.fault(here=True)
            return SimpleNamespace(layers={"roads": self.f})

        self.md.cell.side_effect = failed
        with revisit.scope():
            self.assertFalse(cipflow.prime(self.md, self.cell))
        self.assertNotIn("_lane_flow_home", vars(self.f))

    def test_existing_memo_wins(self):
        saved = ([None] * len(self.f), False)
        self.f._lane_flow_home = saved
        cipflow.prime(self.md, self.cell)
        self.assertIs(self.f._lane_flow_home, saved)

    def test_miss_before_reading_layers(self):
        for c in (self.cell, self.near, self.outer, self.remote):
            for value in ("replacement", None):
                with self.subTest(cell=c, stamp=value), patch.dict(self.repairs, {str(c): value}):
                    self.assertFalse(cipflow.prime(self.md, self.cell))
        self.allowed.side_effect = lambda c: c != self.remote
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.allowed.side_effect = None
        with patch.dict(self.versions, {"lanes": "new"}):
            self.assertFalse(cipflow.prime(self.md, self.cell))
        self.md.cip.build = "new"
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.md.cell.assert_not_called()

    def test_different_feature_order_short_or_changed_join(self):
        self.f.ids.reverse()
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.f.ids.reverse()
        for name, value in (("_bnge_fallback", 1), ("_bnge_short", ("ordinary",)), ("_lidar_rule", True),
                            ("_bnge_cip_stamp", None), ("_bnge_cell", None)):
            with self.subTest(name=name), patch.object(self.f, name, value, create=True):
                self.assertFalse(cipflow.prime(self.md, self.cell))
        self.md.cell.side_effect = lambda *a, **kw: (self.repairs.update({str(self.outer): None})
                                                     or SimpleNamespace(layers={"roads": self.f}))
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.assertNotIn("_lane_flow_home", vars(self.f))
        self.assertNotIn("_ramp_rule_home", vars(self.f))

    def test_pinned_repair_required_even_when_size_and_time_match(self):
        path = self.md.path(self.outer, "roads")
        path.write_bytes(b"first")
        before = path.stat()
        self.repairs[str(self.outer)] = self.md._stamp(path)
        self.record({self.outer: hashlib.sha256(b"first").digest()})
        path.write_bytes(b"other")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertFalse(cipflow.prime(self.md, self.cell))
        self.repairs.clear()
        self.assertFalse(cipflow.prime(self.md, self.cell))
        path.write_bytes(b"first")
        self.repairs[str(self.outer)] = self.md._stamp(path)
        self.assertTrue(cipflow.prime(self.md, self.cell))

    def test_partial_context_and_invalid_pin_never_export(self):
        self.layers[self.near]._bnge_ctx = ((str(self.remote), False),)
        with patch.object(roads, "_lane_flow_home") as solve:
            self.assertEqual(self.prepare()["missing"], [str(self.cell)])
            solve.assert_not_called()
        for pin in ("00"*31 + "  ", "ab", "zz"*32, "00"*32):
            with self.subTest(pin=pin), self.assertRaises(ValueError):
                prepare_cip_region.prepare_flow(self.md, self.root, [self.cell], Mock(), [f"{self.cell}={pin}"])

    def test_invalid_table_does_not_fill_memos(self):
        data = self.payload
        for v in (b"", data[:8], data[:-1], data+b"\0", data[:-1]+b"\x90", data[:-1]+b"\x09"):
            self.payload = v
            self.assertFalse(cipflow.prime(self.md, self.cell))
        self.assertNotIn("_lane_flow_home", vars(self.f))
        self.assertNotIn("_ramp_rule_home", vars(self.f))
        for counts in (([0]*4, [None]*4), ([9]*4, [None]*4), ([True]*4, [None]*4), ([1]*4, [1]*3)):
            with self.assertRaises(ValueError):
                cipflow.encode(self.f, counts, set(), {})

    def prepare(self):
        run = self.root / "run"
        with prepare_cip_region.record_facts(run, self.md, False) as save:
            return prepare_cip_region.prepare_flow(self.md, run, [self.cell], save, [])

    def test_production_packer_preserves_both_lane_vectors(self):
        self.layers[self.near]._bnge_ctx = ((str(self.remote), True),)
        # The offline CLI bypasses prior cell facts while making new ones.
        with patch.object(revisit, "SKIP", {"cellfacts"}), \
                patch.object(roads, "_lane_flow_home", side_effect=lambda f, i: self.counts[i]):
            result = self.prepare()
        self.assertEqual(result["missing"], [])
        dest = self.root / "release"
        (dest / bakepack.SUBDIR).mkdir(parents=True)
        meta = build_cip_region.facts([Path(result["run"])], dest, 3)
        self.assertEqual(meta["kinds"], {"flow": 1})
        pack = bakepack.Pack(str(dest / bakepack.SUBDIR / meta["file"]))
        self.assertEqual(cipfacts.decode(self.key, pack.get(self.key)), self.payload)

    def test_generation_omits_partial_sources(self):
        self.layers[self.outer]._bnge_fallback = 1
        self.assertEqual(self.prepare()["missing"], [str(self.cell)])
        del self.layers[self.outer]._bnge_fallback

        def expired(f, i):
            revisit.fault(here=True)
            return self.counts[i]

        with patch.object(roads, "_lane_flow_home", side_effect=expired):
            self.assertEqual(self.prepare()["facts"], 0)

    def test_reader_failure_still_builds_provisional_terrain(self):
        import blockworker
        with patch.object(blockworker, "_s", SimpleNamespace(md=self.md)), \
                patch.object(blockworker, "build", return_value="terrain") as build, \
                patch.object(revisit, "SKIP", set()), patch.object(cipflow, "prime", side_effect=OSError) as prime:
            args = (1, 40.71, -74., 16, 1/64, 0, 0, 1024, "out", "hm.png", "hm.ter")
            self.assertEqual(cipflow.build(*args, provisional=True), "terrain")
            self.assertGreater(prime.call_count, 1)
            build.assert_called_once_with(*args, provisional=True)


if __name__ == "__main__":
    unittest.main()
