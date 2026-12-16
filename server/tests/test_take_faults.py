"""tq456 slice B (tq451 adjudication F0): a pool task's faults (revisit.task / bind) reach the TAKING thread's own counts
(revisit.thread_faults) in revisit.take, not only its open scopes (lidar rule faults stay the scopes' only: a
neighbour's lidar rule is no input of the taker's making, tq411 D1, test_admit's lidar-rule neighbour). The keep tests of the facts
and memos (roads._cell_ranges, _road_specs_kept, _cell_memo, mapdata's decode, roadz, grading) compare the thread's
count before and after a making; a neighbour or DEM stand-in said in a pool thread (gradesep._neighbours, Dem.tiles,
MapData's pool) reached the caller's scopes only, so a making read short in a pool was kept as clean wherever no carry
was written for it (only roads._level_ranges_many's tq440 carry had one).

TakeReachesTheThread's tests (and the pins' thread-count lines) failed on dev f0f09aa04: the thread's count did not
move. The others pin what must not change: a clean take moves nothing; tq433's scope(local=True) orphan accounting;
the tq440 carry in _level_ranges_many is kept (a pool fault counts twice in the scopes, so the carry still computes a
remainder: the thread's final count there is dev's); and on a clean fixture the real keep tests decide the same, with
the same stored keys and bytes, under dev's take and this one."""
import hashlib
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import revisit  # noqa: E402
import roads  # noqa: E402
from runtimeprofiler import ThreadPoolExecutor  # noqa: E402
from test_admit import GOLDEN_WHOLE, Base, Md, hooked  # noqa: E402

_POOL = ThreadPoolExecutor(2, thread_name_prefix="test-take")


def dev_take(own):
    """revisit.take as dev f0f09aa04 has it (the scopes only), for the A/B guards."""
    if not (own.n or own.lidar or own.until is not None):
        return
    st = getattr(revisit._tl, "stack", None)
    if not st:
        return
    for b in st:
        if b is own:
            continue
        b.n += own.n
        b.lidar += own.lidar
        b.until = revisit._min_until(b.until, own.until)
        if b.sites is not None and own.sites:
            for k, v in own.sites.items():
                b.sites[k] = b.sites.get(k, 0) + v


def counts():
    return revisit.thread_faults(), revisit.thread_lidar_faults()


def faulting(lidar=False, raise_after=False):
    def job():
        revisit.fault(lidar=lidar, here=True)       # (mapdata.py / Dem._partial: said in the pool thread)
        if raise_after:
            raise ValueError("read failed")
        return 1
    return job


class TakeReachesTheThread(unittest.TestCase):
    """T3: a pool task that faults, taken by a thread, moves that thread's thread_faults()."""

    def test_pool_fault_moves_the_taking_threads_count_in_a_scope(self):
        t0 = counts()
        with revisit.scope() as b:
            _POOL.submit(faulting()).result()
        self.assertEqual(counts(), (t0[0] + 1, t0[1]), "the taking thread's count moved, once")
        # (the scope's count as dev's: the task ran in the submitter's scopes (revisit.task) and take adds its own
        # record again: twice, unchanged by F0, which touches only the thread's count)
        self.assertEqual((b.n, b.lidar), (2, 0), "its scope's, as dev's")

    def test_pool_fault_moves_the_count_with_no_scope_open(self):
        t0 = counts()
        _POOL.submit(faulting()).result()
        self.assertEqual(counts(), (t0[0] + 1, t0[1]))

    def test_pool_lidar_fault_stays_the_scopes(self):
        """A lidar rule fault in a pool task: the scopes' (as dev), not the thread's lidar count (tq411 D1)."""
        t0 = counts()
        with revisit.scope() as b:
            _POOL.submit(faulting(lidar=True)).result()
        self.assertEqual(counts(), t0)
        self.assertEqual((b.n, b.lidar), (0, 2), "its scope's, as dev's")

    def test_a_raised_result_moves_it_too(self):
        t0 = counts()
        fut = _POOL.submit(faulting(raise_after=True))
        with self.assertRaises(ValueError):
            fut.result()
        self.assertEqual(counts()[0], t0[0] + 1)
        self.assertIsInstance(_POOL.submit(faulting(raise_after=True)).exception(), ValueError)
        self.assertEqual(counts()[0], t0[0] + 2, "exception() takes it as result() does")

    def test_a_keep_test_around_a_pool_read_says_short(self):
        """The keep tests' form (roads._cell_memo, _road_specs_kept): f0 = thread_faults(); make(); kept if equal."""
        f0 = revisit.thread_faults()
        _POOL.submit(faulting()).result()
        self.assertNotEqual(revisit.thread_faults(), f0, "a making that took a short pool result is not kept")


