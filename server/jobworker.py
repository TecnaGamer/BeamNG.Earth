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
[16, file, block]: its files counted from the north-west, 120 in a row, and the file's blocks as rangeread.py has them;
"osmtags", the road tags (osmtagshards.py); "elevation", Mapterhorn's tiles (dem.py), zoom 0 to 16; "elevation-list",
[0, 0, 0], the release's file list; "elevation-sea", AWS's tiles where Mapterhorn has none. Of an elevation tile that
does not exist, the answer is its record in the miss index.

Nothing that arrives can run code: a kind is looked up in KINDS, each field is checked (init, build, survey), and
nothing is unpickled. The host names the files and removes them; this side only writes the ones it is told to, in the
session's folder. Offline only so far: a start with "offline": false is refused.
"""
import errno
import itertools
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
        self.short = None       # what ran out of memory in this job, though something may have gone on without it

    def begin(self, n):
        with self.turn:
            self.n, self.short = n, None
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


# ---- what a job may be asked with (the values: job_request.rs and worker_init.rs)

def _keys(args, spec):
    if type(args) is not dict:
        raise Refused("args is not an object")
    if set(args) != set(spec):
        raise Refused(f"missing or unknown fields: {', '.join(sorted(set(args) ^ set(spec)))}")


# What earthd.py decides once a run and its workers inherit. The first worker of a session decides (run: null) and
# answers with the values, null for one that is not set; the host gives them to every later worker of the session.
RUN = ("BNGE_PLAN_RUN", "BNGE_ROADSURF_T0", "BNGE_ROADZ_SESSION", "BNGE_DECISIONS", "BNGE_DEC_NS",
       "BNGE_LIDARZ", "BNGE_DEM_CDN", "BNGE_PAGES_SESSION", "BNGEARTH_CLIFF_CHOICES")


def _init_native():
    # Lazy until the channel descriptors have been moved. fast and earthfast
    # load without NumPy or any of the services configured by _early_environment.
    import fast
    fast.require(746, "offline worker startup")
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


def _leave_no_marks():
    """OpenStreetMap's whole files (osmtags, picnicsource) are not to be had here. The attempt would leave a note in the
    cache that they are unreachable, and a server that is online would not ask for them for an hour. So a version that is
    pinned stays in use, and without one the answer is the same without the note. It is said once, not for each cell."""
    import logging

    import netfetch
    import rangeread

    def pinned(fetcher, url, folder, kind, ttl_s, retry_s, what):
        try:
            with open(os.path.join(folder, "pinned"), encoding="utf-8") as f:
                etag, size = f.read().split("\n")[:2]
            if etag:
                return etag, int(size), retry_s
        except (OSError, ValueError):
            pass
        raise netfetch.Offline(f"offline: {url}")
    rangeread.pinned_version = pinned
    said = itertools.count()

    def once(record):
        if not str(record.msg).startswith("mapdata: OSM road tags of") or "Offline" not in record.args:
            return True
        return next(said) == 0
    logging.getLogger("earthd.mapdata").addFilter(once)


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
    _ask_for_tiles()
    _ask_for_cover()
    _ask_for_tags()


def _ask_for_elevation():
    """The same for the elevation (BNGEARTH_ASK_ELEVATION=1): the host writes the tiles, and the records that there is
    none, as dem.py does. dem.py keeps its own order of sources. Only a tile that does not come ends the job here, where
    dem.py would go on with coarser or other heights."""
    import dem
    import mtarchive
    import netfetch
    import revisit
    plain_raw, plain_decode, plain_list = dem.Dem._fetch_raw, dem.Dem._decode, dem.Dem._fetch_coverage
    plain_polar, plain_coverage = dem.Dem._polar_heights, dem.Dem._coverage

    def bring(store, archive, src, keys):
        """-> {key: its bytes, None: there is no such tile}."""
        got = {}
        for i in range(0, len(keys), Questions.KEYS):
            _questions.files(archive, keys[i:i + Questions.KEYS])
        for k in keys:
            z, x, y = k
            got[k] = store.disk.read(store._path(src, *k))
            if got[k] is None and not store.fetcher.miss_alive(store._miss(src, *k), src["url"].format(z=z, x=x, y=y)):
                raise _questions.lose("an elevation tile is not in the cache")
        return got

    def from_archives(store, keys, kind):
        return bring(store, "elevation", dem.MAPTERHORN, keys)

    def pack(store, z, x, y, kind):
        return from_archives(store, [(z, x, y)], kind)[z, x, y]

    def raw(store, src, z, x, y, url, path, miss, mk, kind):
        if src is dem.AWS:
            return bring(store, "elevation-sea", src, [(z, x, y)])[z, x, y]
        return plain_raw(store, src, z, x, y, url, path, miss, mk, kind)

    def decode(store, src, z, x, y, data):
        try:
            return plain_decode(store, src, z, x, y, data)
        except netfetch.BadResponse as e:       # (its file is dropped, so that the host brings it again)
            raise _questions.lose("an elevation tile is damaged") from e

    def file_list(store, stale):
        if stale is not None:                   # (an old list stays in use, as offline)
            return plain_list(store, stale)
        _questions.files("elevation-list", [(0, 0, 0)])
        try:
            path = os.path.join(store._src_dir(dem.MAPTERHORN), dem.mtrelease.LIST_NAME)
            body = mtarchive._read_capped(path, mtarchive.LIST_MAX_BYTES)
            return (body, *store._read_coverage(body))
        except (OSError, ValueError) as e:
            raise _questions.lose("the list of the elevation's files cannot be read") from e

    def coverage(store, field="index"):
        """Without the list (Windows: its file held by another program) each tile would be tried."""
        got = plain_coverage(store, field)
        if dem._coverage["index"] is None:
            raise _questions.lose("the list of the elevation's files cannot be read")
        return got

    def polar(store, lat, lon, zoom, *, cached_only=False):
        before = revisit.thread_faults()
        got = plain_polar(store, lat, lon, zoom, cached_only=cached_only)
        # (it would be taken for sea, and so would the part of a file that is listed and not there)
        if not cached_only and (got is None or revisit.thread_faults() != before):
            raise _questions.lose("the elevation near the poles is not downloaded")
        return got
    dem.Dem._from_archives, dem.Dem._download_pack, dem.Dem._fetch_raw = from_archives, pack, raw
    dem.Dem._decode, dem.Dem._polar_heights = decode, polar
    dem.Dem._fetch_coverage, dem.Dem._coverage = file_list, coverage
    # (is there lidar? The host brings the tile itself, and not what an archive's directories say)
    dem.Dem._archive_lidar = lambda _store, _kids: None


def _note_cut_roads():
    """_cut: the cells whose roads were taken though a long one is cut short there, its bridges in the wrong place
    (mapdata._placed), because Overture's own tiles are not to be had."""
    import mapdata
    plain = mapdata.MapData.layer_arrays

    def layer_arrays(maps, key, layer, kind="demand"):
        got = plain(maps, key, layer, kind)
        if layer == "roads":
            k = mapdata._key(key)
            whole = got[1] or isinstance(got[0], mapdata.StandIn) or maps._good(k, layer, got[0])
            (_cut.discard if whole else _cut.add)(k)
        return got
    mapdata.MapData.layer_arrays = layer_arrays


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


