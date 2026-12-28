"""First ground first: while a teleport's graded first block (the first drivable ground) is being made, the work it
does not need waits at its start in this process, as urgency.py's does for a block's photo (handoff
road-first-ground, 2026-12-27: the server on 4 threads kept them full to ~90 s; road and tree tiles, far tiles and
other cells took 16-25 + 7-13 CPU-s beside the first block's plan, runnable without a CPU for 6-8 s).

Order: the first block and its cells' plans (never held) > near jobs (road and tree geotiles) > far tiles.
- From the request (begin) to the graded block (ground), near and far jobs start only into the slots the critical
  path leaves: max(1, threads - RESERVE) of them, near before far, plus one more for every thread measured idle.
- After the ground (or GROUND_MAX_S after the request, whichever is first) near jobs start freely; far tiles take the
  threads the near jobs leave (max(1, threads - 1 - near jobs running or waking), plus idle ones) for FAR_AFTER_S
  more, then they start freely too: a far tile starts at the latest GROUND_MAX_S + FAR_AFTER_S after the request.
- A block that failed or was left by a teleport (drop) releases everything at once.
Scheduling only: what a job makes, its inputs and its keys are as before; jobs already running finish as they are.
BNE_FIRST_GROUND=on turns it on (default off until a timing run on the mini PC shows the gain)."""
import contextlib
import os
import sys
import threading
import time

ON = os.environ.get("BNE_FIRST_GROUND", "off").strip().lower() in ("on", "1", "true", "yes")
GROUND_MAX_S = 45.0     # s after the request near and far jobs are held at most (the ground late, or never coming)
FAR_AFTER_S = 15.0      # s after the ground (or after GROUND_MAX_S) far tiles still yield to the near jobs
RESERVE = 3             # threads left to the critical path: the block's process, its plans' process, this one
SAMPLE_S = 0.5          # s between two readings of the idle threads
POLL_S = 0.25           # s a waiting job sleeps between two looks (a time limit passes without any notify)
IDLE_GROW = 0.75        # idle threads from which waiting jobs get more slots ...
IDLE_SHRINK = 0.25      # ... and under which one of those is taken back (per reading)
NEAR, FAR = "near", "far"


