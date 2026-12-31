"""Architecture v2 phase V1 (BNE_V2_HOST=on, v2host.py): the Rust deadline scheduler (earthfast.Sched, host/sched.rs).
Class and deadline order, cancel by place (a teleport drops the old place's queued jobs, stops its running ones and
preempts what still runs in a worker process: pools.SlotPool), no slot held while a job waits for another, the CPU
target following the game's frame time. The 2026-11-22 teleport (Bonneville -> Fells Point: old-place blocks kept the
heightmap workers 137-262 s, the new place's first graded block waited 61 s for one) as a test: TeleportWhileBusyTest."""
import asyncio
import concurrent.futures
import gc
import multiprocessing
import os
import subprocess
import sys
import threading
import time
import unittest
import weakref
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import fast  # noqa: E402
import mapcells  # noqa: E402
import pools  # noqa: E402
import v2host  # noqa: E402
import xproc  # noqa: E402

SPAWN = multiprocessing.get_context("spawn")
HAVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= v2host.SCHED_VERSION
HOST = HAVE and getattr(fast._ef, "SCHED_ABI", None) == 1       # (v2host's own Sched, PR #2437; before it the module's)


def slow_block(aid, seconds):
    """(a worker process) a block of anchor aid whose stage never looks at a cancel check (240 s of grading)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        sum(range(10000))
    return ("slow", aid)


def quick_block(aid):
    """(a worker process) a block of anchor aid that takes no time."""
    return ("quick", aid, os.getpid())


def make(lo=2, hi=4):
    return fast._ef.Sched("test-job", pools.Abandoned, lo, hi)


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class OrderTest(unittest.TestCase):
    def test_class_then_deadline_and_the_urgent_slot(self):
        s = make()
        lane = s.lane("a", 1)
        gate, order = threading.Event(), []
        first = s.submit(lane, 2, None, None, None, gate.wait, 10)
        while s.running() < 1:
            time.sleep(0.005)
        futs = [s.submit(lane, 3, None, None, None, order.append, "p3"),
                s.submit(lane, 1, 9.0, None, None, order.append, "p1-late"),
                s.submit(lane, 1, 1.0, None, None, order.append, "p1-soon")]
        urgent = s.submit(lane, 0, None, None, None, order.append, "p0")
        urgent.result(timeout=5)
        self.assertEqual(order, ["p0"], "P0 takes the urgent slot beside the busy one")
        gate.set()
        first.result(timeout=5)
        for f in futs:
            f.result(timeout=5)
        self.assertEqual(order, ["p0", "p1-soon", "p1-late", "p3"])
        s.shutdown()


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class CancelPlaceTest(unittest.TestCase):
    def test_queued_dropped_running_flagged_new_refused(self):
        s = make()
        lane = s.lane("a", 1)
        gate, seen = threading.Event(), {}

        def running():
            gate.wait(10)
            seen["flag"] = fast._ef.sched_cancelled()
            try:
                xproc.check_cancel()
                seen["check"] = "went on"
            except pools.Abandoned:
                seen["check"] = "gave up"

        xproc.extra_cancel(fast._ef.sched_cancelled)
        try:
            run = s.submit(lane, 1, None, 7, None, running)
            while s.running() < 1:
                time.sleep(0.005)
            queued = s.submit(lane, 1, None, 7, None, seen.setdefault, "queued", "ran")
            other = s.submit(lane, 2, None, 8, None, seen.setdefault, "other", "ran")
            self.assertEqual(s.cancel_place(7), (1, 1))
            with self.assertRaises(pools.Abandoned):
                queued.result(timeout=1)
            with self.assertRaises(pools.Abandoned):
                s.submit(lane, 1, None, 7, None, seen.setdefault, "late", "ran").result(timeout=1)
            gate.set()
            run.result(timeout=5)
            other.result(timeout=5)
            self.assertEqual(seen, {"flag": True, "check": "gave up", "other": "ran"})
            s.uncancel_place(7)
            self.assertEqual(s.submit(lane, 1, None, 7, None, lambda: "again").result(timeout=5), "again")
        finally:
            xproc.extra_cancel(None)
            s.shutdown()

    def test_the_place_comes_from_the_anchor_argument(self):
        s = make()
        ex = s.executor(s.lane("hm", 1, False, False), 0, None, 0)
        gate = threading.Event()
        anchor = SimpleNamespace(id=3, frame=None)
        busy = ex.submit(lambda a: gate.wait(10), anchor)
        while s.running() < 1:
            time.sleep(0.005)
        q = ex.submit(lambda a, x: x, anchor, 1)
        self.assertEqual(s.cancel_place(3), (1, 1))
        with self.assertRaises(pools.Abandoned):
            q.result(timeout=1)
        gate.set()
        busy.result(timeout=5)
        s.shutdown()


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class NoSlotWhileWaitingTest(unittest.TestCase):
    def test_a_job_waiting_for_another_in_its_lane(self):
        s = make()
        lane = s.lane("a", 1, False, False)     # (one slot, no urgent one)

        def outer():
            inner = s.submit(lane, 3, None, None, None, lambda: "inner")
            return "outer+" + s.wait(inner, 5)

        self.assertEqual(s.submit(lane, 1, None, None, None, outer).result(timeout=10), "outer+inner")
        s.shutdown()

    def test_result_running_gives_its_slot_back_and_stops_for_a_place_left(self):
        old = v2host._sched
        s = v2host._sched = make()
        try:
            lane = s.lane("a", 1, False, False)
            never = concurrent.futures.Future()
            never.set_running_or_notify_cancel()          # (a worker process's job that goes on and on)

            def waiter():
                return pools.result_running(never, None)

            w = s.submit(lane, 1, None, 5, None, waiter)
            while s.running() < 1:
                time.sleep(0.005)
            t0 = time.monotonic()
            self.assertEqual(s.submit(lane, 1, None, 6, None, lambda: "free").result(timeout=5), "free",
                             "the waiter holds no slot")
            s.cancel_place(5)
            with self.assertRaises(pools.Abandoned):
                w.result(timeout=5)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            v2host._sched = old
            s.shutdown()


    @unittest.skipUnless(HOST, "needs an earthfast with SCHED_ABI 1 (743); the native Sched went on until its limit")
    def test_a_jobs_own_timeout_ends_the_wait_and_gives_the_slot_back(self):
        s = make()
        lane = s.lane("a", 1, False, False)
        failure, seen = concurrent.futures.TimeoutError("the job's own"), {}

        def fail():
            raise failure

        def outer():
            inner = s.submit(lane, 3, None, None, None, fail)
            t0 = time.monotonic()
            try:
                s.wait(inner, 8)
            except concurrent.futures.TimeoutError as error:
                seen["error"] = error
            seen["took"] = time.monotonic() - t0
            other = s.submit(lane, 0, None, None, None, seen.setdefault, "other", "ran")
            time.sleep(0.2)
            seen["beside it"] = other.done()

        s.submit(lane, 1, None, None, None, outer).result(timeout=20)
        self.assertIs(seen["error"], failure)
        self.assertLess(seen["took"], 4.0)
        self.assertFalse(seen["beside it"], "the waiter has its slot again")
        self.assertEqual(s.submit(lane, 3, None, None, None, lambda: "free").result(timeout=5), "free")
        s.shutdown()


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class KeysAndShutdownTest(unittest.TestCase):
    """One job per key, and the two ways to stop: the same with the module's own Sched (739) and with v2host's."""

    def setUp(self):
        self.s = make()
        self.addCleanup(self.s.shutdown)
        self.gate, self.log = threading.Event(), []
        self.addCleanup(self.gate.set)

    def busy(self, lane):
        """A job that holds its lane's slot until the gate opens."""
        before = self.s.running()
        job = self.s.submit(lane, 1, None, None, None, self.gate.wait, 20)
        end = time.monotonic() + 10
        while self.s.running() <= before and time.monotonic() < end:
            time.sleep(0.005)
        return job

    def test_one_key_is_one_job(self):
        s, lane = self.s, self.s.lane("a", 1, False, False)

        def make_it(n):
            self.log.append(n)
            if n == 3:
                raise ValueError("no")
            return n
        self.busy(lane)
        first = s.submit(lane, 2, None, None, "k", make_it, 1)
        self.assertIs(s.submit(lane, 2, None, None, "k", make_it, 2), first)
        other = s.submit(lane, 2, None, None, "other", make_it, 10)
        self.assertIsNot(other, first)
        self.gate.set()
        self.assertEqual((first.result(timeout=5), other.result(timeout=5)), (1, 10))
        self.idle()
        failed = s.submit(lane, 2, None, None, "k", make_it, 3)
        with self.assertRaises(ValueError):
            failed.result(timeout=5)
        self.idle()
        again = s.submit(lane, 2, None, None, "k", make_it, 4)
        self.assertEqual(again.result(timeout=5), 4)
        self.assertEqual(self.log, [1, 10, 3, 4])

    def idle(self):
        """(a worker answers its future first, then gives its slot and key back)"""
        end = time.monotonic() + 10
        while (self.s.running() or self.s.pending()) and time.monotonic() < end:
            time.sleep(0.005)

    def test_a_key_is_shared_with_the_running_job(self):
        s, lane = self.s, self.s.lane("a", 2, False, False)
        job = s.submit(lane, 2, None, None, "k", self.gate.wait, 20)
        while not job.running():
            time.sleep(0.005)
        self.assertIs(s.submit(lane, 2, None, None, "k", self.log.append, "twice"), job)
        self.gate.set()
        self.assertTrue(job.result(timeout=5))
        self.assertEqual(self.log, [])

    def test_a_full_shutdown_cancels_the_queues_of_every_lane(self):
        s, lanes = self.s, [self.s.lane(name, 1, False, False) for name in "ab"]
        running = [self.busy(lane) for lane in lanes]
        queued = [s.submit(lanes[n % 2], 3 - n % 3, None, None, None, self.log.append, "ran") for n in range(6)]
        ended = []
        for n, job in enumerate(queued):
            job.add_done_callback(lambda _job, n=n: ended.append(n))
        s.shutdown(cancel_futures=True)
        self.assertTrue(all(job.cancelled() for job in queued))
        self.assertEqual(ended, list(range(6)), "in the order they were asked for")
        self.assertEqual(s.pending(), 0)
        with self.assertRaises(RuntimeError):
            s.submit(lanes[0], 1, None, None, None, self.log.append, "late")
        self.gate.set()
        for job in running:
            self.assertTrue(job.result(timeout=5), "a running job ends by itself")
        self.assertEqual(self.log, [])

    def test_a_lanes_shutdown_waits_for_its_own_jobs(self):
        s, a, b = self.s, self.s.lane("a", 1, False, False), self.s.lane("b", 1, False, False)
        ex, other_gate = s.executor(a, 2), threading.Event()
        self.addCleanup(other_gate.set)
        s.submit(b, 1, None, None, None, other_gate.wait, 20)       # (another lane's job: nothing to wait for)
        self.busy(a)
        queued = ex.submit(self.log.append, "ran")
        waiter = threading.Thread(target=lambda: (ex.shutdown(wait=True), self.log.append("over")), daemon=True)
        waiter.start()
        time.sleep(0.2)
        self.assertEqual(self.log, [])
        self.gate.set()
        waiter.join(10)
        self.assertEqual(self.log, ["ran", "over"])
        self.assertTrue(queued.done())
        self.assertEqual(s.running(), 1, "the other lane goes on")

    def test_a_lanes_shutdown_cancels_only_its_own_queue(self):
        s, a, b = self.s, self.s.lane("a", 1, False, False), self.s.lane("b", 1, False, False)
        running = [self.busy(lane) for lane in (a, b)]
        mine, other = (s.submit(lane, 2, None, None, None, self.log.append, "ran") for lane in (a, b))
        s.executor(a, 2).shutdown(wait=False, cancel_futures=True)
        self.assertEqual((mine.cancelled(), other.cancelled()), (True, False))
        self.gate.set()
        for job in (*running, other):
            job.result(timeout=5)
        self.assertEqual(self.log, ["ran"])


