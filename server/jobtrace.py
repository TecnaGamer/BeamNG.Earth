"""Stage 0's opt-in job trace (tq384, ~/bnge-aiops/handoffs/tq384/FINAL.md section 3): BNGE_JOBTRACE=<absolute
directory> writes one JSON line per event, each process its own new file there (earthfast jobtrace.rs: the record
format, the buffered writer thread, the size caps, the digests). tools/jobtrace_report.py reads the files back and
reconciles the road slots' timelines with the dispatches, claims and finishes (not tools/jobtrace.py: a tool run from
tools/ would import that in place of this module).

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
  finish      (parent) its result back: pool, slot, kind, key, outcome, pids (the slot's worker pids after the
              submit and at the finish); wall
  job         (worker) a job's real run in its process: pool, kind, key, outcome, cpu (thread CPU s); wall, waits;
              plan_wait (s the job waited for another process's cell plans: the union of its genuine plan-claim
              waits, its own thread's and those of the threads it started (carry), overlapping waits counted once),
              plan_waits (how many such waits; tq420 S0)
  wait        a wait for another process's work (xproc.once): kind (w_plans / w_<folder> / lidar_join ...), lock (its
              file name), ld (its folder's salted id: lock_dir_id), cls, outcome, s; ago (s between the wait's end and
              the record: the lidar join's, made after its decisions)
  plan        a cell planned here: cell, mine, ok, whole, short, cpu, thread; wall, waits (claim, net:<host>, ...)
  roadgeo     (parent) a road geotile result: aid, gx, gy, stale, swap, content/skin/exact asked, short (short_parts:
              e exact_short, c content incomplete, s skin incomplete), digests
  invalidate  (parent) tiles dropped for rebuilding: cause, n
  net         a network request: host, kind, s, ok, status, bytes
  netfault    (tq449) a netfetch.FetchError made: host, err, status, stage (attempt: retried or replaced by a later
              attempt's; logical: the request's own failure, or one made outside a request), attempt, s, fault
              (revisit.fault said for it), charged (scope / process / None), job, plan (nf_error, nf_end)
  files       (writer) the bytes of the files a digest named: dg, h, n, changed, missing, cut, odd. Digests (roadgeo's
              dc / ds / de and these) compare builds within ONE session only: the session's folder and names are
              hashed as they are (nothing masked or unpacked)
  lidar       a lidar cell resolved here (roadz.RoadZ.lines, a cell not in its memory): cell, outcome, cdn, kept, disk,
              err, cip, short, cdn_only, s. outcome: kept (a CDN cell kept on disk, still this server's measurement),
              cip (CIP's answer file), disk (this server's own measurement on disk), cdn (the CDN's product taken),
              raw (the point clouds read here: the raw fallback), came (another process read them), dedom, no_lidar,
              short_fit, no_product (left to the prefetch), none, error. cdn: why the CDN's product was or was not
              taken (lidarz.cell, lidarz.Store.record): accepted, block_absent, block_unavailable,
              block_refused_signature / _hash / _size, item_absent (the block has no section for the cell),
              item_other_inputs (built from other inputs), item_damaged, refused_dem, other_z, error. kept: why a
              kept CDN cell was or was not taken again (lidarz.kept_ok): kept, off, refused_lkey, no_inputs,
              refused_inputs, refused_lines, refused_dem, error. disk: a kept file's read fault: gaps_absent (the
              .gaps.json companion missing), kept_refused, or the exception's name
  lzblock     a product block's download (decisions.Store._fetch, lidarz and decisions): what, bx, by, outcome
              (fetched, unavailable, refused_signature, refused_hash, refused_size), bytes, s
  mem         (the server's own process, every CENSUS_S, census_start) rss_mb, anon_mb, file_mb, shmem_mb, swap_mb,
              hwm_mb (Linux /proc/self/status; Windows: private_mb), threads, py_blocks (the interpreter's live
              allocated blocks: its live objects, without walking them), gc (generation counts), gc_runs,
              plan_planners, plan_cells, plan_short (the plan store's), server_mb, processes, limit_mb (memwatch's last
              check, the whole server), trace_bytes, trace_dropped, duckdb (loaded in this process). Not observed:
              native allocations apart (glibc's mallinfo2 walks the heap under its arena locks: it could stall the
              planning threads) and DuckDB's own memory (only a query on a connection gives it); both are in anon_mb
"""

import collections
import logging
import os
import re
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
    """BNGE_SERVER_ENV as keyed (blockcache.env_key, reportsend): its whitespace-split items without this trace's,
    joined by one space; None when none are left (as if unset, an empty text too). childenv.overlay splits the text
    on whitespace with no quoting, so two texts with the same items apply the same settings: the trace flag, wherever
    it goes, keys as off (Codex r384 P1 #1, round 2)."""
    keep = [t for t in (text or "").split() if t.partition("=")[0].upper() not in NAMES]
    return " ".join(keep) or None


def _start():
    global ON, _ef, _salt
    d = os.environ.get(ENV, "")
    if not d:
        return
    try:
        import fast
        fast.require(NATIVE, "the job trace (BNGE_JOBTRACE)")
        ef = fast._ef
        if getattr(ef, "JOBTRACE_ABI", None) != ABI:
            raise RuntimeError(f"earthfast's job trace interface is {getattr(ef, 'JOBTRACE_ABI', None)}, not {ABI}")
        run, _, salt = os.environ.get(RUN_ENV, "").partition(":")
        root = not run
        if root:
            run = f"{os.getpid()}-{int(time.time())}"
        if not salt:
            import secrets
            salt = secrets.token_hex(8)
            os.environ[RUN_ENV] = f"{run}:{salt}"   # (its workers, spawned after this, inherit both; the salt keys
                                                    # lock_dir_id and is never written: run alone goes to the file)
        _salt = salt.encode("ascii", "replace")[:32]
        argv0 = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
        if not ef.jobtrace_open(d, run, {"ppid": os.getppid(), "root": root, "argv0": argv0}, FILE_MB, DIR_MB):
            raise RuntimeError("not an absolute directory, or the writer could not start")
        _ef = ef
        ON = True
        _redact_roots()         # (the stack dumps' prefixes made now: none of it in a watchdog's dump, stacks_more)
        import atexit
        atexit.register(flush)
        atexit.register(mapstats, "exit")   # (after flush's: atexit runs last-in first, so this one is written first)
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
    """A job's kind: its function's name (a functools.partial's or a StaleJob's inner one); "job" when it has none or
    asking raises (it runs outside the callers' guards: pools' queue record, job's finally; Codex r384 P3)."""
    try:
        for _ in range(4):
            n = getattr(fn, "__name__", None)
            if n and isinstance(n, str):
                return n
            fn = getattr(fn, "func", None) or getattr(fn, "fn", None)
            if fn is None:
                break
    except Exception:
        pass
    return "job"


_PROFILER_RUNS = ("_run", "_essential_run")


def unwrap(fn, args):
    """(fn, args) of the job itself: the in-game runtime profiler (runtimeprofiler.collector.submit) hands the worker
    _run(channel, session, job_id, fn, args, kwargs, ...) or _essential_run(channel, session, config, fn, args,
    kwargs), the job's function and arguments 4th and 5th in both: those, so a job record's kind and key are the
    dispatch's and never hold the profiler's session or job ids (Codex r384 P2). Anything else as it is."""
    try:
        if (getattr(fn, "__module__", None) == "runtimeprofiler" and getattr(fn, "__name__", None) in _PROFILER_RUNS
                and isinstance(args, (tuple, list)) and len(args) >= 5 and callable(args[3])
                and isinstance(args[4], (tuple, list))):
            return args[3], args[4]
    except Exception:
        pass
    return fn, args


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
        _out("wait", dict(fields, kind=kind))
    except Exception:
        pass


_pool = ""


def proc(pool):
    """(a pool worker's start, pools._named_init) the pool this process serves, in its job records."""
    global _pool
    _pool = str(pool)
    emit("proc", pool=_pool)
    _tick_ensure()                  # (tq441: this process's "cpu" samples)


_owner = threading.local()      # .acc: the plan waits (a list of (t0, t1)) of the job this thread works for (job,
                                # carry); .job: that job's key (tq457: plan_read's job)
PLAN_WAIT_MIN_S = 0.05          # s: a plan claim's wait this long or more is a genuine one (xproc.POLL_S: it slept once)


def union_s(spans):
    """The seconds the (t0, t1) spans cover together: overlapping ones (a job's threads waiting at once) counted once."""
    tot = 0.0
    a = b = None
    for s0, s1 in sorted(spans):
        if b is None or s0 > b:
            if b is not None:
                tot += b - a
            a, b = s0, s1
        elif s1 > b:
            b = s1
    if b is not None:
        tot += b - a
    return tot


def carry(fn):
    """(only while ON: runtimeprofiler's thread pools, blockworker.plan_ahead's thread) fn to run on another thread for
    the job this thread works for: that thread's plan waits count for the same job. fn as it is when this thread works
    for none (the server's own process, a thread serving no job: roads ahead)."""
    acc = getattr(_owner, "acc", None)
    if acc is None:
        return fn
    jk = getattr(_owner, "job", None)       # (tq457: the job's key, in its plan_read records)

    def run(*a, **k):
        prev, pjk = getattr(_owner, "acc", None), getattr(_owner, "job", None)
        _owner.acc, _owner.job = acc, jk
        try:
            return fn(*a, **k)
        finally:
            _owner.acc, _owner.job = prev, pjk
    try:
        import functools
        functools.update_wrapper(run, fn)      # (its name for the runtime profiler's job list)
    except Exception:
        pass
    return run


