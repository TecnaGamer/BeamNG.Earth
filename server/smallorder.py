"""The small tier's road processes by class (tq435, 2026-12-09): roads and trees first, distant buildings after.

On the small tier's compact layout (earthd main: the far buildings in the road processes, budget's 2) the road tiles,
signs, the navigation graph, the trees and every far geotile shared one queue of 2 processes whose only rule was
"every submit before any submit_low" (pools.SlotPool). In a Paris first visit (P16) the trees (2.3 s of work) waited
372 s behind about 220 far-building geotiles and the road tiles, and the far geotiles took about 85 slot-s of the road
phase. Here the same jobs (the same function and arguments, as of their submit) start in another order:
  normal  (submit): road tiles, signs, the navigation graph, the other far builders (skyline, far bridge, traffic
          geotiles): as before, first;
  low     (submit_low / submit_low_lazy: the prebuilds) and far (submit_far: earthd.build_far_geo's far geotiles of
          every kind): one FIFO after the normal jobs, with an aging bound: the oldest one, once it has waited AGE_S,
          takes the next free slot; over waiting normal jobs at most one so started at a time and AGE_EVERY normal
          starts between two (under a constant stream of road tiles a far geotile still starts); with no normal job
          waiting it goes before the soon lane, but at most one such start while a trees batch waits: the next free
          slot then goes to that batch (the lanes alternate). So with no road job a waiting trees batch starts by the
          next free slot after at most one expired far start, and an expired far job waits at most one trees batch
          (about one job's duration) past AGE_S per start (several players' trackers refilling the far backlog);
  soon    (submit_soon_lazy: earthd._veg_geo_job's trees batches): a batch takes the next free slot ahead of the
          normal jobs while no trees batch runs (one started by the fall-through included) and either no normal job
          waits or SOON_EVERY normal jobs started since the last such jump (a 22 s forest batch holds one slot of two,
          never both);
and a free slot never waits while a job does (work-conserving: a lane with nothing eligible falls through: normal,
then low/far, then the soon lane's other batches).
A teleport (earthd Connection.abandon_old, not when another connection is on or pins the anchor) drops the far
geotiles and trees batches its anchor asked for (place_left: each job's anchor is queue metadata, never in the
worker's arguments; another player's anchor keeps its jobs, their place and age): their futures cancelled, the
trackers' threads that waited on them freed, the tiles asked for again on a later pose where still wanted. The left
anchors are recorded under the same lock: a tracker thread that captured one before the teleport and submits after
it gets a cancelled future too (place_back: the teleport rolled back, earthd Connection.unabandon_old).
Cache keys and bytes: the queue order never changes a job's function or its arguments at submission; the trees
batches keep the same lazy batching recipe, but a batch's tile list freezes when it starts, so another order can
change which tiles reach a worker together. The cache keys hash the inputs present at build time, some of which
depend on timing (road pads published by earlier road completions, the lidar's readiness): a variation that exists
today. Kept bytes follow the keys; the session bytes of short or rule-planned tiles may differ between orders.
Bound once at startup (wanted(): the small tier, the compact layout, the local SlotPool route); every other layout and
route (the default tier, BNGE_ROAD_SLOTS=off's RespawningPool, BNE_V2_HOST's Rust scheduler, the lean tiers) keeps
pools.SlotPool as it was. Bookkeeping only at submit, dispatch and the teleport: no per-pose or per-frame work.
Imported by earthd alone, outside revisit.source_closure (pools.py is inside it: a change there would make every
place a first visit again); no environment read, no switch (tests/test_smallorder.py)."""
import collections
import concurrent.futures
import time

import jobtrace
import pools as poolsmod

NORMAL, LOW, FAR, SOON = "normal", "low", "far", "soon"

AGE_S = 120.0           # X: a low/far job waiting this long takes the next free slot (one at a time)
AGE_EVERY = 8           # N: normal starts between two jobs so aged
SOON_EVERY = 2          # K: normal starts between two soon jumps while normal jobs wait
GRACE_S = 0.5           # roads-first: a trees batch or a low job may start only this long after it was queued
LOW_TURN = 1            # roads-first: soon starts over an eligible low job (no normal waiting) before it goes next