class CompletedTimeoutTest(unittest.TestCase):
    """A worker's TimeoutError must leave its waiter, even when the waiter has no deadline."""

    class Job(concurrent.futures.Future):
        def __init__(self, grace=False):
            super().__init__()
            self.grace = grace
            self.failure = concurrent.futures.TimeoutError("worker deadline")
            self.set_running_or_notify_cancel()

        def result(self, timeout=None):
            if timeout is not None:
                if self.done():
                    raise AssertionError("polled a completed job again")
                if self.grace:
                    self.grace = False
                    raise concurrent.futures.TimeoutError()
                self.set_exception(self.failure)
            return super().result(timeout)

    def test_v2_wait_returns_the_jobs_timeout_and_releases_the_slot(self):
        job = self.Job()
        sched = mock.Mock()
        sched.block.return_value = True
        sched.cancelled.return_value = False
        with mock.patch.object(v2host, "_sched", sched):
            with self.assertRaises(concurrent.futures.TimeoutError) as cm:
                pools.result_running(job, None)
        self.assertIs(cm.exception, job.failure)
        sched.unblock.assert_called_once_with()

    def test_slot_stops_polling_and_does_not_recycle_after_completion(self):
        for grace in (False, True):
            with self.subTest(grace=grace):
                job = self.Job(grace)
                slot = mock.Mock()
                slot.submit.return_value = job
                pool = SimpleNamespace(name="test", sched=object(), slots=[slot], _take=lambda: 0,
                                       _give=mock.Mock(), preempts=0)
                where = []
                with mock.patch.object(v2host, "cancelled", return_value=grace), \
                        mock.patch.object(pools.jobtrace, "ON", False):
                    with self.assertRaises(concurrent.futures.TimeoutError) as cm:
                        pools.SlotPool._run(pool, abs, (-1,), {}, None, where)
                self.assertIs(cm.exception, job.failure)
                slot.recycle.assert_not_called()
                self.assertEqual(where, [])
                pool._give.assert_called_once_with(0)