def _plan_wait(t0, t1):
    """(once_wait, a plan claim's: its trace tag, never the lock's path) this thread blocked from t0 to t1 (monotonic
    s) on another planner, kept for the job it works for when PLAN_WAIT_MIN_S or longer (a genuine wait)."""
    acc = getattr(_owner, "acc", None)
    if acc is not None and t1 - t0 >= PLAN_WAIT_MIN_S:
        acc.append((t0, t1))       # (list.append: one call, no lock; read whole at the job's end)


def job(fn, args, kwargs):
    """(pools._call, in the worker) fn(*args, **kwargs) as it is, its run recorded: a "job" line, with its plan waits
    (plan_wait, plan_waits: _plan_wait, carry)."""
    tok = begin()
    out = "ok"
    acc = []
    prev, pjk = getattr(_owner, "acc", None), getattr(_owner, "job", None)
    jf, ja = unwrap(fn, args)
    jk = key(ja)                # (its record's key; tq457: also this thread's job, plan_read's)
    _owner.acc, _owner.job = acc, jk
    try:
        r = fn(*args, **kwargs)
        if r is None:
            out = "none"
        return r
    except BaseException as e:
        out = type(e).__name__
        raise
    finally:
        _owner.acc, _owner.job = prev, pjk
        try:
            spans = list(acc)       # (a thread it started still waiting: its wait not ended, not in)
            pw, npw = round(union_s(spans), 4), len(spans)
        except Exception:
            pw, npw = None, None
        end(tok, "job", pool=_pool, kind=kind_of(jf), key=jk, outcome=out, plan_wait=pw, plan_waits=npw)


def drain_admit():
    """(pools._call, after the job lock is released) tq411's admit.py queued events, when a hook imported it: bounded,
    no flush, never raises (the native enqueue takes the writer's mutex: never under budget.job_lock)."""
    try:
        a = sys.modules.get("admit")
        if a is not None:
            a.drain()
    except Exception:
        pass


def dispatch(pool, slot, fn, args):
    """(SlotPool._run, the parent) a job handed to slot's process: its "dispatch" line; the token for finish()."""
    try:
        f = {"pool": pool, "slot": int(slot), "kind": kind_of(fn), "key": key(args)}
        _ef.jobtrace_emit("dispatch", f)
        return f, time.perf_counter(), set()
    except Exception:
        return None


def slot_pids(slot):
    """A slot's (a one-process RespawningPool's) worker pids as its executor lists them now: read only, no lock taken
    (a dict changed while read gives none this time); nothing of the pool is called or changed."""
    try:
        c = slot._cell
        d = getattr(c.ex, "_processes", None)
        if not isinstance(d, dict):
            d = c.procs
        return [int(p) for p in tuple(d)]
    except Exception:
        return []


def dispatched(tok, slot):
    """(SlotPool._run, right after the submit) the slot's worker pid(s) now, for the finish line: the process the job
    went to (tools/jobtrace_report.py matches the worker's job record by it)."""
    if tok is not None:
        tok[2].update(slot_pids(slot))


def finish(tok, exc_type, slot=None):
    """The dispatch's "finish" line: its outcome, wall and pids (the slot's worker pids after the submit and now: a
    process restarted meanwhile adds its successor)."""
    if tok is None:
        return
    try:
        pids = set(tok[2])
        if slot is not None:
            pids.update(slot_pids(slot))
        f = dict(tok[0], outcome=exc_type.__name__ if exc_type is not None else "ok",
                 wall=round(time.perf_counter() - tok[1], 4), pids=sorted(pids))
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
            try:            # (earthd's own test of a short result, the same three parts; short_parts names them)
                parts = (("e" if res.get("exact_short") else "")
                         + ("c" if res.get("content") and (res["content"][2] or {}).get("complete") is False else "")
                         + ("s" if res.get("skin") and res["skin"][1].get("complete") is False else ""))
                f["short"] = bool(parts)
                f["short_parts"] = parts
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


def plan_begin(key):
    """(grading._Planner._plan_cell, the trace on) a cell's plan window opens on this thread: begin()'s token with
    this thread's run-queue wait so far (_sched; None without /proc), the process's CPU, and the window in _windows
    (the sampler reads its thread; the helper waits count in it: fut_result, ev_wait, locked). The tick thread started
    if it is not (_tick_ensure)."""
    frame, cpu0 = begin()
    try:
        ident, ntid = threading.get_ident(), threading.get_native_id()
        st = _sched(ntid)
        w = _windows.get(ident)
        if w is None:
            _windows[ident] = [ntid, threading.current_thread().name, [cell_name(key)], st]
        else:
            w[2].append(cell_name(key))         # (a window inside a window: the inner cell named while it is open)
        _wbump(ident)
        _tick_ensure()
        return frame, cpu0, st, time.process_time(), ident, ntid
    except Exception:
        return frame, cpu0


def plan_end(tok, key, mine, b, got):
    """(grading._Planner._plan_cell, after its claim's release) a cell planned on this thread: its "plan" record with
    thread CPU, wall and the waits inside it (end); b: its revisit scope (whole when nothing it read was missing).
    A plan_begin token adds: pcpu (the process's CPU s while the window was open, every thread's), ntid (the OS thread
    id, the "cpu" samples' name for it) and, with /proc, rq (s this thread was runnable but waiting for a CPU).
    tq457: sites, the places its faults were said ([file:line, n], the most first, at most SITES_TOP: fault_sites),
    when it had any; sites_rest, the faults at the sites past SITES_TOP (only when there are any)."""
    try:
        whole = b.n == 0 and b.lidar == 0
        short = ""
        if not whole:
            try:
                short = b.why_not()
            except Exception:
                short = "?"
        more = {}
        try:
            d = getattr(b, "jt", None)
            if d:
                top = sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
                more["sites"] = [[k, v] for k, v in top[:SITES_TOP]]
                if len(top) > SITES_TOP:        # (every fault accounted: those at the sites left out, summed)
                    more["sites_rest"] = sum(v for _, v in top[SITES_TOP:])
        except Exception:
            pass
        if len(tok) > 5:
            try:
                more["pcpu"] = round(time.process_time() - tok[3], 4)
                more["ntid"] = tok[5]
                st = _sched(tok[5]) if tok[2] is not None else None
                if st is not None:
                    more["rq"] = round(max(0.0, st[1] - tok[2][1]), 4)
                w = _windows.get(tok[4])
                if w is not None:
                    if w[2]:
                        w[2].pop()
                    if not w[2]:
                        _windows.pop(tok[4], None)
                    _wbump(tok[4])
            except Exception:
                pass
        end(tok, "plan", cell=cell_name(key), mine=bool(mine), ok=got is not None, whole=whole, short=short,
            thread=threading.current_thread().name, **more)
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


_LOCK_DEPTH = 5     # folders looked at: <cache>/plans/<run>/r10/<sig>/z_x_y.npz.lock (plancache),
                    # <cache>/seacarve/v21/<date>/<lakes-hex>/<x>/<y>.npz.lock (Codex r384 P2)


def _lock_kind(lock):
    """A wait's kind from its lock's folders: "w_plans" when one of its 5 nearest folders is "plans" (a plan claim,
    whatever its run, format and signature folders: plancache), else "w_" and the nearest of those 5 named in letters
    only (format numbers, dates, run ids and signatures skipped; home folder names never), at most 24 characters;
    "w_lock" when there is none."""
    try:
        home = _home_parts()
        near = str(lock).replace("\\", "/").split("/")[:-1][-_LOCK_DEPTH:]
        if any(d.lower() == "plans" for d in near):
            return "w_plans"
        for d in reversed(near):
            if d and d.lower() not in home and all(c.isascii() and (c.isalpha() or c in "_-") for c in d):
                return "w_" + d.lower().replace("-", "_")[:22]
    except Exception:
        pass
    return "w_lock"


_salt = b""


def lock_dir_id(lock):
    """A lock's folder as a 12-hex id keyed by this run's secret salt (BNGE_JOBTRACE_RUN's part after ":", never
    written): the analysis tells two folders' same-named locks apart (another version's plan of the same cell) without
    the folder's path in the trace, and ids from another run do not match. None when it cannot be made."""
    try:
        import hashlib
        d = os.path.normcase(os.path.dirname(os.path.abspath(str(lock))))
        return hashlib.blake2s(d.encode("utf-8", "surrogatepass"), key=_salt, digest_size=6).hexdigest()
    except Exception:
        return None


def once_wait(wait_fn, lock, *a, trace=None):
    """(xproc.once, past its first look) wait_fn(lock, *a) as it is, timed: a "wait" record with the lock's file name,
    its folder's kind and the outcome: came (another process's result), mine (this process took the claim: the
    holder; the analysis joins its later "plan" record by cell), local (built here without the lock), or the
    exception's name. The lock file itself is never opened here (on Windows a reader blocks its holder's release).
    trace "plan" (plancache.claim): also the job's plan wait (_plan_wait), up to the start of the look that gave the
    result or followed the lock's taking (a[0] is ready: wrapped to note when it starts, called as it is), and only
    once it waited for another holder (a[3] is on_wait, called by xproc only after a take failed: wrapped to note it;
    a lock taken at the first try, however slowly, is no wait)."""
    t0 = time.monotonic()
    out = "?"
    ident = prev = None
    try:                    # (tq441: this thread in that wait while it runs, for the samples)
        ident = threading.get_ident()
        prev = _waiting.get(ident)
        _wset(ident, _lock_kind(lock))
    except Exception:
        pass
    look = [None]           # (monotonic s the last look began)
    held = [False]          # (another holder was waited for: on_wait called)
    if trace == "plan" and len(a) > 3 and callable(a[0]):
        ready, on_wait = a[0], a[3]

        def looked():
            look[0] = time.monotonic()
            return ready()

        def waiting():
            held[0] = True
            if on_wait is not None:
                on_wait()
        a = (looked,) + a[1:3] + (waiting,) + a[4:]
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
            t1 = time.monotonic()
            if ident is not None:
                _wset(ident, prev)
            lk = _lock_kind(lock)
            wait(lk, t1 - t0, lock=os.path.basename(str(lock)), ld=lock_dir_id(lock),
                 cls=wait_kind(str(lock)), rank=str(a[2]) if len(a) > 2 else None,
                 outcome=out)     # (a: ready, wait_s, kind, ...)
            if trace == "plan" and held[0]:
                # (came / mine: the last look was the result's read or the one right after taking the lock: not a
                # wait for another planner. local: a wait given up, to its end)
                tb = look[0]
                _plan_wait(t0, tb if out in ("came", "mine") and tb is not None and t0 <= tb <= t1 else t1)
        except Exception:
            pass


