"""Worker process pools that come back when a process dies (GitHub #76, #91: roads that never loaded).

A ProcessPoolExecutor whose process dies (a native crash, the system killing it short of memory) is broken for good:
every later submit raises BrokenProcessPool. The road pool broken that way left a session without a single new road
tile while the terrain and the far buildings went on loading. RespawningPool makes the pool again at the next submit
(at most every RESPAWN_S: a pool whose processes cannot even start does not spawn without end) and logs it.
"""
import collections
import concurrent.futures
import budget
import functools
import jobtrace
import logging
import math
import os
import signal
import stat
import sys
import tempfile
import runtimeprofiler
import threading
import time
import v2host
import weakref
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

log = logging.getLogger("earthd.pools")

RESPAWN_S = 10.0
QUEUED_POLL_S = 1.0
GATE_POLL_S = 0.5       # s between a pool's looks at budget.OVER_LIMIT while jobs wait in it (RespawningPool._pump)
# The gate's bounded wait: a job handed over this long ago (s) no longer counts against the gate's cap, so a job that
# hangs or takes minutes holds the next one back this long at most (the gate slows the background work, never stops it)
GATE_SLOT_S = 120.0
# A stopped burst's processes still finishing their jobs hold every pool's replacement back (rotate) this long at most
# (s): past it they are taken for hung and the replacements go on beside them
DRAIN_BLOCK_S = 600.0


def tasks_per_child_kw(n, keep_mb=0):
    """RespawningPool's tasks_per_child=n (its processes replaced by fresh ones after n jobs each, the queue kept; the
    lean memory tiers' road process, budget.tasks_per_child) as keyword arguments; {} for 0. keep_mb: past their n jobs
    they go on while each holds less than this (budget.tasks_keep_mb).
    Not ProcessPoolExecutor's max_tasks_per_child: before CPython's gh-115634 fix (not in 3.12, the packaged app's
    and CI's Python) the executor takes the exited worker's last "idle" token for a live process, starts no
    replacement and every later job waits for good, shutdown(wait=True) too (the release workflow's test_pools
    hung on both systems from 07d79eba on, 2026-11-12, while Python 3.14 here passed; tools/build_osm_tag_shards.py
    met the same hang)."""
    if not n or n <= 0:
        return {}
    return {"tasks_per_child": int(n), **({"tasks_keep_mb": float(keep_mb)} if keep_mb and keep_mb > 0 else {})}


class NeverRan(BrokenProcessPool):
    """A job its broken pool ended before any process took it (BrokenProcessPool: one that may have run): not its fault."""


class Abandoned(Exception):
    """A queued job its caller no longer wants (result_running's abandon: a teleport left its place), cancelled."""


# Busy or hung (central London's first visit, 2026-11-13: road processes planning big cells for minutes, burning CPU,
# were taken for hung at 300 s and restarted, every tile in flight thrown away). A job past its time is waited for on
# while its pool's processes still use CPU: one of them at CPU_BUSY_FRAC of a core or more over the last CPU_WINDOW_S
# (a hung process, deadlocked or waiting for an answer that never comes, uses ~none). Not per job: the processes do
# not say which job each runs, and a tile waiting for a plan another process is making (plancache's lock) is as
# much busy as that process. Past HUNG_CEILING_X times its time a job is hung whatever the CPU (a process spinning
# without end). CPU read every CPU_SAMPLE_S at most, only while a job runs.
CPU_WINDOW_S = 60.0
CPU_BUSY_FRAC = 0.05
CPU_SAMPLE_S = 5.0
HUNG_CEILING_X = 3.0


def _clk_tck():
    try:
        return float(os.sysconf("SC_CLK_TCK"))
    except (AttributeError, ValueError, OSError):
        return 100.0


_CLK_TCK = _clk_tck()
_K32 = []


def _win_cpu_s(pid):
    """A Windows process's CPU seconds (kernel + user: GetProcessTimes), or None."""
    import ctypes
    from ctypes import wintypes
    if not _K32:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE      # (64-bit handles)
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        _K32.append(k32)
    k32 = _K32[0]
    h = k32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]     # creation, exit, kernel, user
        if not k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return sum((x.dwHighDateTime << 32 | x.dwLowDateTime) for x in t[2:]) / 1e7     # (100 ns units)
    finally:
        k32.CloseHandle(h)


def process_cpu_s(pid):
    """Another process's CPU time in seconds (user + system), or None (gone, unreadable, or neither Linux nor
    Windows). Linux: /proc/<pid>/stat; Windows: GetProcessTimes (no psutil in the server's requirements)."""
    try:
        if sys.platform == "win32":
            return _win_cpu_s(pid)
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            f = fh.read().rsplit(b")", 1)[1].split()       # (after the name, which may hold spaces)
        if f[0] == b"Z":
            return None                 # (ended, not reaped yet)
        return (int(f[11]) + int(f[12])) / _CLK_TCK      # utime + stime, clock ticks
    except Exception:
        return None


class CpuWatch:
    """The CPU times of a pool's processes sampled over the last `window` s (at most every `every` s): whether one of
    them is still working (progress)."""

    def __init__(self, read=None, every=CPU_SAMPLE_S, window=CPU_WINDOW_S):
        self.read = read or process_cpu_s
        self.every, self.window = every, window
        self._lock = threading.Lock()
        self._last = -float("inf")
        self._hist = {}                 # pid -> deque of (time, CPU s), the oldest at or before the window's start

    def sample(self, now, pids):
        """The processes pids read at now (time.monotonic()), unless read less than `every` ago. True when read."""
        with self._lock:
            if now - self._last < self.every:
                return False
            self._last = now
            seen = set()
            for pid in pids:
                c = self.read(pid)
                if c is None:
                    continue
                seen.add(pid)
                h = self._hist.setdefault(pid, collections.deque())
                h.append((now, c))
                while len(h) > 2 and h[1][0] <= now - self.window:
                    h.popleft()
            for pid in [p for p in self._hist if p not in seen]:
                del self._hist[pid]         # (gone: a recycled pool's, an exited one's)
            return True

    def progress(self):
        """(pid, CPU s, over s, its CPU s in all) of the process that used most of a core over the samples kept;
        "short" when none was read twice yet; None when none could be read."""
        with self._lock:
            if not self._hist:
                return None
            best = None
            for pid, h in self._hist.items():
                if len(h) < 2:
                    continue
                (t0, c0), (t1, c1) = h[0], h[-1]
                if t1 <= t0:
                    continue
                if best is None or (c1 - c0) / (t1 - t0) > best[1] / best[2]:
                    best = (pid, max(0.0, c1 - c0), t1 - t0, c1)
            return best if best is not None else "short"


def result_running(fut, timeout, waited=None, abandon=None, pool=None, what=None):
    """fut's result, its timeout counted from when it left the pool's queue (running: in the executor's call queue,
    at most the pool's size + 1 jobs before the worker takes it), not from its submit: a road tile behind a long
    queue (a first visit's backlog, a slow machine) was taken for a hung worker after 300 s of waiting and the pool
    restarted, failing every tile in flight (GitHub #663). TimeoutError (concurrent.futures') when it runs longer.
    waited (a list): its time in the queue appended (to QUEUED_POLL_S) when it ran past it. abandon (a callable): while
    the job is still queued, abandon() true cancels it and raises Abandoned (a teleport left its place: the user,
    2026-11-11, "if the server is still building one city but initiates a teleport, stop generating the old city").
    pool (the RespawningPool fut came from): past its timeout the job is waited for on while the pool's processes
    still use CPU (RespawningPool.overdue: busy, not hung), up to HUNG_CEILING_X times it; the TimeoutError's message
    says why it was given up on. what: the job in the one warning that says it is waited for on ("road tile 3_4")."""
    if v2host.active() is not None:
        return _result_running_v2(fut, timeout, waited, abandon, pool, what)
    t0 = time.perf_counter()
    while not fut.running() and not fut.done():
        if abandon is not None and abandon() and fut.cancel():
            raise Abandoned()
        try:
            return fut.result(timeout=QUEUED_POLL_S)
        except concurrent.futures.TimeoutError:
            continue
    if waited is not None:          # (the caller's log: its time in the queue)
        waited.append(time.perf_counter() - t0)
    if timeout is None or pool is None or not hasattr(pool, "overdue"):
        return fut.result(timeout=timeout)
    t_run = time.monotonic()
    while True:                     # (woken every CPU_SAMPLE_S at most: the pool's CPU sampled, rate-limited per pool)
        ran = time.monotonic() - t_run
        try:
            return fut.result(timeout=max(0.01, min(pool.cpu.every, timeout - ran) if ran < timeout
                                          else pool.cpu.every))
        except concurrent.futures.TimeoutError:
            if fut.done():          # (done since: its own value or exception, the job's TimeoutError raised in its
                return fut.result()     # worker too; a wait that ran out just as it finished is not a hung job)
        now = time.monotonic()
        pool.cpu_sample(now)
        why = pool.overdue(now - t_run, timeout, now, fut, what)
        if why:
            raise concurrent.futures.TimeoutError(why)


V2_POLL_S = 0.05        # s between the looks of result_running under BNE_V2_HOST (abandon, the job's cancel flag)


def _result_running_v2(fut, timeout, waited, abandon, pool, what):
    """result_running under BNE_V2_HOST (v2host.py): the same answers, but waited for without holding a scheduler slot
    (v2host.blocked: the job this thread runs waits for another), and given up on (Abandoned) once this thread's own
    job is cancelled (a teleport left its place) whether fut is still queued or already running: a waiter never holds
    its thread for a job of a place left (2026-11-22: two heightmap threads waited 137-262 s on Bonneville blocks after
    the teleport to Fells Point, whose first graded block waited 61 s for one of them). abandon() as before: while fut
    is queued (a running job of a place left ends by itself: SlotPool preempts it, its future raises Abandoned)."""
    t0 = time.perf_counter()
    t_run = None
    with v2host.blocked():
        while True:
            if v2host.cancelled():
                fut.cancel()
                raise Abandoned()
            if t_run is None and abandon is not None and not fut.running() and abandon() and fut.cancel():
                raise Abandoned()
            try:
                return fut.result(timeout=V2_POLL_S)
            except concurrent.futures.TimeoutError:
                if fut.done():          # the job's own timeout, or it finished as the wait ran out
                    return fut.result()
            if t_run is None and (fut.running() or fut.done()):
                t_run = time.monotonic()
                if waited is not None:
                    waited.append(time.perf_counter() - t0)
            if timeout is None or t_run is None:
                continue
            ran = time.monotonic() - t_run
            if pool is None or not hasattr(pool, "overdue"):
                if ran >= timeout:
                    raise concurrent.futures.TimeoutError()
                continue
            if ran < timeout:
                continue
            now = time.monotonic()
            pool.cpu_sample(now)
            why = pool.overdue(ran, timeout, now, fut, what)
            if why:
                raise concurrent.futures.TimeoutError(why)


def proc_name(name):
    """The worker's short process name ("bnge:roadtile"; Linux /proc/<pid>/comm, 15 bytes at most): top, htop and the
    whole-system samplers tell the pools apart (every spawned worker's command line is the same multiprocessing one).
    Nothing matches processes by this name (pgrep -f and the launcher read command lines)."""
    return ("bnge:" + name.replace(" ", ""))[:15]


def _named_init(name, init, *initargs):
    """A pool's initializer, after naming its process (proc_name)."""
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL(None, use_errno=True).prctl(15, proc_name(name).encode(), 0, 0, 0)     # PR_SET_NAME
        except (OSError, AttributeError):
            pass
    if jobtrace.ON:                 # (BNGE_JOBTRACE: which pool this process serves)
        jobtrace.proc(name)
    if init is not None:
        init(*initargs)


# s a job may run in a worker before the worker writes every thread's stack to its stderr (the app's server.log), once,
# without stopping it: a hung road process told where it hangs before the pool's watchdog restarts it (GitHub #1058:
# four road processes stopped answering after a teleport, cause unknown). 0: off.
HUNG_DUMP_S = float(os.environ.get("BNGE_HUNG_DUMP_S", "") or 240.0)


HUNG_DUMP_STUCK_S = 30.0    # s later: faulthandler's own timer (_arm_dump)


def _dump_stacks(fd):
    """Every thread's stack to fd in one piece, from a Python thread: the others hold still meanwhile (the GIL)."""
    import faulthandler
    try:
        text = b"Timeout (%.0f s)!\n" % HUNG_DUMP_S
        try:
            with tempfile.TemporaryFile() as fh:
                faulthandler.dump_traceback(file=fh, all_threads=True)
                fh.seek(0)
                stacks = fh.read()
            if not stacks:      # (faulthandler tells of no failed write)
                raise OSError("nothing written")
            text += stacks
        except Exception:       # (no file to be had: the disk full, no descriptor left)
            os.write(fd, text)
            faulthandler.dump_traceback(file=fd, all_threads=True)
            return
        while text:
            text = text[os.write(fd, text):]
    except Exception:           # (diagnostics only)
        pass


