"""Far-tile slot ownership with Winter off (tq259; Codex d258-winter / r242c #1, #2, #3a): deterministic schedules over
the production Server methods, the writers (make_tile, the bulk restore's native driver) replaced by fakes that block on
barriers and write real files, so each schedule pins one interleaving. Invariants checked after every schedule:
  I1 one writer: at most one producer writes a slot's files at any instant;
  I2 tracked: while a producer runs, a request for its slot joins it (never a second producer);
  I3 published files stay: a queued delete never removes a file a later producer wrote for the same slot;
  I4 liveness: every request resolves (a restore that misses hands its waiters to a build).
Seeded variants vary the order of independent events (which bypass asks, shield or not, hit or miss, batch size).
WholeInvariant enumerates every ordered pair of the five writer families (build, re-render, renewal, restore, eviction
delete) in both release orders; LeaseTable checks farowner O1-O4 directly."""
import asyncio
import concurrent.futures
import dataclasses
import itertools
import os
import random
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _plainkernel import PlainKernel  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import fast  # noqa: E402
import farowner  # noqa: E402

SEEDS = range(6)
WAIT_S = 5.0


class FakeFar:
    """Connection.far for these schedules: shows `shown`, queues `queue` (farfield tiles); reserve_restore is the
    native FarState.reserve_restore's dev behaviour (filter by the server's tables, then mark tried and restoring)."""

    def __init__(self, shown=(), queue=()):
        self.shown, self.queue = set(shown), list(queue)

    def is_shown(self, ck):
        return ck in self.shown

    def is_sent(self, key):
        return False

    def in_use(self, active, now, keep):
        return set(self.shown)

    def names_in_use(self, active):
        return set(self.shown)

    def busy(self):
        return 0

    def reserve_restore(self, conn, server, anchor, min_batch):
        tiles, keys = [], []
        for t in self.queue:
            ck = server.far_ck(anchor.id, t.key)
            if ck in server.tiles or ck in server.tile_inflight or ck in server.restore_tried \
                    or ck in server.restoring:
                continue
            tiles.append(t)
            keys.append(ck)
        if not keys:
            return None
        server.restore_tried.update(keys)
        server.restoring.update(keys)
        return tiles, keys


class Conn:
    """A connection (hashable by identity, as Server.connections needs)."""


class Harness:
    def __init__(self, test):
        self.test = test
        self.tmp = tempfile.TemporaryDirectory()
        s = self.s = earthd.Server(self.tmp.name, self.tmp.name)
        s.imagery = SimpleNamespace(chain=[], leaf_on=True, season_mode="auto")     # (live retexture on)
        s.retex_rate = 1e6
        s.delete_interval = 0.001
        self.anchor = SimpleNamespace(id=1, lat=0.0, lon=0.0)
        s.anchors[1] = self.anchor
        self.lock = threading.Lock()
        self.active = {}                # ck -> {writer id}
        self.violations = []
        self.entered = []               # (kind, ck, writer id) in entry order
        self.gates = {}                 # writer id (or ("post", keys)) -> threading.Event
        self.kinds = {}                 # gate key -> its writer kind
        self.auto = set()               # kinds that go at once (changed only by go(), under lock)
        self.ids = itertools.count(1)
        self.cm_pending = frozenset()
        self.restore_hit = {}           # ck -> bool (default True)
        self.timeouts = []              # gates a fake writer gave up on after WAIT_S (close() fails the test)
        s.make_tile = self.make_tile
        self.conn = None

    def close(self):
        self.open_all()                 # (and a writer that enters from now on goes at once: no WAIT_S at teardown)
        self.s.tile_pool.shutdown(wait=True)
        self.s.hm_pool.shutdown(wait=True)
        self.s.restore_pool.shutdown(wait=True)
        pool = getattr(self.s, "_delete_pool", None)
        if pool is not None:
            pool.shutdown(wait=True)
        self.tmp.cleanup()
        if self.timeouts:
            # (a schedule that went on only because a fake writer gave up waiting pins nothing, and it raced the
            # schedule's own WAIT_S: DispatchGuard's rebuild waited 5 s for its delete, flaky under load, tq265)
            gave_up, self.timeouts = self.timeouts, []
            raise AssertionError(f"fake writers gave up on their gates (never opened): {gave_up}")

    def connect(self, shown=(), queue=()):
        c = Conn()
        c.__dict__.update(active=1, far=FakeFar(shown, queue), view_focus=(0.0, 0.0), lod_ramp=1.0,
                          map_view=False, map_open=False, slot_holds={}, sent_msgs=[], closing=False, held=set(),
                          credits=SimpleNamespace(poke=lambda c: None), wake=asyncio.Event())
        c.send = c.sent_msgs.append
        self.s.connections.append(c) if isinstance(self.s.connections, list) else self.s.connections.add(c)
        self.conn = c
        return c

    # --- the fake writers -------------------------------------------------------------------------------------
    def _gate(self, key, kind):
        """The gate `key` of a `kind` writer, registered (or found) and opened if its kind goes at once. Caller holds
        lock: the auto check and the registration are one step against go(), which sets auto and opens the registered
        gates under the same lock (checked first and registered after, a go() between the two saw neither the kind nor
        the gate: the writer then waited WAIT_S, Codex r265s)."""
        gate = self.gates.get(key)
        if gate is None:
            gate = self.gates[key] = threading.Event()
            self.kinds[key] = kind
        if kind in self.auto:
            gate.set()
        return gate

    def _enter(self, kind, ck):
        with self.lock:
            wid = next(self.ids)
            gate = self._gate(wid, kind)
            others = self.active.setdefault(ck, set())
            if others:
                self.violations.append(f"I1: {kind} writer {wid} of {ck} while {sorted(others)} write")
            others.add(wid)
            self.entered.append((kind, ck, wid))
        return wid, gate

    def wait(self, gate, what):
        """A fake writer's wait for its gate: opened by the schedule, or it gives up after WAIT_S (recorded)."""
        if not gate.wait(WAIT_S):
            self.timeouts.append(what)
            raise AssertionError(f"{what} gate not opened")

    def _leave(self, ck, wid):
        with self.lock:
            self.active[ck].discard(wid)

    def _write(self, ck, wid):
        s = self.s
        paths = [s.tile_name(*ck), s.texture_name(*ck, s.tex_rev.get(ck, 0))]
        for name in paths:
            p = os.path.join(s.out_dir, name)
            tmp = "%s.tmp%d" % (p, wid)     # (each writer its own: two writers fail I1, not on a shared tmp name)
            with open(tmp, "wb") as f:
                f.write(b"writer %d" % wid)
            os.replace(tmp, p)
        return paths

    def info(self, ck, tile, wid):
        s = self.s
        return earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, wid, 0.0, s.matslots.take(ck),
                               s.texture_name(*ck, s.tex_rev.get(ck, 0)), 1, cm_pending=self.cm_pending, tile=tile,
                               rev=s.tex_rev.get(ck, 0))

    def make_tile(self, anchor, tile, prev=None):
        ck = self.s.far_ck(anchor.id, tile.key)
        wid, gate = self._enter("build", ck)
        try:
            self.wait(gate, "build")
            self._write(ck, wid)
            return self.info(ck, tile, wid)
        finally:
            self._leave(ck, wid)

    def restore_batches(self, s, anchor, tiles, loop, globals_, first, chunk, *rest):
        """earthfast restore_batches with its I/O faked: every tile written under its slot's names, then one chunk
        posted to the loop (the publish target as the production driver's)."""
        publish = rest[0] if rest else s._restored
        keys, infos = [], {}
        for t in tiles:
            ck = s.far_ck(anchor.id, t.key)
            keys.append(ck)
            wid, gate = self._enter("restore", ck)
            try:
                self.wait(gate, "restore")
                if self.restore_hit.get(ck, True):
                    self._write(ck, wid)
                    infos[ck] = self.info(ck, t, wid)
            finally:
                self._leave(ck, wid)
        with self.lock:
            post = self._gate(("post", tuple(keys)), "post")
        self.wait(post, "restore post")
        loop.call_soon_threadsafe(publish, keys, infos)

    # --- schedule control -------------------------------------------------------------------------------------
    async def until(self, cond, what):
        t0 = time.monotonic()
        while not cond():
            if time.monotonic() - t0 > WAIT_S:
                raise AssertionError(f"timed out waiting for {what}")
            await asyncio.sleep(0.002)

    async def entered_n(self, kind, ck, n=1):
        await self.until(lambda: sum(1 for k, c, _ in self.entered if k == kind and c == ck) >= n,
                         f"{n} {kind} writer(s) of {ck}")
        return [w for k, c, w in self.entered if k == kind and c == ck][n - 1]

    def open(self, wid):
        self.gates[wid].set()

    def go(self, *kinds, keep=()):
        """Writers of `kinds` go: the ones waiting at their gates now and any that enter later (one step under lock
        with _gate's check-and-register, so no writer falls between them); gates in `keep` stay as they are."""
        with self.lock:
            self.auto.update(kinds)
            for key, g in self.gates.items():
                if self.kinds[key] in kinds and key not in keep:
                    g.set()

    def let_deletes_go(self):
        """Every eviction delete of the slot goes: the ones waiting at their gates now and any dispatched later."""
        self.go("delete")

    ALL = ("build", "restore", "post", "reslot", "delete")

    def open_all(self):
        self.go(*self.ALL)

    def files_of(self, ck, info):
        s = self.s
        return [os.path.join(s.out_dir, s.tile_name(*ck)), os.path.join(s.out_dir, info.texture)]


class ParkedCheck(set):
    """Harness.auto whose first membership check parks the asking writer's thread right after it answered: the window
    between a writer's check of auto and what it does with the answer, held open for as long as the test says."""

    def __init__(self):
        super().__init__()
        self.checked, self.resume = threading.Event(), threading.Event()

    def __contains__(self, kind):
        got = super().__contains__(kind)
        if not self.checked.is_set():
            self.checked.set()
            self.resume.wait(WAIT_S)
        return got


class SignalLock:
    """Harness.lock that sets `asked` when the thread named "release" asks for it (before it may block on it)."""

    def __init__(self, asked):
        self.lock, self.asked = threading.Lock(), asked

    def __enter__(self):
        if threading.current_thread().name == "release":
            self.asked.set()
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


class HarnessGates(unittest.TestCase):
    """The harness's own gates (Codex r265s): a release (let_deletes_go, open_all, go) never misses a writer that
    checked auto before the release and registered its gate after it; such a writer waited WAIT_S (its schedule's
    follow-up writer behind it, and close() failing on the timeout)."""

    def setUp(self):
        fast.require(557, "far restore")

    def test_a_release_between_a_writers_check_and_its_gate_opens_the_gate(self):
        for kind, release in (("delete", "let_deletes_go"), ("build", "open_all"), ("reslot", "go")):
            with self.subTest(release=release):
                h = Harness(self)
                self.addCleanup(h.close)
                h.auto = ParkedCheck()
                moved = threading.Event()
                h.lock = SignalLock(moved)      # (before the writer takes it)
                got = {}
                writer = threading.Thread(target=lambda: got.update(gate=h._enter(kind, (1, "k"))[1]), daemon=True)
                writer.start()
                self.assertTrue(h.auto.checked.wait(WAIT_S), "the writer never checked auto")
                go = getattr(h, release)

                def run_release():
                    try:
                        go(kind) if release == "go" else go()
                    finally:
                        moved.set()
                # the release runs while the writer is parked: it either ends (one that never waits for the writer's
                # registration) or asks for the harness lock the parked writer holds; either way it sets moved
                rel = threading.Thread(target=run_release, name="release", daemon=True)
                rel.start()
                self.assertTrue(moved.wait(WAIT_S), "the release neither ended nor asked for the lock")
                h.auto.resume.set()
                writer.join(WAIT_S)
                rel.join(WAIT_S)
                self.assertFalse(writer.is_alive() or rel.is_alive(), "the writer or the release never finished")
                self.assertTrue(got["gate"].is_set(), f"{release} missed a {kind} writer between check and register")