class HostTest(unittest.TestCase):
    """The host's own part of the scheduler (its futures, waits and end), with the native queue faked: no kernel."""

    def sched(self):
        s = v2host.Sched.__new__(v2host.Sched)
        s._core = mock.Mock()
        s._core.block.return_value = True
        s._core.wait_status.return_value = (False, False)
        s._workers = mock.Mock(gate=threading.RLock(), abandoned=pools.Abandoned)
        s._workers.stopped.is_set.return_value = True       # (nothing for its __del__)
        return s

    def test_wait_returns_the_jobs_own_timeout_at_once(self):
        """A job that raised a TimeoutError looked like the 0.1 s poll running out: the wait went round without a pause
        until its own limit (120 s for a plan made elsewhere)."""
        s = self.sched()
        s._core.wait_status.side_effect = AssertionError("polled a completed job again")
        job = concurrent.futures.Future()
        failure = concurrent.futures.TimeoutError("the job's own")
        job.set_exception(failure)
        with self.assertRaises(concurrent.futures.TimeoutError) as cm:
            s.wait(job, 120)
        self.assertIs(cm.exception, failure)
        s._core.unblock.assert_called_once_with()

    def test_wait_takes_a_result_that_comes_as_the_poll_runs_out(self):
        class Late(concurrent.futures.Future):
            def result(self, timeout=None):
                if not self.done():
                    self.set_result("made")
                    raise concurrent.futures.TimeoutError()
                return super().result(timeout)
        s = self.sched()
        s._core.wait_status.return_value = (False, True)
        self.assertEqual(s.wait(Late(), 0.1), "made")

    def test_wait_still_ends_at_its_limit_and_for_a_place_left(self):
        for status, error in (((False, True), concurrent.futures.TimeoutError), ((True, False), pools.Abandoned)):
            with self.subTest(status=status):
                s = self.sched()
                s._core.wait_status.return_value = status
                with self.assertRaises(error):
                    s.wait(concurrent.futures.Future(), 0.1)
                s._core.unblock.assert_called_once_with()

    def test_a_failed_job_keeps_no_arguments(self):
        class Big:
            pass

        def fail(_arg):
            raise ValueError("no")
        big, future = Big(), concurrent.futures.Future()
        seen = weakref.ref(big)
        was = gc.isenabled()
        gc.disable()
        try:
            self.assertFalse(v2host._run(future, fail, (big,)))
            self.assertIsInstance(future.exception(), ValueError)
            del big, future
            self.assertIsNone(seen(), "freed with its future, without the garbage collector")
        finally:
            if was:
                gc.enable()

    def test_the_process_ends_while_a_worker_holds_the_gate(self):
        """A worker (a daemon thread) stopped at the interpreter's end never gives the gate back: the scheduler's
        __del__, run while the modules are cleared, must not wait for it."""
        code = ("import sys, threading, types\n"
                f"sys.path.insert(0, {str(Path(v2host.__file__).parent)!r})\n"
                "import v2host\n"
                "workers = types.SimpleNamespace(gate=threading.RLock(), stopped=threading.Event())\n"
                "def shutdown(cancel_futures, gate=workers.gate):\n"
                "    with gate:\n"
                "        pass\n"
                "workers.shutdown = shutdown\n"
                "held = threading.Event()\n"
                "def work(gate=workers.gate, held=held, ever=threading.Event()):\n"
                "    with gate:\n"
                "        held.set()\n"
                "        ever.wait()\n"
                "threading.Thread(target=work, daemon=True).start()\n"
                "held.wait()\n"
                "v2host._sched = v2host.Sched.__new__(v2host.Sched)\n"
                "v2host._sched._workers = workers\n"
                "print('end', flush=True)\n")
        got = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=20)
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "end"), got.stderr)

    @unittest.skipUnless(HOST, "needs an earthfast with SCHED_ABI 1 (743)")
    def test_the_process_ends_while_a_thread_holds_a_real_schedulers_gate(self):
        """As above with the module's queue, workers that have run a job, and one parked."""
        code = ("import sys, threading\n"
                f"sys.path.insert(0, {str(Path(v2host.__file__).parent)!r})\n"
                "import pools, v2host\n"
                "s = v2host._sched = v2host.Sched('test', pools.Abandoned, 2, 4)\n"
                "assert s.submit(s.lane('a', 1), 1, None, None, None, pow, 2, 3).result(10) == 8\n"
                "held = threading.Event()\n"
                "def work(gate=s._workers.gate, held=held, ever=threading.Event()):\n"
                "    with gate:\n"
                "        held.set()\n"
                "        ever.wait()\n"
                "threading.Thread(target=work, daemon=True).start()\n"
                "held.wait()\n"
                "del s\n"
                "print('end', flush=True)\n")
        got = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "end"), got.stderr)

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743, "needs a native module of 743 or newer")
    def test_module_743_has_the_interface(self):
        """A 743 built without PR #2437 passes the version check: it must not turn the tests above into skips."""
        self.assertTrue(HOST)
        self.assertIs(fast._ef.Sched, v2host.Sched)
        self.assertIs(fast._ef.Lane, v2host.Lane)

    def test_a_scheduler_dropped_while_the_program_runs_still_stops(self):
        s = self.sched()
        workers = s._workers
        workers.stopped.is_set.return_value = False
        s.__del__()
        workers.shutdown.assert_called_once_with(False)
        workers.stopped.is_set.return_value = True


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class ExecutorTest(unittest.TestCase):
    def test_run_in_executor(self):
        s = make()
        ex = s.executor(s.lane("x", 2), 2, None, None)

        async def main():
            loop = asyncio.get_running_loop()
            return await asyncio.gather(*[loop.run_in_executor(ex, pow, 2, n) for n in range(5)])

        self.assertEqual(asyncio.run(main()), [1, 2, 4, 8, 16])
        end = time.monotonic() + 10     # (a worker resolves its future, then counts the task: wait for the count)
        while s.stats(False)["classes"]["P2"]["done"] < 5 and time.monotonic() < end:
            time.sleep(0.01)
        st = s.stats(True)
        self.assertEqual(st["classes"]["P2"]["done"], 5)
        self.assertIsNotNone(st["classes"]["P2"]["lateP95"])
        self.assertEqual(s.stats(True)["classes"]["P2"]["done"], 0, "reset")
        s.shutdown()

    def test_classify(self):
        import blockworker
        self.assertEqual(fast._ef.sched_classify(blockworker.roads_geo, (4, 0.0), 2), (1, 4))
        self.assertEqual(fast._ef.sched_classify(blockworker.build, (4, 0.0), 0), (0, 4))
        self.assertEqual(fast._ef.sched_classify(blockworker.far_buildings_tile, (9,), 1)[0], 3)
        self.assertEqual(fast._ef.sched_classify(pow, (2, 3), 2), (2, None))


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class AdaptTest(unittest.TestCase):
    def test_frame_time_lowers_the_target_and_holds_raise_it(self):
        s = make(2, 8)
        self.assertEqual(s.target(), 8)
        for _ in range(10):
            s.note_frame(16.7, 20.0, False)
        s.note_frame(30.0, 40.0, False)
        n = s.note_frame(30.0, 40.0, False)
        self.assertLess(n, 8)
        self.assertEqual(s.note_frame(30.0, 40.0, True), 8, "the player waits for us")
        s.set_target(3)
        self.assertEqual(s.note_frame(16.7, 20.0, True), 3, "a fixed target")
        s.shutdown()


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class TeleportWhileBusyTest(unittest.TestCase):
    """A block process busy with a block of the place left (a stage without a cancel check) is preempted: the new
    place's block starts at once, not after it (2026-11-22: 61 s for the first graded block at Fells Point)."""

    def test_the_new_place_waits_for_no_old_block(self):
        s = make()
        old = v2host._sched
        v2host._sched = s
        pool = pools.SlotPool(s, "block", 1, cls=0, mp_context=SPAWN)
        try:
            self.assertEqual(pool.submit(quick_block, 0).result(timeout=120)[0], "quick")     # (started, warm)
            busy = pool.submit(slow_block, 1, 120.0)
            while not busy.running():
                time.sleep(0.01)
            time.sleep(0.3)
            t0 = time.monotonic()
            s.cancel_place(1)                           # (the teleport)
            new = pool.submit(quick_block, 2)
            got = new.result(timeout=60)
            took = time.monotonic() - t0
            with self.assertRaises(pools.Abandoned):
                busy.result(timeout=10)
            self.assertEqual(got[:2], ("quick", 2))
            self.assertEqual(pool.preempts, 1)
            # (the grace, then a fresh process's start: seconds, not the 120 s left of the old block)
            self.assertLess(took, pools.PREEMPT_GRACE_S + 30.0)
            print(f"\nteleport while busy: the new place's block after {took:.2f} s (grace {pools.PREEMPT_GRACE_S} s)")
        finally:
            v2host._sched = old
            pool.shutdown(wait=False, cancel_futures=True)
            s.shutdown()

    def test_a_job_that_gives_up_by_itself_is_not_preempted(self):
        s = make()
        old = v2host._sched
        v2host._sched = s
        pool = pools.SlotPool(s, "block", 1, cls=0, mp_context=SPAWN)
        try:
            busy = pool.submit(slow_block, 1, 0.5)      # (ends within the grace)
            while not busy.running():
                time.sleep(0.01)
            # (a grace well past the job's 0.5 s: on a loaded machine the result's trip back took over the stock 1.5 s,
            # gate batch401 2026-11-26, and the job was preempted although it ended by itself)
            with mock.patch.object(pools, "PREEMPT_GRACE_S", 15.0):
                s.cancel_place(1)
                self.assertEqual(busy.result(timeout=120), ("slow", 1))
            self.assertEqual(pool.preempts, 0)
        finally:
            v2host._sched = old
            pool.shutdown(wait=False, cancel_futures=True)
            s.shutdown()


