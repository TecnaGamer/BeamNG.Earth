"""One lock per machine for the heavy runs (#326): drivability.py, earth_eval.py's builds and tools/run_tests.py's
whole suite. Each starts a worker per core at ~1.5 GB apiece, and two agents' runs at once took 125.6 of the machine's
131.9 GB, three eval builds dying of std::bad_alloc (2026-12-03): a run waits for the one before it instead.

    take(what)      held from then until the process ends; a process started under a holder (the suite running
                    test_drivability, a run's own workers) takes nothing (BNGE_HEAVY_LOCK, inherited)

A lock and not workers bounded by the memory free when each run starts: two runs starting together read the same free
memory, and a run's workers reach their peak minutes after it started, so the later run's reading was the earlier's
ramp, not its peak. The lock is the operating system's (msvcrt.locking on Windows, flock elsewhere) on one file in the
temporary folder: released with the process however it ends (a kill, a crash), with no holder record to go stale. The
holder's pid, run and start time are written beside it (.who) for the waiters' message. BNGE_HEAVY_LOCK_PATH: another
file."""
import json
import os
import sys
import tempfile
import time

ENV = "BNGE_HEAVY_LOCK"         # set while held: a process started under the holder takes nothing
WAIT_S = 5.0                    # s between tries
SAY_S = 60.0                    # s between the waiter's messages

_held = None                    # the open lock file, kept until the process ends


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


def take(what, out=sys.stderr):
    """Hold the machine's heavy-run lock until this process ends, waiting for it as long as it takes (the caller's
    own time limit bounds the wait). Nothing when this process or one it was started by holds it."""
    global _held
    if _held is not None or os.environ.get(ENV):
        return
    f = open(path(), "a+b")
    said = None
    while not _try(f):
        now = time.monotonic()
        if said is None or now - said >= SAY_S:
            print("heavy-run lock %s held by %s: waiting" % (path(), _who()), file=out, flush=True)
            said = now
        time.sleep(WAIT_S)
    _held = f
    os.environ[ENV] = str(os.getpid())
    try:
        with open(path() + ".who", "w", encoding="utf-8") as w:
            json.dump({"pid": os.getpid(), "what": what, "since": time.strftime("%Y-%m-%d %H:%M:%S")}, w)
    except OSError:             # (the waiters' message only)
        pass
    if said is not None:
        print("heavy-run lock taken", file=out, flush=True)
