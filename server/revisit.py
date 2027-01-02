"""The revisit cache: what was built for an anchor kept on disk by the anchor's place, so a place visited again (a game
started where it was left, a teleport back) loads it instead of building it again. Teleport anchors sit on a grid
(the mod's geodesy.snapAnchor), so the same place gets the same frame, and what was built in it fits again.

An item is one record in a pack file (revisitpack.py, since 2026-11-11: each process appends to its own; one zstd
frame a record): its named blobs and its JSON data; the callers take the session's names out and put them back. The
zips of before (one a file, deflated) are still read, and a zip read is moved into a pack (and removed). Cut back at
the server's start (prune: the oldest packs, zips and kept files first) like the other caches.

Only a complete build is kept: one during which nothing it read failed or was not there yet (a download that failed,
a map cell that could not be read, land cover or land use not cached yet, the lidar rule for want of the lidar: those
builds leave things out and would be kept so). fault() marks that for the builds that read it: each build runs in its
own scope (scope() / begin(): the thread it runs in, the pool tasks it submits, the results of other tasks it takes:
task()), and is kept when its scope has no fault (Build.complete). A fault in a thread no scope covers (a background
thread of its own) is the process's: every build running then is not kept. Until 2026-11-13 every fault was the
process's: on a first visit the lidar rule's (roads.level_ranges, 100k-500k a visit) and the worker processes' other
threads' kept nearly nothing, and a place was warm only on its third visit.

The key holds the server's code (code_key: a hash of its source files and native module), so any change to how things
are built starts afresh.

Where each item stands (the map's cache view, covermap.py): store(..., where=where(...)) also appends one line to this
process's revisit/where/<pid>_<start>.tsv (one os.write under O_APPEND: whole lines, and only this process writes
the file; the handle closes after each append so Windows can remove an idle cache): the code_key, the settings it was
built with (sig(): one short hash per setting, compared with earthd.Server.world_signature()), kind, key, the anchor
and the item's box in degrees. compact() (the server's start)
folds the files into one and drops the lines whose item is gone."""
import hashlib
import json
import os
import re
import struct
import threading
import time
import zipfile

import jobtrace
import revisitpack

ON = os.environ.get("BNE_REVISIT", "on") != "off"
SKIP = {k for k in os.environ.get("BNE_REVISIT_SKIP", "").split(",") if k}     # kinds left out (tests: "roads,far")
MAX_MB = float(os.environ.get("BNE_REVISIT_MB", "2000"))      # the cache's size, cut back at start (earthd)
revisitpack.CAP_BYTES = MAX_MB * 1e6
SUBDIR = "revisit"
CACHE_DIR = None            # the server's cache folder (blockworker._State, earthd.Server): stores without one at hand

WHERE_DIR = "where"
WHERE_KINDS = ("roads", "roadsg", "plans", "bldfar", "bldsky", "brfar", "bldpack", "bldhz", "fargeo", "far", "farfin")    # (cellfacts: per cell, no place)
NEAR_KINDS = ("roads", "roadsg", "plans")    # the drivable world (the road geotiles too); the others the distant view
COMPACTED = threading.Event()           # set once compact() ran in this process (covermap reads the files after it)
COMPACT_SOON = threading.Event()        # the map's cache view waits for COMPACTED: the start-up prune at normal speed
_START = int(time.time())

_faults = [0]
_code = []
_lock = threading.Lock()


_tl = threading.local()
_orphans = [0]              # faults in threads no build scope covers (the process's: every build running is not kept)
# BNGE_REVISIT_SITES=1 (debugging): where each build's faults came from (Build.sites, why_not) and the process's
SITES = bool(os.environ.get("BNGE_REVISIT_SITES"))
_orphan_sites = {}


class Build:
    """One build's faults (scope / begin): fault() in the thread it runs in and in the pool tasks it submitted or whose
    results it took (task). complete: none, and no fault of the process's (an uncovered thread's) meanwhile, and
    nothing it read expires (expires: until); kept_until() for a store that keeps an item only until then. local: a
    memo's own scope (scope(local=True)), no build: it holds back no fault of the process's (_uncovered)."""
    # (jt: BNGE_JOBTRACE's fault sites, set only with the trace on: jobtrace.fault_sites)
    __slots__ = ("n", "lidar", "orphans0", "sites", "until", "local", "jt")

    def __init__(self):
        self.n = self.lidar = 0
        self.local = False
        self.orphans0 = _orphans[0]
        self.sites = {} if SITES else None
        self.until = None

    @property
    def inputs_complete(self):
        return self.n == 0 and self.lidar == 0 and self.until is None

    @property
    def complete(self):
        return self.inputs_complete and _orphans[0] == self.orphans0

    def kept_until(self):
        """(keep, until): keep when nothing it read failed or was missing; until (unix s, or None) the time the first
        answer it was built on expires (expires()): store(..., until=until) keeps it only until then."""
        return self.n == 0 and self.lidar == 0 and _orphans[0] == self.orphans0, self.until

    def why_not(self):
        """Why it is not complete (BNGE_REVISIT_SITES: the sites), or "" when it is."""
        if self.complete:
            return ""
        if self.kept_until()[0]:
            return f"built on answers that expire at {self.until:.0f}"
        parts = [f"{k} x{v}" for k, v in sorted((self.sites or {}).items(), key=lambda kv: -kv[1])[:6]]
        if _orphans[0] != self.orphans0:
            parts.append(f"process x{_orphans[0] - self.orphans0}")
        return ", ".join(parts) or f"{self.n} faults, {self.lidar} lidar"


def _stack():
    st = getattr(_tl, "stack", None)
    if st is None:
        st = _tl.stack = []
    return st


def begin():
    """A new build's scope in this thread (end it with end(b), in the same thread): its Build."""
    b = Build()
    _stack().append(b)
    return b


def end(b):
    """b's scope ended (begin): b, its faults counted."""
    st = _stack()
    for k in range(len(st) - 1, -1, -1):
        if st[k] is b:
            del st[k]
            break
    return b


def depth():
    """This thread's open scopes (unwind)."""
    return len(_stack())


def unwind(n):
    """This thread's scopes past the first n closed (a job that raised before it ended its own: the next job of the
    thread must not run in them)."""
    st = _stack()
    del st[n:]


def scoped_call(fn, *a, **k):
    """(fn(*a, **k), its Build): fn run in a scope of its own (work handed to another thread: its faults read back)."""
    with scope() as b:
        return fn(*a, **k), b


def apart(fn, drop=None):
    """fn() in a build scope of its own that this thread's open scopes do not see while it runs; then its faults are
    theirs too (as if said in them), but for drop(fn's result) of its n (faults that result says were its own alone:
    tq532, a content built inside its skin's scope, short of its picnic tables only). A raise: all of them. No build
    scope open here: fn() as it is."""
    st = _stack()
    if _uncovered(st):
        return fn()
    saved = st[:]
    del st[:]
    b = begin()
    res, ok = None, False
    try:
        res = fn()
        ok = True
        return res
    finally:
        st[:] = saved
        d = 0
        if ok and drop is not None:
            try:
                d = max(0, min(int(drop(res) or 0), b.n))
            except Exception:
                d = 0
        n = b.n - d
        for x in saved:
            x.n += n
            x.lidar += b.lidar
            if b.until is not None:
                x.until = _min_until(x.until, b.until)
        if jobtrace.ON and (n or b.lidar):     # (BNGE_JOBTRACE: the faults handed on, at this call's file:line)
            jobtrace.fault_sites(saved, (Build, _Task), n + b.lidar)


def all_complete(builds):
    """Every Build of builds complete (saveable; None: no fault record, not complete)."""
    return all(saveable(b) for b in builds)


def saveable(b):
    """Rule K (tq265): bytes a render made may be kept for reuse (a revisit item, a memo) only with its fault record,
    complete: b its Build (scope / begin / received). None (not checked) is not saveable."""
    return b is not None and b.complete


def record(b):
    """b's fault record as plain numbers (n, lidar, until): what a value made in b's scope carries across a handoff
    (stamp; read back with received / taken): the faults of the process's uncovered threads meanwhile count
    (Build.complete)."""
    return int(b.n + (_orphans[0] - b.orphans0)), int(b.lidar), b.until


class Stamped(tuple):
    """A tuple result with its fault record (stamp): .revisit_faults pickles with it (a pool process's result)."""


def stamp(obj, b):
    """Rule K round 2 (tq265), carry: obj (a value made in b's scope that crosses into another: a pool process's
    result, a memo entry, a Built handed to a later render) with b's record (record); a tuple becomes a Stamped.
    The consumer takes it (received) inside the scope that keeps what it shapes."""
    if type(obj) is tuple:
        obj = Stamped(obj)
    obj.revisit_faults = record(b)
    return obj


def taken(rec):
    """A Build of a value's record rec (record; None: a value with no record, short: not checked is not kept), its
    faults also this thread's open scopes' (take): call it where the value is taken, inside the consuming scope."""
    n, lidar, until = (1, 0, None) if rec is None else rec
    own = _Task()
    own.n, own.lidar, own.until = int(n), int(lidar), until
    take(own)
    b = Build()
    b.n, b.lidar, b.until = own.n, own.lidar, own.until
    return b


def received(obj):
    """taken(obj's record): obj made in another scope or process (stamp: obj.revisit_faults)."""
    return taken(getattr(obj, "revisit_faults", None))


class scope:
    """with scope() as b: a build's scope (begin / end); b.complete after it. local=True: a memo's own scope round
    a read it keeps only when whole (tunnellids, tq433): it counts the faults, but in a thread no build scope covers
    they are still the process's at once, as with no scope (_uncovered)."""
    __slots__ = ("b", "local")

    def __init__(self, local=False):
        self.local = local

    def __enter__(self):
        self.b = begin()
        self.b.local = self.local
        return self.b

    def __exit__(self, *exc):
        end(self.b)
        return False


def _site():
    import sys
    f = sys._getframe(2)
    out = []
    while f is not None and len(out) < 2:
        name = os.path.splitext(os.path.basename(f.f_code.co_filename))[0]
        if name not in ("revisit", "netfetch"):
            out.append(f"{name}.{f.f_code.co_name}")
        f = f.f_back
    return "<".join(out) or "?"


def _uncovered(st):
    """No build scope covers this thread: none open, or only memos' own (scope(local=True))."""
    return not st or all(getattr(b, "local", False) for b in st)


def fault(lidar=False, here=False):
    """Something a build read failed or was not there yet (lidar: built on the lidar rule for want of the lidar): the
    builds whose scope this thread is in are not kept (and the thread's own count: thread_faults, thread_lidar_faults).
    In a thread no scope covers: the process's (every build running now), unless lidar or here: said where the short
    thing is read, in the reader's thread (the lidar rule in level_ranges, plans made short of something), so nothing
    else read it."""
    _faults[0] += 1
    if not lidar:
        _tl.n = getattr(_tl, "n", 0) + 1
    else:
        _tl.lidar = getattr(_tl, "lidar", 0) + 1
    st = getattr(_tl, "stack", None)
    orphan = not (lidar or here) and _uncovered(st)
    if orphan:                      # (the process's before any site lookup: another thread's build sees it at once)
        _orphans[0] += 1
    if st:
        site = _site() if SITES else None
        for b in st:
            if lidar:
                b.lidar += 1
            else:
                b.n += 1
            if site is not None and b.sites is not None:
                b.sites[site] = b.sites.get(site, 0) + 1
    if jobtrace.ON and st:          # (BNGE_JOBTRACE, tq457: its caller's file:line in each scope's sites, plan_end)
        jobtrace.fault_sites(st, (Build, _Task))
    if orphan:
        if SITES:
            k = (threading.current_thread().name.split("_")[0], _site())
            n = _orphan_sites[k] = _orphan_sites.get(k, 0) + 1
            if n == 1 or n % 100 == 0:
                import logging
                logging.getLogger("earthd.revisit").info("revisit: the process's fault x%d in thread %s at %s", n, *k)


class _Task:
    """A pool task's own faults (task): handed to the threads that take its result."""
    # (jt: BNGE_JOBTRACE's, set only with the trace on: its faults' sites (jobtrace.fault_sites) and its wait's name
    # (.kind), one slot: 8 bytes a task with the trace off)
    __slots__ = ("n", "lidar", "sites", "until", "jt")

    def __init__(self):
        self.n = self.lidar = 0
        self.sites = {} if SITES else None
        self.until = None


def _min_until(a, b):
    return b if a is None else a if b is None else min(a, b)


def expires(until, here=False):
    """What the builds whose scope this thread is in read is an answer that holds until `until` (unix s: a remembered
    miss, imagery's "nothing there", buildings.roof_photo_final): they are kept only until then (Build.kept_until,
    store(until=), load: an item past it is not there). In a thread no scope covers: a fault (fault(); nothing could
    carry the time), here: of no build but this thread's (fault(here=))."""
    st = getattr(_tl, "stack", None)
    if _uncovered(st):
        fault(here=here)
        return
    for b in st:
        b.until = _min_until(b.until, float(until))


def task(fn):
    """(fn wrapped, its faults) for a pool: fn runs in the submitting thread's scopes (a build's helper task) and its
    own (_Task), whose faults go to every thread that takes its result (bind: a shared download's other waiters)."""
    carried = tuple(getattr(_tl, "stack", None) or ())
    own = _Task()
    if jobtrace.ON:                 # (BNGE_JOBTRACE, tq449: its result's wait named by its function, bind)
        own.jt = jobtrace.task_sites(fn)

    def run(*a, **k):
        st = _stack()
        saved = st[:]
        st[:] = [*carried, own]
        try:
            return fn(*a, **k)
        finally:
            st[:] = saved
    import functools
    try:
        functools.update_wrapper(run, fn)      # (its name for the runtime profiler's job list)
    except (AttributeError, TypeError):
        pass
    return run, own


def take(own):
    """This thread took a result of a task with faults own (task): its scopes have them too (and its expiry), and its
    ordinary faults are its own count's (thread_faults: what this thread made with the result is short too, whatever
    scope is open, none included. tq456 F0: the keep tests read the thread's count, and a pool's fault never reached
    it). Its lidar rule faults stay the scopes' only, as before: a neighbour on the lidar rule is no input of what the
    taker makes (gradesep's spans, the cell's facts: tq411 decision D1)."""
    if not (own.n or own.lidar or own.until is not None):
        return
    if own.n:
        _tl.n = getattr(_tl, "n", 0) + own.n
    st = getattr(_tl, "stack", None)
    if not st:
        return
    for b in st:
        if b is own:
            continue
        b.n += own.n
        b.lidar += own.lidar
        b.until = _min_until(b.until, own.until)
        if b.sites is not None and own.sites:
            for k, v in own.sites.items():
                b.sites[k] = b.sites.get(k, 0) + v
    if jobtrace.ON:                 # (BNGE_JOBTRACE, tq457: own's fault sites in these scopes too, as its counts)
        jobtrace.take_sites(st, own, (Build, _Task))