def digest(obj, vfs_prefix=None, out_dir=None):
    """(hex, id, files) of a result (its "stages" and "time" left out), or None."""
    try:
        return _ef.jobtrace_digest(obj, ["stages", "time"], vfs_prefix, out_dir)
    except Exception:
        return None


def _net_kind(host):
    return "net_" + "".join(c if c.isalnum() else "_" for c in host.lower())[:20]


def net(get, url, kind, *a):
    """get(url, kind, *a) timed: a "net" record with its host and a net:<host> wait in this thread's frames. The
    request's own result or exception, unchanged. While it runs this thread is in that wait (_waiting: the samples'
    count of threads in requests)."""
    t0 = time.perf_counter()
    ok, status, size = False, None, None
    ident = prev = host = None
    try:
        host = _ef.jobtrace_host(url)
        ident = threading.get_ident()
        prev = _waiting.get(ident)
        _wset(ident, _net_kind(host))
    except Exception:
        pass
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
            if ident is not None:
                _wset(ident, prev)
            if host is None:
                host = _ef.jobtrace_host(url)
            _ef.jobtrace_wait(_net_kind(host), s)
            _out("net", {"host": host, "kind": kind, "s": round(s, 4), "ok": ok,
                         "status": status if isinstance(status, (int, str)) else None, "bytes": size})
        except Exception:
            pass


# ---- lidar cells by outcome (slice 2): one "lidar" record per cell roadz.RoadZ.lines resolves, its reasons noted on
# this thread by the code it passes through (lz_note), written at its exit (lz_end). Nothing here changes a decision.

_lz = threading.local()
_lz_bad = {}                    # (what, version key, bx, by) -> the last refusal of that block's download (lz_block)
LZ_BAD_MAX = 4096


class LzSink:
    """(roadz gap_answers, tracing on) its cell threads' records ("lidar", and the "net", "wait" and "lzblock" records
    made on them: _out): put() only appends, open or closed, so a cell thread never calls the writer while its cell's
    work runs (its answer, a block's save, a shared download's release: others wait on those; Codex r384 P1 #2,
    rounds 2 to 4). The parent, past its joins, decisions and late_cells, close()s it and writes what is held; what a
    thread holds after that it writes itself at the very end of lz_run, its fn returned (ended()). No lock: a put() is
    one deque append (atomic), so nothing the trace or the parent holds delays a cell thread, keeps it alive past the
    join's deadline or changes what is_alive() sees there (ended() of a thread ending before close() reads the flag
    only). Each record is written once: the drains pop (atomic), and a thread's last append is either before close()
    lowered the flag (close()'s drain writes it) or seen by its ended() with the flag down (its own drain writes it).
    At most HELD_MAX held; past it, lost (counted)."""

    HELD_MAX = 8192

    def __init__(self):
        self._held = collections.deque()
        self._open = True
        self.lost = 0

    def put(self, ev, f):
        if len(self._held) >= self.HELD_MAX:
            self.lost += 1          # (approximate under races: a count for the join's record, nothing waits on it)
        else:
            self._held.append((ev, f))

    def close(self):
        self._open = False
        self._drain()

    def ended(self):
        """(lz_run, its fn returned: nothing of the cell's work left) what close() did not write: written here."""
        if not self._open:
            self._drain()

    def _drain(self):
        while True:
            try:
                ev, f = self._held.popleft()
            except IndexError:
                return
            emit(ev, **f)


def _out(ev, f):
    """A record made on this thread: into its gap_answers sink when it is a cell thread (lz_run), else written."""
    sink = getattr(_lz, "sink", None)
    if sink is not None:
        sink.put(ev, f)
    else:
        emit(ev, **f)


def lz_run(sink, fn, key):
    """(a gap_answers cell thread's target) fn(key) with this thread's records going to sink (appended only); once fn
    has returned (its answer published, its claims released), what the parent's close() left (the sink closed while
    it ran) written here. The thread-local dies with the thread; the parent's inline reads keep none (their records
    are written at once)."""
    _lz.sink = sink
    try:
        fn(key)
    finally:
        sink.ended()


def lz_begin(key):
    """(roadz.lines, a lidar cell not in its memory) this thread's cell record begins."""
    try:
        _lz.d = {"key": key, "t": time.perf_counter()}
    except Exception:
        pass


def lz_note(**kw):
    """A reason for the cell this thread is resolving (none open: nothing)."""
    try:
        d = getattr(_lz, "d", None)
        if d is not None:
            d.update(kw)
    except Exception:
        pass


def lz_fault(e):
    """A cell read's exception as its record names it: gaps_absent (the .gaps.json companion missing), kept_refused
    (a kept CDN cell refused: lidarz.kept_ok), else the exception's name."""
    try:
        if isinstance(e, FileNotFoundError) and str(getattr(e, "filename", "") or "").endswith(".gaps.json"):
            return "gaps_absent"
        d = getattr(_lz, "d", None)
        if isinstance(e, ValueError) and d is not None and d.get("kept") not in (None, "kept"):
            return "kept_refused"
        return type(e).__name__
    except Exception:
        return "?"


def lz_end(src, key, outcome=None, got=None, cdn_only=False, err=None):
    """(roadz.lines, each exit past lz_begin) the cell's "lidar" record. outcome None: from the notes (the source the
    read path named, else the kept file's kind)."""
    try:
        d = getattr(_lz, "d", None)
        _lz.d = None
        if d is None or src != "lidar" or d.get("key") != key:
            return
        if outcome is None:
            outcome = d.get("src") or ("kept" if d.get("kept") == "kept" else "cip" if d.get("cip") else "disk")
        f = dict(cell=cell_name(key), outcome=outcome, cdn=d.get("cdn"), kept=d.get("kept"),
                 disk=d.get("disk"), err=err, cip=bool(d.get("cip")),
                 short=bool(getattr(got, "short", False)), cdn_only=bool(cdn_only),
                 s=round(time.perf_counter() - d["t"], 4))
        _out("lidar", f)
    except Exception:
        pass


def lz_block(what, vk, bx, by, e, n=None, secs=None):
    """(decisions.Store._fetch) a product block's download: its "lzblock" record, and a refusal kept for the cells
    that then find no block (lz_block_why). e: the exception that refused it, None when it was taken."""
    try:
        if e is None:
            out = "fetched"
        elif not isinstance(e, ValueError):
            out = "unavailable"
        else:
            m = str(e)
            out = ("refused_size" if m.endswith(" bytes") else "refused_hash" if "not the file its name holds" in m
                   else "refused_signature")    # (dec_verify_block: the signature, or a block it cannot read)
        k = (str(what), str(vk), int(bx), int(by))
        if e is None:
            _lz_bad.pop(k, None)
        else:
            if len(_lz_bad) >= LZ_BAD_MAX:
                _lz_bad.clear()
            _lz_bad[k] = out
        _out("lzblock", dict(what=str(what), bx=int(bx), by=int(by), outcome=out, bytes=n,
                             s=round(float(secs), 4) if secs is not None else None))
    except Exception:
        pass


def lz_block_why(what, vk, bx, by):
    """Why a cell found no block: its last download's refusal (block_unavailable, block_refused_*), else
    block_absent (not in the manifest, no manifest, not on disk, or another thread's download not yet in)."""
    try:
        got = _lz_bad.get((str(what), str(vk), int(bx), int(by)))
        return "block_" + got if got else "block_absent"
    except Exception:
        return "block_absent"


def late_cells(threads):
    """(roadz lidar_join, after the decisions) (n, cells): the read threads still running once the join's decisions
    were made, one scan for both (cells "z_x_y", at most 32 named). A thread's own args, the cell key last in both
    forms (target(key), lz_run(sink, fn, key)): read, never changed; a thread ended meanwhile has none."""
    n, out = 0, []
    try:
        for t in threads:
            if t.is_alive():
                n += 1
                a = getattr(t, "_args", None)
                if a and len(out) < 32:
                    out.append(cell_name(a[-1]))
    except Exception:
        pass
    return n, out


# ---- the main process's memory census (slice 2): a "mem" record every CENSUS_S from its own daemon thread, started
# by earthd's main only when the trace is on. Reads only: /proc/self/status, the interpreter's counters, lengths of the
# plan store's dicts, memwatch's last check (a copy of its state dict, no lock taken). No walk of all objects (gc's
# get_objects holds the interpreter for the whole walk), no heap walk, no query: nothing it does waits on planning.

CENSUS_S = 30.0
_STATUS_KEYS = {b"VmRSS": "rss_mb", b"RssAnon": "anon_mb", b"RssFile": "file_mb", b"RssShmem": "shmem_mb",
                b"VmSwap": "swap_mb", b"VmHWM": "hwm_mb"}


def _status_mb():
    out = {}
    try:
        with open("/proc/self/status", "rb") as f:
            for line in f:
                k, _, v = line.partition(b":")
                name = _STATUS_KEYS.get(k)
                if name:
                    out[name] = round(int(v.split()[0]) / 1024.0, 1)
                elif k == b"Threads":
                    out["threads"] = int(v.split()[0])
    except Exception:
        pass
    if not out:
        try:
            budget = sys.modules.get("budget")
            win = budget._win_memory() if budget is not None else None
            if win:
                out["rss_mb"], out["private_mb"] = round(win[0] / 2 ** 20, 1), round(win[1] / 2 ** 20, 1)
        except Exception:
            pass
    return out