class FarOwnerRaces(unittest.TestCase):
    def setUp(self):
        fast.require(557, "far restore")
        self.h = Harness(self)

    def tearDown(self):
        self.h.close()

    def check(self):
        self.assertEqual(self.h.violations, [])

    # --- #1: a renewal whose rebuild queues a live re-render ----------------------------------------------------
    def schedule_renewal(self, rng):
        h, s = self.h, self.h.s
        tile = ff.Tile(1, rng.randrange(4), rng.randrange(4))
        ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, 0, 0.0, s.matslots.take(ck),
                                      s.texture_name(*ck), 1, tile=tile)
        s.matslots.release(ck)
        s.matslots.take(("other", 0))        # its name went to another tile: the stream renews it
        rk = (rng.randrange(1, 9), rng.randrange(1, 9))
        h.cm_pending = frozenset({rk})
        s.colormatch = SimpleNamespace(status=lambda r: True if r == rk else None)

        def no_reslot(*a):
            raise OSError("disk full")
        s._write_reslot = no_reslot
        shield = rng.random() < 0.5

        async def run():
            s.loop = asyncio.get_running_loop()     # (as the stream's first Server.tile set it)
            renewal = s.renew_slot(ck, s.tiles[ck], h.anchor, tile)
            w1 = await h.entered_n("build", ck, 1)          # the rebuild fallback
            h.open(w1)
            await asyncio.wait_for(asyncio.shield(renewal), WAIT_S)
            h.cm_pending = frozenset()              # (the re-render's record: its region is in)
            # the rebuild's region was ready: its record is stale and a live re-render started for the shown tile
            w2 = await h.entered_n("build", ck, 2)
            second = s.tile(h.anchor, tile, shield=shield)     # the streamer asks again meanwhile
            await asyncio.sleep(0.02)
            h.open(w2)
            h.open_all()
            got = await asyncio.wait_for(second, WAIT_S)
            self.assertIs(got, s.tiles[ck])
            await h.until(lambda: not s.tile_inflight and not s.renewing, "the slot idle")

        asyncio.run(run())
        self.check()

    def test_renewal_rebuild_keeps_its_rerender_tracked(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.h.close()
                self.h = Harness(self)
                self.schedule_renewal(random.Random(seed))

    # --- #2: a reserved bulk restore and a build asked by a bypass (graded_wait / coarse prebuild) ---------------
    def schedule_restore_vs_build(self, rng):
        h, s = self.h, self.h.s
        tiles = [ff.Tile(1, i, rng.randrange(4)) for i in range(rng.randrange(1, 4))]
        conn = h.connect(queue=tiles)
        pick = rng.choice(tiles)
        ck = s.far_ck(1, pick.key)
        hit = rng.random() < 0.6
        h.restore_hit[ck] = hit
        shield = rng.random() < 0.5
        h.go("post")

        async def run():
            with mock.patch.object(fast._ef, "restore_batches", h.restore_batches):
                s.maybe_restore(conn, h.anchor)
                for t in tiles:             # the batch's earlier tiles written, then this slot's writer holds
                    w = await h.entered_n("restore", s.far_ck(1, t.key), 1)
                    if t is pick:
                        break
                    h.open(w)
                req = s.tile(h.anchor, pick, shield=shield)   # Server.tile from the bypass
                await asyncio.sleep(0.03)
                h.open_all()
                got = await asyncio.wait_for(req, WAIT_S)
                self.assertIs(got, s.tiles[ck])
                await h.until(lambda: not s.tile_inflight and not s.restoring, "the slots idle")
                if hit:     # the restored record serves the request: no build at all
                    self.assertEqual([k for k, c, _ in h.entered if c == ck], ["restore"])

        asyncio.run(run())
        self.check()

    def test_restore_and_bypass_build_never_write_together(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.h.close()
                self.h = Harness(self)
                self.schedule_restore_vs_build(random.Random(seed))

    # --- the snow changes while a bulk restore runs (Codex, tq712) ---------------------------------------------
    def test_snow_changed_during_a_restore(self):
        """A restore found a slot's texture by the snow of then and the snow changes before it publishes: the slot is in
        no list snow_changed walks, so its publication sees it, as a render's, and asks for ONE new render; none when
        the change leaves the look as it was."""
        import snowcover
        white = snowcover.Field(0.1, uniform=snowcover.Table(((0, 8, 3, 0),), (8,) * 15, 0))
        for fields, renders in (((None, white), 1), ((white, white), 0)):
            h, s = self.h, self.h.s
            tile = ff.Tile(1, 0, renders)
            ck = s.far_ck(1, tile.key)
            conn = h.connect(shown=[ck], queue=[tile])
            h.go("post")

            async def run():
                s.loop = asyncio.get_running_loop()
                with mock.patch.object(fast._ef, "restore_batches", h.restore_batches):
                    s.maybe_restore(conn, h.anchor)
                    w = await h.entered_n("restore", ck, 1)
                    self.assertEqual(s.snow_changed(fields=fields), 0, "not cached yet: nothing to mark")
                    h.open(w)
                    await h.until(lambda: ck in s.tiles, "the restore published")
                    self.assertEqual(s.tiles[ck].stale, bool(renders))
                    h.open_all()
                    await h.until(lambda: not s.far_owner and not s.retex_todo, "the slot idle")
                    await asyncio.sleep(0.05)
                self.assertFalse(s.tiles[ck].stale)
                self.assertEqual([k for k, c, _ in h.entered if c == ck], ["restore"] + ["build"] * renders)

            asyncio.run(run())
            self.check()
            self.h.close()
            self.h = Harness(self)

    # --- #3a: an evicted tile's queued delete and a restore that writes the same slot -------------------------
    def evict(self, ck, tile):
        h, s = self.h, self.h.s
        wid = next(h.ids)
        h._write(ck, wid)
        s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, wid, 0.0, s.matslots.take(ck),
                                      s.texture_name(*ck), 1, tile=tile)
        s._evict_tile(ck)

    def schedule_delete_vs_restore(self, rng):
        h, s = self.h, self.h.s
        tile = ff.Tile(1, rng.randrange(4), rng.randrange(4))
        ck = s.far_ck(1, tile.key)
        conn = h.connect(queue=[tile])

        async def run():
            s._deleting = True              # (held: the queue drains when this schedule says)
            self.evict(ck, tile)
            self.assertTrue(s.delete_queue)
            with mock.patch.object(fast._ef, "restore_batches", h.restore_batches):
                s.maybe_restore(conn, h.anchor)
                w = await h.entered_n("restore", ck, 1)
                h.open(w)                   # its files written; the chunk not posted yet
                await asyncio.sleep(0.02)
                s._deleting = False
                s.queue_delete([])          # the paced deletes run now
                await h.until(lambda: not s.delete_queue and not s._deleting, "the delete queue drained")
                h.open_all()
                await h.until(lambda: ck in s.tiles, "the restore published")
                await h.until(lambda: not s.restoring, "the restore done")
            info = s.tiles[ck]
            for p in h.files_of(ck, info):
                self.assertTrue(os.path.exists(p), f"I3: {os.path.basename(p)} of the restored record deleted")

        asyncio.run(run())
        self.check()

    def test_queued_delete_spares_a_restored_slot(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.h.close()
                self.h = Harness(self)
                self.schedule_delete_vs_restore(random.Random(seed))

    # --- #3a window: the delete worker's last check passed, then a build is admitted and writes ---------------
    def schedule_delete_window(self, rng):
        h, s = self.h, self.h.s
        tile = ff.Tile(1, rng.randrange(4), rng.randrange(4))
        ck = s.far_ck(1, tile.key)
        h.connect()
        at_unlink, go_unlink = threading.Event(), threading.Event()
        remove = earthd.Server._remove
        target = os.path.join(s.out_dir, s.tile_name(*ck))
        shield = rng.random() < 0.5

        def slow_remove(path):
            if path == target and not go_unlink.is_set():
                at_unlink.set()             # (a slow disk: the worker sits between its check and the unlink)
                h.wait(go_unlink, "delete-window unlink")   # (a schedule that missed its window fails, no unlink)
            return remove(path)
        s._remove = slow_remove

        async def run():
            s._deleting = True
            self.evict(ck, tile)
            s._deleting = False
            s.queue_delete([])
            await h.until(at_unlink.is_set, "the delete worker at its unlink")
            h.go("build")
            req = s.tile(h.anchor, tile, shield=shield)
            if ck in s.far_owner:           # (admitted beside the delete, decided inside Server.tile: it publishes
                await h.until(lambda: ck in s.tiles, "the admitted build published")    # before the unlink goes)
            go_unlink.set()
            got = await asyncio.wait_for(req, WAIT_S)
            await h.until(lambda: not s.delete_queue and not s._deleting, "the delete queue drained")
            self.assertIs(got, s.tiles[ck])
            for p in h.files_of(ck, got):
                self.assertTrue(os.path.exists(p), f"I3: {os.path.basename(p)} of the rebuilt record deleted")

        asyncio.run(run())
        self.check()

    def test_delete_window_spares_a_rebuilt_slot(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.h.close()
                self.h = Harness(self)
                self.schedule_delete_window(random.Random(seed))


class LeaseTable(unittest.TestCase):
    """farowner's table on its own: O1 admission, O2 a lease that went changes nothing, O4 deletes hold admission,
    O3 waiters asked again once the slot is free of a restore and of deletes (and not before)."""

    def test_one_owner_and_only_the_holder_acts(self):
        s = SimpleNamespace(snow_gen=3, far_live=lambda ck: True)      # (Server.far_live: the anchor kept)
        farowner.init(s)
        ck = (1, "k")
        a = farowner.admit(s, ck, "build")
        self.assertIsNone(farowner.admit(s, ck, "restore"))             # O1
        farowner.bind(s, a, "fa")
        self.assertEqual((s.tile_inflight, a.snow_gen), ({ck: "fa"}, 3))
        for kind in farowner.KINDS:                                      # (every writer: the snow it reads or finds)
            self.assertEqual(farowner.admit(s, (1, kind), kind).snow_gen, 3, kind)
            self.assertTrue(farowner.release(s, s.far_owner[(1, kind)]))
        self.assertTrue(farowner.release(s, a))
        b = farowner.admit(s, ck, "renew")
        farowner.bind(s, b, "fb")
        self.assertFalse(farowner.release(s, a))                        # O2: a's second release leaves b
        self.assertIs(s.far_owner[ck], b)
        self.assertEqual((s.tile_inflight, s.renewing), ({ck: "fb"}, {ck}))
        farowner.bind(s, a, "late")                                     # (a late bind of a gone lease: no view)
        self.assertEqual(s.tile_inflight, {ck: "fb"})
        old = b.attempt
        self.assertGreater(farowner.regen(s, b), old)
        self.assertTrue(farowner.release(s, b))
        self.assertEqual((s.far_owner, s.tile_inflight, s.renewing), ({}, {}, set()))

    def test_waiters_wait_for_restores_and_deletes(self):
        async def run():
            s = SimpleNamespace(far_live=lambda ck: True)
            farowner.init(s)
            ck = (1, "k")
            loop = asyncio.get_running_loop()
            r = farowner.admit(s, ck, "restore")
            self.assertEqual(s.restoring, {ck})
            asked = []

            def again():
                asked.append(1)
                f = loop.create_future()
                f.set_result("record")
                return f
            out = farowner.after(s, ck, again)
            farowner.deleting(s, ck)
            self.assertTrue(farowner.release(s, r))                    # the restore went, a delete still runs
            await asyncio.sleep(0)
            self.assertEqual(asked, [])
            self.assertIsNone(farowner.admit(s, ck, "build"))           # O4
            farowner.deleted(s, ck)
            self.assertEqual(await asyncio.wait_for(out, 1), "record")
            self.assertEqual((asked, s.far_waiters, s.far_deleting), ([1], {}, {}))
        asyncio.run(run())


class WholeInvariant(unittest.TestCase):
    """farowner O1-O4 over EVERY ordered pair of slot writers: writer A is held inside its write (or the delete worker
    inside its unlink), writer B is asked for the same slot the way production asks it, then A finishes first or B is
    let go first (a B that got a writer of its own then writes beside A: I1). Afterwards: I1, every request resolved
    (I4), the cached record's files on disk (I3) and the lease table empty (no leaked owner, delete count or waiter).
    Writers: build (Server.tile, nothing cached), rerender (Server.tile on a stale record: --colormatch), retex (the
    live re-render pump), renew (renew_slot: restamp), rebuild (renew_slot whose restamp fails: its rebuild), restore
    (maybe_restore) and evict (the eviction's queued delete). A B that production never asks in A's state (a cached
    record's writer while nothing is cached; an eviction of a slot in use) is skipped, and the skips are pinned."""
    KINDS = ("build", "rerender", "retex", "renew", "rebuild", "restore", "evict")
    CACHED = {"rerender", "retex", "renew", "rebuild", "evict"}       # need a cached record
    HOLD = {"build": "build", "rerender": "build", "retex": "build", "renew": "reslot", "rebuild": "build",
            "restore": "restore", "evict": "delete"}                  # the fake writer A is held in

    def setUp(self):
        fast.require(557, "far restore")
        self.h = None

    def tearDown(self):
        if self.h is not None:
            self.h.close()

    def harness(self):
        h = self.h = Harness(self)
        s = h.s
        remove = earthd.Server._remove

        def gated_remove(path):             # every unlink is a writer of the slot (the only deletes queued: its own)
            wid, gate = h._enter("delete", h.ck)
            try:
                h.wait(gate, "delete")
                return remove(path)
            finally:
                h._leave(h.ck, wid)
        s._remove = gated_remove

        def reslot(ck, info):
            fails = h.reslot_fails          # (this writer's own: a later ask that only joins it changes nothing, r265t)
            wid, gate = h._enter("reslot", ck)
            try:
                h.wait(gate, "reslot")
                if fails:
                    raise OSError("disk full")
                h._write(ck, wid)              # (the restamp's copy under a new name: a write of the slot)
                return dataclasses.replace(info, material=s.matslots.take(ck))
            finally:
                h._leave(ck, wid)
        s._write_reslot = reslot
        h.reslot_fails = False
        return h

    def cache(self, ck, tile):
        h, s = self.h, self.h.s
        wid = next(h.ids)
        h._write(ck, wid)
        s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, wid, 0.0, s.matslots.take(ck),
                                      s.texture_name(*ck), 1, tile=tile)
        return s.tiles[ck]

    def ask(self, kind, ck, tile, shield):
        """Writer `kind` asked as production asks it: the request futures to await, or None (not asked in this
        state)."""
        h, s = self.h, self.h.s
        info = s.tiles.get(ck)
        if kind in self.CACHED and info is None:
            return None
        if kind == "build":
            return [s.tile(h.anchor, tile, shield=shield)]
        if kind == "rerender":
            info.stale = True
            return [s.tile(h.anchor, tile, shield=shield)]
        if kind == "retex":
            info.stale = True
            s.retex_request(ck)
            return []
        if kind in ("renew", "rebuild"):
            h.reslot_fails = kind == "rebuild"
            return [s.renew_slot(ck, info, h.anchor, tile)]
        if kind == "restore":
            s.maybe_restore(h.conn, h.anchor)
            return []
        assert kind == "evict"
        if ck in s.in_use():                # (_tile_done's eviction passes over slots in use)
            return None
        s._evict_tile(ck)
        s.queue_delete([])
        return []

    def prune_now(self, out):
        """Server.prune of the slot's anchor (1) now, once (a rebase moved on: keep_from 2). O5: it may forget the
        anchor only while no lease, dispatched delete or waiting request of a slot of it exists."""
        h, s = self.h, self.h.s
        if "pruned" in out:
            return
        held = sorted(str(ck) for ck in itertools.chain(s.far_owner, s.far_deleting, s.far_waiters) if ck[0] == 1)
        if h.conn is not None:
            h.conn.active = 2       # (the rebase moved the game on first: a connection's active anchor is kept, r259b #5)
        s.prune(2)
        out["pruned"] = 1 not in s.anchors
        if out["pruned"]:
            if held:
                h.violations.append(f"O5: anchor 1 pruned while {held} held it")
            out["writers_at_prune"] = sum(1 for k, _, _ in h.entered if k != "delete")

    def schedule(self, a, b, b_first, rng, prune_at=None, hit=None):
        """prune_at: when Server.prune(2) forgets anchor 1 if it may: "held" (B asked, A inside its write), "woken"
        (a slot's waiters' drain() scheduled by the wake, not run yet: another loop callback, as prune's timer, runs
        first), "drained" (just after it ran them), "idle" (everything done; then the pruned anchor is asked for
        again by every writer family: none may start)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, rng.randrange(4), rng.randrange(4))
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[] if a == "evict" else [ck], queue=[tile])
        h.restore_hit[ck] = rng.random() < 0.6 if hit is None else hit
        h.go("post")
        if a == "rebuild":
            h.go("reslot")
        shield = rng.random() < 0.5
        out = {"b_asked": False, "drained": False}
        real_drain = farowner.drain

        def drain(s_, ck_):
            out["drained"] = True
            if prune_at == "woken":
                self.prune_now(out)
            real_drain(s_, ck_)
            if prune_at == "drained":
                self.prune_now(out)

        async def run():
            s.loop = asyncio.get_running_loop()
            if a in self.CACHED:
                self.cache(ck, tile)
            with mock.patch.object(fast._ef, "restore_batches", h.restore_batches), \
                    mock.patch.object(farowner, "drain", drain):
                reqs = self.ask(a, ck, tile, shield)
                self.assertIsNotNone(reqs, a)
                wa = await h.entered_n(self.HOLD[a], ck, 1)
                breqs = self.ask(b, ck, tile, not shield)
                out["b_asked"] = breqs is not None
                reqs += breqs or []
                if prune_at == "held":
                    self.prune_now(out)
                await asyncio.sleep(0.02)
                if b_first:                 # B's writer (if it got one) goes now, A still inside its write
                    h.go(*h.ALL, keep=(wa,))
                    await asyncio.sleep(0.04)
                h.open(wa)
                await asyncio.sleep(0.02)
                h.open_all()
                for r in reqs:
                    await asyncio.wait_for(asyncio.shield(r), WAIT_S)
                    self.assertFalse(r.cancelled())
                await h.until(lambda: not s.delete_queue and not s._deleting and not s.far_owner
                              and not s.far_deleting and not s.retex_busy, "the slot idle")
                await asyncio.sleep(0.01)   # (waiters asked again on the next turn)
                await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle again")
                if prune_at == "idle":
                    self.prune_now(out)
                    self.assertTrue(out["pruned"], "an idle anchor not pruned")
                    # the pruned anchor asked for by every writer family: no writer may start (O5)
                    with self.assertRaises(farowner.AnchorGone):
                        await asyncio.wait_for(s.tile(h.anchor, tile, shield=shield), WAIT_S)
                    s.maybe_restore(h.conn, h.anchor)
                    s.retex_todo.add(ck)
                    s._retex_pump()
                    self.assertIsNone(farowner.admit(s, ck, "build"))
                    await asyncio.sleep(0.02)
                await h.until(lambda: not s.delete_queue and not s._deleting, "prune's deletes done")
            self.assertEqual((s.far_owner, s.far_deleting, s.far_waiters, s.tile_inflight, s.restoring, s.renewing),
                             ({}, {}, {}, {}, set(), set()), "lease table leaked")
            if out.get("pruned"):
                self.assertEqual([k for k in s.tiles if k[0] == 1], [], "O5: an orphan record of the pruned anchor")
                self.assertEqual(sum(1 for k, _, _ in h.entered if k != "delete"), out["writers_at_prune"],
                                 f"O5: a writer of the pruned anchor's slot started after prune: {h.entered}")
            info = s.tiles.get(ck)
            if info is not None:
                for p in h.files_of(ck, info):
                    self.assertTrue(os.path.exists(p), f"I3: {os.path.basename(p)} of the cached record missing")

        asyncio.run(run())
        self.assertEqual(h.violations, [])
        out["pruned"] = out.get("pruned")
        return out

    def test_restamp_keeps_a_stale_mark_and_its_rerender(self):
        """A record marked stale while its renewal restamps it (best photos, a region's correction, snow): the re-render
        request passed over meanwhile (the slot busy) is asked again once the renewal's lease goes (adversarial pass)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 1, 2)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            req = s.renew_slot(ck, info, h.anchor, tile)
            w = await h.entered_n("reslot", ck, 1)
            info.stale = True
            s.retex_request(ck)
            await asyncio.sleep(0.01)
            self.assertEqual(s.retex_busy, 0)           # (passed over: the renewal holds the slot)
            h.open(w)
            await asyncio.wait_for(req, WAIT_S)
            await h.entered_n("build", ck, 1)           # the re-render, asked again
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle")
            self.assertFalse(s.tiles[ck].stale)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    @staticmethod
    def copy_first_reslot(h):
        """The restamp's worker copy taken first, then a gated window before the loop publishes it (production:
        write_renewal's replace() on the tile worker; the loop runs reports until the future's result is read)."""
        def reslot(ck_, info_):
            copy = dataclasses.replace(info_, material="bngEarthFar_new", shape="slot_new.cdae")
            wid, gate = h._enter("reslot", ck_)
            try:
                h.wait(gate, "reslot")
                return copy
            finally:
                h._leave(ck_, wid)
        h.s._write_reslot = reslot

    def test_s3_r16_adv_a_changing_report_during_the_restamp_rerenders_once(self):
        """Own adversarial pass (S3): the region reported CHANGED while the restamp runs (the live record turns stale,
        its re-render passed over: the slot busy). The published record is stale without R, nothing waits for R, and
        exactly one re-render follows the lease's release (bounded: the slot then idle, not stale)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 2, 3)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        R = (913, 1600)
        s.colormatch = SimpleNamespace(status=lambda r: True)
        self.copy_first_reslot(h)

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            info.cm_pending = frozenset({R})
            s.cm_waiting = {R: {ck}}
            req = s.renew_slot(ck, info, h.anchor, tile)
            w = await h.entered_n("reslot", ck, 1)
            s._cm_ready(R, True)
            await asyncio.sleep(0.01)
            self.assertEqual(s.retex_busy, 0)           # (passed over: the renewal holds the slot)
            h.open(w)
            out = await asyncio.wait_for(req, WAIT_S)
            self.assertEqual((out.material, out.cm_pending), ("bngEarthFar_new", frozenset()))
            self.assertNotIn(R, s.cm_waiting)
            await h.entered_n("build", ck, 1)           # the re-render, asked again once
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle")
            await asyncio.sleep(0.05)
            self.assertEqual(sum(1 for k, c, _ in h.entered if k == "build" and c == ck), 1)
            self.assertFalse(s.tiles[ck].stale)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_s3_r16_restamp_carries_every_field_the_loop_changed_meanwhile(self):
        """Codex r259u S3 (invariant: a restamped record carries every field the old record has at publication, only
        the material and its shape written by the restamp). The worker's copy is taken before a region's report
        settles the live record's wait (cm_pending less R, the waiter dropped); finish_renewal published the older
        copy, still waiting for R that no report will name again. Every TileInfo field: the loop changes the live
        record while the restamp runs (R settled through _cm_ready, the rest set in place), and the published record
        holds each live value, material and shape the restamp's. Bounded: no re-render starts (nothing went stale)."""
        import numpy as np
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 1, 3)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        R, R2 = (911, 1600), (912, 1600)
        s.colormatch = SimpleNamespace(status=lambda r: None if r == R2 else True)

        self.copy_first_reslot(h)

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            info.cm_pending = frozenset({R, R2})
            s.cm_waiting = {R: {ck}, R2: {ck}}
            req = s.renew_slot(ck, info, h.anchor, tile)
            w = await h.entered_n("reslot", ck, 1)
            s._cm_ready(R, False)                       # (settled: R reported, unchanged)
            # every other field changed in place by the loop (a sentinel per field; grid an array of its own)
            skip = {"material", "shape", "cm_pending", "stale", "tile"}
            for n, f in enumerate(dataclasses.fields(earthd.TileInfo)):
                if f.name in skip:
                    continue
                old = getattr(info, f.name)
                new = (np.zeros(2, np.float32) if f.name == "grid" else frozenset({f"src{n}"}) if f.name == "credits"
                       else (n, n) if f.name == "frame" else [n, n, n] if f.name == "pos"
                       else f"v{n}" if isinstance(old, str) or old is None else type(old)(n + 7))
                setattr(info, f.name, new)
            live = dataclasses.replace(info)
            h.open(w)
            await asyncio.wait_for(req, WAIT_S)
            out = s.tiles[ck]
            for f in dataclasses.fields(earthd.TileInfo):
                if f.name in ("material", "shape"):
                    continue
                self.assertIs(getattr(out, f.name), getattr(live, f.name), f.name)
            self.assertEqual((out.material, out.shape), ("bngEarthFar_new", "slot_new.cdae"))
            self.assertEqual(out.cm_pending, frozenset({R2}))
            self.assertEqual(s.cm_waiting, {R2: {ck}})
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle")
            self.assertEqual([e for e in h.entered if e[0] in ("build", "retex")], [])    # (no re-render: bounded)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_every_writer_pair_in_every_order(self):
        asked = {}
        for i, (a, b, b_first) in enumerate(itertools.product(self.KINDS, self.KINDS, (False, True))):
            with self.subTest(a=a, b=b, b_first=b_first):
                if self.h is not None:
                    self.h.close()
                    self.h = None
                asked[a, b] = self.schedule(a, b, b_first, random.Random(i))["b_asked"]
        skipped = sorted(k for k, v in asked.items() if not v)
        # B not asked: a cached record's writer while A's write keeps nothing cached (a build, a restore, a rebuild:
        # it dropped the record, an eviction), and an eviction of a slot in use (a writer holds it)
        expect = sorted((a, b) for a in self.KINDS for b in self.KINDS
                        if (b in self.CACHED and a in ("build", "restore", "rebuild", "evict"))
                        or (b == "evict" and a not in ("build", "restore", "rebuild", "evict")))
        self.assertEqual(skipped, expect)

    # the pairs whose B waits for A (after(): A a restore or a running delete) and is asked again by a drain()
    DRAINS = {("restore", "build"), ("evict", "build")}

    def test_deferred_requests_across_prune_at_every_point(self):
        """O5 (Codex r259 #2) over the deferred path: every writer pair in both orders with Server.prune of the slot's
        anchor while A holds it and once all is idle; the pairs with a waiting request (pinned: DRAINS) also with prune
        between the wake and its drain() and just after the drain, restore hit and miss. Never pruned while a lease,
        a dispatched delete or a waiter of the anchor exists; no writer starts and no record is published for it after
        it went; every request resolves without AnchorGone."""
        drained, pruned = set(), {}
        runs = [(a, b, f, p, None) for a, b, f in itertools.product(self.KINDS, self.KINDS, (False, True))
                for p in ("held", "idle")]
        runs += [(a, b, f, p, hit) for a, b in sorted(self.DRAINS) for f in (False, True)
                 for p in ("woken", "drained") for hit in (False, True)]
        for i, (a, b, b_first, prune_at, hit) in enumerate(runs):
            with self.subTest(a=a, b=b, b_first=b_first, prune_at=prune_at, hit=hit):
                if self.h is not None:
                    self.h.close()
                    self.h = None
                out = self.schedule(a, b, b_first, random.Random(1000 + i), prune_at, hit)
                if out["drained"] and prune_at in ("held", "idle"):
                    drained.add((a, b))
                if prune_at in ("woken", "drained"):
                    self.assertTrue(out["drained"], "no drain: the deferred point not reached")
                pruned[a, b, b_first, prune_at, hit] = out["pruned"]
        self.assertEqual(drained, self.DRAINS)
        # while A holds the slot its anchor is never pruned; idle, always; at the wake (the waiter still registered)
        # never; just after the drain only when the waiter was served by the restored record (no writer left)
        for (a, b, b_first, prune_at, hit), got in sorted(pruned.items(), key=str):
            want = {"held": False, "idle": True, "woken": False}.get(prune_at)
            if prune_at == "drained":
                want = a == "restore" and hit
            self.assertEqual(got, want, (a, b, b_first, prune_at, hit))


class ExitsAndIntent(unittest.TestCase):
    """P3 every exit releases and wakes (restore publication that raises, submissions to a shut pool), prune keeping a
    busy anchor's retry, O6 dirty intent (an input changed while a writer holds the slot: asked again after it) and P4
    (collect sends only a published record). Codex r259 #2 (sibling), #3, #4, #5."""
    harness = WholeInvariant.harness
    cache = WholeInvariant.cache

    def setUp(self):
        fast.require_far_lease("far owner tests")
        self.h = None

    def tearDown(self):
        if self.h is not None:
            self.h.close()

    # --- P3: restore_publish that raises ------------------------------------------------------------------------
    def publish_failing(self, before):
        """A restore chunk of two slots whose first slot's publication raises (after its release and publish, or
        before it released): every other slot still handled, the streamers woken, the first error raised, and the
        request waiting for the failed slot served (by the published record, or by a build at once: the failed slot's
        lease is released by restore_publish itself, Codex r259b #4: it used to stay held until restore_finished, so
        the waiter sat behind the batch's later chunks; the batch end then has nothing left to release)."""
        h = self.h = Harness(self)
        s = h.s
        t1, t2 = ff.Tile(1, 0, 0), ff.Tile(1, 1, 0)
        ck1, ck2 = s.far_ck(1, t1.key), s.far_ck(1, t2.key)
        conn = h.connect()
        h.go("build")
        real = s._tile_done

        def tile_done(ck, fut, lease):
            fails = ck == ck1 and lease.kind == "restore"       # (the waiter's later build publishes normally)
            if fails and before:
                raise RuntimeError("publish failed")
            real(ck, fut, lease)
            if fails:
                raise RuntimeError("publish failed")
        s._tile_done = tile_done

        async def run():
            s.loop = loop = asyncio.get_running_loop()
            leases = {ck: farowner.admit(s, ck, "restore") for ck in (ck1, ck2)}
            waiter = s.tile(h.anchor, t1)               # (waits for the restore: after())
            self.assertEqual(list(s.far_waiters), [ck1])
            infos = {ck1: h.info(ck1, t1, 101), ck2: h.info(ck2, t2, 102)}
            conn.wake.clear()
            with self.assertRaisesRegex(RuntimeError, "publish failed"):
                fast._ef.restore_publish(s, [ck1, ck2], infos, leases)
            self.assertTrue(conn.wake.is_set(), "a publication that raised left the streamers asleep")
            self.assertIs(s.tiles.get(ck2), infos[ck2], "the slot after the failed one not published")
            self.assertNotIn(ck2, s.far_owner)
            self.assertEqual(s.far_owner, {}, "a slot whose publication raised held its lease past the chunk")
            got = await asyncio.wait_for(waiter, WAIT_S)       # (no batch end yet: later chunks may be slow)
            if before:
                done = loop.create_future()
                done.set_result(None)
                fast._ef.restore_finished(s, leases, done, earthd.log)  # (nothing of its own left: no-op)
                self.assertNotEqual(getattr(s.far_owner.get(ck1), "kind", None), "restore")
            if before:
                self.assertEqual([(k, c) for k, c, _ in h.entered], [("build", ck1)])
                self.assertIs(s.tiles[ck1], got)
            else:
                self.assertIs(got, infos[ck1])
                self.assertEqual(h.entered, [])
            await h.until(lambda: not s.far_owner and not s.far_waiters and not s.far_draining, "the table empty")
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_publication_raising_after_release_wakes_and_serves(self):
        self.publish_failing(before=False)

    def test_publication_raising_before_release_is_released_at_once(self):
        self.publish_failing(before=True)

    # --- P3: submissions to a shut pool -------------------------------------------------------------------------
    def test_restore_submission_failure_falls_through_to_builds(self):
        """The restore refused (a shut pool): its slots go to the ordinary build, whose record is published. Both
        schedules of the build: still running when Server.tile returns (the pool's thread), or done before it returns
        (inline: the future already done, its _tile_done only scheduled; Python 3.14's wrap_future hands back a done
        future for a finished build, 3.12's a pending one completed a turn later, so the inline fixture's wrap_future
        returns it done on every interpreter, Codex r265t)."""
        real_wrap = asyncio.wrap_future

        def wrap_done(cf, *, loop=None):
            """asyncio.wrap_future, but a finished concurrent future comes back as an asyncio future already done."""
            if not cf.done():
                return real_wrap(cf, loop=loop)
            f = loop.create_future()
            if cf.exception() is not None:
                f.set_exception(cf.exception())
            else:
                f.set_result(cf.result())
            return f
        for build in ("thread", "inline"):
            with self.subTest(build=build):
                if self.h is not None:
                    self.h.close()
                h = self.h = Harness(self)
                s = h.s
                tiles = [ff.Tile(1, i, 0) for i in range(3)]
                conn = h.connect(queue=tiles)
                s.restore_pool.shutdown(wait=True)
                if build == "inline":
                    h.go("build")       # (the build runs inside submit: done before Server.tile returns)
                    real, s.tile_pool = s.tile_pool, SimpleNamespace(submit=lambda fn, *a, **k: fn(*a, **k))
                    real.shutdown(wait=True)
                    s.tile_pool.shutdown = lambda wait=True: None

                async def run():
                    s.loop = asyncio.get_running_loop()
                    with self.assertLogs(earthd.log, "WARNING") as logs:
                        s.maybe_restore(conn, h.anchor)         # (no raise into Connection._stream)
                    self.assertIn("far restore not started", logs.output[0])
                    self.assertEqual((s.far_owner, s.restoring, s.restore_tried, s.tile_inflight),
                                     ({}, set(), set(), {}))
                    req = s.tile(h.anchor, tiles[0])                # the ordinary build goes on
                    ck0 = s.far_ck(1, tiles[0].key)
                    if build == "thread":
                        # (its gate held until Server.tile returned: the build still running, a pending future whose
                        # _tile_done is registered before the awaiter's wakeup; "inline" pins the future already done)
                        self.assertFalse(req.done(), "the threaded build finished before Server.tile returned")
                        h.open(await h.entered_n("build", ck0, 1))
                    else:
                        self.assertTrue(req.done(), "the inline build not done when Server.tile returned")
                    info = await asyncio.wait_for(req, WAIT_S)
                    if build == "inline":       # (the publication gap itself: done, not cached yet)
                        self.assertNotIn(ck0, s.tiles, "the inline build's record published in the same turn")
                    # (one loop turn: a future already done when Server.tile returned it is awaited without yielding,
                    # and its publication (_tile_done, a done callback) runs on the next turn; production's readers
                    # take a done future whose record is not cached yet as not sent: test_collect_sends_only_...)
                    await asyncio.sleep(0)
                    self.assertEqual(s.far_owner, {})
                    self.assertIs(s.tiles[ck0], info)
                # (farowner.dispatch's wrap_future: the inline fixture's, or the interpreter's own)
                with mock.patch.object(asyncio, "wrap_future", wrap_done if build == "inline" else real_wrap):
                    asyncio.run(run())
                self.assertEqual(h.violations, [])

    def test_renewal_submission_failure_releases_its_lease(self):
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 2, 0)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            s.tile_pool.shutdown(wait=True)
            with mock.patch.object(earthd, "RENEW_REFUSED_S", 0.05), self.assertLogs(earthd.log, "WARNING"):
                req = s.renew_slot(ck, info, h.anchor, tile)
                self.assertEqual(s.far_owner[ck].kind, "renew")
                await asyncio.sleep(0.01)
                # (released at once; the renewal waits RENEW_REFUSED_S, then resolves to the cached record: collect
                # renews again, the RENEW_REFUSED_MAX-th refusal fails: RefusalRearm S1)
                self.assertEqual((s.far_owner, s.renewing, s.tile_inflight), ({}, set(), {}))
                self.assertFalse(req.done())
                self.assertIs(await asyncio.wait_for(req, WAIT_S), info)
            self.assertIsNotNone(farowner.admit(s, ck, "build"))    # (the slot free again: a later request writes)
        asyncio.run(run())
        self.assertEqual(h.entered, [])

    # --- prune: a busy anchor's retry kept (the repaint dict no longer overwrites it) ---------------------------
    def test_prune_retries_a_busy_anchor_after_pruning_a_free_one(self):
        """Anchor 1 held (a lease, a dispatched delete or a waiting request of one of its slots), anchor 2 free: prune
        forgets 2 and schedules itself again for 1 (the `retry` flag was overwritten by the repaint dict, {} here,
        and the busy anchor was never revisited: Codex r259 #2 sibling)."""
        for holder in ("lease", "delete", "waiter"):
            with self.subTest(holder=holder):
                if self.h is not None:
                    self.h.close()
                h = self.h = Harness(self)
                s = h.s
                s.anchors[2] = SimpleNamespace(id=2, lat=0.0, lon=0.0)
                s.repaint_retry = {}
                ck = (1, ff.Tile(1, 0, 0).key)

                async def run():
                    s.loop = asyncio.get_running_loop()
                    if holder == "lease":
                        farowner.admit(s, ck, "build")
                    elif holder == "delete":
                        farowner.deleting(s, ck)
                    else:
                        s.far_waiters[ck] = [lambda: None]
                    with mock.patch.object(s, "_prune_again") as again:
                        s.prune(3)
                    again.assert_called_once_with(3)
                    self.assertEqual(sorted(s.anchors), [1])
                asyncio.run(run())

    # --- O6: dirty intent -------------------------------------------------------------------------------------
    def test_best_photos_during_a_rerender_ask_again(self):
        """The best photos arrive (far_lazy_done) while a re-render (the live pump's, or Server.tile's of a stale
        record) holds the slot: the record is already stale, the request marks the lease, and a second re-render runs
        after the first's release, which installed a fresh record rendered from the old photos."""
        for kind in ("retex", "rerender"):
            with self.subTest(kind=kind):
                if self.h is not None:
                    self.h.close()
                h = self.harness()
                s = h.s
                tile = ff.Tile(1, 2, 1)
                ck = h.ck = s.far_ck(1, tile.key)
                h.connect(shown=[ck])

                async def run():
                    s.loop = asyncio.get_running_loop()
                    info = self.cache(ck, tile)
                    info.stale = True
                    req = None
                    if kind == "retex":
                        s.retex_request(ck)
                    else:
                        req = s.tile(h.anchor, tile)
                    w = await h.entered_n("build", ck, 1)
                    lease = s.far_owner[ck]
                    self.assertEqual((lease.kind, lease.dirty), ("retex" if kind == "retex" else "build", False))
                    s.far_lazy_done(ck)
                    self.assertTrue(lease.dirty, "a request during the re-render lost (the record was stale)")
                    h.open(w)
                    if req is not None:
                        await asyncio.wait_for(req, WAIT_S)
                    await h.entered_n("build", ck, 2)   # asked again after the release
                    h.open_all()
                    await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle")
                    self.assertFalse(s.tiles[ck].stale)
                asyncio.run(run())
                self.assertEqual(h.violations, [])

    def test_far_stale_asks_again_only_when_a_writer_holds_the_slot(self):
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 3, 1)
        ck = s.far_ck(1, tile.key)
        info = self.cache(ck, tile)
        self.assertTrue(s.far_stale(ck, info, pump=False))             # fresh: marked and asked
        self.assertEqual((info.stale, s.retex_todo), (True, {ck}))
        s.retex_todo.clear()
        self.assertFalse(s.far_stale(ck, info, pump=False))            # stale, unowned: its request stands
        self.assertEqual(s.retex_todo, set())
        lease = farowner.admit(s, ck, "build")
        self.assertFalse(s.far_stale(ck, info, pump=False))            # stale, owned: asked again, the lease marked
        self.assertEqual((s.retex_todo, lease.dirty), ({ck}, True))
        farowner.release(s, lease)

    def test_new_input_kept_without_a_record_and_past_the_repeat_cap(self):
        """Codex r259b #3: an input change (best photos in) is kept (a) on the writer's lease when no record is cached
        (a renewal's rebuild popped it, a first build has none) and asked for the record the writer then publishes, and
        (b) for a record stale already whose request was dropped (RETEX_REPEAT cap reached, nobody showed it then): asked
        again with the count started over. The periodic checks (far_stale without event) keep the dedupe."""
        h = self.h = Harness(self)
        s = h.s
        s.loop = None                       # (_retex_pump idle: retex_todo shows what was asked)
        tile = ff.Tile(1, 4, 0)
        ck = s.far_ck(1, tile.key)
        # (a) a writer, no record
        lease = farowner.admit(s, ck, "renew")
        s.far_lazy_done(ck)
        self.assertTrue(lease.dirty, "the input change was dropped: no record cached")
        self.assertNotIn(ck, s.retex_todo)
        info = s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, 1, 0.0, "m", s.texture_name(*ck),
                                             1, tile=tile)
        info.retex_repeat = earthd.RETEX_REPEAT          # (the rebuild's record came back stale at once, capped)
        self.assertTrue(farowner.release(s, lease))
        s._far_redo(lease)
        self.assertTrue(info.stale)
        self.assertEqual(info.retex_repeat, 0, "the cap would drop the asked re-render")
        self.assertIn(ck, s.retex_todo)
        # (b) stale, capped, its request dropped, no writer: a new input asks again
        s.retex_todo.clear()
        info.retex_repeat = earthd.RETEX_REPEAT
        self.assertFalse(s.far_stale(ck, info, pump=False))      # (a periodic check: the dedupe stands)
        self.assertNotIn(ck, s.retex_todo)
        self.assertEqual(info.retex_repeat, earthd.RETEX_REPEAT)
        s.far_lazy_done(ck)
        self.assertIn(ck, s.retex_todo, "a new input on a stale record was deduplicated away")
        self.assertEqual(info.retex_repeat, 0)
        # no writer, no record: nothing to keep (the next build reads the new input)
        s.tiles.pop(ck)
        s.retex_todo.clear()
        s.far_lazy_done(ck)
        self.assertEqual((s.retex_todo, s.far_owner), (set(), {}))

    def test_stale_mark_after_the_restamp_copy_rerenders(self):
        """The record marked stale (and its re-render asked) AFTER the renewal's worker copied it: the restamped record
        installed fresh is still re-rendered once the renewal's lease goes (Codex r259 tests: the earlier test marked
        stale before the copy)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 1, 3)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        copied, gate = threading.Event(), threading.Event()

        def reslot(ck_, info_):
            out = dataclasses.replace(info_, material=s.matslots.take(ck_))     # (the copy reads stale False)
            copied.set()
            h.wait(gate, "reslot")
            h._write(ck_, 999)
            return out
        s._write_reslot = reslot

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            req = s.renew_slot(ck, info, h.anchor, tile)
            await h.until(copied.is_set, "the worker's copy")
            s.far_lazy_done(ck)
            self.assertTrue(info.stale)
            await asyncio.sleep(0.01)
            self.assertEqual(s.retex_busy, 0)           # (passed over: the renewal holds the slot)
            gate.set()
            await asyncio.wait_for(req, WAIT_S)
            await h.entered_n("build", ck, 1)           # the re-render, asked again after the release
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the slot idle")
            self.assertFalse(s.tiles[ck].stale)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_pick_passing_over_a_busy_slot_marks_writers_without_a_new_texture(self):
        """_retex_pick drops a request for a busy slot; a renewal or a restore writes no new texture, so its lease is
        marked (asked again after it); a build or re-render renders from inputs read after the request, unmarked."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 0, 2)
        ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        info = self.cache(ck, tile)
        info.stale = True
        for kind in ("renew", "restore", "build", "retex"):
            with self.subTest(kind=kind):
                lease = farowner.admit(s, ck, kind)
                s.retex_todo.add(ck)
                self.assertIsNone(s._retex_pick())
                self.assertEqual((lease.dirty, s.retex_todo), (kind in ("renew", "restore"), set()))
                farowner.release(s, lease)

    # --- P4: collect sends only a published record -------------------------------------------------------------
    def test_collect_sends_only_a_published_record(self):
        """A done build future whose record is not in the tile cache (not published, evicted, pruned) is not sent and
        not failed: the tile stays desired and is picked again (restore_wait). Native collect used to fall back to the
        future's own result (Codex r259 #5)."""
        far = earthd.msgs.FarState(earthd._far_cfg())
        t = ff.tile_of("0_1_2")
        far.set_desired({t.key: t})
        done = concurrent.futures.Future()
        done.set_result(SimpleNamespace(material=None, stale=False, texture="t.dds", shape=None))
        far.set_inflight({(1, t.key): (done, t)})
        sent = []
        conn = SimpleNamespace(send=sent.append, tex_short=lambda info, tile: False)
        server = SimpleNamespace(tiles={}, matslots=SimpleNamespace(owns=lambda ck, m: True), renewing=set(),
                                 anchors={1: SimpleNamespace(id=1)}, degraded=set(), imagery_down=lambda: False,
                                 retex_request=lambda ck: None,
                                 renew_slot=lambda *a: self.fail("renewal of an unpublished record"))
        far.collect(conn, server, 1, False, "vfs", True)
        self.assertEqual((sent, far.sent, far.inflight), ([], {}, {}))
        self.assertIs(far.next_tile(1, True, 0, set()), t)


