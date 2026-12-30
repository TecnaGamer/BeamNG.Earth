"""First ground first: while a teleport's graded first block (the first drivable ground) is being made, the work it
does not need waits at its start in this process, as urgency.py's does for a block's photo (handoff
road-first-ground, 2026-12-27: the server on 4 threads kept them full to ~90 s; road and tree tiles, far tiles and
other cells took 16-25 + 7-13 CPU-s beside the first block's plan, runnable without a CPU for 6-8 s).

Order: the first block and its cells' plans (never held) > near jobs (road and tree geotiles) > far tiles; the
coarse cover's far tiles (the horizon the player sees from the provisional ground) beside them in a slot of their own.
- From the request (begin) to the graded block (ground), near jobs start into the slots the critical path leaves:
  max(1, threads - RESERVE), plus one for every thread measured idle; far tiles into those the near jobs leave, and
  none while a near job waits. Jobs that ran before the hold take no near job's slot.
- The coarse cover: COARSE_SLOTS of its tiles always build (also while near jobs wait), more where a far tile could.
- After the ground (or GROUND_MAX_S after the request, whichever is first) near jobs start freely; far tiles take the
  threads the near jobs leave (max(1, threads - 1 - near jobs running or waking), plus idle ones) for FAR_AFTER_S
  more, then they start freely too: a far tile starts at the latest GROUND_MAX_S + FAR_AFTER_S after the request.
- A cover tile queued while the cover was under way is built as the cover's (its slot, its few photos) also after
  the ramp's end (earthd's Server.cover_jobs); one only a prebuild asked for whose player teleported on is not built
  (Left, at its start or its next look: no thread, no slot kept from the next cover).
- With other players only the anchor's own jobs wait; judged at every look (a player joining during a hold).
- A block that failed, was left by a teleport or whose request ended before its graded block was started (drop)
  releases everything at once. No hold for a resync (a restarted server: the game is paused for the near roads).
Scheduling only: what a job makes, its inputs and its keys are as before; jobs already running finish as they are.
On by default (the mini PC's timing runs, 4 threads, 2026-12-28: drivable 41 -> 34 s and 60 -> 54 s, everything
near 6 s sooner, the far field and the coarse horizon as before); BNE_FIRST_GROUND=off turns it off."""
import contextlib
import os
import sys
import threading
import time

import fast

fast.require(735, "first ground scheduling")
fast.require_abi("FIRST_GROUND_ABI", 1, "first ground scheduling")
_ef = fast._ef


def switch(environ=os.environ):
    """BNE_FIRST_GROUND: on unless it says off."""
    return _ef.first_enabled(environ.get("BNE_FIRST_GROUND", "on").strip().lower())


ON = switch()
(GROUND_MAX_S, FAR_AFTER_S, RESERVE, COARSE_SLOTS,
 SAMPLE_S, POLL_S, IDLE_GROW, IDLE_SHRINK) = _ef.FIRST_GROUND_POLICY
NEAR, FAR, COARSE = "near", "far", "coarse"


class Left(RuntimeError):
    """A held job nobody waits for any more (a coarse cover's tile after its player teleported on): not run."""


