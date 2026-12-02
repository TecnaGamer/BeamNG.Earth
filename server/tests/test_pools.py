"""pools.py: a process pool whose worker died is made again (GitHub #76, #91)."""
import os
import sys
import unittest
import unittest.mock
from concurrent.futures.process import BrokenProcessPool

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pools  # noqa: E402

import multiprocessing  # noqa: E402

# The server's pools spawn their processes (earthd); forked here, a pool made again right after its worker was killed
# could fork while another thread held a lock, and the new worker never started: test_a_hung_worker_is_restarted hung
# the CI 600 s (2026-11-05, ubuntu-22.04, Python 3.12) in the final shutdown
SPAWN = multiprocessing.get_context("spawn")


class NameTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "process names: Linux /proc")
    def test_workers_are_named_after_their_pool(self):
        import pathlib
        p = pools.RespawningPool("far building", 1, mp_context=SPAWN)
        try:
            comm = p.submit(pathlib.Path.read_text, pathlib.Path("/proc/self/comm")).result(timeout=60).strip()
            self.assertEqual(comm, "bnge:farbuildin")       # (15 bytes at most)
        finally:
            p.shutdown()

    def test_the_initializer_still_runs(self):
        seen = []
        pools._named_init("test", seen.append, 7)
        self.assertEqual(seen, [7])


