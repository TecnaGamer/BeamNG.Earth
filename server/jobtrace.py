"""Stage 0's opt-in job trace (tq384, ~/bnge-aiops/handoffs/tq384/FINAL.md section 3): BNGE_JOBTRACE=<absolute
directory> writes one JSON line per event, each process its own new file there (earthfast jobtrace.rs: the record
format, the buffered writer thread, the size caps, the digests). tools/jobtrace.py reads the files back and reconciles
the road slots' timelines with the dispatches, claims and finishes.

Off (unset, the default): ON is False, every hook is one test of it, nothing is imported, opened or started.
On: nothing here may fail, block or reorder a job: every call below swallows its own errors, the records go to a
memory buffer the writer thread empties (a full buffer drops records, counted), and no hook changes a job's
arguments, order, locks or output. The flag names no output: blockcache._ENV_IGNORED (and its BNGE_SERVER_ENV item:
blockcache.env_key, strip_server_env).

Events (ev; every line also has t (unix us), pid, tid, run, seq):
  open        a process's first line: ppid, root (this process made the run id), argv0 (its file name only)
  proc        a pool worker started: pool
  queue       (parent) a job queued on a slot pool: pool, kind, key, low
  dispatch    (parent) a job handed to slot i's process: pool, slot, kind, key, take (s waiting for a free slot)
  finish      (parent) its result back: pool, slot, kind, key, outcome; wall
  job         (worker) a job's real run in its process: pool, kind, key, outcome, cpu (thread CPU s); wall, waits
  wait        a wait for another process's work (xproc.once): kind (claim / plan / dem / ...), lock, holder, outcome, s
  plan        a cell planned here: cell, mine, ok, whole, short, cpu, thread; wall, waits (claim, net:<host>, ...)
  roadgeo     (parent) a road geotile result: aid, gx, gy, stale, swap, content/skin/exact asked, short, digests
  invalidate  (parent) tiles dropped for rebuilding: cause, n
  net         a network request: host, kind, s, ok, status, bytes
  files       (writer) the bytes of the files a digest named: dg, h, n, changed, missing, cut
"""

import logging
import os
import sys
import threading
import time

log = logging.getLogger("earthd.jobtrace")

ENV = "BNGE_JOBTRACE"
RUN_ENV = "BNGE_JOBTRACE_RUN"       # (the run id, made by the first traced process and inherited by its workers)
NAMES = (ENV, RUN_ENV)
NATIVE = 700                        # earthfast: jobtrace_*
ABI = 1                             # earthfast JOBTRACE_ABI
FILE_MB = 64                        # MB a process's file holds at most
DIR_MB = 1024                       # MB of files in the directory past which a new process writes none

ON = False
_ef = None
_net_local = threading.local()


def strip_server_env(text):
    """BNGE_SERVER_ENV's text without this trace's items (blockcache.env_key, reportsend): text itself when it has
    none (any other launch keys as before), None when nothing else is left (as if unset)."""
    items = (text or "").split()
    keep = [kv for kv in items if kv.partition("=")[0].upper() not in NAMES]
    if len(keep) == len(items):
        return text
    return " ".join(keep) if keep else None


def _start():
    global ON, _ef
    d = os.environ.get(ENV, "")
    if not d:
        return
    try:
        import fast
        fast.require(NATIVE, "the job trace (BNGE_JOBTRACE)")
        ef = fast._ef
        if getattr(ef, "JOBTRACE_ABI", None) != ABI:
            raise RuntimeError(f"earthfast's job trace interface is {getattr(ef, 'JOBTRACE_ABI', None)}, not {ABI}")
        run = os.environ.get(RUN_ENV, "")
        root = not run
        if root:
            run = f"{os.getpid()}-{int(time.time())}"
            os.environ[RUN_ENV] = run       # (its workers, spawned after this, inherit it)
        argv0 = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
        if not ef.jobtrace_open(d, run, {"ppid": os.getppid(), "root": root, "argv0": argv0}, FILE_MB, DIR_MB):
            raise RuntimeError("not an absolute directory, or the writer could not start")
        _ef = ef
        ON = True
        import atexit
        atexit.register(flush)
    except Exception as e:      # (a diagnostic: never the server's failure)
        log.warning("job trace off: %s: %s", type(e).__name__, e)


