"""base_refresh (detail mode) never re-renders a block's base photo in a loop (tq548). The block's photo is made again
while it is stale (base_stale) and this process says its data is here (Server.base_ready); the render, in the block
process, may still find something missing there (its pending: GEN_PENDING, PHOTO_ROADS_PENDING) and the block stays
stale. The same pending set back with nothing new is no progress: the block waits (info["baseRetryAt"]: 5 s doubling to
300 s), and waits no longer once something changed (another pending set, its data here again after it was not, a new
mark on the block, the snow, another anchor). It only schedules: the render's photo and pending pass through as they
are. Before tq548 the start block was rendered again at every pose: 464 renders in 11 min (~0.85/s), the block process
busy, 2026-12-15 run12. A fake server; time from an injected clock (no sleeps)."""
import asyncio
import concurrent.futures
import itertools
import os
import sys
import unittest
from collections import deque
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import earthd  # noqa: E402
import genground  # noqa: E402
import surface as surfacemod  # noqa: E402

GEN, ROADS = genground.GEN_PENDING, surfacemod.PHOTO_ROADS_PENDING
KEY, KEY2 = (1, 0.0, 0.0), (1, 1024.0, 0.0)


class Clock:
    """In tenths of a second (exact sums): t = 1000 + n / 10."""
    def __init__(self):
        self.n = 0

    @property
    def t(self):
        return 1000.0 + self.n / 10

    @t.setter
    def t(self, v):
        self.n = round((v - 1000.0) * 10)

    def __call__(self):
        return self.t


