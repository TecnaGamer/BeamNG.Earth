"""Far-tile slot ownership with Winter off (tq259; Codex d258-winter / r242c #1, #2, #3a): deterministic schedules over
the production Server methods, the writers (make_tile, the bulk restore's native driver) replaced by fakes that block on
barriers and write real files, so each schedule pins one interleaving. Invariants checked after every schedule:
  I1 one writer: at most one producer writes a slot's files at any instant;
  I2 tracked: while a producer runs, a request for its slot joins it (never a second producer);
  I3 published files stay: a queued delete never removes a file a later producer wrote for the same slot;
  I4 liveness: every request resolves (a restore that misses hands its waiters to a build).
Seeded variants vary the order of independent events (which bypass asks, shield or not, hit or miss, batch size)."""
import asyncio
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

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import fast  # noqa: E402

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
        self.gates = {}                 # writer id -> threading.Event
        self.auto = set()               # kinds that go at once
        self.ids = itertools.count(1)
        self.cm_pending = frozenset()
        self.restore_hit = {}           # ck -> bool (default True)
        s.make_tile = self.make_tile
        self.conn = None

    def close(self):
        for g in list(self.gates.values()):
            g.set()
        self.s.tile_pool.shutdown(wait=True)
        self.s.hm_pool.shutdown(wait=True)
        self.s.restore_pool.shutdown(wait=True)
        pool = getattr(self.s, "_delete_pool", None)
        if pool is not None:
            pool.shutdown(wait=True)
        self.tmp.cleanup()

    def connect(self, shown=(), queue=()):
        c = Conn()
        c.__dict__.update(active=1, far=FakeFar(shown, queue), view_focus=(0.0, 0.0), lod_ramp=1.0,
                          map_view=False, map_open=False, slot_holds={}, sent_msgs=[], closing=False,
                          credits=SimpleNamespace(poke=lambda c: None), wake=asyncio.Event())
        c.send = c.sent_msgs.append
        self.s.connections.append(c) if isinstance(self.s.connections, list) else self.s.connections.add(c)
        self.conn = c
        return c

    # --- the fake writers -------------------------------------------------------------------------------------
    def _enter(self, kind, ck):
        wid = next(self.ids)
        gate = threading.Event()
        if kind in self.auto:
            gate.set()
        with self.lock:
            others = self.active.setdefault(ck, set())
            if others:
                self.violations.append(f"I1: {kind} writer {wid} of {ck} while {sorted(others)} write")
            others.add(wid)
            self.gates[wid] = gate
            self.entered.append((kind, ck, wid))
        return wid, gate

    def _leave(self, ck, wid):
        with self.lock:
            self.active[ck].discard(wid)

    def _write(self, ck, wid):
        s = self.s
        paths = [s.tile_name(*ck), s.texture_name(*ck, s.tex_rev.get(ck, 0))]
        for name in paths:
            p = os.path.join(s.out_dir, name)
            with open(p + ".tmp", "wb") as f:
                f.write(b"writer %d" % wid)
            os.replace(p + ".tmp", p)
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
            if not gate.wait(WAIT_S):
                raise AssertionError("build gate not opened")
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
                if not gate.wait(WAIT_S):
                    raise AssertionError("restore gate not opened")
                if self.restore_hit.get(ck, True):
                    self._write(ck, wid)
                    infos[ck] = self.info(ck, t, wid)
            finally:
                self._leave(ck, wid)
        post = self.gates.setdefault(("post", tuple(keys)), threading.Event())
        if "post" in self.auto:
            post.set()
        if not post.wait(WAIT_S):
            raise AssertionError("restore post gate not opened")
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

    def open_all(self):
        self.auto.update(("build", "restore", "post"))
        for g in list(self.gates.values()):
            g.set()

    def files_of(self, ck, info):
        s = self.s
        return [os.path.join(s.out_dir, s.tile_name(*ck)), os.path.join(s.out_dir, info.texture)]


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
        h.auto.add("post")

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
                go_unlink.wait(WAIT_S)
            return remove(path)
        s._remove = slow_remove

        async def run():
            s._deleting = True
            self.evict(ck, tile)
            s._deleting = False
            s.queue_delete([])
            await h.until(at_unlink.is_set, "the delete worker at its unlink")
            h.auto.add("build")
            req = s.tile(h.anchor, tile, shield=shield)
            await asyncio.sleep(0.05)       # (time for a build admitted now to write and publish)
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


if __name__ == "__main__":
    unittest.main()