def _threads():
    n = os.cpu_count() or 4
    try:
        return min(n, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return n


class IdleMeter:
    """Threads idle since the last call, of those this process may run on (Linux: /proc/stat's rows of its CPUs;
    Windows: GetSystemTimes, the machine's), or None (first call, unreadable, another system)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.last = None

    def _idle_s(self):
        if sys.platform == "win32":
            import ctypes
            ft = (ctypes.c_ulonglong * 3)()
            ref = ctypes.byref
            if not ctypes.windll.kernel32.GetSystemTimes(ref(ft, 0), ref(ft, 8), ref(ft, 16)):
                return None
            return ft[0] / 1e7
        if not sys.platform.startswith("linux"):
            return None
        cpus = {f"cpu{c}" for c in os.sched_getaffinity(0)}
        tot = 0
        with open("/proc/stat", "rb") as fh:
            for line in fh:
                p = line.split()
                if p and p[0].decode("ascii", "replace") in cpus:
                    tot += int(p[4]) + int(p[5])        # idle + iowait
        return tot / float(os.sysconf("SC_CLK_TCK"))

    def __call__(self):
        try:
            got = self._idle_s()
        except Exception:       # (unreadable: no extra slots, the fixed ones stay)
            got = None
        now = self.clock()
        last, self.last = self.last, (now, got)
        if got is None or last is None or last[1] is None or now - last[0] <= 0.05:
            return None
        return max(0.0, (got - last[1]) / (now - last[0]))


class Gate:
    """The holds (one per anchor whose graded first block is awaited) and the slots of the jobs that wait for them."""

    def __init__(self, clock=time.monotonic, threads=_threads, idle=None):
        self.clock, self.threads = clock, threads
        self.idle = idle if idle is not None else IdleMeter(clock)
        self.cv = threading.Condition()
        self.holds = {}                 # aid -> [t0, ground_t or None, solo, cells or None]
        self.running = {NEAR: 0, FAR: 0}
        self.waiting = {NEAR: 0, FAR: 0}
        self.bonus = 0                  # slots beyond the fixed ones (threads measured idle)
        self.sampled = None
        self.held_s = 0.0               # s jobs have waited in all (the status log)

    # -- the holds ------------------------------------------------------------------------------------------------
    def begin(self, aid, solo=True, cells=None, now=None):
        """A teleport's first block asked for. solo: one player on this server (every near and far job waits);
        else only anchor aid's own jobs do (another player's driving is never held). cells: the block's map cells
        (warm_keys)."""
        if not ON:
            return
        with self.cv:
            if not self.holds:
                self.bonus, self.sampled = 0, None
                self.idle()             # (the meter's first reading: the next one is over this hold's time only)
            self.holds[aid] = [self.clock() if now is None else now, None, bool(solo),
                               None if cells is None else frozenset(tuple(int(v) for v in k) for k in cells)]

    def ground(self, aid, now=None):
        """The graded first block is out: near jobs free, far tiles behind them for FAR_AFTER_S."""
        with self.cv:
            h = self.holds.get(aid)
            if h is not None and h[1] is None:
                h[1] = self.clock() if now is None else now
            self.cv.notify_all()

    def drop(self, aid):
        """No ground to wait for (failed, left by a teleport, the anchor gone): everything free."""
        with self.cv:
            self.holds.pop(aid, None)
            self.cv.notify_all()

    def _near_end(self, h):
        return h[1] if h[1] is not None else h[0] + GROUND_MAX_S

    def _state(self, kind, aid, now):
        """0: free; 1: before the ground; 2: a far tile behind the near jobs. Holds past their time are removed."""
        st = 0
        for a in list(self.holds):
            h = self.holds[a]
            near_end = min(self._near_end(h), h[0] + GROUND_MAX_S)
            if now >= near_end + FAR_AFTER_S:
                del self.holds[a]
                continue
            if not (h[2] or (aid is not None and aid == a)):
                continue
            if h[1] is None and now < near_end:
                st = 1
            elif kind == FAR and not st:
                st = 2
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
            return [k for k in keys if tuple(int(v) for v in k) in h[3]]

    # -- the jobs -------------------------------------------------------------------------------------------------
    def _sample(self, now):
        if self.sampled is not None and now - self.sampled < SAMPLE_S:
            return
        self.sampled = now
        idle = self.idle()
        if idle is None:
            return
        if idle >= IDLE_GROW:
            self.bonus = min(self.bonus + int(idle + 0.25), max(1, int(self.threads())))
        elif idle < IDLE_SHRINK and self.bonus:
            self.bonus -= 1

    def try_enter(self, kind, aid=None, now=None):
        """A job's start: True and counted as running (leave(kind) at its end), or False (held: ask again)."""
        with self.cv:
            return self._try(kind, aid, self.clock() if now is None else now)

    def _try(self, kind, aid, now):
        st = self._state(kind, aid, now) if self.holds else 0
        if st:
            self._sample(now)
            n = max(1, int(self.threads()))
            if st == 1:
                ok = self.running[NEAR] + self.running[FAR] < max(1, n - RESERVE) + self.bonus \
                    and not (kind == FAR and self.waiting[NEAR])
            else:
                # (near jobs still asleep at the ground count too: a far tile woken first takes none of their threads)
                ok = self.running[FAR] < max(1, n - 1 - self.running[NEAR] - self.waiting[NEAR]) + self.bonus
            if not ok:
                return False
        self.running[kind] += 1
        return True

    def leave(self, kind):
        with self.cv:
            self.running[kind] = max(0, self.running[kind] - 1)
            if self.holds:
                self.cv.notify_all()

    @contextlib.contextmanager
    def turn(self, kind, aid=None):
        """Context manager round a near / far job: waits for its turn (never longer than the holds' time limits)."""
        if not ON:
            yield
            return
        with self.cv:
            if not self._try(kind, aid, self.clock()):
                t0 = self.clock()
                self.waiting[kind] += 1
                try:
                    while True:
                        self.cv.wait(POLL_S)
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


def held(kind, aid_of=None):
    """Decorator: the method is a near / far job (GATE.turn round it). aid_of(*args, **kwargs): its anchor id."""
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def run(*args, **kwargs):
            if not ON:
                return fn(*args, **kwargs)
            with GATE.turn(kind, aid_of(*args, **kwargs) if aid_of is not None else None):
                return fn(*args, **kwargs)
        return run
    return deco