def census(server=None):
    """One "mem" record (fields: the module docstring). Never raises."""
    try:
        import gc
        f = _status_mb()
        f["py_threads"] = threading.active_count()
        f["py_blocks"] = sys.getallocatedblocks()
        f["gc"] = list(gc.get_count())
        f["gc_runs"] = sum(int(s.get("collections", 0)) for s in gc.get_stats())
        ps = getattr(server, "plan_store", None)
        planners = getattr(ps, "planners", None)
        if planners is not None:
            try:
                pl = list(planners.values())        # (one C-level copy: no Python code runs between its steps)
                f["plan_planners"] = len(pl)
                f["plan_cells"] = sum(len(getattr(p, "cells", ()) or ()) for p in pl)
                f["plan_short"] = sum(len(getattr(p, "short", ()) or ()) for p in pl)
            except Exception:
                pass
        mw = sys.modules.get("memwatch")
        st = dict(getattr(mw, "_state", None) or {}) if mw is not None else {}
        if st:
            f["server_mb"] = st.get("total")
            f["processes"] = st.get("processes")
            f["limit_mb"] = st.get("limit")
        on, written, dropped = _ef.jobtrace_stats()
        f["trace_bytes"], f["trace_dropped"] = int(written), int(dropped)
        f["duckdb"] = "duckdb" in sys.modules
        _ef.jobtrace_emit("mem", f)
        return bool(on)
    except Exception:
        return True


def census_start(server, every=None):
    """(earthd main, the server's own process; the trace on) the census, on the process's tick thread (_tick_loop: one
    thread for it and the "cpu" samples): a record at its start (the tick after this call: within SAMPLE_S) and every
    CENSUS_S after (none on the caller's thread)."""
    if not ON:
        return None
    try:
        import weakref
        try:
            ref = weakref.ref(server)
        except TypeError:
            ref = (lambda s: (lambda: s))(server)
        _tick["census"] = (ref, float(every or CENSUS_S))
        return _tick_ensure()
    except Exception:
        return None


# ---- tq441: what a plan window's thread does with its wall (~/bnge-aiops/handoffs/tq420/T1A-holder-wall.md: a plan
# holder's 49-65 s wall had 7-12 s of its own CPU and 8-10 s of recorded waits; the rest in no recorded state, in a
# process of 28 threads). The trace on only (the hooks: plan_begin, fut_result, ev_wait, locked, behind jobtrace.ON at
# each call):
#   cpu     (every traced process, every SAMPLE_S, its tick thread) dt (s since the last sample), pcpu (the process's
#           CPU s in dt: time.process_time, every thread's), threads (live Python threads), waiting ({kind: n} of the
#           threads in a recorded wait now: net_<host>, w_*, and the plan windows' f_ / e_ / l_ waits below), run (the
#           machine's runnable tasks now: /proc/loadavg; Linux), plans ([ntid, cell, cpu, rq, wait, thread] of each
#           thread with an open plan window, at most TRACK_MAX, plans_more the rest: cpu and rq its CPU s and run-queue
#           wait s since the last sample or its window's start, from /proc/self/task/<ntid>/schedstat (None without
#           /proc: Windows, macOS); wait the recorded wait it is in now, None when in none; tq449: an entry in none
#           adds top, at, wchan: _where), helpers ({pool prefix: CPU s since the last sample} of the process's pool
#           threads, Linux: _Sampler._helpers), helpers_more (pool threads past HELPER_MAX, not read), pool (tq469:
#           [[prefix, file.py:func, wchan, n]] of the POOL_PREFIXES pools' threads now: _Sampler._pools), pool_other
#   plan    + pcpu, ntid, rq (plan_end)
#   wait    kind f_<what> (a helper's future), e_<what> (another thread's in-flight fetch: its Event), l_<what> (a
#           thread lock another thread holds), s, cls "helper": made only on a plan window's thread, only when it
#           blocked (a done future, a set event, a free lock: none), a record when BLOCK_REC_S or longer, always summed
#           into its frames' waits
# Interval: SAMPLE_S = 1 s: the waits being attributed last seconds to tens of seconds (a 50 s wall) and the sample
# costs ~0.18 ms of one thread's CPU (30 threads, 16 tracked: handoffs/tq441/impl.md): 1 s resolves a 2 s stall
# at <0.02% of a core. Reads only: no lock shared with planning (the registries are dicts a thread changes for
# itself, read with one C-level copy), one /proc read per tracked thread per sample, nothing of the GIL measured.

SAMPLE_S = 1.0
TRACK_MAX = 16                  # plan-window threads read a sample (a process plans on at most a handful)
HELPER_MAX = 128                # (tq449) pool threads whose CPU is read a sample (_Sampler._helpers)
HELPER_PREFIXES = 32            # (tq449) pool name prefixes in a sample's "helpers" (the rest summed as "other_")
# (tq469) the pools whose threads' top frames a sample writes ("pool": _Sampler._pools), by their ThreadPoolExecutor
# thread_name_prefix: a thread is read only when its name is one of these, "_", digits (no other name ever written)
POOL_PREFIXES = ("mapdata-layer", "gradesep-cells", "dem-fetch", "base-urgent", "far", "bdtopo", "sea-plan",
                 "mapdata-warm", "osmtags")
POOL_MAX = 128                  # (tq469) pool threads read a sample (the rest counted in "pool_other")
POOL_KEYS = 32                  # (tq469) distinct (prefix, frame, wchan) a sample (the rest counted in "pool_other"):
                                # the native writer keeps 32 items of a list (earthfast jobtrace.rs MAX_LIST)
POOL_LABEL_MAX = 96             # (tq469) characters of a pool label: the native writer clips a string past its STR_MAX,
                                # 96 (two labels clipped there would read as one): a longer label is "other"
BLOCK_REC_S = 0.01             # s: a helper wait this long or more gets its own "wait" record (all sum into frames)
_LINUX = sys.platform.startswith("linux")
_windows = {}                   # get_ident() -> [ntid, thread name, [cells open, innermost last], sched at open]
_waiting = {}                   # threading.get_ident() -> the recorded wait it is in now (kind)
_wseq = {}                      # threading.get_ident() -> its recorded waits' entries and exits so far (_wset: the
                                # sampler's same-state test, a wait begun and ended between two reads seen too)
_tick = {"pid": None, "thread": None, "census": None}
_tick_lock = threading.Lock()   # (taken only to start the tick thread: never by a plan's work)


def _wset(ident, kind):
    """Thread ident's recorded wait now kind (None: none), its _wseq count up by one (only that thread writes its
    entries: no lock). Out of every wait with no plan window open: its _wseq entry dropped instead (only a plan
    window's thread is sampled; a new window is another list, so its count starting over is never taken for the old
    one's: Codex trace3 P2, short-lived fetch threads never grow it)."""
    if kind is None:
        _waiting.pop(ident, None)
        if ident not in _windows:
            _wseq.pop(ident, None)
            return
    else:
        _waiting[ident] = kind
    _wseq[ident] = _wseq.get(ident, 0) + 1


def _wbump(ident):
    """(plan_begin / plan_end) thread ident's plan window opened or closed: its _wseq count up by one (the sampler's
    same-state test sees an inner window opened and closed between two samples, Codex trace3 P2); dropped when it is
    now in no window and no wait (_wset)."""
    if ident not in _windows and ident not in _waiting:
        _wseq.pop(ident, None)
    else:
        _wseq[ident] = _wseq.get(ident, 0) + 1


def _sched(ntid):
    """(cpu s, run-queue wait s) of OS thread ntid of this process: /proc/self/task/<ntid>/schedstat's first two
    numbers (ns). None without /proc or once the thread is gone."""
    if not _LINUX:
        return None
    try:
        with open(f"/proc/self/task/{int(ntid)}/schedstat", "rb") as f:
            a = f.read(128).split()
        return int(a[0]) / 1e9, int(a[1]) / 1e9
    except Exception:
        return None


def _runnable():
    """The machine's runnable tasks now (/proc/loadavg's 4th field's numerator), or None."""
    if not _LINUX:
        return None
    try:
        with open("/proc/loadavg", "rb") as f:
            return int(f.read(128).split()[3].split(b"/")[0])
    except Exception:
        return None