class LeaseInterface(unittest.TestCase):
    """N1 (Codex r259 #1): the Python and the native module agree on the far slot lease interface by a NAMED constant
    (FAR_LEASE_ABI), checked at the server's start and at every lease site in Python, and by the native entries that
    call the lease callbacks (Server.FAR_LEASE_ABI) before they change anything: a mixed install fails with a named
    message, never halfway through a lease."""
    ENTRIES = ("restore_batches", "restore_publish", "restore_finished", "start_renewal", "reclaim_server")
    NATIVE_ONLY = ("reserve_restore", "pvs_reveal")     # (native methods of FarState, reached from Python's own sites)

    def test_numbers_and_names_agree(self):
        # (at least 696, not exactly: a later branch renumbers on top at merge, roadgen to 697; adversarial pass)
        self.assertGreaterEqual(fast.MIN_VERSION, 698)    # the floor stays above 697 (the roads' number, refused); 699: roadtone's 10-column tone rows (tq340)
        self.assertGreaterEqual(fast.MIN_VERSION, 696)
        self.assertGreaterEqual(fast._ef.VERSION, fast.MIN_VERSION)
        self.assertEqual((fast.FAR_LEASE_ABI, farowner.FAR_LEASE_ABI, earthd.Server.FAR_LEASE_ABI,
                          fast._ef.FAR_LEASE_ABI), (1, 1, 1, 1))
        import re
        with open(os.path.join(os.path.dirname(fast.__file__), "..", "native", "earthfast", "src", "lib.rs")) as f:
            found = re.findall(r'm\.add\("VERSION", (\d+)\)', f.read())
        self.assertEqual(len(found), 1)
        self.assertGreaterEqual(int(found[0]), fast.MIN_VERSION)

    def test_old_python_with_this_binary_gets_the_named_error_and_reserves_nothing(self):
        """dev's Python (no Server.FAR_LEASE_ABI, its old call shapes: restore_batches without 'publish',
        restore_publish without 'leases', restore_finished with a list of keys) with this module: every lease entry
        names the interface (RuntimeError) before it reads its arguments or calls back, and the restore path's first
        entry (FarState.reserve_restore) refuses before it reserves, so no key stays in `restoring` (before, the
        three restore entries failed on argument conversion, TypeError, and the reserved keys stayed: Codex-style
        finding of the r259 adversarial pass, fixed natively)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = earthd.Server(tmp.name, tmp.name)
        self.addCleanup(lambda: [p.shutdown(wait=True) for p in (srv.tile_pool, srv.hm_pool, srv.restore_pool)])
        calls = []
        old = SimpleNamespace(connections=[], tiles={}, restoring=set(), restore_tried=set(), tile_inflight={},
                              coarse_keys=set(), names_in_use=lambda: set(), map_on=lambda: False, pvs_on=True)
        for name in ("_far_release", "_far_admit", "_far_join", "_tile_done", "_renew_slot", "fin_name_len",
                     "_restored", "far_stale", "_retex_pump"):
            setattr(old, name, lambda *a, _n=name: calls.append(_n) or 1)
        done = concurrent.futures.Future()
        done.set_result(None)
        ef = fast._ef
        ck = (1, "k")
        far = earthd.msgs.FarState(earthd._far_cfg())
        conn = SimpleNamespace(active=1, first_ramp=None)
        anchor = SimpleNamespace(id=1, lat=0.0, lon=0.0)
        entries = {         # (dev's call shapes, earthd.py at 6de4fa08e)
            "reserve_restore": lambda: far.reserve_restore(conn, old, anchor, 1),
            "restore_batches": lambda: ef.restore_batches(old, anchor, [], None, {}, 1, 1),
            "restore_publish": lambda: ef.restore_publish(old, [ck], {ck: None}),
            "restore_finished": lambda: ef.restore_finished(old, [ck], done, earthd.log),
            "start_renewal": lambda: ef.start_renewal(old, ck, None, anchor, None),
            "reclaim_server": lambda: srv.matslots.reclaim_server(old),
            "pvs_reveal": lambda: far.pvs_reveal(conn, old),
        }
        self.assertEqual(sorted(entries), sorted(self.ENTRIES + self.NATIVE_ONLY))
        for name, call in entries.items():
            with self.subTest(entry=name):
                with self.assertRaisesRegex(RuntimeError, "far slot lease interface 1, the server's Python none"):
                    call()
                self.assertEqual(calls, [], "called back before the interface check")
                self.assertEqual((old.restoring, old.restore_tried), (set(), set()), "a key reserved")
                self.assertFalse(hasattr(conn, "_restore_q"), "reserve_restore acted before the check")

    def test_restore_entries_read_their_arguments_after_the_check(self):
        """With the interface, the restore entries still refuse a wrong call shape (TypeError, nothing called back):
        the arguments are only read later, not dropped."""
        calls = []
        s = SimpleNamespace(FAR_LEASE_ABI=1, connections=[], tiles={}, far_owner={})
        for name in ("_far_release", "_tile_done", "fin_name_len"):
            setattr(s, name, lambda *a, _n=name: calls.append(_n) or 0)
        done = concurrent.futures.Future()
        done.set_result(None)
        ef = fast._ef
        for name, call in (
                ("restore_batches", lambda: ef.restore_batches(s, None, [], None, {}, 1, 1)),
                ("restore_batches", lambda: ef.restore_batches(s, None, (), None, {}, 1, 1, print)),
                ("restore_publish", lambda: ef.restore_publish(s, [(1, "k")], {})),
                ("restore_publish", lambda: ef.restore_publish(s, [(1, "k")], [], {})),
                ("restore_finished", lambda: ef.restore_finished(s, [(1, "k")], done, earthd.log)),
                ("restore_finished", lambda: ef.restore_finished(s, {}, done))):
            with self.subTest(entry=name):
                with self.assertRaises(TypeError):
                    call()
                self.assertEqual(calls, [])
        ef.restore_batches(s, None, [], None, {}, 1, 1, print)      # (the right shape: it acts, fin_name_len 0)
        self.assertEqual(calls, ["fin_name_len"])

    def test_require_far_lease_wants_the_named_interface(self):
        def ef(**kw):
            kw.setdefault("SPECIES_ABI", 1)     # (species.rs' interface, checked by the same guard: tq1545 slice B)
            kw = {**{name: (lambda *_a: None) for name in fast.LATE_KERNELS}, **kw}      # (PR #1605)
            kw.setdefault("SNOWLOOK_ABI", 4)    # (snowlook.rs')
            return SimpleNamespace(road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2, **kw)
        m = fast.MIN_VERSION    # (698 after the friday merge's renumber: a 696 / 697 module is refused now)
        for module, ok in ((ef(VERSION=m, FAR_LEASE_ABI=1), True), (ef(VERSION=900, FAR_LEASE_ABI=1), True),
                           (ef(VERSION=m), False), (ef(VERSION=900), False),             # (a higher number alone)
                           (ef(VERSION=m, FAR_LEASE_ABI=2), False), (ef(VERSION=m - 1, FAR_LEASE_ABI=1), False),
                           (ef(VERSION=696, FAR_LEASE_ABI=1), m <= 696),
                           (ef(VERSION=m, FAR_LEASE_ABI=1, SPECIES_ABI=None), False),       # (702 without species)
                           (ef(VERSION=m, FAR_LEASE_ABI=1, foot_landing=None), False),      # (710 without landings)
                           (None, False)):
            with self.subTest(module=module), mock.patch.object(fast, "_ef", module):
                if ok:
                    fast.require_far_lease("test")
                else:
                    with self.assertRaisesRegex(fast.NativeMissing, "test"):
                        fast.require_far_lease("test")

    def test_native_entries_refuse_another_interface_before_acting(self):
        import concurrent.futures
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        srv = earthd.Server(tmp.name, tmp.name)
        self.addCleanup(lambda: [p.shutdown(wait=True) for p in (srv.tile_pool, srv.hm_pool, srv.restore_pool)])
        calls = []

        def stub(abi):
            s = SimpleNamespace(connections=[], tiles={}, far_owner={}, names_in_use=lambda: set())
            for name in ("_far_release", "_far_admit", "_far_join", "_tile_done", "_renew_slot", "fin_name_len"):
                setattr(s, name, lambda *a, _n=name: calls.append(_n) or 0)
            if abi is not None:
                s.FAR_LEASE_ABI = abi
            return s
        done = concurrent.futures.Future()
        done.set_result(None)
        ef = fast._ef
        entries = {
            "restore_batches": lambda s: ef.restore_batches(s, None, [], None, {}, 1, 1, print),
            "restore_publish": lambda s: ef.restore_publish(s, [(1, "k")], {}, {(1, "k"): "lease"}),
            "restore_finished": lambda s: ef.restore_finished(s, {(1, "k"): "lease"}, done, earthd.log),
            "start_renewal": lambda s: ef.start_renewal(s, (1, "k"), None, None, None),
            "reclaim_server": lambda s: srv.matslots.reclaim_server(s),
            "reserve_restore": lambda s: far.reserve_restore(conn, s, SimpleNamespace(id=1), 1),
            "pvs_reveal": lambda s: far.pvs_reveal(conn, s),
        }
        far = earthd.msgs.FarState(earthd._far_cfg())
        conn = SimpleNamespace(active=1, first_ramp=None)
        self.assertEqual(sorted(entries), sorted(self.ENTRIES + self.NATIVE_ONLY))
        for abi in (None, 0, 2):
            for name, call in entries.items():
                with self.subTest(entry=name, abi=abi):
                    with self.assertRaisesRegex(RuntimeError, "far slot lease interface"):
                        call(stub(abi))
                    self.assertEqual(calls, [], "acted before the interface check")
        entries["restore_finished"](stub(1))           # (the same call with the interface: it acts)
        self.assertEqual(calls, ["_far_release"])

    def test_every_lease_site_checks_the_interface(self):
        """Every Server method that calls a native lease entry checks require_far_lease first, and so does the
        server.s start (run): an old binary stops there, not in the middle of a drive. _restored is bound only by
        restore_far (checked there), reclaim_names reaches reclaim_server only after the start's check."""
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(earthd))
        exempt = {"_restored", "reclaim_names"}
        sites = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                if names & set(self.ENTRIES) and node.name not in exempt:
                    sites[node.name] = "require_far_lease" in names
        self.assertEqual(sorted(sites), ["maybe_restore", "renew_slot", "restore_far"])
        self.assertEqual([k for k, ok in sites.items() if not ok], [])
        main = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
        self.assertTrue(any(isinstance(n, ast.Attribute) and n.attr == "require_far_lease" for n in ast.walk(main[0])))
        h = Harness(self)
        self.addCleanup(h.close)
        s = h.s
        conn = h.connect(queue=[ff.Tile(1, 0, 0)])
        tile = ff.Tile(1, 1, 1)
        ck = s.far_ck(1, tile.key)
        info = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, 0, 0.0, "m", s.texture_name(*ck), 1, tile=tile)

        def gone(what):
            raise fast.NativeMissing(what)
        with mock.patch.object(fast, "require_far_lease", gone):
            for call in (lambda: s.maybe_restore(conn, h.anchor), lambda: s.restore_far(h.anchor, [], None, {}),
                         lambda: s.renew_slot(ck, info, h.anchor, tile)):
                with self.assertRaises(fast.NativeMissing):
                    call()
        self.assertEqual((s.far_owner, s.restore_tried, s.restoring), ({}, set(), set()))

    def test_mixed_install_stream_error_is_logged_and_told(self):
        """Codex r259b #2: a forced mixed install (dev's committed binary: VERSION 681, no FAR_LEASE_ABI) under this
        Python. main() refuses to start; a server started without that check met NativeMissing at the stream's first
        maybe_restore, and the streamer task's error was only gathered (return_exceptions) at the disconnect: the far
        field stopped with nothing in the log. Now Connection.stream logs it at ERROR and tells the game (status)."""
        h = Harness(self)
        self.addCleanup(h.close)
        s = h.s
        told = []
        conn = SimpleNamespace(peer="test-peer", status=told.append, far=SimpleNamespace(cancel=lambda: None))

        async def stream_body():
            s.maybe_restore(conn, h.anchor)         # (Connection._stream's first call into the lease code)
        conn._stream = stream_body
        dev_binary = SimpleNamespace(VERSION=681)   # (dev's earthfast.abi3.so: no FAR_LEASE_ABI)
        with mock.patch.object(fast, "_ef", dev_binary), self.assertLogs(earthd.log, "ERROR") as logs:
            with self.assertRaises(fast.NativeMissing):
                asyncio.run(earthd.Connection.stream(conn))
        self.assertTrue(any("far tile stream stopped" in line and "NativeMissing" in line for line in logs.output),
                        logs.output)
        self.assertEqual(len(told), 1)
        self.assertIn("far tiles stopped", told[0])
        self.assertEqual(s.far_owner, {})

    def test_mixed_install_startup_refusal_is_first_logged_and_exact(self):
        """Codex r259p B1 (round 15): a mixed install (Python and native module from different sources) never serves:
        earthd.run refuses BEFORE any startup work (the cache-dir check, the CDN / network lookups that follow), with
        ONE ERROR line that names both sides (the loaded module's version and lease interface, the ones this Python
        needs), the exact rebuild command and the loaded file. The launcher shows that line as "Last error" cut at
        400 characters (launcher.server_start_diagnostic), so the versions and the command come first. Every pairing:
        dev's committed binary (681, no FAR_LEASE_ABI), a new-enough number with another interface, no module."""
        import logging

        class ReachedWork(BaseException):
            pass

        def work(*_a, **_k):
            raise ReachedWork()
        path = "/x/server/earthfast.abi3.so"
        cases = [(SimpleNamespace(VERSION=681, __file__=path), ("681", str(fast.MIN_VERSION), "interface none")),
                 (SimpleNamespace(VERSION=fast.MIN_VERSION, FAR_LEASE_ABI=2, __file__=path),
                  (str(fast.MIN_VERSION), "interface 2")),
                 (None, ("none was loaded",))]
        for ef, facts in cases:
            with self.subTest(ef=ef), mock.patch.object(fast, "_ef", ef), \
                    mock.patch.object(earthd, "_app_modules", work), self.assertLogs(earthd.log, "ERROR") as logs:
                with self.assertRaises(SystemExit):
                    earthd.run(None, SimpleNamespace(cache_dir="/nonexistent"))
            errors = [r for r in logs.records if r.levelno >= logging.ERROR]
            self.assertEqual(len(errors), 1, logs.output)
            line = errors[0].getMessage()
            self.assertIn("startup refused", line)
            for fact in facts + ("python3 tools/build_native.py",):
                self.assertIn(fact, line[:400], line)
            if ef is not None:
                self.assertIn(path, line)