def _put_no_file_short():
    """The same for each file that Python code puts in its place: seacarve, for one, goes on without heights that it
    could not read and keeps its cell for all later sessions, with a lake missing."""
    import contextlib
    import pools
    import staging

    def whole(put):
        def guarded(tmp, *args, **kw):
            if _questions.lost is not None:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
                raise pools.Abandoned()
            return put(tmp, *args, **kw)
        return guarded
    os.replace, staging.replace, staging.replace_cached = map(whole, (os.replace, staging.replace,
                                                                      staging.replace_cached))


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
                _questions.short = e            # (mapdata takes a neighbour cell without its tags after any error)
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


def _keys_under(lat, lon, cx, cy, half):
    """The map cells under a block. The paint reads the land cover up to 11 m beside its points (surface.WARP_OCTAVES)."""
    import dmath
    import geodesy
    import mapcells
    import numpy as np
    along = np.linspace(-half, half, 65)
    x, y = np.meshgrid(cx + along, cy + along)
    la, lo, _ = geodesy.EnuFrame(lat, lon).enu_to_geodetic(x.ravel(), y.ravel(), 0.0)
    pad = 16.0 / 111_000.0
    pad_lon = pad / max(0.01, dmath.cos(math.radians(float(np.abs(la).max()))))
    return list(mapcells.cells_for_points(la, lo, pad, pad_lon))