class _Sampler:
    """The tick thread's state: each sample's deltas from the last."""

    def __init__(self):
        self.t, self.pc = time.monotonic(), time.process_time()
        self.tr_prev = {}       # ntid -> (cpu s, rq s, its window's entry)
        self.hp_prev = None     # (tq449) ntid -> cpu s of the pool threads read last sample (None: not yet read)

    def sample(self):
        """One "cpu" record (fields: above); its fields returned. Never raises."""
        f = {}
        try:
            t, pc = time.monotonic(), time.process_time()
            f = {"dt": round(t - self.t, 4), "pcpu": round(pc - self.pc, 4), "threads": threading.active_count()}
            self.t, self.pc = t, pc
            waits = list(_waiting.values())         # (one C-level copy each: no Python code between its steps)
            wins = list(_windows.items())
            if waits:
                c = {}
                for k in waits:
                    c[k] = c.get(k, 0) + 1
                f["waiting"] = c
            run = _runnable()
            if run is not None:
                f["run"] = run
            last, plans = {}, []
            frames = None
            track = wins[:TRACK_MAX]
            # (each thread's wait state and its count of waits begun / ended read before the frames' snapshot, and
            # again after its wchan: a sample reads them, its frame and its wchan in one consistent pass)
            seq0 = [(_wseq.get(ident, 0), _waiting.get(ident)) for ident, _ in track]
            for (ident, w), (q0, k0) in zip(track, seq0):
                ntid, name, cells, base = w[0], w[1], w[2], w[3]
                st = _sched(ntid)
                if not cells or _windows.get(ident) is not w:
                    continue        # (its window closed while it was read)
                try:
                    cell = cells[-1]
                except IndexError:
                    continue
                sig = (len(cells), cell)    # (its window's state: a window opened or closed inside it changes it)
                prev = self.tr_prev.get(ntid)
                cpu = rq = None
                if st is not None:
                    ref = prev[:2] if prev is not None and prev[2] is w and prev[0] is not None else base
                    if ref is not None:
                        cpu, rq = round(max(0.0, st[0] - ref[0]), 4), round(max(0.0, st[1] - ref[1]), 4)
                e = [ntid, cell, cpu, rq, k0, name]
                q1 = q0
                if k0 is None:          # (tq449: in no recorded wait: where it is, top, at, wchan; _where)
                    if frames is None:
                        frames = _frames()
                    e.extend(_where(frames.get(ident), ntid))
                    q1 = _wseq.get(ident, 0)
                    if q1 != q0:        # (a wait began or ended while it was read: where it was, not known)
                        e[6:9] = [None, None, None]
                    # steady: the same state at the last sample and at this one (no recorded wait began or ended
                    # between them and no plan window opened or closed inside it: the same _wseq count, _wbump; the
                    # same plan window): only then is the interval's rest its sleep where it is now; else a
                    # "transition" (the report charges it to no frame)
                    e.append(1 if (q1 == q0 and prev is not None and prev[2] is w and prev[3] == q0
                                   and prev[4] == sig) else 0)
                # (kept: q0, the count read before this sample's CPU counters, not q1: a wait begun or ended after
                # those counters were read leaves the next sample's count different, its interval a transition, as
                # its CPU delta spans that change; Codex trace3 P2)
                last[ntid] = (st[0] if st is not None else None, st[1] if st is not None else None, w, q0, sig)
                plans.append(e)
            self.tr_prev = last
            if plans:
                f["plans"] = plans
            if len(wins) > TRACK_MAX:
                f["plans_more"] = len(wins) - TRACK_MAX
            self._helpers(f)
            self._pools(f, frames)
            frames = None
            emit("cpu", **f)
        except Exception:
            pass
        return f

    def _helpers(self, f):
        """(tq449, Linux) the CPU s since the last sample of this process's pool threads (named <prefix>_<n>, as
        thread pools name theirs) by prefix: f["helpers"] {prefix: s}, at most HELPER_PREFIXES of them (the rest
        "~other"); HELPER_MAX threads read a sample (f["helpers_more"]: the threads past it). The first sample only
        notes each thread's CPU; later a thread not seen before counts its whole CPU (it started since). The prefixes
        as the native writer keeps a map's keys (_plain_key: "gradesep-cells" as "gradesep_cells"), the rest as
        "other_"."""
        if not _LINUX:
            return
        try:
            first = self.hp_prev is None
            prev = self.hp_prev or {}
            now, out, more = {}, {}, 0
            for t in threading.enumerate():         # (a copy of the registry: no lock held while the files are read)
                p, sep, num = (t.name or "").rpartition("_")
                if not sep or not p or not num.isdigit():
                    continue
                if len(now) >= HELPER_MAX:
                    more += 1
                    continue
                ntid = t.native_id
                st = _sched(ntid) if ntid is not None else None
                if st is None:
                    continue
                now[ntid] = st[0]
                if not first:
                    p = _plain_key(p)
                    if p not in out and len(out) >= HELPER_PREFIXES:
                        p = "other_"
                    out[p] = out.get(p, 0.0) + max(0.0, st[0] - prev.get(ntid, 0.0))
            self.hp_prev = now
            if out:
                f["helpers"] = {k: round(v, 4) for k, v in out.items()}
            if more:
                f["helpers_more"] = more
        except Exception:
            pass

    def _pools(self, f, frames):
        """(tq469) where the threads of the pools in POOL_PREFIXES are now: f["pool"] [[prefix, top, wchan, n], ...]
        (n of those threads at that top frame in that kernel wait this sample; prefix as in "helpers", _plain_key; top
        "file.py:func", _pool_frame; each at most POOL_LABEL_MAX characters), at most POOL_KEYS entries,
        f["pool_other"] the threads past them. Only a thread named <prefix>_<n> (ASCII digits) with prefix one of
        POOL_PREFIXES is read; no other thread's name is ever written. The frames
        are the sample's own snapshot (taken here only when the plan threads took none), POOL_MAX threads a sample."""
        try:
            c, other, seen = {}, 0, 0
            for t in threading.enumerate():
                p, sep, num = (t.name or "").rpartition("_")
                if not sep or p not in POOL_PREFIXES or not _DIGITS.fullmatch(num):
                    continue
                if seen >= POOL_MAX:
                    other += 1
                    continue
                seen += 1
                if frames is None:
                    frames = _frames()
                ntid = t.native_id
                k = (_plain_key(p), _pool_frame(frames.get(t.ident)), _pool_wchan(ntid) if ntid is not None else None)
                if k not in c and len(c) >= POOL_KEYS:
                    other += 1
                    continue
                c[k] = c.get(k, 0) + 1
            if c:
                f["pool"] = [[k[0], k[1], k[2], n] for k, n in c.items()]
            if other:
                f["pool_other"] = other
        except Exception:
            pass


_POOL_SAFE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}|<(?:lambda|module|listcomp|dictcomp|setcomp|genexpr)>")
_POOL_FILE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\.py")
_POOL_ADDR = re.compile(r"0[xX][0-9a-fA-F]|[0-9]{4,}")
_WCHAN_SAFE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")   # (a plain kernel symbol: no dot, no leading digit)
_DIGITS = re.compile(r"[0-9]+")             # (ASCII only: str.isdigit takes "²")
# (compiled at import, with the trace off too: four small patterns, never used then)


def _pool_frame(fr):
    """(tq469) a pool thread's top frame as "file.py:func" (_frame_name's, its line left out), "other" when either
    part is not a plain name (a pseudo-file, odd characters) or looks like an address or a number (0x..., 4+ digits);
    None when no frame."""
    if fr is None:
        return None
    try:
        parts = _frame_name(fr).split(":")
        if len(parts) != 3:
            return "other"
        base, fn = parts[0], parts[2]
        if (not _POOL_FILE.fullmatch(base) or not _POOL_SAFE.fullmatch(fn) or _POOL_ADDR.search(base)
                or _POOL_ADDR.search(fn)):
            return "other"
        out = f"{base}:{fn}"
        return out if len(out) <= POOL_LABEL_MAX else "other"
    except Exception:
        return "other"


def _pool_wchan(ntid):
    """_wchan, "other" when not a plain kernel symbol name (a dotted, address-like or numeric part; "0", running,
    kept)."""
    w = _wchan(ntid)
    if w is None or w == "0":
        return w
    return w if _WCHAN_SAFE.fullmatch(w) and not _POOL_ADDR.search(w) else "other"


def _plain_key(name):
    """name as a key the native writer keeps in a map (earthfast jobtrace.rs plain_name: 1-24 of a-z 0-9 _; any other
    key is left out): lower case, every other character "_", at most 24 characters ("_" when nothing is left)."""
    k = "".join(c if ("a" <= c <= "z" or "0" <= c <= "9") else "_" for c in str(name).lower())[:24]
    return k or "_"


def _writer_on():
    try:
        return bool(_ef.jobtrace_stats()[0])
    except Exception:
        return True


def _tick_loop():
    """The process's tick thread: a "cpu" sample every SAMPLE_S, the census (census_start's) every its interval; ends
    once the writer is off (its cap reached)."""
    s = _Sampler()
    due = 0.0
    ms_due = time.monotonic() + MS_FIRST_S
    while True:
        try:
            if time.monotonic() >= ms_due:
                ms_due = time.monotonic() + MS_EVERY_S
                mapstats("sample")
            c = _tick["census"]
            if c is not None and time.monotonic() >= due:
                due = time.monotonic() + c[1]
                if not census(c[0]()):
                    return
            s.sample()
            if not _writer_on():
                return
        except Exception:
            pass
        time.sleep(SAMPLE_S)


def _tick_ensure():
    """(the trace on: a pool worker's proc, a plan window's start, the census) this process's tick thread, started
    once (again in a forked child: its pid). Never raises: None when it could not start."""
    try:
        if _tick["pid"] == os.getpid():
            return _tick["thread"]
        with _tick_lock:
            if _tick["pid"] != os.getpid():
                t = threading.Thread(target=_tick_loop, name="jobtrace-tick", daemon=True)
                t.start()
                _tick["thread"], _tick["pid"] = t, os.getpid()
            return _tick["thread"]
    except Exception:
        return None


def _blocked(ident, kind, prev, t0):
    """A plan window's helper wait ended: this thread's state back to prev, the wait in its frames, its record when
    BLOCK_REC_S or longer."""
    try:
        _wset(ident, prev)
        s = time.perf_counter() - t0
        _ef.jobtrace_wait(kind, s)
        if s >= BLOCK_REC_S:
            _out("wait", {"kind": kind, "s": round(s, 4), "cls": "helper"})
    except Exception:
        pass


def _into(kind):
    """(a helper wait about to block) (ident, prev state, t0) with this thread marked in kind; None when this thread
    has no plan window open (nothing recorded)."""
    try:
        ident = threading.get_ident()
        if ident not in _windows:
            return None
        prev = _waiting.get(ident)
        _wset(ident, kind)
        return ident, prev, time.perf_counter()
    except Exception:
        return None


