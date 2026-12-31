"""A worker process for a host that is not Python: blockworker's jobs over two pipes (launcher.py --job-worker).

The native world server starts this program, writes frames to its stdin and reads frames from its stdout. The Python
server never does: its workers are multiprocessing children (pools.py), and nothing it runs imports this module.

A frame, both ways: MAGIC, the length of the JSON part (u32) and of a body (u64), little end first, then the parts. No
job has a body yet, so any other length than 0 is refused. The JSON part is one object, UTF-8, without NaN or infinity.
  host:   {"n": 0, "kind": "init", "args": {...}}, {"n": 1, "kind": "build", "args": {...}} ..., {"n": 9, "kind": "bye"}
  worker: for each n but bye's one {"n": n, "ok": {...}, "s": seconds, "mb": memory} or {"n": n, "fault": {...}, ...}
n counts up by one, and one job runs at a time. A frame that breaks these rules ends the process (BROKEN): there is no
search for the next frame. A sound frame whose job or fields are wrong is answered with a "refused" fault instead.

While a job runs, it may ask for files that the host then brings into the cache (Questions), 16 times at once:
  worker: {"n": n, "ask": k, "what": "files", "archive": "cells", "keys": [[14, x, y], ...]}, k counts up by one
  host:   {"n": n, "answer": k, "ok": true} (each has a file now) or {"n": n, "answer": k, "ok": false, "why": "..."}
The archives: "cells", the build's map cells (cip.py); "base", "transportation", "buildings" and "places", the tiles of
what the build leaves out (bnwt.py), whole squares of zoom 12 to 14; "worldcover", the ground cover (maprasters.py),
[16, file, block]: its files counted from the north-west, 120 in a row, and the file's blocks as rangeread.py has them.

Nothing that arrives can run code: a kind is looked up in KINDS, each field is checked (INIT, BUILD, SURVEY), and
nothing is unpickled. The host names the files and removes them; this side only writes the ones it is told to, in the
session's folder. Offline only so far: a start with "offline": false is refused.
"""
import errno
import json
import math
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


class Lost(Exception):
    """Map data that the job needs cannot be had: no block is made without it."""


class Questions:
    """What the running job asks the host for, from any of its threads. No limit of time: the host ends the wait.

    Once a cell was given up here, the process is spoilt (lost: why). Some of the server's code goes on without what it
    could not read, and what it makes then is short: such a process keeps no road plans and does no job more."""

    KEYS, OPEN = 64, 16         # the most in one question, and the most questions at once
    LOOK_S = 0.25               # between two looks whether the job is still wanted

    def __init__(self, f):
        self.f, self.turn = f, threading.Condition()
        self.n, self.count, self.open = None, 0, {}     # open: {number: [its answer or None]}, as the host counts them
        self.lost = None

    def begin(self, n):
        with self.turn:
            self.n = n
            self.turn.notify_all()

    def end(self, data):
        """The job's last frame. Its open questions end with it. A thread that still waits asks again in the next job:
        between two jobs the host would take a question for a fault."""
        with self.turn:
            self.n = None
            self.open.clear()
            self.turn.notify_all()
            _send(self.f, data)

    def lose(self, why):
        """Give up. -> what to raise: the job ends like one that a teleport left. Any other error would be taken for a
        source that failed, and roads planned without the cell would stay in the caches."""
        import pools
        with self.turn:
            self.lost = self.lost or why
            self.turn.notify_all()
        return pools.Abandoned(why)

    def _wait(self):
        import pools
        import xproc
        self.turn.wait(self.LOOK_S)
        if self.lost is not None:
            raise pools.Abandoned()
        try:
            xproc.check_cancel()
        except pools.Abandoned:
            raise self.lose("the job was given up") from None

    def files(self, archive, keys):
        """Return once the cache has a file for each of keys [(zoom, x, y)], 64 at most. Else pools.Abandoned."""
        import pools
        keys, wait = [list(v) for v in keys], [None]
        with self.turn:
            if self.lost is not None:
                raise pools.Abandoned()
            while wait[0] is None:
                while self.n is None or len(self.open) >= self.OPEN:
                    self._wait()
                n = self.n
                self.count += 1
                self.open[self.count] = wait        # (until its answer comes, also when nobody waits for it any more)
                _send(self.f, pack({"n": n, "ask": self.count, "what": "files", "archive": archive, "keys": keys}))
                while wait[0] is None and self.n == n:
                    self._wait()
        if wait[0] is not True:
            raise self.lose(wait[0])

    def answered(self, head):
        """A frame of the host. One that comes too late, for a question that nobody waits for any more, is no fault."""
        ok, why = head.get("ok"), head.get("why")
        if set(head) != ({"n", "answer", "ok"} | (set() if ok is True else {"why"})) or type(ok) is not bool or \
                type(head["n"]) is not int or type(head["answer"]) is not int or \
                not ok and (type(why) is not str or len(why) > TEXT_MAX):
            raise ValueError(f"a wrong answer: {sorted(head)[:6]}"[:TEXT_MAX])
        with self.turn:
            if not 1 <= head["answer"] <= self.count:
                raise ValueError(f"answer {head['answer']} after {self.count} questions")
            wait = self.open.get(head["answer"])
            if wait is not None:
                if head["n"] != self.n:
                    raise ValueError(f"an answer for job {head['n']} during {self.n}")
                del self.open[head["answer"]]
                wait[0] = ok or why
                self.turn.notify_all()