def _cells_under(lat, lon, cx, cy, half):
    """The map cells under a block, whole and here before it is begun. The ground's paint only takes the cells that are
    there, and leaves a missing or damaged one to a later refresh that no block of this process gets. Without the second
    archives, what the build leaves out stays missing."""
    import logging

    import blockworker
    import bnwt
    import cip
    import pools
    r = cip.any_reader()
    if r is None:
        return
    try:
        arch = r.archive().open("demand")
    except bnwt.Unavailable:            # (the build is refused, as the hello has said: what is on disk)
        return
    keys = _keys_under(lat, lon, cx, cy, half)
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
    _leave_no_marks()
    _note_cut_roads()
    asks = os.environ.get("BNGEARTH_ASK_CELLS") == "1"
    heights = os.environ.get("BNGEARTH_ASK_ELEVATION") == "1"
    if asks or heights:
        _keep_nothing_short()
        _put_no_file_short()
    if asks:
        _ask_for_cells()
    if heights:
        _ask_for_elevation()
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

def _request(args, places=None):
    # Import only after the worker has set its environment.
    import earthd
    import fast
    import heightmap
    fast.require(746, "offline jobs")
    fast.require_abi("JOB_REQUEST_ABI", 1, "offline jobs")
    native = fast._ef
    _keys(args, native.JOB_SURVEY_KEYS if places is None else native.JOB_BUILD_KEYS)
    try:
        if places is None:
            return native.job_survey(args, earthd.BLOCK_SIZES)
        return native.job_build(args, earthd.BLOCK_SIZES, heightmap.Q_LADDER, places)
    except ValueError as e:
        kind, value = e.args
        if kind == "field":
            raise Refused(f"{value}: {args[value]!r:.80} is not allowed") from None
        if kind == "size":
            raise Refused(f"size: {value} is not one of {earthd.BLOCK_SIZES}") from None
        if kind == "q":
            raise Refused(f"q: {value} is not a height step") from None
        if kind == "names":
            raise Refused("name, ter_name: not this block's") from None
        if kind == "aid":
            raise Refused(f"aid: {value} is another place") from None
        raise


def build(args, session):
    """blockworker.build: one terrain block's files in the session's folder. -> its record."""
    import blockworker
    import heightmap
    aid, lat, lon, zoom, q, cx, cy, size, name, ter_name, provisional, ground_at = _request(args, session["places"])
    half = size * heightmap.SQUARE / 2
    if _bring_cells is not None:
        with blockworker._abandon_check(session["out_dir"], aid):
            _bring_cells(lat, lon, cx, cy, half)
    info = blockworker.build(aid, lat, lon, zoom, q, cx, cy, size, session["out_dir"], name, ter_name,
                             fuel_pads=[], provisional=provisional, ground_at=ground_at)
    # (the deck seat, for a quicker rebuild of the same block: bytes and arrays, which no frame carries; without it the
    # seat is solved again, with the same result)
    info.pop("seatKept", None)
    cut = list(_cut)
    if cut and any(abs(c.x - k.x) <= 1 and abs(c.y - k.y) <= 1 for k in _keys_under(lat, lon, cx, cy, half) for c in cut):
        info["roadsComplete"] = False       # (the host's log says that map data was missing)
    return info


def survey(args, session):
    """An anchor's height step and elevation zoom, as earthd.Server.anchor_q and new_anchor choose them."""
    import blockworker
    import dem
    import earthd
    import geodesy
    import heightmap
    lat, lon, size = _request(args)
    frame = geodesy.EnuFrame(lat, lon)
    return {"q": earthd.survey_q(frame, blockworker._s.dem, size * heightmap.SQUARE),
            "hm_zoom": dem.zoom_for(lat, 1.25, dem.FINE_ZOOM)}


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
    if _questions.short is not None:
        raise _questions.short
    return done


_cut = set()                        # map cells whose roads are cut short (_note_cut_roads)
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