class RespawnTest(unittest.TestCase):
    def test_a_dead_worker_is_replaced(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            self.assertEqual(p.submit(abs, -3).result(), 3)
            with self.assertRaises(BrokenProcessPool):
                p.submit(os._exit, 1).result()      # the worker dies
            with self.assertLogs("earthd.pools", "WARNING"):
                self.assertEqual(p.submit(abs, -4).result(), 4)
            self.assertEqual(p.respawns, 1)
        finally:
            p.shutdown()

    def test_not_made_again_and_again(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            with unittest.mock.patch.object(pools, "RESPAWN_S", 3600.0):
                for _ in range(2):
                    try:
                        p.submit(os._exit, 1).result()
                    except BrokenProcessPool:
                        pass
                with self.assertRaises(BrokenProcessPool):
                    p.submit(abs, -1)
            self.assertEqual(p.respawns, 1)
        finally:
            p.shutdown()

    def test_a_hung_worker_is_restarted(self):
        """A worker that never answers (alive, so the pool is not broken) is killed by recycle(): the call in flight
        ends with BrokenProcessPool and the next one is served (a road tile hung for minutes, 1.7.0-beta)."""
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            hung = p.submit(time.sleep, 3600)
            time.sleep(0.5)                     # (it is running)
            with self.assertLogs("earthd.pools", "WARNING"):
                self.assertTrue(p.recycle("test"))
            with self.assertRaises(BrokenProcessPool):
                hung.result(timeout=30)
            self.assertEqual(p.submit(abs, -5).result(timeout=30), 5)
            self.assertFalse(p.recycle("again at once"))    # (at most every RESPAWN_S)
        finally:
            p.shutdown()

    def test_timeout_counted_from_its_start(self):
        """result_running: a job queued behind slow ones is not timed out for its wait (GitHub #663: road tiles in a
        backlog taken for hung workers), one that runs too long is."""
        import concurrent.futures
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            # (4 s behind them, more than its 2.5 s; a process pool marks a job running once it is in the worker's call
            # queue, one job ahead of where it runs: the margin covers that and a slow Windows runner's start,
            # CI 2026-11-03: 0.8 s jobs and a 1.5 s timeout failed there)
            slow = [p.submit(time.sleep, 1.0) for _ in range(4)]
            last = p.submit(abs, -7)
            self.assertEqual(pools.result_running(last, 2.5), 7)
            self.assertTrue(all(f.done() for f in slow))
            with self.assertRaises(concurrent.futures.TimeoutError):
                pools.result_running(p.submit(time.sleep, 3), 0.5)
        finally:
            p.shutdown()

    def test_low_jobs_wait_for_the_rest(self):
        """submit_low: handed over while a process is free of the other jobs, else one at a time beside them; the
        other jobs go first (trees geotiles after the road tiles, 2026-11-02)."""
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN)
        try:
            busy = [p.submit(time.sleep, 1.0) for _ in range(4)]
            low = [p.submit_low(abs, -i) for i in range(1, 4)]
            time.sleep(0.3)
            self.assertEqual(sum(f.running() or f.done() for f in low), 1)     # (one beside them)
            later = p.submit(abs, -9)
            self.assertEqual(later.result(timeout=30), 9)
            self.assertEqual([f.result(timeout=30) for f in low], [1, 2, 3])     # (one at a time: never starved)
            cancelled = p.submit_low(time.sleep, 0)
            self.assertIn(cancelled.cancel(), (True, False))
            with self.assertRaises(ZeroDivisionError):
                p.submit_low(divmod, 1, 0).result(timeout=30)
        finally:
            p.shutdown()

    def test_lazy_low_jobs_take_their_arguments_at_handover(self):
        """submit_low_lazy: the arguments are made when the job goes to the processes, so what was added while it
        waited goes with it (the trees geotiles that join one job, Server._veg_geo_job)."""
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            p.submit(time.sleep, 0.5).result(timeout=30)        # (the process started)
            busy = [p.submit(time.sleep, 0.5) for _ in range(2)]
            first = p.submit_low_lazy(sorted, lambda: (([3, 1],), {}))          # (handed over beside them)
            waiting = [2]
            later = p.submit_low_lazy(sorted, lambda: ((list(waiting),), {}))
            time.sleep(0.2)
            self.assertFalse(later.running())
            waiting += [9, 0]
            self.assertEqual(first.result(timeout=30), [1, 3])
            self.assertEqual(later.result(timeout=30), [0, 2, 9])
            self.assertTrue(all(f.done() for f in busy))

            def broken():
                raise KeyError("x")
            with self.assertRaises(KeyError):
                p.submit_low_lazy(sorted, broken).result(timeout=30)
            self.assertEqual(p.submit_low(abs, -4).result(timeout=30), 4)     # (the loop still runs)
        finally:
            p.shutdown()

    def test_jobs_in_flight_are_counted(self):
        """inflight (Server.live_busy: the saved areas' downloads wait for it): up at a submit, down when the job ends,
        fails or is cancelled, also when a pool made again cancels its futures (its own lock: no deadlock)."""
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            self.assertEqual(p.inflight, 0)
            f = p.submit(time.sleep, 0.3)
            self.assertEqual(p.inflight, 1)
            f.result(timeout=30)
            time.sleep(0.05)
            self.assertEqual(p.inflight, 0)
            with self.assertRaises(ZeroDivisionError):
                p.submit(divmod, 1, 0).result(timeout=30)
            time.sleep(0.05)
            self.assertEqual(p.inflight, 0)
            hung = p.submit(time.sleep, 3600)
            queued = p.submit(abs, -1)
            time.sleep(0.3)
            with self.assertLogs("earthd.pools", "WARNING"):
                self.assertTrue(p.recycle("test"))
            for fut in (hung, queued):
                try:
                    fut.result(timeout=30)
                except Exception:
                    pass
            time.sleep(0.05)
            self.assertEqual(p.inflight, 0)
        finally:
            p.shutdown()


if __name__ == "__main__":
    unittest.main()


class HungWatchdogTest(unittest.TestCase):
    """GitHub #1058: every road process stopped finishing jobs; their waiters (the AI road graph, terrain patches) had
    no timeout, so nothing restarted the processes. A job running hung_s or more recycles the pool."""

    def test_a_hung_job_without_a_timeout_ends_in_a_restart(self):
        import time
        with unittest.mock.patch.object(pools.RespawningPool, "WATCH_S", 0.2):
            p = pools.RespawningPool("test", 1, mp_context=SPAWN, hung_s=1.5)
        try:
            self.assertEqual(p.submit(abs, -3).result(timeout=60), 3)      # (the process started)
            fut = p.submit(time.sleep, 3600)
            with self.assertLogs("earthd.pools", "WARNING"):
                with self.assertRaises(BrokenProcessPool):
                    fut.result(timeout=60)                              # (the bare wait ends: the pool recycled)
            self.assertEqual(p.respawns, 1)
            self.assertEqual(p.submit(abs, -4).result(timeout=60), 4)   # (and works again)
        finally:
            p.shutdown()

    def test_a_queued_job_is_not_counted_and_a_short_one_is_left_alone(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, hung_s=3600.0)
        try:
            self.assertEqual(p.submit(abs, -3).result(timeout=60), 3)
            self.assertFalse(p._watch_step(0.0))
            self.assertEqual(p.respawns, 0)
            self.assertEqual(p._live, {})                                # (done jobs leave the watch list)
        finally:
            p.shutdown()


class HungDumpTest(unittest.TestCase):
    def test_a_long_job_writes_its_stacks(self):
        import subprocess, textwrap
        code = textwrap.dedent("""
            import sys, os
            sys.path.insert(0, %r)
            os.environ["BNGE_HUNG_DUMP_S"] = "0.5"
            import pools, time
            print(pools._call(time.sleep, (1.2,), {}))
        """ % os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Thread", r.stderr)               # (faulthandler's dump of the running threads)
        self.assertIn("None", r.stdout)                 # (and the job ran to its end: not stopped)


class GateLifecycleTest(unittest.TestCase):
    """Codex r248b P2: the executor replaced (rotate) between a submit's look at it and the submit; a failed handoff's
    callback re-entering shutdown under _dispatch_lock; the gate's thread left waiting for good once closed."""

    def setUp(self):
        import budget
        saved = getattr(budget, "OVER_LIMIT", False), getattr(budget, "GATE_RELAXED", False)

        def restore():
            budget.OVER_LIMIT, budget.GATE_RELAXED = saved
        self.addCleanup(restore)
        budget.OVER_LIMIT, budget.GATE_RELAXED = True, False

    def _held(self):
        """A gated pool whose one slot is taken (a job handed over just now, a count only), a job held at its gate."""
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, over_limit_gate=True)
        self.addCleanup(p.shutdown, wait=False, cancel_futures=True)
        with p._gate_cv:
            p._hand(time.monotonic())
        fut = p.submit(abs, -1)
        self.assertEqual(len(p._held), 1)
        return p, fut

    def test_a_submit_racing_a_rotation_reaches_the_new_executor(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        self.addCleanup(p.shutdown)
        old = p._pool
        real = old.submit

        def racing(*a, **k):                # (rotate() between _to_pool's look at the executor and its submit)
            old.submit = real
            self.assertTrue(p.rotate("test"))
            return real(*a, **k)
        old.submit = racing
        self.assertEqual(p.submit(abs, -3).result(timeout=60), 3, "no 'cannot schedule new futures after shutdown'")
        self.assertIsNot(p._pool, old)

    def test_a_submit_tries_three_executors_at_most(self):
        """Codex r248c nit: _to_pool said 3 tries at most and made 4 (3 in its loop, one after). Every executor
        replaced under the submit: the error after the third."""
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        self.addCleanup(p.shutdown)
        real, tries = p._pool, []

        class Replaced:
            def submit(self, *_a, **_k):
                tries.append(self)
                p._pool = Replaced()        # (rotated under it, again)
                raise RuntimeError("cannot schedule new futures after shutdown")
        p._pool = Replaced()
        with self.assertRaises(RuntimeError):
            p._to_pool(abs, (-1,), {})
        p._pool = real
        self.assertEqual(len(tries), 3)

    def test_a_failed_handoffs_callback_may_shut_the_pool_down(self):
        import threading
        p, fut = self._held()

        def boom(*_a):
            raise RuntimeError("no executor")
        p._route = boom
        fut.add_done_callback(lambda _f: p.shutdown(wait=False))
        t = threading.Thread(target=p._dispatch_one, kwargs={"force": True}, daemon=True)
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive(), "the callback's shutdown waited for the _dispatch_lock its own thread held")
        self.assertIsInstance(fut.exception(timeout=0), RuntimeError)

    def test_no_cancelled_jobs_callback_runs_under_the_gates_lock(self):
        """Codex r248c P2: shutdown(cancel_futures=True) cancelled the held jobs under _gate_cv. A callback shutting
        the pool down then waited for _dispatch_lock while the gate's thread held it waiting for _gate_cv. Every
        callback runs with neither held (the lock order above RespawningPool); tasks_per_child's queue (_gen_cv) the
        same."""
        p, fut = self._held()
        q = pools.RespawningPool("test", 1, mp_context=SPAWN, tasks_per_child=1)
        self.addCleanup(q.shutdown, wait=False, cancel_futures=True)
        q._gen_thread = object()            # (no queue thread: the job stays queued until shutdown)
        gen = q._queue_gen(abs, (-1,), {})
        seen = {}
        fut.add_done_callback(lambda _f: seen.update(gate=p._gate_cv._is_owned(), dispatch=p._dispatch_lock.locked()))
        gen.add_done_callback(lambda _f: seen.update(gen=q._gen_cv._is_owned()))
        p.shutdown(wait=False, cancel_futures=True)
        q.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(fut.cancelled() and gen.cancelled())
        self.assertEqual(seen, {"gate": False, "dispatch": False, "gen": False})

    def test_the_gate_thread_ends_once_closed(self):
        p, fut = self._held()
        th = p._gate_thread
        self.assertTrue(th.is_alive())
        p.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(fut.cancelled())
        th.join(10)
        self.assertFalse(th.is_alive(), "nothing can be held any more: the thread ends")


class ElasticPoolTest(unittest.TestCase):
    """pools.ElasticPool: the far-tile processes past the driving ones only while a burst uses them (GitHub #1114: 22
    server processes in 1.9.x, every far-tile process kept for the session from the first loading boost on)."""

    def _pool(self, **kw):
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=3600.0, **kw)
        self.addCleanup(p.shutdown)
        return p

    def test_the_base_first_extras_only_for_a_burst(self):
        import time
        p = self._pool()
        self.assertEqual(p.submit(abs, -1).result(timeout=60), 1)
        self.assertIsNone(p.extra, "one job at a time: the base alone")
        futs = [p.submit(time.sleep, 0.5) for _ in range(3)]
        self.assertIsNotNone(p.extra, "the base busy: extras started")
        self.assertEqual(p.inflight, 3)
        for f in futs:
            f.result(timeout=60)
        self.assertEqual(p.extra_starts, 1)
        self.assertEqual(p.workers, 3)

    def test_no_extras_while_the_caller_wants_the_base_alone(self):
        import time
        p = self._pool()
        p.want = lambda: 1                  # (earthd: Server.far_limit while driving)
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        for f in futs:
            f.result(timeout=60)
        self.assertIsNone(p.extra)
        p.want = lambda: 3                  # (the 3D map open)
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        self.assertIsNotNone(p.extra)
        for f in futs:
            f.result(timeout=60)

    def test_idle_extras_stop(self):
        import time
        p = self._pool()
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        for f in futs:
            f.result(timeout=60)
        ex = p.extra
        deadline = time.monotonic() + 10
        while ex.inflight and time.monotonic() < deadline:
            time.sleep(0.05)                # (the done callbacks)
        now = 1000.0
        self.assertFalse(p.reap_step(now), "idle from now")
        self.assertFalse(p.reap_step(now + p.idle_s - 1))
        with self.assertLogs("earthd.pools", "INFO"):
            self.assertTrue(p.reap_step(now + p.idle_s))
        self.assertIsNone(p.extra)
        self.assertEqual(p.extra_stops, 1)
        self.assertEqual(p.submit(abs, -5).result(timeout=60), 5, "the base goes on")

    def test_busy_extras_are_kept(self):
        import time
        p = self._pool()
        futs = [p.submit(time.sleep, 1.5) for _ in range(2)]
        self.assertIsNotNone(p.extra)
        self.assertFalse(p.reap_step(0.0))
        self.assertFalse(p.reap_step(10 ** 6), "a job in flight: kept")
        for f in futs:
            f.result(timeout=60)

    def test_the_old_way_without_a_reaper(self):
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0)
        self.addCleanup(p.shutdown)
        [f.result(timeout=60) for f in [p.submit(abs, -i) for i in range(3)]]
        self.assertFalse(p.reap_step(10 ** 6))