class TerminalCleanup(unittest.TestCase):
    """Codex r259b #4, the native exits (earthfast restore.rs, renewal.rs, farstate.rs): a batch end whose log or one
    release raises still releases every lease and wakes; one connection whose wake fails does not keep the others
    asleep; a renewal started with no running loop admits nothing; a build's error for a slot no longer wanted (a pruned
    anchor's AnchorGone after a rebase) is dropped before it can mark the key failed under the active anchor."""

    class Wake:
        def __init__(self, fails=False):
            self.fails, self.n = fails, 0

        def set(self):
            if self.fails:
                raise RuntimeError("wake gone")
            self.n += 1

    def setUp(self):
        fast.require_far_lease("far owner tests")
        h = self.h = Harness(self)
        self.addCleanup(h.close)
        self.s = h.s
        self.tiles = [ff.Tile(1, i, 0) for i in range(2)]
        self.cks = [self.s.far_ck(1, t.key) for t in self.tiles]

    def finished(self, log, connections=None, release=None):
        """restore_finished over two restore leases of a batch that failed: (its raise or None, far_owner after)."""
        s = self.s
        if connections is not None:
            s.connections = connections         # (a list: the failing connection is tried first)
        if release is not None:
            s._far_release = release
        leases = {ck: farowner.admit(s, ck, "restore") for ck in self.cks}
        done = concurrent.futures.Future()
        done.set_exception(OSError("disk gone"))
        try:
            fast._ef.restore_finished(s, leases, done, log)
        except Exception as e:
            return e, dict(s.far_owner)
        return None, dict(s.far_owner)

    def test_restore_finished_releases_and_wakes_before_a_log_that_raises(self):
        good = SimpleNamespace(wake=self.Wake())

        class Log:
            def warning(self, *a):
                raise ValueError("log handler broke")
        err, owner = self.finished(Log(), connections=[good])
        self.assertIsInstance(err, ValueError)          # (the log's error is still raised, after the cleanup)
        self.assertEqual(owner, {}, "the batch end's log raised before the leases were released")
        self.assertEqual(self.s.restoring, set())
        self.assertEqual(good.wake.n, 1, "the batch end's log raised before the streamers were woken")

    def test_restore_finished_releases_every_lease_when_one_release_raises(self):
        s = self.s
        good = SimpleNamespace(wake=self.Wake())
        real = s._far_release

        def release(lease):
            if lease.ck == self.cks[0]:
                raise RuntimeError("release broke")
            return real(lease)
        logged = []
        err, owner = self.finished(SimpleNamespace(warning=lambda *a: logged.append(a)), connections=[good],
                                   release=release)
        self.assertIsInstance(err, RuntimeError)
        self.assertEqual(list(owner), [self.cks[0]], "a release that raised stopped the later ones")
        self.assertEqual((good.wake.n, len(logged)), (1, 1), "woken and logged after a release raised")

    def test_wake_reaches_every_connection_even_if_one_fails(self):
        bad, good = SimpleNamespace(wake=self.Wake(fails=True)), SimpleNamespace(wake=self.Wake())
        logged = []
        err, owner = self.finished(SimpleNamespace(warning=lambda *a: logged.append(a)), connections=[bad, good])
        self.assertIsInstance(err, RuntimeError)
        self.assertEqual(owner, {})
        self.assertEqual(good.wake.n, 1, "the connection after a failing wake stayed asleep")
        self.assertEqual(len(logged), 1, "the batch's own error went unlogged after a failing wake")

    def test_start_renewal_with_no_running_loop_admits_nothing(self):
        """earthfast start_renewal outside the event loop raises (no running loop) with ck still free: admitted first
        (as before), the lease had no task to release it and the slot stayed owned for good."""
        s = self.s
        tile, ck = self.tiles[0], self.cks[0]
        info = s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, 0, 0.0, "m", s.texture_name(*ck),
                                             1, tile=tile)
        with self.assertRaisesRegex(RuntimeError, "no running event loop"):
            s.renew_slot(ck, info, self.h.anchor, tile)
        self.assertEqual((s.far_owner, s.renewing), ({}, set()), "a renewal with no loop left its lease behind")

    # --- collect: demand before a failed future -----------------------------------------------------------------
    def collect(self, aid, inflight, desired, sent=()):
        """FarState.collect over `inflight` ({ck: future}) with `desired` keys wanted under active anchor aid: (the
        state, its ERROR lines)."""
        s = self.s
        far = earthd.msgs.FarState(earthd._far_cfg())
        tiles = {t.key: t for t in self.tiles}
        far.set_desired({k: tiles[k] for k in desired})
        far.set_sent({k: tiles[k] for k in sent})
        far.set_inflight({ck: (fut, tiles[ck[1]]) for ck, fut in inflight.items()})
        conn = SimpleNamespace(send=lambda m: None, slot_holds={})
        with self.assertLogs(earthd.log, "ERROR") as logs:
            earthd.log.error("(marker)")
            far.collect(conn, s, aid, False, "", True)
        return far, [line for line in logs.output if "(marker)" not in line]

    def test_pruned_anchors_error_does_not_block_the_active_anchors_key(self):
        """The bug found in r259b #4's trace: a build asked under anchor 1, which a rebase to anchor 2 then pruned,
        answers AnchorGone (Server.tile for a dead anchor, the production future). Its key is wanted again under anchor
        2: the error marked the KEY failed and blocked() counted anchor 2's group holding it (the far field never whole,
        its swap held back). Dropped as superseded; the same error under the active anchor still marks the key."""
        s = self.s
        tile, key = self.tiles[0], self.tiles[0].key
        s.anchors[2] = SimpleNamespace(id=2, lat=0.0, lon=0.0)

        async def run():
            del s.anchors[1]                    # (pruned: its slots get no writer)
            fut = s.tile(self.h.anchor, tile)
            with self.assertRaises(farowner.AnchorGone):
                await fut
            far, errors = self.collect(2, {(1, key): fut}, desired=[key])
            self.assertEqual(far.failed, set(), "a pruned anchor's error marked the active anchor's key failed")
            self.assertEqual(errors, [])
            far, errors = self.collect(1, {(1, key): fut}, desired=[key])   # (control: the wanted slot's own error)
            self.assertEqual(far.failed, {key})
            self.assertEqual(len(errors), 1)
            self.assertIn("AnchorGone", errors[0])
        asyncio.run(run())

    def test_a_failed_rerender_with_a_cached_record_sends_the_record(self):
        """A live re-render that fails (joined by Server.tile on the stale record) while the slot's published record
        stays cached: that record is sent (far_tile) and the key is not failed; with no record cached it still is."""
        s = self.s
        tile, key, ck = self.tiles[0], self.tiles[0].key, self.cks[0]
        fut = concurrent.futures.Future()
        fut.set_exception(OSError("re-render failed"))
        s.tiles[ck] = earthd.TileInfo([0.0, 0.0, 0.0], 0.0, None, 0.0, None, 0, 0.0, None, s.texture_name(*ck), 1,
                                      tile=tile)
        sent = []
        far = earthd.msgs.FarState(earthd._far_cfg())
        far.set_desired({key: tile})
        far.set_inflight({ck: (fut, tile)})
        conn = SimpleNamespace(send=sent.append, slot_holds={}, tex_short=lambda info, t: False)
        with self.assertLogs(earthd.log, "WARNING") as logs:
            far.collect(conn, s, 1, False, "", True)
        self.assertEqual(far.failed, set(), "a failed re-render blocked a slot whose record is cached")
        self.assertTrue(far.is_sent(key))
        self.assertEqual([m.get("type") for m in sent], ["far_tile"])
        self.assertTrue(any("cached record sent" in line for line in logs.output), logs.output)
        s.tiles.pop(ck)
        far, errors = self.collect(1, {ck: fut}, desired=[key])
        self.assertEqual(far.failed, {key})
        self.assertEqual(len(errors), 1)

    def test_a_failed_build_of_a_key_sent_meanwhile_is_dropped(self):
        """Superseded another way: the key was sent already (another build of it delivered) or is no longer wanted;
        the stray build's error is dropped with its result (the file stays cached), never a blocked group."""
        key = self.tiles[0].key
        ck = self.cks[0]
        fut = concurrent.futures.Future()
        fut.set_exception(OSError("disk gone"))
        for desired, sent in (([key], [key]), ([], [])):
            far, errors = self.collect(1, {ck: fut}, desired=desired, sent=sent)
            self.assertEqual((far.failed, errors), (set(), []), (desired, sent))
            self.assertFalse(far.is_inflight(ck))


