"""tq411 S3 (~/bnge-aiops/handoffs/tq411/span-investigation.md): the grade-separation span memos (gradesep.hook's
per-layer memo and gradesep._spans_kept's shared roads._FACTS_MEM entry, both on by default: BNE_GRADESEP "tunnels")
keep spans made short of something, and hand them out later with no fault. _spans_kept keeps an entry when the
CALLER THREAD's count (revisit.thread_faults) did not move, but a stand-in neighbour (mapdata.py's
revisit.fault(here=True)) and a stand-in DEM tile are said in the POOL threads that read them (gradesep._neighbours,
Dem.tiles): their faults reach the caller's scopes (revisit.task / bind) and never its thread count. The cell's own
stand-in layer (_bnge_fallback) shares the whole layer's cell id, so its spans (row numbers of another layer) are
kept under the whole layer's key too.

ShortMakingNotKept's first five tests were the repro on origin/dev 2d04dce66 (expectedFailure there): each failed
because a short making was kept and served clean; tq440 A (gradesep._spans_kept's own scope, the hook memo's record,
roads._level_ranges_many's carry, _gradesep_many's stand-in fault) makes them pass. FarSpans: the far spans' cases
tq440 A closes (each failed on dev 75c56c129) and its guards. The guards pass before and after: a clean making is
kept once and reused without reading its neighbours again, with the same bytes."""
import hashlib
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import gradesep  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import racedig  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
from runtimeprofiler import ThreadPoolExecutor  # noqa: E402
from test_admit import EAST, GOLDEN_WHOLE, KEY, Base, Md, hooked, mem_key, own_layer  # noqa: E402
from test_roads import LON, M_LON, features  # noqa: E402

_POOL = ThreadPoolExecutor(2, thread_name_prefix="test-gs-dem")


def spans_of(f):
    """f's spans through its cell's hook (the call roads.level_ranges makes)."""
    return f.__dict__["_bnge_gradesep"](f)


def short_dem(md):
    """md's DEM made to read a stand-in tile in a pool task (dem.py: Dem.tiles' load in its pool, its fault there,
    revisit.fault(here=True) in Dem._partial): the caller takes the result as Dem.tiles does."""
    def sample(la, lo, z):
        def load():
            revisit.fault(here=True)
            return np.zeros(np.shape(la))
        return _POOL.submit(load).result()
    md.dem = SimpleNamespace(sample=sample)
    return md


