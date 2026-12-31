"""pools.py: a process pool whose worker died is made again (GitHub #76, #91)."""
import collections
import concurrent.futures
import contextlib
import errno
import itertools
import os
import sys
import threading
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


class _Proc:
    """A worker process stand-in (StandIn.procs): running until its executor is shut down with nothing left to run,
    breaks, or it is killed."""
    n = 50000

    def __init__(self, ex):
        _Proc.n += 1
        self.pid, self.ex = _Proc.n, ex
        self._popen = unittest.mock.Mock(returncode=None)

    def kill(self):
        if pools._L.held():
            StandIn.faults.append("kill under _L")
        if self._popen.returncode is None:
            self.ex.die()


class _Mgr:
    """CPython's executor manager thread stand-in (StandIn._executor_manager_thread): stored by the executor's first
    submit before its start(), which may raise (StandIn.mgr_fails; CPython then keeps it stored, never started, and
    the executor not broken); ident set once started; alive until its executor is shut down with nothing left to run,
    or breaks. Without it started no job of its executor runs, breaks or completes."""
    n = 0

    def __init__(self, ex):
        self.ex, self.ident, self.ended = ex, None, False

    def start(self):
        if StandIn.mgr_fails:
            StandIn.mgr_fails -= 1
            raise RuntimeError("stand-in: can't start new thread")
        if StandIn.mgr_interrupt:       # (Codex r259c-ram P1: the OS thread launched, start()'s wait for it interrupted)
            StandIn.mgr_interrupt -= 1
            self.launched = True
            raise KeyboardInterrupt
        _Mgr.n += 1
        self.ident = _Mgr.n

    def bootstrap(self):
        """A launched thread whose start() was interrupted runs after all (CPython: it sets its ident then)."""
        if getattr(self, "launched", False) and self.ident is None:
            self.launched = False
            _Mgr.n += 1
            self.ident = _Mgr.n

    def is_alive(self):
        return self.ident is not None and not self.ended

    def join(self, timeout=None):
        if self.ident is None:
            raise RuntimeError("cannot join thread before it is started")
        import time
        deadline = time.monotonic() + (30 if timeout is None else timeout)
        while not self.ended and time.monotonic() < deadline:
            time.sleep(0.001)


class StandIn:
    """A ProcessPoolExecutor stand-in (stand_in: patched over pools.ProcessPoolExecutor): no process, a job running in
    one of its `_max_workers` places or queued behind them until the test ends it (finish, die). It notes (faults)
    every call made to it while the caller holds pools._L (pools.py's rule 3) and every submit after its shutdown
    (rule 4). procs: with stand-in processes (_Proc), started with its first job and, as the executor's, no longer
    listed (_processes None) from its shutdown on; one more started inside a submit while none is idle, in its own
    dict, which its manager thread keeps (CPython's spawn context: a job on its way to a replaced executor can start a
    process in it). gap: called once inside the next submit, before the job is in (the moment between a job's choice
    of its executor and its arrival)."""
    made, faults, born_broken, procs, gap, cb = [], [], False, False, None, []
    mgr_fails = submit_fails = 0     # (the next manager start()s / submits that raise, the job registered first)
    mgr_interrupt, fail_as = 0, OSError     # (start()s interrupted after the launch; what a failing submit raises)
    lock = threading.RLock()

    @staticmethod
    def own_thread(ex=None, breaking=False):
        """Whether the calling thread is completing futures of ex (any executor) now, as its manager thread does
        (breaking: while it breaks, where CPython holds the executor's shutdown lock)."""
        me = threading.get_ident()
        return any(t == me and (ex is None or e is ex) and (b or not breaking) for t, e, b in StandIn.cb)

    def _complete(self, f, breaking, how, value):
        StandIn.cb.append((threading.get_ident(), self, breaking))
        try:
            getattr(f, how)(value)
        finally:
            StandIn.cb.pop()

    def __init__(self, *args, **kwargs):
        self._max_workers = args[0] if args else 1
        self._processes, self._broken = {}, StandIn.born_broken
        self.shut, self.jobs, self.tries, self.workers = [], [], 0, []
        self._executor_manager_thread = self.mgr = None
        StandIn.made.append(self)

    def submit(self, call, fn, args, kwargs):
        if pools._L.held():
            StandIn.faults.append("submit under _L")
        if StandIn.own_thread(self, breaking=True):
            StandIn.faults.append("submit from its own thread breaking it (CPython: waits for good)")
        with StandIn.lock:
            self.tries += 1
            gap, StandIn.gap = StandIn.gap, None
            if gap is not None:
                gap()
            if self._broken:
                raise BrokenProcessPool("stand-in: broken")
            if self.shut:
                StandIn.faults.append("submit after shutdown")
                raise RuntimeError("cannot schedule new futures after shutdown")
            f = concurrent.futures.Future()
            self.jobs.append([f, fn, args, kwargs, False])
            if StandIn.procs and len(self.workers) < self._max_workers and len(self.left()) > len(self.workers):
                q = _Proc(self)             # (as the spawn context's executor: one more process in this submit while
                self.workers.append(q)      # none is idle, in its own dict, which its manager thread keeps)
                self._processes[q.pid] = q
            if StandIn.submit_fails:        # (CPython: a process that cannot start, after the job is registered; or
                StandIn.submit_fails -= 1   # BrokenProcessPool from a custom reducer after it, Codex r259c-ram P1)
                raise StandIn.fail_as("stand-in: no process")
            if self.mgr is None:            # (CPython: stored, then started, in the first submit)
                self.mgr = self._executor_manager_thread = _Mgr(self)
                self.mgr.start()
            self._start()
            return f

    def dispatching(self):
        """Its manager thread started: its jobs are handed to its processes (and fail when it breaks)."""
        return self.mgr is not None and self.mgr.ident is not None

    def _start(self):
        """The queued jobs moved to the free places (running: no longer cancelled, as the executor's)."""
        if not self.dispatching():
            return
        for j in self.jobs:
            if sum(1 for k in self.jobs if k[4] and not k[0].done()) >= self._max_workers:
                break
            if not j[4] and not j[0].done():
                j[4] = j[0].set_running_or_notify_cancel()

    def left(self):
        return [j for j in self.jobs if not j[0].done()]

    def settle(self):
        """Its processes exit once it is shut down with nothing left to run."""
        with StandIn.lock:
            if self.shut and not self.left():
                for q in self.workers:
                    if q._popen.returncode is None:
                        q._popen.returncode = 0
                if self.mgr is not None:
                    self.mgr.ended = True

    def finish(self, n=None):
        """Its first n jobs not done (all of them) run, each as its place frees. How many (none without its manager
        thread started)."""
        done = 0
        with StandIn.lock:
            while self.dispatching() and self.left() and (n is None or done < n):
                self._start()
                f, fn, args, kwargs, _running = self.left()[0]
                try:
                    r = fn(*args, **kwargs)
                except Exception as e:
                    self._complete(f, False, "set_exception", e)
                else:
                    self._complete(f, False, "set_result", r)
                done += 1
            self._start()
            self.settle()
        return done

    def die(self):
        """Its process died: broken, its jobs failed and its other processes ended (as the executor's own thread
        does; without one started, the process alone ends: nothing sees it)."""
        with StandIn.lock:
            for q in self.workers:
                if q._popen.returncode is None:
                    q._popen.returncode = -9
            if not self.dispatching():
                return
            self._broken = True
            for j in self.left():
                self._complete(j[0], True, "set_exception", BrokenProcessPool("stand-in: died"))
            self.mgr.ended = True

    def shutdown(self, wait=True, *, cancel_futures=False):
        if pools._L.held():
            StandIn.faults.append("shutdown under _L")
        if StandIn.own_thread(self, breaking=True) or (wait and StandIn.own_thread(self)):
            StandIn.faults.append("shutdown from its own thread (CPython: waits for itself)")
        with StandIn.lock:
            self.shut.append((wait, cancel_futures))
            self._executor_manager_thread = None        # (CPython drops its references at the end of a shutdown)
            if StandIn.procs:
                self._processes = None
            if cancel_futures:
                for j in self.left():
                    if not j[4]:
                        j[0].cancel()
            self.settle()
        if wait:                    # (another thread ends its jobs)
            import time
            deadline = time.monotonic() + 30
            while self.left() and time.monotonic() < deadline:
                time.sleep(0.001)


@contextlib.contextmanager
def stand_in():
    """pools with StandIn executors, no queue thread (RespawningPool._THREAD: the test runs _pump itself) and no
    memory watch thread; the stopped bursts listed meanwhile forgotten after."""
    StandIn.made, StandIn.faults, StandIn.born_broken, StandIn.procs, StandIn.gap = [], [], False, False, None
    StandIn.mgr_fails = StandIn.submit_fails = StandIn.mgr_interrupt = 0
    StandIn.fail_as = OSError
    with pools._L:
        before = list(pools._draining)
    try:
        with unittest.mock.patch.object(pools, "ProcessPoolExecutor", StandIn), \
                unittest.mock.patch.object(pools.RespawningPool, "_THREAD", False), \
                unittest.mock.patch.object(pools.RespawningPool, "_mem_watch", lambda self: None), \
                unittest.mock.patch.object(pools, "_kill", lambda q: q.kill(), create=True):
            yield StandIn
    finally:
        with pools._L:
            pools._draining[:] = [d for d in pools._draining if d in before]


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


class BacklogTest(unittest.TestCase):
    """backlog: a worker sees how many of its pool's jobs wait for a process."""

    def test_a_worker_sees_the_jobs_waiting_behind_it(self):
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            p.submit(abs, -1).result(timeout=60)                # (the process up)
            first = p.submit(time.sleep, 1.0)
            seen = p.submit(pools.backlog)
            behind = p.submit(time.sleep, 0.0)
            self.assertGreaterEqual(seen.result(timeout=60), 1, "the job behind it waits")
            behind.result(timeout=60)
            first.result(timeout=60)
            self.assertEqual(p.submit(pools.backlog).result(timeout=60), 0, "none waiting")
            self.assertEqual(p.waiting.value, 0)
        finally:
            p.shutdown()
        self.assertEqual(pools.backlog(), 0, "outside a worker: none")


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

    def test_idle_jobs_give_way_until_a_process_is_free_or_their_wait_is_over(self):
        """submit_idle: not beside the other jobs while every process has one (the AI road graph behind the road
        geotiles), handed over when one is free, or once it waited its wait_s."""
        import time
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        try:
            p.submit(time.sleep, 0.1).result(timeout=30)        # (the process started)
            busy = [p.submit(time.sleep, 0.6) for _ in range(3)]
            idle = p.submit_idle(30.0, abs, -4)
            time.sleep(0.5)
            self.assertFalse(idle.running() or idle.done(), "every process busy: it waits")
            self.assertEqual(idle.result(timeout=30), 4)        # (the busy jobs done: a free process)
            self.assertTrue(all(f.done() for f in busy))
            busy = [p.submit(time.sleep, 0.8) for _ in range(4)]
            t0 = time.monotonic()
            hurried = p.submit_idle(0.3, abs, -5)               # (waited 0.3 s: beside them now)
            while not hurried.running() and not hurried.done() and time.monotonic() - t0 < 10.0:
                time.sleep(0.05)
            self.assertLess(time.monotonic() - t0, 2.5)
            self.assertFalse(busy[-1].done(), "handed over while the others still queue")
            self.assertEqual(hurried.result(timeout=30), 5)
            with self.assertRaises(ZeroDivisionError):
                p.submit_idle(0.0, divmod, 1, 0).result(timeout=30)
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


class LateShutdownTest(unittest.TestCase):
    """Codex r248e P2 (found on the head before tq257; the same two shapes were in the rewrite)."""

    def test_a_later_shutdown_still_waits_for_the_processes(self):
        """shutdown(wait=False) made the executor forget its own thread, so a later shutdown(wait=True) joined nothing
        and came back while the processes were still ending."""
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        self.assertEqual(p.submit(abs, -1).result(timeout=60), 1)
        manager, procs = p._pool._executor_manager_thread, pools._procs(p._pool)
        self.assertTrue(manager.is_alive() and len(procs) == 1)
        p.shutdown(wait=False)
        p.shutdown(wait=True)
        self.assertFalse(manager.is_alive(), "waited for")
        self.assertFalse(any(q.is_alive() for q in procs))

    def test_a_queue_thread_that_cannot_start_strands_no_job(self):
        """The queue's thread stored before its start(): one that failed to start was taken for running by every
        later submit, whose jobs nobody handed over (Codex r248e). Then started by the first waiting job under _L
        (r248f: no thread started under _L). Now started with the pool, outside _L: a pool whose queue thread cannot
        start is not made at all (its caller's error), so no job ever waits without one."""
        real = threading.Thread.start

        def no_queue_thread(t):         # (the pools' queue threads alone: the executor's own still start)
            if t.name.endswith("-queue"):
                raise RuntimeError("can't start new thread")
            return real(t)
        with unittest.mock.patch.object(threading.Thread, "start", no_queue_thread):
            with self.assertRaises(RuntimeError):
                pools.RespawningPool("test", 1, mp_context=SPAWN, tasks_per_child=5)
            with self.assertRaises(RuntimeError):
                pools.RespawningPool("test", 1, mp_context=SPAWN, over_limit_gate=True)
            plain = pools.RespawningPool("test", 1, mp_context=SPAWN)     # (no queue: none needed)
        self.addCleanup(plain.shutdown)
        self.assertIsNone(plain._thread)
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, tasks_per_child=5)
        self.addCleanup(p.shutdown, wait=False, cancel_futures=True)
        self.assertTrue(p._thread.is_alive(), "started with the pool")
        self.assertEqual((p.submit(abs, -1).result(timeout=60), plain.submit(abs, -2).result(timeout=60)), (1, 2))


class ThreadStartTest(unittest.TestCase):
    """Every thread pools.py starts (rule 7's sweep): stored only once started, and one that cannot start fails its
    caller and leaves nothing running or waiting (no job taken for handed over by a thread that never ran, no
    executor or started thread of a pool that was not made)."""

    def setUp(self):
        import budget
        self.real = threading.Thread.start
        self.made = []
        real_make = pools.RespawningPool._make

        def make(pool):
            ex = real_make(pool)
            self.made.append(ex)
            return ex
        for patch in (unittest.mock.patch.object(pools.RespawningPool, "_make", make),
                      unittest.mock.patch.object(pools.RespawningPool, "WATCH_S", 0.05),
                      unittest.mock.patch.object(budget, "ROTATE_CHECK_S", 0.05)):
            patch.start()
            self.addCleanup(patch.stop)

    def failing(self, suffix, prefix="ts-"):
        real = self.real

        def start(t):
            if t.name.startswith(prefix) and t.name.endswith(suffix):
                raise RuntimeError("can't start new thread")
            return real(t)
        return unittest.mock.patch.object(threading.Thread, "start", start)

    def assert_nothing_left(self, what):
        import time
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            left = [t.name for t in threading.enumerate() if t.name.startswith("ts-")]
            if not left:
                break
            time.sleep(0.02)
        self.assertEqual(left, [], f"{what}: its threads still running")
        self.assertTrue(self.made, what)
        self.assertEqual([ex._shutdown_thread for ex in self.made], [True] * len(self.made),
                         f"{what}: an executor of a pool not made left open")
        self.made.clear()

    def test_a_pool_whose_thread_cannot_start_leaves_nothing_running(self):
        cases = [("-queue", lambda: pools.RespawningPool("ts-q", 1, mp_context=SPAWN, tasks_per_child=5)),
                 (" watchdog", lambda: pools.RespawningPool("ts-w", 1, mp_context=SPAWN, hung_s=60,
                                                            over_limit_gate=True)),
                 (" memory", lambda: pools.RespawningPool("ts-m", 1, mp_context=SPAWN, hung_s=60,
                                                          tasks_per_child=5)),
                 (" reaper", lambda: pools.ElasticPool("ts-e", 1, 2, mp_context=SPAWN, tasks_per_child=5)),
                 ("-slot1", lambda: pools.SlotPool(None, "ts-s", 3, mp_context=SPAWN, hung_s=60)),
                 (" memory", lambda: pools.SlotPool(None, "ts-t", 3, mp_context=SPAWN))]
        for suffix, make in cases:
            with self.subTest(suffix), self.failing(suffix):
                with self.assertRaises(RuntimeError):
                    make()
            self.assert_nothing_left(suffix)

    def test_a_low_thread_that_cannot_start_strands_no_job(self):
        """submit_low's thread was stored before its start(): one that failed was taken for running by every later
        submit_low, whose jobs nobody handed over (the queue thread's bug of r248e, a sibling site)."""
        p = pools.RespawningPool("tl-low", 1, mp_context=SPAWN)
        self.addCleanup(p.shutdown, wait=False, cancel_futures=True)
        with self.failing("-low", "tl-"):
            with self.assertRaises(RuntimeError):
                p.submit_low(abs, -1)
            with self.assertRaises(RuntimeError):
                p.submit_low_lazy(abs, lambda: ((-2,), {}))
        self.assertIsNone(p._low_thread)
        self.assertEqual(len(p._low), 0, "the job its caller got the error for not left queued")
        self.assertEqual(p.submit_low(abs, -3).result(timeout=60), 3)
        self.assertTrue(p._low_thread.is_alive())