class CleanTakeMovesNothing(unittest.TestCase):
    def test_clean_takes_leave_the_counts_and_scopes(self):
        t0, o0 = counts(), revisit._orphans[0]
        with revisit.scope() as b:
            for _ in range(20):
                self.assertEqual(_POOL.submit(lambda: 7).result(), 7)
            for fut in [_POOL.submit(lambda: 1) for _ in range(20)]:
                fut.exception()
        self.assertEqual(counts(), t0, "no fault, no count")
        self.assertEqual((b.n, b.lidar, b.until), (0, 0, None))
        self.assertTrue(revisit.saveable(b))
        self.assertEqual(revisit._orphans[0], o0)
        for _ in range(5):
            _POOL.submit(lambda: 1).result()     # (no scope open)
        self.assertEqual(counts(), t0)

    def test_expiry_only_moves_no_count(self):
        """A task whose only record is an expiry (revisit.expires in its scope): the scopes take the time, no count."""
        t0 = counts()
        with revisit.scope() as b:
            fn, own = revisit.task(lambda: revisit.expires(4102444800.0))
            revisit.bind(_POOL.submit(fn), own).result()
        self.assertEqual(counts(), t0)
        self.assertEqual((b.n, b.until), (0, 4102444800.0))


class AccountingPinned(unittest.TestCase):
    def test_local_scope_orphan_unchanged(self):
        """tq433: in a thread with only a memo's own scope (scope(local=True)), a fault() is still the process's (an
        orphan) and counted once in the local scope; a pool task's fault under it is not an orphan (its task scope
        covers it), counted once in the local scope and now once in the thread."""
        o0, t0 = revisit._orphans[0], counts()
        with revisit.scope(local=True) as rd:
            revisit.fault()
        self.assertEqual(revisit._orphans[0], o0 + 1, "the process's, as before")
        self.assertEqual(rd.n, 1)
        self.assertEqual(counts()[0], t0[0] + 1)
        o1 = revisit._orphans[0]
        with revisit.scope(local=True) as rd2:
            _POOL.submit(lambda: revisit.fault()).result()
        self.assertEqual(revisit._orphans[0], o1, "a pool task's fault: covered by its task scope, no orphan")
        self.assertEqual(rd2.n, 2, "the local scope's, as dev's (the task's carried scope and take)")
        self.assertEqual(counts()[0], t0[0] + 2, "the taking thread's, once")

    def test_taken_record_moves_the_thread_too(self):
        """revisit.taken (rule K: a record handed across a scope) goes through take: its ordinary faults are this
        thread's count's too."""
        t0 = counts()
        with revisit.scope() as b:
            got = revisit.taken((2, 1, None))
        self.assertFalse(got.complete)
        self.assertEqual((b.n, b.lidar), (2, 1))
        self.assertEqual(counts(), (t0[0] + 2, t0[1]))
        t1 = counts()
        self.assertTrue(revisit.taken((0, 0, None)).complete)
        self.assertEqual(counts(), t1, "a whole record moves nothing")