def fut_result(kind, fut, *a, **k):
    """(the trace on) fut.result(*a, **k) as it is (its value, its exception, its timeout); a plan window's thread
    blocked on it: an f_ wait (kind). A done future: no wait."""
    try:
        w = None if fut.done() else _into(kind)
    except Exception:
        w = None
    if w is None:
        return fut.result(*a, **k)
    try:
        return fut.result(*a, **k)
    finally:
        _blocked(w[0], kind, w[1], w[2])


def ev_wait(kind, ev, *a):
    """(the trace on) ev.wait(*a) as it is (its True / False); a plan window's thread blocked on it: an e_ wait (kind).
    A set event: no wait."""
    try:
        w = None if ev.is_set() else _into(kind)
    except Exception:
        w = None
    if w is None:
        return ev.wait(*a)
    try:
        return ev.wait(*a)
    finally:
        _blocked(w[0], kind, w[1], w[2])


class locked:
    """(the trace on) `with jobtrace.locked(kind, lk):` as `with lk:` (acquire, release at the end); a plan window's
    thread that found lk held and blocked on it: an l_ wait (kind). Taken at once: no wait."""

    __slots__ = ("kind", "lk")

    def __init__(self, kind, lk):
        self.kind, self.lk = kind, lk

    def __enter__(self):
        if self.lk.acquire(False):
            return True
        w = _into(self.kind)
        if w is None:
            return self.lk.acquire()
        got = False
        try:
            got = self.lk.acquire()
        finally:
            try:
                _blocked(w[0], self.kind, w[1], w[2])
            except BaseException:
                if got:             # (an interrupt in the bookkeeping: the lock let go, as `with lk:` holds none)
                    self.lk.release()
                raise
        return got

    def __exit__(self, *exc):
        self.lk.release()
        return False


# ---- tq449 slice 2 / tq457 (~/bnge-aiops/handoffs/tq449/sleep-classification.md, tq435/short-plan-fix-plan.md (c)):
# where a plan thread is while in no recorded wait (the sampler: _where), every pool future's wait named (bound_wait,
# revisit.bind), the places a plan's faults were said (fault_sites, plan_end's sites), short plans' readers
# (plan_read), stand-in layers (standin), memory sheds (shed), roadz's IGN WFS requests (wfs_get, net_try) and the
# stack dumps past faulthandler's 100 threads (stacks_more). Each called behind `jobtrace.ON` at its call site; none
# changes what it wraps or counts.

SITES_MAX = 32                  # distinct fault sites a Build keeps (the rest counted as "~other")
SITES_TOP = 8                   # sites in a plan record (the most first)
STACK_DEPTH = 40                # frames a stack of stacks_more holds (the innermost)
STACKS_MAX = 400                # threads stacks_more adds past faulthandler's cap
WHERE_DEPTH = 64                # frames _where walks for the first of the server's own
STACKS_S = 1.0                  # s stacks_more walks at most (past it: what it has, and a line saying it stopped)
STACKS_CHARS = 256 * 1024       # characters stacks_more writes at most
_HERE = None                    # (the server's folder: set at the first _own, made only with the trace on)


def _frames(keep_own=False):
    """Every thread's top frame (this one's too with keep_own): sys._current_frames() holds the caller's own frame, and
    a caller that keeps the dict in a local (the sampler, stacks_more) made a reference cycle with it (dict ->
    _frames' frame -> f_back -> the caller's frame -> dict), so other threads' frames (and what they hold: a queue
    feeder's memoryview over a BytesIO) stayed alive until the cycle collector ran, anywhere (D1c run 1: a swallowed
    BufferError in a BytesIO's finalizer; tq456). The sampler (its own tick thread, never a sampled one) drops its own
    entry; stacks_more keeps it (the dumping thread may be one faulthandler's 100-thread cap left out) and clears its
    dict when done."""
    try:
        d = sys._current_frames()
        if not keep_own:
            d.pop(threading.get_ident(), None)
        return d
    except Exception:
        return {}


def _frame_name(fr):
    try:
        return f"{os.path.basename(fr.f_code.co_filename)}:{fr.f_lineno}:{fr.f_code.co_name}"
    except Exception:
        return "?"


def _wchan(ntid):
    """(Linux) the kernel function OS thread ntid of this process sleeps in (/proc/self/task/<ntid>/wchan; "0":
    running or not shown), or None."""
    if not _LINUX:
        return None
    try:
        with open(f"/proc/self/task/{int(ntid)}/wchan", "rb") as f:
            return f.read(64).decode("ascii", "replace").strip() or None
    except Exception:
        return None


_own_files = None                # (path -> _own's answer: made at the first _own, only with the trace on)


def _here():
    global _HERE
    if _HERE is None:
        _HERE = os.path.dirname(os.path.abspath(__file__))
    return _HERE


def _own(path):
    """Is source file path in the server's own folder (memoized, at most 4096 names)?"""
    global _own_files
    if _own_files is None:
        _own_files = {}
    got = _own_files.get(path)
    if got is None:
        got = os.path.dirname(os.path.abspath(path)) == _here()
        if len(_own_files) < 4096:
            _own_files[path] = got
    return got


def _where(fr, ntid):
    """[top, at, wchan] of a thread in no recorded wait: top its innermost frame (file:line:func: plain Python while
    asleep is a GIL or lock wait, threading.py a Condition's), at the innermost frame in the server's own folder (the
    call site; None when none in WHERE_DEPTH), wchan its kernel wait (_wchan). Reads only."""
    top = at = None
    try:
        if fr is not None:
            top = _frame_name(fr)
            f, n = fr, 0
            while f is not None and n < WHERE_DEPTH:
                if _own(f.f_code.co_filename):
                    at = _frame_name(f)
                    break
                f, n = f.f_back, n + 1
    except Exception:
        pass
    return [top, at, _wchan(ntid)]


def fut_kind(fn):
    """(revisit.task, the trace on) a pool future's wait kind: "f_" and its function's name (kind_of) in letters,
    digits and "_" only, at most 24 characters ("f_lambda" for a lambda)."""
    try:
        n = "".join(c if c.isalnum() or c == "_" else "_" for c in kind_of(fn)).strip("_")
        return ("f_" + (n or "job"))[:24]
    except Exception:
        return "f_job"


class _Sites(dict):
    """A pool task's fault sites (revisit._Task.jt: file:line -> faults, _site_add) with its wait's kind (fut_kind)."""
    __slots__ = ("kind",)


def task_sites(fn):
    """(revisit.task, the trace on) a pool task's jt: no sites yet, kind its future's wait (fut_kind(fn))."""
    s = _Sites()
    s.kind = fut_kind(fn)
    return s


def bound_wait(kind, fut, call, timeout):
    """(revisit.bind's res / exc, the trace on) call(timeout) as it is (fut's own result / exception: its value, its
    exception, its timeout); a plan window's thread blocked on fut: an f_ wait (kind). A done future, or a thread
    already in a recorded wait (an outer fut_result names this one: never counted twice): no wait."""
    try:
        w = None if fut.done() or _waiting.get(threading.get_ident()) is not None else _into(kind)
    except Exception:
        w = None
    if w is None:
        return call(timeout)
    try:
        return call(timeout)
    finally:
        _blocked(w[0], kind, w[1], w[2])


_SITE_SKIP = ("revisit.py", "jobtrace.py")    # (frames passed over for a fault's site: its sayer's caller)
SITE_DEPTH = 8                  # frames _site_of walks for the first outside _SITE_SKIP


def _site_of(skip):
    """file:line of the first frame from sys._getframe(skip + 1) on that is not in revisit.py or jobtrace.py (a fault
    said by revisit.expires, a pool result taken through fut_result: the caller's), at most SITE_DEPTH looked at."""
    f = sys._getframe(skip + 1)
    for _ in range(SITE_DEPTH):
        if f is None:
            break
        name = os.path.basename(f.f_code.co_filename)
        if name not in _SITE_SKIP:
            return f"{name}:{f.f_lineno}"
        f = f.f_back
    return "?"


def _site_add(b, site, n):
    """n faults at site in scope b's jt (made at its first; at most SITES_MAX sites, the rest "~other")."""
    d = getattr(b, "jt", None)
    if d is None:
        d = b.jt = {}
    k = site if site in d or len(d) < SITES_MAX else "~other"
    d[k] = d.get(k, 0) + n


def fault_sites(st, cls, n=1):
    """(revisit.fault and revisit.carry, the trace on, past their counting) the place that said them (its caller's
    file:line, revisit.py's own frames passed over: _site_of) counted n times in each scope of st that is one of cls
    (revisit.Build and its pool tasks' revisit._Task: their slot jt), as their n / lidar counts grow. Never raises;
    changes no count of the fault's."""
    try:
        site = _site_of(2)
        for b in st:
            if type(b) in cls:
                _site_add(b, site, n)
    except Exception:
        pass


def take_sites(st, own, cls):
    """(revisit.take, the trace on: a pool task's or a stamped value's faults own added to this thread's scopes st)
    own's sites added to each scope of st that is one of cls but own, as its counts are: so a scope's sites sum to its
    n + lidar (every fault of a plan has its file:line). Faults own carries no site of (a record made in another
    process or before the trace: revisit.taken) are the taker's caller's file:line (_site_of). Never raises."""
    try:
        got = dict(getattr(own, "jt", None) or {})
        rest = int(own.n) + int(own.lidar) - sum(got.values())
        if rest > 0:
            site = _site_of(2)
            got[site] = got.get(site, 0) + rest
        for b in st:
            if b is not own and type(b) in cls:
                for k, v in got.items():
                    _site_add(b, k, v)
    except Exception:
        pass


def plan_read(key, src):
    """(grading: a short plan or road stage read) a "plan_read" record: cell, src (shared: another process's plan,
    memo: this process's short plans, stage: its short road stage), job (the key of the job this thread works for,
    None outside one); the line's pid the reader's."""
    try:
        _out("plan_read", {"cell": cell_name(key), "src": str(src), "job": getattr(_owner, "job", None)})
    except Exception:
        pass


