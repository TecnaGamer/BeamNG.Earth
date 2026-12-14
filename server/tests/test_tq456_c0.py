"""tq456 slice C0: three holes where a short (faulted / stand-in) input was shared as a clean one, each closed without
a format change and without a change on a clean run.
1) roads._cell_memo kept the value before its separate name@rule flag: a reader between the two statements took the
   lidar-rule value with no fault. Now one (value, rule) tuple in one statement.
2) evchargers._ev_candidates / gasstations._candidates read and kept their candidates in roads._FACTS_MEM under the
   raw _bnge_cell, which a stand-in places layer carries too (the real cell's id): now keyed through roads._fact_cell
   (None for a stand-in: neither read nor kept).
3) mapdata.slim_places dropped _bnge_fallback, and places_slim served the slim from its LRU with no fault and no stale
   test: the slim carries the marker, a hit on a stand-in's faults the taker, and a stale one is made again."""
import os
import sys
import threading
import time
import unittest
from collections import OrderedDict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import evchargers as ev  # noqa: E402
import gasstations as gs  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
from test_evchargers import places  # noqa: E402

CID = ("14/0/0#tq456c0", "places", "{}")


def _faults():
    return revisit.thread_faults(), revisit.thread_lidar_faults()


def _layer(rows, cid=CID, fallback=None):
    """A places layer (test_evchargers.places) with its cell id, a stand-in when fallback (its _bnge_fallback time);
    its pedestrian places preset (none) so slim_places needs no native module."""
    f = places(rows)
    if cid is not None:
        f.__dict__["_bnge_cell"] = cid
    if fallback is not None:
        f.__dict__["_bnge_fallback"] = fallback
    f.__dict__["_development_pois"] = np.zeros(0, np.int64)
    return f


ROWS_A = [("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"}),
          ("pla-gas", (300.0, 100.0), {"basic_category": "gas_station", "name": "Sunoco"}),
          ("pla-cafe", (500.0, 100.0), {"basic_category": "cafe", "name": "Cafe"})]
ROWS_B = [("plb-cafe", (50.0, 50.0), {"basic_category": "cafe", "name": "Cafe"}),
          ("plb-gas", (150.0, 50.0), {"basic_category": "gas_station", "name": "Exxon"}),
          ("plb-ev", (250.0, 50.0), {"basic_category": "ev_charging_station", "name": "EVgo"}),
          ("plb-ev2", (350.0, 50.0), {"basic_category": "ev_charging_station", "name": "Tesla Supercharger"})]


def _clear_mem(*cids):
    with roads._FACTS_LOCK:
        for k in [k for k in roads._FACTS_MEM if k and k[0] in cids]:
            roads._FACTS_MEM.pop(k, None)


# --- 1) _cell_memo ---------------------------------------------------------------------------------------------

class _Watched(dict):
    """A layer __dict__ that runs hook(self) right after the first put of key (a reader at that exact moment)."""

    def __init__(self, key, hook):
        super().__init__()
        self._key, self._hook, self._fired = key, hook, False

    def __setitem__(self, k, v):
        super().__setitem__(k, v)
        if k == self._key and not self._fired:
            self._fired = True
            self._hook(self)


class _Layer:
    def __init__(self, n=3):
        self._n = n

    def __len__(self):
        return self._n


def _lidar_make(value):
    def make():
        revisit.fault(lidar=True)       # (made on the lidar rule for want of the lidar)
        return value
    return make


def _no_make():
    raise AssertionError("made again: the kept value was not read")


