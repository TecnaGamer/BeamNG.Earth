"""Worker process pools that come back when a process dies (GitHub #76, #91: roads that never loaded).

A ProcessPoolExecutor whose process dies (a native crash, the system killing it short of memory) is broken for good:
every later submit raises BrokenProcessPool. The road pool broken that way left a session without a single new road
tile while the terrain and the far buildings went on loading. RespawningPool makes the pool again at the next submit
(at most every RESPAWN_S: a pool whose processes cannot even start does not spawn without end) and logs it.
"""
import collections
import concurrent.futures
import functools
import logging
import os
import sys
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
GATE_POLL_S = 0.5       # s between a pool's looks at budget.OVER_LIMIT while jobs wait in it (RespawningPool._gate_loop)
# The gate's bounded wait: a job handed over this long ago (s) no longer counts against the gate's cap, so a job that
# hangs or takes minutes holds the next one back this long at most (the gate slows the background work, never stops it)
GATE_SLOT_S = 120.0
# A stopped burst's processes still finishing their jobs hold every pool's replacement back (rotate) this long at most
# (s): past it they are taken for hung and the replacements go on beside them
DRAIN_BLOCK_S = 600.0


def tasks_per_child_kw(n):
    """RespawningPool's tasks_per_child=n (its processes replaced by fresh ones after n jobs each, the queue kept; the
    lean memory tiers' road process, budget.tasks_per_child) as keyword arguments; {} for 0.
    Not ProcessPoolExecutor's max_tasks_per_child: before CPython's gh-115634 fix (not in 3.12, the packaged app's
    and CI's Python) the executor takes the exited worker's last "idle" token for a live process, starts no
    replacement and every later job waits for good, shutdown(wait=True) too (the release workflow's test_pools
    hung on both systems from 07d79eba on, 2026-11-12, while Python 3.14 here passed; tools/build_osm_tag_shards.py
    met the same hang)."""
    if not n or n <= 0:
        return {}
    return {"tasks_per_child": int(n)}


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
                pass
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
    if init is not None:
        init(*initargs)


# s a job may run in a worker before the worker writes every thread's stack to its stderr (the app's server.log), once,
# without stopping it: a hung road process told where it hangs before the pool's watchdog restarts it (GitHub #1058:
# four road processes stopped answering after a teleport, cause unknown). 0: off.
HUNG_DUMP_S = float(os.environ.get("BNGE_HUNG_DUMP_S", "") or 240.0)


def _arm_dump():
    """faulthandler's stack dump after HUNG_DUMP_S, or False (off, or no stderr: pythonw)."""
    if HUNG_DUMP_S <= 0:
        return False
    try:
        import faulthandler
        sys.stderr.fileno()
        faulthandler.dump_traceback_later(HUNG_DUMP_S, repeat=False, file=sys.stderr)
        return True
    except Exception:
        return False


def _call(fn, args, kwargs):
    """A job in the worker, then its memory ceiling (budget.maybe_shed: on a small machine a worker over it drops its
    caches between jobs); never during an idle shed (budget.JOB_LOCK), whose clock it starts again. A job still running
    after HUNG_DUMP_S writes the worker's stacks (_arm_dump)."""
    import budget
    armed = _arm_dump()
    with budget.job_lock():
        try:
            return fn(*args, **kwargs)
        finally:
            if armed:
                try:
                    import faulthandler
                    faulthandler.cancel_dump_traceback_later()
                except Exception:
                    pass
            try:
                budget.job_ended()
                budget.maybe_shed()
            except Exception:
                pass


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


def _relay(inner, outer):
    """A held job's outcome (inner: its executor future) onto the future its caller has (outer)."""
    if inner.cancelled():               # (a recycle / a broken pool's shutdown cancelled it in the executor)
        outer.set_exception(concurrent.futures.CancelledError())
    elif inner.exception() is not None:
        outer.set_exception(inner.exception())
    else:
        outer.set_result(inner.result())