def standin(key, layer, why):
    """(mapdata._decoded_layer: a layer decoded as a stand-in, _bnge_fallback) a "standin" record: cell, layer, why
    (fallback: the tiles failed, the parquet cell stood in; lanes: its lane sections not the run's, osm_tags maybe
    too; osm_tags: its OSM road tags not the run's build's; decode_fault: a fault said while it was decoded; expires: an
    answer read in its decode holds only for a while, revisit.expires, tq510 S5-b)."""
    try:
        _out("standin", {"cell": cell_name(key), "layer": str(layer), "why": str(why)})
    except Exception:
        pass


def picnic_pending(keys):
    """(tq532, picnic.pending_fault: a road tile's OSM picnic cells still being read at its read, the tile not kept) a
    "picnic_pending" record: n (cells), cells (the first 8), job (the key of the job this thread works for)."""
    try:
        keys = list(keys)
        _out("picnic_pending", {"n": len(keys), "cells": [cell_name(k) for k in keys[:8]],
                                "job": getattr(_owner, "job", None)})
    except Exception:
        pass


def open_cells():
    """The cells of this process's open plan windows (every thread's, innermost last), at most 32."""
    out = []
    try:
        for w in list(_windows.values()):
            for c in list(w[2]):
                if len(out) < 32:
                    out.append(c)
    except Exception:
        pass
    return out


def shed(what, mb=None):
    """(budget._shed, before its caches are dropped) a "shed" record: what (its reason, at most 60 characters), mb
    (this process's MB that asked for it), during_plan (the cells of this process's plan windows open now)."""
    try:
        emit("shed", what=str(what)[:60], mb=round(float(mb), 1) if mb is not None else None,
             during_plan=open_cells())
    except Exception:
        pass


# ---- (tq473) "mapstats": what this process's map-data layers did, counts only (no keys, paths, hosts or urls): one
# record when the process sheds (mapdata.clear_memory, before it clears), every MS_EVERY_S from the tick thread and
# at exit. The layer decodes and the distinct (cell, layer) pairs decoded are counted here (ms_decoded, only with the
# trace on); the rest is read from counters the process keeps anyway (MapData.cell_stats, cip Reader.stats).

MS_EVERY_S = 30.0
MS_FIRST_S = 5.0                # (the first sample's: a SIGTERM skips atexit, the last <= MS_EVERY_S s may be missing)
MS_CELLS_CAP = 4096             # (distinct cells kept per layer kind: past it the count stops and "capped" is 1)
MS_KINDS = frozenset(("roads", "connectors", "buildings", "water", "land_use", "infrastructure", "building_parts",
                      "places", "road_routes", "town_areas", "town_points", "hoods", "land", "bathymetry",
                      "landcover", "canopy"))
_ms_lock = threading.Lock()
_ms = {"dec": {}, "cells": {}, "capped": set(), "rlc": [0, 0.0, 0]}   # (the roads layer cache: loads, seconds, bytes)
_ms_mapdata = []                # (weakrefs to this process's MapData instances)


def ms_kind(layer):
    layer = str(layer)
    return layer if layer in MS_KINDS else "other"


def ms_add(md):
    """(MapData.__init__, trace on) this instance's counters go into the process's mapstats."""
    try:
        import weakref
        with _ms_lock:
            _ms_mapdata.append(weakref.ref(md))
    except Exception:
        pass


def ms_decoded(layer, cell):
    """(trace on) one layer of one cell decoded: counted by kind, the distinct cells kept up to MS_CELLS_CAP."""
    try:
        kind = ms_kind(layer)
        with _ms_lock:
            _ms["dec"][kind] = _ms["dec"].get(kind, 0) + 1
            seen = _ms["cells"].setdefault(kind, set())
            if len(seen) < MS_CELLS_CAP:
                seen.add(str(cell))
            elif str(cell) not in seen:
                _ms["capped"].add(kind)
    except Exception:
        pass


def ms_rlc(secs, nbytes):
    """(trace on) one roads layer read from roadlayercache: seconds and the layer's bytes."""
    try:
        with _ms_lock:
            r = _ms["rlc"]
            r[0] += 1
            r[1] += secs
            r[2] += int(nbytes)
    except Exception:
        pass


def _ms_round(d):
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in d.items()}


def mapstats(why):
    """The "mapstats" record (why: shed, sample or exit). Nothing is built or written with the trace off."""
    if not ON:
        return
    try:
        md = {}
        with _ms_lock:
            refs = list(_ms_mapdata)
            dec, cells = dict(_ms["dec"]), {k: len(v) for k, v in _ms["cells"].items()}
            capped, rlc = {k: 1 for k in _ms["capped"]}, list(_ms["rlc"])
        for r in refs:
            m = r()
            if m is None:
                continue
            try:
                for k, v in m.cell_stats().items():
                    md[k] = md.get(k, 0) + v
            except Exception:
                pass
        f = {"why": str(why)[:16], "md": _ms_round(md), "dec": dec, "cells": cells,
             "rlc": {"loads": rlc[0], "load_s": round(rlc[1], 3), "bytes": rlc[2]}}
        if capped:
            f["capped"] = capped
        b = sys.modules.get("budget")
        if b is not None:
            f["shed"] = int(getattr(b, "shed_count", 0))
        c = sys.modules.get("cip")
        if c is not None:
            tot = {}
            for r in list(getattr(c, "_READERS", {}).values()):
                for k, v in r.stats.items():
                    tot[k] = tot.get(k, 0) + v
            if tot:
                f["cip"] = _ms_round(tot)
        emit("mapstats", **f)
    except Exception:
        pass


# ---- (tq449) roadz's IGN WFS requests (BD TOPO, data.geopf.fr; roadz.RoadZ._ign's serial pages): one "roadz_wfs"
# record per page asked, its attempts (netfetch's retries) with their seconds and status, its outcome and the cell's.

_wfs = threading.local()        # .st: the open wfs_get's {n, errors, tries, timeout} on this thread, else None
WFS_TRIES_MAX = 8               # attempts a request's record lists (the rest counted in attempts and errors only)


def _plan_cell():
    """The innermost open plan window's cell on this thread (plan_begin), or None."""
    try:
        w = _windows.get(threading.get_ident())
        return w[2][-1] if w is not None and w[2] else None
    except Exception:
        return None


def _timeout(t):
    if isinstance(t, (int, float)):
        return round(float(t), 3)
    if isinstance(t, tuple):
        return [round(float(x), 3) if isinstance(x, (int, float)) else None for x in t]
    return None


def net_try(request, *a):
    """(netfetch._get, the trace on: one attempt's transport request, a its args, the timeout last) request(*a) as it
    is (its value, its exception). Inside a wfs_get on this thread: the attempt's seconds, status (its exception's
    name when it raised) and timeout noted for that request's record; else nothing. Its result unpacked into its
    three parts before any is read, and those three returned (the caller unpacks them: any result the untraced call
    accepts, an iterable alone too, works the same; one it refuses raises the same error, Codex trace3 P2)."""
    c = getattr(_nf, "ctx", None)
    if c is not None:
        c["n"] += 1         # (nf_error's attempt: the transport requests of this netfetch request so far)
    st = getattr(_wfs, "st", None)
    if st is None:
        status, rh, body = request(*a)
        return status, rh, body
    t0 = time.perf_counter()
    status = None
    try:
        s, rh, body = request(*a)
        status = s
        return s, rh, body
    except BaseException as e:
        status = type(e).__name__
        raise
    finally:
        try:
            st["n"] += 1
            if not (isinstance(status, int) and 200 <= status < 300):
                st["errors"] += 1
            if st["timeout"] is None and a:
                st["timeout"] = _timeout(a[-1])
            if len(st["tries"]) < WFS_TRIES_MAX:
                st["tries"].append([round(time.perf_counter() - t0, 4),
                                    status if isinstance(status, (int, str)) else None])
        except Exception:
            pass


def wfs_get(get, url, lane, key, page, pages, size, pf=False):
    """(roadz.RoadZ._ign, the trace on) get(url, lane=lane) as it is (its value, its exception) and a "roadz_wfs"
    record of that request: cell, page (its index; pages and size the loop's), attempts (netfetch's transport requests,
    net_try), retries, errors (attempts that raised or answered no 2xx), tries ([s, status or error name] each, at
    most WFS_TRIES_MAX), s (the whole request: admission, attempts and backoffs), timeout (the attempts', s or
    [connect, read]), status (ok: answered; failed: raised, err its name), feats (features in the answer), cell_status
    (the cell's, at its last page: ok, its pages all read; fallback, a page failed: the cell has no IGN lines this time,
    roadz.lines' None, its roads on the inference; None while more pages follow), pf (the server's prefetch's read),
    job (the job this thread works for) and plan (this thread's open plan window's cell)."""
    prev = getattr(_wfs, "st", None)
    st = _wfs.st = {"n": 0, "errors": 0, "tries": [], "timeout": None}
    t0 = time.perf_counter()
    ok, err, feats = False, None, None
    try:
        d = get(url, lane=lane)
        ok = True
        try:
            feats = len(d.get("features") or [])
        except Exception:
            feats = None
        return d
    except BaseException as e:
        err = type(e).__name__
        raise
    finally:
        _wfs.st = prev
        try:
            if not ok:
                cs = "fallback"
            elif feats is not None and (feats < size or page >= pages - 1):
                cs = "ok"
            else:
                cs = None
            _out("roadz_wfs", {"cell": cell_name(key), "page": int(page), "attempts": st["n"],
                               "retries": max(0, st["n"] - 1), "errors": st["errors"], "tries": st["tries"],
                               "s": round(time.perf_counter() - t0, 4), "timeout": st["timeout"],
                               "status": "ok" if ok else "failed", "err": err, "feats": feats, "cell_status": cs,
                               "pf": bool(pf), "job": getattr(_owner, "job", None), "plan": _plan_cell()})
        except Exception:
            pass