class _Armed:
    """An armed stack dump (_arm_dump): at (monotonic s) its time, fd where it goes; off() ends it."""
    __slots__ = ("at", "fd")

    def __init__(self, at, fd):
        self.at, self.fd = at, fd

    def off(self):
        _dumper.off(self)


class _Dumper:
    """The process's one thread that writes its jobs' stack dumps when their time comes, started with the first job and
    kept (a threading.Timer a job was a thread a job). It sleeps until the earliest time it knew when it fell asleep:
    a later job never wakes it, so short jobs one after another cost it one wake-up in HUNG_DUMP_S."""

    def __init__(self):
        self.cond = threading.Condition(threading.Lock())
        self.jobs = []          # (the _Armed whose dump is not written and not called off)
        self.wake = 0.0         # (monotonic s the thread sleeps until)
        self.thread = None

    def add(self, armed):
        with self.cond:
            self.jobs.append(armed)
            if self.thread is None or not self.thread.is_alive():       # (dead: a forked child's)
                self.thread = threading.Thread(target=self._run, name="hung-dump", daemon=True)
                self.thread.start()
            elif armed.at < self.wake:
                self.cond.notify()

    def off(self, armed):
        import faulthandler
        with self.cond:         # (its dump under way has cancelled faulthandler's: the next job's is left alone)
            if armed in self.jobs:
                self.jobs.remove(armed)
                faulthandler.cancel_dump_traceback_later()

    def _run(self):
        import faulthandler
        while True:
            with self.cond:
                while True:
                    now = time.monotonic()
                    first = min(self.jobs, key=lambda j: j.at, default=None)
                    if first is not None and first.at <= now:
                        break
                    self.wake = math.inf if first is None else first.at
                    self.cond.wait(None if first is None else first.at - now)
                self.jobs.remove(first)
                faulthandler.cancel_dump_traceback_later()
            _dump_stacks(first.fd)


_dumper = _Dumper()
if hasattr(os, "register_at_fork"):     # (a forked child: the lock may be held and the parent's thread still wait in it)
    os.register_at_fork(after_in_child=_dumper.__init__)


def _arm_dump():
    """A stack dump after HUNG_DUMP_S (its _Armed), or None (off, or no stderr: pythonw). By a Python thread (_Dumper),
    not faulthandler's dump_traceback_later: that one reads the threads' frames without the GIL, while they run, and a
    road tile past 240 s crashed its process that way (2 of 8 runs at Yokohama; 3 of 3 with 20 busy threads in a test).
    It is left for a process whose GIL a native call holds for good: no Python thread runs there, and no frame changes.
    (A process stopped, or a machine asleep, across both times can still get that one while its threads run.)"""
    if HUNG_DUMP_S <= 0:
        return None
    armed = None
    try:
        import faulthandler
        armed = _Armed(time.monotonic() + HUNG_DUMP_S, sys.stderr.fileno())
        # (one such timer a process: with two jobs at once in one process only the later one's stands; our pools run one)
        faulthandler.dump_traceback_later(HUNG_DUMP_S + HUNG_DUMP_STUCK_S, repeat=False, file=sys.stderr)
        _dumper.add(armed)
        return armed
    except Exception:
        if armed is not None:       # (the job runs without: nobody would call it off, a dump long after its end)
            _dumper.off(armed)
            faulthandler.cancel_dump_traceback_later()
        return None


BEFORE_JOB = None       # () -> None, called in a worker before each job (blockworker.init: late_refresh)


def _call(fn, args, kwargs):
    """A job in the worker, then its memory ceiling (budget.maybe_shed: on a small machine a worker over it drops its
    caches between jobs); never during an idle shed (budget.JOB_LOCK), whose clock it starts again. A job still running
    after HUNG_DUMP_S writes the worker's stacks (_arm_dump)."""
    import budget
    armed = _arm_dump()
    try:
        with budget.job_lock():
            try:
                if BEFORE_JOB is not None:
                    BEFORE_JOB()
                if not jobtrace.ON:
                    return fn(*args, **kwargs)
                return jobtrace.job(fn, args, kwargs)       # (BNGE_JOBTRACE: the same call, its run recorded)
            finally:
                if armed:
                    try:
                        armed.off()
                    except Exception:
                        pass
                try:
                    budget.job_ended()
                    budget.maybe_shed()
                except Exception:
                    pass
    finally:
        if jobtrace.ON:             # (tq411: admit.py's events after the job lock is released, never under it)
            jobtrace.drain_admit()


def _procs(executor):
    """An executor's worker processes (multiprocessing.Process) as it lists them now; [] once shut down."""
    return list((getattr(executor, "_processes", None) or {}).values())


def _running(proc):
    """Whether a worker process has not been seen to end: its exit code not collected yet (read without waiting:
    the executor's own thread reaps it)."""
    return getattr(proc, "pid", None) is not None and \
        getattr(getattr(proc, "_popen", None), "returncode", None) is None


def _shedding(submit):
    """pool.submit with every job wrapped in _call."""
    return lambda fn, *args, **kwargs: submit(_call, fn, args, kwargs)


class _StateLock:
    """The module's one lock (_L below): a threading.Lock that knows whether the calling thread holds it (held; the
    tests' "nothing is called out under the lock"). Not reentrant: the thread that holds it and asks for it again
    (a call out under it that came back in, against rule 3) gets a RuntimeError, not a wait for itself that would
    stop every pool for good."""

    def __init__(self):
        self._l = threading.Lock()
        self._owner = None

    def acquire(self, blocking=True, timeout=-1):
        if self._owner == threading.get_ident():
            raise RuntimeError("pools._L asked for by the thread that holds it")
        got = self._l.acquire(blocking, timeout)
        if got:
            self._owner = threading.get_ident()
        return got

    def release(self):
        self._owner = None
        self._l.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_exc):
        self.release()

    def locked(self):
        return self._l.locked()

    def held(self):
        return self._owner == threading.get_ident()

    _is_owned = held        # (threading.Condition's)


# ONE lock for every pool's state (tq257; before it seven locks and five flags, each added by a fix: Codex r248a-d).
# Under _L, and only under it, are read-to-decide and changed:
#   RespawningPool: _state (RUNNING -> DRAINING -> SHUT), _cell (the executor in use), _old (the replaced ones not
#     settled), _spare, every cell's fields (_Cell), _held and _handed (the gate), _gen and its counts (tasks_per_child's
#     queue), _busy, _last, respawns, rotations, inflight, _cancel, _thread;
#   ElasticPool: extra (the burst), _idle_since, _closed, inflight, its start/stop counts;
#   SlotPool: inflight;
#   _draining (the stopped bursts).
# The rules (the transition-table test in tests/test_pools.py checks each after every event in every state):
#   1. A decision and the change it leads to are one step under _L: no value read before it, or without it, decides.
#      Server.live_busy reads every pool's inflight in one _L step (busy). Advisory readers, lock-free and said so: a
#      reader that only reports (memwatch's by_pool and status) or paces work by one int (_low_loop's inflight,
#      earthd's late_idle): a stale read lets one low or late job in early or late, never strands or drops one.
#   2. inflight is a counter: +1 with the job's admission, -1 when the future its caller holds is done. Never a sum
#      over pools: an ElasticPool counts its own submits, so no start or stop of a burst moves a job out of its count.
#   3. Nothing is called out under _L: no executor's submit or shutdown, no Future's cancel / set_result /
#      set_exception, no process kill, no logging, no caller's callable. Such calls are collected (`after`) and made
#      once _L is released (_after). This module's own done callbacks take _L, which is not reentrant: a future
#      completed under it would stop right there, in any test.
#   4. An executor is shut down only when no job chosen for it is still on its way to it (its cell's `handing`, counted
#      under _L with the choice): no "cannot schedule new futures after shutdown" for a job that was accepted.
#   5. No executor is made in a pool that is a stopped burst's or shut (_fixed); no burst starts and no pool is rotated
#      while a stopped burst is alive (_drain_count; one stopped DRAIN_BLOCK_S ago is taken for hung and not counted).
#      Alive is read from the burst's own pool under _L: not SHUT yet, or one of its processes still running. The
#      exceptions, each a pool that is not a stopped burst: tasks_per_child's swap of a generation whose processes
#      have nothing left to run, recycle (a hung process: killed) and _renew (its processes died).
#   6. No job is stranded: a DRAINING pool still hands its held and queued jobs to its own executors (the gate open,
#      generations still swapped, a broken executor still made again), and is SHUT only with nothing held, queued or
#      on its way; a job that cannot be handed over gets the exception. Stated residuals (tq259 cut-back, Codex
#      r259b-ram accepted): a stopped burst's executor that needs making again fails its jobs (rule 5); a
#      tasks_per_child pool whose spare executor can never be made keeps its queued jobs until the OS recovers or a
#      cancelling shutdown.
#   7. No executor is made and no thread started under _L (a slow or failing call inside a decision): a replacement
#      uses a spare executor made outside it (_stock) and installed by the decision (_install); a burst's pool is made
#      outside it and installed by the decision (ElasticPool.submit), discarded when the decision refuses it.
#   8. Every executor is one _Cell with one owner and a forward-only state: in use (_cell) -> retired (in _old, no job
#      chosen for it) -> down (its one shutdown call made, by the one thread that set `calling`, never waiting) ->
#      settled (down and none of its processes running: dropped from _old). A job reaches at most one executor's
#      submit: it goes to another only when the wrapper rejected it before calling the first one's (its look found it
#      broken or poisoned). An executor whose submit was called and did not return a dispatched future (raised, any
#      exception; or its manager thread not running) is poisoned: no job is handed to it, it is shut down once none is
#      on its way (whether or not a new one can be made) and made again as a broken one is; the job may still run
#      there and is BrokenProcessPool to its caller (an interrupt as raised). Once down without a manager started its
#      processes are killed (again at every look while one runs) and reaped here (orphan: no other thread would);
#      every kill is _kill's (a pidfd or the spawn handle: never a process that got a reaped worker's pid; a bound
#      path refused falls back to the look and the kill by pid; ended only on proof, a look that cannot tell is no
#      end: Windows kills through the handle, POSIX withholds a signal it cannot prove is the worker's; a kill refused
#      or withheld is warned: never silently nothing). Every
#      submitted job is thus handed to a process or failed (rule 6), by one executor. Its processes are read live
#      from the executor's own dict (a worker a late job starts in a replaced executor is in it), never from a
#      snapshot; every reader (_procs_now: CPU, recycle, a stopped burst's count) reads every cell.
#      Nothing called from an executor's manager thread (a done callback) calls that executor (_on_manager_thread: its
#      shutdown offloaded, no wait; shutdown(wait=True) joins only managers that started). Stated residual: a callback
#      on its queue feeder thread, or on two SlotPool loops at once, that calls shutdown(wait=True) waits for good
#      (no caller does).
# Other locks (_low_cv, _live_lock, SlotPool's _queue_cv and _free_cv, CpuWatch's, _unkilled_lock) are leaves of their
# own features (_unkilled_lock: taken by _kill outside _L, nothing called under it but the warned set's own methods);
# _L is never held while one of them is taken (SlotPool takes _L under _queue_cv, for its count alone; _low_loop under
# _low_cv, for the pool's state alone).
_L = _StateLock()
RUNNING, DRAINING, SHUT = "running", "draining", "shut"


def _after(calls):
    """The calls collected under _L, made now it is released (rule 3)."""
    for call in calls:
        try:
            call()
        except Exception as e:      # (an executor already broken, a process already gone)
            log.debug("pools: %s: %s", type(e).__name__, e)


def _on_manager_thread():
    """Whether the calling thread is an executor's own (concurrent.futures' manager thread: a done callback of a job
    that ended or of a broken executor, run while that thread holds the executor's shutdown lock: a shutdown of that
    executor from there would wait for itself, rule 8)."""
    kind = getattr(getattr(concurrent.futures, "process", None), "_ExecutorManagerThread", None)
    return kind is not None and isinstance(threading.current_thread(), kind)


def _offload(fn):
    """fn run by a thread of its own (a cell's shutdown asked for on an executor's own thread, rule 8). False when no
    thread could be started (tried again by the next look: RespawningPool._retry)."""
    try:
        threading.Thread(target=fn, daemon=True, name="pools-shutdown").start()
        return True
    except RuntimeError:
        return False


