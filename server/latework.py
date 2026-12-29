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
  - this session's processes read the kept plans of a cell they had not planned, and of one they planned short once
    the server published it (plancache.PlanCache.load; earthd.Server.late_look: every car clear of what changed).
    Publishing is off by default (lateground.ON, BNGE_LATE_GROUND=on): without it they are read when one that was
    planned short is read from disk again, and no geotile waits;
  - nothing is swapped under the player: a block in use keeps its ground (lateground.py). A geotile
    waits for its cells to be published (Server.late_waits): its content would stand on the short ground.
Never kept when still short (the build's own faults): tried again LATE_RETRY_S later, LATE_TRIES times at most in a
session, however often it is noted again. A build made while the lidar of one of its cells had failed is not one of
those tries: one such build at most, then the item waits (LATE_DOWN_S between looks, no build, no request of its own)
until one of the failed cells is in (lidar_in: the prefetch read it after all), which also gives an item given up
before its tries back. A cell comes in once a session, so an item's builds stay bounded with the source down for good.
A computer whose memory is short (earthd's compact: under 20 GB) keeps no late process. With lateground.ON one is started when an item is
ready and there is room for it (Server.late_open), and goes once nothing was built for LATE_CLOSE_S (rest); an item whose
lidar failed waits for it there, with no build without it (blind_ok).
BNGE_LATE=off: none. Glue only: the builds are the road processes' own code."""
import logging
import math
import os
import threading
import time

log = logging.getLogger("earthd.latework")

ON = os.environ.get("BNGE_LATE", "on") != "off"
LATE_TRIES = 3              # builds of an item still short, a session, before it is left to the next one
LATE_RETRY_S = 60.0         # s after a short build before the next (times the tries so far)
LATE_FAR_M = 6000.0         # m: a geotile this far from the player when its turn comes is dropped (the player left)
LATE_PAD_M = 300.0          # m round a geotile whose cells' lidar is waited for (its roads' neighbours: CLIP_PAD_M ...)
LATE_POLL_S = 2.0           # s between looks when nothing is due
LATE_WAIT_S = 5.0           # s before a geotile whose lidar is not in yet is looked at again
LATE_DOWN_S = 15.0          # s between looks at an item whose lidar failed (built without it once already)
LATE_CLOSE_S = 30.0         # s without a build before a late process started for one is let go (rest)
WAITS = "waits"             # build's answer for an item that waits for others: no process ran for it (rest)
LATE_MAX = 600              # items queued at most (the nearest kept), and items whose tries are remembered
LATE_SCAN_S = 10.0          # s between looks for the run's plan cells made short (scan)
CELL_FIRST_M = 500.0        # m: a cell's plans before a geotile this much nearer (the blocks and tiles read them)


def _name(k):
    return f"road geotile {k[1]}_{k[2]}" if k[0] == "g" else f"cell {k[1]}/{k[2]}/{k[3]}'s plans"


def processes():
    """The late pool's processes (builds at once): BNGE_LATE_PROCS, else 2 on 12 cores or more, else 1."""
    try:
        return max(1, int(os.environ.get("BNGE_LATE_PROCS") or 0)) if os.environ.get("BNGE_LATE_PROCS") else (
            2 if (os.cpu_count() or 4) >= 12 else 1)
    except ValueError:
        return 1


class LateWork:
    """Items: ("g", gx, gy) a road geotile's content, ("c", z, x, y) a map cell's road plans. build(item) -> True
    (kept) / False (still short) / None (could not run) / WAITS (not yet): the late pool's job (earthd.Server.late_build); kept(item) ->
    bool: in the revisit cache already; cells(item) -> the map cells whose lidar it reads; lidar: roadz.RoadZ (or None)
    whose prefetch state says when they are in; scan() -> items to note (the run's plan cells made short), asked
    every LATE_SCAN_S."""

    def __init__(self, build, kept, cells, lidar=None, workers=1, scan=None, idle=None, rest=None, blind_ok=True):
        self.build, self.kept, self.cells, self.lidar, self.scan = build, kept, cells, lidar, scan
        self.idle = idle            # () -> bool: the live work leaves room (no build started meanwhile otherwise)
        self.rest = rest            # () : nothing was built for LATE_CLOSE_S (once after the last build), or None
        self.blind_ok = blind_ok    # an item whose lidar failed is built once without it
        self.built = None           # time.monotonic() of the last build's end (None: rest told, or none yet)
        self.where = None           # item -> m from the player (the nearest game: Server.late_m), or None
        self.q = {}                 # item -> [tries, not before (monotonic)]
        self.tried = {}             # item -> its short builds this session, latest last (gone once kept)
        self.blind = {}             # item -> its cells whose lidar had failed at its last short build (not a try)
        self.busy = set()           # items being looked at / built now
        self.cv = threading.Condition()
        self.thread = None
        self.workers = max(1, int(workers))     # builds at once (the late pool's processes)
        self.stats = {"noted": 0, "kept": 0, "short": 0, "given_up": 0, "dropped": 0, "already": 0, "busy_s": 0.0}
        self.stop = False
        self.seen = set()           # items scan() named once (a cell's short plans file stays: noted once, and again
        #                             when it was dropped from the queue)
        self.scanned = 0.0

    def note(self, gx, gy):
        """Geotile (gx, gy)'s content was built this session: built again later if it was not kept."""
        self.note_item(("g", int(gx), int(gy)))

    def note_item(self, k):
        if not ON:
            return
        k = tuple(k)
        with self.cv:
            tries = self.tried.get(k, 0)    # (noted by each live build of it: the tries go on, not from 0 again)
            if k in self.q or tries >= LATE_TRIES:
                return
            if len(self.q) >= LATE_MAX:
                far = self._farthest()
                if far is None:
                    return
                del self.q[far]
                self.seen.discard(far)
            self.q[k] = [tries, time.monotonic()]
            self.stats["noted"] += 1
            self.start()            # (the lock is re-entrant: threading.Condition's RLock)
            self.cv.notify()

    def _scan(self):
        """Note the items scan() names (one thread at a time, every LATE_SCAN_S)."""
        if self.scan is None:
            return
        with self.cv:
            if time.monotonic() - self.scanned < LATE_SCAN_S:
                return
            self.scanned = time.monotonic()
        try:
            got = [tuple(k) for k in self.scan()]
        except Exception as e:
            log.debug("late work: scan: %s: %s", type(e).__name__, e)
            return
        for k in got:
            if k in self.seen or self._dist(k) > LATE_FAR_M:    # (far: noted once a player is near)
                continue
            with self.cv:
                new = k not in self.seen
                self.seen.add(k)
            if new:
                self.note_item(k)

    def start(self):
        """The workers' threads (note starts them too): scan() asked from now on."""
        with self.cv:
            if self.thread is None:
                for _ in range(self.workers):
                    self.thread = threading.Thread(target=self._loop, name="late-work", daemon=True)
                    self.thread.start()

    def lidar_in(self, cell):
        """The prefetch read cell's lidar (any thread): the items built short while it was not there start over: due
        now, their tries given back, queued again when they were given up."""
        cell = tuple(int(v) for v in cell)
        with self.cv:
            known = set(self.tried) | set(self.blind)
        hit = []
        for k in known:                 # (outside the lock: the cells of an item are worked out)
            try:
                if any(tuple(int(v) for v in c) == cell for c in self.cells(k)):
                    hit.append(k)
            except Exception as e:
                log.debug("late work: %s's cells: %s: %s", k, type(e).__name__, e)
        for k in hit:
            with self.cv:
                self.tried.pop(k, None)
                self.blind.pop(k, None)
                if k in self.q:
                    self.q[k] = [0, time.monotonic()]
                    self.cv.notify()
                    continue
            self.note_item(k)

    def _dist(self, k):
        w = self.where
        if w is None:
            return 0.0
        try:
            return float(w(k)) - (CELL_FIRST_M if k[0] == "c" else 0.0)
        except Exception:
            return math.inf

    def _farthest(self):
        if not self.q:
            return None
        return max(self.q, key=lambda k: (self._dist(k), k))

    def ready(self, k):
        """Is the lidar of geotile k's cells in (on disk, or its read failed: the build waits for or does without
        what is left)? Cells never asked for are asked of the prefetch."""
        return self._failed(k) is not None

    def _failed(self, k):
        """None while the lidar of one of item k's cells is still on its way (ready), else the frozenset of its cells
        whose read failed (the prefetch reads them again by itself)."""
        prov = self.lidar
        if prov is None:
            return frozenset()
        waiting, todo, failed = False, [], set()
        for c in self.cells(k):
            if not prov.lidar_wanted(c) or prov.lidar_on_disk(c):
                continue
            st = prov.prefetch_state(c)
            if st == "done":
                continue
            if st == "failed":
                failed.add(tuple(c))
                continue
            if k in self.blind and tuple(c) in self.blind[k]:
                failed.add(tuple(c))    # (failed before and being read again: no news yet)
                if st is None:
                    todo.append(c)
                continue
            waiting = True
            if st is None:
                todo.append(c)
        if todo:
            prov.prefetch(todo)
        return None if waiting else frozenset(failed)

    def _pick(self):
        """The nearest geotile due and ready (under the lock), or None; the ones far behind dropped."""
        now = time.monotonic()
        best = None
        for k, (tries, due) in sorted(self.q.items(), key=lambda kv: (self._dist(kv[0]), kv[0])):
            if self._dist(k) > LATE_FAR_M:
                del self.q[k]
                self.seen.discard(k)    # (a cell is noted by the scan alone: again once a player is near, _scan)
                self.stats["dropped"] += 1
                continue
            if best is None and due <= now and k not in self.busy:
                best = k
        return best

    def _maybe_rest(self):
        with self.cv:
            if (self.rest is None or self.built is None or self.busy
                    or time.monotonic() - self.built < LATE_CLOSE_S):
                return
            self.built = None
        try:
            self.rest()
        except Exception as e:
            log.debug("late work: rest: %s: %s", type(e).__name__, e)

    def _loop(self):
        while not self.stop:
            self._maybe_rest()
            self._scan()
            try:
                room = self.idle is None or self.idle()
            except Exception:
                room = True
            if not room:            # (the player's current needs first: the near ring, a teleport's first block)
                with self.cv:
                    self.cv.wait(LATE_POLL_S)
                continue
            with self.cv:
                k = self._pick()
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
            failed = self._failed(k)
            down = bool(failed) and (not self.blind_ok or (
                k in self.blind and self.blind[k] <= failed))       # (nothing new since that build)
            if failed is None or down:
                with self.cv:
                    if k in self.q:
                        self.q[k][1] = time.monotonic() + (LATE_DOWN_S if down else LATE_WAIT_S)
                return
            if self.kept(k):
                with self.cv:
                    self.q.pop(k, None)
                    self.tried.pop(k, None)
                    self.blind.pop(k, None)
                    if tries == 0:
                        self.stats["already"] += 1
                return
            t0, ok = time.monotonic(), False
            try:
                ok = self.build(k)
            finally:
                if ok is not WAITS:
                    self.built = time.monotonic()
            took = time.monotonic() - t0
        except Exception as e:      # (tried again later)
            log.debug("late work: geotile %s: %s: %s", k, type(e).__name__, e)
            ok, took, failed = False, 0.0, None
        with self.cv:
            self.stats["busy_s"] += took
            if ok is None or ok is WAITS:       # (could not run now: the pool gone)
                if k in self.q:
                    self.q[k][1] = time.monotonic() + LATE_RETRY_S
                return
            if ok:
                if k[0] == "c":
                    self.seen.add(k)    # (dropped while it was built: not again)
                self.q.pop(k, None)
                self.tried.pop(k, None)
                self.blind.pop(k, None)
                self.stats["kept"] += 1
                log.info("late work: %s built again and kept (%.1f s, try %d; %d kept, %d queued)", _name(k), took,
                         tries + 1, self.stats["kept"], len(self.q))
                return
            self.stats["short"] += 1
            if failed:                  # (short of lidar that failed: no try of its own, built again once it is in)
                self.blind.pop(k, None)
                self.blind[k] = failed
                if len(self.blind) > LATE_MAX:
                    del self.blind[next(iter(self.blind))]
                if k in self.q:
                    self.q[k][1] = time.monotonic() + LATE_DOWN_S
                return
            self.blind.pop(k, None)
            tries += 1
            self.tried.pop(k, None)
            self.tried[k] = tries
            if len(self.tried) > LATE_MAX:      # (the one built longest ago forgotten)
                del self.tried[next(iter(self.tried))]
            if tries >= LATE_TRIES:
                self.q.pop(k, None)
                self.stats["given_up"] += 1
                log.info("late work: %s still short after %d builds: left to the next session", _name(k), tries)
            elif k in self.q:
                self.q[k] = [tries, time.monotonic() + LATE_RETRY_S * tries]
