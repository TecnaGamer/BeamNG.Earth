"""Road content a session built short, built again in the background once its inputs are in (2026-11-13).

A first visit plans the cells whose 3DEP lidar (roadz) is not on disk yet on the rule (the provisional data), and keeps
nothing made on it (revisit faults): a cold Manhattan visit left 53-65 of its ~100 cells on the rule and planned all
of them again on the next visit (graded first block 63 s instead of 23 s). The server's own process now reads the
lidar ahead (roadz.RoadZ.prefetch) and nothing waits for it, so the rule cells grow; this is what gets them kept.

Every map cell whose plans this run made short (its ".short" marker in the run's plan cache: Server.late_scan) is
planned again (blockworker.late_plan), and every road geotile whose content a session built and did not keep
(Server.build_roads_geo -> note) is built again, once the lidar of their cells is in (on disk, or its read failed;
the cells first: the blocks and tiles read them), in processes of their own at the lowest priority
(earthd's late pool: blockworker.init_late, its own plan and lidar-decision run, so it reads none of the run's rule
decisions nor its short plans and facts, and waits for any lidar it still lacks: roadz.precache_gaps_wait), nearest
the player first, one at a time. What it makes complete (the cells' plans, their facts, the geotile's content) is kept
in the revisit cache as a pre-cache's is (blockworker.prebuild_geo), so:
  - the next visit (a teleport back, the next game) reads it: warm where the session had time;
  - this session's processes read the kept plans of a cell they had not planned, and of one they planned short
    when they read it from disk again (plancache.PlanCache.load);
  - nothing is swapped under the player: the game keeps what it was sent until a tile or block is built again.
Never kept when still short (the build's own faults): tried again LATE_RETRY_S later, LATE_TRIES times at most.
BNGE_LATE=off: none. Glue only: the builds are the road processes' own code."""
import logging
import os
import threading
import time

log = logging.getLogger("earthd.latework")

ON = os.environ.get("BNGE_LATE", "on") != "off"
LATE_TRIES = 3              # builds of a geotile still short before it is left to the next visit
LATE_RETRY_S = 60.0         # s after a short build before the next (times the tries so far)
LATE_FAR_M = 6000.0         # m: a geotile this far from the player when its turn comes is dropped (the player left)
LATE_PAD_M = 300.0          # m round a geotile whose cells' lidar is waited for (its roads' neighbours: CLIP_PAD_M ...)
LATE_POLL_S = 2.0           # s between looks when nothing is due
LATE_WAIT_S = 5.0           # s before a geotile whose lidar is not in yet is looked at again
LATE_MAX = 600              # items queued at most (the nearest kept)
LATE_SCAN_S = 10.0          # s between looks for the run's plan cells made short (scan)
CELL_FIRST_M = 500.0        # m: a cell's plans before a geotile this much nearer (the blocks and tiles read them)


def _kernel():
    import fast
    fast.require(703, "late road scheduling")
    if getattr(fast._ef, "LATE_WORK_ABI", None) != 1:
        raise fast.NativeMissing(f"late road scheduling needs LATE_WORK_ABI 1: {fast.REBUILD}")
    return fast._ef


def _name(k):
    return _kernel().late_name(k)


def processes():
    """The late pool's processes (builds at once): BNGE_LATE_PROCS, else 2 on 12 cores or more, else 1."""
    return _kernel().late_processes(os.environ.get("BNGE_LATE_PROCS"), os.cpu_count)


class LateWork:
    """Items: ("g", gx, gy) a road geotile's content, ("c", z, x, y) a map cell's road plans. build(item) -> True
    (kept) / False (still short) / None (could not run): the late pool's job (earthd.Server.late_build); kept(item) ->
    bool: in the revisit cache already; cells(item) -> the map cells whose lidar it reads; lidar: roadz.RoadZ (or None)
    whose prefetch state says when they are in; scan() -> items to note (the run's plan cells made short), asked
    every LATE_SCAN_S."""

    def __init__(self, build, kept, cells, lidar=None, workers=1, scan=None, idle=None):
        self._native = _kernel()
        self.build, self.kept, self.cells, self.lidar, self.scan = build, kept, cells, lidar, scan
        self.idle = idle            # () -> bool: the live work leaves room (no build started meanwhile otherwise)
        self.where = None           # item -> m from the player (the server's latest focus), or None
        self.q = {}                 # item -> [tries, not before (monotonic)]
        self.busy = set()           # items being looked at / built now
        self.cv = threading.Condition()
        self.thread = None
        self.workers = max(1, int(workers))     # builds at once (the late pool's processes)
        self.stats = {"noted": 0, "kept": 0, "short": 0, "given_up": 0, "dropped": 0, "already": 0, "busy_s": 0.0}
        self.stop = False
        self.seen = set()           # items scan() named once (a cell's short plans file stays: noted once)
        self.scanned = 0.0

    def note(self, gx, gy):
        """Geotile (gx, gy)'s content was built this session: built again later if it was not kept."""
        self.note_item(("g", int(gx), int(gy)))

    def note_item(self, k):
        if not ON:
            return
        k = tuple(k)
        with self.cv:
            if self._native.late_note(self, k, LATE_MAX, CELL_FIRST_M, time.monotonic):
                self.start()        # (the lock is re-entrant: threading.Condition's RLock)
                self.cv.notify()

    def _scan(self):
        """Note the items scan() names (one thread at a time, every LATE_SCAN_S)."""
        if self.scan is None:
            return
        with self.cv:
            if not self._native.late_scan_due(self, LATE_SCAN_S, time.monotonic):
                return
        try:
            got = [tuple(k) for k in self.scan()]
        except Exception as e:
            log.debug("late work: scan: %s: %s", type(e).__name__, e)
            return
        for k in got:
            with self.cv:
                new = self._native.late_first(self.seen, k)
            if new:
                self.note_item(k)

    def start(self):
        """The workers' threads (note starts them too): scan() asked from now on."""
        with self.cv:
            if self.thread is None:
                for _ in range(self.workers):
                    self.thread = threading.Thread(target=self._loop, name="late-work", daemon=True)
                    self.thread.start()

    def _dist(self, k):
        return self._native.late_distance(self, k, CELL_FIRST_M)

    def _farthest(self):
        return self._native.late_farthest(self, CELL_FIRST_M)

    def ready(self, k):
        """Is the lidar of geotile k's cells in (on disk, or its read failed: the build waits for or does without
        what is left)? Cells never asked for are asked of the prefetch."""
        return self._native.late_ready(self, k)

    def _pick(self):
        """The nearest due item (under the lock). Drop those far behind."""
        return self._native.late_pick(self, CELL_FIRST_M, LATE_FAR_M, time.monotonic())

    def _loop(self):
        while not self.stop:
            self._scan()
            room = self._native.late_room(self.idle)
            with self.cv:
                k = self._pick() if room else None
                if k is None:
                    self.cv.wait(LATE_POLL_S)
                    continue
                tries = self.q[k][0]
                self.busy.add(k)
            try:
                self._one(k, tries)
            finally:
                with self.cv:
                    self.busy.discard(k)

    def _one(self, k, tries):
        """Look at geotile k (tries builds so far): waits on, already kept, or built (outside the lock)."""
        try:
            result = self._native.late_run(self, k, time.monotonic)
        except Exception as e:      # (tried again later)
            log.debug("late work: geotile %s: %s: %s", k, type(e).__name__, e)
            result = None
        with self.cv:
            self._native.late_finish(self, k, tries, (LATE_TRIES, LATE_WAIT_S, LATE_RETRY_S),
                                     time.monotonic, log, result)
