"""Architecture v2, phase V1 (~/bnge-tests/archv2/DESIGN.md 3.2, 3.3, 6.2): BNE_V2_HOST=on runs the server's jobs on
the deadline scheduler (Sched below: its threads, futures and waits are Python's, its policy is Rust's
earthfast.SchedCore, native/earthfast/src/host/sched.rs and sched/core.rs): classes P0 (collision) to P5 (late), earliest
deadline first, cancel by place (a teleport drops the old place's queued work at once, flags its running work
and preempts what still runs in a worker process after its grace: pools.SlotPool), no slot held while a job waits for
another (block / wait), and the CPU target following the game's frame time (the pose's frameMs / frameMaxMs).

Off (the default) nothing here is used: today's executors and worker pools, byte for byte. The policy is in the Rust.
"""
import contextlib
import os
import sys

import fast

ON = os.environ.get("BNE_V2_HOST", "").strip().lower() in ("on", "1", "true")

P0, P1, P2, P3, P4, P5 = range(6)       # safety, drivable, visible, far, speculative, late (sched.rs DUE_S)
SCHED_VERSION = 605                     # earthfast.sched_cancelled / sched_classify (SchedCore: SCHED_ABI, _scheduler)

_sched = None


def _control():
    fast.require(726, "host scheduling and road prefetch")
    if getattr(fast._ef, "HOST_CONTROL_ABI", None) != 1:
        raise fast.NativeMissing(f"host controls need HOST_CONTROL_ABI 1: {fast.REBUILD}")
    return fast._ef


def thread_range():
    """(min, max) of the adaptive target: 2 to half the logical CPUs (BNE_V2_THREADS: a hard cap, the settings')."""
    return _control().host_thread_range(os.cpu_count() or 4, os.environ.get("BNE_V2_THREADS", "").strip())


def sched():
    """The server's one scheduler (made at the first call; None with the switch off)."""
    global _sched
    if not ON:
        return None
    if _sched is None:
        import pools
        import xproc
        _scheduler()
        lo, hi = thread_range()
        _sched = Sched("bnge-job", pools.Abandoned, lo, hi)
        xproc.extra_cancel(fast._ef.sched_cancelled)     # (a job of a place left gives up at xproc's cancel checks)
    return _sched


def active():
    """The scheduler, if this process made one (worker processes never do)."""
    return _sched


@contextlib.contextmanager
def blocked():
    """While this thread's job waits for another job (or a worker process doing another job's work): its slot given
    back to the scheduler. Nothing off a job thread or with the switch off."""
    s = _sched
    held = s is not None and s.block()
    try:
        yield
    finally:
        if held:
            s.unblock()


def cancelled():
    """Is this thread's job cancelled (its place left)? False off a job thread or with the switch off."""
    s = _sched
    return s is not None and s.cancelled()


def summary():
    """The scheduler's line since the last one (earthd's net_log, once a minute), or None (off, or nothing ran):
    "v2 sched: target 6 (frame base 16.7 ms, cpu pressure 3 %); P0 41 done, late p50 -1.62 / p95 -0.20 / max 0.85 s,
    wait p95 0.01 s, 0 dropped; ..."."""
    s = _sched
    if s is None:
        return None
    return _control().host_scheduler_summary(s.stats(True))


_warm_io = None


def _warm_executor():
    """One slot at P1 (never the urgent one): the boards' writes in order."""
    global _warm_io
    if _warm_io is None:
        s = _sched or sched()
        _warm_io = s.executor(s.lane("warm-io", 1, False, False), P1)
    return _warm_io


class WarmBoard:
    """BNE_V2_HOST: the road cells a block lane's processes plan ahead (earthd.Server.warm_roads: put_nowait, as the
    multiprocessing queue it replaces) as one file holding the latest list (only the latest matters), written by a
    scheduler job and renamed over; the processes look at it every blockworker.WARM_POLL_S. No lock is shared with
    them: a block process preempted (killed) while waiting in the queue's get() held its reader lock for good, and the
    lane's other and next processes never read a list again."""

    def __init__(self, path):
        self.path = path
        self._state = _control().WarmBoardState()

    def put_nowait(self, item):
        if self._state.offer(item):
            _warm_executor().submit(self._write)

    def _write(self):
        self._state.write(self.path)


def read_warm(path, seen):
    """Return the latest plan and file mark or (None, seen) while unchanged or unavailable."""
    return _control().read_warm_board(path, seen)