class ShortMakingNotKept(Base):
    def whole_spans(self):
        """The spans a fresh process makes with the whole neighbour (its own memo, cleared after)."""
        roads._FACTS_MEM.clear()
        got = spans_of(hooked(Md(standin=False)))
        roads._FACTS_MEM.clear()
        return got

    def test_standin_neighbour_spans_not_kept_and_recovered_cell_reads_it_again(self):
        """tq411 S3: a stand-in neighbour's fault is said in gradesep's pool thread; _spans_kept keeps the entry."""
        whole = self.whole_spans()
        md = Md(standin=True)
        with revisit.scope() as b:
            short = spans_of(hooked(md))
        self.assertGreater(b.n, 0, "the making's scope saw the stand-in (revisit.task carried it)")
        self.assertNotEqual(short, whole, "the fixture: the stand-in changes the spans")
        self.assertNotIn(mem_key(), roads._FACTS_MEM, "a short making is not kept in the shared memo")
        md.standin = False                  # (the neighbour recovers)
        asked = len(md.asked)
        again = spans_of(hooked(md))
        self.assertGreater(len(md.asked), asked, "a fresh copy of the layer reads its neighbours again")
        self.assertEqual(again, whole, "and makes the whole spans")

    def test_standin_dem_spans_not_kept(self):
        """tq411 S3: a stand-in DEM tile read in Dem's pool: the caller's thread count misses it too."""
        md = short_dem(Md(standin=False))
        with revisit.scope() as b:
            spans_of(hooked(md))
        self.assertGreater(b.n, 0, "the making's scope saw the DEM's stand-in")
        self.assertNotIn(mem_key(), roads._FACTS_MEM, "a short making is not kept in the shared memo")

    def test_layer_memo_hit_says_the_fault_again(self):
        """tq411 S3: gradesep.hook's per-layer memo hands the short spans to the next asker with no fault."""
        a = hooked(Md(standin=True))
        with revisit.scope():
            spans_of(a)
        with revisit.scope() as b2:
            spans_of(a)
        self.assertGreater(b2.n, 0, "the second asker of the same layer is short too")

    def test_standin_neighbour_spans_publish_no_cell_facts(self):
        """tq411 S3 -> roads._cell_ranges: its keep test is a thread count as well, so the facts made on the stand-in
        neighbour's spans are written to disk (cellfacts, FACTS_FORMAT, read by every later process as complete)."""
        a = hooked(Md(standin=True))
        self.publish(a)
        self.assertIsNone(self.stored(a)[1], "no cell facts persisted from a short making")

    def test_own_standin_layer_spans_not_kept_under_the_whole_layers_key(self):
        """tq411 S3: the cell's own parquet stand-in (_bnge_fallback) has the whole layer's _bnge_cell; its spans (its
        own rows) are kept under that key and handed to the whole layer later."""
        whole = self.whole_spans()
        md = Md(standin=False)
        s = hooked(md)
        s.__dict__["_bnge_fallback"] = 1.0
        spans_of(s)
        self.assertNotIn(mem_key(), roads._FACTS_MEM, "a stand-in layer's spans are not kept under the cell's key")
        self.assertEqual(spans_of(hooked(md)), whole)

    # -- guards: pass on origin/dev and after the fix ------------------------------------------------------------
    def test_clean_making_kept_once_and_reused(self):
        md = Md(standin=False)
        t0 = revisit.thread_faults()
        with revisit.scope() as b:
            first = spans_of(hooked(md))
        self.assertEqual((b.n, b.lidar), (0, 0))
        self.assertTrue(revisit.saveable(b))
        self.assertEqual(revisit.thread_faults(), t0)
        self.assertIn(mem_key(), roads._FACTS_MEM, "a clean making is kept")
        asked = len(md.asked)
        with revisit.scope() as b2:
            again = spans_of(hooked(md))
        self.assertEqual(len(md.asked), asked, "a fresh copy of the layer reads no neighbour: the shared entry")
        self.assertIs(again, first)
        self.assertTrue(revisit.saveable(b2), "a clean entry's reuse is clean")

    def test_clean_cell_facts_bytes_unchanged(self):
        a = hooked(Md(standin=False))
        self.publish(a)
        self.assertEqual(hashlib.sha256(self.stored(a)[1]).hexdigest(), GOLDEN_WHOLE)

    def test_lidar_rule_neighbour_spans_kept(self):
        """Decision D1 of the investigation: a neighbour's lidar rule (mapdata.py's fault(lidar=True)) is no input of
        the spans (they read the map's tag ranges and the DEM), so it does not stop the keep; the outer scopes still
        have it, as today."""
        md = Md(standin=False, lidar_rule=True)
        with revisit.scope() as b:
            spans_of(hooked(md))
        self.assertGreater(b.lidar, 0)
        self.assertIn(mem_key(), roads._FACTS_MEM)

    def test_own_layer_whole_bypass_unchanged(self):
        """The hook-bypassed layer (no neighbours, no memo) is untouched by the span memos."""
        b = own_layer()
        self.publish(b)
        self.assertIsNotNone(self.stored(b)[1])


# -- tq440 A: the far spans (roads._gradesep_many: a road of this cell taking the spans its neighbours found for it) --
WEST = mapcells.CellKey(KEY.z, KEY.x - 1, KEY.y)
ECID = (str(EAST), "roads", "{}")
FCID = (str(KEY), "roads", "far")
# The clean far fixture's persisted facts.json (sha256) and its far spans, as dev 75c56c129 (+ tq440 P) makes them:
# A changes no clean byte.
GOLDEN_FAR = "576f42f6abd752c95c6c26d3a4f2d5bde68948b3f268d217940f487ea24bf482"
FAR_SPANS = {3: [(0.6, 0.62, "bridge")]}


