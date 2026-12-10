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
          takes the next free slot, at most one so started at a time and AGE_EVERY normal starts between two (under a
          constant stream of road tiles a far geotile still starts);
  soon    (submit_soon_lazy: earthd._veg_geo_job's trees batches): a batch takes the next free slot ahead of the
          normal jobs while none of its lane runs and either no normal job waits or SOON_EVERY normal jobs started
          since the last such jump (a 22 s forest batch holds one slot of two, never both);
and a free slot never waits while a job does (work-conserving: a lane with nothing eligible falls through: normal,
then low/far, then the soon lane's other batches).
A teleport (earthd Connection.abandon_old) drops the old place's queued far geotiles and its trees batches
(place_left: their futures cancelled, the trackers' threads that waited on them freed, the tiles asked for again on
a later pose where still wanted), so they neither hold the trackers' threads nor start ahead of the new place's.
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


def wanted(tier, compact, v2_on, road_slots):
    """Whether the road pool takes its jobs by class: the small tier's compact layout (far geotiles and trees in the
    2 road processes) on the local SlotPool route (no BNE_V2_HOST: its Rust scheduler has classes of its own; not
    BNGE_ROAD_SLOTS=off: a RespawningPool). The lean tiers (also compact) and every other tier: as before."""
    return tier == "small" and bool(compact) and not v2_on and bool(road_slots)


class Lanes:
    """The queue: put / pick / done / drop, no lock of its own (its owner's), no clock of its own (now given)."""

    def __init__(self, age_s=AGE_S, age_every=AGE_EVERY, soon_every=SOON_EVERY):
        self.age_s, self.age_every, self.soon_every = float(age_s), int(age_every), int(soon_every)
        self._q = {NORMAL: collections.deque(), LOW: collections.deque(), SOON: collections.deque()}
        self.running = {"soon": 0, "aged": 0}
        self.since_soon = self.soon_every       # (normal starts since the last soon jump: the first may jump at once)
        self.since_aged = self.age_every        # (likewise the aging bound's)

    def put(self, item, lane, now, tag=None):
        """item queued in lane (NORMAL, LOW, FAR: the low FIFO, SOON) at now; tag: a soon job's anchor (drop)."""
        self._q[LOW if lane == FAR else lane].append((item, float(now), lane, tag))

    def queued(self, lane):
        return len(self._q[LOW if lane == FAR else lane])

    def empty(self):
        return not any(self._q.values())

    def _choose(self, now):
        normal, low, soon = self._q[NORMAL], self._q[LOW], self._q[SOON]
        if (normal and low and not self.running["aged"] and self.since_aged >= self.age_every
                and now - low[0][1] >= self.age_s):
            return low, "aged"
        if soon and not self.running["soon"] and (not normal or self.since_soon >= self.soon_every):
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
                self.running["soon"] += 1
            elif how == "aged":
                self.since_aged = 0
                self.running["aged"] += 1
            return item, how

    def done(self, how):
        if how in ("soon", "aged"):
            self.running[how] = max(0, self.running[how] - 1)

    def drop(self, tags):
        """A teleport left the places tags: every queued far job (anchor-free, asked for by the old place's poses) and
        the soon jobs of those places taken out; their items returned (cancelled by the caller)."""
        tags = set(tags)
        out = []
        low = self._q[LOW]
        keep = [e for e in low if e[2] != FAR]
        out += [e[0] for e in low if e[2] == FAR]
        low.clear()
        low.extend(keep)
        soon = self._q[SOON]
        keep = [e for e in soon if e[3] not in tags]
        out += [e[0] for e in soon if e[3] in tags]
        soon.clear()
        soon.extend(keep)
        return out

    def drain(self):
        out = []
        for q in self._q.values():
            out += [e[0] for e in q]
            q.clear()
        return out


class ClassedSlotPool(poolsmod.SlotPool):
    """pools.SlotPool (sched None) with its queue in Lanes: submit, submit_low(_lazy) as before, submit_far and
    submit_soon_lazy (earthd's call sites look for them), place_left (a teleport). Its loops, slots, recycles and
    the memory watchdog's view are SlotPool's."""

    def __init__(self, sched, name, n, *args, clock=time.monotonic, **kwargs):
        if sched is not None:
            raise ValueError("ClassedSlotPool: the local route only (no scheduler)")
        self.lanes = Lanes()            # (before SlotPool starts the loops that read it)
        self._clock = clock
        super().__init__(None, name, n, *args, **kwargs)

    def submit(self, fn, *args, **kwargs):
        return self._put(fn, args, kwargs, None, NORMAL)

    def submit_low(self, fn, *args, **kwargs):
        return self._put(fn, args, kwargs, None, LOW)

    def submit_low_lazy(self, fn, make_args):
        return self._put(fn, (), {}, make_args, LOW)

    def submit_far(self, fn, *args, **kwargs):
        """A far geotile (earthd.build_far_geo): low, dropped at a teleport."""
        return self._put(fn, args, kwargs, None, FAR)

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
                while True:
                    got = self.lanes.pick(self._clock(), alive=lambda it: it[0].set_running_or_notify_cancel())
                    if got is not None:
                        break
                    if self._closing:
                        return
                    self._queue_cv.wait()
            (fut, fn, args, kwargs, make_args, where), how = got
            try:
                fut.set_result(self._run(fn, args, kwargs, make_args, where))
            except BaseException as e:
                fut.set_exception(e)
            finally:
                with self._queue_cv:
                    self.lanes.done(how)

    def place_left(self, aids):
        """A teleport left anchors aids (earthd Connection.abandon_old): the queued far geotiles and those anchors'
        trees batches cancelled (after the lock: a cancel runs its callbacks). The number dropped."""
        with self._queue_cv:
            items = self.lanes.drop(aids)
        n = 0
        for it in items:
            n += bool(it[0].cancel())
        return n

    def shutdown(self, wait=True, *, cancel_futures=False):
        dropped = []
        if cancel_futures:
            with self._queue_cv:
                dropped = self.lanes.drain()
        for it in dropped:
            it[0].cancel()
        super().shutdown(wait, cancel_futures=cancel_futures)

