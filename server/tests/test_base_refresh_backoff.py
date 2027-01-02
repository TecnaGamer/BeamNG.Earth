"""base_refresh (detail mode) never re-renders a block's base photo in a loop (tq548). The block's photo is made again
while it is stale (base_stale) and this process says its data is here (Server.base_ready); the render, in the block
process, may still find something missing there (its pending: GEN_PENDING, PHOTO_ROADS_PENDING) and the block stays
stale. The same pending set back with nothing new is no progress: the block waits (info["baseRetryAt"]: 5 s doubling to
60 s), and waits no longer once something changed (another pending set, its data here again after it was not, a new
mark on the block, the snow, the photo size, another anchor, the block built again, the block process made again or
replaced), also when the change came during the render. It only schedules: the render's photo and pending pass through as they
are. Before tq548 the start block was rendered again at every pose: 464 renders in 11 min (~0.85/s), the block process
busy, 2026-12-15 run12. A fake server; time from an injected clock (no sleeps)."""
import asyncio
import concurrent.futures
import itertools
import logging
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
        self.during = {}                        # render index (from 0) -> called during that render (before its end)
        self.none_at = set()                    # render indexes back with no photo (a provider has no pixels yet)
        self.sent = []
        self.args = []                          # each render's arguments (but the pool: whether it is the photo pool)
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
            self.args.append((cx, cy, pool is s.photo_pool, list(photo), plain, rev, snow))
            i = len(self.renders)
            self.renders.append((self.clock.t, key, name, got))
            if i in self.during:
                self.during[i]()
            if i in self.none_at:
                return None
            earthd.Server._base_kept(s, anchor, cx, cy, set(got))      # (as _base_in after the block process)
            return name
        s._base_elsewhere = elsewhere
        s.write_base = lambda *a, **k: None     # (here too: no pixels; reached after the block process's None alone)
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
    def test_plan_mode_corrects_only_the_final_photo_of_the_same_block(self):
        info = self.s.hm[KEY]
        info.update(ter="here.ter", layers=["mask"])
        photo = object()
        self.s._photo_revision = mock.Mock(return_value=None)
        original = self.s._base_elsewhere

        def render(*args, **kwargs):
            name = original(*args, **kwargs)
            args[4].append(photo)
            return name
        self.s._base_elsewhere = render
        self.pending[KEY] = [frozenset({GEN}), frozenset()]
        with mock.patch.object(earthd.plancachemod, "CIP_PLANS", True):
            self.pose()
            self.s._photo_revision.assert_not_called()
            self.clock.t = 1005.
            self.pose()
            self.s._photo_revision.assert_called_once_with(KEY, info, photo)

    def test_no_progress_renders_at_most_twice(self):
        """base_ready True and every render back with the same pending: 50 poses in 5 s, one render (at the first
        pose: never none) and the next at 5 s (before: one a pose)."""
        self.run_for(4.9)
        self.assertEqual(self.times(), [0.0])
        self.run_for(0.2)
        self.assertEqual(self.times(), [0.0, 5.0])
        self.assertIn(KEY, self.s.base_stale, "the block stays stale: only its next try waits")

    def test_backoff_doubles_to_its_cap(self):
        """No progress for good: the waits 5, 10, 20, ... s, at most 60 s."""
        self.run_for(400, dt=1.0)
        t = self.times()
        gaps = [b - a for a, b in zip(t, t[1:])]
        self.assertEqual(gaps, [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0, 60.0, 60.0][:len(gaps)], t)
        self.assertEqual(len(gaps), 9, t)
        self.assertEqual(earthd.BASE_BACKOFF_MAX_S, 60.0)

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
        self.run_for(80.0, dt=1.0)              # renders at 0, 5, 15, 35, 75: the next wait 60 s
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

    # --- news during the render (P3a) -------------------------------------------------------------------------------
    def test_mark_during_render_is_news(self):
        """A new mark on the block while it renders (another reason to make it again: snow, analyses, any
        base_stale.add) is news: no wait after that render (the render's own re-mark, _base_kept, is not)."""
        self.during[1] = lambda: self.s.base_stale.add(KEY)     # (in the render at 5 s)
        self.run_for(12.0, dt=1.0)
        self.assertEqual(self.times()[:4], [0.0, 5.0, 6.0, 11.0], self.times())

    def test_size_change_during_render_is_news(self):
        """The photo size changed while the block rendered (set_base_px marks every block): that render was at the old
        size; the block is made again at once, not after its wait."""
        self.during[1] = lambda: earthd.Server.set_base_px(self.s, 2048)
        self.run_for(12.0, dt=1.0)
        self.assertEqual(self.s.base_px, 2048)
        self.assertEqual(self.times()[:4], [0.0, 5.0, 6.0, 11.0], self.times())

    # --- a block built again, the block process made again (P3b) ----------------------------------------------------
    def test_rebuilt_block_starts_over(self):
        """The block built again (a new hm entry, no baseRetryAt): rendered at once (as before) and its next wait is
        BASE_BACKOFF_S again, not its old wait doubled."""
        self.run_for(36.0, dt=1.0)              # 0, 5, 15, 35: the next wait 40 s
        self.s.hm[KEY] = {"base": "rebuilt"}
        self.run_for(10.0, dt=1.0)
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 35.0, 36.0, 41.0], self.times())

    def test_rebuilt_block_starts_over_before_the_probe(self):
        """The same, the block rendered again within the probe's second (no probe since the rebuild)."""
        self.run_for(34.0, dt=1.0)              # 0, 5, 15: the next wait 20 s
        self.pose(0.5)                          # 34: probed (its next at 35), nothing due
        self.s.hm[KEY] = {"base": "rebuilt"}
        self.pose(0.5)                          # rendered at 34.5: the probe not run
        self.run_for(10.0, dt=0.5)
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 34.5, 39.5], self.times())

    def test_block_process_made_again_resets(self):
        """The block process died and was made again (its pool's respawns): its own state gone, every waiting block
        is tried within a second."""
        self.s.photo_pool = NS(respawns=0, rotations=0)
        self.run_for(36.0, dt=1.0)              # 0, 5, 15, 35: the next wait 40 s
        self.s.photo_pool.respawns += 1
        start = self.clock.t
        self.run_for(1.5)
        self.assertEqual(len(self.renders), 5, self.times())
        self.assertLessEqual(self.renders[-1][0] - start, 1.1)
        self.run_for(5.0)                       # (its next wait from BASE_BACKOFF_S: a new process)
        self.assertEqual(self.times()[-2:], [36.0, 41.0], self.times())

    def test_block_process_replaced_resets(self):
        """Another pool in its place: likewise; and one made again during a render is news for that render."""
        self.s.photo_pool = NS(respawns=0, rotations=0)
        self.run_for(36.0, dt=1.0)
        self.s.photo_pool = NS(respawns=0, rotations=0)
        start = self.clock.t
        self.run_for(1.5)
        self.assertEqual(len(self.renders), 5, self.times())
        self.assertLessEqual(self.renders[-1][0] - start, 1.1)
        n = len(self.renders)

        def bump():
            self.s.photo_pool.respawns += 1
        self.during[n] = bump                   # (the render at 41.5: the process made again while it ran)
        self.run_for(11.0, dt=1.0)
        t = self.times()[n - 1:]
        self.assertEqual([b - a for a, b in zip(t, t[1:])], [5.5, 1.0, 5.0], self.times())

    # --- no photo (P3d) ---------------------------------------------------------------------------------------------
    def test_no_photo_ends_the_wait(self):
        """A refresh back with no photo (a provider has no pixels yet: 5 s, its own retry) drops the block's wait:
        the next render back with the same pending waits BASE_BACKOFF_S again, not the old wait doubled."""
        self.none_at.add(2)                     # (the render at 15 s: no photo, tried again at 20)
        self.run_for(30.0, dt=1.0)
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 20.0, 25.0], self.times())
        self.assertIn(KEY, self.s.base_stale)

    def owed(self, fails):
        """KEY's shown photo is owed another for its snow (Server.photo_shown), and its renders fail: before they mark the
        block (fails "early": the render, "snow": its snow's spec) or after they took it off the list ("late")."""
        rec = earthd.Shown("hm_base_r0.jpg", None)
        rec.owed = True
        self.s.photo_shown = {KEY: rec}
        self.s.note_base = lambda key, name: earthd.Server._base_rec(self.s, key, name)
        self.tried = []

        def boom(*a, **k):
            self.tried.append(round(self.clock.t - 1000.0, 3))
            if fails == "late":
                self.s.base_stale.discard(KEY)
            raise RuntimeError("no render")
        if fails == "snow":
            p = mock.patch.object(earthd.Server, "base_snow", boom)
            p.start()
            self.addCleanup(p.stop)
        else:
            self.s._base_elsewhere, self.works = boom, self.s._base_elsewhere
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)
        return rec

    def test_an_owed_photo_that_fails_waits_longer_each_time(self):
        """A refresh that raises, its photo owed: never given up, tried again after 5, 10, 20, ... s, at most 60 s."""
        for fails in ("early", "late", "snow"):
            with self.subTest(fails):
                self.setUp()
                rec = self.owed(fails)
                self.run_for(280, dt=1.0)
                self.assertEqual(self.tried, [0.0, 5.0, 15.0, 35.0, 75.0, 135.0, 195.0, 255.0])
                self.assertTrue(rec.owed and KEY in self.s.base_stale)

    def test_an_owed_photo_that_failed_is_drawn_on_news(self):
        """The snow changed while it waits: tried within a second. Drawn and sent: owed no more, no wait left."""
        self.owed("early")
        self.run_for(40, dt=1.0)
        self.assertEqual(self.tried, [0.0, 5.0, 15.0, 35.0])
        self.s._base_elsewhere, self.s.snow_gen = self.works, 1
        self.pending[KEY] = [frozenset()]
        self.run_for(1.5)
        self.assertEqual(len(self.renders), 1)
        self.assertEqual([m["base"] for m in self.sent], ["v/" + self.renders[0][2]])
        self.assertEqual(self.s.photo_shown[KEY].name, self.renders[0][2])
        self.assertFalse(self.s.photo_shown[KEY].owed or KEY in self.s.base_stale or self.s.base_backoff)

    def test_a_photo_not_owed_that_fails_is_given_up(self):
        """As before: a block listed for its imagery alone goes off the list when its refresh raises."""
        self.owed("early").owed = False
        self.run_for(20, dt=1.0)
        self.assertEqual(self.tried, [0.0])
        self.assertNotIn(KEY, self.s.base_stale)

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


    # --- Codex round 1 (2026-12-15) ---------------------------------------------------------------------------------
    def test_rebuild_during_render_is_news(self):
        """The block built again while it rendered (_hm_done put another hm entry in its place): the render was made
        for the old one; no wait for the new entry after it (before: its first wait, 5 s)."""
        self.during[1] = lambda: self.s.hm.__setitem__(KEY, {"base": "rebuilt"})
        self.run_for(12.0, dt=1.0)
        self.assertEqual(self.times()[:4], [0.0, 5.0, 6.0, 11.0], self.times())

    def test_kept_copy_carries_no_wait(self):
        """A version swap keeping the block (its hm entry copied, dict(old): baseRetryAt with it): the wait was the
        old entry's, so the copy is not held by it (before: the wait dropped, its deadline left on the copy, the block
        untried for the rest of it, news unseen)."""
        self.run_for(36.0, dt=1.0)              # 0, 5, 15, 35: the next try at 75
        old = self.s.hm[KEY]
        self.assertEqual(old.get("baseRetryAt"), 1075.0)
        self.s.hm[KEY] = dict(old)
        self.run_for(2.0)
        self.assertEqual(len(self.renders), 5, self.times())
        self.assertLessEqual(self.times()[-1], 37.1, self.times())

    def test_pending_changed_elsewhere_is_news(self):
        """Another photo of the block (a rebuild's, _base_kept) set another pending set on it while it waits: news,
        tried within a second (before: _base_kept's add was never news, the old wait kept)."""
        self.run_for(6.0, dt=1.0)               # 0, 5: the next try at 15
        earthd.Server._base_kept(self.s, self.s.anchors[1], 0.0, 0.0, {ROADS})
        start = self.clock.t
        self.run_for(1.5)                       # (back with GEN after ROADS: another set, tried again once more)
        self.assertEqual(self.times(), [0.0, 5.0, 6.0, 6.1], self.times())
        self.assertLessEqual(self.renders[2][0] - start, 1.1)

    def test_same_pending_elsewhere_is_not_news(self):
        """The same pending set again (the render's own re-mark, or another photo of it with the same): no news."""
        self.run_for(6.0, dt=1.0)
        earthd.Server._base_kept(self.s, self.s.anchors[1], 0.0, 0.0, {GEN})
        self.run_for(8.0, dt=1.0)
        self.assertEqual(self.times(), [0.0, 5.0], self.times())

    def test_news_at_the_deadline_starts_over(self):
        """The size changed just before the wait ran out (after the last probe): the render at the deadline is the new
        size's, and the next one back with the same pending waits BASE_BACKOFF_S, not the old wait doubled."""
        self.run_for(75.0, dt=1.0)              # 0, 5, 15, 35; probed at 74; due at 75
        earthd.Server.set_base_px(self.s, 2048)
        self.run_for(10.0, dt=1.0)
        self.assertEqual(self.times(), [0.0, 5.0, 15.0, 35.0, 75.0, 80.0], self.times())

    def test_size_alone_during_render_is_news(self):
        """The photo size changed during a render with no mark (the size compared on its own, not through the marks
        set_base_px also makes): no wait set by that render (looked at before any probe could end one), made again
        at the next pose; the one after it at the new size waits."""
        def resize():
            self.s.base_px = 2048
        self.during[1] = resize
        self.run_for(5.1)                       # the render at 5.0 its last pose
        self.assertEqual(self.times(), [0.0, 5.0])
        self.assertNotIn("baseRetryAt", self.s.hm[KEY])
        self.assertNotIn(KEY, self.s.base_backoff)
        self.run_for(6.0)
        self.assertEqual(self.times(), [0.0, 5.0, 5.1, 10.1], self.times())

    def test_size_alone_while_waiting_is_news(self):
        self.run_for(36.0, dt=1.0)              # the next try at 75
        self.s.base_px = 2048
        start = self.clock.t
        self.run_for(1.5)
        self.assertEqual(len(self.renders), 5, self.times())
        self.assertLessEqual(self.renders[-1][0] - start, 1.1)

    def test_messages_and_renders_as_without_the_wait(self):
        """The renders' arguments, the block_base messages, the block's base and base_pending: the same, render for
        render, as with no wait at all (the probe and the wait patched out): the wait only spaces them."""
        self.run_for(16.0)                      # renders at 0, 5, 15
        got = (list(self.args), list(self.sent), self.s.hm[KEY]["base"], self.s.base_pending[KEY])
        self.assertEqual(len(got[0]), 3)
        self.setUp()
        with mock.patch.object(earthd.Connection, "_base_backoff_after", lambda *a: None), \
                mock.patch.object(earthd.Connection, "_base_backoff_probe", lambda *a: None):
            self.run_for(0.3)
        self.assertEqual((self.args, self.sent, self.s.hm[KEY]["base"], self.s.base_pending[KEY]), got)


