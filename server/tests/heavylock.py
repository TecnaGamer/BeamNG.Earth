"""One lock per machine for the heavy runs (#326): drivability.py, earth_eval.py's builds and tools/run_tests.py's
whole suite. Each starts a worker per core at ~1.5 GB apiece, and two agents' runs at once took 125.6 of the machine's
131.9 GB, three eval builds dying of std::bad_alloc (2026-12-03): a run waits for the one before it instead.

    take(what)      held from then until the process ends (or release()); a process started under a holder (the suite
                    running test_drivability, a run's own workers) takes nothing (BNGE_HEAVY_LOCK, inherited)
    turn(what)      a holder with a run queued behind it lets it go first, and queues again (an eval build between
                    its junctions): True when it did. Only between work: a junction can take hours, so an urgent run
                    (an iteration eval) is let in inside one instead:
    take(what, urgent=True)
                    an urgent run (an iteration run, #900) goes ahead of every other waiter in the queue. A patient
                    holder that yields inside its work (yield_to_urgent, below) gives it the lock within a poll:
                    iteration never waits behind a full run
    preempt_requested()
                    whether an urgent run is waiting in the queue: a patient holder polls it while its build runs
    yield_to_urgent(suspend, resume, what)
                    a patient holder gives way to an urgent run queued behind it: suspend() its running process tree,
                    release the lock, queue for it again (behind the urgent runs), resume() the tree when it holds the
                    lock again; returns the seconds paused (0 when nobody urgent waits, nothing touched). A paused
                    build keeps its RAM: memory, not the lock, is what a paused build holds meanwhile
    release()       the lock given back before the process ends
    pytest_collection_finish  conftest's hook: a session that will run a test marked heavy_run (MARK: it builds sites in
                    worker processes) takes it before its first test, so the wait in the queue is no test's time
    held(what)      a context: the lock taken for its body (unless this process or its starter holds it), given back
                    after it if it was taken there (drivability's measure_all / measure_guarded: whoever calls them)
    free_gb()       GB the machine can still commit: a run holding the lock sizes its workers by it (#564)
    room(gb, what)  a worker about to build a site waits while the machine can't commit what the site still needs
                    (#572)

A lock and not workers bounded by the memory free when each run starts: two runs starting together read the same free
memory, and a run's workers reach their peak minutes after it started, so the later run's reading was the earlier's
ramp, not its peak. Once a run holds the lock, no other heavy run's workers are coming: then it sizes its own by the
memory free (free_gb), which other programs hold too (#564). The lock is the operating system's (msvcrt.locking on Windows, flock elsewhere) on one file in the
temporary folder: released with the process however it ends (a kill, a crash), with no holder record to go stale. The
holder's pid, run and start time are written beside it (.who) for the waiters' message. BNGE_HEAVY_LOCK_PATH: another
file.

The waiters go first come, first served (#419): each takes a ticket in the queue folder beside the lock (.q, one file
per waiter named by when it came and its pid) and only the oldest live one tries the lock; a ticket whose process is
gone is dropped. Every waiter retrying the lock, whoever tried first after a release had it: drivability runs waited
hours behind eval builds and probes that came after them (2.5 h, 2026-12-03). A run's own time limit counts from when
it has the lock (drivability's --timeout), not from when it queued."""
from contextlib import contextmanager
import json
import os
import sys
import tempfile
import time

ENV = "BNGE_HEAVY_LOCK"         # set while held: a process started under the holder takes nothing
MARK = "heavy_run"              # pytest: a test that builds sites in worker processes (held for its session)
WAIT_S = 5.0                    # s between tries
SAY_S = 60.0                    # s between the waiter's messages

_held = None                    # the open lock file, kept until the process ends or release()


def path():
    return os.environ.get("BNGE_HEAVY_LOCK_PATH") or os.path.join(tempfile.gettempdir(), "beamng-earth-heavy.lock")


def _try(f):
    """True when this process now holds f's lock (never waits)."""
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _who():
    try:
        with open(path() + ".who", encoding="utf-8") as f:
            w = json.load(f)
        return "pid %s (%s, since %s)" % (w.get("pid"), w.get("what"), w.get("since"))
    except (OSError, ValueError):
        return "another run"


def _qdir():
    return path() + ".q"