@unittest.skipUnless(HAVE, "earthfast with the v2 scheduler")
class WarmBoardTest(unittest.TestCase):
    """The block lanes' plans-ahead list as a file of the latest list: no lock shared with the processes (a
    multiprocessing queue's reader lock stays held for good by a process killed in its get())."""

    def test_the_latest_list_and_nothing_twice(self):
        import tempfile
        import mapcells
        old = v2host._sched
        v2host._sched = make()
        v2host._warm_io = None
        try:
            with tempfile.TemporaryDirectory() as d:
                b = v2host.WarmBoard(os.path.join(d, "warm-0.json"))
                self.assertEqual(v2host.read_warm(b.path, None), (None, None), "nothing yet")
                b.put_nowait((3, 1.5, 2.5, [mapcells.CellKey(14, 1, 2)], False))
                b.put_nowait((3, 1.5, 2.5, [mapcells.CellKey(14, 5, 6), mapcells.CellKey(14, 5, 7)], True))
                end = time.monotonic() + 5
                got, seen = None, None
                while got is None and time.monotonic() < end:
                    got, seen = v2host.read_warm(b.path, None)
                    time.sleep(0.01)
                while v2host._sched.running() or v2host._sched.pending():
                    time.sleep(0.01)
                got, seen = v2host.read_warm(b.path, None)
                self.assertEqual(got, (3, 1.5, 2.5, [(14, 5, 6), (14, 5, 7)], [True]), "the latest")
                self.assertIsInstance(got[3][0], mapcells.CellKey)
                self.assertEqual(v2host.read_warm(b.path, seen), (None, seen), "unchanged: nothing")
                self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])
        finally:
            v2host._sched.shutdown()
            v2host._sched, v2host._warm_io = old, None

    def test_one_submission_preserves_latest_bytes_and_ignores_bad_replacements(self):
        import tempfile
        from pathlib import Path
        import mapcells

        pending = []
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(v2host, "_warm_executor", return_value=SimpleNamespace(submit=pending.append)):
            path = Path(root) / "warm.json"
            board = v2host.WarmBoard(path)
            board.put_nowait((1, 1.0, 2.0, []))
            board.put_nowait((None, 1e-5, -0.0, [mapcells.CellKey(14, 99, 1)], True))
            self.assertEqual(len(pending), 1)
            pending.pop()()
            self.assertEqual(path.read_bytes(), b'{"seq": 1, "aid": null, "lat": 1e-05, "lon": -0.0, '
                             b'"keys": [[14, 99, 1]], "readOnly": true}')
            got, seen = v2host.read_warm(path, None)
            self.assertEqual(got, (None, 1e-5, -0.0, [(14, 99, 1)], [True]))
            self.assertEqual(seen, (path.stat().st_mtime_ns, path.stat().st_size))
            path.write_bytes(b'{"keys": [[]]}')
            self.assertEqual(v2host.read_warm(path, seen), (None, seen))
            board.put_nowait((2, 3.5, 4.5, []))
            pending.pop()()
            self.assertEqual(v2host.read_warm(path, seen)[0], (2, 3.5, 4.5, [], [False]))

    def test_thread_cap_and_scheduler_rounding(self):
        with mock.patch.object(v2host.os, "cpu_count", return_value=11), \
                mock.patch.dict(os.environ, BNE_V2_THREADS=" 1 "):
            self.assertEqual(v2host.thread_range(), (1, 1))
        record = dict(done=2, failed=0, refused=0, dropped=1, lateP50=-0.125, lateP95=0.125, lateMax=1.0,
                      waitP95=0.25, missed=1)
        stats = mock.Mock(return_value=dict(target=3, baseMs=16.75, psi=2.5, classes={"P0": record}))
        with mock.patch.object(v2host, "_sched", SimpleNamespace(stats=stats)):
            self.assertEqual(v2host.summary(), "v2 sched: target 3 (frame base 16.8 ms, cpu pressure 2 %); "
                             "P0 2 done, late p50 -0.12 / p95 0.12 / max 1.00 s (1 past), wait p95 0.25 s, "
                             "0 failed, 1 dropped, 0 refused")
        stats.assert_called_once_with(True)


class OffTest(unittest.TestCase):
    """The switch off: nothing of the scheduler is made or asked."""

    def test_off_by_default(self):
        if os.environ.get("BNE_V2_HOST"):
            self.skipTest("BNE_V2_HOST set")
        self.assertFalse(v2host.ON)
        self.assertIsNone(v2host.sched())
        self.assertIsNone(v2host.summary())
        self.assertFalse(v2host.cancelled())
        with v2host.blocked():
            pass


if __name__ == "__main__":
    unittest.main()
