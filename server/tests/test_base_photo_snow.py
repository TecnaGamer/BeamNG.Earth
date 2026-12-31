"""One snow snapshot per base-photo job (tq279, Codex P1 on the weather defaults): the block's photo key (revisit
"basephoto"), its render (the block process's tex["snow"] or write_base here), the revisit store and the .ter's snow
layer all take the one spec read before the cache lookup. Codex's controlled miss: the snow field published snow
between the lookup and the render, the render read it again, and _base_keep stored the snowy photo under the dry key
(a later dry visit, Winter off too, took it). A change after the snapshot leaves the block stale (base_refresh)."""
import concurrent.futures
import itertools
import os
import sys
import tempfile
import unittest
from collections import OrderedDict, deque
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import earthd  # noqa: E402
import genground  # noqa: E402
import geodesy  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import terraincache  # noqa: E402
from test_base_photo_revisit import fake_server  # noqa: E402
from test_snowcover import ALPS, winter  # noqa: E402

S = earthd.Server
KEY = (1, 0.0, 0.0)


class Pool:
    """A block process: records the snow its tex carried, leaves the photo and its pack as blockworker.base_photo."""

    def __init__(self, srv):
        self.srv, self.snows = srv, []

    def submit(self, fn, *a, **kw):
        self.snows.append(a[6]["snow"])
        rgb = np.full((64, 64, 3), 90, np.uint8)
        _paint(self.srv, os.path.basename(a[9]), rgb)
        got = Got((rgb, None, set()))
        got.revisit_faults = (0, 0, None)       # (its scope's record: nothing read short)
        f = concurrent.futures.Future()
        f.set_result(got)
        return f


class Got(tuple):
    pass


def _paint(srv, name, rgb):
    with open(os.path.join(srv.out_dir, name), "wb") as f:
        f.write(terraincache.stored_photo(rgb))
    os.makedirs(terraincache.cache_dir(srv.user_dir), exist_ok=True)
    with open(srv._base_pack_path(name), "wb") as f:
        f.write(b"DDS packed")


