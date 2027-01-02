"""One process does a piece of work while the server's other processes wait for its result (2026-10-23).

The server's processes (the main one, the two terrain-block processes, the far-tile, road-tile and far-building
workers) all start on a new place at once and need the same things: a fresh place's network log on a PC showed 51 %
of the Overture requests and 72 % of the OpenStreetMap ones repeated by another process within ~0.1 s (146 of ~400 MB),
and every process planned the same road cells (plancache.py). The in-process locks (threads) never saw each other.

once(lock, ready, ...) before such a piece of work, whose result lands in a file: ready() returns the result when the
file is there. A lock file (O_EXCL) says who does it; the others poll ready() while it exists. The lock holds how
urgent its holder is (the request kind's rank, then the process's PRIORITY, the niceness the server gave it): a
process waits only for a holder at least as urgent as itself, so the terrain block under the car never waits behind
a background fetch or a road tile's process below it. A lock older than STALE_S (its process died) is taken over; a
wait longer than wait_s does the work itself. A holder touches its locks every HEARTBEAT_S while it holds them, so a
long piece of work is never taken for a dead one's. A lock holds its taker's token (a random number): it is taken,
taken over (stale, or its holder gone) and released only under its guard (_guard, an OS file lock: one process
at a time), and removed only while its token is the one expected, so two processes breaking the same dead
holder's lock never remove the new holder's after it (as stageshare.rs's claims, its folder lock and owner tokens).
The guard is polled, never waited on blindly (GUARD_WAIT_S): when it is not had nothing changes and the caller hears
"not now" (take: not taken; break_dead: not broken; release: put off, retried by the heartbeat thread), so callers'
deadlines and cancel checks still hold with a guard's holder stopped or stuck.

Where the lock files are (local_locks, where): beside their work by default. With the cache on a hard disk of its own
(an external USB drive: Windows says it has a seek penalty, or cannot say, and the temporary folder is on another
local drive), they go to the temporary folder instead, LOCAL_DIR, named by the hash of the cache's real path and the
lock's path in it: every lock is a create, a write, touches and a delete, each a seek or two on that disk (a
write-through USB drive: its file record and its folder's index), for nothing that has to last. A drive traced on new
ground made ~360 lock files a km (dem/locks, mapdata's layer and range-block locks) and ~280 DEM mirror claims
(dem.py), about a third of the cache's file creates and deletes. The decision is made once by the server (earthd:
before its workers start) and inherited in LOCAL_ENV. Servers sharing a cache agree on it (_agree: each one's choice
kept in the cache, SERVERS_DIR, its liveness an OS lock it holds while it runs): a server follows the ones already
running on that cache, whatever its own switch or temporary folder, so a claim is one file for all of them (Codex 1672
r1 P2 #1). The locks move only when nothing else runs on the cache, no other PC used it lately and its drive is not
shared (r2). A server that cannot tell where the others keep theirs keeps its own beside their work, as before, and
says why in one warning (round 3, the user: fall back loudly); it does not start (Refused) only when it sees a running
server whose locks are where it cannot use them.
"""
import atexit
import errno
import hashlib
import json
import logging
import ntpath
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid

import jobtrace

log = logging.getLogger("earthd.xproc")

STALE_S = 120.0
HEARTBEAT_S = 20.0          # s between touches of the locks this process holds (_hold): a holder at work is never stale
ALIVE_RECHECK_S = 1.0       # s between looks at whether a lock's holder still runs (once, _await_part)
POLL_S = 0.05
PRIORITY = 0                # this process's niceness above the server's (blockworker.init's nice)
KIND_RANK = {"urgent": 0, "demand": 1, "prefetch": 2, "background": 3, "predownload": 4}
RUN_ENV = "BNGE_ROADZ_SESSION"      # (earthd's; not BNE_: those are part of the revisit cache's code key)
WAIT_ENV = "BNGE_XPROC_WAITS"       # per-run folder of active external lock waits (pools.py watchdog)
WAIT_PREFIX = "bnge_waits_"
RUN_KEEP_S = 86400.0
LATE_RUN = "-late"  # what the late pool's processes add to the server run's name (blockworker.late_env)
LOCAL_ENV = "BNGE_XPROC_LOCAL"      # this run's folder for lock files ("" or unset: beside their work), set by earthd
ROOT_ENV = "BNGE_XPROC_ROOT"        # the cache folder it was decided for: only locks under it move (set by earthd)
SWITCH_ENV = "BNGE_LOCKS_LOCAL"     # the player's switch: auto (the default) / on / off
MAX_WAIT_HOPS = 4
LOCAL_KEEP_S = 86400.0              # s: a file in the local folder older than this is a dead process's (prune_local)
SERVERS_DIR = "xproc-servers"       # in the cache: each server's choice (_agree), its .live file OS-locked while it runs
HOSTS_KEEP_S = 30 * 86400.0         # s: a cache another PC's server used within this long moves no locks (_agree)
DECIDE_WAIT_S = 10.0                # s between "waiting" notes while the cache's decision guard is held by another
DECIDE_GIVEUP_S = 300.0             # s the guard is waited for in all: then this server's locks stay beside their work
GUARDS = "guards"                   # the local folder's guard files (_guard_path), never pruned
_IS_NT = os.name == "nt"
# (the folder or None, read from the env yet, the cache root's spellings (real, as given) or None, the folder + sep)
_LOCAL = [None, False, None, None]