def east_edge():
    return (KEY.bounds()[2] - LON) * M_LON


def reach_east():
    """A trunk at home in KEY, 300 m into EAST."""
    e = east_edge()
    return [(e - 300.0, 400.0), (e + 300.0, 400.0)]


def east_layer(ids, spans=None, standin=None, hook=None):
    """EAST's roads (rows ids), its span hook (spans by ITS rows, or hook), standin: its _bnge_fallback time."""
    f = features([[(5.0 * k, 600.0), (5.0 * k + 50.0, 600.0)] for k in range(len(ids))], ["trunk"] * len(ids),
                 ids=list(ids))
    f.__dict__["_bnge_cell"] = ECID
    f.__dict__["_bnge_gradesep"] = hook or (lambda g: {} if not gradesep.TUNNELS else dict(spans or {}))
    if standin is not None:
        f.__dict__["_bnge_fallback"] = standin
    return f


class FarMd:
    """MapData.cell as neighbours_hook asks it: EAST's roads layer `east` (a stand-in faults in the taking thread, as
    mapdata.py does; short: any layer handed out faults, a read short of something else), no layer elsewhere."""

    def __init__(self, east, short=False):
        self.east, self.short, self.asked = east, short, []

    def cell(self, key, layers=(), kind="demand"):
        self.asked.append(key)
        f = self.east if key == EAST else None
        if f is not None and (self.short or "_bnge_fallback" in f.__dict__):
            revisit.fault(here=True)
        return SimpleNamespace(layers={"roads": f})


def far_layer(md, lines=None, cid=FCID):
    f = features(lines or [reach_east()], ["trunk"] * len(lines or [0]), ids=["ca1"] if lines is None else None)
    f.__dict__.update(_bnge_cell=cid, _bnge_neighbours=gradesep.neighbours_hook(md, KEY))
    return f


def held(f, *names):
    """f's neighbours hook takes the cells named once (in a scope of its own): their layers held by its weak refs."""
    with revisit.scope():
        f.__dict__["_bnge_neighbours"](set(names))