class BasePhotoSnowSnapshotTest(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(genground, "ON", False), mock.patch.object(earthd.bc7, "gpu_ok", lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(revisitpack.reset)
        self.addCleanup(setattr, revisit, "ON", revisit.ON)
        revisit.ON = True
        cm = winter()
        self.sc = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        sc = self.sc
        self.dry = sc.Table(((0, 0, 0, 0),), sc.NO_ROAD)
        self.white = sc.Table(((0, 8, 3, 0),), sc.NO_ROAD)
        self.set(self.dry)
        srv = self.srv = fake_server(self.tmp.name)
        srv.hm_committed, srv.base_rev, srv.deshadow, srv.colormatch, srv.base_worker = deque(), itertools.count(1), \
            None, None, 0
        srv.near_visual, srv.base_shown = "detail", OrderedDict()
        for name in ("_base_elsewhere", "_base_in", "block_fuel_pads"):
            setattr(srv, name, getattr(S, name).__get__(srv))
        self.anchor = SimpleNamespace(id=1, lat=ALPS[0], lon=ALPS[1], zooms=[17], frame=geodesy.EnuFrame(*ALPS))
        self.dry_key = srv.base_revisit_key(self.anchor, 0.0, 0.0)
        self.set(self.white)
        self.snowy_key = srv.base_revisit_key(self.anchor, 0.0, 0.0)
        self.snowy_sig = S.base_snow(srv, self.anchor, 0.0, 0.0).sig
        self.set(self.dry)
        self.assertNotEqual(self.dry_key, self.snowy_key)

    def set(self, table):
        sc = self.sc
        sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=table))

    def publish_after_lookup(self, bump=False):
        """The field publishes snow right after the cache lookup missed (Codex's controlled miss); bump: snow_changed
        has run for it too (a mode change: every look, as snow_hist's (None, None))."""
        orig = self.srv._base_revisited

        def miss(*a, **k):
            got = orig(*a, **k)
            self.set(self.white)
            if bump:
                self.srv.snow_gen = getattr(self.srv, "snow_gen", 0) + 1
                self.srv.snow_hist = {self.srv.snow_gen: (None, None)}
            return got
        self.srv._base_revisited = miss

    def check_kept(self, rendered):
        """The invariant: a photo kept under a key was rendered with the snow that key names."""
        cache = self.srv.cache_dir
        dry, snowy = (revisit.has(cache, "basephoto", self.dry_key), revisit.has(cache, "basephoto", self.snowy_key))
        if dry:
            self.assertIsNone(rendered, "a snowy photo kept under the dry key")
        if snowy:
            self.assertEqual(getattr(rendered, "sig", None), self.snowy_sig, "a dry photo kept under the snowy key")
        return dry, snowy

    def test_block_process_render_takes_the_lookups_snow(self):
        pool = Pool(self.srv)
        self.publish_after_lookup()
        got = S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)
        self.assertEqual(len(pool.snows), 1)
        self.assertEqual(self.check_kept(pool.snows[0]), (True, False), "kept, under the key of what it shows")
        self.assertIsNone(got[3], "the snapshot handed on (the .ter's snow layer)")

    def test_in_process_render_takes_the_lookups_snow(self):
        srv, seen = self.srv, []

        def write_base(anchor, cx, cy, photo=None, quick=False, **kw):
            snow = kw["snow"] if "snow" in kw else S.base_snow(srv, anchor, cx, cy)     # (as write_base reads it)
            seen.append(snow)
            rgb = np.full((64, 64, 3), 90, np.uint8)
            name = srv.base_name((anchor.id, cx, cy))
            _paint(srv, name, rgb)
            srv._base_kept(anchor, cx, cy, ())
            photo.append(rgb)
            return name
        srv.write_base = write_base
        self.publish_after_lookup()
        S._base_photo(srv, self.anchor, 0.0, 0.0)
        self.assertEqual(self.check_kept(seen[0]), (True, False))

    def test_a_change_after_the_snapshot_leaves_it_stale(self):
        """snow_changed ran between the snapshot and the render's end: not kept, painted again (base_refresh)."""
        pool = Pool(self.srv)
        self.publish_after_lookup(bump=True)
        S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)
        self.check_kept(pool.snows[0])
        self.assertIn(KEY, self.srv.base_stale)
        self.assertFalse(revisit.has(self.srv.cache_dir, "basephoto", self.dry_key))

    def test_snapshot_without_a_change_is_final(self):
        pool = Pool(self.srv)
        S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)
        self.assertNotIn(KEY, self.srv.base_stale)
        self.assertTrue(revisit.has(self.srv.cache_dir, "basephoto", self.dry_key))

    def test_change_before_the_block_enters_hm_is_rechecked(self):
        """(Codex r279-round2 P2) snow published after the photo's own check, before _hm_done puts the block in hm
        (snow_changed walks the photos sent): the message that sends it judges it by its generation, once."""
        pool = Pool(self.srv)
        name = S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)[0]
        self.assertNotIn(KEY, self.srv.base_stale)
        self.srv.snow_gen = getattr(self.srv, "snow_gen", 0) + 1     # (a generation no longer kept: a change)
        S.note_base(self.srv, KEY, name)
        self.assertIn(KEY, self.srv.base_stale)
        self.srv.base_stale.discard(KEY)
        S.note_base(self.srv, KEY, name)            # (the same photo sent again: judged already)
        self.assertNotIn(KEY, self.srv.base_stale)

    def test_no_change_before_publication_stays_final(self):
        pool = Pool(self.srv)
        name = S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)[0]
        S.note_base(self.srv, KEY, name)
        self.assertNotIn(KEY, self.srv.base_stale)

    def test_kept_photo_hands_on_its_keys_snow(self):
        """A kept photo taken from the cache (base_kept's path) carries the spec its key was made from."""
        self.set(self.white)
        pool = Pool(self.srv)
        S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)
        self.assertTrue(revisit.has(self.srv.cache_dir, "basephoto", self.snowy_key))
        os.remove(os.path.join(self.srv.out_dir, self.srv.base_name(KEY)))
        self.srv.recent_full.clear()
        got = S._base_kept_photo(self.srv, self.anchor, 0.0, 0.0)
        self.assertIsNotNone(got[0])
        self.assertEqual(got[3].sig, self.snowy_sig)

    def test_kept_photo_is_judged_when_it_is_sent(self):
        """The snow changes after a kept photo was read, before the mod is sent it."""
        S._base_photo(self.srv, self.anchor, 0.0, 0.0, Pool(self.srv))
        for change in (False, True):
            name = S._base_kept_photo(self.srv, self.anchor, 0.0, 0.0)[0]
            self.assertIsNotNone(name)
            if change:
                self.srv.snow_gen = getattr(self.srv, "snow_gen", 0) + 1    # (a generation no longer kept: a change)
            S.note_base(self.srv, KEY, name)
            self.assertEqual(KEY in self.srv.base_stale, change)

    def test_pads_repaint_keeps_the_new_photos_mark(self):
        """The block in use built again for its pads: its new photo's own mark (the snow changed before it was sent) stays for base_refresh."""
        import asyncio
        for changed in (False, True):
            srv, tasks = self.srv, []
            srv.hm_committed, srv.hm_sent, srv.pads_rebuild, srv.pads_changed_at = [KEY], [], {KEY}, 0.0
            srv.anchors = {1: self.anchor}
            srv.base_stale.discard(KEY)

            async def repaint(anchor, key, marks=None, why=None):
                if changed:
                    srv.base_stale.add(key)
                return {}
            srv.repaint_terrain = repaint
            loop = asyncio.new_event_loop()
            self.addCleanup(loop.close)
            conn = SimpleNamespace(s=srv, pads_busy=False, vel=(0.0, 0.0), send=lambda m: None,
                                   terrain_msg=lambda key, info: {}, spawn=lambda c: tasks.append(loop.create_task(c)))
            earthd.Connection.pads_refresh(conn, 1, now=1e6)
            loop.run_until_complete(asyncio.gather(*tasks))
            self.assertEqual(srv.hm_sent, [KEY])
            self.assertEqual(KEY in srv.base_stale, changed)

    def test_refresh_takes_one_snapshot(self):
        """base_refresh: its key (on the loop) and its render (in the executor) one snapshot; a field update between
        them never keeps a snowy photo under the dry key."""
        srv, pool = self.srv, Pool(self.srv)
        elsewhere = srv._base_elsewhere

        def flip(*a, **k):          # (the field publishes after the refresh's key, before its render)
            self.set(self.white)
            return elsewhere(*a, **k)
        srv._base_elsewhere = flip
        self.refresh(pool, {})
        self.assertEqual(len(pool.snows), 1)
        self.assertEqual(self.check_kept(pool.snows[0]), (True, False))

    def refresh(self, pool, info):
        """The real base_refresh of block KEY, shown as info, to its end."""
        import asyncio
        srv = self.srv
        srv.anchors, srv.hm, srv.hm_sent, srv.base_skipped = {1: self.anchor}, {KEY: info}, set(), set()
        srv.base_stale.add(KEY)
        srv.hm_pool = concurrent.futures.ThreadPoolExecutor(1)
        self.addCleanup(srv.hm_pool.shutdown)
        srv.photo_pool, srv.block_pools, srv.hm_committed = pool, None, [KEY]
        srv.note_base = lambda key, name: S.note_base(srv, key, name)
        srv._base_from_revisit = S._base_from_revisit.__get__(srv)
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        tasks = []
        conn = SimpleNamespace(s=srv, base_busy=False, loop=loop, send=lambda m: None,
                               spawn=lambda c: tasks.append(loop.create_task(c)))
        with mock.patch.object(earthd.fast, "require", lambda *a: None), \
                mock.patch.object(earthd.fast._ef, "photo_refresh_key", lambda *a: KEY, create=True):
            earthd.Connection.base_refresh(conn, 1)
            loop.run_until_complete(asyncio.gather(*tasks))

    def short_reads(self, lakes=(True, True)):
        """From here on every spec is of a short read of the winter packs."""
        real = S.base_snow
        p = mock.patch.object(S, "base_snow", lambda *a: real(*a)._replace(short=True, lakes=lakes))
        p.start()
        self.addCleanup(p.stop)

    def test_refresh_sets_what_the_photo_was_drawn_from(self):
        """base_refresh: the shown photo's record is the new one's, over that of the one before; a kept photo's is whole
        whatever this look at the packs read."""
        self.set(self.white)
        srv, Drawn = self.srv, self.sc.Drawn
        srv.snow_gen, srv.snow_hist = 7, {}
        whole = self.sc.drawn(S.base_snow(srv, self.anchor, 0.0, 0.0))
        pool = Pool(srv)

        def refresh(facts):
            S._base_snow_note(srv, "old.jpg", *facts)
            S.note_base(srv, KEY, "old.jpg")
            info = {"base": "old.jpg"}
            self.refresh(pool, info)
            rec = srv.photo_shown[KEY]
            self.assertEqual(rec.name, info["base"])
            self.assertNotEqual(rec.name, "old.jpg")
            self.assertFalse(rec.owed)
            return len(pool.snows), rec.facts
        self.assertEqual(refresh((7, Drawn(True, True, True))), (1, (7, whole)))
        self.assertFalse(whole.short)
        self.assertNotIn(KEY, srv.base_stale)
        self.short_reads()                          # (the photo just made, from the revisit cache)
        self.assertEqual(refresh((7, Drawn(True, True, True))), (1, (7, Drawn(True, True, False))))
        revisit.ON = False
        self.assertEqual(refresh((7, whole)), (2, (7, Drawn(True, True, True))))

    def test_block_photo_brings_its_record(self):
        """_base_photo (painted; taken from the revisit cache) and _base_kept_photo: the record when it is sent."""
        self.set(self.white)
        srv, pool, Drawn = self.srv, Pool(self.srv), self.sc.Drawn
        srv.snow_gen, srv.snow_hist = 7, {}

        def record(make):
            name = make(srv, self.anchor, 0.0, 0.0)[0]
            self.assertIsNotNone(name)
            S.note_base(srv, KEY, name)
            self.assertEqual(srv.photo_shown[KEY].name, name)
            return srv.photo_shown[KEY].facts
        photo = lambda *a: S._base_photo(*a, pool)
        whole = self.sc.drawn(S.base_snow(srv, self.anchor, 0.0, 0.0))
        self.assertEqual((record(photo), len(pool.snows)), ((7, whole), 1))
        self.short_reads()
        for make in (photo, S._base_kept_photo):    # (kept: only what was read whole is)
            os.remove(os.path.join(srv.out_dir, srv.base_name(KEY)))
            srv.recent_full.clear()
            self.assertEqual((record(make), len(pool.snows)), ((7, Drawn(True, True, False)), 1))
        revisit.ON = False
        os.remove(os.path.join(srv.out_dir, srv.base_name(KEY)))
        srv.recent_full.clear()
        self.assertEqual((record(photo), len(pool.snows)), ((7, Drawn(True, True, True)), 2))

    def test_late_photo_brings_its_record(self):
        """_base_later: a photo done after its block was sent. The entry takes it, or keeps its own name (a ground stand-in,
        a full photo) while the mod is sent it: the record is that of the photo sent."""
        Drawn, srv, sent = self.sc.Drawn, self.srv, []
        loop = SimpleNamespace(call_soon_threadsafe=lambda fn, *a: fn(*a), call_later=None)
        srv.connections = [SimpleNamespace(loop=loop, send=sent.append)]
        srv.note_base = lambda key, name: S.note_base(srv, key, name)
        srv.quick_base_name = S.quick_base_name.__get__(srv)
        srv.anchors, srv.snow_hist = {1: self.anchor}, {}
        ground, full, small = "hm_1_0_0_base_g3.jpg", "full.jpg", Drawn(True, False, True)
        for base, name in ((None, "late.jpg"), (srv.quick_base_name(KEY), "late.jpg"), (ground, ground), (full, full)):
            with self.subTest(base=base):
                info = {"base": base} if base else {}
                srv.hm, srv.snow_gen, sent[:] = {KEY: info}, 7, []
                srv.photo_shown = {}
                srv.base_stale.discard(KEY)
                S._base_snow_note(srv, full, 2, Drawn(False, True, False))
                f = concurrent.futures.Future()
                f.set_result(("late.jpg", [], 0.0, None))
                for changed in (False, True):       # (a change while it was made: listed)
                    srv.snow_gen += changed
                    S._base_snow_note(srv, "late.jpg", 7, small)
                    S._base_later(srv, KEY, f)
                    rec = srv.photo_shown[KEY]
                    self.assertEqual((info["base"], rec.name, rec.facts), (name, "late.jpg", (7, small)))
                    self.assertEqual((rec.owed, KEY in srv.base_stale), (changed, changed))
                self.assertEqual(len(sent), 2)

    def test_ter_snow_layer_takes_the_photos_snow(self):
        """_snow_layers paints from the spec handed to it (the photo's), never a sample of its own."""
        self.set(self.white)
        info = {"ter": "hm.ter", "layers": ["m0"], "zBase": 0.0, "maxHeight": 100.0}
        with mock.patch.object(earthd.surfacemod, "ter_heights") as th:
            self.assertEqual(S._snow_layers(self.srv, self.anchor, 0.0, 0.0, info, None), 0)
            th.assert_not_called()


if __name__ == "__main__":
    unittest.main()
