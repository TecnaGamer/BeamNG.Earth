"""tq411 S3 (~/bnge-aiops/handoffs/tq411/span-investigation.md): the grade-separation span memos (gradesep.hook's
per-layer memo and gradesep._spans_kept's shared roads._FACTS_MEM entry, both on by default: BNE_GRADESEP "tunnels")
keep spans made short of something, and hand them out later with no fault. _spans_kept keeps an entry when the
CALLER THREAD's count (revisit.thread_faults) did not move, but a stand-in neighbour (mapdata.py's
revisit.fault(here=True)) and a stand-in DEM tile are said in the POOL threads that read them (gradesep._neighbours,
Dem.tiles): their faults reach the caller's scopes (revisit.task / bind) and never its thread count. The cell's own
stand-in layer (_bnge_fallback) shares the whole layer's cell id, so its spans (row numbers of another layer) are
kept under the whole layer's key too.

The expectedFailure tests are the repro on origin/dev 2d04dce66 (no fix here): each fails because a short making is
kept and served clean. The plain tests are guards that pass today and must pass after the fix: a clean making is
kept once and reused without reading its neighbours again, with the same bytes."""
import hashlib
import os
import sys
import unittest
from types import SimpleNamespace

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import revisit  # noqa: E402
import roads  # noqa: E402
from runtimeprofiler import ThreadPoolExecutor  # noqa: E402
from test_admit import GOLDEN_WHOLE, Base, Md, hooked, mem_key, own_layer  # noqa: E402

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

    @unittest.expectedFailure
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

    @unittest.expectedFailure
    def test_standin_dem_spans_not_kept(self):
        """tq411 S3: a stand-in DEM tile read in Dem's pool: the caller's thread count misses it too."""
        md = short_dem(Md(standin=False))
        with revisit.scope() as b:
            spans_of(hooked(md))
        self.assertGreater(b.n, 0, "the making's scope saw the DEM's stand-in")
        self.assertNotIn(mem_key(), roads._FACTS_MEM, "a short making is not kept in the shared memo")

    @unittest.expectedFailure
    def test_layer_memo_hit_says_the_fault_again(self):
        """tq411 S3: gradesep.hook's per-layer memo hands the short spans to the next asker with no fault."""
        a = hooked(Md(standin=True))
        with revisit.scope():
            spans_of(a)
        with revisit.scope() as b2:
            spans_of(a)
        self.assertGreater(b2.n, 0, "the second asker of the same layer is short too")

    @unittest.expectedFailure
    def test_standin_neighbour_spans_publish_no_cell_facts(self):
        """tq411 S3 -> roads._cell_ranges: its keep test is a thread count as well, so the facts made on the stand-in
        neighbour's spans are written to disk (cellfacts, FACTS_FORMAT, read by every later process as complete)."""
        a = hooked(Md(standin=True))
        self.publish(a)
        self.assertIsNone(self.stored(a)[1], "no cell facts persisted from a short making")

    @unittest.expectedFailure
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


if __name__ == "__main__":
    unittest.main()
