"""tq420 S0, instrumentation only (~/bnge-aiops/handoffs/tq420/FINAL.md S0): earthd.Server.plan_first says which gate
kept a teleport's first block's cells in the block's process, once a call, and how many it handed out; the opt-in job
trace (BNGE_JOBTRACE) books a job's genuine plan-claim waits as its "plan_wait": the elapsed time the job's threads
waited for another process's cell plans, overlapping waits counted once. Nothing here changes what is built."""
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tests"))

import blockworker  # noqa: E402
import jobtrace  # noqa: E402
import runtimeprofiler  # noqa: E402
import xproc  # noqa: E402

PLAN_LOCK = "/c/plans/run-1/r10/abc9/14_1_2.npz.lock"
DEM_LOCK = "/c/dem/14/1/2.tif.lock"
PLAN_CLAIM = {"trace": "plan"}     # (plancache.claim's tag for xproc.once)


class Pool:
    def __init__(self, workers):
        self.workers, self.jobs = workers, []

    def submit(self, fn, *args):
        self.jobs.append((fn, args))
        return mock.Mock()


class FirstFanoutGateLogTest(unittest.TestCase):
    """plan_first: one log line a call naming the gate (it returned 0 silently before), its integer return as it was."""

    def setUp(self):
        import plancache
        self.dir = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        import earthd
        for p in (mock.patch.dict(os.environ, {plancache.RUN_ENV: "test"}),
                  mock.patch.object(earthd, "FIRST_FANOUT", True)):     # (whatever BNE_FIRST_FANOUT the run has)
            p.start()
            self.addCleanup(p.stop)
        self.keys = [(14, 1, 1), (14, 2, 1), (14, 1, 2), (14, 2, 2)]
        self.anchor = SimpleNamespace(id=5, lat=39.28, lon=-76.6)

    def server(self, pools=None, road=None, grading=True):
        req, pre = Pool(1), Pool(2)
        return SimpleNamespace(grading=grading, block_pools=pools if pools is not None else [(req, None), (pre, None)],
                               road_pool=road if road is not None else Pool(2), out_dir=self.dir,
                               layout=SimpleNamespace(block=1024))

    def lines(self, s, cpus=16, sharing=False):
        import earthd
        with mock.patch.object(blockworker, "first_cells", return_value=self.keys), \
                mock.patch.object(earthd, "server_threads", return_value=cpus), \
                mock.patch.object(earthd, "sharing_machine", return_value=sharing), \
                self.assertLogs("earthd", logging.INFO) as cm:
            n = earthd.Server.plan_first(s, self.anchor, 0.0, 0.0)
        mine = [r.getMessage() for r in cm.records if r.name == "earthd" and "first block" in r.getMessage()]
        return n, mine

    def test_plan_first_closed_gate_logs_reason_once(self):
        import earthd
        import plancache
        for reason, kw in (("sharing_off", dict()), ("few_cpus", dict(cpus=6, sharing=True))):
            n, mine = self.lines(self.server(), **kw)
            self.assertEqual(n, 0, reason)
            self.assertEqual(len(mine), 1, f"{reason}: one line a call, {mine}")
            self.assertIn("anchor 5", mine[0])
            self.assertIn(f"gate {reason}", mine[0])
        n, mine = self.lines(self.server(grading=False), sharing=True)
        self.assertEqual((n, len(mine)), (0, 1))
        self.assertIn("gate no_grading", mine[0])
        s = self.server(pools=[])
        s.road_pool = None
        n, mine = self.lines(s, sharing=True)
        self.assertEqual((n, len(mine)), (0, 1))
        self.assertIn("gate no_lanes", mine[0])
        with mock.patch.object(earthd, "FIRST_FANOUT", False):
            n, mine = self.lines(self.server(), sharing=True)
        self.assertEqual((n, len(mine)), (0, 1))
        self.assertIn("gate switch_off", mine[0])
        with mock.patch.dict(os.environ):
            os.environ.pop(plancache.RUN_ENV, None)
            n, mine = self.lines(self.server(), sharing=True)
        self.assertEqual((n, len(mine)), (0, 1))
        self.assertIn("gate no_run", mine[0])

    def test_plan_first_open_gate_logs_submitted(self):
        """The open gate: the count it returns as before (cells it tried), and the submissions that went through."""
        pre, road = Pool(2), Pool(4)
        n, mine = self.lines(self.server(pools=[(Pool(1), None), (pre, None)], road=road), sharing=True)
        self.assertEqual(n, 4)
        self.assertEqual(len(mine), 1)
        self.assertIn("4 of 4 attempted, 4 handed to worker processes", mine[0])
        self.assertIn("gate open", mine[0])

        class Refusing(Pool):
            def submit(self, fn, *args):
                raise RuntimeError("shut down")
        n, mine = self.lines(self.server(pools=[(Pool(1), None), (Refusing(2), None)], road=Pool(4)), sharing=True)
        self.assertEqual(n, 4, "the integer return counts the cells tried, as before")
        self.assertIn("4 of 4 attempted, 2 handed to worker processes", mine[0])