# tq528 D6, the default tier's road pool (earthd ROAD_ORDER, BNGE_ROAD_ORDER=roads-first; default off: a plain
# pools.SlotPool as before). In a first visit the trees batches were queued 0.01-0.8 s around the 4 near road tiles,
# and whichever came first took the 4 slots (K1: 3 trees batches ahead of 3 road tiles, 1 run in 5). Here a trees
# batch (soon) or a low job (stale prebuild, the revisit fast lane) starts only GRACE_S after its submit (R1: a slot
# idles only while every waiting job is inside its grace; road tiles never wait for it), its first jump over waiting
# roads only after SOON_EVERY normal starts (R2), then as the small tier's soon lane (R3); low jobs never age (as
# dev's SlotPool: after every normal job), but with no normal job waiting at most LOW_TURN trees batches start over an
# eligible low job before it goes (the low turn, Codex D6 r1 P2: no starvation by a trees stream). No far lane
# (submit_far None: earthd.build_far_geo submits as before). Limits (Codex D6 r1 P3): the grace only holds back a
# FREE slot: when every slot is busy until after a trees batch's grace has run out, the road tiles queued inside that
# grace are not sure to go first (the release chooses among the jobs eligible then, as R3; Codex's witness: 4 busy
# slots freed at 1.0-1.3 s, trees queued at 0.01 s, 4 roads at 0.03-0.09 s: the trees started at 1.0 s, the fourth
# road at 36 s): "roads queued within the grace start first" holds for idle slots only; teleport measurement owed.
# Activation: any non-compact layout on the local SlotPool route (the default tier, and the small or lean tiers when
# they are not compact), not the default tier alone (wanted, T8). Switch off: the default tier's pool is
# pools.SlotPool (no Lanes); the small tier's Lanes keep dev's _choose and pick (RoadsFirstLanes has its own), the
# only addition there one Lanes.due call (None) when a slot's loop finds nothing to start.
ROADS_FIRST = "roads-first"


def wanted(tier, compact, v2_on, road_slots, order=""):
    """How the road pool takes its jobs: "small" (by class): the small tier's compact layout (far geotiles and trees
    in the 2 road processes) on the local SlotPool route (no BNE_V2_HOST: its Rust scheduler has classes of its own;
    not BNGE_ROAD_SLOTS=off: a RespawningPool); ROADS_FIRST: order (earthd ROAD_ORDER) is ROADS_FIRST and the layout
    is not compact, on that same route, whatever the tier (the default one, and the small or lean tiers when not
    compact); None: as before (order off or unknown; a compact layout outside the small tier)."""
    if v2_on or not road_slots:
        return None
    if tier == "small" and compact:
        return "small"
    if order == ROADS_FIRST and not compact:
        return ROADS_FIRST
    return None


def roads_first_lanes(dead=None):
    """The roads-first pool's lanes (RoadsFirstLanes: a grace, no first jump at once, no aging, the low turn; dead:
    see RoadsFirstLanes)."""
    return RoadsFirstLanes(dead=dead)


def _queued_cancelled(item):
    """A ClassedSlotPool queue item (fut, fn, args, kwargs, make_args, where): its future cancelled while it waited
    (Future.cancelled(): a read, it notifies nothing and never sets a live job running)."""
    return item[0].cancelled()