class FarSpans(Base):
    def test_far_held_standin_without_road_id_faults_and_stores_no_facts(self):
        """L9: a HELD stand-in neighbour (its fault was its first taker's) lacking the road's id gives the road no span
        and, on dev, no fault: the real layer's span is missing and the facts are stored."""
        sb = east_layer(["nb_other"], standin=time.monotonic())
        md = FarMd(sb)
        f = far_layer(md)
        held(f, str(EAST))
        asked = len(md.asked)
        with revisit.scope() as b:
            self.publish(f)
        self.assertEqual(len(md.asked), asked, "the fixture: the held stand-in served, not read again")
        self.assertGreater(b.n, 0, "a stand-in in reach is short of the road's far spans")
        self.assertIsNone(self.stored(f)[1], "no cell facts persisted")
        self.assertNotIn(roads._ranges_mem_key(f.__dict__), roads._FACTS_MEM)

    def test_far_held_stale_standin_requested_is_read_again(self):
        """L8b: a held stand-in past STAND_IN_S is asked again when requested (else, with L9, refused forever)."""
        old = east_layer(["ca1"], {0: [(0.3, 0.4, "bridge")]}, standin=time.monotonic() - mapdata.STAND_IN_S - 1.0)
        md = FarMd(old)
        f = far_layer(md)
        held(f, str(EAST))
        md.east = east_layer(["nb_other", "ca1"], {1: [(0.6, 0.62, "bridge")]})      # (the source answers again)
        with revisit.scope() as b:
            got = roads._gradesep_many(f, [0])
        self.assertEqual(md.asked.count(EAST), 2, "the stale stand-in read again")
        self.assertEqual(got, {0: [(0.6, 0.62, "bridge")]})
        self.assertEqual(b.n, 0)
        self.assertIsNotNone(old)

    def test_far_standin_neighbour_with_road_id_uses_its_own_rows_and_faults(self):
        """The far SERIOUS direction: a stand-in EAST shares the real EAST's cell id; on dev its span hook hit the real
        layer's shared entry (spans by the REAL rows) and roads indexed it with the stand-in's row: another road's
        span on ca1."""
        real = {0: [(0.1, 0.2, "bridge")], 1: [(0.6, 0.62, "bridge")]}      # (real rows: nb_other 0, ca1 1)
        ekey = (ECID, "gradesep", gradesep.MODE, gradesep.VERSION, gradesep.ON, gradesep.TUNNELS, racedig.ON)
        md = FarMd(None)
        sb = east_layer(["ca1"], standin=time.monotonic(), hook=gradesep.hook(md, EAST))   # (ca1 its row 0)
        md.east = sb
        f = far_layer(md)
        with roads._FACTS_LOCK:
            roads._FACTS_MEM[ekey] = (real, None)
        with mock.patch.object(gradesep, "_spans", lambda m, k, feats: {0: [(0.3, 0.4, "bridge")]}):
            with revisit.scope() as b:
                got = roads._gradesep_many(f, [0])
        self.assertEqual(got, {0: [(0.3, 0.4, "bridge")]}, "the stand-in's own rows, never the real layer's row 0")
        self.assertGreater(b.n, 0)
        self.assertIs(roads._FACTS_MEM[ekey][0], real, "the real layer's entry untouched")

    def test_far_fresh_standin_pool_fault_blocks_cell_facts_and_plan_persist(self):
        """L2's carry: a neighbour read short in gradesep's pool (a stand-in, or short of something else) faults in
        that pool thread; its fault reaches the scopes (a plan's Build: not persisted) but on dev never the thread
        count _cell_ranges keeps by, so the cell facts went to disk."""
        for name, east, short in (("short read", east_layer(["ca1"], {0: [(0.6, 0.62, "bridge")]}), True),
                                  ("stand-in", east_layer(["ca1"], {0: [(0.6, 0.62, "bridge")]},
                                                          standin=time.monotonic()), False)):
            with self.subTest(name):
                self.fresh_cache()
                f = far_layer(FarMd(east, short))
                t0 = revisit.thread_faults()
                with revisit.scope() as b:
                    self.publish(f)
                self.assertFalse(b.complete, "the plan's Build is not kept")
                self.assertGreater(revisit.thread_faults(), t0, "the pool part carried to the thread")
                self.assertIsNone(self.stored(f)[1], "no cell facts on disk")
                self.assertNotIn(roads._ranges_mem_key(f.__dict__), roads._FACTS_MEM)

    def test_gradesep_off_reads_no_neighbour(self):
        """A0: with grade separation off every span hook is {}: no neighbour is read for the far spans."""
        gradesep.TUNNELS, gradesep.MODE = False, "off"
        md = FarMd(east_layer(["ca1"], {0: [(0.6, 0.62, "bridge")]}))
        f = far_layer(md)
        with revisit.scope() as b:
            self.assertEqual(roads._gradesep_many(f, [0]), {})
        self.assertEqual(md.asked, [])
        self.assertEqual(b.n, 0)

    def test_short_layer_memo_replayed_then_remade_after_FACTS_SHORT_S(self):
        """A6 (fails on dev: its memo never says the fault nor makes again): a short making is handed out with its
        fault within FACTS_SHORT_S, then made again."""
        md = Md(standin=True)
        a = hooked(md)
        with revisit.scope():
            spans_of(a)
        asked = len(md.asked)
        with revisit.scope() as b2:
            spans_of(a)
        self.assertGreater(b2.n, 0)
        self.assertEqual(len(md.asked), asked, "replayed, not made again")
        md.standin = False
        with mock.patch.object(roads, "FACTS_SHORT_S", 0.0):
            with revisit.scope() as b3:
                again = spans_of(a)
        self.assertGreater(len(md.asked), asked, "made again past its time")
        self.assertEqual(b3.n, 0)
        self.assertEqual(again, ShortMakingNotKept.whole_spans(self))

    # -- guards: pass on dev and after -------------------------------------------------------------------------------
    def test_held_unrequested_or_out_of_reach_standin_no_fault(self):
        sb = east_layer(["ca1"], standin=time.monotonic())
        md = FarMd(sb)
        f = far_layer(md, [[(0.0, 400.0), (-500.0, 400.0)]])       # (reaches WEST only)
        held(f, str(EAST))
        with revisit.scope() as b:
            got = roads._gradesep_many(f, [0])
        self.assertEqual((got, b.n), ({}, 0))
        self.assertEqual(md.asked.count(EAST), 1)

    def test_orphan_fault_elsewhere_keeps_span_making(self):
        """e1: another thread's process fault (no scope covers it) during a making is no fault of the spans."""
        md = Md(standin=False)

        def sample(la, lo, z):
            t = threading.Thread(target=revisit.fault)
            t.start()
            t.join()
            return np.zeros(np.shape(la))
        md.dem = SimpleNamespace(sample=sample)
        o0 = revisit._orphans[0]
        with revisit.scope() as b:
            spans_of(hooked(md))
        self.assertGreater(revisit._orphans[0], o0, "the fixture: the process's fault")
        self.assertEqual(b.n, 0)
        self.assertIn(mem_key(), roads._FACTS_MEM, "the making kept")

    def test_uncovered_thread_plain_fault_stays_process(self):
        """tq433: a span making's own scope in a thread no build covers holds back no plain fault of the process's."""
        md = Md(standin=False)

        def sample(la, lo, z):
            revisit.fault()
            return np.zeros(np.shape(la))
        md.dem = SimpleNamespace(sample=sample)
        o0, out = revisit._orphans[0], []
        t = threading.Thread(target=lambda: out.append(spans_of(hooked(md))))
        t.start()
        t.join()
        self.assertTrue(out)
        self.assertGreater(revisit._orphans[0], o0)
        self.assertNotIn(mem_key(), roads._FACTS_MEM)

    def test_clean_exact_facts_and_plans_with_own_and_far_spans(self):
        """Exact bytes (not test_bake_formats' tolerance) of a clean layer with its own spans and far spans."""
        md = Md(standin=False)
        east = east_layer(["nb_other", "ca1"], {0: [(0.1, 0.2, "bridge")], 1: [(0.6, 0.62, "bridge")]})
        lines = [[(-250.0, 0.0), (250.0, 0.0)], [(-100.0, -200.0), (-100.0, 200.0)], [(150.0, 50.0), (150.0, 250.0)],
                 reach_east()]
        f = features(lines, ["motorway", "secondary", "secondary", "trunk"],
                     flags=[(1, "is_tunnel", 0.45, 0.55), (2, "is_tunnel", 0.45, 0.55)],
                     ids=["id000", "id001", "id002", "ca1"])
        f.__dict__.update(_bnge_cell=CID_FAR_OWN, _bnge_gradesep=gradesep.hook(md, KEY),
                          _bnge_neighbours=gradesep.neighbours_hook(FarMd(east), KEY))
        t0 = revisit.thread_faults()
        with revisit.scope() as b:
            self.publish(f)
            far = roads._gradesep_many(f, list(range(len(f))))
        self.assertEqual((b.n, b.lidar), (0, 0))
        self.assertEqual(revisit.thread_faults(), t0)
        self.assertEqual(far, FAR_SPANS)
        self.assertEqual(hashlib.sha256(self.stored(f)[1]).hexdigest(), GOLDEN_FAR)


CID_FAR_OWN = (str(KEY), "roads", "{}")


if __name__ == "__main__":
    unittest.main()