class _Frames(threading.Thread):
    """Reads frames for as long as the process lives, so the end of the host is seen during a job too."""

    def __init__(self, f, questions):
        super().__init__(daemon=True, name="frames")
        self.f, self.jobs = f, queue.SimpleQueue()      # (no limit: a full queue would hide the end of the channel)
        self.questions = questions
        self.busy = True                                # a frame is being worked on (the start, at first)
        self.leaving = False                            # the process is on its way out by itself

    def run(self):
        code, last = BROKEN, 0
        try:
            while True:
                head = receive(self.f)
                if "answer" in head:
                    self.questions.answered(head)
                    continue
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

def fields(args, spec):
    if type(args) is not dict:
        raise Refused("args is not an object")
    if set(args) != set(spec):
        raise Refused(f"missing or unknown fields: {', '.join(sorted(set(args) ^ set(spec)))}")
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


def _folder(v):
    if type(v) is not str or not 0 < len(v) <= 4096 or "\0" in v or not os.path.isabs(v):
        raise ValueError
    v.encode("utf-8")
    return v


def _pair(v):
    if type(v) is not list or len(v) != 2:
        raise ValueError
    return tuple(map(_number(sys.float_info.max), v))


# What earthd.py decides once a run and its workers inherit. The first worker of a session decides (run: null) and
# answers with the values, null for one that is not set; the host gives them to every later worker of the session.
_WORD = _text(r"(?!\.\.?$)[0-9A-Za-z_.:+-]{0,200}")
RUN = {"BNGE_PLAN_RUN": _WORD, "BNGE_ROADSURF_T0": _WORD, "BNGE_ROADZ_SESSION": _WORD, "BNGE_DECISIONS": _WORD,
       "BNGE_DEC_NS": _WORD, "BNGE_LIDARZ": _WORD, "BNGE_DEM_CDN": _WORD, "BNGE_PAGES_SESSION": _folder,
       "BNGEARTH_CLIFF_CHOICES": _text(r"[ -~]{0,4096}")}


def _run(v):
    return None if v is None else fields(v, {k: (lambda x, c=c: None if x is None else c(x)) for k, c in RUN.items()})


INIT = {"v": _whole(1, 1), "app": _text(r"[ -~]{1,80}"), "host_pid": _whole(1, 2 ** 32 - 1),
        "user_dir": _folder, "cache_dir": _folder, "out_dir": _folder,
        "offline": _flag, "roads": _flag, "grading": _flag, "road_widths": _flag, "surface": _flag, "sea": _flag,
        "gas_stations": _flag, "regional_poles": _text(r"[a-z-]{1,20}"), "bridge_profile": _text("curve|legacy"),
        "log_level": _whole(0, 50), "blockcache_mb": _whole(0, 1 << 20), "run": _run}