class OverLimitTest(unittest.TestCase):
    """tq248: a server far over its memory limit while its far field loads. Bursts counted at their working size
    (burst_fits); the background pools (over_limit_gate) one job at a time while the server is over its limit
    (budget.OVER_LIMIT), with a bounded wait; a burst stopped in place (ElasticPool.stop_burst: its jobs finish in its
    own processes, none moves) and counted until its processes end. Scheduling only."""

    def setUp(self):
        import budget
        saved = (getattr(budget, "OVER_LIMIT", False), getattr(budget, "GATE_RELAXED", False), budget.OVER,
                 budget.ROOM_MB, dict(budget.POOL_MB))

        def restore():
            budget.OVER_LIMIT, budget.GATE_RELAXED, budget.OVER, budget.ROOM_MB = saved[:4]
            budget.POOL_MB = saved[4]
        self.addCleanup(restore)
        self.budget = budget
        import time
        deadline = time.monotonic() + 30           # (an earlier test's stopped burst: its processes still ending)
        while pools.bursts_draining() and time.monotonic() < deadline:
            time.sleep(0.05)

    def test_burst_counted_at_its_working_size(self):
        b = self.budget
        b.ROOM_MB, b.POOL_MB = 4000.0, {"far tile": 700.0}
        self.assertTrue(pools.burst_fits("far tile", 2), "2 x 1400 in 4000")
        self.assertFalse(pools.burst_fits("far tile", 3), "fresh 700 MB processes counted at 1400 each: 4200")
        b.POOL_MB = {"far tile": 1600.0}
        self.assertTrue(pools.burst_fits("far tile", 2))
        self.assertFalse(pools.burst_fits("far tile", 3), "the measured size when bigger")
        self.assertFalse(pools.burst_fits("not measured", 3), "a pool not measured yet: the working size")
        b.ROOM_MB = None
        self.assertTrue(pools.burst_fits("far tile", 7), "no limit or no check yet: as before")

    def test_one_job_at_a_time_while_over(self):
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN, over_limit_gate=True)
        try:
            [f.result(timeout=60) for f in [p.submit(time.sleep, 0.3) for _ in range(2)]]     # (both started)
            self.budget.OVER_LIMIT = True
            t0 = time.monotonic()
            futs = [p.submit(time.sleep, 0.5) for _ in range(3)]
            time.sleep(0.25)
            self.assertEqual(sum(f.running() or f.done() for f in futs), 1, "one handed to the processes")
            self.assertEqual(p.inflight, 3, "the held ones counted in flight")
            dropped = p.submit(time.sleep, 5)
            self.assertTrue(dropped.cancel(), "a held job can be given up on (result_running's abandon)")
            for f in futs:
                self.assertIsNone(f.result(timeout=60))
            self.assertGreaterEqual(time.monotonic() - t0, 1.4, "one after the other, not two at once")
            self.budget.OVER_LIMIT = False
            t0 = time.monotonic()
            futs = [p.submit(time.sleep, 0.5) for _ in range(2)]
            [f.result(timeout=60) for f in futs]
            self.assertLess(time.monotonic() - t0, 0.95, "under the limit: both processes again")
            self.assertEqual(p.submit(abs, -3).result(timeout=60), 3)
            deadline = time.monotonic() + 5
            while (p._handed or p.inflight) and time.monotonic() < deadline:
                time.sleep(0.05)            # (the done callbacks)
            self.assertEqual((len(p._handed), p.inflight, len(p._held)), (0, 0, 0))
        finally:
            p.shutdown()

    def test_held_jobs_released_when_back_under(self):
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN, over_limit_gate=True)
        try:
            self.budget.OVER_LIMIT = True
            futs = [p.submit(time.sleep, 1.0) for _ in range(3)]
            time.sleep(0.2)
            self.assertEqual(sum(f.running() or f.done() for f in futs), 1)
            self.budget.OVER_LIMIT = False
            deadline = time.monotonic() + 5
            while sum(f.running() or f.done() for f in futs) < 3 and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(sum(f.running() or f.done() for f in futs), 3, "handed over once back under")
            [f.result(timeout=60) for f in futs]
        finally:
            p.shutdown()

    def test_a_pool_not_gated_is_never_held(self):
        """The exemption: only the pools made with over_limit_gate hold jobs (earthd: far tiles, far buildings, late
        work). The pools of the player's own blocks and road tiles get every job at once, over the limit or not."""
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN)
        try:
            self.assertFalse(p.over_limit_gate, "off unless asked for")
            [f.result(timeout=60) for f in [p.submit(time.sleep, 0.3) for _ in range(2)]]     # (both started)
            self.budget.OVER_LIMIT = True
            t0 = time.monotonic()
            futs = [p.submit(time.sleep, 0.5) for _ in range(2)]
            self.assertEqual((len(p._held), len(p._handed)), (0, 0), "straight to the executor")
            self.assertIsNone(p._gate_thread)
            [f.result(timeout=60) for f in futs]
            self.assertLess(time.monotonic() - t0, 0.95, "both processes at once")
        finally:
            p.shutdown()

    def test_the_server_gates_only_its_background_pools(self):
        """earthd's pools: over_limit_gate on the far tiles and the far buildings only (the block lanes, the road
        tiles and the photos are what the player waits for). Not the late pool (Codex r248b P1-3): a short-seat
        block's rebuild goes there (Server.block_pool) and stays in hm_inflight, where a request for the block joins
        its future once its cached copy was evicted, and a live road geotile's retry goes there (short_geo): a held
        job there was a player's wait behind the gate."""
        import re
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "earthd.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("over_limit_gate=True"), 2)
        gated = set()
        for m in re.finditer(r"over_limit_gate=True", src):
            before = src[:m.start()]
            gated.add(re.findall(r"(far_kw = dict\(|\"[a-z ]+\", )", before)[-1])
        self.assertEqual(gated, {"far_kw = dict(", '"far building", '})
        late = src.index('poolsmod.RespawningPool(\n            "late"')
        self.assertNotIn("over_limit_gate", src[late:src.index(")", src.index("initargs=", late))])
        # (the late pool still carries work the player can wait on: if either route goes, this test's reason does)
        self.assertIn("return self.late_pool", src)
        self.assertIn('pool = getattr(self, "late_pool", None) if (gx, gy) in pending', src)

    def test_a_long_job_holds_the_next_back_only_so_long(self):
        """The bounded wait: a job handed over GATE_SLOT_S ago no longer counts against the gate (a hung job, a job of
        minutes), so the next one starts beside it."""
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN, over_limit_gate=True)
        try:
            [f.result(timeout=60) for f in [p.submit(time.sleep, 0.2) for _ in range(2)]]     # (both started)
            self.budget.OVER_LIMIT = True
            with unittest.mock.patch.object(pools, "GATE_SLOT_S", 1.0):
                long = p.submit(time.sleep, 6.0)
                nxt = p.submit(abs, -5)
                time.sleep(0.4)
                self.assertFalse(nxt.running() or nxt.done(), "held behind the long job at first")
                self.assertEqual(nxt.result(timeout=4.0), 5, "handed over once the long job is past its slot time")
                self.assertFalse(long.done(), "the long job still runs: not waited for")
            long.result(timeout=60)
        finally:
            p.shutdown()

    def test_relaxed_gate_is_half_the_processes(self):
        made = []
        try:
            for workers, cap in ((1, 1), (2, 1), (3, 2), (4, 2), (7, 4)):
                p = pools.RespawningPool("test", workers, mp_context=SPAWN, over_limit_gate=True)
                made.append(p)
                self.budget.OVER_LIMIT, self.budget.GATE_RELAXED = False, False
                self.assertIsNone(p._cap(), "under the limit: no cap")
                self.budget.OVER_LIMIT = True
                self.assertEqual(p._cap(), 1)
                self.budget.GATE_RELAXED = True
                self.assertEqual(p._cap(), cap, f"{workers} processes")
        finally:
            for p in made:
                p.shutdown(wait=False)

    def test_shutdown_hands_the_held_jobs_over(self):
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, over_limit_gate=True)
        self.budget.OVER_LIMIT = True
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        self.assertEqual(len(p._held), 2)
        p.shutdown(wait=False)
        self.assertEqual(len(p._held), 0, "in the executor before it is shut down")
        for f in futs:
            self.assertIsNone(f.result(timeout=60), "none fails: they run like the executor's queued jobs")
        q = pools.RespawningPool("test", 1, mp_context=SPAWN, over_limit_gate=True)
        futs = [q.submit(time.sleep, 0.2) for _ in range(3)]
        q.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(futs[2].cancelled(), "cancel_futures: the held ones cancelled")

    def test_stop_between_a_held_jobs_leaving_the_gate_and_reaching_the_executor(self):
        """Codex r248a P1-1: the gate's thread had taken a job out of the held ones and marked it running, the burst
        was stopped and its executor shut down, and the job then failed with "cannot schedule new futures after
        shutdown". Exactly that interleaving: the stop waits for the handover (_dispatch_lock), the job runs."""
        import threading
        import time
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=3600.0, over_limit_gate=True)
        self.addCleanup(p.shutdown)
        first = [p.submit(time.sleep, 0.3) for _ in range(3)]       # (the burst started, under the limit)
        ex = p.extra
        self.assertIsNotNone(ex)
        [f.result(timeout=60) for f in first]
        in_gap, go = threading.Event(), threading.Event()
        executor = ex._pool

        def gap():
            in_gap.set()
            go.wait(30)
        ex._gap = gap
        self.budget.OVER_LIMIT = True
        running = ex.submit(time.sleep, 0.5)        # (the one job handed over while over the limit)
        held = ex.submit(abs, -7)
        self.assertEqual(len(ex._held), 1)
        self.assertTrue(in_gap.wait(30), "the gate's thread took the held job out once the first was done")
        self.assertEqual(len(ex._held), 0)
        self.assertTrue(held.running(), "out of the gate, not in the executor yet: the gap")
        stopped = threading.Thread(target=p.stop_burst, args=("over the limit",), daemon=True)
        stopped.start()
        stopped.join(0.5)
        self.assertTrue(stopped.is_alive(), "the stop waits for the handover")
        self.assertFalse(executor._shutdown_thread, "its executor not shut down under the job")
        go.set()
        stopped.join(30)
        self.assertFalse(stopped.is_alive())
        self.assertTrue(executor._shutdown_thread)
        self.assertEqual(held.result(timeout=60), 7, "the job ran: no RuntimeError from a shut-down executor")
        self.assertIsNone(running.result(timeout=60))

    def test_no_burst_while_over(self):
        import time
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=3600.0)
        self.addCleanup(p.shutdown)
        self.budget.OVER_LIMIT = True
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        self.assertIsNone(p.extra, "over the limit: no burst processes")
        [f.result(timeout=60) for f in futs]

    def test_stop_burst_lets_its_jobs_finish_where_they_are(self):
        """Codex r248a P1-2 / P1-4: a stopped burst's jobs (running and queued) finish in its own processes: none
        moves to a base process. Until those processes end their jobs count in inflight (Server.live_busy), no new
        burst starts and no pool's processes are replaced (rotate)."""
        import time
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=3600.0)
        self.addCleanup(p.shutdown)
        other = pools.RespawningPool("other", 1, mp_context=SPAWN)
        self.addCleanup(other.shutdown)
        self.assertFalse(p.stop_burst("no burst"))
        futs = [p.submit(time.sleep, 0.8) for _ in range(5)]
        ex = p.extra
        self.assertIsNotNone(ex)
        self.assertEqual((p.base.inflight, ex.inflight), (1, 4))
        procs = pools._procs(ex._pool)
        with self.assertLogs("earthd.pools", "INFO") as cm:
            self.assertTrue(p.stop_burst("over the limit"))
        self.assertIn("finish the 4 jobs they were given", cm.output[0])
        self.assertIsNone(p.extra)
        self.assertEqual(p.extra_stops, 1)
        self.assertEqual(p.base.inflight, 1, "none moved to the base")
        self.assertEqual(p.inflight, 5, "the stopped burst's jobs still in flight")
        self.assertEqual((p.draining(), pools.bursts_draining()), (2, 2))
        self.assertEqual(sorted(p.draining_pids()), sorted(q.pid for q in procs))
        self.assertFalse(p.base.rotate("test"), "no replacement of its own processes meanwhile")
        self.assertFalse(other.rotate("test"), "nor of any other pool's")
        self.assertEqual((p.base.rotations, other.rotations), (0, 0))
        more = [p.submit(time.sleep, 0.1) for _ in range(3)]
        self.assertIsNone(p.extra, "no new burst beside the stopped one's processes")
        for f in futs + more:
            self.assertIsNone(f.result(timeout=60), "none fails")
        deadline = time.monotonic() + 15
        while (p.draining() or p.inflight) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(any(q.is_alive() for q in procs), "the extras exited")
        self.assertEqual((p.draining(), pools.bursts_draining(), p.inflight), (0, 0, 0))
        self.assertTrue(other.rotate("test"), "replacements again once they are gone")
        self.assertEqual(p.submit(abs, -4).result(timeout=60), 4, "the base goes on")

    def test_a_stopping_burst_is_counted_from_the_moment_it_leaves_extra(self):
        """Codex r248b P1-1: stop_burst and the reaper took the burst out of self.extra, then _detach listed it in
        _draining: in between its jobs were in no count (inflight), and neither a new burst (submit's draining check)
        nor another pool's replacement (rotate) saw it. Paused there (its _close_gate, _detach's first step): counted
        all along. No processes: the burst's jobs are a count."""
        other = pools.RespawningPool("other", 1, mp_context=SPAWN)
        self.addCleanup(other.shutdown)
        for how in ("stop", "reap"):
            p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0)
            self.addCleanup(p.shutdown)
            ex = pools.RespawningPool("test", 2, mp_context=SPAWN)
            self.addCleanup(ex.shutdown)
            ex.inflight = 2 if how == "stop" else 0     # (stop: two jobs given to the burst; reap: an idle one)
            p.extra = ex
            seen = {}
            real = ex._close_gate

            def paused(*a, p=p, real=real, seen=seen, **k):
                if not seen:                        # (the first call: shutdown's own comes after)
                    seen.update(inflight=p.inflight, own=p.draining(), all=pools.bursts_draining(),
                                rotated=other.rotate("test"))
                return real(*a, **k)
            ex._close_gate = paused
            if how == "stop":
                self.assertTrue(p.stop_burst("test"))
            else:
                import time
                p.idle_s, t0 = 1.0, time.monotonic()        # (the reaper's clock: since, DRAIN_BLOCK_S)
                p.reap_step(t0 - 5.0)
                self.assertTrue(p.reap_step(t0))
            self.assertEqual(seen["inflight"], ex.inflight, how)
            self.assertGreater(seen["own"], 0, f"{how}: no new burst beside it (submit's check)")
            self.assertGreater(seen["all"], 0, how)
            self.assertFalse(seen["rotated"], f"{how}: no replacement beside it")
            self.assertEqual(other.rotations, 0)
            ex.inflight = 0
            self.assertEqual(pools.bursts_draining(), 0, f"{how}: no process of its own: forgotten once settled")

    def test_no_rotation_lands_beside_a_burst_stopped_after_its_look(self):
        """Codex r248c P1: rotate() looked at bursts_draining(), then took its lock and replaced the executor: a burst
        stopped in between (a process of its own still finishing) was missed, the replacement's processes started
        beside it, and one aimed at the burst's own pool gave its held jobs to a fresh executor. The stop played at
        that moment (as the look returns): no replacement, of another pool nor of the burst's own (idle or not)."""
        for target in ("other", "burst"):
            p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0)
            self.addCleanup(p.shutdown)
            ex = pools.RespawningPool("test", 2, mp_context=SPAWN)
            self.addCleanup(ex.shutdown)
            other = pools.RespawningPool("other", 1, mp_context=SPAWN)
            self.addCleanup(other.shutdown)
            live = unittest.mock.Mock(pid=4243, _popen=unittest.mock.Mock(returncode=None))  # (finishing its job)
            ex._retired = [live]
            p.extra = ex

            def forget(ex=ex, live=live):
                live._popen.returncode = 0
                with pools._draining_lock:
                    pools._draining[:] = [d for d in pools._draining if d[1] is not ex]
            self.addCleanup(forget)
            pool = other if target == "other" else ex
            old = pool._pool
            real, seen = pools.bursts_draining, []

            def look(*a, p=p, real=real, seen=seen, **k):
                n = real(*a, **k)
                if not seen:                        # (rotate's look done: the burst stops now)
                    seen.append(n)
                    self.assertTrue(p.stop_burst("test"))
                return n
            with unittest.mock.patch.object(pools, "bursts_draining", look):
                rotated = pool.rotate("test")
            self.assertEqual(seen, [0], f"{target}: the look saw no stopped burst")
            self.assertEqual(pools.bursts_draining(), 1, f"{target}: its process still finishing")
            self.assertFalse(rotated, f"{target}: no replacement beside it")
            self.assertIs(pool._pool, old, target)
            if target == "burst":
                self.assertFalse(ex.rotate("test", idle=True), "a stopped burst's own pool: never, idle or not")
                self.assertIs(ex._pool, old)
            forget()
            self.assertEqual(pools.bursts_draining(), 0)
            self.assertTrue(other.rotate("test"), "replacements again once it is gone")

    def test_inflight_never_misses_a_burst_started_while_it_counts(self):
        """Codex r248c P2: inflight read the idle burst (extra), then the base. In between the reaper stopped that
        burst (its processes gone), a submit started a new one while the base was busy, and the base's job ended: the
        count was 0 with the new burst at work. Played at the base's read: the new burst counted."""
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0)
        p.base.shutdown(wait=False)
        old = pools.RespawningPool("test", 2, mp_context=SPAWN)
        new = pools.RespawningPool("test", 2, mp_context=SPAWN)
        for q in (old, new):
            self.addCleanup(q.shutdown, wait=False)
        p.extra, new.inflight = old, 1          # (the old burst idle; the new one's job, a count)
        played = []

        class Base:
            @property
            def inflight(self):
                if not played:                  # (inflight's base read: the reaper, a submit, the base job's end)
                    played.append(True)
                    p.idle_s = 1.0
                    p.reap_step(0.0)
                    self_test.assertTrue(p.reap_step(10.0))
                    self_test.assertEqual(pools.bursts_draining(), 0, "the old burst's processes gone")
                    p.extra = new
                return 0
        self_test = self
        p.base = Base()
        self.assertEqual(p.inflight, 1, "the new burst's job counted")
        self.assertTrue(played)

    def test_inflight_never_reads_0_across_a_burst_started_and_stopped_while_it_counts(self):
        """Codex r248d P2: inflight read extra (None), then a burst started while the base was busy, the base's job
        ended (the base read 0), the drain list was scanned before the burst was listed, and the burst was stopped
        before the last look at extra: None is None, the count 0 with the burst's job pending all along (Server.live_busy
        let a saved area's download step start). Played with that order: never 0 (a start or stop while it counts is
        seen, and a count that never settles reads busy)."""
        import concurrent.futures
        burst = pools.RespawningPool("test", 2, mp_context=SPAWN)
        self.addCleanup(burst.shutdown, wait=False)
        proc = unittest.mock.Mock(pid=4243, _popen=unittest.mock.Mock(returncode=None))
        burst._retired = [proc]                 # (its process at work on the job)

        def submit(fn, *args, **kwargs):
            burst.inflight += 1
            return concurrent.futures.Future()
        burst.submit = submit

        def forget():
            with pools._draining_lock:
                pools._draining[:] = [d for d in pools._draining if d[1] is not burst]
        self.addCleanup(forget)
        armed, started = [], []

        class P(pools.ElasticPool):
            @property
            def extra(s):
                if armed:                       # (the first look at extra after the start: the burst stopped)
                    armed.clear()
                    s.stop_burst("test")
                return s.__dict__.get("_extra")

            @extra.setter
            def extra(s, v):
                s.__dict__["_extra"] = v

        p = P("test", 1, 2, mp_context=SPAWN, idle_s=0)
        p.base.shutdown(wait=False)

        class Base:
            busy = 1

            @property
            def inflight(s):
                if not started:                 # (inflight's base read: a burst starts, then the base job ends)
                    started.append(True)
                    with unittest.mock.patch.object(pools, "RespawningPool", lambda *a, **k: burst):
                        p.submit(abs, -1)
                    s.busy = 0
                    armed.append(True)
                return s.busy
        p.base = Base()
        self.assertEqual(p.inflight, 1, "the burst's job counted")
        self.assertEqual((p.extra_starts, p.extra_stops, armed), (1, 1, []))

    def test_a_hung_stopped_burst_does_not_block_replacements_for_good(self):
        proc = unittest.mock.Mock(pid=4242, _popen=unittest.mock.Mock(returncode=None))
        entry = ["test", unittest.mock.Mock(inflight=1), [proc], 1000.0, None, False]
        with pools._draining_lock:
            pools._draining.append(entry)
        try:
            self.assertEqual(pools.bursts_draining(now=1000.0 + pools.DRAIN_BLOCK_S - 1), 1)
            self.assertEqual(pools.bursts_draining(now=1000.0 + pools.DRAIN_BLOCK_S), 0, "taken for hung")
            proc._popen.returncode = 0
            self.assertEqual(pools.bursts_draining(now=1001.0), 0)
            self.assertNotIn(entry, pools._draining, "ended: forgotten")
        finally:
            with pools._draining_lock:
                if entry in pools._draining:
                    pools._draining.remove(entry)


