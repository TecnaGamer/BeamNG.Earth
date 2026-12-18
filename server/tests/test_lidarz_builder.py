"""tq510 LZ-B: the lidarz builder (lidarz.record_for, tools/build_lidarz.py) keys a cell's record from the inputs it read
and measures along exactly those (RoadZ._lidar(key, inputs=...): the roads are not read a second time), and makes no
record when the thread's fault counts moved across the inputs' read and the measuring (a short, stand-in or stale road
or DEM read): lidarz.Refused, and the builder writes no work record for that cell. A player's server's _lidar(key)
(inputs None) reads its inputs once, as before, and a clean record is the one the old path made, byte for byte."""
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import lidarz  # noqa: E402
import revisit  # noqa: E402
import roadz  # noqa: E402
from test_lidarz import DATASET, HAVE, KEY, ept_files, provider, same  # noqa: E402


@unittest.skipUnless(HAVE, f"earthfast {lidarz.NATIVE} not built")
class BuilderInputsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = ept_files()
        cls.tmp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"BNGE_LIDARZ": "off", "BNGE_ROADZ_SESSION": f"t{id(self)}"})
        self.env.start()
        self.ds = mock.patch.object(roadz, "lidar_datasets", lambda lat, lon: [DATASET])
        self.ds.start()
        self.old = roadz.PROVIDER, roadz.LIDAR_FETCH_THREADS, getattr(roadz._tl, "prefetch", None)
        roadz.LIDAR_FETCH_THREADS = 2
        self.n = 0

    def tearDown(self):
        roadz.PROVIDER, roadz.LIDAR_FETCH_THREADS, prefetch = self.old
        roadz._tl.prefetch = prefetch
        self.env.stop()
        self.ds.stop()

    def cache(self):
        self.n += 1
        d = os.path.join(self.tmp, f"c{id(self)}_{self.n}")
        os.makedirs(d)
        return d

    def rz(self):
        return provider(self.cache(), files=self.files)

    def counted_inputs(self, rz, later=None):
        """rz.lidar_inputs counted (calls[0]); later: what every call after the first returns (the roads changed)."""
        calls = [0]
        real = rz.lidar_inputs

        def inputs(key):
            calls[0] += 1
            return real(key) if later is None or calls[0] == 1 else later
        rz.lidar_inputs = inputs
        return calls

    def faulting_dem(self, rz, lidar=False):
        """rz's DEM reads: the first one a fault in this thread (a short / stand-in DEM tile read where it is read)."""
        real = rz._dem_raw
        hit = [0]

        def dem_raw(la, lo):
            hit[0] += 1
            if hit[0] == 1:
                revisit.fault(lidar=True) if lidar else revisit.fault(here=True)
            return real(la, lo)
        rz._dem_raw = dem_raw
        return hit

    def worker(self, rz, cache):
        """tools/build_lidarz._worker on the one cell KEY with rz as the server's RoadZ (no block worker set up): its
        result's rows, and the work records it left in cache."""
        import build_lidarz
        md = types.SimpleNamespace()
        bw = types.SimpleNamespace(init=lambda *a, **k: None, AIRPORTS_POINTER="pointer", _s=types.SimpleNamespace(md=md))
        ed = types.SimpleNamespace(raise_open_files=lambda: None)
        rz.enabled = rz.lidar = True
        roadz.PROVIDER = rz
        with mock.patch.dict(sys.modules, {"blockworker": bw, "earthd": ed}), \
                mock.patch.object(build_lidarz.bd, "wait_weekly", lambda md: {}):
            res = build_lidarz._worker((cache, [(KEY.z, KEY.x, KEY.y)], 0))
        wd = build_lidarz.work_dir(cache, lidarz.lkey()[0])
        left = sorted(os.listdir(wd)) if os.path.isdir(wd) else []
        return res, left

    # --- T1: a measure whose fault counts moved is not recorded --------------------------------------------------------
    def test_a_measure_whose_fault_counts_moved_is_not_recorded(self):
        rz = self.rz()
        hit = self.faulting_dem(rz)
        with self.assertRaises(lidarz.Refused):
            lidarz.record_for(rz, KEY)
        self.assertGreater(hit[0], 0, "(the measuring read the DEM)")

    def test_a_lidar_rule_fault_in_the_measure_is_not_recorded(self):
        rz = self.rz()
        self.faulting_dem(rz, lidar=True)
        with self.assertRaises(lidarz.Refused):
            lidarz.record_for(rz, KEY)

    def test_a_short_inputs_read_before_since_is_not_recorded(self):
        """since: the caller's counts from before its own inputs' read (the builder's): a fault there refuses too."""
        rz = self.rz()
        f0 = lidarz.thread_faults()
        inputs = rz.lidar_inputs(KEY)
        revisit.fault(here=True)            # (the inputs' road read was a stand-in)
        with self.assertRaises(lidarz.Refused):
            lidarz.record_for(rz, KEY, inputs, since=f0)

    def test_builder_writes_no_record_for_a_cell_whose_measure_faulted(self):
        rz = self.rz()
        self.faulting_dem(rz)
        res, left = self.worker(rz, os.path.dirname(os.path.dirname(rz.dir)))
        self.assertEqual(left, [], "no work record for the refused cell")
        rows = res["cells"]
        self.assertEqual(len(rows), 1, res)
        self.assertIn("Refused", rows[0].get("error", ""), rows[0])
        self.assertNotIn("made", rows[0])

    def test_builder_writes_no_record_for_a_cell_whose_inputs_read_faulted(self):
        rz = self.rz()
        real = rz.lidar_inputs

        def inputs(key):
            got = real(key)
            revisit.fault(here=True)        # (a stand-in roads layer read for the inputs)
            return got
        rz.lidar_inputs = inputs
        res, left = self.worker(rz, os.path.dirname(os.path.dirname(rz.dir)))
        self.assertEqual(left, [])
        self.assertIn("Refused", res["cells"][0].get("error", ""), res["cells"][0])

    def stand_in_once(self, rz, shift):
        """rz's DEM reads: the first one a marked stand-in (a fault in this thread, heights + shift), then the tile
        recovered (the real heights, no fault)."""
        real = rz._dem_raw
        hit = [0]

        def dem_raw(la, lo):
            hit[0] += 1
            got = real(la, lo)
            if hit[0] == 1:
                revisit.fault(here=True)
                return np.asarray(got, np.float64) + shift
            return got
        rz._dem_raw = dem_raw
        return hit

    def test_builder_rebuilds_after_a_faulted_replay_once_the_dem_recovers(self):
        """Codex r1 P2: a record made before; its reuse check (record_ok's DEM replay) reads a stand-in tile (a fault,
        other heights), the tile recovers and the fresh measure is clean: the failed reuse check is discarded and the
        clean record written (before: record_for's since was from before the replay, so the clean measure was
        Refused and the old work record stayed)."""
        rz = self.rz()
        cache = os.path.dirname(os.path.dirname(rz.dir))
        res, left = self.worker(rz, cache)
        row = res["cells"][0]
        self.assertTrue(row.get("made"), row)
        with open(row["path"], "rb") as f:
            clean = f.read()
        os.utime(row["path"], (1, 1))       # (a rewrite moves its mtime)
        hit = self.stand_in_once(rz, 1.0)
        res, left = self.worker(rz, cache)
        row = res["cells"][0]
        self.assertGreater(hit[0], 1, "(the replay read the stand-in, the measure the recovered tile)")
        self.assertNotIn("error", row, row)
        self.assertTrue(row.get("made"), "the failed reuse check discarded, the cell measured again")
        self.assertEqual(len(left), 1)
        self.assertNotEqual(os.stat(row["path"]).st_mtime, 1, "the clean replacement written")
        with open(row["path"], "rb") as f:
            self.assertEqual(f.read(), clean, "the clean record, byte for byte")

    def test_builder_does_not_reuse_on_a_faulted_replay_with_the_same_heights(self):
        """A replay that faulted is not trusted even when its digest matches: the cell is measured again."""
        rz = self.rz()
        cache = os.path.dirname(os.path.dirname(rz.dir))
        self.worker(rz, cache)
        self.stand_in_once(rz, 0.0)
        res, left = self.worker(rz, cache)
        row = res["cells"][0]
        self.assertNotIn("error", row, row)
        self.assertTrue(row.get("made"), "a faulted replay is no reuse")

    def test_builder_reuses_a_record_on_a_clean_replay(self):
        rz = self.rz()
        cache = os.path.dirname(os.path.dirname(rz.dir))
        self.worker(rz, cache)
        res, left = self.worker(rz, cache)
        row = res["cells"][0]
        self.assertNotIn("error", row, row)
        self.assertIs(row.get("made"), False, "same inputs, same DEM, clean replay: reused")

    # --- T2: keyed and measured along the same inputs -----------------------------------------------------------------
    def test_record_for_keys_and_measures_the_same_inputs(self):
        clean, crec, cikey = lidarz.record_for(self.rz(), KEY)
        self.assertGreater(len(clean), 0, "(the fixture measures a deck)")
        rz = self.rz()
        first = rz.lidar_inputs(KEY)
        calls = self.counted_inputs(rz, later=([], [], []))     # (the roads gone by a second read)
        got, rec, ikey = lidarz.record_for(rz, KEY)
        self.assertEqual(calls[0], 1, "the roads read once: keyed and measured from that read")
        self.assertEqual(ikey, lidarz.item_key((KEY.z, KEY.x, KEY.y), lidarz.inputs_digest(KEY, *first)))
        self.assertTrue(same(got, clean), "measured along the inputs it keyed, not a second read's")
        self.assertEqual((rec, ikey), (crec, cikey))

    def test_record_for_measures_the_inputs_given(self):
        rz = self.rz()
        inputs = rz.lidar_inputs(KEY)
        calls = self.counted_inputs(rz, later=([], [], []))
        got, rec, ikey = lidarz.record_for(rz, KEY, inputs)
        self.assertEqual(calls[0], 0, "given inputs: the roads not read again")
        self.assertGreater(len(got), 0)

    def test_builder_records_the_measured_inputs_under_their_key(self):
        """The roads change between the builder's read and a second one: the record under the first read's key is the
        one measured along it (before: record_for read the roads twice more and the cell failed or mixed reads)."""
        clean, crec, cikey = lidarz.record_for(self.rz(), KEY)
        rz = self.rz()
        calls = self.counted_inputs(rz, later=([], [], []))
        res, left = self.worker(rz, os.path.dirname(os.path.dirname(rz.dir)))
        row = res["cells"][0]
        self.assertNotIn("error", row, row)
        self.assertEqual(row["key"], cikey)
        self.assertTrue(row["made"])
        self.assertEqual(calls[0], 1, "the builder reads the roads once per cell")
        self.assertEqual(len(left), 1)
        with open(row["path"], "rb") as f:
            self.assertEqual(f.read(), crec, "the clean record, byte for byte")

    # --- T3: the players' path and a clean record unchanged -----------------------------------------------------------
    def test_players_lidar_reads_its_inputs_once(self):
        rz = self.rz()
        calls = self.counted_inputs(rz)
        got = rz._lidar(KEY)
        self.assertEqual(calls[0], 1)
        self.assertGreater(len(got), 0)
        calls2 = self.counted_inputs(rz)
        self.assertTrue(same(rz._lidar(KEY, inputs=rz.lidar_inputs(KEY)), got), "the same lines from given inputs")
        self.assertEqual(calls2[0], 1, "(the one read the test made: _lidar read none)")

    def test_clean_record_is_the_old_paths_byte_for_byte(self):
        """record_for's record of a clean cell is what the old path made (measure reading the inputs itself in
        _lidar, then encode), byte for byte; and no fault moved."""
        f0 = lidarz.thread_faults()
        got, rec, ikey = lidarz.record_for(self.rz(), KEY)
        self.assertEqual(lidarz.thread_faults(), f0, "(a clean measure moves no fault count)")
        rz = self.rz()
        parts, cands, names = rz.lidar_inputs(KEY)
        old_got, calls, samples, dem = lidarz.measure(rz, KEY)      # (inputs None: _lidar reads them, as before)
        self.assertEqual(lidarz.encode(old_got, dem, calls, samples), rec)
        self.assertEqual(lidarz.item_key((KEY.z, KEY.x, KEY.y), lidarz.inputs_digest(KEY, parts, cands, names)), ikey)

    def test_builder_removes_only_this_epochs_parts(self):
        """tq557 Codex r8 P2-1: the builder's cell measured whole removes its partial node reads of this epoch only
        (eptparts/<cell>/iso1/...): a release before's interrupted measurement (eptparts/<cell>/USGS_X/...) stays."""
        rz = self.rz()
        cell = os.path.join(rz.dir, "eptparts", str(KEY).replace("/", "_"))
        old = os.path.join(cell, DATASET, "0123456789abcdef", "0-0-0-0.npz")
        mine = os.path.join(cell, revisit.ISO_TAG, DATASET, "0123456789abcdef", "0-0-0-0.npz")
        for f in (old, mine):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "wb") as fh:
                fh.write(b"old")
        res, left = self.worker(rz, os.path.dirname(os.path.dirname(rz.dir)))
        row = res["cells"][0]
        self.assertNotIn("error", row, row)
        self.assertTrue(row.get("made"), row)
        self.assertFalse(os.path.exists(os.path.join(cell, revisit.ISO_TAG)), "this epoch's parts removed")
        with open(old, "rb") as fh:
            self.assertEqual(fh.read(), b"old", "a release before's partial measurement kept")


if __name__ == "__main__":
    unittest.main()
