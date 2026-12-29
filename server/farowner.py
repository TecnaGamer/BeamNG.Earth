"""Far-tile slot ownership (tq259): ONE lease table on the event loop answers "who writes far tile slot ck?".

A far tile slot ck = (anchorId, key) has its files under names shared across its builds (tile_name, its texture and road
mask, its pooled slot link). Five writers can produce them: an ordinary build (Server.tile, from the streamer, the
graded wait or the coarse prebuild), a live re-render (_retex_pump), a renewal (renew_slot: restamp or rebuild), a bulk
restore (maybe_restore, native restore_batches), and the eviction's queued delete (it unlinks them). Each used to ask
its own table by KEY (tile_inflight, restoring, renewing, the delete worker's re-check) and to clear it by key, so a
finishing writer could untrack or race the next one (Codex d258-winter / r242c #1, #2, #3a).

Invariants (the whole mechanism; test_far_owner_races enumerates them):
  O1 one owner: at any instant ck has at most one Lease (admitted on the loop by admit(), never while another lease
     holds ck or a delete of ck's files runs); a lease has a server-wide generation taken at admission, and every write
     attempt under it (a renewal's rebuild: regen()) a new one.
  O2 only the holder acts: release(lease), and so every publish (Server._tile_done, restore_publish, finish_renewal),
     acts only while far_owner[ck] is that very lease; a finished writer whose lease is gone changes nothing.
  O3 joiners never start a second writer: a request for an owned ck joins the holder's future (build, re-render,
     renewal); a request for a ck under a restore or a running delete waits (after()) and is asked again once ck is free
     (the restored record then serves it, or a build starts).
  O4 deletes never overlap a writer: a queued delete of ck's files is dispatched only while ck is neither cached nor
     owned, and admit() refuses ck until its dispatched deletes are done (far_deleting).
  O5 anchor lifetime (Codex r259 #2): admit() refuses a slot whose anchor is gone (s.far_live: a local slot's anchor
     still in s.anchors; a global slot is shared by every anchor and outlives each). Server.prune keeps an anchor while
     any lease, dispatched delete or waiting request (far_waiters) of its local slots exists, and the waiters stay
     registered until drain() runs them (wake() only schedules it), so a request can never be re-asked for a pruned
     anchor whose files prune has queued for deletion untagged.
  O6 dirty intent (Codex r259 #4): a re-render asked while ck has a writer (Server.retex_request) marks that lease
     dirty; its release then marks the slot's record stale and asks again (Server._far_redo), so an input that changed
     after the writer read it is never lost because the writer installs a fresh record.
tile_inflight (ck -> the holder's future: builds, re-renders, renewals), restoring and renewing are kept as views of
the table for their readers (native farstate next_tile / reserve_restore, farselect's coarse prebuild, matslots
reclaim). This module alone changes tile_inflight and renewing. restoring has two more writers, both in the one loop
turn of Server.maybe_restore (nothing else runs between them): native FarState.reserve_restore adds the candidates it
reserves, and maybe_restore drops those admit() refused (unless a restore lease holds them); an admitted restore lease
owns its entry from then on (admit adds it, release discards it). Not a single writer (Codex r259 nit, r259b).
"""
import asyncio
import concurrent.futures
import itertools

KINDS = ("build", "retex", "renew", "restore")
# The far lease interface between this module's callers and earthfast (native restore_batches' publish callable,
# restore_publish / restore_finished by lease, start_renewal through Server._far_admit, reclaim by far_owner): a NAMED
# identity, not the VERSION counter (two branches numbered different interfaces 682, Codex r259 #1). earthfast exports
# the same constant (fast.require_far_lease checks it); the native entries check Server.FAR_LEASE_ABI before acting.
FAR_LEASE_ABI = 1


class AnchorGone(RuntimeError):
    """A far tile asked for under an anchor that was pruned (O5: no writer is admitted for it)."""