class CellMemoOneTupleTest(unittest.TestCase):
    NAME = "_tq456c0_memo"

    def test_reader_at_value_put_sees_the_lidar_rule(self):
        # a reader in another thread, run at the moment the value is put on the layer, must get the lidar fault too
        # (parent: the value went in first and name@rule after it, so this reader took it as clean: 0 lidar faults)
        feats = _Layer()
        seen = {}

        def reader():
            l0 = revisit.thread_lidar_faults()
            seen["got"] = roads._cell_memo(feats, self.NAME, _no_make)
            seen["lidar"] = revisit.thread_lidar_faults() - l0

        def hook(_st):
            t = threading.Thread(target=reader)
            t.start()
            t.join()
        object.__setattr__(feats, "__dict__", _Watched(self.NAME, hook))
        got = roads._cell_memo(feats, self.NAME, _lidar_make([1, 2, 3]))
        self.assertEqual(got, [1, 2, 3])
        self.assertEqual(seen.get("got"), [1, 2, 3])
        self.assertEqual(seen.get("lidar"), 1, "a reader between the value and its rule flag took it with no fault")

    def test_lidar_value_replays_and_is_not_shared(self):
        cid = ("14/0/1#tq456c0", "roads", "{}")
        _clear_mem(cid)
        try:
            feats = _Layer()
            feats.__dict__["_bnge_cell"] = cid
            self.assertEqual(roads._cell_memo(feats, self.NAME, _lidar_make([1, 2, 3])), [1, 2, 3])
            l0 = revisit.thread_lidar_faults()
            self.assertEqual(roads._cell_memo(feats, self.NAME, _no_make), [1, 2, 3])
            self.assertEqual(revisit.thread_lidar_faults() - l0, 1)
            with roads._FACTS_LOCK:
                self.assertFalse([k for k in roads._FACTS_MEM if k and k[0] == cid])
        finally:
            _clear_mem(cid)

    def test_clean_value_shared_as_before(self):
        # clean run guard: the value is returned as made, _FACTS_MEM holds the bare value (its shape unchanged) and
        # another copy of the layer takes it with no fault
        cid = ("14/0/2#tq456c0", "roads", "{}")
        _clear_mem(cid)
        try:
            a = _Layer()
            a.__dict__["_bnge_cell"] = cid
            f0 = _faults()
            self.assertEqual(roads._cell_memo(a, self.NAME, lambda: [4, 5, 6]), [4, 5, 6])
            self.assertEqual(roads._cell_memo(a, self.NAME, _no_make), [4, 5, 6])
            mk = roads._ranges_mem_key(a.__dict__, self.NAME)
            with roads._FACTS_LOCK:
                self.assertEqual(roads._FACTS_MEM.get(mk), [4, 5, 6])
            b = _Layer()
            b.__dict__["_bnge_cell"] = cid
            self.assertEqual(roads._cell_memo(b, self.NAME, _no_make), [4, 5, 6])
            self.assertEqual(_faults(), f0)
        finally:
            _clear_mem(cid)

    def test_invalidation_drops_the_rule_with_the_value(self):
        # roadlanes' invalidation pops name: the rule goes with it (it was a separate key it never popped)
        feats = _Layer()
        roads._cell_memo(feats, self.NAME, _lidar_make([1, 2, 3]))
        feats.__dict__.pop(self.NAME, None)
        l0 = revisit.thread_lidar_faults()
        self.assertEqual(roads._cell_memo(feats, self.NAME, lambda: [7, 8, 9]), [7, 8, 9])
        self.assertEqual(roads._cell_memo(feats, self.NAME, _no_make), [7, 8, 9])
        self.assertEqual(revisit.thread_lidar_faults(), l0)


# --- 2) the candidates' _FACTS_MEM entries ---------------------------------------------------------------------

class StandInCandidatesTest(unittest.TestCase):
    def setUp(self):
        _clear_mem(CID)

    def tearDown(self):
        _clear_mem(CID)

    def _kept(self, kind):
        with roads._FACTS_LOCK:
            return roads._FACTS_MEM.get((CID, kind))

    def test_stand_in_keeps_nothing(self):
        s = _layer(ROWS_A, fallback=time.monotonic())
        self.assertEqual([r[0] for r in ev._ev_candidates(s)], [1])         # (sorted by id: cafe, ev, gas)
        self.assertEqual([r[0] for r in gs._candidates(s)], [2])
        self.assertIsNone(self._kept("ev_candidates"))
        self.assertIsNone(self._kept("fuel_candidates"))

    def test_real_layer_after_stand_in_makes_its_own(self):
        # the stand-in's row indices (ROWS_A) must not be served to the real layer (ROWS_B), same cell id
        ev._ev_candidates(_layer(ROWS_A, fallback=time.monotonic()))
        gs._candidates(_layer(ROWS_A, fallback=time.monotonic()))
        r = _layer(ROWS_B)
        self.assertEqual([x[0] for x in ev._ev_candidates(r)], [1, 2])     # (sorted by id: cafe, ev, ev2, gas)
        self.assertEqual([x[0] for x in gs._candidates(r)], [3])

    def test_stand_in_reads_no_real_entry(self):
        # a real layer's entry under the same cell id is not read by a stand-in (its rows are not the real cell's)
        r = _layer(ROWS_B)
        real_ev, real_gas = ev._ev_candidates(r), gs._candidates(r)
        self.assertIsNotNone(self._kept("ev_candidates"))
        s = _layer(ROWS_A, fallback=time.monotonic())
        self.assertNotEqual(ev._ev_candidates(s), real_ev)
        self.assertNotEqual(gs._candidates(s), real_gas)
        self.assertEqual([x[0] for x in s.__dict__["_ev_candidates"]], [1])
        self.assertEqual([x[0] for x in s.__dict__["_fuel_candidates"]], [2])

    def test_real_layer_still_kept(self):
        # clean run guard: a real layer's candidates are what an unkeyed layer makes, kept under (cell, kind) as before,
        # and another copy takes them
        bare_ev, bare_gas = ev._ev_candidates(_layer(ROWS_B, cid=None)), gs._candidates(_layer(ROWS_B, cid=None))
        r = _layer(ROWS_B)
        self.assertEqual(ev._ev_candidates(r), bare_ev)
        self.assertEqual(gs._candidates(r), bare_gas)
        self.assertEqual(self._kept("ev_candidates"), bare_ev)
        self.assertEqual(self._kept("fuel_candidates"), bare_gas)
        copy = _layer(ROWS_B)
        copy.attrs["basic_category"][:] = "cafe"            # (the copy reads the kept lists, not its own columns)
        self.assertEqual(ev._ev_candidates(copy), bare_ev)
        self.assertEqual(gs._candidates(copy), bare_gas)