# (the longitude as earthd's prepare_anchor wraps it, (lon + 180) % 360 - 180: 36.9 in place of 36.900000000000006 moved
# one height of a block's four million by a step)
SURVEY = {"lat": _number(90), "lon": _number(180), "size": _whole(1, 4096)}
BUILD = {**SURVEY, "aid": _whole(1, 2 ** 53 - 1), "hm_zoom": _whole(10, 16), "q": _number(1), "cx": _number(1e6),
         "cy": _number(1e6), "name": _text(r"[0-9a-z_.-]{1,120}"), "ter_name": _text(r"[0-9a-z_.-]{1,120}"),
         "provisional": _flag, "ground_at": _pair}


def check_init(args):
    a = fields(args, INIT)
    top, session = os.path.split(a["out_dir"])
    if os.path.normcase(top) != os.path.normcase(os.path.join(a["user_dir"], "temp", "beamngEarth")) or \
            not re.fullmatch(r"[0-9A-Za-z_-]{1,80}", session) or os.path.islink(a["out_dir"]) or \
            not os.path.isdir(a["out_dir"]):
        raise Refused("out_dir is not a session's folder in user_dir")
    if not a["offline"]:
        raise Refused("offline: this worker has no online start yet")
    if not a["roads"] and (a["grading"] or a["road_widths"] or a["gas_stations"]):
        raise Refused("grading, road_widths and gas_stations need roads")
    if a["run"] is not None and a["run"]["BNGE_PAGES_SESSION"] is not None:
        top, name = os.path.split(a["run"]["BNGE_PAGES_SESSION"])
        if top != os.path.join(a["cache_dir"], "pagesdata", "session") or not re.fullmatch(r"\d+_\d+", name):
            raise Refused("run: BNGE_PAGES_SESSION is not a folder of this cache")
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