class Lanes:
    """The queue: put / pick / done / drop, no lock of its own (its owner's), no clock of its own (now given).
    The small tier's: every job eligible at once (grace_s 0, due None). RoadsFirstLanes: the roads-first pool's."""
    grace_s = 0.0

    def __init__(self, age_s=AGE_S, age_every=AGE_EVERY, soon_every=SOON_EVERY):
        self.age_s, self.age_every, self.soon_every = float(age_s), int(age_every), int(soon_every)
        self._q = {NORMAL: collections.deque(), LOW: collections.deque(), SOON: collections.deque()}
        self.running = {"soon": 0, "aged": 0}     # (soon: every trees batch running; aged: the low ones run early)
        self.since_soon = self.soon_every       # (normal starts since the last soon jump: the first may jump at once)
        self.since_aged = self.age_every        # (likewise the aging bound's)
        self.late_over_soon = 0                 # (expired low starts with no normal job while a trees batch waited)

    def put(self, item, lane, now, tag=None):
        """item queued in lane (NORMAL, LOW, FAR: the low FIFO, SOON) at now; tag: a far or soon job's anchor
        (drop)."""
        self._q[LOW if lane == FAR else lane].append((item, float(now), lane, tag))

    def queued(self, lane):
        return len(self._q[LOW if lane == FAR else lane])

    def empty(self):
        return not any(self._q.values())

    def due(self, now):
        """When the first waiting job inside its grace becomes eligible: never here (no grace; RoadsFirstLanes')."""
        return None

    def _choose(self, now):
        normal, low, soon = self._q[NORMAL], self._q[LOW], self._q[SOON]
        expired = bool(low) and now - low[0][1] >= self.age_s
        if expired and normal and not self.running["aged"] and self.since_aged >= self.age_every:
            return low, "aged"          # (over waiting normal jobs: one at a time, AGE_EVERY normal starts apart)
        soon_ok = bool(soon) and not self.running["soon"]
        if expired and not normal and not (soon_ok and self.late_over_soon):
            return low, "late"          # (no normal job waits: before the soon lane, one start while trees wait)
        if soon_ok and (not normal or self.since_soon >= self.soon_every):
            return soon, "soon"
        if normal:
            return normal, NORMAL
        if low:
            return low, LOW
        if soon:
            return soon, "soon-fall"
        return None, None

    def pick(self, now, alive=None):
        """(item, how) of the next job to start, or None when nothing waits. alive(item) false: the job was cancelled
        while it waited (dropped, counted nowhere) and the next one is chosen. done(how) once it has finished."""
        while True:
            q, how = self._choose(now)
            if q is None:
                return None
            item = q.popleft()[0]
            if alive is not None and not alive(item):
                continue
            if how == NORMAL:
                self.since_soon += 1
                self.since_aged += 1
            elif how == "soon":
                self.since_soon = 0
                self.late_over_soon = 0
            elif how == "aged":
                self.since_aged = 0
            elif how == "late" and self._q[SOON] and not self.running["soon"]:
                self.late_over_soon = 1         # (it went ahead of a waiting trees batch: that batch next)
            lane = self._RUNNING.get(how)
            if lane is not None:
                self.running[lane] += 1
            return item, how

    # (soon-fall counts as a running trees batch: no other batch jumps waiting roads while it runs; late as the one
    # early low job: no aged jump over roads that arrive while it runs)
    _RUNNING = {"soon": "soon", "soon-fall": "soon", "aged": "aged", "late": "aged"}

    def done(self, how):
        lane = self._RUNNING.get(how)
        if lane is not None:
            self.running[lane] = max(0, self.running[lane] - 1)

    def drop(self, tags):
        """A teleport left the places tags: the queued far and soon jobs those places asked for taken out (another
        place's, an unowned far job and the prebuilds keep their place); their items returned (cancelled by the
        caller)."""
        tags = set(tags)
        out = []
        for q, lane in ((self._q[LOW], FAR), (self._q[SOON], SOON)):
            gone = [e for e in q if e[2] == lane and e[3] is not None and e[3] in tags]
            if gone:
                keep = [e for e in q if not (e[2] == lane and e[3] is not None and e[3] in tags)]
                out += [e[0] for e in gone]
                q.clear()
                q.extend(keep)
        return out

    def drain(self):
        out = []
        for q in self._q.values():
            out += [e[0] for e in q]
            q.clear()
        return out


class StartupLanes(Lanes):
    """Compact adaptive pool. Give the initial pair of road jobs first use
    of the two workers. Only the very first queue burst gets a grace period.
    Once dispatched, both jobs count towards the usual trees turn. No reset
    on teleport, starvation of an aged job or delay after the first burst.
    """
    grace_s = GRACE_S

    def __init__(self):
        super().__init__()
        self.since_soon = 0
        self.deadline = None

    def put(self, item, lane, now, tag=None):
        if self.deadline is None:
            self.deadline = now + self.grace_s
        super().put(item, lane, now, tag)

    def due(self, now):
        if (self.deadline is not None and now < self.deadline
                and self.since_soon < self.soon_every and not self.empty()):
            return self.deadline

    def _choose(self, now):
        if self.due(now) is not None:
            normal = self._q[NORMAL]
            return (normal, NORMAL) if normal else (None, None)
        if self.deadline is not None:
            self.deadline = 0.0
        return super()._choose(now)