class ThreadEndTest(unittest.TestCase):
    """The threads a pool starts end with it: submit_low's and an ElasticPool's reaper looped for good after the pool
    was shut down (a thread kept for every pool made)."""

    def test_the_low_and_reaper_threads_end_with_their_pool(self):
        p = pools.RespawningPool("te-low", 1, mp_context=SPAWN)
        self.assertEqual(p.submit_low(abs, -1).result(timeout=60), 1)
        low = p._low_thread
        p.shutdown()
        low.join(10)
        self.assertFalse(low.is_alive(), "submit_low's thread kept after shutdown")
        self.assertIsNone(p._low_thread)
        with self.assertRaises(RuntimeError):       # (a later one: a thread again, its caller given the error)
            p.submit_low(abs, -2).result(timeout=30)
        with unittest.mock.patch.object(pools, "REAP_CHECK_S", 0.05):
            e = pools.ElasticPool("te-e", 1, 1, mp_context=SPAWN)
            reaper = [t for t in threading.enumerate() if t.name == "te-e reaper"]
            self.assertEqual(len(reaper), 1)
            self.assertEqual(e.submit(abs, -3).result(timeout=60), 3)
            e.shutdown()
            reaper[0].join(10)
        self.assertFalse(reaper[0].is_alive(), "the reaper kept after shutdown")


class ExecutorThreadsTest(unittest.TestCase):
    """CPython's own threads behind a ProcessPoolExecutor (3.12, 3.14), Codex r259-ram P1: its manager thread that
    cannot start. (P2 5, a done callback on its queue feeder thread or on two slot loops shutting the pool down
    waiting, is a stated residual: tq259 cut-back, p259-ram.md.)"""

    def _manager_fails_once(self):
        import concurrent.futures.process as cfp
        real, left = cfp._ExecutorManagerThread.start, [1]

        def start(t):
            if left:
                left.pop()
                raise RuntimeError("can't start new thread")
            return real(t)
        return unittest.mock.patch.object(cfp._ExecutorManagerThread, "start", start)

    def _shut(self, p):
        t = threading.Thread(target=p.shutdown, daemon=True)
        t.start()
        t.join(60)
        self.assertFalse(t.is_alive(), "shutdown(wait=True) never came back")

    def test_a_manager_that_cannot_start_strands_no_job(self):
        """CPython's first submit queues the job (and may start a process) before it stores and starts its manager
        thread; a start() that raises leaves that thread stored, never started, and the executor not broken: every
        later submit returned a future nobody would ever hand to a process. The job whose submit met it is
        BrokenProcessPool (its submit was called: never handed to a second executor, Codex r259c-ram P1), the later
        ones go to a new executor, and the processes the first one started end."""
        for kw in ({}, {"tasks_per_child": 5}):
            with self.subTest(**kw):
                p = pools.RespawningPool("tm", 1, mp_context=SPAWN, **kw)
                first, a = p._pool, None
                try:
                    with self._manager_fails_once():
                        try:
                            a = p.submit(abs, -1)
                        except BrokenProcessPool as e:
                            a = e
                        procs = list((first._processes or {}).values())
                        b = p.submit(abs, -2)
                        self.assertEqual(b.result(timeout=30), 2, "a job behind a manager that never started")
                    if isinstance(a, concurrent.futures.Future):        # (tasks_per_child: queued, failed there)
                        self.assertRaises(BrokenProcessPool, a.result, timeout=30)
                    else:
                        self.assertIsInstance(a, BrokenProcessPool)
                finally:
                    self._shut(p)
                self.assertIsNot(p._pool, first)
                self.assertFalse([q for q in procs if q.is_alive()], "a process of the executor left running")

    def test_an_orphan_ends_without_a_new_executor_or_a_later_submit(self):
        """Codex r259b-ram P2: a process started, the manager thread did not, the renewal was refused (RESPAWN_S, or no
        spare could be made) and no job came after: the poisoned executor stayed in use and open, its idle process
        never got its exit sentinel (no manager to send it), and multiprocessing's exit handler joins it. It is shut
        down and its process killed at once, whether or not a new executor could be made."""
        import time
        p = pools.RespawningPool("tm", 1, mp_context=SPAWN)
        first = p._pool
        try:
            p._last = time.monotonic()      # (renewal refused)
            with self._manager_fails_once(), self.assertRaises(BrokenProcessPool):
                p.submit(abs, -1)
            self.assertIs(p._pool, first, "no new executor (refused)")
            procs = list(p._cell.procs.values())
            self.assertTrue(procs, "a process had started (spawn: in the submit, before the manager)")
            deadline = time.monotonic() + 30
            while any(q.is_alive() for q in procs) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse([q for q in procs if q.is_alive()], "the orphan's process left running")
            self.assertTrue(p._cell.down and p._cell.orphan)
        finally:
            self._shut(p)

    def test_a_failed_orphan_kill_is_tried_again(self):
        """The one kill of an orphan's process that failed is made again at the pool's next look (_look, its watch
        threads), not left until exit."""
        with stand_in() as ex:
            ex.procs, ex.mgr_fails = True, 1
            p = pools.RespawningPool("orphan", 1)
            p._last = __import__("time").monotonic()    # (renewal refused)
            real, fails = _Proc.kill, [1]

            def kill(q):
                if fails:
                    fails.pop()
                    raise OSError("stand-in: kill failed")
                real(q)
            with unittest.mock.patch.object(_Proc, "kill", kill):
                with self.assertRaises(BrokenProcessPool):
                    p.submit(abs, -1)
                q = p._pool.workers[0]
                self.assertEqual((p._cell.down, p._cell.orphan, q._popen.returncode, fails), (True, True, None, []))
                p._look()
            self.assertIsNotNone(q._popen.returncode, "killed at the next look")
            self.assertEqual(ex.faults, [])
            p.shutdown(wait=False)


class AmbiguousSubmitTest(unittest.TestCase):
    """Codex r259b-ram / r259c-ram P1: CPython's submit queues the job, may start a process, then stores and starts the
    executor's manager thread. A submit that raises after the first step (any exception, BrokenProcessPool included:
    a custom reducer raises it after the job is queued), or returns with the manager not running, leaves the job
    queued in that executor: it runs there if that manager ever runs (a start() interrupted after the thread was
    launched runs later). Only a job the wrapper rejected before calling the executor's submit (its look: broken or
    poisoned) goes to a new executor; any other is BrokenProcessPool to its caller (an interrupt as raised). Never run
    twice by the pool."""

    def test_every_case_runs_a_job_once_at_most(self):
        """The whole matrix: where A's job met its executor (broken before its look; a process that could not start,
        before the manager is stored, raising OSError or BrokenProcessPool; the manager's start), whether an earlier
        job had started the manager, whether a process had started, whether another job B was already past its look
        at the executor (counted on its way, then submitting after A's failure). Each case, for A and B: ran at most
        once; got a future exactly when rejected before the executor's submit (A, broken: run once on the new
        executor) or dispatched by it; else BrokenProcessPool (cause kept), run once exactly when the old executor's
        manager runs; the old executor shut down, its processes ended; no fault."""
        real_unusable = pools._Cell.unusable
        cases = [(w, s, k, o) for w in ("broken", "spawn", "spawn-bpp", "manager") for s in (False, True)
                 for k in (False, True) for o in (False, True)
                 if not (w == "manager" and s) and not (w == "broken" and o)]
        self.assertEqual(len(cases), 24)
        for where, started, worker, other in cases:
            with self.subTest(where=where, started=started, worker=worker, other=other), stand_in() as ex:
                ex.procs = worker
                ran, past = collections.Counter(), []

                def unusable(c):        # (B already past its look when A poisoned the executor)
                    if past and c is past[0]:
                        past.pop()
                        return False
                    return real_unusable(c)
                with unittest.mock.patch.object(pools._Cell, "unusable", unusable):
                    p = pools.RespawningPool("amb", 2)
                    if started:
                        p.submit(_ran, ran, "j0", 0)
                    old, b, got = p._pool, [], {}
                    if other:
                        def admit():
                            with pools._L:
                                b.append(p._admit(_ran, (ran, "B", 2), {}))
                        ex.gap = admit
                    if where == "broken":
                        if started:
                            old.die()
                        else:
                            old._broken = True
                    elif where == "manager":
                        ex.mgr_fails = 1
                    else:
                        ex.submit_fails = 1
                        ex.fail_as = BrokenProcessPool if where == "spawn-bpp" else OSError
                    try:
                        got["A"] = p.submit(_ran, ran, "A", 1)
                    except BrokenProcessPool as e:
                        got["A"] = e
                    self.assertEqual(len(b), int(other))
                    if b:
                        past.append(b[0][0])
                        try:
                            got["B"] = p._handover(b[0])
                        except BrokenProcessPool as e:
                            got["B"] = e
                    while any(e.finish() for e in list(ex.made)):
                        pass
                self.assertEqual(isinstance(got["A"], concurrent.futures.Future), where == "broken", got["A"])
                for x, v in (("A", 1), ("B", 2)) if other else (("A", 1),):
                    self.assertLessEqual(ran[x], 1, f"{x} ran twice")
                    if isinstance(got[x], concurrent.futures.Future):
                        self.assertEqual((got[x].result(timeout=0), ran[x]), (v, 1))
                    else:
                        self.assertIsNotNone(got[x].__cause__, "the submit's own error kept")
                        self.assertEqual(ran[x], int(old.dispatching()), f"{x}: runs where it was queued, or not")
                self.assertTrue(old.shut, "the old executor shut down")
                self.assertFalse([q for q in old.workers if q._popen.returncode is None], "its process left")
                self.assertEqual(ex.faults, [])
                p.shutdown(wait=False)

    def test_an_interrupted_manager_start_that_runs_later_runs_the_job_once(self):
        """Codex r259c-ram P1: A's process could not start (A queued, no manager stored); B, past its look, enters the
        same executor and launches the manager thread, but a KeyboardInterrupt unwinds its start() before the thread
        runs. B's interrupt is its caller's as raised; A, whose submit was called, is BrokenProcessPool and not given
        to a new executor: the launched thread runs later and runs A and B there, once each (before: A replayed on a
        new executor ran twice)."""
        with stand_in() as ex:
            ran, got = collections.Counter(), {}
            p = pools.RespawningPool("amb", 2)
            old = p._pool
            real = old.submit

            def submit(*a, **k):
                try:
                    return real(*a, **k)
                except OSError:
                    ex.mgr_interrupt = 1
                    try:
                        got["B"] = p.submit(_ran, ran, "B", 2)
                    except KeyboardInterrupt as e:
                        got["B"] = e
                    raise
            old.submit, ex.submit_fails = submit, 1
            try:
                got["A"] = p.submit(_ran, ran, "A", 1)
            except BrokenProcessPool as e:
                got["A"] = e
            old.mgr.bootstrap()         # (after A's decision)
            while any(e.finish() for e in list(ex.made)):
                pass
            self.assertIsInstance(got["B"], KeyboardInterrupt)
            self.assertEqual((ran["A"], ran["B"]), (1, 1), "each job once")
            self.assertIsInstance(got["A"], BrokenProcessPool)
            self.assertTrue(old.shut and p._cell.ex is not old)
            self.assertEqual(ex.faults, [])
            p.shutdown(wait=False)

    def test_an_interrupted_manager_start_runs_the_job_once_real(self):
        """The same with real CPython (spawn): the manager thread whose start() B's interrupt unwound is started
        after A's decision (as the launched OS thread bootstraps late). A's runs are counted as files: one."""
        import concurrent.futures.process as cfp
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="amb-")
        self.addCleanup(shutil.rmtree, d, True)
        p = pools.RespawningPool("amb", 1, mp_context=SPAWN)
        old, got, held, fails = p._pool, {}, [], [1]
        real_spawn, real_start = cfp.ProcessPoolExecutor._spawn_process, cfp._ExecutorManagerThread.start
        real_submit, real_shut = old.submit, p._shut_cell

        def spawn(ex):
            if fails:
                fails.pop()
                raise OSError("no process")
            return real_spawn(ex)

        def start(t):
            if not held:
                held.append(t)
                raise KeyboardInterrupt
            return real_start(t)

        def submit(*a, **k):
            try:
                return real_submit(*a, **k)
            except OSError:
                try:
                    got["b"] = p.submit(abs, -2)
                except KeyboardInterrupt as e:
                    got["b"] = e
                raise

        def shut(cell):
            if held and not pools._started(held[0]):
                real_start(held[0])     # (after A's decision: the launched thread runs)
            return real_shut(cell)
        old.submit, p._shut_cell = submit, shut
        try:
            with unittest.mock.patch.object(cfp.ProcessPoolExecutor, "_spawn_process", spawn), \
                    unittest.mock.patch.object(cfp._ExecutorManagerThread, "start", start):
                try:
                    a = p.submit(tempfile.mkstemp, dir=d)
                except BrokenProcessPool:
                    a = None
                if a is not None:
                    a.result(timeout=60)
        finally:
            t = threading.Thread(target=p.shutdown, daemon=True)
            t.start()
            t.join(60)
        self.assertFalse(t.is_alive(), "shutdown(wait=True) never came back")
        self.assertIsInstance(got["b"], KeyboardInterrupt)
        self.assertTrue(held and pools._started(held[0]), "the interrupted manager ran later")
        self.assertEqual(len(os.listdir(d)), 1, "A ran in two executors")
        self.assertIsNone(a, "an ambiguous job is its caller's error")

    def test_a_racing_submit_starting_the_manager_runs_the_job_once(self):
        """Real CPython (spawn): A's first process cannot start (its job queued, no manager stored); B, already past
        its look, submits after A and starts the manager, which runs A's queued job. A replayed on a new executor ran
        twice (two processes; Codex reproduced it with two pids). Now A is BrokenProcessPool, run once (the old
        executor's)."""
        import concurrent.futures.process as cfp
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="amb-")
        self.addCleanup(shutil.rmtree, d, True)
        p = pools.RespawningPool("amb", 1, mp_context=SPAWN)
        old, got = p._pool, {}
        real_submit, real_spawn, real_renewed = old.submit, cfp.ProcessPoolExecutor._spawn_process, p._renewed
        b_in, b_go, fails = threading.Event(), threading.Event(), [1]

        def spawn(ex):
            if fails:
                fails.pop()
                raise OSError("no process")
            return real_spawn(ex)

        def racing(*a, **k):
            if not b_in.is_set() and "b" not in got:
                got["b"] = None
                threading.Thread(target=lambda: got.update(b=p.submit(abs, -2)), daemon=True).start()
                self.assertTrue(b_in.wait(30), "B never reached the executor")
                return real_submit(*a, **k)
            b_in.set()
            b_go.wait(30)               # (after A's decision: the old code's replay already made)
            return real_submit(*a, **k)

        def renewed(cell, **kw):
            b_go.set()
            return real_renewed(cell, **kw)
        old.submit, p._renewed = racing, renewed
        try:
            with unittest.mock.patch.object(cfp.ProcessPoolExecutor, "_spawn_process", spawn):
                try:
                    a = p.submit(tempfile.mkstemp, dir=d)
                except BrokenProcessPool:
                    a = None
                b_go.set()
                deadline = __import__("time").monotonic() + 60
                while not isinstance(got.get("b"), concurrent.futures.Future) and \
                        __import__("time").monotonic() < deadline:
                    __import__("time").sleep(0.01)
                self.assertEqual(got["b"].result(timeout=60), 2)
                if a is not None:
                    a.result(timeout=60)
            self.assertEqual(len(os.listdir(d)), 1, "A ran in two executors")
            self.assertIsNone(a, "an ambiguous job is its caller's error")
        finally:
            t = threading.Thread(target=p.shutdown, daemon=True)
            t.start()
            t.join(60)


KILLED = -15 if sys.platform == "win32" else -9     # (a killed worker's exitcode: Windows' TerminateProcess is mapped
#                                                    to -SIGTERM by popen_spawn_win32, POSIX SIGKILL)
POSIX_PIPES = "a fake sentinel here is a POSIX pipe fd (Windows sentinels are process handles)"