def _alive(pid):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # (server/: xproc)
    try:
        import xproc
    finally:
        sys.path.pop(0)
    return xproc.alive(pid)


def _ticket(what, urgent=False):
    """This process's ticket in the queue: its file name."""
    os.makedirs(_qdir(), exist_ok=True)
    name = "%020d-%d.json" % (time.time_ns(), os.getpid())
    with open(os.path.join(_qdir(), name), "w", encoding="utf-8") as t:
        json.dump({"pid": os.getpid(), "what": what, "urgent": bool(urgent),
                   "since": time.strftime("%Y-%m-%d %H:%M:%S")}, t)
    return name


def queue():
    """[(ticket, {pid, what, urgent, since})] of the runs waiting, urgent first and the first come first within each; a
    ticket whose process is gone is removed."""
    out = []
    try:
        names = sorted(n for n in os.listdir(_qdir()) if n.endswith(".json"))
    except OSError:
        return out
    for n in names:
        p = os.path.join(_qdir(), n)
        try:
            pid = int(n[:-5].split("-")[1])
        except (IndexError, ValueError):
            continue
        if pid != os.getpid() and not _alive(pid):
            try:
                os.remove(p)
            except OSError:
                pass
            continue
        try:
            with open(p, encoding="utf-8") as t:
                info = json.load(t)
        except (OSError, ValueError):
            info = {"pid": pid}
        out.append((n, info))
    out.sort(key=lambda t: (0 if t[1].get("urgent") else 1, t[0]))
    return out


def _drop(name):
    try:
        os.remove(os.path.join(_qdir(), name))
    except OSError:
        pass


def take(what, out=sys.stderr, urgent=False):
    """Hold the machine's heavy-run lock until this process ends (or release()), waiting in the queue for its turn as
    long as it takes (the caller's own time limit, counted from here, bounds its run). Nothing when this process or one
    it was started by holds it. urgent (an iteration run, #900) tickets go ahead of every other waiter; a patient
    holder yields to it inside its work (yield_to_urgent)."""
    global _held
    if _held is not None or os.environ.get(ENV):
        return
    f = open(path(), "a+b")
    mine = _ticket(what, urgent)
    said = None
    try:
        while True:
            q = queue()
            if mine not in [n for n, _i in q]:      # (removed under it: queued again, at the back)
                mine = _ticket(what, urgent)
                continue
            if q[0][0] == mine and _try(f):
                break
            now = time.monotonic()
            if said is None or now - said >= SAY_S:
                ahead = [i for n, i in q[:[n for n, _i in q].index(mine)]]
                print("heavy-run lock %s held by %s: waiting, %d of %d in the queue%s" % (
                    path(), _who(), len(ahead) + 1, len(q),
                    "".join("; ahead: pid %s (%s, since %s)" % (i.get("pid"), i.get("what"), i.get("since"))
                            for i in ahead)), file=out, flush=True)
                said = now
            time.sleep(WAIT_S)
    except BaseException:
        f.close()
        raise
    finally:
        _drop(mine)
    _held = f
    os.environ[ENV] = str(os.getpid())
    try:
        with open(path() + ".who", "w", encoding="utf-8") as w:
            json.dump({"pid": os.getpid(), "what": what, "since": time.strftime("%Y-%m-%d %H:%M:%S")}, w)
    except OSError:             # (the waiters' message only)
        pass
    if said is not None:
        print("heavy-run lock taken", file=out, flush=True)


def release():
    """Give the lock back (nothing when this process does not hold it)."""
    global _held
    if _held is None:
        return
    f, _held = _held, None
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    f.close()
    if os.environ.get(ENV) == str(os.getpid()):
        del os.environ[ENV]


def pytest_collection_finish(session):
    """(conftest's hook) The lock taken before the session's first test where one to run is marked MARK, and held for
    the session: inside a test, the wait behind the queue's runs counted against its time limit (#455)."""
    if session.config.option.collectonly:
        return
    mods = sorted({i.nodeid.split("::")[0] for i in session.items
                   if i.get_closest_marker(MARK) is not None and i.get_closest_marker("skip") is None})
    if mods:
        take("pytest " + " ".join(mods)[:100])