class RoadsFirstLanes(Lanes):
    """tq528 D6, the roads-first pool's lanes (its own _choose: the small tier's Lanes keep dev's code and cost).
    grace_s: a low or soon job is eligible only from grace_s after its queue time (due: when the next one becomes
    so); the first soon jump over waiting normal jobs only after soon_every normal starts (R2); no aging (age_s inf:
    no aged or late start). The low turn (Codex D6 r1 P2): with no normal job waiting, after low_turn soon starts made
    while an eligible low job waited (counted since the last low start, normal starts between them included), that
    low job starts next; without it each trees batch's end opened another soon start ahead of it, and a stale
    prebuild could wait for ever under a stream of road tiles and trees batches (dev's SlotPool: one FIFO, so it
    went first). Normal jobs keep their priority over both.
    dead (Codex D6 r2 P2): item -> true when its job was cancelled while it waited (a pure read: the pool's
    _queued_cancelled). A dead normal head is no road tile waiting: _choose takes it out first, through pick's alive
    as Lanes.pick takes out any dead entry it reaches (the pool's alive is set_running_or_notify_cancel: the cancelled
    future notified, nothing counted), then reads the rules; before, it stayed until the normal lane was chosen and
    meanwhile held off the low turn and the soon start with no road waiting (a road tile cancelled each cycle starved
    the prebuild). The only change for such a job: it is notified at the next pick instead of at a later one. Dead
    soon or low heads need nothing: they matter only when their own lane is chosen, and then pick takes them out (a
    dead eligible low head can count one soon start toward the low turn: the next live low job's turn comes sooner,
    normal jobs still first). None: no such read (pick's alive alone, as before)."""

    def __init__(self, soon_every=SOON_EVERY, grace_s=GRACE_S, low_turn=LOW_TURN, dead=None):
        super().__init__(age_s=float("inf"), soon_every=soon_every)
        self.grace_s = float(grace_s)
        self.low_turn = int(low_turn)
        self.since_soon = 0             # (R2: no jump before soon_every normal starts)
        self.soon_over_low = 0          # (soon starts with no normal job waiting over an eligible low job)
        self.dead = dead

    def due(self, now):
        """When the first waiting low or soon job still inside its grace becomes eligible; None when none is."""
        g = self.grace_s
        if g <= 0:
            return None
        ts = [q[0][1] + g for q in (self._q[LOW], self._q[SOON]) if q and now < q[0][1] + g]
        return min(ts) if ts else None

    def _choose(self, now):
        normal, low, soon = self._q[NORMAL], self._q[LOW], self._q[SOON]
        if normal and self.dead is not None and self.dead(normal[0][0]):
            return normal, NORMAL   # (a cancelled road tile at the head: pick takes it out, alive false; then again)
        g = self.grace_s                # (eligible: the same sum as due's, no gap between the two)
        low_ok = bool(low) and now >= low[0][1] + g
        soon_in = bool(soon) and now >= soon[0][1] + g
        if low_ok and not normal and 0 < self.low_turn <= self.soon_over_low:
            return low, LOW             # (the low turn: no normal job waits, low_turn trees batches went over it)
        if soon_in and not self.running["soon"] and (not normal or self.since_soon >= self.soon_every):
            return soon, "soon"
        if normal:
            return normal, NORMAL
        if low_ok:
            return low, LOW
        if soon_in:
            return soon, "soon-fall"
        return None, None

    def pick(self, now, alive=None):
        if alive is None and self.dead is not None:
            alive = lambda it: not self.dead(it)    # noqa: E731 (a dead head is never started, notified or not)
        got = super().pick(now, alive)
        if got is not None:
            how = got[1]
            if how == LOW:
                self.soon_over_low = 0
            elif how == "soon" and not self._q[NORMAL]:
                # (the queues as _choose saw them: the pop was from the soon lane, dead entries before it; the
                # normal lane's head live or none: a dead one was taken out before)
                low = self._q[LOW]
                if low and now >= low[0][1] + self.grace_s:
                    self.soon_over_low += 1
        return got


