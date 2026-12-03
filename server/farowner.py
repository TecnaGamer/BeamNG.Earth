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
tile_inflight (ck -> the holder's future: builds, re-renders, renewals), restoring and renewing are kept as views of
the table for their readers (native farstate next_tile / reserve_restore, farselect's coarse prebuild, matslots
reclaim); only this module changes them.
"""
import asyncio
import itertools

KINDS = ("build", "retex", "renew", "restore")


class Lease:
    """One admitted writer of far tile slot ck. gen: its generation at admission; attempt: its current write attempt's
    (gen at first, a new one per regen()); fut: the future joiners wait on (None for a restore: they wait in after());
    snow_gen: the snow generation its render reads (None: not checked, as for a restore)."""
    __slots__ = ("ck", "kind", "gen", "attempt", "fut", "snow_gen")

    def __init__(self, ck, kind, gen, snow_gen):
        self.ck, self.kind, self.gen, self.attempt, self.fut, self.snow_gen = ck, kind, gen, gen, None, snow_gen

    def __repr__(self):
        return f"Lease({self.ck!r}, {self.kind}, gen {self.gen}, attempt {self.attempt})"


def init(s):
    """The table on server s (Server.__init__; tests' stand-in servers)."""
    s.far_owner = {}            # ck -> Lease
    s.far_deleting = {}         # ck -> deletes of its files handed to the delete worker, not done yet
    s.far_waiters = {}          # ck -> [callable] asked again once ck is neither restoring nor being deleted
    s.far_gen = itertools.count(1)
    for name, empty in (("tile_inflight", dict), ("restoring", set), ("renewing", set)):
        if not hasattr(s, name):
            setattr(s, name, empty())


def busy(s, ck):
    """Is ck owned or its files being deleted (no new writer now)?"""
    return ck in s.far_owner or ck in s.far_deleting


def admit(s, ck, kind):
    """A new Lease of ck, or None when ck is owned or a delete of its files runs. Event loop only."""
    assert kind in KINDS, kind
    if busy(s, ck):
        return None
    lease = Lease(ck, kind, next(s.far_gen), None if kind == "restore" else getattr(s, "snow_gen", 0))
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


def start(s, ck, kind, submit):
    """admit(ck, kind) and bind it to submit() (the work's future); None when ck is not free. A submit that raises
    leaves ck free."""
    lease = admit(s, ck, kind)
    if lease is None:
        return None
    try:
        fut = submit()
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
    if lease.kind != "restore":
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


def wake(s, ck):
    """ck free of restores and deletes: its waiters asked again (on the next loop turn, after the publish that freed
    it in the same callback)."""
    holder = s.far_owner.get(ck)
    if ck in s.far_deleting or (holder is not None and holder.kind == "restore"):
        return
    waiters = s.far_waiters.pop(ck, None)
    if not waiters:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    for w in waiters:
        if loop is not None:
            loop.call_soon(w)
        else:
            w()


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