class Lease:
    """One admitted writer of far tile slot ck. gen: its generation at admission; attempt: its current write attempt's
    (gen at first, a new one per regen()); fut: the future joiners wait on (None for a restore: they wait in after());
    snow_gen: the snow generation when its current attempt was admitted: its render, or the specs a restore looks its
    texture up by, reads that state or a later one, so a change since is checked at its publication (Server._tile_done);
    cm_seq: the server's region ready-report count then (a report numbered above it came while it rendered)."""
    __slots__ = ("ck", "kind", "gen", "attempt", "fut", "snow_gen", "dirty", "event", "cm_seq")

    def __init__(self, ck, kind, gen, snow_gen):
        self.ck, self.kind, self.gen, self.attempt, self.fut, self.snow_gen = ck, kind, gen, gen, None, snow_gen
        self.dirty = False      # a re-render asked while it held the slot (O6)
        self.event = False      # ... for a new input (an event, not a periodic check): its RETEX_REPEAT count restarts
        self.cm_seq = 0

    def __repr__(self):
        return f"Lease({self.ck!r}, {self.kind}, gen {self.gen}, attempt {self.attempt})"


def init(s):
    """The table on server s (Server.__init__; tests' stand-in servers)."""
    s.far_owner = {}            # ck -> Lease
    s.far_deleting = {}         # ck -> deletes of its files handed to the delete worker, not done yet
    s.far_waiters = {}          # ck -> [callable] asked again once ck is neither restoring nor being deleted
    s.far_draining = set()      # ck whose waiters' drain() is scheduled (they stay in far_waiters until it runs)
    s.far_gen = itertools.count(1)
    for name, empty in (("tile_inflight", dict), ("restoring", set), ("renewing", set)):
        if not hasattr(s, name):
            setattr(s, name, empty())


def busy(s, ck):
    """Is ck owned or its files being deleted (no new writer now)?"""
    return ck in s.far_owner or ck in s.far_deleting


def admit(s, ck, kind):
    """A new Lease of ck, or None when ck is owned, a delete of its files runs or its anchor is gone (O5). Event loop
    only."""
    assert kind in KINDS, kind
    if busy(s, ck) or not s.far_live(ck):
        return None
    lease = Lease(ck, kind, next(s.far_gen), getattr(s, "snow_gen", 0))
    lease.cm_seq = getattr(s, "cm_seq", 0)
    s.far_owner[ck] = lease
    if kind == "restore":
        s.restoring.add(ck)
    elif kind == "renew":
        s.renewing.add(ck)
    return lease


def bind(s, lease, fut):
    """The holder's future (what joiners wait on) once its work is submitted."""
    lease.fut = fut
    if lease.kind != "restore" and s.far_owner.get(lease.ck) is lease:
        s.tile_inflight[lease.ck] = fut


def dispatch(loop, pool, fn, *args):
    """fn(*args) handed to executor pool: an asyncio future of its one result, or a raise, and then fn NEVER runs. The
    one way a far slot writer (and the eviction's delete) reaches an executor (Codex r259b #1): ThreadPoolExecutor.submit
    can queue the work item and then raise (it could not start a thread), so a caller that took the raise for "not
    submitted" released its lease, or ran a delete inline, while a worker could still run the queued one. Here the
    queued callable first claims its own future (set_running_or_notify_cancel) and a refused submit cancels it: exactly
    one of the two wins. Cancelled before a worker claimed it, the callable never runs; a worker that claimed it first
    makes the submit accepted after all, whatever submit raised. Event loop only."""
    if loop.is_closed():                # (as run_in_executor: nothing submitted)
        raise RuntimeError("Event loop is closed")
    cf = concurrent.futures.Future()

    def claimed():
        if not cf.set_running_or_notify_cancel():
            return                      # (refused, or cancelled before a worker took it: never runs)
        try:
            result = fn(*args)
        except BaseException as e:      # (as concurrent.futures' own work item: the error goes to the future)
            cf.set_exception(e)
        else:
            cf.set_result(result)
    try:
        pool.submit(claimed)
    except BaseException:
        if cf.cancel():                 # (not taken by a worker: it never will be)
            raise
        # a worker took it before the raise: accepted, its future is the answer
    return asyncio.wrap_future(cf, loop=loop)