class RotateTest(unittest.TestCase):
    """The memory watch (budget.ROTATE_MB): a pool whose process is over it gets fresh processes; the jobs already given
    to the old ones finish there (none fails), the old processes exit; nothing with the ceiling off, under it, within
    ROTATE_MIN_S of the last rotation or with a backlog."""

    def setUp(self):
        import budget
        self.budget = budget
        self._old = (budget.ROTATE_MB, budget.ROTATE_MIN_S)

    def tearDown(self):
        self.budget.ROTATE_MB, self.budget.ROTATE_MIN_S = self._old

    def test_rotated_gracefully(self):
        import time
        b = self.budget
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            self.assertEqual(p.submit(abs, -1).result(timeout=60), 1)
            old_pids = set(p.worker_mb())
            self.assertTrue(old_pids)
            running = p.submit(time.sleep, 1.5)
            time.sleep(0.3)
            b.ROTATE_MB, b.ROTATE_MIN_S = 0, 0.0
            self.assertFalse(p._mem_step(time.monotonic() + 1), "off: never")
            b.ROTATE_MB = 10 ** 9
            self.assertFalse(p._mem_step(time.monotonic() + 1), "under the ceiling: no")
            b.ROTATE_MB = 1                         # (every process is over 1 MB)
            with self.assertLogs("earthd.pools", "INFO"):
                self.assertTrue(p._mem_step(time.monotonic() + 1))
            self.assertEqual(p.rotations, 1)
            self.assertIsNone(running.result(timeout=60), "the job in the old process finished")
            self.assertEqual(p.submit(abs, -2).result(timeout=60), 2)
            self.assertTrue(set(p.worker_mb()).isdisjoint(old_pids), "new jobs run in new processes")
            b.ROTATE_MIN_S = 3600.0
            self.assertFalse(p._mem_step(time.monotonic()), "at most every ROTATE_MIN_S")
        finally:
            p.shutdown()

    def test_not_with_a_backlog(self):
        import time
        b = self.budget
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            p.submit(abs, -1).result(timeout=60)
            futs = [p.submit(time.sleep, 0.5) for _ in range(4)]
            b.ROTATE_MB, b.ROTATE_MIN_S = 1, 0.0
            self.assertFalse(p._mem_step(time.monotonic() + 1), "jobs waiting beyond the running ones: not now")
            for f in futs:
                f.result(timeout=60)
            time.sleep(0.2)
            with self.assertLogs("earthd.pools", "INFO"):
                self.assertTrue(p._mem_step(time.monotonic() + 1))
        finally:
            p.shutdown()

    def test_process_mb(self):
        mb = self.budget.process_mb(os.getpid())
        if sys.platform.startswith("linux") or sys.platform == "win32":
            self.assertGreater(mb, 1.0)
        self.assertIsNone(self.budget.process_mb(2 ** 22 + 12345))   # (no such process)


