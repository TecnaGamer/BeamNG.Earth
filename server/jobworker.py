"""A worker process for a host that is not Python: blockworker's jobs over two pipes (launcher.py --job-worker).

The native world server starts this program, writes frames to its stdin and reads frames from its stdout. The Python
server never does: its workers are multiprocessing children (pools.py), and nothing it runs imports this module.

A frame, both ways: MAGIC, the length of the JSON part (u32) and of a body (u64), little end first, then the parts. No
job has a body yet, so any other length than 0 is refused. The JSON part is one object, UTF-8, without NaN or infinity.
  host:   {"n": 0, "kind": "init", "args": {...}}, {"n": 1, "kind": "build", "args": {...}} ..., {"n": 9, "kind": "bye"}
  worker: for each n but bye's one {"n": n, "ok": {...}, "s": seconds, "mb": memory} or {"n": n, "fault": {...}, ...}
n counts up by one, and one job runs at a time. A frame that breaks these rules ends the process (BROKEN): there is no
search for the next frame. A sound frame whose job or fields are wrong is answered with a "refused" fault instead.

Nothing that arrives can run code: a kind is looked up in KINDS, each field is checked (INIT, BUILD, SURVEY), and
nothing is unpickled. The host names the files and removes them; this side only writes the ones it is told to, in the
session's folder. Offline only so far: a start with "offline": false is refused.
"""
import errno
import json
import os
import queue
import re
import signal
import struct
import sys
import threading
import time
import traceback

MAGIC = b"BNJ1"
HEAD = struct.Struct("<4sIQ")
MAX_JSON = 1 << 20
TEXT_MAX, TRACE_MAX = 500, 4000     # characters of a fault's text and trace
BROKEN, NOT_STARTED = 2, 3          # exit codes: a frame against the rules; the start failed (its fault was sent)


class Refused(ValueError):
    """The host asked for something this worker does not do: a wrong kind, field or value."""


# ---- the channel

def take_channel():
    """(read end, write end) of the host's pipes under descriptors of their own, which no child inherits. From here on
    0 is empty, and 1 is the log (2) for Python, C code and child processes alike."""
    try:
        os.fstat(2)
    except OSError:             # (no stderr: the next descriptor opened would become number 2, and the log the channel)
        null = os.open(os.devnull, os.O_WRONLY)
        if null != 2:
            os.dup2(null, 2)
            os.close(null)
    ends = os.dup(0), os.dup(1)         # (os.dup: not inheritable)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    if os.name == "nt":
        _windows_handles(ends)
    if sys.stderr is None:
        sys.stderr = open(2, "w", encoding="utf-8", errors="backslashreplace", buffering=1, closefd=False)
    sys.stdout = sys.stderr
    # (unbuffered: a thread that waits in a read holds no lock that the interpreter's end needs)
    return open(ends[0], "rb", buffering=0), open(ends[1], "wb", buffering=0)


def _windows_handles(ends):
    """No line end translation in the frames, and the process's standard handles moved with the descriptors: code that
    asks GetStdHandle (Rust's println!, a library with a C runtime of its own) would still write into the channel."""
    import ctypes
    import msvcrt
    for fd in ends:
        msvcrt.setmode(fd, os.O_BINARY)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetStdHandle.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
    for fd in (0, 1, 2):
        if not k32.SetStdHandle((-10 - fd) & 0xFFFFFFFF, msvcrt.get_osfhandle(fd)):
            raise ctypes.WinError(ctypes.get_last_error())


def _read(f, n):
    parts = []
    while n:
        part = f.read(n)
        if not part:
            raise EOFError("the host's end of the channel is closed")
        parts.append(part)
        n -= len(part)
    return b"".join(parts)


def _no_constant(text):
    raise ValueError(f"{text} in a frame")


def receive(f):
    """The next frame's object. EOFError: the host is gone; any other error: the frame breaks the rules."""
    magic, size, body = HEAD.unpack(_read(f, HEAD.size))
    if magic != MAGIC or size > MAX_JSON or body:
        raise ValueError(f"not a frame's head: {magic!r}, {size}, {body}")
    head = json.loads(_read(f, size).decode("utf-8"), parse_constant=_no_constant)
    if type(head) is not dict:
        raise ValueError("a frame's JSON part is not an object")
    return head