def flush(timeout_ms=300):
    try:
        return bool(_ef.jobtrace_flush(int(timeout_ms))) if ON else False
    except Exception:
        return False


def emit(ev, **fields):
    try:
        _ef.jobtrace_emit(ev, fields)
    except Exception:
        pass


def key(args):
    try:
        return _ef.jobtrace_key(tuple(args))
    except Exception:
        return "~"


def kind_of(fn):
    """A job's kind: its function's name (a functools.partial's or a StaleJob's inner one)."""
    for _ in range(4):
        n = getattr(fn, "__name__", None)
        if n:
            return n
        fn = getattr(fn, "func", None) or getattr(fn, "fn", None)
        if fn is None:
            break
    return "job"


def begin():
    """A frame on this thread (frame_end ends it): (token, thread CPU s)."""
    try:
        return _ef.jobtrace_frame_begin(), time.thread_time()
    except Exception:
        return -1, 0.0


def end(tok, ev, **fields):
    try:
        fields["cpu"] = round(time.thread_time() - tok[1], 4)
        _ef.jobtrace_frame_end(tok[0], ev, fields)
    except Exception:
        pass


def wait(kind, secs, **fields):
    """A wait of this thread, kind summed into its open frames, and its own record."""
    try:
        _ef.jobtrace_wait(kind, float(secs))
        fields["s"] = round(float(secs), 4)
        _ef.jobtrace_emit("wait", dict(fields, kind=kind))
    except Exception:
        pass


_pool = ""


def proc(pool):
    """(a pool worker's start, pools._named_init) the pool this process serves, in its job records."""
    global _pool
    _pool = str(pool)
    emit("proc", pool=_pool)


def job(fn, args, kwargs):
    """(pools._call, in the worker) fn(*args, **kwargs) as it is, its run recorded: a "job" line."""
    tok = begin()
    out = "ok"
    try:
        r = fn(*args, **kwargs)
        if r is None:
            out = "none"
        return r
    except BaseException as e:
        out = type(e).__name__
        raise
    finally:
        end(tok, "job", pool=_pool, kind=kind_of(fn), key=key(args), outcome=out)


def dispatch(pool, slot, fn, args):
    """(SlotPool._run, the parent) a job handed to slot's process: its "dispatch" line; the token for finish()."""
    try:
        f = {"pool": pool, "slot": int(slot), "kind": kind_of(fn), "key": key(args)}
        _ef.jobtrace_emit("dispatch", f)
        return f, time.perf_counter()
    except Exception:
        return None


def finish(tok, exc_type):
    if tok is None:
        return
    try:
        f = dict(tok[0], outcome=exc_type.__name__ if exc_type is not None else "ok",
                 wall=round(time.perf_counter() - tok[1], 4))
        _ef.jobtrace_emit("finish", f)
    except Exception:
        pass


def wait_kind(lock):
    """A lock's wait kind from its file name: a plan claim ("plans" in its folder), a DEM tile, else "claim"."""
    p = lock.replace("\\", "/").lower()
    if "/plans" in p:
        return "plan"
    if "/dem" in p or "mapterhorn" in p:
        return "dem"
    return "claim"


def digest(obj, vfs_prefix=None, out_dir=None):
    """(hex, id, files) of a result (its "stages" and "time" left out), or None."""
    try:
        return _ef.jobtrace_digest(obj, ["stages", "time"], vfs_prefix, out_dir)
    except Exception:
        return None


def net(get, url, kind, *a):
    """get(url, kind, *a) timed: a "net" record with its host and a net:<host> wait in this thread's frames. The
    request's own result or exception, unchanged."""
    t0 = time.perf_counter()
    ok, status, size = False, None, None
    try:
        r = get(url, kind, *a)
        ok = True
        status = getattr(r, "status", None)
        body = getattr(r, "body", None)
        size = len(body) if isinstance(body, (bytes, bytearray, memoryview)) else None
        return r
    except BaseException as e:
        status = type(e).__name__
        raise
    finally:
        try:
            s = time.perf_counter() - t0
            host = _ef.jobtrace_host(url)
            _ef.jobtrace_wait("net_" + "".join(c if c.isalnum() else "_" for c in host.lower())[:20], s)
            _ef.jobtrace_emit("net", {"host": host, "kind": kind, "s": round(s, 4), "ok": ok,
                                      "status": status if isinstance(status, (int, str)) else None, "bytes": size})
        except Exception:
            pass


_start()