def bind(fut, own):
    """fut (a concurrent.futures.Future of task's fn) hands own's faults to whoever takes its result or exception.
    BNGE_JOBTRACE (tq449): a plan window's thread blocked on it is in an f_<fn> wait (jobtrace.bound_wait)."""
    result, exception = fut.result, fut.exception

    def res(timeout=None):
        try:
            if jobtrace.ON:
                return jobtrace.bound_wait(getattr(getattr(own, "jt", None), "kind", None) or "f_job", fut,
                                           result, timeout)
            return result(timeout)
        finally:
            take(own)

    def exc(timeout=None):
        try:
            if jobtrace.ON:
                return jobtrace.bound_wait(getattr(getattr(own, "jt", None), "kind", None) or "f_job", fut,
                                           exception, timeout)
            return exception(timeout)
        finally:
            take(own)
    fut.result, fut.exception = res, exc
    return fut


def carry(n, lidar=0):
    """This thread takes the faults (thread_faults, thread_lidar_faults) a helper thread counted for work it did for it
    (grading's cells' bridge tables made side by side): its scopes too."""
    if n:
        _tl.n = getattr(_tl, "n", 0) + n
    if lidar:
        _tl.lidar = getattr(_tl, "lidar", 0) + lidar
    st = getattr(_tl, "stack", None) or ()
    for b in st:
        b.n += n
        b.lidar += lidar
    if jobtrace.ON and st and (n or lidar):     # (BNGE_JOBTRACE, tq457: this call's file:line, its n + lidar faults)
        jobtrace.fault_sites(st, (Build, _Task), n + lidar)


def faults():
    """Every fault of this process so far (tests, statistics; a build's own: scope / begin)."""
    return _faults[0]


def thread_faults():
    """This thread's faults (fault): what a computation done in this thread alone read short (roads._cell_ranges)."""
    return getattr(_tl, "n", 0)


def thread_lidar_faults():
    """This thread's lidar rule faults (fault(lidar=True)): built on the rule for want of the lidar."""
    return getattr(_tl, "lidar", 0)


def scope_short():
    """Has the innermost build scope open in this thread (the build being made now: roads' chain solve has one of its
    own) read anything short so far (a fault, the lidar rule's too, or a fault of the process's since it began: not
    Build.complete)? False with no scope open. subsea._final: a network's answer is final only when nothing its solve
    read was short."""
    st = getattr(_tl, "stack", None)
    return bool(st) and not st[-1].complete