class CarryPinned(Base):
    """tq440 A's carry in roads._level_ranges_many (p = its local scope's faults minus the thread's count's move) is
    kept. A pool task's fault counts twice in the scopes (the carried scope in the pool thread, then take), once in the
    thread's count with F0 (none on dev), so the carry computes the rest: p is smaller than dev's and the thread's
    final count is dev's. Pinned: the same final thread count as dev, the scope short either way (its count no higher
than dev's: the carry adds less to it), clean moves none."""

    def carries_from_level_ranges_many(self, md, take):
        calls = []
        real = revisit.carry

        def spy(n, lidar=0):
            if sys._getframe(1).f_code.co_name == "_level_ranges_many":
                calls.append((n, lidar))
            return real(n, lidar)
        self.fresh_cache()
        a = hooked(md)
        t0 = revisit.thread_faults()
        with mock.patch.object(revisit, "carry", spy), mock.patch.object(revisit, "take", take), \
                revisit.scope() as b:
            roads.raw_level_ranges(a, 0)
        return calls, revisit.thread_faults() - t0, (b.n, b.lidar)

    def test_standin_neighbour_same_counts_as_dev(self):
        d_calls, d_moved, d_scope = self.carries_from_level_ranges_many(Md(standin=True), dev_take)
        calls, moved, scope = self.carries_from_level_ranges_many(Md(standin=True), revisit.take)
        self.assertGreater(moved, 0, "the caller's thread count moved (the stand-in read in gradesep's pool)")
        self.assertEqual(moved, d_moved, "the thread's final count: dev's")
        self.assertGreater(scope[0], 0, "the scope short, as on dev (its count may be lower: the carry adds less)")
        self.assertLessEqual(scope[0], d_scope[0])
        self.counts_seen = (d_calls, d_moved, d_scope, calls, moved, scope)
        self.assertTrue(d_calls, "dev's carry fired")
        self.assertLess(sum(n for n, _ in calls), sum(n for n, _ in d_calls), "the carry computes less now")

    def test_clean_no_carry_no_count(self):
        for take in (dev_take, revisit.take):
            calls, moved, scope = self.carries_from_level_ranges_many(Md(standin=False), take)
            self.assertEqual((calls, moved, scope), ([], 0, (0, 0)))


class CleanKeepDecisionsAB(Base):
    """Coordinator's guard: on a clean fixture (a whole neighbour read in gradesep's pool, a flat DEM) the real keep
    tests (_cell_ranges' cellfacts + _FACTS_MEM, _road_specs_kept, _cell_memo's bridge / tunnel specs and lane flow,
    the build scope's saveable) decide the same under dev's take and this one: same stored keys and bytes, same memo
    keys, no count moved."""

    def run_all(self, take, standin=False):
        self.fresh_cache()
        md = Md(standin=standin)
        a = hooked(md)
        stores = []
        real_store = revisit.store

        def store(cache_dir, kind, k, blobs, *x, **kw):
            stores.append((kind, k, sorted((n, hashlib.sha256(b).hexdigest()) for n, b in blobs.items())))
            return real_store(cache_dir, kind, k, blobs, *x, **kw)
        with mock.patch.object(revisit, "take", take), mock.patch.object(revisit, "store", store):
            t0 = counts()
            with revisit.scope() as b:
                ranges = self.publish(a)
                specs = roads.road_specs(a)
                bspecs = roads.bridge_specs(a)
                tspecs = roads.tunnel_specs(a)
                flow = roads.lane_flow(a)
            moved = tuple(x - y for x, y in zip(counts(), t0))
        mem = sorted(repr(k) for k in roads._FACTS_MEM)
        memo = sorted(k for k in a.__dict__ if isinstance(k, str))
        return dict(ranges=ranges, specs=specs, bspecs=bspecs, tspecs=tspecs, flow=flow, moved=moved,
                    saveable=revisit.saveable(b), scope=(b.n, b.lidar), stored=self.stored(a), stores=stores,
                    mem=mem, memo=memo)

    def test_clean_fixture_same_decisions_and_bytes(self):
        old = self.run_all(dev_take)
        new = self.run_all(revisit.take)
        self.assertEqual(new["moved"], (0, 0), "no count moved on a clean making")
        self.assertTrue(new["saveable"])
        self.assertIsNotNone(new["stored"][1], "the clean facts are stored")
        self.assertEqual(hashlib.sha256(new["stored"][1]).hexdigest(), GOLDEN_WHOLE, "dev's bytes")
        self.assertTrue(new["stores"], "the keep tests stored something")
        for k in old:
            self.assertEqual(new[k], old[k], k)

    def test_standin_fixture_keeps_no_more_than_dev(self):
        """Where a fault is real (a stand-in neighbour in the pool): nothing kept that dev did not keep, and the
        making's thread count moved."""
        old = self.run_all(dev_take, standin=True)
        new = self.run_all(revisit.take, standin=True)
        self.assertGreater(new["moved"][0], 0)
        self.assertFalse(new["saveable"])
        self.assertIsNone(new["stored"][1])
        self.assertLessEqual(set(new["mem"]), set(old["mem"]))
        self.assertLessEqual(set(new["memo"]), set(old["memo"]))
        self.assertLessEqual({repr(x) for x in new["stores"]}, {repr(x) for x in old["stores"]})
        self.report = (old, new)


if __name__ == "__main__":
    unittest.main()