def pack(head):
    data = json.dumps(head, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_JSON:
        raise ValueError(f"an answer of {len(data)} bytes")
    return HEAD.pack(MAGIC, len(data), 0) + data


def _send(f, data):
    view = memoryview(data)
    try:
        while view:
            view = view[f.write(view):]
    except OSError:             # (nobody reads any more: the host is gone)
        os._exit(0)


class _Frames(threading.Thread):
    """Reads frames for as long as the process lives, so the end of the host is seen during a job too."""

    def __init__(self, f):
        super().__init__(daemon=True, name="frames")
        self.f, self.jobs = f, queue.SimpleQueue()      # (no limit: a full queue would hide the end of the channel)
        self.busy = True                                # a frame is being worked on (the start, at first)
        self.leaving = False                            # the process is on its way out by itself

    def run(self):
        code, last = BROKEN, 0
        try:
            while True:
                head = receive(self.f)
                bye = head.get("kind") == "bye"
                if set(head) != ({"n", "kind"} if bye else {"n", "kind", "args"}) or type(head["n"]) is not int \
                        or head["n"] != last + 1 or self.busy:
                    raise ValueError(f"frame {str(head.get('n'))[:20]} after {last}, busy: {self.busy}, "
                                     f"fields {sorted(head)[:5]}"[:TEXT_MAX])
                last, self.busy = last + 1, True
                self.jobs.put(head)
                if bye:                     # (the end of the channel must not cut the exit handlers short)
                    return
        except EOFError:
            code = 0
        except Exception as e:
            if not self.leaving:
                _say(e)
        if not self.leaving:
            os._exit(code)


def _say(e):
    try:
        print(f"job worker: broken channel: {type(e).__name__}: {_clean(e)}", file=sys.stderr, flush=True)
    except Exception:
        pass


# ---- what a job may be asked with: {field: check}, a check returns the value to use

def _keys(args, spec):
    if type(args) is not dict:
        raise Refused("args is not an object")
    if set(args) != set(spec):
        raise Refused(f"missing or unknown fields: {', '.join(sorted(set(args) ^ set(spec)))}")


def fields(args, spec):
    _keys(args, spec)
    out = {}
    for name, check in spec.items():
        try:
            out[name] = check(args[name])
        except Refused:
            raise
        except (ValueError, OverflowError):
            raise Refused(f"{name}: {args[name]!r:.80} is not allowed") from None
    return out


def _flag(v):
    if type(v) is not bool:
        raise ValueError
    return v


def _whole(low, high):
    def check(v):
        if type(v) is not int or not low <= v <= high:
            raise ValueError
        return v
    return check


def _number(limit):
    def check(v):
        if type(v) not in (int, float) or not abs(float(v)) <= limit:       # (also refuses NaN)
            raise ValueError
        return float(v)         # (cache keys hold repr(float): 0 and 0.0 are the same place)
    return check


def _text(pattern):
    rx = re.compile(pattern)

    def check(v):
        if type(v) is not str or not rx.fullmatch(v):
            raise ValueError
        v.encode("utf-8")       # (a lone surrogate names no file)
        return v
    return check


def _pair(v):
    if type(v) is not list or len(v) != 2:
        raise ValueError
    return tuple(map(_number(sys.float_info.max), v))


# What earthd.py decides once a run and its workers inherit. The first worker of a session decides (run: null) and
# answers with the values, null for one that is not set; the host gives them to every later worker of the session.
RUN = ("BNGE_PLAN_RUN", "BNGE_ROADSURF_T0", "BNGE_ROADZ_SESSION", "BNGE_DECISIONS", "BNGE_DEC_NS",
       "BNGE_LIDARZ", "BNGE_DEM_CDN", "BNGE_PAGES_SESSION", "BNGEARTH_CLIFF_CHOICES")


# (the longitude as earthd's prepare_anchor wraps it, (lon + 180) % 360 - 180: 36.9 in place of 36.900000000000006 moved
# one height of a block's four million by a step)
SURVEY = {"lat": _number(90), "lon": _number(180), "size": _whole(1, 4096)}
BUILD = {**SURVEY, "aid": _whole(1, 2 ** 53 - 1), "hm_zoom": _whole(10, 16), "q": _number(1), "cx": _number(1e6),
         "cy": _number(1e6), "name": _text(r"[0-9a-z_.-]{1,120}"), "ter_name": _text(r"[0-9a-z_.-]{1,120}"),
         "provisional": _flag, "ground_at": _pair}


def _init_native():
    # Lazy until the channel descriptors have been moved. fast and earthfast
    # load without NumPy or any of the services configured by _early_environment.
    import fast
    fast.require(743, "offline worker startup")
    fast.require_abi("WORKER_INIT_ABI", 1, "offline worker startup")
    return fast._ef


def _absolute(path):
    return type(path) is str and os.path.isabs(path)


def check_init(args):
    native = _init_native()
    _keys(args, native.WORKER_INIT_KEYS)
    a = {k: args[k] for k in native.WORKER_INIT_KEYS}
    paths = [_absolute(a[k]) for k in ("user_dir", "cache_dir", "out_dir")]
    bad = native.worker_header(list(a.values()), paths)
    if bad:
        raise Refused(f"{bad}: {a[bad]!r:.80} is not allowed")
    run = a["run"]
    if run is not None:
        _keys(run, RUN)
        a["run"] = run = {k: run[k] for k in RUN}
        bad = native.worker_run(list(run.items()), _absolute(run["BNGE_PAGES_SESSION"]))
        if bad:
            raise Refused(f"{bad}: {run[bad]!r:.80} is not allowed")

    top, session = os.path.split(a["out_dir"])
    expected = os.path.join(a["user_dir"], "temp", "beamngEarth")
    if (not native.worker_session(os.path.normcase(top) == os.path.normcase(expected), session)
            or os.path.islink(a["out_dir"]) or not os.path.isdir(a["out_dir"])):
        raise Refused("out_dir is not a session's folder in user_dir")
    pages = None
    if run is not None and run["BNGE_PAGES_SESSION"] is not None:
        top, name = os.path.split(run["BNGE_PAGES_SESSION"])
        left, _, right = name.partition("_")
        pages = (top == os.path.join(a["cache_dir"], "pagesdata", "session"), left.isdecimal(), right.isdecimal())
    reason = native.worker_refusal(a["offline"], a["roads"], a["grading"], a["road_widths"], a["gas_stations"], pages)
    if reason:
        raise Refused(reason)
    return a


# ---- the start

def identity(host_pid):
    """This process is a worker of host_pid's, for the modules that ask multiprocessing: else they take it for the
    server's main process, which clears old lock files and keeps a job's cancel check to one thread (xproc.set_cancel),
    and blockworker's watch on Windows finds no parent."""
    import multiprocessing
    from multiprocessing import process
    process.current_process().name = "JobWorker-1"
    process._parent_process = process._ParentProcess("host", host_pid, None)
    parent = multiprocessing.parent_process()
    if multiprocessing.current_process().name == "MainProcess" or parent is None or parent.pid != host_pid:
        raise RuntimeError("this Python does not take a worker's identity")


# The native plan may change only these settings in this process. Keep
# the names here without importing their owners before startup.
_STARTUP_KEYS = frozenset((*RUN, "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "DISABLE_GAMESCOPE_WSI",
                           "BNGE_MT_START_BINDINGS", "BNGE_MT_START_LIST", "BNGE_GPU_OWNER", "BNGE_USER_DIR",
                           "BNGE_BLOCKCACHE_MB", "BNE_BRIDGE_PROFILE", "BNGEARTH_UPLOADS", "BNGE_NET_SHARED",
                           "BNE_STAGE_SHARE"))


def _early_environment(a):
    """Apply the native startup plan before importing the services that read these settings once."""
    env = os.environ
    inherited = (sys.platform.startswith("linux"), bool(env.get("BNGE_NET_SHARED")),
                 bool(env.get("BNE_STAGE_SHARE")), env.get("BNE_FIRST_FANOUT") == "on")
    settings = (a["host_pid"], a["user_dir"], a["blockcache_mb"], a["bridge_profile"],
                os.path.join(a["cache_dir"], "netgate"))
    edits = _init_native().worker_environment(settings, list((a["run"] or {}).items()), inherited)
    if any(key not in _STARTUP_KEYS for _, key, _ in edits):
        raise RuntimeError("unexpected environment setting from the worker startup plan")
    for op, key, value in edits:
        if op == "default":
            env.setdefault(key, value)
        elif op == "remove":
            env.pop(key, None)
        else:
            env[key] = value


def _decide_run(cache_dir, user_dir, log):
    """The first worker of a session: the RUN values, as earthd.py's start decides them offline."""
    import cdn
    import cliffsettings
    import experimental
    import mtrelease
    import netfetch
    import pagesdata
    import plancache
    import revisit
    import roadsurf
    env = os.environ
    env.setdefault("BNGE_ROADZ_SESSION", f"{os.getpid()}.{int(time.time())}")
    cliffsettings.capture_startup(experimental.read_settings(user_dir))
    if "BNGE_DEM_CDN" not in env:
        try:
            release = cdn.dem_release(netfetch.Fetcher(offline=True), cache_dir)
        except Exception as e:
            log.warning("cdn: %s: %s", type(e).__name__, e)
            release = None
        env["BNGE_DEM_CDN"] = release or "off"
        mtrelease.MT_CDN_RELEASE = release
    env.setdefault("BNGE_DECISIONS", "off")
    env.setdefault("BNGE_LIDARZ", "off")
    env["BNGE_DEC_NS"] = revisit.namespace_value(revisit.namespace(cache_dir))
    pagesdata.start_session(cache_dir)
    plancache.start_run(cache_dir)
    roadsurf.mark_run_start()


def start(a):
    """What earthd.py does before its workers start, then what each of them does (blockworker.init). -> the hello."""
    t0 = time.perf_counter()
    _early_environment(a)
    import npyguard  # noqa: F401  (before numpy)
    import serverlog
    serverlog.configure(a["log_level"])
    import netfetch
    if a["app"] != netfetch.SERVER_VERSION:
        raise Refused(f"app: the host is {a['app']}, this worker {netfetch.SERVER_VERSION}")
    import logging
    import xproc
    log = logging.getLogger("earthd.jobworker")
    try:
        xproc.local_locks(a["cache_dir"])
    except xproc.Refused:       # (a running server keeps its locks where this process cannot use them)
        raise
    except Exception as e:
        log.warning("lock files: kept in the cache (%s)", e)
    import demledger
    import earthd
    import revisit
    if revisit.mint_endpoint_token():
        raise Refused("BNE_MT_ENDPOINT: this worker has no endpoint session yet")
    demledger.start_for_env(log)            # (no session: a key left over from elsewhere is dropped)
    if a["run"] is None:
        _decide_run(a["cache_dir"], a["user_dir"], log)
    import mtrelease
    import plancache
    import roadz
    if roadz.PREFETCH_ON:
        os.environ[roadz.PREFETCH_ENV] = "1"
    earthd.raise_open_files()
    import blockworker
    blockworker.init(a["cache_dir"], True, a["roads"], a["grading"], a["road_widths"], a["surface"], None,
                     a["log_level"], False, a["sea"], 0, None, a["gas_stations"], a["regional_poles"])
    s = blockworker._s
    maps = next((m for m in (s.md, getattr(s.surface, "md", None), getattr(s.sea, "md", None)) if m is not None), None)
    if maps is not None:
        maps.freeze_manifests()()           # (the run's build of each weekly data set: part of the cache keys)
    env = os.environ
    release = env.get("BNGE_DEM_CDN", "").strip()
    release = release if mtrelease.release_ok(release) else None
    want = (env.get("BNE_STAGE_SHARE") != "off", env["BNGE_NET_SHARED"], release)
    have = (plancache.STAGE_ON, netfetch.SHARED_DIR, mtrelease.MT_CDN_RELEASE)
    if have != want:            # (a module was imported before its value was set: the next worker's keys would differ)
        raise RuntimeError(f"values read at import differ from the environment: {have}, {want}")
    return {"pid": os.getpid(), "kinds": sorted(KINDS), "run": {k: env.get(k) for k in RUN},
            "start_s": round(time.perf_counter() - t0, 3)}


# ---- the jobs

def _size(size):
    import earthd
    if size not in earthd.BLOCK_SIZES:
        raise Refused(f"size: {size} is not one of {earthd.BLOCK_SIZES}")


def build(args, session):
    """blockworker.build: one terrain block's files in the session's folder. -> its record."""
    import blockworker
    import heightmap
    a = fields(args, BUILD)
    _size(a["size"])
    aid, lat, lon, cx, cy = (a[k] for k in ("aid", "lat", "lon", "cx", "cy"))
    if a["q"] not in heightmap.Q_LADDER:
        raise Refused(f"q: {a['q']} is not a height step")
    if not re.fullmatch(rf"hm_{aid}_{int(cx)}_{int(cy)}_[0-9]{{1,19}}\.png", a["name"]) or \
            a["ter_name"] != a["name"][:-4] + ".ter":
        raise Refused("name, ter_name: not this block's")
    if session["places"].setdefault(aid, (lat, lon)) != (lat, lon):     # (frames and graders are kept by the id alone)
        raise Refused(f"aid: {aid} is another place")
    info = blockworker.build(aid, lat, lon, a["hm_zoom"], a["q"], cx, cy, a["size"], session["out_dir"], a["name"],
                             a["ter_name"], fuel_pads=[], provisional=a["provisional"], ground_at=a["ground_at"])
    # (the deck seat, for a quicker rebuild of the same block: bytes and arrays, which no frame carries; without it the
    # seat is solved again, with the same result)
    info.pop("seatKept", None)
    return info


def survey(args, session):
    """An anchor's height step and elevation zoom, as earthd.Server.anchor_q and new_anchor choose them."""
    import blockworker
    import dem
    import earthd
    import geodesy
    import heightmap
    a = fields(args, SURVEY)
    _size(a["size"])
    frame = geodesy.EnuFrame(a["lat"], a["lon"])
    return {"q": earthd.survey_q(frame, blockworker._s.dem, a["size"] * heightmap.SQUARE),
            "hm_zoom": dem.zoom_for(a["lat"], 1.25, dem.FINE_ZOOM)}


KINDS = {"build": build, "survey": survey}


def _clean(value):
    """Text that is sound UTF-8: an error that names a file with an odd name holds lone surrogates."""
    try:
        return str(value).encode("utf-8", "replace").decode("utf-8")
    except Exception:
        return "(no text)"


def _disk_full(e):
    if not isinstance(e, OSError):
        return False
    # (the native module's errors have the system's number in their text alone; 112: Windows, "disk full")
    said = re.search(r"\(os error (\d+)\)", _clean(e))
    full = (112,) if os.name == "nt" else (errno.ENOSPC, errno.EDQUOT)
    return e.errno in (errno.ENOSPC, errno.EDQUOT) or said is not None and int(said[1]) in full


def _no_memory(e):
    """MemoryError, the system's own number for it (1455: Windows, "the paging file is too small"), or the native
    module's panic when it cannot start one more thread. A new worker needs less than one that has built blocks."""
    return isinstance(e, MemoryError) or \
        isinstance(e, OSError) and (e.errno == errno.ENOMEM or getattr(e, "winerror", None) == 1455) or \
        type(e).__name__ == "PanicException" and "failed to spawn thread" in _clean(e)


def fault(e):
    pools = sys.modules.get("pools")
    kind = ("refused" if isinstance(e, Refused) else "memory" if _no_memory(e) else
            "disk" if _disk_full(e) else
            "cancelled" if pools is not None and isinstance(e, pools.Abandoned) else "failed")
    try:
        trace = _clean("".join(traceback.format_exception(type(e), e, e.__traceback__)))[-TRACE_MAX:]
    except Exception:
        trace = ""
    return {"kind": kind, "type": _clean(type(e).__name__)[:80], "text": _clean(e)[:TEXT_MAX], "trace": trace}


def answer(n, work):
    """(did work() return, the packed frame with its result or the fault it ended in)."""
    t = time.perf_counter()
    try:
        head = {"n": n, "ok": work()}
    except BaseException as e:      # (SystemExit and the native module's panics too: the worker goes on)
        head = {"n": n, "fault": fault(e)}
    budget = sys.modules.get("budget")
    mb = budget.memory_mb() if budget is not None else None
    head.update(s=round(time.perf_counter() - t, 3), mb=None if mb is None else round(mb))
    try:
        return "ok" in head, pack(head)
    except (TypeError, ValueError, RecursionError) as e:    # (a result that is not plain JSON, or too long)
        return False, pack({"n": n, "fault": fault(e), "s": head["s"], "mb": head["mb"]})


def _job(head, session):
    if type(head["kind"]) is not str or head["kind"] not in KINDS:
        raise Refused(f"kind: {head['kind']!r:.80} is not one of {', '.join(sorted(KINDS))}")
    import pools
    return pools._call(KINDS[head["kind"]], (head["args"], session), {})


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)    # (Ctrl-C reaches the whole terminal group: the host decides)
    incoming, outgoing = take_channel()
    try:
        head = receive(incoming)
        if set(head) != {"n", "kind", "args"} or type(head["n"]) is not int or (head["n"], head["kind"]) != (0, "init"):
            raise ValueError("the first frame is not init")
    except EOFError:
        os._exit(0)
    except Exception as e:
        _say(e)
        os._exit(BROKEN)
    frames, session = _Frames(incoming), {}

    def begin():
        a = check_init(head["args"])
        identity(a["host_pid"])
        frames.start()
        session.update(out_dir=a["out_dir"], places={})
        return start(a)

    try:
        started, data = answer(0, begin)
        frames.leaving = not started
        frames.busy = False
        _send(outgoing, data)
        if not started:
            sys.exit(NOT_STARTED)
        while True:
            head = frames.jobs.get()
            if head["kind"] == "bye":
                break
            _done, data = answer(head["n"], lambda: _job(head, session))
            frames.busy = False
            _send(outgoing, data)
    finally:
        serverlog = sys.modules.get("serverlog")
        if serverlog is not None:
            serverlog.shutdown()


if __name__ == "__main__":
    main()