class LocalSlotsTest(unittest.TestCase):
    """pools.SlotPool without the v2 scheduler (the road tiles' pool, earthd.ROAD_SLOTS): one process a slot, the jobs
    in order with submit_low's after the others, results and exceptions to their futures, a queued job cancelled;
    the memory watchdog may replace one slot's process while the others' jobs and the queue go on."""

    def test_jobs_in_order(self):
        """With the queue held (the loops cannot take a job meanwhile: _queue_cv), a low job queued before a normal one
        runs after it: one slot, so the loop takes the normal one first and the low one only once it is done."""
        p = pools.SlotPool(None, "test", 1, mp_context=SPAWN)
        try:
            self.assertEqual([f.result(timeout=60) for f in [p.submit(abs, -i) for i in range(4)]], [0, 1, 2, 3])
            with self.assertRaises(ZeroDivisionError):
                p.submit(divmod, 1, 0).result(timeout=60)
            got = []
            with p._queue_cv:
                low = p.submit_low(abs, -9)
                gone = p.submit(abs, -7)
                self.assertTrue(gone.cancel(), "queued: cancelled")
                normal = p.submit(abs, -5)
                normal.add_done_callback(lambda f: got.append("normal"))
                low.add_done_callback(lambda f: got.append("low"))
            self.assertEqual((normal.result(timeout=60), low.result(timeout=60)), (5, 9))
            self.assertEqual(got, ["normal", "low"], "the low job after the normal one")
            self.assertTrue(gone.cancelled())
            self.assertEqual(p.inflight, 0)
        finally:
            p.shutdown()

    def test_one_slot_replaced_alone(self):
        """The memory watchdog replaces one slot: a job given to it before still finishes there, its next job runs in a
        new process, and the other slot keeps its own."""
        import time
        p = pools.SlotPool(None, "test", 2, mp_context=SPAWN)
        try:
            slots = pools.members(p)
            self.assertEqual(len(slots), 2)
            for sl in slots:                    # (each slot's process started, directly)
                self.assertEqual(sl.submit(abs, -1).result(timeout=60), 1)
            before = [set(sl.worker_mb()) for sl in slots]
            self.assertTrue(all(before))
            running = slots[0].submit(time.sleep, 0.3)
            self.assertTrue(slots[0].rotate("test"))
            self.assertIsNone(running.result(timeout=60), "a job given to the slot before its replacement finished")
            self.assertEqual(slots[0].submit(abs, -2).result(timeout=60), 2)
            self.assertEqual(slots[1].submit(abs, -3).result(timeout=60), 3)
            after = [set(sl.worker_mb()) for sl in slots]
            self.assertTrue(after[0] and after[0].isdisjoint(before[0]), "the replaced slot: a new process")
            self.assertEqual(after[1], before[1], "the other slot: its own process still")
            self.assertEqual([f.result(timeout=60) for f in [p.submit(abs, -i) for i in range(6)]], list(range(6)))
            self.assertEqual(p.inflight, 0)
        finally:
            p.shutdown()