class AnchorCutoffs(unittest.TestCase):
    def test_prepare_retry_and_held_cutoff(self):
        s = earthd.Server.__new__(earthd.Server)
        s._prune_ready = {2, 4, 7, 8, 10, 11}
        s._prune_timer = None
        s.prune_recheck = 0.1
        s.held_anchors = lambda: {4, 9}
        s.anchors = {6: None, 10: None}
        s.connections = [SimpleNamespace(anchor_pins={1: 2})]
        called = []

        def blocked(cutoff):
            called.append((cutoff, s._prune_ready.copy()))
            s._prune_again(cutoff)

        s.prune = blocked
        with mock.patch.object(asyncio, "get_running_loop") as loop:
            s._prune_pass()
            self.assertEqual(called, [(4, {7, 8, 10, 11})])
            self.assertEqual(s._prune_ready, {4, 8, 10, 11})
            loop.return_value.call_later.assert_called_once_with(0.1, s._prune_pass)

    def _pass(self, ready, held, answers):
        """One _prune_pass with a stand-in kernel: (the steps in order, the native calls' arguments, _prune_ready)."""
        s = earthd.Server.__new__(earthd.Server)
        s._prune_ready, s._prune_timer, s.prune_recheck = set(ready), None, 0.1
        s.held_anchors = lambda: held
        s.anchors, s.connections = {6: None, 10: None}, []
        got = []
        kernel = PlainKernel(**{name: lambda *a, answer=answer: got.append(a) or answer
                                for name, answer in answers.items()})

        def prune(cutoff):                  # (lists folders, queues deletes, and asks again for a busy anchor)
            kernel.idle(f"prune {cutoff}")
            held.add(99)                    # (what a game holds meanwhile counts at the next pass)
            s._prune_again(cutoff)
        s.prune = prune
        with mock.patch.object(s, "_retirement", return_value=kernel), \
                mock.patch.object(asyncio, "get_running_loop"):
            s._prune_pass()
        return kernel.log, got, s._prune_ready

    def test_prune_runs_between_two_native_calls(self):
        log, got, ready = self._pass({4, 7, 8}, {4, 9}, {"anchor_cutoff": (4, {7, 8}), "anchor_compact": {4, 8}})
        self.assertEqual(log, ["anchor_cutoff", "prune 4", "anchor_compact"])
        self.assertEqual(got, [({4, 7, 8}, {4, 9}), ({4, 7, 8}, {4, 9}, {6, 10})])
        self.assertEqual(ready, {4, 8})

    def test_a_blocked_cutoff_prunes_nothing(self):
        log, got, ready = self._pass({7, 8}, {4}, {"anchor_cutoff": (None, {7, 8}), "anchor_compact": {8}})
        self.assertEqual(log, ["anchor_cutoff", "anchor_compact"])
        self.assertEqual(got, [({7, 8}, {4}), ({7, 8}, {4}, {6, 10})])
        self.assertEqual(ready, {8})

    def test_retirement_indexes_only_unowned_entries_in_publication_order(self):
        s = earthd.Server.__new__(earthd.Server)
        s.anchors = dict.fromkeys([4, 3, 2, 1, 9])
        s.far_owner, s.far_deleting, s.far_waiters, s.hm_inflight, s.prov_info = {}, {}, {}, {}, {}
        s.connections = [SimpleNamespace(active=2, anchor_pins={3: 1, 5: 1})]
        s.tiles = {(i, "tile"): None for i in (0, 1, 2, 3, 4, 9)}
        s.lod_errs = {(1, "a"): 1.0, (1, "b"): 2.0}
        s.tex_rev = {(4, "mesh"): 2}
        batches, retry = s._retirement().anchor_retire(s, 9)
        self.assertTrue(retry)
        self.assertEqual(batches, [(4, [(4, "tile")], [], [(4, "mesh")]),
                                   (1, [(1, "tile")], [(1, "a"), (1, "b")], [])])
        self.assertEqual(list(s.anchors), [4, 3, 2, 1, 9])


class PruneAnchors(unittest.TestCase):
    """Codex r259b #5: Server.prune(keep_from) runs on ONE connection's far_done (keep_from its own active anchor), and
    the mod's held report leaves out that game's current anchor, so with two games on one server (BeamMP, a second
    client) B's done pruned A's active anchor: A's stream stopped serving its queue and its pose code met a missing
    anchor. Whole invariant: an anchor that any connection is on (active) or preparing is never pruned, every other
    anchor older than keep_from is, and prune schedules itself again iff it kept an older one."""

    def setUp(self):
        self.h = Harness(self)
        self.s = self.h.s
        self.s.repaint_retry = {}

    def tearDown(self):
        self.h.close()

    def conns(self, *states):
        self.s.connections = set()
        out = []
        for active, preparing in states:
            c = Conn()
            c.__dict__.update(active=active, anchor_pins={} if preparing is None else {preparing: 1})
            self.s.connections.add(c)
            out.append(c)
        return out

    def test_every_connection_state_and_keep_from(self):
        """Two connections x (active, preparing) in {None, 1..4}^2 x keep_from 2..5, anchors 1..4 fresh each case."""
        s = self.s
        states = list(itertools.product((None, 1, 2, 3, 4), repeat=2))
        n = 0

        async def run():
            nonlocal n
            for sa, sb, keep_from in itertools.product(states, states, range(2, 6)):
                s.anchors.clear()
                for aid in range(1, 5):
                    s.anchors[aid] = SimpleNamespace(id=aid, lat=0.0, lon=0.0)
                self.conns(sa, sb)
                refs = {a for a in (*sa, *sb) if a is not None}
                with mock.patch.object(s, "_prune_again") as again:
                    s.prune(keep_from)
                want = {a for a in range(1, 5) if a >= keep_from or a in refs}
                self.assertEqual(set(s.anchors), want, (sa, sb, keep_from))
                if any(a < keep_from for a in refs):
                    again.assert_called_once_with(keep_from)
                else:
                    again.assert_not_called()
                n += 1
        asyncio.run(run())
        self.assertEqual(n, 25 * 25 * 4)

    def test_two_games_advancing_in_every_order(self):
        """A on anchor 1, B on anchor 2; each prepares a new anchor and commits it (the Connection's order: new_anchor
        then its pin in anchor_pins, at the commit the pin gone and active moved). Every interleaving of the four
        steps, with both connections' far_done prune (keep_from its own active anchor, in both orders) after every
        step: no connection's active or preparing anchor is ever gone; at the end only the two committed ones stay."""
        s = self.s
        steps = {"A": ("prep", "commit"), "B": ("prep", "commit")}
        orders = {o for o in itertools.permutations(["A", "A", "B", "B"])}
        self.assertEqual(len(orders), 6)

        async def run():
            for order, prune_order in itertools.product(sorted(orders), (("A", "B"), ("B", "A"))):
                s.anchors.clear()
                s.anchors[1] = SimpleNamespace(id=1, lat=0.0, lon=0.0)
                s.anchors[2] = SimpleNamespace(id=2, lat=0.0, lon=0.0)
                ids = itertools.count(3)
                ca, cb = self.conns((1, None), (2, None))
                c = {"A": ca, "B": cb}
                done = {"A": 0, "B": 0}
                for who in order:
                    conn = c[who]
                    if steps[who][done[who]] == "prep":
                        aid = next(ids)
                        s.anchors[aid] = SimpleNamespace(id=aid, lat=0.0, lon=0.0)
                        conn.anchor_pins[aid] = 1
                    else:
                        (conn.active,) = conn.anchor_pins
                        conn.anchor_pins.clear()
                    done[who] += 1
                    for p in prune_order:
                        with mock.patch.object(s, "_prune_again"):
                            s.prune(c[p].active)
                        for name, other in c.items():
                            for a in (other.active, *other.anchor_pins):
                                if a is not None:
                                    self.assertIn(a, s.anchors, (order, prune_order, who, name, a))
                self.assertEqual(set(s.anchors), {ca.active, cb.active}, (order, prune_order))
        asyncio.run(run())


class RaisingPool(concurrent.futures.Executor):
    """An executor whose submit can raise AFTER queuing the callable, as ThreadPoolExecutor.submit does when it queued
    the work item and then could not start a thread (_adjust_thread_count): the caller sees an error, but a worker may
    still run the callable later (run_queued()). mode "before": refused before queuing (a shut pool); "after": queued,
    then the raise, nothing running yet; "started": queued, a worker already inside the callable (started_when()
    true), then the raise. fail_at: the n-th submit is the raising one, the earlier ones go to `inner`."""

    def __init__(self, mode, started_when=None, fail_at=1, inner=None):
        self.mode, self.started_when, self.fail_at, self.inner = mode, started_when, fail_at, inner
        self.queued, self.n = [], 0

    def submit(self, fn, *args, **kwargs):
        self.n += 1
        if self.n < self.fail_at:
            return self.inner.submit(fn, *args, **kwargs)
        if self.n > self.fail_at:
            return (self.inner or concurrent.futures.ThreadPoolExecutor(1)).submit(fn, *args, **kwargs)
        if self.mode == "before":
            raise RuntimeError("cannot schedule new futures after shutdown")
        item = [fn, args, kwargs, False]
        self.queued.append(item)
        if self.mode == "started":
            item[3] = True
            threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()
            t0 = time.monotonic()
            while not self.started_when():
                if time.monotonic() - t0 > WAIT_S:
                    raise AssertionError("the worker did not start")
                time.sleep(0.001)
        raise RuntimeError("can't start new thread")

    def run_queued(self):
        """What a worker does with the queued callables later (the ones not started already)."""
        for item in self.queued:
            if not item[3]:
                item[3] = True
                fn, args, kwargs, _ = item
                try:
                    fn(*args, **kwargs)
                except Exception:
                    pass


async def in_thread(h, fn, what):
    """fn on a daemon thread of its own, awaited by polling and bounded by WAIT_S. Not loop.run_in_executor(None, ..):
    asyncio.run's exit then joins the default executor, a wait finished only by a call_soon_threadsafe wakeup (lost in
    a sandbox that refuses the loop's self-pipe write: the run stalled there, Codex r265s). A thread still running at
    the bound is joined (bounded) before the raise, so it does not outlive the test's mocks and temp dir, and recorded
    in h.timeouts (close() fails the test; r265t)."""
    errors = []

    def body():
        try:
            fn()
        except BaseException as e:      # (handed to the awaiting test)
            errors.append(e)
    t = threading.Thread(target=body, daemon=True)
    t.start()
    t0 = time.monotonic()
    while t.is_alive():
        if time.monotonic() - t0 > WAIT_S:
            t.join(WAIT_S)              # (blocks the loop: the test fails anyway)
            h.timeouts.append(f"{what} (thread {'still running' if t.is_alive() else 'ended late'})")
            raise AssertionError(f"{what} still running after {WAIT_S} s")
        await asyncio.sleep(0.002)
    if errors:
        raise errors[0]