class KillTest(unittest.TestCase):
    """Codex r259c-ram P2: a kill made by the pool reaches only a worker process of its own, never another process that
    got the worker's pid after another thread (memwatch's active_children, the executor's manager, an orphan's reap)
    collected the worker's exit: _kill, every kill site. Codex r259d-ram P2 1: a kill never silently does nothing:
    only ESRCH or the look (exit collected, sentinel ready) means ended; any other failure of the bound path (pidfd
    open or send, any errno or type) falls through to the fresh look and the kill by pid; a kill refused everywhere is
    a warning, the orphan tracked and killed again until its exit is collected. Signals here reach only fakes or
    workers the test started itself."""

    def _stranger(self):
        """A process that is not the pool's (the one that got the pid; never signalled by the test)."""
        import subprocess
        s = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(lambda: (s.kill(), s.wait()))
        return s

    @staticmethod
    def _worker(pid, ended=True):
        """A multiprocessing worker whose Popen says pid: ended (its sentinel ready: its end of the pipe closed) and
        reaped by another thread that has not stored its exit code yet (returncode None, the pid free for another
        process); or not ended."""
        from multiprocessing import popen_fork
        r, w = os.pipe()
        if ended:
            os.close(w)
        popen = object.__new__(popen_fork.Popen)
        popen.pid, popen.returncode, popen.sentinel, popen.finalizer = pid, None, r, None
        popen.poll = lambda flag=os.WNOHANG: None
        proc = multiprocessing.Process()
        proc._popen = popen
        return proc, (r,) if ended else (r, w)

    def _close(self, fds):
        for fd in fds:
            os.close(fd)

    def _live(self):
        """A worker this test started (spawn), alive until killed."""
        p = SPAWN.Process(target=__import__("time").sleep, args=(120,))
        p.start()
        self.addCleanup(lambda: (p.kill(), p.join()))
        return p

    FAKE_SENTINEL = 1 << 20     # (a fake's sentinel: never read, its looks scripted by _looks)

    @staticmethod
    def _fake(returncode=None, kill=None):
        """A fake worker: its look reads returncode, then its sentinel through _looks' script; its kill by pid a Mock
        (nothing signalled)."""
        import types
        popen = types.SimpleNamespace(pid=987654321, returncode=returncode, sentinel=KillTest.FAKE_SENTINEL,
                                      poll=lambda *a: None)
        proc = type("FakeWorker", (), {})()            # (weakly referable, as a Process is: _kill's warned set)
        proc.pid, proc._popen, proc.kill = 987654321, popen, unittest.mock.Mock(side_effect=kill)
        return proc

    @contextlib.contextmanager
    def _looks(self, script=(), counter=None):
        """The fake sentinel's looks scripted, in order (then "alive" for ever): "exited" (ready), "alive" (not ready),
        "invalid" (an invalid descriptor: CPython's selector reports POLLNVAL as ready), or an exception the probe
        raises. Patched at both the tri-state probes (_look_fd, _look_handle) and multiprocessing.connection.wait (the
        probe before round 14) so a test reads the same on either. counter: a list a "look" is appended to per look."""
        import multiprocessing.connection
        script, fake = list(script), self.FAKE_SENTINEL

        def nxt(fd):
            if fd != fake:
                raise AssertionError("a real sentinel read through the scripted look: %r" % (fd,))
            if counter is not None:
                counter.append("look")
            o = script.pop(0) if script else "alive"
            if isinstance(o, BaseException):
                raise o
            return o

        def tri(fd):
            return {"exited": getattr(pools, "EXITED", "exited"), "alive": getattr(pools, "ALIVE", "alive"),
                    "invalid": getattr(pools, "UNKNOWN", "unknown")}[nxt(fd)]

        def wait(objs, timeout=None):
            fd, = objs
            return [] if nxt(fd) == "alive" else [fd]
        with unittest.mock.patch.object(pools, "_look_fd", tri, create=True), \
                unittest.mock.patch.object(pools, "_look_handle", tri, create=True), \
                unittest.mock.patch.object(multiprocessing.connection, "wait", wait):
            yield

    def _run(self, proc, windows=False, pidfd=True, opened=None, sent=None, closed=None, end_at=None, looks=None):
        """_kill(proc) with the bound path's calls faked: opened / sent / closed, the exception that step raises (None:
        it works); end_at, the step after which the worker's exit is collected ("open", "send"); looks, a fake's
        sentinel looks scripted (_looks; None: a real worker's, not scripted). Returns (result, trace): trace lists
        "look" (scripted ones), "open", "send", "close", "kill" in order."""
        trace, fds, real_close = [], [], os.close

        def open_(pid, *a):
            trace.append("open")
            if end_at == "open":
                proc._popen.returncode = -9
            if opened is not None:
                raise opened
            fd = os.open(os.devnull, os.O_RDONLY)
            fds.append(fd)
            return fd

        def send(fd, sig, *a):
            trace.append("send")
            self.assertIn(fd, fds)
            self.assertEqual(sig, getattr(pools.signal, "SIGKILL", 9))
            if end_at == "send":
                proc._popen.returncode = -9
            if sent is not None:
                raise sent

        def close(fd):
            real_close(fd)
            if fd in fds:
                trace.append("close")
                if closed is not None:
                    raise closed

        kill = proc.kill
        proc.kill = unittest.mock.Mock(side_effect=lambda: (trace.append("kill"), kill())[1])
        scripted = self._looks(looks, trace) if looks is not None else contextlib.nullcontext()
        if looks is None and getattr(proc._popen, "sentinel", None) == self.FAKE_SENTINEL:
            scripted = self._looks((), [])          # (a fake: alive at every look, the looks not traced)
        with scripted, unittest.mock.patch.object(pools, "_WINDOWS", windows, create=True), \
                unittest.mock.patch.object(os, "pidfd_open", open_ if pidfd else None, create=True), \
                unittest.mock.patch.object(pools.signal, "pidfd_send_signal", send, create=True), \
                unittest.mock.patch.object(os, "close", close):
            try:
                result = pools._kill(proc)
            except BaseException as e:      # (a kill never raises: its callers _shut_cell, _after)
                self.fail("_kill raised %r" % (e,))
        self.assertEqual(len(fds), trace.count("close"), "every pidfd opened is closed, once")
        return result, trace

    def test_every_outcome_of_every_kill_path(self):
        """The whole matrix on fakes: (case, faults) -> (result, steps in order)."""
        import errno
        refused = [OSError(errno.EPERM, "seccomp"), OSError(errno.EACCES, "lsm"), OSError(errno.ENOSYS, "filter"),
                   OSError(errno.EINVAL, "x"), OSError(errno.EBADF, "x"), OSError(errno.EMFILE, "no fd"),
                   RuntimeError("not an OSError")]
        gone = OSError(errno.ESRCH, "gone")
        self.assertIsInstance(gone, ProcessLookupError)
        cases = [
            ("bound path works", {}, (True, ["open", "send", "close"])),
            ("ended at the first look", {"returncode": -9}, (False, [])),
            ("ended at the open (ESRCH)", {"opened": gone}, (False, ["open"])),
            ("ended after the open (the look)", {"end_at": "open"}, (False, ["open", "close"])),
            ("ended at the send (ESRCH)", {"sent": gone}, (False, ["open", "send", "close"])),
            ("no pidfd_open", {"pidfd": False}, (True, ["kill"])),
            ("a close that fails after the send", {"closed": OSError(errno.EIO, "x")}, (True, ["open", "send", "close"])),
            ("Windows: the spawn handle", {"windows": True}, (True, ["kill"])),
            ("Windows: ended (handle signalled)", {"windows": True, "returncode": 1}, (False, [])),
        ]
        for e in refused:
            cases += [
                ("open refused %r" % e, {"opened": e}, (True, ["open", "kill"])),
                ("send refused %r" % e, {"sent": e}, (True, ["open", "send", "close", "kill"])),
                ("send refused %r, then ended" % e, {"sent": e, "end_at": "send"}, (False, ["open", "send", "close"])),
                ("send refused %r, close fails" % e, {"sent": e, "closed": OSError(errno.EIO, "x")},
                 (True, ["open", "send", "close", "kill"])),
            ]
        for name, kw, want in cases:
            with self.subTest(name):
                proc = self._fake(returncode=kw.pop("returncode", None))
                self.assertEqual(self._run(proc, **kw), want)
        for pid in (None, 0, -1, "12"):     # (no worker's: os.kill(0 or -1) would signal a process group, everyone)
            for kw in ({}, {"pidfd": False}, {"windows": True}):
                with self.subTest(pid=pid, **kw):
                    proc = self._fake()
                    proc._popen.pid = pid
                    self.assertEqual(self._run(proc, **kw), (False, []))

    LOOKS = ["exited", "alive", "invalid", OSError(errno.ENOMEM, "no memory"), OSError(errno.EBADF, "bad fd"),
             OSError(errno.EINTR, "x"), ValueError("filedescriptor out of range in select()"), RuntimeError("x"),
             MemoryError()]

    @staticmethod
    def _oracle(path, looks, kill):
        """The rule (round 14, Codex r259e-ram P2): a worker is ended only on proof (exit collected, a valid sentinel
        ready, ESRCH); a look that raises or reads an invalid descriptor is unknown. Windows: the spawn handle kills
        whatever the look but a proven end. POSIX: a signal through a pidfd only after a look that saw it ALIVE; the
        kill by pid only after a fresh ALIVE look; an unknown there is withheld and warned. -> (result, steps,
        warnings)."""
        looks = list(looks)

        def look(steps):
            steps.append("look")
            o = looks.pop(0) if looks else "alive"
            return o if o in ("exited", "alive") else "unknown"

        def by_pid(steps):
            steps.append("kill")
            if kill is None:
                return True, steps, 0
            return False, steps, 0 if isinstance(kill, ProcessLookupError) else 1
        steps = []
        if look(steps) == "exited":
            return False, steps, 0
        if path == "windows":
            return by_pid(steps)
        if path != "no pidfd":
            steps.append("open")
            if path != "open refused":
                seen = look(steps)
                if seen == "exited":
                    return False, steps + ["close"], 0
                if seen == "alive":
                    steps.append("send")
                    if path == "pidfd":
                        return True, steps + ["close"], 0
                steps.append("close")
        seen = look(steps)
        if seen == "exited":
            return False, steps, 0
        if seen == "unknown":
            return False, steps, 1
        return by_pid(steps)

    def test_every_look_outcome_on_every_path_against_the_rule(self):
        """Codex r259e-ram P2 (whole matrix): every look (the first, the one after the pidfd, the fresh one before the
        kill by pid) giving each outcome (exited, alive, an invalid descriptor, each exception type the probe can
        raise), on every path (pidfd works, pidfd_open refused, pidfd_send_signal refused, no pidfd, Windows), with
        the kill by pid working / refused / finding the process gone: (result, ordered steps, warnings) as the rule
        says, every pidfd closed once, never an exception. Before round 14 a failed or invalid look read as "ended"
        (no kill, no warning)."""
        paths = {"pidfd": {}, "open refused": {"opened": PermissionError(errno.EPERM, "x")},
                 "send refused": {"sent": PermissionError(errno.EPERM, "x")}, "no pidfd": {"pidfd": False},
                 "windows": {"windows": True}}
        kills = [None, PermissionError(errno.EPERM, "denied"), ProcessLookupError(errno.ESRCH, "gone")]
        bad, n = [], 0
        for (path, kw), looks, kill in itertools.product(paths.items(), itertools.product(self.LOOKS, repeat=3), kills):
            want = self._oracle(path, looks, kill)
            proc = self._fake(kill=kill)
            with unittest.mock.patch.object(pools.log, "warning") as warned:
                got = self._run(proc, looks=looks, **kw)
            n += 1
            if got + (warned.call_count,) != want:
                bad.append((path, looks, kill, got + (warned.call_count,), want))
        self.assertEqual(n, 5 * 9 ** 3 * 3)
        self.assertEqual(bad[:12], [], "%d of %d cases off the rule" % (len(bad), n))

    def test_a_failed_fresh_look_after_a_refused_send_is_warned_not_skipped(self):
        """Codex r259e-ram's reproducer: a worker seen alive twice, pidfd_send_signal refused, the fresh look failing
        (ENOMEM): nothing signalled by pid (its identity unproven), a warning (before: False, no kill, no warning);
        and Windows after a failed look kills through the spawn handle."""
        proc = self._fake()
        with self.assertLogs("earthd.pools", "WARNING") as logs:
            got = self._run(proc, sent=OSError(errno.EPERM, "x"),
                            looks=["alive", "alive", OSError(errno.ENOMEM, "no memory")])
        self.assertEqual(got, (False, ["look", "open", "look", "send", "close", "look"]))
        self.assertEqual(len(logs.records), 1)
        self.assertIn(str(proc._popen.pid), logs.output[0])
        proc = self._fake()
        self.assertEqual(self._run(proc, windows=True, looks=[OSError(errno.ENOMEM, "x")]), (True, ["look", "kill"]))
        proc = self._fake()
        self.assertEqual(self._run(proc, windows=True, looks=["invalid"]), (True, ["look", "kill"]))

    def test_a_worker_without_a_sentinel_is_unknown_never_alive(self):
        """A Popen with no sentinel (returncode None): its end unproven either way: POSIX signals nothing and warns
        (before: read as alive, killed by pid without any proof of identity); its exit code collected: ended."""
        import types
        for kw in ({}, {"pidfd": False}, {"sent": OSError(errno.EPERM, "x")}):
            with self.subTest(**kw):
                proc = self._fake()
                proc._popen.sentinel = None
                with unittest.mock.patch.object(pools.log, "warning") as warned:
                    result, trace = self._run(proc, **kw)
                self.assertFalse(result)
                self.assertNotIn("send", trace)
                self.assertNotIn("kill", trace)
                self.assertEqual(warned.call_count, 1)
        self.assertEqual(pools._look_exit(types.SimpleNamespace(returncode=None, sentinel=None)), pools.UNKNOWN)
        self.assertEqual(pools._look_exit(types.SimpleNamespace(returncode=0, sentinel=None)), pools.EXITED)
        self.assertEqual(pools._look_exit(types.SimpleNamespace()), pools.UNKNOWN)

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_the_posix_look_on_real_descriptors(self):
        """_look_exit on POSIX: a pipe whose write end is open ALIVE, closed EXITED (POLLHUP), a descriptor not open
        UNKNOWN (POLLNVAL; CPython's selector calls it ready), its exit code collected EXITED whatever the sentinel;
        the same through select() where there is no poll() (the closed one refused by _fd_id before the call:
        UNKNOWN)."""
        import select
        import types
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        hup_r, hup_w = os.pipe()
        os.close(hup_w)
        self.addCleanup(os.close, hup_r)
        bad_r, bad_w = os.pipe()
        os.close(bad_r)
        os.close(bad_w)                     # (bad_r: a number no descriptor has now; nothing opens one after it)
        try:
            for name, poll in [("poll", getattr(select, "poll", None)), ("select", None)]:
                if name == "poll" and poll is None:
                    continue
                with self.subTest(name), unittest.mock.patch.object(select, "poll", poll, create=True):
                    def look(fd, rc=None):
                        return pools._look_exit(types.SimpleNamespace(returncode=rc, sentinel=fd))
                    self.assertEqual(look(r), pools.ALIVE)
                    self.assertEqual(look(hup_r), pools.EXITED)
                    self.assertEqual(look(bad_r), pools.UNKNOWN)
                    self.assertEqual(look(bad_r, rc=-9), pools.EXITED)
                    self.assertEqual(look(1 << 20), pools.UNKNOWN)      # (past FD_SETSIZE for select: ValueError)
        finally:
            os.close(w)

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_every_descriptor_is_proven_before_it_is_looked_at(self):
        """Codex r259l-ram P2 (the whole invariant): a look hands select() / poll() only a descriptor proven first (a
        plain int >= 0 naming an open pipe or socket: os.fstat) and still the same one after the call (its device and
        inode); anything else is UNKNOWN whatever the call answers: a closed descriptor; a number past the descriptor
        table but under FD_SETSIZE (Linux's and XNU's select() leave its bit set: "ready"); one past FD_SETSIZE; a
        negative or non-int one; a regular file, a device or a directory (always "ready"); one closed and replaced
        during the look. Both paths (poll(); select() where there is no poll()), each with the call faked to answer
        "ready" (the worst it can say; never called for a descriptor not proven) and real. A live pipe ALIVE, a closed
        pipe or socket EXITED on both; an open pipe past FD_SETSIZE ALIVE through poll(), UNKNOWN through select()."""
        import select
        import socket
        import tempfile
        import types
        real_poll = getattr(select, "poll", None)
        live_r, live_w = os.pipe()
        hup_r, hup_w = os.pipe()
        os.close(hup_w)
        sock_a, sock_b = socket.socketpair()
        sock_b.close()
        swap_r, swap_w = os.pipe()          # (looked at; another pipe's read end put in its place during the look)
        other_r, other_w = os.pipe()
        swap_keep = os.dup(swap_r)
        regular = tempfile.TemporaryFile()
        device = os.open(os.devnull, os.O_RDONLY)
        directory = os.open(os.path.dirname(os.path.abspath(__file__)), os.O_RDONLY)
        high = None
        try:
            high = os.dup2(live_r, 4000)    # (an open pipe past FD_SETSIZE: CPython's select() refuses it)
        except OSError:
            pass
        past_table = next((n for n in range(1000, 1024) if not self._open_fd(n)), None)
        self.assertIsNotNone(past_table, "no free descriptor number between the table and FD_SETSIZE")
        closed_r, closed_w = os.pipe()      # (made last: nothing opens a descriptor after it is closed)
        os.close(closed_r)
        os.close(closed_w)
        mine = [live_r, live_w, hup_r, swap_r, swap_w, other_r, other_w, swap_keep, device, directory]
        self.addCleanup(lambda: [os.close(fd) for fd in mine + ([high] if high is not None else [])])
        self.addCleanup(sock_a.close)
        self.addCleanup(regular.close)
        unproven = [("closed", closed_r), ("past the table", past_table), ("past FD_SETSIZE", 1 << 20),
                    ("negative", -1), ("bool", True), ("float", 3.0), ("str", "3"), ("regular file", regular.fileno()),
                    ("device", device), ("directory", directory)]

        def look(fd):
            return pools._look_exit(types.SimpleNamespace(returncode=None, sentinel=fd))

        paths = [("select", None)] + ([("poll", real_poll)] if real_poll is not None else [])
        for path, poll in paths:
            calls = []

            def faked(during=None):
                """The path's call faked: it answers "ready" for whatever it is given (during: run inside it)."""
                def sel(r, w, x, timeout=None):
                    self.assertEqual(timeout, 0, "a look never waits")
                    calls.append(list(r))
                    if during:
                        during()
                    return list(r), [], []

                class Poll:
                    def register(self, fd, events):
                        calls.append([fd])
                        self.fd = fd

                    def poll(self, timeout=None):
                        if during:
                            during()
                        return [(self.fd, select.POLLIN)]
                if path == "select":
                    return contextlib.ExitStack(), sel
                return unittest.mock.patch.object(select, "poll", Poll), select.select
            for name, fd in unproven:
                for kind in ("faked ready", "real"):
                    with self.subTest(path=path, fd=name, call=kind):
                        if name == "closed":
                            self.assertFalse(self._open_fd(fd), "the closed number was reused")
                        calls.clear()
                        with unittest.mock.patch.object(select, "poll", poll, create=True):
                            if kind == "real":
                                self.assertEqual(look(fd), pools.UNKNOWN)
                                continue
                            cm, sel = faked()
                            with cm, unittest.mock.patch.object(select, "select", sel):
                                self.assertEqual(look(fd), pools.UNKNOWN)
                            self.assertEqual(calls, [], "an unproven descriptor handed to the call")
            with self.subTest(path=path, fd="replaced during the look"):
                with unittest.mock.patch.object(select, "poll", poll, create=True):
                    cm, sel = faked(during=lambda: os.dup2(other_r, swap_r))
                    try:
                        with cm, unittest.mock.patch.object(select, "select", sel):
                            self.assertEqual(look(swap_r), pools.UNKNOWN)
                        self.assertEqual(calls, [[swap_r]])
                    finally:
                        os.dup2(swap_keep, swap_r)
            with self.subTest(path=path, fd="proven"), unittest.mock.patch.object(select, "poll", poll, create=True):
                self.assertEqual(look(live_r), pools.ALIVE)
                self.assertEqual(look(hup_r), pools.EXITED)
                self.assertEqual(look(sock_a.fileno()), pools.EXITED)
                self.assertEqual(look(swap_r), pools.ALIVE)
                if high is not None:
                    self.assertEqual(look(high), pools.UNKNOWN if path == "select" else pools.ALIVE)

    @staticmethod
    def _open_fd(fd):
        try:
            os.fstat(fd)
            return True
        except OSError:
            return False

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_an_invalid_sentinel_select_calls_ready_is_never_ended(self):
        """Codex r259l-ram's reproducer: no poll(), a sentinel number past the descriptor table that select() reports
        ready: before, EXITED and _kill returned False with no signal and no warning (the worker left running,
        silently); now the look is UNKNOWN: nothing signalled (the bound path closes its pidfd, the kill by pid is
        withheld) and one warning, on every POSIX path."""
        import select
        bad = next((n for n in range(1000, 1024) if not self._open_fd(n)), None)
        self.assertIsNotNone(bad)

        def ready(r, w, x, timeout=None):
            return list(r), [], []
        for kw, steps in (({}, ["open", "close"]), ({"pidfd": False}, []),
                          ({"sent": OSError(errno.EPERM, "x")}, ["open", "close"])):
            with self.subTest(**kw):
                proc = self._fake()
                proc._popen.sentinel = bad
                with unittest.mock.patch.object(select, "poll", None, create=True), \
                        unittest.mock.patch.object(select, "select", ready), \
                        unittest.mock.patch.object(pools.log, "warning") as warned:
                    self.assertEqual(self._run(proc, **kw), (False, steps))
                self.assertEqual(warned.call_count, 1)
                proc.kill.assert_not_called()

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_every_poll_answer_and_failure(self):
        """POSIX poll() answers: POLLIN or POLLHUP EXITED; POLLNVAL or POLLERR (alone or with POLLHUP) UNKNOWN; none
        ALIVE; register or poll raising any exception UNKNOWN. (fd: a real pipe, as a look proves one before the call.)"""
        import select
        import types
        if not hasattr(select, "poll"):
            self.skipTest("no poll() here")
        fd, w = os.pipe()
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, w)
        answers = [([(fd, select.POLLIN)], pools.EXITED), ([(fd, select.POLLHUP)], pools.EXITED),
                   ([(fd, select.POLLIN | select.POLLHUP)], pools.EXITED), ([(fd, select.POLLNVAL)], pools.UNKNOWN),
                   ([(fd, select.POLLERR)], pools.UNKNOWN), ([(fd, select.POLLERR | select.POLLHUP)], pools.UNKNOWN),
                   ([(fd, select.POLLNVAL | select.POLLIN)], pools.UNKNOWN), ([], pools.ALIVE)]
        for e in self.LOOKS[3:]:
            answers += [(e, pools.UNKNOWN), (("register", e), pools.UNKNOWN)]
        for answer, want in answers:
            with self.subTest(answer=answer):
                class Poll:
                    def register(self, f, events):
                        if isinstance(answer, tuple) and answer[0] == "register":
                            raise answer[1]

                    def poll(self, timeout=None):
                        self_t = timeout
                        assert self_t == 0, "a look never waits"
                        if isinstance(answer, BaseException):
                            raise answer
                        return answer if isinstance(answer, list) else []
                with unittest.mock.patch.object(select, "poll", Poll):
                    self.assertEqual(pools._look_exit(types.SimpleNamespace(returncode=None, sentinel=fd)), want)

    def test_the_windows_look(self):
        """Windows (faked anywhere): the handle signalled EXITED, not ALIVE, the wait raising any exception
        UNKNOWN."""
        import multiprocessing.connection
        import types
        h = 4242
        for answer, want in [([h], pools.EXITED), ([], pools.ALIVE)] + [(e, pools.UNKNOWN) for e in self.LOOKS[3:]]:
            with self.subTest(answer=answer):
                def wait(objs, timeout=None):
                    self.assertEqual((list(objs), timeout), ([h], 0))
                    if isinstance(answer, BaseException):
                        raise answer
                    return answer
                with unittest.mock.patch.object(pools, "_WINDOWS", True), \
                        unittest.mock.patch.object(multiprocessing.connection, "wait", wait):
                    self.assertEqual(pools._look_exit(types.SimpleNamespace(returncode=None, sentinel=h)), want)

    def test_an_orphan_with_an_unreadable_look_stays_tracked_and_warned_once(self):
        """An orphan whose sentinel cannot be read (POSIX, every look unknown): never signalled (identity
        unproven), one warning, its cell kept in _old and looked at again at every look; dropped once its exit
        code is collected."""
        import types
        proc = self._fake()
        p = pools.RespawningPool("kill", 1)
        c = pools._Cell(types.SimpleNamespace(_processes={proc.pid: proc}))
        c.down = c.orphan = True
        c.closing, c.sent = False, False
        opened = []
        try:
            with pools._L:
                p._old.append(c)
            with unittest.mock.patch.object(pools, "_WINDOWS", False), \
                    unittest.mock.patch.object(os, "pidfd_open", lambda pid: opened.append(pid) or os.open(
                        os.devnull, os.O_RDONLY), create=True), \
                    unittest.mock.patch.object(pools.signal, "pidfd_send_signal", unittest.mock.Mock(), create=True) \
                    as send, self._looks(["invalid"] * 30), unittest.mock.patch.object(pools.log, "warning") as warned:
                for _ in range(3):
                    p._look()
                    self.assertIn(c, p._old, "a worker not proven ended stays tracked")
                self.assertEqual(len(opened), 3, "looked at again at every look")
                send.assert_not_called()
                proc.kill.assert_not_called()
                self.assertEqual(warned.call_count, 1)
                proc._popen.returncode = -9
                p._look()
            self.assertNotIn(c, p._old)
        finally:
            with pools._L:
                if c in p._old:
                    p._old.remove(c)
            p.shutdown(wait=False)

    def test_concurrent_refusals_warn_once(self):
        """Codex r259e-ram P3: two threads (watchdog, memory watcher, shutdown) refused at once for the same worker
        claim its warning atomically: one warning. The claim's membership test is held open until the other thread
        could reach it too (0.5 s at most)."""
        import time
        import weakref
        proc = self._fake(kill=PermissionError(errno.EPERM, "denied"))
        inside, both = [], threading.Event()

        class Slow(weakref.WeakSet):
            def __contains__(self, item):
                seen = super().__contains__(item)       # (read, then held: the other thread's insert comes after)
                inside.append(1)
                if len(inside) >= 2:
                    both.set()
                both.wait(0.5)
                return seen
        results = []
        with unittest.mock.patch.object(pools, "_unkilled", Slow()), \
                unittest.mock.patch.object(pools, "_WINDOWS", True), self._looks(), \
                unittest.mock.patch.object(pools.log, "warning") as warned:
            ts = [threading.Thread(target=lambda: results.append(pools._kill(proc))) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        self.assertEqual(results, [False, False])
        self.assertEqual(warned.call_count, 1)

    def test_a_kill_refused_everywhere_is_warned_once_and_never_raises(self):
        """pidfd refused and the kill by pid refused too (a sandbox; Windows: TerminateProcess denied): False, one
        warning per process (an orphan is killed again at every look), never an exception; a kill by pid that finds
        the process gone (ProcessLookupError) is an end, not a warning."""
        import errno
        for name, kw in [("POSIX", {"opened": PermissionError(errno.EPERM, "x")}), ("Windows", {"windows": True}),
                         ("no pidfd", {"pidfd": False})]:
            with self.subTest(name):
                proc = self._fake(kill=PermissionError(errno.EPERM, "denied"))
                with self.assertLogs("earthd.pools", "WARNING") as logs:
                    self.assertEqual(self._run(proc, **kw)[0], False)
                self.assertEqual(len(logs.records), 1)
                with self.assertNoLogs("earthd.pools", "WARNING"):
                    self.assertEqual(self._run(proc, **kw)[0], False)
                proc = self._fake(kill=ProcessLookupError(errno.ESRCH, "gone"))
                with self.assertNoLogs("earthd.pools", "WARNING"):
                    self.assertEqual(self._run(proc, **kw)[0], False)

    def test_windows_never_takes_a_pidfd(self):
        """Windows: the spawn handle alone (multiprocessing's kill), whatever os offers."""
        proc = self._fake()
        self.assertEqual(self._run(proc, windows=True), (True, ["kill"]))

    def test_an_orphan_is_tracked_and_killed_again_until_its_exit_is_collected(self):
        """An orphan's kill refused (every path): its cell stays in _old and the next look kills again; once killed
        and its exit collected, the cell is settled and dropped."""
        import errno
        import types
        tries = []

        def kill():
            tries.append(1)
            if len(tries) == 1:
                raise PermissionError(errno.EPERM, "denied")
            proc._popen.returncode = -9     # (killed, its exit collected by the next look's reap)
        proc = self._fake(kill=kill)
        p = pools.RespawningPool("kill", 1)
        c = pools._Cell(types.SimpleNamespace(_processes={proc.pid: proc}))
        c.down = c.orphan = True
        c.closing, c.sent = False, False
        try:
            with pools._L:
                p._old.append(c)
            with unittest.mock.patch.object(pools, "_WINDOWS", True, create=True), self._looks():
                with self.assertLogs("earthd.pools", "WARNING"):
                    p._look()
                self.assertEqual(len(tries), 1)
                self.assertIn(c, p._old, "a worker not killed stays tracked")
                p._look()
                self.assertEqual(len(tries), 2)
                p._look()
            self.assertNotIn(c, p._old, "settled once its exit is collected")
            self.assertEqual(len(tries), 2, "nothing signalled once it ended")
        finally:
            with pools._L:
                if c in p._old:
                    p._old.remove(c)
            p.shutdown(wait=False)

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_an_orphans_retry_never_signals_a_reused_pid(self):
        """An orphan's process ended and was reaped elsewhere, its pid now another process's: the next look's kill
        (_retry) signals nothing (before: os.kill by pid, the other process killed)."""
        import time
        import types
        s = self._stranger()
        proc, fds = self._worker(s.pid)
        self.addCleanup(self._close, fds)
        p = pools.RespawningPool("kill", 1)
        c = pools._Cell(types.SimpleNamespace(_processes={s.pid: proc}))
        c.down = c.orphan = True
        c.closing, c.sent = False, False
        try:
            with pools._L:
                p._old.append(c)
            p._look()
            time.sleep(0.2)
            self.assertIsNone(s.poll(), "another process got the kill")
        finally:
            with pools._L:
                p._old.remove(c)
            p.shutdown(wait=False)

    def test_kill_reaches_a_live_worker(self):
        p = self._live()
        self.assertTrue(pools._kill(p))
        p.join(30)
        self.assertEqual(p.exitcode, KILLED)
        self.assertFalse(pools._kill(p), "its exit collected: nothing to signal")

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd")
    def test_an_exit_collected_while_the_handle_is_taken_signals_nothing(self):
        """The worker's exit collected by another thread between the first look and the pidfd (the pid already
        another process's): the look after the pidfd sees it, nothing is signalled."""
        s = self._stranger()
        proc, fds = self._worker(s.pid, ended=False)
        self.addCleanup(self._close, fds)
        real = os.pidfd_open

        def pidfd_open(pid, *a):
            proc._popen.returncode = -9         # (the other reaper's store, made now)
            return real(pid, *a)
        with unittest.mock.patch.object(os, "pidfd_open", pidfd_open):
            self.assertFalse(pools._kill(proc))
        __import__("time").sleep(0.2)
        self.assertIsNone(s.poll(), "another process got the kill")

    @unittest.skipIf(sys.platform == "win32", POSIX_PIPES)
    def test_a_reused_pid_is_never_signalled_on_any_path(self):
        """The worker ended (sentinel ready) and was reaped elsewhere, its pid now another live process's: no path
        signals it (pidfd ok, open refused, send refused, no pidfd)."""
        import errno
        s = self._stranger()
        for name, kw in [("pidfd", {}), ("open refused", {"opened": PermissionError(errno.EPERM, "x")}),
                         ("send refused", {"sent": OSError(errno.ENOSYS, "x")}), ("no pidfd", {"pidfd": False})]:
            with self.subTest(name):
                proc, fds = self._worker(s.pid)
                self.addCleanup(self._close, fds)
                proc.kill = unittest.mock.Mock()
                self.assertEqual(self._run(proc, **kw), (False, []))
        __import__("time").sleep(0.2)
        self.assertIsNone(s.poll(), "another process got the kill")

    def test_a_refused_pidfd_still_kills_a_live_worker(self):
        """pidfd_open refused (a sandbox: EPERM / ENOSYS; no fd left), or pidfd_send_signal refused after a pidfd was
        opened (Codex r259d-ram P2 1: before, nothing was signalled): the look, then the kill by pid; a real worker
        of this test ends either way."""
        import errno
        for name, target, attr in [("open", os, "pidfd_open"), ("send", pools.signal, "pidfd_send_signal")]:
            with self.subTest(name):
                p = self._live()
                with unittest.mock.patch.object(target, attr, unittest.mock.Mock(
                        side_effect=PermissionError(errno.EPERM, "x")), create=True):
                    self.assertTrue(pools._kill(p))
                p.join(30)
                self.assertEqual(p.exitcode, KILLED)

    def test_a_recycle_with_the_signal_refused_still_ends_a_hung_job(self):
        """End to end (Codex r259d-ram P2 1: recycle reported success and left the hung worker and its future): a
        real pool, a hung job, pidfd_send_signal refused: recycle kills the worker by pid, the job ends with
        BrokenProcessPool, the pool works again."""
        import errno
        import time
        p = pools.RespawningPool("kill", 1, mp_context=SPAWN)
        try:
            self.assertEqual(p.submit(abs, -3).result(timeout=60), 3)
            fut = p.submit(time.sleep, 3600)
            time.sleep(1.0)                 # (the job handed to the process started by the first)
            with unittest.mock.patch.object(pools.signal, "pidfd_send_signal", unittest.mock.Mock(
                    side_effect=PermissionError(errno.EPERM, "x")), create=True):
                self.assertTrue(p.recycle("test", force=True))
            with self.assertRaises(BrokenProcessPool):
                fut.result(timeout=30)
            self.assertEqual(p.submit(abs, -4).result(timeout=60), 4)
        finally:
            with pools._L:
                ours = p._procs_now()
            for q in ours:                  # (the workers this test's pool started: none left hung on a failure)
                q.kill()
            p.shutdown()

    def test_every_exit_look_is_the_tri_state_one(self):
        """Codex r259e-ram P2 (sibling sweep): no pool code reads a worker's sentinel or waits on it but _look_exit's
        helpers (one place decides "ended" from it, three-valued); select() / poll() only after _fd_id proved the
        descriptor and checked again after (Codex r259l-ram P2); the two-valued _exited is gone; every "running"
        reader reads the collected exit code alone (_running)."""
        import inspect
        src = inspect.getsource(pools)
        self.assertFalse(hasattr(pools, "_exited"))
        self.assertEqual(src.count('"sentinel"'), 1)
        self.assertIn('getattr(popen, "sentinel", None)', inspect.getsource(pools._look_exit))
        self.assertNotIn(".sentinel", src)
        self.assertEqual(src.count("connection.wait("), 1)
        self.assertIn("connection.wait(", inspect.getsource(pools._look_handle))
        look = inspect.getsource(pools._look_fd).split('"""')[2]
        for call in ("select.select(", ".poll(0)", "register("):
            self.assertEqual(src.count(call), 1, call)
            self.assertIn(call, look)
            # (Codex r259l-ram P2: proven before the call, the same after it)
            self.assertLess(look.index("before = _fd_id(fd)"), look.index(call), call)
            self.assertLess(look.index(call), look.index("_fd_id(fd) == before"), call)
        self.assertEqual(look.count("_fd_id(fd)"), 2)
        self.assertIn("if before is None:\n        return UNKNOWN", look)
        self.assertEqual(src.count("os.fstat("), 1)
        self.assertIn("os.fstat(", inspect.getsource(pools._fd_id))
        for name in ("_kill", "_kill_bound"):
            body = inspect.getsource(getattr(pools, name))
            self.assertNotIn("returncode", body.split('"""')[2], name)    # (ended only through _look_exit / ESRCH)
        self.assertIn("returncode", inspect.getsource(pools._running))
        self.assertIn("_running(p)", inspect.getsource(pools._Cell.running))

    def test_every_kill_site_uses_it(self):
        """No pool code signals a worker by its pid itself: every kill is _kill's."""
        import inspect
        src = inspect.getsource(pools)
        body = src[src.index("def _kill("):]
        body = body[body.index("\n\n\n"):]
        self.assertNotIn(".kill(", body.replace("_kill(", ""))
        self.assertNotIn("p.kill", body)
        self.assertNotIn("os.kill", src)


class BusyTest(unittest.TestCase):
    def test_every_count_read_in_one_lock_step(self):
        """pools.busy (Server.live_busy, the saved areas' gate): every pool's inflight read inside ONE hold of _L, so no
        job moving from one pool's count to another's (a burst started or stopped, rule 2) is missed between the
        reads (Codex r248f P2 6: summed without _L); None skipped; nothing else called."""
        seen = []

        class Counting(pools._StateLock):
            holds = 0

            def acquire(self, *a, **k):
                got = super().acquire(*a, **k)
                Counting.holds += got
                return got

        class Counted:
            def __init__(self, n):
                self.n = n

            @property
            def inflight(self):
                seen.append((lock.held(), Counting.holds))
                return self.n
        lock = Counting()
        with unittest.mock.patch.object(pools, "_L", lock):
            self.assertFalse(pools.busy([Counted(0), None, Counted(0), Counted(0)]))
            self.assertEqual(seen, [(True, 1)] * 3, "one hold for every read")
            seen.clear()
            self.assertTrue(pools.busy([Counted(0), Counted(2)]))
            self.assertEqual(seen, [(True, 2)] * 2)
            self.assertFalse(pools.busy([]))
        self.assertFalse(lock.locked())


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


    def run_code(self, code):
        import subprocess, textwrap
        code = "import sys, os\nsys.path.insert(0, %r)\n" % os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                         "..") + textwrap.dedent(code)
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)

    def test_threads_running_python_meanwhile(self):
        """Hundreds of dumps while 20 threads call and return: faulthandler's own timer, which reads their frames as
        they run, ended the process with a segmentation fault here."""
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.002"
            import pools, threading, time
            src = "def f(a):\\n return [g(a) for _ in range(3)]\\ndef g(a): return a\\nf(1)"
            def rec(k):
                return 0 if k == 0 else 1 + rec(k - 1)
            def work():
                while True:
                    exec(compile(src, "<x>", "exec"), {})
                    rec(12)
                    time.sleep(0)
            for _ in range(20):
                threading.Thread(target=work, daemon=True).start()
            for _ in range(200):
                pools._call(time.sleep, (0.04,), {})
            print("alive", flush=True)
            os._exit(0)
        """)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "alive"), r.stderr[-2000:])
        # (that dumps were written at all; how many of the 200 depends on the machine: 102 to 144 when it was idle)
        self.assertGreater(r.stderr.count("Timeout ("), 20)

    @unittest.skipUnless(sys.platform.startswith("linux"), "a libc call that keeps the GIL")
    def test_a_process_whose_gil_is_held(self):
        """No Python timer runs there: faulthandler's own one tells where it hangs."""
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.2"
            import ctypes, pools
            pools.HUNG_DUMP_STUCK_S = 0.3
            usleep = ctypes.PyDLL(None).usleep
            pools._call(usleep, (900000,), {})
            print("alive")
        """)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "alive"), r.stderr[-2000:])
        self.assertIn("Timeout (0:00:00.500000)!", r.stderr)
        self.assertIn("pools.py", r.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "resource limits")
    def test_without_a_temporary_file(self):
        """No descriptor left (a worker that leaks them), or the disk full: the stacks all the same."""
        for limit in ("RLIMIT_NOFILE, (3, 3)", "RLIMIT_FSIZE, (0, 0)"):
            r = self.run_code("""
                os.environ["BNGE_HUNG_DUMP_S"] = "0.3"
                import faulthandler, pools, resource, signal, tempfile, time
                tempfile.gettempdir()
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.%s)
                print(pools._call(time.sleep, (1.0,), {}))
            """ % limit)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "None"), r.stderr)
            self.assertIn("Timeout (", r.stderr, limit)
            self.assertIn("Thread", r.stderr, limit)

    def test_a_short_job_leaves_nothing_armed(self):
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.3"
            import pools, threading, time
            pools.HUNG_DUMP_STUCK_S = 0.1
            for _ in range(50):
                n = pools._call(abs, (-3,), {})
            print(n)
            time.sleep(0.8)
            print(threading.active_count(), pools._dumper.jobs)
        """)
        # (2: the process's one dump thread, kept, not one a job)
        self.assertEqual((r.returncode, r.stdout.split(), r.stderr), (0, ["3", "2", "[]"], ""))

    def test_a_dump_that_could_not_be_armed_leaves_nothing_behind(self):
        """faulthandler's own timer refused (no thread to be had) after ours was set: the job runs without a dump, and
        none is written long after it ended."""
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.3"
            import faulthandler, pools, time
            def refused(*a, **k):
                raise RuntimeError("unable to start watchdog thread")
            faulthandler.dump_traceback_later = refused
            print(pools._call(abs, (-3,), {}))
            time.sleep(0.8)
        """)
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "3", ""))

    def test_jobs_after_a_pause_and_two_at_once_are_told(self):
        """One thread for every job: it slept past its first job with nothing to wait for, then two jobs at once run
        long: each one's stacks; a short one between them is not told."""
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.4"
            import pools, threading, time
            pools._call(abs, (-3,), {})
            time.sleep(0.8)
            two = [threading.Thread(target=pools._call, args=(time.sleep, (t,), {})) for t in (0.9, 0.9)]
            two[0].start()
            time.sleep(0.1)
            two[1].start()
            for t in two:
                t.join()
            pools._call(abs, (-3,), {})
            time.sleep(0.6)
            print(threading.active_count())
        """)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "2"), r.stderr)
        self.assertEqual(r.stderr.count("Timeout ("), 2, r.stderr)

    @unittest.skipUnless(hasattr(os, "fork"), "fork")
    def test_a_forked_child_has_a_dump_thread_of_its_own(self):
        r = self.run_code("""
            os.environ["BNGE_HUNG_DUMP_S"] = "0.3"
            import pools, time
            pools._call(abs, (-3,), {})
            time.sleep(0.6)     # (the parent's thread asleep in the lock's queue: the child gets a copy of that)
            pid = os.fork()
            if not pid:
                pools._call(abs, (-3,), {})
                time.sleep(0.6)         # (its thread asleep with no job: the next one has to wake it, not the parent's)
                pools._call(time.sleep, (0.8,), {})
                os._exit(0)
            print(os.waitpid(pid, 0)[1])
        """)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0"), r.stderr)
        self.assertEqual(r.stderr.count("Timeout ("), 1, r.stderr)


class RecycleFutTest(unittest.TestCase):
    def test_recycle_on_a_job_is_refused_once_it_is_done(self):
        """recycle(fut=) (the watchdog's, earthd's hung-tile callers): the processes are killed only while the job the
        decision was made on is not done (else they are its successors', healthy: Codex r259-ram P2 6). A cancelled
        future is done: earthd recycles on the hung job BEFORE it cancels it (tq259)."""
        import concurrent.futures as cf
        with stand_in() as ex:
            p = pools.RespawningPool("test", 1)
            a = p.submit(abs, -1)
            self.assertTrue(a.running())
            done, cancelled = cf.Future(), cf.Future()
            done.set_result(1)
            self.assertTrue(cancelled.cancel())
            for f in (done, cancelled):
                p._last = -float("inf")
                self.assertFalse(p.recycle("test", fut=f))
            self.assertEqual((p.respawns, len(ex.made)), (0, 1), "nothing killed, no executor made")
            p._last = -float("inf")
            with self.assertLogs("earthd.pools", "WARNING"):
                self.assertTrue(p.recycle("test", fut=a), "the job still running: recycled")
            self.assertFalse(a.cancel(), "a running job cannot be cancelled: the order earthd keeps")
            self.assertEqual(p.respawns, 1)
            for e in ex.made:
                e.finish()
            p.shutdown(wait=False)
            self.assertEqual(ex.faults, [])


class GateLifecycleTest(unittest.TestCase):
    """Codex r248b P2: the executor replaced (rotate) between a submit's look at it and the submit; a failed handoff's
    callback re-entering shutdown under a lock its thread held; the gate's thread left waiting for good once closed.
    (tq257: the locks those were are one, pools._L, and nothing is called out under it.)"""

    def setUp(self):
        import budget
        saved = getattr(budget, "OVER_LIMIT", False), getattr(budget, "GATE_RELAXED", False)

        def restore():
            budget.OVER_LIMIT, budget.GATE_RELAXED = saved
        self.addCleanup(restore)
        budget.OVER_LIMIT, budget.GATE_RELAXED = True, False

    def _held(self, thread=True):
        """A gated pool whose one slot is taken (a job handed over just now, a count only), a job held at its gate.
        thread False: no queue thread, the test runs _pump."""
        import time
        if not thread:
            patch = unittest.mock.patch.object(pools.RespawningPool, "_THREAD", False)
            patch.start()
            self.addCleanup(patch.stop)
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, over_limit_gate=True)
        self.addCleanup(p.shutdown, wait=False, cancel_futures=True)
        with pools._L:
            p._hand(time.monotonic())
        fut = p.submit(abs, -1)
        self.assertEqual(len(p._held), 1)
        return p, fut

    def test_a_submit_racing_a_rotation_reaches_the_new_executor(self):
        p = pools.RespawningPool("test", 1, mp_context=SPAWN)
        self.addCleanup(p.shutdown)
        old = p._pool
        real = old.submit

        def racing(*a, **k):                # (rotate() between the choice of the executor and its submit)
            old.submit = real
            self.assertTrue(p.rotate("test"))
            return real(*a, **k)
        old.submit = racing
        self.assertEqual(p.submit(abs, -3).result(timeout=60), 3, "no 'cannot schedule new futures after shutdown'")
        self.assertIsNot(p._pool, old)

    def test_a_submit_tries_two_executors_at_most(self):
        """Codex r248c nit: _to_pool said 3 tries at most and made 4. tq257: no executor is shut down under a job on
        its way to it (rule 4), so the retry after "cannot schedule new futures after shutdown" is gone with its
        count: a broken executor is made again once, the second one's error is the caller's, and any other error is
        the caller's at once."""
        with stand_in() as ex:
            p = pools.RespawningPool("test", 1)
            ex.born_broken = ex.made[0]._broken = True
            with self.assertLogs("earthd.pools", "WARNING"):
                with self.assertRaises(BrokenProcessPool):
                    p.submit(abs, -1)
            # (tq259: a broken executor's submit is not called at all, it would raise the same: rule 8)
            self.assertEqual(([e.tries for e in ex.made], p.respawns, p.inflight), ([0, 0], 1, 0))
            self.assertEqual(ex.made[0].shut, [(False, True)], "the broken one shut down")
            ex.born_broken = False
            # (Codex r259-ram / r259c-ram P1: any other error once the executor's submit was called leaves the job
            # queued in it: poisoned, made again as a broken one is for the jobs after it; the job is the caller's at
            # once, as BrokenProcessPool with its cause (callers retry that), never handed to a second executor)
            q = pools.RespawningPool("test", 1)
            ex.submit_fails = 1
            with self.assertLogs("earthd.pools", "WARNING"), self.assertRaises(BrokenProcessPool) as got:
                q.submit(abs, -1)
            self.assertIsInstance(got.exception.__cause__, OSError)
            self.assertEqual((len(ex.made), q.respawns, q.inflight), (4, 1, 0), "made again, not tried there")
            self.assertEqual((ex.made[2].shut, ex.made[3].jobs), ([(False, False)], []), "the poisoned one shut down")
            # (with its manager thread started the job may be queued and run there: BrokenProcessPool to its caller
            # at once (Codex r259b-ram P1: what callers retry), the job not given to another executor too (it would
            # run twice); the executor shut down although no new one may be made yet (P2); the next job gets one)
            r = pools.RespawningPool("test", 1)
            first = r.submit(abs, -1)
            exr = r._pool
            ex.submit_fails = 1
            r._last = __import__("time").monotonic()     # (renewal refused: RESPAWN_S)
            with self.assertRaises(BrokenProcessPool) as got:
                r.submit(abs, -2)
            self.assertIsInstance(got.exception.__cause__, OSError)
            self.assertEqual((r.respawns, r.inflight, r._cell.poisoned), (0, 1, True), "not tried again")
            self.assertEqual(len(exr.jobs), 2, "the job is in the poisoned executor (it runs there, once)")
            self.assertEqual(exr.shut, [(False, False)], "shut down, its jobs still run (RESPAWN_S: none made)")
            r._last = -float("inf")
            with self.assertLogs("earthd.pools", "WARNING"):
                third = r.submit(abs, -3)
            self.assertIsNot(r._pool, exr)
            exr.finish()
            r._pool.finish()
            self.assertEqual((first.result(timeout=0), third.result(timeout=0), r.inflight), (1, 3, 0))
            # (renewal allowed: made again at once for the jobs after it, the ambiguous job still not handed on)
            q = pools.RespawningPool("test", 1)
            q.submit(abs, -1)
            exq, ex.submit_fails = q._pool, 1
            with self.assertLogs("earthd.pools", "WARNING"), self.assertRaises(BrokenProcessPool):
                q.submit(abs, -2)
            self.assertEqual((q.respawns, len(exq.jobs), q._pool.jobs, q._cell.poisoned), (1, 2, [], False))
            self.assertEqual(ex.faults, [])

    def test_a_failed_handoffs_callback_may_shut_the_pool_down(self):
        import threading
        import time
        p, fut = self._held(thread=False)

        def boom(*_a, **_k):
            raise RuntimeError("no executor")
        p._pool.submit = boom
        p._last = time.monotonic()          # (tq259: not made again, RESPAWN_S: the error is the caller's)
        fut.add_done_callback(lambda _f: p.shutdown(wait=False))
        with pools._L:
            p._handed.clear()               # (the slot free again: the held job's turn)
        t = threading.Thread(target=p._pump, daemon=True)
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive(), "the callback's shutdown waited for a lock its own thread held")
        self.assertIsInstance(fut.exception(timeout=0), RuntimeError)
        self.assertEqual((p._state, p.inflight), (pools.SHUT, 0))

    def test_no_cancelled_jobs_callback_runs_under_the_gates_lock(self):
        """Codex r248c P2: shutdown(cancel_futures=True) cancelled the held jobs under the gate's lock. A callback
        shutting the pool down then waited for a second lock while the gate's thread held it waiting for the first.
        Every callback runs with pools._L not held (rule 3), tasks_per_child's queue the same, and may shut the pool
        down itself."""
        p, fut = self._held(thread=False)
        q = pools.RespawningPool("test", 1, mp_context=SPAWN, tasks_per_child=1)
        self.addCleanup(q.shutdown, wait=False, cancel_futures=True)
        gen = q.submit(abs, -1)             # (no queue thread: the job stays queued until shutdown)
        self.assertEqual(len(q._gen), 1)
        seen = {}
        fut.add_done_callback(lambda _f: seen.update(gate=pools._L.held(), again=p.shutdown(wait=False)))
        gen.add_done_callback(lambda _f: seen.update(gen=pools._L.held()))
        p.shutdown(wait=False, cancel_futures=True)
        q.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(fut.cancelled() and gen.cancelled())
        self.assertEqual(seen, {"gate": False, "again": None, "gen": False})
        self.assertEqual((p.inflight, q.inflight, p._state, q._state), (0, 0, pools.SHUT, pools.SHUT))

    def test_the_gate_thread_ends_once_closed(self):
        p, fut = self._held()
        th = p._thread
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
            self.assertIsNone(p._thread, "no queue thread")
            [f.result(timeout=60) for f in futs]
            self.assertLess(time.monotonic() - t0, 0.95, "both processes at once")
        finally:
            p.shutdown()

    def test_the_server_gates_only_its_background_pools(self):
        """earthd's pools: over_limit_gate on the far tiles and the far buildings only (the block lanes, the road
        tiles and the photos are what the player waits for). Not the late pool (Codex r248b P1-3): a short-seat
        block's rebuild goes there (Server.block_pool) and stays in hm_inflight, where a request for the block joins
        its future once its cached copy was evicted, and with BNGE_LIVE_LATE=1 (earthd.LIVE_LATE, off since tq294) a
        live road geotile's retry goes there (short_geo): a held job there was a player's wait behind the gate."""
        import re
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "earthd.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("over_limit_gate=True"), 2)
        gated = set()
        for m in re.finditer(r"over_limit_gate=True", src):
            before = src[:m.start()]
            gated.add(re.findall(r"(far_kw = dict\(|\"[a-z ]+\", )", before)[-1])
        self.assertEqual(gated, {"far_kw = dict(", '"far building", '})
        late = src.index('poolsmod.RespawningPool(\n                "late"')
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
        shutdown". Exactly that interleaving: the executor's shutdown waits for the job on its way (rule 4; the stop
        itself no longer waits, tq257), the job runs."""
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
        real = executor.submit
        self.budget.OVER_LIMIT = True
        running = ex.submit(time.sleep, 0.5)        # (the one job handed over while over the limit)

        def gap(*a, **k):                           # (chosen for this executor, not in it yet)
            in_gap.set()
            go.wait(30)
            return real(*a, **k)
        executor.submit = gap
        held = ex.submit(abs, -7)
        self.assertEqual(len(ex._held), 1)
        self.assertTrue(in_gap.wait(30), "the queue's thread took the held job out once the first was done")
        self.assertEqual(len(ex._held), 0)
        self.assertTrue(held.running(), "out of the gate, not in the executor yet: the gap")
        self.assertTrue(p.stop_burst("over the limit"))
        time.sleep(0.3)
        self.assertEqual(ex._state, pools.DRAINING, "not shut while a job is on its way")
        self.assertFalse(executor._shutdown_thread, "its executor not shut down under the job")
        self.assertGreater(p.draining(), 0, "and counted meanwhile")
        with self.assertRaises(RuntimeError):
            ex.submit(abs, -8)                      # (no new job: refused at once)
        go.set()
        self.assertEqual(held.result(timeout=60), 7, "the job ran: no RuntimeError from a shut-down executor")
        self.assertIsNone(running.result(timeout=60))
        deadline = time.monotonic() + 10
        while not executor._shutdown_thread and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(executor._shutdown_thread, "shut down once the job was in it")
        self.assertEqual(ex._state, pools.SHUT)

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
        """Codex r248b P1-1: stop_burst and the reaper took the burst out of self.extra, then listed it in _draining:
        in between its jobs were in no count (inflight), and neither a new burst (submit's draining check) nor another
        pool's replacement (rotate) saw it. tq257: one step under pools._L; looked at from the first thing either does
        after that step (the burst pool's _pump): counted. Stand-in executors: the jobs stay pending."""
        with stand_in() as made:
            other = pools.RespawningPool("other", 1)
            for how in ("stop", "reap"):
                p = pools.ElasticPool("test", 1, 2, idle_s=0)
                futs = [p.submit(abs, -i) for i in range(3)]        # (one in the base, two in the burst)
                ex = p.extra
                self.assertEqual((p.inflight, p.base.inflight, ex.inflight), (3, 1, 2))
                if how == "reap":                                   # (an idle burst)
                    ex._pool.finish()
                    self.assertEqual((p.inflight, ex.inflight), (1, 0))
                seen = {}
                real = ex._pump

                def paused(*a, p=p, ex=ex, real=real, seen=seen, **k):
                    if not seen:
                        seen.update(extra=p.extra, state=ex._state, inflight=p.inflight, own=p.draining(),
                                    all=pools.bursts_draining(), rotated=other.rotate("test"), new=p.submit(abs, -9))
                    return real(*a, **k)
                ex._pump = paused
                if how == "stop":
                    self.assertTrue(p.stop_burst("test"))
                else:
                    import time
                    p.idle_s, t0 = 1.0, time.monotonic()        # (the reaper's clock: since, DRAIN_BLOCK_S)
                    p.reap_step(t0 - 5.0)
                    self.assertTrue(p.reap_step(t0))
                self.assertEqual((seen["extra"], seen["state"]), (None, pools.DRAINING), how)
                self.assertEqual(seen["inflight"], 3 if how == "stop" else 1, how)
                self.assertGreater(seen["own"], 0, f"{how}: no new burst beside it (submit's check)")
                self.assertGreater(seen["all"], 0, how)
                self.assertFalse(seen["rotated"], f"{how}: no replacement beside it")
                self.assertEqual(other.rotations, 0)
                self.assertIsNone(p.extra, f"{how}: the job submitted meanwhile started no burst")
                self.assertEqual(p.extra_starts, 1)
                self.assertEqual(ex._state, pools.SHUT)
                self.assertEqual(pools.bursts_draining(), 0, f"{how}: no process of its own: forgotten once shut")
                self.assertEqual(p.inflight, 4 if how == "stop" else 2, f"{how}: its jobs counted until done")
                for e in made.made:
                    e.finish()
                self.assertEqual(p.inflight, 0)
                self.assertTrue(all(f.done() for f in futs))
            self.assertEqual(made.faults, [])

    def test_no_rotation_lands_beside_a_burst_stopped_after_its_look(self):
        """Codex r248c P1: rotate() looked at bursts_draining(), then took its lock and replaced the executor: a burst
        stopped in between (a process of its own still finishing) was missed, the replacement's processes started
        beside it, and one aimed at the burst's own pool gave its held jobs to a fresh executor. tq257: the look and
        the replacement are one step under pools._L, so a stop asked for at that moment (as the look returns) waits
        for the whole step and lands after it; and from the stop on there is no replacement, of another pool nor of
        the burst's own (idle or not)."""
        import threading
        for target in ("other", "burst"):
            p = pools.ElasticPool("test", 1, 2, mp_context=SPAWN, idle_s=0)
            self.addCleanup(p.shutdown)
            ex = pools.RespawningPool("test", 2, mp_context=SPAWN)
            ex._burst = True
            self.addCleanup(ex.shutdown)
            other = pools.RespawningPool("other", 1, mp_context=SPAWN)
            self.addCleanup(other.shutdown)
            live = unittest.mock.Mock(pid=4243, _popen=unittest.mock.Mock(returncode=None))  # (finishing its job)
            gone = pools._Cell(unittest.mock.Mock(_processes={live.pid: live}))   # (a replaced executor of its)
            gone.closing, gone.sent, gone.down = False, False, True
            ex._old.append(gone)
            p.extra = ex

            def forget(ex=ex, live=live):
                live._popen.returncode = 0
                with pools._L:
                    pools._draining[:] = [d for d in pools._draining if d.pool is not ex]
            self.addCleanup(forget)
            pool = other if target == "other" else ex
            pool._stock()                           # (its spare executor made before, outside _L: rule 7)
            old = pool._pool
            real, seen, stops = pools._drain_count, [], []

            def look(*a, p=p, real=real, seen=seen, stops=stops, **k):
                n = real(*a, **k)
                if not seen:                        # (rotate's look done: the burst's stop asked for now)
                    seen.append((n, pools._L.held()))
                    stops.append(threading.Thread(target=p.stop_burst, args=("test",), daemon=True))
                    stops[0].start()
                    stops[0].join(0.3)
                    seen.append((stops[0].is_alive(), p.extra is not None))
                return n
            with unittest.mock.patch.object(pools, "_drain_count", look):
                rotated = pool.rotate("test")
                stops[0].join(30)
            self.assertEqual(seen, [(0, True), (True, True)], f"{target}: looked under _L; the stop waited")
            self.assertTrue(rotated, f"{target}: no burst was stopped at its look: the replacement came first")
            self.assertFalse(stops[0].is_alive())
            self.assertIsNone(p.extra)
            new = pool._pool
            self.assertIsNot(new, old)
            self.assertEqual(pools.bursts_draining(), 1, f"{target}: its process still finishing")
            self.assertFalse(pool.rotate("test"), f"{target}: no replacement beside it")
            self.assertFalse(other.rotate("test"))
            self.assertFalse(p.base.rotate("test"))
            self.assertFalse(ex.rotate("test", idle=True), "a stopped burst's own pool: never, idle or not")
            kept = ex._pool
            with self.assertLogs("earthd.pools", "WARNING"):
                self.assertTrue(ex.recycle("test"))
            self.assertIs(ex._pool, kept, "nor an executor made by a recycle of the stopped burst")
            self.assertIs(pool._pool, new, target)
            forget()
            self.assertEqual(pools.bursts_draining(), 0)
            self.assertTrue(other.rotate("test"), "replacements again once it is gone")

    def test_inflight_never_misses_a_burst_started_while_it_counts(self):
        """Codex r248c P2: inflight read the idle burst (extra), then the base. In between the reaper stopped that
        burst (its processes gone), a submit started a new one while the base was busy, and the base's job ended: the
        count was 0 with the new burst at work. tq257: inflight is the pool's own counter (rule 2), no sum to read
        short; that order of events played, the count right after each."""
        with stand_in() as made:
            p = pools.ElasticPool("test", 1, 2, idle_s=0)
            a, b = p.submit(abs, -1), p.submit(abs, -2)     # (the base's job; a burst's)
            old = p.extra
            self.assertEqual((p.inflight, p.base.inflight, old.inflight), (2, 1, 1))
            b.set_result(2)                                 # (not held: the executor's own future)
            self.assertEqual(p.inflight, 1)
            import time
            p.idle_s, t0 = 1.0, time.monotonic()
            p.reap_step(t0 - 5.0)
            self.assertTrue(p.reap_step(t0), "the idle burst stopped")
            self.assertEqual((p.inflight, pools.bursts_draining()), (1, 0), "the old burst's processes gone")
            c = p.submit(abs, -3)                           # (the base busy: a new burst)
            self.assertIsNot(p.extra, old)
            self.assertEqual((p.extra_starts, p.inflight), (2, 2))
            a.set_result(1)                                 # (the base's job ends)
            self.assertEqual((p.base.inflight, p.extra.inflight), (0, 1))
            self.assertEqual(p.inflight, 1, "the new burst's job counted")
            c.set_result(3)
            self.assertEqual(p.inflight, 0)
            self.assertEqual(made.faults, [])

    def test_inflight_never_reads_0_across_a_burst_started_and_stopped_while_it_counts(self):
        """Codex r248d P2: inflight read extra (None), then a burst started while the base was busy, the base's job
        ended (the base read 0), the drain list was scanned before the burst was listed, and the burst was stopped
        before the last look at extra: None is None, the count 0 with the burst's job pending all along (Server.live_busy
        let a saved area's download step start). tq257: the pool's own counter; that order of events played: never 0
        before the burst's job is done, whatever extra and the drain list say."""
        with stand_in() as made:
            p = pools.ElasticPool("test", 1, 2, idle_s=0)
            a = p.submit(abs, -1)
            self.assertIsNone(p.extra)
            b = p.submit(abs, -2)                           # (a burst starts)
            burst = p.extra
            a.set_result(1)                                 # (the base's job ends)
            self.assertEqual((p.inflight, p.base.inflight), (1, 0))
            self.assertTrue(p.stop_burst("test"))
            self.assertEqual((p.extra, p.draining(), burst._state), (None, 0, pools.SHUT),
                             "no burst, none listed (a stand-in has no process)")
            self.assertEqual(p.inflight, 1, "the burst's job counted")
            self.assertEqual((p.extra_starts, p.extra_stops), (1, 1))
            burst._pool.finish()
            self.assertEqual(p.inflight, 0)
            self.assertEqual(made.faults, [])

    def test_a_hung_stopped_burst_does_not_block_replacements_for_good(self):
        proc = unittest.mock.Mock(pid=4242, _popen=unittest.mock.Mock(returncode=None))
        burst = unittest.mock.Mock(_state=pools.SHUT)       # (its pool shut, its process never ending)
        burst._alive = lambda: 1 if proc._popen.returncode is None else 0
        entry = pools._Stop(burst, None, 1000.0)
        with pools._L:
            pools._draining.append(entry)
        try:
            self.assertEqual(pools.bursts_draining(now=1000.0 + pools.DRAIN_BLOCK_S - 1), 1)
            self.assertEqual(pools.bursts_draining(now=1000.0 + pools.DRAIN_BLOCK_S), 0, "taken for hung")
            self.assertIn(entry, pools._draining, "alive: still listed (its memory is named, memwatch.by_pool)")
            proc._popen.returncode = 0
            self.assertEqual(pools.bursts_draining(now=1001.0), 0)
            self.assertNotIn(entry, pools._draining, "ended: forgotten")
        finally:
            with pools._L:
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

    def test_cancelled_jobs_callbacks_run_outside_the_queue_lock(self):
        """shutdown(cancel_futures=True) cancels the queued jobs after _queue_cv is released: a cancel runs its
        caller's callbacks, which may take a lock of the caller's that another thread holds while it submits here
        (waiting for _queue_cv: both stopped for good). The same rule as pools._L's rule 3."""
        import time
        p = pools.SlotPool(None, "test", 1, mp_context=SPAWN)
        self.addCleanup(p.shutdown, wait=False)
        p.submit(abs, -1).result(timeout=60)
        running = p.submit(time.sleep, 0.5)
        deadline = time.monotonic() + 30
        while not (running.running() or running.done()) and time.monotonic() < deadline:
            time.sleep(0.01)
        under = []
        queued = [p.submit(abs, -i) for i in range(3)]
        for f in queued:
            f.add_done_callback(lambda _f: under.append(p._queue_cv._is_owned()))
        p.shutdown(wait=False, cancel_futures=True)
        self.assertTrue(all(f.cancelled() for f in queued))
        self.assertEqual(under, [False] * 3, "a cancelled job's callback ran under _queue_cv")
        self.assertIsNone(running.result(timeout=60))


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

    def test_a_small_process_goes_on(self):
        """tasks_keep_mb: past its jobs a process goes on while it is small, looked at after each further one; one that
        has grown, one whose size cannot be read, and any while the server is over its memory limit is replaced."""
        import budget
        self.assertEqual(pools.tasks_per_child_kw(40, 800.0), {"tasks_per_child": 40, "tasks_keep_mb": 800.0})
        self.assertEqual(pools.tasks_per_child_kw(40, 0), {"tasks_per_child": 40})
        self.assertEqual(pools.tasks_per_child_kw(0, 800.0), {})
        size, asked = [100.0], []

        def process_mb(pid):
            asked.append(pid)
            if isinstance(size[0], Exception):
                raise size[0]
            return size[0]
        p = pools.RespawningPool("test", 1, mp_context=SPAWN, **pools.tasks_per_child_kw(2, 800.0))

        def run(n):
            return [p.submit(os.getpid).result(timeout=120) for _ in range(n)]
        try:
            with unittest.mock.patch.object(budget, "process_mb", process_mb), \
                    unittest.mock.patch.object(budget, "OVER_LIMIT", False):
                first = run(1)
                self.assertEqual(asked, [], "not looked at before it has had its jobs")
                first += run(5)
                self.assertEqual((len(set(first)), p.rotations), (1, 0), first)
                self.assertEqual(set(asked), set(first))
                for why, value in (("grown", 800.0), ("size unknown", None), ("size not read", OSError("gone"))):
                    before = run(1)
                    n = p.rotations
                    size[0] = value
                    run(1)                              # (the job after which it is looked at)
                    after = run(1)
                    self.assertNotEqual(before, after, why)
                    self.assertEqual(p.rotations, n + 1, why)
                    size[0] = 100.0
                before = run(3)
                self.assertEqual(len(set(before)), 1, before)
                budget.OVER_LIMIT = True
                run(1)
                self.assertNotEqual(run(1), before[-1:], "over the memory limit: replaced after its jobs, as before")
        finally:
            p.shutdown(wait=True)

    def test_a_small_process_goes_on_with_its_queue(self):
        """The same with the jobs waiting in the pool, two processes and a job's own error among them."""
        import budget
        p = pools.RespawningPool("test", 2, mp_context=SPAWN, **pools.tasks_per_child_kw(2, 800.0))
        try:
            with unittest.mock.patch.object(budget, "process_mb", lambda pid: 100.0):
                bad = p.submit(int, "x")
                pids = [f.result(timeout=120) for f in [p.submit(os.getpid) for _ in range(20)]]
                with self.assertRaises(ValueError):
                    bad.result(timeout=120)
                self.assertLessEqual(len(set(pids)), 2, pids)
                self.assertEqual(p.rotations, 0)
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
        """Codex r248d P2: shutdown(wait=False) left the queue's jobs in place and refused every rotation from then on:
        a generation that had had its jobs could never hand over the next, whose future stayed pending for ever.
        Played step by step with an executor stand-in: the queued job runs in a fresh generation, the last executor
        is shut down once the queue is empty, and a submit after the shutdown is refused."""
        with stand_in() as ex:
            p = pools.RespawningPool("test", 1, **pools.tasks_per_child_kw(1))
            first, second = p.submit(abs, -1), p.submit(abs, -2)
            p._pump()                           # (the first job handed over: the generation has had its one job)
            self.assertEqual((len(ex.made[0].jobs), len(p._gen), p.inflight), (1, 1, 2))
            ex.made[0].finish()
            self.assertEqual(first.result(timeout=0), 1)
            p.shutdown(wait=False)
            self.assertEqual((p._state, len(p._gen)), (pools.SHUT, 0), "the queued job handed over by the shutdown")
            self.assertEqual(len(ex.made), 2, "in one fresh generation")
            self.assertEqual(p.inflight, 1)
            ex.made[1].finish()
            self.assertEqual(second.result(timeout=0), 2, "the queued job ran")
            p._pump()
            self.assertEqual(len(ex.made), 2, "no executor made in a shut pool")
            self.assertTrue(all(e.shut for e in ex.made), "every executor shut down once the queue is empty")
            self.assertEqual(ex.made[-1].shut, [(False, False)], "the last one once, as asked")
            with self.assertRaises(RuntimeError):
                p.submit(abs, -3)
            self.assertEqual((p.inflight, ex.faults), (0, []))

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
        with unittest.mock.patch.object(budget, "SHED_MB", 1400):
            self.assertAlmostEqual(budget.tasks_keep_mb(), 1000.0)
        with unittest.mock.patch.object(budget, "SHED_MB", 0):
            self.assertEqual(budget.tasks_keep_mb(), 0.0, "no ceiling: by its jobs alone")


_TOKENS = itertools.count()


def _ran(ran, token, x):
    """A table job: its run counted (World.ran), abs(x) its result."""
    ran[token] += 1
    return abs(x)


class World:
    """pools.py's rules (the comment above pools._L) watched while a test plays events on pools made of StandIn
    executors with stand-in processes: one thread, a clock of its own (pools.time), the pools' queue threads played by
    pump() (only a pool whose thread would have been started, _wake, and woken: its condition notified, or its wait
    one with a timeout). check() after every event:
      rule 2  inflight == the futures handed out and not done, for every pool a caller submits to (never less);
      rule 3  no executor submit / shutdown, process kill, done callback (a cancel's too) or log line under pools._L;
      rule 4  no submit to an executor after its shutdown; no pool not SHUT whose executor in use is shut down;
      rule 5  no executor made in a pool that is shut or a stopped burst's; no rotation (but idle's) and no burst
              started while a stopped burst counts (looked at where the executor is made, under _L);
      rule 6  (end) with every job run, no future pending, with and then without the pools shut down; every pool
              SHUT, every executor shut down, every process ended, no stopped burst listed;
      rule 8  no submitted job runs twice (in two executors: Codex r259b-ram P1), counted at every check."""

    def __init__(self, test):
        self.test = test
        self.clock = [5000.0]
        self.tops, self.members, self.exs = [], [], {}
        self.woken, self.bad, self.under, self.fixed = set(), [], [], {}
        self.capped = self.waited = False
        self.gaps = 0
        self.ran = collections.Counter()        # (a job's token -> its runs, _ran)

    def __enter__(self):
        import budget
        import logging
        import time
        import types
        w = self
        self.budget = budget
        self.stack = st = contextlib.ExitStack()
        st.enter_context(stand_in()).procs = True
        saved = budget.OVER_LIMIT, budget.GATE_RELAXED, budget.OVER, budget.ROOM_MB

        def restore():
            budget.OVER_LIMIT, budget.GATE_RELAXED, budget.OVER, budget.ROOM_MB = saved
        st.callback(restore)
        budget.OVER_LIMIT = budget.GATE_RELAXED = budget.OVER = False
        budget.ROOM_MB = None
        st.enter_context(unittest.mock.patch.object(pools, "time", types.SimpleNamespace(
            monotonic=lambda: w.clock[0], perf_counter=time.perf_counter, sleep=time.sleep)))
        real_make, real_wake = pools.RespawningPool._make, pools.RespawningPool._wake
        real_install, real_start = pools.RespawningPool._install, pools.ElasticPool._start_burst
        w.make_fails = 0

        def make(pool):
            if pools._L.held():
                w.bad.append("an executor made under _L")      # (rule 7)
            if w.make_fails:
                w.make_fails -= 1
                raise OSError("stand-in: no executor")
            if not hasattr(pool, "_cell"):
                w.members.append(pool)
                w.woken.add(id(pool))   # (its queue thread, when it has one, started with it)
            ex = real_make(pool)
            w.exs.setdefault(id(pool), []).append(ex)
            return ex

        def install(pool, cancel, after):
            now = w.clock[0]
            if not pools._L.held():
                w.bad.append("an executor installed without _L")
            if w.is_fixed(pool):
                w.bad.append(f"an executor installed in a {pool._state} pool (a burst's: {pool._burst})")
            f = sys._getframe(1)        # (who installs it: pools.py's own frames above this one)
            while f is not None and os.path.basename(f.f_code.co_filename) == "pools.py":
                if f.f_code.co_name == "rotate" and not f.f_locals.get("idle") and pools._drain_count(now):
                    w.bad.append("rotated beside a stopped burst")
                f = f.f_back
            return real_install(pool, cancel, after)

        def start_burst(top, burst):
            if not pools._L.held():
                w.bad.append("a burst started without _L")
            if pools._drain_count(w.clock[0], top):
                w.bad.append("a burst started beside its stopped burst")
            return real_start(top, burst)

        def wake(pool):
            w.woken.add(id(pool))
            return real_wake(pool)
        w.offloaded, w.no_offload = [], False
        st.enter_context(unittest.mock.patch.object(
            pools, "_offload", lambda fn: not w.no_offload and (w.offloaded.append(fn) or True)))
        st.enter_context(unittest.mock.patch.object(pools, "_on_manager_thread", StandIn.own_thread))
        st.enter_context(unittest.mock.patch.object(pools.RespawningPool, "_make", make))
        st.enter_context(unittest.mock.patch.object(pools.RespawningPool, "_install", install))
        st.enter_context(unittest.mock.patch.object(pools.ElasticPool, "_start_burst", start_burst))
        st.enter_context(unittest.mock.patch.object(pools.RespawningPool, "_wake", wake))

        class Cond(threading.Condition):
            def notify_all(self):
                self.rang = True
                super().notify_all()
        st.enter_context(unittest.mock.patch.object(threading, "Condition", Cond))

        class Seen(logging.Handler):
            def emit(self, record):
                if pools._L.held():
                    w.bad.append("logged under _L: " + record.getMessage())
        seen, log, quiet = Seen(), pools.log, logging.getLogger("concurrent.futures")
        was = log.level, log.propagate, quiet.disabled

        def unlog():
            log.removeHandler(seen)
            log.setLevel(was[0])
            log.propagate, quiet.disabled = was[1:]
        st.callback(unlog)
        log.addHandler(seen)
        log.setLevel(logging.DEBUG)
        log.propagate, quiet.disabled = False, True         # (quiet: a callback raising, on purpose)
        return self

    def __exit__(self, *exc):
        self.stack.close()

    def top(self, pool):
        self.tops.append((pool, []))
        return pool

    def now(self):
        return self.clock[0]

    @staticmethod
    def is_fixed(m):
        """Rule 5's pools that get no executor any more, in this test's own words: shut, or a stopped burst's."""
        return m._state == pools.SHUT or (m._burst and m._state != pools.RUNNING)

    def running(self, top):
        return getattr(top, "base", top)._state == pools.RUNNING

    def _burst_due(self, top):
        """Whether top's (an ElasticPool's) next submit starts a burst, from what its docstring says."""
        if not top.extra_n or top._closed or top.extra is not None or self.budget.OVER or self.budget.OVER_LIMIT:
            return False
        if top.want is not None:
            try:
                if top.want() <= top.base_n:
                    return False
            except Exception:
                pass
        return top.base.inflight >= top.base_n and pools.burst_fits(top.name, top.extra_n) \
            and not pools.bursts_draining(now=self.now(), pool=top)

    def job(self, top, expect=True):
        """A job submitted to top: its future, or the exception. A pool not running refuses it at once; a running one
        only when its executor broke again within RESPAWN_S."""
        t = self.test
        futs = next(f for q, f in self.tops if q is top)
        running, gaps = self.running(top), self.gaps
        elastic = isinstance(top, pools.ElasticPool) and expect
        due, starts = (self._burst_due(top), top.extra_starts) if elastic else (False, 0)
        try:
            fut = top.submit(_ran, self.ran, next(_TOKENS), -len(futs))
        except RuntimeError as e:
            if running:
                t.assertIsInstance(e, BrokenProcessPool, "a running pool refused a job")
            else:
                t.assertNotIsInstance(e, BrokenProcessPool)
            return e
        t.assertTrue(running, "a job accepted by a pool being shut down")
        if elastic and gaps == self.gaps:
            t.assertEqual(top.extra_starts - starts, int(due), "a burst started (or not) against its rule")
        futs.append(fut)
        fut.add_done_callback(lambda _f: self.under.append(pools._L.held()))
        return fut

    def jobs(self, top, n, expect=True):
        return [self.job(top, expect) for _ in range(n)]

    def pending(self):
        return [f for _q, futs in self.tops for f in futs if not f.done()]

    def run_one(self):
        """The oldest job of the first executor that has one runs. False when none has."""
        for e in list(StandIn.made):
            if e.left() and e.finish(1):
                return True
        return False

    def pump(self):
        """The queue threads' turn (and the threads a cell's shutdown was offloaded to: not from inside a callback on
        an executor's own thread, those threads are not it)."""
        while self.offloaded and not StandIn.own_thread():
            self.offloaded.pop(0)()
        for m in list(self.members):
            if id(m) in self.woken and (getattr(m._cv, "rang", False) or m._held or m.tasks_per_child):
                m._cv.rang = False
                m._pump()

    def in_gap(self, top, event):
        """event played inside the next executor submit: a job submitted to top, the queue threads' turns and the
        running jobs' ends until one comes. True when it was played."""
        def gap():
            self.gaps += 1
            event(self, top)
        n = self.gaps
        StandIn.gap = gap
        self.job(top)
        for _ in range(6):
            if self.gaps == n:
                self.pump()
            if self.gaps == n:
                self.run_one()
        StandIn.gap = None
        return self.gaps != n

    def check(self, what):
        t = self.test
        for e in list(StandIn.made):
            e.settle()
        t.assertEqual(StandIn.faults, [], what)
        t.assertEqual(self.bad, [], what)
        t.assertNotIn(True, self.under, f"{what}: a future's callback ran under _L")
        t.assertEqual([k for k, n in self.ran.items() if n > 1], [], f"{what}: a job ran twice (rule 8)")
        for top, futs in self.tops:
            pending = sum(1 for f in futs if not f.done())
            t.assertEqual(top.inflight, pending, f"{what}: inflight")
            if isinstance(top, pools.ElasticPool):
                mine = [top.base] + [m for m in self.members if m._burst]
                t.assertEqual(sum(m.inflight for m in mine), pending, f"{what}: its pools' counts")
                if top.extra is not None:
                    t.assertEqual((top.extra._state, top.extra._burst), (pools.RUNNING, True), what)
        for m in self.members:
            t.assertEqual((m._busy, m._cell.handing), (False, 0), f"{what}: nothing on its way at rest")
            for c in m._old:        # (rule 8: forward-only, no job chosen for a retired executor)
                t.assertIsNotNone(c.closing, f"{what}: a retired executor not closing")
                t.assertEqual(c.handing, 0, f"{what}: a job on its way to a retired executor at rest")
                if not self.offloaded:
                    t.assertTrue(c.down, f"{what}: a retired executor at rest not shut down")
            if m._state == pools.SHUT:
                t.assertEqual((len(m._held), len(m._gen), m._spare), (0, 0, None), f"{what}: shut")
                if not self.offloaded:
                    t.assertTrue(m._cell.down, f"{what}: shut, its executor not shut down")
            elif m._cell.poisoned:  # (Codex r259b-ram P2: shut down in use, whether or not a new one could be made)
                t.assertIsNotNone(m._cell.closing, f"{what}: a poisoned executor not closing")
                if not self.offloaded:
                    t.assertTrue(m._cell.down, f"{what}: a poisoned executor at rest not shut down")
            else:
                t.assertEqual(m._cell.ex.shut, [], f"{what}: {m._state}, its executor in use shut down")
            if self.is_fixed(m):    # (rule 5: the executor it had then is its last)
                t.assertIs(self.fixed.setdefault(id(m), m._cell.ex), m._cell.ex, f"{what}: made in a fixed pool")
            cap = m._cap()
            if self.capped and cap is not None and m._state == pools.RUNNING:
                t.assertLessEqual(sum(len(e.left()) for e in self.exs[id(m)]), cap, f"{what}: the gate's cap")
        # (rule 5, from outside: a stopped burst is listed while its pool is not SHUT or one of its processes runs,
        # and counted, every one of them, until DRAIN_BLOCK_S after its stop)
        now, short = self.now(), []
        with pools._L:
            listed = {id(d.pool): d for d in pools._draining}
            for m in self.members:
                d = listed.get(id(m))
                if d is not None and m._state == pools.RUNNING:
                    short.append("a listed burst still running")
                if not m._burst or m._state == pools.RUNNING:
                    continue
                alive = sum(1 for e in self.exs[id(m)] for q in e.workers if q._popen.returncode is None)
                if not alive and m._state == pools.SHUT:
                    continue
                if d is None:
                    short.append(f"a stopped burst ({m._state}, {alive} processes) not listed")
                elif now - d.since < pools.DRAIN_BLOCK_S and pools._drain_live(d) < max(alive, 1):
                    short.append(f"a stopped burst's {alive} processes counted {pools._drain_live(d)}")
        t.assertEqual(short, [], what)

    def run_all(self, what):
        """Every job run (the queue threads between them, the clock going on while nothing can run: RESPAWN_S)."""
        idle = 0
        while idle < 3 * pools.RESPAWN_S:
            self.pump()
            if self.run_one():
                idle = 0
            elif not self.pending():
                return
            else:
                idle += 1
                self.clock[0] += 1.0
        self.test.fail(f"{what}: {len(self.pending())} jobs never run (stranded)")

    def end(self, what):
        """Rule 6, then every pool shut down and everything gone."""
        t = self.test
        self.run_all(f"{what}: as left")
        self.check(f"{what}: every job run")
        for top, _futs in self.tops:
            top.shutdown(wait=False)
        self.check(f"{what}: shut down")
        self.run_all(f"{what}: shut down")
        for _ in range(int(3 * pools.RESPAWN_S)):       # (a queue thread's last looks: a cancelled job left in the
            if all(m._state == pools.SHUT for m in self.members):   # queue of a broken pool, within RESPAWN_S)
                break
            self.clock[0] += 1.0
            self.pump()
        self.check(f"{what}: the end")
        for m in self.members:
            t.assertEqual((m._state, m.inflight), (pools.SHUT, 0), f"{what}: {m.name}")
        for e in StandIn.made:
            t.assertTrue(e.shut, f"{what}: an executor never shut down")
            t.assertLessEqual(len(e.shut), 2, f"{what}: an executor shut down more than twice")
            t.assertEqual([x for x in e.shut if x[0]], [], f"{what}: an executor's shutdown waited (rule 8)")
            cancels = [x[1] for x in e.shut]
            t.assertEqual(cancels, sorted(cancels), f"{what}: a cancel_futures False sent after a True")
            t.assertFalse([q for q in e.workers if q._popen.returncode is None], f"{what}: a process left")
        t.assertEqual(pools.bursts_draining(now=self.now()), 0, what)
        with pools._L:
            t.assertEqual([d for d in pools._draining if d.pool in self.members], [], f"{what}: still listed")


def _raise(*_a):
    raise ValueError("on purpose")


class TransitionTableTest(unittest.TestCase):
    """tq257: every event played in every state of the pools' one state machine (RespawningPool RUNNING / DRAINING /
    SHUT with its gate and its tasks_per_child queue; an ElasticPool with its burst running, stopped and gone), at
    rest and inside an executor's submit (the moment between a job's choice of its executor and its arrival, where
    the earlier races were: Codex r248a-d), World's rules checked after each; then seeded random orders."""

    def setUp(self):
        import time
        deadline = time.monotonic() + 30           # (an earlier test's stopped burst: its processes still ending)
        while pools.bursts_draining() and time.monotonic() < deadline:
            time.sleep(0.05)

    # ---- the states: (world) -> the pool its callers submit to

    def s_plain_idle(self, w):
        return w.top(pools.RespawningPool("t", 2))

    def s_plain_busy(self, w):
        p = self.s_plain_idle(w)
        w.jobs(p, 3)
        return p

    def s_plain_shut(self, w):
        p = self.s_plain_busy(w)
        p.shutdown(wait=False)
        self.assertEqual((p._state, p.inflight), (pools.SHUT, 3))
        return p

    def s_gated_over(self, w):
        w.budget.OVER_LIMIT = w.capped = True
        p = w.top(pools.RespawningPool("t", 2, over_limit_gate=True))
        w.jobs(p, 3)
        self.assertEqual(len(p._held), 2)
        return p

    def s_gated_relaxed(self, w):
        w.budget.OVER_LIMIT = w.budget.GATE_RELAXED = w.capped = True
        p = w.top(pools.RespawningPool("t", 4, over_limit_gate=True))
        w.jobs(p, 5)
        w.pump()
        self.assertEqual((len(p._held), len(p._handed)), (3, 2))
        return p

    def s_tpc_queue(self, w):
        p = w.top(pools.RespawningPool("t", 1, tasks_per_child=2))
        w.jobs(p, 3)
        w.pump()
        self.assertEqual((len(p._gen), p._gen_active, p._gen_jobs), (2, 1, 1))
        return p

    def s_tpc_full(self, w):
        p = self.s_tpc_queue(w)
        w.run_one()
        w.pump()
        self.assertEqual((len(p._gen), p._gen_active, p._gen_jobs), (1, 1, 2))
        return p

    def s_tpc_full_idle(self, w):
        p = w.top(pools.RespawningPool("t", 1, tasks_per_child=2))
        w.jobs(p, 2)
        for _ in range(2):
            w.pump()
            w.run_one()
        self.assertEqual((len(p._gen), p._gen_active, p._gen_jobs, p.rotations), (0, 0, 2, 0))
        return p

    def s_tpc_kept(self, w):            # (a generation past its jobs, its processes small: it goes on)
        with unittest.mock.patch.object(pools.RespawningPool, "_small", lambda self, cell: True):
            p = w.top(pools.RespawningPool("t", 1, tasks_per_child=2, tasks_keep_mb=800.0))
            w.jobs(p, 4)
            for _ in range(2):
                w.pump()
                w.run_one()
            w.pump()
        self.assertEqual((len(p._gen), p._gen_active, p._gen_jobs, p.rotations), (1, 1, 3, 0))
        return p

    def s_tpc_broken(self, w):
        p = self.s_tpc_queue(w)
        p._pool.die()
        w.pump()
        p._pool.die()               # (again within RESPAWN_S: the last job waits in the queue)
        w.pump()
        self.assertEqual((len(p._gen), p._gen_active, p.respawns, p.inflight), (1, 0, 1, 1))
        return p

    def s_tpc_draining(self, w):
        p = self.s_tpc_queue(w)
        p.shutdown(wait=False)
        self.assertEqual((p._state, len(p._gen)), (pools.DRAINING, 2))
        return p

    def s_gate_tpc_over(self, w):
        w.budget.OVER_LIMIT = w.capped = True
        p = w.top(pools.RespawningPool("t", 2, over_limit_gate=True, tasks_per_child=1))
        w.jobs(p, 4)
        w.pump()
        self.assertEqual((len(p._held), len(p._gen), p._gen_active), (3, 0, 1))
        return p

    def s_elastic_idle(self, w):        # (as earthd's far-tile pool: gated, no tasks_per_child)
        return w.top(pools.ElasticPool("t", 1, 2, idle_s=0, over_limit_gate=True))

    def s_elastic_base_busy(self, w):
        p = self.s_elastic_idle(w)
        w.jobs(p, 1)
        self.assertIsNone(p.extra)
        return p

    def s_elastic_burst_busy(self, w):
        p = self.s_elastic_idle(w)
        w.jobs(p, 4)
        self.assertEqual((p.base.inflight, p.extra.inflight), (1, 3))
        return p

    def s_elastic_burst_one(self, w):
        p = self.s_elastic_idle(w)
        w.jobs(p, 2)
        self.assertEqual((p.base.inflight, p.extra.inflight, len(p.extra._pool.workers)), (1, 1, 1))
        return p

    def s_elastic_burst_idle(self, w):
        p = self.s_elastic_burst_busy(w)
        p.extra._pool.finish()
        self.assertEqual((p.inflight, p.extra.inflight), (1, 0))
        return p

    def s_elastic_burst_held(self, w):
        p = self.s_elastic_burst_busy(w)

        def late():                     # (the server over its limit between submit's look and the job's admission)
            w.budget.OVER_LIMIT = True
            return 99
        p.want = late
        w.jobs(p, 2, expect=False)
        p.want = None
        self.assertEqual((len(p.extra._held), len(p.base._held), p.inflight), (1, 1, 6))
        return p

    def s_elastic_stopped_alive(self, w):
        p = self.s_elastic_burst_busy(w)
        self.assertTrue(p.stop_burst("test"))
        self.assertEqual((p.draining(), p.inflight), (2, 4))
        return p

    def s_elastic_stopped_expired(self, w):
        p = self.s_elastic_stopped_alive(w)
        w.clock[0] += pools.DRAIN_BLOCK_S + 1
        self.assertEqual((p.draining(), len(p.draining_pids()), p.inflight), (0, 2, 4))
        return p

    def s_elastic_stopped_gone(self, w):
        p = self.s_elastic_burst_idle(w)
        self.assertTrue(p.stop_burst("test"))
        self.assertEqual((p.draining(), p.draining_pids(), p.inflight), (0, [], 1))
        return p

    def s_elastic_closed(self, w):
        p = self.s_elastic_burst_busy(w)
        p.shutdown(wait=False)
        self.assertEqual((p.inflight, p.extra), (4, None))
        return p

    # ---- the events: (world, the pool); what each must answer is asserted where it is known from the state before

    def e_submit(self, w, p):
        w.job(p)

    def e_burst(self, w, p):
        w.jobs(p, 3)

    def e_burst_no_room(self, w, p):
        w.budget.ROOM_MB = 0.0
        w.jobs(p, 3)

    def e_burst_want_raises(self, w, p):
        p.want = _raise
        w.jobs(p, 3)

    def e_stop(self, w, p):
        if isinstance(p, pools.ElasticPool):
            had = p.extra
            self.assertEqual(p.stop_burst("test"), had is not None)
            self.assertIsNone(p.extra)
            self.assertTrue(had is None or had._state != pools.RUNNING)

    def e_reap(self, w, p):
        if isinstance(p, pools.ElasticPool):
            p.idle_s = 1.0              # (made with 0: no reaper thread)
            idle = p.extra is not None and p.extra.inflight == 0
            got = p.reap_step(w.now())
            w.clock[0] += 2.0
            self.assertEqual(got or p.reap_step(w.now()), idle)

    def e_rotate(self, w, p, idle=False):
        for m in list(w.members):
            due = m._state == pools.RUNNING and not m._cell.unusable() \
                and (idle or not pools.bursts_draining(now=w.now()))
            old = m._pool
            self.assertEqual(m.rotate("test", idle=idle), due, f"rotate {m._state} idle={idle}")
            self.assertEqual(m._pool is not old, due)

    def e_rotate_then_stop(self, w, p):
        """Every pool rotated, then the burst stopped: inside a submit to the burst, that job then reaches the
        replaced executor and starts a process in it, a process of the stopped burst (Codex r248f P1)."""
        self.e_rotate(w, p)
        self.e_stop(w, p)

    def e_make_fails(self, w, p):
        """The next two executors cannot be made (a spare's, a burst's pool's): a rotation says False, every executor
        dies, a job is submitted and the queue threads take their turn: no exception escapes but a running pool's
        BrokenProcessPool for that job; the jobs still run once executors can be made again (end)."""
        w.make_fails = 2
        for m in list(w.members):
            old = m._pool
            self.assertEqual(m.rotate("test", idle=True), m._pool is not old)
        self.e_death(w, p)
        w.job(p, expect=False)
        w.pump()
        w.make_fails = 0

    def e_manager_fails(self, w, p):
        """The next manager thread cannot start (CPython: in an executor's first submit, the job queued, the thread
        kept stored, never started, the executor not broken: Codex r259-ram P1): every pool rotated to fresh
        executors, jobs submitted, the queue threads' turn. The job whose submit met it is its caller's BrokenProcessPool
        (its submit was called: never handed to a second executor, Codex r259c-ram P1); none is left where nobody
        hands it to a process, and the poisoned executor's processes end (end: every job run, no process left)."""
        StandIn.mgr_fails = 1
        try:
            for m in list(w.members):
                m.rotate("test", idle=True)
            w.jobs(p, 2, expect=False)
            w.pump()
        finally:
            StandIn.mgr_fails = 0

    def e_callback_reenters(self, w, p):
        """A done callback, on the executor's own thread (StandIn.own_thread; while it breaks, CPython holds its
        shutdown lock), submits a job and shuts the pool down waiting: nothing calls that executor from there, the
        wait returns at once and the cells' shutdowns are made by another thread (pools._offload: World.pump)."""
        left = w.pending()
        if left:
            # (waiting only on an executor's own thread: elsewhere, a queue thread's, it would wait for the jobs that
            # this test's one thread runs)
            left[0].add_done_callback(lambda _f: (w.job(p, expect=False), p.shutdown(wait=StandIn.own_thread())))
            self.e_death(w, p)

    def e_offload_fails(self, w, p):
        """callback_reenters while no thread can be started (pools._offload False): the cells' shutdowns that could not
        be offloaded are asked again by the pools' own watch threads' next look (RespawningPool._look), not left to
        a shutdown(wait=True) that may never come (the executors and their processes kept for good)."""
        w.no_offload = True
        try:
            self.e_callback_reenters(w, p)
        finally:
            w.no_offload = False
        for m in list(w.members):       # (the watch threads' turn: every WATCH_S / ROTATE_CHECK_S)
            m._look()

    def e_stale_sample(self, w, p):
        """A rotation asked for on a sample of an executor replaced since, or with a backlog come since, is refused
        (rule 1: memwatch's and the memory watch's decisions re-read under _L)."""
        for m in list(w.members):
            cell, _pids = m.sample()
            if m.rotate("test", idle=True):
                self.assertFalse(m.rotate("test", idle=True, cell=cell), "rotated on a replaced executor's sample")
            old, backlog = m._pool, m.inflight > m.workers
            got = m.rotate("test", idle=True, cell=m._cell, no_backlog=True)
            if backlog:
                self.assertFalse(got, "rotated with a backlog")
            self.assertEqual(m._pool is not old, got)

    def e_rotate_idle(self, w, p):
        self.e_rotate(w, p, idle=True)

    def e_recycle(self, w, p):
        for m in list(w.members):
            fixed, old = w.is_fixed(m), m._pool
            self.assertTrue(m.recycle("test", force=True))
            self.assertEqual(m._pool is old, fixed, "made again unless shut or a stopped burst's")
            self.assertFalse([q for q in old.workers if q._popen.returncode is None], "its processes killed")

    def e_watchdog(self, w, p):
        for m in list(w.members):
            due = w.now() - m._last >= pools.RESPAWN_S
            self.assertEqual(m.recycle("test"), due)

    def e_death(self, w, p):
        for m in list(w.members):
            m._pool.die()

    def e_death_then_submit(self, w, p):
        self.e_death(w, p)
        w.job(p)

    def e_shutdown(self, w, p):
        p.shutdown(wait=False)
        self.assertFalse(w.running(p))
        if not w.gaps:                  # (at rest: its held jobs are in its executor by now, the gate open)
            self.assertEqual([len(m._held) for m in (getattr(p, "base", p), getattr(p, "extra", None)) if m], [0])

    def e_shutdown_cancel(self, w, p):
        p.shutdown(wait=False, cancel_futures=True)

    def e_shutdown_wait(self, w, p):
        import time
        w.waited = True
        mine = [m for m in (getattr(p, "base", p), getattr(p, "extra", None)) if m is not None]
        t = threading.Thread(target=p.shutdown, daemon=True)
        t.start()
        deadline = time.monotonic() + 30
        while t.is_alive() and time.monotonic() < deadline:
            if not w.run_one():
                w.clock[0] += 1.0
            w.pump()
            t.join(0.002)
        self.assertFalse(t.is_alive(), "shutdown(wait=True) never came back")
        # (not for a burst stopped before: its jobs finish in its own processes, as after stop_burst)
        self.assertEqual([m.inflight for m in mine], [0] * len(mine), "it waited for the jobs")

    def e_done(self, w, p):
        w.run_one()

    def e_cancel(self, w, p):
        for f in w.pending():
            f.cancel()

    def _on_done(self, w, call):
        """call added as a done callback to the oldest pending job, which is then run (and those before it)."""
        left = w.pending()
        if left:
            left[0].add_done_callback(call)
            for _ in range(12):
                if left[0].done():
                    break
                w.run_one()
                w.pump()

    def e_callback_raises(self, w, p):
        for f in w.pending():
            f.add_done_callback(_raise)
        w.run_one()
        w.run_one()

    def e_callback_submits(self, w, p):
        self._on_done(w, lambda _f: w.job(p))

    def e_callback_shuts_down(self, w, p):
        self._on_done(w, lambda _f: p.shutdown(wait=False))

    def e_clock(self, w, p):
        w.clock[0] += pools.DRAIN_BLOCK_S + 1
        w.capped = False

    def e_over_limit(self, w, p):
        w.budget.OVER_LIMIT = True

    def e_under_limit(self, w, p):
        w.budget.OVER_LIMIT = w.capped = False

    def _names(self, prefix):
        return sorted(n[len(prefix):] for n in dir(self) if n.startswith(prefix))

    def test_every_event_in_every_state(self):
        states, events = self._names("s_"), self._names("e_")
        self.assertEqual((len(states), len(events)), (22, 29))
        played = 0
        for state in states:
            for event in events:
                # gap: the event at rest; inside a submit; inside a submit, after the pool was stopped there (its
                # burst, when it has one, else the whole pool: DRAINING with that job on its way, then the event)
                for gap in (False, True, "stopped"):
                    if gap and event == "shutdown_wait":
                        continue        # (it would wait, in the submit's own thread, for that submit)
                    with self.subTest(state=state, event=event, gap=gap), World(self) as w:
                        p = getattr(self, "s_" + state)(w)
                        w.check("the state")
                        play = getattr(self, "e_" + event)

                        def stopped(w, p, play=play):
                            if getattr(p, "extra", None) is not None:
                                self.assertTrue(p.stop_burst("test"))
                            else:
                                p.shutdown(wait=False)
                            play(w, p)
                        if gap:
                            played += w.in_gap(p, stopped if gap == "stopped" else play)
                        else:
                            play(w, p)
                        w.check("after the event")
                        w.pump()
                        w.check("after the queue threads' turn")
                        w.end(f"{state} / {event}")
        self.assertGreater(played, 600, "events played inside a submit")

    def test_random_orders(self):
        import random
        often = ["submit", "submit", "burst", "done", "done", "done", "stop", "reap", "rotate", "rotate_idle",
                 "rotate_then_stop", "make_fails", "stale_sample", "manager_fails",
                 "recycle", "watchdog", "death", "death_then_submit", "cancel", "callback_raises", "callback_submits",
                 "over_limit", "under_limit", "clock", "burst_no_room"]
        rare = ["shutdown", "shutdown_cancel", "callback_shuts_down", "callback_reenters", "offload_fails"]
        for seed in range(60):
            rng = random.Random(seed)
            with self.subTest(seed=seed), World(self) as w:
                tops = [w.top(pools.ElasticPool("far", 1, 2, idle_s=0, over_limit_gate=True)),
                        w.top(pools.RespawningPool("road", 1, tasks_per_child=2)),
                        w.top(pools.RespawningPool("gated", 2, over_limit_gate=True)),
                        w.top(pools.RespawningPool("both", 2, over_limit_gate=True, tasks_per_child=1))]
                log = []
                for step in range(50):
                    def pick():
                        name = rng.choice(rare if rng.random() < 0.04 else often)
                        return name, rng.randrange(len(tops))
                    if rng.random() < 0.3:
                        inner, (name, i) = [pick() for _ in range(rng.randint(1, 3))], ("submit", rng.randrange(4))
                        log.append((name, i, inner))
                        w.in_gap(tops[i], lambda _w, _p, inner=inner: [
                            getattr(self, "e_" + n)(w, tops[j]) for n, j in inner])
                    else:
                        name, i = pick()
                        log.append((name, i))
                        if name == "under_limit":
                            w.budget.ROOM_MB = None
                        getattr(self, "e_" + name)(w, tops[i])
                    w.check(f"seed {seed} step {step}: {log[-6:]}")
                    if rng.random() < 0.6:
                        w.pump()
                        w.check(f"seed {seed} step {step} (queue threads): {log[-6:]}")
                w.end(f"seed {seed}")