class LocalSlotsShutdownTest(unittest.TestCase):
    """SlotPool (sched None) shutdown as an executor's: the queued jobs run to the end (or are cancelled with
    cancel_futures), the slots shut only after the loops end, so no job taken just before is handed to a closed slot
    (Gemini on 01df0d0f); a submit after it raises RuntimeError."""

    def test_queued_jobs_finish_then_the_slots_close(self):
        import time
        p = pools.SlotPool(None, "test", 2, mp_context=SPAWN)
        p.submit(abs, -1).result(timeout=60)            # (both processes started)
        futs = [p.submit(time.sleep, 0.05) for _ in range(12)] + [p.submit(abs, -3)]
        p.shutdown(wait=True)
        self.assertTrue(all(f.done() and f.exception() is None for f in futs), "every queued job ran")
        self.assertEqual(futs[-1].result(), 3)
        with self.assertRaises(RuntimeError):
            p.submit(abs, -1)
        self.assertFalse(any(t.is_alive() for t in p._loops))
        self.assertEqual(p.inflight, 0)

    def test_cancel_futures_and_no_wait(self):
        import time
        p = pools.SlotPool(None, "test", 1, mp_context=SPAWN)
        p.submit(abs, -1).result(timeout=60)
        running = p.submit(time.sleep, 0.5)
        deadline = time.monotonic() + 30
        while not (running.running() or running.done()) and time.monotonic() < deadline:
            time.sleep(0.01)                # (taken by the slot's loop: out of the queue)
        with p._queue_cv:                   # (the loop cannot take the next ones before the shutdown cancels them)
            queued = [p.submit(abs, -i) for i in range(5)]
            p.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(all(f.cancelled() for f in queued), "the queued jobs cancelled")
        self.assertIsNone(running.result(timeout=60), "the running one finished in its open slot")
        deadline = time.monotonic() + 30
        while any(t.is_alive() for t in p._loops) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(any(t.is_alive() for t in p._loops))
        self.assertEqual(p.inflight, 0)