def _threads():
    n = os.cpu_count() or 4
    try:
        return min(n, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return n


def read_idle():
    """(idle s summed over the CPUs this process may run on, those CPUs), or None: Linux only (/proc/stat's rows of
    its affinity). Windows has the machine's sum alone (GetSystemTimes): with the server pinned the game's idle cores
    read as free threads there, so no reading, the fixed slots."""
    if not sys.platform.startswith("linux"):
        return None
    cpus = frozenset(os.sched_getaffinity(0))
    names = {b"cpu%d" % c for c in cpus}
    tot = 0
    with open("/proc/stat", "rb") as fh:
        for line in fh:
            p = line.split()
            if p and p[0] in names:
                tot += int(p[4]) + int(p[5])        # idle + iowait
    return tot / float(os.sysconf("SC_CLK_TCK")), cpus


class IdleMeter:
    """Threads idle since the last call, of those this process may run on, or None: the first call, unreadable, or
    its CPUs changed meanwhile (the loading boost widens the pin: the two sums are of different CPUs)."""

    def __init__(self, clock=time.monotonic, read=None):
        self.clock, self.read = clock, read
        self.last = None

    def __call__(self):
        try:
            got = (self.read or read_idle)()
        except Exception:       # (unreadable: no extra slots, the fixed ones stay)
            got = None
        now = self.clock()
        last, self.last = self.last, (now, got)
        if got is None or last is None or last[1] is None or got[1] != last[1][1]:
            return None
        return _ef.first_idle(now, last[0], got[0], last[1][0])


class Gate:
    """The holds (one per anchor whose graded first block is awaited) and the slots of the jobs that wait for them."""

    def __init__(self, clock=time.monotonic, threads=_threads, idle=None):
        self.clock, self.threads = clock, threads
        self.idle = idle if idle is not None else IdleMeter(clock)
        self.cv = threading.Condition()
        self.holds = {}                 # aid -> [t0, ground_t or None, solo (or a function giving it), cells or None]
        self.running = {NEAR: 0, FAR: 0, COARSE: 0}
        self.waiting = {NEAR: 0, FAR: 0, COARSE: 0}
        self.bonus = 0                  # slots beyond the fixed ones (threads measured idle)
        self.sampled = None
        self.held_s = 0.0               # s jobs have waited in all (the status log)

    # -- the holds ------------------------------------------------------------------------------------------------
    def begin(self, aid, solo=True, cells=None, now=None):
        """A teleport's first block asked for. solo: one player on this server (every near and far job waits);
        else only anchor aid's own jobs do (another player's driving is never held); a function is asked at every
        look (a player joining in the middle of a hold is not held by it). cells: the block's map cells (warm_keys)."""
        if not ON:
            return
        with self.cv:
            if not self.holds:
                self.bonus, self.sampled = 0, None
                self.idle()             # (the meter's first reading: the next one is over this hold's time only)
            self.holds[aid] = [self.clock() if now is None else now, None, solo if callable(solo) else bool(solo),
                               None if cells is None else frozenset(tuple(map(int, k)) for k in cells)]

    def ground(self, aid, now=None):
        """The graded first block is out: near jobs free, far tiles behind them for FAR_AFTER_S."""
        with self.cv:
            h = self.holds.get(aid)
            if h is not None and h[1] is None:
                h[1] = self.clock() if now is None else now
            self.cv.notify_all()

    def drop(self, aid):
        """No ground will come (failed, left by a teleport, its request or its task ended): everything free. A hold
        whose ground is out stays for its far tiles' FAR_AFTER_S (the graded block's task ends after its ground)."""
        with self.cv:
            h = self.holds.get(aid)
            if h is not None and h[1] is None:
                del self.holds[aid]
            self.cv.notify_all()

    def _state(self, kind, aid, now):
        """0: free; 1: before the ground; 2: a far tile behind the near jobs. Holds past their time are removed."""
        st = 0
        for a in list(self.holds):
            h = self.holds[a]
            phase = _ef.first_phase(st, h[0], h[1], now, kind == NEAR)
            if phase is None:
                del self.holds[a]
                continue
            # Expired holds do not query the player count. Every other anchor
            # gets a fresh look, even if a preceding hold already blocks us.
            if (aid is not None and aid == a) or (h[2]() if callable(h[2]) else h[2]):
                st = phase
        return st

    def pending(self, aid=None, now=None):
        """Is a first ground awaited (anchor aid's, or any)?"""
        if not self.holds:
            return False
        with self.cv:
            return self._state(NEAR, aid, self.clock() if now is None else now) == 1

    def warm_keys(self, aid, keys, now=None):
        """Server.warm_roads' cells while anchor aid's first ground is awaited: the first block's own only (the others
        are sent again by the next pose once it is out); keys as they are otherwise."""
        if not self.holds:
            return keys
        with self.cv:
            h = self.holds.get(aid)
            if h is None or h[3] is None or self._state(NEAR, aid, self.clock() if now is None else now) != 1:
                return keys
            originals, cells = [], []
            for k in keys:
                originals.append(k)
                cells.append(tuple(map(int, k)))
            return [originals[i] for i in _ef.first_warm(list(h[3]), cells)]

    # -- the jobs -------------------------------------------------------------------------------------------------
    def _sample(self, now):
        if not _ef.first_due(now, self.sampled):
            return
        self.sampled = now
        idle = self.idle()
        if idle is not None:
            bonus, cap = _ef.first_adjust(idle, self.bonus)
            self.bonus = _ef.first_cap(bonus, int(self.threads())) if cap else bonus

    def try_enter(self, kind, aid=None, now=None):
        """A job's start: True and counted as running (leave(kind) at its end), or False (held: ask again)."""
        with self.cv:
            return self._try(kind, aid, self.clock() if now is None else now)

    def _try(self, kind, aid, now):
        st = self._state(kind, aid, now) if self.holds else 0
        if st:
            self._sample(now)
            n = int(self.threads())
            run = self.running
            if not _ef.first_admit(st, kind, n, self.bonus, (run[NEAR], run[FAR], run[COARSE]), self.waiting[NEAR]):
                return False
        self.running[kind] += 1
        return True

    def leave(self, kind):
        with self.cv:
            self.running[kind] = max(0, self.running[kind] - 1)
            if self.holds:
                self.cv.notify_all()

    @contextlib.contextmanager
    def turn(self, kind, aid=None, alive=None):
        """Context manager round a near / far job: waits for its turn (never longer than the holds' time limits).
        alive(): False once nobody waits for the job; asked at its start and at every look while it waits: Left is
        raised then, the job not run (it holds no thread and no slot)."""
        if not ON:
            yield
            return
        with self.cv:
            if alive is not None and not alive():
                raise Left(f"a {kind} job nobody waits for")
            if not self._try(kind, aid, self.clock()):
                t0 = self.clock()
                self.waiting[kind] += 1
                try:
                    while True:
                        self.cv.wait(POLL_S)
                        if alive is not None and not alive():
                            raise Left(f"a {kind} job nobody waits for")
                        if self._try(kind, aid, self.clock()):
                            break
                finally:
                    self.waiting[kind] -= 1
                    self.held_s += self.clock() - t0
                    self.cv.notify_all()        # (a far job behind this near one looks again)
        try:
            yield
        finally:
            self.leave(kind)


GATE = Gate()


def claim(progress, aid):
    """A prepare request (its progress dict) began anchor aid's hold: its own until settle hands it on."""
    progress["first_ground"] = aid


def settle(progress, task=None):
    """The request's hold, if it still has one: handed to task (the graded first block's: dropped when that ends
    without a ground, also cancelled before its first step), or without one dropped now (the request's every exit:
    an error, a disconnect, a superseded request; no graded block was started)."""
    aid = progress.pop("first_ground", None)
    if aid is None:
        return
    if task is None:
        GATE.drop(aid)
    else:
        task.add_done_callback(lambda _t: GATE.drop(aid))


def wanted(provisional, purpose=None):
    """Does this anchor request begin a hold: a provisional first block (a graded one follows), and not a resync:
    after a server restart the game is paused until the near roads are in (srvrestart.lua, LOAD_S), nothing may
    hold them there."""
    return _ef.first_wanted(ON, bool(provisional), purpose if isinstance(purpose, str) else None)


def held(kind, aid_of=None, alive=None):
    """Decorator: the method is a near / far job (GATE.turn round it). kind: NEAR, FAR, COARSE, or a function of the
    call's arguments giving one (taken once, at the job's start). aid_of(*args, **kwargs): its anchor id.
    alive(*args, **kwargs): Gate.turn's (False: Left raised in place of the call)."""
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def run(*args, **kwargs):
            if not ON:
                return fn(*args, **kwargs)
            k = kind(*args, **kwargs) if callable(kind) else kind
            with GATE.turn(k, aid_of(*args, **kwargs) if aid_of is not None else None,
                           None if alive is None else lambda: alive(*args, **kwargs)):
                return fn(*args, **kwargs)
        return run
    return deco
