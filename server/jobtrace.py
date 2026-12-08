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


def roadgeo(res, aid, gx, gy, stale, swap, late, content, skin, exact, queue, wall, vfs_dir, out_dir):
    """(earthd.build_roads_geo, the parent) a road geotile's result: what was asked, whether it came back short, the
    queue and wall seconds, and a digest of each pass (content, skin, exact; their files hashed on the writer thread).
    Nothing of res is changed."""
    try:
        f = {"aid": aid, "gx": int(gx), "gy": int(gy), "stale": bool(stale), "swap": bool(swap), "late": bool(late),
             "ask_content": bool(content), "ask_skin": bool(skin), "ask_exact": bool(exact),
             "queue": round(float(queue), 4), "wall": round(float(wall), 4), "got": res is not None}
        if res is not None:
            try:
                f["short"] = bool(res.get("exact_short")
                                  or (res.get("content") and (res["content"][2] or {}).get("complete") is False)
                                  or (res.get("skin") and res["skin"][1].get("complete") is False))
            except Exception:
                f["short"] = None
            for part, name in (("content", "dc"), ("skin", "ds"), ("exact", "de")):
                if res.get(part):
                    f[name] = digest(res[part], vfs_dir, out_dir)
        _ef.jobtrace_emit("roadgeo", f)
    except Exception:
        pass


def cell_name(key):
    """A cell key as the plan locks name it: "z_x_y" (a tuple's parts joined), else its text."""
    try:
        return "_".join(str(int(v)) for v in key) if isinstance(key, (tuple, list)) else str(key)
    except Exception:
        return "?"


def plan_end(tok, key, mine, b, got):
    """(grading._Planner._plan_cell, after its claim's release) a cell planned on this thread: its "plan" record with
    thread CPU, wall and the waits inside it (end); b: its revisit scope (whole when nothing it read was missing)."""
    try:
        whole = b.n == 0 and b.lidar == 0
        short = ""
        if not whole:
            try:
                short = b.why_not()
            except Exception:
                short = "?"
        end(tok, "plan", cell=cell_name(key), mine=bool(mine), ok=got is not None, whole=whole, short=short,
            thread=threading.current_thread().name)
    except Exception:
        pass


_home = []


def _home_parts():
    """The home folder's names (a user name among them: never a wait's kind), lower case."""
    if not _home:
        try:
            _home.append(frozenset(p.lower() for p in os.path.expanduser("~").replace("\\", "/").split("/") if p))
        except Exception:
            _home.append(frozenset())
    return _home[0]


def _lock_kind(lock):
    """A wait's kind from its lock's folders: "w_" and the nearest of its 3 nearest folders named in letters only
    (format numbers, run ids and signatures skipped: <cache>/plans/<run>/<signature>/z_x_y.npz.lock is "w_plans"), at
    most 24 characters; "w_lock" when there is none."""
    try:
        home = _home_parts()
        for d in reversed(str(lock).replace("\\", "/").split("/")[:-1][-3:]):
            if d and d.lower() not in home and all(c.isascii() and (c.isalpha() or c in "_-") for c in d):
                return "w_" + d.lower().replace("-", "_")[:22]
    except Exception:
        pass
    return "w_lock"


def once_wait(wait_fn, lock, *a):
    """(xproc.once, past its first look) wait_fn(lock, *a) as it is, timed: a "wait" record with the lock's file name,
    its folder's kind and the outcome: came (another process's result), mine (this process took the claim: the
    holder; the analysis joins its later "plan" record by cell), local (built here without the lock), or the
    exception's name. The lock file itself is never opened here (on Windows a reader blocks its holder's release)."""
    t0 = time.monotonic()
    out = "?"
    try:
        r = wait_fn(lock, *a)
        try:
            out = "came" if r[0] is not None else ("mine" if r[1] else "local")
        except Exception:
            pass
        return r
    except BaseException as e:
        out = type(e).__name__
        raise
    finally:
        try:
            wait(_lock_kind(lock), time.monotonic() - t0, lock=os.path.basename(str(lock)), cls=wait_kind(str(lock)),
                 rank=str(a[2]) if len(a) > 2 else None, outcome=out)     # (a: ready, wait_s, kind, ...)
        except Exception:
            pass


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