class TasksPerChildTest(unittest.TestCase):
    """The lean memory tiers' road process replaced after so many jobs (pools.tasks_per_child_kw): every job still
    answered, by fresh processes, the queue kept. The pool's own queue on every Python, never the executor's
    max_tasks_per_child (it hangs before CPython's gh-115634 fix: Python 3.12, the packaged app's)."""

    def test_kwargs(self):
        self.assertEqual(pools.tasks_per_child_kw(0), {})
        self.assertEqual(pools.tasks_per_child_kw(None), {})
        self.assertEqual(pools.tasks_per_child_kw(40), {"tasks_per_child": 40})
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(40))
        try:
            self.assertNotIn("max_tasks_per_child", p._kwargs)
            self.assertEqual(p.tasks_per_child, 40)
        finally:
            p.shutdown(wait=False)

    def test_fresh_processes(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(2))
        try:
            futs = [p.submit(os.getpid) for _ in range(6)]
            self.assertEqual(p.inflight, 6)
            pids = [f.result(timeout=120) for f in futs]
            self.assertEqual(len(pids), 6)
            self.assertEqual([pids[0], pids[2], pids[4]], [pids[1], pids[3], pids[5]], pids)
            self.assertEqual(len(set(pids)), 3, pids)
            self.assertGreaterEqual(p.rotations, 2)
        finally:
            p.shutdown(wait=True)

    def test_two_processes_errors_and_cancels(self):
        import time
        p = pools.RespawningPool("test", 2, mp_context=SPAWN, **pools.tasks_per_child_kw(2))
        try:
            slow = [p.submit(time.sleep, 0.6) for _ in range(2)]
            bad = p.submit(int, "x")                    # (a job's own error reaches its caller)
            gone = p.submit(os.getpid)
            self.assertFalse(gone.running(), "queued behind the two running ones")
            self.assertTrue(gone.cancel(), "a queued job can be cancelled (result_running's abandon)")
            rest = [p.submit(os.getpid) for _ in range(8)]
            for f in slow:
                self.assertIsNone(f.result(timeout=120))
            with self.assertRaises(ValueError):
                bad.result(timeout=120)
            pids = [f.result(timeout=120) for f in rest]
            self.assertGreaterEqual(len(set(pids)), 2, pids)    # (11 jobs run, 4 a generation: three generations)
            self.assertGreaterEqual(p.rotations, 2)
            for _ in range(100):
                if p.inflight == 0:
                    break
                time.sleep(0.05)
            self.assertEqual(p.inflight, 0)
        finally:
            p.shutdown(wait=True)

    def test_a_death_on_the_generations_last_job(self):
        """The process dies on its generation's last job: the pool is made again and the next job answers (1.10.0-beta:
        rotate() refused the broken pool for good and every later road, tree and far building job waited in the queue
        for ever, the loading line stuck at a few %)."""
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(2))
        try:
            self.assertEqual(p.submit(abs, -1).result(timeout=120), 1)
            with self.assertLogs("earthd.pools", "WARNING"):
                with self.assertRaises(BrokenProcessPool):
                    p.submit(os._exit, 1).result(timeout=120)
                self.assertEqual(p.submit(abs, -5).result(timeout=60), 5)
        finally:
            p.shutdown(wait=False, cancel_futures=True)     # (a queue that never moves: a failure, not a hang)

    def test_quick_deaths_never_stop_the_queue(self):
        """Two deaths within RESPAWN_S with a loading queue behind them: the queued jobs wait for the pool to be made
        again (not failed one after the other until the generation is full, then never handed over)."""
        import concurrent.futures
        with unittest.mock.patch.object(pools, "RESPAWN_S", 2.0):
            p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(40))
            try:
                self.assertEqual(p.submit(abs, -1).result(timeout=120), 1)
                dying = [p.submit(os._exit, 1) for _ in range(2)]
                rest = [p.submit(abs, -i) for i in range(60)]
                done, waiting = concurrent.futures.wait(dying + rest, timeout=120)
                self.assertFalse(waiting, f"{len(waiting)} jobs never answered")
                for f in dying:
                    self.assertIsInstance(f.exception(), BrokenProcessPool)
                self.assertEqual([f.result() for f in rest], list(range(60)), "none of the queue failed")
                self.assertEqual(p.submit(abs, -7).result(timeout=60), 7)
            finally:
                p.shutdown(wait=False, cancel_futures=True)

    def test_a_shutdown_without_wait_strands_no_queued_job(self):
        """Codex r248d P2: shutdown(wait=False) left the queue's jobs in place and refused every rotation from then on
        (_shut): a generation that had had its jobs could never hand over the next, whose future stayed pending for
        ever. Played step by step with an executor stand-in: the queued job runs in a fresh generation, the last
        executor is shut down once the queue is empty, and a submit after the shutdown is refused."""
        import concurrent.futures
        made = []

        class Executor:
            _processes = {}

            def __init__(self, *args, **kwargs):
                self._max_workers, self.shut = 1, []
                made.append(self)

            def submit(self, call, fn, args, kwargs):
                if self.shut:
                    raise RuntimeError("cannot schedule new futures after shutdown")
                f = concurrent.futures.Future()
                f.set_result(fn(*args, **kwargs))
                return f

            def shutdown(self, wait=True, *, cancel_futures=False):
                self.shut.append((wait, cancel_futures))

        with unittest.mock.patch.object(pools, "ProcessPoolExecutor", Executor):
            p = pools.RespawningPool("test", 1, **pools.tasks_per_child_kw(1))
            p._gen_thread = object()            # (no queue thread: its steps played here)
            first, second = p.submit(abs, -1), p.submit(abs, -2)
            p._gen_step()                       # (the first job: the generation has had its one job)
            self.assertEqual(first.result(timeout=0), 1)
            p.shutdown(wait=False)
            for _ in range(4):
                p._gen_step()
            self.assertEqual(second.result(timeout=0), 2, "the queued job ran")
            self.assertEqual(len(made), 2, "in one fresh generation")
            self.assertTrue(all(e.shut for e in made), "every executor shut down once the queue is empty")
            self.assertEqual(made[-1].shut, [(False, False)], "the last one once, as asked")
            with self.assertRaises(RuntimeError):
                p.submit(abs, -3)

    def test_a_burst_has_no_generation_queue(self):
        """A stopped burst's pool is never rotated: with tasks_per_child, a generation of its that had had its jobs
        would hold the rest of its queue for ever (Codex r248d P2). The base keeps it."""
        p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0, **pools.tasks_per_child_kw(3))
        self.addCleanup(p.shutdown, wait=False, cancel_futures=True)
        self.assertEqual(p.base.tasks_per_child, 3)
        self.assertNotIn("tasks_per_child", p._kwargs)

    def test_shutdown_waits_for_the_queue(self):
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(1))
        futs = [p.submit(time.sleep, 0.2) for _ in range(3)]
        p.shutdown(wait=True)
        self.assertTrue(all(f.done() and f.exception() is None for f in futs))
        q = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(1))
        futs = [q.submit(time.sleep, 0.5) for _ in range(3)]
        time.sleep(0.1)
        q.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(futs[2].cancelled())

    def test_budget_setting(self):
        import budget
        with unittest.mock.patch.dict(os.environ, {"BNGE_TASKS_PER_CHILD": ""}):
            self.assertEqual(budget.tasks_per_child(), budget.LEAN_TASKS_PER_CHILD)
        with unittest.mock.patch.dict(os.environ, {"BNGE_TASKS_PER_CHILD": "0"}):
            self.assertEqual(budget.tasks_per_child(), 0)
        with unittest.mock.patch.dict(os.environ, {"BNGE_TASKS_PER_CHILD": "7"}):
            self.assertEqual(budget.tasks_per_child(), 7)