# The host keeps futures and Python calls, keyed by the IDs in the native
# queue. No call, completion callback or wait runs under a scheduler frame.
def _scheduler():
    fast.require(SCHED_VERSION, "the v2 scheduler (BNE_V2_HOST)")
    if getattr(fast._ef, "SCHED_ABI", None) != 1:
        raise fast.NativeMissing(f"v2 scheduling needs SCHED_ABI 1: {fast.REBUILD}")
    return fast._ef


def _number(value, low, high):
    import operator
    try:
        n = operator.index(value)
    except Exception:
        return None
    return n if low <= n <= high else None


def _place(value):
    if value is None:
        return None
    n = _number(value, -(1 << 63), (1 << 63) - 1)
    if n is not None:
        return n
    try:
        return _number(value.id, -(1 << 63), (1 << 63) - 1)
    except Exception:
        return None


def _run(future, fn, args):
    if not future.set_running_or_notify_cancel():
        return False
    try:
        value = fn(*args)
    except BaseException as exc:
        future.set_exception(exc)
        # The exception's traceback holds this frame: without this, future, exception and frame are a cycle that keeps
        # the job's arguments until the garbage collector runs.
        future = fn = args = None
        return False
    future.set_result(value)
    return True


class _Workers:
    """Shared by the scheduler's lanes. Workers never retain the scheduler itself."""

    def __init__(self, name, abandoned, lo, hi):
        import threading
        native = _scheduler()
        self.core = native.SchedCore(lo, hi)
        self.idle_s = native.SCHED_IDLE_S
        self.name, self.abandoned = name, abandoned
        self.calls = {}
        # Publish the host call and queue ID together. Both priority tiers use the same lock.
        self.gate = threading.RLock()
        self.ready = [threading.Condition(self.gate) for _ in range(2)]
        self.stopped = threading.Event()
        if sys.platform.startswith("linux"):
            threading.Thread(target=self._pressure, name=name + "-ctl", daemon=True).start()

    def _pressure(self):
        while not self.stopped.wait(1):
            try:
                with open("/proc/pressure/cpu", encoding="ascii") as source:
                    text = source.read()
            except OSError:
                continue
            self.core.note_pressure(text)

    def kick(self):
        """Called under gate. Reserve or wake the worker selected by Rust."""
        import threading
        wake = self.core.wake()
        if wake is None:
            return
        tier, seq = wake
        if seq is None:
            self.ready[tier].notify()
            return
        name = f"{self.name}{'-bg' if tier else ''}_{seq}"
        try:
            threading.Thread(target=self._work, name=name, args=(bool(tier),), daemon=True).start()
        except (RuntimeError, OSError):
            # As with a failed native spawn, keep the job queued for the
            # next kick. Never lose a job already claimed by this worker.
            self.core.retire(bool(tier))

    def _work(self, background):
        core = self.core
        condition = self.ready[background]
        try:
            if background:
                core.background()
            while True:
                with condition:
                    expired = False
                    while True:
                        job = core.take(background, expired)
                        if job is None:
                            return
                        if job:
                            break
                        try:
                            expired = not condition.wait(self.idle_s)
                        finally:
                            core.resumed(background)
                    call = self.calls[job]
                    self.kick()
                ok = False
                try:
                    ok = _run(*call)
                except BaseException:
                    # A completion callback may itself raise. Keep the worker available.
                    import traceback
                    traceback.print_exc()
                finally:
                    with condition:
                        core.finish(ok)
                        self.calls.pop(job)
                        self.kick()
                    del call  # release arguments outside the lock before parking
        finally:
            with condition:
                core.retire(background)

    def submit(self, lane, cls, due, place, key, fn, args):
        from concurrent.futures import Future
        place = _place(place)
        future = Future()
        with self.gate:
            job, queued = self.core.enqueue(lane, cls, due, place, key)
            if queued:
                future._bne_job = job
                self.calls[job] = future, fn, args
                self.kick()
                return future
            if job is not None:
                return self.calls[job][0]
        future.set_exception(self.abandoned())
        return future

    def shutdown(self, cancel_futures):
        with self.gate:
            dropped = [self.calls.pop(i) for i in self.core.stop(cancel_futures)]
            self.stopped.set()
            for condition in self.ready:
                condition.notify_all()
        for future, _, _args in dropped:
            future.cancel()