class BaseStaleOrder(unittest.TestCase):
    """BaseStale's two steps (the set, the marks) in an order that never leaves a mark without its block: a discard
    (the executor) between an add's two steps (the event loop), or an add between a discard's."""
    class Hook(dict):
        """The marks, running fn once: just before a mark is set, or just after one is popped."""
        def __init__(self, on, fn):
            super().__init__()
            self.on, self.fn = on, fn

        def _fire(self, op):
            if self.on == op and self.fn is not None:
                fn, self.fn = self.fn, None
                fn()

        def __setitem__(self, k, v):
            self._fire("set")
            super().__setitem__(k, v)

        def pop(self, *a):              # (the other step comes right after the pop: the race Codex named)
            got = super().pop(*a)
            self._fire("pop")
            return got

    def test_add_inside_discard(self):
        st = earthd.BaseStale()
        st.add(KEY)
        st.marks = self.Hook("pop", lambda: st.add(KEY))
        st.discard(KEY)
        self.assertFalse(KEY in st.marks and KEY not in st, (KEY in st, dict(st.marks)))

    def test_discard_inside_add(self):
        st = earthd.BaseStale()
        st.marks = self.Hook("set", lambda: st.discard(KEY))
        st.add(KEY)
        self.assertFalse(KEY in st.marks and KEY not in st, (KEY in st, dict(st.marks)))

if __name__ == "__main__":
    unittest.main()