# --- 3) slim_places / places_slim ------------------------------------------------------------------------------

def _md():
    md = object.__new__(mapdata.MapData)
    md._mem = OrderedDict()
    md._mem_lock = threading.Lock()
    md._slim = OrderedDict()
    md._slim_bytes = 0
    md._slim_locks = [threading.Lock() for _ in range(16)]

    def no_decode(*a, **k):
        raise AssertionError("decoded: the test puts the places layer in memory")
    md._decoded_layer = no_decode
    return md


class SlimPlacesStandInTest(unittest.TestCase):
    def setUp(self):
        _clear_mem(CID)
        self.key = mapcells.cell_of(40.44, -80.0)
        self.k = str(self.key)

    def tearDown(self):
        _clear_mem(CID)

    def test_slim_of_stand_in_keeps_marker(self):
        t = time.monotonic()
        slim = mapdata.slim_places(_layer(ROWS_B, fallback=t))
        self.assertEqual(slim.__dict__.get("_bnge_fallback"), t)
        self.assertIsNone(roads._fact_cell(slim.__dict__))

    def test_slim_of_real_layer_unchanged(self):
        # clean run guard: the same keys as before (no _bnge_fallback), the same findings as the stand-in's slim of
        # the same rows, by the slim's own rows
        _clear_mem(CID)
        real = mapdata.slim_places(_layer(ROWS_B))
        _clear_mem(CID)
        stand = mapdata.slim_places(_layer(ROWS_B, fallback=time.monotonic()))
        self.assertNotIn("_bnge_fallback", real.__dict__)
        self.assertEqual(set(real.__dict__), set(stand.__dict__) - {"_bnge_fallback"})
        self.assertEqual(real.__dict__["_bnge_cell"], (CID[0], "places_slim", CID[2]))
        self.assertEqual(real.__dict__["_ev_candidates"], stand.__dict__["_ev_candidates"])
        self.assertEqual(real.__dict__["_fuel_candidates"], stand.__dict__["_fuel_candidates"])
        self.assertEqual([x[0] for x in real.__dict__["_ev_candidates"]], [0, 1])   # (the slim's own rows)
        self.assertEqual([x[0] for x in real.__dict__["_fuel_candidates"]], [2])
        self.assertEqual(list(real.ids), ["plb-ev", "plb-ev2", "plb-gas"])

    def test_places_slim_stand_in_faults_and_goes_stale(self):
        md = _md()
        md._mem[(self.k, "places")] = (_layer(ROWS_B, fallback=time.monotonic()), {}, 0)
        f0 = revisit.thread_faults()
        slim = md.places_slim(self.key)
        self.assertIn("_bnge_fallback", slim.__dict__)
        self.assertGreater(revisit.thread_faults(), f0, "a stand-in's slim was taken with no fault")
        f1 = revisit.thread_faults()
        self.assertIs(md.places_slim(self.key), slim)                     # (kept while STAND_IN_S lasts ...)
        self.assertGreater(revisit.thread_faults(), f1, "a kept stand-in's slim was served with no fault")
        slim.__dict__["_bnge_fallback"] = time.monotonic() - mapdata.STAND_IN_S - 1.0
        _clear_mem(CID)
        md._mem[(self.k, "places")] = (_layer(ROWS_B), {}, 0)              # (... then the real layer is read)
        f2 = revisit.thread_faults()
        again = md.places_slim(self.key)
        self.assertIsNot(again, slim)
        self.assertNotIn("_bnge_fallback", again.__dict__)
        self.assertEqual(revisit.thread_faults(), f2)

    def test_places_slim_stale_full_stand_in_not_used(self):
        md = _md()
        # a stale stand-in full layer in memory is not slimmed: the layer is decoded again (as layer_unkept)
        md._mem[(self.k, "places")] = (_layer(ROWS_A, fallback=time.monotonic() - mapdata.STAND_IN_S - 1.0), {}, 0)
        real = _layer(ROWS_B)
        md._decoded_layer = lambda *a, **k: ((real, {}, 0), False, 0.0)
        slim = md.places_slim(self.key)
        self.assertNotIn("_bnge_fallback", slim.__dict__)
        self.assertEqual(list(slim.ids), ["plb-ev", "plb-ev2", "plb-gas"])

    def test_places_slim_real_layer_unchanged(self):
        # clean run guard: no fault, kept, the same object on a hit, the findings of slim_places
        md = _md()
        full = _layer(ROWS_B)
        md._mem[(self.k, "places")] = (full, {}, 0)
        f0 = _faults()
        slim = md.places_slim(self.key)
        self.assertIs(md.places_slim(self.key), slim)
        self.assertEqual(_faults(), f0)
        self.assertNotIn("_bnge_fallback", slim.__dict__)
        self.assertIn(self.k, md._slim)
        self.assertEqual([x[0] for x in slim.__dict__["_ev_candidates"]], [0, 1])


if __name__ == "__main__":
    unittest.main()