class _Clock:
    """A monotonic clock the test moves (the waits' intervals exact, whatever the shared machine's load)."""

    def __init__(self):
        self._tl = threading.local()

    @property
    def t(self):            # (each thread its own reading: waits of two threads at once keep their own times)
        return getattr(self._tl, "t", 0.0)

    @t.setter
    def t(self, v):
        self._tl.t = v

    def __call__(self):
        return self.t


class PlanWaitTest(unittest.TestCase):
    """The job record's plan_wait / plan_waits, with the native trace calls captured (no native module needed)."""

    def setUp(self):
        self.recs = []
        self.clock = _Clock()
        ef = SimpleNamespace(jobtrace_frame_begin=lambda: 1,
                             jobtrace_frame_end=lambda tok, ev, f: self.recs.append(dict(f, ev=ev)),
                             jobtrace_wait=lambda kind, s: None,
                             jobtrace_emit=lambda ev, f: None,
                             jobtrace_key=lambda a: "k")
        fake_time = SimpleNamespace(monotonic=self.clock, thread_time=time.thread_time, perf_counter=time.perf_counter,
                                    time=time.time, sleep=time.sleep)
        for p in (mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", ef),
                  mock.patch.object(jobtrace, "time", fake_time)):
            p.start()
            self.addCleanup(p.stop)

    def wait(self, lock, t0, t1, result=("plans", False), tag=True, during=None):
        """A traced wait (xproc.once past its first look) from t0 to t1 on the test clock; tag: plancache.claim's
        (a cell plan claim); during: called inside the wait."""
        self.clock.t = t0

        def wait_fn(lock, *a):
            if a[3] is not None:
                a[3]()          # (as xproc._once_wait: on_wait once a take failed, another holder waited for)
            if during is not None:
                during()
            self.clock.t = t1
            return result
        return jobtrace.once_wait(wait_fn, lock, lambda: None, 90.0, "demand", None, None, None, False,
                                  **(PLAN_CLAIM if tag else {}))

    def job(self, fn):
        jobtrace.job(fn, (14, "tile"), {})
        jobs = [r for r in self.recs if r["ev"] == "job"]
        self.assertEqual(len(jobs), 1)
        return jobs[0]

    def test_plan_wait_mark_on_real_claim_wait(self):
        rec = self.job(lambda *a: self.wait(PLAN_LOCK, 100.0, 141.5))
        self.assertAlmostEqual(rec["plan_wait"], 41.5)
        self.assertEqual(rec["plan_waits"], 1)

    def test_plan_wait_zero_on_cache_hit(self):
        """A plan in the cache: xproc.once returns at its first look, no wait, nothing booked."""
        def fn(*a):
            with mock.patch.object(jobtrace, "once_wait", side_effect=AssertionError("a hit never waits")):
                self.assertEqual(xproc.once(PLAN_LOCK, lambda: "plans", 90.0), ("plans", False))
            self.wait(PLAN_LOCK, 5.0, 5.0, result=(None, True))     # (claimed at once: this process plans it)
        rec = self.job(fn)
        self.assertEqual((rec["plan_wait"], rec["plan_waits"]), (0.0, 0))

    def test_overlapping_waits_counted_as_elapsed(self):
        """The job's thread and a planning thread it started wait at once: their union, not their sum. A thread
        serving no job (roads ahead) and a DEM tile's wait are not the job's plan waits."""
        def other():
            self.wait(PLAN_LOCK, 20.0, 30.0)

        both = threading.Barrier(2, timeout=30)     # (the parent's and the child's waits in progress at once)

        def fn(*a):
            with runtimeprofiler.ThreadPoolExecutor(1, thread_name_prefix="plans") as ex:
                fut = ex.submit(self.wait, PLAN_LOCK, 5.0, 12.0, during=both.wait)
                self.wait(PLAN_LOCK, 0.0, 10.0, during=both.wait)
                fut.result()
            t = threading.Thread(target=other)     # (no job's: not carried)
            t.start()
            t.join()
            self.wait(DEM_LOCK, 40.0, 50.0, tag=False)     # (not a plan claim)
        rec = self.job(fn)
        self.assertAlmostEqual(rec["plan_wait"], 12.0)
        self.assertEqual(rec["plan_waits"], 2)

    def lockpath(self, *parts):
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        p = os.path.join(d, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def claim(self, lock, ready, take=None):
        """xproc.once as plancache.claim calls it (the real _once_wait), on the test clock from 100 s."""
        self.clock.t = 100.0
        if take is None:
            return xproc.once(lock, ready, 90.0, **PLAN_CLAIM)
        with mock.patch.object(xproc, "_take", side_effect=take):     # (once's polls: the lock already mapped)
            return xproc.once(lock, ready, 90.0, **PLAN_CLAIM)

    def test_uncontended_claim_slow_lookup_is_no_wait(self):
        """Codex S0 P2-1: the lock taken at once, then a slow read of the plans another process wrote meanwhile: no
        wait for another planner, nothing booked."""
        lock = self.lockpath("plans", "run-1", "r10", "abc9", "14_1_2.npz.lock")
        looks = [0]

        def ready():
            looks[0] += 1
            if looks[0] == 1:
                return None             # (the first look: not there)
            self.clock.t += 5.0         # (a 5 s read once the lock is ours)
            return "plans"
        rec = self.job(lambda *a: self.assertEqual(self.claim(lock, ready), ("plans", False)))
        self.assertEqual((rec["plan_wait"], rec["plan_waits"]), (0.0, 0))

    def test_slow_first_take_is_no_wait(self):
        """Codex S0 round 2 P2: the lock taken at the first try, slowly (0.2 s), no other planner seen: nothing booked."""
        lock = self.lockpath("plans", "run-1", "r10", "abc9", "14_1_2.npz.lock")

        def take(lock, kind):
            self.clock.t += 0.2
            return True
        rec = self.job(lambda *a: self.assertEqual(self.claim(lock, lambda: None, take), (None, True)))
        self.assertEqual((rec["plan_wait"], rec["plan_waits"]), (0.0, 0))

    def test_contended_claim_counts_until_the_lock(self):
        """A claim blocked 30 s behind another planner, then a 5 s read: 30 s booked, the read not."""
        lock = self.lockpath("plans", "run-1", "r10", "abc9", "14_1_2.npz.lock")
        st = {"takes": [False, False, True], "ours": False}

        def take(lock, kind):
            ok = st["takes"].pop(0)
            if ok:
                st["ours"] = True
            else:
                self.clock.t += 15.0    # (another process holds it)
            return ok

        def ready():
            if not st["ours"]:
                return None
            self.clock.t += 5.0
            return "plans"
        rec = self.job(lambda *a: self.claim(lock, ready, take))
        self.assertAlmostEqual(rec["plan_wait"], 30.0)
        self.assertEqual(rec["plan_waits"], 1)

    def test_dem_wait_under_a_plans_named_cache_is_no_plan_wait(self):
        """Codex S0 P2-2: a cache root named "plans" does not make a DEM tile's download wait a plan claim's."""
        lock = self.lockpath("plans", "dem", "locks", "14_1_2.lock")
        self.clock.t = 0.0
        rec = self.job(lambda *a: self.wait(lock, 0.0, 10.0, tag=False))
        self.assertEqual((rec["plan_wait"], rec["plan_waits"]), (0.0, 0))

    def test_plan_ahead_thread_is_the_jobs(self):
        """blockworker.plan_ahead's thread plans the job's block's cells: its waits are the job's."""
        class G:
            def prepare(g, la, lo):
                self.wait(PLAN_LOCK, 3.0, 7.0)
        frame = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (x, y, z))

        def fn(*a):
            blockworker.plan_ahead(G(), frame, 0.0, 0.0, 10.0).join()
        rec = self.job(fn)
        self.assertAlmostEqual(rec["plan_wait"], 4.0)


class UntracedTest(unittest.TestCase):
    def test_untraced_pools_carry_nothing(self):
        """BNGE_JOBTRACE unset: a pool's task is not wrapped for the trace and no thread is told its job."""
        if os.environ.get("BNGE_JOBTRACE"):
            self.skipTest("the test run itself is traced")
        self.assertFalse(jobtrace.ON)
        with mock.patch.object(jobtrace, "carry", side_effect=AssertionError("traced work while off"), create=True):
            with runtimeprofiler.ThreadPoolExecutor(1, thread_name_prefix="plans") as ex:
                self.assertEqual(ex.submit(lambda: 3).result(), 3)
            blockworker.plan_ahead(SimpleNamespace(prepare=lambda la, lo: None),
                                   SimpleNamespace(enu_to_geodetic=lambda x, y, z: (x, y, z)), 0.0, 0.0, 1.0).join()


if __name__ == "__main__":
    unittest.main()