# ---- (tq449) netfetch's errors: one "netfault" record per netfetch.FetchError made (its __init__, where it says
# revisit.fault): a retried attempt's or the request's final (logical) failure, and whether a fault was said for it.

_nf = threading.local()         # .ctx: the open netfetch request's {n, t0, errs, exc, prev} on this thread, else None
NF_ERRS_MAX = 16                # errors a request's records list (the rest counted in its last record's "more")


def nf_begin():
    """(netfetch.Fetcher._get, the trace on, before its attempts) this thread's request context (nf_end closes it)."""
    try:
        c = {"n": 0, "seen": 0, "t0": time.perf_counter(), "errs": [], "exc": None, "more": 0,
             "prev": getattr(_nf, "ctx", None)}
        _nf.ctx = c
        return c
    except Exception:
        return None


def _host_class(host):
    """A netfault record's host: "ip" for an IP address (v4 or v6; bracketed, with a port or a zone too), never the
    literal (Codex trace3 P2: a configured endpoint's address); else the name as it is, at most 80 characters."""
    h = str(host or "?")
    try:
        import ipaddress
        x = h.split("#", 1)[0].strip()
        cands = [x]
        if x.startswith("["):                   # ([v6] or [v6]:port)
            cands.append(x[1:].partition("]")[0])
        elif x.count(":") == 1:                 # (v4:port)
            cands.append(x.partition(":")[0])
        for y in cands:
            try:
                ipaddress.ip_address(y.partition("%")[0])
                return "ip"
            except ValueError:
                pass
    except Exception:
        return "?"
    return h[:80]


def _nf_rec(err, fault):
    st = None
    try:
        rv = sys.modules.get("revisit")
        if fault and rv is not None:     # (revisit.fault: this thread's build scopes', else every running build's)
            st = getattr(rv._tl, "stack", None)
            charged = "process" if rv._uncovered(st) else "scope"
        else:
            charged = None
    except Exception:
        charged = "?" if fault else None
    status = getattr(err, "status", None)
    return {"host": _host_class(getattr(err, "host", None)), "err": type(err).__name__,
            "status": status if isinstance(status, int) else None, "fault": bool(fault), "charged": charged}


def nf_error(err, fault):
    """(netfetch.FetchError.__init__, the trace on) err made; fault: revisit.fault was said for it. Inside a request
    (nf_begin on this thread): noted with its attempt (the transport requests made so far, net_try: None when no
    transport request was made since the request's last error, as a breaker's refusal before the next attempt, which
    so never takes the previous attempt's number) and s (since the request began), its record written at nf_end;
    else (a refusal before any attempt, a caller's own error) its record now, stage "logical". Never raises."""
    try:
        r = _nf_rec(err, fault)
        c = getattr(_nf, "ctx", None)
        if c is not None:
            reached = c["n"] > c["seen"]
            c["seen"] = c["n"]
            r["attempt"], r["s"] = c["n"] if reached else None, round(time.perf_counter() - c["t0"], 4)
            if len(c["errs"]) < NF_ERRS_MAX:
                c["errs"].append((err, r))
            else:                   # (the latest kept in the last place: the request's final error always listed)
                c["errs"][-1] = (err, r)
                c["more"] += 1
            return
        r.update(stage="logical", attempt=None, s=None, job=getattr(_owner, "job", None), plan=_plan_cell())
        _out("netfault", r)
    except Exception:
        pass


def nf_end(c):
    """(netfetch.Fetcher._get's end, the trace on) its request context closed: a "netfault" record per error it made,
    by stage: "attempt" an attempt's error a later transport request followed (retried); "logical" the request's
    final failure: the last attempt's error when no transport request followed it (a breaker's refusal of the retry
    after it does not make it retried, Codex trace3 P2), else, when no attempt failed, the error it raised made before
    any transport request; "not_attempted" an error made with no transport request since the last (a refusal after
    a failed attempt: its attempt None); job and plan (this thread's). Never raises."""
    try:
        _nf.ctx = c.get("prev")
        job, plan = getattr(_owner, "job", None), _plan_cell()
        errs, n, exc = c["errs"], c["n"], c.get("exc")
        final = any(r.get("attempt") == n for _, r in errs) if n else False
        for i, (err, r) in enumerate(errs):
            a = r.get("attempt")
            if a is not None:
                stage = "attempt" if a < n else "logical"
            else:
                stage = "logical" if err is exc and not final else "not_attempted"
            r.update(stage=stage, job=job, plan=plan)
            if c["more"] and i == len(errs) - 1:
                r["more"] = c["more"]
            _out("netfault", r)
    except Exception:
        pass


_roots = []                     # [(prefix, its replacement)]: the repository's and HOME's (_redact_roots, made once)


def _redact_roots():
    """The prefixes stack paths are shown relative to: the repository's ("") and the home folder's ("~/"), made once
    (at _start with the trace on, else at the first use): the home folder from the environment's HOME alone, never an
    account lookup (os.path.expanduser's without HOME: a dump's addendum in a stuck process must not block on it,
    Codex trace3 P2); no HOME: no home prefix."""
    if not _roots:
        r = []
        try:
            r.append((os.path.dirname(_here()), ""))
        except Exception:
            pass
        try:
            h = os.environ.get("HOME") or ""
            h = h.rstrip("/\\")
            if len(h) > 1:
                r.append((h, "~/"))
        except Exception:
            pass
        _roots.append(tuple(r))
    return _roots[0]


def _redact_path():
    """A function giving a source path as the log may show it: inside the repository relative to it
    ("server/grading.py"), inside the home folder from "~" ("~/.local/lib/..."); any other absolute path as
    "<abs>/…/" and its last two names ("<abs>/…/python3.13/threading.py": never a whole path of an unknown mount or
    checkout); a relative one or a pseudo-file ("<frozen ...>") as it is."""
    try:
        roots = _redact_roots()
    except Exception:
        roots = ()
    seps = ("/", "\\")

    def red(p):
        try:
            p = str(p)
            for root, head in roots:
                if root and len(root) > 1 and p.startswith(root) and p[len(root):len(root) + 1] in seps:
                    return head + p[len(root) + 1:].replace("\\", "/")
            if p.startswith(seps) or (len(p) > 2 and p[1] == ":" and p[2] in seps):
                return "<abs>/…/" + "/".join([x for x in p.replace("\\", "/").split("/") if x][-2:])
            return p
        except Exception:
            return "?"
    return red


def _stack_text(f, red):
    """Frame f's stack, the innermost first (faulthandler's order), at most STACK_DEPTH frames: each frame's file
    (red), line and function from the frame itself (traceback.walk_stack: no source line read, nothing of linecache)."""
    import traceback
    out = []
    for fr, line in traceback.walk_stack(f):
        if len(out) >= STACK_DEPTH:
            out.append("  ...\n")
            break
        co = fr.f_code
        out.append(f'  File "{red(co.co_filename)}", line {line} in {co.co_name}\n')
    return "".join(out)


def stacks_more(text):
    """(stackdump.dump, the trace on, after faulthandler's dump text was logged) what the jobtrace adds to it, as its
    own text ("" when nothing): the stacks of this process's plan window threads (their cells named), and when
    faulthandler stopped at its 100 threads (its "..." line), those of the threads it left out (at most STACKS_MAX).
    Safe in a stuck process: no lock is taken (the interpreter's frames and thread table copied in C, the plan windows'
    dict too), no source file is read (no linecache: _stack_text), at most STACK_DEPTH frames a thread, STACKS_S
    seconds and STACKS_CHARS characters in all; paths in the repository or the home folder redacted (_redact_path).
    "" on any error."""
    frames = {}
    try:
        t_end = time.monotonic() + STACKS_S
        frames = _frames(True)
        try:
            names = {i: t.name for i, t in list(threading._active.items())}    # (no lock: threading.enumerate's)
        except Exception:
            names = {}
        red = _redact_path()
        size = [0]
        stopped = []

        def one(ident, head):
            if stopped:
                return ""
            if time.monotonic() > t_end or size[0] > STACKS_CHARS:
                stopped.append(f"... stopped after {STACKS_S:.0f} s or {STACKS_CHARS} characters\n")
                return ""
            f = frames.get(ident)
            if f is None:
                return ""
            x = f"{head} (most recent call first):\n" + _stack_text(f, red)
            size[0] += len(x)
            return x
        first = [one(i, f"Plan thread 0x{i:016x} [{w[1]}] cells {' '.join(w[2])}") for i, w in list(_windows.items())]
        first = [x for x in first if x]
        last = []
        lines = text.splitlines()
        if any(ln.strip() == "..." for ln in lines):
            listed = set()
            for ln in lines:
                for head in ("Current thread 0x", "Thread 0x"):
                    if ln.startswith(head):
                        try:
                            listed.add(int(ln[len(head):].split()[0], 16))
                        except (ValueError, IndexError):
                            pass
            left = [i for i in frames if i not in listed]
            for i in left[:STACKS_MAX]:
                x = one(i, f"Thread 0x{i:016x} [{names.get(i, '?')}]")
                if x:
                    last.append(x)
            if len(left) > STACKS_MAX:
                last.append(f"... {len(left) - STACKS_MAX} more threads\n")
        out = []
        if first:
            out.append("plan window threads (jobtrace):\n" + "\n".join(first))
        if last:
            out.append(f"threads past faulthandler's cap (jobtrace, {len(last)}):\n" + "\n".join(last))
        if stopped:
            out.append(stopped[0])
        return "\n".join(out)
    except Exception:
        return ""
    finally:
        try:
            frames.clear()          # (the frames dict and its closure's cell: no cycle back to this call's frame)
        except Exception:
            pass


_start()