_PRODUCES = re.compile(r"\brevisit\.(?:key|load|store)\(|\b_revisit_tile\(")
_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+([A-Za-z_]\w*)[\w.]*[ \t]+import\b|import[ \t]+([^#\n]+))", re.M)


# Modules that change how items are kept, not what they hold: left out of the key (a change of the pack format keeps
# the items; revisitpack reads its own files' versions)
STORAGE_ONLY = ("revisitpack",)


def source_closure(here):
    """The server modules (file names) whose code the cached items depend on: the ones that make or read them (a
    revisit.key / load / store or _revisit_tile call), and every server module they import, anywhere in their code (a
    function's own imports too), and so on. The rest (earthd, its pools and schedulers, the UI's helpers: ~25 of 118
    modules) changes nothing the cache keeps: an update of those alone kept every place's cache, where any change
    of any module made every place a first visit again (a dev build each push; 2026-11-02)."""
    srcs = {}
    for name in os.listdir(here):
        if name.endswith(".py"):
            try:
                with open(os.path.join(here, name), encoding="utf-8") as f:
                    srcs[name[:-3]] = f.read()
            except (OSError, UnicodeDecodeError):
                pass
    todo = [m for m, src in srcs.items() if m != "revisit" and _PRODUCES.search(src)]
    seen = set()
    while todo:
        m = todo.pop()
        if m in seen or m not in srcs:
            continue
        seen.add(m)
        for a, b in _IMPORT.findall(srcs[m]):
            for n in ([a] if a else [p.strip().split(" ")[0].split(".")[0] for p in b.split(",")]):
                if n in srcs and n not in seen and n not in STORAGE_ONLY:
                    todo.append(n)
    seen.add("revisit")
    return sorted(f"{m}.py" for m in seen)


def source_id(here):
    """The fingerprint of source_closure's files and the native module (a packaged app's REVISIT_ID, tools/build_app.py)."""
    h = hashlib.sha1()
    names = source_closure(here) + sorted(n for n in os.listdir(here) if n.startswith("earthfast"))
    for name in names:
        try:
            with open(os.path.join(here, name), "rb") as f:
                h.update(name.encode() + b"\0" + f.read())
        except OSError:
            pass
    return h.hexdigest()


SOURCE_ENV = "BNGE_SOURCE_ID"    # "stamp:source_id" the server's main process hands its workers (share_source_id)


def _source_stamp(here):
    """What tells this folder's sources apart without reading them: the name, size and write time of every .py and
    earthfast* file in it."""
    rows = []
    with os.scandir(here) as it:
        for e in it:
            if e.name.endswith(".py") or e.name.startswith("earthfast"):
                st = e.stat()
                rows.append((e.name, st.st_size, st.st_mtime_ns))
    return hashlib.sha1(repr((os.path.normcase(here), sorted(rows))).encode()).hexdigest()


def known_source_id(here):
    """source_id(here), taken from SOURCE_ENV when the main process made it from the very same files (their stamp),
    else made now. Reading and hashing every source and the native module took ~0.5 s of CPU in each worker process."""
    stamp, _, sid = os.environ.get(SOURCE_ENV, "").partition(":")
    try:
        if len(sid) == 40 and stamp == _source_stamp(here):
            return sid
    except OSError:
        pass
    return source_id(here)


def share_source_id():
    """Make this process's source_id known to the processes it starts from here on (SOURCE_ENV, inherited). Files that
    changed while they were read are not shared: each worker then makes its own, as before."""
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        if not any(n.endswith(".py") for n in os.listdir(here)):
            return
        stamp = _source_stamp(here)
        sid = source_id(here)
        if stamp == _source_stamp(here):
            os.environ[SOURCE_ENV] = f"{stamp}:{sid}"
    except OSError:
        pass


def all_source_id(here):
    """A fingerprint of every server source (server/*.py; CRLF read as LF: a Windows checkout is the same code): a
    packaged app's CODE_ID (tools/build_app.py), which blockcache's code id reads where no earthd.py is beside it.
    (Compute sharing v1's peerwork.source_id until 2026-11-16: the same bytes.)"""
    h = hashlib.sha256()
    for name in sorted(os.listdir(here)):
        if name.endswith(".py"):
            with open(os.path.join(here, name), "rb") as f:
                h.update(name.encode() + b"\0" + f.read().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


# BNE_* settings that change no item's content (the cache's own, how far ahead tiles are wanted): not build switches.
# BNE_NETSTATS_PROC: earthd sets it (the telemetry's download counts, a folder under the player's own cache) before
# its workers start, so every worker's keys held the cache folder's path and whether telemetry was on; the telemetry
# switch itself; the lidar's wait (a complete item is the same however long it waited). None may keep two computers'
# keys apart (decisions.py: items built on the project's machine are found under the player's own keys).
NOT_SWITCHES = ("BNE_CW_BUDGET_S",  # retired wall-clock solver budget
                "BNE_3DMR_LOD",      # only the road tile keys include the optional model LOD policy
                "BNE_REVISIT", "BNE_REVISIT_MB", "BNE_REVISIT_SKIP", "BNE_ROADS_SEND_M", "BNE_ROADS_DROP_M",
                "BNE_ROADS_LEAD_S", "BNE_ROADS_LEAD_M", "BNE_NETSTATS_PROC", "BNE_LIDAR_GAPS_WAIT",
                "BNE_TELEMETRY",
                "BNE_START_PRELOAD",        # (the level start's place loaded ahead or not, preload.py: caches only)
                "BNE_LANGUAGE",             # (PR #1484: the launcher's interface language, forwarded to the server; no world output)
                "BNE_NVDB_MARKINGS",        # road tile content keys include it only in Norway
                "BNE_NVDB_SIGNS",           # keyed only for Norwegian sign tiles
                "BNE_NVDB_WIDTHS_PERIOD",   # (the server's to its workers: in MapData.versions()' "nvdb_widths")
                "BNE_PHOTO_SURFACE",        # (retired 2026-11-26: a player's old setting is ignored, the default's keys)
                "BNE_ROADSYS_TUNNELS",      # (retired 2026-12-03, tq259 round 14: the record-built tunnels are removed;
                                            # nothing reads it, a leftover value keys as unset: the default's items)
                "BNE_ROADSHAPE_DEBUG",      # (v2 P2a's fork records written beside the build: nothing built reads them)
                "BNE_ROADSURF_V3_DEBUG",    # (v3 S1's lane graphs written beside the build: nothing built reads them)
                # (which process makes a cell's plans and road stage: the same plans, earthd.Server.plan_first,
                # plancache's stage_*)
                "BNE_FIRST_FANOUT", "BNE_STAGE_SHARE",
                # (an older version shown while this one is built: what is kept is this version's either way)
                "BNE_STALE_REVISIT", "BNE_STALE_DAYS",
                "BNE_ROAD_APPEARANCE",  # Explicitly keyed by the photo and textured far-tile builders.
                # (where the home cells' lane graphs and the decoded roads layers are kept and when they are written:
                # the same graphs and layers either way, roadsurf3.LANES_DISK, roadlayercache.ASYNC)
                "BNE_LANES_DISK", "BNE_ROADS_DEC_ASYNC",
                # (a reader of a layer whose ranges another thread is making waits for them, roads.RANGES_WAIT_S:
                # the maker's rows, ranges and facts either way; tq518's byte guard on and off)
                "BNE_RANGES_WAIT",
                # (where a cell's inputs are read from: its CIP cell holds the arrays its sources give, bit for bit,
                # cip.py; the weekly data builds a CIP build pins are keyed as such, MapData.versions(). Proof: the
                # portcheck corpus's plans and facts and the sessions' tiles identical with it on and the sources gone)
                "BNE_V2_CIP", "BNE_V2_CIP_URL", "BNE_V2_CIP_BUILD",
                # (winter W1, snow.py: a live 'snowstate' message only; snow never enters plans, cell facts, tiles or
                # the decision archives, ~/bnge-tests/winterplan/PLAN.md decisions. W2: the snow on the ground photos is
                # in the keys of the items it changes, the far tiles' textures and the blocks' base photos, as
                # snowcover.key_parts: a spec's hash of the band tables, the packs and the look's version, nothing
                # where no snow can lie. Anything else snow comes to change must carry its own spec part, snowcover.py)
                "BNE_WINTER", "BNE_SNOW", "BNE_WET_ROADS",
                # (the ice near the car, seaice.py: a live 'sea_ice' message only)
                "BNE_NEAR_ICE",
                # (the trees' leaf cycle, leafcycle.py: a field of the anchor's message only, the mod's trees by it)
                "BNE_LEAF_CYCLE",
                "BNE_SR16",                 # (in the trees' own key while on, Vegetation._ident: no other output has it)
                # (the live air traffic's test switch, airtraffic.TEST_ON: a hello flag for the mod, nothing built)
                "BNE_AIRTRAFFIC_TEST",
                # (local weather, snowfield.py and the later parts: live weather only; S1's snow photos are keyed by
                # their tables as W2's, snowcover.key_parts with the S1 tables' own marker)
                "BNE_LOCAL_WEATHER", "BNGE_SNOWPACK",
                # (the local road state L1, roadstate.py, and its dev-only synthetic fields: a skin's winter part is
                # in its own key, every level it read, snowroad.skin_key; nothing else reads them)
                "BNE_ROAD_STATE", "BNE_RS_FIELD",
                # (the launcher's notes for the updater, selfupdate.py: the AppImage's path and file, and that an update
                # restarted this copy. The server inherits them: keyed, the Linux app's first session after an update
                # kept its roads under keys no later one asked for, its road plans were lost each time its file was
                # replaced, and it shared none with other players' apps)
                "BNE_APP_PATH", "BNE_APP_ID", "BNE_UPDATER_RESTARTED",
                # (first ground first, firstground.py: when the near and far jobs start, in the server process alone;
                # what each makes, its inputs and its keys are the same)
                "BNE_FIRST_GROUND")


# BNGE_* settings that change what is built (the road revamp's R1 audit, 2026-11-16): keyed like the build switches
# (code_key, switches_key: the road tiles, the plans, the cell facts and the shared decisions' version key) whenever
# they are set. The other BNGE_* reads of the output modules change no output (tests/test_env_keys.py lists each with
# its reason and fails on a new one). BNGE_ONEWAY_JOINS=0: the one-way ends' lane joins off (the roads layer, so the
# facts and plans); BNGE_ROADS_IN_GROUND=0: the carriageway meshes in the road tiles (a helper's per-client setting is
# in the road tile's key too: blockworker._roads_tile_cached).
OUTPUT_ENV = ("BNGE_ONEWAY_JOINS", "BNGE_ROADS_IN_GROUND", "BNGE_ROADZ_TLM_URL")


# A switch keyed by its value: BNE_ROADSYS (the road rewrite) at off or shadow (M1: built again in the background and
# logged; nothing built or delivered reads it) changes no output and is no build switch; at heights (M2: today's deck
# builder and grading take its one profile per carriageway) and every later stage it is one (the tiles', plans' and
# facts' keys: switches_key, plans_switches_key; its version in SWITCH_VERSIONS).
# BNE_ROADSYS_AREAS (osmareas.py) at audit only reports how the road system's faces meet OSM's mapped road areas;
# at on the areas shape the carriageways (keyed, with the areas' build in MapData.versions()).
UNKEYED_VALUES = {"BNE_ROADSYS": ("", "off", "shadow"), "BNE_ROADSYS_AREAS": ("", "off", "audit")}
# On/off switches read as on at any of ON_VALUES (switch_on), off at OFF_VALUES or unset, and off with a warning at any
# other value: keyed only when on, and as "on" however it was spelt, so 1 and on share their items and an off or
# unrecognised value keys as the switch unset (BNE_ROADSYS_TUNNELS=1 was read as off but keyed apart: a whole playtest
# on its own keys with the record off, 2026-11-26)
ON_VALUES = ("on", "1", "true", "yes")
OFF_VALUES = ("", "off", "0", "false", "no")
ON_ONLY = ("BNE_MT_ENDPOINT", "BNE_MAPPED_FOOTPATHS", "BNE_NVDB_WIDTHS", "BNE_NORWAY_ROCK_PORTALS")
# The elevation's endpoint session (tq187): earthd's start sets BNE_MT_ENDPOINT (a token of its own) before any worker starts when the
# project's binding of Mapterhorn's regional archives is definitively absent (mtarchive.endpoint_session: its file 404 or
# invalid, none on disk). The live tile endpoint, whose release is unknown, then serves the deeper tiles as complete
# reads (dem.Dem._endpoint_standin) instead of faulting every build for good, and every item this process keeps is keyed
# apart as a build switch (code_key, switches_key, plans_switches_key: the plans, facts, tiles, blocks and shared
# archives' version key), so nothing made on the endpoint is ever found under the pinned release's keys. Frozen at its
# first read in a process (endpoint_session), and keyed_env reads that frozen value, so a process's keys and its
# elevation reader always agree.
# Session-local (tq187 review #4): the endpoint publishes no verifiable release, so a later start could meet another
# release's heights under the same keys (old plans and datum fits against fresh terrain at the seams). earthd's start
# sets the switch to a token of its own (new_endpoint_session_value: "s" and random hex), which keyed_value hashes as it
# is: every start's items have keys of their own, found again only within that start (its block processes inherit the
# token). The cost: an endpoint session starts cold each time (its cache's leftovers pruned with the rest); publishing
# the archives' binding ends endpoint sessions. A plain on value (tests, by hand) keys as "on": not session-local.
ENDPOINT_ENV = "BNE_MT_ENDPOINT"
_ENDPOINT_TOKEN = re.compile(r"s[0-9a-f]{16,64}")
_endpoint = []                          # [(on, token or None)] once read: frozen for the process
_endpoint_lock = threading.Lock()       # (not _lock: code_key and _switch_keys call keyed_env holding it)


def new_endpoint_session_value():
    """ENDPOINT_ENV's value for a new endpoint session: on, with this start's own token (its keys session-local).
    Random, never the time: it is in keys only, never in what a build makes."""
    return "s" + os.urandom(12).hex()


def mint_endpoint_token():
    """An explicit plain on ENDPOINT_ENV (BNE_MT_ENDPOINT=on) made this start's own token, as an auto-detected session's
    (new_endpoint_session_value): its keys session-local too, never another start's namespace (tq187 review round 2
    #4). A token value is replaced too (tq334 D2): a token the server's start finds came from elsewhere (a parent
    shell, an earlier start), and a new token keeps every item kept under an old one from ever meeting this start's
    answer ledger (demledger). Off is kept. The server's start only, before any key is made and before any worker
    starts (workers inherit the new token and never call this). Returns whether it changed."""
    v = os.environ.get(ENDPOINT_ENV, "").strip().lower()
    if not (_ENDPOINT_TOKEN.fullmatch(v) or v in ON_VALUES):
        return False
    os.environ[ENDPOINT_ENV] = new_endpoint_session_value()
    return True


def _endpoint_state():
    with _endpoint_lock:
        if not _endpoint:
            v = os.environ.get(ENDPOINT_ENV, "").strip().lower()
            tok = v if _ENDPOINT_TOKEN.fullmatch(v) else None
            _endpoint.append((tok is not None or switch_on(ENDPOINT_ENV), tok))
        return _endpoint[0]


def endpoint_session():
    """Does this process read Mapterhorn's live endpoint as complete tiles, its items keyed apart (ENDPOINT_ENV)?"""
    return _endpoint_state()[0]


def endpoint_token():
    """This endpoint session's token (session-local keys), or None (no session, or a plain on value)."""
    st = _endpoint_state()
    return st[1] if st[0] else None


def switch_on(name, log=None):
    """Is on/off switch name (an environment variable) on: one of ON_VALUES? An unrecognised value is off, with a
    warning on log."""
    v = os.environ.get(name, "").strip().lower()
    if v in ON_VALUES:
        return True
    if v not in OFF_VALUES and log is not None:
        log.warning("%s=%r is not a recognised value (on: %s; off: %s): read as off", name, os.environ.get(name),
                    "/".join(ON_VALUES), "/".join(v_ for v_ in OFF_VALUES if v_))
    return False
# Switches keyed only when off, and then as "off" whatever its spelling ("OFF", " 0 ", "false"): BNE_GEN_GROUND
# (genground.py, its OFF_VALUES the same): the generated ground is the default since 2026-11-27, so unset and every
# other value ("on", "1", "enabled") are the default's keys, and the settings page's Aerial photos one namespace.
KEYED_ONLY_OFF = {"BNE_GEN_GROUND": ("off", "0", "no", "false"),
                  "BNE_DECK_PIECES": ("off", "0", "no", "false"),
                  # (on by default: a rail bridge's piers kept off a motorway's verge, railways.PIER_SHOULDER_ON)
                  "BNE_PIER_SHOULDER": ("off", "0", "no", "false"),
                  # (on by default since 2026-12-28: LINZ's aerial photos in imagery.DEFAULT_CHAIN, which asks keyed_env)
                  "BNE_NZORTHO": ("off", "0", "no", "false")}


def keyed_env(k):
    """Is environment variable k part of the build switches' hash (code_key, switches_key)?"""
    if k == ENDPOINT_ENV:
        return endpoint_session()
    if k in ON_ONLY:
        return switch_on(k)
    if k in UNKEYED_VALUES:
        return os.environ.get(k, "").strip().lower() not in UNKEYED_VALUES[k]
    if k in KEYED_ONLY_OFF:
        return os.environ.get(k, "").strip().lower() in KEYED_ONLY_OFF[k]
    return (k.startswith("BNE_") and k not in NOT_SWITCHES) or k in OUTPUT_ENV


# A switch whose meaning changed after it could have been run (on dev, by a tester, in a pack): its value is keyed with
# this version, so the plans, facts, packs and shares made under its old meaning miss rather than mix with the new ones
# at their seams. Only where it is set: the default namespace (the switch unset) keeps its keys. BNE_LEVEL_SPACING 2:
# the clearance study's class table (4.9 / 4.5 / 4.0 / 2.5 / 6.0 m) and its use by the underpass dips and the measured
# decks (2026-11-17); 3: its approach fills ask the chain's railways their own clearance (Codex round 3); 4: the
# deck, its approach fills and the dips under it ask one target, the whole chain's; 5: one target per crossing, its
# own road's class (roads.crossing_clear), for the deck, its approach fills, the dip under it and a stack's lower part
# (2026-11-18). The
# ski-ramp switches at their Codex review meanings (2026-11-17): BNE_FAST_DECK_GROUND 2 (a fast deck beside a ramp
# caps its fill too), BNE_UNDER_SPEED 2 (motorways and trunks only, a joined dip ending before its junction),
# BNE_FAST_GAP 4 (each landing's own approach on the map's own lines, its samples taken by their road, round 5), 5
# (its samples taken by their own ground piece, never behind the deck end: the self-run reviews of round 5).
# BNE_RACEWAY_DIG 2: the joins (a raceway ending on another gives way to it), the band on the sampled lines, the
# rounded dug floor (2026-11-17). BNE_DIRT_BUMP / BNE_DIRT_BANK 2 (Rough dirt roads): their random numbers from
# earthfast.DirtNoise (integer splitmix64, the same on every platform), no longer numpy's Generator (2026-11-18).
# BNE_DECK_STRUCT 1: the road revamp's structures (track RS) at step S1, shadow only (structures.py: a JSON per chain,
# no output change); each later step bumps it. 2 (S2a): the chain closure holds every pair that could be one structure
# (structures.touch, 6 m: more parts can share a chain solve), unique members, OSM layer levels, the JSON only from the
# published solve, written in the background. 3 (S2a fix): the closure's halo reaches the widest deck the kernels take
# from either side (structures.HALF_MAX_M, half widths capped there), its cells budgeted apart from the chain's own
# (roads.CHAIN_HALO_CELLS): other chains and window caps. 4 (S2b part 1): chain discovery as a fixpoint of the complete
# local set (roads.BridgeProfiles._closure: other chains and window decisions), window solves publish only pieces of
# capped chains, the JSON carries the joint heights (earthfast.structure_heights). 5 (S2b part 2a): BNE_DECK_STRUCT=abut,
# the plans give the decks of one structure side by side one abutment height per common end (grading._pin_struct_ends,
# earthfast.structure_abutments; plancache.plans_format ".ds5"); shadow unchanged. BNE_LEVEL_SPACING 5: one clearance per crossing from its own road's class.
# BNE_ROADSHAPE 1 (road revamp v2 P1b, decks): a simple structure's decks on the road's smooth line, skewed and buried
# ends, banked with a banked road (roadshape.py; the plans keep a banked road's bank onto such a deck); BNE_DECK_SKEW
# 1: its skew part (on with decks unless off). BNE_ROADSHAPE 2: which decks are simple is one rule for the deck and
# the plans (roadshape.part_simple: bounded, from the map round the structure), never the chain's group.
# BNE_ROADSHAPE 3 (P2b, sheet): an exit off a bridge one deck with its road (roadshape.deck_sheets: the union slab, the
# branch pinned to the through deck's heights, no junction pad at the fork); sheet's tiles were decks' before.
# BNE_ROADSHAPE 4 (P2c, sheet): the union ends where the heights part when the edges' split fails the height tests;
# the split vertex from the fork's record alone (not the tile's lane shifts); a fork's pad kept for an arm not in it.
# BNE_ROADSHAPE 5 (P3b, profile): the joint profile BUILT (roadshape.profile_built: deck heights from the solve, the
# plans' second stage pinned from its approaches, grading._Planner._pinned); sheet and decks unchanged.
# BNE_ROADSHAPE 6 (P3c, profile): the pins read every 0.25 m off the abutments, shared by distance and along the road;
# an approach reaching another deck end within 2 anchors one member; the steep-road C1 tolerance (earthfast 523).
# BNE_ROADSHAPE 7 (sheet): a branch's road surface on an exit union's slab drawn roadmesh.NOSLAB_LIFT over its through
# road's (the union's chunks from the fork's record, "noslab"; revampfix).
# BNE_ROADSHAPE 8 (P3d, profile): the solve holds twin decks, deck ends at one junction across OSM levels and the ground
# under the chain's decks (earthfast 534); coplanar decks running along each other drawn as one surface
# (roadmesh.trim_overlaps coplanar). Sheet and decks unchanged.
# BNE_ROADSHAPE 9 (P3e, profile): a deck over another along it held as twins are, a twin run held whole once seeded
# (earthfast 536); the coplanar trim on one seam, where both surfaces meet, past chunk ends inside a part
# (deck_trim_coplanar); a branch's surface in its union laid on the through deck's; union decks' rows unsimplified.
# BNE_ROADSHAPE 10 and BNE_ROADSURF_V3=surface 8 (2026-11-22): the fork records' and the v3 lane graph's segment
# windows never hold a road both whole and as its lane sections (roadshape.whole_or_sections).
# BNE_ROADSURF_V3=surface 10 (2026-12-22; 9 is the bridge batch's): a divided road's widths from the carriageway beside
# it, never the next piece of its own, their room shared by lanes (earthfast roadnet::dualpair), its decks as wide as its
# ground; a road's copy without a lane count takes the one mapped in its home cell (roads._home_lanes); a street's width
# runs into the next one's across a change of class (roads.THROUGH_CLASSES); a minor street between houses far apart keeps
# nearer its class's width (roads.MEASURE_PAST_SHARE).
# BNE_ROADSURF_V3=surface 14 (2026-12-27): an exit's or entrance's painted gore ends where
# the mapped branch has turned away (lanes.rs gore_open).
# BNE_ROADSHAPE 11 (2026-11-25, earthfast 627): the deck ends' skew only as the abutment of a short structure's
# crossing (roadshape.SKEW_SPAN_MAX_M / SKEW_SET_MAX_M / SKEW_MIN_DEG: the deck-end skew audit), the mapped waterways
# crossed lines too, the US bridge inventory's skew first where a record matches (nbiskew.py, its build in the map
# data's versions).
# BNE_ROADSYS 1 (heights, M2, 2026-11-22): the one profile per carriageway in today's decks and as the plans' terrain
# targets (roads.BridgeProfiles._chain_solve, roadsys.chain_heights; earthfast 600).
# BNE_ROADSYS 2 (heights, M3, 2026-11-22): crossings beside a deck no floor, a branch past its nose on its trunk, the
# active set's releases, floors with today's headroom and the deck's own drawn depth (drawn so too), terrain targets
# only round deck ends and floors, chains lifted onto their abutments' approach fills (earthfast 602).
# BNE_ROADSYS=structures 1 (M3 structures, 2026-11-22): heights, the ground under the decks' ground ends dropped and
# the decks' exact variants rebuilt round them on each anchor's lattice (earthfast 603); keyed as "2s1" (heights'
# version and its own).
# BNE_ROADSYS=surface 1 (M4 surface, 2026-11-22): structures, and the decks drawn from the road system's own faces
# (roadsys.deck_faces, earthfast 606); keyed as "2s1u1" (structures' meaning and its own); its plans are heights' own.
# BNE_ROADSYS_XSEC 1 (2026-11-22): the road system's cross-sections from OSM's street tags (parking, cycle and bus lanes,
# shoulders, mapped carriageway widths; native/roadsys xsec.rs XSEC_FORMAT 1, earthfast 610).
# BNE_ROADSYS 3 (heights, M5, 2026-11-24): twin decks side by side take one height, a structure going on past a
# stroke's end (another deck, a nose) is no abutment for its chord or its deck-over-ground limit, a measured deck keeps
# its measured clearance over the road under it (no dig), measured decks held to their measurement, a chain's end on
# another deck of the chain is no abutment (earthfast 623, QP_FORMAT 6).
# BNE_ROADSYS=surface 2 (M5): the decks' free edges widened to any structure's mapped paved width (not only their own
# stroke's, up to 8 m), twins found across their widened gaps.
# BNE_ROADSYS 4 (M5 round 2, the user's decisions 2026-11-24): the mapped bridge ends (the map's tags, not the deck
# builder's lengthened ranges) for the structures and the hand-over; clearances by the lower road's class and maxheight
# signs, the road under cut up to 5 m; each structure's own depth by its design and span (earthfast 626, QP_FORMAT 7).
# BNE_ROADSYS=surface 3: decks drawn their whole depth, the lengthened stretch past a mapped end drawn as ground road.
# BNE_ROADSYS=surface 4 (earthfast 627): the deck ends skewed by the deck-end skew rule (native/roadsys skew.rs: the
# hand-over's ends, the faces' end rows, the ground roads' ends there), the waterways and the bridge inventory read.
# BNE_ROADSYS=surface 5: a twin's median fill to the middle measured per vertex (the two halves no longer overlap).
# BNE_ROADSYS_TUNNELS 1 (T1, earthfast 629, the tunnel plan approved 2026-11-25): the tunnels from the road system's
# record (floors from the one profile, sections never open for want of cover, portals and holes only where a tube
# enters a hill; tunnelrec.py).
# BNE_ROADSYS=surface 6 (earthfast 630): the ground under a deck at most at its soffit less 0.3 m (roadsys.ground_cut,
# native/roadsys ceil.rs; the terrain blocks, skins and content ground from the published decks' heights).
# BNE_ROADSYS=structures 2 (earthfast 630): the roads meeting a deck end's short approach at its far end (a junction at
# the end: a roundabout's ring) are the end's own for its drop (native/roadsys handover.rs End.junction), not roads under.
# BNE_ROADSYS_TUNNELS 2 (earthfast 631): the record's portals dig the approach to the floor (no lift of the floor onto
# the plans' ground), twin tunnels held at one floor, a twin tube only where both carriageways run side by side.
# BNE_ROADSYS_TUNNELS 3 (earthfast 636): a lid under a road crossing over the tube stays a lid however short (where
# the road's lowest lid fits); twin floors at one height cut on one seam (roadmesh.trim_overlaps); a cover's followed
# top under the ground, read past its sides (portals); round a tunnel the record does not build (under water) the
# terrain targets as without the record (roadsys.pins_near legacy); twins paired by the record's rule only when both
# are the record's.
# BNE_ROADSYS=surface 7 (M5 round 5, earthfast 632): the ceiling counts a ground road or railway beside a deck within the
# deck's own need (ceil.rs allow), not the read's deepest deck's, so each caller reads the decks near its own points
# (roadsys.ceil_of_cell's box) and a node's value is the same whichever box asked.
# BNE_ROADSYS=surface 8 (M5 round 5): the ceiling keeps the ground under every railway the rail tiles draw on the
# ground (roadsys._ceil_rails: a short rail tunnel under a road bridge too).
# BNE_ROADSYS=surface 9 (M5 round 7): a cell's pins planned in one batch each take their own landings
# (grading._landings_each), not the batch's union with other cells' copies of a deck end.
# BNE_ROADSYS=surface 10 (M5 round 7): each deck end's landing from the copy of the cell the end lies in
# (grading._landings_in), whichever cells were read round the points.
# BNE_ROADSYS_TUNNELS 4 (T1 round 4): round a record fallback (a short or failed square, an unmatched vertex: the
# network on the legacy solve) the terrain targets as without the record too (TunnelProfiles.feature_legacy); a
# network of service ways the ground never covers (a building passage, a car park's lower deck) is a covered way at the
# street's level, left on the legacy solve (tunnelrec._covered_way).
# BNE_ROADSYS_TUNNELS 5 (T1 round 5, earthfast 654): legacy per tunnel: each tunnel range on a terrain target line's
# stroke on its own (roadsys tunnel_lines / roadsys_pins_legacy), and TunnelProfiles.feature_legacy asks only about
# the tunnel at the point (a feature can be several tunnels: I-395's motorway).
# BNE_ROADSYS_TUNNELS RETIRED (tq259 round 14, 2026-12-03, after Codex r259k: THE CUT): the record-built tunnels are
# removed from the server (tunnelrec.py, roadsys.TUNNELS, the record's pins, portals and holes): every tunnel is
# TunnelProfiles' own solve. The switch is read by nothing and is no build switch (NOT_SWITCHES); it has no version
# (its .rst plan key part is gone with it: no output had it with the switch off). The notes 1-5 above are history.
# BNE_ROADSYS=surface 11 (M5 round 7): ... the end at its 0.1 m key and its direction to 1e-4 instead, the same
# whichever cells were read, and a batch of pins planned with the union's landings again (9's per-part landings and
# 10's reads of every end's own cell cost 2-5x the CPU where the map's reads are short and never kept).
# BNE_ROADSYS=surface 12 (M5 round 8, earthfast 643): a short chain keeps its profile's deck end where the plans' ground
# past it lies more than 0.75 m off, and its approach is ramped to it at its class grade, ending short of its first
# junction (roadsys._keep_ends, pins_near's ramps; native/roadsys endmatch.rs kept_ends / approach_run / ramp_dz).
# BNE_ROADSYS=surface 13 (M5 round 8, earthfast 643): a road's plans read the surface model's ground plus the ground
# filter's cut where that cut is the road's own embankment (grading._Planner._embank_obs, earthfast embank_lift).
# BNE_ROADSYS=surface 14 (M5 round 8): a kept deck end wholly or not at all, never on a link; the embankment in the plans'
# ground itself (embankfield through plan_elev, BNE_ROADSYS_EMBANK=on), not in the plans' obs.
# BNE_ROADSYS 5 (tq238, earthfast 686, QP_FORMAT 9): a crossing's floor held over the whole crossed face (685 changed
# the heights and left this at 4), its face floors at matching points of the two roads (a skewed crossing).
# BNE_ROADSYS 6 (tq238 F2, earthfast 686): the crossed faces' edges are holds of a dropped deck end too (square.rs
# SqStroke.floors, chain_heights' holds): the drop stops at the face's near edge, not at the crossing's centre.
# (Cut in tq259 r15, Codex r259m P2-2: the holds were not derived from the face constraints the solve admitted.)
# BNE_ROADSYS 7 (tq240 S1, earthfast 687): the ground at a floor's lower road is dug to the profile also inside the
# reach of that road's own structure end (square.rs dig_w); a deck end's abutment ground is the dug one (chain_heights).
# BNE_ROADSYS 8 (tq240, earthfast 688): not round a deck end at a tunnel's mouth (square.rs keep), and a deck end's
# abutment ground is the plans' again (687's chain_heights end dig taken out: decks brought down onto lanes under them).
# BNE_ROADSYS 9 (tq240 Codex r240c, earthfast 689): the kept deck ends found after the solve (square.rs keep_ends: own
# tunnel's mouth, or a deck-tunnel joint at a node), the record mouth's dig never kept away (dig_w = max), SQ_FORMAT 4.
# BNE_ROADSYS 11 (tq252, earthfast 690; 10 is roads-worse-fix's, tq238 B: whichever lands second renumbers): no dig
# credited to a floor at a deck's landing (prof.rs landing_dig, QP_FORMAT 10), dig pins tapered at most 8 % (R2).
# (R2 cut in tq259 r15, Codex r259m P2-1: the pins take the plans' 12 m taper again.)
# BNE_ROADSYS 15 (tq255, Codex r252r; earthfast 694): pins_near's members a property of the line, not of the query box
# (a line that can dig is one member wherever the box cuts it, ordered by its identity); the landing's knot bounds also
# where only the face is in it. Renumbering: roads-worse-fix holds earthfast 693 / BNE_ROADSYS 14 / SQ_FORMAT 5; the
# branch landing second takes numbers above the other's.
# (tq259 r15, Codex r259m: R2, the face-edge holds and 15's line membership cut (membership back to the per-run rule
# and byte dedup; P2-3: identity membership counted a seam packet both squares emit twice). Kept vs 11: R1, the
# landing's knot bounds (QP_FORMAT 11). Output differs from 87485f12d's; 15 stays a branch number, the merge takes 17,
# a number no build of either branch keyed.)
# BNE_ROADSYS 16 (tq259 Codex r238c / d259, earthfast 695; roads-general-rule renumbers above, 17): a portal at the
# mapped tunnel end (rule P's move shelved), each part end a portal only where it owns the record's portal, the stub
# rule in the record, one legacy question per tunnel range, nodes over 16 arms keep nothing, floors in the square key.
# (tq259 rounds 13-18 keep this 16, no new number; round 18 cut the joint floor rule: the floor is dev's in every mode)
# BNE_ROADSYS 15 (tq257 Codex r238b, earthfast 694; roads-general-rule renumbers above, 16): one pairing rule at a
# node (the active mouths by the legacy flags first, then a maximum matching of deck arms to mouth arms), one legacy
# question per tunnel end (feature just inside it, its mapped point), the ramp hand-over only with traffic passing.
# BNE_ROADSYS 14 (tq255 Codex r238a #3, earthfast 693): a tunnel flagged legacy takes its mapped mouth's keep (each keep
# entry tagged with its tunnel), a crossing low at a record mouth's station stays a crossing low (SQ_FORMAT 5).
# BNE_ROADSYS 13 (tq255 Codex r238a, earthfast 692; 10 was B, 11 / 12 are roads-general-rule / waterfloor): a joint is one
# deck arm and one tunnel arm (most opposite first, one-way flow passing), a ground road keeps only handing over to that
# deck, a side tunnel no longer hides a portal (tunnel_goes_on), a loop's ends read per end.
# BNE_ROADSYS 17 (tq265 friday merge of roads-general-rule's 15 and roads-worse-fix's 16, earthfast 697): both change
# the heights output; 17 was never keyed by a build of either branch. BNE_ROADSYS_TUNNELS dropped (the record-built
# tunnels removed in roads-worse-fix round 14: NOT_SWITCHES there). No tunnel plan key.
# BNE_ROADSYS 18 (QP_FORMAT 12, SQ_FORMAT 8; the bridge batch, 2026-12-22):
#  - a structure is drawn no deeper than the room between its road and the clearance of what it crosses (native/roadsys
#    fitdepth.rs; roadsys.chain_heights' depth): the decks' undersides, not the roads' heights;
#  - a structure measured on the ground of the road it crosses is newer than its survey: not measured, its floor held,
#    its approaches raised to the profile (RoadsysSquare.fills / fill_at, pins_near, chain_heights); two measured decks a
#    little closer than their floor keep their distance; a road under a measured deck gives way to its least clearance;
#  - the ground at the end of a structure solved at its measured height is raised to the profile too, within 30 m: a hole
#    in the elevation beside an abutment pulled the deck's end down to it;
#  - a structure mapped to end down a cutting's side meets the road level with the slope's top (native/roadsys banks.rs);
#  - a fork's branch side from a lane's width of separation (native/roadsys geom.rs branch_side; GitHub #1753);
#  - a tube too low for its way stays covered under a road crossing over it (roads.low_tube_under; the plans keep the
#    tunnels' open sections).
# BNE_ROADSYS 19 (SQ_FORMAT 9; GitHub #514):
#  - the end of a structure that is not measured counts as one at its measured height where the ground just past it lies
#    1 m or more under the road and is back at it within 60 m: an embankment smeared to a slope in the elevation. Its
#    approach is raised to the profile as far as that goes (native/roadsys square.rs on_slope); the decks came down on it;
#  - the decks of a chain that run side by side take their lifts onto the abutments together (native/roadsys beside.rs);
#  - ground raised to a road takes its height over the road's whole width, not the slope it was raised from
#    (profile_pin_field's qflat): it ended 2 to 15 cm under the deck it leads onto.
# BNE_ROADSYS 20 (GitHub #1785): a bridge the lidar measured at the height of an elevated railway over it is not measured
# (roadz._rail_topped, earthfast raildeck.rs). GitHub #1700: a road dug out under a bridge no longer takes the ground of
# the road on top with it past the bridge's ends (pins_near's hold lines, profile_pin_field's qhold).
# BNE_ROADSYS 21 (SQ_FORMAT 10, QP_FORMAT 13; GitHub #1749), the road network of native/roadsys:
#  - lanes a one-way's through road gains or loses at a fork besides the branch's are laid (net.rs fork_extra), and the
#    carriageway no longer shifts by a shoulder's width past an exit on the left;
#  - a branch still in its trunk's lanes is no road beside it: the lanes there were squeezed and the shoulder left out
#    (part.rs in_trunk);
#  - a bridge's stretches placed right where the map's pieces of a road do not meet (net.rs part_gap): a deck had a hole
#    as long as the step between them;
#  - a deck's widening to the map's paved width tapers off (deck.rs WIDEN_RATE).
#  - an edge strip is its own bridge piece's (name, thickness), not its chain's first (deck.rs);
#  - GitHub #1748: a junction where more roads come in on a bridge than off it is the bridge's (deck.rs zone_struct),
#    the side road's mouth at the ground there: nobody drew the road across it;
#  - GitHub #1763: that side road comes up to the bridge (square.rs near_ends);
#  - GitHub #896 (QP_FORMAT 13): a ramp off a deck is over what its trunk is over, whatever level it is mapped at (net.rs
#    joint_order).
# BNE_ROADSYS 22 (SQ_FORMAT 11, QP_FORMAT 14), the heights of native/roadsys:
#  - GitHub #866: the solve goes on to its end where it stopped with limits that no longer bind (prof.rs Qp::finish): in
#    a big interchange streets and ramps stayed held to decks metres above them;
#  - GitHub #1551: a deck that leaves the ground too close to another to be above it is under it, whatever level the map
#    gives the two (net.rs ground_order), and two roads that pass at a shallow angle keep the upper one's clearance where
#    the lower one's own bridge begins close by (net.rs crossings);
#  - GitHub #1785: a ramp solved with the road it joins gives way before that road does (prof.rs add_spans W_RAMP,
#    RAMP_OVER, NOSE_SHARE);
#  - GitHub #1762: a ramp's deck ends at its own height at its nose on a road that is on the ground (deck.rs NOSE_LEVEL_M);
#  - GitHub #1782 (the owner, 2026-12-23): a bridge the map ends over a road goes on past that road (roads.mapped_ranges;
#    the cell facts of the mapped ranges "mapped4", "mapped5" since roads.END_NODE_M), nothing else about its mapped ends changes;
#  - GitHub #1744: a deck's hand-over leaves out the ground nodes in a cutting far under it (handover.rs TOP_NEAR_M;
#  - GitHub #1785: ground raised to a road ends at the edge of a road running beside it, also where that one's own change
#    has faded out or is none (roadshape/pins.rs kept_beside; the height targets of roads that stay: pins_near's still);
#  - a deck's end over ground raised part of the way to it comes down to where that ground stands (_filled_ends): from half
#    way on it counted as met.
#  - the in-game report on PR 2161 (GitHub #1457, #1744, #1785): a road onto its deck keeps its ground up to that deck's end
#    and as far under it as the lattice needs, as an abutment does (roadshape/pins.rs abutment; pins_near hands its hold lines
#    over always); an approach the plans raised well over its road comes down to it (OVER_PLAN_M); a raised road's shoulder
#    gives way to the lane it lies on (pins.rs GIVE_SHARE); a bridge that ends inside a junction's mouth goes on to its
#    mapped end over lower ground (deck.rs mouths_on); a ramp's nose row meets its road's own row (part.rs meet_trunk); the
#    higher of two decks side by side keeps its parapet (deck.rs LEDGE_M); a deck past the edge of raised ground stays
#    (handover.rs TOP_OVER_EDGE_M); a lower deck is not measured on the one above it (prof.rs drop_tops, in QP_FORMAT 14).
#  - GitHub #1785: whether a road that keeps its height takes part in the ground beside it is judged at each point, by its
#    own change up to 20 m along it (pins.rs changing), no longer by whether it changes somewhere in the query: one spot
#    had two heights, up to 0.7 m apart, in two queries. One that runs along a lowered road keeps its lanes (alongside);
#    another road's change of metres stops at one that keeps its height, a small one runs out over it (stands);
#    a street that meets the lowered road runs down to it (meets, GitHub #1127, #511).
#  - the second in-game report on PR 2161: a bridge end mapped just before the top of the wall it rests on is at its ground,
#    which is not raised (square.rs before_wall, _before_walls, GitHub #1457); a road's home cell finds its bridges' ends as
#    far as END_HOME_M from it, and copies of a line a rounding apart are one (_same_line, #1457); at a fork both of whose
#    ways go nearly straight on, the road goes on where more of its lanes go (net.rs fork_roles, #514).
# BNE_ROADSYS 23 (SQ_FORMAT 12, QP_FORMAT 15), what the second in-game report on PR 2161 left open:
#  - GitHub #1127, #511: a side street runs down to the lowered road it meets, also where its own small change or its next
#    piece had the say, and one between two such roads goes from one to the other (pins.rs led, runs_down, between);
#  - GitHub #1457: a raised road's width counts where it is that wide (square.rs HALF_STEP_M), it has the say on its own
#    surface (pins.rs outside, BARELY), and a road past its edge joins it only up to JOIN_HALF_M;
#  - GitHub #1457: a junction inside tunnels, a tunnel's last metres and the start of a bridge at its mouth are not at the
#    hill's surface over them (prof.rs bore_node, bore_at, chord); a deck's drop stops at the roads its part crosses
#    (endmatch.rs across).
ROADSYS_STRUCTURES_VERSION = 2
# (the tunnel branch's own numbers, 12-16, beside M5 round 8's 12-14 above)
# BNE_ROADSYS=surface 12 (earthfast 654): an underwater tunnel's dry stretches a box under the ground, never open for want
# of cover inside its mapped extent (roads.UNDERWATER_BOX, tunnelchain.rs underwater_kinds: Fort McHenry's open
# trenches, 2026-11-26); a tunnel network read as a fixpoint of its own cells, every piece once (earthfast 654,
# roads.TUNNEL_CANON: the same network, parts and keys from whichever part and cell).
# BNE_ROADSYS=surface 13 (earthfast 654): an underwater tunnel's side-by-side bores at one floor (subsea TWIN_*,
# tunnelchain.rs twin_hold) and its box mouths' flat band cut from the terrain (roads.tunnel_hole_mask band, lib.rs
# tunnel_holes): the 12-14 cm lips between Fort McHenry's bore floors and the terrain level with its box floors.
# BNE_ROADSYS=surface 14 (earthfast 654, t1g): side-by-side underwater portals pinned to one line before the solve
# (subsea PIN_*, tunnelchain.rs portal_rows), the twin hold's ease scaled by the change near each end (TWIN_EASE_GRADE),
# rows of three or more bores one tube with a kerb (roads.bore_rows, tunnelchain.rs bore_rows; roadmesh.tunnel "row"),
# their floors simplified to TWIN_FLOOR_ZTOL_M, their sections made one (tunnelchain.rs row_kinds: a box beside a box).
# BNE_ROADSYS=surface 15 (earthfast 654, t1h): the open approaches ramped to an underwater portal's floor (grading
# _Planner._portal_ramps, tunnelchain.rs portal_ramps); a portal mapped further in pinned to its neighbour's floor
# (subsea STAGGER_MIN_M, tunnelchain.rs stagger_pins).
# BNE_ROADSYS=surface 16 (earthfast 654, t1i): an underwater box's mouth hands its floor slab over to the ground on the
# terrain's lattice as a deck end does (roads.MOUTH_HANDOVER: mouth_ends / mouth_drop through block_arch_raise, no band
# cut, blockworker._deck_handover's second pass); the portal ramp takes a plan's vertex at the portal itself
# (tunnelchain.rs PORTAL_AT_M) and is a vertical curve (its curvature within RAMP_CURV); a steep floor's portal sunk by
# the crest's drop (subsea PORTAL_CURVE_K, undone where the floor then goes level); the mouths' hand-over reads the whole
# floor and makes each lattice square's polygon in its own tile (handover.rs ZoneRef); a railway's bed yields to a ramped
# approach (grading._ramp_yield).
# BNE_ROADSYS=surface 17: the tunnel rounds above (12-16 on their branch) merged with M5 round 8 (dev's 12-14).
# BNE_ROADSYS=surface 18 (earthfast 659, t1j): one profile through an underwater portal (subsea.ONE_PROFILE: the chain
# carried on along its mapped approach road, the portal's height the solve's; earthfast tunnelapproach.rs), the solved
# approach handed to the road plans along it, across map cells' edges (grading._approach_profiles / _approach_plans), in
# place of the portal ramp where an approach was solved; the portal sink and its guard gone; an underwater network's
# cells reach its approaches (roads.TunnelProfiles._need_cells).
# BNE_ROADSYS=surface 19 (t1k): a tunnel's portals graded by its cells' road stage alone, kept beside the cell's plans
# where those replaced some of its plans (grading._Planner.stages, plancache's s* groups: the lowered approaches fed one
# solve's approach into the next as its ground, so a portal's height hung on which cells were planned first); the map's
# tunnel ranges as mapped (roads.tunnel_parts: no portal carried on past an underpass's end); an approach's core widened
# at its mouth whether its line moved or not (grading._approach_plans); audit 9.
# BNE_ROADSYS=surface 20 (t1k, earthfast 667): a low dry tube's floor dipped for its clearance under every crossing
# (roads.TunnelProfiles._dip_for, or open road); an underwater network built as without its box where a public road's
# lane runs under a roof short of its clearance (_lanes_in_box, earthfast tunnel_lanes_in_box); an underwater row's bores
# one clear height; an underwater tube's cover COVER_OVER_BOX over its crown: a plan graded round the old solve must not
# load beside the new one's meshes and blocks (Codex round 2).
# 21: shared-wall clearance, twin shoulder grades, wet mouth terrain and crossing-constrained portal hoods.
# 22: cut a shared shell at diverging lanes and retain the solved underwater network.
# 23: split branch roof edges at shared boundaries and verify closed-lane coverage before accepting the cut.
# (the deck seat branch's own numbers)
# BNE_ROADSYS=surface 15 (earthfast 666): the abutment's seat, the ground under a deck's first lattice squares past a
# hand-over end at its top (native/roadsys ceil.rs seat_over; Russell Street's viaduct, Baltimore, 2026-11-28).
# Surface 17 scopes the terrain ceiling and the drawn deck inputs to their contributing geometry.
# Surface 18 uses canonical end-cell skews and discovers wide decks across cell boundaries.
# 24: the deck seat rounds (15-18 on their branch) merged with the tunnel rounds (dev's 23).
# 25 (tq335): a legacy deck hidden only for a feature with a surviving clipped top face (not the kernel's whole output);
# a provisional (_bnge_fallback) layer is a short deck read; ramp-merge paint hidden only where the road system draws it.
# 26 (the bridge batch, 2026-12-22): the ground under a deck running along its own approach at one height keeps the
# approach's pavement (native/roadsys ceil.rs allow, SAME_LEVEL_M); a bridge deck's outer shoulder drawn in where it
# hangs low over the lanes of a road running along beside it (native/roadsys gorecut.rs, GitHub #1785).
# 27: dry tunnel bores side by side in one tube at one floor (roads.TunnelProfiles._level_bores; GitHub #1535).
# 32: the road train, 2026-12-26: 26 and 27 together, with the lane branches (28-31 are PR #1779's).
# 33 (2026-12-27, the train's drives at Fort Pitt): lanes past two forks and beside a squeeze stay in line, no
# ridge at a tunnel's mouth (earthfast 709).
# 34 (2026-12-27, the train's pictures; earthfast 710): a deck end's lift fades out in its own part (endmatch.rs
# lifts_held; I-895 in Baltimore), an open cut between two lids level to both mouths (tunnelmouth.rs in_width), a mapped
# bridge that ends at a junction ends there (roads.END_NODE_M; Vienna).
ROADSYS_SURFACE_VERSION = 34
# BNE_ROADSHAPE 14 (profile with the v3 surface: 12 / 13), BNE_ROADSURF_V3=surface 9 (the bridge batch, 2026-12-22): a
# fork's branch side from a lane's width of separation (native/roadsys geom.rs branch_side; GitHub #1753).
# The road train (2026-12-26): BNE_ROADSYS 24 and BNE_ROADSURF_V3=surface 13, the bridge batch's (23, 9) with the lane
# branches' (10, below) and the tunnels' (11 and 12 were used on two of their branches): no kept block of a test build
# of one branch alone is read as this one's. BNE_ROADSYS 25 (2026-12-27): the lanes' rows of earthfast 709, which the
# plans' pin lines take their widths from (square.rs SqStroke.half). BNE_ROADSYS 26 (2026-12-27): earthfast 710, the
# mapped bridges' ends the road network is made with, a tunnel's mouth and the deck ends' lifts (34 above).
# BNE_ROADSYS_EMBANK 1 (tq534): "lidar here" (dem.deep_at) read from the pinned release, no longer from the raw files on
# disk: the plans (format-keyed, kept across updates) made with it on before took a lift a cold cache gave.
# BNE_RURAL_BANK 1 (PR #1528): the banked country roads' own version, so a later change to how the road's lean is read
# (grading.RURAL_*, earthfast ruralbank.rs) keys its plans apart. BNE_ROAD_LIDAR 1: likewise the roads as the
# lidar shows them (grading.ROAD_LIDAR_ON).
# BNE_ROADSYS 27 (SQ_FORMAT 14, QP_FORMAT 16), the seventh bridge batch, 2026-12-27:
#  - GitHub #1125: two raised carriageways side by side share the ground between their lines (pins.rs TWO_LINES_M);
#  - GitHub #511: where a fast road's bridge that no survey measured is lifted off the ground, its approach takes half of
#    the climb (square.rs FILL_LIFT_SHARE);
#  - GitHub #514: a bridge that joins another is drawn at its own height up to the join (part.rs join_at), and a fork's
#    nose stands where the trunk's bridge has begun (net.rs nose_past).
# BNE_ROADSYS 28 (QP_FORMAT 17, 2026-12-28): no road dug under the sea for a crossing's floor (prof.rs off_sea, PR 2137).
# BNE_ROADSYS 30, the fourth tunnel batch, 2026-12-29: tunnel floors side by side come down with their joints, a short open
# stretch under a street goes below it, and a tunnel's floor goes on under the ground before its mouth.
# BNE_ROADSYS 34 (SQ_FORMAT 15, QP_FORMAT 18; 32 is the lanes', 33 the tunnels', 31 below), the ninth bridge batch,
# 2026-12-30: the gap where two decks part is filled only while they lie within 1.5 m of each other and not as a bank
# from one up to the other; else the hole between them gets a floor as high as the lower deck (#1584).
# BNE_ROADSYS 31 (SQ_FORMAT 15, QP_FORMAT 18; 29 is another branch's), the eighth bridge batch, 2026-12-29:
#  - GitHub #511: that approach takes three quarters of the climb, not half (square.rs FILL_LIFT_SHARE);
#  - a tram or bus road's bridge whose end lies down its embankment's slope begins at the slope's top (banks.rs, prof.rs
#    level_banks), as the ground it is laid on does (grading.fill_abutment);
#  - GitHub #896: the gap where two decks part is filled up to their noses (nosefill.rs), no hole in the lanes there.
# BNE_ROADSYS 32, the lanes batch, 2026-12-30: a ramp's mapped width far over its lanes is not taken and every cell's copy of
# it has one lane count (roads.width_rejected, _home_lanes: the faces' and lanes' widths), roads through a junction with a
# lowered one follow it (underpass.rs), and the ground between two higher roads (gradebins.rs, #1681).
# BNE_ROADSYS 33, the fifth tunnel batch, 2026-12-30: a lid carried on under a road that leaves along the tunnel's mouth
# (tunnelcover.rs along_past), a joint of two tunnels under a street is no portal (levelrules.rs tunnel_goes_on), floors
# joined to their shoulders and to the next tile's (roadmesh._reach_floors, meshtrim.rs seam_at).
# BNE_ROADSYS 36 (QP_FORMAT 19, SQ_FORMAT 16), 2026-12-31: one bridge, one height, whatever data was there first: twin
# decks measured at two heights are not held together where measurements are missing on one or both (prof.rs
# TWIN_OBS_NEAR_M), and a bridge keeps its measured heights where one cell's lidar is missing (roadz.observed partial,
# GitHub #1584).
# BNE_ROADSYS 37, 2026-12-31: at a deck's end a terrain node lying lower than the deck, or under a lower deck, is not
# taken for the deck's ground (handover.rs; was up to 3 m): the ground beside a ramp took a slot out of its lane.
# BNE_ROADSYS 38 (QP_FORMAT 19 and SQ_FORMAT 16 stay), 2027-01-02: the seventh tunnel batch (PR #2578): the ground and lids at
# tunnel mouths. (Its longer bridge over an underpass, levelrules past_tunnels, was off there.)
# BNE_ROADSYS 39 (QP_FORMAT 20, SQ_FORMAT 17), 2027-01-02, native 753: bridges that go on into each other at a junction stay at
# one height there (deck.rs on_nodes), a bridge to its road's very end ends there (net.rs SUP_END_M), a ramp under another bridge
# lies at its own measured height (prof.rs own_under), PR #2573; and bridges go on past an underpass (levelrules past_tunnels).
# BNE_ROADSYS 35, 2026-12-30: a tunnel cut short in one cell's copy read whole, dry tunnels kept, and at their joints'
# heights, beside an underwater one (roads.TunnelProfiles._cut_cells, subsea.profiles); 34 is another branch's.
SWITCH_VERSIONS = {"BNE_SMOOTH_ROADS": 3,
                   "BNE_LEVEL_SPACING": 5, "BNE_FAST_DECK_GROUND": 2, "BNE_UNDER_SPEED": 2, "BNE_FAST_GAP": 5,
                   "BNE_RACEWAY_DIG": 2, "BNE_DIRT_BUMP": 2, "BNE_DIRT_BANK": 2, "BNE_DECK_STRUCT": 5,
                   "BNE_ROADSHAPE": 14, "BNE_DECK_SKEW": 1, "BNE_ROADSYS": 39, "BNE_ROADSYS_XSEC": 1,
                   "BNE_ROADSYS_EMBANK": 1, "BNE_RURAL_BANK": 1, "BNE_ROAD_LIDAR": 1}


def keyed_value(k, v):
    """The text a set build switch k = v is hashed as (code_key, switches_key, bakepack.switches): k=v, its
    SWITCH_VERSIONS version after it when it has one."""
    if k == ENDPOINT_ENV:       # (the frozen value: a session's token keyed as it is, endpoint_token)
        v = endpoint_token() or "on"
    elif k in ON_ONLY:          # (keyed only when on: one spelling for every on value)
        v = "on"
    if k in KEYED_ONLY_OFF:
        v = "off"                       # (keyed only when off: one spelling, KEYED_ONLY_OFF)
    # The surface generation includes the supporting deck and its parapet outline.
    n = 14 if (k, v) == ("BNE_ROADSURF_V3", "surface") else SWITCH_VERSIONS.get(k)
    if k == "BNE_ROADSYS" and v.strip().lower() == "structures":
        n = f"{n}s{ROADSYS_STRUCTURES_VERSION}"     # (heights' meaning and its own: either moves its keys)
    if k == "BNE_ROADSYS" and v.strip().lower() == "surface":
        n = f"{n}s{ROADSYS_STRUCTURES_VERSION}u{ROADSYS_SURFACE_VERSION}"   # (structures' and its own)
    if k in ("BNE_SIDEWALK_V2", "BNE_SURFACE_V2") and v.strip().lower() in ("on", "1", "yes", "true"):
        n = 2
    if (k, v) == ("BNE_ROADSHAPE", "profile") and os.environ.get("BNE_ROADSURF_V3") == "surface":
        n = 12 if os.environ.get("BNE_PROFILE_ROBUST") == "0" else 13
    return f"{k}={v}" if n is None else f"{k}={v}@v{n}"


def _es_tables():
    """What the Spanish look is built from (spainhouses.signature), "" with it off. Asked before _lock is taken: in a
    process that decides the look's borders itself it may read or fetch them."""
    import spainhouses
    return spainhouses.signature() if spainhouses.ON else ""


def code_key():
    """A hash of the code the cached items depend on (source_id; a packaged app's REVISIT_ID, written by its build) and
    the build switches (BNE_*), once per process."""
    es = _es_tables() if not _code else ""
    with _lock:
        if not _code:
            here = os.path.dirname(os.path.abspath(__file__))
            h = hashlib.sha1()
            got = None
            # (a packaged app's modules are in its archive, not beside __file__: the build's fingerprint is; without one
            # a Python-only update reused the older build's items. From PR #368. An older build's CODE_ID: all of it)
            for name in ("REVISIT_ID", "CODE_ID"):
                try:
                    with open(os.path.join(here, name), "rb") as f:
                        got = name.encode() + b"\0" + f.read()
                    break
                except OSError:
                    pass
            if got is None or any(n.endswith(".py") for n in os.listdir(here)):
                got = known_source_id(here).encode()      # (from the sources beside it: a dev tree, a source install)
            h.update(got)
            for k in sorted(os.environ):                # (the build switches: BNE_*, OUTPUT_ENV)
                if keyed_env(k):
                    h.update(keyed_value(k, os.environ[k]).encode())
            h.update(es.encode())   # (the Spanish look's tables and borders: they change what is built)
            import heightmap        # (the lighter ground's 2 m squares: road tiles drape on its lattice; 1 m keys as before)
            if heightmap.SQUARE != 1.0:
                h.update(f"square={heightmap.SQUARE:g}".encode())
            if SIM_BUMP:            # (tests, measurements: an update's new code without one)
                h.update(f"sim={SIM_BUMP}".encode())
            _code.append(h.hexdigest()[:16])
        return _code[0]


# ---- one cache namespace per decision-archive state (tq557 D3 S7) -----------------------------------------------------
# An archive-on run keeps everything under keys of its own, so an archive-off run never reads what it made from (or
# took from) the archive; a cache that has had the archive on (its decisions/ folder) no longer reads the keys of
# before either (entries made before D3 under them may hold archive answers). Nothing is deleted: entries age out.
# A cache that never had the archive on keeps every key of before (the namespace is (), parts + () == parts).
# 2 since tq557 iso-C (Codex r5 P1-1): epoch 1's archive-on keys (fc0e80793, scope "island") may hold products made
# from archive answers; the isolation-only build reads none of them (nor epoch 1's decseen keys). Nothing deleted.
DEC_EPOCH = 2                   # (in no vkey: a new epoch moves every archive-on / archive-seen key)
# tq557 iso-F (Codex r7 P1-2, the user: "RE-PLAN ONCE"): releases from v1.11.4-beta served the decision archive's
# plans and facts with its live switch on and kept what they made from them under the ordinary keys ((): no
# namespace). This one salt moves every store that may hold such a product, whatever the namespace: the revisit keys
# (_key, format_marker -> format_key), the stale generations (generation()["read"]["iso"], readable), the terrain
# blocks and place notes (blockcache.Build._keys), the vegetation cells (vegetation._ident), RoadZ's lidar files
# (roadz._path), the run-local plans (plancache.PlanCache.dir) and the BeamMP sharing code (mpshare.plans_code). Every
# player re-plans once; nothing is deleted (entries of before age out). A bump is another one-time re-plan.
ISO_EPOCH = 1
ISO_TAG = f"iso{ISO_EPOCH}"
NS_ENV = "BNGE_DEC_NS"          # earthd's decision for the run ("off", "dec:2", "decseen:2"): workers inherit it
_NS_MEMO = {}


def namespace_value(ns):
    """namespace()'s value as NS_ENV holds it."""
    return ":".join(str(p) for p in ns) if ns else "off"


def _ns_parse(v):
    v = v.strip()
    if v == "off":
        return ()
    name, _, epoch = v.partition(":")
    if name in ("dec", "decseen") and epoch.isdigit():
        return (name, int(epoch))
    raise ValueError(f"{NS_ENV}={v!r}")


def namespace(cache_dir=None):
    """The revisit keys' namespace for this run: ("dec", DEC_EPOCH) with the decision archive on; ("decseen",
    DEC_EPOCH) off on a cache whose decisions/ folder exists; else (). NS_ENV (earthd's export) wins; a process
    without it decides the same way for cache_dir (default CACHE_DIR). Asked once per (cache, switch, export)."""
    env = os.environ.get(NS_ENV)
    import decisions
    on = decisions.enabled()
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    mk = (cd, on, env)
    got = _NS_MEMO.get(mk)
    if got is None:
        if env is not None:
            got = _ns_parse(env)
        elif on:
            got = ("dec", DEC_EPOCH)
        elif cd and os.path.isdir(os.path.join(cd, decisions.SUBDIR)):
            got = ("decseen", DEC_EPOCH)
        else:
            got = ()
        _NS_MEMO[mk] = got
    return got


def _key(kind, code, parts):
    return hashlib.sha1(repr((kind, code, parts + namespace(), ISO_TAG)).encode()).hexdigest()


def key(kind, *parts):
    """The cache key of an item: its kind, what it was built from (the anchor's lat/lon, the tile, the settings) and
    the code. In a stale() scope the keys the item had under the older generations are remembered beside it (_alias):
    load / has / locate fall back to them."""
    k = _key(kind, code_key(), parts)
    ctx = getattr(_tl, "stale", None)
    if ctx is not None and kind in STALE_KINDS:
        _alias(kind, k, parts, ctx[0])
    return k


def frame_parts(lat, lon):
    """The anchor frame's part of an item's key: its origin as it is, (float(lat), float(lon)), the way blockcache
    keys the blocks (repr of the frame's lat0 / lon0). Every item built in an anchor's frame (its far tiles and their
    textures, road, sign and building tiles, the block's base photo) is keyed by it.

    It was each origin rounded to 7 decimals until 2026-11-26: two frames under 5e-8 degrees (~5 mm) apart shared one
    key, so an item built in the one was served to the other. A far tile at the exact level is the block's own lattice
    rounded to its height quantum; built in a frame a millimetre off it was one quantum (1/64 m) off the block at
    0.1-1 % of its vertices, at random spots (MeshDrive64Test l2_bad, the gates' shared test cache: the drive's
    rebase anchor is the car's spot, a few 1e-7 degrees apart from run to run with the load). The mod's anchors are
    on its grid (geodesy.snapAnchor: 6 decimals), where round(x, 7) is x: their keys are the same as before."""
    return float(lat), float(lon)


# Items kept across code changes (the user, 2026-11-02: road plans and cell facts survive updates): keyed by their
# output's format number instead of the code (plancache.PLANS_FORMAT, roads.FACTS_FORMAT: bumped whenever a change
# makes other output; tests/test_bake_formats.py fails on its fixture until they are), with the build switches still.
_formats = {}               # kind -> its current format marker (format_marker), for the map's cache view


def switches_key():
    """A hash of the build switches (BNE_*) alone, once per process: code_key's without the code.

    Its one consumer (tq279 audit): generation()["switches"], written to this computer's <cache>/revisit/generations.json
    and matched by older() (the stale fallback: an older generation's items shown only under the same switches). Nothing
    shared reads it: the decision archives' vkey_doc and earthd's plans "sw" take plans_switches_key, the baked packs and
    BeamMP shares bakepack.switches (both without PLAN_NEUTRAL). A PLAN_NEUTRAL switch whose default changes moves it (and
    code_key, which every release moves anyway) for the local cache only: the first start after such an update finds no
    older generation of the same switches to show while it rebuilds. Kept: its items (catenary, wear strips, signs in the
    tiles) are other output, never a stand-in."""
    return _switch_keys()[0]


def plans_switches_key():
    """switches_key without the PLAN_NEUTRAL switches, once per process: the build switches of the road plans and the
    cell facts (their format markers, the shared decision archives' vkey_doc, the baked packs' and BeamMP shares'
    switches). With none of PLAN_NEUTRAL set it is switches_key itself (the same hash of the same variables)."""
    return _switch_keys()[1]


def _switch_keys():
    """(switches_key, plans_switches_key), made together once a process (tests clear _switches: both again; one value
    put there stands for both)."""
    es = _es_tables() if not _switches else ""
    with _lock:
        if not _switches:
            full, plans = hashlib.sha1(), hashlib.sha1()
            for k in sorted(os.environ):
                if keyed_env(k):
                    full.update(keyed_value(k, os.environ[k]).encode())
                    if k not in PLAN_NEUTRAL:
                        plans.update(keyed_value(k, os.environ[k]).encode())
            if es:                  # (the Spanish look's tables, as in code_key: an older generation built from other
                full.update(("es=" + es).encode())  # tables is no stand-in; they change buildings, no plan)
            _switches.extend((full.hexdigest()[:16], plans.hexdigest()[:16]))
        return _switches[0], _switches[-1]


_switches = []

# Build switches that change no road plan and no cell fact (nothing a "plans" / "cellfacts" item, a decision archive's
# block, a baked pack or a BeamMP plans share holds): left out of plans_switches_key, so a player with only these on
# reads the shared decision archives and the plans and facts kept with the defaults (the user, 2026-11-16: a tester with
# 21 Experimental switches got no archives in New York). Every other key (code_key: the road tiles, blocks, far tiles,
# skins; switches_key itself; the stale generations) still holds them. A switch is listed only with both proofs
# (tests/test_plan_neutral.py): no function the planning and the cell facts can reach reads it or anything it sets
# (the static guard), and the portcheck corpus's plans and facts byte-identical with it on (build.py, plancmp, factcmp).
# A change that makes one of these reach the plans or facts must take it off this list in the same commit.
PLAN_NEUTRAL = {
    "BNE_DECK_PIECES": "roads.write_tile: partitions the finished bridge mesh for collision, after planning",
    "BNE_ROADSIGNS": "roadsigns.ON: the sign tiles' road signs (signstream), never the roads layer, plans or facts",
    "BNE_NL_ROADSIGNS": "roadsigns.NL_ON: the Dutch sign system in the sign tiles (roadsigns.system), as above",
    "BNE_WATERTIGHT": "shells.ON: closed collision / building / deck meshes (cdae, buildings, roadmesh): tiles only",
    "BNE_CATENARY": "catenary.ENABLED: masts and wires in the road tiles (blockworker), nothing planned",
    "BNE_WEAR_STRIPS": "roadwear.STRIPS_ON: the wear strips drawn on the road tiles' surface",
    "BNE_AI_TUNNELS": "navgraph.AI_TUNNELS: the AI graph through tunnels (navgraph reads the plans, never writes them)",
    "BNE_RAIL_COLLIDE": "railways.RAIL_COLLIDE: the solid rails in the rail tiles (drive.rs, collision_mesh, gate_meshes) and "
                        "the gaps for flanges in a station's crossing slab (railcrossings): tiles only",
    "BNE_PRIORITY_STOPS": "furniture.PRIORITY_STOPS: stop signs / AI right of way at junctions (props, AI graph)",
    "BNE_CLIFF_WALLS": "roads.CLIFF_WALLS_ON: rock faces for tall rural cuts' walls (road tiles' retaining_walls)",
    "BNE_DROP_RAILS": "droprails.enabled: guard rails on a drop's side of rural roads (road tiles' props)",
    # (the Graphics page's Ground, "Aerial photos": its other values are the default's keys anyway, KEYED_ONLY_OFF; the
    # portcheck corpus, 2026-11-27: build.py --online over all 8 places (laramie, fells_point, manhattan_penn,
    # vienna_s1_rautenweg, stelvio, phoenix_i10, zermatt, tromso) on a filled copy of the corpus cache with no roadsurf
    # store, unset against BNE_GEN_GROUND=off, and unset again as the control: plancmp 116 plans and factcmp 1243 facts
    # identical both ways)
    "BNE_GEN_GROUND": "genground.ON off (the 1 m photos): the base photos, far textures and roofs only; its photo "
                      "pipeline state never reaches the planning (test_plan_neutral GATED_WRITES_OK / GATED_CALLS_OK), "
                      "roadsurf's verdicts from photos on the disk are keyed per cell (cell_tags) and never archived",
}
PLAN_KINDS = ("plans", "cellfacts")     # the format-keyed kinds whose markers hold plans_switches_key


def format_marker(kind, fmt):
    """What a format-keyed item's sidecar line holds in place of the code key ("fmt:<kind>:<n>:<switches>:iso<n>"; the
    road plans' and cell facts' (PLAN_KINDS): their own build switches, plans_switches_key; ISO_TAG: tq557 iso-F)."""
    sw = plans_switches_key() if kind in PLAN_KINDS else switches_key()
    m = f"fmt:{kind}:{fmt}:{sw}:{ISO_TAG}" + (f":sim{SIM_BUMP}" if SIM_BUMP else "")
    _formats[kind] = m
    return m


def format_key(kind, fmt, *parts):
    """key() for an item kept across code changes: its kind, its output format fmt and what it was built from."""
    return hashlib.sha1(repr((kind, format_marker(kind, fmt), parts + namespace())).encode()).hexdigest()


def current_codes():
    """The sidecar code values of items this server reads: its code_key and the format markers (the plans' always:
    they are stored by the road processes, the map's cache view asks in the main one)."""
    import plancache
    format_marker("plans", plancache.plans_format())
    return {code_key(), *_formats.values()}


# ---- the older versions shown while the current one is built (2026-11-13) ---------------------------------------------
# After an update (the code key) or a PLANS_FORMAT / FACTS_FORMAT bump every item's key is new, and a place visited
# before was a first visit again (Fells Point's graded block 7 -> 37 s, Manhattan's 23 -> 49-86 s). A GENERATION is one
# set of those key parts (generation()); the server's start writes its own into <cache>/revisit/generations.json
# (register) and keeps the last few (used within STALE_DAYS, STALE_GENS at a time). In a stale(gens) scope (a job of an
# anchor the server serves from an older generation: earthd's stale mode, StaleJob) key() remembers, beside the current
# key, the key the same item had under each of gens (the same parts, that generation's code), and load / has / locate
# fall back to it on a miss. Only FINISHED items are read so (STALE_KINDS; a block: blockcache.Build.stale_hit): the
# road plans and the cell facts never are, so nothing is ever BUILT from an older generation's data, and an item shown
# is whole, all of one generation. What may be shown together is earthd's to say (its stale mode: one generation an
# anchor). An older item whose format this code or the mod cannot read is not found: READ_FORMAT per kind (bump a
# kind's number when its kept blobs change shape) and the road tiles' JSON version are part of a generation.
# Off unless BNE_STALE_REVISIT=on. BNGE_SIM_BUMP=<tag>: another code key and other format markers without a change
# of code (tests, tools/staleprobe.py).
# (OFF by default until its failure paths have run in the real game: BNE_STALE_REVISIT=on turns it on)
STALE_ON = os.environ.get("BNE_STALE_REVISIT", "off").strip().lower() in ("on", "1", "yes", "true")
SIM_BUMP = os.environ.get("BNGE_SIM_BUMP", "")
STALE_GENS = 2              # older generations tried, newest first
GENS_KEPT = 6               # generations kept in the file
GENS_FILE = "generations.json"
# (the kinds read so: a geotile's road content, an anchor's skin of it, a geotile's trees, an anchor's sign tile, a
# block's photo, a terrain block. Not the far field's: nothing builds those behind a session yet). block 2: a block's
# material map may hold surface.BUSH (index 20, New Zealand's bush floor, PR #1574), which older code cannot write;
# 3: surface.WET and LAVENDER (21, 22, PR #2286)
READ_FORMAT = {"roadsg": 2, "rskin": 2, "vegg": 1, "signs": 1, "basephoto": 1, "block": 3}
STALE_KINDS = frozenset(READ_FORMAT) - {"block"}
ALTS_KEPT = 50000
_alts = {}                  # current key -> [(generation id, that generation's key)] (key() in a stale scope)
_stale_stats = {"hits": 0, "misses": 0}


def stale_days():
    try:
        return float(os.environ.get("BNE_STALE_DAYS", "") or 30.0)
    except ValueError:
        return 30.0


class StaleMiss(Exception):
    """An item asked for in a stale(only=True) scope is in neither the current nor an older generation."""


class stale:
    """with stale(gens, only=False): this thread's lookups fall back to the generations gens (older(): dicts), newest
    first. only: gens alone are read, not the current generation, and a miss raises StaleMiss instead of letting the
    caller build (the items shown together: one generation). gens empty: nothing changes."""
    __slots__ = ("ctx", "prev")

    def __init__(self, gens, only=False):
        self.ctx = (tuple(gens), bool(only)) if gens else None

    def __enter__(self):
        self.prev = getattr(_tl, "stale", None)
        _tl.stale = self.ctx
        return self

    def __exit__(self, *exc):
        _tl.stale = self.prev
        return False


def stale_gens():
    """The generations this thread's stale scope falls back to (() outside one)."""
    ctx = getattr(_tl, "stale", None)
    return ctx[0] if ctx is not None else ()


def stale_only():
    ctx = getattr(_tl, "stale", None)
    return bool(ctx is not None and ctx[1])


def _stale_alone(kind):
    """Is this thread in a stale(only=True) scope that covers kind (the current generation's item is not read)?"""
    ctx = getattr(_tl, "stale", None)
    return ctx is not None and ctx[1] and kind in STALE_KINDS


def stale_stats():
    """This process's lookups answered from an older generation / found in neither."""
    return dict(_stale_stats)


def note_stale_hit(gid):
    """A lookup of this thread was answered from generation gid (load; blockcache.Build.stale_hit)."""
    _stale_stats["hits"] += 1
    _tl.stale_hit = gid


def take_stale_hit():
    """The generation id of this thread's last stale hit since the last call (None: none): a job's result says so."""
    gid = getattr(_tl, "stale_hit", None)
    _tl.stale_hit = None
    return gid


def mod_version():
    try:
        import roads
        return int(roads.VERSION)
    except Exception:
        return None


def generation():
    """This process's generation: the key parts an update or a format bump changes ("code": code_key, "block": the
    terrain blocks' code id, "plans": the plans' and facts' formats), the build switches (items made with other
    switches are other content, never a stand-in), what it takes to read its items ("read") and its id."""
    import blockcache
    import plancache
    g = {"code": code_key(), "block": blockcache._code_id(), "plans": plancache.plans_format(),
         "switches": switches_key(), "read": dict(READ_FORMAT, mod=mod_version(), iso=ISO_EPOCH),
         "names": sorted(k for k in os.environ if keyed_env(k))}
    g["id"] = hashlib.sha1(repr((g["code"], g["block"], g["plans"])).encode()).hexdigest()[:16]
    return g


# (tq259 round 15, Codex r259o-roadfix B1) The plan-format parts of RETIRED outputs (plancache.plans_format once
# appended them; no code makes those outputs any more): "rst" (".rst1" - ".rst7", BNE_ROADSYS_TUNNELS, the road system's
# tunnel record, removed in round 14). A generation whose plans carry one is never an older version to show: its road
# tiles and terrain blocks (their stored hole masks) are the retired output's. Add a part here when its output goes.
RETIRED_PLAN_PARTS = ("rst",)


def retired(gen):
    """Does generation gen carry a key part of an output this code no longer makes: a retired plan part
    (RETIRED_PLAN_PARTS) or, when its record names its build switches ("names"), one retired since (NOT_SWITCHES)?"""
    toks = str(gen.get("plans", "")).split(".")
    if any(re.fullmatch(re.escape(p) + r"\d*", t) for p in RETIRED_PLAN_PARTS for t in toks):
        return True
    names = gen.get("names")
    return isinstance(names, list) and any(n in NOT_SWITCHES for n in names)


def readable(gen, kind):
    """Can this code (and the mod) read generation gen's items of kind? Never a retired generation's (retired()), nor
    one of before ISO_EPOCH (its "read" without it: tq557 iso-F):
    every older item read goes through here (_alias for each kind, blockcache.Build.stale_hit for a block)."""
    r = gen.get("read") or {}
    return (r.get(kind) == READ_FORMAT.get(kind) and r.get("mod") == mod_version() and r.get("iso") == ISO_EPOCH
            and not retired(gen))


def _gens_path(cache_dir):
    return os.path.join(cache_dir, SUBDIR, GENS_FILE)


def _read_gens(cache_dir):
    try:
        with open(_gens_path(cache_dir), encoding="utf-8") as f:
            got = json.load(f)
        return [g for g in got if isinstance(g, dict)
                and all(isinstance(g.get(n), str) for n in ("id", "code", "block", "plans", "switches"))
                and isinstance(g.get("t"), (int, float)) and isinstance(g.get("read"), dict)]
    except (OSError, ValueError, TypeError):
        return []


def register(cache_dir, now=None):
    """The server's start (one writer: its main process): this generation in the file, stamped now; the others kept
    while they may still be used (STALE_DAYS), GENS_KEPT at most. Returns this generation. Never raises."""
    now = time.time() if now is None else now
    cur = generation()
    try:
        keep_s = stale_days() * 86400.0
        gens = [g for g in _read_gens(cache_dir) if g["id"] != cur["id"] and now - g["t"] <= keep_s]
        gens.sort(key=lambda g: -g["t"])
        gens = [dict(cur, t=now)] + gens[:GENS_KEPT - 1]
        os.makedirs(os.path.dirname(_gens_path(cache_dir)), exist_ok=True)
        tmp = f"{_gens_path(cache_dir)}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(gens, f)
        os.replace(tmp, _gens_path(cache_dir))
    except Exception:
        pass
    return cur


def older(cache_dir, now=None):
    """The generations a stale scope may fall back to: those of the file that are not this one, were the server's own
    within STALE_DAYS and had the same build switches, newest first, STALE_GENS at most; never a retired one
    (retired(): a key part of an output no code makes, whatever the override). [] with the switch off, the revisit cache
    off or a pinned world."""
    if not (STALE_ON and ON):
        return []
    now = time.time() if now is None else now
    cur = generation()
    keep_s = stale_days() * 86400.0
    # (BNGE_STALE_ANY_SWITCHES: tests only, a generation of other build switches counts too: a real change of
    # the roads and the ground to swap, made with a switch instead of an update. Only one whose record names its
    # switches, none retired: a record written before generations named theirs is of unknown switches, and a switch
    # retired since keys as unset here, so its generation's items are an output nothing makes now; tq259 round 15)
    any_switches = bool(os.environ.get("BNGE_STALE_ANY_SWITCHES"))
    gens = [g for g in _read_gens(cache_dir)
            if g["id"] != cur["id"] and not retired(g) and now - g["t"] <= keep_s
            and (g["switches"] == cur["switches"] or (any_switches and isinstance(g.get("names"), list)))]
    gens.sort(key=lambda g: -g["t"])
    return gens[:STALE_GENS]


def _mapped(parts, gid):
    """parts with every key of ours in them (an item keyed by another's key: farrestore) replaced by that item's key
    under generation gid."""
    out = []
    for p in parts:
        if isinstance(p, str) and len(p) == 40:
            for g, alt in _alts.get(p, ()):
                if g == gid:
                    p = alt
                    break
        elif isinstance(p, tuple):
            p = _mapped(p, gid)
        out.append(p)
    return tuple(out)


def _alias(kind, k, parts, gens):
    alts = [(g["id"], _key(kind, g["code"], _mapped(parts, g["id"]))) for g in gens if readable(g, kind)]
    with _lock:
        _alts.pop(k, None)
        _alts[k] = alts
        while len(_alts) > ALTS_KEPT:
            _alts.pop(next(iter(_alts)))


def _stale_alts(kind, k):
    """[(generation id, key)] to try for a miss of k in this thread's stale scope (none outside one)."""
    ctx = getattr(_tl, "stale", None)
    if ctx is None or kind not in STALE_KINDS:
        return ()
    ids = {g["id"] for g in ctx[0]}
    return [a for a in _alts.get(k, ()) if a[0] in ids]


class StaleJob:
    """fn as a pool job run in a stale(gens, only) scope (picklable: fn by its name). A StaleMiss (only) is the job's
    result None: "not at hand yet", as a tile whose map cells are missing; raises=True lets it through to the caller.
    A dict result gets "stale": the generation id it was (partly) read from."""
    __slots__ = ("fn", "gens", "only", "raises")

    def __init__(self, fn, gens, only=False, raises=False):
        self.fn, self.gens, self.only, self.raises = fn, tuple(gens), bool(only), bool(raises)

    def __getstate__(self):
        return (self.fn, self.gens, self.only, self.raises)

    def __setstate__(self, st):
        self.fn, self.gens, self.only, self.raises = st

    @property
    def __name__(self):
        return getattr(self.fn, "__name__", "job")

    def __call__(self, *a, **k):
        take_stale_hit()
        with stale(self.gens, self.only):
            try:
                res = self.fn(*a, **k)
            except StaleMiss:
                if self.raises:
                    raise
                return None
        gid = take_stale_hit()
        if gid is not None and isinstance(res, dict):
            res["stale"] = gid
        return res


def _path(cache_dir, kind, k):
    return os.path.join(cache_dir, SUBDIR, kind, k[:2], k + ".zip")


def sig(**settings):
    """The settings an item was built with, as the sidecar keeps them: "name=hash,..." (sorted; 8 hex of each value's
    repr). earthd.Server.world_signature() gives the server's current values under the same names."""
    return ",".join(f"{n}={_h(v)}" for n, v in sorted(settings.items()))


def _h(v):
    return hashlib.sha1(repr(v).encode()).hexdigest()[:8]


def sig_current(row_sig, current):
    """Was a sidecar row built with the current settings (current: {name: value}, world_signature())? Every setting the
    row names must have the current value's hash; a row naming none is current."""
    for part in row_sig.split(","):
        if not part:
            continue
        name, _, h = part.partition("=")
        if name not in current or _h(current[name]) != h:
            return False
    return True


def where(lat, lon, s, w, n, e, settings):
    """store()'s where: the anchor (lat, lon), the item's box (degrees) and its sig()."""
    return (float(lat), float(lon), float(s), float(w), float(n), float(e), settings)


def _note(cache_dir, kind, k, wh, code=None):
    """One sidecar line for item k (never raises)."""
    try:
        lat, lon, s, w, n, e, settings = wh
        line = (f"{code or code_key()}\t{settings}\t{kind}\t{k}\t{lat:.7f}\t{lon:.7f}\t{s:.6f}\t{w:.6f}\t{n:.6f}\t{e:.6f}\n")
        d = os.path.join(cache_dir, SUBDIR, WHERE_DIR)
        path = os.path.join(d, f"{os.getpid()}_{_START}.tsv")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        # Keep the handle only while writing. Cached descriptors blocked Windows cache cleanup and, on Unix,
        # silently wrote into an unlinked file after a cache directory was replaced. Serialise our threads too:
        # Windows' append descriptors do not promise POSIX's atomic seek-to-end/write between different handles.
        with _lock:
            try:
                fd = os.open(path, flags, 0o644)
            except FileNotFoundError:
                os.makedirs(d, exist_ok=True)
                fd = os.open(path, flags, 0o644)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
    except Exception:
        pass


def parse_where(line):
    """A sidecar line -> (code, sig, kind, key, lat, lon, s, w, n, e), or None (a damaged one)."""
    p = line.rstrip("\n").split("\t")
    if len(p) != 10 or p[2] not in WHERE_KINDS:
        return None
    try:
        return (p[0], p[1], p[2], p[3]) + tuple(float(v) for v in p[4:])
    except ValueError:
        return None


def compact(cache_dir, before=None):
    """The sidecar files last written before `before` (s; default now) folded into one: a line per item (the last),
    only those whose item is still there (the start-up prune removes the oldest). Run once at the server's start,
    after the prune. Returns the lines kept. Sets COMPACTED."""
    d = os.path.join(cache_dir, SUBDIR, WHERE_DIR)
    before = time.time() if before is None else before
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".tsv"))
    except OSError:
        COMPACTED.set()
        return 0
    try:
        old, rows = [], {}
        mine = f"{os.getpid()}_{_START}.tsv"
        for n in names:
            p = os.path.join(d, n)
            try:
                if n == mine or os.path.getmtime(p) >= before:
                    continue                # (a process writing now)
                with open(p, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        r = parse_where(line)
                        if r is not None:
                            rows[(r[2], r[3])] = line if line.endswith("\n") else line + "\n"
                old.append(p)
            except OSError:
                continue
        if not old:
            return 0
        lines = [line for (kind, k), line in rows.items() if has(cache_dir, kind, k)]
        out = os.path.join(d, f"c{os.getpid()}_{int(before)}.tsv")
        tmp = out + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.writelines(lines)
        os.replace(tmp, out)
        for p in old:
            if p != out:
                try:
                    os.remove(p)
                except OSError:
                    pass
        return len(lines)
    finally:
        COMPACTED.set()


# A far tile's texture (and its road mask) kept as a file beside its zip, not in it: a hit hard-links it into the
# session folder (place) and keeping one hard-links the session's file in (Side on store), so neither writes its
# bytes again: every warm visit unzipped and wrote each far texture, ~0.5 GB of a warm 8 min drive at 150 mph
# (2026-11-04, Discord: "hard on the drive"). Zips of before keep them inside and still load.
# (and a block's base photo, earthd Server.base_revisit_key: its photo linked the same way, the game's packed copy of it
# written as a file of its own both ways, for that one lives in the game's cache folder, which the game writes; and a
# finished far tile, farfin: its texture and road mask linked beside it)
SIDE_KINDS = frozenset({"far", "fartex", "basephoto", "farfin"})
SIDE_NAMES = ("tex.dds", "mask.dds", "photo", "base.dds")
SIDE_SUFFIXES = tuple("." + n for n in SIDE_NAMES) + (".roadasset",)


class Side:
    """A blob that is a file: its path (load: the kept file; store: a file to keep, linked in)."""
    __slots__ = ("path",)

    def __init__(self, path):
        self.path = path

    def read(self):
        with open(self.path, "rb") as f:
            return f.read()


def _side(path, name):
    return f"{path[:-4]}.{name}"


def _link_or_copy(src, dst):
    """dst becomes src's content atomically: a hard link (nothing written), a copy where links fail (another volume)."""
    import shutil
    tmp = f"{dst}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def place(blob, dst):
    """A loaded blob written to dst (atomically, staging): a Side hard-linked, bytes written."""
    import staging
    tmp = staging.tmp_for(dst)
    if isinstance(blob, Side):
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        # (a link only through a unique staging name: the fallback name, dst + ".tmp", is the one every writer opens
        # with "wb", and a link left there by a crash would have been truncated with the cache's file behind it)
        linked = False
        if tmp != dst + ".tmp":
            try:
                os.link(blob.path, tmp)
                linked = True
            except OSError:
                pass
        if not linked:
            import shutil
            shutil.copyfile(blob.path, tmp)
    else:
        with open(tmp, "wb") as f:
            f.write(blob)
    staging.replace(tmp, dst)


_HEAD = struct.Struct("<I")


def _encode(inside, side, extra, assets=None):
    """A record's bytes: the JSON (names, sizes, side files, extra) and the blobs one after the other."""
    header = {"names": list(inside), "sizes": [len(b) for b in inside.values()], "side": side, "extra": extra}
    if assets:
        # Older readers check for these original side names. Only numbered
        # .roadasset files exist, so they treat this record as a cache miss.
        header["assets"] = assets
    meta = json.dumps(header).encode("utf-8")
    return b"".join([_HEAD.pack(len(meta)), meta, *inside.values()])


def _decode(raw):
    """({name: bytes}, meta) of a record's bytes (_encode)."""
    n, = _HEAD.unpack_from(raw)
    meta = json.loads(raw[_HEAD.size:_HEAD.size + n])
    at, blobs = _HEAD.size + n, {}
    for name, size in zip(meta["names"], meta["sizes"]):
        blobs[name] = raw[at:at + size]
        at += size
    if at != len(raw):
        raise ValueError("revisit: a record's blobs do not add up")
    return blobs, meta


def _write_sides(path, kind, blobs, put):
    """The SIDE_NAMES blobs of a SIDE_KINDS item as files beside its key (linked in when a Side), then put(side) (the
    record's append, which declares them): their names. The side files the record does not declare are removed
    first (a record of before that declared one is then a miss); its own are written before the record, as on dev:
    a record there means its files are (a record appended before its texture replaced the one of before let a
    failure or a stop between serve the old texture under the new record: a pending photo as corrected, Codex r276f
    P1). A failure after some of its own were written removes those (the key a miss, never an earlier record beside
    files that are not its own: a masked store that failed before its record left its mask beside an earlier
    maskless one, Codex r276c P2). A stop in that gap still leaves the record of before beside the new files: an
    inherited residual (the mask then is placed by the bulk restore, which checks sides by existence)."""
    side = [n for n in SIDE_NAMES if n in blobs] if kind in SIDE_KINDS else []
    if kind in SIDE_KINDS:
        for n in SIDE_NAMES:
            if n not in blobs:
                try:
                    os.remove(_side(path, n))
                except FileNotFoundError:
                    pass
    wrote = []
    try:
        for n in side:
            b = blobs[n]
            if isinstance(b, Side):
                if os.path.abspath(b.path) != os.path.abspath(_side(path, n)):
                    _link_or_copy(b.path, _side(path, n))
                    wrote.append(n)
            else:
                st = f"{_side(path, n)}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(st, "wb") as f:
                    f.write(b)
                os.replace(st, _side(path, n))
                wrote.append(n)
        put(side)
    except BaseException:
        for n in wrote:
            try:
                os.remove(_side(path, n))
            except OSError:
                pass
        raise
    return side


UNTIL_KEY = "_until"         # (an item's extra: the time it is kept until, store's until)


def store(cache_dir, kind, k, blobs, extra=None, where=None, code=None, until=None, *, sources=None):
    """Keep an item under key k: blobs {name: bytes, or Side(path): a file linked in}, extra JSON data; where (where()):
    the place it stands, for the map's cache view (a sidecar line; code: its code value there, format_marker's for a
    format-keyed item, else code_key); until (unix s): kept only until then (Build.kept_until: built on an answer that
    expires), load finds none after it. Never raises; False when not kept."""
    if not ON or kind in SKIP:
        return False
    if until is not None:
        if until <= time.time():
            return False
        extra = dict(extra or {}, **{UNTIL_KEY: float(until)})
    path = _path(cache_dir, kind, k)
    try:
        if kind in SIDE_KINDS and any(n in blobs for n in SIDE_NAMES):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        assets = None
        if sources and kind in ("roadsg", "rskin"):
            import roadassets
            os.makedirs(os.path.dirname(path), exist_ok=True)
            assets = roadassets.keep(path, blobs, sources)

        def put(side):
            if assets:
                side = list(assets)
            inside = {n: (b.read() if isinstance(b, Side) else b) for n, b in blobs.items() if n not in side}
            revisitpack.store_for(cache_dir).put(kind, k, _encode(inside, side, extra, assets))
        _write_sides(path, kind, blobs, put)
        if where is not None:
            _note(cache_dir, kind, k, where, code)
        return True
    except Exception:
        return False


def has(cache_dir, kind, k):
    """Is item k kept (in a pack, or a zip of before)? Nothing read. In a stale() scope: or under an older generation's
    key."""
    if not _stale_alone(kind) and _has(cache_dir, kind, k):
        return True
    return any(_has(cache_dir, kind, alt) for _gid, alt in _stale_alts(kind, k))


def _has(cache_dir, kind, k):
    try:
        if revisitpack.store_for(cache_dir).has(kind, k):
            return True
    except Exception:
        pass
    return os.path.exists(_path(cache_dir, kind, k))


def load(cache_dir, kind, k):
    """({name: bytes}, extra) of the item under key k, or None when there is none (or it cannot be read). In a stale()
    scope a miss falls back to the item an older generation kept in its place (its key then: _alias), newest first;
    with only the current one is not read at all (what is shown together is all of one generation) and a miss raises
    StaleMiss (nothing is to be built in that scope)."""
    ctx = getattr(_tl, "stale", None)
    if not _stale_alone(kind):
        got = _load(cache_dir, kind, k)
        if got is not None:
            return got
    if ctx is None or kind not in STALE_KINDS:
        return None
    for gid, alt in _stale_alts(kind, k):
        got = _load(cache_dir, kind, alt)
        if got is not None:
            _stale_stats["hits"] += 1
            _tl.stale_hit = gid
            return got
    _stale_stats["misses"] += 1
    if ctx[1]:
        raise StaleMiss(kind)
    return None


def _load(cache_dir, kind, k):
    if not ON or kind in SKIP:
        return None
    path = _path(cache_dir, kind, k)
    try:
        raw = revisitpack.store_for(cache_dir).get(kind, k)
    except Exception:
        raw = None
    if raw is not None:
        try:
            blobs, meta = _decode(raw)
        except (ValueError, KeyError, TypeError, struct.error):
            return None
        return _with_sides(path, blobs, meta)
    if not os.path.exists(path):
        return None
    try:            # (a zip of before)
        with zipfile.ZipFile(path) as z:
            meta = json.loads(z.read("meta.json"))
            blobs = {name: z.read(name) for name in meta["names"]}
    except Exception:
        return None
    record = _encode(blobs, list(meta.get("side") or ()), meta.get("extra"))
    got = _with_sides(path, blobs, meta)
    if got is not None:         # (moved into this process's pack: one file fewer, read quicker next time)
        try:
            revisitpack.store_for(cache_dir).put(kind, k, record)
            os.remove(path)
        except Exception:
            pass
    return got


def locate(cache_dir, kind, k):
    """(where item k's record lies (revisitpack.Store.locate), {side name: kept file}) of a pack item, or None (none
    kept, kept in a zip of before, or one of its side files gone): for a native reader of many items at once
    (farrestore). The side files are touched, as a load does. In a stale() scope: an older generation's in its place."""
    got = None if _stale_alone(kind) else _locate(cache_dir, kind, k)
    if got is None:
        for _gid, alt in _stale_alts(kind, k):
            got = _locate(cache_dir, kind, alt)
            if got is not None:
                _stale_stats["hits"] += 1
                break
    return got


def _locate(cache_dir, kind, k):
    if not ON or kind in SKIP:
        return None
    try:
        loc = revisitpack.store_for(cache_dir).locate(kind, k)
    except Exception:
        return None
    if loc is None:
        return None
    sides = {}
    if kind in SIDE_KINDS:
        path = _path(cache_dir, kind, k)
        for n in SIDE_NAMES:
            sp = _side(path, n)
            try:
                os.utime(sp, None)
            except FileNotFoundError:
                continue
            except OSError:
                pass
            sides[n] = sp
    return loc, sides


def _with_sides(path, blobs, meta):
    """(blobs with the item's side files as Side, extra), or None when one of them is gone (cut back alone: built
    again). The side files are touched (used: kept longest when cut back)."""
    extra = meta.get("extra")
    if isinstance(extra, dict) and extra.get(UNTIL_KEY) is not None and time.time() >= float(extra[UNTIL_KEY]):
        return None             # (built on an answer that has expired since: built again)
    if "assets" in meta:
        import roadassets
        return (blobs, extra) if roadassets.restore(path, blobs, meta) else None
    side = meta.get("side") or ()
    for n in side:
        sp = _side(path, n)
        if not os.path.exists(sp):
            return None
        blobs[n] = Side(sp)
        try:
            os.utime(sp, None)
        except OSError:
            pass
    return blobs, meta.get("extra")


def prune(cache_dir, pinned=(), before=None):
    """The cache cut back to MAX_MB (the server's start; revisitpack.prune): the oldest packs, zips of before and
    files kept beside the items first; pinned (the saved areas' keys) kept. -> (units removed, packs merged, bytes
    left)."""
    return revisitpack.prune(cache_dir, MAX_MB * 1e6, pinned, before,
                             files_match=lambda n: n.endswith(".zip") or n.endswith(SIDE_SUFFIXES))


def live_prune(cache_dir, pinned=None, protect_s=revisitpack.PROTECT_S, now=None, force=False):
    """Mid-session throttled revisit pack eviction keeping revisit/ under MAX_MB."""
    return revisitpack.live_prune(cache_dir, MAX_MB * 1e6, pinned=pinned, protect_s=protect_s,
                                  files_match=lambda n: n.endswith(".zip") or n.endswith(SIDE_SUFFIXES),
                                  now=now, force=force)


def swap(text, tokens):
    """text with each (a, b) of tokens replaced in turn."""
    for a, b in tokens:
        text = text.replace(a, b)
    return text


SHAPE_RE = re.compile(r'"(?:shape|texture)":"([^"]+)"')   # (texture: a town sign's face, townsigns.write_face)


def shapes_in(text, vfs_dir):
    """The file names of the shapes a tile's JSON points to in vfs_dir."""
    pre = vfs_dir.rstrip("/") + "/"
    return sorted({s[len(pre):] for s in SHAPE_RE.findall(text) if s.startswith(pre) and "/" not in s[len(pre):]})