# Locks and what each protects (tq255, Codex r248c). Order, outermost first: a lock is only ever taken while holding
# those above it, never one above it while holding it:
#   1. ElasticPool._lock: its extra (which pool is the burst), _changes, _idle_since; a burst's start (submit) and its
#      stop (_detach, then extra = None) are each one step under it, _changes counted just after extra is set
#      (_set_extra; ElasticPool.inflight reads both without the lock and counts again when _changes moved).
#   2. RespawningPool._dispatch_lock: a held job taken out of _held and given to the executor, one step (_dispatch_one);
#      shutdown's _close_gate waits for it.
#   3. RespawningPool._lock: _pool (which executor is in use), _shut, _retired, _last, respawns. A swap of _pool
#      (rotate, recycle, _renew) is made under it. A future's done callbacks may run under it (a broken or recycled
#      executor's shutdown cancels its futures), so the callbacks of this module take only the leaves below.
#   4. Leaves, which take no other lock while held: _draining_lock (_draining, each entry's process list and pending
#      flag; rotate decides and swaps under it, inside self._lock); _gate_cv (_held, _handed, _closing); _count_lock
#      (inflight); _live_lock (_live); _low_cv, _gen_cv (their queues; _gen_cv also _gen_closed and _gen_close:
#      shutdown decides under it, inside self._lock, whether the queue's thread shuts the executor down).
# Callbacks: no Future is cancelled or given its result or exception by this module with 2 or a leaf held (a callback
# may shut the pool down, which takes 2 and _gate_cv: _close_gate, shutdown, _dispatch_one; Codex r248b, r248c P2).
# A burst's lifecycle: started under 1; stopped under 1 by _detach, which lists it in _draining (pending) before it
# leaves extra; _drain (outside 1) hands its held jobs to its own executor and shuts it down; the entry is forgotten
# once its processes have all ended. No executor is swapped beside a listed burst (rotate, under 3 then
# _draining_lock), nor in a listed burst's own pool (a burst has no tasks_per_child queue: ElasticPool).
# A shut pool (_shut) is never rotated but by tasks_per_child's queue, and only while shutdown(wait=False) left it
# jobs: they are handed over in fresh generations, and the last executor is shut down by the queue's thread outside
# every lock once they are done (_gen_step); none is stranded (Codex r248d P2).
class RespawningPool:
    """ProcessPoolExecutor(*args, **kwargs) made again when broken. submit / shutdown as the executor's."""

    def __init__(self, name, *args, hung_s=None, tasks_per_child=0, over_limit_gate=False, **kwargs):
        kwargs = dict(kwargs, initializer=functools.partial(_named_init, name, kwargs.get("initializer")),
                      initargs=tuple(kwargs.get("initargs", ())))         # (its processes named: proc_name)
        self.name, self._args, self._kwargs = name, args, kwargs
        self._lock = threading.Lock()
        self._pool = ProcessPoolExecutor(*args, **kwargs)
        self._shut = False          # (shutdown called: under self._lock)
        self._last = -float("inf")
        self.respawns = 0
        self.inflight = 0           # jobs submitted and not done (Server.live_busy: the saved areas' downloads wait)
        # (its own lock: a future cancelled by _renew's shutdown runs _done in that thread, under self._lock)
        self._count_lock = threading.Lock()
        self.workers = getattr(self._pool, "_max_workers", None) or 1
        # submit_low's jobs: given to the processes only while fewer than `workers` jobs are in flight, or when none of
        # them is (one at a time beside the rest); a thread of its own hands them over (the done callbacks may run
        # under self._lock: _renew)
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
        self._held = collections.deque()        # (outer future, fn, args, kwargs) not handed over yet
        self._handed = {}                       # token -> when handed to the executor (time.monotonic()), not done
        self._handed_n = 0
        self._gate_cv = threading.Condition()
        # (held while a held job is taken out and given to the executor, and by shutdown: never a job taken out of
        # _held and its executor shut down before it got there. Taken before _gate_cv and self._lock, never under them)
        self._dispatch_lock = threading.Lock()
        self._closing = False                   # (shutdown: nothing held from then on)
        self._gate_thread = None
        # tasks_per_child (tasks_per_child_kw; 0: off): the pool's own queue (_gen_loop). A "generation" is one
        # executor's processes: it is handed tasks_per_child jobs a process, at most `workers` at once (none waits
        # inside the executor), and once they are all done the pool is rotated: the old processes exit at once with
        # nothing left to run, the next jobs start fresh ones (never the old beside the new, as rotate() with a
        # backlog would be)
        self.tasks_per_child = max(0, int(tasks_per_child or 0))
        self._gen = collections.deque()         # (outer future, fn, args, kwargs) not handed over yet
        self._gen_cv = threading.Condition()
        self._gen_active = 0                    # handed over and not done
        self._gen_jobs, self._gen_pool = 0, None    # jobs handed to the executor _gen_pool so far
        self._gen_thread = None
        # (shutdown: no job queued from then on; _gen_close: the shutdown's call left to the queue's thread, made once
        # the queue is empty and its jobs done (shutdown(wait=False) with jobs still queued: they run first, in fresh
        # generations as needed). Both under _gen_cv)
        self._gen_closed, self._gen_close = False, None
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
        # rotated executors' processes (multiprocessing.Process), finishing their jobs: their CPU counted (overdue),
        # killed with the rest (recycle). Taken at the rotation: the executor's shutdown drops its own list of them
        self._retired = []
        if hung_s:
            threading.Thread(target=self._watch, name=f"{name} watchdog", daemon=True).start()
        # the memory watch (budget.ROTATE_MB: small machines): a worker over it has its pool rotated (rotate)
        self.rotations = 0
        self._last_rotate = time.monotonic()
        threading.Thread(target=self._mem_watch, name=f"{name} memory", daemon=True).start()

    def _to_pool(self, fn, args, kwargs):
        """The job given to the executor (made again when broken): the executor's future."""
        def to(pool):
            try:
                return runtimeprofiler.collector.submit(_shedding(pool.submit), self.name, fn, args, kwargs)
            except BrokenProcessPool:
                return runtimeprofiler.collector.submit(_shedding(self._renew(pool).submit), self.name, fn, args,
                                                        kwargs)
        with self._lock:
            pool = self._pool
        # (rotate / recycle may replace and shut down the executor between the look above and its submit: the job goes
        # to the one in use then, "cannot schedule new futures after shutdown" only when this pool itself is shut down
        # (the executor read is still the one in use). Bounded: one more try per replacement seen, 3 at most; Codex
        # r248b P2; the last of the 3 tries after the loop, Codex r248c nit)
        for _ in range(2):
            try:
                return to(pool)
            except BrokenProcessPool:
                raise
            except RuntimeError as e:
                with self._lock:
                    cur = self._pool
                if cur is pool or "after shutdown" not in str(e):
                    raise
                pool = cur
        return to(pool)

    def _route(self, fn, args, kwargs):
        """A job handed over: to tasks_per_child's queue or the executor. Its future."""
        if self.tasks_per_child:
            return self._queue_gen(fn, args, kwargs)    # (running once handed to a process: result_running, _watch)
        return self._to_pool(fn, args, kwargs)

    def _cap(self):
        """The most jobs handed over at once now: None (no cap) unless this pool is gated and the server is over its
        memory limit; then 1, or half the processes once the gate is relaxed (budget.GATE_RELAXED)."""
        import budget
        if not self.over_limit_gate or not budget.OVER_LIMIT:
            return None
        return max(1, (self.workers + 1) // 2) if budget.GATE_RELAXED else 1

    def _open(self, now):
        """(under _gate_cv) May one more job be handed over at now? Jobs handed over GATE_SLOT_S ago or more are not
        counted (the bounded wait)."""
        if self._closing:
            return True
        cap = self._cap()
        if cap is None:
            return True
        return sum(1 for t in self._handed.values() if now - t < GATE_SLOT_S) < cap

    def _hand(self, now):
        """(under _gate_cv) A job counted as handed over at now: its token (_unhand)."""
        self._handed_n += 1
        self._handed[self._handed_n] = now
        return self._handed_n

    def _admit(self, fn, args, kwargs):
        """submit's job handed over at once (its executor future, as before) unless the gate holds it (_open False,
        or others wait before it): then a future of our own, running once the gate thread hands it over."""
        if not self.over_limit_gate:
            return self._route(fn, args, kwargs)
        with self._gate_cv:
            if self._closing or (not self._held and self._open(time.monotonic())):
                token, outer = self._hand(time.monotonic()), None
            else:
                outer = concurrent.futures.Future()
                self._held.append((outer, fn, args, kwargs))
                self._start_gate()
                self._gate_cv.notify()
        if outer is not None:
            return outer
        try:
            inner = self._route(fn, args, kwargs)
        except BaseException:
            self._unhand(token)
            raise
        inner.add_done_callback(lambda _f, t=token: self._unhand(t))
        return inner

    def _start_gate(self):
        """(under _gate_cv) The gate's thread, once."""
        if self._gate_thread is None:
            self._gate_thread = threading.Thread(target=self._gate_loop, daemon=True, name=f"{self.name}-gate")
            self._gate_thread.start()

    def _unhand(self, token):
        # (may run under self._lock, a cancelled future's callback in _renew / recycle: only _gate_cv here, and
        # nothing takes self._lock or _dispatch_lock under _gate_cv)
        with self._gate_cv:
            self._handed.pop(token, None)
            if self._held:
                self._gate_cv.notify()

    def _gate_loop(self):
        while True:
            try:
                if not self._gate_wait():
                    return              # (closed, nothing held: nothing can be held any more; Codex r248b P2)
                self._dispatch_one()
            except Exception as e:      # (never let the gate's thread die while it has work)
                log.warning("%s gate: %s: %s", self.name, type(e).__name__, e)
                time.sleep(1.0)

    def _gate_wait(self):
        """Until a held job may be handed over (budget.OVER_LIMIT and the handed jobs' ages looked at every
        GATE_POLL_S while jobs wait): True; False once the pool is closed with nothing held (_close_gate notifies)."""
        with self._gate_cv:
            while not (self._held and self._open(time.monotonic())):
                if self._closing and not self._held:
                    return False
                self._gate_cv.wait(timeout=GATE_POLL_S if self._held else None)
            return True

    def _dispatch_one(self, force=False):
        """The first held job handed to the executor, when one may be (force: whatever the gate says: shutdown's).
        True when a job was taken out of _held. Taking it out and giving it to the executor are one step under
        _dispatch_lock, which shutdown holds too: stopping a pool (ElasticPool.stop_burst, shutdown) between the two
        left the job with "cannot schedule new futures after shutdown" (Codex r248a). No future's callbacks run under
        _dispatch_lock (a failed handoff's exception is set after it is released: a callback may shut the pool down,
        Codex r248b P2); under it only _gate_cv and the executor's submit (self._lock), which never take it."""
        failed = None
        with self._dispatch_lock:
            with self._gate_cv:
                while True:
                    if not self._held or not (force or self._open(time.monotonic())):
                        return False
                    outer, fn, args, kwargs = self._held.popleft()
                    if outer.set_running_or_notify_cancel():
                        break                       # (else cancelled while it waited: result_running's abandon)
                token = self._hand(time.monotonic())
            self._gap()
            try:                        # (outside _gate_cv: _to_pool takes self._lock, under which callbacks run)
                inner = self._route(fn, args, kwargs)
            except BaseException as e:
                self._unhand(token)
                failed = e
        if failed is not None:
            outer.set_exception(failed)
            return True
        inner.add_done_callback(lambda _f, t=token: self._unhand(t))
        inner.add_done_callback(lambda f, o=outer: _relay(f, o))
        return True

    def _close_gate(self, cancel_futures=False):
        """shutdown's first step: the gate's held jobs cancelled, or handed to the executor whatever the gate says
        (they run in this pool's processes like the jobs queued in the executor, wait or not). Nothing is held from
        now on, and a job the gate's thread was handing over is in the executor when this returns."""
        with self._gate_cv:
            self._closing = True
            dropped = list(self._held) if cancel_futures else []
            if cancel_futures:
                self._held.clear()
            self._gate_cv.notify_all()
        for job in dropped:             # (cancelled outside _gate_cv: a callback may shut the pool down, which takes
            job[0].cancel()             # _dispatch_lock, held by a gate thread waiting for _gate_cv; Codex r248c P2)
        while self._dispatch_one(force=True):
            pass
        with self._dispatch_lock:
            pass

    def _gap(self):
        """(tests: the moment between a held job's leaving _held and its reaching the executor)"""

    def submit(self, fn, *args, **kwargs):
        fut = self._admit(fn, args, kwargs)
        with self._count_lock:
            self.inflight += 1
        if self.hung_s:
            with self._live_lock:
                self._live[fut] = None
        fut.add_done_callback(self._done)
        return fut

    def _done(self, _fut):
        with self._count_lock:
            self.inflight = max(0, self.inflight - 1)
        if self.hung_s:
            with self._live_lock:
                self._live.pop(_fut, None)
        if self._low:
            with self._low_cv:
                self._low_cv.notify()

    def _queue_gen(self, fn, args, kwargs):
        """tasks_per_child's submit: a future of our own, the job in _gen until _gen_loop hands it over."""
        outer = concurrent.futures.Future()
        with self._gen_cv:
            if self._gen_closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._gen.append((outer, fn, args, kwargs))
            if self._gen_thread is None:
                self._gen_thread = threading.Thread(target=self._gen_loop, daemon=True, name=f"{self.name}-gen")
                self._gen_thread.start()
            self._gen_cv.notify_all()
        return outer

    def _gen_loop(self):
        while True:
            try:
                if self._gen_step() is False:
                    return              # (shut down, the queue empty and its jobs done: nothing can be queued)
            except Exception as e:      # (never let the queue's thread die)
                log.warning("%s queue: %s: %s", self.name, type(e).__name__, e)
                time.sleep(1.0)

    def _gen_step(self):
        """One step of tasks_per_child's queue: a job handed to a free process, or the pool rotated when its
        generation has had its jobs and finished them (at once, not at the next submit: an idle server gets the
        memory back; the fresh executor starts its processes with its first job). False once the pool is shut down,
        the queue empty and its jobs done (the executor shut down here when shutdown left that to it)."""
        limit = self.tasks_per_child * self.workers
        with self._gen_cv:
            while True:
                if self._gen_closed and not self._gen and self._gen_active == 0:
                    close, self._gen_close = self._gen_close, None
                    job = False
                    break
                # (read without self._lock: _renew cancels a broken pool's futures under it, and their callbacks
                # (_gen_done) wait for _gen_cv, held here)
                pool = self._pool
                if pool is not self._gen_pool:      # (rotated, recycled or made again meanwhile: a new generation)
                    self._gen_pool, self._gen_jobs = pool, 0
                full = self._gen_jobs >= limit
                # A broken executor (its process died: the system short of memory, a native crash, a process that
                # could not start) is made again here, at most every RESPAWN_S, the jobs kept in the queue meanwhile.
                # Before 1.10.1 only a submit made it again: a generation that filled while broken asked rotate()
                # (which refuses a broken pool) for good, and two deaths within RESPAWN_S failed the queued jobs one
                # after the other until the generation was full; every later road, tree and far building job then
                # waited in the queue for ever (the loading line stuck at a few %, 1.10.0-beta, low Max RAM: the
                # compact layouts' road processes)
                if getattr(pool, "_broken", False) and self._gen_active == 0 and (self._gen or full):
                    job = pool
                    break
                if full and self._gen_active == 0:
                    job = None
                    break
                if not full and self._gen and self._gen_active < self.workers:
                    job = self._gen.popleft()
                    if not job[0].set_running_or_notify_cancel():
                        continue                    # (cancelled while it waited: result_running's abandon)
                    self._gen_active += 1
                    self._gen_jobs += 1
                    break
                self._gen_cv.wait(timeout=1.0)
        if job is False:                # (outside _gen_cv and self._lock: the executor's shutdown may run callbacks)
            if close is not None:
                with self._lock:
                    pool = self._pool
                pool.shutdown(wait=False, cancel_futures=close)
            return False
        if job is None:                 # (outside _gen_cv: rotate takes self._lock, under which done callbacks may run)
            if not self.rotate(f"{limit} jobs done", idle=True, gen=True):
                time.sleep(0.2)         # (broken meanwhile: made again at the next step)
            return
        if not isinstance(job, tuple):  # (the broken executor: made again, a new generation; too soon: wait)
            try:
                self._renew(job)
            except BrokenProcessPool:
                time.sleep(0.5)
            return
        outer, fn, args, kwargs = job
        try:
            inner = self._to_pool(fn, args, kwargs)
        except BaseException as e:
            with self._gen_cv:          # (never handed to a process: not one of the generation's jobs)
                self._gen_jobs = max(0, self._gen_jobs - 1)
            self._gen_done(None, outer, e)
            return
        inner.add_done_callback(lambda f, o=outer: self._gen_done(f, o))

    def _gen_done(self, inner, outer, error=None):
        with self._gen_cv:
            self._gen_active -= 1
            self._gen_cv.notify_all()
        if error is not None:
            outer.set_exception(error)
        elif inner.cancelled():         # (a recycle / a broken pool's shutdown cancelled it in the executor)
            outer.set_exception(BrokenProcessPool(f"{self.name} job cancelled with its pool"))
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
                self._low_thread = threading.Thread(target=self._low_loop, daemon=True, name=f"{self.name}-low")
                self._low_thread.start()
            self._low_cv.notify()
        return outer

    def _low_loop(self):
        while True:
            with self._low_cv:
                while not (self._low and (self.inflight < self.workers or self._low_active == 0)):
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

    def _renew(self, broken):
        with self._lock:
            if self._pool is broken:
                now = time.monotonic()
                if now - self._last < RESPAWN_S:
                    raise BrokenProcessPool(f"{self.name} pool broken again within {RESPAWN_S:.0f} s")
                self._last = now
                self.respawns += 1
                log.warning("%s worker process died: its pool made again (%d so far)", self.name, self.respawns)
                try:
                    broken.shutdown(wait=False, cancel_futures=True)
                except Exception:       # (it is broken already)
                    pass
                self._pool = ProcessPoolExecutor(*self._args, **self._kwargs)
            return self._pool

    WATCH_S = 5.0

    def _watch(self):
        """The hung-job watchdog (hung_s): every WATCH_S, a future running (handed to the processes) for hung_s or
        more recycles the pool; its waiters and those of the rest in flight get BrokenProcessPool (they retry)."""
        while True:
            time.sleep(self.WATCH_S)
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
        if not self.recycle(f"a job {why}"):
            return False
        with self._live_lock:
            for fut in self._live:
                self._live[fut] = None      # (the rest start again, counted afresh)
        return True

    def _pids(self):
        """The process ids of the pool's processes: the current executor's and those of rotated ones still finishing
        their jobs."""
        with self._lock:
            self._retired = [p for p in self._retired if _running(p)]
            procs = _procs(self._pool) + self._retired
        return [p.pid for p in procs if _running(p)]

    def cpu_sample(self, now=None):
        """The processes' CPU times read for overdue (at most every cpu.every s). True when read."""
        now = time.monotonic() if now is None else now
        if now - self.cpu._last < self.cpu.every:
            return False                # (before the process list: most calls end here)
        return self.cpu.sample(now, self._pids())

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
            return f"running for {ran_s:.0f} s, its processes idle ({used:.1f} s CPU at most in the last {over:.0f} s)"
        if fut is None or fut not in self._warned:
            if fut is not None:
                self._warned.add(fut)
            log.warning("%s: %s running for %.0f s, past its %.0f s, but its processes are busy, not hung (pid %s: "
                        "%.1f s CPU in the last %.0f s, %.0f s in all): waited for, not restarted (given up at %.0f s "
                        "or once they idle)", self.name, what or "a job", ran_s, limit_s, pid, used, over, total,
                        limit_s * HUNG_CEILING_X)
        return ""

    def recycle(self, why, force=False):
        """The pool's processes killed and the pool made again: for a worker that is alive but never answers (a
        road tile in flight for minutes left the loading line at "roads & buildings 0/26" for good, Windows,
        1.7.0-beta, KyzoFox): a dead process makes the pool broken (_renew), a hung one never did. The futures in
        flight end with BrokenProcessPool (their callers retry). At most every RESPAWN_S (force: at once, SlotPool's
        preemption of a job of a place left). True when recycled."""
        with self._lock:
            now = time.monotonic()
            if now - self._last < RESPAWN_S and not force:
                return False
            self._last = now
            self.respawns += 1
            old = self._pool
            self._pool = ProcessPoolExecutor(*self._args, **self._kwargs)
            # (the rotated executors' processes too: the job given up on may be running in one of them)
            procs, self._retired = _procs(old) + self._retired, []
        log.warning("%s worker processes restarted (%s; %d so far)", self.name, why, self.respawns)
        for p in procs:
            if not _running(p):
                continue                # (ended and reaped: its pid may be another process's by now)
            try:
                p.kill()
            except Exception:           # (gone already)
                pass
        try:
            old.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        return True

    def _mem_watch(self):
        """budget.ROTATE_MB's watch: every ROTATE_CHECK_S, the pool rotated when one of its processes is over it."""
        import budget
        while True:
            time.sleep(budget.ROTATE_CHECK_S)
            try:
                self._mem_step(time.monotonic())
            except Exception as e:      # (never let the watch die)
                log.debug("%s memory watch: %s: %s", self.name, type(e).__name__, e)

    def worker_mb(self):
        """{pid: MB} of the current pool's processes (budget.process_mb; None where unreadable)."""
        import budget
        with self._lock:
            pool = self._pool
        return {pid: budget.process_mb(pid) for pid in list((getattr(pool, "_processes", None) or {}).keys())}

    def _mem_step(self, now):
        """One memory check at now (time.monotonic()): True when it rotated the pool."""
        import budget
        if budget.ROTATE_MB <= 0 or now - self._last_rotate < budget.ROTATE_MIN_S:
            return False
        mbs = [mb for mb in self.worker_mb().values() if mb is not None]
        if not mbs or max(mbs) < budget.ROTATE_MB:
            return False
        if self.inflight > self.workers:
            return False                    # (a backlog: it would run in the old processes beside the new ones)
        return self.rotate(f"a process at {max(mbs):.0f} MB, over {budget.ROTATE_MB} MB", now)

    def rotate(self, why, now=None, idle=False, gen=False):
        """A fresh pool for the jobs from now on; the old one finishes what it was given (queued and running jobs: none
        fails) and its processes exit after, giving their memory back (budget.ROTATE_MB). True when rotated. Not while
        a stopped burst's processes still finish their jobs (bursts_draining: new processes beside them would add to
        the memory the stop is giving back); idle: the old processes have nothing left to run and exit at once
        (tasks_per_child's generation), rotated all the same. gen: that generation's rotation (_gen_step), the only one
        a shut pool still makes: shutdown(wait=False) leaves the queued jobs to the queue's thread, and one generation
        full would otherwise hold them in the queue for ever (Codex r248d P2)."""
        if not idle and bursts_draining():
            return False                    # (the quick look, without self._lock; decided again below)
        with self._lock:
            old = self._pool
            if (self._shut and not (gen and self._gen_closed and self._gen)) or getattr(old, "_broken", False):
                return False                # (shut down: a stopped burst's pool among them; broken: _renew's to make)
            # The decision and the swap in one step under _draining_lock (lock order: self._lock, then _draining_lock):
            # a burst stopped after the quick look is listed (ElasticPool._detach) either before this, and seen here,
            # or after the swap, which is then a replacement made before the stop. Looked at, then swapped outside it,
            # a stop in between was missed (Codex r248c P1). Never this pool once it is a stopped burst's, idle or not:
            # its held jobs go to its own executor (_drain's _close_gate). The executor made under the lock starts no
            # process (that waits for its first submit)
            with _draining_lock:
                if any(d[1] is self for d in _draining) or (
                        not idle and _drain_count(time.monotonic())):
                    return False
                self._pool = ProcessPoolExecutor(*self._args, **self._kwargs)
            self._last_rotate = time.monotonic() if now is None else now
            self.rotations += 1
            # (its processes' CPU still counted while they finish (overdue), and they are killed by recycle: taken
            # now, its shutdown below drops the executor's own list of them while their jobs run on)
            self._retired = [p for p in self._retired if _running(p)] + _procs(old)
        log.info("%s worker processes replaced (%s; %d so far): the old ones finish their jobs and exit",
                 self.name, why, self.rotations)
        try:
            old.shutdown(wait=False, cancel_futures=False)
        except Exception:
            pass
        return True

    def shutdown(self, wait=True, *, cancel_futures=False):
        self._close_gate(cancel_futures)    # (the gate's held jobs in tasks_per_child's queue, or cancelled, first)
        if self.tasks_per_child:            # (its own queue: cancelled, or handed over and finished, as asked)
            with self._gen_cv:
                self._gen_closed = True     # (nothing queued from now on: _queue_gen)
                dropped = list(self._gen) if cancel_futures else []
                if cancel_futures:
                    self._gen.clear()
            for job in dropped:             # (outside _gen_cv, as _close_gate's: no callback under a leaf lock)
                job[0].cancel()
            with self._gen_cv:
                while wait and (self._gen or self._gen_active):
                    self._gen_cv.wait(timeout=1.0)
        with self._lock:
            self._shut = True               # (no rotation from now on but the queue's own: rotate)
            pool = self._pool
            if self.tasks_per_child:
                with self._gen_cv:          # (a leaf under self._lock: the lock order)
                    if self._gen or self._gen_active:
                        # wait=False with jobs still queued (or one on its way to the executor): the queue's thread
                        # hands them over, in fresh generations as needed, and shuts the last executor down once
                        # they are done (_gen_step). Shut down now, the next job could reach no executor, and a full
                        # generation could make no new one: the jobs stranded (Codex r248d P2)
                        self._gen_close = bool(cancel_futures)
                        self._gen_cv.notify_all()
                        pool = None
        if pool is None:
            return None
        return pool.shutdown(wait=wait, cancel_futures=cancel_futures)


# An ElasticPool's extra processes stop once none of them has had a job for this long (s). BNGE_POOL_EXTRA_IDLE_S=0:
# kept for the session once started (how the far-tile pool's ten processes stayed from 1.9.0 on: GitHub #1114, #1026)
EXTRA_IDLE_S = float(os.environ.get("BNGE_POOL_EXTRA_IDLE_S", "") or 60.0)
REAP_CHECK_S = 5.0


# A burst process counted at least this big (MB) when a burst is let in (burst_fits): the far-tile processes are fresh
# and small when a teleport's burst starts (0.7-0.8 GB) and can grow to about twice that at work, where a burst let
# in at the fresh size took the server well past its limit (2026-12-02; desktop_sizes counts 820 MB each)
BURST_PROCESS_MB = 1400.0


# Stopped bursts whose processes have not all ended yet: [[name, RespawningPool, [multiprocessing.Process], since,
# ElasticPool, pending]] (ElasticPool._detach). While any is here no pool's processes are replaced (RespawningPool.rotate)
# and no new burst starts: their memory is still held, and counted (memwatch.measure: every live child process).
# pending: listed in the same step (under the ElasticPool's _lock) as the burst left ElasticPool.extra, its processes
# not all known yet (its gate's held jobs may start more): counted as draining however few are listed, so there is no
# moment where its jobs are in no inflight and a new burst or a replacement does not see it (Codex r248b P1-1)
_draining = []
_draining_lock = threading.Lock()


def bursts_draining(now=None, pool=None):
    """How many processes of stopped bursts are still alive (finishing the jobs they were given), those stopped
    DRAIN_BLOCK_S ago or more left out (taken for hung: a replacement is not held back for good). pool: an
    ElasticPool's own only (ElasticPool.draining), bounded the same: it holds back memwatch's replacements and the
    pool's next burst, and either held back by a hung process for good was Codex r248b P1-2. Bounded progress: every
    entry stops counting DRAIN_BLOCK_S after its stop, whatever its processes do (their memory is still measured by
    memwatch, and their jobs still counted in inflight while they live)."""
    now = time.monotonic() if now is None else now
    with _draining_lock:
        return _drain_count(now, pool)


def _drain_count(now, pool=None):
    """(under _draining_lock) bursts_draining's count at now; entries whose processes have all ended forgotten."""
    n = 0
    for d in list(_draining):
        d[2] = [p for p in d[2] if _running(p)]
        live = len(d[2]) or (1 if d[5] else 0)
        if not live:
            _draining.remove(d)
        elif now - d[3] < DRAIN_BLOCK_S and (pool is None or d[4] is pool):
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
        # (a burst without tasks_per_child's queue: its processes exit when it stops anyway, and a stopped burst's pool
        # is never rotated (RespawningPool.rotate), so a generation of its that had had its jobs would hold the rest
        # of its queue for ever; Codex r248d P2)
        self._args, self._kwargs = args, {k: v for k, v in kwargs.items() if k != "tasks_per_child"}
        self.base = RespawningPool(name, self.base_n, *args, **kwargs)
        self.extra = None
        self.workers = self.base_n + self.extra_n
        self.idle_s = EXTRA_IDLE_S if idle_s is None else idle_s
        self._lock = threading.Lock()
        self._idle_since = None
        self.extra_starts = self.extra_stops = 0
        # extra's changes so far (under self._lock, each just after extra is set: _set_extra): inflight's reads
        # settle only when none came between its first look and its last
        self._changes = 0
        # want(): the jobs its caller runs at once now (earthd: Server.far_limit, 3 while driving, 10 with the 3D map
        # open or the loading boost on): no extras while it is within the base. Without it a job finishing and the
        # next submitted at once could find the base still counting the old one (its future's callbacks run after its
        # waiter wakes) and start the extras while driving
        self.want = None
        if self.extra_n and self.idle_s > 0:
            threading.Thread(target=self._reap_loop, name=f"{name} reaper", daemon=True).start()

    @property
    def inflight(self):
        """Jobs submitted and not done: the base's, the burst's, and those a stopped burst's processes still run or
        have queued (the server's live work is busy until they are done: Server.live_busy)."""
        # (without self._lock: read on the event loop, and submit holds it while an executor starts processes. Never
        # short: _detach lists a burst in _draining before it leaves self.extra, extra is read first here, and the
        # pool read as extra is not counted twice. A count is taken only when extra did not change while it counted:
        # _changes the same before the first look and after the last (every start and stop of a burst adds one, just
        # after it sets extra, and a burst's first job is submitted after that). The extra's identity alone missed a
        # burst started and stopped in between, None before and after (Codex r248c P2, r248d P2). Bounded: 4 counts;
        # one that never settles reads busy (the largest count, at least 1: a burst started meanwhile was given a
        # job), never short, as Server.live_busy needs (a saved area's download step waits)
        most = 0
        for _ in range(4):
            changes = self._changes
            ex = self.extra
            n = self.base.inflight + (ex.inflight if ex is not None else 0)
            if _draining:
                with _draining_lock:
                    n += sum(d[1].inflight for d in _draining
                             if d[4] is self and d[1] is not ex and (d[5] or any(_running(p) for p in d[2])))
            if self._changes == changes and self.extra is ex:
                return n
            most = max(most, n)
        return max(most, 1)

    def _set_extra(self, ex):
        """(under self._lock) extra set to ex (a burst started, or None: stopped), then counted as a change
        (inflight)."""
        self.extra = ex
        self._changes += 1

    def draining(self):
        """How many processes of this pool's stopped bursts are still alive, those stopped DRAIN_BLOCK_S ago or more
        left out (bursts_draining; draining_pids lists them all)."""
        return bursts_draining(pool=self) if _draining else 0

    def draining_pids(self):
        """Their process ids (memwatch.by_pool: named in the memory lines)."""
        with _draining_lock:
            return [p.pid for d in _draining if d[4] is self for p in d[2] if _running(p)]

    def _detach(self, ex, now=None):
        """(under self._lock, just before the caller takes ex out of self.extra) A burst's pool stopped: listed in
        _draining at once (pending), so its jobs stay in inflight and no new burst or replacement starts in between.
        _drain, outside the lock, finishes the stop. The entry."""
        with ex._lock:
            procs = [p for p in _procs(ex._pool) + list(ex._retired) if _running(p)]
        d = [self.name, ex, procs, time.monotonic() if now is None else now, self, True]
        with _draining_lock:
            _draining.append(d)
        return d

    @staticmethod
    def _drain(d):
        """_detach's entry d: no new job reaches its pool, the jobs it was given (running, queued in its executor, held
        at its gate) finish in its own processes, which then exit. None is moved to another process. Its processes are
        remembered until they end; the entry no longer pending once they are all listed. Their count."""
        ex = d[1]
        try:
            ex._close_gate()        # (its held jobs in its executor first: the processes they start are listed below)
            with ex._lock:          # (taken now: the executor's shutdown drops its own list of them)
                procs = [p for p in _procs(ex._pool) + list(ex._retired) if _running(p)]
            with _draining_lock:
                d[2] = list({id(p): p for p in d[2] + procs}.values())
        finally:
            with _draining_lock:    # (never pending for good: a failed stop is forgotten with its last process)
                d[5] = False
        try:
            ex.shutdown(wait=False)
        except Exception:
            pass
        return len(d[2])

    @property
    def respawns(self):
        ex = self.extra
        return self.base.respawns + (ex.respawns if ex is not None else 0)

    def submit(self, fn, *args, **kwargs):
        """To a base process while one is free of jobs (counted in flight: queued or running) or the caller wants no
        more than the base at once (want), else to the extras (started now if they are not running)."""
        if not self.extra_n or self.base.inflight < self.base_n or self._within_base():
            return self.base.submit(fn, *args, **kwargs)
        with self._lock:            # (the reaper stops them under it: never a submit to a pool shut down)
            if self.extra is None and (self.draining() or not burst_fits(self.name, self.extra_n)):
                # (nor a burst that would take the server over its memory limit: its processes as big as the base's;
                # nor one beside a stopped burst's processes still finishing their jobs. Checked here, under the lock
                # the reaper detaches them with)
                return self.base.submit(fn, *args, **kwargs)
            if self.extra is None:
                self._set_extra(RespawningPool(self.name, self.extra_n, *self._args, **self._kwargs))
                self.extra_starts += 1
                log.info("%s: %d more processes for a burst (they stop after %.0f s without a job)", self.name,
                         self.extra_n, self.idle_s)
            self._idle_since = None
            return self.extra.submit(fn, *args, **kwargs)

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
            try:
                self.reap_step(time.monotonic())
            except Exception as e:      # (never let the reaper die)
                log.debug("%s reaper: %s: %s", self.name, type(e).__name__, e)

    def reap_step(self, now):
        """The extras stopped when they have had no job in flight for idle_s up to now. True when stopped."""
        with self._lock:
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
            d = self._detach(ex, now)       # (listed first: inflight)
            self._set_extra(None)
            self._idle_since = None
            self.extra_stops += 1
        self._drain(d)
        log.info("%s: the %d burst processes stopped (idle %.0f s)", self.name, self.extra_n, self.idle_s)
        return True

    def stop_burst(self, why):
        """The burst stopped now, busy or not (memwatch: the server over its memory limit for HARD_HOLD_S, before any
        pool's processes are replaced; the extras are the cheapest memory to give back): the extras get no new job,
        finish the jobs they were given (running and queued: none moves to another process, none fails) and exit
        after. Until then their jobs count in inflight, no new burst starts and no pool's processes are replaced
        (bursts_draining). True when a burst was running."""
        with self._lock:
            ex = self.extra
            if ex is None:
                return False
            d = self._detach(ex)            # (listed first: inflight)
            self._set_extra(None)
            self._idle_since = None
            self.extra_stops += 1
        left = ex.inflight
        n = self._drain(d)
        log.info("%s: the burst stopped (%s): its %d processes finish the %d jobs they were given and exit; the "
                 "%d base processes take the rest", self.name, why, n, left, self.base_n)
        return True

    def shutdown(self, *args, **kwargs):
        with self._lock:
            ex = self.extra
            self._set_extra(None)
        if ex is not None:
            ex.shutdown(*args, **kwargs)
        return self.base.shutdown(*args, **kwargs)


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
        self.slots = [RespawningPool(name, 1, *args, **kwargs) for _ in range(self.workers)]
        # sched None (the v2 host off): the jobs in order of their submits, submit_low's after every other one waiting
        # (RespawningPool's own order), one thread a slot taking the next; a slot is one process, so the memory
        # watchdog replaces the processes one at a time, never a pool's whole backlog behind them (memwatch.py)
        self.lane = sched.lane(lane or name, self.workers, adaptive, False) if sched is not None else None
        self._queue = (collections.deque(), collections.deque())       # (normal, low)
        self._queue_cv = threading.Condition()
        self._closing = False       # (shutdown: no new jobs; the loops end once the queue is empty)
        self._loops = []
        if sched is None:
            for i in range(self.workers):
                t = threading.Thread(target=self._local_loop, daemon=True, name=f"{name}-slot{i}")
                t.start()
                self._loops.append(t)
        self._free = collections.deque(range(self.workers))
        self._free_cv = threading.Condition()
        self._count_lock = threading.Lock()
        self.inflight = 0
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
                with self._count_lock:
                    self.inflight += 1
                fut.add_done_callback(self._done)
                self._queue[1 if low else 0].append((fut, fn, args, kwargs, make_args, where))
                self._queue_cv.notify()
            return fut
        import fast
        cls, place = fast._ef.sched_classify(fn, args, self.low_cls if low else self.cls)
        if low:
            cls = max(cls, self.low_cls)
        where = []
        fut = self.sched.submit(self.lane, cls, None, place, None, self._run, fn, args, kwargs, make_args, where)
        self._where[fut] = where
        with self._count_lock:
            self.inflight += 1
        fut.add_done_callback(self._done)
        return fut

    def _done(self, _fut):
        with self._count_lock:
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
        try:
            slot = self.slots[i]
            fut = slot.submit(fn, *args, **kwargs)
            if self.sched is None:          # (no place to leave: the job's own result, waited for)
                return fut.result()
            while True:
                try:
                    return fut.result(timeout=SLOT_POLL_S)
                except concurrent.futures.TimeoutError:
                    pass
                if not v2host.cancelled():
                    continue
                try:                        # (its place left: its own cancel checks first)
                    return fut.result(timeout=PREEMPT_GRACE_S)
                except concurrent.futures.TimeoutError:
                    pass
                self.preempts += 1
                log.info("%s: a job of a place left (%s) still running %.1f s after: its process restarted (%d so far)",
                         self.name, getattr(fn, "__name__", "job"), PREEMPT_GRACE_S, self.preempts)
                slot.recycle("preempted: a job of a place left", force=True)
                try:                        # (its new process started now, not by the next job)
                    slot.submit(os.getpid)
                except Exception:
                    pass
                raise Abandoned()
        finally:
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

    def recycle(self, why, force=False):
        return any([p.recycle(why, force) for p in self.slots])

    def rotate(self, why, now=None):
        return any([p.rotate(why, now) for p in self.slots])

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
        with self._queue_cv:
            self._closing = True
            if cancel_futures:
                for q in self._queue:
                    while q:
                        q.popleft()[0].cancel()
            self._queue_cv.notify_all()

        def finish():
            for t in self._loops:
                if t is not threading.current_thread():
                    t.join()
            for p in self.slots:
                p.shutdown(wait=True)
        if wait:
            finish()
        else:
            threading.Thread(target=finish, daemon=True, name=f"{self.name}-shutdown").start()


def members(pool):
    """The RespawningPools a pool is made of (memwatch's view: SlotPool's slots, a pool otherwise)."""
    return list(getattr(pool, "slots", None) or ([pool] if pool is not None else []))