class Sched:
    """Deadline scheduler with Python-owned workers for the transitional host."""

    def __init__(self, name, abandoned, min_threads=2, max_threads=8):
        self._workers = _Workers(name, abandoned, min_threads, max_threads)
        self._core = self._workers.core

    def lane(self, name, cap, adaptive=False, urgent=True):
        return self._core.lane(name, cap, adaptive, urgent)

    def submit(self, lane, cls, due, place, key, f, *args):
        return self._workers.submit(lane, cls, due, place, key, f, args)

    def executor(self, lane, cls, due=None, place_arg=None):
        return Lane(self._workers, lane, cls, due, place_arg)

    def cancel_place(self, place):
        w = self._workers
        with w.gate:
            ids, flagged = self._core.cancel_place(place)
            dropped = [w.calls.pop(i) for i in ids]
        for future, _, _args in dropped:
            error = w.abandoned()
            if future.set_running_or_notify_cancel():
                future.set_exception(error)
        return len(dropped), flagged

    def uncancel_place(self, place):
        with self._workers.gate:
            self._core.uncancel_place(place)
            self._workers.kick()

    def reset_places(self):
        self._core.reset_places()

    def is_left(self, place):
        return self._core.is_left(place)

    def block(self, waiting_for=None):
        with self._workers.gate:
            blocked = self._core.block(waiting_for)
            if blocked:
                self._workers.kick()
            return blocked

    def unblock(self):
        self._core.unblock()

    def cancelled(self):
        return self._core.cancelled()

    def wait(self, fut, timeout=None):
        import concurrent.futures
        import time
        try:
            job = _number(fut._bne_job, 0, (1 << 64) - 1)
        except Exception:
            job = None
        blocked = self.block(job)
        try:
            start = time.monotonic()
            while True:
                try:
                    return fut.result(0.1)
                except concurrent.futures.TimeoutError:
                    if fut.done():      # (the job's own TimeoutError, or done just as the poll ran out)
                        return fut.result()
                    left, expired = self._core.wait_status(blocked, time.monotonic() - start, timeout)
                    if left:
                        raise self._workers.abandoned() from None
                    if expired:
                        raise
        finally:
            if blocked:
                self.unblock()

    def note_frame(self, mean_ms, max_ms=None, hold=False):
        with self._workers.gate:
            before = self._core.target()
            target = self._core.note_frame(mean_ms, max_ms, hold)
            if target > before:
                self._workers.kick()
            return target

    def set_target(self, n):
        with self._workers.gate:
            self._core.set_target(n)
            self._workers.kick()

    def target(self):
        return self._core.target()

    def pending(self):
        return self._core.pending()

    def running(self):
        return self._core.running()

    def threads(self):
        return self._core.threads()

    def stats(self, reset=True):
        return self._core.stats(reset)

    def shutdown(self, wait=True, cancel_futures=False):
        self._workers.shutdown(cancel_futures)

    def __del__(self, _ending=sys.is_finalizing):
        # Never at the interpreter's end: a worker stopped there may hold the gate for good. (Bound as a default: the
        # module's names may be gone by then.)
        if _ending():
            return
        workers = getattr(self, "_workers", None)
        if workers is not None and not workers.stopped.is_set():
            workers.shutdown(False)


class Lane:
    """Executor interface for one priority class on a scheduler lane."""

    def __init__(self, workers, lane, cls, due, place_arg):
        self._workers, self._lane = workers, lane
        self._cls, self._due, self._place_arg = min(cls, P5), due, place_arg

    @property
    def cls(self):
        return self._cls

    def submit(self, f, *args):
        i = self._place_arg
        place = args[i] if i is not None and i < len(args) else None
        return self._workers.submit(self._lane, self._cls, self._due, place, None, f, args)

    def shutdown(self, wait=True, cancel_futures=False):
        import time
        w = self._workers
        if cancel_futures:
            with w.gate:
                dropped = [w.calls.pop(i) for i in w.core.drain(self._lane)]
            for future, _, _args in dropped:
                future.cancel()
        if wait:
            while w.core.lane_live(self._lane):
                time.sleep(0.02)


# The client-mod container imports fast without the world server. Register the
# executor aliases only when this host is loaded, in either import order.
if getattr(fast._ef, "SCHED_ABI", None) == 1:
    fast._ef.Sched, fast._ef.Lane = Sched, Lane