class DispatchGuard(unittest.TestCase):
    """farowner.dispatch (Codex r259b #1): a callable handed to an executor reaches its file I/O exactly once or never.
    A submit that raises AFTER queuing (a worker may still run it) is cancelled before it can run, so the lease the
    caller then releases, or the inline delete fallback, is the only thing that happens; one a worker already took is
    the accepted work (the lease stays until it is done). Every far slot submit site: an ordinary build, a live
    re-render, the bulk restore, a renewal's restamp, its rebuild (native rebuild_renewal), the eviction's delete."""
    harness = WholeInvariant.harness
    cache = WholeInvariant.cache

    def setUp(self):
        fast.require_far_lease("far owner tests")
        self.h = None

    def tearDown(self):
        if self.h is not None:
            self.h.close()

    def start_site(self, site, h, ck, tile, pool):
        """Ask writer `site` of ck with `pool` in place of its executor: the request (a future, or None when it raised
        or has nothing to await)."""
        s = h.s
        if site in ("build", "retex", "renew", "rebuild"):
            real, s.tile_pool = s.tile_pool, pool
            if pool.inner is None:
                pool.inner = real
            h.real_pool = real
        if site == "build":
            return s.tile(h.anchor, tile)
        if site == "retex":
            self.cache(ck, tile).stale = True
            s.retex_request(ck)
            return None
        if site in ("renew", "rebuild"):
            h.reslot_fails = site == "rebuild"
            info = self.cache(ck, tile)
            return s.renew_slot(ck, info, h.anchor, tile)
        assert site == "restore"
        real, s.restore_pool = s.restore_pool, pool
        h.real_pool = real
        s.maybe_restore(h.conn, h.anchor)
        return None

    SITES = ("build", "retex", "restore", "renew", "rebuild")
    HOLD = {"build": "build", "retex": "build", "restore": "restore", "renew": "reslot", "rebuild": "build"}

    def one(self, site, mode):
        h = self.harness()
        s = h.s
        tiles = [ff.Tile(1, i, 0) for i in range(3)]
        tile = tiles[0]
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck], queue=tiles if site == "restore" else ())
        hold = self.HOLD[site]
        writers = lambda: [w for k, c, w in h.entered if k == hold and c == ck]     # noqa: E731
        fail_at = 2 if site == "rebuild" else 1          # (the restamp's submit goes; the rebuild's raises)
        pool = RaisingPool(mode, started_when=lambda: bool(writers()), fail_at=fail_at)
        if site == "restore":
            h.go("post")

        async def run():
            s.loop = asyncio.get_running_loop()
            if site == "rebuild":
                h.go("reslot")
            try:
                req = self.start_site(site, h, ck, tile, pool)
            except RuntimeError:
                req = None
            if req is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(req), 0.05)
                except (RuntimeError, asyncio.TimeoutError):
                    pass
            await asyncio.sleep(0.01)
            if mode == "started":
                # the worker took it: the accepted work, its lease held until it is done
                self.assertIn(ck, s.far_owner, "a running writer's lease was released")
                self.assertEqual(len(writers()), 1)
                second = s.tile(h.anchor, tile)         # joins it (or waits for the restore), never a second writer
                await asyncio.sleep(0.02)
                h.open_all()
                await asyncio.wait_for(second, WAIT_S)
            else:
                # refused: nothing runs and the slot is free; a later writer of the slot runs alone even when a worker
                # gets to the queued callable after all
                self.assertEqual(writers(), [])
                await h.until(lambda: ck not in s.far_owner, "the refused writer's lease released")
                if site in ("build", "retex", "renew", "rebuild"):
                    s.tile_pool = h.real_pool
                else:
                    s.restore_pool = h.real_pool
                s.tiles.pop(ck, None)
                # (the rebuild's refusal dropped the record (rebuild_renewal: Server._drop_record), so its file's paced
                # delete is dispatched once the lease goes, and the slot admits no writer until it is done (farowner
                # O4): it goes now. Held, the build below started only when the delete gave up at WAIT_S, racing
                # entered_n's own WAIT_S: flaky under load, tq265)
                h.let_deletes_go()
                second = s.tile(h.anchor, tile)
                w = await h.entered_n("build", ck, 1 if site != "rebuild" else 1)
                await in_thread(h, pool.run_queued, "the queued callables")
                h.open(w)
                h.open_all()
                await asyncio.wait_for(second, WAIT_S)
            await h.until(lambda: not s.far_owner and not s.tile_inflight, "the slot idle")
        with mock.patch.object(fast._ef, "restore_batches", h.restore_batches):
            asyncio.run(run())
        self.assertEqual(h.violations, [], f"{site} {mode}")
        if mode != "started":
            self.assertEqual([k for k, c, _ in h.entered if c == ck and k != "delete"].count(hold),
                             1 if hold == "build" else 0, f"{site} {mode}: {h.entered}")

    def test_every_writer_submit_site_accepted_once_or_never(self):
        for site in self.SITES:
            for mode in ("before", "after", "started"):
                if site == "rebuild" and mode == "started":
                    continue        # (the rebuild's worker already writing: as "started" for build)
                with self.subTest(site=site, mode=mode):
                    if self.h is not None:
                        self.h.close()
                    self.one(site, mode)

    def test_delete_submit_raising_after_queue_unlinks_once(self):
        """The eviction's delete: a submit that raised after queuing ran the work inline AND left it queued (two
        unlinks, deleted() twice: a writer admitted after the first could lose its new file to the second)."""
        for mode in ("before", "after", "started"):
            with self.subTest(mode=mode):
                if self.h is not None:
                    self.h.close()
                h = self.harness()
                s = h.s
                tile = ff.Tile(1, 3, 0)
                ck = h.ck = s.far_ck(1, tile.key)
                removed, done = [], []
                s._remove = lambda path: removed.append(path) or True
                real_deleted = farowner.deleted

                async def run():
                    s.loop = asyncio.get_running_loop()
                    self.cache(ck, tile)
                    pool = s._delete_pool = RaisingPool(mode, started_when=lambda: bool(removed))
                    with mock.patch.object(farowner, "deleted",
                                           lambda srv, k: (done.append(k), real_deleted(srv, k))):
                        s._evict_tile(ck)
                        await h.until(lambda: not s.delete_queue and not s._deleting, "the queue drained")
                        await asyncio.sleep(0.01)
                        n = len(removed)
                        await in_thread(h, pool.run_queued, "the queued callables")
                        await asyncio.sleep(0.01)
                    self.assertGreater(n, 0)
                    self.assertEqual(len(removed), len(set(removed)), f"{mode}: unlinked twice: {removed}")
                    self.assertEqual(len(done), len(removed), f"{mode}: deleted() {len(done)} for {removed}")
                    self.assertEqual(s.far_deleting, {})
                asyncio.run(run())
                s._delete_pool = None

    def test_dispatch_contract(self):
        """farowner.dispatch itself: refused (raise) means the callable never runs, whatever the worker does later;
        accepted means its future carries the callable's one result or error; cancelling the future before a worker
        takes it means it never runs."""
        ran = []

        async def run():
            loop = asyncio.get_running_loop()
            for mode in ("before", "after"):
                pool = RaisingPool(mode)
                with self.assertRaises(RuntimeError):
                    farowner.dispatch(loop, pool, ran.append, mode)
                pool.run_queued()
            pool = RaisingPool("started", started_when=lambda: bool(ran))
            fut = farowner.dispatch(loop, pool, ran.append, "started")
            self.assertIsNone(await asyncio.wait_for(fut, WAIT_S))
            gate = threading.Event()
            with concurrent.futures.ThreadPoolExecutor(1) as tp:
                tp.submit(gate.wait, WAIT_S)                # (the one worker busy: the next one waits in the queue)
                fut = farowner.dispatch(loop, tp, ran.append, "cancelled")
                fut.cancel()
                await asyncio.sleep(0)                      # (the cancel reaches the inner future in a loop callback)
                gate.set()
            with concurrent.futures.ThreadPoolExecutor(1) as tp:
                fut = farowner.dispatch(loop, tp, lambda: 1 / 0)
                with self.assertRaises(ZeroDivisionError):
                    await asyncio.wait_for(fut, WAIT_S)
                self.assertEqual(await asyncio.wait_for(farowner.dispatch(loop, tp, lambda a, b: a + b, 2, 3), WAIT_S),
                                 5)
        asyncio.run(run())
        self.assertEqual(ran, ["started"])

    def test_refused_live_retexture_stays_asked_and_raises_nowhere(self):
        """A live re-render whose dispatch is refused (a shut tile pool, or one that cannot start a thread): the raise
        went out of _retex_pump into retex_request, the _tile_done/_retex_done callbacks and Connection._stream (whose
        pump call would end that game's far stream). Now nothing raises, the tile stays asked (retex_todo), no lease
        or writer is left, a warning names it, and the next pump with a working pool re-renders it."""
        for mode in ("before", "after"):
            with self.subTest(mode=mode):
                if self.h is not None:
                    self.h.close()
                h = self.harness()
                s = h.s
                tile = ff.Tile(1, 4, 0)
                ck = h.ck = s.far_ck(1, tile.key)
                h.connect(shown=[ck])
                writers = lambda: [w for k, c, w in h.entered if k == "build" and c == ck]     # noqa: E731

                async def run():
                    s.loop = asyncio.get_running_loop()
                    self.cache(ck, tile).stale = True
                    # (every submit refused: RaisingPool lets the ones after its first through)
                    refusing = SimpleNamespace(submit=lambda *a, **k: RaisingPool(mode).submit(*a, **k))
                    real, s.tile_pool = s.tile_pool, refusing
                    s._retex_next = 0
                    with self.assertLogs(earthd.log, "WARNING") as logs:
                        s.retex_request(ck)                 # (raised RuntimeError before the fix)
                        s._retex_pump()                     # (as Connection._stream's pump: no raise)
                    self.assertTrue(any("live retexture not started" in m for m in logs.output), logs.output)
                    self.assertIn(ck, s.retex_todo, "the refused re-render was forgotten")
                    self.assertEqual((s.far_owner, s.tile_inflight, s.retex_busy, writers()), ({}, {}, 0, []))
                    self.assertGreaterEqual(s.retex_stats.get("refused", 0), 1)
                    s.tile_pool = real
                    if s._retex_timer is not None:
                        s._retex_timer.cancel()
                        s._retex_timer = None
                    s._retex_next = 0
                    s._retex_pump()
                    await h.entered_n("build", ck, 1)
                    h.open_all()
                    await h.until(lambda: not s.far_owner and not s.retex_busy, "the re-render done")
                    self.assertEqual((len(writers()), s.retex_stats["started"]), (1, 1))
                asyncio.run(run())
                self.assertEqual(h.violations, [])

    def test_refused_build_is_a_failed_future_not_a_raise(self):
        """Server.tile with its dispatch refused: native FarState.pump calls it with `?`, so a raise ended the game's
        far stream (Connection.stream). Now: a done future carrying the refusal (shielded or not, and for a request
        that waited for a delete), no lease, no writer; with a working pool the next ask builds the tile once."""
        for mode in ("before", "after"):
            with self.subTest(mode=mode):
                if self.h is not None:
                    self.h.close()
                h = self.harness()
                s = h.s
                tile = ff.Tile(1, 5, 0)
                ck = h.ck = s.far_ck(1, tile.key)
                writers = lambda: [w for k, c, w in h.entered if k == "build" and c == ck]     # noqa: E731

                async def run():
                    s.loop = asyncio.get_running_loop()
                    refusing = SimpleNamespace(submit=lambda *a, **k: RaisingPool(mode).submit(*a, **k))
                    real, s.tile_pool = s.tile_pool, refusing
                    for shield in (True, False):
                        f = s.tile(h.anchor, tile, shield=shield)       # (raised RuntimeError before the fix)
                        self.assertTrue(f.done())
                        self.assertIsInstance(f.exception(), RuntimeError)
                    farowner.deleting(s, ck)                # a delete of its old files runs: the ask waits for it
                    f = s.tile(h.anchor, tile)
                    self.assertFalse(f.done())
                    farowner.deleted(s, ck)
                    await h.until(lambda: f.done(), "the waiting ask answered")
                    self.assertIsInstance(f.exception(), RuntimeError)
                    self.assertEqual((s.far_owner, s.tile_inflight, s.far_waiters, writers()), ({}, {}, {}, []))
                    s.tile_pool = real
                    f = s.tile(h.anchor, tile)
                    await h.entered_n("build", ck, 1)
                    h.open_all()
                    await asyncio.wait_for(f, WAIT_S)
                    await h.until(lambda: not s.far_owner and not s.tile_inflight, "the slot idle")
                    self.assertEqual(len(writers()), 1)
                asyncio.run(run())
                self.assertEqual(h.violations, [])

    def test_every_far_submit_goes_through_dispatch(self):
        """No far slot writer is handed to an executor any other way (AST: run_in_executor / submit of tile_pool,
        restore_pool or _delete_pool in earthd.py; the native rebuild by Server._far_dispatch)."""
        import ast
        src = open(earthd.__file__).read()
        bad = []
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                    node.func.attr in ("run_in_executor", "submit") and node.args:
                pool = ast.unparse(node.args[0] if node.func.attr == "run_in_executor" else node.func.value)
                if any(p in pool for p in ("tile_pool", "restore_pool", "_delete_pool")):
                    bad.append(f"line {node.lineno}: {ast.unparse(node)[:80]}")
        self.assertEqual(bad, [])
        rs = open(os.path.join(os.path.dirname(earthd.__file__), "..", "native", "earthfast", "src", "host",
                               "renewal.rs")).read()
        self.assertNotIn('"run_in_executor"', rs)
        self.assertIn('"_far_dispatch"', rs)



class RefusalRearm(unittest.TestCase):
    """Codex r259c, invariant B: a refused dispatch (a shut pool, no thread to start) leaves the work asked with exactly
    ONE bounded wake armed, never a hot loop or a false "sent", and past a bound reaches one terminal outcome with one
    ERROR line; a repeated OBSERVATION is not a new INPUT. S1 a refused restamp (collect renewed again at once and
    logged the cached record as sent, forever), S2 a refused live re-render (asked, but no wake: nothing pumped it
    again outside the map), S3 the periodic size check restarting RETEX_REPEAT at every completion, the nit (a refused
    build's failed future dropped unretrieved by the native coarse prebuild)."""
    harness = WholeInvariant.harness
    cache = WholeInvariant.cache

    def setUp(self):
        fast.require_far_lease("far owner tests")
        self.h = None

    def tearDown(self):
        if self.h is not None:
            self.h.close()

    @staticmethod
    def refusing():
        return SimpleNamespace(submit=lambda *a, **k: RaisingPool("before").submit(*a, **k))

    def test_s1_refused_restamp_retries_bounded_then_fails_once(self):
        """collect's renewal of a record whose name was reclaimed, every restamp refused: the renewal future waits
        RENEW_REFUSED_S doubling and resolves to the cached record (collect renews again: no "cached record sent"), and
        the RENEW_REFUSED_MAX-th refusal drops the record and fails with ONE named error (the key failed)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 6, 0)
        key = tile.key
        ck = h.ck = s.far_ck(1, key)
        mx = getattr(earthd, "RENEW_REFUSED_MAX", 3)
        renewals = []
        real_renew = s.renew_slot

        def renew(*a):
            renewals.append(time.monotonic())
            return real_renew(*a)
        s.renew_slot = renew

        async def run():
            loop = s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            s.matslots.release(ck)          # (its name reclaimed: collect renews the record before sending it)
            self.assertFalse(s.matslots.owns(ck, info.material))
            done = loop.create_future()
            done.set_result(info)
            far = earthd.msgs.FarState(earthd._far_cfg())
            far.set_desired({key: tile})
            far.set_inflight({ck: (done, tile)})
            conn = SimpleNamespace(send=lambda m: None, slot_holds={})
            real, s.tile_pool = s.tile_pool, self.refusing()
            try:
                # (well above the 15.6 ms steps of Python 3.12's clock on Windows, where a timer may fire a step early)
                with mock.patch.object(earthd, "RENEW_REFUSED_S", 0.2, create=True), \
                        self.assertLogs(earthd.log, "WARNING") as logs:
                    t0 = time.monotonic()
                    while key not in far.failed and time.monotonic() - t0 < 2.0 and len(renewals) <= 4 * mx:
                        far.collect(conn, s, 1, False, "", True)
                        await asyncio.sleep(0.002)
            finally:
                s.tile_pool = real
            sent = [line for line in logs.output if "cached record sent" in line]
            self.assertEqual(sent, [], "a refused restamp was logged as a sent record")
            self.assertEqual(len(renewals), mx, f"{len(renewals)} renewals: a refused restamp renewed again at once")
            for i in range(1, mx):
                self.assertGreaterEqual(renewals[i] - renewals[i - 1], 0.2 * 2 ** (i - 1) * 0.9, i)
            self.assertIn(key, far.failed)
            errors = [line for line in logs.output if line.startswith("ERROR")]
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("renewal refused", errors[0])
            self.assertNotIn(ck, s.tiles)
            self.assertFalse(s.matslots.owns(ck, info.material))
            self.assertEqual((s.far_owner, s.renewing), ({}, set()))
            self.assertNotIn(ck, getattr(s, "renew_refused", {}))
        asyncio.run(run())

    def test_s2_refused_retexture_arms_one_wake_and_rerenders_without_a_pump(self):
        """A refused live re-render: still asked AND one _retex_timer armed (RETEX_REFUSED_S doubling); refused again
        at each wake, still one timer; the pool back, the armed wake re-renders it with no pump called by the test."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 7, 0)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        writers = lambda: [w for k, c, w in h.entered if k == "build" and c == ck]     # noqa: E731

        async def run():
            loop = s.loop = asyncio.get_running_loop()
            self.cache(ck, tile).stale = True

            def timers():
                return [t for t in loop._scheduled if not t.cancelled()
                        and "retex" in getattr(t._callback, "__qualname__", "")]
            real, s.tile_pool = s.tile_pool, self.refusing()
            try:
                with mock.patch.object(earthd, "RETEX_REFUSED_S", 0.05, create=True), \
                        self.assertLogs(earthd.log, "WARNING"):
                    s._retex_next = 0
                    s.retex_request(ck)
                    self.assertIn(ck, s.retex_todo)
                    self.assertIsNotNone(s._retex_timer, "a refused re-render armed no wake")
                    await asyncio.sleep(0.2)            # (wakes at 0.05 and 0.15: refused again, the next at 0.35)
                    self.assertGreaterEqual(s.retex_stats.get("refused", 0), 2)
                    self.assertEqual(len(timers()), 1, timers())
                    self.assertEqual((s.far_owner, writers()), ({}, []))
                    s.tile_pool = real                  # the pool back: no pump called here
                    await h.entered_n("build", ck, 1)
            finally:
                s.tile_pool = real
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the re-render done")
            self.assertEqual(len(writers()), 1)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_s3_a_repeated_size_check_does_not_restart_the_repeat_cap(self):
        """Every re-render comes back stale (ImageryError: the old record, count + 1) while the periodic size check
        (far_stale, not an event) marks the lease: the renders stop at RETEX_REPEAT (they went on forever, the count
        reset at every release). An event (best photos in) restarts it, also one that lands while a render runs."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 8, 0)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        gate, renders, taken = threading.Semaphore(0), [], [0]

        def make_tile(anchor, tile_, prev=None):
            renders.append(prev.retex_repeat)
            if not gate.acquire(timeout=WAIT_S):
                h.timeouts.append("render")
                raise AssertionError("render gate not opened")
            return dataclasses.replace(prev, retex_repeat=prev.retex_repeat + 1)
        s.make_tile = make_tile

        async def one(during):
            """One render: False if none starts; else the call `during` while it holds the slot, then it finishes."""
            n0, t0 = taken[0], time.monotonic()
            while len(renders) == n0:
                if time.monotonic() - t0 > 0.4:
                    return False
                await asyncio.sleep(0.002)
            taken[0] += 1
            lease = s.far_owner.get(ck)
            self.assertIsNotNone(lease, "a render ran without its lease")
            during()
            gate.release()
            # (its lease gone; the next render may start in its release callback: compared by lease, not by key)
            await h.until(lambda: s.far_owner.get(ck) is not lease, "the render done")
            return True

        async def run():
            s.loop = asyncio.get_running_loop()
            self.cache(ck, tile).stale = True
            s._retex_next = 0
            try:
                s.retex_request(ck)
                n = 0
                while n < 10 and await one(lambda: s.far_stale(ck, s.tiles[ck], pump=False)):
                    n += 1
                self.assertEqual(n, earthd.RETEX_REPEAT, f"{n} renders: the size check restarted the cap")
                s.far_lazy_done(ck)                 # an event: the count starts over
                self.assertTrue(await one(lambda: s.far_lazy_done(ck)), "an event after the cap started nothing")
                self.assertTrue(await one(lambda: None), "an event during a render was not asked again")
                self.assertFalse(await one(lambda: None))
            finally:
                gate.release(20)
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_nit_refused_build_future_is_retrieved_and_warned(self):
        """Server.tile refused: its failed future is marked retrieved (the native coarse prebuild drops it: "Future
        exception was never retrieved" per tile) and a warning names the refusal; the error stays on the future."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 9, 0)

        async def run():
            s.loop = asyncio.get_running_loop()
            real, s.tile_pool = s.tile_pool, self.refusing()
            try:
                with self.assertLogs(earthd.log, "WARNING") as logs:
                    f = s.tile(h.anchor, tile, shield=False)
                self.assertTrue(f.done())
                self.assertFalse(f._log_traceback, "a refused build's future would log 'never retrieved'")
                self.assertTrue(any("not started" in line for line in logs.output), logs.output)
                self.assertIsInstance(f.exception(), RuntimeError)
            finally:
                s.tile_pool = real
        asyncio.run(run())