@contextmanager
def held(what, out=sys.stderr):
    """The lock held for the body: taken (in the queue) unless this process or one it was started by holds it, and
    given back after the body only if taken here. Every entry point that builds sites in worker processes holds it, the
    tests' too: test_drivability's sites measured in ~30 workers at ~1.6 GB apiece outside the lock, under a --changed
    run, and a locked drivability run failed 23 of 33 sites on MemoryError (#455)."""
    mine = _held is None and not os.environ.get(ENV)
    take(what, out)
    try:
        yield
    finally:
        if mine:
            release()


def free_gb():
    """GB of memory the machine can still give: on Windows the commit charge left under its limit (physical memory and
    the paging file; a process that cannot commit fails with "The paging file is too small", #564), elsewhere
    /proc/meminfo's MemAvailable. A heavy run sizes its workers by it once it holds the lock (drivability.site_jobs):
    the lock keeps other heavy runs out, not other programs."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Status(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                        ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                        ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                        ("ullAvailExtendedVirtual", ctypes.c_uint64)]
        st = Status()
        st.dwLength = ctypes.sizeof(st)
        if not ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(ctypes.byref(st)):
            raise ctypes.WinError(ctypes.get_last_error())
        return st.ullAvailPageFile / 2 ** 30
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2 ** 20
    raise OSError("/proc/meminfo has no MemAvailable")


def own_gb():
    """GB this process holds of what free_gb counts: on Windows its commit (private bytes), elsewhere its resident set."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        if not k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return c.PagefileUsage / 2 ** 30
    with open("/proc/self/statm") as f:
        return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2 ** 30


def room(gb, what, out=sys.stderr, held=None):
    """Wait while the machine can't commit what a site still needs: gb at its peak, less held, what the process that
    builds it already holds (by default this one, own_gb: a pool's worker keeps its last site's memory, which the next
    reuses; 0 for a process yet to start). Then returns the seconds it waited. A pool is sized once, by the memory free when it starts (drivability.site_jobs); this check covers what
    others take after that (an eval build's sides, a test run beside it, another program). 047b2919's sites and a
    drivability run died of std::bad_alloc with 56-68 GB of RAM free and 5.7 GB of commit (#572). Bounded by the run's
    own time limit."""
    t0 = time.monotonic()
    said = None
    while True:
        need = gb - (own_gb() if held is None else held)
        free = free_gb()
        if free >= need:
            if said is not None:
                print("memory: %s goes on after %.0f s (%.1f GB free)" % (what, time.monotonic() - t0, free),
                      file=out, flush=True)
            return time.monotonic() - t0
        if said is None or time.monotonic() - said >= SAY_S:
            print("memory: %s waits: %.1f GB free to commit, it needs %.1f GB more" % (what, free, need),
                  file=out, flush=True)
            said = time.monotonic()
        time.sleep(WAIT_S)


def preempt_requested():
    """Whether an urgent run (an iteration run) is queued for the lock: a patient holder yields to it within a poll."""
    return any(i.get("urgent") for _n, i in queue())


def yield_to_urgent(suspend, resume, what, out=sys.stderr):
    """A patient holder (a full eval build) gives way to an urgent iteration run queued behind it (#900): suspend()
    what it is building (returns a token for resume), give the lock back, queue for it again (behind the urgent runs)
    and resume() the work when it holds the lock again. Returns the seconds paused, or 0.0 when no urgent run is waiting
    (nothing is touched then). A paused build keeps its RAM: free_gb still counts it while an iteration run works, and
    the caller leaves the paused seconds out of its build's time."""
    if _held is None or not preempt_requested():
        return 0.0
    print("heavy-run lock: an urgent run (iteration) is waiting, %s pauses its build" % what, file=out, flush=True)
    token = suspend()
    t0 = time.monotonic()
    try:
        release()
        take(what, out)
    finally:
        resume(token)
    dt = time.monotonic() - t0
    print("heavy-run lock: %s resumes after %.1f s paused" % (what, dt), file=out, flush=True)
    return dt


def turn(what, out=sys.stderr):
    """When this process holds the lock and a run waits for it: let that run go first, and take the lock again after it
    (queued behind it). True when it gave its turn. (An eval build between its junctions: a drivability run started
    while it builds goes in between, not after the whole build.)"""
    if _held is None or not queue():
        return False
    print("heavy-run lock: %d queued, giving them the turn" % len(queue()), file=out, flush=True)
    release()
    take(what, out)
    return True