def start(s, ck, kind, loop, pool, fn, *args):
    """admit(ck, kind) and bind it to dispatch(loop, pool, fn, *args) (the work's future); None when ck is not free. A
    refused dispatch (it raises: fn never runs) leaves ck free and raises."""
    lease = admit(s, ck, kind)
    if lease is None:
        return None
    try:
        fut = dispatch(loop, pool, fn, *args)
    except BaseException:
        release(s, lease)
        raise
    bind(s, lease, fut)
    return lease


def holds(s, lease):
    return lease is not None and s.far_owner.get(lease.ck) is lease


def regen(s, lease):
    """A new write attempt under the same lease (a renewal's rebuild): its generation (and the snow state it reads)."""
    lease.attempt = next(s.far_gen)
    lease.cm_seq = getattr(s, "cm_seq", 0)
    lease.snow_gen = getattr(s, "snow_gen", 0)
    return lease.attempt


def release(s, lease):
    """Drop lease if it still holds its slot (True), else change nothing (False). Event loop only."""
    if not holds(s, lease):
        return False
    ck = lease.ck
    del s.far_owner[ck]
    s.tile_inflight.pop(ck, None)       # (the views: only the holder's entries exist under ck)
    s.restoring.discard(ck)
    s.renewing.discard(ck)
    wake(s, ck)
    return True


def join(s, ck):
    """The holder's future to wait on (None: no holder, or a restore, which has none)."""
    lease = s.far_owner.get(ck)
    return lease.fut if lease is not None else None


def deleting(s, ck):
    """A delete of ck's files handed to the delete worker (event loop; deleted() when it is done)."""
    s.far_deleting[ck] = s.far_deleting.get(ck, 0) + 1


def deleted(s, ck):
    n = s.far_deleting.get(ck, 0) - 1
    if n > 0:
        s.far_deleting[ck] = n
    else:
        s.far_deleting.pop(ck, None)
        wake(s, ck)


def waiting(s, ck):
    """Is ck under a restore or a running delete (a request for it waits: after())?"""
    holder = s.far_owner.get(ck)
    return ck in s.far_deleting or (holder is not None and holder.kind == "restore")


def wake(s, ck):
    """ck maybe free of restores and deletes: its waiters' drain() scheduled for the next loop turn (after the publish
    that freed it in the same callback). They stay registered (O5: their anchor stays held) until drain() runs."""
    if waiting(s, ck) or ck not in s.far_waiters or ck in s.far_draining:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        drain(s, ck)
        return
    s.far_draining.add(ck)
    loop.call_soon(drain, s, ck)


def drain(s, ck):
    """ck's waiters asked again now, each on its own (one that raises leaves the others theirs), unless ck is under a
    restore or a delete again (they wait for that one's wake). Each one's again() runs here, in this callback: it is
    admitted, joins, is served or registers again before anything else on the loop can prune its anchor."""
    s.far_draining.discard(ck)
    if waiting(s, ck):
        return
    for w in s.far_waiters.pop(ck, ()):
        try:
            w()
        except Exception:       # (its future's loop closed: nobody waits on it)
            pass


def after(s, ck, again):
    """A future for again() (a future) asked once ck is free of a restore and of deletes: what a request for a slot
    being restored or deleted waits on instead of starting a second writer. Event loop only."""
    loop = asyncio.get_running_loop()
    out = loop.create_future()
    out.add_done_callback(lambda f: f.cancelled() or f.exception())      # (nobody may wait: the prebuild)

    def copy(f):
        if out.done():
            if not f.cancelled():
                f.exception()
            return
        if f.cancelled():
            out.cancel()
        elif f.exception() is not None:
            out.set_exception(f.exception())
        else:
            out.set_result(f.result())

    def run():
        if out.done():              # (its waiter gave up)
            return
        try:
            f = again()
        except Exception as e:
            out.set_exception(e)
            return
        f.add_done_callback(copy)
    s.far_waiters.setdefault(ck, []).append(run)
    return out
