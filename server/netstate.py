"""The server's downloads in flight, across its processes (the loading line's "downloading" part: the user, 2026-11-04,
"add a downloading progress to the loading bar to indicate that the world is waiting for that").

The world server's own process makes a small shared memory block (init) before its worker processes start; they find
it by name (the environment, BNGE_NETSTATE) and each takes a slot: its pid, the requests it has in flight and the bytes
it has received. netfetch marks every request (begin / end); the server's process sums the slots (snapshot) for the
mod's load_progress. Best effort everywhere: no block, a full table, no native counters or any error only means nothing
is shown. No request may fail for its progress.
"""
import functools
import os
import struct
import threading
import time

ENV = "BNGE_NETSTATE"
SLOTS = 96
# pid, requests in flight, bytes received, last change (time.time), and what the loading line names (the user,
# 2026-11-11: players with gigabit lines read "1 MB/s" as their connection; it is the photo hosts' request limits):
# the host most of this process's requests are on now (its index in hosts(), -1: none), how many, and how many of its
# requests wait for our own per-host limit (netfetch._acquire)
SLOT = struct.Struct("<qqqdiii")

_shm = None
_slot = None
_lock = threading.Lock()
_HOSTS = None


@functools.lru_cache(maxsize=1)
def _native():
    # A worker may import netfetch before the native module is needed.
    import fast
    fast.require(717, "download progress")
    ef = fast._ef
    if (getattr(ef, "NET_STATE_ABI", None) != 1 or getattr(ef, "NET_STATE_SIZE", None) != SLOT.size
            or getattr(ef, "NET_STATE_SLOTS", None) != SLOTS):
        raise fast.NativeMissing("Download progress needs NET_STATE_ABI 1. " + fast.REBUILD)
    return ef


class _Process:
    """Lazily bind the process counters under _lock, independently of attachment."""
    activity = None

    def get(self):
        if self.activity is None:
            self.activity = _native().NetActivity()
        return self.activity

    def clear(self):
        self.activity = None


_per_host = _Process()


def hosts():
    """The hosts the loading line can name (netfetch.ROLES' keys, sorted: the same list in every process of a build)."""
    global _HOSTS
    if _HOSTS is None:
        try:
            import netfetch
            _HOSTS = sorted(netfetch.ROLES)
        except Exception:
            _HOSTS = []
    return _HOSTS


def _track(step, name):
    if name is not None:
        from multiprocessing import resource_tracker
        getattr(resource_tracker, step)(name, "shared_memory")


def own_block(make):
    """make()'s new shared block (budget's too), registered with multiprocessing's resource tracker, which removes it
    should this process die. Not from the native call: the tracker can be started, or a dead one waited for, right here
    (.agents/skills/port-module/SKILL.md, step 4)."""
    block = make()
    try:
        _track("register", block.tracked)
    except BaseException:
        block.close()
        raise
    return block


def drop_block(block):
    """Close a block of own_block or an attached one, which has no name to unregister."""
    name = block.tracked
    try:
        block.close()
    finally:
        _track("unregister", name)


def init():
    """Make a zeroed block before the server starts its workers."""
    global _shm
    native = _blocks()
    close()
    try:
        _shm = own_block(native.net_block)
        os.environ[ENV] = _shm.name
        return _shm.name
    except Exception:
        close()
        return None


def _blocks():
    import fast
    fast.require(738, "download progress memory")
    fast.require_abi("NET_BLOCK_ABI", 2, "download progress memory")
    if fast._ef.NET_BLOCK_BYTES != SLOT.size * SLOTS:
        raise fast.NativeMissing("Incompatible download progress block. " + fast.REBUILD)
    return fast._ef


def close():
    global _shm, _slot
    if _shm is not None:
        try:
            drop_block(_shm)
        except OSError:
            pass
        _shm = _slot = None


def _attach():
    global _shm
    if _shm is not None:
        return _shm
    name = os.environ.get(ENV)
    if not name:
        return None
    native = _blocks()
    try:
        _shm = native.net_block(name)
    except (OSError, ValueError):
        os.environ.pop(ENV, None)       # gone, don't retry on every request
    return _shm


def _publish(activity):
    global _slot
    shm = _attach()
    if shm is None:
        return
    if _slot is None:
        claim = _native().net_claim(bytes(shm.buf[:SLOTS * SLOT.size]), os.getpid(), time.time())
        if claim is None:
            return
        slot, initial = claim
        if initial is not None:
            start = slot * SLOT.size
            shm.buf[start:start + SLOT.size] = initial
        _slot = slot
    top = activity.top()
    index, count = -1, 0
    if top is not None:
        name, count = top
        try:
            index = hosts().index(name)
        except ValueError:
            pass
    row = activity.record(os.getpid(), time.time(), index, count)
    start = _slot * SLOT.size
    shm.buf[start:start + SLOT.size] = row


def begin(host=None):
    """A request of this process went out (netfetch)."""
    with _lock:
        try:
            activity = _per_host.get()
            activity.begin(host)
            _publish(activity)
        except Exception:
            pass


def end(nbytes=0, host=None):
    """It came back (nbytes received) or failed."""
    with _lock:
        try:
            activity = _per_host.get()
            try:
                size = int(nbytes or 0)
            except Exception:
                # Completion precedes byte conversion. A bad count publishes nothing.
                activity.end(0, None)
                return
            activity.end(size, host)
            _publish(activity)
        except Exception:
            pass


def wait(host, on):
    """Start or stop waiting on this host's own request limit."""
    with _lock:
        try:
            activity = _per_host.get()
            activity.wait(host, bool(on))
            _publish(activity)
        except Exception:
            pass


def snapshot(detail=False):
    """Sum the processes' downloads. Optionally return the busiest host and wait count."""
    shm = _attach()
    if shm is None:
        return (0, 0, None, 0) if detail else (0, 0)
    try:
        act, got, top, waiting = _native().net_snapshot(bytes(shm.buf[:SLOTS * SLOT.size]), detail)
    except Exception:
        return (0, 0, None, 0) if detail else (0, 0)
    if not detail:
        return act, got
    hs = hosts()
    return act, got, (hs[top] if top is not None and top < len(hs) else None), waiting


class Meter:
    """The server's process: the downloads as the loading line shows them, from successive snapshots: requests in
    flight, MB received in the current burst and the recent rate in MB/s."""

    def __init__(self, clock=time.monotonic, snap=None):
        self.clock, self.snap = clock, snap
        self.top, self.waiting = None, 0      # (read: the host most requests are on, requests waiting for our limits)
        self._meter = None

    def read(self):
        if self.snap is None:
            act, got, self.top, self.waiting = snapshot(detail=True)
        else:
            act, got = self.snap()
        if self._meter is None:
            self._meter = _native().NetMeter()
        return self._meter.read(self.clock(), act, got)