def _norm(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _local_dir():
    if not _LOCAL[1]:
        d, root = os.environ.get(LOCAL_ENV) or None, os.environ.get(ROOT_ENV) or None
        d = os.path.normpath(d) if d else None
        roots = None
        if root:
            given = _norm(root).rstrip(os.sep)
            try:
                real = _norm(_real(root)).rstrip(os.sep)
            except (OSError, ValueError):
                real = given
            roots = (real, given) if real != given else (real,)
        _LOCAL[:] = [d, True, roots, (os.path.normcase(d) + os.sep) if d else None]
    return _LOCAL[0]


def where(path):
    """The file this run keeps path's lock (or claim) in: path itself, or with local_locks on, a file in the local
    folder named by the hash of the cache's real path and path's place in it (the same for every process of every
    server on this PC that uses path, whatever its spelling: abspath, normcase, and a link or junction to the cache
    followed). A path already there is its own; one outside the cache folder the decision was made for (ROOT_ENV: a
    lock in the game's folder, say, shared with servers of other caches) stays beside its work."""
    d = _LOCAL[0] if _LOCAL[1] else _local_dir()
    if d is None:
        return path
    full = _norm(path)
    if full.startswith(_LOCAL[3]):
        return path
    roots = _LOCAL[2]
    if roots is not None:
        for r in roots:
            if full.startswith(r + os.sep):
                full = roots[0] + full[len(r):]
                break
        else:
            return path
    h = hashlib.sha1(full.encode("utf-8", "surrogateescape")).hexdigest()
    return os.path.join(d, h[:2], h[2:18] + "-" + os.path.basename(full)[-60:])


class Refused(RuntimeError):
    """A server positively running on this cache (its .live lock held) whose readable entry says its lock files are in
    a folder this one cannot use (another PC's or another user's temporary folder): this server does not start, rather
    than split every claim with it (Codex 1672 r2 P2 #5). earthd says why. Anything less sure (the registry not made or
    read, its guard not had, an entry unreadable, a server whose liveness cannot be told, this one's entry not written):
    the locks stay beside their work, said in one warning (_fall_back)."""


def local_locks(cache_dir, mode=None):
    """Decide where this run's lock files go, before the server starts its workers (they inherit LOCAL_ENV): the
    local folder (returned) or beside their work (None). mode (SWITCH_ENV): on, off, auto: on when the cache is on a
    local drive other than the temporary folder's (a local one too) that is not known to be an SSD (_apart_and_slow).
    The folder is used only when it can be written in (_usable), and the servers already running on this cache decide
    over this one's switch (_agree). Raises Refused (LOCAL_ENV left empty) when a running server's locks are where
    this one cannot use them."""
    mode = (os.environ.get(SWITCH_ENV) or "auto") if mode is None else mode
    mode = str(mode).strip().lower()
    want = mode in ("1", "on", "yes", "true") or (mode == "auto" and _apart_and_slow(cache_dir))
    os.environ[LOCAL_ENV] = os.environ[ROOT_ENV] = ""
    _LOCAL[1] = False
    d, unusable = _usable_why(_local_folder()) if want else (None, None)
    d = _agree(cache_dir, d, unusable)
    os.environ[LOCAL_ENV] = d or ""
    os.environ[ROOT_ENV] = _norm(cache_dir) if d else ""
    _LOCAL[1] = False
    _local_dir()
    return d


def _local_folder():
    import tempfile
    user = os.getuid() if hasattr(os, "getuid") else 0
    return os.path.join(tempfile.gettempdir(), f"bnge-xproc-{user}", "locks")


def _probe(folder):
    p = os.path.join(folder, f".probe-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    os.remove(p)


def _usable(d, quiet=False):
    """_usable_why's folder, its reason said loudly unless quiet."""
    d, why = _usable_why(d)
    if why and not quiet:
        _say_unusable(why)
    return d


def _say_unusable(why):
    log.warning("lock files: %s: they stay beside their work in the cache", why)


def _usable_why(d):
    """(d, None) with d (made when missing) when every file take() makes there can be made, else None, said loudly: a file made and
    removed in d, in its GUARDS folder and in every shard folder already there, and every guard file there opened for
    writing (an existing folder this user may not write in kept every lock unmade, take: unlocked, and the DEM mirror
    unwritten: Codex 1672 r1 P2 #3, r2 P2 #4), else (None, why). A shard's name that is not a folder of its own (a
    link): not used. A name the OS cannot take (an embedded NUL) raises ValueError."""
    try:
        guards = os.path.join(d, GUARDS)
        os.makedirs(guards, exist_ok=True)
        _probe(d)
        _probe(guards)
        for e in os.scandir(d):
            if _SHARD_NAME.match(e.name):
                if not e.is_dir(follow_symlinks=False):
                    raise OSError(f"{e.path} is not a folder")
                _probe(e.path)
        for e in os.scandir(guards):
            if e.name.endswith(".guard"):
                os.close(os.open(e.path, os.O_RDWR | getattr(os, "O_BINARY", 0)))
        return os.path.normpath(d), None
    except OSError as e:
        return None, f"{d} cannot be written in ({e})"


def _host():
    return socket.gethostname().lower() or "?"


_SERVER = [None, None, None]        # this process's entry in its cache's SERVERS_DIR (_agree), the fd holding its .live
                                    # file's OS lock (its liveness), the pid that took it (a forked child never lets go)


def _agree(cache_dir, d, unusable=None):
    """The local folder this server uses (d: its own choice, or None), decided under the cache's own guard (an OS lock
    in SERVERS_DIR) with every server of the cache seen: each one holds an OS lock on its entry's .live file while it
    runs (_live: a missed refresh, a suspend or a reused pid never hides a running server or keeps a dead one: Codex
    1672 r2 P2 #2). Running servers decide: this one follows their folder whatever its own switch or temporary folder
    (only the same PC's, a folder this one can use), so a claim is one file for all of them. Moved only when nothing
    runs on the cache, no other PC's server used it within HOSTS_KEEP_S and its drive is not shared (_shared: a PC that
    comes later could not see the locks: r2 P2 #5). Anything that cannot be told (the guard waited for in vain, a
    listing or an entry that fails: r2 P2 #3) keeps the locks beside their work, said once (_fall_back: round 3);
    only a running server positively seen with its locks where this one cannot use them raises Refused. This
    server's entry written (and its .live locked) before the guard is let go; kept after it ends (another PC's tells
    the next server there that it used the cache). unusable: why this server's own folder cannot be used, said in
    the same warning when it falls back (one warning, Codex 1672 r3 P3), else on its own."""
    forget_server()
    reg = os.path.join(cache_dir, SERVERS_DIR)

    def fall(why):
        return _fall_back(why + ([f"this server's own folder for them, {unusable}"] if unusable else []))
    try:
        os.makedirs(reg, exist_ok=True)
    except OSError as e:
        return fall([f"the cache's server list {reg} cannot be made ({e})"])
    end = time.monotonic() + DECIDE_GIVEUP_S
    while True:
        with _Lockfile(os.path.join(reg, "decide.guard"), max(0.0, min(DECIDE_WAIT_S, end - time.monotonic()))) as g:
            if g.err is not None:
                return fall([f"the cache's decision guard in {reg} cannot be {g.what} ({g.err})"])
            if g.ok:
                return _decide(reg, cache_dir, d, unusable)
        if time.monotonic() >= end:
            return fall([f"another server has been deciding where the lock files of this cache go for over "
                               f"{DECIDE_GIVEUP_S:.0f} s ({reg}/decide.guard held); this server's entry is not "
                               f"written, so the next server will not see it"])
        log.info("lock files: waiting for another server deciding where this cache's lock files go (%s)", reg)


def _fall_back(why):
    """None (the locks beside their work, as before local locks), said in one warning with every reason (round 3)."""
    log.warning("lock files: kept beside their work in the cache, because %s. Where this cache's other servers keep "
                "theirs cannot be told: if one of them moved its lock files, both servers may at times do the same "
                "work. %s=off on every server of this cache keeps them all in the cache", "; ".join(why), SWITCH_ENV)
    return None


def _decide(reg, cache_dir, d, unusable=None):
    """_agree under the guard. Every server named in the list is looked at, by its .live file as well as its .json: a
    running one (its .live held, or that cannot be told) whose entry is missing, or gone between the listing and the
    look, cannot be placed, so it is a doubt (Codex 1672 r3 P2 #2), never a server forgotten."""
    me, pid = _host(), os.getpid()
    why = []                            # (what cannot be told: the locks stay beside their work, said once)
    try:
        names = os.listdir(reg)
    except OSError as e:
        names = []
        why.append(f"the cache's server list {reg} cannot be read ({e})")
    bases = sorted({n[:-5] for n in names if n.endswith((".json", ".live")) and len(n) > 5})
    live, others, now = [], False, time.time()
    for base in bases:
        p = os.path.join(reg, base + ".json")
        state = _live(os.path.join(reg, base + ".live"))
        try:
            age = now - os.stat(p).st_mtime
            with open(p, encoding="utf-8") as fh:
                e = json.load(fh)
            host, their = str(e.get("host") or ""), e.get("dir")
            if not isinstance(their, str):
                raise ValueError("no folder")
        except FileNotFoundError:
            if state is not False:      # (running, or cannot be told: where its locks are is not known)
                why.append(f"a running server's entry {p} cannot be found")
            continue                    # (else a .live left by a server that never wrote its entry: nothing)
        except (OSError, ValueError, AttributeError) as err:
            if state is False:
                others = True           # (a dead one's that cannot be read: maybe another PC's, moves nothing)
                continue
            why.append(f"a running server's entry {p} cannot be read ({err})")
            continue
        if state is not False:          # (None: cannot be told, counted as running; refused for only when True)
            live.append((host, their, state is True))
        elif host != me:
            if age > HOSTS_KEEP_S:
                _unlink(p)
                _unlink(p[:-5] + ".live")
            else:
                others = True           # (another PC's server used this cache lately: it may come back)
        else:
            _unlink(p)                  # (a server of this PC that ended)
            _unlink(p[:-5] + ".live")
    if live:
        apart = []
        for h, t, sure in live:
            if t == "":
                continue
            try:
                ok = h == me and _ours(t) and _usable(t, quiet=True)
            except ValueError as err:   # (a name the OS cannot take, an embedded NUL: that entry is a doubt, and a
                why.append(f"a running server's entry ({h}) names a folder that cannot be used ({err})")
                continue                # positive refusal for another one below still wins: Codex 1672 r3 P3)
            if not ok:
                apart.append((h, t, sure))
        for h, t, sure in apart:
            if sure:
                raise Refused(f"a server already running on this cache ({h}) keeps its lock files in {t}, where this "
                              f"one cannot use them: stop it, or start it with {SWITCH_ENV}=off, then start this "
                              f"one again")
        for h, t, _ in apart:
            why.append(f"a server on this cache ({h}) that may be running keeps its lock files in {t}, where this one "
                       f"cannot use them")
        dirs = {t for _, t, _ in live}
        if len(dirs) > 1:
            why.append(f"the servers running on this cache ({', '.join(sorted({h for h, _, _ in live}))}) keep their "
                       f"lock files in different places ({', '.join(sorted(repr(x) for x in dirs))})")
    if why:
        d = None
    elif live:
        theirs = live[0][1]
        if theirs == "":
            if d:
                log.info("lock files: kept in the cache, as the server already running on it keeps them")
            d = None
        else:
            if d != theirs:
                log.info("lock files: in %s, as the server already running on this cache keeps them", theirs)
            d = theirs
    elif d and others:
        log.info("lock files: kept in the cache (a server of another PC used it within %d days)",
                 HOSTS_KEEP_S // 86400)
        d = None
    elif d and _shared(cache_dir):
        log.info("lock files: kept in the cache (its drive is shared with other PCs, or that cannot be told)")
        d = None
    err = _publish(reg, me, pid, d)
    if err:
        why.append(err)
    if why:
        return _fall_back(why + ([f"this server's own folder for them, {unusable}"] if unusable else []))
    if unusable and d is None:
        _say_unusable(unusable)
    return d


def _ours(d):
    """Is d a folder of the kind _local_folder names (another server's own: not just any path an entry gives)?"""
    d = os.path.normpath(d)
    return os.path.isabs(d) and os.path.basename(d) == "locks" and \
        os.path.basename(os.path.dirname(d)).startswith("bnge-xproc-")


def _live(path):
    """Does the server whose .live file this is still run? True: its OS lock is held; False: not held (or no such
    file: it ended, or never started); None: cannot be told (counted as running): the file not opened, or the lock try
    failed other than by contention (_lock_nb: ENOLCK, EIO... on a stopped server's file is no sign it runs, Codex
    1672 r3 P2 #1)."""
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        got = _lock_nb(fd)
    except OSError:
        os.close(fd)
        return None
    if got:
        _unlock(fd)                     # (closes fd)
        return False
    os.close(fd)
    return True


def _publish(reg, me, pid, d):
    """This server's entry written and its .live file locked for its life (_SERVER): None. Else why not (the caller
    keeps the locks beside their work: a server the next one cannot see would split from it if they moved, Codex
    1672 r2 P2 #3)."""
    base = os.path.join(reg, re.sub(r"[^A-Za-z0-9_.-]", "_", me) + f"-{pid}")
    try:
        fd = os.open(base + ".live", os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    except OSError as e:
        return f"this server's entry in {reg} cannot be made ({e}), so the next server will not see it"
    if not _try_lock(fd):
        os.close(fd)
        return f"this server's entry in {reg} cannot be locked, so the next server will not see it"
    for i in range(3):
        if _write_entry(base + ".json", {"host": me, "pid": pid, "dir": d or ""}):
            break
        time.sleep(0.1 * (i + 1))       # (a scanner holding the new file a moment, on Windows)
    else:
        _unlock(fd)
        return f"this server's entry in {reg} cannot be written, so the next server will not see it"
    _SERVER[:] = [base + ".json", fd, os.getpid()]
    _at_exit()
    return None


def _write_entry(path, entry):
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(entry, fh)
        os.replace(tmp, path)
        return True
    except OSError:
        _unlink(tmp)
        return False


def _unlink(p):
    try:
        os.remove(p)
    except OSError:
        pass


def forget_server():
    """This server's .live lock let go (it reads as ended from now on); its entry kept: another PC's tells the next
    server there that it used the cache, a dead one of this PC is removed by the next decision. Only by the process
    that took it (a forked child exiting never lets go of its parent's)."""
    path, fd, owner = _SERVER
    if fd is None or owner != os.getpid():
        return
    _SERVER[:] = [None, None, None]
    _unlock(fd)


_EXIT_SET = [False]


def _at_exit():
    if not _EXIT_SET[0]:
        _EXIT_SET[0] = True
        import atexit
        atexit.register(forget_server)


class _Lockfile:
    """An OS lock on path, polled up to wait_s (ok: held). Not had: ok False (busy past wait_s), err set (the file
    cannot be opened, or its lock try fails other than by contention: _lock_nb)."""

    def __init__(self, path, wait_s):
        self.path, self.wait_s, self.fd, self.ok, self.err, self.what = path, wait_s, None, False, None, "opened"

    def __enter__(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        except OSError as e:
            self.err = e
            return self
        end = time.monotonic() + self.wait_s
        while True:
            try:
                if _lock_nb(fd):
                    break
            except OSError as e:        # (no lock there at all: not another holder, nothing to wait for)
                os.close(fd)
                self.err, self.what = e, "locked"
                return self
            if time.monotonic() >= end:
                os.close(fd)
                return self
            time.sleep(0.02)
        self.fd, self.ok = fd, True
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            _unlock(self.fd)
            self.fd = None
        return False


NETWORK_FS = frozenset(("nfs", "nfs4", "cifs", "smb3", "smbfs", "ncpfs", "afs", "9p", "virtiofs", "ceph", "glusterfs",
                        "lustre", "beegfs", "gpfs", "davfs", "fuse.sshfs", "fuse.glusterfs", "fuse.davfs2",
                        "fuse.rclone", "fuse.s3fs", "fuse.cephfs"))


def _shared(cache_dir, mounts=None):
    """Can other PCs reach this cache's files (a server of theirs could come while this one runs, and not see locks
    moved here: Codex 1672 r2 P2 #5)? Windows: a UNC path or a drive that is not local, or a share on the cache's
    drive in LanmanServer's list (the default admin shares are not in it: not seen), or that list cannot be read.
    Elsewhere: the cache on a network file system (mounts: /proc/self/mounts' text; an export of a local disk is not
    seen). Anything that cannot be told: shared."""
    try:
        real = _real(cache_dir)
        if _IS_NT:
            drive = ntpath.splitdrive(real)[0]
            if not _letter(drive) or _drive_type(drive + "\\") not in (2, 3):
                return True
            shares = _lanman_shares()
            if shares is None:
                return True
            for vals in shares.values():
                for v in (vals if isinstance(vals, (list, tuple)) else [vals]):
                    if isinstance(v, str) and v[:5].lower() == "path=" and \
                            ntpath.splitdrive(v[5:])[0].lower() == drive.lower():
                        return True
            return False
        if mounts is None:
            with open("/proc/self/mounts", encoding="utf-8", errors="surrogateescape") as fh:
                mounts = fh.read()
        best, kind = None, None
        for line in mounts.splitlines():
            f = line.split()
            if len(f) < 3:
                continue
            mnt = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[1])
            if (mnt == "/" or real == mnt or real.startswith(mnt.rstrip("/") + "/")) and \
                    (best is None or len(mnt) >= len(best)):
                best, kind = mnt, f[2]
        return kind is None or kind in NETWORK_FS
    except Exception:
        return True


def _lanman_shares():
    """Windows' shares of this PC ({name: its REG_MULTI_SZ lines, "Path=E:\\..." among them}; {} with none), None
    when the list cannot be read."""
    try:
        import winreg
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\LanmanServer\Shares")
        except FileNotFoundError:
            return {}
        out = {}
        with k:
            for i in range(100000):
                try:
                    name, val, _ = winreg.EnumValue(k, i)
                except OSError as e:
                    if getattr(e, "winerror", None) == 259:     # ERROR_NO_MORE_ITEMS
                        return out
                    return None
                out[name] = val
        return None
    except Exception:
        return None


def _drive_type(root):
    """Windows' GetDriveTypeW for root ("E:\\"): 2 removable, 3 fixed, 4 remote; 0 and 1: cannot be told."""
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(root)


def _letter(drive):
    return len(drive) == 2 and drive[1] == ":"


def _apart_and_slow(cache_dir):
    """Windows: is cache_dir on a local drive (fixed or removable, not a network share) other than the temporary
    folder's, one that does not say it is an SSD (no seek penalty), with the temporary folder on a local drive too
    (a share or a mapped network drive would carry every lock over the network: Codex 1672 r1 P2 #4; a drive type that
    cannot be told: not moved)? A USB bridge may not answer the seek penalty query: unknown counts as slow (moving the
    locks off a fast drive costs nothing either). The drives are the ones the folders really are on (realpath: a link
    on a local disk to a share is the share). Elsewhere: False."""
    if not _IS_NT:
        return False
    try:
        import tempfile
        drive = ntpath.splitdrive(_real(cache_dir))[0]
        temp = ntpath.splitdrive(_real(tempfile.gettempdir()))[0]
        if not _letter(drive) or not _letter(temp) or drive.lower() == temp.lower():
            return False            # (a UNC path: a share's locks may be other PCs' too; the same drive: no gain)
        if _drive_type(drive + "\\") not in (2, 3) or _drive_type(temp + "\\") not in (2, 3):
            return False            # DRIVE_REMOVABLE, DRIVE_FIXED: both local
        return seek_penalty(drive) is not False
    except Exception:
        return False


def _real(p):
    """p's real path, its links and junctions followed as far as they exist (a \\\\?\\UNC\\ answer as \\\\server)."""
    r = os.path.realpath(os.path.abspath(p))
    if r.startswith("\\\\?\\UNC\\"):
        r = "\\\\" + r[8:]
    elif r.startswith("\\\\?\\"):
        r = r[4:]
    return r


def seek_penalty(path):
    """True when the drive under path says it is a hard drive (a seek penalty), False for an SSD, None when it cannot
    be asked (not Windows, a network share, no answer from a USB bridge)."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if len(drive) != 2 or drive[1] != ":":
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE)
    k32.DeviceIoControl.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.CreateFileW("\\\\.\\" + drive, 0, 3, None, 3, 0, None)     # (no access rights: the query needs none)
    if h is None or h == wintypes.HANDLE(-1).value:
        return None
    try:
        query = (ctypes.c_uint32 * 3)(7, 0, 0)          # StorageDeviceSeekPenaltyProperty, PropertyStandardQuery
        out = (ctypes.c_uint8 * 12)()                   # DEVICE_SEEK_PENALTY_DESCRIPTOR: Version, Size, the BOOLEAN
        got = wintypes.DWORD(0)
        if not k32.DeviceIoControl(h, 0x2D1400, query, ctypes.sizeof(query), out, ctypes.sizeof(out),
                                   ctypes.byref(got), None) or got.value < 9:
            return None
        return bool(out[8])
    finally:
        k32.CloseHandle(h)


_SHARD_NAME = re.compile(r"[0-9a-f]{2}\Z")                       # where(): h[:2]
_LOCK_NAME = re.compile(r"[0-9a-f]{16}-(?=[^/\\]{1,60}\Z)[^/\\]*\.(?:lock|claim)\Z")    # h[2:18]-basename[-60:]


def prune_local(max_age_s=LOCAL_KEEP_S):
    """Files in the local folder older than max_age_s removed (left by processes that ended holding them: a held
    lock is touched every HEARTBEAT_S, a claim lives a tile's decode). Returns how many. Each one's age looked at
    again and the file removed under its guard (_guard, as take and the DEM mirror's claims take one over): one taken
    over since the first look is a new holder's, kept (Codex 1672 r1 P2 #2). Only files named as where() names them
    (_LOCK_NAME) in folders named as where() names its shards (_SHARD_NAME), neither a link, are ever looked at: a
    deletion boundary by what this module makes, nothing else in the folder however old (Codex 1672 r2 P1)."""
    d = _local_dir()
    n = 0
    if d is None:
        return n
    try:
        shards = [e for e in os.scandir(d) if _SHARD_NAME.match(e.name) and e.is_dir(follow_symlinks=False)]
    except OSError:
        return n
    for s in shards:
        try:
            names = [e.name for e in os.scandir(s.path)
                     if _LOCK_NAME.match(e.name) and e.is_file(follow_symlinks=False)]
        except OSError:
            continue
        for name in names:
            q = os.path.join(s.path, name)
            try:
                if time.time() - os.stat(q).st_mtime <= max_age_s:
                    continue
            except OSError:
                continue
            with _guard(q, 0.0) as g:
                if not g.ok:
                    continue            # (busy: being taken now; the next start's prune)
                try:
                    if time.time() - os.stat(q).st_mtime > max_age_s:
                        os.remove(q)
                        n += 1
                except OSError:
                    pass
    return n


_FAVOURED = [0]             # jobs of this process running as favoured() now
_HELD = {}                  # lock -> its token: the locks this process holds now (take, release), touched by _heartbeat
_HELD_LOCK = threading.Lock()
_HEART = [0]                # the pid whose _heartbeat thread runs (a forked child starts its own)
_PENDING = {}               # lock -> token: this process's releases still to do (their guard was busy: _retry_pending)
_MINE = threading.local()   # .held: the locks this thread took and holds (once's live_s: a waiter holding none)
_WAITS = {}                 # (waiter_pid, tid) -> (holder_pid, lock_path)
_WAITS_LOCK = threading.Lock()


def init_waits():
    """Shared folder where waiting workers note the external lock holder they wait on (pools.py)."""
    d = os.environ.get(WAIT_ENV)
    if d:
        return d
    with _WAITS_LOCK:
        d = os.environ.get(WAIT_ENV)
        if not d:
            import scratchdir
            scratchdir.sweep(tempfile.gettempdir(), prefixes=(WAIT_PREFIX,))    # (a killed server's: no exit handler ran)
            d, release = scratchdir.hold(WAIT_PREFIX)
            os.environ[WAIT_ENV] = d
            atexit.register(release)
    return d


def _wait_set(holder_pid, lock):
    """Record that this thread currently waits for `lock` held by `holder_pid`."""
    if holder_pid is None or int(holder_pid) <= 0:
        return
    pid, tid = os.getpid(), threading.get_ident()
    hpid = int(holder_pid)
    if hpid == pid:
        return
    val = (hpid, lock)
    with _WAITS_LOCK:
        if _WAITS.get((pid, tid)) == val:
            return
        _WAITS[(pid, tid)] = val
    d = os.environ.get(WAIT_ENV)
    if not d:
        return
    path = os.path.join(d, f"{pid}_{tid}.wait")
    tmp = f"{path}.tmp"
    try:
        os.makedirs(d, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(f"{hpid}\n{lock}")
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _wait_clear():
    """Clear any external lock-holder wait note for this thread."""
    pid, tid = os.getpid(), threading.get_ident()
    with _WAITS_LOCK:
        had = _WAITS.pop((pid, tid), None)
    if had is None:
        return
    d = os.environ.get(WAIT_ENV)
    if d:
        try:
            os.remove(os.path.join(d, f"{pid}_{tid}.wait"))
        except OSError:
            pass


def _add_wait_edge(edges, seen, wpid, edge):
    key = (wpid, *edge)
    if key not in seen:
        seen.add(key)
        edges.setdefault(wpid, []).append(edge)


def _read_wait_file(entry, liveness):
    """(waiter_pid, (holder_pid, lock_path)) from a .wait file, removing dead-PID notes; or None."""
    name = entry.name
    if not name.endswith(".wait") or "_" not in name:
        return None
    try:
        wpid = int(name.split("_", 1)[0])
    except ValueError:
        return None
    is_live = liveness.get(wpid)
    if is_live is None:
        is_live = liveness[wpid] = alive(wpid)
    if not is_live:
        try:
            os.remove(entry.path)
        except OSError:
            pass
        return None
    try:
        with open(entry.path, "r", encoding="utf-8") as fh:
            raw = fh.read().splitlines()
        if len(raw) < 2:
            return None
        return wpid, (int(raw[0]), raw[1])
    except (OSError, ValueError):
        return None


def _read_wait_edges():
    """{waiter_pid: [(holder_pid, lock_path), ...]} across this process and WAIT_ENV."""
    edges = {}
    seen = set()
    with _WAITS_LOCK:
        local = list(_WAITS.items())
    for (wpid, _tid), edge in local:
        _add_wait_edge(edges, seen, wpid, edge)
    d = os.environ.get(WAIT_ENV)
    if not d or not os.path.isdir(d):
        return edges
    try:
        entries = list(os.scandir(d))
    except OSError:
        return edges
    liveness = {}
    for entry in entries:
        parsed = _read_wait_file(entry, liveness)
        if parsed is not None:
            _add_wait_edge(edges, seen, *parsed)
    return edges


def waited_holders(waiter_pids):
    """Sorted external holder PIDs whose live xproc lock any process in `waiter_pids` is waiting on."""
    own = {int(p) for p in waiter_pids if p is not None}
    if not own:
        return []
    edges = _read_wait_edges()
    if not edges:
        return []
    frontier = list(own)
    visited = set(own)
    holders = set()
    for _ in range(MAX_WAIT_HOPS):
        nxt = []
        for wpid in frontier:
            for hpid, lock in edges.get(wpid, ()):
                if hpid <= 0 or hpid in visited:
                    continue
                if _works(lock, hpid):
                    visited.add(hpid)
                    holders.add(hpid)
                    nxt.append(hpid)
        if not nxt:
            break
        frontier = nxt
    return sorted(holders)


def _hold(lock, token):
    """lock now this process's: touched every HEARTBEAT_S until released. A lock's age was all STALE_S went by: a
    central London cell planned for longer than 120 s on a busy machine had its claim taken over by the processes
    waiting for it while its planner still worked (and its release then removed the new holder's lock), the cell
    planned by several processes at once, a road tile past 300 s and its road processes restarted, 2026-11-13."""
    with _HELD_LOCK:
        if _HEART[0] != os.getpid():
            _HELD.clear()
            _PENDING.clear()
            _HEART[0] = os.getpid()
            threading.Thread(target=_heartbeat, name="xproc-heartbeat", daemon=True).start()
        _HELD[lock] = token
    _MINE.__dict__.setdefault("held", set()).add(lock)


def holds_none():
    """Does this thread hold no lock now (taken here, not released: a lock released by another thread counts as held
    here, the cautious side)?"""
    return not getattr(_MINE, "held", None)


def _heartbeat():
    me = os.getpid()
    while _HEART[0] == me:
        _WAKE.wait(min(PENDING_RETRY_S if _PENDING else HEARTBEAT_S, max(0.0, _NEXT_TOUCH[0] - time.monotonic())))
        _WAKE.clear()
        _beat()


def _beat():
    """One tick of the heartbeat: the held locks touched when due, first (no put-off release, however many, delays
    them past STALE_S), then one round of the put-off releases (PENDING_BATCH_S at most, no guard waited for)."""
    if time.monotonic() >= _NEXT_TOUCH[0]:
        _NEXT_TOUCH[0] = time.monotonic() + HEARTBEAT_S
        _touch_held()
    _retry_pending()


_NEXT_TOUCH = [0.0]
_WAKE = threading.Event()   # set when a release is put off (_PENDING): retried soon, not at the next heartbeat
PENDING_RETRY_S = 1.0       # s between tries of the releases whose guard was busy (_PENDING)
PENDING_BATCH_S = 0.5       # s one round of those tries takes at most (each one look at its guard, no wait)


def _retry_pending():
    """The releases put off (their guard busy) tried again: each removed under its guard while its token is still
    this process's. Not touched meanwhile (not in _HELD): one this process never gets back goes stale (STALE_S),
    and once this process is gone it is a dead holder's (break_dead)."""
    with _HELD_LOCK:
        todo = list(_PENDING.items())
    end = time.monotonic() + PENDING_BATCH_S
    for lock, token in todo:
        if time.monotonic() > end:
            break                   # (the rest at the next round)
        with _guard(lock, 0.0) as g:
            if not g.ok:
                continue            # (busy: the next round)
            done = _token_at(lock) != token or _remove(lock, 0.0)
        if done:
            with _HELD_LOCK:
                if _PENDING.get(lock) == token:
                    del _PENDING[lock]


def _touch_held():
    """Every lock this process holds touched now (its age: STALE_S counts from here)."""
    with _HELD_LOCK:
        held = list(_HELD.items())
    for lock, token in held:
        if _token_at(lock) != token:    # (taken over meanwhile, or released: not this process's to keep fresh)
            continue
        try:
            os.utime(lock)
        except OSError:             # (released meanwhile; a file system without times: STALE_S as before)
            pass


GUARD_SHARDS = 256          # guard files (_guard): a lock's is one of these by its path, in the temporary folder (not
                            # beside the locks: cache folders are listed, and a file there that is not theirs counts)
GUARD_WAIT_S = 5.0          # s a guard is waited for (polled) before the step is given up: nothing changed, "not now"


def _guard_path(lock):
    """lock's guard file: in the local folder's GUARDS for a lock there (every server on the cache uses that folder,
    whatever its own temporary folder: _agree), else in the temporary folder."""
    h = hashlib.sha1(os.path.normcase(os.path.abspath(lock)).encode("utf-8", "surrogateescape")).digest()
    shard = int.from_bytes(h[:4], "little") % GUARD_SHARDS
    d = _LOCAL[0] if _LOCAL[1] else _local_dir()
    if d is not None and lock.startswith(d + os.sep):
        return os.path.join(d, GUARDS, f"{shard}.guard")
    import tempfile
    user = os.getuid() if hasattr(os, "getuid") else 0
    return os.path.join(tempfile.gettempdir(), f"bnge-xproc-{user}", f"{shard}.guard")


def _unlock(fd):
    """fd's OS lock let go, and fd closed."""
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        os.close(fd)


def _try_lock(fd):
    """One non-blocking try at fd's OS lock: True when held now (False: busy, or the try failed)."""
    try:
        return _lock_nb(fd)
    except OSError:
        return False


# errno of a non-blocking lock try that another holder refused: flock's EWOULDBLOCK (EAGAIN; EACCES as fcntl's own
# locks give on some file systems); msvcrt.locking's LK_NBLCK says a lock violation with EACCES (the CRT's _locking)
_BUSY = frozenset((errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES))


def _lock_nb(fd):
    """One non-blocking try at fd's OS lock: True held now, False held by another (contention). Any other failure of
    the lock call (ENOLCK on a file system without locks, EIO, EBADF...) raises OSError: it tells nothing of another
    holder (Codex 1672 r3 P2 #1)."""
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as e:
        if e.errno in _BUSY:
            return False
        raise


class _guard:
    """lock's guard held for this process alone (an OS lock on its guard file: fcntl.flock on Linux, msvcrt.locking on
    Windows) while lock is taken, taken over or released: a look at its holder and the change it decides are one step
    for the other processes. Polled without blocking for up to GUARD_WAIT_S (a holder stopped or stuck with the
    guard never holds its callers past their own deadlines and cancel checks); ok: held. Nothing is created, taken
    over or removed without it: when it is not had, the caller changes nothing and says "not now". missing: no guard
    file can be made at all (no temporary folder): take works unlocked then, making no lock file."""

    def __init__(self, lock, wait_s=None):
        self.path = _guard_path(lock)
        self.wait_s = GUARD_WAIT_S if wait_s is None else wait_s
        self.fd = None
        self.ok = self.missing = False

    def __enter__(self):
        try:
            try:
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
            except FileNotFoundError:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        except OSError:
            self.missing = True
            return self
        end = time.monotonic() + self.wait_s
        pause = 0.001
        while not _try_lock(fd):
            if time.monotonic() >= end:
                os.close(fd)
                return self
            time.sleep(pause)
            pause = min(pause * 2, 0.02)
        self.fd, self.ok = fd, True
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            _unlock(fd)
        return False


def _token(lock):
    """The token written in lock (its taker's), or None (released, being written, or a lock without one)."""
    return _token_at(where(lock))


def _token_at(lock):
    """_token of a lock file already where() it is."""
    try:
        with open(lock, "rb") as fh:
            held = fh.read().split()
        return held[3].decode() if len(held) > 3 else None
    except (OSError, IndexError, UnicodeDecodeError):
        return None


def _rank(kind):
    return KIND_RANK.get(kind, 1), (0 if _FAVOURED[0] > 0 else int(PRIORITY))


class favoured:
    """While a job the player's first block waits for runs in this process (blockworker.plan_first: one of its cells
    planned by a road tile's process): its claims are held, and other processes' waited for, at the terrain blocks'
    own priority, so the block's process waits for its plans instead of making them again (once: "a process waits
    only for a holder at least as urgent as itself"). The whole process's (its planning and layer threads take the
    claims; a worker process runs one job at a time)."""

    def __enter__(self):
        _FAVOURED[0] += 1

    def __exit__(self, *exc):
        _FAVOURED[0] -= 1
        return False


def take(lock, kind="demand"):
    """True when this process now holds lock (or no lock file can be made: then it does the work unlocked); False
    when another process holds it (a stale lock is taken over). Under its guard (_guard; a lock there that is not
    stale is answered without it: once polls take)."""
    work, lock = lock, where(lock)
    return _take(lock, kind, work if work != lock else None)


def _take(lock, kind, work=None, over=None):
    """take of a lock file already where() it is (once's polls: mapped once, Codex 1672 r1 P3 #6); work: the work's
    path when the lock is not beside it (its folder made as before: its callers write their result there). over:
    the holder's token: taken from that holder however fresh its lock (_Long: hung or too long at it), only while the
    token is still the one there: one waiter alone takes it, for the others it is a new holder's. The lock says this
    process's own rank, as every other (the old holder's made urgent waiters wait for a nice one's work)."""
    try:
        if over is None and time.time() - os.path.getmtime(lock) <= STALE_S:
            return False
    except OSError:
        pass                                # (none there, or a folder still to make)
    try:
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        if work is not None:
            os.makedirs(os.path.dirname(work), exist_ok=True)
    except OSError:
        return True
    with _guard(lock) as g:
        if g.missing:
            return True                     # (no guard to be had: unlocked, as when no lock file can be made)
        if not g.ok:
            return False                    # (its guard busy: not taken now, nothing changed; asked again)
        for _ in range(2):
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                try:
                    if (time.time() - os.path.getmtime(lock) > STALE_S
                            or over is not None and _token_at(lock) == over):
                        _remove(lock)       # its process died doing it (or left it: a failed release on Windows)
                        continue
                except OSError:
                    continue                # (released meanwhile)
                return False
            except OSError:
                return True
            token = uuid.uuid4().hex
            try:
                try:
                    os.write(fd, ("%d %d %d %s" % (*_rank(kind), os.getpid(), token)).encode())
                finally:
                    os.close(fd)
            except OSError:         # (a full disk: an empty lock names no holder, every process waited for it)
                _remove(lock)
                return True
            _hold(lock, token)
            return True
    return False


def _holder(lock):
    """(rank, priority, pid or None) of lock's holder, or None (released, or being written)."""
    return _holder_at(where(lock))


def _holder_at(lock):
    """_holder of a lock file already where() it is."""
    return _look_at(lock)[0]


def _look_at(lock):
    """(_holder_at, _token_at) of one reading: two would give one holder's rank with the next one's token."""
    try:
        with open(lock, "rb") as fh:
            held = fh.read().split()
    except OSError:
        return None, None
    try:
        holder = int(held[0]), int(held[1]), (int(held[2]) if len(held) > 2 else None)
    except (ValueError, IndexError):
        holder = None
    try:
        return holder, (held[3].decode() if len(held) > 3 else None)
    except UnicodeDecodeError:
        return holder, None


def alive(pid):
    """Whether process pid still runs (True when it cannot be told)."""
    if pid is None or pid <= 0 or pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            return _alive_windows(int(pid))
        except Exception:               # (never a reason to fail a download: waited out as before)
            return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    try:                                # (ended but not reaped yet by its parent, the server's main process: gone)
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            return fh.read().rsplit(b")", 1)[1].split()[0] != b"Z"
    except (OSError, IndexError):
        return True


def _alive_windows(pid):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE          # (64-bit handles: budget.lower_priority)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5             # (access denied: it exists)
    try:
        code = wintypes.DWORD()
        return not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value == 259     # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


_cancel = threading.local()
_cancel_proc = [None]           # a worker process's job-wide check (its planning threads have no thread-local one)


def set_cancel(check):
    """This thread's cancel check while it waits in once() (None: none): check() true raises pools.Abandoned (a
    block or road tile of a place a teleport left, waiting for another process's road plans: blockworker). In a
    worker process (one job at a time) the check is the process's too: the job's planning threads see it."""
    _cancel.check = check
    import multiprocessing
    if multiprocessing.current_process().name != "MainProcess":
        _cancel_proc[0] = check


def set_thread_cancel(check):
    """This thread's own cancel check only, never the process's: a thread that serves no job (blockworker's road plans
    ahead) must not see the running job's "a teleport left its place" check, or it gives up the new place's cells
    (2026-11-22 Fells Point: every plan ahead raised Abandoned while a Bonneville job ran in the process, and no road
    tile came for 4 minutes). check() true raises pools.Abandoned; a check returning False shields the thread."""
    _cancel.check = check


_extra = [None]                 # BNE_V2_HOST (v2host.py): the scheduler's job flag (a place left), or None


def extra_cancel(check):
    """A check every thread's _cancelled also asks (v2host: earthfast.sched_cancelled, the flag of the scheduler job
    the thread runs, raised when a teleport leaves its place); None: none (the default)."""
    _extra[0] = check


def _cancelled():
    local = getattr(_cancel, "check", None)
    if local:                   # (this thread's own check decides: one returning False shields it, set_thread_cancel)
        return bool(local())
    check = _cancel_proc[0]
    if check is not None and check():
        return True
    extra = _extra[0]
    return extra is not None and extra()


def check_cancel():
    """Raise pools.Abandoned when this thread's (or worker process's) job is no longer wanted (set_cancel)."""
    if _cancelled():
        import pools
        raise pools.Abandoned()


def once(lock, ready, wait_s, kind="demand", on_wait=None, live_s=None, live_note=None, patient=False, trace=None,
         one_s=None):
    """(result, False): ready() gave it (at once or after waiting for another process); (None, True): this process
    does the work (release(lock) after the result is written); (None, False): do it without the lock (a wait past
    wait_s, or a less urgent holder). on_wait(): called once when this process starts waiting. live_s: past wait_s,
    waited on up to live_s while the holder still works (alive, its lock touched within LIVE_FRESH_S: _heartbeat) and
    this thread holds no lock itself (no wait of its can close a circle of waits: the holder's own waits for other
    processes stay bounded by their wait_s); such a wait past LIVE_WARN_S is logged once (live_note: what it waits
    for). patient: a less urgent holder is waited for too (work already in flight that ends sooner than the same work
    started again here: a raw DEM tile's one download, dem.Dem._download). trace: what the job trace books the wait as
    ("plan": a cell plan claim, plancache.claim; BNGE_JOBTRACE only, nothing else reads it). one_s: (busy_s, max_s), with
    live_s: a holder that is waited for no longer is not worked beside by every waiter at once: one of them takes the
    lock over ((None, True)) and the others wait for that one (_Long); (None, False) only past max_s in all."""
    got = ready()
    if got is not None:
        return got, False
    work, lock = lock, where(lock)
    if work != lock:                # (take makes the work's folder only for a lock beside it: made here, as before)
        try:
            os.makedirs(os.path.dirname(work), exist_ok=True)
        except OSError:
            pass
    import v2host
    with v2host.blocked():          # (BNE_V2_HOST: a scheduler job waiting here gives its slot back)
        if jobtrace.ON:             # (BNGE_JOBTRACE: the same wait, timed; the lock file is never read for it.
                                    #  It records the work's lock path, so its kinds and cells read as without local locks)
            return jobtrace.once_wait(lambda _work, *a, **kw: _once_wait(lock, *a, work=work, one_s=one_s, **kw),
                                      work, ready,
                                      wait_s, kind, on_wait, live_s, live_note, patient, trace=trace)
        return _once_wait(lock, ready, wait_s, kind, on_wait, live_s, live_note, patient, work=work,
                          one_s=one_s)


def _once_wait(lock, ready, wait_s, kind, on_wait, live_s, live_note, patient, work=None, one_s=None):
    """once() past its first look (lock: where() it is, work: the path once was given)."""
    t0 = time.monotonic()
    waited = False
    holder = seen = None
    pid, recheck = None, 0.0
    last_warn = 0.0
    long = _Long(t0, live_s, *one_s, kind) if one_s is not None and live_s is not None else None

    def taken():
        _wait_clear()
        got = ready()                           # (written by the process whose lock we just followed)
        if got is not None:
            release(lock)
            return got, False
        return None, True
    try:
        while True:
            if _take(lock, kind):
                return taken()
            # the holder's urgency read once per holder (a lock file of another time or size: a new holder), not at every
            # poll: on Windows a lock open for reading cannot be removed, and its holder's release failed (below)
            try:
                st = os.stat(lock)
                now_holder = (st.st_mtime_ns, st.st_size)
            except OSError:
                now_holder = None
            if now_holder is None:
                _wait_clear()
            elif now_holder[1] > 0 and now_holder != holder:
                holder = now_holder
                h, seen = _look_at(lock)
                if long is not None:
                    long.holder(seen, h)
                pid, recheck = (h[2] if h is not None else None), time.monotonic() + ALIVE_RECHECK_S
                if h is not None and not alive(h[2]):
                    # its process is gone (the game closed mid-download: the server's processes end with it); the
                    # lock was waited out for STALE_S before, a minute a block after a quick restart
                    if break_dead(lock, seen):
                        holder = None
                        _wait_clear()
                        continue
                    # (not broken now, its guard busy: the deadline and cancel checks below, then looked at again)
                if not patient and h is not None and h[:2] > _rank(kind):
                    if long is None or not long.followed or seen is None or not holds_none():
                        return None, False      # do it here, not wait
                    # (a less urgent waiter took over from the holder waited for: every more urgent one worked beside
                    # it at once; one of them takes it over instead, and the others wait for that one)
                    if _take(lock, kind, over=seen):
                        return taken()
                    holder = None               # (another was first, or the guard busy: looked at again)
                if pid is not None:
                    _wait_set(pid, lock)
                else:
                    _wait_clear()
            elif holder is not None and holder == now_holder and pid is not None and time.monotonic() >= recheck:
                # (the same holder, looked at again now and then: one that died after we first looked, a road tile's
                # worker killed or a process ended mid-build, kept its lock to the end of wait_s, BUILD_WAIT_S 180 s of
                # a road tile's cells, 2026-11-11)
                recheck = time.monotonic() + ALIVE_RECHECK_S
                if not alive(pid):
                    _wait_clear()
                    if break_dead(lock, seen):
                        holder = None
                        continue
            if not waited:
                waited = True
                if on_wait is not None:
                    on_wait()
            if time.monotonic() - t0 > wait_s:
                if long is not None:
                    step = long.step(lock, pid)
                    if step == "over" and _take(lock, kind, over=long.token):
                        log.warning("%s: waited %.0f s for process %s, %s: taken over here, the others wait for this "
                                    "process now", live_note or os.path.basename(work or lock),
                                    time.monotonic() - long.since, pid, long.why)
                        return taken()
                    wait = step != "own"            # ("over" not had: its guard busy or another was first, looked again)
                else:
                    wait = (live_s is not None and time.monotonic() - t0 <= live_s and _works(lock, pid)
                            and holds_none())
                if not wait:
                    # (a holder writes its result before it releases: one that finished since the last look has no lock
                    # left to look fresh, and its result is there: read it, not build it again here. Windows CI,
                    # 2026-11-19: LockTest's waiter returned (None, False) in that gap)
                    got = ready()
                    if got is not None:
                        return got, False
                    return None, False
                now = time.monotonic()
                if now - t0 > LIVE_WARN_S and now - last_warn >= LIVE_WARN_S:
                    # (alive and touching its lock, not necessarily getting on: a holder stuck alive is waited out to
                    # live_s by every waiter, logged every LIVE_WARN_S)
                    last_warn = now
                    log.warning("%s: waited %.0f s for process %s, still at it (alive, its lock kept fresh)",
                                live_note or os.path.basename(work or lock), now - t0, pid)
            if waited and _cancelled():
                import pools
                raise pools.Abandoned()
            t_sleep = time.monotonic()
            time.sleep(POLL_S)
            if long is not None:
                # (the PC was suspended meanwhile: Windows' monotonic clock goes on; not time the holder had)
                gap = time.monotonic() - t_sleep - SLEPT_S
                if gap > 0:
                    t0 += gap
                    long.slept(gap)
            got = ready()
            if got is not None:
                return got, False
    finally:
        _wait_clear()


BUSY_WINDOW_S = 60.0    # s over which a holder's process is looked at (_Long), as pools.CPU_WINDOW_S
BUSY_SAMPLE_S = 5.0     # s between two looks
BUSY_FRAC = 0.05        # of a core over that window: at work (pools.CPU_BUSY_FRAC; a hung process uses ~none)
LOWER_LATER_S = 10.0    # s a waiter less urgent than the holder leaves the taking over to the others
SLEPT_S = 30.0          # s: a POLL_S sleep longer than this was a suspended PC


class _Long:
    """A wait past wait_s (once's one_s): what this waiter does about the holder it waits for (step). Up to live_s a
    holder is waited for while its lock is kept fresh, as before. Past it only one whose process uses CPU is, up to
    busy_s: the heartbeat is its own thread's and says nothing of the work, a holder stuck in a download or a deadlock
    keeps its lock fresh. Then one waiter takes the lock over and the others wait for that one, each holder's time
    counted from when it was first seen; one less urgent than the holder only LOWER_LATER_S later.
    Ends whatever happens: no holder is waited for past busy_s, and nothing past
    max_s in all. A circle of waits (the holder's process waits, itself or through others, for this one, all along
    BUSY_WINDOW_S) is not waited out past live_s: the processes may use CPU for other work.

    Central Berlin's first visit, 2027-01-02: 12 waiters of one cell stopped at live_s within two minutes and made its
    plans again, on 4 logical CPUs, beside a planner still at work."""

    def __init__(self, t0, live_s, busy_s, max_s, kind="demand"):
        self.t0 = self.since = t0
        self.live_s, self.busy_s, self.max_s = live_s, busy_s, max_s
        self.kind = kind
        self.token = self.rank = self.due = None    # due: since when the holder is to be replaced
        self.followed = False                       # a holder came after the first one seen
        self.cpu, self.circle, self.why = [], None, ""

    def holder(self, token, h):
        """The lock read: its token and holder (None while it is being written)."""
        if token is None or h is None or token == self.token:
            return
        if self.token is not None:
            self.since = time.monotonic()
            self.followed = True
        self.token, self.rank = token, h[:2]
        self.cpu, self.circle, self.due = [], None, None

    def slept(self, gap):
        self.t0 += gap
        self.since += gap
        self.cpu, self.circle, self.due = [], None, None

    def step(self, lock, pid):
        """"wait", "over" (take the lock over) or "own" (do the work without the lock, as before one_s)."""
        now = time.monotonic()
        if not holds_none() or now - self.t0 > self.max_s:
            return "own"
        waited = now - self.since
        try:
            fresh = time.time() - os.path.getmtime(lock) < LIVE_FRESH_S
        except OSError:
            return "wait"               # (released: taken, or its result read, at the next look)
        if pid is None or self.token is None:
            return "own" if waited > self.live_s else "wait"        # (a lock that names no one)
        if pid == os.getpid():          # (this process's own thread: its release would take the new lock with it)
            return "wait" if fresh and waited <= self.live_s else "own"
        if not fresh:                   # (stopped, or its heartbeat is: as the waits without live_s, but by one)
            self.why = "its lock not kept fresh"
            return self._over(now)
        busy = self._busy(now, pid)
        if waited <= self.live_s:
            self.due = None
            return "wait"
        self.why = "its process uses no CPU"
        if busy and waited > self.busy_s:
            self.why = "too long at it"
        elif busy and self.circle is not None and now - self.circle >= BUSY_WINDOW_S:
            self.why = "which waits for this process itself"
        elif busy:
            self.due = None
            return "wait"
        return self._over(now)

    def _over(self, now):
        if self.due is None:
            self.due = now
        return "wait" if _rank(self.kind) > self.rank and now - self.due < LOWER_LATER_S else "over"

    def _busy(self, now, pid):
        """Does process pid use CPU (True until looked at for BUSY_WINDOW_S; False when it cannot be read)? Looked at
        every BUSY_SAMPLE_S, only in waits past wait_s."""
        c = self.cpu
        if not c or now - c[-1][0] >= BUSY_SAMPLE_S:
            try:
                import pools
                used = pools.process_cpu_s(pid)
            except Exception:           # (no native module: not known to be at work)
                used = None
            c.append((now, used))
            while len(c) > 2 and now - c[1][0] >= BUSY_WINDOW_S:
                del c[0]
            if not _waits_for(pid, os.getpid()):
                self.circle = None
            elif self.circle is None:
                self.circle = now
        (t_a, a), (t_b, b) = c[0], c[-1]
        if a is None or b is None:
            return False
        return t_b - t_a < BUSY_WINDOW_S or b - a >= BUSY_FRAC * (t_b - t_a)


def _waits_for(pid, other):
    """Does a thread of process pid wait for a lock of process other, itself or through other processes' waits?"""
    edges = _read_wait_edges()
    todo, known = [pid], {pid}
    while todo:
        for hpid, _lock in edges.get(todo.pop(), ()):
            if hpid == other:
                return True
            if hpid not in known:
                known.add(hpid)
                todo.append(hpid)
    return False


RELEASE_S = 2.0         # s a release keeps trying to remove its lock file
LIVE_FRESH_S = 3 * HEARTBEAT_S      # s: a lock touched within this long has a holder at work (once's live_s)
LIVE_WARN_S = 120.0                 # s: a live wait this long is logged (with the holder's pid: a holder stuck alive)


def _works(lock, pid):
    """Is lock's holder (pid) still at work: alive, the lock touched by its heartbeat within LIVE_FRESH_S?"""
    try:
        fresh = time.time() - os.path.getmtime(lock) < LIVE_FRESH_S
    except OSError:
        return False
    return fresh and pid is not None and alive(pid)


def release(lock):
    """Give this process's lock back: removed under its guard while its token is still the one take wrote.
    One taken over meanwhile (STALE_S) stays its new holder's: removing it let a third process in beside that holder.
    A lock this process does not hold is left as it is (a dead holder's: break_dead)."""
    lock = where(lock)
    with _HELD_LOCK:
        token = _HELD.pop(lock, None)
    getattr(_MINE, "held", set()).discard(lock)
    if token is None:
        return
    with _guard(lock) as g:
        if g.ok and (_token_at(lock) != token or _remove(lock)):
            return
    with _HELD_LOCK:                # (its guard busy, or the remove failed: tried again by the heartbeat thread)
        _PENDING[lock] = token
    _WAKE.set()


def lost(lock):
    """Was lock, taken by this process, taken over by another since (False for one never taken: no lock file could be
    made)? The caller holds its guard (_guard of where(lock)), so the answer stands until it lets go."""
    lock = where(lock)
    with _HELD_LOCK:
        token = _HELD.get(lock)
    return token is not None and _token_at(lock) != token


def break_dead(lock, seen=None):
    """Remove lock when its holder is gone, under its guard: its holder read again there (alive: kept), and
    with seen (the token the caller saw with the dead holder) only that same lock, never a new holder's that another
    waiter let in meanwhile. True when removed."""
    lock = where(lock)
    with _guard(lock) as g:
        if not g.ok:
            return False                    # (its guard busy: not now, nothing changed)
        h = _holder_at(lock)
        if h is None or h[2] is None or alive(h[2]):
            return False
        if seen is not None and _token_at(lock) != seen:
            return False
        return _remove(lock)


def _remove(lock, retry_s=None):
    """Remove the lock file (the caller holds its guard). On Windows a file another process has open (a waiter reading
    its urgency) cannot be removed: tried again for up to RELEASE_S. A failed remove left the lock behind, so every
    process wanting that piece waited out its wait_s and the next ones STALE_S (road tiles "building for 90 s", the
    road workers "stuck", on Windows since the locks came in 1.6.1: GitHub #435, PR #481's diagnosis)."""
    t0 = time.monotonic()
    while True:
        try:
            os.remove(lock)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if time.monotonic() - t0 > (RELEASE_S if retry_s is None else retry_s):
                return False
            time.sleep(0.01)


def run_dir(root, late=True):
    """root/<this server run>, made (its processes share RUN_ENV; a process alone: its own); the folders of runs older
    than RUN_KEEP_S under root removed, but for this run's two: a server up for longer than that lost its own
    decisions to the first late process started after (and the late pool its, to a new road process). late=False: the
    late pool's processes are given the server's folder, not one of their own (LATE_RUN)."""
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", os.environ.get(RUN_ENV) or f"p{os.getpid()}.{int(time.time())}")
    run = sid.removesuffix(LATE_RUN)
    if not late:
        sid = run
    got = os.path.join(root, sid)
    os.makedirs(got, exist_ok=True)
    try:
        now = time.time()
        for name in os.listdir(root):
            q = os.path.join(root, name)
            if name not in (run, run + LATE_RUN) and now - os.path.getmtime(q) > RUN_KEEP_S:
                shutil.rmtree(q, ignore_errors=True)
    except OSError:
        pass
    return got


def decided(path):
    """(True, the decision kept at path) when it is there and reads as a JSON object, else (False, None): a look only
    (decide makes one)."""
    try:
        with open(path, encoding="utf-8") as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return False, None
    return (True, got) if isinstance(got, dict) else (False, None)


def decide(path, value):
    """The decision kept at path (JSON): value when this process makes it first, else the one another process made (a
    file made once: os.link fails when it is there); value itself when it cannot be kept or read."""
    if not os.path.exists(path):
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(value, fh)
            os.link(tmp, path)
        except OSError:
            pass                            # (decided by another process meanwhile)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return value