class AnchorPinLifetime(unittest.TestCase):
    """Codex r259c, invariant A: every anchor pin has one owner (a connection's prepare request, or its active anchor)
    and goes on every exit of that owner (commit, failed or cancelled prepare, superseded prepare, close); an older
    owner never removes a newer one's pin (S4). Prune retry state stays O(1) behind a pinned anchor (S5). Real
    earthd.Connection prepares (the terrain, ground height and map warm-up stubbed), another game's far_done prune
    (keep_from past every anchor) after every step."""
    LAT, LON = 46.8625, -113.985

    class Writer:
        def write(self, data):
            pass

        def close(self):
            pass

        def get_extra_info(self, name):
            return ("127.0.0.1", 0)

    def setUp(self):
        fast.require_far_lease("far owner tests")
        self.h = Harness(self)
        self.addCleanup(self.h.close)
        s = self.s = self.h.s
        s.horizon = False
        s.surface = None
        s.grading = False
        s.repaint_retry = {}
        s.warm_place = lambda *a: None
        s.decisions_prefetch = s.models_prefetch = lambda *a: None
        s.anchors.clear()
        s.connections = set()
        self.gz_fails = False

        async def terrain(anchor, cx, cy, progress):
            gate = self.gates.get(anchor.id)
            if gate is None:
                gate = self.gates[anchor.id] = asyncio.get_running_loop().create_future()
            ok = await gate
            if not ok:
                raise OSError("elevation download damaged")
            return {"groundZ": 1.0}
        self.gates = {}
        s.terrain = terrain

        def ground_z_at(anchor, e, n):
            if self.gz_fails:
                raise OSError("water cells gone")
            return 1.0
        s.ground_z_at = ground_z_at

    def conn(self, active):
        c = earthd.Connection(self.s, None, self.Writer())
        c.out = []
        c.send = c.out.append
        c.active = active
        c.focus = (0.0, 0.0)
        c.update_far = lambda *a, **k: None
        c.terrain_msg = lambda key, info: {}
        self.s.connections.add(c)
        return c

    def anchor(self):
        a = self.s.new_anchor(self.LAT, self.LON)
        self.s.anchors[a.id] = a
        return a

    def other_prunes(self, cb):
        """Another game's far_done: it is on a new anchor, newest of all, and prunes every older one it may."""
        cb.active = self.anchor().id
        with mock.patch.object(self.s, "schedule_prune"), mock.patch.object(self.s, "_prune_again"):
            self.s.prune(cb.active)

    def msg(self, req, purpose, place=False):
        m = {"type": "prepare_anchor", "requestId": req, "lat": self.LAT, "lon": self.LON, "purpose": purpose}
        if place:
            m["px"], m["py"] = 5.0, 5.0
        return m

    @staticmethod
    def ready(c, req):
        got = [m for m in c.out if m.get("type") == "anchor_ready" and m.get("requestId") == req]
        return got[0]["anchorId"] if got else None

    def test_s4_view_prepare_kept_until_its_commit(self):
        """The 3D map's view prepare inserts its anchor and sends anchor_ready at once; Lua commits it from its update
        loop. Another game's prune between the two removed it (the commit then ignored as unknown)."""
        async def run():
            a = self.anchor()
            ca, cb = self.conn(a.id), self.conn(None)
            await ca.prepare_anchor(self.msg(1, "view"))
            v = self.ready(ca, 1)
            self.assertIsNotNone(v)
            self.other_prunes(cb)
            self.assertIn(v, self.s.anchors, "another game's prune removed a view anchor before its commit")
            ca.commit_anchor(v)
            self.assertEqual(ca.active, v)
            self.other_prunes(cb)
            self.assertEqual(set(self.s.anchors), {v, cb.active})
            self.assertEqual(getattr(ca, "anchor_pins", {}), {})
        asyncio.run(run())

    def test_a_late_rebase_and_its_resend_are_both_kept_until_one_commits(self):
        """A rebase asked again (prevId, core.lua _resendLateRebase): the mod commits whichever answer comes. The older
        one's anchor was let go at its reply, being no longer the newest: its commit was then ignored as unknown."""
        async def run():
            for first_errors in (False, True):
                a = self.anchor()
                ca, cb = self.conn(a.id), self.conn(None)
                tasks = {}

                async def ask(req, prev=None):
                    before = set(self.gates)
                    msg = dict(self.msg(req, "rebase"), **({} if prev is None else {"prevId": prev}))
                    tasks[req] = asyncio.ensure_future(ca.prepare_anchor(msg))
                    await asyncio.sleep(0.01)
                    (aid,) = set(self.gates) - before
                    return aid
                old = await ask(1)
                new = await ask(2, 1)
                if first_errors:        # (the re-send fails, the first still builds: asked again, the first kept on)
                    self.gates[new].set_exception(RuntimeError("no terrain"))
                    with self.assertLogs(earthd.log, "ERROR"):
                        await tasks[2]
                    new = await ask(3, 1)
                self.gates[old].set_result(True)
                await tasks[1]
                self.assertEqual(self.ready(ca, 1), old)
                self.other_prunes(cb)
                self.assertIn(old, self.s.anchors, "the late request's anchor was pruned before its commit")
                ca.commit_anchor(old)
                self.assertEqual(ca.active, old)
                self.gates[new].set_result(True)
                await tasks[3 if first_errors else 2]
                await ca.prepare_anchor(self.msg(9, "view"))       # (the next request: neither is wanted any more)
                self.assertEqual(set(ca.anchor_pins), {self.ready(ca, 9)})
        asyncio.run(run())

    def test_an_older_request_without_a_resend_is_let_go(self):
        async def run():
            a = self.anchor()
            ca = self.conn(a.id)
            t1 = asyncio.ensure_future(ca.prepare_anchor(self.msg(1, "rebase")))
            await asyncio.sleep(0.01)
            (old,) = self.gates
            await ca.prepare_anchor(self.msg(2, "view"))
            self.gates[old].set_result(True)
            await t1
            self.assertNotIn(old, ca.anchor_pins)
        asyncio.run(run())

    def test_the_snow_prepared_for_an_anchor_ends_with_its_request(self):
        """tq717: the snow pack's second place (snowfield.PackField.places) is the player's spot under the anchor asked
        for; it goes when the request fails, is cancelled, is not delivered or is followed by another, and is the
        player's at the commit, before any pose."""
        import snow
        import snowcover
        import snowfield
        self.enterContext(mock.patch.multiple(snow, ON=True, WINTER=True, MODE="real"))
        self.enterContext(mock.patch.multiple(snowcover, ON=True, MODE="real", _provider=None, _provider_climate=False,
                                              _packs=None))
        pack = SimpleNamespace(refs={}, clock=lambda: 0.0, hour=lambda: 0, pin_home=lambda key: None,
                               shard_of=lambda ci, cj: (ci // 16, cj // 16))
        self.s.snow = snow.make(None, None, self.enterContext(tempfile.TemporaryDirectory()), pack)
        field = self.s.snow.field
        places = lambda: tuple(p and p.cell for p in field.places)
        B, C = (46.7525, -110.985), (44.8625, -107.985)
        P, inB, inC = (snowfield.pack_cell_of(*at) for at in ((self.LAT, self.LON), B, C))

        async def run():
            ca = self.conn(self.anchor().id)
            ca.loop = asyncio.get_running_loop()
            field.pin_home(self.LAT, self.LON)

            async def ask(req, at, **more):
                before = set(self.gates)
                task = asyncio.ensure_future(ca.prepare_anchor(
                    {**self.msg(req, "teleport"), "lat": at[0], "lon": at[1], **more}))
                for _ in range(200):
                    if set(self.gates) - before:
                        break
                    await asyncio.sleep(0.01)
                (aid,) = set(self.gates) - before
                return task, aid
            with self.assertLogs(earthd.log, "ERROR"):
                task, aid = await ask(1, B)
                self.assertEqual(places(), (P, inB))
                self.gates[aid].set_result(False)
                await task
            self.assertEqual(places(), (P, None), "failed")
            task, _ = await ask(2, B)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(places(), (P, None), "cancelled")
            task, aid = await ask(3, B)
            send, ca.send = ca.send, lambda m: m.get("type") != "anchor_ready"
            self.gates[aid].set_result(True)
            await task
            ca.send = send
            self.assertEqual(places(), (P, None), "not delivered")
            first, one = await ask(4, B)
            second, two = await ask(5, C)
            self.assertEqual(places(), (P, inC))
            self.gates[one].set_result(True)
            await first
            self.assertEqual(places(), (P, inC), "the earlier request's end is not the later's")
            self.gates[two].set_result(True)
            await second
            self.assertEqual(places(), (P, inC), "ready, not committed")
            ca.commit_anchor(two)
            self.assertEqual(places(), (inC, None), "committed")
            task, aid = await ask(6, B, px=0.0, py=-1000.0)
            south = snowfield.pack_cell_of(B[0] - 0.009, B[1])
            self.assertNotEqual(south, inB)
            self.assertEqual(places(), (inC, south), "the player's spot, not the anchor's origin")
            self.gates[aid].set_result(True)
            await task
            await ca.prepare_anchor(self.msg(7, "view"))
            self.assertEqual(places(), (inC, None), "the map's view asked for instead")
            task, aid = await ask(8, B)
            self.assertEqual(places(), (inC, inB))
            await ca.prepare_anchor(self.msg(9, "view"))
            self.assertEqual(places(), (inC, None), "the map's view asked for while the ground is built")
            self.assertIn(aid, ca.anchor_pins, "its anchor is kept until its own end")
            self.gates[aid].set_result(True)
            await task
            task, aid = await ask(10, B)
            self.gates[aid].set_result(True)
            await task
            self.assertEqual(places(), (inC, inB))
            for name in ("roads", "signs", "veg", "bldfar", "bldsky", "brfar", "nav", "distant_traffic",
                         "distant_traffic_far", "radio"):
                setattr(ca, name, None)
            ca.reader = asyncio.StreamReader()
            ca.reader.feed_eof()
            await ca.run()
            self.assertEqual(places(), (inC, None), "disconnected before the commit")
            self.assertEqual(ca.anchor_pins, {})
        asyncio.run(run())

    def test_s4_failed_ground_prepare_unpins(self):
        """A ground prepare that fails after inserting its anchor (the awaited ground height): anchor_error sent, Lua
        drops the request; the anchor was pinned until a later ground prepare or the disconnect."""
        async def run():
            a = self.anchor()
            ca, cb = self.conn(a.id), self.conn(None)
            self.gz_fails = True
            task = asyncio.ensure_future(ca.prepare_anchor(self.msg(2, "rebase", place=True)))
            await asyncio.sleep(0.01)
            (aid,) = self.gates
            self.gates[aid].set_result(True)
            with self.assertLogs(earthd.log, "ERROR"):
                await task
            self.assertEqual([m["type"] for m in ca.out if m.get("type", "").startswith("anchor_")][-1],
                             "anchor_error")
            self.assertIn(aid, self.s.anchors)          # (inserted before the ground height failed)
            self.other_prunes(cb)
            self.assertNotIn(aid, self.s.anchors, "a failed ground prepare kept its anchor pinned")
            self.assertIn(a.id, self.s.anchors)
            self.assertEqual(getattr(ca, "anchor_pins", {}), {})
        asyncio.run(run())

    def test_s4_random_prepare_schedules(self):
        """Seeded schedules of ground (with and without a ground height to await) and view prepares, their success,
        failure or cancellation, Lua's commit of its ONE pending request's reply, another game's prune after every
        step: the active anchor and a ready, uncommitted pending reply's anchor always stay; once every prepare is over
        and the last reply committed, prune leaves only the two active anchors (no pin leaked)."""
        for seed in range(12):
            with self.subTest(seed=seed):
                self.gates.clear()
                self.s.anchors.clear()
                self.s.connections = set()
                asyncio.run(self.schedule(random.Random(seed)))

    async def schedule(self, rng):
        a = self.anchor()
        ca, cb = self.conn(a.id), self.conn(None)
        tasks, reqs, pending, committed = {}, itertools.count(1), None, set()
        for step in range(40):
            open_gates = [aid for aid, g in self.gates.items() if not g.done()]
            running = [r for r, t in tasks.items() if not t.done()]
            ev = rng.choice(["ground", "groundz", "view", "ok", "ok", "fail", "cancel", "commit", "commit"])
            if ev in ("ground", "groundz"):
                pending = req = next(reqs)
                tasks[req] = asyncio.ensure_future(ca.prepare_anchor(self.msg(req, "rebase", ev == "groundz")))
                await asyncio.sleep(0.003)
            elif ev == "view":
                pending = req = next(reqs)
                await ca.prepare_anchor(self.msg(req, "view"))
            elif ev in ("ok", "fail") and open_gates:
                self.gates[rng.choice(open_gates)].set_result(ev == "ok")
                await asyncio.sleep(0.01)
            elif ev == "cancel" and running:
                t = tasks[rng.choice(running)]
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
            elif ev == "commit" and pending is not None and self.ready(ca, pending) is not None:
                ca.commit_anchor(self.ready(ca, pending))
                committed.add(pending)
                pending = None
            self.other_prunes(cb)
            self.assertIn(ca.active, self.s.anchors, (step, ev))
            if pending is not None and self.ready(ca, pending) is not None:
                self.assertIn(self.ready(ca, pending), self.s.anchors, (step, ev, "a ready pending reply pruned"))
        for g in self.gates.values():
            if not g.done():
                g.set_result(True)
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        if pending is not None and self.ready(ca, pending) is not None:
            ca.commit_anchor(self.ready(ca, pending))
        self.other_prunes(cb)
        self.assertEqual(set(self.s.anchors), {ca.active, cb.active}, "a pin outlived its prepare")

    def test_s5_prune_retry_state_stays_bounded_behind_one_pinned_anchor(self):
        """Game A stays on its old anchor (pinned: active), game B commits 19 newer anchors, each far_done scheduling
        prune(its anchor): live prune timers and ready thresholds stay bounded (each keep_from kept its own timer
        forever); B's older anchors go; once A moves on its old anchor goes too and no prune timer stays armed."""
        s = self.s
        s.prune_delay = s.prune_recheck = 0.01

        async def run():
            loop = asyncio.get_running_loop()
            ca, cb = Conn(), Conn()
            ca.__dict__.update(active=self.anchor().id, anchor_pins={}, preparing_aid=None, held=set())
            cb.__dict__.update(active=None, anchor_pins={}, preparing_aid=None, held=set())
            s.connections = {ca, cb}

            def timers():
                return [t for t in loop._scheduled if not t.cancelled()
                        and "prune" in getattr(t._callback, "__qualname__", "").lower()]
            peak = peak_ready = 0
            for _ in range(19):
                cb.active = self.anchor().id
                s.schedule_prune(cb.active)
                await asyncio.sleep(0.004)
                peak = max(peak, len(timers()))
                peak_ready = max(peak_ready, len(getattr(s, "_prune_ready", ())))
            for _ in range(20):
                await asyncio.sleep(0.005)
                peak = max(peak, len(timers()))
                peak_ready = max(peak_ready, len(getattr(s, "_prune_ready", ())))
            self.assertLessEqual(peak, 4, f"{peak} prune timers live behind one pinned anchor")
            self.assertLessEqual(peak_ready, 3)
            self.assertEqual(set(s.anchors), {ca.active, cb.active})
            ca.active = cb.active               # A moves on: the one recheck prunes its old anchor
            await h_until(lambda: set(s.anchors) == {cb.active}, "A's old anchor pruned")
            await h_until(lambda: not timers(), "no prune timer left armed")

        async def h_until(cond, what):
            await self.h.until(cond, what)
        asyncio.run(run())


class CallerSignatures(unittest.TestCase):
    """Codex r259c S6: tools/portcheck/farfail.py called Server._tile_done(key, future), the signature before the
    lease (TypeError on this branch before the replay was recorded). Every caller passes the lease or goes through
    farfail.tile_done, which works on a lease tree and on a dev tree."""
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")

    def test_every_tile_done_caller_passes_the_lease(self):
        import ast
        import glob
        files = sorted(set(glob.glob(os.path.join(self.ROOT, "server", "*.py"))
                           + glob.glob(os.path.join(self.ROOT, "server", "tests", "*.py"))
                           + glob.glob(os.path.join(self.ROOT, "tools", "**", "*.py"), recursive=True)))
        bad = []
        for p in files:
            try:
                tree = ast.parse(open(p, encoding="utf-8").read())
            except (SyntaxError, UnicodeDecodeError):
                continue
            # (farfail.tile_done itself makes a dev tree's two-argument call when the server has no lease table)
            exempt = {n for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "tile_done"
                      and p.endswith(os.path.join("portcheck", "farfail.py")) for n in ast.walk(f)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node not in exempt and \
                        node.func.attr == "_tile_done" and not any(isinstance(a, ast.Starred) for a in node.args):
                    # (ck, fut, lease) on an instance; through the class (`Server._tile_done(srv, ...)`, `S` bound to
                    # earthd.Server: a capitalised receiver name) self is passed too
                    recv = node.func.value
                    name = recv.id if isinstance(recv, ast.Name) else recv.attr if isinstance(recv, ast.Attribute) \
                        else ""
                    want = 4 if name[:1].isupper() else 3
                    if len(node.args) + len(node.keywords) != want:
                        bad.append(f"{os.path.relpath(p, self.ROOT)}:{node.lineno}")
        self.assertEqual(bad, [])

    def test_farfail_tile_done_on_a_lease_tree_and_a_dev_tree(self):
        sys.path.insert(0, os.path.join(self.ROOT, "tools", "portcheck"))
        self.addCleanup(sys.path.remove, os.path.join(self.ROOT, "tools", "portcheck"))
        import farfail
        self.assertTrue(hasattr(farfail, "tile_done"), "farfail has no lease-aware tile_done")
        h = Harness(self)
        self.addCleanup(h.close)
        s = h.s
        s.anchors.clear()                   # (farfail's anchor is not in server.anchors)
        tile = ff.Tile(1, 3, 0)
        ck = s.far_ck(1, tile.key)
        info = h.info(ck, tile, 1)
        fut = concurrent.futures.Future()
        fut.set_result(info)
        farfail.tile_done(s, ck, fut)
        self.assertIs(s.tiles[ck], info)
        self.assertEqual((s.far_owner, s.tile_inflight), ({}, {}))
        calls = []
        dev = SimpleNamespace(_tile_done=lambda *a: calls.append(a))     # (a dev tree: no lease table)
        farfail.tile_done(dev, ck, fut)
        self.assertEqual(calls, [(ck, fut)])



class SlotRefusalAndIntent(unittest.TestCase):
    """Codex r259h, invariant B per SLOT: a refusal arms ONE bounded wake for the slot (not one per streamer task),
    every attempt counts (refused, raised, or fresh at a size another viewer still finds short) and only an event resets
    the count, wherever the record is (idle or leased); a log line and a terminal drop say what happened to the current
    record and go through the ordinary eviction (S1 shared backoff, S2 false "sent" and tiles.pop shortcuts, S3 an idle
    record's region event at the cap, S4 the first viewer's size and uncounted failures)."""
    harness = WholeInvariant.harness
    cache = WholeInvariant.cache
    refusing = staticmethod(RefusalRearm.refusing)

    def setUp(self):
        fast.require_far_lease("far owner tests")
        self.h = None

    def tearDown(self):
        if self.h is not None:
            self.h.close()

    def test_s1_three_streamers_share_one_backoff_per_slot(self):
        """Three games collect the same slot (its name reclaimed), each starting a little later, every restamp refused:
        the refusals stay RENEW_REFUSED_MAX in all, spaced by the doubling wait (each streamer's renewal admitted a new
        task while the first slept, the third one dropped the record before any wait was over); no "cached record
        sent"; at most one ERROR per game."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 6, 1)
        key = tile.key
        ck = h.ck = s.far_ck(1, key)
        mx = getattr(earthd, "RENEW_REFUSED_MAX", 3)
        refused = []

        def refuse(*a, **k):
            refused.append(time.monotonic())
            return RaisingPool("before").submit(*a, **k)

        async def run():
            loop = s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            s.matslots.release(ck)
            fars = []
            for _ in range(3):
                done = loop.create_future()
                done.set_result(info)
                far = earthd.msgs.FarState(earthd._far_cfg())
                far.set_desired({key: tile})
                far.set_inflight({ck: (done, tile)})
                fars.append(far)
            conn = SimpleNamespace(send=lambda m: None, slot_holds={})
            real, s.tile_pool = s.tile_pool, SimpleNamespace(submit=refuse)
            try:
                with mock.patch.object(earthd, "RENEW_REFUSED_S", 0.05, create=True), \
                        self.assertLogs(earthd.log, "WARNING") as logs:
                    t0 = time.monotonic()
                    while time.monotonic() - t0 < 3.0 and len(refused) <= 3 * mx:
                        live = fars[:1 + int((time.monotonic() - t0) / 0.008)]
                        for far in live:
                            far.collect(conn, s, 1, False, "", True)
                        if len(live) == 3 and all(key in f.failed or not f.is_inflight(ck) for f in fars):
                            break
                        await asyncio.sleep(0.002)
            finally:
                s.tile_pool = real
            self.assertEqual(len(refused), mx, f"{len(refused)} refused restamps of one slot")
            for i in range(1, mx):
                self.assertGreaterEqual(refused[i] - refused[i - 1], 0.05 * 2 ** (i - 1) * 0.9,
                                        f"refusal {i + 1} came before the slot's backoff was over")
            self.assertEqual([line for line in logs.output if "cached record sent" in line], [])
            errors = [line for line in logs.output if line.startswith("ERROR")]
            self.assertLessEqual(len(errors), 3, errors)
            self.assertEqual((s.far_owner, s.renewing), ({}, set()))
        asyncio.run(run())

    def test_s2_failed_writer_with_a_reclaimed_name_is_not_logged_sent(self):
        """A stale record's writer failed and the record's name was reclaimed: collect renews it before it can be sent,
        so "the cached record sent" is not logged then; once the renewal gives a record with its name, it is sent."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 6, 2)
        key = tile.key
        ck = h.ck = s.far_ck(1, key)
        info = self.cache(ck, tile)
        s.matslots.release(ck)
        failed = concurrent.futures.Future()
        failed.set_exception(OSError("re-render failed"))
        renewal = concurrent.futures.Future()
        asked = []
        s.renew_slot = lambda *a: asked.append(a) or renewal
        far = earthd.msgs.FarState(earthd._far_cfg())
        far.set_desired({key: tile})
        far.set_inflight({ck: (failed, tile)})
        sent = []
        conn = SimpleNamespace(send=sent.append, slot_holds={}, tex_short=lambda info, t: False)
        with self.assertLogs(earthd.log, "DEBUG") as logs:
            earthd.log.debug("(marker)")
            far.collect(conn, s, 1, False, "", True)
        self.assertEqual([line for line in logs.output if "cached record sent" in line], [],
                         "a record that could not be sent was logged as sent")
        self.assertEqual(len(asked), 1)
        self.assertEqual(sent, [])
        renewed = s.tiles[ck] = dataclasses.replace(info, material=s.matslots.take(ck))
        renewal.set_result(renewed)
        far.collect(conn, s, 1, False, "", True)
        self.assertEqual([m.get("type") for m in sent], ["far_tile"])

    def drop_checks(self, h, ck, rev):
        s = h.s
        self.assertNotIn(ck, s.tiles)
        self.assertEqual(s.tex_rev.get(ck), rev + 1, "the dropped record's texture name would be used again")
        self.assertNotIn(ck, s.degraded)
        self.assertTrue(any(c == ck and p.endswith("_r%d.dds" % rev) for p, c in s.delete_queue)
                        or any(c == ck for p, c in h.deleted), "the dropped record's files were never queued")

    def test_s2_terminal_and_rebuild_drop_through_eviction(self):
        """The RENEW_REFUSED_MAX-th refusal and the native renewal rebuild drop the record as an eviction does: its
        texture revision counted (a later build never reuses a name the game cached), its files queued for the paced
        delete (left alone while the slot is written again), degraded bookkeeping cleared."""
        h = self.harness()
        s = h.s
        h.deleted = []
        real_q = s.queue_delete
        s.queue_delete = lambda paths, ck=None: (h.deleted.extend((p, ck) for p in list(paths)), None)[1]
        tile = ff.Tile(1, 6, 3)
        ck = h.ck = s.far_ck(1, tile.key)
        mx = getattr(earthd, "RENEW_REFUSED_MAX", 3)

        def cached(rev):
            info = self.cache(ck, tile)
            s.tiles[ck] = info = dataclasses.replace(info, rev=rev, texture=s.texture_name(*ck, rev), stale=True)
            s.degraded.add(ck)
            s.matslots.release(ck)
            return info

        async def run():
            loop = s.loop = asyncio.get_running_loop()
            cached(2)
            s.__dict__.setdefault("renew_refused", {})[ck] = mx - 1
            with self.assertRaises(RuntimeError):
                await s._renew_refused(ck, OSError("refused"))
            self.drop_checks(h, ck, 2)
            h.deleted.clear()
            s.tex_rev.pop(ck, None)
            cached(4)
            h.open_all()
            work = earthd.matslotsmod.rebuild_renewal(s, ck, h.anchor, tile, loop)
            self.drop_checks(h, ck, 4)
            await asyncio.wrap_future(work) if isinstance(work, concurrent.futures.Future) else await work
        try:
            asyncio.run(run())
        finally:
            s.queue_delete = real_q

    def test_s2_every_eviction_advances_the_revision_even_at_zero(self):
        """Round 15 S2 (Codex r259p): a texture path the game may have cached is never written again with other bytes.
        A FRESH revision-zero record (not stale, rev 0, no region pending) evicted by the LRU pass (_evict_tile) or
        dropped by a renewal (_drop_record) advances tex_rev all the same: restore may pick another size from the cache
        and a renewal rebuild another size, so the next build must not reuse far_<aid>_<key>.dds; the old files are
        queued for the paced delete."""
        h = self.harness()
        s = h.s
        h.deleted = []
        s.queue_delete = lambda paths, ck=None: (h.deleted.extend((p, ck) for p in list(paths)), None)[1]
        for n, drop in enumerate((s._evict_tile, s._drop_record)):
            tile = ff.Tile(1, 6, 10 + n)
            ck = h.ck = s.far_ck(1, tile.key)
            info = self.cache(ck, tile)
            self.assertEqual((info.stale, info.rev, info.cm_pending), (False, 0, frozenset()))
            old = s.texture_name(*ck, s.tex_rev.get(ck, 0))
            drop(ck)
            self.assertNotIn(ck, s.tiles)
            self.assertEqual(s.tex_rev.get(ck), 1, f"{drop.__name__}: a fresh rev-0 record's name would be used again")
            self.assertNotEqual(s.texture_name(*ck, s.tex_rev[ck]), old)
            self.assertTrue(any(c == ck and p.endswith(old) for p, c in h.deleted),
                            f"{drop.__name__}: the evicted record's files were never queued")

    def test_s3_an_idle_records_region_event_at_the_cap_renders(self):
        """A record at RETEX_REPEAT with nothing writing it, a region's correction then ready and changed
        (_cm_settle(changed=True), an event): it is rendered again (the reset only reached a lease: _retex_pick dropped
        it at the cap)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 8, 1)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        rk = (3, 4)

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            info.retex_repeat, info.cm_pending = earthd.RETEX_REPEAT, frozenset({rk})
            s._retex_next = 0
            s._cm_settle(ck, rk, True)
            await h.entered_n("build", ck, 1)
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the re-render done")
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_s3_a_region_ready_during_the_render_restarts_the_count(self):
        """The render's record was made without a region that turned ready (and changes it) while it ran: _tile_done
        settles it (an event) and then did the repeat accounting, which put the count back at the cap (a stale new
        record counted as a repeat): the region's re-render never ran."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 8, 2)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        rk = (5, 6)
        s._region_status = lambda r: True if r == rk else None

        async def run():
            s.loop = asyncio.get_running_loop()
            info = self.cache(ck, tile)
            info.stale, info.retex_repeat = True, earthd.RETEX_REPEAT - 1
            h.cm_pending = frozenset({rk})
            s._retex_next = 0
            s.retex_request(ck)
            w = await h.entered_n("build", ck, 1)
            s._cm_ready(rk, True)               # (the region's report while it renders: an event for this render)
            h.open(w)                           # (its record: made without the region, ready now)
            await h.entered_n("build", ck, 2)
            h.cm_pending = frozenset()          # (the re-render's record: its region is in)
            h.open_all()
            await h.until(lambda: not s.far_owner and not s.retex_busy, "the re-render done")
        asyncio.run(run())
        self.assertEqual(h.violations, [])

    def test_s4_a_shared_tile_renders_at_its_largest_viewers_size(self):
        """A global tile two games show from different anchors, the second needing a larger texture: the live re-render
        (anchored on the first viewer) renders at the larger size, or the second game's size check found it short
        after every fresh render and asked again."""
        h = self.harness()
        s = h.s
        s.anchors[2] = SimpleNamespace(id=2, lat=0.0, lon=0.0)
        tile = ff.GTile(9, 10, 11, 3, (0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0), 1000.0)
        ck = h.ck = s.far_ck(1, tile.key)
        self.assertEqual(ck[0], earthd.GLOBAL_AID)
        c1 = h.connect(shown=[ck])
        c2 = h.connect(shown=[ck])
        c2.active = 2
        s.connections = [c1, c2]           # (in this order: the pump anchors the render on the first viewer)
        s.tile_tex_px = lambda anchor, t: {1: 256, 2: 1024}[anchor.id]
        rendered = []

        def render_tile(anchor, t, px, pending):
            rendered.append(px)
            raise earthd.imagerymod.ImageryError("no photos here")
        s.render_tile = render_tile
        s.make_tile = lambda anchor, t, prev=None: earthd.Server._retexture(s, anchor, t, prev)

        async def run():
            s.loop = asyncio.get_running_loop()
            self.cache(ck, tile).stale = True
            s._retex_next = 0
            s.retex_request(ck)
            await h.until(lambda: rendered and not s.far_owner and not s.retex_busy, "the re-render done")
        asyncio.run(run())
        self.assertEqual(rendered[:1], [1024], "rendered at the first viewer's size, short for the other")

    def test_s4_failed_renders_count_toward_the_cap(self):
        """Every live re-render raises (a hard worker error) while the periodic size check (an observation) marks the
        lease: the attempts stop at RETEX_REPEAT (the error branch asked again without counting: forever)."""
        h = self.harness()
        s = h.s
        tile = ff.Tile(1, 8, 3)
        ck = h.ck = s.far_ck(1, tile.key)
        h.connect(shown=[ck])
        gate, renders = threading.Semaphore(0), []

        def make_tile(anchor, tile_, prev=None):
            renders.append(1)
            if not gate.acquire(timeout=WAIT_S):
                h.timeouts.append("render")
                raise AssertionError("render gate not opened")
            raise OSError("worker died")
        s.make_tile = make_tile

        async def run():
            s.loop = asyncio.get_running_loop()
            self.cache(ck, tile).stale = True
            s._retex_next = 0
            try:
                s.retex_request(ck)
                n = 0
                while n < 10:
                    t0 = time.monotonic()
                    while len(renders) == n and time.monotonic() - t0 < 0.4:
                        await asyncio.sleep(0.002)
                    if len(renders) == n:
                        break
                    n += 1
                    lease = s.far_owner.get(ck)
                    s.far_stale(ck, s.tiles[ck], pump=False)
                    gate.release()
                    await h.until(lambda: s.far_owner.get(ck) is not lease, "the render done")
                self.assertEqual(n, earthd.RETEX_REPEAT, f"{n} failed renders: failures not counted")
            finally:
                gate.release(20)
        asyncio.run(run())


class RetirementAndHandoff(unittest.TestCase):
    """Codex r259h, invariant A: a pinned anchor is known to retirement before it enters s.anchors (S5: a slow
    prepare's anchor missed the only far_done prune that could retire it), and a pin goes only once its handoff really
    happened (nit: anchor_ready refused by the transport; a commit raising before `active` was set)."""
    LAT, LON = AnchorPinLifetime.LAT, AnchorPinLifetime.LON
    Writer = AnchorPinLifetime.Writer
    setUp = AnchorPinLifetime.setUp
    conn = AnchorPinLifetime.conn
    anchor = AnchorPinLifetime.anchor
    msg = AnchorPinLifetime.msg
    ready = staticmethod(AnchorPinLifetime.ready)

    def test_s5_a_slow_prepares_anchor_is_retired_later(self):
        """A prepares its first anchor slowly (pinned, not inserted); B commits a newer one and its far_done schedules
        prune(B's): A commits, then leaves; A's anchor goes at a recheck (schedule_prune skipped: nothing older was in
        s.anchors, so nothing ever retired it while B stayed settled)."""
        s = self.s
        s.prune_delay = s.prune_recheck = 0.01

        async def run():
            ca, cb = self.conn(None), self.conn(None)
            task = asyncio.ensure_future(ca.prepare_anchor(self.msg(1, "rebase")))
            await asyncio.sleep(0.01)
            (x,) = self.gates
            self.assertNotIn(x, s.anchors)
            cb.active = self.anchor().id
            self.assertLess(x, cb.active)
            s.schedule_prune(cb.active)
            await asyncio.sleep(0.05)               # (the prune pass ran: x not inserted yet)
            self.gates[x].set_result(True)
            await task
            self.assertEqual(self.ready(ca, 1), x)
            ca.commit_anchor(x)
            await asyncio.sleep(0.03)
            self.assertIn(x, s.anchors)             # (A's active anchor)
            ca.anchor_pins.clear()                  # A leaves (Connection.close)
            s.connections.discard(ca)
            await self.h.until(lambda: x not in s.anchors, "the slow prepare's anchor retired")
            self.assertIn(cb.active, s.anchors)
        asyncio.run(run())

    def test_nit_a_reply_the_transport_refused_keeps_no_pin(self):
        """send() returned False for anchor_ready (the transport refused it): the request did not hand its anchor to
        the game, so its pin goes at its end (done was set before the send)."""
        async def run():
            a = self.anchor()
            ca = self.conn(a.id)
            ca.send = lambda m: (ca.out.append(m), m.get("type") != "anchor_ready")[1]
            await ca.prepare_anchor(self.msg(1, "view"))
            self.assertIsNotNone(self.ready(ca, 1))
            self.assertEqual(ca.anchor_pins, {}, "a reply never delivered kept its anchor pinned")
        asyncio.run(run())

    def test_nit_a_commit_that_raises_before_active_keeps_the_pin(self):
        """commit_anchor raising in the frame conversion (before `active` is set): the anchor stays pinned (popped
        before the lookup, it was neither pinned nor active)."""
        async def run():
            a = self.anchor()
            ca = self.conn(a.id)
            await ca.prepare_anchor(self.msg(1, "view"))
            v = self.ready(ca, 1)
            ca.shown = {(a.id, "k"): (0.0, 0.0, 1.0, 1.0)}
            with mock.patch.object(earthd.farfield, "transform_bbox", side_effect=RuntimeError("frame")):
                with self.assertRaises(RuntimeError):
                    ca.commit_anchor(v)
            self.assertEqual(ca.active, a.id)
            self.assertIn(v, ca.anchor_pins, "a failed commit left its anchor neither pinned nor active")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