def _early_environment(a):
    """Before any module of the server is imported: several read the environment once, at their import."""
    env = os.environ
    env.setdefault("OMP_NUM_THREADS", "1")
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    if sys.platform.startswith("linux"):
        env.setdefault("DISABLE_GAMESCOPE_WSI", "1")
    # (left over from another start: earthd.py drops them too)
    for name in ("BNGE_DEC_NS", "BNGE_MT_START_BINDINGS", "BNGE_MT_START_LIST"):
        env.pop(name, None)
    for name, value in (a["run"] or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    env["BNGE_GPU_OWNER"] = str(a["host_pid"])      # (never this process: a worker keeps to the CPU)
    env["BNGE_USER_DIR"] = a["user_dir"]
    env["BNGE_BLOCKCACHE_MB"] = str(a["blockcache_mb"])
    env["BNE_BRIDGE_PROFILE"] = a["bridge_profile"]
    env["BNGEARTH_UPLOADS"] = "off"
    if not env.get("BNGE_NET_SHARED"):
        env["BNGE_NET_SHARED"] = os.path.join(a["cache_dir"], "netgate")
    if not env.get("BNE_STAGE_SHARE") and env.get("BNE_FIRST_FANOUT") != "on":      # (earthd.sharing_machine)
        env["BNE_STAGE_SHARE"] = "off"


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


def _cells():
    """The hello's word on the map cells: the build that this process reads, or why it does not. None: no cells."""
    import cip
    r = cip.any_reader()
    if r is None:
        return None
    try:
        r.archive().open("demand")
        return {"build": r.build}
    except Exception as e:
        return {"refused": _clean(e)[-TEXT_MAX:]}


def _ask_for_cells():
    """The host fetches the map cells (BNGEARTH_ASK_CELLS=1). Here a cell that is not on disk is only asked for. One of
    the build's cells that cannot be read ends the job (Questions.lose), it is never taken for land without content."""
    import bnwt
    import cip
    import fast
    import netfetch
    import plancache
    import pools
    plain_bytes, plain_section, plain_decode = cip.Reader._cell_bytes, cip.Reader.has_section, cip.decode_cell
    brought, sound = set(), set()       # cells that the host has seen to, and those read whole here

    def there(arch, sq):
        """An empty file only counts when the host has seen it: a power cut can leave one."""
        try:
            return os.path.getsize(arch._tile_path(*sq)) > 0 or sq in brought
        except OSError:
            return False

    def read(reader, arch, squares, kind, stats, progress):
        want = [sq for sq in squares if not there(arch, sq)]
        for i in range(0, len(want), Questions.KEYS):
            some = want[i:i + Questions.KEYS]
            _questions.files("cells", some)
            brought.update(some)
            for sq in some:
                if not there(arch, sq):
                    raise _questions.lose("a map cell is not in the cache")
        stats["tiles"] += len(squares)
        stats["fetched"] += len(want)
        stats["requests"] += bool(want)
        if progress is not None:
            progress(stats)

    def damaged(key, e):
        """Its file is dropped, so that the host brings it again."""
        import logging
        logging.getLogger("earthd.jobworker").warning("a damaged map cell: %s", e)
        try:
            os.remove(cip.any_reader().archive()._tile_path(cip.ZOOM, key.x, key.y))
        except OSError:
            pass
        return _questions.lose("a map cell is damaged")

    def cell_bytes(reader, key, kind):
        arch, sq = reader.archive().open(kind), (cip.ZOOM, key.x, key.y)
        if key.z != cip.ZOOM or not arch.covers_xy(sq):
            return plain_bytes(reader, key, kind)       # (not in the build: its error)
        while sq not in sound and not there(arch, sq):
            reader.fetch_squares(arch, [sq], kind)      # (it may only have waited for another thread's)
        try:
            b = plain_bytes(reader, key, kind)
        except (bnwt.Unavailable, netfetch.FetchError) as e:
            raise _questions.lose("a map cell cannot be read") from e
        if b and sq not in sound:
            try:
                fast._ef.cip_cell_info(b)
            except ValueError as e:
                raise damaged(key, e) from e
        sound.add(sq)
        return b

    def has_section(reader, key, name):
        arch, sq = reader.opened(), (key.z, key.x, key.y)
        return (arch is None or sq in sound or there(arch, sq)) and plain_section(reader, key, name)

    def decode_cell(key, cell, names=None):
        try:
            return plain_decode(key, cell, names)
        except ValueError as e:
            raise damaged(key, e) from e

    cip.Reader._read_squares, cip.Reader._cell_bytes, cip.Reader.has_section = read, cell_bytes, has_section
    cip.decode_cell = decode_cell
    _keep_nothing_short()
    _ask_for_tiles()
    _ask_for_cover()
    _ask_for_tags()


def _keep_nothing_short():
    """What is stored for later blocks, unless something was given up here: it may be short of it. Every argument is
    passed on. test_store_wrappers looks for assignments and does not see these: test_jobworker has its check."""
    import blockcache
    import plancache
    import pools
    import revisit
    import roadlayercache

    def kept(store):
        def guarded(*args, **kw):
            if _questions.lost is not None:
                raise pools.Abandoned()
            return store(*args, **kw)
        return guarded
    for owner, name in ((plancache.PlanCache, "store"), (plancache.PlanCache, "stage_store"),
                        (plancache.PlanCache, "portal_store"), (plancache.PlanCache, "region_store"),
                        (blockcache.Build, "finish"), (revisit, "store"), (roadlayercache, "store"),
                        (roadlayercache, "store_later")):
        setattr(owner, name, kept(getattr(owner, name)))


def _ask_for_tiles():
    """The same for the tiles of what the build leaves out: the cells at a coast or in the wilderness, which have no
    road, building or place."""
    import bnwt
    plain_tile, plain_query = bnwt.Reader._tile, bnwt.Reader.query
    brought = set()             # (archive, tile) that the host has seen to

    def there(arch, t):
        try:
            return os.path.getsize(arch._tile_path(*t)) > 0 or (arch.name, t) in brought
        except OSError:
            return False

    def tiles(arch, square):
        z, x, y = square
        side = 1 << (bnwt.ZOOM - z)
        every = [(bnwt.ZOOM, x * side + i, y * side + j) for i in range(side) for j in range(side)]
        return [t for t in every if arch.covers_xy(t)]

    def read(reader, arch, squares, kind, stats, progress):
        want = [sq for sq in squares if not all(there(arch, t) for t in tiles(arch, sq))]
        for i in range(0, len(want), Questions.KEYS):
            some = want[i:i + Questions.KEYS]
            _questions.files(arch.name, some)
            for t in (t for sq in some for t in tiles(arch, sq)):
                brought.add((arch.name, t))
                if not there(arch, t):
                    raise _questions.lose("a map tile is not in the cache")
        stats["tiles"] += sum(len(tiles(arch, sq)) for sq in squares)
        stats["fetched"] += sum(len(tiles(arch, sq)) for sq in want)
        stats["requests"] += bool(want)
        if progress is not None:
            progress(stats)

    def tile(reader, arch, k, kind):
        while not there(arch, k):
            reader.fetch_squares(arch, [bnwt._block(k)], kind)      # (it may only have waited for another thread's)
        return plain_tile(reader, arch, k, kind)

    def query(reader, layer, cell, kind="demand", source="parquet"):
        try:
            return plain_query(reader, layer, cell, kind, source)
        except bnwt.Unavailable as e:           # (a damaged tile's file is dropped: the host brings it again)
            raise _questions.lose("a map tile cannot be read") from e
    bnwt.Reader._read_squares, bnwt.Reader._tile, bnwt.Reader.query = read, tile, query


def _ask_for_cover():
    """The same for the ground cover: one large file for 3 x 3 degrees, read in blocks. And no block of terrain goes on
    without it, to be painted again later: no later one comes from this process."""
    import maprasters
    import pools
    import rangeread
    import surface
    plain_run, plain_cover = rangeread.RemoteFile._fetch_run, surface.Surface._landcover
    plain_picture = maprasters.Rasters.worldcover
    folder = os.path.join("worldcover", maprasters.WORLDCOVER_RELEASE)
    side = maprasters.WORLDCOVER_FILE_DEG

    def number(remote):
        """The file's number, None: another source's."""
        top, name = os.path.split(remote.cache_dir)
        m = re.fullmatch(r"([NS])(\d\d)([EW])(\d{3})", name)
        if m is None or not top.endswith(folder) or remote.block != rangeread.BLOCK:
            return None
        south, west = int(m[2]) * (1 if m[1] == "N" else -1), int(m[4]) * (1 if m[3] == "E" else -1)
        return (90 - side - south) // side * (360 // side) + (west + 180) // side

    def fetch_run(remote, i0, i1, kind):
        n = number(remote)
        if n is None:
            return plain_run(remote, i0, i1, kind)
        sea = os.path.join(remote.cache_dir, "404")
        for i in range(i0, i1, Questions.KEYS):
            if not os.path.exists(sea):         # (another cell's thread may have waited for it)
                _questions.files("worldcover", [(16, n, k) for k in range(i, min(i1, i + Questions.KEYS))])
        if os.path.exists(sea):
            raise rangeread.Missing(f"{remote.urls[0]}: not found")
        if remote.size is None:
            remote.size = remote._saved_size()
        out = {}
        try:
            for i in range(i0, min(i1, -(-remote.size // remote.block))):
                with open(remote._path(i), "rb") as f:
                    out[i] = f.read()
                if len(out[i]) != remote._block_len(i):
                    raise ValueError(f"{len(out[i])} bytes")
                remote._remember(i, out[i])
        except (OSError, TypeError, ValueError) as e:
            raise _questions.lose("the ground cover cannot be read") from e
        return out

    def picture(rasters, cell, kind="demand"):
        try:
            return plain_picture(rasters, cell, kind)
        except pools.Abandoned:
            raise
        except Exception as e:          # (its files are dropped, so that the host brings them again)
            gone = _questions.lose("the ground cover is damaged")
            west, south, east, north = cell.bounds()
            for name in {maprasters.worldcover_tile_name(int(lat // side) * side, int(lon // side) * side)
                         for lat in (south, north) for lon in (west, east)}:
                rangeread.RemoteFile((), None, os.path.join(rasters.raw_dir, folder, name), None).forget()
            raise gone from e

    def landcover(ground, key, *, fetch=True):
        got = plain_cover(ground, key, fetch=False)
        if fetch and not got[1]:                    # (missing, or a file that cannot be read: made again)
            ground.md.layer_arrays(key, "landcover", "demand")
            got = plain_cover(ground, key, fetch=False)
        return got
    rangeread.RemoteFile._fetch_run = fetch_run
    maprasters.Rasters.worldcover = picture
    surface.Surface._landcover = landcover


def _ask_for_tags():
    """The same for OpenStreetMap's road tags, of the build that the host reads (BNGEARTH_ASK_TAGS). A worker that has
    another one pinned, or whose host has none, takes what is on disk: its roads may lack their tags, and such a block
    is not kept."""
    import osmtagshards
    import pools
    host = os.environ.get("BNGEARTH_ASK_TAGS")
    if not host:
        return
    plain_tile, plain_fetch = osmtagshards.TagShards.tile, osmtagshards.TagShards._fetch
    plain_down = osmtagshards.TagShards.down
    brought = set()             # tiles that the host has seen to

    def tile(shards, key, kind="demand"):
        got = shards.manifest() if shards.NAME == osmtagshards.NAME else None       # (OpenStreetMap's years: another's)
        if got is not None and got[0] == host and key.z >= got[1]["zoom"]:
            z = got[1]["zoom"]
            t = z, key.x >> (key.z - z), key.y >> (key.z - z)
            path = os.path.join(shards._dir(host), "tiles", f"{t[1]}_{t[2]}.otg")

            def there():
                """An empty file only counts when the host has seen it: a power cut can leave one."""
                try:
                    return os.path.getsize(path) > 0 or t in brought
                except OSError:
                    return False
            if not there():
                _questions.files(osmtagshards.NAME, [t])
                brought.add(t)
                if not there():
                    raise _questions.lose("the road tags are not in the cache")
        return plain_tile(shards, key, kind)

    def fetch(shards, built, m, z, x, y, kind):
        """(a tile that is there but damaged: its file is dropped, so that the host brings it again)"""
        if shards.NAME != osmtagshards.NAME or built != host:
            return plain_fetch(shards, built, m, z, x, y, kind)
        gone = _questions.lose("the road tags are damaged")     # (first: another cell's thread would ask again)
        try:
            os.remove(os.path.join(shards._dir(built), "tiles", f"{x}_{y}.otg"))
        except OSError:
            pass
        raise gone

    def down(shards, e):
        """(mapdata goes on without tags after any error: not when the job is lost, or for lack of memory)"""
        if shards.NAME == osmtagshards.NAME:
            if _no_memory(e):
                raise e
            if _questions.lost is not None:
                raise pools.Abandoned() from e
        plain_down(shards, e)
    osmtagshards.TagShards.tile, osmtagshards.TagShards._fetch = tile, fetch
    osmtagshards.TagShards.down = down


def _tags(maps):
    """The hello's word on the road tags: the build that this process reads, None: it reads none."""
    shards = maps._osm_shards() if maps is not None else None
    return shards.build_in_use(network=False) or None if shards is not None else None


def _cells_under(lat, lon, cx, cy, half):
    """The map cells under a block, whole and here before it is begun. The ground's paint only takes the cells that are
    there, and leaves a missing or damaged one to a later refresh that no block of this process gets. Without the second
    archives, what the build leaves out stays missing."""
    import logging

    import blockworker
    import bnwt
    import cip
    import dmath
    import geodesy
    import mapcells
    import numpy as np
    import pools
    r = cip.any_reader()
    if r is None:
        return
    try:
        arch = r.archive().open("demand")
    except bnwt.Unavailable:            # (the build is refused, as the hello has said: what is on disk)
        return
    along = np.linspace(-half, half, 65)
    x, y = np.meshgrid(cx + along, cy + along)
    la, lo, _ = geodesy.EnuFrame(lat, lon).enu_to_geodetic(x.ravel(), y.ravel(), 0.0)
    # (the paint reads the land cover up to 11 m beside its points: surface.WARP_OCTAVES)
    pad = 16.0 / 111_000.0
    pad_lon = pad / max(0.01, dmath.cos(math.radians(float(np.abs(la).max()))))
    keys = list(mapcells.cells_for_points(la, lo, pad, pad_lon))
    own = [k for k in keys if arch.covers_xy((k.z, k.x, k.y))]
    r.fetch_squares(arch, [(k.z, k.x, k.y) for k in own], "demand")
    for k in own:
        r._cell_bytes(k, "demand")
    ground = getattr(blockworker._s, "surface", None)
    if ground is None:
        return
    layers = ("landcover", "land_use", "infrastructure", "roads")
    if not bnwt.ENV_OFF:
        ground.md.cells(keys, layers=layers, kind="demand")
        return
    # Without the second archives nobody brings what the build leaves out, nor what a road there needs of it: the block
    # goes on without it, as it did before, and is not kept (surfaceComplete, roadsComplete).
    for k in keys:
        for layer in layers:
            try:
                ground.md.cells([k], layers=(layer,), kind="demand")
            except pools.Abandoned:
                raise
            except Exception as e:
                if _no_memory(e) or _disk_full(e):
                    raise
                logging.getLogger("earthd.jobworker").debug("%s of %s: %s", layer, k, e)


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
    asks = os.environ.get("BNGEARTH_ASK_CELLS") == "1"
    if asks:
        _ask_for_cells()
    blockworker.init(a["cache_dir"], True, a["roads"], a["grading"], a["road_widths"], a["surface"], None,
                     a["log_level"], False, a["sea"], 0, None, a["gas_stations"], a["regional_poles"])
    s = blockworker._s
    maps = next((m for m in (s.md, getattr(s.surface, "md", None), getattr(s.sea, "md", None)) if m is not None), None)
    global _bring_cells
    if asks and maps is not None:
        _bring_cells = _cells_under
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
            "start_s": round(time.perf_counter() - t0, 3), **({"cells": _cells()} if asks else {}),
            **({"tags": _tags(maps)} if asks and env.get("BNGEARTH_ASK_TAGS") else {})}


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
    if _bring_cells is not None:
        with blockworker._abandon_check(session["out_dir"], aid):
            _bring_cells(lat, lon, cx, cy, a["size"] * heightmap.SQUARE / 2)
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
    kind = ("refused" if isinstance(e, Refused) else "supply" if isinstance(e, Lost) else "memory" if _no_memory(e) else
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
    if _questions.lost is not None:
        raise Lost(_questions.lost)
    try:
        done = pools._call(KINDS[head["kind"]], (head["args"], session), {})
    except Exception as e:
        if _questions.lost is None or _no_memory(e) or _disk_full(e):
            raise
        raise Lost(_questions.lost) from e
    if _questions.lost is not None:         # (whatever went on without it)
        raise Lost(_questions.lost)
    return done


_questions = None                   # this process's Questions, from main's start on
_bring_cells = None                 # (lat, lon, cx, cy, half): the map cells under a block, here before it is begun


def main():
    global _questions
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
    questions, session = Questions(outgoing), {}
    _questions = questions
    frames = _Frames(incoming, questions)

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
                questions.lose("the process ends")      # (the interpreter waits for the pools' threads)
                break
            questions.begin(head["n"])
            _done, data = answer(head["n"], lambda: _job(head, session))
            frames.busy = False
            questions.end(data)
    finally:
        serverlog = sys.modules.get("serverlog")
        if serverlog is not None:
            serverlog.shutdown()


if __name__ == "__main__":
    main()