class ClassedSlotPool(poolsmod.SlotPool):
    """pools.SlotPool (sched None) with its queue in Lanes: submit, submit_low(_lazy) as before, submit_far and
    submit_soon_lazy (earthd's call sites look for them), place_left (a teleport). Its loops, slots, recycles and
    the memory watchdog's view are SlotPool's."""

    def __init__(self, sched, name, n, *args, clock=time.monotonic, lanes=None, **kwargs):
        if sched is not None:
            raise ValueError("ClassedSlotPool: the local route only (no scheduler)")
        self.lanes = lanes if lanes is not None else Lanes()    # (before SlotPool starts the loops that read it)
        self._clock = clock
        self._left = set()              # (anchors a teleport left: their far and soon submits come back cancelled)
        super().__init__(None, name, n, *args, **kwargs)

    def submit(self, fn, *args, **kwargs):
        return self._put(fn, args, kwargs, None, NORMAL)

    def submit_low(self, fn, *args, **kwargs):
        return self._put(fn, args, kwargs, None, LOW)

    def submit_low_lazy(self, fn, make_args):
        return self._put(fn, (), {}, make_args, LOW)

    def submit_far(self, tag, fn, *args, **kwargs):
        """A far geotile (earthd.build_far_geo; tag: the anchor whose pose asked for it, None: nobody's): low, dropped
        when a teleport leaves tag. The tag is queue metadata only (not in fn's arguments)."""
        return self._put(fn, args, kwargs, None, FAR, tag)

    def submit_soon_lazy(self, fn, make_args, tag=None):
        """A trees batch (earthd._veg_geo_job; tag: its anchor id): the soon lane, its arguments made when it starts."""
        return self._put(fn, (), {}, make_args, SOON, tag)

    def _put(self, fn, args, kwargs, make_args, lane, tag=None):
        fut = concurrent.futures.Future()
        where = []
        self._where[fut] = where
        with self._queue_cv:
            if self._closing:
                self._where.pop(fut, None)
                raise RuntimeError("cannot schedule new futures after shutdown")
            if tag is not None and tag in self._left:
                # (a tracker thread that captured a place a teleport left, submitting after place_left: as if dropped)
                self._where.pop(fut, None)
                fut.cancel()
                return fut
            with poolsmod._L:
                self.inflight += 1
            fut.add_done_callback(self._done)
            self.lanes.put((fut, fn, args, kwargs, make_args, where), lane, self._clock(), tag)
            if jobtrace.ON:
                jobtrace.emit("queue", pool=self.name, kind=jobtrace.kind_of(fn), key=jobtrace.key(args),
                              low=lane != NORMAL, lane=lane)
            self._queue_cv.notify()
        return fut

    def _local_loop(self):
        while True:
            with self._queue_cv:
                now = self._clock()
                while True:
                    got = self.lanes.pick(now, alive=lambda it: it[0].set_running_or_notify_cancel())
                    if got is not None:
                        break
                    due = self.lanes.due(now)
                    if due is None:             # (nothing waits: as before)
                        if self._closing:
                            return
                        self._queue_cv.wait()
                    elif self._closing:         # (shutting down: the jobs in grace run now, in their order)
                        now = max(now, due)
                        continue
                    else:                       # (only jobs in grace: wake when the first is due, no submit needed)
                        self._queue_cv.wait(max(0.0, due - now))
                    now = self._clock()
            (fut, fn, args, kwargs, make_args, where), how = got
            try:
                fut.set_result(self._run(fn, args, kwargs, make_args, where))
            except BaseException as e:
                fut.set_exception(e)
            finally:
                with self._queue_cv:
                    self.lanes.done(how)

    def place_left(self, aids):
        """A teleport left anchors aids (earthd Connection.abandon_old): the far geotiles and trees batches those
        anchors asked for, queued, cancelled (after the lock: a cancel runs its callbacks), and their later submits too
        (recorded under the same lock). The number dropped."""
        with self._queue_cv:
            self._left.update(aids)
            items = self.lanes.drop(aids)
        n = 0
        for it in items:
            n += bool(it[0].cancel())
        return n

    def place_back(self, aids):
        """The teleport did not happen (earthd Connection.unabandon_old): anchors aids' submits queue again (the jobs
        place_left dropped stay cancelled: asked for again on a later pose)."""
        with self._queue_cv:
            self._left.difference_update(aids)

    def shutdown(self, wait=True, *, cancel_futures=False):
        dropped = []
        with self._queue_cv:            # (no admission between the drain and the close)
            self._closing = True
            if cancel_futures:
                dropped = self.lanes.drain()
        for it in dropped:
            it[0].cancel()
        super().shutdown(wait, cancel_futures=cancel_futures)


class RoadsFirstSlotPool(ClassedSlotPool):
    """tq528 D6 (ROADS_FIRST, the road pool of a non-compact layout: the default tier's): ClassedSlotPool on
    roads_first_lanes (road tiles, signs, the navigation graph, terrain patches: submit; trees batches:
    submit_soon_lazy; stale prebuilds and the revisit fast lane: submit_low(_lazy)), no far lane (the far geotiles are
    in the far building pool there)."""
    submit_far = None

    def __init__(self, sched, name, n, *args, clock=time.monotonic, **kwargs):
        super().__init__(sched, name, n, *args, clock=clock, lanes=roads_first_lanes(dead=_queued_cancelled),
                         **kwargs)