def _started(thread):
    """Whether thread (an executor's manager) was started: CPython stores it before its start(), and keeps it when that
    start() raises (never tried again). Thread.ident is set by the new thread before start() returns; a start() whose
    wait was interrupted (KeyboardInterrupt) leaves a launched thread that sets it later. So False is "not yet", never
    "never": nothing decides a replay on it (Codex r259c-ram P1); it marks a job its caller's error (_dispatching) and
    an orphan's processes to kill (killing those of a shut executor is harmless if its manager runs after all)."""
    return thread is not None and getattr(thread, "ident", None) is not None


def _dispatching(ex):
    """(after a submit returned) Whether ex's jobs are handed to its processes: its manager thread started (CPython
    3.12 / 3.14 start it in the first submit, under the executor's shutdown lock with the whole submit: once a submit
    has returned, the start has been made, has failed, or was interrupted and may still run: _started). False: the
    job is its caller's error, not handed on. An executor without one (not CPython's): True."""
    m = getattr(ex, "_executor_manager_thread", None)
    return m is None or _started(m)


def _reap(proc):
    """A process of an executor without a manager thread looked at: its exit code collected (no other thread does)."""
    try:
        proc._popen.poll()
    except Exception:
        pass


EXITED, ALIVE, UNKNOWN = "exited", "alive", "unknown"     # (_look_exit's answers)


def _look_exit(popen):
    """Whether a worker process has ended, three-valued (Codex r259e-ram P2: a probe that fails is no proof of
    either): EXITED only on proof (its exit code collected; its sentinel ready on a valid descriptor: POSIX, the
    worker's end of that pipe closed by its exit, before anyone collects it; Windows, its process handle signalled);
    ALIVE when the look worked and saw no end; UNKNOWN for anything else (no sentinel; a descriptor _fd_id cannot
    prove an open pipe, before or after the call; an erroring one, POLLNVAL / POLLERR, which CPython's selector
    reports as ready; the look raising any exception). Never waits."""
    try:
        if getattr(popen, "returncode", None) is not None:
            return EXITED
        fd = getattr(popen, "sentinel", None)
        if fd is None:
            return UNKNOWN
        return _look_handle(fd) if _WINDOWS else _look_fd(fd)
    except Exception:
        return UNKNOWN


def _look_fd(fd):
    """(POSIX; _look_exit) The sentinel pipe looked at without waiting, only once proven (_fd_id: an open pipe; never
    a number select() or poll() is handed unchecked, Codex r259l-ram P2: Linux's and XNU's select() leave the bit of
    a number past the descriptor table set, "ready") and only if still the same pipe after the call (closed and
    replaced meanwhile: UNKNOWN): POLLIN / POLLHUP EXITED (end of file: the worker's write end closed; no one writes
    to it), POLLNVAL / POLLERR UNKNOWN, nothing ALIVE. Without poll() (some macOS builds) select() (a descriptor past
    FD_SETSIZE: CPython raises, UNKNOWN through _look_exit)."""
    import select
    before = _fd_id(fd)
    if before is None:
        return UNKNOWN
    poll = getattr(select, "poll", None)
    if poll is None:
        seen = EXITED if select.select([fd], [], [], 0)[0] else ALIVE
    else:
        p = poll()
        p.register(fd, select.POLLIN)
        ev = 0
        for _, e in p.poll(0):
            ev |= e
        if ev & (select.POLLNVAL | select.POLLERR):
            return UNKNOWN
        seen = EXITED if ev & (select.POLLIN | select.POLLHUP) else ALIVE
    return seen if _fd_id(fd) == before else UNKNOWN


def _fd_id(fd):
    """(_look_fd) What a sentinel descriptor names, (device, inode), when a look can trust it: a plain int >= 0 that
    os.fstat finds open and a pipe (every POSIX start method's sentinel: os.pipe) or a socket; else None (not open,
    not an int, negative, too big, a regular file, a device or a directory: select() / poll() call those "ready")."""
    if type(fd) is not int or fd < 0:
        return None
    try:
        st = os.fstat(fd)
    except Exception:
        return None
    if not (stat.S_ISFIFO(st.st_mode) or stat.S_ISSOCK(st.st_mode)):
        return None
    return st.st_dev, st.st_ino


def _look_handle(handle):
    """(Windows; _look_exit) The worker's process handle looked at without waiting: signalled EXITED, else ALIVE."""
    import multiprocessing.connection
    return EXITED if multiprocessing.connection.wait([handle], 0) else ALIVE


_WINDOWS = sys.platform == "win32"
_unkilled = weakref.WeakSet()       # (workers whose kill was refused or withheld everywhere, already warned about)
_unkilled_lock = threading.Lock()   # (a leaf: the warning's claim alone, never held while logging or signalling)


def _kill(proc):
    """(outside _L) A worker process of this module's executors killed: every kill made here (an orphan's, its
    retries, recycle). Never another process that got the worker's pid after another thread collected its exit
    (memwatch's active_children, the executor's manager, an orphan's _reap: Codex r259c-ram P2), and never silently
    nothing for a worker not PROVEN ended (Codex r259d-ram P2 1, r259e-ram P2). Ended means proof: _look_exit's
    EXITED (exit collected, a valid sentinel ready) or ESRCH; a look that cannot tell (UNKNOWN) is never "ended".
    Windows: the process handle kept from its start (multiprocessing's kill: TerminateProcess), whatever the look
    but EXITED (the handle is the worker's: no pid involved). POSIX: the bound path first (_kill_bound: a pidfd, a
    look that saw it ALIVE, the signal through the pidfd); any other outcome of it (no pidfd here: another POSIX, a
    kernel before 5.3; a sandbox refusing pidfd_open or pidfd_send_signal; no fd left; the look after the open
    UNKNOWN) falls through to a fresh look: ALIVE -> the kill by pid (stated residual: a pid reused between that look
    and the kill); UNKNOWN -> no signal (its identity unproven) and a warning. A kill refused there too is a warning.
    Warned once per process; the worker stays tracked (its exit code not collected): an orphan is killed again at
    every look (_retry), a hung job's at the watchdog's next recycle. True when a signal was sent; never raises."""
    popen = getattr(proc, "_popen", None)
    pid = getattr(popen, "pid", None)
    if not isinstance(pid, int) or pid <= 0 or _look_exit(popen) == EXITED:
        return False                # (a pid of 0 or below names a process group: never a worker)
    if not _WINDOWS:
        done = _kill_bound(popen, pid)
        if done is not None:
            return done
        seen = _look_exit(popen)
        if seen == EXITED:
            return False
        if seen != ALIVE:
            _warn_unkilled(proc, pid, "its end could not be looked at: not signalled by pid")
            return False
    try:
        proc.kill()
        return True
    except ProcessLookupError:      # (ended meanwhile)
        return False
    except Exception as e:
        _warn_unkilled(proc, pid, "%s: %s" % (type(e).__name__, e))
        return False


def _warn_unkilled(proc, pid, why):
    """(_kill) A worker not killed warned about, once per process: the claim made atomically (_unkilled_lock: the
    watchdog, the memory watch and a shutdown can be refused for the same worker at once, Codex r259e-ram P3), the
    warning logged outside the lock."""
    with _unkilled_lock:
        try:
            warn = proc not in _unkilled
            _unkilled.add(proc)
        except TypeError:           # (not weakly referable)
            warn = True
    if warn:
        log.warning("pools: worker %s could not be killed (%s); tried again while it runs", pid, why)


def _kill_bound(popen, pid):
    """(POSIX; _kill) The kill through a pidfd opened FIRST, then the worker seen ALIVE (_look_exit), then the signal
    through that pidfd. The worker was started before the open and is alive after it, so it held the pid at the open
    and the pidfd is its own; when it has ended nothing is signalled. True signalled, False ended (EXITED, or ESRCH
    at the open or the send); None undecided (no pidfd here; refused at either step; the look after the open UNKNOWN:
    _kill looks again). The pidfd is always closed; a close that fails changes nothing."""
    open_fd, send = getattr(os, "pidfd_open", None), getattr(signal, "pidfd_send_signal", None)
    if open_fd is None or send is None:
        return None
    try:
        fd = open_fd(pid)
    except ProcessLookupError:
        return False
    except Exception:
        return None
    try:
        seen = _look_exit(popen)
        if seen != ALIVE:
            return False if seen == EXITED else None
        send(fd, getattr(signal, "SIGKILL", 9))
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


class _Cell:
    """One executor of a RespawningPool (rule 8), its fields under _L: handing, the jobs chosen for it and not yet in
    it; closing, None while in use (a poisoned one's is set at its poisoning, in use or not), else the cancel_futures
    its shutdown is to have (only ever grows: False -> True);
    calling, a thread is making its shutdown call (the only one that makes it); sent, the cancel_futures of the last
    call returned (None before); down, a call returned; manager, the executor's own thread taken before the first call
    (the call drops the executor's reference to it);
    poisoned, a submit to it was called and gave no dispatched future (raised anything, or its manager thread not
    running): no job is handed to it any more (a job chosen for it fails at its look and goes to a new one), it is shut
    down once none is on its way, and made again as a broken one is; orphan, down without its manager thread started:
    its processes (idle: nothing handed them a job) killed (_kill) and reaped here, no other thread would (a thread
    whose interrupted start() runs it later finds them killed and fails its jobs, their callers' errors already). procs: the executor's own dict of processes, kept when its shutdown drops the executor's reference to it
    (CPython keeps that one dict for the executor's life: the manager thread holds it, a late submit's process is
    added to it)."""
    __slots__ = ("ex", "procs", "handing", "closing", "calling", "sent", "down", "manager", "poisoned", "orphan")

    def __init__(self, ex):
        self.ex, self.procs = ex, {}
        self.handing, self.closing, self.calling, self.sent = 0, None, False, None
        self.down, self.manager, self.poisoned, self.orphan = False, None, False, False
        self._dict()

    def _dict(self):
        d = getattr(self.ex, "_processes", None)
        if isinstance(d, dict):
            self.procs = d
        return self.procs

    def running(self):
        """(under _L) Its processes not seen to end, read now."""
        d = self._dict()
        for _ in range(3):
            try:
                procs = list(d.values())
                break
            except RuntimeError:        # (changed while read: the executor starting or reaping one)
                continue
        else:
            procs = list(dict(d).values())
        if self.orphan:
            for p in procs:
                _reap(p)
        return [p for p in procs if _running(p)]

    def unusable(self):
        """Broken (CPython's own flag) or poisoned: no job is to be given to it."""
        return self.poisoned or bool(getattr(self.ex, "_broken", False))

    def settled(self):
        """(under _L) Down and none of its processes running: nothing of it is left to watch."""
        return self.down and not self.running()


class _Job:
    """A job waiting in a RespawningPool (at its gate, in tasks_per_child's queue): outer, the future its caller has;
    token, its count at the gate once let through (_hand); gen, counted in tasks_per_child's generation."""
    __slots__ = ("outer", "fn", "args", "kwargs", "token", "gen")

    def __init__(self, fn, args, kwargs, token=None):
        self.outer = concurrent.futures.Future()
        self.fn, self.args, self.kwargs, self.token, self.gen = fn, args, kwargs, token, False


_STOCK = object()       # (RespawningPool._select's step: a spare executor to make outside _L, rule 7)


