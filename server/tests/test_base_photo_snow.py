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
from collections import deque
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
        srv.near_visual = "detail"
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
        (snow_changed walks hm only): the publication on the loop re-checks the photo's generation."""
        pool = Pool(self.srv)
        name = S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)[0]
        self.assertNotIn(KEY, self.srv.base_stale)
        self.srv.snow_gen = getattr(self.srv, "snow_gen", 0) + 1     # (a generation no longer kept: a change)
        S._base_snow_recheck(self.srv, KEY, {"base": name})
        self.assertIn(KEY, self.srv.base_stale)
        self.srv.base_stale.discard(KEY)
        S._base_snow_recheck(self.srv, KEY, {"base": name})          # (checked once: the note is used up)
        self.assertNotIn(KEY, self.srv.base_stale)

    def test_no_change_before_publication_stays_final(self):
        pool = Pool(self.srv)
        name = S._base_photo(self.srv, self.anchor, 0.0, 0.0, pool)[0]
        S._base_snow_recheck(self.srv, KEY, {"base": name})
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

    def test_kept_photo_is_rechecked_when_its_block_enters_hm(self):
        """The snow changes after a kept photo was read, before its block is in hm (snow_changed walks hm only)."""
        S._base_photo(self.srv, self.anchor, 0.0, 0.0, Pool(self.srv))
        for change in (False, True):
            name = S._base_kept_photo(self.srv, self.anchor, 0.0, 0.0)[0]
            self.assertIsNotNone(name)
            if change:
                self.srv.snow_gen = getattr(self.srv, "snow_gen", 0) + 1    # (a generation no longer kept: a change)
            S._base_snow_recheck(self.srv, KEY, {"base": name})
            self.assertEqual(KEY in self.srv.base_stale, change)

    def test_pads_repaint_keeps_the_new_photos_mark(self):
        """The block in use built again for its pads: its new photo's own mark (the snow changed before the block was in
        hm, _base_snow_recheck) stays for base_refresh."""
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
        srv.photo_pool, srv.block_pools, srv.note_base = pool, None, lambda *a: None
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
        """base_refresh: the entry's record is its new photo's, over the record of the one before; a kept photo's is whole
        whatever this look at the packs read."""
        self.set(self.white)
        self.srv.snow_gen, self.srv.snow_hist = 7, {}
        whole = self.sc.drawn(S.base_snow(self.srv, self.anchor, 0.0, 0.0))
        old = {"base": "old.jpg", "snowDrawn": (3, self.sc.Drawn(True, True, True))}
        info, pool = dict(old), Pool(self.srv)
        self.refresh(pool, info)
        self.assertEqual((len(pool.snows), info["snowDrawn"]), (1, (7, whole)))
        self.assertFalse(whole.short)
        self.assertNotEqual(info["base"], "old.jpg")
        self.assertNotIn(KEY, self.srv.base_stale)
        self.short_reads()
        info = dict(old)
        self.refresh(pool, info)                    # (the photo just made, from the revisit cache)
        self.assertEqual((len(pool.snows), info["snowDrawn"]), (1, (7, self.sc.Drawn(True, True, False))))
        revisit.ON = False
        info = {"base": "old.jpg", "snowDrawn": (3, whole)}
        self.refresh(pool, info)
        self.assertEqual((len(pool.snows), info["snowDrawn"]), (2, (7, self.sc.Drawn(True, True, True))))

    def test_block_photo_brings_its_record(self):
        """_base_photo (painted; taken from the revisit cache) and _base_kept_photo: the record the entry gets."""
        self.set(self.white)
        srv, pool, Drawn = self.srv, Pool(self.srv), self.sc.Drawn
        srv.snow_gen, srv.snow_hist = 7, {}

        def record(make):
            info = {"base": make(srv, self.anchor, 0.0, 0.0)[0]}
            self.assertIsNotNone(info["base"])
            S._base_snow_recheck(srv, KEY, info)
            return info["snowDrawn"]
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
        """_base_later: a photo done after its block was sent. The entry shows it from then on, or keeps its own name (a
        ground stand-in, a full photo) while the mod is sent it: the record is what any photo it may show reads."""
        Drawn, srv, sent = self.sc.Drawn, self.srv, []
        loop = SimpleNamespace(call_soon_threadsafe=lambda fn, *a: fn(*a), call_later=None)
        srv.connections, srv.note_base = [SimpleNamespace(loop=loop, send=sent.append)], lambda *a: None
        srv.quick_base_name = S.quick_base_name.__get__(srv)
        srv.anchors, srv.snow_gen, srv.snow_hist = {1: self.anchor}, 7, {}
        ground, full = "hm_1_0_0_base_g3.jpg", "full.jpg"
        small, wide = Drawn(True, False, True), Drawn(False, True, False)
        for info, name, want in (({}, "late.jpg", small),
                                 ({"base": srv.quick_base_name(KEY)}, "late.jpg", small),
                                 ({"base": ground}, ground, small),
                                 ({"base": full, "snowDrawn": (2, wide)}, full, Drawn(True, True, True)),
                                 ({"base": full, "snowDrawn": (2, None)}, full, Drawn(True, True, True))):
            with self.subTest(info=dict(info)):
                srv.hm, sent[:] = {KEY: info}, []
                srv.base_stale.discard(KEY)
                S._base_snow_note(srv, "late.jpg", 7, small)
                f = concurrent.futures.Future()
                f.set_result(("late.jpg", [], 0.0, None))
                S._base_later(srv, KEY, f)
                self.assertEqual((info["base"], info["snowDrawn"], len(sent)), (name, (7, want), 1))
                self.assertNotIn(KEY, srv.base_stale)
                srv.snow_gen = 8                    # (a change while it was made: listed)
                S._base_snow_note(srv, "late.jpg", 7, small)
                S._base_later(srv, KEY, f)
                self.assertIn(KEY, srv.base_stale)
                srv.snow_gen = 7

    def test_ter_snow_layer_takes_the_photos_snow(self):
        """_snow_layers paints from the spec handed to it (the photo's), never a sample of its own."""
        self.set(self.white)
        info = {"ter": "hm.ter", "layers": ["m0"], "zBase": 0.0, "maxHeight": 100.0}
        with mock.patch.object(earthd.surfacemod, "ter_heights") as th:
            self.assertEqual(S._snow_layers(self.srv, self.anchor, 0.0, 0.0, info, None), 0)
            th.assert_not_called()


if __name__ == "__main__":
    unittest.main()