class BaseRefreshBackoff(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.ready = True                       # this process's base_ready
        self.pending = {KEY: [frozenset({GEN})], KEY2: [frozenset({GEN})]}   # each render's pending (the last repeats)
        self.renders = []                       # (time, key, name, pending)
        self.sent = []
        anchor = NS(id=1)
        stale = getattr(earthd, "BaseStale", set)()
        s = NS(base_stale=stale, base_skipped=set(), base_pending={KEY: frozenset({GEN}), KEY2: frozenset({GEN})},
               imagery=object(), near_visual="detail", anchors={1: anchor}, layout=NS(block=1),
               hm={KEY: {"base": "hm_base_r0.jpg"}, KEY2: {"base": "hm2_base_r0.jpg"}},
               hm_committed=deque([KEY]), hm_sent=deque([KEY]),
               base_rev=itertools.count(1), photo_pool=object(), block_pools=None, snow_gen=0, base_px=1024,
               vfs_dir="v", note_base=lambda *a: None)
        s.base_stale.add(KEY)
        s.base_stale.add(KEY2)
        s.base_ready = lambda a, cx, cy: self.ready
        s.base_name = lambda key, rev=0: f"hm_{key[1]:.0f}_base_r{rev}.jpg"
        s._base_from_revisit = lambda *a, **k: (None, None)
        s.base_revisit_key = lambda *a, **k: None

        def elsewhere(anchor, cx, cy, pool, photo, plain, rev, snow=None):
            key = (anchor.id, cx, cy)
            seq = self.pending[key]
            got = seq.pop(0) if len(seq) > 1 else seq[0]
            name = s.base_name(key, rev)
            self.renders.append((self.clock.t, key, name, got))
            earthd.Server._base_kept(s, anchor, cx, cy, set(got))      # (as _base_in after the block process)
            return name
        s._base_elsewhere = elsewhere
        s.hm_pool = concurrent.futures.ThreadPoolExecutor(1)
        self.addCleanup(s.hm_pool.shutdown)
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.tasks = []
        self.conn = NS(s=s, base_busy=False, loop=self.loop, send=self.sent.append,
                       spawn=lambda c: self.tasks.append(self.loop.create_task(c)), vel=(0.0, 0.0), focus=(0.0, 0.0),
                       predicted_block=None, predicted_chain=[])
        self.s = s
        for p in (mock.patch.object(earthd.fast, "require", lambda *a: None),
                  mock.patch.object(earthd.Server, "base_snow", lambda *a: None),
                  mock.patch.object(earthd.Server, "_snow_block_since", lambda *a: False),
                  mock.patch.object(earthd, "_base_clock", self.clock, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def pose(self, dt=0.1):
        """One pose: base_refresh, its render to the end; then dt s pass."""
        earthd.Connection.base_refresh(self.conn, 1)
        self.drain()
        self.clock.n += round(dt * 10)

    def drain(self):
        """The refresh spawned, to its end (none: nothing to run)."""
        if self.tasks:
            self.loop.run_until_complete(asyncio.gather(*self.tasks))
        self.tasks.clear()

    def times(self, key=KEY):
        return [round(t - 1000.0, 3) for t, k, *_ in self.renders if k == key]

    def run_for(self, seconds, dt=0.1):
        for _ in range(int(round(seconds / dt))):
            self.pose(dt)

    # --- the loop ---------------------------------------------------------------------------------------------------
    def test_no_progress_renders_at_most_twice(self):
        """base_ready True and every render back with the same pending: 50 poses in 5 s, at most 2 renders (before:
        one a pose)."""
        self.run_for(4.9)
        self.assertLessEqual(len(self.renders), 2, self.times())
        self.assertIn(KEY, self.s.base_stale, "the block stays stale: only its next try waits")

    def test_backoff_doubles_to_its_cap(self):
        """No progress for good: the waits 5, 10, 20, ... s, at most 300 s."""
        self.run_for(1300, dt=1.0)
        t = self.times()
        gaps = [b - a for a, b in zip(t, t[1:])]
        self.assertEqual(gaps, [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0, 300.0][:len(gaps)], t)
        self.assertEqual(len(gaps), 9, t)

    # --- the resets -------------------------------------------------------------------------------------------------
    def test_pending_change_is_progress(self):
        """Another pending set back: no wait (the next pose renders again); the same one after that waits 5 s again,
        not the doubled wait."""
        self.pending[KEY] = [frozenset({GEN}), frozenset({GEN}), frozenset({ROADS})]
        self.run_for(10.0)                      # r1 at 0 (GEN: no progress, waits 5 s), r2 at 5 (GEN again: 10 s)
        self.clock.t = 1000.0 + 15.0
        self.pose()                             # r3 at 15: ROADS, changed: no wait
        self.pose()                             # r4 at 15.1: ROADS again: waits 5 s, from its start
        self.run_for(4.8)
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 15.1], self.times())
        self.run_for(0.3)
        self.assertAlmostEqual(self.times()[-1], 20.1, delta=0.11, msg=self.times())

    def test_progress_clears(self):
        """Nothing pending back: the block is final (no longer stale), no wait kept for it."""
        self.pending[KEY] = [frozenset({GEN}), frozenset()]
        self.run_for(5.5)
        self.assertEqual(self.times(), [0.0, 5.0])
        self.assertNotIn(KEY, self.s.base_stale)
        self.assertNotIn("baseRetryAt", self.s.hm[KEY])
        self.assertFalse(getattr(self.s, "base_backoff", {}), "nothing left to back off")

    def test_data_here_again_resets(self):
        """Its data not here (base_ready False) and then here again: rendered within a second, whatever the wait."""
        self.run_for(80.0, dt=1.0)              # renders at 0, 5, 15, 35, 75: the next wait 80 s
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 35.0, 75.0])
        self.ready = False
        self.run_for(10.0, dt=0.5)
        self.assertEqual(len(self.renders), 5, "never rendered while its data is not here")
        self.ready = True
        start = self.clock.t
        self.run_for(1.5, dt=0.1)
        self.assertEqual(len(self.renders), 6, self.times())
        self.assertLessEqual(self.renders[-1][0] - start, 1.1, "within the probe's second")

    def test_new_mark_resets(self):
        """Something else marks the block stale again (a snow change, a size change, the imagery analyses: any
        base_stale.add) while it waits: rendered within a second."""
        self.run_for(40.0, dt=1.0)              # 0, 5, 15, 35: the next wait 40 s
        n = len(self.renders)
        self.s.base_stale.add(KEY)
        start = self.clock.t
        self.run_for(1.5)
        self.assertEqual(len(self.renders), n + 1, self.times())
        self.assertLessEqual(self.renders[-1][0] - start, 1.1)

    def test_snow_generation_resets(self):
        self.run_for(40.0, dt=1.0)
        n = len(self.renders)
        self.s.snow_gen += 1
        self.run_for(1.5)
        self.assertEqual(len(self.renders), n + 1, self.times())

    def test_another_block_never_waits(self):
        """A block waiting never delays another one: the next block handed out renders at the next pose."""
        self.s.hm_sent = deque([KEY2])
        self.pose()
        self.pose()
        self.pose()
        self.assertEqual([k for _, k, *_ in self.renders], [KEY, KEY2], self.renders)
        self.run_for(2.0)
        self.assertEqual(len(self.renders), 2)

    def test_another_anchor_never_waits(self):
        """The same place under a new anchor (a teleport back): its block is a key of its own, rendered at once."""
        self.run_for(1.0)
        a2, k3 = NS(id=2), (2, 0.0, 0.0)
        self.s.anchors[2] = a2
        self.s.hm[k3] = {"base": "x"}
        self.s.base_pending[k3] = frozenset({GEN})
        self.s.base_stale.add(k3)
        self.pending[k3] = [frozenset({GEN})]
        self.s.hm_committed, self.s.hm_sent = deque([k3]), deque([k3])
        earthd.Connection.base_refresh(self.conn, 2)
        self.drain()
        self.assertEqual([k for _, k, *_ in self.renders], [KEY, k3], self.renders)

    def test_schedule_only(self):
        """The render's photo and pending pass through untouched: the block's base, its message and base_pending are
        the render's, as without the wait."""
        self.run_for(6.0)
        self.assertEqual(len(self.renders), 2)
        _, _, name, got = self.renders[-1]
        self.assertEqual(self.s.hm[KEY]["base"], name)
        self.assertEqual(self.s.base_pending[KEY], got)
        self.assertEqual(self.sent[-1]["base"], f"v/{name}")
        self.assertEqual([m["base"] for m in self.sent], [f"v/{n}" for _, _, n, _ in self.renders])


if __name__ == "__main__":
    unittest.main()