class RespawningPool:
    """ProcessPoolExecutor(*args, **kwargs) made again when broken. submit / shutdown as the executor's."""

    _THREAD = True      # (tests: False, no queue thread; they run _pump themselves)
    _burst = False      # (an ElasticPool's extras: once stopped no executor is made in it any more, _fixed)

    def __init__(self, name, *args, hung_s=None, tasks_per_child=0, tasks_keep_mb=0.0, over_limit_gate=False,
                 burst=False, **kwargs):
        # (made outside _L, rule 7; burst: an ElasticPool's extras, _fixed once stopped)
        kwargs = dict(kwargs, initializer=functools.partial(_named_init, name, kwargs.get("initializer")),
                      initargs=tuple(kwargs.get("initargs", ())))         # (its processes named: proc_name)
        self.name, self._args, self._kwargs = name, args, kwargs
        try:
            import xproc
            xproc.init_waits()
        except Exception:
            pass
        self._ext_pids = set()
        self._state = RUNNING       # RUNNING; DRAINING (shutdown asked: no new job, its waiting ones still handed
        #                             over); SHUT (nothing waits or is on its way: the last executor shut down)
        self._burst = bool(burst)
        ex = self._make()
        self._cell = _Cell(ex)      # the executor in use (rule 8)
        self._old = []              # replaced executors (_Cell) not settled yet
        self._spare = None          # an executor made outside _L for the next replacement (_stock, _install)
        self._cv = threading.Condition(_L)      # (the queue thread's and shutdown(wait=True)'s wait)
        self._thread = None         # the queue thread (_pump), started here for a pool whose jobs can wait
        self._busy = False          # a waiting job is on its way to the executor (one at a time: their order kept)
        self._cancel = False        # shutdown's cancel_futures (only ever grows)
        self._last = -float("inf")
        self.respawns = 0
        self.inflight = 0           # jobs submitted and not done (Server.live_busy: the saved areas' downloads wait)
        self.workers = getattr(self._cell.ex, "_max_workers", None) or 1
        # submit_low's jobs: given to the processes only while fewer than `workers` jobs are in flight, or when none of
        # them is (one at a time beside the rest); a thread of its own hands them over
        self._low, self._low_active = collections.deque(), 0
        self._low_cv = threading.Condition()
        self._low_thread = None
        # The gate (over_limit_gate; _admit): while the server is over its memory limit (budget.OVER_LIMIT, memwatch.py)
        # the processes are handed one job at a time (half of them once budget.GATE_RELAXED), the rest held here, not
        # queued in the executor: jobs of minutes went on being started in every process while the server was far
        # over its limit, where a shed only acts between jobs. Only for background work (earthd: the far tiles, the
        # far buildings): never a pool whose jobs a player's request can wait on (the blocks, the road tiles, the late
        # pool's seat rebuilds and live geotile retries). Bounded: a job
        # handed over GATE_SLOT_S ago no longer holds the next one back. Without it (the default) every job goes
        # straight to the executor, as before. A held job is never moved to another pool: it runs in this one
        self.over_limit_gate = bool(over_limit_gate)
        self._held = collections.deque()        # _Job not let through yet
        self._handed = {}                       # token -> when let through (time.monotonic()), not done
        self._handed_n = 0
        # tasks_per_child (tasks_per_child_kw; 0: off): the pool's own queue. A "generation" is one executor's
        # processes: it is handed tasks_per_child jobs a process, at most `workers` at once (none waits inside the
        # executor), and once they are all done the executor is swapped: the old processes exit at once with
        # nothing left to run, the next jobs start fresh ones (never the old beside the new, as rotate() with a
        # backlog would be)
        self.tasks_per_child = max(0, int(tasks_per_child or 0))
        self._gen = collections.deque()         # _Job not handed over yet
        self._gen_active = 0                    # handed over (or on their way) and not done
        self._gen_jobs, self._gen_cell = 0, None    # jobs handed to the executor of _gen_cell so far
        # tasks_keep_mb (0: off): a generation that has had its jobs goes on while its processes are smaller than this,
        # looked at after each job (_small, outside _L; the cell it was true of, or None: _gen_kept). By jobs alone a
        # road process was replaced after 40 of them whatever they were: with the tiles kept on disk that was 5 s and
        # under 1 CPU-s of work at ~170 MB, for a start of ~2 CPU-s and its warm caches
        self.tasks_keep_mb = float(tasks_keep_mb or 0.0)
        self._gen_kept = None
        # hung_s: a job running (out of the queue) this long means its process hangs: the pool is recycled whoever waits
        # for it (GitHub #1058: four road processes stopped finishing jobs after a teleport; the AI road graph's and
        # the terrain patches' bare .result() never timed out, the road geotiles behind them never left the queue to
        # start their own 300 s, and nothing restarted the processes for 16 minutes)
        self.hung_s = hung_s
        self._live = {}             # in-flight future -> when the watchdog first saw it running (None: still queued)
        self._live_lock = threading.Lock()
        # busy or hung (overdue): its processes' CPU, read by the watchdog and result_running(pool=) while jobs run
        self.cpu = CpuWatch(every=min(CPU_SAMPLE_S, self.WATCH_S) if hung_s else CPU_SAMPLE_S)
        self._warned = weakref.WeakSet()    # jobs past their time whose waiting on was logged (once each)
        # the memory watch (budget.ROTATE_MB: small machines): a worker over it has its pool rotated (rotate)
        self.rotations = 0
        self._last_rotate = time.monotonic()
        # Its threads, every one started before it is stored and never under _L (rule 7). A pool whose jobs can wait
        # here (gated, tasks_per_child) has its queue thread from now on, so no job waits without one. A thread that
        # cannot start fails the pool's making (its caller's error) and leaves nothing running: what was started
        # ends with the pool shut down here (the queue thread at SHUT, the watches at their next look: _ended).
        try:
            if self._THREAD and (self.over_limit_gate or self.tasks_per_child):
                t = threading.Thread(target=self._pump, args=(True,), daemon=True, name=f"{name}-queue")
                t.start()
                self._thread = t
            if hung_s:
                threading.Thread(target=self._watch, name=f"{name} watchdog", daemon=True).start()
            threading.Thread(target=self._mem_watch, name=f"{name} memory", daemon=True).start()
        except BaseException:
            self.shutdown(wait=False)
            raise

    def _make(self):
        """A new executor: the one place this module makes one (it starts no process before its first job)."""
        return ProcessPoolExecutor(*self._args, **self._kwargs)

    @property
    def _pool(self):
        """The executor in use (memwatch's process list)."""
        return self._cell.ex

    def _fixed(self):
        """(under _L) No executor is made in this pool any more: shut, or a stopped burst's (rule 5)."""
        return self._state == SHUT or (self._burst and self._state != RUNNING)

    def _close(self, cell, cancel, after):
        """(under _L) An executor no longer in use: shut down (after, _shut_cell) once no job is on its way to it (rule
        4), by one thread (calling); called again with cancel when a later shutdown asks for it (closing only grows)."""
        cell.closing = bool(cancel) or bool(cell.closing)
        if cell.handing == 0 and not cell.calling and (cell.sent is None or (cell.closing and not cell.sent)):
            cell.calling = True
            after.append(functools.partial(self._shut_cell, cell))

    def _shut_cell(self, cell):
        """(outside _L; the thread that set cell.calling) The executor's shutdown call, without waiting, sent again
        while a cancel asked for meanwhile was not in the last one (CPython: a second call's cancel_futures replaces
        the first's); then down. An executor whose manager thread never started (poisoned, _to_pool) has its
        processes killed and reaped here (orphan: idle, nothing ever handed them a job, no other thread would end
        them). On an executor's own thread the call is made by another (rule 8)."""
        if _on_manager_thread():
            if _offload(functools.partial(self._shut_cell, cell)):
                return
            with _L:
                cell.calling = False        # (no thread now: the next look tries again, _retry)
            return
        if cell.manager is None:
            cell.manager = getattr(cell.ex, "_executor_manager_thread", None)
        while True:
            with _L:
                cancel = bool(cell.closing)
            try:
                cell.ex.shutdown(wait=False, cancel_futures=cancel)
            except Exception as e:          # (an executor already broken)
                log.debug("%s shutdown: %s: %s", self.name, type(e).__name__, e)
            with _L:
                cell.sent = bool(cell.sent) or cancel
                if cell.closing and not cell.sent:
                    continue
                cell.orphan = not _started(cell.manager)
                kill = list(cell.running()) if cell.orphan else []
                cell.calling, cell.down = False, True
                self._cv.notify_all()
            for p in kill:
                _kill(p)
            return

    def _retry(self, after):
        """(under _L) Settled cells dropped; a closing cell whose call could not be made (no thread) asked again (a
        poisoned one is closing from its poisoning on, in use or not: _to_pool); an orphan's processes still running
        killed again (a kill that failed, Codex r259b-ram P2)."""
        self._old = [c for c in self._old if not c.settled()]
        for c in self._old + [self._cell]:
            if c.closing is not None:
                self._close(c, c.closing, after)
            if c.orphan:
                after.extend(functools.partial(_kill, p) for p in c.running())

    def _install(self, cancel, after):
        """(under _L) The spare executor in use from now on; the old one retired and shut down once no job is on its
        way to it (rule 4). The callers decide whether one may be made (rule 5) and that a spare is there (rule 7)."""
        old, self._cell, self._spare = self._cell, _Cell(self._spare), None
        self._old.append(old)
        self._close(old, cancel, after)

    def _stock(self):
        """(outside _L) A spare executor made for the next replacement (rule 7); one made in vain (a spare there
        already, the pool fixed meanwhile) shut down. False when none could be made."""
        try:
            ex = self._make()
        except Exception as e:
            log.warning("%s: no new executor (%s: %s)", self.name, type(e).__name__, e)
            return False
        with _L:
            if self._spare is None and not self._fixed():
                self._spare, ex = ex, None
        if ex is not None:
            _after([functools.partial(ex.shutdown, wait=False)])
        return True

    def _release(self, cell, after):
        """(under _L) A job chosen for cell's executor is in it (or failed to get there)."""
        cell.handing -= 1
        if cell.closing is not None:
            self._close(cell, cell.closing, after)
        self._cv.notify_all()

    def _procs_now(self):
        """(under _L) The pool's processes not seen to end: every cell's (in use and retired), read live (rule 8)."""
        self._old = [c for c in self._old if not c.settled()]
        return [p for c in [self._cell] + self._old for p in c.running()]

    def _alive(self):
        """(under _L) The processes of this pool still alive, at least 1 while it is not SHUT or one of its executors'
        shutdown calls has not returned (a stopped burst alive: _drain_count)."""
        n = len(self._procs_now())
        if n or (self._state == SHUT and all(c.down for c in [self._cell] + self._old)):
            return n
        return 1

    def _look(self):
        """(outside _L: the pool's own watch threads, every look) A retired cell whose shutdown call could not be
        offloaded (no thread could start: calling reset) asked again from here, a thread of ours that is no executor's
        (_retry); without it only a shutdown(wait=True) asked again, and the executor and its processes stayed. True
        once the pool has ended (its watch threads end)."""
        after = []
        with _L:
            self._retry(after)
            ended = self._ended()
        _after(after)
        return ended

    def _ended(self):
        """(under _L) SHUT with every executor settled: the pool's own threads (watchdog, memory) end."""
        return self._state == SHUT and not self._procs_now() and all(c.down for c in [self._cell] + self._old)

    def _to_pool(self, cell, fn, args, kwargs):
        """A job chosen for cell's executor under _L (cell.handing counted there) given to it: the executor's future.
        Rule 4 keeps the executor open until the job is in it: a rotation or a shutdown meanwhile waits for this.
        Every job ends here dispatched (a future from an executor whose manager thread runs) or failed (the exception,
        its caller's or, from _give, its outer future's). A job reaches at most ONE executor's submit (Codex r259c-ram
        P1): it goes to a new executor only when the wrapper rejected it before calling the first one's submit (its
        look found the executor broken or poisoned: never in it). Once that submit is called, any outcome but a
        dispatched future (an exception of any type, BrokenProcessPool included: CPython queues the job before it
        starts a process or the manager thread, and a custom reducer can raise after; or a future whose executor's
        manager is not running, which an interrupted start() can still launch later) poisons the executor and is the
        caller's: an Exception as BrokenProcessPool with its cause (callers retry that: the job may then run twice,
        stated residual (a)), an interrupt as raised. A poisoned executor is shut down once no job is on its way to
        it (Codex r259b-ram P2) and made again for the jobs after it (_renewed take=False; after an interrupt by the
        next job's look)."""
        first = True
        while True:
            fut = error = None
            called = False
            try:
                if cell.unusable():
                    # (its submit would raise this; asked anyway from the executor's own thread breaking it, a done
                    # callback there, it would wait for good for the lock that thread holds: rule 8)
                    raise NeverRan(f"{self.name} executor broken")
                called = True
                fut = runtimeprofiler.collector.submit(_shedding(cell.ex.submit), self.name, fn, args, kwargs)
                if not _dispatching(cell.ex):
                    fut, error = None, BrokenProcessPool(f"{self.name}: its executor's manager thread did not start")
            except BaseException as e:
                fut, error = None, e
            after = []
            with _L:
                self._release(cell, after)
                if called and error is not None:
                    cell.poisoned = True
                    self._close(cell, False, after)     # (once no job is on its way: rule 4)
                stopping = self._state != RUNNING
            _after(after)
            again = None
            if isinstance(error, Exception):            # (an interrupt: the caller's as raised, never handed on)
                if called:
                    cause = error
                    error = BrokenProcessPool(f"{self.name}: submit failed ({type(cause).__name__}: {cause}); the "
                                              "job may still run in that executor")
                    error.__cause__ = cause
                if first:
                    try:
                        again = self._renewed(cell, take=not called)
                    except BrokenProcessPool as e:
                        if not called:      # (no new executor now: the job's own error kept as the cause)
                            e.__cause__, error = error, e
            if again is not None and not called:
                cell, first = again, False
                continue
            if stopping:
                self._pump()        # (the last job on its way of a pool being shut down: rule 6's last step)
            if error is not None:
                raise error
            return fut

    def _cap(self):
        """The most jobs handed over at once now: None (no cap) unless this pool is gated and the server is over its
        memory limit; then 1, or half the processes once the gate is relaxed (budget.GATE_RELAXED)."""
        if not self.over_limit_gate or not budget.OVER_LIMIT:
            return None
        return max(1, (self.workers + 1) // 2) if budget.GATE_RELAXED else 1

    def _open(self, now):
        """(under _L) May one more job be let through the gate at now? Jobs let through GATE_SLOT_S ago or more are
        not counted (the bounded wait). Always once the pool is being shut down."""
        if self._state != RUNNING:
            return True
        cap = self._cap()
        if cap is None:
            return True
        return sum(1 for t in self._handed.values() if now - t < GATE_SLOT_S) < cap

    def _hand(self, now):
        """(under _L) A job counted as let through the gate at now: its token (_unhand)."""
        self._handed_n += 1
        self._handed[self._handed_n] = now
        return self._handed_n

    def _unhand(self, token):
        """(under _L) That job done, or never handed over."""
        if token is not None:
            self._handed.pop(token, None)
            self._cv.notify_all()

    def _wake(self):
        """(under _L) A job waits: the queue thread (started with the pool, rule 7) woken."""
        self._cv.notify_all()

    def _admit(self, fn, args, kwargs):
        """(under _L) submit's first half, the job accepted and counted in one step with the look at the pool's state:
        a _Job when it waits (held at the gate: over the limit and the cap reached, or others before it; or in
        tasks_per_child's queue), else (cell, token, fn, args, kwargs), on its way to cell's executor (_handover)."""
        if self._state != RUNNING:
            raise RuntimeError("cannot schedule new futures after shutdown")
        now, token, job = time.monotonic(), None, None
        if self.over_limit_gate:
            if self._held or not self._open(now):
                job = _Job(fn, args, kwargs)
                self._held.append(job)
            else:
                token = self._hand(now)
        if job is None and self.tasks_per_child:
            job = _Job(fn, args, kwargs, token)
            self._gen.append(job)
        self.inflight += 1
        if job is not None:
            self._wake()
            return job
        self._cell.handing += 1
        return (self._cell, token, fn, args, kwargs)

    def _handover(self, got):
        """submit's second half, outside _L: _admit's job given to its executor unless it waits. Its future (the
        executor's own when it did not wait, as before)."""
        if isinstance(got, _Job):
            fut = got.outer
        else:
            cell, token, fn, args, kwargs = got
            try:
                fut = self._to_pool(cell, fn, args, kwargs)
            except BaseException:
                with _L:
                    self.inflight = max(0, self.inflight - 1)
                    self._unhand(token)
                raise
            if token is not None:
                fut.add_done_callback(lambda _f, t=token: self._unhanded(t))
        if self.hung_s:
            with self._live_lock:
                self._live[fut] = None
        fut.add_done_callback(self._done)
        return fut

    def submit(self, fn, *args, **kwargs):
        with _L:
            got = self._admit(fn, args, kwargs)
        return self._handover(got)

    def _unhanded(self, token):
        with _L:
            self._unhand(token)

    def _done(self, _fut):
        with _L:
            self.inflight = max(0, self.inflight - 1)
        if self.hung_s:
            with self._live_lock:
                self._live.pop(_fut, None)
        if self._low:
            with self._low_cv:
                self._low_cv.notify()

    def _pump(self, block=False):
        """The pool's waiting jobs moved on: each step chosen under _L (_select), carried out outside it (a job given to
        its executor, a spare executor made: _STOCK). block: the queue thread, waiting for the next step until the pool
        is SHUT; else until nothing can be done now (shutdown, the last job on its way of a pool being shut down, the
        tests). Every step inside one handler: the queue thread ends only at SHUT (rule 6)."""
        while True:
            after = []
            try:
                with _L:
                    while True:
                        step = self._select(time.monotonic(), after)
                        if step is not None or after or not block:
                            break
                        if self._state == SHUT:
                            self._thread = None
                            return      # (nothing waits and nothing can any more: _admit)
                        # (budget.OVER_LIMIT and the let-through jobs' ages looked at every GATE_POLL_S while jobs are
                        # held; a broken executor's RESPAWN_S every second)
                        self._cv.wait(timeout=GATE_POLL_S if self._held else 1.0 if self.tasks_per_child else None)
                calls, after = after, []
                _after(calls)
                if step is None:
                    if not block:
                        return
                elif step is _STOCK:
                    if not self._stock():
                        if not block:
                            return
                        with _L:
                            self._cv.wait(timeout=1.0)
                else:
                    self._give(*step)
            except Exception as e:      # (never let the queue thread die while it has work)
                _after(after)
                log.warning("%s queue: %s: %s", self.name, type(e).__name__, e)
                if not block:
                    return
                with _L:
                    self._cv.wait(timeout=1.0)

    def _select(self, now, after):
        """(under _L) The next waiting job to give to the executor: (job, cell), counted on its way (_busy,
        cell.handing); None when there is none now. On the way to it, every change that needs no call out is made here:
        held jobs let through the gate, a generation's executor swapped or a broken one made again (tasks_per_child),
        and DRAINING -> SHUT once nothing is held, queued or on its way (rule 6)."""
        if self._busy:
            return None
        while self._held and self._open(now):
            job = self._held.popleft()
            if self.tasks_per_child:            # (to the queue, still pending: counted at the gate from now)
                job.token = self._hand(now)
                self._gen.append(job)
            elif job.outer.set_running_or_notify_cancel():
                job.token = self._hand(now)
                return self._take(job)
            # (else cancelled while it waited: result_running's abandon)
        limit = self.tasks_per_child * self.workers
        # (not once SHUT: nothing is queued and no executor is made any more, _renew would refuse. A stopped burst has
        # no such queue: ElasticPool makes its bursts without tasks_per_child)
        while self.tasks_per_child and self._state != SHUT:
            cell = self._cell
            if cell is not self._gen_cell:      # (rotated, recycled or made again meanwhile: a new generation)
                self._gen_cell, self._gen_jobs, self._gen_kept = cell, 0, None
            full = self._gen_jobs >= limit and self._gen_kept is not cell
            if cell.unusable() and self._gen_active == 0 \
                    and (self._gen or (full and self._state == RUNNING)):
                # A broken executor (its process died: the system short of memory, a native crash, a process that
                # could not start) is made again here, at most every RESPAWN_S, the jobs kept in the queue meanwhile.
                # Before 1.10.1 only a submit made it again: a generation that filled while broken asked rotate()
                # (which refuses a broken pool) for good, and two deaths within RESPAWN_S failed the queued jobs one
                # after the other until the generation was full; every later road, tree and far building job then
                # waited in the queue for ever (the loading line stuck at a few %, 1.10.0-beta, low Max RAM: the
                # compact layouts' road processes)
                if now - self._last < RESPAWN_S:
                    break                       # (too soon: looked at again within a second, _pump's wait)
                if self._renew(cell, now, after) is None:
                    return _STOCK               # (a spare executor first, made outside _L: rule 7)
            elif full and self._gen_active == 0 and (self._gen or self._state == RUNNING):
                # the generation has had its jobs and finished them: swapped at once, not at the next submit (an idle
                # server gets the memory back; the fresh executor starts its processes with its first job). Its
                # processes have nothing left to run: rule 5's exception. A pool being shut down swaps only for the
                # jobs still queued (shutdown(wait=False): none stranded behind a full generation, Codex r248d P2)
                if self._spare is None:
                    return _STOCK
                self._install(False, after)
                self.rotations += 1
                self._last_rotate = now
            elif not full and self._gen and self._gen_active < self.workers:
                job = self._gen.popleft()
                if not job.outer.set_running_or_notify_cancel():
                    self._unhand(job.token)     # (cancelled while it waited: result_running's abandon)
                    continue
                job.gen = True
                self._gen_active += 1
                self._gen_jobs += 1
                return self._take(job)
            else:
                break
        if self._state == DRAINING and not self._held and not self._gen and self._cell.handing == 0:
            self._state = SHUT
            self._close(self._cell, self._cancel, after)
            if self._spare is not None:         # (no executor is made in it any more: rule 5)
                after.append(functools.partial(self._spare.shutdown, wait=False))
                self._spare = None
            self._cv.notify_all()
        return None

    def _take(self, job):
        """(under _L) A waiting job on its way to the executor in use."""
        self._busy = True
        self._cell.handing += 1
        return job, self._cell

    def _give(self, job, cell):
        """_select's step, outside _L: the job given to the executor, its outcome relayed to the future its caller
        has; one that cannot be given gets the exception (rule 6)."""
        try:
            inner = self._to_pool(cell, job.fn, job.args, job.kwargs)
            error = None
        except BaseException as e:
            inner, error = None, e
        with _L:
            self._busy = False
            if error is not None:               # (not one of the generation's jobs: never handed to a process, or an
                # ambiguous one, BrokenProcessPool, that may still run in a poisoned executor this generation leaves)
                self._unhand(job.token)
                if job.gen:
                    self._gen_active -= 1
                    self._gen_jobs = max(0, self._gen_jobs - 1)
            self._cv.notify_all()
        if error is not None:
            job.outer.set_exception(error)
        else:
            inner.add_done_callback(lambda f, j=job, c=cell: self._gave(f, j, c))

    def _small(self, cell):
        """Whether cell's processes may go on past their generation's jobs (tasks_keep_mb): each read and smaller, and
        the server not over its memory limit. Outside _L (rule 3: files, or the system asked)."""
        import budget
        try:
            if budget.OVER_LIMIT:
                return False
            with _L:
                pids = [p.pid for p in cell.running()]
            mbs = [budget.process_mb(pid) for pid in pids]
            return bool(mbs) and all(mb is not None and mb < self.tasks_keep_mb for mb in mbs)
        except Exception as e:      # (unknown: replaced, as without tasks_keep_mb)
            log.debug("%s size: %s: %s", self.name, type(e).__name__, e)
            return False

    def _gave(self, inner, job, cell):
        """A handed-over waiting job's outcome (inner: its executor future) onto the future its caller has."""
        # (_gen_jobs read without _L: it only says whether to look; the job that filled the generation, counted at its
        # handover, always sees it full, and _select decides under _L)
        kept = (cell if job.gen and self.tasks_keep_mb > 0 and self._gen_jobs >= self.tasks_per_child * self.workers
                and self._small(cell) else None)
        with _L:
            self._unhand(job.token)
            if job.gen:
                self._gen_active -= 1
                self._gen_kept = kept
            self._cv.notify_all()
        outer = job.outer
        if inner.cancelled():               # (a recycle / a broken pool's shutdown cancelled it in the executor)
            outer.set_exception(NeverRan(f"{self.name} job cancelled with its pool") if job.gen
                                else concurrent.futures.CancelledError())
        elif inner.exception() is not None:
            outer.set_exception(inner.exception())
        else:
            outer.set_result(inner.result())

    def submit_low(self, fn, *args, **kwargs):
        """submit for work that may wait for the rest (the road processes' trees beside their road tiles: first come
        first served, ~120 trees geotiles of ~11 s took the four road processes from ~50 road geotiles, and on a first
        visit the roads were never ahead of a car at 100 mph, nyc_speed.py --cold 2026-11-02): the job goes to the
        processes when one is free of the other jobs, or when no low job runs (never starved). Its future is running
        once handed over (result_running)."""
        return self._queue_low(fn, args, kwargs, None)

    def submit_low_lazy(self, fn, make_args):
        """submit_low with fn's arguments made at its handover: make_args() -> (args, kwargs). Jobs asked for while it
        waits can join it (Server.build_veg_geo: the trees geotiles waiting together go in one job)."""
        return self._queue_low(fn, (), {}, make_args)

    def _queue_low(self, fn, args, kwargs, make_args):
        outer = concurrent.futures.Future()
        with self._low_cv:
            self._low.append((outer, fn, args, kwargs, make_args))
            if self._low_thread is None:
                # (stored only once started: one that failed to start, stored, was taken for running by every later
                # submit_low, whose jobs nobody handed over; the queue thread's bug of r248e, here too. This job is
                # taken back and its caller gets the error; the next submit_low tries again)
                t = threading.Thread(target=self._low_loop, daemon=True, name=f"{self.name}-low")
                try:
                    t.start()
                except BaseException:
                    self._low.pop()
                    raise
                self._low_thread = t
            self._low_cv.notify()
        return outer

    def _low_loop(self):
        while True:
            with self._low_cv:
                while not (self._low and (self.inflight < self.workers or self._low_active == 0)):
                    if not self._low:
                        with _L:            # (under _low_cv: its one other user, like SlotPool's _queue_cv)
                            shut = self._state == SHUT
                        if shut:            # (nothing waits and no job can be given any more: the thread ends; a
                            self._low_thread = None     # later submit_low starts one, whose submit raises)
                            return
                    self._low_cv.wait(timeout=1.0)
                outer, fn, args, kwargs, make_args = self._low.popleft()
                if not outer.set_running_or_notify_cancel():
                    continue                # (cancelled while it waited)
                self._low_active += 1
            try:
                if make_args is not None:   # (outside _low_cv: it may take its caller's lock)
                    args, kwargs = make_args()
                inner = self.submit(fn, *args, **kwargs)
            except BaseException as e:
                with self._low_cv:
                    self._low_active -= 1
                outer.set_exception(e)
                continue
            inner.add_done_callback(lambda f, o=outer: self._low_done(f, o))

    def _low_done(self, inner, outer):
        with self._low_cv:
            self._low_active -= 1
            self._low_cv.notify()
        if inner.cancelled():
            outer.set_exception(concurrent.futures.CancelledError())
        elif inner.exception() is not None:
            outer.set_exception(inner.exception())
        else:
            outer.set_result(inner.result())

    def _renew(self, cell, now, after):
        """(under _L) cell's executor is broken (or poisoned): a new one in use unless one was made meanwhile; the cell
        in use, or None when a spare executor is to be made first (_stock, outside _L: rule 7; then asked again).
        BrokenProcessPool when none may be made: within RESPAWN_S of the last, or the pool a stopped burst's or shut
        (rule 5)."""
        if self._cell is not cell and self._state != SHUT:
            return self._cell
        if self._fixed():           # (SHUT: the executor in use is shut down, or about to be: rule 4)
            raise NeverRan(f"{self.name} pool broken and stopped: not made again")
        if now - self._last < RESPAWN_S:
            raise NeverRan(f"{self.name} pool broken again within {RESPAWN_S:.0f} s")
        if self._spare is None:
            return None
        self._last = now
        self.respawns += 1
        after.append(lambda n=self.respawns: log.warning(
            "%s worker process died: its pool made again (%d so far)", self.name, n))
        # (a broken executor's jobs are failed by its manager already; a poisoned one's accepted jobs still run)
        self._install(bool(getattr(cell.ex, "_broken", False)), after)
        return self._cell

    def _renewed(self, cell, take=True):
        """(outside _L) _renew for a job whose submit found cell's executor broken or poisoned (_to_pool): the cell in
        use then, the job counted on its way to it (handing) when take (else made again for the jobs after it).
        BrokenProcessPool when none may be made or none could be."""
        for _ in range(3):
            after = []
            with _L:
                got = self._renew(cell, time.monotonic(), after)
                if got is not None and take:
                    got.handing += 1
            _after(after)
            if got is not None:
                return got
            if not self._stock():
                break
        raise NeverRan(f"{self.name} pool broken: no new executor could be made")

    WATCH_S = 5.0

    def _watch(self):
        """The hung-job watchdog (hung_s): every WATCH_S, a future running (handed to the processes) for hung_s or
        more recycles the pool; its waiters and those of the rest in flight get BrokenProcessPool (they retry)."""
        while True:
            time.sleep(self.WATCH_S)
            if self._look():
                return
            try:
                self._watch_step(time.monotonic())
            except Exception as e:      # (never let the watchdog die)
                log.debug("%s watchdog: %s: %s", self.name, type(e).__name__, e)

    def _watch_step(self, now):
        """One watchdog check at now (time.monotonic()): True when it recycled the pool (a job running for hung_s or
        more while the processes use no CPU, or for HUNG_CEILING_X times it: overdue)."""
        oldest, oldest_fut = None, None
        with self._live_lock:
            for fut, t in list(self._live.items()):
                if fut.done():
                    self._live.pop(fut, None)
                elif t is None:
                    if fut.running():
                        self._live[fut] = now
                elif oldest is None or t < oldest:
                    oldest, oldest_fut = t, fut
        if oldest is None:
            return False
        self.cpu_sample(now)            # (only while a job runs)
        why = self.overdue(now - oldest, self.hung_s, now, oldest_fut)
        if not why:
            return False
        if not self.recycle(f"a job {why}", fut=oldest_fut):
            return False
        with self._live_lock:
            for fut in self._live:
                self._live[fut] = None      # (the rest start again, counted afresh)
        return True

    def _pids(self):
        """The process ids of the pool's processes: the current executor's and those of replaced ones still finishing
        their jobs."""
        with _L:
            procs = self._procs_now()
        return [p.pid for p in procs]

    def _watched_pids(self):
        """The process ids sampled for overdue (read only, never ended by it): this pool's workers, plus any other
        process holding a live xproc lock that a worker of this pool is waiting on."""
        own = self._pids()
        ext = []
        if own:
            try:
                import xproc
                ext = xproc.waited_holders(own)
            except Exception:
                ext = []
        self._ext_pids = set(ext)
        if not ext:
            return own
        seen = set(own)
        return own + [p for p in ext if p not in seen and not seen.add(p)]

    def cpu_sample(self, now=None):
        """The processes' CPU times read for overdue (at most every cpu.every s). True when read."""
        now = time.monotonic() if now is None else now
        if now - self.cpu._last < self.cpu.every:
            return False                # (before the process list: most calls end here)
        return self.cpu.sample(now, self._watched_pids())

    def overdue(self, ran_s, limit_s, now=None, fut=None, what=None):
        """Why a job running for ran_s s with limit_s s to run is to be given up on (and the processes restarted:
        recycle), or "" while it is waited for on: within its time, or past it while one of the pool's processes still
        uses CPU (CpuWatch; one WARNING per job, fut). Past HUNG_CEILING_X times limit_s given up on whatever the CPU;
        where no process's CPU can be read (neither Linux nor Windows), at limit_s as before."""
        if ran_s < limit_s:
            return ""
        if ran_s >= limit_s * HUNG_CEILING_X:
            return f"running for {ran_s:.0f} s, past {HUNG_CEILING_X:g}x its {limit_s:.0f} s"
        got = self.cpu.progress()
        if got is None:
            return f"running for {ran_s:.0f} s, no answer from its process"
        if got == "short":
            return ""                   # (read once so far: decided at the next look, cpu.every s on)
        pid, used, over, total = got
        if used < CPU_BUSY_FRAC * over:
            if self._ext_pids:
                with self.cpu._lock:
                    needs_second = any(len(self.cpu._hist.get(p, ())) == 1 for p in self._ext_pids)
                if needs_second:
                    return ""           # (an external lock holder was sampled once just now: decide at the next step)
            return f"running for {ran_s:.0f} s, its processes idle ({used:.1f} s CPU at most in the last {over:.0f} s)"
        if fut is None or fut not in self._warned:
            if fut is not None:
                self._warned.add(fut)
            log.warning("%s: %s running for %.0f s, past its %.0f s, but its processes are busy, not hung (pid %s: "
                        "%.1f s CPU in the last %.0f s, %.0f s in all): waited for, not restarted (given up at %.0f s "
                        "or once they idle)", self.name, what or "a job", ran_s, limit_s, pid, used, over, total,
                        limit_s * HUNG_CEILING_X)
        return ""

    def recycle(self, why, force=False, fut=None):
        """The pool's processes killed and the pool made again: for a worker that is alive but never answers (a
        road tile in flight for minutes left the loading line at "roads & buildings 0/26" for good, Windows,
        1.7.0-beta): a dead process makes the pool broken (_renew), a hung one never did. The futures in
        flight end with BrokenProcessPool (their callers retry). At most every RESPAWN_S (force: at once, SlotPool's
        preemption of a job of a place left). True when recycled. A stopped burst's or a shut pool's processes are
        killed all the same, and no executor made (rule 5): its jobs end with BrokenProcessPool. fut: the job the
        decision was made on (the watchdog's overdue one); refused once it is done (rule 1: the processes killed would
        be its successors', healthy, Codex r259-ram P2 6)."""
        with _L:
            if (time.monotonic() - self._last < RESPAWN_S and not force) or (fut is not None and fut.done()):
                return False
            need = self._spare is None and not self._fixed()
        if need:
            self._stock()           # (outside _L, rule 7; none made: the processes killed all the same, _renew after)
        after = []
        with _L:
            now = time.monotonic()
            if (now - self._last < RESPAWN_S and not force) or (fut is not None and fut.done()):
                return False        # (another recycle meanwhile, or the job ended meanwhile)
            self._last = now
            self.respawns += 1
            n = self.respawns
            # (every cell's processes: the job given up on may be running in a replaced executor. A stopped burst is
            # alive until they are seen to end, _drain_count)
            for p in self._procs_now():
                after.append(functools.partial(_kill, p))
            if not self._fixed() and self._spare is not None:
                self._install(True, after)      # (its shutdown after the kills)
            self._cv.notify_all()
        log.warning("%s worker processes restarted (%s; %d so far)", self.name, why, n)
        _after(after)
        return True

    def _mem_watch(self):
        """budget.ROTATE_MB's watch: every ROTATE_CHECK_S, the pool rotated when one of its processes is over it."""
        import budget
        while True:
            time.sleep(budget.ROTATE_CHECK_S)
            if self._look():
                return
            try:
                self._mem_step(time.monotonic())
            except Exception as e:      # (never let the watch die)
                log.debug("%s memory watch: %s: %s", self.name, type(e).__name__, e)

    def sample(self):
        """(cell, pids): the executor in use and its processes' ids, read together (a rotation's caller names the cell
        its sample was of: rotate(cell=), rule 1)."""
        with _L:
            cell = self._cell
            return cell, [p.pid for p in cell.running()]

    def worker_mb(self):
        """{pid: MB} of the current pool's processes (budget.process_mb; None where unreadable)."""
        import budget
        return {pid: budget.process_mb(pid) for pid in self.sample()[1]}

    def _mem_step(self, now):
        """One memory check at now (time.monotonic()): True when it rotated the pool."""
        import budget
        if budget.ROTATE_MB <= 0 or now - self._last_rotate < budget.ROTATE_MIN_S:
            return False
        cell, pids = self.sample()
        mbs = [mb for mb in (budget.process_mb(pid) for pid in pids) if mb is not None]
        if not mbs or max(mbs) < budget.ROTATE_MB:
            return False
        # (no backlog: it would run in the old processes beside the new ones; looked at under _L with the swap)
        return self.rotate(f"a process at {max(mbs):.0f} MB, over {budget.ROTATE_MB} MB", now, cell=cell,
                           no_backlog=True)

    def rotate(self, why, now=None, idle=False, cell=None, no_backlog=False):
        """A fresh pool for the jobs from now on; the old one finishes what it was given (queued and running jobs: none
        fails) and its processes exit after, giving their memory back (budget.ROTATE_MB). True when rotated. Not while
        a stopped burst's processes still finish their jobs (bursts_draining: new processes beside them would add to
        the memory the stop is giving back; idle: asked for all the same, by a caller whose old processes have nothing
        left to run); never a pool being shut down, a stopped burst's among them, nor a broken one (_renew's to make).
        cell: the executor the caller's sample was of (sample()), refused once another is in use; no_backlog: refused
        while more jobs are in flight than processes. The decision and the swap are one step under _L (rule 1), the
        spare executor made before it outside _L (rule 7)."""
        for _ in range(3):
            after = []
            with _L:
                if self._state != RUNNING or self._cell.unusable() \
                        or (cell is not None and cell is not self._cell) \
                        or (no_backlog and self.inflight > self.workers) \
                        or (not idle and _drain_count(time.monotonic())):
                    return False
                done = self._spare is not None
                if done:
                    self._install(False, after)
                    self._last_rotate = time.monotonic() if now is None else now
                    self.rotations += 1
                    n = self.rotations
            if done:
                log.info("%s worker processes replaced (%s; %d so far): the old ones finish their jobs and exit",
                         self.name, why, n)
                _after(after)
                return True
            if not self._stock():
                return False
        return False

    def _stop(self, cancel_futures, after):
        """(under _L) shutdown's first step: RUNNING -> DRAINING (no new job; the gate open to its held jobs);
        cancel_futures: the waiting jobs dropped, cancelled outside _L (after; rule 3: a callback may shut the pool
        down, Codex r248b, r248c P2)."""
        if cancel_futures:
            self._cancel = True
            for job in list(self._held) + list(self._gen):
                self._unhand(job.token)
                after.append(job.outer.cancel)
            self._held.clear()
            self._gen.clear()
        if self._state == RUNNING:
            self._state = DRAINING
        self._cv.notify_all()

    def shutdown(self, wait=True, *, cancel_futures=False):
        """As an executor's. The jobs still waiting here (held at the gate, in tasks_per_child's queue) are cancelled
        (cancel_futures: those queued in the retired executors too) or still handed to this pool's own executors, by
        this call or the queue thread, and the last executor shut down once none is left (rule 6). wait: until every
        executor's shutdown call has returned (made by its cell's one owner, never by this call: rule 8), then their
        own threads joined (which end once their jobs are done and their processes have exited) and their processes
        seen to end. From an executor's own thread: no wait (it would wait for itself)."""
        after = []
        with _L:
            self._stop(cancel_futures, after)
            if cancel_futures:
                for c in self._old + ([self._cell] if self._state == SHUT else []):
                    self._close(c, True, after)
        _after(after)
        self._pump()
        if not wait or _on_manager_thread():
            return None
        seen = {}
        while True:
            after = []
            with _L:
                self._retry(after)
                for c in [self._cell] + self._old:
                    seen[id(c)] = c
                done = self._state == SHUT and all(c.down for c in seen.values())
                if not done and not after:
                    self._cv.wait(timeout=1.0)
            _after(after)
            if done:
                break
            self._pump()
        for c in seen.values():         # (one never started cannot be joined: its processes are killed, orphan)
            if _started(c.manager) and c.manager is not threading.current_thread():
                c.manager.join()
        while True:                 # (their processes reaped by those threads: at once; else looked at every second)
            with _L:
                if not [p for c in seen.values() for p in c.running()]:
                    return None
                self._cv.wait(timeout=1.0)


# An ElasticPool's extra processes stop once none of them has had a job for this long (s). BNGE_POOL_EXTRA_IDLE_S=0:
# kept for the session once started (how the far-tile pool's ten processes stayed from 1.9.0 on: GitHub #1114, #1026)
EXTRA_IDLE_S = float(os.environ.get("BNGE_POOL_EXTRA_IDLE_S", "") or 60.0)
REAP_CHECK_S = 5.0


# A burst process counted at least this big (MB) when a burst is let in (burst_fits): the far-tile processes are fresh
# and small when a teleport's burst starts (0.7-0.8 GB) and can grow to about twice that at work, where a burst let
# in at the fresh size took the server well past its limit (2026-12-02; desktop_sizes counts 820 MB each)
BURST_PROCESS_MB = 1400.0


# Stopped bursts not forgotten yet (under _L): _Stop(pool: the burst's RespawningPool, owner: its ElasticPool, since).
# A stopped burst is alive while its pool is not SHUT (its held jobs may still start processes) or one of its processes
# has not ended; while one is alive and stopped less than DRAIN_BLOCK_S ago, no pool's processes are replaced
# (RespawningPool.rotate) and its ElasticPool starts no new burst: their memory is still held, and counted
# (memwatch.measure: every live child process). Listed in the same step as the burst leaves ElasticPool.extra and its
# pool leaves RUNNING (ElasticPool._stop), so there is no moment where a new burst or a replacement does not see it
# (Codex r248b P1-1), and no second step that fills in what the first left open
_draining = []


class _Stop:
    __slots__ = ("pool", "owner", "since")

    def __init__(self, pool, owner, since):
        self.pool, self.owner, self.since = pool, owner, since


def bursts_draining(now=None, pool=None):
    """How many processes of stopped bursts are still alive (finishing the jobs they were given), those stopped
    DRAIN_BLOCK_S ago or more left out (taken for hung: a replacement is not held back for good). pool: an
    ElasticPool's own only (ElasticPool.draining), bounded the same: it holds back memwatch's replacements and the
    pool's next burst, and either held back by a hung process for good was Codex r248b P1-2. Bounded progress: every
    entry stops counting DRAIN_BLOCK_S after its stop, whatever its processes do (their memory is still measured by
    memwatch, and their jobs still counted in their pool's inflight until they are done)."""
    now = time.monotonic() if now is None else now
    with _L:
        return _drain_count(now, pool)


def _drain_live(d):
    """(under _L) A stopped burst's processes not seen to end, every executor's (rule 8); at least 1 while its pool is
    not SHUT or one of its executors' shutdown calls has not returned (RespawningPool._alive)."""
    return d.pool._alive()


def _drain_count(now, pool=None):
    """(under _L) bursts_draining's count at now; entries whose processes have all ended forgotten."""
    n = 0
    for d in list(_draining):
        live = _drain_live(d)
        if not live:
            _draining.remove(d)
        elif now - d.since < DRAIN_BLOCK_S and (pool is None or d.owner is pool):
            n += live
    return n


def burst_fits(name, n):
    """Is there room under the server's memory limit for n more processes of pool name (budget.ROOM_MB, POOL_MB: the
    watchdog's last check)? Each counted as the pool's biggest process, at least BURST_PROCESS_MB. True without a limit
    or before a check."""
    import budget
    room = budget.ROOM_MB
    if room is None:
        return True
    return room >= n * max(budget.POOL_MB.get(name) or 0.0, BURST_PROCESS_MB)


class ElasticPool:
    """A RespawningPool of `base` processes kept for the session and, beside it, up to `extra` more started when every
    base process has a job and stopped again once they idle for EXTRA_IDLE_S: the far-tile pool's 10 processes (the 3D
    map, a teleport's loading boost; 3 at once while driving) all stayed for the session from the first boost on, each
    with its own caches, a desktop's server at 21 processes and ~14 GB after four minutes of a fresh city (GitHub #1114:
    "unplayable at 22 instances"; 2026-11-11). submit / shutdown / inflight / workers as a RespawningPool's."""

    def __init__(self, name, base, extra, *args, idle_s=None, **kwargs):
        self.name, self.base_n, self.extra_n = name, max(1, int(base)), max(0, int(extra))
        # (a burst without tasks_per_child's queue: its processes exit when it stops anyway, and no executor is made
        # in a stopped burst's pool (rule 5), so a generation of its that had had its jobs could not be swapped)
        self._args, self._kwargs = args, {k: v for k, v in kwargs.items()
                                          if k not in ("tasks_per_child", "tasks_keep_mb")}
        self.base = RespawningPool(name, self.base_n, *args, **kwargs)
        self.extra = None           # the burst's pool while one runs (under _L)
        self.workers = self.base_n + self.extra_n
        self.idle_s = EXTRA_IDLE_S if idle_s is None else idle_s
        self._idle_since = None
        self._closed = False        # shutdown called: no burst from now on
        self.extra_starts = self.extra_stops = 0
        # Jobs submitted to this pool and not done, wherever they run (the base, the burst, a stopped burst's
        # processes): its own count (rule 2), +1 with the job's admission to one of its pools, -1 when its future is
        # done. The server's live work is busy until then (Server.live_busy reads it on the event loop: one int).
        # It was a sum over the base, the burst and the stopped bursts read without a lock, and read short three times
        # (a burst stopped, started, or started and stopped between the reads: Codex r248b P1-1, r248c P2, r248d P2)
        self.inflight = 0
        # want(): the jobs its caller runs at once now (earthd: Server.far_limit, 3 while driving, 10 with the 3D map
        # open or the loading boost on): no extras while it is within the base. Without it a job finishing and the
        # next submitted at once could find the base still counting the old one (its future's callbacks run after its
        # waiter wakes) and start the extras while driving
        self.want = None
        if self.extra_n and self.idle_s > 0:
            try:
                threading.Thread(target=self._reap_loop, name=f"{name} reaper", daemon=True).start()
            except BaseException:       # (not made: nothing of it left running)
                self.base.shutdown(wait=False)
                raise

    def draining(self):
        """How many processes of this pool's stopped bursts are still alive, those stopped DRAIN_BLOCK_S ago or more
        left out (bursts_draining; draining_pids lists them all)."""
        return bursts_draining(pool=self)

    def draining_pids(self):
        """Their process ids (memwatch.by_pool: named in the memory lines)."""
        with _L:
            return [p.pid for d in _draining if d.owner is self for p in d.pool._procs_now()]

    @property
    def respawns(self):
        with _L:
            ex = self.extra
            return self.base.respawns + (ex.respawns if ex is not None else 0)

    def submit(self, fn, *args, **kwargs):
        """To a base process while one is free of jobs (counted in flight: queued or running) or the caller wants no
        more than the base at once (want), else to the extras (started now if they are not running). The choice of
        the pool, a burst's start and the job's admission to that pool are one step under _L: no stop of the burst
        comes between them (never a submit to a pool shut down)."""
        # (outside _L, rule 3: want is the caller's; it only ever keeps a job in the base)
        within = not self.extra_n or self._within_base()
        burst, failed, started = None, False, False
        try:
            while True:
                make = False
                with _L:
                    pool = self.base
                    if not within and not self._closed and self.base.inflight >= self.base_n:
                        # (no burst that would take the server over its memory limit, read here with the decision:
                        # memwatch publishes them under _L, rule 1; nor one beside a stopped burst's processes still
                        # finishing their jobs: rule 5)
                        if self.extra is None and not failed and not (budget.OVER or budget.OVER_LIMIT) \
                                and burst_fits(self.name, self.extra_n) and not _drain_count(time.monotonic(), self):
                            if burst is None:
                                make = True
                            else:
                                self._start_burst(burst)
                                burst, started = None, True
                        if self.extra is not None:
                            pool = self.extra
                            self._idle_since = None
                    if not make:
                        got = pool._admit(fn, args, kwargs)
                        self.inflight += 1
                if not make:
                    break
                try:                    # (the burst's pool made outside _L, rule 7; installed by the next look)
                    burst = RespawningPool(self.name, self.extra_n, *self._args, burst=True, **self._kwargs)
                except Exception as e:
                    failed = True       # (this job to the base)
                    log.warning("%s: no burst processes (%s: %s)", self.name, type(e).__name__, e)
        finally:
            if burst is not None:       # (made in vain: the decision refused it)
                burst.shutdown(wait=False)
        if started:
            log.info("%s: %d more processes for a burst (they stop after %.0f s without a job)", self.name,
                     self.extra_n, self.idle_s)
        try:
            fut = pool._handover(got)
        except BaseException:
            self._done(None)
            raise
        fut.add_done_callback(self._done)
        return fut

    def _start_burst(self, burst):
        """(under _L) burst (a RespawningPool made outside _L) the running burst from now on."""
        self.extra = burst
        self.extra_starts += 1

    def _done(self, _fut):
        with _L:
            self.inflight = max(0, self.inflight - 1)

    def _within_base(self):
        import budget
        if budget.OVER or budget.OVER_LIMIT:    # (no room for a burst, or the server over its memory limit: memwatch.py)
            return True
        want = self.want
        if want is None:
            return False
        try:
            return want() <= self.base_n
        except Exception:
            return False

    def _reap_loop(self):
        while True:
            time.sleep(REAP_CHECK_S)
            with _L:
                if self._closed and self.extra is None:
                    return              # (shut down: no burst from now on, nothing left to reap)
            try:
                self.reap_step(time.monotonic())
            except Exception as e:      # (never let the reaper die)
                log.debug("%s reaper: %s: %s", self.name, type(e).__name__, e)

    def _stop(self, now, after):
        """(under _L) The burst stopped, one step: listed in _draining, out of extra, its pool DRAINING (no new job
        reaches it; the jobs it was given, running, queued in its executor or held at its gate, finish in its own
        processes, none is moved to another; RespawningPool._stop). Its pool, for the caller's _pump outside _L."""
        ex = self.extra
        _draining.append(_Stop(ex, self, now))
        self.extra, self._idle_since = None, None
        self.extra_stops += 1
        ex._stop(False, after)
        return ex

    def reap_step(self, now):
        """The extras stopped when they have had no job in flight for idle_s up to now. True when stopped."""
        after = []
        with _L:
            ex = self.extra
            if ex is None or self.idle_s <= 0:
                return False
            if ex.inflight:
                self._idle_since = None
                return False
            if self._idle_since is None:
                self._idle_since = now
                return False
            if now - self._idle_since < self.idle_s:
                return False
            self._stop(now, after)
        _after(after)
        if ex._thread is None:      # (else its queue thread, woken by _stop, moves it on)
            ex._pump()
        log.info("%s: the %d burst processes stopped (idle %.0f s)", self.name, self.extra_n, self.idle_s)
        return True

    def stop_burst(self, why, burst=None):
        """The burst stopped now, busy or not (memwatch: the server over its memory limit for HARD_HOLD_S, before any
        pool's processes are replaced; the extras are the cheapest memory to give back): the extras get no new job,
        finish the jobs they were given (running and queued: none moves to another process, none fails) and exit
        after. Until then their jobs count in inflight, no new burst starts and no pool's processes are replaced
        (bursts_draining). True when a burst was running. burst: the one the decision was made on (memwatch's sample);
        refused when another runs now or none (rule 1, Codex r259-ram P2 6)."""
        after = []
        with _L:
            if self.extra is None or (burst is not None and self.extra is not burst):
                return False
            left = self.extra.inflight
            ex = self._stop(time.monotonic(), after)
        _after(after)
        if ex._thread is None:
            ex._pump()
        log.info("%s: the burst stopped (%s): its %d processes finish the %d jobs they were given and exit; the "
                 "%d base processes take the rest", self.name, why, len(ex._pids()), left, self.base_n)
        return True

    def shutdown(self, wait=True, *, cancel_futures=False):
        """As an executor's: in one step under _L no burst from now on, the burst stopped and the base stopped (no job
        admitted after it); then every pool of this one shut down (the base, its stopped bursts) and, wait, waited
        for (the jobs it was given, wherever they run)."""
        after = []
        with _L:
            self._closed = True
            if self.extra is not None:
                self._stop(time.monotonic(), after)
            self.base._stop(cancel_futures, after)
            mine = [d.pool for d in _draining if d.owner is self]
        _after(after)
        for m in mine + [self.base]:
            m.shutdown(wait=False, cancel_futures=cancel_futures)
        if wait:
            for m in mine + [self.base]:
                m.shutdown(wait=True)
        return None


# BNE_V2_HOST (SlotPool): s a job of a place left may go on in its process after its place was left (its own cancel
# checks: blockworker._abandon_check, xproc.check_cancel) before the process is restarted under it
PREEMPT_GRACE_S = float(os.environ.get("BNE_V2_PREEMPT_S", "") or 1.5)
SLOT_POLL_S = 0.05


class SlotPool:
    """BNE_V2_HOST (v2host.py): a worker pool of n single-process RespawningPools ("slots") whose jobs the Rust scheduler
    (earthfast.Sched) starts by class and deadline (earthfast.sched_classify: road tiles P1 before far buildings P3,
    a lane's own class otherwise; submit_low's at low_cls), drops when their place is left (a teleport) and preempts
    when one still runs in its process PREEMPT_GRACE_S after its place was left: that slot's process alone is killed
    and started again, the slot free for the new place at once (2026-11-22: Bonneville blocks kept the block processes
    137-262 s after the teleport to Fells Point; a ProcessPoolExecutor cannot lose one process without failing every
    job in flight, hence one executor per process). RespawningPool's submit / submit_low / submit_low_lazy / recycle /
    overdue / inflight / workers for its callers and result_running."""

    def __init__(self, sched, name, n, *args, cls=1, low_cls=2, adaptive=False, lane=None, **kwargs):
        self.name, self.sched = name, sched
        self.workers = max(1, int(n))
        self.cls, self.low_cls = int(cls), int(low_cls)
        self._queue = (collections.deque(), collections.deque())       # (normal, low)
        self._queue_cv = threading.Condition()
        self._closing = False       # (shutdown: no new jobs; the loops end once the queue is empty)
        self._loops = []
        self.slots = []
        # sched None (the v2 host off): the jobs in order of their submits, submit_low's after every other one waiting
        # (RespawningPool's own order), one thread a slot taking the next; a slot is one process, so the memory
        # watchdog replaces the processes one at a time, never a pool's whole backlog behind them (memwatch.py).
        # A slot or a loop that cannot be made fails the pool's making and leaves nothing running: the loops started
        # end (closing, nothing queued), the slots made are shut down
        try:
            for _ in range(self.workers):
                self.slots.append(RespawningPool(name, 1, *args, **kwargs))
            self.lane = sched.lane(lane or name, self.workers, adaptive, False) if sched is not None else None
            if sched is None:
                for i in range(self.workers):
                    t = threading.Thread(target=self._local_loop, daemon=True, name=f"{name}-slot{i}")
                    t.start()
                    self._loops.append(t)
        except BaseException:
            with self._queue_cv:
                self._closing = True
                self._queue_cv.notify_all()
            for p in self.slots:
                p.shutdown(wait=False)
            raise
        self._free = collections.deque(range(self.workers))
        self._free_cv = threading.Condition()
        self.inflight = 0           # (under _L)
        self.preempts = 0
        self._where = weakref.WeakKeyDictionary()      # outer future -> [slot index] while it runs
        self.cpu = self.slots[0].cpu

    @property
    def respawns(self):
        return sum(p.respawns for p in self.slots)

    @property
    def rotations(self):
        return sum(p.rotations for p in self.slots)

    def submit(self, fn, *args, **kwargs):
        return self._submit(fn, args, kwargs, None, False)

    def submit_low(self, fn, *args, **kwargs):
        return self._submit(fn, args, kwargs, None, True)

    def submit_low_lazy(self, fn, make_args):
        """submit_low with fn's arguments made when it starts (make_args() -> (args, kwargs))."""
        return self._submit(fn, (), {}, make_args, True)

    def _submit(self, fn, args, kwargs, make_args, low):
        if self.sched is None:
            fut = concurrent.futures.Future()
            where = []
            self._where[fut] = where
            with self._queue_cv:
                if self._closing:           # (as an executor after its shutdown; before the count and the future's use)
                    self._where.pop(fut, None)
                    raise RuntimeError("cannot schedule new futures after shutdown")
                with _L:
                    self.inflight += 1
                fut.add_done_callback(self._done)
                self._queue[1 if low else 0].append((fut, fn, args, kwargs, make_args, where))
                if jobtrace.ON:
                    jobtrace.emit("queue", pool=self.name, kind=jobtrace.kind_of(fn), key=jobtrace.key(args), low=low)
                self._queue_cv.notify()
            return fut
        import fast
        cls, place = fast._ef.sched_classify(fn, args, self.low_cls if low else self.cls)
        if low:
            cls = max(cls, self.low_cls)
        where = []
        fut = self.sched.submit(self.lane, cls, None, place, None, self._run, fn, args, kwargs, make_args, where)
        self._where[fut] = where
        with _L:
            self.inflight += 1
        fut.add_done_callback(self._done)
        return fut

    def _done(self, _fut):
        with _L:
            self.inflight = max(0, self.inflight - 1)

    def _local_loop(self):
        """(sched None) one slot's worth of jobs: the next waiting one run in a free process, its result to its future."""
        while True:
            with self._queue_cv:
                while not (self._queue[0] or self._queue[1]):
                    if self._closing:       # (shut down and nothing left: the slots are shut after every loop ends)
                        return
                    self._queue_cv.wait()
                fut, fn, args, kwargs, make_args, where = (self._queue[0] or self._queue[1]).popleft()
            if not fut.set_running_or_notify_cancel():
                continue                    # (cancelled while it waited: result_running's abandon)
            try:
                fut.set_result(self._run(fn, args, kwargs, make_args, where))
            except BaseException as e:      # (the job's own exception, or the slot's: the caller's)
                fut.set_exception(e)

    def _take(self):
        with self._free_cv:
            while not self._free:           # (the lane's slots are the processes: one is free; a recycle's moment)
                self._free_cv.wait(timeout=1.0)
            return self._free.popleft()

    def _give(self, i):
        with self._free_cv:
            self._free.append(i)
            self._free_cv.notify()

    def _run(self, fn, args, kwargs, make_args, where):
        """(a scheduler thread holding one of the lane's slots) the job in a free process, waited for."""
        if make_args is not None:
            args, kwargs = make_args()
        i = self._take()
        where.append(i)
        jt = jobtrace.dispatch(self.name, i, fn, args) if jobtrace.ON else None
        jex = None
        try:
            slot = self.slots[i]
            fut = slot.submit(fn, *args, **kwargs)
            if jt is not None:
                jobtrace.dispatched(jt, slot)   # (BNGE_JOBTRACE: the slot's worker pid, read only)
            if self.sched is None:          # (no place to leave: the job's own result, waited for)
                return fut.result()
            while True:
                try:
                    return fut.result(timeout=SLOT_POLL_S)
                except concurrent.futures.TimeoutError:
                    if fut.done():      # a completed job's TimeoutError must not spin here
                        return fut.result()
                if not v2host.cancelled():
                    continue
                try:                        # (its place left: its own cancel checks first)
                    return fut.result(timeout=PREEMPT_GRACE_S)
                except concurrent.futures.TimeoutError:
                    if fut.done():      # completed during the grace: no process restart
                        return fut.result()
                self.preempts += 1
                log.info("%s: a job of a place left (%s) still running %.1f s after: its process restarted (%d so far)",
                         self.name, getattr(fn, "__name__", "job"), PREEMPT_GRACE_S, self.preempts)
                slot.recycle("preempted: a job of a place left", force=True)
                try:                        # (its new process started now, not by the next job)
                    slot.submit(os.getpid)
                except Exception:
                    pass
                raise Abandoned()
        except BaseException as e:          # (the job's own exception, as raised: jex for its trace's finish)
            jex = type(e)
            raise
        finally:
            if jt is not None:              # (jex: the exception leaving this call, if any; not sys.exc_info, which a
                jobtrace.finish(jt, jex, self.slots[i])     # call made inside the caller's own except would
                # inherit; Codex r384 P3. self.slots[i]: its worker pids for the finish line, read only)
            where.clear()
            self._give(i)

    def _slot_of(self, fut):
        w = self._where.get(fut) if fut is not None else None
        return self.slots[w[0]] if w else None

    def cpu_sample(self, now=None):
        return any([p.cpu_sample(now) for p in self.slots])

    def overdue(self, ran_s, limit_s, now=None, fut=None, what=None):
        """RespawningPool.overdue of the process fut runs in (all of them when not known)."""
        slot = self._slot_of(fut)
        if slot is not None:
            return slot.overdue(ran_s, limit_s, now, None, what)
        for p in self.slots:
            why = p.overdue(ran_s, limit_s, now, None, what)
            if not why:
                return ""
        return why if self.slots else ""

    def recycle(self, why, force=False, fut=None):
        return any([p.recycle(why, force, fut) for p in self.slots])

    def rotate(self, why, now=None, cell=None, no_backlog=False):
        """Every slot rotated (cell: a slot's executor sampled, memwatch's members: that slot alone)."""
        if cell is not None:
            return any([p.rotate(why, now, cell=cell, no_backlog=no_backlog) for p in self.slots if p._cell is cell])
        return any([p.rotate(why, now, no_backlog=no_backlog) for p in self.slots])

    def worker_mb(self):
        out = {}
        for p in self.slots:
            out.update(p.worker_mb())
        return out

    def _pids(self):
        return [pid for p in self.slots for pid in p._pids()]

    def shutdown(self, wait=True, *, cancel_futures=False):
        """As an executor's: no new jobs; the queued ones run (cancel_futures: cancelled), then the slots' processes are
        shut. sched None: the loops stop taking jobs once the queue is empty and the slots are shut only after every
        loop has ended (a job a loop had just taken was handed to a closed slot: RuntimeError, Gemini on 01df0d0f);
        wait False returns at once, the rest done by a thread of its own."""
        if self.sched is not None:
            for p in self.slots:
                p.shutdown(wait=wait, cancel_futures=cancel_futures)
            return
        dropped = []
        with self._queue_cv:
            self._closing = True
            if cancel_futures:
                for q in self._queue:
                    while q:
                        dropped.append(q.popleft()[0])
            self._queue_cv.notify_all()
        for fut in dropped:             # (after _queue_cv: a cancel runs its callers' callbacks, rule 3's shape)
            fut.cancel()

        def finish():
            for t in self._loops:
                if t is not threading.current_thread():
                    t.join()
            for p in self.slots:
                p.shutdown(wait=True)
        if wait:
            finish()
        else:           # (a thread that cannot start: its caller's error; a later shutdown runs finish again)
            threading.Thread(target=finish, daemon=True, name=f"{self.name}-shutdown").start()


def busy(pools):
    """Whether any of pools (RespawningPool, ElasticPool, SlotPool; None skipped) has a job in flight: every count read
    in one _L step (rule 1; Server.live_busy, the saved areas' downloads' gate), never one pool's before a job moved
    on to the next one's. inflight is a plain attribute of each: nothing is called out under _L (rule 3)."""
    with _L:
        return any(getattr(p, "inflight", 0) for p in pools if p is not None)


def members(pool):
    """The RespawningPools a pool is made of (memwatch's view: SlotPool's slots, a pool otherwise)."""
    return list(getattr(pool, "slots", None) or ([pool] if pool is not None else []))
